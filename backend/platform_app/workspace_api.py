from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Float, cast, func, select

from .access import get, organization
from .api import DB, Org, app
from .db import Record, Run, now, put, records, view
from .identity import principal


class CompanyInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@app.get("/workspaces")
def companies(db: DB):
    user = principal.get()
    if user:
        return [{"id": "local", "name": "个人空间"}, {"id": "company", "name": user["tenant"]}]
    return [
        {"id": "local", "name": "本地工作空间"},
        *[
            {"id": row.id, "name": row.data["name"]}
            for row in records(db, organization(), "workspace")
            if not row.data.get("managed")
        ],
    ]


@app.post("/workspaces")
def new_company(value: CompanyInput, db: DB):
    name = value.name.strip()
    if not name:
        raise HTTPException(422, "请输入公司名称")
    row = put(db, organization(), "workspace", {"name": name})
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
