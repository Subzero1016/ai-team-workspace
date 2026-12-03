import asyncio
import gzip
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi import HTTPException
from platform_app import models, network, storage
from platform_app.db import Event, Session, engine, now
from platform_app.models import Completion
from platform_app.worker import tick_once
from sqlalchemy import select, text
from test_platform import client as client
from test_platform import drain, employee, post


def test_network_destination_policy(monkeypatch):
    url = "https://mcp.example.internal/mcp"
    monkeypatch.setenv("PLATFORM_MCP_URLS", url)
    monkeypatch.setenv("PLATFORM_MCP_CIDRS", "10.24.0.0/24")
    assert network.pinned_address("mcp.example.internal", ["10.24.0.15"], url=url) == "10.24.0.15"
    for answers, endpoint in [
        (["10.24.0.15"], None),
        (["10.24.0.15", "10.25.0.1"], url),
        (["169.254.169.254"], url),
        (["::1"], url),
    ]:
        with pytest.raises(HTTPException):
            network.pinned_address("mcp.example.internal", answers, url=endpoint)
    assert network.pinned_address("example.org", ["1.1.1.1"]) == "1.1.1.1"


def test_pinned_transport_limits(monkeypatch):
    observed = []

    async def resolve(*args, **kwargs):
        return [(2, 1, 6, "", ("1.1.1.1", 443))]

    async def receive(self, req):
        observed.append((req.url.host, req.headers["host"], req.extensions["sni_hostname"]))
        return httpx.Response(302, headers={"location": "https://other.example/"})

    async def check():
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", receive)
        async with network.PinnedTransport("https://service.example/mcp") as adapter:
            with pytest.raises(HTTPException):
                await adapter.handle_async_request(httpx.Request("POST", "https://service.example/mcp"))

        async def chunks():
            yield bytes(1_000_001)
            yield bytes(1_000_001)

        stream = network.LimitedStream(httpx.Response(200, content=chunks()))
        with pytest.raises(HTTPException):
            async for _ in stream:
                pass
        await stream.aclose()

    asyncio.run(check())
    assert observed == [("1.1.1.1", "service.example", "service.example")]


def test_artifact_directory_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA", tmp_path)
    storage.store.write("tenant", "first", b"test")
    assert storage.store.read("tenant", "first", 2) == b"te"
    root = tmp_path / "artifacts"
    (root / "alias").symlink_to(root / "tenant", target_is_directory=True)
    (root / "tenant" / "alias").symlink_to(root / "tenant" / "first")
    for org, key in [("alias", "first"), ("tenant", "alias"), ("..", "first"), ("tenant", "../first")]:
        with pytest.raises(HTTPException):
            storage.store.read(org, key, 20)
        with pytest.raises(HTTPException):
            storage.store.write(org, key, b"other")
    assert storage.store.read("tenant", "first", 8) == b"test"


def test_telemetry_unknown_and_timeout(client, monkeypatch):
    model = post(client, "/models", name="测试", model="fixture")
    agent = employee(client, "监测", model["id"])

    def timeout(*args, **kwargs):
        raise TimeoutError("private-fixture-value")

    from platform_app.execution import gateway

    monkeypatch.setattr(gateway, "provider", timeout)
    key = post(client, "/runs", title="超时", instruction="private-fixture-value", agent=agent)["id"]
    result = drain(client, [key])[0]
    assert result["status"] == "paused" and result["verification_required"] and result["calls"] == 1
    data = client.get("/telemetry").json()
    assert "private-fixture-value" not in json.dumps(data)
    usage = [e for e in data if e["kind"] == "usage"]
    assert len(usage) == 1 and all(e["cost"] is None and e["input_tokens"] is None for e in usage)
    first = client.get("/telemetry?limit=1").json()[0]
    assert client.get("/telemetry?before=" + str(first["id"])).json()[0]["id"] < first["id"]
    summary = client.get("/workspace-summary").json()
    assert summary["known_tokens"] == 0 and summary["unknown_usage"] == 1
    ops = client.get("/operations").json()
    assert ops["unknown_usage"] == 1 and ops["worker_recent"] and ops["today_tokens"] == 0


def test_db_connection_recovery_and_batch_archive(client, monkeypatch):
    from archive_events import archive, expired

    with engine.connect() as victim, engine.begin() as control:
        pid = victim.scalar(text("select pg_backend_pid()"))
        assert control.scalar(text("select pg_terminate_backend(:pid)"), {"pid": pid})
        from sqlalchemy.exc import DBAPIError

        with pytest.raises(DBAPIError):
            victim.execute(text("select 1"))
    assert client.get("/health").is_success
    agent = employee(client, "恢复员", post(client, "/models", name="模拟", model="mock")["id"])
    monkeypatch.setattr(models.adapter, "complete", lambda *a, **k: Completion("交付", 2, 1, 1))
    key = post(client, "/runs", agent=agent, title="恢复", instruction="private-log-content")["id"]
    assert tick_once() and client.get("/runs/" + key).json()["status"] == "success"
    from datetime import UTC, datetime, time

    day = (now() - timedelta(days=120)).date()
    archived_at = datetime.combine(day, time(0, 5), UTC)
    with Session.begin() as db:
        events = list(db.scalars(select(Event).where(Event.run == key)))
        for e in events:
            e.created = archived_at
        expected = sum(e.kind != "delta" for e in events)
    assert not any(e["run_id"] == key for e in client.get("/telemetry").json())
    path, count = archive(day)
    assert count == expected > 0 and path in expired(90)
    assert "private-log-content" not in gzip.open(path, "rt").read()
    assert client.get(f"/runs/{key}/events").json()
    path.unlink()


def test_batch_cleanup_requires_matching_environment_and_confirmation(tmp_path):
    from sandbox import BATCHES, load

    cmd = [sys.executable, "scripts/sandbox.py"]
    batch = subprocess.check_output([*cmd, "create", "test", "cleanup-regression"], text=True).strip()
    base, info = load(batch)
    assert base.parent == BATCHES and base / "data" != Path(os.environ["DATA_DIR"])
    assert subprocess.run([*cmd, "clean", batch, "--confirm", "mismatch"], capture_output=True).returncode
    with psycopg.connect(info["dsn"]):
        assert subprocess.run([*cmd, "clean", batch, "--confirm", batch], capture_output=True).returncode
    manifest = base / "manifest.json"
    original = manifest.read_text()
    try:
        manifest.write_text(json.dumps({**info, "source": "incorrect"}))
        with pytest.raises(ValueError, match="数据库来源"):
            load(batch)
    finally:
        manifest.write_text(original)
    assert json.loads(subprocess.check_output([*cmd, "preview", batch]))["source"] == "cleanup-regression"
    subprocess.run([*cmd, "clean", batch, "--confirm", batch], check=True, capture_output=True)
    assert not base.exists() and (BATCHES / (batch + ".tar.gz")).exists()
