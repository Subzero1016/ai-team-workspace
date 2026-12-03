import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

from crewai.hooks.dispatch import HookAborted
from fastapi import HTTPException

from . import consent
from .access import audit, get
from .db import Session, event, put
from .execution.actions import (
    consume_approval,
    dispatch_network_once,
    pause_unconfirmed,
    prepare_network_dispatch,
    verify_approval,
)
from .execution.chat_routing import route_chat
from .execution.checkpoint import ENGINE, digest, live
from .execution.crewai_adapter import NativePlanIncomplete, execute_native
from .execution.native_requests import has_unresolved_receipts
from .execution.scheduler import claim_one as claim_one
from .execution.state import VerificationRequired, pause_for_review, transaction_run, update_state
from .execution_policy import configurations
from .numeric_delivery import receipt_delivery, render_sum, scalar_readings
from .release import BUILD_ID

log = logging.getLogger(__name__)


def execute(key, claim):
    revision = None
    try:
        with Session.begin() as db:
            run = live(db, key, claim)
            revision = len(run.data.get("guidance", []))
            route_conversation = run.data.get("auto_route") and not run.data.get("memory_analysis")
            run.data = {**run.data, "worker_build": BUILD_ID}
            if run.data.get("engine") != ENGINE:
                run.data = {**run.data, "error": "旧执行记录需要人工核对"}
                update_state(db, run, "paused", error=run.data["error"])
                return
            agent, _, _, _ = configurations(db, run)
            from .execution.checkpoint import verify_recorded_receipts

            if run.attempts > 1 or run.data.get("calls") or run.data.get("receipt_index"):
                verify_recorded_receipts(db, run)
            pending = run.data.get("pending")
            if pending:
                from .execution.checkpoint import verify_pending_checkpoint

                verify_pending_checkpoint(db, run)
                approval = get(db, run.org, "approval", run.data["approval"], parent=key)
                verify_approval(run, approval)
                if (
                    approval.data.get("request") != pending
                    or approval.data.get("operation_id") != run.data.get("active_operation")
                    or approval.agent != run.agent
                    or approval.project != run.project
                ):
                    raise VerificationRequired("审批内容与待执行操作不一致")
                if expires := approval.data.get("expires"):
                    from datetime import datetime

                    from .db import now

                    if datetime.fromisoformat(expires) <= now():
                        raise VerificationRequired("审批已过期，请重新核对")
                policy = approval.data.get("policy")
                if policy and consent.match(db, run, pending) != policy:
                    raise HTTPException(403, "工具审批授权已失效")
                if approval.data["status"] not in {"approved", "dispatching"}:
                    raise HTTPException(403, "工具操作未获批准")
                if pending.get("action") == "tool" and (
                    pending.get("tool") == "http.get" or pending.get("tool", "").startswith("mcp.")
                ):
                    prepare_network_dispatch(db, run, agent, approval, pending)
                    approval_id = approval.id
                    db.commit()
                    dispatch_network_once(key, claim, approval_id)
                else:
                    if approval.data["status"] != "approved":
                        raise HTTPException(409, "操作结果待核实")
                    consume_approval(db, run, agent, approval)
                return
        routing = route_chat(key, claim) if route_conversation else None
        direct_reply = routing is not None and routing.mode == "reply"
        final = routing.answer if direct_reply else execute_native(key, claim)
        with Session.begin() as db:
            run = live(db, key, claim)
            agent, _, _, _ = configurations(db, run)
            if len(run.data.get("guidance", [])) != revision:
                update_state(db, run, "queued", reason="guidance_changed")
                return
            analysis = run.data.get("memory_analysis")
            readings = scalar_readings(run) if not analysis and not run.data.get("workflow_run") else ()
            org = run.org
            if not direct_reply and not analysis and not run.data.get("workflow_run"):
                objective = (run.data.get("guidance") or [run.data["instruction"]])[-1]
                final = receipt_delivery(objective, run.data.get("steps", []), final)
            if readings:
                final = render_sum(final, readings)
            private_memory = agent.data.get("auto_memory") and agent.data.get("memory")
            if final and private_memory and agent.data.get("memory_connection") and not analysis:
                run.data = {
                    **run.data,
                    "memory_analysis": {"result": final, "model": agent.data["memory_connection"]},
                }
                update_state(db, run, "queued", step="memory_analysis")
                return
            memory_text = final
            if analysis:
                final = analysis["result"]
            if run.conversation:
                streamed = run.data.get("draft_claim") == claim
                if final and (not streamed or digest(final) != run.data.get("draft_digest")):
                    if run.data.get("draft_claim"):
                        event(db, run, "delta_reset", claim=claim, conversation=run.conversation)
                    event(db, run, "delta", text=final, claim=claim, conversation=run.conversation, offset=0)
                put(
                    db,
                    org,
                    "chat",
                    {"role": "assistant", "text": final, "run": key},
                    project=run.project,
                    agent=run.agent,
                    parent=run.conversation,
                )
            if memory_text and private_memory:
                memory = put(
                    db,
                    org,
                    "memory",
                    {
                        "text": memory_text,
                        "active": True,
                        "source": key,
                        "version": 1,
                        "analysis_model": analysis["model"] if analysis else "",
                    },
                    project=run.project,
                    agent=run.agent,
                )
                audit(
                    db,
                    org,
                    "memory.automatic_private",
                    project=run.project,
                    agent=run.agent,
                    target=memory.id,
                    source=key,
                )
            run.data = {**run.data, "result": final, "error": "", "memory_analysis": None}
            if plan := run.data.get("task_plan"):
                run.data = {**run.data, "task_plan": {**plan, "phase": "done"}}
            update_state(db, run, "success", result=final)
    except Exception as exc:
        reason = (
            str(exc.detail)
            if isinstance(exc, HTTPException)
            else str(exc)
            if isinstance(exc, (HookAborted, NativePlanIncomplete, VerificationRequired))
            else f"运行失败（{type(exc).__name__}）"
        )
        with Session.begin() as db:
            run = db.scalar(transaction_run(key, claim))
            if run:
                if pause_unconfirmed(db, run, reason):
                    return
                if has_unresolved_receipts(db, run):
                    pause_for_review(db, run, "model_result_unknown", "模型没有返回结果，点击「继续」重试。")
                    return
                if isinstance(exc, VerificationRequired) or (
                    isinstance(exc, HTTPException)
                    and exc.status_code in {403, 404}
                    and (run.attempts > 1 or run.data.get("approval"))
                ):
                    pause_for_review(db, run, "recovery_verification", reason)
                    return
                if revision is not None and len(run.data.get("guidance", [])) != revision:
                    update_state(db, run, "queued", reason="guidance_changed")
                    return
                run.data = {**run.data, "error": reason}
                update_state(db, run, "failed", error=reason, error_type=type(exc).__name__)


def tick_once():
    claimed = claim_one()
    if claimed:
        execute(*claimed)
    return bool(claimed)


def loop():
    while True:
        try:
            if not tick_once():
                time.sleep(0.6)
        except Exception:
            log.exception("Worker tick failed")
            time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    workers = int(os.getenv("WORKER_CONCURRENCY", "4"))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(loop) for _ in range(workers)]
        for future in futures:
            future.result()
