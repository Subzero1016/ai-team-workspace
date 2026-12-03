"""Skill metadata and immutable revisions. A binding never grants a tool."""

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .access import audit, get, member
from .api import DB, Org, app
from .db import Record, put, records, view
from .identity import check_scope, principal

Short = Annotated[str, Field(min_length=1, max_length=160)]
Scope = Literal["personal", "company", "project"]
EXAMPLE = {
    "name": "交付检查",
    "summary": "提交前核对交付条件与依据",
    "tags": ["验收"],
    "triggers": ["交付检查"],
    "roles": [],
    "required_tools": [],
    "risk": "read",
    "body": "列出交付条件，逐项核对证据，标明尚未验证的事项。",
    "references": [],
}


class Reference(BaseModel):
    name: Short
    text: str = Field(min_length=1, max_length=5000)


class SkillSpec(BaseModel):
    name: Short
    summary: str = Field(min_length=1, max_length=350)
    body: str = Field(min_length=1, max_length=32000)
    tags: list[Short] = Field(default_factory=list, max_length=20)
    triggers: list[Short] = Field(default_factory=list, max_length=24)
    roles: list[Short] = Field(default_factory=list, max_length=20)
    reuse_read_results: bool = False
    required_tools: list[Short] = Field(default_factory=list, max_length=8)
    risk: Literal["read", "write", "high"] = "read"
    references: list[Reference] = Field(default_factory=list, max_length=6)
    owner_scope: Scope = "personal"
    visibility: Scope = "personal"
    project: str = ""
    expected_version: int | None = None


class Binding(BaseModel):
    version: int = Field(ge=1)
    enabled: bool = True
    order: int = Field(default=0, ge=0, le=999)


def revision(db, org, skill, version):
    row = db.scalar(
        select(Record).filter_by(org=org, kind="skill_version", parent=skill, key=f"{skill}:{version}")
    )
    if not row:
        raise HTTPException(404, "技能版本不存在")
    return row


def save_version(db, org, skill, spec):
    version = skill.data.get("version", 0) + 1
    meta = spec.model_dump(
        exclude={"body", "references", "expected_version", "owner_scope", "project", "visibility"}
    )
    rev = put(
        db,
        org,
        "skill_version",
        {
            **meta,
            "version": version,
            "body": spec.body,
            "references": [r.model_dump() for r in spec.references],
        },
        parent=skill.id,
        key=f"{skill.id}:{version}",
        project=skill.project,
    )
    skill.data = {**skill.data, **meta, "version": version, "revision": rev.id}
    audit(db, org, "skill.version", target=skill.id, version=version, project=skill.project)
    return view(skill)


@app.get("/skills")
def catalog(db: DB, org: Org, project: str = ""):
    if project:
        get(db, org, "project", project)
    return [
        view(r)
        for r in records(db, org, "skill")
        if not r.data.get("archived")
        and r.project in ("", project)
        and not (project and r.data.get("visibility") == "personal")
    ]


@app.post("/skills")
def create_skill(value: SkillSpec, db: DB, org: Org):
    check_scope(value.owner_scope, value.visibility)
    if value.project:
        get(db, org, "project", value.project)
    if (value.owner_scope == "project" or value.visibility == "project") != bool(value.project):
        raise HTTPException(422, "项目技能须选择所属项目")
    row = put(
        db,
        org,
        "skill",
        {"enabled": True, "owner_scope": value.owner_scope, "visibility": value.visibility},
        project=value.project,
    )
    return save_version(db, org, row, value)


@app.post("/skills/example")
def example(db: DB, org: Org, project: str = ""):
    scope = {"project": project, "owner_scope": "project", "visibility": "project"} if project else {}
    if not project and (principal.get() or {}).get("space") == "company":
        scope = {"owner_scope": "company", "visibility": "company"}
    return create_skill(SkillSpec.model_validate({**EXAMPLE, **scope}), db, org)


@app.get("/skills/{key}/versions")
def versions(key: str, db: DB, org: Org):
    get(db, org, "skill", key)
    return [
        {k: r.data[k] for k in ("name", "summary", "version")}
        for r in records(db, org, "skill_version", parent=key)
    ]


@app.get("/skills/{key}/versions/{version}")
def read_version(key: str, version: int, db: DB, org: Org):
    skill = get(db, org, "skill", key)
    return {
        **revision(db, org, key, version).data,
        **{k: skill.data[k] for k in ("owner_scope", "visibility")},
        "project": skill.project,
    }


@app.put("/skills/{key}")
def upgrade(key: str, value: SkillSpec, db: DB, org: Org):
    row = get(db, org, "skill", key, lock=True)
    if row.data.get("archived") or value.expected_version != row.data["version"]:
        raise HTTPException(409, "技能已更新或归档，请刷新")
    if (row.project, row.data["owner_scope"], row.data["visibility"]) != (
        value.project,
        value.owner_scope,
        value.visibility,
    ):
        raise HTTPException(422, "变更归属请另存为新技能")
    return save_version(db, org, row, value)


@app.patch("/skills/{key}")
def enable_skill(key: str, enabled: bool, db: DB, org: Org):
    row = get(db, org, "skill", key)
    row.data = {**row.data, "enabled": enabled}
    return view(row)


@app.delete("/skills/{key}")
def archive_skill(key: str, db: DB, org: Org):
    row = get(db, org, "skill", key)
    row.data = {**row.data, "enabled": False, "archived": True}
    return {"id": key}


@app.get("/agents/{agent}/skills")
def bindings(agent: str, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    rows = list(records(db, org, "skill_binding", agent=agent, project=project))
    enabled = set(
        db.scalars(
            select(Record.id).where(
                Record.org == org,
                Record.kind == "skill",
                Record.id.in_([r.parent for r in rows]),
                Record.data["enabled"].as_boolean(),
            )
        )
    )
    return [{**view(r), "effective": bool(r.data["enabled"] and r.parent in enabled)} for r in rows]


@app.put("/agents/{agent}/skills/{key}")
def bind(agent: str, key: str, value: Binding, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    skill = get(db, org, "skill", key)
    if (
        skill.project not in ("", project)
        or (project and skill.data.get("visibility") == "personal")
        or skill.data.get("archived")
    ):
        raise HTTPException(403, "技能不在当前范围")
    rev = revision(db, org, key, value.version)
    get(db, org, "agent", agent, lock=True)
    row = db.scalar(
        select(Record).filter_by(org=org, kind="skill_binding", project=project, agent=agent, parent=key)
    )
    if not row:
        row = put(
            db,
            org,
            "skill_binding",
            {},
            agent=agent,
            parent=key,
            project=project,
            key=f"{agent}:{key}:{project}",
        )
    row.data = {
        **value.model_dump(),
        "revision": rev.id,
        "index": {
            k: rev.data.get(k, False)
            for k in (
                "name",
                "summary",
                "tags",
                "triggers",
                "roles",
                "required_tools",
                "risk",
                "reuse_read_results",
            )
        },
    }
    audit(db, org, "skill.bind", agent=agent, project=project, target=key, version=value.version)
    return view(row)


@app.delete("/agents/{agent}/skills/{key}")
def unbind(agent: str, key: str, db: DB, org: Org, project: str = ""):
    member(db, org, project, agent)
    row = db.scalar(
        select(Record).filter_by(org=org, kind="skill_binding", agent=agent, parent=key, project=project)
    )
    if row:
        db.delete(row)
    return {"id": key}
