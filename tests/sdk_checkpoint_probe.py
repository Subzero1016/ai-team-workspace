"""Crash a synthetic two-step Crew mid-inference, then try the public checkpoint restore."""

import argparse
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sandbox import require_test  # noqa: E402


def verify_resume(crew, *, requires_plan, completed_steps, unresolved_request):
    """Preflight only. Never start a second kickoff based on a snapshot alone."""
    from platform_app.execution.crewai_adapter import NativePlanIncomplete

    if unresolved_request:
        raise NativePlanIncomplete("已派发请求缺少回执，需要人工核对")
    agent = crew.agents[0]
    if requires_plan and not agent.planning_enabled:
        raise NativePlanIncomplete("检查点缺少原任务规划配置")
    state = agent.agent_executor.state if agent.agent_executor else None
    restored = (
        {s.step_number: s.result for s in state.todos.items if s.status == "completed"} if state else {}
    )
    if completed_steps != restored:
        raise NativePlanIncomplete("已完成步骤与数据库回执不一致")


def child(url, folder, restore):
    # A restored entity must never contact a default provider during this experiment.
    def offline(name, args):
        if (
            name == "socket.connect"
            and args[0].family in (socket.AF_INET, socket.AF_INET6)
            and args[1][0] not in ("127.0.0.1", "::1")
        ):
            raise RuntimeError("检查点恢复仅允许测试回环服务")

    from platform_app.db import DATA, DATABASE_URL

    require_test(DATA, DATABASE_URL)
    sys.addaudithook(offline)
    os.environ.update(
        OPENAI_BASE_URL=url, OPENAI_API_KEY="test", CREWAI_DISABLE_TELEMETRY="true", OTEL_SDK_DISABLED="true"
    )
    from crewai import Crew
    from crewai.llms.providers.openai.completion import OpenAICompletion
    from crewai.state.checkpoint_config import CheckpointConfig
    from platform_app.execution.crewai_adapter import (
        NativePlanIncomplete,
        build_crew,
        completed_result,
    )

    if restore:
        crew = Crew.from_checkpoint(CheckpointConfig(restore_from=restore))
    else:
        llm = OpenAICompletion(model="gpt-4o-mini", base_url=url, api_key="test", max_retries=0, timeout=5)
        cfg = CheckpointConfig(
            location=folder, on_events=["task_started", "step_observation_completed"], max_checkpoints=4
        )
        crew = build_crew(
            llm,
            role="验收",
            goal="完成两个步骤",
            backstory="测试",
            instruction="先完成 ALPHA，再完成 BETA。",
            checkpoint=cfg,
        )
    if not restore and os.getenv("NATIVE_STOCK_CREW") == "1":
        crew = Crew(
            agents=crew.agents,
            tasks=crew.tasks,
            checkpoint=cfg,
            cache=False,
            memory=False,
            tracing=False,
            verbose=False,
        )
    if restore:
        agent = crew.agents[0]
        state = agent.agent_executor.state if agent.agent_executor else None
        try:
            verify_resume(crew, requires_plan=True, completed_steps={1: "complete"}, unresolved_request=False)
            refused = False
        except NativePlanIncomplete:
            refused = True
        Path(folder, "restored-state.txt").write_text(
            json.dumps(
                {
                    "planning_enabled": agent.planning_enabled,
                    "platform_preflight_refused": refused,
                    "saved_steps": len(state.todos.items) if state else 0,
                    "completed_steps": sum(s.status == "completed" for s in state.todos.items)
                    if state
                    else 0,
                }
            )
        )
    try:
        completed_result(crew)
    finally:
        write_result(folder, crew)


def write_result(folder, crew):
    state = crew.agents[0].agent_executor.state
    Path(folder, "completed-state.txt").write_text(
        json.dumps(
            {
                "replans": state.replan_count,
                "steps": [[s.step_number, s.status] for s in state.todos.items],
            }
        )
    )


def probe():
    from platform_app.db import DATA, DATABASE_URL

    require_test(DATA, DATABASE_URL)
    phase = "first"
    calls = {"first": [], "restore": [], "replay": [], "replan": []}
    digests = {"first": [], "restore": [], "replay": [], "replan": []}
    denied = []
    reached = threading.Event()
    release = threading.Event()

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            tools = [t["function"]["name"] for t in body.get("tools", [])]
            message = {"role": "assistant", "content": "Final Answer: complete"}
            stop = "stop"
            if "create_reasoning_plan" in tools:
                kind = "plan"
                args = {
                    "plan": "two items",
                    "ready": True,
                    "steps": [
                        {
                            "step_number": i,
                            "description": label,
                            "tool_to_use": None,
                            "depends_on": [] if i == 1 else [1],
                        }
                        for i, label in [(1, "STEP_ALPHA"), (2, "STEP_BETA")]
                    ],
                }
                if phase == "replan" and "plan" in calls[phase]:
                    args["steps"] = [
                        {
                            "step_number": 3,
                            "description": "REPLACEMENT",
                            "tool_to_use": None,
                            "depends_on": [1],
                        }
                    ]
                message.update(
                    content=None,
                    tool_calls=[
                        {
                            "id": "plan-call",
                            "type": "function",
                            "function": {"name": "create_reasoning_plan", "arguments": json.dumps(args)},
                        }
                    ],
                )
                stop = "tool_calls"
            elif body.get("response_format"):
                kind = "observer"
                fault = phase == "replan" and "step_beta" in calls[phase] and calls[phase].count("plan") == 1
                message["content"] = json.dumps(
                    {
                        "step_completed_successfully": not fault,
                        "remaining_plan_still_valid": not fault,
                        "needs_full_replan": fault,
                        "key_information_learned": "ok",
                        "suggested_refinements": None,
                        "replan_reason": "fixture: step two unavailable" if fault else None,
                        "goal_already_achieved": False,
                    }
                )
            else:
                current = body["messages"][-1]["content"]
                kind = (
                    "step_beta"
                    if "STEP_BETA" in current
                    else "step_alpha"
                    if "STEP_ALPHA" in current
                    else "execution"
                )
            body_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
            digests[phase].append(body_hash)
            calls[phase].append(kind)
            if phase == "replay":
                index = len(calls["replay"]) - 1
                receipts = json.loads(journal.read_text())
                if (
                    index >= len(receipts)
                    or receipts[index]["digest"] != body_hash
                    or "response" not in receipts[index]
                ):
                    denied.append(kind)
                    self.send_error(409, "Unsettled or diverged request")
                    return
                packet = receipts[index]["response"].encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(packet)))
                self.end_headers()
                self.wfile.write(packet)
                return
            if phase == "first":
                receipts = json.loads(journal.read_text())
                receipts.append({"digest": body_hash})
                journal.write_text(json.dumps(receipts))
            if phase == "first" and kind == "step_beta":
                reached.set()
                release.wait(20)
            encoded = json.dumps(
                {
                    "id": "fixture",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "gpt-4o-mini",
                    "choices": [{"index": 0, "message": message, "finish_reason": stop}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
                }
            ).encode()
            if phase == "first" and kind != "step_beta":
                receipts[-1]["response"] = encoded.decode()
                journal.write_text(json.dumps(receipts))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            try:
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with TemporaryDirectory(dir=DATA) as folder, ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        journal = Path(folder, "test-receipts.txt")
        journal.write_text("[]")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cmd = [sys.executable, __file__, "--child", f"http://127.0.0.1:{server.server_port}/v1", folder]
        proc = subprocess.Popen(cmd, start_new_session=True)
        try:
            if not reached.wait(18):
                raise RuntimeError(f"第二步骤中断点未到达: {calls}")
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(5)
            release.set()
            files = sorted(Path(folder).rglob("*.json"), key=lambda p: p.stat().st_mtime_ns)
            if not files:
                raise RuntimeError("官方检查点未持久化")
            phase = "restore"
            restored = subprocess.run([*cmd, str(files[-1])], timeout=30, check=False)
            phase = "replay"
            replay = subprocess.run(cmd, timeout=30, check=False)
            phase = "replan"
            state_file = Path(folder, "completed-state.txt")
            state_file.unlink(missing_ok=True)
            fixed = subprocess.run(cmd, timeout=30, check=False)
            return dict(
                injected_failure={
                    "calls": calls[phase],
                    "exit": fixed.returncode,
                    "result": json.loads(state_file.read_text()) if state_file.exists() else None,
                },
                replay_from_receipts=calls["replay"][: len(calls["replay"]) - len(denied)],
                denied_replay_operations=denied,
                replay_exit=replay.returncode,
                before_crash=calls["first"],
                after_public_restore=calls["restore"],
                checkpoints=len(files),
                restore_exit=restored.returncode,
                repeated_plan="plan" in calls["restore"],
                identical_model_requests=sum(h in digests["first"] for h in digests["restore"]),
                restored_state=json.loads(Path(folder, "restored-state.txt").read_text()),
            )
        finally:
            release.set()
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", nargs="+")
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    if opts.child:
        child(*opts.child[:2], next(iter(opts.child[2:]), None))
    elif opts.output:
        opts.output.write_text(json.dumps(probe(), indent=2) + "\n")
