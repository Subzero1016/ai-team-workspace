"""Create a workspace-local database and artifact backup while writers are paused."""

import json
import os
import sys
import tarfile
import uuid

from platform_app.db import DATA, Session, now
from sqlalchemy import text

TABLES = ("alembic_version", "records", "runs", "events")
CONTENTS = ("artifacts", "platform_key", "platform_org")


def backup():
    target = DATA / "backups"
    target.mkdir(mode=0o700, exist_ok=True)
    archive = target / (now().strftime("workspace-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12] + ".tar.gz")
    partial = archive.with_suffix(".partial")
    snapshot = target / (archive.stem + ".json")
    try:
        with os.fdopen(os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            with Session.begin() as db:
                db.execute(text("set transaction isolation level repeatable read"))
                tables = {
                    table: [row[0] for row in db.execute(text(f"SELECT row_to_json(t) FROM {table} t"))]
                    for table in TABLES
                }
                json.dump(tables, handle, ensure_ascii=False)
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            with tarfile.open(fileobj=handle, mode="w:gz") as tar:
                tar.add(snapshot, arcname="database.json")
                for name in CONTENTS:
                    if (DATA / name).exists():
                        tar.add(DATA / name, arcname=name)
        partial.rename(archive)
    finally:
        partial.unlink(missing_ok=True)
        snapshot.unlink(missing_ok=True)
    print(archive)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("用法：python scripts/backup.py")
    backup()
