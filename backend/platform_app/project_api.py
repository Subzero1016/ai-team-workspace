from fastapi import File, HTTPException, Query, UploadFile
from sqlalchemy import select, text

from . import storage
from .access import audit, get, member, run_for
from .api import DB, Org, app, list_kind
from .collaboration import lock_project, send
from .db import Record, put, view
from .schema import (
    ChatExcerpt,
    EndpointInput,
    MemberInput,
    MemoryInput,
    MessageInput,
    ProjectInput,
    PublicationInput,
)


@app.get("/projects")
def projects(db: DB, org: Org):
    return list_kind(db, org, "project")


@app.post("/projects")
def add_project(value: ProjectInput, db: DB, org: Org):
    if value.connection:
        get(db, org, "model", value.connection)
    row = put(db, org, "project", value.model_dump())
    if value.leader:
        member(db, org, "", value.leader)
        put(
            db,
            org,
            "member",
            MemberInput(role="负责人").model_dump(),
            project=row.id,
            agent=value.leader,
            key=f"{row.id}:{value.leader}",
        )
    return view(row)


@app.put("/projects/{key}")
def update_project(key: str, value: ProjectInput, db: DB, org: Org):
    if value.connection:
        get(db, org, "model", value.connection)
    row = lock_project(db, org, key)
    if value.leader:
        member(db, org, key, value.leader)
    row.data = value.model_dump()
    audit(db, org, "project.policy", project=key, target=key)
    return view(row)


@app.get("/projects/{key}/members")
def members(key: str, db: DB, org: Org):
    get(db, org, "project", key)
    return list_kind(db, org, "member", project=key)


@app.put("/projects/{key}/members/{agent}")
def set_member(key: str, agent: str, value: MemberInput, db: DB, org: Org):
    lock_project(db, org, key)
    member(db, org, "", agent)
    for contact in value.contacts or []:
        member(db, org, key, contact)
    row = db.scalar(select(Record).filter_by(org=org, kind="member", project=key, agent=agent))
    if row:
        row.data = value.model_dump()
    else:
        row = put(db, org, "member", value.model_dump(), project=key, agent=agent, key=f"{key}:{agent}")
    audit(db, org, "member.grant", project=key, agent=agent, target=row.id)
    return view(row)


@app.delete("/projects/{key}/members/{agent}")
def revoke_member(key: str, agent: str, db: DB, org: Org):
    project = lock_project(db, org, key)
    row = db.scalar(select(Record).filter_by(org=org, kind="member", project=key, agent=agent))
    if row:
        db.delete(row)
    if project.data.get("leader") == agent:
        project.data = {**project.data, "leader": ""}
    audit(db, org, "member.revoke", project=key, agent=agent)
    return {"ok": True}


@app.get("/projects/{key}/messages")
def messages(key: str, db: DB, org: Org):
    get(db, org, "project", key)
    return list_kind(db, org, "message", project=key)


@app.post("/projects/{key}/messages")
def add_message(key: str, value: MessageInput, db: DB, org: Org):
    return view(send(db, org, key, value.model_dump()))


@app.get("/memory")
def memory(db: DB, org: Org, project: str = "", agent: str = "", q: str = ""):
    if project:
        get(db, org, "project", project)
    if agent:
        get(db, org, "agent", agent)
    matches = [
        row
        for row in list_kind(db, org, "memory", project=project, agent=agent)
        if row.get("active", True) and q.casefold() in row["text"].casefold()
    ]
    audit(db, org, "memory.search", project=project, agent=agent, matches=[row["id"] for row in matches])
    return matches


@app.post("/memory")
def add_memory(value: MemoryInput, db: DB, org: Org):
    if not value.agent:
        raise HTTPException(403, "共享知识须经过发布操作")
    member(db, org, value.project, value.agent)
    row = put(
        db,
        org,
        "memory",
        {"text": value.text, "active": True, "source": "operator", "version": 1},
        project=value.project,
        agent=value.agent,
    )
    audit(db, org, "memory.create", project=row.project, agent=row.agent, target=row.id)
    return view(row)


@app.put("/memory/{key}")
def correct_memory(key: str, value: MemoryInput, db: DB, org: Org):
    row = get(db, org, "memory", key, project=value.project, agent=value.agent, lock=True)
    if value.expected_version is not None and value.expected_version != row.data["version"]:
        raise HTTPException(409, "该记忆已被修订，请刷新后重新编辑")
    if not row.agent or not row.data.get("active", True):
        raise HTTPException(403, "修订共享内容须重新发布")
    audit(
        db,
        org,
        "memory.correct",
        project=row.project,
        agent=row.agent,
        target=key,
        version=row.data["version"],
    )
    row.data = {**row.data, "text": value.text, "version": row.data["version"] + 1}
    return view(row)


@app.delete("/memory/{key}")
def invalidate(key: str, db: DB, org: Org, purge: bool = False):
    row = get(db, org, "memory", key)
    deactivate(db, row)
    if purge:
        row.data = {**row.data, "text": "", "purged": True}
        audit(db, org, "memory.purge", project=row.project, agent=row.agent, target=key)
    return {"ok": True}


def deactivate(db, row):
    row.data = {**row.data, "active": False}
    audit(db, row.org, "memory.invalidate", project=row.project, agent=row.agent, target=row.id)


@app.get("/publications")
def publications(db: DB, org: Org, project: str = ""):
    if project:
        get(db, org, "project", project)
    return list_kind(db, org, "publication", project=project)


@app.post("/publications")
def request_publication(value: PublicationInput, db: DB, org: Org):
    if value.scope == "project" and not value.project:
        raise HTTPException(422, "请选择发布项目")
    project = get(db, org, "project", value.project) if value.project else None
    if value.source_type == "run":
        source = run_for(db, org, value.source_id)
    else:
        source = get(db, org, value.source_type, value.source_id)
    if source.project != value.project or not source.data.get("active", True):
        raise HTTPException(403, "来源已失效或与项目范围不匹配")
    row = put(
        db,
        org,
        "publication",
        {**value.model_dump(), "status": "pending", "version": 1},
        project=value.project,
    )
    audit(db, org, "publication.request", project=row.project, target=row.id, source=source.id)
    if project and value.scope == "project" and value.source_type == "run" and source.status == "success":
        if (
            project.data.get("auto_publish")
            and value.text == source.data.get("result")
            and not source.conversation
            and not source.data.get("private_context")
            and not source.data.get("private_tools")
            and not source.data.get("workflow")
        ):
            decide_publication(db, row, "approve", "policy:successful-run")
    return view(row)


def decide_publication(db, row, decision, rule):
    if row.data["status"] != "pending":
        raise HTTPException(409, "发布请求已处理")
    if decision == "approve":
        source_type = row.data["source_type"]
        source = (
            run_for(db, row.org, row.data["source_id"])
            if source_type == "run"
            else get(db, row.org, source_type, row.data["source_id"])
        )
        if source.project != row.project or not source.data.get("active", True):
            raise HTTPException(403, "发布来源已失效")
        item = put(
            db,
            row.org,
            "memory",
            {
                "text": row.data["text"],
                "active": True,
                "version": 1,
                "source": source.id,
                "publication": row.id,
                "rule": rule,
            },
            project=row.project if row.data["scope"] == "project" else "",
        )
        row.data = {**row.data, "status": "approved", "memory_id": item.id, "rule": rule}
    elif decision == "reject":
        row.data = {**row.data, "status": "rejected", "rule": rule}
    else:
        raise HTTPException(422, "未知审批操作")
    audit(db, row.org, f"publication.{decision}", project=row.project, target=row.id, rule=rule)


@app.post("/publications/{key}/{decision}")
def publication_decision(key: str, decision: str, db: DB, org: Org):
    row = db.scalar(select(Record).filter_by(org=org, kind="publication", id=key).with_for_update())
    if not row:
        raise HTTPException(404, "发布请求不存在")
    if decision == "revoke":
        if row.data["status"] != "approved":
            raise HTTPException(409, "只可撤回已发布记录")
        deactivate(db, get(db, org, "memory", row.data["memory_id"]))
        row.data = {**row.data, "status": "revoked"}
        audit(db, org, "publication.revoke", project=row.project, target=key)
    else:
        decide_publication(db, row, decision, "operator")
    return view(row)


@app.get("/artifacts")
def artifacts(db: DB, org: Org, project: str = "", agent: str = ""):
    if project:
        get(db, org, "project", project)
    scope = {"project": project}
    if agent:
        get(db, org, "agent", agent)
        scope["agent"] = agent
    return list_kind(db, org, "artifact", **scope)


@app.post("/artifacts")
def upload(db: DB, org: Org, file: UploadFile = File(...), project: str = "", agent: str = ""):
    if project:
        get(db, org, "project", project)
    if agent:
        member(db, org, project, agent)
    blob = file.file.read(8_000_001)
    if len(blob) > 8_000_000:
        raise HTTPException(413, "单个文件上限为 8 MB")
    row = store_artifact(db, org, project, agent, file.filename or "附件", blob)
    return view(row)


def store_artifact(db, org, project, agent, name, blob, run=""):
    name = name.replace("\\", "/").split("/")[-1][:180] or "附件"
    family = f"{org}:{project}:{agent}:{name}"
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:family, 0))"), {"family": family})
    previous = db.scalar(
        select(Record)
        .filter_by(org=org, project=project, agent=agent, kind="artifact")
        .where(Record.data["name"].as_string() == name)
        .order_by(Record.created.desc(), Record.id.desc())
        .limit(1)
    )
    data = {
        "name": name,
        "size": len(blob),
        "version": previous.data.get("version", 1) + 1 if previous else 1,
        "previous": previous.id if previous else "",
    }
    row = put(db, org, "artifact", data, project=project, agent=agent, parent=run)
    storage.store.write(org, row.id, blob)
    audit(db, org, "artifact.write", project=project, agent=agent, target=row.id, run=run)
    return row


@app.get("/artifacts/{key}/download")
def download(key: str, db: DB, org: Org):
    row = get(db, org, "artifact", key)
    audit(db, org, "artifact.download", project=row.project, agent=row.agent, target=key)
    return storage.store.download(org, row.id, row.data["name"])


@app.get("/endpoints")
def endpoints(db: DB, org: Org):
    return list_kind(db, org, "endpoint")


@app.post("/endpoints")
def add_endpoint(value: EndpointInput, db: DB, org: Org):
    from .tools import check_url

    check_url(str(value.url))
    return view(put(db, org, "endpoint", value.model_dump(mode="json")))


@app.delete("/endpoints/{key}")
def delete_endpoint(key: str, db: DB, org: Org):
    db.delete(get(db, org, "endpoint", key))
    return {"ok": True}


@app.get("/audit")
def audit_log(db: DB, org: Org, offset: int = Query(0, ge=0), limit: int = Query(300, ge=1, le=300)):
    rows = db.scalars(
        select(Record)
        .filter_by(org=org, kind="audit")
        .order_by(Record.created.desc(), Record.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        {k: v for k, v in view(row).items() if k not in ("parameters", "output", "before", "after")}
        for row in reversed(rows)
    ]


@app.post("/conversations/{key}/share")
def share_excerpt(key: str, value: ChatExcerpt, db: DB, org: Org):
    conversation = get(db, org, "conversation", key)
    if conversation.project and conversation.project != value.project:
        raise HTTPException(403, "请选择会话所属项目")
    original = get(
        db, org, "chat", value.message, agent=conversation.agent, project=conversation.project, parent=key
    )
    start = original.data["text"].find(value.text)
    if start < 0:
        raise HTTPException(422, "请选择原消息中连续的文字")
    lock_project(db, org, value.project)
    nonce = "excerpt-" + value.nonce
    existing = db.scalar(select(Record).filter_by(org=org, kind="message", key=f"{value.project}:{nonce}"))
    source = {"conversation": key, "message": original.id, "start": start, "length": len(value.text)}
    selected = list(dict.fromkeys(value.attachments))
    if selected:
        source["attachments"] = selected
    if value.summary:
        source["operator_summary"] = True
    if existing and existing.data.get("source") != source:
        raise HTTPException(409, "该请求已用于其他来源")
    attachments = list(existing.data["attachments"]) if existing else []
    if selected and not existing:
        run = run_for(db, org, original.data["run"])
        authorized = run.data.get("explicit_attachments", run.data.get("attachments", []))
        for ident in selected:
            item = get(db, org, "artifact", ident, project=conversation.project)
            if not (ident in authorized if original.data["role"] == "user" else item.parent == run.id):
                raise HTTPException(403, "附件不属于这条会话消息")
        for recipient in value.recipients:
            member(db, org, value.project, recipient, "communicate")
        for ident in selected:
            item = get(db, org, "artifact", ident, project=conversation.project)
            if item.project == value.project:
                attachments.append(item.id)
            else:
                copy = store_artifact(
                    db, org, value.project, "", item.data["name"], storage.store.read(org, ident, 8_000_000)
                )
                copy.data = {**copy.data, "source_artifact": ident}
                attachments.append(copy.id)
    payload = MessageInput(
        sender="",
        recipients=value.recipients,
        text=value.summary or value.text,
        attachments=attachments,
        nonce=nonce,
        mode="交接",
        channel="会话摘录",
    ).model_dump()
    row = send(db, org, value.project, payload)
    if "source" in row.data and row.data["source"] != source:
        raise HTTPException(409, "该请求已用于其他来源")
    if "source" not in row.data:
        row.data = {**row.data, "source": source}
        audit(
            db,
            org,
            "chat.share_excerpt",
            project=value.project,
            agent=conversation.agent,
            target=row.id,
            **source,
        )
    return view(row)
