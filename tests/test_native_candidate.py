import time

import pytest
from fastapi import HTTPException
from platform_app.execution.native_requests import finish_request, reserve_request
from platform_app.worker import claim_one, execute
from test_platform import client as client
from test_platform import employee, post


def resources(client):
    model = post(client, "/models", name="验收", model="local")
    return employee(client, "观察员", model["id"])


@pytest.mark.parametrize("decision", ["approve", "reject", "cancel", "revoke"])
def test_offered_native_mcp_proxy_requires_live_approval(client, decision, monkeypatch):
    agent = resources(client)
    service = post(client, "/mcp-demo")
    grant = post(client, f"/mcp/{service['id']}/grants", agent=agent, tool="count_words")
    run = post(client, "/runs", agent=agent, title="文字计数", instruction="count_words 统计文字")["id"]
    from native_fixture import count_words_provider
    from platform_app.execution import gateway
    from platform_app.worker import tick_once

    key = run
    monkeypatch.setattr(gateway, "provider", count_words_provider)
    assert tick_once()
    state = client.get("/runs/" + run).json()
    operation = state["approval"]
    assert state["approval_risk"] == "read"
    assert state["status"] == "approval" and not state.get("steps")

    def events():
        return [e for e in client.get(f"/runs/{key}/events").json() if e["kind"] == "tool_completed"]

    assert not events()
    assert not tick_once()
    if decision == "revoke":
        client.delete("/mcp-grants/" + grant["id"]).raise_for_status()
    post(client, f"/runs/{key}/control/{'approve' if decision == 'revoke' else decision}")
    if decision in {"approve", "revoke"}:
        lease = claim_one()
        execute(*lease)
        execute(*lease)
    assert len(events()) == int(decision == "approve")
    if decision == "approve":
        assert events()[0]["tool_call_id"] == operation


@pytest.mark.parametrize("scenario", ["limit", "cancel", "unknown", "unsettled", "duplicate", "absent_usage"])
def test_native_gateway_fences_actual_requests(client, scenario):
    agent = resources(client)
    key = post(client, "/runs", title="请求计量", instruction="回答", agent=agent, limits={"max_calls": 1})[
        "id"
    ]
    run, claim = claim_one()
    assert key == run

    def reserve():
        return reserve_request(run, claim, 40, 4096, 128, "observation")

    if scenario == "cancel":
        post(client, f"/runs/{key}/control/cancel")
        with pytest.raises(HTTPException):
            reserve()
        return
    first = reserve()
    if scenario != "unsettled":
        receipt = (
            None
            if scenario == "unknown"
            else {}
            if scenario == "absent_usage"
            else {"usage": {"prompt_tokens": 40, "completion_tokens": 0}}
        )
        finish_request(run, first, time.monotonic(), receipt)
        entry = next(e for e in client.get("/telemetry").json() if e["kind"] == "usage")
        assert entry["request_id"] == first[0]
        assert entry["output_tokens"] == (None if scenario in {"unknown", "absent_usage"} else 0)
    if scenario == "duplicate":
        with pytest.raises(ValueError):
            finish_request(run, first, time.monotonic(), {})
    with pytest.raises(HTTPException):
        reserve()
    assert client.get("/runs/" + key).json()["calls"] == 1


def test_native_checkpoint_and_replay_contract():
    from sdk_checkpoint_probe import probe

    report = probe()
    assert report["before_crash"] == ["plan", "step_alpha", "observer", "step_beta"]
    assert report["restored_state"]["platform_preflight_refused"]
    assert report["replay_from_receipts"] == ["plan", "step_alpha", "observer"]
    assert report["denied_replay_operations"][0] == "step_beta"
    assert report["injected_failure"]["result"] == {
        "replans": 1,
        "steps": [[1, "completed"], [2, "failed"], [3, "completed"]],
    }
