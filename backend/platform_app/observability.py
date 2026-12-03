"""Read-only operational measurements and content-free structured event projections."""

import os
import sys
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import Query
from sqlalchemy import Float, cast, func, select

from .access import get, member, organization, run_for
from .api import DB, Org, app
from .db import Event, Record, Run, now

PUBLIC_FIELDS = (
    "request_id",
    "model",
    "version",
    "phase",
    "step_id",
    "tool_call_id",
    "duration_ms",
    "milliseconds",
    "retry",
    "error_type",
    "attempt",
)


def log_entries(db, query):
    for events in db.scalars(query.execution_options(yield_per=256)).partitions():
        run_ids = {event.run for event in events}
        runs = {
            r.id: r
            for r in db.execute(
                select(Run.id, Run.project, Run.agent, Run.data["root"].as_string().label("root")).where(
                    Run.id.in_(run_ids)
                )
            )
        }
        for event in events:
            if run := runs.get(event.run):
                yield log_entry(event, run)


def log_entry(row, run):
    values = {k: row.data[k] for k in PUBLIC_FIELDS if k in row.data}
    if row.kind == "usage":
        known = row.data.get("status") == "completed" and row.data.get("provider_usage") is True
        values.update(
            usage_known=known,
            **{k: row.data.get(k) if known else None for k in ("input_tokens", "output_tokens", "cost")},
        )
    return dict(
        id=row.id,
        timestamp=row.created.isoformat(),
        kind=row.kind,
        trace_id=run.root or row.run,
        run_id=row.run,
        project_id=run.project,
        agent_id=run.agent,
        **values,
    )


@app.get("/telemetry")
def telemetry(db: DB, org: Org, before: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=200)):
    q = select(Event).join(Run, Run.id == Event.run).where(Run.org == org, Event.kind != "delta")
    days = max(1, min(3650, int(os.getenv("PLATFORM_TELEMETRY_DAYS", "90"))))
    q = q.where(Event.created >= now() - timedelta(days=days))
    if before:
        q = q.where(Event.id < before)
    return list(log_entries(db, q.order_by(Event.id.desc()).limit(limit)))


@app.get("/runs/{key}/budget")
def run_budget(key: str, db: DB, org: Org):
    from .execution_policy import configurations, tree_limits

    run = run_for(db, org, key)
    if run.agent and not run.data.get("workflow") and run.data.get("engine") == "crewai.agent_executor/1":
        scope, limits = tree_limits(db, run, *configurations(db, run)[:3])
    else:
        scope, limits = run.id, {}
    data = Record.data
    tokens = data["input_tokens"].as_integer() + data["output_tokens"].as_integer()
    measured = data["provider_usage"].as_boolean().is_(True)
    total, calls, known, cost = db.execute(
        select(
            func.sum(tokens),
            func.count(),
            func.sum(tokens).filter(measured),
            func.sum(cast(data["cost"].as_string(), Float)),
        )
        .select_from(Record)
        .filter_by(org=org, project=run.project, parent=scope, kind="usage")
    ).one()
    return {
        "calls": calls,
        "tokens": known or 0,
        "reserved_tokens": (total or 0) - (known or 0),
        "accounted_cost": cost or 0,
        "limits": limits,
    }


@app.get("/agents/{key}/usage")
def agent_usage(key: str, db: DB, org: Org, project: str = ""):
    get(db, org, "agent", key)
    if project:
        member(db, org, project, key)
    data = Record.data
    measured = (data["status"].as_string() == "completed") & data["provider_usage"].as_boolean().is_(True)
    calls, known, tokens = db.execute(
        select(
            func.count(),
            func.count().filter(measured),
            func.sum(data["input_tokens"].as_integer() + data["output_tokens"].as_integer()).filter(measured),
        )
        .select_from(Record)
        .filter_by(org=org, project=project, agent=key, kind="usage")
    ).one()
    return {"calls": calls, "tokens": tokens or 0, "unknown": calls - known}


@app.get("/operations")
def operations(db: DB, org: Org):
    at = now()
    today = at.astimezone(ZoneInfo("Asia/Shanghai")).replace(hour=0, minute=0, second=0, microsecond=0)
    usage = Record.data
    measured = (usage["status"].as_string() == "completed") & (usage["provider_usage"].as_boolean().is_(True))
    u = db.execute(
        select(
            func.count(),
            func.count().filter(measured),
            func.sum(usage["input_tokens"].as_integer() + usage["output_tokens"].as_integer()).filter(
                measured
            ),
            func.sum(cast(usage["cost"].as_string(), Float)).filter(measured),
            func.count().filter(usage["status"].as_string() == "failed"),
            func.count().filter(usage["status"].as_string() == "completed"),
        ).where(Record.org == org, Record.kind == "usage", Record.created >= today)
    ).one()
    outcomes = {
        k: v
        for k, v in db.execute(
            select(Event.kind, func.count())
            .join(Run, Run.id == Event.run)
            .where(
                Run.org == org,
                Event.created >= today,
                Event.kind.in_(["tool_completed", "tool_failed", "recovered"]),
            )
            .group_by(Event.kind)
        ).all()
    }
    hb = db.scalar(select(Record.created).filter_by(kind="worker_health", org=organization(), key="poll"))
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_mb = round(rss / (1024**2 if sys.platform == "darwin" else 1024), 1)
    except ImportError:
        rss_mb = None
    working = db.scalar(
        select(func.count(func.distinct(Run.agent))).where(
            Run.org == org, Run.status == "running", Run.agent != ""
        )
    )
    links = {
        k: v
        for k, v in db.execute(
            select(Record.kind, func.count())
            .where(Record.org == org, Record.kind.in_(["model", "mcp"]))
            .group_by(Record.kind)
        ).all()
    }
    return dict(
        working=working,
        today_calls=u[0],
        unknown_usage=u[0] - u[1],
        today_tokens=u[2] or 0,
        today_cost=u[3] or 0,
        model_failed=u[4],
        model_completed=u[5],
        outcomes=outcomes,
        connections=links,
        worker_seen=hb,
        worker_recent=bool(hb and hb >= at - timedelta(seconds=90)),
        load_1m=os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
        api_peak_rss_mb=rss_mb,
    )


@app.get("/team-directory")
def directory(db: DB, org: Org):
    projects = {
        r.id: r.data.get("name", "") for r in db.scalars(select(Record).filter_by(org=org, kind="project"))
    }
    agents: dict[str, dict[str, Any]] = {
        a.id: dict(id=a.id, projects=[], bindings=0, grants=0, latest=None, current=None)
        for a in db.scalars(select(Record).filter_by(org=org, kind="agent"))
    }
    for r in db.scalars(
        select(Record).where(Record.org == org, Record.kind.in_(["member", "skill_binding", "mcp_grant"]))
    ):
        if a := agents.get(r.agent):
            if r.kind == "member" and r.project in projects:
                a["projects"].append(projects[r.project])
            elif r.kind == "skill_binding" and r.data.get("enabled", True):
                a["bindings"] += 1
            elif (
                r.kind == "mcp_grant"
                and r.data.get("active")
                and r.data.get("expires", "") > now().isoformat()
            ):
                a["grants"] += 1
    for active in (False, True):
        q = select(Run.agent, Run.title, Run.created).where(Run.org == org)
        if active:
            q = q.where(Run.status == "running")
        for agent, title, created in db.execute(
            q.distinct(Run.agent).order_by(Run.agent, Run.created.desc())
        ):
            if agent in agents:
                agents[agent]["current" if active else "latest"] = {"title": title, "created": created}
    return list(agents.values())
