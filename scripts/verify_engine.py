"""Exercise the normal task API and worker against the local model and read-only MCP fixtures."""

import argparse
import json
import os
import secrets
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from platform_app.api import app
from platform_app.db import DATA, DATABASE_URL, Record, Run, Session
from platform_app.worker import tick_once
from sandbox import require_test
from sqlalchemy import select

LOCAL = "http://127.0.0.1:8088/v1"
MODEL = "Qwen2.5-0.5B-Instruct"
LIMITS = {"max_calls": 8, "max_tokens": 16000, "max_cost": 1, "timeout": 120}
CASES = {
    "single": ("只回答数字：3 加 4 等于几？", "7"),
    "single_tool": ("调用 left 读取编号，只回答读取到的数字。", "17"),
    "two_tools": ("执行双表核对，依次调用 left 和 right 读取数值，最后只回答两个结果的和。", "46"),
    "tool_failure": ("执行双表核对。调用 left 取数；如失败改用 right，只回答成功读取的数字。", "29"),
    "delegate": ("将读取编号 H42 的任务委派给项目中的编辑员，收到交接结果后只回答编号。", "H42"),
    "multiple": ("分别计算 3 加 4 和 8 减 2，然后给出两个结果之和。最终只写总和。", "13"),
}


@contextmanager
def read_only_service():
    calls = []
    server = FastMCP("本机只读对照", stateless_http=True, json_response=True)
    fault = {"first": False}

    def left() -> int:
        calls.append("left")
        if fault["first"]:
            fault["first"] = False
            raise ValueError("模拟暂不可用")
        return 17

    def right() -> int:
        calls.append("right")
        return 29

    for method in (left, right):
        server.add_tool(method, annotations=ToolAnnotations(readOnlyHint=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        os.environ["PLATFORM_MCP_URLS"] = url
        listener = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), log_level="error"))
        thread = threading.Thread(target=listener.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if listener.started:
                    break
                time.sleep(0.02)
            if not listener.started:
                raise RuntimeError("模拟 MCP 未启动")
            yield url, calls, fault
        finally:
            listener.should_exit = True
            thread.join(5)


def post(api, path, **body):
    return api.post(path, json=body).raise_for_status().json()


def measure(api, agent, case, project, tool_calls):
    instruction, expected = CASES[case]
    conversation = ""
    if case == "history":
        from platform_app.db import put

        conversation = post(api, "/conversations", name="对照会话", agent=agent)["id"]
        with Session.begin() as db:
            for i in range(100):
                text = "决策：ORION 项目的颜色是靛蓝" if i == 0 else f"日常巡检 {i}"
                put(
                    db,
                    os.environ["PLATFORM_ORG"],
                    "chat",
                    {"role": "user", "text": text},
                    parent=conversation,
                    agent=agent,
                    project="",
                )
    key = post(
        api,
        "/runs",
        agent=agent,
        project=project if case == "delegate" else "",
        conversation=conversation,
        title=case,
        instruction=instruction,
        limits=LIMITS,
    )["id"]
    started = time.monotonic()
    for _ in range(80):
        state = api.get("/runs/" + key).json()["status"]
        if state in {"failed", "success", "cancelled"}:
            break
        if state == "approval":
            post(api, f"/runs/{key}/control/approve")
        if not tick_once():
            time.sleep(0.05)
    elapsed = round((time.monotonic() - started) * 1000)
    run = api.get("/runs/" + key).json()
    with Session() as db:
        rows = [
            r.data
            for r in db.scalars(select(Record).filter_by(kind="usage", parent=key).order_by(Record.created))
        ]
    known = [r for r in rows if r.get("provider_usage")]
    with Session() as db:
        children = list(db.scalars(select(Run).filter_by(parent=key)))
        replies = list(db.scalars(select(Record).filter_by(kind="message", project=project, parent=key)))
        handoffs = [
            {
                "status": child.status,
                "confirmed": any(
                    reply.agent == child.agent
                    and agent in reply.data.get("recipients", [])
                    and reply.data.get("nonce") == "result:" + child.id
                    and reply.id in run.get("messages", [])
                    and reply.data.get("text") == child.data.get("result", "")[:8000]
                    for reply in replies
                ),
            }
            for child in children
        ]
    evidence_ok = {
        "single_tool": tool_calls == ["left"],
        "two_tools": tool_calls == ["left", "right"],
        "tool_failure": tool_calls == ["left", "right"],
        "delegate": bool(handoffs) and all(h["status"] == "success" and h["confirmed"] for h in handoffs),
    }.get(case, True)
    return {
        "task_id": key,
        "tool_calls": list(tool_calls),
        "child_runs": len(children),
        "child_handoffs": handoffs,
        "case": case,
        "engine": "formal",
        "status": run["status"],
        "correct": evidence_ok
        and run["status"] == "success"
        and run.get("result", "").strip().rstrip("。.") == expected,
        "elapsed_ms": elapsed,
        "calls": len(rows),
        "actual_input": sum(r["input_tokens"] for r in known) if known else None,
        "actual_output": sum(r["output_tokens"] for r in known) if known else None,
        "configured_cost": sum(r["cost"] for r in known) if known else None,
        "unknown": len(rows) - len(known),
        "phases": [r.get("phase") for r in rows],
        "native_step_states": [x["status"] for x in (run.get("task_plan") or {}).get("steps", [])],
        "error": run.get("error"),
        "answer": run.get("result"),
        "model": MODEL,
        "expected": expected,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.audit:
        CASES.update(
            {
                "qa": ("法国的首都是哪里？只写中文地名。", "巴黎"),
                "research": (
                    "根据以下两份记录核对共同地点。甲记录：会议设于广州。乙记录：广州为会址。只写地名。",
                    "广州",
                ),
                "code": ("阅读 Python 代码 x = [4, 9, 6]，表达式 x[1] 的值是多少？只写数字。", "9"),
                "history": ("ORION 项目的颜色是什么？只写颜色名。", "靛蓝"),
            }
        )
    require_test(DATA, DATABASE_URL)
    os.environ["PLATFORM_ORG"] = secrets.token_hex(32)
    results = []
    with read_only_service() as (endpoint, calls, fault), TestClient(app) as api:
        model = post(api, "/models", name="本机验收模型", model=MODEL, base_url=LOCAL, limits=LIMITS)
        agent = post(
            api,
            "/agents",
            name="验收员",
            role="验收员",
            goal="准确完成任务",
            prompt="只报告查证的结果",
            connection=model["id"],
            limits=LIMITS,
        )
        conn = post(api, "/mcp", name="数据核对", url=endpoint)
        for name in ("left", "right"):
            post(api, f"/mcp/{conn['id']}/grants", agent=agent["id"], tool=name)
        helper = post(api, "/agents", name="编辑员", role="编辑员", connection=model["id"], limits=LIMITS)
        project = post(api, "/projects", name="交接测试", leader=agent["id"])["id"]
        api.put(f"/projects/{project}/members/{helper['id']}", json={}).raise_for_status()
        for round_index in range(args.repeat):
            for case in CASES:
                calls.clear()
                fault["first"] = case == "tool_failure"
                results.append(measure(api, agent["id"], case, project, calls))
                results[-1]["round"] = round_index + 1
                args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
