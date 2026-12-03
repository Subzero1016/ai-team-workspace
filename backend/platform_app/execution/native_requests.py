"""Reserve each native executor request independently of the SDK and its callbacks."""

import hashlib
import json
import time

from fastapi import HTTPException
from sqlalchemy import select

from ..access import encrypt
from ..db import Record, Run, Session, event, now
from ..execution_policy import configurations, deadline_for, limits_for, reserve
from .state import transaction_run


def unresolved_requests(run):
    return select(Record).where(
        Record.org == run.org,
        Record.project == run.project,
        Record.agent == run.agent,
        Record.kind == "usage",
        Record.data["run"].as_string() == run.id,
        Record.data["engine"].as_string() == "crewai.agent_executor",
        Record.data["status"].as_string().in_(["reserved", "unknown"]),
    )


def has_unresolved_receipts(db, run, *, current_claim=None):
    unresolved = unresolved_requests(run).with_only_columns(Record.id)
    if current_claim:
        unresolved = unresolved.where(
            (Record.data["status"].as_string() == "unknown")
            | Record.data["lease"].as_string().is_distinct_from(current_claim)
        )
    return db.scalar(unresolved.limit(1)) is not None


def ensure_receipts(db, run, *, current_claim=None):
    if has_unresolved_receipts(db, run, current_claim=current_claim):
        raise HTTPException(409, "模型请求缺少确定回执，请人工核对")


def abandon_unconfirmed_requests(db, run):
    # A fresh model request can regenerate text. Keep the earlier attempt's
    # reservation in the budget and release only its replay key.
    for row in db.scalars(unresolved_requests(run).with_for_update()):
        row.key = None
        row.data = {**row.data, "status": "abandoned"}
        event(db, run, "model_request_abandoned", request_id=row.id)


def reserve_request(run_id, claim, tokens, window, output, phase, *, operation=None, guard=None, retry=False):
    with Session.begin() as db:
        run = db.scalar(transaction_run(run_id, claim))
        if not run or not run.lease_until or run.lease_until <= now():
            raise HTTPException(409, "任务暂停、已取消或租约失效")
        if guard:
            guard(db, run)
        ensure_receipts(db, run, current_claim=claim if operation else None)
        if operation:
            previous = db.scalar(
                select(Record)
                .filter_by(org=run.org, project=run.project, agent=run.agent, kind="usage", key=operation)
                .where(Record.data["run"].as_string() == run.id)
            )
            if previous:
                if previous.data.get("status") != "completed" or not previous.data.get("receipt"):
                    raise HTTPException(409, "模型请求缺少确定回执，请人工核对")
                return previous.data["receipt"]
        agent, project, connection, _ = configurations(db, run)
        remaining = (deadline_for(run, limits_for(run, agent, project, connection)) - now()).total_seconds()
        if remaining <= 0:
            raise HTTPException(409, "任务超时")
        config = connection.data
        cap = min(config["output_reserve"], output, min(config["context_window"], window) - tokens - 16)
        if cap < 64:
            raise HTTPException(422, "当前模型上下文窗口无法容纳此原生步骤和最小输出预留")
        request_id, cap, price_in, price_out = reserve(db, run, agent, project, connection, tokens, cap)
        row = db.get(Record, request_id)
        row.key = operation
        row.data = {
            **row.data,
            "lease": claim,
            "engine": "crewai.agent_executor",
            "phase": phase,
            "version": (run.data.get("task_plan") or {}).get("plan_version") or None,
            "version_state": "bound" if (run.data.get("task_plan") or {}).get("plan_version") else "pending",
            "reserved_input": tokens,
            "reserved_output": cap,
            "retry": retry,
            "request_id": request_id,
            "provider_usage": False,
        }
        pricing = {"cached_input_price": config.get("cached_input_price")}
        return request_id, cap, min(remaining, 30), pricing, price_in, price_out


def verified_usage(raw):
    if not isinstance(raw, dict):
        return None, "missing_usage"
    prompt, output = raw.get("prompt_tokens"), raw.get("completion_tokens")
    details = raw.get("prompt_tokens_details")
    if details is not None and not isinstance(details, dict):
        return None, "invalid_cache_details"
    cached = (details or {}).get("cached_tokens", 0)
    # PostgreSQL's existing integer budget expressions must represent the sum too.
    if any(type(n) is not int or not 0 <= n <= 1_000_000_000 for n in (prompt, output, cached)):
        return None, "invalid_token_count"
    if cached > prompt:
        return None, "cache_exceeds_input"
    return (prompt, output, cached), None


def finish_request(run_id, reservation, started, response=None, *, receipt=None, error_type=None):
    request_id, _, _, config, price_in, price_out = reservation
    with Session.begin() as db:
        owner = db.get(Run, run_id, with_for_update=True)
        row = db.get(Record, request_id, with_for_update=True)
        counts, diagnostic = verified_usage(response.get("usage") if isinstance(response, dict) else None)
        signature = hashlib.sha256(
            json.dumps(
                [counts, diagnostic, response is None, receipt, error_type], ensure_ascii=False
            ).encode()
        ).hexdigest()
        if not row or row.data["run"] != run_id:
            raise ValueError("请求回执与预留记录不匹配")
        if row.data["status"] == "abandoned":
            return
        if row.data.get("settlement_digest") == signature:
            return
        if row.data["status"] != "reserved":
            raise ValueError("请求回执与预留记录不匹配")
        row.data = {
            **row.data,
            "settlement_digest": signature,
            "usage_state": "known" if counts is not None else "unknown",
            "usage_diagnostic": diagnostic,
        }
        elapsed = round((time.monotonic() - started) * 1000)
        if error_type:
            row.data = {**row.data, "error_type": error_type}
        if response is None:
            row.data = {**row.data, "status": "unknown", "milliseconds": elapsed, "provider_usage": False}
        else:
            row.data = {
                **row.data,
                "status": "completed",
                "milliseconds": elapsed,
                "usage_diagnostic": diagnostic,
            }
            if counts is not None:
                input_tokens, output_tokens, cached = counts
                cached_tokens = (
                    cached
                    if (response["usage"].get("prompt_tokens_details") or {}).get("cached_tokens") is not None
                    else None
                )
                cache_price = config.get("cached_input_price")
                discount = (price_in - cache_price / 1_000_000) * cached if cache_price is not None else 0
                row.data = {
                    **row.data,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "cached_tokens": cached_tokens,
                    "provider_usage": True,
                    "cost": input_tokens * price_in + output_tokens * price_out - discount,
                }
        public = {k: v for k, v in row.data.items() if k not in {"lease", "receipt", "settlement_digest"}}
        if receipt is not None:
            from .checkpoint import remember_receipt

            row.data = {**row.data, "receipt": encrypt(receipt)}
            remember_receipt(owner, row, [row.key, row.data["receipt"]])
        event(db, run_id, "usage", **public)
