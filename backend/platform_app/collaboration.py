from fastapi import HTTPException
from sqlalchemy import select

from .access import allowed_artifact, audit, get, member, run_for
from .db import Record, Run, event, new_id, put
from .schema import RunInput

TERMINAL = {"success", "failed", "cancelled", "skipped"}


def send(db, org, project, payload, *, runtime=None):
    # Serialize message mutation to make the nonce and trace durable together.
    lock_project(db, org, project)
    nonce = f"{project}:{payload['nonce']}"
    existing = db.scalar(select(Record).filter_by(org=org, kind="message", key=nonce))
    if existing:
        fields = ("sender", "recipients", "task", "channel", "mode", "text", "attachments")
        expected = {**payload, "recipients": list(dict.fromkeys(payload["recipients"]))}
        if any(existing.data[field] != expected[field] for field in fields):
            raise HTTPException(409, "幂等键已用于另一条消息")
        return existing
    sender = payload["sender"]
    recipients = list(dict.fromkeys(payload["recipients"]))
    policy = member(db, org, project, sender, "communicate") if sender else {}
    for agent in recipients:
        member(db, org, project, agent, "communicate")
        if policy.get("contacts") is not None and agent not in policy["contacts"]:
            raise HTTPException(403, "接收方不在允许联系名单内")
    if payload["task"]:
        task = run_for(db, org, payload["task"])
        if task.project != project:
            raise HTTPException(403, "消息任务不属于当前项目")
    for key in payload["attachments"]:
        if runtime:
            allowed_artifact(db, runtime, key)
        else:
            get(db, org, "artifact", key, project=project)
    row = put(
        db,
        org,
        "message",
        {
            **payload,
            "recipients": recipients,
            "trace_id": new_id(),
            "delivery": {key: "unread" for key in recipients},
        },
        project=project,
        agent=sender,
        parent=payload["task"],
        key=nonce,
    )
    audit(
        db,
        org,
        "message.send",
        project=project,
        agent=sender,
        target=row.id,
        attachments=payload["attachments"],
        recipients=recipients,
    )
    return row


def confirmed_handoff(db, parent, child_id):
    child = run_for(db, parent.org, child_id)
    if child.parent != parent.id or child.project != parent.project or child.status != "success":
        raise HTTPException(409, "缺少已完成的直接子任务")
    message = db.scalar(
        select(Record)
        .filter_by(
            org=parent.org,
            project=parent.project,
            parent=parent.id,
            agent=child.agent,
            kind="message",
            key=f"{parent.project}:result:{child_id}",
        )
        .where(Record.id.in_(parent.data.get("messages", [])))
    )
    if not message or parent.agent not in message.data["recipients"] or message.data.get("mode") != "完成":
        raise HTTPException(409, "缺少已授权的子任务交接")
    return message.data["text"]


def lock_project(db, org, project):
    row = db.scalar(select(Record).filter_by(org=org, kind="project", id=project).with_for_update())
    if not row:
        raise HTTPException(404, "项目不存在")
    return row


def create_run(db, org, value: RunInput, *, internal=False, extra=None):
    if value.auto_route and (not value.conversation or value.parent):
        raise HTTPException(422, "仅会话消息支持自动分流")
    previous_turn = ""
    if value.conversation:
        conversation = db.scalar(
            select(Record)
            .filter_by(
                org=org, kind="conversation", id=value.conversation, project=value.project, agent=value.agent
            )
            .with_for_update()
        )
        if not conversation:
            raise HTTPException(404, "会话不存在或无权访问")
        active = db.scalar(
            select(Run)
            .filter_by(org=org, conversation=value.conversation)
            .where(Run.status.not_in(TERMINAL))
            .order_by(Run.created.desc(), Run.id.desc())
            .limit(1)
        )
        if active and value.queue_turn:
            previous_turn = active.id
        elif active:
            raise HTTPException(409, "当前会话还有未结束的运行")
    agent = get(db, org, "agent", value.agent, lock=True)
    member(db, org, value.project, value.agent)
    project_connection = (
        get(db, org, "project", value.project).data.get("connection") if value.project else ""
    )
    model_id = project_connection or agent.data.get("connection")
    if not model_id:
        raise HTTPException(409, "请先为员工选择模型连接")
    connection = get(db, org, "model", model_id)
    depth = 0
    root = ""
    if value.parent:
        parent = run_for(db, org, value.parent)
        if parent.project != value.project or (not value.project and value.agent != parent.agent):
            raise HTTPException(403, "父任务不在授权范围")
        depth = parent.data.get("depth", 0) + 1
        root = parent.data.get("root") or parent.id
        max_depth = get(db, org, "project", value.project).data["max_depth"] if value.project else 3
        if depth > max_depth:
            raise HTTPException(409, "达到子任务深度上限")
    for key in value.depends:
        dependency = run_for(db, org, key)
        if dependency.project != value.project or (not value.project and dependency.agent != value.agent):
            raise HTTPException(403, "依赖不在授权范围")
    for key in value.attachments:
        get(db, org, "artifact", key, project=value.project)
    for key in value.messages:
        message = get(db, org, "message", key, project=value.project)
        if value.agent not in message.data["recipients"]:
            raise HTTPException(403, "任务员工不是该消息的接收方")
    payload = value.model_dump(exclude={"agent", "project", "parent", "conversation", "title"})
    run = Run(
        id=new_id(),
        org=org,
        agent=value.agent,
        project=value.project,
        parent=value.parent,
        conversation=value.conversation,
        title=value.title,
        data={
            **payload,
            "engine": "crewai.agent_executor/1",
            "crewai_version": "1.15.45",
            "receipt_index": {},
            "history_version": 3,
            "after_turn": previous_turn,
            "deferred_chat": bool(previous_turn),
            "depth": depth,
            "root": root,
            "connection": connection.id,
            "explicit_attachments": [] if internal else value.attachments,
            **(extra or {}),
        },
    )
    from .capabilities import snapshot

    run.data = {**run.data, "capability_snapshot": snapshot(db, run, agent)}
    from .identity import actor

    run.data = {**run.data, "created_by": parent.data.get("created_by", actor()) if value.parent else actor()}
    db.add(run)
    event(db, run, "created")
    event(db, run, "queued", delegated=internal)
    if value.conversation and not previous_turn:
        put(
            db,
            org,
            "chat",
            {"role": "user", "text": value.instruction, "run": run.id},
            project=value.project,
            agent=value.agent,
            parent=value.conversation,
        )
    return run
