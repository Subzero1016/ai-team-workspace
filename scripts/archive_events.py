"""Archive redacted operational events by UTC day. Business run history stays queryable."""

import argparse
import gzip
import json
import os
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from platform_app.db import DATA, Event, Session
from platform_app.observability import log_entries
from sqlalchemy import select


def archive(day):
    folder = DATA / "telemetry-archive"
    folder.mkdir(mode=0o700, exist_ok=True)
    start = datetime.combine(day, time.min, UTC)
    if start.date() >= datetime.now(UTC).date():
        raise ValueError("仅归档已结束的 UTC 日期")
    target = folder / (day.isoformat() + ".jsonl.gz")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        path = Path(temp.name)
    count = 0
    try:
        with Session() as db, gzip.open(path, "wt", encoding="utf-8") as out:
            query = (
                select(Event)
                .where(
                    Event.created >= start, Event.created < start + timedelta(days=1), Event.kind != "delta"
                )
                .order_by(Event.id)
            )
            for entry in log_entries(db, query):
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")
                count += 1
        os.replace(path, target)
    finally:
        path.unlink(missing_ok=True)
    return target, count


def expired(days):
    if days < 1:
        raise ValueError("保留天数至少为 1")
    cutoff = datetime.now(UTC).date() - timedelta(days=days)
    return [
        p
        for p in (DATA / "telemetry-archive").glob("????-??-??.jsonl.gz")
        if p.is_file() and not p.is_symlink() and date.fromisoformat(p.name[:10]) < cutoff
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--day", type=date.fromisoformat)
    parser.add_argument("--retention-days", type=int, default=90)
    parser.add_argument("--prune", action="store_true")
    args = parser.parse_args()
    if args.day:
        print(*archive(args.day))
    for path in expired(args.retention_days):
        print(path)
        if args.prune:
            path.unlink()
