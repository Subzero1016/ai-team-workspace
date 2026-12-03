"""Execution-time authorization, concurrency and model budget reservations."""

import hashlib
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import Float, and_, cast, func, or_, select, text

from .db import Record, Run, now, put
from .schema import Limits

DEFAULTS = Limits().model_dump()


def lock_org(db, org):
    if db.bind.dialect.name == "postgresql":
        number = int.from_bytes(hashlib.sha256(org.encode()).digest()[:8], "big", signed=True)
        db.execute(text("select pg_advisory_xact_lock(:key)"), {"key": number})


def configurations(db, run):
    analysis = run.data.get("memory_analysis")
    model_id = analysis["model"] if analysis else run.data["connection"]
    lookup = Record.id.in_([run.agent, run.project, model_id])
    if run.project:
        lookup = or_(
            lookup, and_(Record.kind == "member", Record.project == run.project, Record.agent == run.agent)
        )
    rows = {r.kind: r for r in db.scalars(select(Record).where(Record.org == run.org, lookup))}
    agent, connection, project = rows.get("agent"), rows.get("model"), rows.get("project")
    if not agent or agent.id != run.agent or not connection or connection.id != model_id:
        raise HTTPException(404, "资源不存在或无权访问")
    if not agent.data.get("enabled", True):
        raise HTTPException(403, "员工已停用")
    if run.project and (not project or project.id != run.project or "member" not in rows):
        raise HTTPException(403, "员工没有当前项目权限")
    membership = rows["member"].data if run.project else {}
    if analysis and not (
        agent.data.get("memory")
        and agent.data.get("auto_memory")
        and agent.data.get("memory_connection") == analysis["model"]
    ):
        raise HTTPException(409, "记忆分析授权已更改")
    return agent, project, connection, membership


def limits_for(run, agent, project, connection):
    entries = [row.data.get("limits", DEFAULTS) for row in (project, connection) if row]
    if "limits" in agent.data:
        entries.append(agent.data["limits"])
    entries.append(run.data.get("limits", DEFAULTS))
    return {key: min(entry.get(key, DEFAULTS[key]) for entry in entries) for key in DEFAULTS}


def deadline_for(run, limit):
    restarted = run.data.get("retried_at")
    start = datetime.fromisoformat(restarted) if restarted else run.created
    return start + timedelta(seconds=limit["timeout"])


def at_capacity(db, run, agent, project, connection):
    model = func.coalesce(
        Run.data["memory_analysis"]["model"].as_string(), Run.data["connection"].as_string()
    )
    scope = run.data.get("workflow_run") or run.data.get("root") or run.id
    tree = func.coalesce(
        func.nullif(Run.data["workflow_run"].as_string(), ""),
        func.nullif(Run.data["root"].as_string(), ""),
        Run.id,
    )
    constraints = [
        (Run.agent == agent.id, agent.data.get("limits", DEFAULTS)["concurrency"]),
        (model == connection.id, connection.data["limits"]["concurrency"]),
        (tree == scope, run.data["limits"]["concurrency"]),
    ]
    if project:
        constraints.append((Run.project == project.id, project.data["limits"]["concurrency"]))
    counts = db.execute(
        select(*(func.count().filter(condition) for condition, _ in constraints)).where(
            Run.org == run.org, Run.status == "running", Run.id != run.id, Run.lease_until > now()
        )
    ).one()
    return any(count >= cap for count, (_, cap) in zip(counts, constraints, strict=True))


def tree_limits(db, run, agent, project, connection):
    limit = limits_for(run, agent, project, connection)
    scope = run.data.get("workflow_run") or run.data.get("root") or run.id
    parent_id = run.parent
    seen = {run.id}
    while parent_id:
        parent = db.get(Run, parent_id)
        if not parent or parent.org != run.org or parent.project != run.project or parent_id in seen:
            raise HTTPException(409, "父任务预算范围不一致")
        seen.add(parent_id)
        if not parent.data.get("workflow"):
            resources = configurations(db, parent)
            ancestor_limit = limits_for(parent, *resources[:3])
            for field in ("max_tokens", "max_calls", "max_cost"):
                limit[field] = min(limit[field], ancestor_limit[field])
        parent_id = parent.parent
    return scope, limit


def reserve(db, run, agent, project, connection, prompt_estimate, output_limit):
    lock_org(db, f"{run.org}:budget")
    scope, limit = tree_limits(db, run, agent, project, connection)
    cost_field = cast(Record.data["cost"].as_string(), Float)
    tokens = Record.data["input_tokens"].as_integer() + Record.data["output_tokens"].as_integer()
    count, spent, used = db.execute(
        select(
            func.count(), func.coalesce(func.sum(cost_field), 0), func.coalesce(func.sum(tokens), 0)
        ).where(Record.org == run.org, Record.kind == "usage", Record.parent == scope)
    ).one()
    cap = min(output_limit, limit["max_tokens"] - used - prompt_estimate)
    input_price = connection.data["input_price"] / 1_000_000
    output_price = connection.data["output_price"] / 1_000_000
    remaining = limit["max_cost"] - spent
    for resource, selection in (
        (agent, Record.agent == agent.id),
        (connection, Record.data["model"].as_string() == connection.id),
        (project, Record.project == run.project),
        (run, Record.parent == scope),
    ):
        if resource is None:
            continue
        config = resource.data.get("limits", {})
        calls, cost = config.get("total_calls", 0), config.get("total_cost", 0)
        if not calls and not cost:
            continue
        total, paid = db.execute(
            select(func.count(), func.coalesce(func.sum(cost_field), 0))
            .where(Record.org == run.org, Record.kind == "usage")
            .where(selection)
        ).one()
        if calls and total >= calls:
            raise HTTPException(409, "已达到累计模型调用次数上限")
        if cost:
            remaining = min(remaining, cost - paid)
    if remaining < prompt_estimate * input_price:
        raise HTTPException(409, "累计费用预算不足")
    if output_price > 0:
        cap = min(cap, int((remaining - prompt_estimate * input_price) / output_price))
    if cap < 64 or count >= limit["max_calls"] or spent + prompt_estimate * input_price >= limit["max_cost"]:
        raise HTTPException(409, "已到达模型调用次数、Token 或费用预算")
    reservation = put(
        db,
        run.org,
        "usage",
        {
            "model": connection.id,
            "phase": (run.data.get("task_plan") or {}).get("phase", "direct"),
            "run": run.id,
            "cost": prompt_estimate * input_price + cap * output_price,
            "input_tokens": prompt_estimate,
            "output_tokens": cap,
            "status": "reserved",
        },
        project=run.project,
        agent=run.agent,
        parent=scope,
    )
    reservation.data = {**reservation.data, "request_id": reservation.id}
    run.data = {**run.data, "calls": run.data.get("calls", 0) + 1}
    return reservation.id, cap, input_price, output_price
