from datetime import timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Float, cast, func, select

from .access import audit, get, organization
from .api import DB, Org, app
from .db import Record, Run, now, put, records, view
from .identity import principal

SpaceHeader = Annotated[str, Header()]


class CompanyInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@app.get("/workspaces")
def companies(db: DB, include_archived: bool = False):
    user = principal.get()
    if user:
        return [{"id": "local", "name": "个人空间"}, {"id": "company", "name": user["tenant"]}]
    return [
        {"id": "local", "name": "本地工作空间"},
        *[
            {"id": row.id, "name": row.data["name"], "archived": bool(row.data.get("archived"))}
            for row in records(db, organization(), "workspace")
            if not row.data.get("managed") and (include_archived or not row.data.get("archived"))
        ],
    ]


@app.post("/workspaces")
def new_company(value: CompanyInput, db: DB):
    name = value.name.strip()
    if not name:
        raise HTTPException(422, "请输入公司名称")
    row = put(db, organization(), "workspace", {"name": name})
    audit(db, organization(), "workspace.create", target=row.id)
    return {"id": row.id, "name": name}


@app.get("/workspace-summary")
def summary(db: DB, org: Org):
    states = {
        k: v
        for k, v in db.execute(
            select(Run.status, func.count()).where(Run.org == org).group_by(Run.status)
        ).all()
    }
    measured = (Record.data["status"].as_string() == "completed") & Record.data[
        "provider_usage"
    ].as_boolean().is_(True)
    tokens = Record.data["input_tokens"].as_integer() + Record.data["output_tokens"].as_integer()
    cost = cast(Record.data["cost"].as_string(), Float)
    usage = db.execute(
        select(
            func.count(),
            func.sum(tokens),
            func.sum(cost),
            func.sum(tokens).filter(measured),
            func.sum(cost).filter(measured),
            func.count().filter(measured),
        ).where(Record.org == org, Record.kind == "usage")
    ).one()
    today = now().astimezone(ZoneInfo("Asia/Shanghai")).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=6)
    day = func.date(func.timezone("Asia/Shanghai", Run.created))
    counts = {
        k: v
        for k, v in db.execute(
            select(day, func.count()).where(Run.org == org, Run.created >= start).group_by(day)
        ).all()
    }
    days = [
        {"label": f"{d.month}/{d.day}", "count": counts.get(d.date(), 0)}
        for d in (start + timedelta(days=i) for i in range(7))
    ]
    return {
        "days": days,
        "states": states,
        "calls": usage[0],
        "tokens": usage[1] or 0,
        "cost": usage[2] or 0,
        "known_tokens": usage[3] or 0,
        "known_cost": usage[4] or 0,
        "unknown_usage": usage[0] - usage[5],
    }


class NoteInput(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    version: int = Field(default=1, ge=1)


@app.get("/my-notes")
def my_notes(db: DB, org: Org):
    return [view(row) for row in records(db, org, "operator_note")]


@app.post("/my-notes")
def new_note(value: NoteInput, db: DB, org: Org):
    return view(put(db, org, "operator_note", {"text": value.text, "version": 1}))


@app.put("/my-notes/{key}")
def edit_note(key: str, value: NoteInput, db: DB, org: Org):
    row = get(db, org, "operator_note", key, lock=True)
    if value.version != row.data["version"]:
        raise HTTPException(409, "此笔记已更新，请刷新")
    row.data = {"text": value.text, "version": value.version + 1}
    return view(row)


@app.delete("/my-notes/{key}")
def delete_note(key: str, db: DB, org: Org):
    db.delete(get(db, org, "operator_note", key))
    return {"id": key}


class SpaceChange(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    archived: bool | None = None


class SpaceRemoval(BaseModel):
    name: str
    files_path: str = ""


def space_target(db, key, current):
    if principal.get() or current not in {"local", key}:
        raise HTTPException(403, "无工作空间管理权限")
    root = organization()
    if key == "local":
        return root, None
    row = get(db, root, "workspace", key, lock=True)
    if row.data.get("managed"):
        raise HTTPException(403, "由身份提供方管理的空间")
    return row.id, row


def ensure_idle(db, scope):
    from .collaboration import TERMINAL

    if db.scalar(select(Run.id).filter_by(org=scope).where(Run.status.not_in(TERMINAL)).limit(1)):
        raise HTTPException(409, "空间仍有未结束的任务，请先取消任务或等待完成")


@app.get("/workspaces/{key}/impact")
def impact(key: str, db: DB, x_workspace: SpaceHeader = "local"):
    from .desktop_storage import stamps, storage_path

    scope, _ = space_target(db, key, x_workspace)
    counts = dict(
        db.execute(select(Record.kind, func.count()).where(Record.org == scope).group_by(Record.kind)).all()
    )
    return {
        "counts": counts,
        "runs": db.scalar(select(func.count()).select_from(Run).where(Run.org == scope)),
        "cache": len(stamps(scope)),
        "cache_path": str(storage_path(scope, "vectors")),
        "path": str(storage_path(scope, "artifacts")),
    }


@app.patch("/workspaces/{key}")
def change_space(key: str, value: SpaceChange, db: DB, x_workspace: SpaceHeader = "local"):
    scope, row = space_target(db, key, x_workspace)
    if row is None:
        raise HTTPException(409, "本地入口空间不可归档或重命名")
    changes = value.model_dump(exclude_none=True)
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise HTTPException(422, "请输入空间名称")
    if changes.get("archived"):
        ensure_idle(db, scope)
    row.data = {**row.data, **changes}
    audit(db, organization(), "workspace.update", target=key, changes=changes)
    return view(row)


@app.post("/workspaces/{key}/clean")
def clean_space(key: str, db: DB, x_workspace: SpaceHeader = "local"):
    from .desktop_storage import stamps, unlink_scoped

    scope, _ = space_target(db, key, x_workspace)
    ensure_idle(db, scope)
    count = sum(unlink_scoped(p) for p in stamps(scope))
    audit(db, organization(), "workspace.clean", target=key, removed=count)
    return {"removed": count}


@app.delete("/workspaces/{key}")
def delete_space(key: str, value: SpaceRemoval, db: DB, x_workspace: SpaceHeader = "local"):
    from sqlalchemy import delete

    from .db import DATA, Event
    from .desktop_storage import storage_path, unlink_scoped

    scope, row = space_target(db, key, x_workspace)
    if row is None or value.name != row.data["name"]:
        raise HTTPException(409, "空间名称不符或为本地入口空间")
    ensure_idle(db, scope)
    removed = 0
    if value.files_path:
        folder = storage_path(scope, "artifacts")
        if value.files_path != str(folder):
            raise HTTPException(422, "确认路径与工作空间文件目录不符")
        for artifact in records(db, scope, "artifact"):
            removed += unlink_scoped(folder.relative_to(DATA) / artifact.id)
    db.execute(delete(Event).where(Event.run.in_(select(Run.id).where(Run.org == scope))))
    db.execute(delete(Run).where(Run.org == scope))
    db.execute(delete(Record).where(Record.org == scope, Record.kind != "audit"))
    db.delete(row)
    audit(db, organization(), "workspace.delete", target=key, removed_files=removed)
    return {"id": key}
