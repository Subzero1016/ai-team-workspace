"""Incremental extractive chat summaries. Source messages remain authoritative."""

import re
from datetime import datetime

from sqlalchemy import select, tuple_

from .access import get
from .db import Record, put
from .memory import recall_scope

FACT = re.compile(r"决策|决定|必须|禁止|不得|待办|约定|截止|尚未|decision|must|todo|deadline", re.I)


def advance(db, conversation):
    db.refresh(conversation, with_for_update=True)
    scope = dict(
        org=conversation.org, project=conversation.project, agent=conversation.agent, parent=conversation.id
    )
    query = select(Record).filter_by(kind="chat", **scope)
    order = tuple_(Record.created, Record.id)
    boundary = db.execute(
        query.with_only_columns(Record.created, Record.id)
        .order_by(Record.created.desc(), Record.id.desc())
        .offset(23)
        .limit(1)
    ).first()
    cursor = conversation.data.get("summary_cursor")
    if not boundary:
        return
    older = query.where(order < tuple(boundary))
    if cursor:
        older = older.where(order > (datetime.fromisoformat(cursor[0]), cursor[1]))
    rows = db.scalars(older.order_by(Record.created, Record.id)).all()

    if not rows:
        return
    tail = db.scalar(
        select(Record)
        .filter_by(kind="chat_summary", **scope)
        .where(Record.data["category"].as_string() == "summary")
        .order_by(Record.created.desc(), Record.id.desc())
        .limit(1)
    )
    if tail and (tail.data.get("edited") or not tail.data["active"] or tail.data["pinned"]):
        tail = None

    def save(batch, kind, text):
        last = batch[-1]
        return put(
            db,
            conversation.org,
            "chat_summary",
            {
                "text": text,
                "category": kind,
                "version": 1,
                "active": True,
                "pinned": False,
                "sources": [r.id for r in batch],
                "start": batch[0].created.isoformat(),
                "end": last.created.isoformat(),
            },
            key=f"{conversation.id}:{kind}:{last.id}",
            project=conversation.project,
            agent=conversation.agent,
            parent=conversation.id,
        )

    def append_summary(batch):
        nonlocal tail
        if tail:
            room = 20 - len(tail.data["sources"])
            part, batch = batch[:room], batch[room:]
            if part:
                tail.data = {
                    **tail.data,
                    "text": tail.data["text"] + "\n" + "\n".join(r.data["text"][:78] for r in part),
                    "end": part[-1].created.isoformat(),
                    "sources": [*tail.data["sources"], *(r.id for r in part)],
                    "version": tail.data["version"] + 1,
                }
        if batch:
            tail = save(batch, "summary", "\n".join(r.data["text"][:78] for r in batch))

    for i in range(0, len(rows), 20):
        ordinary = []
        for row in rows[i : i + 20]:
            raw = row.data["text"]
            facts = [s.strip()[:320] for s in re.split(r"[。！？\n;；]", raw) if FACT.search(s)]
            if facts:
                save([row], "decision", "。".join(facts[:3]))
            else:
                ordinary.append(row)
        if ordinary:
            append_summary(ordinary)
    conversation.data = {
        **conversation.data,
        "summary_cursor": [rows[-1].created.isoformat(), rows[-1].id],
        "summarized_count": conversation.data.get("summarized_count", 0) + len(rows),
    }
    db.flush()


def recall_history(db, run, query):
    conversation = get(db, run.org, "conversation", run.conversation, project=run.project, agent=run.agent)
    advance(db, conversation)
    matches = recall_scope(db, run.org, run.project, run.agent, query, conversation=conversation.id)
    return [
        {
            "id": r.id,
            "version": r.data["version"],
            "category": r.data["category"],
            "sources": r.data["sources"][:2],
            "excerpt": r.data["text"][:240],
        }
        for r in matches[:3]
    ]
