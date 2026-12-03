import asyncio
import json
import os
from typing import Literal

from fastapi import HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import consent as tool_consent
from .access import audit, get, run_for
from .api import DB, Org, app, list_kind
from .collaboration import TERMINAL, create_run
from .db import Event, Record, Run, Session, event, now, put, view
from .identity import actor
from .schema import Limits, RunInput, WorkflowInput
from .workflow import launch, validate


@app.get("/tools")
def tools(db: DB, org: Org, include_external: bool = False, project: str = ""):
    if include_external:
        from .capabilities import builtins
        from .connectors import records_for, visible

        return [
            *builtins(),
            *(
                {
                    "id": f"mcp:{r.id}:{name}",
                    "name": name,
                    "provider_type": "mcp",
                    "connection": r.id,
                    "schema": schema,
                    **r.data.get("metadata", {}).get(name, {}),
                }
                for r in records_for(db, org)
                if visible(r, project)
                for name, schema in r.data.get("catalog", {}).items()
            ),
        ]
    from .tools import APPROVAL, TOOL_LABELS

    return [{"id": key, "label": name, "approval": key in APPROVAL} for key, name in TOOL_LABELS.items()]


def publish_run(db, row):
    db.flush()
    result = view(row)
    db.commit()
    if os.getenv("REDIS_URL"):
        try:
            from .queue import tick

            tick.apply_async(retry=False)
        except Exception:
            # The periodic poll uses the durable PostgreSQL queue.
            pass
    return result


def run_views(db, org, rows):
    rows = list(rows)
    pending = [r.data.get("approval") for r in rows if r.status == "approval"]
    risks = {}
    if pending:
        risks = dict(
            db.execute(
                select(Record.id, Record.data["risk"].as_string()).where(
                    Record.org == org, Record.kind == "approval", Record.id.in_(pending)
                )
            ).all()
        )
    results = []
    for row in rows:
        item = view(row)
        if row.status == "paused" and row.data.get("verification_required"):
            if (row.data.get("pending") or {}).get("tool", "").startswith("mcp."):
                item["verification_operation"] = row.data.get("active_operation")
        if row.status == "approval" and row.data.get("approval") in risks:
            item["approval_risk"] = risks[row.data["approval"]]
        results.append(item)
    return results



@app.get("/runs")
def runs(
    db: DB,
    org: Org,
    project: str = "",
    conversation: str = "",
    all_projects: bool = False,
    state: str = "",
    agent: str = "",
    q: str = Query("", max_length=120),
    priority: Literal["", "high", "normal", "low"] = "",
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=200),
):
    query = select(Run).filter_by(org=org)
    if q:
        query = query.where(Run.title.icontains(q, autoescape=True))
    if priority:
        from sqlalchemy import func

        query = query.where(func.coalesce(Run.data["priority"].as_string(), "normal") == priority)
    if state:
        query = query.filter_by(status=state)
    if agent:
        query = query.filter_by(agent=agent)
    if not all_projects:
        query = query.filter_by(project=project)
    if conversation:
        row = get(db, org, "conversation", conversation)
        query = query.filter_by(conversation=row.id, project=row.project, agent=row.agent)
    return run_views(
        db, org, db.scalars(query.order_by(Run.created.desc(), Run.id.desc()).offset(offset).limit(limit))
    )


@app.post("/runs")
def enqueue(value: RunInput, db: DB, org: Org):
    row = create_run(db, org, value)
    return publish_run(db, row)


class ReassignInput(BaseModel):
    agent: str


@app.post("/runs/{key}/reassign")
def reassign(key: str, value: ReassignInput, db: DB, org: Org):
    original = run_for(db, org, key, lock=True)
    if (
        original.status not in {"failed", "cancelled"}
        or not original.project
        or original.data.get("verification_required")
        or original.conversation
        or original.data.get("workflow")
        or original.parent
    ):
        raise HTTPException(409, "仅可重新分派已失败或已取消的独立项目任务")
    from .execution.native_requests import ensure_receipts

    ensure_receipts(db, original)
    if approval_id := original.data.get("approval"):
        if get(db, org, "approval", approval_id, parent=key).data.get("status") == "dispatching":
            raise HTTPException(409, "已派发的外部操作尚无确定回执")
    if original.data.get("reassigned"):
        return view(run_for(db, org, original.data["reassigned"]))
    replacement = create_run(
        db,
        org,
        RunInput(
            title=original.title,
            instruction=original.data["instruction"],
            project=original.project,
            agent=value.agent,
            priority=original.data.get("priority", "normal"),
            limits=Limits.model_validate(original.data.get("limits", {})),
            task_type=original.data.get("task_type", "通用"),
        ),
        extra={"reassigned_from": original.id},
    )
    original.data = {**original.data, "reassigned": replacement.id}
    event(db, original, "reassigned", replacement=replacement.id)
    return view(replacement)


class Guidance(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@app.post("/runs/{key}/steer")
def steer(key: str, value: Guidance, db: DB, org: Org):
    run = run_for(db, org, key, lock=True)
    if (
        run.status not in {"queued", "running", "paused"}
        or run.data.get("verification_required")
        or run.data.get("pending")
        or run.data.get("workflow")
        or run.data.get("memory_analysis")
    ):
        raise HTTPException(409, "当前步骤无法接收补充指令")
    notes = run.data.get("guidance", [])
    if len(notes) >= 12:
        raise HTTPException(422, "当前任务已达到补充指令上限")
    run.data = {**run.data, "guidance": [*notes, value.text]}
    event(db, run, "steered", revision=len(notes) + 1)
    return {"id": key, "revision": len(notes) + 1}


@app.get("/runs/{key}")
def status(key: str, db: DB, org: Org):
    return run_views(db, org, [run_for(db, org, key)])[0]


class ReviewEvidence(BaseModel):
    operation: str = Field(pattern=r"^[a-f0-9]{64}$")
    finding: Literal["confirmed_written", "confirmed_absent", "inconclusive"]
    reference: str = Field(min_length=3, max_length=512)


@app.post("/runs/{key}/verification")
def record_verification(key: str, value: ReviewEvidence, db: DB, org: Org):
    from .connectors import digest as argument_digest
    from .execution.actions import verify_approval
    from .execution.checkpoint import digest, scoped, store
    from .execution.state import VerificationRequired

    run = run_for(db, org, key, lock=True)
    pending = run.data.get("pending") or {}
    if (
        run.status != "paused"
        or not run.data.get("verification_required")
        or value.operation != run.data.get("active_operation")
        or not str(pending.get("tool", "")).startswith("mcp.")
        or not value.reference.strip()
    ):
        raise HTTPException(409, "没有匹配的 MCP 待核验操作")
    approval = get(db, org, "approval", run.data["approval"], parent=run.id)
    try:
        verify_approval(run, approval)
    except VerificationRequired as exc:
        raise HTTPException(409, str(exc)) from exc
    ledger = scoped(db, run, "native_action", value.operation)
    if (
        approval.data["status"] != "dispatching"
        or not ledger
        or ledger.data["status"] != "pending"
        or ledger.data["fingerprint"] != digest(pending)
    ):
        raise HTTPException(409, "待核验审批或操作账本不一致")
    note = {
        **value.model_dump(),
        "actor": actor(),
        "approval": approval.id,
        "tool": pending["tool"],
        "args_digest": argument_digest(pending["args"]),
        "request_digest": ledger.data["fingerprint"],
    }
    run.data = {**run.data, "verification_state": "evidence_recorded"}
    evidence_key = digest(note)
    existing = scoped(db, run, "manual_evidence", evidence_key)
    if existing:
        return view(existing)
    row = store(db, run, "manual_evidence", evidence_key, note)
    event(db, run, "manual_verification", evidence=row.id, **note)
    audit(
        db,
        org,
        "mcp.manual_verification",
        project=run.project,
        agent=run.agent,
        target=run.id,
        evidence=row.id,
        operation=value.operation,
    )
    db.commit()
    return view(row)


@app.get("/runs/{key}/verification")
def verification_history(key: str, db: DB, org: Org):
    run = run_for(db, org, key)
    return [
        view(r)
        for r in db.scalars(
            select(Record)
            .filter_by(org=org, project=run.project, agent=run.agent, parent=key)
            .where(Record.kind.in_(["manual_evidence", "mcp_resolution"]))
            .order_by(Record.created)
        )
    ]


class CloseVerification(BaseModel):
    operation: str = Field(pattern=r"^[a-f0-9]{64}$")


@app.post("/runs/{key}/verification/close")
def close_verification(key: str, value: CloseVerification, db: DB, org: Org):
    run = run_for(db, org, key, lock=True)
    return view(resolve_mcp_verification(db, run, value.operation, require_evidence=True))


def resolve_mcp_verification(db, run, op, *, require_evidence):
    from datetime import datetime

    from . import connectors
    from .execution.actions import consume_approval, verify_approval
    from .execution.checkpoint import scoped, store, verify_pending_checkpoint, verify_recorded_receipts
    from .execution.state import VerificationRequired
    from .execution_policy import configurations

    org, key = run.org, run.id
    if previous := scoped(db, run, "mcp_resolution", op):
        return previous
    if (
        run.status != "paused"
        or not run.data.get("verification_required")
        or run.claim
        or run.lease_until
        or run.data.get("active_operation") != op
    ):
        raise HTTPException(409, "当前任务没有可结案的操作")
    approval = get(db, org, "approval", run.data["approval"], parent=key)
    pending = run.data.get("pending") or {}
    if approval.data["status"] != "dispatching" or not str(pending.get("tool", "")).startswith("mcp."):
        raise HTTPException(409, "没有已派发的 MCP 操作")
    notes = list(
        db.scalars(
            select(Record)
            .filter_by(org=org, project=run.project, agent=run.agent, parent=key, kind="manual_evidence")
            .where(Record.data["operation"].as_string() == op)
        )
    )
    findings = {n.data["finding"] for n in notes}
    if "confirmed_absent" in findings:
        raise HTTPException(409, "未写入证据不能排除延迟提交；请核查冲突或取消归档")
    if require_evidence and "confirmed_written" not in findings:
        raise HTTPException(409, "请先登记已查到写入的证据")
    agent, _, _, _ = configurations(db, run)
    try:
        verify_recorded_receipts(db, run)
        verify_pending_checkpoint(db, run)
        verify_approval(run, approval)
    except VerificationRequired as exc:
        raise HTTPException(409, str(exc)) from exc
    if datetime.fromisoformat(approval.data["expires"]) <= now():
        raise HTTPException(409, "原审批已过期")
    if approval.data.get("policy") and tool_consent.match(db, run, pending) != approval.data["policy"]:
        raise HTTPException(403, "审批策略已失效")
    grant = get(
        db, org, "mcp_grant", pending["tool"].removeprefix("mcp."), agent=run.agent, project=run.project, lock=True
    )
    get(db, org, "mcp", grant.parent, lock=True)
    conn, tool = connectors.authorized(db, run, pending["tool"])
    binding = connectors.replay_binding(db, run, pending["tool"], conn, tool)
    if (
        not binding
        or binding != approval.data.get("replay_binding")
        or not conn.data.get("metadata", {}).get(tool, {}).get("receipt_resource")
    ):
        raise HTTPException(409, "原授权没有可信回执查询能力，保留暂停")
    approval.data = {**approval.data, "lookup_receipt": True}
    # This path sets lookup_receipt unconditionally and only calls resources/read.
    event(db, run, "receipt_lookup", approval=approval.id, operation_id=op, manual=True)
    consume_approval(db, run, agent, approval)
    run.data = {**run.data, "verification_required": False, "verification_state": "closed", "error": ""}
    result = store(
        db,
        run,
        "mcp_resolution",
        op,
        {
            "operation": op,
            "finding": "verified_receipt",
            "actor": actor(),
            "approval": approval.id,
            "evidence": [n.id for n in notes],
        },
    )
    event(db, run, "verification_closed", operation=op, approval=approval.id, evidence=result.id)
    audit(db, org, "mcp.verification_closed", target=key, project=run.project, agent=run.agent, operation=op)
    return result


def resume_after_verification(db, run):
    from .execution.actions import verify_approval
    from .execution.checkpoint import ENGINE, verify_pending_checkpoint, verify_recorded_receipts
    from .execution.native_requests import abandon_unconfirmed_requests
    from .execution.state import VerificationRequired
    from .execution_policy import configurations

    if run.data.get("engine") != ENGINE or run.data.get("workflow"):
        raise HTTPException(409, "当前执行记录无法恢复，请核对任务详情")
    approval_id = run.data.get("approval")
    pending = run.data.get("pending") or {}
    try:
        configurations(db, run)
        approval = get(db, run.org, "approval", approval_id, parent=run.id) if approval_id else None
        if approval and approval.data["status"] == "dispatching":
            if not pending.get("tool", "").startswith("mcp."):
                raise VerificationRequired("外部操作可能已执行，原服务没有可查询的回执")
            resolve_mcp_verification(db, run, run.data.get("active_operation"), require_evidence=False)
            return "queued"

        if pending:
            if not approval or approval.data["status"] not in {"pending", "approved"}:
                raise VerificationRequired("待执行操作没有有效审批")
            verify_approval(run, approval)

        abandon_unconfirmed_requests(db, run)
        verify_recorded_receipts(db, run)
        verify_pending_checkpoint(db, run, required=bool(pending and pending["action"] != "return_result"))
    except VerificationRequired as exc:
        raise HTTPException(409, str(exc)) from exc
    except HTTPException as exc:
        raise HTTPException(409, str(exc.detail)) from exc

    run.data = {**run.data, "verification_required": False, "verification_state": "resumed", "error": ""}
    return "approval" if approval and approval.data["status"] == "pending" else "queued"


@app.post("/runs/{key}/control/{action}")
def control(key: str, action: str, db: DB, org: Org, scope: Literal["once", "task", "week"] = "once"):
    row = run_for(db, org, key, lock=True)
    if row.data.get("engine") == "legacy" and action != "cancel":
        raise HTTPException(409, "历史执行记录仅供核对，请新建任务")
    transitions = {
        "pause": ({"queued", "running", "waiting"}, "paused"),
        "resume": ({"paused"}, "queued"),
        "cancel": ({"queued", "running", "paused", "approval", "waiting"}, "cancelled"),
        "retry": ({"failed", "cancelled"}, "queued"),
        "approve": ({"approval"}, "queued"),
        "reject": ({"approval"}, "failed"),
    }
    if action not in transitions or row.status not in transitions[action][0]:
        raise HTTPException(409, "当前状态不允许该操作")
    next_status = transitions[action][1]
    if action == "retry" and row.data.get("verification_required"):
        raise HTTPException(409, "运行结果待核实，请先核对执行记录")
    if action == "resume" and row.data.get("verification_required"):
        row.data = {**row.data, "retried_at": now().isoformat()}
        next_status = resume_after_verification(db, row)
    if action in {"approve", "reject"}:
        consent = get(db, org, "approval", row.data.get("approval", ""), parent=key)
        if action == "approve":
            from .execution.actions import verify_approval
            from .execution.state import VerificationRequired, pause_for_review

            try:
                verify_approval(row, consent)
            except VerificationRequired as exc:
                pause_for_review(db, row, "approval_changed", str(exc))
                db.commit()
                raise HTTPException(409, str(exc)) from exc
        if consent.data["status"] != "pending":
            raise HTTPException(409, "审批已处理")
        if consent.data.get("risk") in ("write", "high"):
            scope = "once"
        if action == "approve" and scope != "once":
            if consent.data["request"].get("action") != "tool":
                raise HTTPException(422, "共享与委派须逐次复核")
            tool_consent.remember(db, row, consent.data["request"], scope)
        consent.data = {
            **consent.data,
            "reviewer": actor(),
            "scope": scope,
            "status": "approved" if action == "approve" else "rejected",
        }
        event(
            db,
            row,
            "approval_decision",
            reviewer=actor(),
            decision=action,
            scope=scope,
            approval=consent.id,
            tool=consent.data["request"].get("tool"),
        )
    if action == "cancel":
        if row.data.get("verification_required"):
            row.data = {**row.data, "verification_state": "archived"}
        children = list(
            db.scalars(
                select(Run)
                .filter_by(org=org, parent=key)
                .where(Run.status.not_in(TERMINAL))
                .with_for_update()
            )
        )
        while children:
            child = children.pop()
            if child.status == "approval":
                consent = get(db, org, "approval", child.data["approval"], parent=child.id)
                consent.data = {**consent.data, "status": "cancelled"}
            child.status = "cancelled"
            child.claim = ""
            event(db, child, "cancelled", via=key)
            children.extend(
                db.scalars(
                    select(Run)
                    .filter_by(org=org, parent=child.id)
                    .where(Run.status.not_in(TERMINAL))
                    .with_for_update()
                )
            )
        if row.status == "approval":
            consent = get(db, org, "approval", row.data["approval"], parent=key)
            consent.data = {**consent.data, "status": "cancelled"}
    if action == "resume":
        row.data = {**row.data, "resumed": True}
    if action == "retry":
        from .execution.native_requests import ensure_receipts

        ensure_receipts(db, row)
        if row.data.get("approval"):
            previous = get(db, org, "approval", row.data["approval"], parent=key)
            if previous.data["status"] == "dispatching":
                raise HTTPException(409, "外部工具可能已执行，请先人工核对其结果")
        event(db, row, "retrying")
        if row.data.get("workflow"):
            raise HTTPException(409, "请重新运行工作流版本")
        if row.conversation:
            db.scalar(
                select(Record).filter_by(org=org, kind="conversation", id=row.conversation).with_for_update()
            )
            other = db.scalar(
                select(Run.id)
                .filter_by(org=org, conversation=row.conversation)
                .where(Run.id != row.id, Run.status.not_in(TERMINAL))
                .limit(1)
            )
            if other:
                raise HTTPException(409, "当前会话还有未结束的运行")
        row.attempts = 0
        row.data = {
            **row.data,
            "error": "",
            "approval": "",
            "pending": None,
            "retried_at": now().isoformat(),
        }
    row.status = next_status
    row.claim = ""
    row.lease_until = None
    event(db, row, row.status, action=action)
    audit(db, org, f"run.{action}", project=row.project, agent=row.agent, target=key)
    return publish_run(db, row)


@app.get("/tool-consents")
def consents(db: DB, org: Org):
    return [{k: v for k, v in r.items() if k != "fingerprint"} for r in list_kind(db, org, "tool_consent")]


@app.delete("/tool-consents/{key}")
def revoke_consent(key: str, db: DB, org: Org):
    row = get(db, org, "tool_consent", key)
    row.data = {**row.data, "active": False}
    audit(db, org, "tool.consent_revoked", target=key, agent=row.agent, project=row.project)
    return {"id": key}


@app.get("/runs/{key}/events")
def events(key: str, db: DB, org: Org, after: int = 0, include_deltas: bool = True):
    return event_snapshot(db, org, key, after, include_deltas)[1]


def event_snapshot(db, org, key, after, include_deltas):
    metadata = db.execute(
        select(Run.status, Run.agent, Run.data["root"].as_string()).filter_by(org=org, id=key)
    ).first()
    if metadata is None:
        raise HTTPException(404, "运行不存在或无权访问")
    status, agent, root = metadata
    query = select(Event).filter_by(run=key).where(Event.id > after)
    if not include_deltas:
        query = query.where(Event.kind != "delta")
    batch = []
    for row in db.scalars(query.order_by(Event.id).limit(300)):
        payload = {k: v for k, v in row.data.items() if k != "request"}
        timestamp = row.created.isoformat()
        batch.append(
            {
                **payload,
                "id": row.id,
                "kind": row.kind,
                "created": timestamp,
                "event_id": row.id,
                "sequence": row.id,
                "run_id": key,
                "agent_id": agent,
                "task_id": root or key,
                "payload": payload,
                "event_type": row.kind,
                "timestamp": timestamp,
            }
        )
    return status, batch


@app.get("/runs/{key}/stream")
async def stream(key: str, request: Request, org: Org, after: int = 0, include_deltas: bool = True):
    cursor = request.headers.get("last-event-id")
    if cursor and cursor.isdigit():
        after = max(after, int(cursor))

    def snapshot(cursor):
        with Session() as db:
            return event_snapshot(db, org, key, cursor, include_deltas)

    initial = await asyncio.to_thread(snapshot, after)

    async def chunks():
        nonlocal after
        state, batch = initial
        while not await request.is_disconnected():
            for item in batch:
                after = item["id"]
                yield f"id: {after}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
            if (state in TERMINAL or state in {"approval", "paused"}) and len(batch) < 300:
                return
            if not batch:
                yield ": keepalive\n\n"
            if len(batch) < 300:
                await asyncio.sleep(0.55)
            state, batch = await asyncio.to_thread(snapshot, after)

    return StreamingResponse(
        chunks(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/workflows")
def workflows(db: DB, org: Org):
    return list_kind(db, org, "workflow")


@app.get("/workflows/{key}/versions")
def versions(key: str, db: DB, org: Org):
    get(db, org, "workflow", key)
    return list_kind(db, org, "workflow_version", parent=key)


def save_workflow(db, row, value, version):
    row.data = {"name": value.name, "graph": value.model_dump(), "version": version}
    put(db, row.org, "workflow_version", row.data, parent=row.id, project=row.project)
    return view(row)


@app.post("/workflows")
def add_workflow(value: WorkflowInput, db: DB, org: Org):
    validate(db, org, value)
    row = put(db, org, "workflow", {}, project=value.project)
    return save_workflow(db, row, value, 1)


@app.put("/workflows/{key}")
def edit_workflow(key: str, value: WorkflowInput, db: DB, org: Org):
    row = db.scalar(select(Record).filter_by(org=org, kind="workflow", id=key).with_for_update())
    if not row:
        raise HTTPException(404, "工作流不存在")
    if row.project != value.project:
        raise HTTPException(403, "已保存工作流的项目范围不可改变")
    validate(db, org, value)
    return save_workflow(db, row, value, row.data["version"] + 1)


@app.post("/workflows/{key}/run")
def run_workflow(key: str, db: DB, org: Org, version: int | None = None):
    workflow = get(db, org, "workflow", key)
    if version is not None:
        version_row = db.scalar(
            select(Record)
            .filter_by(org=org, kind="workflow_version", parent=key)
            .where(Record.data["version"].as_string() == str(version))
            .order_by(Record.created, Record.id)
            .limit(1)
        )
        if not version_row:
            raise HTTPException(404, "工作流版本不存在")
        # Preserve main workflow identity while executing this immutable snapshot.
        from types import SimpleNamespace

        workflow = SimpleNamespace(id=key, data=version_row.data)
    row = launch(db, org, workflow)
    return publish_run(db, row)
