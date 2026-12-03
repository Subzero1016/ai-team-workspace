import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, UniqueConstraint, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()
DATA = Path(os.environ.get("DATA_DIR", ".data")).resolve()
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://workspace:workspace@127.0.0.1:55432/workspace")


def now():
    return datetime.now(UTC)


def new_id():
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Record(Base):
    """Business envelopes share scope indexes. Payload schemas are validated at service boundaries."""

    __tablename__ = "records"
    __table_args__ = (
        Index("ix_record_scope", "org", "kind", "project", "agent"),
        UniqueConstraint("org", "kind", "key"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(32))
    org: Mapped[str] = mapped_column(String(64))
    project: Mapped[str] = mapped_column(String(32), default="")
    agent: Mapped[str] = mapped_column(String(32), default="")
    parent: Mapped[str] = mapped_column(String(32), default="", index=True)
    key: Mapped[str | None] = mapped_column(String(120))
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    data: Mapped[dict] = mapped_column(JSON)


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (Index("ix_run_queue", "status", "created"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    org: Mapped[str] = mapped_column(String(64), index=True)
    project: Mapped[str] = mapped_column(String(32), default="")
    agent: Mapped[str] = mapped_column(String(32))
    conversation: Mapped[str] = mapped_column(String(32), default="")
    parent: Mapped[str] = mapped_column(String(32), default="", index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim: Mapped[str] = mapped_column(String(32), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSON)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run: Mapped[str] = mapped_column(String(32), index=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    kind: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_size=10, max_overflow=20)
Session = sessionmaker(engine, expire_on_commit=False)


def records(db, org, kind, **scope):
    return db.scalars(
        select(Record).filter_by(org=org, kind=kind, **scope).order_by(Record.created, Record.id)
    )


def put(db, org, kind, data, **scope):
    row = Record(id=new_id(), org=org, kind=kind, data=data, created=now(), **scope)
    db.add(row)
    return row


def event(db, execution, kind, **data):
    if isinstance(execution, Run) and kind != "delta":
        state = execution.data.get("task_plan") or {}
        if state:
            data.setdefault("phase", state["phase"])
            data.setdefault("version", state["plan_version"])
        elif execution.data.get("execution_mode") == "direct":
            data.setdefault("phase", "direct")
    db.add(Event(run=execution if isinstance(execution, str) else execution.id, kind=kind, data=data))


PRIVATE_FIELDS = {
    "secret", "embedding_secret", "receipt_index", "checkpoint_index", "planning_config",
    "capability_snapshot", "offered_tools", "tool_handles", "reserved_grant", "draft_claim",
    "draft_digest", "active_operation", "receipt", "lease", "plan_request", "plan_effects", "chat_routing",
}


def argument_summary(value):
    if isinstance(value, str):
        return f"文本 · {len(value)} 字符"
    if isinstance(value, list):
        return f"列表 · {len(value)} 项"
    if isinstance(value, dict):
        return f"对象 · {len(value)} 项"
    return "单值"


def view(row):
    fields = ("id", "project", "agent", "parent", "created")
    if isinstance(row, Run):
        fields += ("status", "title", "conversation", "attempts")
    result = {key: getattr(row, key) for key in fields}
    result.update((key, value) for key, value in row.data.items() if key not in PRIVATE_FIELDS)
    if isinstance(row, Run):
        if result.get("engine") != "legacy":
            result.pop("execution_mode", None)
        pending = result.get("pending")
        if isinstance(pending, dict) and pending.get("action") == "tool":
            args = pending["args"] if isinstance(pending.get("args"), dict) else {}
            result["pending"] = {
                "action": "tool",
                "tool": pending.get("tool"),
                "argument_summary": {name: argument_summary(value) for name, value in args.items()},
                "argument_names": sorted(args),
            }
    return result
