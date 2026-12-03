import json

from crewai.utilities.planning_types import StepObservation
from platform_app.execution import gateway
from platform_app.execution.crewai_adapter import execute_native
from platform_app.worker import claim_one, tick_once
from test_platform import client as client
from test_platform import employee, post


def native_fixture(monkeypatch):
    calls = []

    def answer(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            value = json.dumps(
                {
                    "plan": "Verify then deliver",
                    "ready": True,
                    "steps": [
                        {
                            "step_number": 1,
                            "description": "Verify ALPHA",
                            "tool_to_use": None,
                            "depends_on": [],
                        },
                        {
                            "step_number": 2,
                            "description": "Deliver BETA",
                            "tool_to_use": None,
                            "depends_on": [1],
                        },
                    ],
                }
            )
        elif kind == "StepObservation":
            value = StepObservation(
                step_completed_successfully=True,
                key_information_learned="verified",
                remaining_plan_still_valid=True,
            ).model_dump_json()
        else:
            value = "Final Answer: H42"
        calls.append(kind or "step")
        return {
            "choices": [{"message": {"content": value}}],
            "usage": {"prompt_tokens": 25, "completion_tokens": 9},
        }

    monkeypatch.setattr(gateway, "provider", answer)
    return calls


def setup(client):
    model = post(client, "/models", name="fixture", model="fixture", context_window=24000)
    agent = employee(client, "审阅员", model["id"], memory=False)
    return post(client, "/runs", agent=agent, title="核对", instruction="核对编号 H42 并交付。")["id"]


def test_native_planner_and_observer(client, monkeypatch):
    calls = native_fixture(monkeypatch)
    key = setup(client)
    run_id, claim = claim_one()
    assert run_id == key
    assert "H42" in execute_native(key, claim)
    assert calls.count("native_plan") == 1
    assert calls.count("StepObservation") == 2


def test_resume_from_completed_step(client, monkeypatch):
    from crewai.hooks.dispatch import HookAborted

    calls = native_fixture(monkeypatch)
    key = setup(client)
    reserve = gateway.reserve_request

    def interrupt(*args, **kwargs):
        if calls == ["native_plan", "step", "StepObservation"]:
            post(client, f"/runs/{key}/control/pause")
            raise HookAborted("模拟进程在第二步派发前停止")
        return reserve(*args, **kwargs)

    monkeypatch.setattr(gateway, "reserve_request", interrupt)
    tick_once()
    stopped = client.get("/runs/" + key).json()
    assert stopped["status"] == "paused", stopped.get("error")
    assert [s["status"] for s in stopped["task_plan"]["steps"]] == ["completed", "running"]
    monkeypatch.setattr(gateway, "reserve_request", reserve)
    post(client, f"/runs/{key}/control/resume")
    tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "success", run.get("error")
    assert calls.count("native_plan") == 1 and calls.count("StepObservation") == 2
    assert any(e["kind"] == "checkpoint_restored" for e in client.get(f"/runs/{key}/events").json())


def test_approved_action_and_model_receipts_survive_new_claim(client, monkeypatch):
    from platform_app.db import Record, Session
    from sqlalchemy import select

    cfg = post(client, "/models", name="fixture", model="fixture", context_window=24000)
    agent = employee(client, "统计员", cfg["id"], memory=False, tools=["terminal.stats"])
    key = post(client, "/runs", agent=agent, title="文字统计", instruction="统计文本 review")["id"]
    calls = []

    def answer(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            from platform_app.execution.model_step import tool_definitions

            name = next(
                iter(
                    tool_definitions(
                        {"terminal.stats": {"name": "terminal.stats", "description": "", "schema": {}}}
                    )
                )
            )
            msg = {
                "content": json.dumps(
                    {
                        "ready": True,
                        "plan": "统计文字",
                        "steps": [
                            {
                                "step_number": 1,
                                "description": "统计文字",
                                "tool_to_use": name,
                                "depends_on": [],
                            }
                        ],
                    }
                )
            }
        elif kind == "StepObservation":
            msg = {"content": StepObservation(step_completed_successfully=True).model_dump_json()}
        elif payload.get("tools"):
            name = payload["tools"][0]["function"]["name"]
            msg = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "count-1",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps({"text": "review"})},
                    }
                ],
            }
        else:
            msg = {"content": "统计完成"}
        calls.append(kind or ("tool" if payload.get("tools") else "answer"))
        return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 22, "completion_tokens": 9}}

    monkeypatch.setattr(gateway, "provider", answer)
    tick_once()
    pending = client.get("/runs/" + key).json()
    assert pending["status"] == "approval", pending.get("error")
    post(client, f"/runs/{key}/control/approve")
    tick_once()
    tick_once()
    result = client.get("/runs/" + key).json()
    assert result["status"] == "success", result.get("error")
    assert calls.count("tool") == 1 and calls.count("native_plan") == 1
    with Session() as db:
        rows = list(db.scalars(select(Record).filter_by(kind="native_action", parent=key)))
        assert len(rows) == 1 and rows[0].data["status"] == "completed"
    assert not tick_once()
    assert client.post(f"/runs/{key}/control/approve").status_code == 409


def test_unknown_model_receipt_stays_paused_after_another_timeout(client, monkeypatch):
    key = setup(client)
    requests = []

    def disconnect(config, payload, timeout):
        requests.append(True)
        raise TimeoutError()

    monkeypatch.setattr(gateway, "provider", disconnect)
    tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "paused" and run["verification_required"]
    assert client.post(f"/runs/{key}/control/retry").status_code == 409
    assert not tick_once()
    assert post(client, f"/runs/{key}/control/resume")["status"] == "queued"
    assert tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "paused" and run["verification_required"]
    assert len(requests) == run["calls"] == 2


def test_hard_exit_after_first_observation(client, monkeypatch):
    """Kill the owning interpreter, then reclaim its expired PostgreSQL lease."""
    import os
    import subprocess
    import sys
    from datetime import timedelta

    from platform_app.db import Run, Session, now

    key = setup(client)
    child = """
import os
from test_engine_release import native_fixture
from pytest import MonkeyPatch
from platform_app.execution import gateway
from platform_app.worker import tick_once
patch=MonkeyPatch()
calls=native_fixture(patch)
reserve=gateway.reserve_request
def cut(*args,**kwargs):
    if calls == ['native_plan','step','StepObservation']:
        os._exit(73)
    return reserve(*args,**kwargs)
patch.setattr(gateway,'reserve_request',cut)
tick_once()
"""
    result = subprocess.run(
        [sys.executable, "-c", child],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(["backend", "tests", "scripts"])},
        timeout=40,
    )
    assert result.returncode == 73
    with Session.begin() as db:
        row = db.get(Run, key, with_for_update=True)
        assert row.status == "running"
        assert [s["status"] for s in row.data["task_plan"]["steps"]] == ["completed", "running"]
        from platform_app.access import decrypt
        from platform_app.execution.checkpoint import scoped

        checkpoint = scoped(db, row, "native_checkpoint", row.id + ":task")
        stored = json.loads(decrypt(checkpoint.data["sealed"]))["state"]["todos"]["items"]
        assert [s["status"] for s in stored] == ["completed", "pending"]
        row.lease_until = now() - timedelta(seconds=1)
    calls = native_fixture(monkeypatch)
    tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "success", run.get("error")
    assert "native_plan" not in calls and calls.count("StepObservation") == 1


def test_reservations_allow_parallel_lanes_without_exceeding_budget(client):
    import time
    from concurrent.futures import ThreadPoolExecutor

    from fastapi import HTTPException
    from platform_app.execution.native_requests import finish_request, reserve_request

    cfg = post(client, "/models", name="模型", model="fixture")
    agent = employee(client, "预算员", cfg["id"], memory=False)
    key = post(client, "/runs", agent=agent, title="预算", instruction="预算", limits={"max_calls": 2})["id"]
    _, claim = claim_one()

    def request(i):
        try:
            return reserve_request(key, claim, 100, 4096, 128, "execution", operation=key + str(i))
        except HTTPException as exc:
            assert exc.status_code == 409
            return None

    with ThreadPoolExecutor(4) as pool:
        settled = list(filter(None, pool.map(request, range(4))))
    assert len(settled) == 2
    for reservation in settled:
        finish_request(
            key,
            reservation,
            time.monotonic(),
            {"usage": {"prompt_tokens": 80, "completion_tokens": 10}},
            receipt="{}",
        )
    assert client.get("/runs/" + key).json()["calls"] == 2


def test_migration_fences_legacy_leases_and_preserves_history(client):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from platform_app.db import Session
    from sqlalchemy import text

    module = importlib.util.spec_from_file_location(
        "cutover", Path("backend/migrations/versions/0002_native_engine.py")
    )
    migration = importlib.util.module_from_spec(module)
    module.loader.exec_module(migration)
    with Session.begin() as db:
        db.execute(
            text(
                "CREATE TEMP TABLE runs (id int, status text, data json, claim text, lease_until timestamptz) ON COMMIT DROP"
            )
        )
        insert = text("INSERT INTO runs VALUES (:id,:status,CAST(:data AS json),'old',now())")
        db.execute(
            insert,
            [
                {
                    "id": 1,
                    "status": "success",
                    "data": json.dumps({"result": "H42", "execution_mode": "direct"}),
                },
                {"id": 2, "status": "approval", "data": json.dumps({"approval": "signed"})},
                {
                    "id": 3,
                    "status": "running",
                    "data": json.dumps({"engine": "crewai.flow", "nodes": {"x": 1}}),
                },
            ],
        )
        rows = text("SELECT id,status,data,claim,lease_until FROM pg_temp.runs ORDER BY id")
        with Operations.context(MigrationContext.configure(db.connection())):
            migration.upgrade()
            closed, approved, inflight = db.execute(rows).all()
            assert closed.status == "success" and closed.data["result"] == "H42"
            assert approved.status == "paused" and approved.data["approval"] == "signed"
            assert inflight.status == "paused" and inflight.claim == "" and inflight.lease_until is None
            migration.downgrade()
            closed, approved, inflight = db.execute(rows).all()
            assert closed.data == {"result": "H42", "execution_mode": "direct"}
            assert approved.status == "approval" and approved.data == {"approval": "signed"}
            assert inflight.status == "queued" and inflight.data == {
                "engine": "crewai.flow",
                "nodes": {"x": 1},
            }


def test_native_delegate_and_authorized_handoff(client, monkeypatch):
    from test_platform import project

    cfg = post(client, "/models", name="delegate", model="fixture", context_window=24000)
    leader = employee(client, "负责人", cfg["id"], memory=False)
    helper = employee(client, "编辑", cfg["id"], memory=False)
    team = project(client, [leader, helper])
    key = post(client, "/runs", agent=leader, project=team, title="委派", instruction="委派给编辑，核对档案")[
        "id"
    ]
    delegated = []

    def respond(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        text = json.dumps(payload["messages"], ensure_ascii=False)
        if kind == "native_plan":
            is_parent = "委派给编辑，核对档案" in text
            step = {
                "step_number": 1,
                "description": "交由编辑处理" if is_parent else "交付编号",
                "tool_to_use": "delegate" if is_parent else None,
                "depends_on": [],
            }
            msg = {"content": json.dumps({"plan": "完成任务", "ready": True, "steps": [step]})}
        elif kind == "StepObservation":
            msg = {"content": StepObservation(step_completed_successfully=True).model_dump_json()}
        elif payload.get("tool_choice", {}).get("function", {}).get("name") == "delegate":
            delegated.append(True)
            msg = {
                "content": "",
                "tool_calls": [
                    {
                        "id": "delegate1",
                        "type": "function",
                        "function": {
                            "name": "delegate",
                            "arguments": json.dumps(
                                {"agent": helper, "text": "核对编号 H42", "task_type": "通用"}
                            ),
                        },
                    }
                ],
            }
        else:
            msg = {"content": "H42"}
        return {"choices": [{"message": msg}], "usage": {"prompt_tokens": 21, "completion_tokens": 9}}

    monkeypatch.setattr(gateway, "provider", respond)
    for _ in range(10):
        if not tick_once():
            break
    run = client.get("/runs/" + key).json()
    assert run["status"] == "success", run.get("error")
    assert delegated == [True]
    from platform_app.db import Run, Session
    from sqlalchemy import select

    with Session() as db:
        child = db.scalars(select(Run).filter_by(parent=key)).one()
        assert child.status == "success" and child.data["engine"] == run["engine"]
        assert child.agent == helper and child.project == team and child.org


def test_external_success_before_receipt_is_not_redispatched(client, monkeypatch):
    import os
    import subprocess
    import sys
    from datetime import timedelta

    import pytest
    from platform_app import connectors
    from platform_app.db import DATA, Record, Run, Session, now

    cfg = post(client, "/models", name="fixture", model="fixture")
    agent = employee(client, "资料员", cfg["id"], memory=False)
    service = post(client, "/mcp-demo")
    post(client, f"/mcp/{service['id']}/grants", agent=agent, tool="count_words")
    key = post(client, "/runs", agent=agent, title="统计", instruction="count_words 统计文字")["id"]
    from native_fixture import count_words_provider

    monkeypatch.setattr(gateway, "provider", count_words_provider)
    assert tick_once()
    assert client.get("/runs/" + key).json()["status"] == "approval"
    post(client, f"/runs/{key}/control/approve")
    marker = DATA / ("external-fixture-" + key)
    program = """
import os,sys
from platform_app.api import app
from platform_app import connectors
from platform_app.worker import tick_once
async def external(*args,**kwargs):
    with open(sys.argv[1],'x') as receipt:
        receipt.write('accepted')
        receipt.flush()
        os.fsync(receipt.fileno())
    os._exit(72)
connectors.exchange=external
tick_once()
"""
    result = subprocess.run(
        [sys.executable, "-c", program, str(marker)], timeout=40, env={**os.environ, "PYTHONPATH": "backend"}
    )
    assert result.returncode == 72 and marker.read_text() == "accepted"
    with Session.begin() as db:
        run = db.get(Run, key, with_for_update=True)
        assert db.get(Record, run.data["approval"]).data["status"] == "dispatching"
        run.lease_until = now() - timedelta(seconds=1)

    async def duplicate(*args, **kwargs):
        pytest.fail("已确认外部接收后发生重复派发")

    monkeypatch.setattr(connectors, "exchange", duplicate)
    tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "paused" and run["verification_required"] and "待核实" in run["error"]
    assert client.post(f"/runs/{key}/control/retry").status_code == 409
    marker.unlink()


def test_retired_input_never_routes_tasks(client):
    cfg = post(client, "/models", name="fixture", model="fixture")
    agent = employee(client, "审阅员", cfg["id"], memory=False)
    payload = {"agent": agent, "title": "核对", "instruction": "核对编号"}
    for fields in ({}, {"execution_mode": "direct"}, {"execution_mode": "planned"}):
        row = post(client, "/runs", **payload, **fields)
        assert row["engine"] == "crewai.agent_executor/1" and "execution_mode" not in row
    assert client.post("/runs", json={**payload, "execution_mode": "fallback"}).status_code == 422
    assert (
        "execution_mode"
        not in client.get("/openapi.json").json()["components"]["schemas"]["RunInput"]["properties"]
    )
