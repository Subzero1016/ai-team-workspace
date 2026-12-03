import json
from datetime import timedelta

import pytest
from native_fixture import count_words_provider, invoke_tool, native_plan, ordinary_response, response, step
from platform_app import connectors
from platform_app.db import Record, Run, Session, now
from platform_app.execution import gateway
from platform_app.worker import claim_one, execute, tick_once
from test_platform import client as client
from test_platform import drain, employee, post, project


def setup(client, *, model=None, instruction="统计文字，取得归档编号", **agent_opts):
    cfg = post(client, "/models", name="测试", model="fixture", **(model or {}))
    agent = employee(client, "测试员工", cfg["id"], **agent_opts)
    return post(client, "/runs", title="测试", instruction=instruction, agent=agent)["id"]


def status(client, key):
    return client.get("/runs/" + key).json()


def events(client, key, kind):
    return [e for e in client.get(f"/runs/{key}/events").json() if e["kind"] == kind]


@pytest.mark.parametrize("mode", ["reply", "single", "planned"])
def test_chat_model_routes_one_send(client, monkeypatch, mode):
    model = post(client, "/models", name="会话模型", model="fixture", context_window=24000)
    agent = employee(client, "测试员工", model["id"], memory=False)
    conversation = post(client, "/conversations", name="测试对话", agent=agent)["id"]
    texts = {"reply": "你好", "single": "调用 count_words 统计文字", "planned": "核对并整理交付材料"}
    if mode == "single":
        service = post(client, "/mcp-demo")
        post(client, f"/mcp/{service['id']}/grants", agent=agent, tool="count_words")

    def model_reply(config, payload, timeout):
        schema = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if schema == "ChatRoute":
            assert texts[mode] in payload["messages"][-1]["content"]
            assert "tools" not in payload
            return response(
                {"content": json.dumps({"mode": mode, "answer": "你好！" if mode == "reply" else ""})}, 11, 5
            )
        if mode == "single":
            return count_words_provider(config, payload, timeout)
        if mode == "planned" and schema == "native_plan":
            return native_plan(step(1, description="核对材料"), step(2, description="整理交付"))
        if mode == "reply":
            pytest.fail("普通消息启动了额外调用")
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", model_reply)
    key = post(
        client,
        "/runs",
        title=texts[mode],
        instruction=texts[mode],
        agent=agent,
        conversation=conversation,
        auto_route=True,
    )["id"]
    result = drain(client, [key])[0]
    if mode == "single":
        assert result["status"] == "approval", result.get("error")
        post(client, f"/runs/{key}/control/approve")
        result = drain(client, [key])[0]
        assert len(events(client, key, "tool_completed")) == 1
    assert result["status"] == "success", result.get("error")
    assert [entry["mode"] for entry in events(client, key, "chat_routed")] == [mode]
    phases = [entry["phase"] for entry in events(client, key, "usage")]
    assert phases.count("routing") == 1
    if mode == "reply":
        assert phases == ["routing"] and result["result"] == "你好！" and "task_plan" not in result
    else:
        assert "planning" in phases and len(result["task_plan"]["steps"]) == (1 if mode == "single" else 2)
    chat = client.get(f"/conversations/{conversation}/chat").json()
    assert chat[-1]["role"] == "assistant" and chat[-1]["text"] == result["result"]


@pytest.mark.parametrize(
    "value",
    [
        {"steps": []},
        {"steps": [step(i + 1) for i in range(9)]},
        {"steps": [step(1), step(1)]},
        {"steps": [{**step(1), "step_number": "s/1"}]},
        {"steps": [{**step(1), "depends_on": [2]}]},
        {"steps": [step(1)], "grants": ["mcp.*"]},
        {"steps": [{**step(1), "description": "   "}]},
        {"steps": [{**step(1), "description": "x" * 401}]},
        "dirty",
    ],
)
def test_plan_contract(client, monkeypatch, value):
    key = setup(client, model={"context_window": 24000})

    def invalid(config, payload, timeout):
        assert payload["response_format"]["json_schema"]["name"] == "native_plan"
        body = {"ready": True, "plan": "验证", **value} if isinstance(value, dict) else value
        return response({"content": json.dumps(body)}, 11, 5)

    monkeypatch.setattr(gateway, "provider", invalid)
    assert drain(client, [key])[0]["status"] == "failed"
    assert events(client, key, "native_plan_invalid")
    assert not events(client, key, "native_step_started")


def test_compatible_clients_share_native_planner_and_isolated_memory(client, monkeypatch):
    from native_fixture import ordinary_response
    from platform_app.execution import gateway

    cfg = post(client, "/models", name="隔离测试", model="fixture", context_window=24000)
    agent = employee(client, "本人", cfg["id"])
    other = employee(client, "同事", cfg["id"])
    post(client, "/memory", agent=agent, text="OWN-MARKER")
    post(client, "/memory", agent=other, text="FOREIGN-MARKER")
    payloads = []

    def inspect(config, payload, timeout):
        payloads.append(json.dumps(payload, ensure_ascii=False))
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", inspect)
    for fields in ({}, {"execution_mode": "direct"}, {"execution_mode": "planned"}):
        row = post(client, "/runs", title="核对", instruction="核对归档号", agent=agent, **fields)
        run = drain(client, [row["id"]])[0]
        assert run["result"] == "H42" and run["task_plan"]["phase"] == "done"
        assert "execution_mode" not in run
        phases = [e["phase"] for e in events(client, row["id"], "usage")]
        assert phases == ["planning", "execution", "observation", "synthesis"]
    assert any("OWN-MARKER" in payload for payload in payloads)
    assert all("FOREIGN-MARKER" not in payload for payload in payloads)


def test_replan_remaining_and_format_retry(client, monkeypatch):
    key = setup(client, model={"context_window": 24000})
    plans = [
        response({"content": "invalid"}, 11, 5),
        native_plan(step(1), step(2)),
        native_plan(step(3, depends=[])),
    ]
    inspected = []
    observed = []

    def respond(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            inspected.append(payload)
            return plans[len(inspected) - 1]
        if kind == "StepObservation":
            observed.append(True)
            if len(observed) == 2:
                return response(
                    {
                        "content": json.dumps(
                            {
                                "step_completed_successfully": False,
                                "remaining_plan_still_valid": False,
                                "needs_full_replan": True,
                                "replan_reason": "缺少核对回执",
                            }
                        )
                    },
                    11,
                    5,
                )
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", respond)
    run = drain(client, [key])[0]
    assert run["status"] == "success", run.get("error")
    assert len(inspected) == 3 and "H42" in json.dumps(inspected[-1])
    assert run["task_plan"]["replan_count"] == 1 and len(events(client, key, "native_replan")) == 1
    assert len(events(client, key, "native_plan_invalid")) == 1
    assert sum(e["step"] == 1 for e in events(client, key, "native_step_started")) == 1
    assert run["task_plan"]["steps"][-1]["result"] == "H42"


@pytest.mark.parametrize(
    "fault",
    [
        "malformed_plan",
        "missing_number",
        "invalid_json",
        "duplicate_id",
        "wrong_type",
        "unauthorized_tool",
        "cycle",
        "final_tool",
    ],
)
def test_stop_conditions(client, monkeypatch, fault):
    key = setup(client, model={"context_window": 24000})
    calls = []

    def inject(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        calls.append(kind)
        if kind == "native_plan":
            if fault == "malformed_plan":
                return response({"content": "not a plan"}, 11, 5)
            if fault == "invalid_json":
                return response({"content": "{broken"}, 11, 5)
            if fault == "duplicate_id":
                return native_plan(step(1), step(1))
            if fault == "wrong_type":
                return native_plan({**step(1), "description": 42})
            if fault == "missing_number":
                return native_plan({k: v for k, v in step(1).items() if k != "step_number"})
            if fault == "cycle":
                return native_plan(step(1, depends=[1]))
            if fault == "unauthorized_tool":
                return native_plan(step(1, "mcp.ungranted"))
        if fault == "final_tool" and calls.count(None) == 2 and kind is None:
            return invoke_tool("mcp.ungranted", {})
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", inject)
    run = drain(client, [key])[0]
    assert run["status"] == "failed" and run["error"]
    assert not events(client, key, "tool_completed")
    if fault != "final_tool":
        assert calls == ["native_plan", "native_plan"]
        assert len(events(client, key, "native_plan_invalid")) == 2
    else:
        assert "未授权" in run["error"]


@pytest.mark.parametrize(
    ("limits", "model", "expected_calls"),
    [
        ({"max_calls": 1}, {}, 1),
        ({"max_calls": 2}, {}, 2),
        ({"max_calls": 3}, {}, 3),
        ({"max_tokens": 256}, {}, 0),
        ({"max_cost": 0.00001}, {"input_price": 100}, 0),
        ({}, {"context_window": 256, "output_reserve": 128}, 0),
    ],
)
def test_budget_before_provider_call(client, monkeypatch, limits, model, expected_calls):
    from native_fixture import ordinary_response
    from platform_app.execution import gateway

    cfg = post(client, "/models", name="预算", model="fixture", **model)
    agent = employee(client, "预算员", cfg["id"])
    key = post(client, "/runs", title="预算", instruction="核对归档号", agent=agent, limits=limits)["id"]
    calls = []

    def counted(config, payload, timeout):
        calls.append(payload)
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", counted)
    assert drain(client, [key])[0]["status"] == "failed"
    assert len(calls) == expected_calls == len(events(client, key, "usage"))


@pytest.mark.parametrize("control", ["pause", "cancel"])
def test_stale_planner_receipt_and_resume(client, monkeypatch, control):
    from native_fixture import ordinary_response
    from platform_app.execution import gateway

    cfg = post(client, "/models", name="运行", model="fixture", context_window=24000)
    a = employee(client, "测试", cfg["id"], memory=False)
    key = post(client, "/runs", title="中断", instruction="核对归档号", agent=a)["id"]
    calls = []

    def interrupt(config, payload, timeout):
        calls.append(payload.get("response_format", {}).get("json_schema", {}).get("name"))
        if len(calls) == 1:
            post(client, f"/runs/{key}/control/{control}")
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", interrupt)
    old = claim_one()
    execute(*old)
    assert status(client, key)["status"] == {"pause": "paused", "cancel": "cancelled"}[control]
    assert len(events(client, key, "usage")) == 1 and "task_plan" not in status(client, key)
    post(client, f"/runs/{key}/control/" + ("resume" if control == "pause" else "retry"))
    execute(*old)
    assert len(calls) == 1
    assert drain(client, [key])[0]["result"] == "H42"
    assert calls.count("native_plan") == 1 and len(events(client, key, "usage")) == len(calls)


@pytest.mark.parametrize("decision", ["approve", "reject", "revoke", "schema", "ambiguous", "missing_result"])
def test_planned_mcp_approval_and_recovery(client, monkeypatch, decision):
    from native_fixture import ordinary_response, planning_response, response
    from platform_app.db import Record
    from platform_app.execution import gateway
    from sqlalchemy import select

    requests = []
    provider_calls = []
    cfg = post(client, "/models", name="审批测试", model="fixture", context_window=24000)
    agent = employee(client, "审批测试员工", cfg["id"])

    def native_reply(config, payload, timeout):
        provider_calls.append(True)
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            plan = planning_response()
            message = plan["choices"][0]["message"]
            content = json.loads(message["content"])
            content["steps"][0]["tool_to_use"] = "count_words"
            message["content"] = json.dumps(content)
            return plan
        if payload.get("tools"):
            return response(
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "count",
                            "type": "function",
                            "function": {
                                "name": "count_words",
                                "arguments": json.dumps({"text": 42 if decision == "schema" else "abc"}),
                            },
                        }
                    ],
                },
                11,
                5,
            )
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", native_reply)
    conn = post(client, "/mcp-demo")
    grant = post(client, f"/mcp/{conn['id']}/grants", agent=agent, tool="count_words")
    key = post(
        client,
        "/runs",
        agent=agent,
        title="统计",
        instruction="count_words 统计文字",
        execution_mode="planned",
    )["id"]

    async def exchange(url, name, args, **kwargs):
        requests.append(args)
        if decision == "ambiguous":
            raise TimeoutError
        return "3"

    monkeypatch.setattr(connectors, "exchange", exchange)
    result = drain(client, [key])[0]
    if decision == "schema":
        assert result["status"] == "failed" and "Schema" in result["error"] and not requests
        return
    assert result["status"] == "approval", result.get("error")
    assert result["task_plan"]["active_step_id"] == "1" and not requests
    assert not tick_once()
    if decision == "revoke":
        assert client.delete("/mcp-grants/" + grant["id"]).is_success
    post(client, f"/runs/{key}/control/" + ("reject" if decision == "reject" else "approve"))
    if decision != "reject":
        assert tick_once()
    result = status(client, key)
    if decision in {"approve", "missing_result"}:
        assert result["task_plan"]["active_step_id"] == "1" and result["status"] == "queued"
        if decision == "missing_result":
            with Session.begin() as db:
                row = db.scalars(select(Record).filter_by(kind="native_action", parent=key)).one()
                row.data = {k: v for k, v in row.data.items() if k != "result"}
        result = drain(client, [key])[0]
    expected = {
        "approve": "success",
        "ambiguous": "paused",
        "revoke": "paused",
        "missing_result": "paused",
    }.get(decision, "failed")
    assert result["status"] == expected, result.get("error")
    assert len(requests) == int(decision in {"approve", "missing_result", "ambiguous"})
    if decision == "ambiguous":
        assert client.post(f"/runs/{key}/control/retry").status_code == 409
    assert not events(client, key, "native_replan")
    assert len(provider_calls) == result["calls"]


def test_planned_delegation_stays_on_current_step(client, monkeypatch):
    cfg = post(client, "/models", name="测试", model="fixture")["id"]
    a, b = [employee(client, n, cfg, memory=False) for n in ("经理", "编辑")]
    group = project(client, [a, b])

    def delegate(config, payload, timeout):
        text = json.dumps(payload["messages"], ensure_ascii=False)
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            return native_plan(step(1, "delegate" if "交付归档号" in text else None))
        if payload.get("tool_choice"):
            return invoke_tool("delegate", {"agent": b, "text": "核对编号"})
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", delegate)
    key = post(
        client,
        "/runs",
        agent=a,
        project=group,
        title="交付",
        instruction="交付归档号",
        execution_mode="planned",
    )["id"]
    assert tick_once() and status(client, key)["status"] == "waiting"
    assert status(client, key)["task_plan"]["active_step_id"] == "1"
    assert drain(client, [key])[0]["result"] == "H42"
    assert events(client, key, "checkpoint_restored")


def test_approved_write_not_replayed_on_recovery(client, monkeypatch):
    from platform_app.execution.model_step import tool_definitions

    name = next(
        iter(tool_definitions({"file.write": {"name": "file.write", "description": "", "schema": {}}}))
    )

    def write(config, payload, timeout):
        if payload.get("response_format", {}).get("json_schema", {}).get("name") == "native_plan":
            return native_plan(step(1, name), step(2, name))
        if payload.get("tool_choice"):
            return invoke_tool(name, {"name": "归档.md", "text": "H42"})
        return ordinary_response(config, payload, timeout)

    key = setup(
        client, model={"context_window": 24000}, tools=["file.write"], instruction="file.write 写入归档文件"
    )
    agent = status(client, key)["agent"]
    monkeypatch.setattr(gateway, "provider", write)
    assert drain(client, [key])[0]["status"] == "approval"
    post(client, f"/runs/{key}/control/approve")
    old = claim_one()
    execute(*old)
    execute(*old)
    result = drain(client, [key])[0]
    assert (
        result["status"] == "paused" and result["verification_required"] and "相同写操作" in result["error"]
    )
    assert (
        len(events(client, key, "tool_completed")) == 1
        and len(client.get("/artifacts?agent=" + agent).json()) == 1
    )


def test_lost_provider_receipt_resumes_with_a_fresh_model_request(client, monkeypatch):
    key = setup(client)
    calls = []

    def disconnect(*args):
        calls.append(True)
        raise SystemExit

    monkeypatch.setattr(gateway, "provider", disconnect)
    with pytest.raises(SystemExit):
        tick_once()
    with Session.begin() as db:
        db.get(Run, key).lease_until = now() - timedelta(seconds=1)
    assert (
        tick_once()
        and status(client, key)["status"] == "paused"
        and status(client, key)["verification_required"]
    )
    assert client.post(f"/runs/{key}/control/retry").status_code == 409
    assert len(calls) == status(client, key)["calls"] == 1
    monkeypatch.setattr(gateway, "provider", ordinary_response)
    queued = post(client, f"/runs/{key}/control/resume")
    assert queued["status"] == "queued" and not queued["verification_required"]
    result = drain(client, [key])[0]
    assert result["status"] == "success", result.get("error")
    abandoned = events(client, key, "model_request_abandoned")
    assert len(abandoned) == 1
    with Session() as db:
        row = db.get(Record, abandoned[0]["request_id"])
        assert row.data["status"] == "abandoned" and row.data["reserved_input"] > 0
        assert result["calls"] == 1 + len(events(client, key, "usage"))


def test_stale_provider_failure_settled_once(client, monkeypatch):
    key = setup(client)

    def interrupted(*args):
        post(client, f"/runs/{key}/control/pause")
        raise TimeoutError

    monkeypatch.setattr(gateway, "provider", interrupted)
    assert tick_once() and status(client, key)["status"] == "paused"
    assert events(client, key, "usage")[0]["status"] == "unknown"
    post(client, f"/runs/{key}/control/resume")
    assert (
        tick_once()
        and status(client, key)["status"] == "paused"
        and status(client, key)["verification_required"]
    )
    assert len(events(client, key, "usage")) == status(client, key)["calls"] == 1


def test_real_remaining_plan_after_injected_missing_result(client, monkeypatch):
    import os

    if not os.getenv("TEST_REAL_MODEL"):
        pytest.skip("需要真实本地模型")
    from dataclasses import replace

    from crewai.agents.step_executor import StepExecutor

    original = StepExecutor.execute
    real = gateway.provider
    returned, injected = [], []

    def counted(config, payload, timeout):
        result = real(config, payload, timeout)
        returned.append(result)
        return result

    def lose_result(executor, *args, **kwargs):
        result = original(executor, *args, **kwargs)
        if not injected and result.result:
            injected.append(result.result)
            return replace(result, result="")
        return result

    monkeypatch.setattr(StepExecutor, "execute", lose_result)
    monkeypatch.setattr(gateway, "provider", counted)
    cfg = post(
        client,
        "/models",
        name="本地",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=os.environ["TEST_REAL_BASE_URL"],
    )
    agent = employee(client, "档案员", cfg["id"], memory=False)
    key = post(
        client,
        "/runs",
        execution_mode="planned",
        agent=agent,
        title="核对",
        instruction="档案编号 H42，请只回答编号。",
    )["id"]
    result = drain(client, [key])[0]
    assert result["status"] == "success" and result["task_plan"]["replan_count"] == 1, result
    assert injected and len(events(client, key, "native_replan")) == 1 and len(returned) == result["calls"]
