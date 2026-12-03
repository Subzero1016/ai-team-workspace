"""Catalog, task preview and an explicitly granted local tutorial call."""

import asyncio
import time
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import connectors
from .access import audit, get, member, run_for
from .api import DB, Org, app
from .capabilities import inventory, plan, synchronize, validate_call
from .db import Event, Record, put, view


class Preview(BaseModel):
    instruction: str = Field(min_length=1, max_length=32000)
    skill_ids: list[str] = Field(default=[], max_length=3)


def scope(org, agent, project, **data):
    return SimpleNamespace(id="", org=org, agent=agent, project=project, data=data)


@app.get("/agents/{agent}/tools")
def tools(agent: str, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    return list(inventory(db, scope(org, agent, project), get(db, org, "agent", agent)).values())


@app.patch("/agents/{agent}/builtin/{tool}")
def builtin(agent: str, tool: str, enabled: bool, db: DB, org: Org, project: str = ""):
    from .tools import REGISTRY

    if tool not in REGISTRY:
        raise HTTPException(404, "工具不存在")
    employee = get(db, org, "agent", agent, lock=True)
    if project:
        member(db, org, project, agent)
        policy = get(db, org, "project", project).data.get("tool_policy")
        if enabled and policy is not None and tool not in policy:
            raise HTTPException(403, "项目策略已禁用此工具")
        props = dict(agent=agent, project=project, parent=tool)
        grant = db.scalar(select(Record).filter_by(org=org, kind="builtin_grant", **props))
        if not grant:
            grant = put(db, org, "builtin_grant", {}, key=f"{agent}:{project}:{tool}", **props)
        grant.data = {"active": enabled}
        audit(
            db,
            org,
            "builtin.grant" if enabled else "builtin.revoke",
            agent=agent,
            project=project,
            target=tool,
        )
        return view(grant)
    names = set(employee.data.get("tools", []))
    if enabled:
        names.add(tool)
    else:
        names.discard(tool)
    synchronize(db, org, employee, names)
    employee.data = {**employee.data, "tools": sorted(names)}
    audit(db, org, "builtin.grant" if enabled else "builtin.revoke", agent=agent, target=tool)
    return view(employee)


@app.post("/agents/{agent}/capabilities/preview")
def preview(agent: str, value: Preview, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    _, _, _, trace = plan(db, scope(org, agent, project, **value.model_dump()), get(db, org, "agent", agent))
    return trace


class DemoInput(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


@app.post("/agents/{agent}/demo/{grant}")
def demo_call(agent: str, grant: str, value: DemoInput, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    run = scope(org, agent, project, instruction="count_words")
    employee = get(db, org, "agent", agent)
    name = "mcp." + grant
    snap, _, _, _ = plan(db, run, employee)
    run.data.update(capability_snapshot=snap, offered_tools=[name])
    args = value.model_dump()
    item = validate_call(db, run, employee, name, args)
    conn, tool = connectors.authorized(db, run, name, charge=True)
    if conn.data["url"] != "demo://text" or tool != "count_words" or item["risk"] != "read":
        raise HTTPException(403, "此入口仅供本地只读教学工具使用")
    start = time.monotonic()
    result = asyncio.run(connectors.exchange(conn.data["url"], tool, args))
    ms = round((time.monotonic() - start) * 1000)
    audit(
        db,
        org,
        "tool.execute",
        project=project,
        agent=agent,
        target=conn.id,
        tool=name,
        duration_ms=ms,
        source="local_demo",
    )
    return {
        "result": result,
        "duration_ms": ms,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost": 0,
        "approval": "只读示例，用户手动调用",
    }


@app.get("/runs/{key}/capability-trace")
def trace(key: str, db: DB, org: Org):
    run_for(db, org, key)
    return [
        {"kind": r.kind, "created": r.created, **{k: v for k, v in r.data.items() if k != "request"}}
        for r in db.scalars(
            select(Event)
            .filter_by(run=key)
            .where(
                Event.kind.in_(
                    [
                        "capability_selection",
                        "context_window",
                        "usage",
                        "approval",
                        "approval_decision",
                        "tool_completed",
                        "failed",
                        "network_dispatch",
                    ]
                )
            )
            .order_by(Event.id)
        )
    ]
