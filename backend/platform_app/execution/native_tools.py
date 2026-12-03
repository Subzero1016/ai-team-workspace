"""Crew tool proxies can propose reviewed MCP operations; only the worker dispatches them."""

from crewai.hooks.dispatch import HookAborted
from crewai.tools import BaseTool
from fastapi import HTTPException
from pydantic import BaseModel, Field, PrivateAttr

from ..db import Session
from ..execution_policy import configurations
from .state import VerificationRequired


class Arguments(BaseModel):
    arguments: dict = Field(description="符合该 MCP 工具已登记 Schema 的参数对象")


class GovernedTool(BaseTool):
    args_schema: type[BaseModel] = Arguments
    _llm = PrivateAttr()
    _target = PrivateAttr()

    def bind(self, llm, target):
        self._llm = llm
        self._target = target
        return self

    def _run(self, arguments):
        try:
            return self._propose(arguments)
        except VerificationRequired as exc:
            self._llm._review = True
            self._llm._fault = str(exc)
            raise HookAborted(str(exc)) from exc
        except HTTPException as exc:
            self._llm._fault = str(exc.detail)
            raise HookAborted(self._llm._fault) from exc

    def _propose(self, arguments):
        from ..capabilities import validate_call
        from ..tools import APPROVAL
        from .actions import apply_action, request_approval
        from .checkpoint import STEP, digest, live, scoped, store

        llm = self._llm
        with Session.begin() as db:
            run = live(db, llm.run_id, llm.claim_id)
            llm.guard(db, run)
            agent, _, _, _ = configurations(db, run)
            if self._target in {"message", "delegate"}:
                if (
                    self._target == "delegate"
                    and llm._assignment
                    and (arguments.get("agent"), arguments.get("text")) != llm._assignment
                ):
                    raise HTTPException(422, "委派接收方或任务正文偏离用户指定内容")
                action = {**arguments, "action": self._target}
                checked = None
            else:
                checked = validate_call(db, run, agent, self._target, arguments)
                action = {"action": "tool", "tool": self._target, "args": arguments}
            # The same external write in a run may never be repeated by SDK retries or replanning.
            key = (
                digest([run.id, action])
                if not checked or checked["risk"] not in {"read", "low"}
                else llm.operation(["tool", action])
            )
            receipt = scoped(db, run, "native_action", key)
            if receipt:
                if receipt.data["status"] == "tool_error":
                    raise ValueError(receipt.data["result"])
                if receipt.data["status"] != "completed":
                    raise HookAborted("工具操作正在等待审批或核对")
                if lane := STEP.get():
                    seen = receipt.data.get("consumed_by_steps", [])
                    original_step = receipt.data.get("origin_step")
                    if (
                        checked
                        and checked["risk"] not in {"read", "low"}
                        and original_step
                        and lane[2] != original_step
                    ):
                        raise VerificationRequired("另一执行步骤已完成相同写操作，须人工核对")
                    if lane[2] not in seen:
                        receipt.data = {**receipt.data, "consumed_by_steps": [*seen, lane[2]]}
                if child := receipt.data.get("child"):
                    from ..collaboration import confirmed_handoff

                    return confirmed_handoff(db, run, child)
                if "result" not in receipt.data:
                    raise VerificationRequired("工具已执行但缺少结果回执，请人工核对")
                return receipt.data["result"]
            if self.name in llm.tool_order:
                position = llm.tool_order.index(self.name)
                earlier = [llm._wire[name]["id"] for name in llm.tool_order[:position]]
                observed = {step.get("tool") for step in run.data.get("steps", []) if "result" in step}
                if not set(earlier).issubset(observed):
                    raise HookAborted("前序工具尚未返回，不能越过用户指定的执行顺序")
            store(
                db,
                run,
                "native_action",
                key,
                {
                    "status": "pending",
                    "fingerprint": digest(action),
                    "target": self._target,
                    "origin_step": lane[2] if (lane := STEP.get()) else None,
                },
            )
            run.data = {**run.data, "active_operation": key}
            if (checked and (self._target in APPROVAL or self._target.startswith("mcp."))) or (
                not checked and run.data.get("private_context")
            ):
                request_approval(db, run, action, checked, context_approval=checked is None)
            else:
                apply_action(db, run, agent, action)
        raise HookAborted("平台已持久化操作，释放本次 Worker 租约")
