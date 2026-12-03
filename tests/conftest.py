"""Bind integration tests to a verified batch before platform_app opens an engine."""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from sandbox import load  # noqa: E402

_created = None


def pytest_configure(config):
    global _created
    ident = os.getenv("PLATFORM_BATCH")
    if not ident:
        ident = subprocess.check_output(
            [sys.executable, str(ROOT / "scripts/sandbox.py"), "create", "test", "pytest"], text=True
        ).strip()
        _created = ident
    base, info = load(ident)
    if info["environment"] != "test":
        raise pytest.UsageError("自动测试需要 test 批次")
    if os.getenv("TEST_REAL_MODEL") and urlsplit(os.getenv("TEST_REAL_BASE_URL", "")).hostname not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        raise pytest.UsageError("集成测试仅使用本地模型")
    os.environ.update(
        DATA_DIR=str(base / "data"),
        DATABASE_URL=info["dsn"].replace("postgresql:", "postgresql+psycopg:"),
        CREWAI_STORAGE_DIR=str(base / "data/crewai"),
        PLATFORM_BATCH=ident,
        PLATFORM_ENV="test",
        REDIS_URL="",
        EMBEDDING_MODEL="",
        PYTHON_DOTENV_DISABLED="1",
        PYTHONPATH=str(ROOT / "backend"),
    )
    for key in ("PLATFORM_KEY", "PLATFORM_ORG"):
        os.environ.pop(key, None)
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", "head"],
        env=os.environ,
        cwd=ROOT,
        check=True,
    )


def pytest_unconfigure(config):
    if _created:
        # No worker or client survives an automatically provisioned pytest batch.
        from sandbox import BATCHES, PG

        subprocess.run(
            [PG / "pg_ctl", "-D", BATCHES / _created / "pg", "-m", "fast", "stop"], stdout=subprocess.DEVNULL
        )


@pytest.fixture(autouse=True)
def isolated_provider(monkeypatch):
    """Allow integration tests to contact only the explicitly selected loopback model."""
    from native_fixture import reply
    from platform_app import models
    from platform_app.execution import gateway

    default_adapter = models.adapter
    default_complete = default_adapter.complete
    original = gateway.provider

    def guarded(config, payload, timeout):
        if models.adapter is not default_adapter or models.adapter.complete != default_complete:
            return reply(models.adapter, config, payload, timeout)
        allowed = os.getenv("TEST_REAL_BASE_URL", "").rstrip("/")
        if (
            not allowed
            or config["base_url"].rstrip("/") != allowed
            or urlsplit(allowed).hostname not in {"localhost", "127.0.0.1", "::1"}
        ):
            raise RuntimeError("Test fixture requires an injected provider")
        return original(config, payload, timeout)

    monkeypatch.setattr(gateway, "provider", guarded)
