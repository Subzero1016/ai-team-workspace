"""Build and run the platform CrewAI planning executor."""

from crewai import Agent, PlanningConfig, Task

from ..native import IsolatedCrew


class NativePlanIncomplete(RuntimeError):
    """The executor returned without a verifiable completed structured plan."""


def build_crew(llm, *, role, goal, backstory, instruction, tools=(), checkpoint=None, executor_class=None):
    config = PlanningConfig(
        reasoning_effort="medium",
        **(
            {
                "system_prompt": "你为任务制定简明、可执行的计划。按指定结构返回。",
                "plan_prompt": "任务：{description}\n可用工具：{tools}\n交付要求：{expected_output}\n"
                "一次可完成的工作只列一步。需要调用工具时，在该步骤填写准确的工具名。"
                "计算与写作无需工具。步骤从 1 编号，依赖只能是较早的必要步骤。"
                "计划可执行时 ready 为 true。",
            }
            if executor_class and (not tools or llm.handoff_required or llm.recipient_task)
            else {}
        ),
        observe_steps=False if executor_class and llm.lightweight_observation else None,
        max_attempts=2,
        max_replans=2,
        max_steps=getattr(llm, "step_limit", 6),
        max_step_iterations=3,
        step_timeout=30,
    )
    agent = Agent(
        **({"executor_class": executor_class} if executor_class else {}),
        role=role,
        goal=goal,
        backstory=backstory,
        llm=llm,
        tools=list(tools),
        planning_config=config,
        allow_delegation=False,
        max_iter=4,
        max_retry_limit=0,
        verbose=False,
        cache=False,
    )
    task = Task(
        description=instruction,
        expected_output="按用户指定的格式交付结果。用户只要求数字或编号时，仅输出该值。",
        agent=agent,
    )
    return IsolatedCrew(
        agents=[agent],
        tasks=[task],
        planning=False,
        memory=False,
        cache=False,
        tracing=False,
        verbose=False,
        checkpoint=checkpoint,
    )


def completed_result(crew):
    result = crew.kickoff()
    agent = crew.agents[0]
    if agent.planning_enabled:
        state = agent.agent_executor.state
        # CrewAI keeps failed historical todos after a replacement plan.
        # Require a terminal list and a successful last step before considering
        # the public answer. Domain delivery checks still apply to that answer.
        if not state.plan_ready or not state.todos.is_complete or state.todos.items[-1].status != "completed":
            raise NativePlanIncomplete("原生执行器未交付可核验的完整步骤")
    return result.raw


def execute_native(key, claim):

    from crewai.hooks.dispatch import HookAborted

    from ..access import decrypt, encrypt
    from ..context_window import fit_window
    from ..db import Session, event
    from ..execution_policy import configurations
    from .checkpoint import DurableExecutor, live, scoped, store, verify_sdk
    from .gateway import GovernedLLM, context
    from .instructions import (
        delegated_objective,
        ordered_tools,
        quoted_assignment,
        requests_handoff,
        single_calculation,
        single_read,
    )
    from .model_step import tool_definitions
    from .native_tools import GovernedTool
    from .state import VerificationRequired

    verify_sdk()
    with Session.begin() as db:
        run = live(db, key, claim)
        messages, material, scope, config = context(db, run)
        profile = run.data["capability_snapshot"]["profile"]
        handles = run.data.get("tool_handles", {})
        vocabulary = dict(material.get("工具参数", {}))
        objective = (run.data.get("guidance") or [run.data["instruction"]])[-1]
        assigned = delegated_objective(objective, profile["name"]) if run.parent else None
        handoff = not assigned and requests_handoff(objective) and not run.data.get("memory_analysis")
        assignment = None
        leaf_delivery = bool(
            run.parent and not handoff and not vocabulary and not configurations(db, run)[3].get("delegate")
        )
        if material.get("可联系同事") and not assigned:
            _, project, _, membership = configurations(db, run)
            coworkers = material["可联系同事"]
            from collections import Counter

            counts = Counter(x["name"] for x in coworkers)
            recipients = [
                x["name"] if counts[x["name"]] == 1 and x["id"] not in objective else x["id"]
                for x in coworkers
            ]
            assignment = quoted_assignment(objective, recipients)
            handoff = handoff or bool(assignment)
            material = {
                **material,
                "可联系同事": [
                    {"接收方": recipient, "role": x["role"]}
                    for recipient, x in zip(recipients, coworkers, strict=True)
                ],
            }
            for action in ["delegate"] if handoff else ["message", "delegate"]:
                if action == "delegate" and not (project.data["delegate"] and membership.get("delegate")):
                    continue
                vocabulary[action] = {
                    "name": action,
                    "description": "发送消息或询问同事"
                    if action == "message"
                    else "创建子任务并等待接收员工实际完成，再取得交付结果",
                    "schema": {
                        "type": "object",
                        "properties": {
                            "agent": {
                                "type": "string",
                                "enum": [assignment[0]]
                                if assignment and action == "delegate"
                                else recipients,
                            },
                            "text": {"const": assignment[1]}
                            if assignment and action == "delegate"
                            else {"type": "string"},
                            **({"task_type": {"type": "string"}} if action == "delegate" else {}),
                        },
                        "required": ["agent", "text"],
                        "additionalProperties": False,
                    },
                }
        if handoff and "delegate" not in vocabulary:
            raise HookAborted("当前任务没有可授权委派的项目同事")
        wire = tool_definitions(vocabulary)
        task_material = {k: v for k, v in material.items() if k != "工具参数"}
        if assigned:
            task_material.pop("可联系同事", None)
            messages = [
                *messages[:-1],
                {**messages[-1], "content": messages[-1]["content"].replace(objective, assigned, 1)},
            ]
        batch, input_tokens, fit = fit_window(config, messages, task_material)
        event(db, run, "context_window", input_tokens=input_tokens, output_cap=fit["reserved_output"], **fit)
        instruction = "\n".join(m["content"] for m in batch[1:])
        if assigned:
            instruction += "\n你是收到该任务的执行人。请完成并直接交付：" + assigned
        contract = None
        if run.data.get("workflow_run"):
            from ..node_acceptance import workflow_contract

            contract = workflow_contract(run.data.get("node_contract", {}), objective, material)
            rules = contract.model_dump(exclude_defaults=True, exclude={"corrections", "equals"})
            if rules:
                import json

                instruction += "\n节点交付契约：" + json.dumps(rules, ensure_ascii=False)
        segment = "memory" if run.data.get("memory_analysis") else "task"
        revision = len(run.data.get("guidance", []))
        descriptor_key = run.id + ":" + segment + (":" + str(revision) if revision else "")
        stored = scoped(db, run, "native_input", descriptor_key)
        if stored:
            if stored.data["scope"] != scope:
                raise VerificationRequired("恢复时上下文授权已变化，请核对任务")
            instruction = decrypt(stored.data["instruction"])
        else:
            store(
                db, run, "native_input", descriptor_key, {"scope": scope, "instruction": encrypt(instruction)}
            )
        from ..execution_policy import limits_for

        agent, project, connection, _ = configurations(db, run)
        call_limit = limits_for(run, agent, project, connection)["max_calls"]
        if run.data.get("chat_routing") and segment == "task":
            call_limit -= 1
        # Reserve room for planning, checking each step and synthesizing the answer.
        if handoff or run.parent:
            call_limit = max(1, call_limit // 2)
        step_limit = max(1, min(6, (call_limit - 2) // (3 if wire else 2)))
        if handoff or leaf_delivery or (run.parent and not run.data.get("workflow_run") and call_limit <= 8):
            step_limit = 1
        if run.data.get("workflow_run") and not wire:
            # A workflow already divides the parent objective into bounded node tasks.
            step_limit = 1
        if not wire and single_calculation(objective):
            step_limit = 1
        if segment == "task" and (run.data.get("chat_routing") or {}).get("mode") == "single":
            step_limit = 1
        lightweight = bool(
            contract and not wire and (contract.kind != "text" or contract.equals or contract.review)
        )
        if run.data.get("checkpoint_index") and run.data.get("planning_config"):
            lightweight = run.data["planning_config"].get("observe_steps") is False
            step_limit = run.data["planning_config"]["max_steps"]
        llm = GovernedLLM(
            step_limit=step_limit,
            recipient_task=bool(assigned or leaf_delivery),
            lightweight_observation=lightweight,
            handoff_required=bool(handoff),
            tool_order=ordered_tools(objective, wire) or tuple(run.data.get("ordered_reads", [])),
            ordered_steps=any(word in objective for word in ("依次", "按顺序", "顺次", "如失败", "如果失败")),
            revision=revision,
            model=config["model"],
            run_id=key,
            claim_id=claim,
            scope_digest=scope,
            segment=segment,
        )
        llm._wire = wire
        llm._assignment = assignment
        from ..capabilities import inventory

        granted = inventory(db, run, agent) if wire else {}
        llm._read_tools = {
            handle
            for handle, spec in wire.items()
            if granted.get(handles.get(spec["id"], spec["id"]), {}).get("risk") == "read"
        }
        lookup = single_read(objective, llm._read_tools)
        if lookup and not llm.tool_order:
            llm.step_limit = 1
            llm.tool_order = (lookup,)
        if handoff:
            llm._read_tools.add("delegate")
        tools = [
            GovernedTool(
                name=name,
                description=spec["definition"]["function"]["description"],
            ).bind(llm, handles.get(spec["id"], spec["id"]))
            for name, spec in wire.items()
        ]
        crew = build_crew(
            llm,
            role=profile["role"],
            goal=profile["goal"] or "完成当前任务",
            backstory=batch[0]["content"],
            instruction=instruction,
            tools=tools,
            executor_class=DurableExecutor,
        )
        run.data = {**run.data, "planning_config": crew.agents[0].planning_config.model_dump(mode="json")}
    try:
        final = completed_result(crew)
    finally:
        llm.check()
    with Session.begin() as db:
        run = live(db, key, claim)
        llm.guard(db, run)
        from .native_requests import ensure_receipts

        ensure_receipts(db, run)
        if run.data.get("active_operation") or run.data.get("pending"):
            raise NativePlanIncomplete("仍有操作等待核对")
        if run.data.get("required_handle"):
            raise NativePlanIncomplete("缺少任务方法指定的只读工具回执")
        if handoff:
            from sqlalchemy import select

            from ..db import Record

            delivered = list(
                db.scalars(
                    select(Record)
                    .filter_by(
                        org=run.org, agent=run.agent, project=run.project, parent=run.id, kind="native_action"
                    )
                    .where(
                        Record.data["target"].as_string() == "delegate",
                        Record.data["status"].as_string() == "completed",
                        Record.data["child"].as_string().is_not(None),
                    )
                )
            )
            if not delivered:
                raise NativePlanIncomplete("任务要求委派，但没有已完成的子任务交接回执")
            from ..collaboration import confirmed_handoff

            replies = [confirmed_handoff(db, run, receipt.data["child"]) for receipt in delivered]
            if len(replies) == 1:
                from ..numeric_delivery import handoff_identifier

                final = handoff_identifier(objective, str(final), replies[0])
        if llm.segment == "memory":
            return str(final)
        plan = run.data.get("task_plan")
        if not plan:
            raise HookAborted("缺少原生计划检查点")
        state = crew.agents[0].agent_executor.state
        if not str(final or "").strip() or any(
            s.status == "completed" and not str(s.result or "").strip() for s in state.todos.items
        ):
            raise NativePlanIncomplete("原生步骤缺少可交付结果")
        if any(s.tool_to_use in wire and s.status == "completed" for s in state.todos.items):
            from sqlalchemy import select

            from ..db import Record

            operations = list(
                db.scalars(
                    select(Record).filter_by(
                        org=run.org, project=run.project, agent=run.agent, parent=run.id, kind="native_action"
                    )
                )
            )
            confirmed = {
                (op.data.get("target"), step_id)
                for op in operations
                if op.data["status"] == "completed"
                for step_id in op.data.get("consumed_by_steps", [])
            }
            for step in state.todos.items:
                if step.status == "completed" and step.tool_to_use in wire:
                    alias = wire[step.tool_to_use]["id"]
                    if (handles.get(alias, alias), step.id) not in confirmed:
                        raise NativePlanIncomplete("原生步骤缺少已授权的操作回执")
        run.data = {
            **run.data,
            "task_plan": {
                **plan,
                "phase": "finalizing",
                "active_step_id": None,
                "steps": [
                    {
                        "id": str(s.step_number),
                        "description": s.description,
                        "status": s.status,
                        "depends_on": s.depends_on,
                        "result": s.result,
                    }
                    for s in state.todos.items
                ],
            },
        }
        if contract is None:
            return str(final)
        from ..node_acceptance import accept_delivery
        from ..numeric_delivery import receipt_delivery, render_sum, scalar_readings

        final = receipt_delivery(objective, run.data.get("steps", []), str(final))
        if readings := scalar_readings(run):
            final = render_sum(final, readings)
    return accept_delivery(llm, contract, objective, str(final))
