import os
from collections.abc import Generator
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session as DatabaseSession

from . import identity, models
from .access import audit, encrypt, get, member, organization
from .db import Session, put, records, view
from .release import BUILD_ID
from .schema import AgentInput, ConversationInput, ModelInput

app = FastAPI(title="协作台")
app.middleware("http")(identity.authenticate)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in error.errors()
            ]
        },
    )


def get_db() -> Generator:
    with Session.begin() as db:
        yield db


DB = Annotated[DatabaseSession, Depends(get_db)]


def selected_company(db: DB, request: Request, x_workspace: Annotated[str, Header()] = "local"):
    root = organization()
    if identity.principal.get():
        return identity.managed_workspace(db, root, x_workspace)
    if x_workspace == "local":
        return root
    from .db import Record

    scope = select(Record).filter_by(org=root, kind="workspace", id=x_workspace)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        scope = scope.with_for_update(read=True)
    workspace = db.scalar(scope)
    if not workspace or workspace.data.get("archived"):
        raise HTTPException(404, "工作空间不存在或已归档")
    if workspace.data.get("managed"):
        raise HTTPException(403, "请通过身份网关访问此工作区")
    return workspace.id


Org = Annotated[str, Depends(selected_company)]


@app.get("/health")
def health(db: DB):
    from datetime import timedelta

    from .access import organization
    from .db import Record, now

    heartbeat = db.scalar(select(Record).filter_by(org=organization(), kind="worker_health", key="poll"))
    worker = (
        heartbeat.data.get("build_id")
        if heartbeat and heartbeat.created >= now() - timedelta(seconds=45)
        else None
    )
    broker = os.getenv("REDIS_URL")
    queue = {"mode": "postgresql_poll", "available": True}
    if broker:
        from redis import Redis
        from redis.exceptions import RedisError

        try:
            with Redis.from_url(broker, socket_timeout=0.5, socket_connect_timeout=0.5) as connection:
                queue = {"mode": "celery", "available": bool(connection.ping())}
        except RedisError:
            queue = {"mode": "celery", "available": False}
    return {
        "ok": True,
        "api_build": BUILD_ID,
        "worker_build": worker,
        "database": db.get_bind().dialect.name,
        "queue": queue,
        "environment": os.getenv("PLATFORM_ENV", "local"),
        "batch": os.getenv("PLATFORM_BATCH", ""),
    }


def list_kind(db, org, kind, **scope):
    return [view(row) for row in records(db, org, kind, **scope)]


@app.get("/models")
def list_models(db: DB, org: Org):
    default = next(iter(records(db, org, "default_model")), None)
    return [{**row, "default": bool(default and default.data["model"] == row["id"]),
             "native_tools": models.native_tools_enabled(row)} for row in list_kind(db, org, "model")]


@app.put("/models/{key}/default")
def default_model(key: str, db: DB, org: Org):
    from sqlalchemy.dialects.postgresql import insert

    from .db import Record

    get(db, org, "model", key)
    stmt = insert(Record).values(org=org, kind="default_model", key="default", data={"model": key})
    db.execute(stmt.on_conflict_do_update(index_elements=["org", "kind", "key"], set_={"data": {"model": key}}))
    audit(db, org, "model.default", target=key)
    return {"id": key}


@app.get("/models/{key}/available")
def available_models(key: str, db: DB, org: Org):
    import httpx

    from .execution.provider_transport import provider_headers, provider_url

    row = get(db, org, "model", key)
    url = row.data["base_url"]
    identity.check_service(url, "PLATFORM_MODEL_URLS")
    try:
        response = httpx.get(
            provider_url(row.data, list_models=True), timeout=10, follow_redirects=False,
            headers=provider_headers(row.data),
        )
        response.raise_for_status()
        return {"models": [item["id"] for item in response.json()["data"] if isinstance(item.get("id"), str)]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "供应商未返回可用模型列表，请检查接口或手动填写模型 ID") from exc


def model_data(payload, old=""):
    identity.check_service(payload.base_url, "PLATFORM_MODEL_URLS")
    if payload.cached_input_price is not None and payload.cached_input_price > payload.input_price:
        raise HTTPException(422, "缓存输入单价须小于或等于正常输入单价")
    if payload.output_reserve + 16 >= payload.context_window:
        raise HTTPException(422, "输出预留须给输入和模板留出空间")
    data = payload.model_dump(exclude={"api_key", "clear_api_key"}, mode="json")
    if (
        payload.base_url.username
        or payload.base_url.password
        or payload.base_url.query
        or payload.base_url.fragment
    ):
        raise HTTPException(422, "模型地址须使用不含凭证、查询参数和片段的 Base URL")
    data["secret"] = encrypt(payload.api_key) if payload.api_key else "" if payload.clear_api_key else old
    data["has_key"] = bool(data["secret"])
    return data


@app.post("/models")
def add_model(payload: ModelInput, db: DB, org: Org):
    row = put(db, org, "model", model_data(payload))
    audit(db, org, "model.create", target=row.id)
    return view(row)


@app.put("/models/{key}")
def edit_model(key: str, payload: ModelInput, db: DB, org: Org):
    row = get(db, org, "model", key)
    if (
        row.data["secret"]
        and str(payload.base_url).rstrip("/") != row.data["base_url"].rstrip("/")
        and not payload.api_key
        and not payload.clear_api_key
    ):
        raise HTTPException(422, "更换模型服务地址时，请重新输入密钥或选择清除旧密钥")
    row.data = model_data(payload, row.data["secret"])
    audit(db, org, "model.update", target=key)
    return view(row)


@app.post("/models/{key}/test")
def test_model(key: str, db: DB, org: Org):
    row = get(db, org, "model", key)
    try:
        result = models.adapter.complete(
            row.data, [{"role": "user", "content": "Reply with OK"}], max_tokens=64, timeout=20
        )
    except Exception as exc:
        audit(db, org, "model.test_failed", target=key, reason=models.public_error(exc))
        db.commit()
        raise HTTPException(502, models.public_error(exc)) from None
    audit(
        db,
        org,
        "model.test",
        target=key,
        tokens=(
            result.input_tokens + result.output_tokens
            if result.input_tokens is not None and result.output_tokens is not None
            else None
        ),
    )
    return {"ok": True, "milliseconds": result.milliseconds, "reply": result.text}


@app.get("/agents")
def agents(db: DB, org: Org):
    return list_kind(db, org, "agent")


@app.get("/templates")
def templates(org: Org):
    return [
        {"name": "项目负责人", "role": "项目管理", "goal": "拆解目标、协调执行并复核交付"},
        {"name": "调研员", "role": "调研分析", "goal": "梳理证据、记录来源并交付研究简报"},
        {"name": "编辑员", "role": "内容编辑", "goal": "整合已授权材料，生成可核查的交付成果"},
    ]


@app.post("/agents")
def add_agent(payload: AgentInput, db: DB, org: Org):
    for key_id in (payload.connection, payload.memory_connection):
        if key_id:
            get(db, org, "model", key_id)
    from .capabilities import synchronize

    row = put(db, org, "agent", payload.model_dump(exclude={"limits"} if "limits" not in payload.model_fields_set else set()))
    synchronize(db, org, row, payload.tools)
    return view(row)


@app.put("/agents/{key}")
def edit_agent(key: str, payload: AgentInput, db: DB, org: Org):
    row = get(db, org, "agent", key)
    for key_id in (payload.connection, payload.memory_connection):
        if key_id:
            get(db, org, "model", key_id)
    from .capabilities import synchronize

    db.refresh(row, with_for_update=True)
    synchronize(db, org, row, payload.tools)
    row.data = {**row.data, **payload.model_dump(exclude={"limits"} if "limits" not in payload.model_fields_set else set())}
    audit(db, org, "agent.update", target=key)
    return view(row)


@app.post("/agents/{key}/duplicate")
def duplicate_agent(key: str, db: DB, org: Org):
    row = get(db, org, "agent", key)
    return view(put(db, org, "agent", {**row.data, "tools": [], "name": row.data["name"][:113] + "（副本）"}))


@app.delete("/agents/{key}")
def remove_agent(key: str, db: DB, org: Org):
    from .collaboration import TERMINAL
    from .db import Run

    row = get(db, org, "agent", key, lock=True)
    if db.scalar(select(Run.id).filter_by(org=org, agent=key).where(Run.status.not_in(TERMINAL)).limit(1)):
        raise HTTPException(409, "请先结束该员工的任务")
    row.kind = "removed_agent"
    row.data = {**row.data, "enabled": False}
    for entry in records(db, org, "member", agent=key):
        db.delete(entry)
    audit(db, org, "agent.delete", target=key)
    return {"ok": True}


@app.post("/conversations")
def add_conversation(payload: ConversationInput, db: DB, org: Org):
    member(db, org, payload.project, payload.agent)
    return view(
        put(db, org, "conversation", {"name": payload.name}, project=payload.project, agent=payload.agent)
    )


@app.get("/conversations")
def conversations(agent: str, db: DB, org: Org, project: str = ""):
    get(db, org, "agent", agent)
    if project:
        get(db, org, "project", project)
    return list_kind(db, org, "conversation", agent=agent, project=project)


@app.patch("/conversations/{key}")
def rename_conversation(key: str, payload: ConversationInput, db: DB, org: Org):
    row = get(db, org, "conversation", key, lock=True)
    if row.agent != payload.agent or row.project != payload.project:
        raise HTTPException(404, "会话范围不匹配")
    row.data = {**row.data, "name": payload.name}
    audit(db, org, "conversation.rename", target=key)
    return view(row)


@app.delete("/conversations/{key}")
def remove_conversation(key: str, db: DB, org: Org):
    from sqlalchemy import delete

    from .collaboration import TERMINAL
    from .db import Record, Run

    row = get(db, org, "conversation", key, lock=True)
    if db.scalar(select(Run.id).filter_by(org=org, conversation=key).where(Run.status.not_in(TERMINAL)).limit(1)):
        raise HTTPException(409, "请先结束会话中的任务")
    db.execute(delete(Record).where(Record.org == org, Record.parent == key,
                                    Record.kind.in_(["chat", "chat_summary"])))
    db.delete(row)
    audit(db, org, "conversation.delete", target=key)
    return {"id": key}


@app.post("/conversations/{key}/chat/{message_id}/continue")
def continue_from_message(key: str, message_id: str, db: DB, org: Org):
    source = get(db, org, "conversation", key)
    member(db, org, source.project, source.agent)
    message = get(db, org, "chat", message_id, parent=key, project=source.project, agent=source.agent)
    target = put(
        db,
        org,
        "conversation",
        {"name": ("续谈 · " + source.data["name"])[:120], "origin": key},
        project=source.project,
        agent=source.agent,
    )
    put(
        db,
        org,
        "chat",
        {
            "role": message.data["role"],
            "text": message.data["text"],
            "pinned": True,
            "origin_message": message_id,
        },
        parent=target.id,
        project=target.project,
        agent=target.agent,
    )
    audit(
        db,
        org,
        "chat.continue",
        target=target.id,
        source=message_id,
        project=target.project,
        agent=target.agent,
    )
    return view(target)


@app.put("/conversations/{key}/chat/{message_id}/pin")
def pin_chat(key: str, message_id: str, pinned: bool, db: DB, org: Org):
    row = get(db, org, "conversation", key)
    message = get(db, org, "chat", message_id, parent=key, project=row.project, agent=row.agent)
    message.data = {**message.data, "pinned": pinned}
    audit(
        db,
        org,
        "chat.pin" if pinned else "chat.unpin",
        project=row.project,
        agent=row.agent,
        target=message.id,
        conversation=key,
    )
    return view(message)


@app.get("/conversations/{key}/summaries")
def summaries(key: str, db: DB, org: Org):
    row = get(db, org, "conversation", key)
    return list_kind(db, org, "chat_summary", parent=key, project=row.project, agent=row.agent)


from pydantic import BaseModel, Field  # noqa: E402


class SummaryEdit(BaseModel):
    version: int = Field(ge=1)
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    pinned: bool | None = None
    active: bool | None = None


@app.put("/conversations/{key}/summaries/{summary}")
def change_summary(key: str, summary: str, value: SummaryEdit, db: DB, org: Org):
    convo = get(db, org, "conversation", key, lock=True)
    row = get(db, org, "chat_summary", summary, parent=key, agent=convo.agent, project=convo.project)
    if row.data["version"] != value.version:
        raise HTTPException(409, "摘要已更新，请刷新")
    row.data = {
        **row.data,
        **value.model_dump(exclude_none=True, exclude={"version"}),
        "edited": True,
        "version": value.version + 1,
    }
    audit(
        db,
        org,
        "chat.summary.revised",
        agent=convo.agent,
        project=convo.project,
        target=row.id,
        version=value.version + 1,
    )
    return view(row)


@app.get("/conversations/{key}/chat")
def chat(key: str, db: DB, org: Org, q: str = ""):
    row = get(db, org, "conversation", key)
    return [
        item
        for item in list_kind(db, org, "chat", parent=key, agent=row.agent, project=row.project)
        if q.casefold() in item["text"].casefold()
    ]


from . import (  # noqa: E402, F401
    artifact_review,
    capability_api,
    connectors,
    observability,
    project_api,
    run_api,
    skill_registry,
    workspace_api,
)
