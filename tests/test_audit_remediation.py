import json
import time

import pytest
from fastapi import HTTPException
from platform_app.access import organization
from platform_app.chat_history import advance
from platform_app.context_window import fit_window
from platform_app.db import Record, Run, Session, put
from platform_app.execution.gateway import object_transport
from platform_app.execution.native_requests import finish_request, reserve_request, verified_usage
from platform_app.memory import recall_scope
from platform_app.node_acceptance import OutputContract
from platform_app.worker import claim_one
from platform_app.workflow_rules import Predicate
from sqlalchemy import select
from test_platform import client as client
from test_platform import employee, post


@pytest.mark.parametrize("bad", [None, True, "5", -1, 10**15, 0.5, float("nan"), float("inf")])
def test_invalid_provider_counts(bad):
    for field in ("prompt_tokens", "completion_tokens"):
        usage = {"prompt_tokens": 3, "completion_tokens": 1, field: bad}
        assert verified_usage(usage)[0] is None
    assert (
        verified_usage(
            {"prompt_tokens": 3, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": bad}}
        )[0]
        is None
    )
    assert (
        verified_usage(
            {"prompt_tokens": 3, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 4}}
        )[0]
        is None
    )


@pytest.mark.parametrize("valid", [True, False])
def test_settlement_original_version_and_reserve(client, valid):
    model = post(client, "/models", name="审计", model="fixture")
    agent = employee(client, "结算", model["id"], memory=False)
    key = post(client, "/runs", agent=agent, title="预留", instruction="测试", limits={"max_tokens": 512})[
        "id"
    ]
    _, lease = claim_one()
    reservation = reserve_request(key, lease, 100, 4096, 128, "planning")
    with Session.begin() as db:
        run = db.get(Run, key)
        run.data = {**run.data, "task_plan": {"plan_version": 9}}
    response = {"usage": {"prompt_tokens": 550 if valid else "550", "completion_tokens": 12}}
    for _ in range(2):
        finish_request(key, reservation, time.monotonic(), response)
    events = [e for e in client.get(f"/runs/{key}/events").json() if e["kind"] == "usage"]
    assert len(events) == 1 and events[0]["version"] is None and events[0]["version_state"] == "pending"
    with Session() as db:
        data = db.get(Record, reservation[0]).data
        assert data["usage_state"] == ("known" if valid else "unknown")
        assert data["input_tokens"] == (550 if valid else 100)
        assert data["output_tokens"] == (12 if valid else 128)
    if valid:
        with pytest.raises(HTTPException):
            reserve_request(key, lease, 64, 4096, 64, "replanning")
    else:
        second = reserve_request(key, lease, 64, 4096, 64, "replanning")
        with Session() as db:
            assert db.get(Record, second[0]).data["version"] == 9


def test_composed_rules_and_contract():
    rule = Predicate.model_validate(
        {
            "op": "and",
            "rules": [
                {"op": "eq", "path": "ok", "value": True},
                {
                    "op": "or",
                    "rules": [{"op": "gte", "path": "n", "value": 3}, {"op": "exists", "path": "override"}],
                },
            ],
        }
    )
    assert rule.matches({"ok": True, "n": 3})
    assert not rule.matches({"ok": False, "n": 3, "text": "not approved"})
    for value in ({"n": 4}, {"ok": "false", "n": 4}, {"ok": True, "n": "3"}):
        with pytest.raises(ValueError):
            rule.matches(value)
    schema = {
        "type": "object",
        "required": ["ok", "n"],
        "properties": {"ok": {"type": "boolean"}, "n": {"type": "number", "minimum": 2, "maximum": 3}},
    }
    contract = OutputContract(kind="json", json_schema=schema)
    assert not contract.check('{"ok":false,"n":2}')
    assert all(contract.check(x) for x in ('{"n":3}', '{"ok":true,"n":"3"}', '{"ok":true,"n":1e999}'))
    with pytest.raises(ValueError):
        OutputContract(kind="json", json_schema={"$ref": "https://example.invalid"})
    payload = {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "ok", "schema": {"type": "boolean"}},
        },
        "messages": [],
    }
    wire, (wrapped, needs_value) = object_transport(payload, "json_object")
    assert (
        wire["response_format"] == {"type": "json_object"}
        and needs_value
        and wrapped["required"] == ["value"]
    )
    assert object_transport(payload, "json_schema") == (payload, None)


@pytest.mark.parametrize("count", [100, 500, 1000])
def test_history_cursor_scope_and_corrections(client, count):
    model = post(client, "/models", name="记忆", model="fixture")
    agent = employee(client, "记忆", model["id"], memory=False)
    first, other = [post(client, "/conversations", agent=agent, name=n)["id"] for n in ("甲", "乙")]
    org = organization()
    with Session.begin() as db:
        for i in range(count):
            put(
                db,
                org,
                "chat",
                {"role": "user", "text": "决策：ORION 代码为 SAPPHIRE" if not i else f"今日天气 {i}"},
                agent=agent,
                parent=first,
            )
    base = f"/conversations/{first}/summaries"
    for _ in range(2):
        with Session.begin() as db:
            convo = db.get(Record, first)
            advance(db, convo)
            assert convo.data["summarized_count"] == count - 24
            hits = recall_scope(db, org, "", agent, "ORION", conversation=first)
            assert hits[0].data["text"].endswith("SAPPHIRE")
            assert not recall_scope(db, org, "", agent, "ORION", conversation=other)
            assert not recall_scope(db, org, "other-project", agent, "ORION", conversation=first)
    rows = client.get(base).json()
    assert sum(len(r["sources"]) for r in rows) == count - 24
    fact = next(r for r in rows if r["category"] == "decision")
    url = base + "/" + fact["id"]
    assert client.put(url, json={"text": "ORION 改为琥珀", "version": 1, "pinned": True}).is_success
    assert client.put(url, json={"version": 1, "active": False}).status_code == 409
    with Session.begin() as db:
        current = recall_scope(db, org, "", agent, "ORION", conversation=first)[0]
        assert current.data["text"] == "ORION 改为琥珀"
        recent = [{"role": "user", "content": "普通消息" * 35}] * 24
        refs = [{"id": current.id, "version": 2, "excerpt": current.data["text"]}]
        wire, tokens, meta = fit_window(
            {
                "context_window": 1024,
                "output_reserve": 64,
                "base_url": "http://localhost",
                "model": "fixture",
            },
            [{"role": "system", "content": "资料"}, *recent, {"role": "user", "content": "ORION"}],
            {"早期会话摘录": refs},
        )
        assert meta["excerpt_refs"] == [{"id": current.id, "version": 2}] and tokens < 944
        assert "琥珀" in json.dumps(wire, ensure_ascii=False)
    assert client.put(url, json={"version": 2, "active": False}).is_success
    with Session.begin() as db:
        assert all(r.id != fact["id"] for r in recall_scope(db, org, "", agent, "ORION", conversation=first))
        assert db.scalar(select(Record).filter_by(id=fact["sources"][0])).data["text"].endswith("SAPPHIRE")


@pytest.mark.parametrize(
    ("delivery", "expected"),
    [('{"ok":false}', "no"), ('{"ok":true}', "yes"), ('{"ok":"not true"}', "failed"), ("{}", "failed")],
)
def test_structured_workflow_branch(client, monkeypatch, delivery, expected):
    from native_fixture import ordinary_response, response
    from platform_app.execution import gateway
    from test_platform import drain

    def provider(config, payload, timeout):
        if payload.get("response_format"):
            return ordinary_response(config, payload, timeout)
        return response({"content": delivery}, 10, 8)

    monkeypatch.setattr(gateway, "provider", provider)
    model = post(client, "/models", name="分支", model="fixture", context_window=32000)
    agent = employee(client, "校验", model["id"], memory=False)
    nodes = [{"id": i, "kind": "task", "label": i, "agent": agent} for i in ("s", "yes", "no")]
    nodes.append(
        {
            "id": "switch",
            "kind": "condition",
            "label": "字段判断",
            "condition": {"op": "eq", "path": "ok", "value": True},
        }
    )
    edges = [
        {"id": "in", "source": "s", "target": "switch"},
        *[{"id": "branch" + i, "source": "switch", "target": i, "branch": i} for i in ("yes", "no")],
    ]
    flow = post(client, "/workflows", name="业务规则", nodes=nodes, edges=edges)
    key = post(client, f"/workflows/{flow['id']}/run")["id"]
    states = drain(client, [key])[0]["nodes"]
    if expected == "failed":
        assert states["switch"]["status"] == "failed"
        assert states["yes"]["blocked_by"] == states["no"]["blocked_by"] == ["switch"]
    else:
        assert states["switch"]["branch"] == expected and states[expected]["status"] == "success"


@pytest.mark.parametrize("availability", ["authorized", "missing", "wrong-owner"])
def test_delivery_verifies_authorized_blob(client, availability):
    from types import SimpleNamespace

    from platform_app.execution.crewai_adapter import NativePlanIncomplete
    from platform_app.node_acceptance import accept_delivery
    from platform_app.storage import store

    model = post(client, "/models", name="附件模型", model="fixture")
    agent = employee(client, "交付", model["id"], memory=False)
    key = post(client, "/runs", agent=agent, title="交付", instruction="核对交付物")["id"]
    _, claim = claim_one()
    org = organization()
    with Session.begin() as db:
        artifact = put(
            db,
            org,
            "artifact",
            {"name": "归档.txt"},
            agent="other" if availability == "wrong-owner" else agent,
            parent=key,
        ).id
    if availability != "missing":
        store.write(org, artifact, b"actual content")
    llm = SimpleNamespace(run_id=key, claim_id=claim, guard=lambda db, run: None)
    contract = OutputContract(artifacts=[artifact])
    if availability == "authorized":
        assert accept_delivery(llm, contract, "交付", "报告") == "报告"
    else:
        with pytest.raises(NativePlanIncomplete):
            accept_delivery(llm, contract, "交付", "报告")


def test_object_only_provider_runs_native_plan(client, monkeypatch):
    from native_fixture import planning_response, response
    from platform_app.execution import gateway
    from test_platform import drain

    requests = []

    def answer(config, payload, timeout):
        wire = payload.get("response_format")
        if not wire:
            return response({"content": "H42"}, 5, 3)
        assert wire == {"type": "json_object"}
        schema = json.loads(payload["messages"][-1]["content"].split("：", 1)[1])
        keys = schema["properties"]
        requests.append(list(keys))
        if "steps" in keys:
            return planning_response()
        observation = {
            "step_completed_successfully": True,
            "remaining_plan_still_valid": True,
            "needs_full_replan": False,
            "key_information_learned": "H42",
            "goal_already_achieved": True,
        }
        return response({"content": json.dumps({k: observation[k] for k in keys})}, 5, 3)

    monkeypatch.setattr(gateway, "provider", answer)
    model = post(
        client,
        "/models",
        name="对象协议",
        model="fixture",
        context_window=32000,
        structured_output="json_object",
        streaming=False,
    )
    agent = employee(client, "验收", model["id"], memory=False)
    key = post(client, "/runs", agent=agent, title="编号", instruction="核对归档编号 H42。")["id"]
    result = drain(client, [key])[0]
    assert result["status"] == "success" and result["result"] == "H42", result.get("error")
    assert any("steps" in keys for keys in requests)
