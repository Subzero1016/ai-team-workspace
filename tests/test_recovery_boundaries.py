"""Run-level fault boundaries around the pinned native executor and its receipts."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from crewai.hooks.dispatch import HookAborted
from native_fixture import native_plan, ordinary_response, response, step
from platform_app.db import Record, Run, Session
from platform_app.execution import gateway
from platform_app.execution.checkpoint import STEP, scoped
from platform_app.worker import claim_one, tick_once
from sqlalchemy import select
from test_engine_release import native_fixture, setup
from test_platform import client as client
from test_platform import employee, post, project


@pytest.mark.parametrize("damage", ["none", "epoch", "missing_checkpoint", "model_receipt", "projection"])
def test_planned_before_first_dispatch(client, monkeypatch, damage):
    key = setup(client)
    calls = native_fixture(monkeypatch)
    reserve = gateway.reserve_request

    def interrupt(*args, **kwargs):
        if STEP.get():
            post(client, f"/runs/{key}/control/pause")
            raise HookAborted("第一步派发屏障")
        return reserve(*args, **kwargs)

    monkeypatch.setattr(gateway, "reserve_request", interrupt)
    assert tick_once()
    assert calls == ["native_plan"]
    with Session.begin() as db:
        run = db.get(Run, key)
        cp = scoped(db, run, "native_checkpoint", key + ":task")
        assert cp.id == run.data["checkpoint_id"] and run.status == "paused"
        if damage == "epoch":
            cp.data = {**cp.data, "epoch": "invalid"}
        elif damage == "missing_checkpoint":
            db.delete(cp)
        elif damage == "model_receipt":
            usage = db.scalars(select(Record).filter_by(kind="usage", parent=key)).one()
            db.delete(usage)
        elif damage == "projection":
            plan = run.data["task_plan"]
            run.data = {
                **run.data,
                "task_plan": {
                    **plan,
                    "steps": [
                        {**plan["steps"][0], "status": "completed", "result": "unverified"},
                        *plan["steps"][1:],
                    ],
                },
            }
    monkeypatch.setattr(gateway, "reserve_request", reserve)
    post(client, f"/runs/{key}/control/resume")
    assert tick_once()
    state = client.get("/runs/" + key).json()
    if damage == "none":
        assert state["status"] == "success" and calls.count("native_plan") == 1
        assert state["calls"] == len(calls) and calls.count("StepObservation") == 2
    else:
        assert state["status"] == "paused" and state["verification_required"], state
        assert calls == ["native_plan"] and state["calls"] == 1
        assert client.post(f"/runs/{key}/control/resume").status_code == 409


def test_parallel_steps_resume_without_duplicate_dispatch(client, monkeypatch):
    key = setup(client)
    rendezvous = threading.Barrier(2, timeout=10)
    calls = []

    def provider(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            return native_plan(step(1, description="读取甲"), step(2, description="读取乙", depends=[]))
        if lane := STEP.get():
            calls.append(lane[2])
            if rendezvous.wait() == 0:
                post(client, f"/runs/{key}/control/pause")
            rendezvous.wait()
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", provider)
    assert tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == "paused" and len(set(calls)) == 2 and state["calls"] == 3
    post(client, f"/runs/{key}/control/resume")
    assert tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == "success" and len(calls) == 2, state
    assert all(s["status"] == "completed" for s in state["task_plan"]["steps"])
    usage = [e for e in client.get(f"/runs/{key}/events").json() if e["kind"] == "usage"]
    assert len({e["request_id"] for e in usage}) == state["calls"] == len(usage)


@pytest.mark.parametrize("control", ["pause", "cancel"])
def test_competing_claims_and_control_fence_worker(client, monkeypatch, control):
    from platform_app.worker import execute

    key = setup(client)
    requests = native_fixture(monkeypatch)
    barrier = threading.Barrier(4, timeout=10)

    def compete():
        barrier.wait()
        return claim_one()

    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(compete) for _ in range(3)]
        barrier.wait()
        post(client, f"/runs/{key}/control/{control}")
        claims = list(filter(None, (f.result() for f in futures)))
    assert len(claims) <= 1
    for claim in claims:
        execute(*claim)
    assert not tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == {"pause": "paused", "cancel": "cancelled"}[control] and not requests
    assert state.get("calls", 0) == 0


def test_revoke_member_while_paused(client, monkeypatch):
    model = post(client, "/models", name="隔离模型", model="fixture")
    lead, agent = [employee(client, n, model["id"], memory=False) for n in ("负责人", "执行人")]
    team = project(client, [lead, agent])
    key = post(client, "/runs", agent=agent, project=team, title="撤权", instruction="核对编号")["id"]
    calls = native_fixture(monkeypatch)
    assert claim_one()[0] == key
    post(client, f"/runs/{key}/control/pause")
    client.delete(f"/projects/{team}/members/{agent}").raise_for_status()
    post(client, f"/runs/{key}/control/resume")
    assert not tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == "paused" and state["verification_required"] and not calls
    assert client.post(f"/runs/{key}/control/resume").status_code == 409


def test_after_failed_observation_and_replan_before_step(client, monkeypatch):
    import json

    key = setup(client)
    plans, observations, lanes = [], [], []
    reserve = gateway.reserve_request

    def provider(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            plans.append(True)
            return native_plan(step(1), step(2)) if len(plans) == 1 else native_plan(step(3, depends=[]))
        if kind == "StepObservation":
            observations.append(True)
            if len(observations) == 2:
                return response(
                    {
                        "content": json.dumps(
                            {
                                "step_completed_successfully": False,
                                "remaining_plan_still_valid": False,
                                "needs_full_replan": True,
                                "replan_reason": "补齐结果",
                            }
                        )
                    },
                    12,
                    4,
                )
        if lane := STEP.get():
            lanes.append(lane[0])
        return ordinary_response(config, payload, timeout)

    def interrupt(*args, **kwargs):
        if STEP.get() and len(plans) == 2:
            post(client, f"/runs/{key}/control/pause")
            raise HookAborted("重规划后派发屏障")
        return reserve(*args, **kwargs)

    monkeypatch.setattr(gateway, "provider", provider)
    monkeypatch.setattr(gateway, "reserve_request", interrupt)
    assert tick_once()
    paused = client.get("/runs/" + key).json()
    assert paused["status"] == "paused" and paused["task_plan"]["replan_count"] == 1
    assert lanes == [1, 2] and paused["task_plan"]["steps"][0]["status"] == "completed"
    monkeypatch.setattr(gateway, "reserve_request", reserve)
    post(client, f"/runs/{key}/control/resume")
    assert tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "success" and lanes == [1, 2, 3] and len(plans) == 2
    assert run["task_plan"]["steps"][-1]["result"] == "H42"


def test_independent_mcp_steps_each_require_approval_and_receipt(client, monkeypatch):
    from native_fixture import invoke_tool
    from test_platform import drain
    from verify_engine import read_only_service

    cfg = post(client, "/models", name="fixture", model="fixture", context_window=32000)
    agent = employee(client, "审阅员", cfg["id"], memory=False)
    rendezvous = threading.Barrier(2, timeout=10)
    proposals = []

    def respond(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            return native_plan(step(1, "left"), step(2, "right", depends=[]))
        if name := payload.get("tool_choice", {}).get("function", {}).get("name"):
            proposals.append(name)
            rendezvous.wait()
            return invoke_tool(name, {})
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", respond)
    with read_only_service() as (url, remote_calls, _):
        conn = post(client, "/mcp", name="只读核对", url=url)
        for name in ("left", "right"):
            post(client, f"/mcp/{conn['id']}/grants", agent=agent, tool=name)
        key = post(
            client, "/runs", agent=agent, title="独立任务", instruction="分别调用 left 和 right 读取资料"
        )["id"]
        decisions = set()
        for count in range(2):
            state = drain(client, [key])[0]
            assert state["status"] == "approval", state
            assert len(remote_calls) == count
            assert state["approval"] not in decisions
            decisions.add(state["approval"])
            post(client, f"/runs/{key}/control/approve")
        run = drain(client, [key])[0]
        assert run["status"] == "success", run
        assert sorted(proposals) == sorted(remote_calls) == ["left", "right"]
        with Session() as db:
            actions = list(db.scalars(select(Record).filter_by(parent=key, kind="native_action")))
            assert len(actions) == 2 and len({r.key for r in actions}) == 2
            assert all(r.data["status"] == "completed" for r in actions)
            assert {r.data["result"] for r in actions} == {"17", "29"}


def test_changed_approved_parameters_never_dispatch(client, monkeypatch):
    from native_fixture import count_words_provider
    from platform_app import connectors

    model = post(client, "/models", name="fixture", model="fixture")
    agent = employee(client, "审批员", model["id"], memory=False)
    service = post(client, "/mcp-demo")
    post(client, f"/mcp/{service['id']}/grants", agent=agent, tool="count_words")
    key = post(client, "/runs", agent=agent, title="计数", instruction="调用 count_words 统计文字")["id"]
    monkeypatch.setattr(gateway, "provider", count_words_provider)
    assert tick_once()
    post(client, f"/runs/{key}/control/approve")
    with Session.begin() as db:
        run = db.get(Run, key)
        approval = db.get(Record, run.data["approval"])
        request = {**approval.data["request"], "args": {"text": "其他参数"}}
        approval.data = {**approval.data, "request": request}
        run.data = {**run.data, "pending": request}
    monkeypatch.setattr(connectors, "exchange", lambda *args, **kwargs: pytest.fail("发生未审批派发"))
    assert tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == "paused" and state["verification_required"]
    assert not any(e["kind"] == "network_dispatch" for e in client.get(f"/runs/{key}/events").json())


def test_parent_effective_model_budget_bounds_child(client):
    from datetime import timedelta

    from fastapi import HTTPException
    from platform_app.db import now
    from platform_app.execution.native_requests import reserve_request

    cheap = post(client, "/models", name="父", model="fixture", limits={"max_calls": 1})
    generous = post(client, "/models", name="子", model="fixture", limits={"max_calls": 10})
    manager, helper = employee(client, "经理", cheap["id"]), employee(client, "编辑", generous["id"])
    team = project(client, [manager, helper])
    parent = post(client, "/runs", title="经理", agent=manager, project=team, instruction="分工")["id"]
    # Both budgets are exercised under one root; the parent is waiting on the child.
    child = post(
        client, "/runs", title="编辑", agent=helper, project=team, parent=parent, instruction="编辑"
    )["id"]
    key, claim = claim_one()
    assert key == parent
    reserve_request(parent, claim, 90, 4096, 128, "planning", operation=parent)
    with Session.begin() as db:
        row = db.get(Run, parent)
        row.status = "waiting"
        row.claim = ""
        row.lease_until = now() - timedelta(seconds=1)
        row.data = {**row.data, "waiting_children": [child]}
    key, claim = claim_one()
    assert key == child
    with pytest.raises(HTTPException, match="预算"):
        reserve_request(child, claim, 90, 4096, 128, "planning", operation=child)
    assert client.get("/runs/" + child).json().get("calls", 0) == 0


def test_failed_task_reassignment_preserves_limits_and_creates_one_run(client, monkeypatch):
    cfg = post(client, "/models", name="fixture", model="fixture", context_window=32000)
    manager, helper = [employee(client, n, cfg["id"], memory=False) for n in ("负责人", "编辑")]
    team = project(client, [manager, helper])
    original = post(
        client,
        "/runs",
        agent=manager,
        project=team,
        title="核对",
        instruction="核对编号",
        limits={"max_calls": 8},
        task_type="资料核对",
    )
    monkeypatch.setattr(gateway, "provider", lambda *_: response({"content": "invalid"}, 11, 5))
    assert tick_once()
    assert client.get("/runs/" + original["id"]).json()["status"] == "failed"
    replacement = post(client, "/runs/" + original["id"] + "/reassign", agent=helper)
    assert post(client, "/runs/" + original["id"] + "/reassign", agent=helper)["id"] == replacement["id"]
    assert replacement["project"] == team and replacement["limits"] == original["limits"]
    assert replacement["task_type"] == original["task_type"] and replacement["agent"] == helper
    monkeypatch.setattr(gateway, "provider", ordinary_response)
    assert tick_once()
    assert client.get("/runs/" + replacement["id"]).json()["status"] == "success"


def test_retry_rechecks_receipts_settled_after_checkpoint(client, monkeypatch):
    from native_fixture import count_words_provider
    from test_platform import drain

    cfg = post(client, "/models", name="fixture", model="fixture")
    agent = employee(client, "核对员", cfg["id"], memory=False)
    conn = post(client, "/mcp-demo")
    post(client, f"/mcp/{conn['id']}/grants", agent=agent, tool="count_words")
    key = post(client, "/runs", agent=agent, title="核对", instruction="调用 count_words 统计文字")["id"]
    monkeypatch.setattr(gateway, "provider", count_words_provider)
    assert drain(client, [key])[0]["status"] == "approval"
    post(client, f"/runs/{key}/control/reject")
    with Session.begin() as db:
        usage = list(db.scalars(select(Record).filter_by(kind="usage", parent=key).order_by(Record.created)))
        assert len(usage) == 2
        db.delete(usage[-1])
    post(client, f"/runs/{key}/control/retry")
    monkeypatch.setattr(gateway, "provider", lambda *_: pytest.fail("已确认的模型请求重复派发"))
    assert tick_once()
    state = client.get("/runs/" + key).json()
    assert state["status"] == "paused" and state["verification_required"] and state["calls"] == 2
