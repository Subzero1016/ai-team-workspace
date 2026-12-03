"""CrewAI 1.15.45 adapter for durable, quiescent AgentExecutor Flow boundaries."""

import hashlib
import json
from contextvars import ContextVar
from functools import lru_cache
from importlib.metadata import version
from inspect import Parameter, signature

from crewai.agents.agent_executor import AgentExecutor, AgentExecutorState
from crewai.flow.flow import listen, or_, router, start
from crewai.hooks.dispatch import HookAborted
from sqlalchemy import select

from ..access import decrypt, encrypt
from ..db import Record, Session, event, now, put
from ..execution_policy import configurations, deadline_for, limits_for
from .state import VerificationRequired, transaction_run

ENGINE = "crewai.agent_executor/1"
SDK = "1.15.45"
FIELDS = {"plan", "plan_ready", "todos", "replan_count", "last_replan_reason", "observations"}


@lru_cache(maxsize=1)
def verify_sdk():
    # CrewAI exposes no public hook around an individual durable todo boundary.
    expected = {
        "_observe_completed_step": (
            "completed_step",
            "result",
            "all_completed",
            "remaining_todos",
            "step_success",
        ),
        "_create_todos_from_plan": ("steps",),
        "_trigger_replan": ("reason",),
        "_ensure_step_executor": (),
    }
    if version("crewai") != SDK:
        raise VerificationRequired(f"CrewAI 适配器需要 {SDK}，实际安装 {version('crewai')}")
    for name, args in expected.items():
        method = getattr(AgentExecutor, name, None)
        if method is None or tuple(signature(method).parameters) != ("self", *args):
            raise VerificationRequired(f"CrewAI 私有接口签名不兼容：{name}")
    observer = signature(AgentExecutor._observe_completed_step).parameters
    if any(observer[k].kind != Parameter.KEYWORD_ONLY for k in expected["_observe_completed_step"]):
        raise VerificationRequired("CrewAI 观察回调参数不兼容")
    routers = {k for k, v in vars(AgentExecutor).items() if isinstance(v, FlowMethod)}
    if not {"generate_plan", "get_ready_todos_method"} <= routers or routers - vars(DurableExecutor).keys():
        raise VerificationRequired("CrewAI Flow 路由注册不兼容")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def live(db, key, claim):
    run = db.scalar(transaction_run(key, claim))
    if not run or not run.lease_until or run.lease_until <= now():
        raise HookAborted("任务暂停、已取消或租约失效")
    agent, project, connection, _ = configurations(db, run)
    if deadline_for(run, limits_for(run, agent, project, connection)) <= now():
        raise HookAborted("任务已超时")
    return run


def scoped(db, run, kind, key):
    return db.scalar(
        select(Record).filter_by(
            org=run.org, project=run.project, agent=run.agent, parent=run.id, kind=kind, key=key
        )
    )


def store(db, run, kind, key, data):
    return put(db, run.org, kind, data, key=key, parent=run.id, project=run.project, agent=run.agent)


def receipt_manifest(db, run):
    usage = (
        select(Record)
        .filter_by(org=run.org, project=run.project, agent=run.agent, kind="usage")
        .where(
            Record.data["run"].as_string() == run.id,
            Record.data["engine"].as_string() == "crewai.agent_executor",
            Record.data["status"].as_string() == "completed",
        )
    )
    actions = (
        select(Record)
        .filter_by(org=run.org, project=run.project, agent=run.agent, parent=run.id, kind="native_action")
        .where(Record.data["status"].as_string().in_(["completed", "tool_error"]))
    )
    manifest = {}
    for row in db.scalars(usage):
        if not row.key or not row.data.get("receipt"):
            raise VerificationRequired("模型回执缺失，请人工核对")
        manifest[row.id] = digest([row.key, row.data["receipt"]])
    for row in db.scalars(actions):
        if not ("result" in row.data or row.data.get("child")):
            raise VerificationRequired("工具结果回执缺失，请人工核对")
        manifest[row.id] = digest(
            [
                row.key,
                row.data.get("fingerprint"),
                row.data["status"],
                row.data.get("result"),
                row.data.get("child"),
            ]
        )
    return manifest


def verify_recorded_receipts(db, run):
    from .native_requests import ensure_receipts

    ensure_receipts(db, run)
    evidence = run.data.get("receipt_index", {})
    current = receipt_manifest(db, run)
    if "receipt_index" in run.data and current != evidence:
        raise VerificationRequired("运行账本缺少已登记的模型或工具回执")


def remember_receipt(run, row, fields):
    index = {**run.data.get("receipt_index", {}), row.id: digest(fields)}
    run.data = {**run.data, "receipt_index": index}


def checked_state(db, run, row, expected_identity, segment):
    try:
        payload = json.loads(decrypt(row.data["sealed"]))
        format_version = payload.get("format_version", 1)
        if type(format_version) is not int or format_version not in (1, 2):
            raise VerificationRequired("不支持的原生检查点格式版本")
        state = payload["state"]
        if payload["identity"] != expected_identity or digest(state) != row.data["epoch"]:
            raise VerificationRequired("检查点摘要、范围或规划配置不匹配")
        index = run.data.get("checkpoint_index", {}).get(row.key)
        if index != [row.id, row.data["epoch"]] or "receipts" not in payload:
            raise VerificationRequired("检查点版本或账本索引待核实")
        current = receipt_manifest(db, run)
        if any(current.get(key) != value for key, value in payload["receipts"].items()):
            raise VerificationRequired("检查点引用的模型或工具回执不一致")
        restored = AgentExecutorState.model_validate(state)
        if segment == "task" and run.data.get("checkpoint_id") == row.id:
            plan = run.data.get("task_plan") or {}
            completed = {s["id"]: s["result"] for s in plan.get("steps", []) if s["status"] == "completed"}
            accepted = {str(s.step_number): s.result for s in restored.todos.items if s.status == "completed"}
            if completed != accepted:
                raise VerificationRequired("任务已完成步骤与原生检查点不一致")
        return restored
    except VerificationRequired:
        raise
    except Exception as exc:
        raise VerificationRequired("检查点无法解密或结构不完整") from exc


def verify_pending_checkpoint(db, run, *, required=True):
    from .gateway import context

    verify_sdk()
    revision = len(run.data.get("guidance", []))
    segment = "memory" if run.data.get("memory_analysis") else "task"
    key = run.id + ":" + segment + (":" + str(revision) if revision else "")
    row = scoped(db, run, "native_checkpoint", key)
    if not row and not required and key not in run.data.get("checkpoint_index", {}):
        return
    if not row or row.id != run.data.get("checkpoint_id"):
        raise VerificationRequired("原生检查点缺失或与登记记录不一致")
    scope = context(db, run)[2]
    checked_state(
        db,
        run,
        row,
        [
            run.id,
            run.org,
            run.project,
            run.agent,
            scope,
            run.data["connection"],
            ENGINE,
            SDK,
            run.data.get("planning_config"),
        ],
        segment,
    )


def bind(executor):
    llm = executor.llm
    return llm.run_id, llm.claim_id


def identity(executor, run):
    return [
        run.id,
        run.org,
        run.project,
        run.agent,
        executor.llm.scope_digest,
        run.data["connection"],
        ENGINE,
        SDK,
        executor.agent.planning_config.model_dump(mode="json"),
    ]


STEP = ContextVar("native_step", default=None)


class ScopedStep:
    def __init__(self, executor):
        self.executor = executor

    def execute(self, todo, context, max_step_iterations, step_timeout):
        llm = self.executor.llm
        with Session.begin() as db:
            run = live(db, llm.run_id, llm.claim_id)
            if llm.segment == "task" and (plan := run.data.get("task_plan")):
                steps = [
                    {**s, "status": "running"} if s["id"] == str(todo.step_number) else s
                    for s in plan["steps"]
                ]
                run.data = {
                    **run.data,
                    "task_plan": {**plan, "active_step_id": str(todo.step_number), "steps": steps},
                }
            event(db, run, "native_step_started", step=todo.step_number)
        if todo.tool_to_use in llm._read_tools:
            # For an explicitly planned read, let the SDK return its tool result to
            # the observer directly, without a second inference paraphrasing it.
            max_step_iterations = 1
        token = STEP.set((todo.step_number, todo.tool_to_use, todo.id))
        try:
            return self.executor.execute(todo, context, max_step_iterations, step_timeout)
        finally:
            STEP.reset(token)


class DurableExecutor(AgentExecutor):
    def _observe_completed_step(self, *args, **kwargs):
        from .compact import OBSERVATION

        token = OBSERVATION.set(kwargs["result"])
        try:
            observation = super()._observe_completed_step(*args, **kwargs)
        finally:
            OBSERVATION.reset(token)
        todo = kwargs.get("completed_step") or args[0]
        if not str(kwargs["result"] or "").strip():
            observation = observation.model_copy(
                update={
                    "step_completed_successfully": False,
                    "needs_full_replan": True,
                    "remaining_plan_still_valid": False,
                    "replan_reason": "步骤未交付结果",
                }
            )
        with Session.begin() as db:
            run = live(db, *bind(self))
            self.llm.check()
            event(
                db,
                run,
                "native_observation",
                step=todo.step_number,
                succeeded=observation.step_completed_successfully,
                replan=observation.needs_full_replan,
            )
        return observation

    def _create_todos_from_plan(self, steps):
        if self.llm.ordered_steps:
            # Keep the model's steps and existing edges. Ordered requests also
            # require each step to wait for its predecessor.
            steps = [
                step.model_copy(
                    update={"depends_on": list(dict.fromkeys([*step.depends_on, steps[i - 1].step_number]))}
                )
                if i and steps[i - 1].step_number != step.step_number
                else step
                for i, step in enumerate(steps)
            ]
        super()._create_todos_from_plan(steps)

    def _trigger_replan(self, reason):
        # CrewAI retains completed/failed todos, but accepts fresh plans numbered
        # from one. Keep their local dependency graph and allocate fresh numbers.
        retained = {todo.id for todo in self.state.todos.items if todo.status != "pending"}
        super()._trigger_replan(reason)
        if not self.state.plan_ready:
            raise HookAborted("重规划未产生可执行计划")
        used = {todo.step_number for todo in self.state.todos.items if todo.id in retained}
        new = [todo for todo in self.state.todos.items if todo.id not in retained]
        if any(todo.step_number in used for todo in new):
            start = max(used) + 1
            numbers = {todo.step_number: start + i for i, todo in enumerate(new)}
            for todo in new:
                todo.depends_on = [numbers.get(ref, ref) for ref in todo.depends_on]
                todo.step_number = numbers[todo.step_number]

    def _ensure_step_executor(self):
        return ScopedStep(super()._ensure_step_executor())

    @start()
    def generate_plan(self):
        needs_replan = False
        with Session.begin() as db:
            run = live(db, *bind(self))
            if run.data.get("engine") != ENGINE:
                raise VerificationRequired("执行引擎版本不兼容")
            row = scoped(db, run, "native_checkpoint", self.llm.checkpoint_key(self.llm.revision))
            if not row and self.llm.checkpoint_key(self.llm.revision) in run.data.get("checkpoint_index", {}):
                raise VerificationRequired("已登记的检查点缺失")
            if not row and self.llm.revision and self.llm.segment == "task":
                for old_revision in reversed(range(self.llm.revision)):
                    old = scoped(db, run, "native_checkpoint", self.llm.checkpoint_key(old_revision))
                    if not old and self.llm.checkpoint_key(old_revision) in run.data.get(
                        "checkpoint_index", {}
                    ):
                        raise VerificationRequired("此前修订的原生检查点缺失")
                    if old:
                        candidate = checked_state(db, run, old, identity(self, run), self.llm.segment)
                        if candidate.todos.get_completed_todos():
                            row = old
                            needs_replan = True
                        break
            if row:
                restored = checked_state(db, run, row, identity(self, run), self.llm.segment)
                for field in FIELDS:
                    setattr(self.state, field, getattr(restored, field))
                event(db, run, "checkpoint_restored", completed=len(restored.todos.get_completed_todos()))
                if not needs_replan:
                    return
        if needs_replan:
            if self.state.replan_count >= self.agent.planning_config.max_replans:
                raise HookAborted("原生计划已达到重规划上限")
            self.state.last_replan_reason = "用户已补充任务要求，请保留已完成步骤并重新规划剩余任务"
            super().handle_replan_now()
        else:
            super().generate_plan()
        if not self.state.plan_ready or not self.state.todos.items:
            raise HookAborted("模型未返回可执行的原生计划")

    @router("has_todos")
    def get_ready_todos_method(self):
        if (
            not self.state.todos.get_ready_todos()
            and not self.state.todos.is_complete
            and (self.state.replan_count >= self.agent.planning_config.max_replans)
        ):
            raise HookAborted("原生重规划次数已用尽，仍存在无法启动的依赖步骤")
        self.save_boundary()
        return super().get_ready_todos_method()

    @listen(or_("all_todos_complete", "agent_finished", "tool_result_is_final", "native_finished"))
    def finalize(self):
        # Completed plans can route directly here without another ready-todo check.
        if self.state.todos.items and self.state.todos.is_complete:
            self.save_boundary()
        return super().finalize()

    def save_boundary(self):
        state = self.state.model_dump(mode="json", include=FIELDS)
        epoch = digest(state)
        with Session.begin() as db:
            run = live(db, *bind(self))
            row = scoped(db, run, "native_checkpoint", self.llm.checkpoint_key(self.llm.revision))
            if not row or row.data["epoch"] != epoch:
                data = {
                    "epoch": epoch,
                    "sealed": encrypt(
                        json.dumps(
                            {
                                "format_version": 2,
                                "identity": identity(self, run),
                                "state": state,
                                "receipts": receipt_manifest(db, run),
                            },
                            ensure_ascii=False,
                        )
                    ),
                }
                if row:
                    row.data = data
                else:
                    row = store(
                        db, run, "native_checkpoint", self.llm.checkpoint_key(self.llm.revision), data
                    )
                    db.flush()
                index = {**run.data.get("checkpoint_index", {}), row.key: [row.id, epoch]}
                run.data = {
                    **run.data,
                    "checkpoint_index": index,
                    "checkpoint_id": row.id,
                    "crewai_version": SDK,
                    "planning_config": self.agent.planning_config.model_dump(mode="json"),
                }
                plan = {
                    "phase": "executing",
                    "plan_version": self.state.replan_count + 1,
                    "replan_count": self.state.replan_count,
                    "reason": self.state.last_replan_reason,
                    "steps": [
                        {
                            "id": str(s.step_number),
                            "description": s.description,
                            "depends_on": s.depends_on,
                            "status": s.status,
                            "result": s.result,
                        }
                        for s in self.state.todos.items
                    ],
                }
                before = run.data.get("task_plan") or {}
                if self.llm.segment == "task":
                    run.data = {**run.data, "task_plan": plan}
                event(
                    db,
                    run,
                    "native_replan"
                    if before and before["plan_version"] != plan["plan_version"]
                    else "native_checkpoint",
                    completed=len(self.state.todos.get_completed_todos()),
                )
            self.llm.begin_epoch(epoch)


# The pinned Flow DSL discovers decorated methods via the concrete class dictionary.
# Preserve the original descriptors so every native router remains registered.
from crewai.flow.flow_wrappers import FlowMethod  # noqa: E402

for _name, _method in vars(AgentExecutor).items():
    if isinstance(_method, FlowMethod) and _name not in vars(DurableExecutor):
        setattr(DurableExecutor, _name, _method)
