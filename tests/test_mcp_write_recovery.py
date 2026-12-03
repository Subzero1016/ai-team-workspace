"""A committed remote INSERT, lost response and reclaim by a fresh formal worker."""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime

import pytest
import uvicorn
from crewai.utilities.planning_types import StepObservation
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from platform_app.access import decrypt
from platform_app.connectors import OPERATION_META, RECEIPT_CONTRACT, REPLAY_CONTRACT, digest
from platform_app.db import DATA, Record, Run, Session
from platform_app.execution.checkpoint import scoped
from sqlalchemy import select
from starlette.responses import JSONResponse
from starlette.routing import Route
from test_platform import client as client
from test_platform import employee, post

# The business table deliberately permits duplicate payloads. Its AFTER INSERT
# trigger counts physical writes independently of the service's replay ledger.
SCHEMA = """
CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, value TEXT NOT NULL);
CREATE TABLE writes (entry_id INTEGER NOT NULL, value TEXT NOT NULL);
CREATE TRIGGER written AFTER INSERT ON entries BEGIN
  INSERT INTO writes VALUES (NEW.id, NEW.value);
END;
CREATE TABLE receipts (operation TEXT PRIMARY KEY, entry_id INTEGER NOT NULL);
CREATE TABLE lookups (operation TEXT NOT NULL);
CREATE TABLE arrivals (id INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT, value TEXT NOT NULL);
CREATE TABLE calls (seq INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT, value TEXT,
                    outcome TEXT NOT NULL, entry_id INTEGER NOT NULL);
"""


def rows(path, table):
    assert table in {"entries", "writes", "calls", "receipts", "arrivals", "lookups"}
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]


@contextmanager
def service(path, *, keyed, read_only, delay_receipt=False, post_failure=None):
    # Both HTTP endpoints run outside the Worker. Only the model's replies are scripted.
    committed = threading.Event()
    release_response = threading.Event()
    mcp = FastMCP("crash-recovery", stateless_http=True, json_response=True)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)

    method = "read_record" if read_only else "append_record"

    @mcp.resource("receipt://operations/{operation}")
    def lookup(operation: str) -> str:
        assert keyed
        with sqlite3.connect(path) as db:
            entry = db.execute(
                "SELECT e.id,e.value FROM receipts r JOIN entries e ON r.entry_id=e.id WHERE operation=?",
                (operation,),
            ).fetchone()
            assert entry
            previous = db.execute("SELECT COUNT(*) FROM lookups").fetchone()[0]
            db.execute("INSERT INTO lookups VALUES (?)", (operation,))
        if delay_receipt and not previous:
            return json.dumps({"status": "pending", "operation": operation})
        return json.dumps(
            {
                "operation": operation,
                "tool": method,
                "status": "completed",
                "args_digest": digest({"value": entry[1]}),
                "result": f"archive-receipt-{entry[0]}",
            }
        )

    def append_record(value: str, ctx: Context) -> str:
        meta = ctx.request_context.meta
        operation = (meta.model_dump() if meta else {}).get(OPERATION_META)
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO arrivals(operation,value) VALUES (?,?)", (operation, value))
        if keyed and not operation:
            raise ValueError("Missing required operation key")
        if post_failure == "delayed":

            def finish_later():
                if release_response.wait(30):
                    write(value, operation)
                    committed.set()

            threading.Thread(target=finish_later, daemon=True).start()
            raise RuntimeError("Original request queued by archive")
        entry_id, outcome = write(value, operation)
        if post_failure == "revoked":
            committed.set()
            raise RuntimeError("Archive committed but response lost")
        if outcome in {"read", "inserted"} and not committed.is_set():
            committed.set()
            if not release_response.wait(timeout=45):
                raise RuntimeError("Test controller did not release response")
        return f"archive-receipt-{entry_id}"

    def write(value, operation):
        with sqlite3.connect(path) as db:
            db.execute("BEGIN IMMEDIATE")
            receipt = (
                db.execute(
                    "SELECT e.id, e.value FROM receipts r JOIN entries e ON e.id=r.entry_id WHERE operation=?",
                    (operation,),
                ).fetchone()
                if keyed
                else None
            )
            if read_only:
                entry_id, outcome = 1, "read"
            elif receipt:
                entry_id, original = receipt
                if original != value:
                    raise ValueError("Same key with different arguments")
                outcome = "deduplicated"
            else:
                entry_id = db.execute("INSERT INTO entries(value) VALUES (?)", (value,)).lastrowid
                if keyed:
                    db.execute("INSERT INTO receipts VALUES (?,?)", (operation, entry_id))
                outcome = "inserted"
            db.execute(
                "INSERT INTO calls(operation,value,outcome,entry_id) VALUES (?,?,?,?)",
                (operation, value, outcome, entry_id),
            )
        return entry_id, outcome

    mcp.add_tool(
        append_record,
        name=method,
        annotations=ToolAnnotations(readOnlyHint=read_only),
        meta={REPLAY_CONTRACT: True, RECEIPT_CONTRACT: True} if keyed else {},
    )
    application = mcp.streamable_http_app()

    async def completion(request):
        payload = await request.json()
        schema = payload.get("response_format", {}).get("json_schema", {}).get("name")
        if schema == "native_plan":
            steps = [
                {
                    "step_number": 1,
                    "description": "Validate the input",
                    "tool_to_use": None,
                    "depends_on": [],
                },
                {
                    "step_number": 2,
                    "description": "Append via append_record",
                    "tool_to_use": method,
                    "depends_on": [1],
                },
                {
                    "step_number": 3,
                    "description": "Report the verified archive receipt",
                    "tool_to_use": None,
                    "depends_on": [2],
                },
            ]
            message = {
                "content": json.dumps(
                    {"plan": "Validate, append, then report", "ready": True, "steps": steps}
                )
            }
        elif schema == "StepObservation":
            message = {"content": StepObservation(step_completed_successfully=True).model_dump_json()}
        elif payload.get("tool_choice", {}).get("function", {}).get("name") == method:
            message = {
                "content": "",
                "tool_calls": [
                    {
                        "type": "function",
                        "id": "append-call",
                        "function": {
                            "name": method,
                            "arguments": json.dumps({"value": "recovery-fixture"}),
                        },
                    }
                ],
            }
        else:
            has_receipt = "archive-receipt-1" in json.dumps(payload["messages"])
            message = {"content": "Final Answer: " + ("archive-receipt-1" if has_receipt else "validated")}
        return JSONResponse(
            {"choices": [{"message": message}], "usage": {"prompt_tokens": 32, "completion_tokens": 12}}
        )

    application.routes.insert(0, Route("/v1/chat/completions", completion, methods=["POST"]))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(application, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until(lambda: server.started)
            yield origin, committed, release_response
        finally:
            release_response.set()
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def until(check, *, worker=None, timeout=55):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if worker and worker.poll() is not None:
            raise AssertionError(f"Worker exited unexpectedly: {worker.returncode}")
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError("Expected state was not reached")


@contextmanager
def worker_process(log_path):
    with log_path.open("wb") as log:
        with subprocess.Popen(
            [sys.executable, "-m", "platform_app.worker"],
            env={**os.environ, "WORKER_CONCURRENCY": "1"},
            stdout=log,
            stderr=subprocess.STDOUT,
        ) as worker:
            try:
                yield worker
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    worker.wait(timeout=10)


@pytest.mark.parametrize(
    ("keyed", "read_only", "manual"),
    [(True, False, False), (False, False, False), (False, True, False), (True, False, True)],
    ids=["verified-receipt", "unverifiable-write", "unverifiable-read", "manual-closure"],
)
def test_committed_mcp_write_survives_worker_loss(client, monkeypatch, keyed, read_only, manual):
    from uuid import uuid4

    evidence = DATA / "mcp-write-recovery" / uuid4().hex
    evidence.mkdir(parents=True)
    path = evidence / "server.sqlite3"
    method = "read_record" if read_only else "append_record"
    with service(path, keyed=keyed, read_only=read_only, delay_receipt=manual) as (
        origin,
        committed,
        release,
    ):
        monkeypatch.setenv("PLATFORM_MCP_URLS", origin + "/mcp")
        model = post(
            client,
            "/models",
            name="Recovery fixture",
            model="fixture",
            base_url=origin + "/v1",
            context_window=32000,
        )
        agent = employee(client, "Archivist", model["id"], memory=False)
        conn = post(client, "/mcp", name="Test archive", url=origin + "/mcp")
        grant = post(client, f"/mcp/{conn['id']}/grants", agent=agent, tool=method, allow_keyed_replay=keyed)
        run_id = post(
            client,
            "/runs",
            agent=agent,
            title="Archive recovery",
            instruction=f"Validate the input, call {method}, then report the returned receipt.",
        )["id"]

        def status():
            return client.get("/runs/" + run_id).raise_for_status().json()

        def events():
            return client.get(f"/runs/{run_id}/events").raise_for_status().json()

        with worker_process(evidence / "worker-first.log") as first:
            until(lambda: status()["status"] == "approval", worker=first)
            post(client, f"/runs/{run_id}/control/approve")
            assert committed.wait(20), "Server never signalled a committed transaction"
            # The MCP handler cannot return its first result until we release it.
            # Check both databases using independent reader connections before SIGKILL.
            assert len(rows(path, "entries")) == len(rows(path, "writes")) == int(not read_only)
            assert len(rows(path, "calls")) == 1
            with Session() as db:
                run = db.get(Run, run_id)
                assert run.status == "running"
                lease_deadline = run.lease_until
                claim = run.claim
                operation = run.data["active_operation"]
                assert scoped(db, run, "native_action", operation).data["status"] == "pending"
                approval = db.get(Record, run.data["approval"])
                assert approval.data["status"] == "dispatching" and approval.data["operation_id"] == operation
                at_crash = [s["status"] for s in run.data["task_plan"]["steps"]]
                assert at_crash == ["completed", "running", "pending"]
                cp = scoped(db, run, "native_checkpoint", run_id + ":task")
                native = json.loads(decrypt(cp.data["sealed"]))["state"]["todos"]["items"]
                checkpoint_at_crash = [s["status"] for s in native]
                assert checkpoint_at_crash == ["completed", "pending", "pending"]
            assert not any(e["kind"] == "tool_completed" for e in events())
            first.kill()
            assert first.wait(10) == -signal.SIGKILL
            release.set()
        with Session() as db:
            run = db.get(Run, run_id)
            assert run.status == "running" and run.claim == claim and run.lease_until == lease_deadline

        with worker_process(evidence / "worker-restarted.log") as second:
            until(lambda: status()["status"] in {"success", "failed", "paused"}, worker=second, timeout=135)
            result = status()
            assert result["id"] == run_id and result["engine"] == "crewai.agent_executor/1"
            trace = events()
            recovered = next(e for e in trace if e["kind"] == "recovered")
            assert datetime.fromisoformat(recovered["created"]) >= lease_deadline
            calls = rows(path, "calls")
            arrivals = rows(path, "arrivals")
            assert [r["operation"] for r in arrivals] == [r["operation"] for r in calls]
            writes = rows(path, "writes")
            entries = rows(path, "entries")
            assert entries == ([] if read_only else [{"id": 1, "value": "recovery-fixture"}])
            assert writes == ([] if read_only else [{"entry_id": 1, "value": "recovery-fixture"}])
            assert [c["outcome"] for c in calls] == (["read"] if read_only else ["inserted"])
            assert rows(path, "lookups") == ([{"operation": operation}] if keyed else [])
            assert all(c["entry_id"] == 1 and c["operation"] == operation for c in calls)
            assert sum(e["kind"] == "native_step_started" and e["step"] == 1 for e in trace) == 1
            assert (
                sum(e["kind"] == "native_observation" and e["step"] == 1 and e["succeeded"] for e in trace)
                == 1
            )
            if manual:
                from concurrent.futures import ThreadPoolExecutor

                assert result["status"] == "paused", result.get("error")
                url = f"/runs/{run_id}/verification"
                payload = {"operation": operation}
                assert client.post(url + "/close", json=payload).status_code == 409
                note = post(
                    client, url, **payload, reference="隔离测试库 entries/1", finding="confirmed_written"
                )
                assert note["args_digest"] == digest({"value": "recovery-fixture"})
                with ThreadPoolExecutor(2) as pool:
                    closed = list(pool.map(lambda _: client.post(url + "/close", json=payload), range(2)))
                assert all(r.is_success for r in closed), [r.text for r in closed]
                assert closed[0].json()["id"] == closed[1].json()["id"]
                until(lambda: status()["status"] in {"success", "failed"}, worker=second)
                result = status()
                trace = events()
                assert len(rows(path, "lookups")) == 2
                assert (
                    len(rows(path, "entries")) == len(rows(path, "writes")) == len(rows(path, "calls")) == 1
                )
            if keyed:
                assert [c["operation"] for c in calls] == [operation]
                assert result["status"] == "success", result.get("error")
                assert "archive-receipt-1" in result["result"]
                assert [s["status"] for s in result["task_plan"]["steps"]] == ["completed"] * 3
                recovery = next(i for i, e in enumerate(trace) if e["kind"] == "recovered")
                assert any(
                    e["kind"] == "checkpoint_restored" and e["completed"] == 1 for e in trace[recovery:]
                )
                assert any(
                    e["kind"] == "native_observation" and e["step"] == 3 and e["succeeded"]
                    for e in trace[recovery:]
                )
                assert sum(e["kind"] == "tool_completed" for e in trace) == 1
                assert sum(e["kind"] == "receipt_lookup" for e in trace) == 1 + int(manual)
            else:
                assert result["status"] == "paused" and result["verification_required"]
                assert client.post(f"/runs/{run_id}/control/resume").status_code == 409
                assert client.post(f"/runs/{run_id}/control/retry").status_code == 409
                assert not any(e["kind"] in {"tool_completed", "receipt_lookup"} for e in trace)
                evidence_url = f"/runs/{run_id}/verification"
                note = {
                    "operation": operation,
                    "reference": "隔离测试库 / calls / 1",
                    "finding": "inconclusive",
                }
                assert client.post(evidence_url, json={**note, "operation": "0" * 64}).status_code == 409
                evidence_id = post(client, evidence_url, **note)["id"]
                assert post(client, evidence_url, **note)["id"] == evidence_id
                assert sum(e["kind"] == "manual_verification" for e in events()) == 1
                post(client, evidence_url, **{**note, "finding": "confirmed_written"})
                assert client.post(evidence_url + "/close", json={"operation": operation}).status_code in (
                    403,
                    409,
                )
                post(client, evidence_url, **{**note, "finding": "confirmed_absent"})
                conflict = client.post(evidence_url + "/close", json={"operation": operation})
                assert conflict.status_code == 409 and "延迟提交" in conflict.text
                assert status()["status"] == "paused" and len(rows(path, "calls")) == 1
            with Session() as db:
                assert db.get(Record, grant["id"]).data["used"] == 1
                assert len(list(db.scalars(select(Run).filter_by(org=os.environ["PLATFORM_ORG"])))) == 1
                receipt = scoped(db, db.get(Run, run_id), "native_action", operation)
                assert receipt.data["status"] == ("completed" if keyed else "pending")
            report = dict(
                task_id=run_id,
                engine=result["engine"],
                worker_before=first.pid,
                worker_after=second.pid,
                termination="SIGKILL",
                fault="server COMMIT confirmed; MCP response held before return",
                platform_at_kill=at_crash,
                native_checkpoint_at_kill=checkpoint_at_crash,
                approval_at_kill="dispatching",
                ledger_at_kill="pending",
                operation_id=operation,
                lease_expires_at=lease_deadline.isoformat(),
                recovered_at=recovered["created"],
                arrivals=arrivals,
                actual_calls=calls,
                receipt_lookups=rows(path, "lookups"),
                method=method,
                actual_writes=writes,
                entries=entries,
                status=result["status"],
                result=result.get("result"),
                steps=result["task_plan"]["steps"],
                charge_count=1,
                verification_required=result.get("verification_required", False),
            )
            for filename, data in [("result.json", report), ("events.json", trace)]:
                (evidence / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            print(
                f"task={run_id} calls={len(calls)} writes={len(writes)} state={result['status']} evidence={evidence}",
                flush=True,
            )


@pytest.mark.parametrize("failure", ["delayed", "revoked", "resume"])
def test_uncertain_write_cannot_be_redispatched(client, monkeypatch, failure):
    evidence = DATA / "mcp-write-recovery" / (failure + "-" + os.environ["PLATFORM_ORG"])
    evidence.mkdir(parents=True)
    path = evidence / "late.sqlite3"
    post_failure = "revoked" if failure == "resume" else failure
    with service(path, keyed=True, read_only=False, post_failure=post_failure) as (origin, committed, release):
        monkeypatch.setenv("PLATFORM_MCP_URLS", origin + "/mcp")
        model = post(
            client, "/models", name="回执模型", model="fixture", base_url=origin + "/v1", context_window=32000
        )
        agent = employee(client, "Archivist", model["id"], memory=False)
        conn = post(client, "/mcp", name="延迟存档", url=origin + "/mcp")
        grant = post(
            client, f"/mcp/{conn['id']}/grants", agent=agent, tool="append_record", allow_keyed_replay=True
        )
        key = post(
            client,
            "/runs",
            agent=agent,
            title="核验",
            instruction="Validate the input, call append_record, then report the returned receipt.",
        )["id"]

        def state():
            return client.get("/runs/" + key).raise_for_status().json()

        with worker_process(evidence / "worker.log") as worker:
            until(lambda: state()["status"] == "approval", worker=worker)
            post(client, f"/runs/{key}/control/approve")
            until(lambda: state()["status"] == "paused", worker=worker)
            op = state()["verification_operation"]
            url = f"/runs/{key}/verification"
            if failure == "resume":
                assert committed.is_set()
                queued = post(client, f"/runs/{key}/control/resume")
                assert queued["status"] == "queued" and not queued["verification_required"]
                until(lambda: state()["status"] == "success", worker=worker)
                assert rows(path, "lookups") == [{"operation": op}]
                assert len(rows(path, "writes")) == len(rows(path, "arrivals")) == 1
                assert client.get(url).json()[0]["finding"] == "verified_receipt"
                return
            if failure == "delayed":
                assert rows(path, "entries") == []
                finding = "confirmed_absent"
            else:
                assert committed.is_set() and len(rows(path, "entries")) == 1
                assert client.delete("/mcp-grants/" + grant["id"]).is_success
                finding = "confirmed_written"
            post(client, url, operation=op, finding=finding, reference="独立测试库流水核对")
            assert client.post(url + "/close", json={"operation": op}).status_code in {403, 409}
            assert client.post(f"/runs/{key}/control/resume").status_code == 409
            release.set()
            assert committed.wait(10)
            assert len(rows(path, "entries")) == len(rows(path, "writes")) == len(rows(path, "arrivals")) == 1
            assert not rows(path, "lookups")
            assert state()["status"] == "paused"
            post(client, f"/runs/{key}/control/cancel")
            assert state()["verification_state"] == "archived"
            (evidence / "resolution.json").write_text(
                json.dumps(
                    {
                        "task_id": key,
                        "operation_id": op,
                        "finding": finding,
                        "verification": state()["verification_state"],
                        "outcome": state()["status"],
                        "calls": rows(path, "calls"),
                        "actual_writes": rows(path, "writes"),
                    },
                    indent=2,
                )
            )
