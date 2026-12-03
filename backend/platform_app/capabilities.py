"""An immutable eligibility ceiling for each run, intersected with live tool grants."""

import re

from fastapi import HTTPException
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable
from sqlalchemy import select
from sqlalchemy.orm import aliased

from . import connectors
from .access import get
from .db import Record, put
from .tools import REGISTRY, TOOL_LABELS

BUILTINS = {
    "file.read": (["id"], ["读取", "附件", "read file"], "read"),
    "file.write": (["name", "text"], ["写入", "保存", "生成文件", "处理附件", "write file"], "write"),
    "terminal.stats": (["text"], ["统计", "字数", "statistics", "word count"], "read"),
    "http.get": (["endpoint"], ["读取资源", "网页", "网址", "https"], "read"),
}


def builtins():
    for name, (params, terms, risk) in BUILTINS.items():
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {p: {"type": "string", "maxLength": 32000} for p in params},
            "required": [p for p in params if p != "name"],
        }
        yield {
            "id": name,
            "resource": name,
            "name": name,
            "label": TOOL_LABELS[name],
            "provider_type": "builtin",
            "risk": risk,
            "terms": terms,
            "schema": schema,
        }


def synchronize(db, org, agent, names):
    if set(names) - REGISTRY.keys():
        raise HTTPException(422, "未注册的基础工具")
    grants = {
        r.parent: r
        for r in db.scalars(
            select(Record).filter_by(org=org, kind="builtin_grant", agent=agent.id, project="")
        )
    }
    for name in set(names) | grants.keys():
        if name not in grants:
            put(
                db,
                org,
                "builtin_grant",
                {"active": True},
                agent=agent.id,
                parent=name,
                key=f"{agent.id}:{name}",
            )
        elif grants[name].data["active"] != (name in names):
            grants[name].data = {"active": name in names}


def inventory(db, run, employee):
    rows = list(
        db.scalars(
            select(Record)
            .filter_by(org=run.org, kind="builtin_grant", agent=employee.id)
            .where(Record.project.in_(["", run.project]))
        )
    )
    grants = [r for r in rows if not r.project]
    names = {g.parent for g in grants if g.data["active"]} if grants else set(employee.data.get("tools", []))
    if run.project:
        for row in rows:
            if row.project == run.project:
                if row.data["active"]:
                    names.add(row.parent)
                else:
                    names.discard(row.parent)
        policy = get(db, run.org, "project", run.project).data.get("tool_policy")
        if policy is not None:
            names.intersection_update(policy)
    items = {item["id"]: item for item in builtins() if item["id"] in names}
    for alias, (service, method) in connectors.scoped_tools(db, run).items():
        meta = service.data.get("metadata", {}).get(method, {})
        terms = [method, *re.findall(r"[\w]+", method.replace("_", " ").lower())]
        if "count" in terms:
            terms += ["统计", "字数"]
        items[alias] = {
            "id": alias,
            "resource": f"mcp:{service.id}:{method}",
            "name": method,
            "label": meta.get("description", ""),
            "terms": terms,
            "provider_type": "mcp",
            "risk": meta.get("risk", "high"),
            "connection": service.id,
            "schema": service.data["catalog"][method],
        }
    return items


def fingerprint(item):
    return connectors.digest([item["resource"], item["risk"], item["schema"]])


def snapshot(db, run, agent, tools=None):
    master = aliased(Record)
    query = (
        select(Record)
        .join(master, master.id == Record.parent)
        .where(
            Record.org == run.org,
            Record.kind == "skill_binding",
            Record.agent == run.agent,
            Record.project == run.project,
            Record.data["enabled"].as_boolean(),
            master.org == run.org,
            master.kind == "skill",
            master.data["enabled"].as_boolean(),
        )
    )
    skills = [{"id": r.parent, **r.data} for r in db.scalars(query)]
    if set(run.data.get("skill_ids", [])) - {s["id"] for s in skills}:
        raise HTTPException(403, "指定的 Skill 未在当前范围启用")
    tools = inventory(db, run, agent) if tools is None else tools
    return {
        "skills": skills,
        "tools": {k: fingerprint(v) for k, v in tools.items()},
        "profile": {
            k: agent.data.get(k, "") for k in ("name", "role", "goal", "prompt", "boundaries", "skills")
        },
    }


def score(text, terms):
    text = text.casefold()
    return sum(min(30, len(t)) for term in terms if (t := term.strip().casefold()) and t in text)


def plan(db, run, agent, *, retain_completed=False):
    live = inventory(db, run, agent)
    snap = run.data.get("capability_snapshot") or snapshot(db, run, agent, live)
    current = {k: v for k, v in live.items() if snap["tools"].get(k) == fingerprint(v)}
    query = " ".join([run.data["instruction"], *run.data.get("guidance", [])])
    manual = run.data.get("skill_ids", [])
    ranked = []
    for skill in snap["skills"]:
        meta = skill["index"]
        if meta.get("roles") and snap["profile"]["role"] not in meta["roles"] and skill["id"] not in manual:
            continue
        rank = score(query, [meta["name"], *meta["tags"], *meta["triggers"], *meta["summary"].split()])
        if rank or skill["id"] in manual:
            ranked.append((skill["id"] not in manual, -rank, skill["order"], skill["id"], skill))
    relevant = [r[-1] for r in sorted(ranked)[:3]] if not run.data.get("review_only") else []
    candidates = {}
    content = []
    hits = []
    resources = {t["resource"]: k for k, t in current.items()}
    for skill in relevant:
        deps = skill["index"]["required_tools"]
        missing = [d for d in deps if d not in resources and d not in current]
        hits.append(
            {
                "id": skill["id"],
                "name": skill["index"]["name"],
                "version": skill["version"],
                "missing": missing,
            }
        )
        if missing:
            continue
        revision = get(db, run.org, "skill_version", skill["revision"], parent=skill["id"])
        content.append(
            {
                "name": revision.data["name"],
                "version": skill["version"],
                "body": revision.data["body"],
                **(
                    {"references": refs}
                    if (refs := [r for r in revision.data.get("references", []) if score(query, [r["name"]])])
                    else {}
                ),
            }
        )
        for d in deps:
            alias = resources.get(d, d)
            candidates[alias] = current[alias]
    scored = sorted(
        ((score(query, [k, v["name"], v["label"], *v["terms"]]), k) for k, v in current.items()),
        key=lambda p: (-p[0], p[1]),
    )
    if not run.data.get("review_only"):
        for rank, k in scored:
            if rank and len(candidates) < 4:
                candidates[k] = current[k]
    reusable = {
        d
        for skill in relevant
        if skill["index"].get("reuse_read_results")
        for d in skill["index"]["required_tools"]
    }
    completed = {step.get("resource") for step in run.data.get("steps", [])[-6:] if "result" in step}
    candidates = {
        k: t
        for k, t in candidates.items()
        if not (
            not retain_completed
            and t["resource"] in completed
            and (t["resource"] in reusable or k in reusable)
            and t["risk"] == "read"
            and t["schema"].get("properties") == {}
        )
    }
    trace = {
        "skills": hits,
        "tools": [
            {k: t[k] for k in ("id", "name", "provider_type", "risk", "resource")}
            for t in candidates.values()
        ],
        "bound_skills": len(snap["skills"]),
        "available_tools": len(current),
    }
    return snap, content, candidates, trace


def validate_call(db, run, agent, name, args):
    item = inventory(db, run, agent).get(name)
    snap = run.data.get("capability_snapshot", {})
    if (
        not item
        or name not in run.data.get("offered_tools", [])
        or snap.get("tools", {}).get(name) != fingerprint(item)
    ):
        raise HTTPException(403, "该工具未获当前员工、项目或步骤授权")
    try:
        schema = item["schema"]
        Draft202012Validator.check_schema(schema)
        if not isinstance(args, dict) or not Draft202012Validator(schema, registry=Registry()).is_valid(args):
            raise HTTPException(422, "工具参数不符合已授权的 Schema")
    except (SchemaError, RecursionError, Unresolvable) as exc:
        raise HTTPException(422, "工具 Schema 无效") from exc
    return item
