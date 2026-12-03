"""Reusable approval is bound to an exact action, arguments, project and employee."""

import hashlib
import json
from datetime import timedelta

from .db import now, put, records


def fingerprint(action):
    return hashlib.sha256(json.dumps(action, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def remember(db, run, action, scope):
    return put(
        db,
        run.org,
        "tool_consent",
        {
            "active": True,
            "tool": action["tool"],
            "fingerprint": fingerprint(action),
            "expires": (now() + timedelta(days=7)).isoformat(),
        },
        project=run.project,
        agent=run.agent,
        parent=run.id if scope == "task" else "",
    )


def match(db, run, action):
    signature = fingerprint(action)
    return next(
        (
            r.id
            for r in records(db, run.org, "tool_consent", project=run.project, agent=run.agent)
            if r.parent in ("", run.id)
            and r.data["active"]
            and r.data["expires"] > now().isoformat()
            and r.data["fingerprint"] == signature
        ),
        "",
    )
