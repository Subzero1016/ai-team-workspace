"""Collect run and provider accounting before the isolated pytest tenant is released."""

import argparse
import json
import os
import time
from pathlib import Path

import pytest

CASES = {
    "test_local_window_with_long_chat": ("长会话", "本地 Qwen"),
    "test_independent_mcp_steps_each_require_approval_and_receipt": ("并行 MCP 步骤", "确定性模型及真实 MCP"),
    "test_real_remaining_plan_after_injected_missing_result": ("观察失败后重规划", "本地 Qwen"),
}


class RunMetrics:
    def __init__(self):
        self.rows = []

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        started = time.monotonic()
        outcome = yield
        if outcome.excinfo is not None:
            return
        from platform_app.db import Record, Run, Session
        from sqlalchemy import select

        case, provider = CASES[item.name]
        with Session() as db:
            run = db.scalars(select(Run).filter_by(org=os.environ["PLATFORM_ORG"])).one()
            usage = list(db.scalars(select(Record).filter_by(org=run.org, kind="usage", parent=run.id)))
            metered = [row.data for row in usage if row.data.get("provider_usage")]
            self.rows.append(
                {
                    "case": case,
                    "provider": provider,
                    "run": run.id,
                    "status": run.status,
                    "calls": len(usage),
                    "input_tokens": sum(r["input_tokens"] for r in metered),
                    "output_tokens": sum(r["output_tokens"] for r in metered),
                    "unknown": len(usage) - len(metered),
                    "configured_cost": sum(r["cost"] for r in metered) if metered else None,
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                }
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("TEST_REAL_MODEL", "Qwen2.5-0.5B-Instruct")
    os.environ.setdefault("TEST_REAL_BASE_URL", "http://127.0.0.1:8088/v1")
    metrics = RunMetrics()
    code = pytest.main(
        [
            "-q",
            "--tb=short",
            "tests/test_platform.py",
            "tests/test_optional_planning.py",
            "tests/test_recovery_boundaries.py",
            "-k",
            " or ".join(CASES),
        ],
        plugins=[metrics],
    )
    args.output.write_text(json.dumps(metrics.rows, ensure_ascii=False, indent=2) + "\n")
    raise SystemExit(code or int(len(metrics.rows) != len(CASES)))
