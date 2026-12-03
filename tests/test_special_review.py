import json

import pytest
from native_fixture import ordinary_response, response
from platform_app.access import decrypt, encrypt
from platform_app.db import Run, Session
from platform_app.execution import checkpoint, gateway
from platform_app.execution.state import VerificationRequired
from platform_app.node_acceptance import OutputContract
from platform_app.worker import tick_once
from test_engine_release import setup
from test_platform import client as client
from test_platform import drain, employee, post


def test_sdk_signature_diagnostic(monkeypatch):
    checkpoint.verify_sdk.cache_clear()
    checkpoint.verify_sdk()
    monkeypatch.setattr(checkpoint.AgentExecutor, "_trigger_replan", lambda self: None)
    checkpoint.verify_sdk.cache_clear()
    with pytest.raises(VerificationRequired, match="_trigger_replan"):
        checkpoint.verify_sdk()


def test_checkpoint_readers(client, monkeypatch):
    monkeypatch.setattr(gateway, "provider", ordinary_response)
    key = setup(client)
    tick_once()
    with Session.begin() as db:
        run = db.get(Run, key)
        assert run.status == "success", run.data.get("error")
        row = checkpoint.scoped(db, run, "native_checkpoint", key + ":task")
        payload = json.loads(decrypt(row.data["sealed"]))
        assert payload["format_version"] == 2 and payload["receipts"]
        for generation in (2, None, 3):
            data = dict(payload)
            if generation is None:
                del data["format_version"]
            else:
                data["format_version"] = generation
            row.data = {**row.data, "sealed": encrypt(json.dumps(data))}
            if generation == 3:
                with pytest.raises(VerificationRequired, match="格式版本"):
                    checkpoint.checked_state(db, run, row, data["identity"], "task")
            else:
                state = checkpoint.checked_state(db, run, row, data["identity"], "task")
                assert state.todos.items[0].id == data["state"]["todos"]["items"][0]["id"]


@pytest.mark.parametrize(
    ("value", "ok"),
    [('{"ok":false}', True), ('{"ok":true}', False), ('{"ok":false,"ok":false}', False), ("[]", False)],
)
def test_structured_business_contract(value, ok):
    contract = OutputContract(kind="json", equals='{"ok":false}', required_key="ok")
    assert (not contract.check(value)) == ok


@pytest.mark.parametrize("mode", ["valid", "repair", "exhausted", "review", "timeout"])
def test_workflow_delivery_gate(client, monkeypatch, mode):
    def answer(config, payload, timeout):
        schema = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if schema == "NodeVerdict":
            if mode == "timeout":
                raise TimeoutError("review deadline")
            return response({"content": '{"accepted":false,"reason":"缺少来源"}'}, 7, 3)
        if mode == "repair" and "已有结果" in payload["messages"][-1]["content"]:
            return response({"content": "42"}, 7, 3)
        if schema:
            return ordinary_response(config, payload, timeout)
        return response({"content": "42" if mode in {"valid", "review", "timeout"} else "41"}, 7, 3)

    monkeypatch.setattr(gateway, "provider", answer)
    model = post(client, "/models", name="fixture", model="fixture", context_window=32000)
    agent = employee(client, "验收", model["id"], memory=False)
    contract = {
        "kind": "number",
        "equals": "42",
        "corrections": int(mode in {"repair", "exhausted"}),
        "review": "核对来源" if mode in {"review", "timeout"} else "",
    }
    graph = post(
        client,
        "/workflows",
        name="验收",
        nodes=[
            {"id": "a", "kind": "task", "label": "交付", "agent": agent, "contract": contract},
            {"id": "b", "kind": "condition", "label": "检查", "text": "42"},
        ],
        edges=[{"id": "ab", "source": "a", "target": "b"}],
    )
    key = post(client, f"/workflows/{graph['id']}/run")["id"]
    if mode == "timeout":
        for _ in range(8):
            tick_once()
        nodes = client.get("/runs/" + key).json()["nodes"]
        assert nodes["a"]["status"] == "paused" and "b" not in nodes
        return
    run = drain(client, [key])[0]
    first = run["nodes"]["a"]
    acceptance = first["acceptance"]
    assert acceptance["corrections"] == contract["corrections"]
    if mode in {"valid", "repair"}:
        assert run["status"] == "success" and acceptance["status"] == "accepted"
        assert run["nodes"]["b"]["branch"] == "yes"
    else:
        assert run["status"] == "failed" and acceptance["status"] == "rejected" and acceptance["reason"]
        assert run["nodes"]["b"]["blocked_by"] == ["a"]
    calls = client.get(f"/runs/{first['run']}/events").json()
    assert sum(e["kind"] == "usage" and e.get("retry") is True for e in calls) == contract["corrections"]


def test_restart_at_synthesis_keeps_final_todo(client, monkeypatch):
    from crewai.hooks.dispatch import HookAborted

    calls = []
    original = gateway.reserve_request

    def stop(*args, **kwargs):
        if args[5] == "synthesis":
            post(client, f"/runs/{args[0]}/control/pause")
            raise HookAborted("中断于原生汇总前")
        calls.append(args[5])
        return original(*args, **kwargs)

    monkeypatch.setattr(gateway, "provider", ordinary_response)
    monkeypatch.setattr(gateway, "reserve_request", stop)
    key = setup(client)
    assert tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "paused" and all(s["status"] == "completed" for s in run["task_plan"]["steps"])
    used = run["calls"]
    monkeypatch.setattr(gateway, "reserve_request", original)
    post(client, f"/runs/{key}/control/resume")
    assert tick_once()
    run = client.get("/runs/" + key).json()
    assert run["status"] == "success" and run["result"] == "H42" and run["calls"] == used + 1
    assert calls.count("execution") == 1


def test_remote_contract_conflict_and_replay(tmp_path, monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from platform_app.connectors import exchange
    from test_mcp_write_recovery import rows, service

    path = tmp_path / "ledger.sqlite"
    operation = "1" * 64
    with service(path, keyed=True, read_only=False) as (origin, _, release):
        url = origin + "/mcp"
        monkeypatch.setenv("PLATFORM_MCP_URLS", url)
        release.set()

        def call(value, lookup=False):
            return asyncio.run(
                exchange(
                    url,
                    "append_record",
                    {"value": value},
                    operation_key=operation,
                    require_keyed_contract=True,
                    lookup_receipt=lookup,
                )
            )

        assert call("alpha") == call("alpha") == call("alpha", True)
        with pytest.raises(HTTPException):
            call("different")
        with pytest.raises(HTTPException):
            call("different", True)
        assert [c["outcome"] for c in rows(path, "calls")] == ["inserted", "deduplicated"]
        assert len(rows(path, "writes")) == 1


def test_history_extracts_verbatim_constraints_beyond_prefix():
    from platform_app.context import history_excerpt

    original = "普通说明。" * 90 + "归档编号 H42。审批尚未通过。禁止再次写入。"
    spans = history_excerpt(original)
    assert len(spans) == 3
    assert [s["quote"] for s in spans] == ["归档编号 H42", "审批尚未通过", "禁止再次写入"]
    assert all(original[s["offset"] :].startswith(s["quote"]) for s in spans)


def test_failed_required_path_blocks_join_even_with_successful_input(client, monkeypatch):
    monkeypatch.setattr(gateway, "provider", ordinary_response)
    model = post(client, "/models", name="fixture", model="fixture", context_window=32000)
    agent = employee(client, "检查员", model["id"], memory=False)
    nodes = [
        {"id": "bad", "kind": "task", "agent": agent, "label": "错误编号", "contract": {"equals": "other"}},
        {"id": "ok", "kind": "task", "agent": agent, "label": "正常编号"},
        {"id": "via", "kind": "condition", "text": "H42", "label": "条件"},
        {"id": "join", "kind": "task", "agent": agent, "label": "合并"},
    ]
    edges = [
        {"id": a + b, "source": a, "target": b} for a, b in [("bad", "via"), ("via", "join"), ("ok", "join")]
    ]
    flow = post(client, "/workflows", name="检查必需依赖", nodes=nodes, edges=edges)
    key = post(client, f"/workflows/{flow['id']}/run")["id"]
    result = drain(client, [key])[0]
    assert result["status"] == "failed" and result["nodes"]["ok"]["status"] == "success"
    assert result["nodes"]["join"]["blocked_by"] == ["via"] and "run" not in result["nodes"]["join"]


def test_exact_copy_uses_one_authorized_handoff_only():
    from platform_app.node_acceptance import workflow_contract

    prompt = "原样返回交接内容。"
    material = {"授权通讯": [{"mode": "交接", "text": "Z-19"}]}
    assert workflow_contract({}, prompt, material).check("Z-20")
    assert not workflow_contract({}, prompt, material).check("Z-19")
    assert not workflow_contract({}, "请分析交接内容", material).equals
    assert not workflow_contract({}, prompt, {**material, "上游结果": [{"text": "Z-22"}]}).equals
