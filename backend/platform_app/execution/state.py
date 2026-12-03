from sqlalchemy import select

from ..db import Record, Run, event


class VerificationRequired(RuntimeError):
    """Execution evidence can no longer authorize another dispatch."""


def pause_for_review(db, run, reason, message, **details):
    run.data = {**run.data, "verification_required": True, "error": message}
    update_state(db, run, "paused", reason=reason, error=message, **details)


def transaction_run(key, claim):
    query = select(Run).filter_by(id=key, status="running", claim=claim).with_for_update()
    return query


def update_state(db, run, status, **details):
    run.status = status
    run.claim = ""
    run.lease_until = None
    if status == "failed":
        for mid in sorted(set(run.data.get("messages", []))):
            message = db.scalar(
                select(Record)
                .filter_by(org=run.org, kind="message", project=run.project, id=mid)
                .with_for_update()
            )
            if message and message.data["delivery"].get(run.agent) == "unread":
                message.data = {**message.data, "delivery": {**message.data["delivery"], run.agent: "failed"}}
    event(db, run, status, **details)
