import os
import secrets
import tempfile

from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import select

from .db import DATA, Record, Run, put


def local_secret(name, factory):
    value = os.getenv(name)
    if value:
        return value
    path = DATA / name.lower()
    if not path.exists():
        fd, temporary = tempfile.mkstemp(prefix=".secret-", dir=DATA)
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(factory())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
    return path.read_text().strip()


def organization():
    return local_secret("PLATFORM_ORG", lambda: secrets.token_hex(32))


def cipher():
    return Fernet(local_secret("PLATFORM_KEY", lambda: Fernet.generate_key().decode()).encode())


def encrypt(value):
    return cipher().encrypt(value.encode()).decode() if value else ""


def decrypt(value):
    return cipher().decrypt(value.encode()).decode() if value else ""


def get(db, org, kind, key, *, lock=False, **scope):
    query = select(Record).filter_by(org=org, kind=kind, id=key, **scope)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(query)
    if not row:
        raise HTTPException(404, "资源不存在或无权访问")
    return row


def run_for(db, org, key, lock=False):
    query = select(Run).filter_by(org=org, id=key)
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise HTTPException(404, "运行不存在或无权访问")
    return row


def member(db, org, project, agent, permission=None):
    employee = get(db, org, "agent", agent)
    if not employee.data.get("enabled", True):
        raise HTTPException(403, "员工已停用")
    if not project:
        return {}
    get(db, org, "project", project)
    row = db.scalar(select(Record).filter_by(org=org, kind="member", project=project, agent=agent))
    if not row or (permission and not row.data.get(permission, False)):
        raise HTTPException(403, "员工没有当前项目权限")
    return row.data


def audit(db, org, action, *, project="", agent="", target="", **details):
    from .identity import actor

    put(
        db,
        org,
        "audit",
        {"actor": actor(), "action": action, "target": target, **details},
        project=project,
        agent=agent,
    )


def allowed_artifact(db, run, key):
    row = get(db, run.org, "artifact", key, project=run.project)
    if row.agent == run.agent and (not run.data.get("workflow_run") or row.parent == run.id):
        return row
    message_ids = run.data.get("messages", [])
    direct = run.data.get("explicit_attachments", run.data.get("attachments", []) if not message_ids else [])
    if key in direct:
        return row
    for message_id in message_ids:
        message = get(db, run.org, "message", message_id, project=run.project)
        if run.agent not in message.data["recipients"] or key not in message.data["attachments"]:
            continue
        member(db, run.org, run.project, run.agent, "communicate")
        if message.agent:
            policy = member(db, run.org, run.project, message.agent, "communicate")
            if policy.get("contacts") is not None and run.agent not in policy["contacts"]:
                continue
        return row
    raise HTTPException(403, "附件未授权")
