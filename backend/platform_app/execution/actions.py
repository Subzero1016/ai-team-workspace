import asyncio
import time

from fastapi import HTTPException

from .. import connectors, consent
from ..access import audit, get, member
from ..capabilities import validate_call
from ..collaboration import create_run, lock_project, send
from ..db import Session, event, put, records
from ..execution_policy import configurations, deadline_for, limits_for
from ..schema import Limits, MessageInput, RunInput
from ..tools import REGISTRY
from .checkpoint import digest, scoped
from .state import VerificationRequired, update_state


def apply_action(db, run, agent, action):
    kind = action.get("action")
    if kind == "tool":
        name = action.get("tool")
        args = action.get("args")
        checked = validate_call(db, run, agent, name, args)
        started = time.monotonic()
        call_id = run.data.get("approval") or f"{run.id}:{run.data.get('calls', 0)}"
        if name.startswith("mcp."):
            service, tool = connectors.authorized(db, run, name)
            approval = get(db, run.org, "approval", call_id, parent=run.id)
            keyed = approval.data.get("replay_binding")
            if keyed and keyed != connectors.replay_binding(db, run, name, service, tool):
                raise HTTPException(409, "幂等恢复授权或远端连接已变更")
            result = asyncio.run(
                connectors.exchange(
                    service.data["url"],
                    tool,
                    args,
                    headers=connectors.headers_for(service),
                    operation_key=approval.data["operation_id"],
                    require_keyed_contract=bool(keyed),
                    **({"lookup_receipt": True} if approval.data.get("lookup_receipt") else {}),
                    expected=(
                        service.data["catalog"][tool],
                        service.data.get("metadata", {}).get(tool, {}).get("risk"),
                    ),
                )
            )
            if approval.data.get("lookup_receipt"):
                from ..db import now

                grant = get(
                    db,
                    run.org,
                    "mcp_grant",
                    name.removeprefix("mcp."),
                    project=run.project,
                    agent=run.agent,
                )
                grant.data = {**grant.data, "last_receipt_verified": now().isoformat()}
        else:
            result = REGISTRY[name](db, run, args)
        duration_ms = round((time.monotonic() - started) * 1000)
        event(
            db,
            run,
            "tool_completed",
            tool_call_id=call_id,
            tool=name,
            duration_ms=duration_ms,
            output_chars=len(result),
        )
        run.data = {
            **run.data,
            "steps": run.data.get("steps", [])
            + [{"tool": checked["name"], "resource": checked["resource"], "result": result[:16000]}],
            "pending": None,
            "approval": "",
            "reserved_grant": "",
            "private_tools": (name == "file.read" or name.startswith("mcp."))
            or run.data.get("private_tools", False),
        }
        audit(
            db,
            run.org,
            "tool.execute",
            project=run.project,
            agent=run.agent,
            target=run.id,
            tool=name,
            parameter_count=len(args),
            duration_ms=duration_ms,
            output_chars=len(result),
        )
        record_operation(db, run, action, result=result[:16000])
        update_state(db, run, "queued", tool=name)
        return
    if kind not in {"message", "delegate"} or not run.project or run.conversation:
        raise HTTPException(403, "当前运行不能发起协作动作")
    project = lock_project(db, run.org, run.project)
    permissions = member(db, run.org, run.project, run.agent, "communicate")
    if kind == "delegate" and (not permissions["delegate"] or not project.data["delegate"]):
        raise HTTPException(403, "未授权委派")
    task_type = action.get("task_type", "通用")
    if (
        kind == "delegate"
        and permissions.get("delegate_types")
        and task_type not in permissions["delegate_types"]
    ):
        raise HTTPException(403, "该成员无权委派此任务类型")
    if run.data.get("workflow_run"):
        raise HTTPException(403, "工作流节点通过已配置的连接进行交接")
    recipient = str(action.get("agent", ""))
    members = list(records(db, run.org, "member", project=run.project))
    if not any(item.agent == recipient for item in members):
        matches = [
            item.agent for item in members if get(db, run.org, "agent", item.agent).data["name"] == recipient
        ]
        if len(matches) != 1:
            raise HTTPException(422, "请选择项目内唯一的接收员工")
        recipient = matches[0]
    profile = MessageInput(
        sender=run.agent,
        recipients=[recipient],
        task=run.id,
        channel="任务协作",
        mode="委派" if kind == "delegate" else action.get("mode", "询问"),
        text=action.get("text", ""),
        attachments=action.get("attachments", []),
        nonce=f"{run.id}:{run.data['calls']}",
    )
    message = send(db, run.org, run.project, profile.model_dump(), runtime=run)
    if kind == "delegate":
        value = RunInput(
            task_type=task_type,
            title=action.get("title") or "委派任务",
            instruction=profile.text,
            project=run.project,
            agent=recipient,
            parent=run.id,
            attachments=profile.attachments,
            messages=[message.id],
            limits=Limits.model_validate(run.data["limits"]),
        )
        child = create_run(db, run.org, value, internal=True)
        run.data = {
            **run.data,
            "waiting_children": [child.id],
            "review_only": action.get("after") == "deliver",
        }
        record_operation(db, run, action, child=child.id)
        update_state(db, run, "waiting", delegated=child.id, message=message.id)
    else:
        run.data = {**run.data, "steps": run.data.get("steps", []) + [{"message": message.id}]}
        record_operation(db, run, action, result=message.id)
        update_state(db, run, "queued", message=message.id)


def record_operation(db, run, action, *, status="completed", **receipt):
    from .checkpoint import digest

    if key := run.data.get("active_operation"):
        row = scoped(db, run, "native_action", key)
        if not row or row.data["fingerprint"] != digest(action) or row.data["status"] != "pending":
            raise HTTPException(409, "操作与持久化回执不匹配")
        row.data = {**row.data, "status": status, **receipt}
        from .checkpoint import remember_receipt

        remember_receipt(
            run,
            row,
            [row.key, row.data["fingerprint"], status, row.data.get("result"), row.data.get("child")],
        )
        run.data = {**run.data, "active_operation": None}


def authorization_digest(run, action, operation, risk, expires):
    return digest([run.org, run.project, run.agent, run.id, action, operation, risk, expires])


def verify_approval(run, approval):
    data = approval.data
    expected = authorization_digest(
        run, run.data.get("pending"), run.data.get("active_operation"), data.get("risk"), data.get("expires")
    )
    if (
        data.get("request_digest") != expected
        or data["request"] != run.data.get("pending")
        or data.get("operation_id") != run.data.get("active_operation")
        or approval.project != run.project
        or approval.parent != run.id
        or approval.agent
        != (data["request"].get("sender") if data["request"].get("action") == "return_result" else run.agent)
    ):
        raise VerificationRequired("审批范围、参数或风险摘要不一致，请重新核对")


def request_approval(db, run, action, checked, context_approval=False):
    operation = action.get("tool") or action["action"]
    if not run.data.get("active_operation"):
        from .checkpoint import digest, store

        key = digest([run.id, action])
        store(
            db,
            run,
            "native_action",
            key,
            {"status": "pending", "fingerprint": digest(action), "target": operation},
        )
        run.data = {**run.data, "active_operation": key}
    if not context_approval and action["tool"].startswith("mcp."):
        conn, method = connectors.authorized(db, run, action["tool"])
        operation = conn.data["name"] + " / " + method
    if context_approval and (run.conversation or not run.project):
        raise HTTPException(403, "私人会话不能直接发起项目沟通")
    policy = (
        consent.match(db, run, action)
        if not context_approval and checked["risk"] not in ("high", "write")
        else ""
    )
    agent, project, connection, _ = configurations(db, run)
    expires = deadline_for(run, limits_for(run, agent, project, connection))
    approval = put(
        db,
        run.org,
        "approval",
        {
            "status": "approved" if policy else "pending",
            "policy": policy,
            "request": action,
            "operation_id": run.data.get("active_operation"),
            "expires": expires.isoformat(),
            "request_digest": authorization_digest(
                run,
                action,
                run.data.get("active_operation"),
                checked["risk"] if checked else "high",
                expires.isoformat(),
            ),
            "reason": "private_context" if context_approval else "tool",
            "risk": checked["risk"] if checked else "high",
        },
        project=run.project,
        agent=run.agent,
        parent=run.id,
    )
    run.data = {
        **run.data,
        "approval": approval.id,
        "pending": action,
        "operation_label": operation,
    }
    update_state(
        db,
        run,
        "queued" if policy else "approval",
        operation=operation,
        approval=approval.id,
    )


def consume_approval(db, run, agent, approval):
    verify_approval(run, approval)
    action = run.data["pending"]
    if approval.data["request"] != action:
        raise HTTPException(409, "审批内容与待执行动作不一致")
    apply_action(db, run, agent, action)
    run.data = {**run.data, "approval": "", "pending": None}
    approval.data = {**approval.data, "status": "consumed"}


def prepare_network_dispatch(db, run, agent, approval, pending):
    from .checkpoint import digest

    verify_approval(run, approval)
    name = pending["tool"]
    operation = approval.data.get("operation_id")
    ledger = scoped(db, run, "native_action", operation) if operation else None
    if not ledger or ledger.data["status"] != "pending" or ledger.data["fingerprint"] != digest(pending):
        raise VerificationRequired("操作账本与待派发请求不一致")
    replay = approval.data["status"] == "dispatching"
    binding = None
    if name.startswith("mcp."):
        validate_call(db, run, agent, name, pending["args"])
        conn, tool = connectors.authorized(db, run, name, charge=not replay)
        binding = connectors.replay_binding(db, run, name, conn, tool)
        run.data = {**run.data, "reserved_grant": name}
    if replay and (
        not binding
        or binding != approval.data.get("replay_binding")
        or approval.data.get("lookup_receipt")
        or not conn.data.get("metadata", {}).get(tool, {}).get("receipt_resource")
    ):
        raise HTTPException(409, "网络请求可能已发送，无法安全重发")
    approval.data = {
        **approval.data,
        "status": "dispatching",
        "replay_binding": binding,
        "lookup_receipt": replay,
    }
    event(
        db,
        run,
        "receipt_lookup" if replay else "network_dispatch",
        approval=approval.id,
        operation_id=operation,
    )


def pause_unconfirmed(db, run, reason):
    if approval_id := run.data.get("approval"):
        approval = get(db, run.org, "approval", approval_id, parent=run.id)
        if approval.data.get("status") == "dispatching":
            message = "外部操作结果待核实：" + str(reason)
            run.data = {
                **run.data,
                "verification_required": True,
                "error": message,
            }
            update_state(
                db,
                run,
                "paused",
                reason="external_result_unknown",
                error=message,
                operation_id=approval.data.get("operation_id"),
            )
            return True
    return False


def dispatch_network_once(key, claim, approval_id):
    from .checkpoint import live

    with Session.begin() as db:
        run = live(db, key, claim)
        if not run or run.data.get("approval") != approval_id:
            return
        agent, _, _, _ = configurations(db, run)
        approval = get(db, run.org, "approval", approval_id, parent=key)
        if approval.data["status"] != "dispatching":
            raise HTTPException(409, "网络请求已处理")
        policy = approval.data.get("policy")
        if policy and consent.match(db, run, run.data["pending"]) != policy:
            raise HTTPException(403, "工具审批授权已失效")
        try:
            consume_approval(db, run, agent, approval)
        except connectors.MCPReportedFailure:
            if approval.data.get("risk") != "read" or not run.data.get("active_operation"):
                raise
            record_operation(
                db,
                run,
                run.data["pending"],
                status="tool_error",
                result="只读工具返回失败，请根据任务选择其他方法",
            )
            approval.data = {**approval.data, "status": "consumed"}
            run.data = {**run.data, "pending": None, "approval": "", "reserved_grant": ""}
            event(db, run, "tool_failed", tool_call_id=approval_id, error_type="MCPReportedFailure")
            update_state(db, run, "queued", reason="read_tool_error")
