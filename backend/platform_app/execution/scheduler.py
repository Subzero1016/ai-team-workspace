from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import case, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from ..access import get, organization, run_for
from ..collaboration import TERMINAL, send
from ..db import Record, Run, Session, event, new_id, now, put, records
from ..execution_policy import at_capacity, configurations, deadline_for, limits_for, lock_org
from ..release import BUILD_ID
from ..workflow import progress
from .state import VerificationRequired, pause_for_review, update_state


def prerequisites(db, run):
    previous = run.data.get("after_turn")
    if previous and run_for(db, run.org, previous).status not in TERMINAL:
        return False
    keys = set(run.data.get("depends", []))
    statuses = (
        db.scalars(select(Run.status).where(Run.org == run.org, Run.id.in_(keys))).all() if keys else []
    )
    if len(statuses) != len(keys):
        raise HTTPException(404, "运行不存在或无权访问")
    if any(status in TERMINAL - {"success"} for status in statuses):
        run.data = {**run.data, "error": "依赖任务未成功"}
        update_state(db, run, "failed", error="依赖任务未成功")
        return False
    children = run.data.get("waiting_children", [])
    if children:
        rows = [run_for(db, run.org, key) for key in children]
        if any(child.status not in TERMINAL for child in rows):
            return False
        for child in rows:
            reply = (
                child.data.get("result", "")[:8000]
                if child.status == "success"
                else "子任务状态：" + child.status
            )
            handoff = {
                "sender": child.agent,
                "recipients": [run.agent],
                "task": run.id,
                "channel": "任务协作",
                "mode": "完成",
                "nonce": f"result:{child.id}",
                "text": reply,
                "attachments": [
                    row.id for row in records(db, run.org, "artifact", parent=child.id, project=run.project)
                ],
            }
            if child.data.get("private_context") or child.data.get("private_tools"):
                from .actions import authorization_digest, verify_approval

                request = {"action": "return_result", "child": child.id, **handoff}
                consent_id = run.data.get("approval")
                consent = get(db, run.org, "approval", consent_id, parent=run.id) if consent_id else None
                if not consent or consent.data["request"] != request or consent.data["status"] != "approved":
                    consent = put(
                        db,
                        run.org,
                        "approval",
                        {
                            "status": "pending",
                            "request": request,
                            "reason": "private_context",
                            "risk": "high",
                            "request_digest": authorization_digest(run, request, None, "high", None),
                        },
                        project=run.project,
                        agent=child.agent,
                        parent=run.id,
                    )
                    run.data = {**run.data, "approval": consent.id, "pending": request}
                    update_state(db, run, "approval", operation="private_handoff", approval=consent.id)
                    return False
                verify_approval(run, consent)
                consent.data = {**consent.data, "status": "consumed"}
                run.data = {**run.data, "pending": None, "approval": ""}
            message = send(db, run.org, run.project, handoff)
            run.data = {**run.data, "messages": list(dict.fromkeys(run.data["messages"] + [message.id]))}
        run.data = {**run.data, "waiting_children": []}
    return all(status == "success" for status in statuses)


def claim_one():
    root_org = organization()
    cursor = None
    while True:
        with Session.begin() as db:
            lock_org(db, root_org)
            if cursor is None:
                stamp = now()
                hb = insert(Record).values(
                    id=new_id(),
                    org=root_org,
                    kind="worker_health",
                    key="poll",
                    created=stamp,
                    data={"build_id": BUILD_ID},
                )
                db.execute(
                    hb.on_conflict_do_update(
                        index_elements=[Record.org, Record.kind, Record.key],
                        set_={"created": stamp, "data": {"build_id": BUILD_ID}},
                        where=Record.created < stamp - timedelta(seconds=10),
                    )
                )
            companies = select(Record.id).filter_by(org=root_org, kind="workspace")
            query = select(Run).where(
                or_(Run.org == root_org, Run.org.in_(companies)),
                or_(
                    Run.status.in_(["queued", "waiting"]),
                    (Run.status == "running") & (Run.lease_until < now()),
                ),
            )
            priority = case(
                (Run.data["priority"].as_string() == "high", 0),
                (Run.data["priority"].as_string() == "low", 2),
                else_=1,
            )
            if cursor:
                query = query.where(tuple_(priority, Run.created, Run.id) > cursor)
            run = db.scalar(
                query.order_by(priority, Run.created, Run.id).limit(1).with_for_update(skip_locked=True)
            )
            if run is None:
                return None
            org = run.org
            key = run.id
            cursor = ({"high": 0, "low": 2}.get(run.data.get("priority"), 1), run.created, key)
            if run.status == "running":
                if run.lease_until and run.lease_until > now():
                    continue
                event(db, run, "recovered", attempt=run.attempts)
            try:
                with db.begin_nested():
                    ancestor_id = run.parent
                    while ancestor_id:
                        ancestor = run_for(db, org, ancestor_id)
                        if ancestor.status in {"paused", "cancelled", "failed"}:
                            break
                        ancestor_id = ancestor.parent
                    if ancestor_id:
                        if ancestor.status != "paused":
                            update_state(db, run, "cancelled", via=ancestor_id)
                        continue
                    if run.data.get("workflow"):
                        progress(db, run)
                        continue
                    agent, project, connection, _ = configurations(db, run)
                    limit = limits_for(run, agent, project, connection)
                    if deadline_for(run, limit) < now():
                        raise HTTPException(408, "运行超时")
                    if not prerequisites(db, run):
                        continue
                    if at_capacity(db, run, agent, project, connection):
                        continue
            except VerificationRequired as exc:
                pause_for_review(db, run, "approval_changed", str(exc))
                continue
            except HTTPException as exc:
                from .actions import pause_unconfirmed

                if pause_unconfirmed(db, run, exc.detail):
                    continue
                if exc.status_code in {403, 404} and (run.attempts or run.data.get("resumed")):
                    pause_for_review(db, run, "access_changed", str(exc.detail))
                    continue
                run.data = {**run.data, "error": exc.detail}
                update_state(db, run, "failed", error=exc.detail)
                continue
            if run.data.get("deferred_chat"):
                put(
                    db,
                    org,
                    "chat",
                    {"role": "user", "text": run.data["instruction"], "run": run.id},
                    project=run.project,
                    agent=run.agent,
                    parent=run.conversation,
                )
                run.data = {**run.data, "deferred_chat": False}
            run.status = "running"
            run.claim = new_id()
            run.lease_until = now() + timedelta(seconds=min(90, limit["timeout"]))
            run.attempts += 1
            event(db, run, "running", attempt=run.attempts, claim=run.claim)
            return run.id, run.claim
