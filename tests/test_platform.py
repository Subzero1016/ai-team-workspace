import hashlib
import json
import os
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from platform_app import models
from platform_app.api import app
from platform_app.db import DATA, Event, Record, Run, Session, now
from platform_app.models import Completion
from platform_app.worker import claim_one, execute, tick_once
from sqlalchemy import delete, select, text


@pytest.fixture
def client(monkeypatch):
    token = uuid.uuid4().hex
    org = hashlib.sha256(token.encode()).hexdigest()
    monkeypatch.setenv("PLATFORM_ORG", org)
    monkeypatch.setenv("REDIS_URL", "")
    with TestClient(app) as api:
        assert api.get("/health").json()["database"] == "postgresql"
        yield api
    with Session.begin() as db:
        db.execute(delete(Event).where(Event.run.in_(select(Run.id).filter_by(org=org))))
        db.execute(delete(Run).filter_by(org=org))
        db.execute(delete(Record).filter_by(org=org))
    for directory in ("artifacts", "vectors"):
        shutil.rmtree(DATA / directory / org, ignore_errors=True)


def post(client, path, **body):
    result = client.post(path, json=body)
    assert result.is_success, result.text
    return result.json()


def employee(client, name, connection, **options):
    return post(client, "/agents", name=name, role=name, connection=connection, **options)["id"]


def project(client, agents, name="项目"):
    row = post(client, "/projects", name=name, leader=agents[0])
    for agent in agents[1:]:
        result = client.put(f"/projects/{row['id']}/members/{agent}", json={})
        assert result.is_success, result.text
    return row["id"]


def drain(client, runs, workers=1):
    def job(key):
        for _ in range(180):
            result = client.get(f"/runs/{key}").json()
            if result["status"] in {"success", "failed", "cancelled", "approval", "paused"}:
                return result
            if not tick_once():
                time.sleep(0.02)
        raise AssertionError(result)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(job, runs))


def test_parallel_conversations_real_postgres_lancedb(client, monkeypatch):
    model = post(client, "/models", name="同一连接", model="fixture", api_key="test-secret")
    assert "secret" not in model and "api_key" not in model
    a = employee(client, "A", model["id"])
    b = employee(client, "B", model["id"])
    p1, p2 = project(client, [a, b], "P1"), project(client, [a], "P2")
    post(client, "/memory", project=p1, agent=a, text="ISOLATED-ALPHA")
    post(client, "/memory", project=p1, agent=b, text="ISOLATED-BETA")
    assert client.get(f"/memory?agent={a}&project={p2}").json() == []

    class Verifier:
        def complete(self, config, messages, *, stream=None, **kwargs):
            serialized = json.dumps(messages, ensure_ascii=False)
            expected = "ALPHA" if "marker-a" in serialized else "BETA" if "marker-b" in serialized else ""
            if not expected:
                assert "ISOLATED-" not in serialized
            else:
                assert f"ISOLATED-{expected}" in serialized
                assert f"ISOLATED-{'BETA' if expected == 'ALPHA' else 'ALPHA'}" not in serialized
            if stream:
                stream(f"reply-{expected}")
            return Completion(f"reply-{expected}", 31, 7, 1)

    monkeypatch.setattr(models, "adapter", Verifier())

    def enqueue(index):
        agent = a if index % 2 == 0 else b
        side = "a" if agent == a else "b"
        conversation = post(client, "/conversations", name=f"测试{index}", agent=agent, project=p1)["id"]
        row = post(
            client,
            "/runs",
            title=f"测试 {index}",
            instruction=f"marker-{side}",
            project=p1,
            agent=agent,
            conversation=conversation,
        )
        return row["id"], conversation, side

    with ThreadPoolExecutor(max_workers=10) as pool:
        jobs = list(pool.map(enqueue, range(100)))
    outcomes = drain(client, [job[0] for job in jobs], workers=8)
    for result, (_, conversation, side) in zip(outcomes, jobs, strict=True):
        assert result["status"] == "success", result
        expected = "reply-ALPHA" if side == "a" else "reply-BETA"
        assert client.get(f"/conversations/{conversation}/chat").json()[-1]["text"] == expected
        events = client.get(f"/runs/{result['id']}/events").json()
        usage = next(row for row in events if row["kind"] == "usage" and row["phase"] == "execution")
        assert usage["input_tokens"] == 31 and usage["output_tokens"] == 7
        assert next(row for row in events if row["kind"] == "delta")["text"] == expected
    wrong = client.post(
        "/runs",
        json={"agent": b, "project": p2, "conversation": jobs[0][1], "title": "越界", "instruction": "读取"},
    )
    assert wrong.status_code in (403, 404)
    isolated = post(client, "/runs", project=p2, agent=a, title="隔离", instruction="check project")
    assert drain(client, [isolated["id"]])[0]["status"] == "success"


def test_messages_publication_and_artifact_acl(client, monkeypatch):
    cfg = post(client, "/models", name="连接", model="fixture")
    a, b = [employee(client, name, cfg["id"], tools=["file.read", "file.write"]) for name in ["A", "B"]]
    p1, p2 = project(client, [a, b], "A"), project(client, [b], "B")
    post(client, "/memory", project=p1, agent=a, text="ALPHA PRIVATE")
    result = client.post(
        f"/artifacts?project={p1}&agent={a}", files={"file": ("brief.txt", b"AUTHORIZED FILE")}
    )
    assert result.is_success, result.text
    file_id = result.json()["id"]
    payload = dict(sender=a, recipients=[b], text="TRANSFER ONLY", nonce="once", attachments=[file_id])
    message = post(client, f"/projects/{p1}/messages", **payload)
    assert post(client, f"/projects/{p1}/messages", **payload)["id"] == message["id"]
    assert len(client.get(f"/projects/{p1}/messages").json()) == 1
    assert client.post(f"/projects/{p2}/messages", json=payload).status_code == 403
    assert (
        client.post(
            "/runs", json=dict(title="跨项目", instruction="读取", agent=b, project=p2, attachments=[file_id])
        ).status_code
        == 404
    )
    assert client.get(f"/artifacts/{file_id}/download").status_code == 200
    assert client.get(f"/memory?project={p1}&q=TRANSFER").json() == []
    assert client.post("/memory", json={"project": p1, "text": "root write"}).status_code == 403
    pub = post(
        client,
        "/publications",
        project=p1,
        scope="project",
        source_id=message["id"],
        source_type="message",
        text=message["text"],
    )
    assert client.get(f"/memory?project={p1}&q=TRANSFER").json() == []
    post(client, f"/publications/{pub['id']}/approve")
    assert client.get(f"/memory?project={p1}&q=TRANSFER").json()[0]["publication"] == pub["id"]
    assert client.get(f"/memory?project={p2}&q=TRANSFER").json() == []

    class ToolFixture:
        def complete(self, config, messages, **kwargs):
            content = json.dumps(messages, ensure_ascii=False)
            assert "ALPHA PRIVATE" not in content
            if "skill denied" in content:
                raise AssertionError
            if "ungranted" in content:
                return Completion(
                    json.dumps({"action": "tool", "tool": "file.read", "args": {"id": file_id}}), 9, 13, 2
                )
            assert "TRANSFER ONLY" in content
            if "AUTHORIZED FILE" not in content:
                return Completion(
                    json.dumps({"action": "tool", "tool": "file.read", "args": {"id": file_id}}), 9, 13, 2
                )
            if "成果文件已保存" not in content:
                action = {
                    "action": "tool",
                    "tool": "file.write",
                    "args": {"name": "delivery.txt", "text": "完成"},
                }
                return Completion(json.dumps(action), 9, 13, 2)
            return Completion("delivered", 9, 8, 2)

    monkeypatch.setattr(models, "adapter", ToolFixture())
    blocked = post(client, "/runs", title="权限测试", instruction="ungranted", agent=b, project=p2)
    assert drain(client, [blocked["id"]])[0]["status"] == "failed"
    permitted = post(
        client,
        "/runs",
        title="合法引用",
        instruction="处理附件",
        agent=b,
        project=p1,
        messages=[message["id"]],
    )
    waiting = drain(client, [permitted["id"]])[0]
    assert waiting["status"] == "approval" and waiting["pending"]["tool"] == "file.write"
    assert client.post("/runs/" + permitted["id"] + "/control/approve").is_success
    assert drain(client, [permitted["id"]])[0]["result"] == "delivered"
    delivery = next(
        row for row in client.get(f"/artifacts?project={p1}").json() if row["parent"] == permitted["id"]
    )
    assert client.get(f"/artifacts/{delivery['id']}/download").text == "完成"
    assert client.get(f"/projects/{p1}/messages").json()[0]["delivery"][b] == "processed"
    post(client, f"/publications/{pub['id']}/revoke")
    assert client.get(f"/memory?project={p1}&q=TRANSFER").json() == []
    assert client.delete(f"/projects/{p1}/members/{b}").is_success
    refused = client.post("/runs", json={"title": "撤权", "instruction": "处理", "agent": b, "project": p1})
    assert refused.status_code == 403


def test_queue_approval_restart_and_workflow(client, monkeypatch):
    cfg = post(client, "/models", name="连接", model="fixture")
    a = employee(client, "组织者", cfg["id"], tools=["terminal.stats"])
    b = employee(client, "编辑", cfg["id"])
    p = project(client, [a, b])

    from native_fixture import invoke_tool, native_plan, ordinary_response, response, step
    from platform_app.execution import gateway
    from platform_app.execution.model_step import tool_definitions

    stats = next(
        iter(
            tool_definitions(
                {"terminal.stats": {"name": "terminal.stats", "description": "", "schema": {}}}
            )
        )
    )

    def fixture(config, payload, timeout):
        prompt = json.dumps(payload["messages"], ensure_ascii=False)
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            name = stats if "statistics" in prompt else "delegate" if "交由同事复核" in prompt else None
            return native_plan(step(1, name))
        if kind:
            return ordinary_response(config, payload, timeout)
        choice = payload.get("tool_choice", {}).get("function", {}).get("name")
        if choice == "delegate":
            return invoke_tool("delegate", {"agent": b, "task_type": "复核", "text": "child work"})
        if choice == stats:
            return invoke_tool(stats, {"text": "test text"})
        answer = (
            "verified summary"
            if "verified child" in prompt
            else "verified child"
            if "child work" in prompt
            else "completed"
        )
        return response({"content": answer}, 11, 13)

    monkeypatch.setattr(gateway, "provider", fixture)
    run = post(client, "/runs", title="审批", agent=a, project=p, instruction="statistics")
    key, claim = claim_one()
    assert key == run["id"]
    # A claim left behind by a terminated worker is recovered by another worker.
    with Session.begin() as db:
        db.execute(
            text("UPDATE runs SET lease_until=:expired WHERE id=:id"),
            {"expired": now() - timedelta(seconds=1), "id": key},
        )
    resumed = drain(client, [key])[0]
    assert resumed["status"] == "approval"
    post(client, f"/runs/{key}/control/approve")
    assert client.post(f"/runs/{key}/control/approve").status_code == 409
    assert drain(client, [key])[0]["status"] == "success"
    assert any(row["kind"] == "recovered" for row in client.get(f"/runs/{key}/events").json())
    execute(key, claim)
    assert len([row for row in client.get("/audit").json() if row["action"] == "tool.execute"]) == 1
    policy = f"/projects/{p}/members/{a}"
    assert client.put(policy, json={"delegate_types": ["调研"]}).is_success
    blocked = post(client, "/runs", title="受限委派", agent=a, project=p, instruction="交由同事复核")
    assert "无权委派" in drain(client, [blocked["id"]])[0]["error"]
    assert client.get(f"/projects/{p}/messages").json() == []
    assert client.put(policy, json={"delegate_types": ["复核"]}).is_success
    managed = post(client, "/runs", title="分工", agent=a, project=p, instruction="交由同事复核")
    assert drain(client, [managed["id"]])[0]["result"] == "verified summary"
    messages = client.get(f"/projects/{p}/messages").json()
    assert [row["mode"] for row in messages] == ["委派", "完成"]
    denied = post(client, "/runs", title="拒绝", agent=a, project=p, instruction="statistics")
    assert drain(client, [denied["id"]])[0]["status"] == "approval"
    assert post(client, f"/runs/{denied['id']}/control/reject")["status"] == "failed"
    graph = post(
        client,
        "/workflows",
        name="流程",
        project=p,
        nodes=[
            {"id": "a", "kind": "task", "label": "一", "agent": a, "text": "first"},
            {"id": "c", "kind": "condition", "label": "判断", "text": "completed"},
            {"id": "b", "kind": "task", "label": "二", "agent": b, "text": "second"},
        ],
        edges=[
            {"id": "a-c", "source": "a", "target": "c"},
            {"id": "c-b", "source": "c", "target": "b", "branch": "yes"},
        ],
    )
    workflow = post(client, f"/workflows/{graph['id']}/run")
    final = drain(client, [workflow["id"]])[0]
    assert final["status"] == "success", final
    assert final["nodes"]["c"]["branch"] == "yes"
    assert final["nodes"]["b"]["status"] == "success"
    assert client.get(f"/workflows/{graph['id']}/versions").json()[0]["version"] == 1


@pytest.mark.skipif(not os.getenv("TEST_REAL_MODEL"), reason="未指定真实模型服务")
def test_real_crewai_model(client):
    connection = post(
        client,
        "/models",
        name="真实模型",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=os.getenv("TEST_REAL_BASE_URL", "https://api.openai.com/v1"),
        api_key=os.getenv("TEST_REAL_API_KEY", ""),
    )
    a = employee(
        client, "A", connection["id"], prompt="Repeat the identifier the user asks for. Answer briefly."
    )
    b = employee(
        client, "B", connection["id"], prompt="Repeat the identifier the user asks for. Answer briefly."
    )
    for employee_id, word in [(a, "ALPHA17"), (b, "BETA29")]:
        conversation = post(client, "/conversations", name=word, agent=employee_id)
        job = post(
            client,
            "/runs",
            title=word,
            instruction=f"Reply with exactly the word {word}",
            agent=employee_id,
            conversation=conversation["id"],
        )
        result = drain(client, [job["id"]])[0]
        assert result["status"] == "success", result
        assert word in "".join(result["result"].upper().split()), result
        assert client.get(f"/conversations/{conversation['id']}/chat").json()[-1]["text"] == result["result"]
        events = client.get(f"/runs/{job['id']}/events").json()
        assert any(row["kind"] == "delta" for row in events)
        assert any(row["kind"] == "usage" and row["output_tokens"] > 0 for row in events)


def test_private_context_transfer_is_reviewed_and_cancelled(client, monkeypatch):
    cfg = post(client, "/models", name="连接", model="fixture")
    a = employee(client, "A", cfg["id"])
    b = employee(client, "B", cfg["id"])
    p = project(client, [a, b])
    post(client, "/memory", agent=a, project=p, text="private-detail")

    class OutboundFixture:
        def complete(self, config, messages, **kwargs):
            assert "private-detail" in messages[-1]["content"]
            answer = {"action": "message", "agent": b, "text": "private-detail", "mode": "回复"}
            return Completion(json.dumps(answer), 11, 9, 4)

    monkeypatch.setattr(models, "adapter", OutboundFixture())
    task = post(client, "/runs", title="审核", instruction="工作问题", project=p, agent=a)
    run = drain(client, [task["id"]])[0]
    assert run["status"] == "approval", run
    assert client.get(f"/projects/{p}/messages").json() == []
    assert post(client, f"/runs/{run['id']}/control/cancel")["status"] == "cancelled"
    assert client.post(f"/runs/{run['id']}/control/approve").status_code == 409
    assert client.get(f"/projects/{p}/messages").json() == []


def test_distinct_model_bindings(client, monkeypatch):
    configs = [
        post(client, "/models", name=name, model=name, api_key=f"key-{name}")
        for name in ("model-a", "model-b")
    ]

    class VerifyBinding:
        def complete(self, config, messages, **kwargs):
            return Completion(config["model"], 5, 6, 1)

    monkeypatch.setattr(models, "adapter", VerifyBinding())
    for cfg in configs:
        agent = employee(client, cfg["name"], cfg["id"])
        task = post(client, "/runs", title="检查绑定", agent=agent, instruction="检查")
        result = drain(client, [task["id"]])[0]
        assert result["result"] == cfg["model"]
        usage = next(row for row in client.get(f"/runs/{task['id']}/events").json() if row["kind"] == "usage")
        assert usage["model"] == cfg["id"]
    assert all(
        "secret" not in row and "api_key" not in row and row["has_key"]
        for row in client.get("/models").json()
    )


@pytest.mark.skipif(not os.getenv("TEST_REAL_MODEL"), reason="需要真实模型服务")
def test_real_three_employee_handoff(client):
    model = post(
        client,
        "/models",
        name="团队验收",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=os.getenv("TEST_REAL_BASE_URL", "https://api.openai.com/v1"),
        api_key=os.getenv("TEST_REAL_API_KEY", ""),
    )
    manager, researcher, editor = [employee(client, name, model["id"]) for name in ("经理", "调研员", "编辑")]
    team = project(client, [manager, researcher, editor])
    nodes = [
        {"id": "plan", "agent": manager, "text": "给调研员一条简短任务说明：查找火星的英文名称。"},
        {"id": "research", "agent": researcher, "text": "根据收到的任务说明给出火星的英文名称。"},
        {"id": "edit", "agent": editor, "text": "用上一步提供的英文行星名写一句话。"},
        {"id": "review", "agent": manager, "text": "复核收到的英文句子，给出最终报告。"},
    ]
    for node in nodes:
        node.update(kind="task", label=node["id"])
    edges = [
        dict(id=str(i), source=a["id"], target=b["id"]) for i, (a, b) in enumerate(zip(nodes, nodes[1:]))
    ]
    workflow = post(client, "/workflows", name="三员工协作", project=team, nodes=nodes, edges=edges)
    root = post(client, f"/workflows/{workflow['id']}/run")
    result = drain(client, [root["id"]])[0]
    assert result["status"] == "success" and result["engine"] == "crewai.workflow/1", [
        (r.get("title"), r.get("error"), r.get("result")) for r in client.get(f"/runs?project={team}").json()
    ]
    assert all(item["status"] == "success" for item in result["nodes"].values())
    messages = client.get(f"/projects/{team}/messages").json()
    assert [(msg["agent"], msg["recipients"]) for msg in messages] == [
        (manager, [researcher]),
        (researcher, [editor]),
        (editor, [manager]),
    ]
    assert all(msg["delivery"][msg["recipients"][0]] == "processed" for msg in messages)
    assert client.get(f"/memory?project={team}").json() == []


@pytest.mark.skipif(not os.getenv("TEST_REAL_MODEL"), reason="需要真实模型服务")
def test_real_manager_delegation(client):
    model = post(
        client,
        "/models",
        name="真实委派",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=os.getenv("TEST_REAL_BASE_URL", "https://api.openai.com/v1"),
        api_key=os.getenv("TEST_REAL_API_KEY", ""),
    )["id"]
    editor = employee(client, "编辑", model, prompt="直接用一句话给出编辑后的文字。")

    researcher = employee(client, "调研员", model, prompt="按任务要求委派给编辑，收到成稿后交付。")
    manager = employee(client, "经理", model, prompt="将指定任务交给负责人，收到成稿后汇总。")
    team = project(client, [manager, researcher, editor])
    client.put(f"/projects/{team}/members/{manager}", json={"contacts": [researcher]}).raise_for_status()
    client.put(
        f"/projects/{team}/members/{editor}", json={"contacts": [researcher], "delegate": False}
    ).raise_for_status()
    root = post(
        client,
        "/runs",
        title="团队调研",
        project=team,
        agent=manager,
        instruction="请将「请将「润色句子：火星是一颗行星」委派给编辑」委派给调研员，收到成稿后交付。",
    )
    result = drain(client, [root["id"]])[0]
    messages = client.get(f"/projects/{team}/messages").json()
    assert result["status"] == "success", (
        result.get("error"),
        [(msg["mode"], msg["text"][:60]) for msg in messages],
    )
    chain = [(msg["agent"], msg["recipients"][0], msg["mode"]) for msg in messages]
    assert (manager, researcher, "委派") in chain and (researcher, editor, "委派") in chain, (
        chain,
        result.get("result"),
    )
    assert (editor, researcher, "完成") in chain and (researcher, manager, "完成") in chain


def test_interrupted_delivery_replays_once(client, tmp_path):
    import subprocess
    import sys

    connection = post(client, "/models", name="投递验收", model="fixture")
    sender, recipient = [employee(client, name, connection["id"]) for name in ("发送者", "接收者")]
    team = project(client, [sender, recipient])
    payload = dict(sender=sender, recipients=[recipient], text="恢复投递", nonce="replay-after-termination")
    ready = tmp_path / "inserted"
    child_code = """
import json,os,sys,time
from pathlib import Path
from platform_app.collaboration import send
from platform_app.db import Session
from platform_app.schema import MessageInput
with Session.begin() as db:
    send(db,os.environ["PLATFORM_ORG"],sys.argv[1],MessageInput.model_validate_json(sys.argv[2]).model_dump())
    db.flush()
    Path(sys.argv[3]).touch()
    time.sleep(60)
"""
    worker = subprocess.Popen(
        [sys.executable, "-c", child_code, team, json.dumps(payload), str(ready)],
        env={**os.environ, "PYTHONPATH": "backend"},
    )
    try:
        for _ in range(200):
            if ready.exists() or worker.poll() is not None:
                break
            time.sleep(0.05)
        assert ready.exists()
    finally:
        worker.kill()
        worker.wait(timeout=5)
    assert client.get(f"/projects/{team}/messages").json() == []
    original = post(client, f"/projects/{team}/messages", **payload)
    assert post(client, f"/projects/{team}/messages", **payload)["id"] == original["id"]
    assert len(client.get(f"/projects/{team}/messages").json()) == 1


def test_private_child_result_requires_approval(client, monkeypatch):
    cfg = post(client, "/models", name="测试", model="fixture")
    a, b = [employee(client, n, cfg["id"]) for n in ("经理", "专家")]
    team = project(client, [a, b])
    post(client, "/memory", agent=b, project=team, text="private-child")

    class Engine:
        def complete(self, config, messages, **kwargs):
            content = messages[-1]["content"]
            if "private-child" in content:
                return Completion("private-child", 5, 2, 1)
            return Completion(
                json.dumps(dict(action="delegate", agent=b, title="审核", text="执行研究")), 5, 2, 1
            )

    monkeypatch.setattr(models, "adapter", Engine())
    root = post(client, "/runs", agent=a, project=team, title="研究", instruction="开始")
    state = drain(client, [root["id"]])[0]
    assert state["status"] == "approval" and state["pending"]["action"] == "return_result"
    assert [m["mode"] for m in client.get(f"/projects/{team}/messages").json()] == ["委派"]
    post(client, f"/runs/{root['id']}/control/approve")
    assert drain(client, [root["id"]])[0]["status"] == "success"
    assert [m["mode"] for m in client.get(f"/projects/{team}/messages").json()] == ["委派", "完成"]


def test_operator_shares_only_selected_excerpt(client):
    cfg = post(client, "/models", name="模型", model="fixture")
    a, b = [employee(client, n, cfg["id"]) for n in ("A", "B")]
    team = project(client, [a, b])
    conversation = post(client, "/conversations", agent=a, name="私聊")

    def upload(content):
        response = client.post(f"/artifacts?agent={a}", files={"file": ("笔记.txt", content)})
        assert response.is_success
        return response.json()

    first, second = upload(b"earlier"), upload(b"selected")
    assert second["previous"] == first["id"] and second["version"] == 2
    post(
        client,
        "/runs",
        title="原文",
        instruction="限内部。允许分享这句。另有私密内容。",
        attachments=[second["id"]],
        agent=a,
        conversation=conversation["id"],
    )
    message = client.get(f"/conversations/{conversation['id']}/chat").json()[0]
    payload = dict(
        message=message["id"], project=team, recipients=[b], text="允许分享这句。", nonce="only-once"
    )
    url = f"/conversations/{conversation['id']}/share"
    assert client.post(url, json={**payload, "text": "非原文"}).status_code == 422
    shared = post(client, url, **payload)
    assert post(client, url, **payload)["id"] == shared["id"]
    visible = client.get(f"/projects/{team}/messages").json()
    assert (
        len(visible) == 1
        and visible[0]["text"] == payload["text"]
        and visible[0]["source"]["message"] == message["id"]
    )
    selection = {**payload, "nonce": "with-file", "summary": "授权摘要", "attachments": [first["id"]]}
    assert client.post(url, json=selection).status_code == 403
    selection["attachments"] = [second["id"]]
    delivery = post(client, url, **selection)
    assert delivery["text"] == "授权摘要" and delivery["attachments"] != selection["attachments"]
    assert post(client, url, **selection)["attachments"] == delivery["attachments"]
    assert len(client.get(f"/artifacts?project={team}").json()) == 1
    assert client.get(f"/artifacts/{delivery['attachments'][0]}/download").content == b"selected"
    assert client.get(f"/memory?project={team}").json() == []


def test_uncertain_network_delivery_is_not_repeated(client, monkeypatch):
    from platform_app.tools import REGISTRY

    cfg = post(client, "/models", name="连接", model="fixture")
    agent = employee(client, "读取员", cfg["id"], tools=["http.get"])

    class Engine:
        def complete(self, *args, **kwargs):
            return Completion(
                json.dumps({"action": "tool", "tool": "http.get", "args": {"endpoint": "demo"}}), 10, 9, 1
            )

    monkeypatch.setattr(models, "adapter", Engine())
    issued = []

    def interrupted(db, run, args):
        issued.append(run.id)
        raise SystemExit("模拟已发出请求后中断")

    monkeypatch.setitem(REGISTRY, "http.get", interrupted)
    root = post(client, "/runs", title="网络验收", agent=agent, instruction="读取资源")
    assert drain(client, [root["id"]])[0]["status"] == "approval"
    post(client, f"/runs/{root['id']}/control/approve")
    key, claim = claim_one()
    with pytest.raises(SystemExit):
        execute(key, claim)
    with Session.begin() as db:
        db.execute(
            text("update runs set lease_until=:deadline where id=:id"),
            {"id": key, "deadline": now() - timedelta(seconds=1)},
        )
    assert tick_once()
    outcome = client.get(f"/runs/{key}").raise_for_status().json()
    assert outcome["status"] == "paused" and outcome["verification_required"] and "待核实" in outcome["error"]
    assert client.post(f"/runs/{key}/control/resume").status_code == 409
    assert not tick_once()
    assert issued == [key]


def test_concurrent_tasks_share_agent_call_cap(client, monkeypatch):
    cfg = post(client, "/models", name="配额", model="fixture")
    agent = employee(client, "限额员工", cfg["id"], limits={"total_calls": 1})

    class Engine:
        def complete(self, *args, **kwargs):
            return Completion("完成", 5, 2, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    jobs = [post(client, "/runs", title="任务", agent=agent, instruction="执行")["id"] for _ in range(2)]
    outcomes = drain(client, jobs, workers=2)
    assert all(row["status"] == "failed" and "累计" in row["error"] for row in outcomes)
    assert sum(row.get("calls", 0) for row in outcomes) == 1


def test_deadline_retry_and_private_publication(client, monkeypatch):
    model = post(client, "/models", name="模型", model="fixture", api_key="test-only")
    changed = dict(name="模型", model="fixture", base_url="https://new.example/v1")
    assert client.put(f"/models/{model['id']}", json=changed).status_code == 422
    assert client.put(f"/models/{model['id']}", json={**changed, "clear_api_key": True}).is_success
    agent = employee(client, "编辑", model["id"])
    team = post(client, "/projects", name="团队", leader=agent, auto_publish=True)["id"]

    class Engine:
        def complete(self, *args, **kwargs):
            return Completion("个人答复", 3, 3, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    args = dict(title="单元任务", instruction="执行", project=team, agent=agent)
    dep = post(client, "/runs", **args)["id"]
    post(client, f"/runs/{dep}/control/pause")
    job = post(client, "/runs", **args, depends=[dep], limits={"timeout": 30})["id"]
    with Session.begin() as db:
        db.get(Run, job).created = now() - timedelta(minutes=10)
    assert "超时" in drain(client, [job])[0]["error"]
    post(client, f"/runs/{dep}/control/resume")
    post(client, f"/runs/{job}/control/retry")
    assert drain(client, [job])[0]["status"] == "success"
    chat = post(client, "/conversations", name="私聊", project=team, agent=agent)
    private = post(client, "/runs", **args, conversation=chat["id"])
    assert drain(client, [private["id"]])[0]["status"] == "success"
    pub = post(
        client,
        "/publications",
        project=team,
        source_type="run",
        source_id=private["id"],
        text="个人答复",
        scope="project",
    )
    assert pub["status"] == "pending"
    assert client.get(f"/memory?project={team}").json() == []


def test_workflow_handoff_through_condition(client, monkeypatch):
    model = post(client, "/models", name="模型", model="fixture")
    a, b = [employee(client, label, model["id"]) for label in ["编辑", "审阅"]]
    team = project(client, [a, b])

    class Engine:
        def complete(self, config, messages, **kwargs):
            prompt = messages[-1]["content"]
            if "检查成果" in prompt:
                assert "第一项成果" in prompt and "第二项成果" in prompt
            return Completion(prompt.split("当前任务：")[-1], 5, 3, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    graph = dict(
        name="多人交接",
        project=team,
        nodes=[
            dict(id="a", kind="task", label="第一项成果", agent=a),
            dict(id="b", kind="task", label="第二项成果", agent=a),
            dict(id="h", kind="handoff", label="交接", agent=b),
            dict(id="c", kind="condition", label="核对", text="第一项成果"),
            dict(id="r", kind="task", label="检查成果", agent=b),
        ],
        edges=[
            dict(id=x + y, source=x, target=y, branch=branch)
            for x, y, branch in [
                ("a", "h", "always"),
                ("b", "h", "always"),
                ("h", "c", "always"),
                ("c", "r", "yes"),
            ]
        ],
    )
    workflow = post(client, "/workflows", **graph)
    run = post(client, f"/workflows/{workflow['id']}/run")
    result = drain(client, [run["id"]])[0]
    assert result["status"] == "success" and result["nodes"]["r"]["status"] == "success"
    assert len(result["nodes"]["h"]["messages"]) == 2
    invalid = dict(
        name="个人",
        nodes=[graph["nodes"][0], graph["nodes"][-1]],
        edges=[dict(id="ar", source="a", target="r")],
    )
    assert client.post("/workflows", json=invalid).status_code == 422


def test_recall_includes_older_active_memories(client):
    from platform_app.access import organization
    from platform_app.db import put
    from platform_app.memory import recall_scope

    cfg = post(client, "/models", name="测试", model="fixture")
    agent = employee(client, "专家", cfg["id"])
    with Session.begin() as db:
        for label in ["早期唯一职业记忆"] + [f"最近的填充记录 {i}" for i in range(201)]:
            put(db, organization(), "memory", {"text": label, "active": True}, agent=agent)
        hits = recall_scope(db, organization(), "", agent, "早期唯一职业记忆")
        assert hits[0].data["text"] == "早期唯一职业记忆"


@pytest.mark.parametrize("auto_route", [False, True])
def test_private_memory_analysis_uses_explicit_model(client, monkeypatch, auto_route):
    first, analyzer = [
        post(client, "/models", name=name, model=name)["id"] for name in ["工作模型", "分析模型"]
    ]
    agent = employee(client, "助理", first, auto_memory=True, memory_connection=analyzer)
    calls = []

    class Engine:
        def complete(self, connection, messages, **kwargs):
            calls.append(connection["model"])
            if connection["model"] == "分析模型":
                assert "原始答复" in messages[-1]["content"] or "独立分析" in messages[-1]["content"]
                return Completion("独立分析", 3, 2, 1)
            if auto_route:
                return Completion(json.dumps({"mode": "reply", "answer": "原始答复"}), 3, 2, 1)
            return Completion("原始答复", 3, 2, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    conversation = post(client, "/conversations", name="对话", agent=agent)["id"] if auto_route else ""
    job = post(
        client, "/runs", agent=agent, title="任务", instruction="执行",
        auto_route=auto_route, conversation=conversation,
    )
    assert drain(client, [job["id"]])[0]["result"] == "原始答复"
    models_used_for_reply = ["工作模型"] * (1 if auto_route else 2)
    assert calls == [*models_used_for_reply, "分析模型", "分析模型"]
    entry = client.get(f"/memory?agent={agent}").json()[0]
    assert (entry["text"], entry["analysis_model"]) == ("独立分析", analyzer)
    assert client.get("/memory").json() == []


def test_delivery_failure_and_task_pagination(client):
    cfg = post(client, "/models", name="模型", model="fixture")
    a, b = [employee(client, n, cfg["id"]) for n in ["发起人", "接收人"]]
    team = project(client, [a, b])
    msg = post(client, f"/projects/{team}/messages", sender=a, recipients=[b], text="任务", nonce="scope")
    run = post(client, "/runs", agent=b, project=team, title="查阅", instruction="回复", messages=[msg["id"]])
    assert client.delete(f"/projects/{team}/members/{a}").is_success
    assert drain(client, [run["id"]])[0]["status"] == "failed"
    assert client.get(f"/projects/{team}/messages").json()[0]["delivery"][b] == "failed"
    latest = post(client, "/runs", agent=b, project=team, title="后续", instruction="执行")
    url = f"/runs?project={team}&limit=1"
    assert client.get(url).json()[0]["id"] == latest["id"]
    assert client.get(url + "&offset=1").json()[0]["id"] == run["id"]


def test_download_and_stream_respect_server_workspace(client, monkeypatch):
    model = post(client, "/models", name="模型", model="fixture")
    agent = employee(client, "助理", model["id"])
    artifact = client.post(f"/artifacts?agent={agent}", files={"file": ("note.txt", b"workspace")}).json()
    run = post(client, "/runs", title="隔离", instruction="执行", agent=agent)
    with monkeypatch.context() as env:
        env.setenv("PLATFORM_ORG", uuid.uuid4().hex)
        assert client.get(f"/artifacts/{artifact['id']}/download").status_code == 404
        assert client.get(f"/runs/{run['id']}/stream").status_code == 404
        assert client.get(f"/runs/{run['id']}/events").status_code == 404
    assert client.get(f"/artifacts/{artifact['id']}/download").content == b"workspace"


def test_stream_persists_batched_text_in_order(client, monkeypatch):
    cfg = post(client, "/models", name="模型", model="fixture")
    agent = employee(client, "助理", cfg["id"])
    chat = post(client, "/conversations", name="流式会话", agent=agent)
    chunks = list("测" * 256 + "试")

    class Engine:
        def complete(self, config, messages, *, stream, **kwargs):
            if stream:
                for i, chunk in enumerate(chunks):
                    stream(chunk)
                    if i == 0:
                        seen = client.get(f"/runs/{run['id']}/events").json()
                        assert [e["text"] for e in seen if e["kind"] == "delta"] == chunks[:1]
                        assert client.get(f"/runs/{run['id']}").json()["status"] == "running"
            return Completion("".join(chunks), 30, 257, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    run = post(client, "/runs", title="流式", instruction="回复", agent=agent, conversation=chat["id"])
    assert drain(client, [run["id"]])[0]["status"] == "success"
    events = client.get(f"/runs/{run['id']}/events").json()
    parts = [row["text"] for row in events if row["kind"] == "delta"]
    assert parts[0] == chunks[0] and "".join(parts) == "".join(chunks)
    assert len(parts) < len(chunks)
    deltas = [row for row in events if row["kind"] == "delta"]
    assert {row["conversation"] for row in deltas} == {chat["id"]}
    assert len({row["claim"] for row in deltas}) == 1
    assert [row["offset"] for row in deltas] == [sum(map(len, parts[:i])) for i in range(len(parts))]
    with Session() as db:
        finals = [
            r
            for r in db.scalars(select(Record).filter_by(kind="chat", parent=chat["id"]))
            if r.data.get("role") == "assistant" and r.data.get("run") == run["id"]
        ]
        assert len(finals) == 1 and finals[0].data["text"] == "".join(parts)


def test_context_window_protects_task_and_bounds_history(client, monkeypatch):
    cfg = post(client, "/models", name="小窗口", model="fixture", context_window=512, output_reserve=64)
    agent = employee(client, "编辑", cfg["id"])
    chat = post(client, "/conversations", agent=agent, name="历史")
    from platform_app.access import organization
    from platform_app.db import put

    with Session.begin() as db:
        for turn in range(7):
            for role in ("user", "assistant"):
                put(
                    db,
                    organization(),
                    "chat",
                    {"role": role, "text": f"{turn} " + "旧" * 64},
                    agent=agent,
                    parent=chat["id"],
                )

    class Engine:
        def complete(self, config, messages, *, max_tokens, **kwargs):
            assert messages[-1]["content"].split("当前任务：")[-1] == "当前目标"
            assert sum(len(m["content"].encode()) + 12 for m in messages) + max_tokens <= 512
            return Completion("完成", 4, 2, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    args = dict(agent=agent, conversation=chat["id"], title="窗口")
    run = post(client, "/runs", **args, instruction="当前目标")
    assert drain(client, [run["id"]])[0]["status"] == "success"
    fit = next(e for e in client.get(f"/runs/{run['id']}/events").json() if e["kind"] == "context_window")
    assert fit["history_removed"] > 0 and fit["count_method"] == "byte_estimate"
    run = post(client, "/runs", **args, instruction="超长任务" * 500)
    assert "单次窗口" in drain(client, [run["id"]])[0]["error"]
    assert len(client.get(f"/conversations/{chat['id']}/chat").json()) == 17


@pytest.mark.skipif(not os.getenv("TEST_REAL_MODEL"), reason="未配置真实本地模型")
def test_local_window_with_long_chat(client):
    endpoint = os.environ["TEST_REAL_BASE_URL"]
    if (
        endpoint.rstrip("/") != "http://127.0.0.1:8088/v1"
        or os.environ["TEST_REAL_MODEL"] != "Qwen2.5-0.5B-Instruct"
    ):
        pytest.skip("此测试针对工作区内置 Qwen")
    cfg = post(
        client,
        "/models",
        name="真实窗口",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=endpoint,
        context_window=512,
        output_reserve=64,
    )
    agent = employee(client, "助理", cfg["id"])
    chat = post(client, "/conversations", name="长会话", agent=agent)
    from platform_app.access import organization
    from platform_app.db import put

    with Session.begin() as db:
        for _ in range(8):
            for role in ("user", "assistant"):
                put(
                    db,
                    organization(),
                    "chat",
                    {"role": role, "text": "历史资料，已经完成。" * 120},
                    agent=agent,
                    parent=chat["id"],
                )
    job = post(
        client,
        "/runs",
        title="当前问题",
        agent=agent,
        conversation=chat["id"],
        instruction="只回答数字，3加4等于几？",
    )
    state = drain(client, [job["id"]])[0]
    assert state["status"] == "success" and "7" in state["result"]
    events = client.get(f"/runs/{job['id']}/events").json()
    fit = next(e for e in events if e["kind"] == "context_window")
    assert fit["count_method"] == "local_tokenizer" and fit["history_removed"] > 0
    assert fit["input_tokens"] + fit["output_cap"] + 16 <= 512


def test_pinned_message_survives_history_window_only_in_its_conversation(client, monkeypatch):
    from platform_app.access import organization
    from platform_app.db import put

    cfg = post(client, "/models", name="测试", model="fixture", context_window=1024, output_reserve=64)
    agent = employee(client, "编辑", cfg["id"])
    chats = [post(client, "/conversations", name=n, agent=agent)["id"] for n in ("主会话", "其他会话")]
    with Session.begin() as db:
        pin = put(
            db,
            organization(),
            "chat",
            {"role": "user", "text": "固定要求-ALPHA"},
            agent=agent,
            parent=chats[0],
        ).id
        for _ in range(26):
            put(
                db,
                organization(),
                "chat",
                {"role": "user", "text": "较晚文本" * 30},
                agent=agent,
                parent=chats[0],
            )
    assert client.put(f"/conversations/{chats[1]}/chat/{pin}/pin?pinned=true").status_code == 404
    pin_url = f"/conversations/{chats[0]}/chat/{pin}/pin"
    assert client.put(pin_url + "?pinned=true").is_success

    class Engine:
        def complete(self, config, messages, **kwargs):
            return Completion(
                "有" if "固定要求-ALPHA" in json.dumps(messages, ensure_ascii=False) else "无", 3, 1, 1
            )

    monkeypatch.setattr(models, "adapter", Engine())
    for chat, expected in [(chats[0], "有"), (chats[1], "无"), (chats[0], "无")]:
        if chat == chats[0] and expected == "无":
            assert client.put(pin_url + "?pinned=false").is_success
        run = post(client, "/runs", title="窗口", agent=agent, conversation=chat, instruction="当前任务")
        assert drain(client, [run["id"]])[0]["result"] == expected


def test_company_registry_queue_and_isolation(client, monkeypatch):
    company = post(client, "/workspaces", name="隔离测试公司")["id"]
    headers = {"X-Workspace": company}
    cfg = client.post("/models", headers=headers, json={"name": "模型", "model": "fixture"}).json()
    agent = client.post(
        "/agents", headers=headers, json={"name": "员工", "role": "员工", "connection": cfg["id"]}
    ).json()["id"]
    try:
        assert client.get("/agents").json() == []
        assert client.get("/agents", headers={"X-Workspace": "unknown"}).status_code == 404
        assert client.post("/memory", json={"agent": agent, "text": "越界"}).status_code == 404
        assert client.post("/memory", headers=headers, json={"agent": agent, "text": "公司记录"}).is_success
        chat = client.post("/conversations", headers=headers, json={"agent": agent, "name": "会话"}).json()[
            "id"
        ]
        job = dict(title="隔离", agent=agent, conversation=chat, instruction="第一轮")
        first = client.post("/runs", headers=headers, json=job).json()["id"]
        second = client.post(
            "/runs", headers=headers, json={**job, "instruction": "第二轮", "queue_turn": True}
        ).json()["id"]
        assert len(client.get(f"/conversations/{chat}/chat", headers=headers).json()) == 1
        assert client.get("/runs/" + first).status_code == 404
        assert client.post("/runs/" + first + "/steer", headers=headers, json={"text": "答复简洁"}).is_success
        calls = []

        class Engine:
            def complete(self, config, messages, **kwargs):
                calls.append(json.dumps(messages, ensure_ascii=False))
                return Completion("完成", 4, 1, 1)

        monkeypatch.setattr(models, "adapter", Engine())
        for _ in range(6):
            tick_once()
        assert (
            len(calls) == 4
            and "答复简洁" in calls[0]
            and all("第二轮" not in v for v in calls[:2])
            and "第二轮" in calls[2]
        )
        assert client.get("/runs/" + second, headers=headers).json()["status"] == "success"
        events = client.get(f"/runs/{first}/events", headers=headers).json()
        assert all(
            e["agent_id"] == agent and e["run_id"] == first and e["sequence"] == e["id"] for e in events
        )
        assert client.get(f"/runs/{first}/events?after={events[-1]['id']}", headers=headers).json() == []
    finally:
        with Session.begin() as db:
            db.execute(delete(Event).where(Event.run.in_(select(Run.id).filter_by(org=company))))
            db.execute(delete(Run).filter_by(org=company))
            db.execute(delete(Record).filter_by(org=company))
        for directory in ("artifacts", "vectors"):
            shutil.rmtree(DATA / directory / company, ignore_errors=True)


def test_real_mcp_discovery_execution_and_revocation(client, monkeypatch):
    import socket
    import threading

    import uvicorn
    from mcp.server.fastmcp import FastMCP

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    service = FastMCP("workspace-test", host="127.0.0.1", port=port, stateless_http=True, json_response=True)
    invocations = []

    @service.tool()
    def count_letters(text: str) -> int:
        """Count letters in supplied text."""
        invocations.append(text)
        return len(text)

    server = uvicorn.Server(uvicorn.Config(service.streamable_http_app(), log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(60):
            if server.started:
                break
            time.sleep(0.05)
        url = f"http://127.0.0.1:{port}/mcp"
        monkeypatch.setenv("PLATFORM_MCP_URLS", url)
        conn = post(client, "/mcp", name="字数服务", url=url)
        assert "count_letters" in conn["catalog"]
        assert client.post(f"/mcp/{conn['id']}/discover").is_success
        cfg = post(client, "/models", name="测试", model="fixture")
        agent = employee(client, "分析", cfg["id"])
        other = employee(client, "独立", cfg["id"], tools=["file.read"])
        grant = post(client, f"/mcp/{conn['id']}/grants", agent=agent, tool="count_letters")
        from native_fixture import invoke_tool, native_plan, ordinary_response, step
        from platform_app.execution import gateway

        def count(config, payload, timeout):
            kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
            if kind == "native_plan":
                return native_plan(step(1, "count_letters"))
            if payload.get("tool_choice"):
                return invoke_tool("count_letters", {"text": "sample"})
            return ordinary_response(config, payload, timeout)

        monkeypatch.setattr(gateway, "provider", count)

        def run(who):
            return post(client, "/runs", title="统计", instruction="调用 count_letters 统计", agent=who)["id"]

        first = run(agent)
        assert drain(client, [first])[0]["status"] == "approval" and invocations == []
        assert client.post(f"/runs/{first}/control/approve?scope=task").is_success
        assert drain(client, [first])[0]["status"] == "success" and invocations == ["sample"]
        assert not any(
            "sample" in json.dumps(r) for r in client.get("/audit").json() if r["action"] == "tool.execute"
        )
        assert drain(client, [run(other)])[0]["status"] == "failed"
        second = run(agent)
        assert drain(client, [second])[0]["status"] == "approval"
        assert client.delete("/mcp-grants/" + grant["id"]).is_success
        assert client.post(f"/runs/{second}/control/approve").is_success
        revoked = drain(client, [second])[0]
        assert (
            revoked["status"] == "paused" and revoked["verification_required"] and invocations == ["sample"]
        )
    finally:
        server.should_exit = True
        thread.join(4)
        sock.close()


def test_knowledge_conflict_and_immutable_artifact_review(client):
    cfg = post(client, "/models", name="模型", model="fixture")
    agent = employee(client, "编辑", cfg["id"])
    row = post(client, "/memory", agent=agent, text="一版")
    update = {"agent": agent, "text": "二版", "expected_version": 1}
    assert client.put("/memory/" + row["id"], json=update).is_success
    assert client.put("/memory/" + row["id"], json=update).status_code == 409
    url = "/artifacts?agent=" + agent
    client.post(url, files={"file": ("facts.csv", b"name,value\na,1")}).raise_for_status()
    second = client.post(url, files={"file": ("facts.csv", b"name,value\na,2")}).json()
    path = "/artifacts/" + second["id"]
    post(client, path + "/comments", text="核对数值")
    review = client.get(path + "/review").json()
    assert review["comments"][0]["text"] == "核对数值" and review["table"][1] == ["a", "2"]
    assert "-a,1" in review["diff"] and "+a,2" in review["diff"]
    restored = post(client, path + "/restore")
    assert post(client, path + "/restore")["id"] == restored["id"]
    assert restored["version"] == 3 and client.get(
        "/artifacts/" + restored["id"] + "/download"
    ).text.endswith("a,1")
    assert client.get(path + "/download").text.endswith("a,2")


def test_office_previews_preserve_cells_and_ignore_external_parts():
    from io import BytesIO
    from zipfile import ZipFile

    from platform_app.artifact_review import office_preview

    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<document><p><t>方案</t><t>定稿</t></p></document>")
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><sheetData><row><c r="B1" t="inlineStr"><is><t>交付</t></is></c></row></sheetData></worksheet>',
        )
    assert office_preview(buffer.getvalue(), ".docx")[0] == "方案定稿"
    assert office_preview(buffer.getvalue(), ".xlsx")[1] == [["", "交付"]]


def test_steer_during_inference_and_scoped_conversation_continuation(client, monkeypatch):
    cfg = post(client, "/models", name="接入", model="fixture")
    agent = employee(client, "编辑", cfg["id"])
    chat = post(client, "/conversations", name="原始会话", agent=agent)
    job = post(client, "/runs", title="在途", instruction="主任务", agent=agent, conversation=chat["id"])
    calls = []

    class Engine:
        def complete(self, config, messages, **kwargs):
            calls.append(messages[-1]["content"])
            if len(calls) == 1:
                post(client, "/runs/" + job["id"] + "/steer", text="补充的条件")
                return Completion("旧答复", 3, 2, 1)
            return Completion("修订后答复", 3, 2, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    assert drain(client, [job["id"]])[0]["result"] == "修订后答复"
    assert len(calls) == 3 and "补充的条件" in calls[1] and "旧答复" not in calls[-1]
    messages = client.get("/conversations/" + chat["id"] + "/chat").json()
    assert all(r["text"] != "旧答复" for r in messages)
    other = post(client, "/conversations", name="独立", agent=agent)
    suffix = "/chat/" + messages[-1]["id"] + "/continue"
    assert client.post("/conversations/" + other["id"] + suffix).status_code == 404
    copied = post(client, "/conversations/" + chat["id"] + suffix)
    inherited = client.get("/conversations/" + copied["id"] + "/chat").json()
    assert (
        len(inherited) == 1
        and inherited[0]["pinned"]
        and inherited[0]["origin_message"] == messages[-1]["id"]
    )


@pytest.mark.skipif(not os.getenv("TEST_REAL_MODEL"), reason="未配置本地模型")
def test_seven_roles_with_isolated_memories(client):
    cfg = post(
        client,
        "/models",
        name="本地模型",
        model=os.environ["TEST_REAL_MODEL"],
        base_url=os.environ["TEST_REAL_BASE_URL"],
    )
    jobs = []
    for role in ["行政", "会计", "编辑", "客服", "采购", "研究员", "项目协调"]:
        agent = employee(client, role, cfg["id"])
        post(client, "/memory", agent=agent, text=role + " 私有记录")
        assert [row["text"] for row in client.get("/memory?agent=" + agent).json()] == [role + " 私有记录"]
        jobs.append(
            post(client, "/runs", title=role, instruction="回答数字：二加二等于几？", agent=agent)["id"]
        )
    results = drain(client, jobs)
    assert all(row["status"] == "success" and row["result"] for row in results)


def test_skill_snapshot_version_dependency_scope_and_revocation(client, monkeypatch):
    model = post(client, "/models", name="模型", model="fixture")
    a, b = [employee(client, n, model["id"]) for n in ("甲", "乙")]
    team = project(client, [a, b])
    conn = post(client, "/mcp-demo?project=" + team)
    dep = f"mcp:{conn['id']}:count_words"
    spec = dict(
        name="审稿",
        summary="复核交付",
        triggers=["校稿"],
        body="不可变的初版方法",
        required_tools=[dep],
        project=team,
        owner_scope="project",
        visibility="project",
    )
    skill = post(client, "/skills", **spec)
    path = "/agents/" + a + "/skills/" + skill["id"]
    assert client.put(path, json={"version": 1}).status_code == 403
    assert client.put(path + "?project=" + team, json={"version": 1}).is_success

    def preview(who, text):
        return post(client, "/agents/" + who + "/capabilities/preview?project=" + team, instruction=text)

    assert preview(b, "校稿")["skills"] == []
    assert preview(a, "校稿")["skills"][0]["missing"] == [dep]
    assert preview(a, "你好")["tools"] == []
    p2 = project(client, [a])
    assert (
        client.post(
            "/mcp/" + conn["id"] + "/grants", json=dict(project=p2, agent=a, tool="count_words")
        ).status_code
        == 404
    )
    assert not client.get("/mcp?project=" + p2).json()
    g = post(client, "/mcp/" + conn["id"] + "/grants", agent=a, project=team, tool="count_words", max_calls=1)
    run = post(client, "/runs", title="校稿", instruction="校稿", agent=a, project=team)
    assert client.put(
        "/skills/" + skill["id"], json={**spec, "expected_version": 1, "body": "新版内容"}
    ).is_success
    assert client.put(path + "?project=" + team, json={"version": 2}).is_success
    assert preview(a, "校稿")["skills"][0]["version"] == 2
    assert client.patch("/skills/" + skill["id"] + "?enabled=false").is_success
    assert not preview(a, "校稿")["skills"]

    class Engine:
        def complete(self, config, messages, **kwargs):
            assert "不可变的初版方法" in messages[-1]["content"] and "新版内容" not in messages[-1]["content"]
            return Completion("核对完毕", 10, 2, 1)

    monkeypatch.setattr(models, "adapter", Engine())
    assert drain(client, [run["id"]])[0]["status"] == "success"
    trace = client.get("/runs/" + run["id"] + "/capability-trace").json()
    assert next(r for r in trace if r["kind"] == "capability_selection")["skills"][0]["version"] == 1
    demo = "/demo/" + g["id"] + "?project=" + team
    assert client.post("/agents/" + b + demo, json={"text": "abc"}).status_code == 403
    assert post(client, "/agents/" + a + demo, text="你好")["result"] == "2"
    assert client.post("/agents/" + a + demo, json={"text": "abc"}).status_code == 403


def test_mcp_changed_schema_and_invalid_parameters_blocked(client, monkeypatch):
    from platform_app import connectors

    a = employee(client, "审核", post(client, "/models", name="检查", model="fixture")["id"])
    conn = post(client, "/mcp-demo")
    grant = post(client, "/mcp/" + conn["id"] + "/grants", agent=a, tool="count_words")

    class Wrong:
        def complete(self, *args, **kw):
            return Completion(
                json.dumps({"action": "tool", "tool": "count_words", "args": {"text": 42}}), 2, 5, 1
            )

    monkeypatch.setattr(models, "adapter", Wrong())
    run = post(client, "/runs", title="核对", instruction="统计文字", agent=a)
    failed = drain(client, [run["id"]])[0]
    assert failed["status"] == "failed" and "Schema" in failed["error"]
    toggle = "/mcp/" + conn["id"] + "/tools/count_words?enabled="
    assert client.patch(toggle + "false").is_success and not client.get("/agents/" + a + "/tools").json()
    assert client.patch(toggle + "true").is_success

    async def changed(*args, **kw):
        return {"count_words": {"type": "object", "required": ["new"]}}, {"count_words": {"risk": "read"}}

    monkeypatch.setattr(connectors, "exchange", changed)
    post(client, "/mcp/" + conn["id"] + "/discover")
    assert not client.get("/agents/" + a + "/tools").json()
    assert client.post(f"/agents/{a}/demo/{grant['id']}", json={"text": "abc"}).status_code == 403
    assert (
        client.post(
            "/mcp", json={"name": "拒绝", "url": "stdio://example", "command": "anything"}
        ).status_code
        == 422
    )


def test_native_sdk_tool_call_round_trip(client, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    received = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            from native_fixture import native_plan, ordinary_response, step
            from platform_app.execution.model_step import tool_definitions

            name = next(
                iter(
                    tool_definitions(
                        {"terminal.stats": {"name": "terminal.stats", "description": "", "schema": {}}}
                    )
                )
            )
            kind = body.get("response_format", {}).get("json_schema", {}).get("name")
            msg = {"role": "assistant", "content": "完成"}
            reason = "stop"
            if kind == "native_plan":
                msg = native_plan(step(1, name))["choices"][0]["message"]
            elif kind:
                msg = ordinary_response({}, body, 1)["choices"][0]["message"]
            elif body.get("tool_choice"):
                msg.update(
                    content=None,
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": name, "arguments": '{"text":"abc"}'},
                        }
                    ],
                )
                reason = "tool_calls"
            response = {
                "id": "test",
                "object": "chat.completion",
                "created": 1,
                "model": "test",
                "choices": [{"index": 0, "message": msg, "finish_reason": reason}],
                "usage": {
                    "prompt_tokens": 22,
                    "completion_tokens": 5,
                    "total_tokens": 27,
                    "prompt_tokens_details": {"cached_tokens": 8},
                },
            }
            data = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    service = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=service.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("TEST_REAL_BASE_URL", f"http://127.0.0.1:{service.server_port}/v1")
    try:
        cfg = post(
            client,
            "/models",
            name="结构化协议",
            input_price=10,
            cached_input_price=2,
            output_price=20,
            model="test",
            base_url=f"http://127.0.0.1:{service.server_port}/v1",
            native_tools=True,
        )
        a = employee(client, "结构化", cfg["id"], tools=["terminal.stats", "file.read"])
        run = post(client, "/runs", title="统计", instruction="统计文字", agent=a)["id"]
        assert drain(client, [run])[0]["status"] == "approval"
        post(client, f"/runs/{run}/control/approve")
        assert drain(client, [run])[0]["status"] == "success"
        assert any(b.get("tool_choice") for b in received)
        assert all(len(b["tools"]) == 1 for b in received if b.get("tools"))
        assert all(
            e["cost"] == pytest.approx((14 * 10 + 8 * 2 + 5 * 20) / 1_000_000)
            for e in client.get(f"/runs/{run}/events").json()
            if e["kind"] == "usage"
        )
        assert all(
            e["cached_tokens"] == 8 for e in client.get(f"/runs/{run}/events").json() if e["kind"] == "usage"
        )
    finally:
        service.shutdown()
        service.server_close()
        thread.join()


def test_signed_workspace_identity_scopes(client, monkeypatch, tmp_path):
    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = tmp_path / "gateway.pub"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("PLATFORM_IDENTITY_KEY_FILE", str(public))
    monkeypatch.setenv("PLATFORM_IDENTITY_ISSUER", "urn:test")
    monkeypatch.setenv("PLATFORM_IDENTITY_AUDIENCE", "workspace")

    def headers(sub="A", space="local", tenant="acme", role="member", projects=None):
        token = jwt.encode(
            dict(
                iss="urn:test",
                aud="workspace",
                sub=sub,
                iat=int(time.time()),
                exp=int(time.time()) + 60,
                tenant=tenant,
                workspace_role=role,
                projects=projects or [],
            ),
            key,
            algorithm="RS256",
        )
        return {"Authorization": "Bearer " + token, "X-Workspace": space}

    assert client.get("/mcp").status_code == 401
    assert client.post("/mcp-demo", headers=headers()).is_success
    assert client.get("/mcp", headers=headers(sub="B")).json() == []
    admin = headers(space="company", role="admin")
    r = client.post("/mcp-demo", headers=admin).json()
    assert r["owner_scope"] == "company"
    assert client.get("/mcp", headers=headers(tenant="other", space="company", role="admin")).json() == []
    assert client.post("/mcp-demo", headers=headers(space="company")).status_code == 403
    assert client.get("/skills?project=" + ("a" * 32), headers=headers(space="company")).status_code == 403
    assert client.post("/workspaces", headers=admin, json={"name": "new"}).status_code == 403
    assert client.get("/mcp", headers=headers(space="other")).status_code == 403
    assert (
        client.post(
            "/mcp", headers=headers(), json={"name": "未登记", "url": "https://localhost/mcp"}
        ).status_code
        == 403
    )
    with Session.begin() as db:
        root = os.environ["PLATFORM_ORG"]
        ids = db.scalars(select(Record.id).filter_by(org=root, kind="workspace")).all()
        db.execute(delete(Record).where(Record.org.in_(ids)))


def test_project_specific_builtin_grants(client):
    a = employee(client, "员工", "", tools=["file.read"])
    p = project(client, [a])
    other = project(client, [a])
    path = "/agents/" + a
    assert client.patch(path + "/builtin/file.write?enabled=true&project=" + p).is_success
    assert client.patch(path + "/builtin/file.read?enabled=false&project=" + p).is_success

    def listed(project):
        return {t["id"] for t in client.get(path + "/tools?project=" + project).json()}

    assert listed(p) == {"file.write"} and listed(other) == listed("") == {"file.read"}


@pytest.mark.parametrize("case", ["corrected", "repeat_error", "revoked", "budget"])
def test_ordered_read_proposal_repair(client, monkeypatch, case):
    from platform_app import connectors

    methods = ["opening", "closing"]
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    called = []

    async def exchange(url, tool=None, args=None, **kwargs):
        if tool is None:
            return {n: schema for n in methods}, {n: {"risk": "read", "description": n} for n in methods}
        called.append(tool)
        return str(len(called))

    monkeypatch.setattr(connectors, "exchange", exchange)
    model = post(client, "/models", name="文本模型", model="fixture", native_tools=False)
    agent = employee(client, "核对员", model["id"])
    connection = post(client, "/mcp", name="账目", url="http://127.0.0.1:8077/mcp")["id"]
    grants = [post(client, f"/mcp/{connection}/grants", agent=agent, tool=t)["id"] for t in methods]
    skill = post(
        client,
        "/skills",
        name="账目核对",
        summary="按期读取",
        body="按声明的顺序读取两期数据。",
        required_tools=[f"mcp:{connection}:{n}" for n in methods],
        reuse_read_results=True,
    )
    client.put(f"/agents/{agent}/skills/{skill['id']}", json={"version": 1}).raise_for_status()
    from native_fixture import native_plan, ordinary_response, step
    from platform_app.execution import gateway

    proposals = []

    def propose(config, payload, timeout):
        from native_fixture import response

        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            return native_plan(step(1, "opening"), step(2, "closing"))
        if kind == "tool_proposal":
            assert "tools" not in payload
            expected = payload["response_format"]["json_schema"]["schema"]["properties"]["name"]["const"]
            proposals.append(expected)
            if len(proposals) == 1 and case == "revoked":
                client.delete("/mcp-grants/" + grants[0]).raise_for_status()
            name = expected if case == "corrected" and len(proposals) > 1 else "closing"
            return response({"content": json.dumps({"name": name, "arguments": {}})}, 9, 2)
        if not kind:
            return response({"content": "3"}, 9, 2)
        return ordinary_response(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", propose)
    run = post(
        client,
        "/runs",
        title="核对",
        agent=agent,
        instruction="账目核对",
        limits={"total_calls": 2 if case == "budget" else 0, "max_calls": 8},
    )["id"]
    assert tick_once()
    events = client.get(f"/runs/{run}/events").json()
    assert called == []
    assert any(e.get("action") == "repair_read_proposal" for e in events)
    result = drain(client, [run])[0]
    if case == "corrected":
        for index in range(2):
            assert result["status"] == "approval" and called == methods[:index]
            assert result["pending"]["tool"] == "mcp." + grants[index]
            post(client, f"/runs/{run}/control/approve")
            result = drain(client, [run])[0]
        assert result["result"] == "3" and called == methods
    else:
        assert result["status"] == ("paused" if case == "revoked" else "failed") and not called
        if case == "revoked":
            assert result["verification_required"]
        assert len(proposals) == (2 if case == "repeat_error" else 1)


@pytest.mark.parametrize(
    ("instruction", "guidance", "reply", "expected"),
    [
        ("读取数据，然后只输出它们之和。", [], "12.50 + -2.75 = 9.75", "9.75"),
        ("读取数据", ["只返回最终数值"], "-2.75 ＋ +12.50 ＝ 9.75", "9.75"),
        ("读取数据，只输出它们之和", ["请展示算式"], "12.50 + -2.75 = 9.75", "12.50 + -2.75 = 9.75"),
        ("读取数据，只输出完整算式。", [], "12.50 + -2.75 = 9.75", "12.50 + -2.75 = 9.75"),
        ("只输出它们之和", [], "1 + 2 = 3", "1 + 2 = 3"),
        ("只输出它们之和", [], "12.50 + -2.75 = 10", "12.50 + -2.75 = 10"),
        ("只输出它们之和", [], "9.75", "9.75"),
    ],
)
def test_verified_read_sum_delivery(instruction, guidance, reply, expected):
    from platform_app.numeric_delivery import render_sum, scalar_readings

    run = Run(
        data={
            "instruction": instruction,
            "guidance": guidance,
            "steps": [{"tool": "opening", "result": "12.50"}, {"tool": "change", "result": "-2.75"}],
        }
    )
    readings = scalar_readings(run)
    assert (render_sum(reply, readings) if readings else reply) == expected
    run.data = {**run.data, "execution_mode": "planned"}
    assert scalar_readings(run) == readings  # Historical mode metadata has no routing effect.


def test_direct_mcp_sum_chat_delivery(client, monkeypatch):
    from platform_app import connectors

    called = []

    async def exchange(url, tool=None, args=None, **kwargs):
        if tool is None:
            schema = {"type": "object", "properties": {}, "additionalProperties": False}
            return {n: schema for n in ("first", "second")}, {
                n: {"risk": "read"} for n in ("first", "second")
            }
        called.append(tool)
        return {"first": "23", "second": "14"}[tool]

    monkeypatch.setattr(connectors, "exchange", exchange)
    model = post(client, "/models", name="模型", model="fixture", native_tools=False)
    agent = employee(client, "核算员", model["id"])
    conn = post(client, "/mcp", name="账目", url="http://127.0.0.1:8077/mcp")["id"]
    for tool in ("first", "second"):
        post(client, f"/mcp/{conn}/grants", agent=agent, tool=tool)
    skill = post(
        client,
        "/skills",
        name="合计",
        summary="读取两项并求和",
        body="按顺序核算",
        reuse_read_results=True,
        required_tools=[f"mcp:{conn}:{n}" for n in ("first", "second")],
    )
    client.put(f"/agents/{agent}/skills/{skill['id']}", json={"version": 1}).raise_for_status()
    conversation = post(client, "/conversations", name="验算", agent=agent)["id"]
    from native_fixture import native_plan, ordinary_response, response, step
    from platform_app.execution import gateway

    provider_usage = []

    def complete(config, payload, timeout):
        kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if kind == "native_plan":
            answer = native_plan(step(1, "first"), step(2, "second"))
        elif kind == "tool_proposal":
            expected = payload["response_format"]["json_schema"]["schema"]["properties"]["name"]["const"]
            answer = response({"content": json.dumps({"name": expected, "arguments": {}})}, 11, 5)
        elif kind:
            answer = ordinary_response(config, payload, timeout)
        else:
            answer = response({"content": "23 + 14 = 37"}, 10, 10)
        provider_usage.append(answer["usage"]["completion_tokens"])
        return answer

    monkeypatch.setattr(gateway, "provider", complete)
    run = post(
        client,
        "/runs",
        title="合计",
        instruction="合计，然后只输出它们之和。",
        agent=agent,
        conversation=conversation,
    )["id"]
    for _ in range(2):
        assert drain(client, [run])[0]["status"] == "approval"
        post(client, f"/runs/{run}/control/approve")
    result = drain(client, [run])[0]
    assert (result["status"], result["result"], result["calls"], called) == (
        "success",
        "37",
        len(provider_usage),
        ["first", "second"],
    )
    assert client.get(f"/conversations/{conversation}/chat").json()[-1]["text"] == "37"
    events = client.get(f"/runs/{run}/events").json()
    assert "".join(e["text"] for e in events if e["kind"] == "delta") == "37"
    assert sum(e["output_tokens"] for e in events if e["kind"] == "usage") == sum(provider_usage)


def test_timeline_filters_drafts_before_pagination_and_resumes(client):
    with Session.begin() as db:
        run = Run(org=os.environ["PLATFORM_ORG"], agent="agent", status="success", title="timeline", data={})
        db.add(run)
        db.flush()
        key = run.id
        db.add_all(Event(run=key, kind="delta", data={"text": "draft"}) for _ in range(300))
        db.add(Event(run=key, kind="delta_reset", data={}))
        db.add(Event(run=key, kind="success", data={}))
    path = f"/runs/{key}"
    defaults = client.get(path + "/events").raise_for_status().json()
    assert len(defaults) == 300 and all(event["kind"] == "delta" for event in defaults)
    timeline = client.get(path + "/events?include_deltas=false").raise_for_status().json()
    assert [event["kind"] for event in timeline] == ["delta_reset", "success"]
    response = client.get(path + "/stream?include_deltas=false", headers={"last-event-id": str(timeline[0]["id"])})
    frames = [json.loads(line[6:]) for line in response.raise_for_status().text.splitlines() if line.startswith("data: ")]
    assert frames == timeline[1:]


@pytest.mark.parametrize("claims, expected", [([False], False), ([True, False], True), ([True] * 4, True)])
def test_celery_tick_drains_ready_work_with_a_bound(monkeypatch, claims, expected):
    from platform_app import queue

    calls = iter(claims)
    monkeypatch.setattr(queue, "tick_once", lambda: next(calls))
    assert queue.tick.run() is expected
    assert next(calls, None) is None
