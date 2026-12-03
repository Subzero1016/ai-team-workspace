"""Restore an archive to an empty PostgreSQL database and a new data directory."""

import argparse
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

from alembic import command
from alembic.config import Config
from backup import CONTENTS, TABLES
from sqlalchemy import create_engine, inspect, text


def restore(archive, destination, url):
    engine = create_engine(url)
    destination = destination.resolve()
    if engine.dialect.name != "postgresql" or inspect(engine).get_table_names():
        raise ValueError("目标必须是空的 PostgreSQL 数据库")
    if destination.exists():
        raise ValueError("目标数据目录必须是尚未使用的新目录")
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        path = Path(staging)
        with tarfile.open(archive, "r:gz") as tar:
            for entry in tar:
                if entry.name == "platform_token" and entry.isfile():
                    continue  # Older archives included the retired workspace credential.
                pieces = Path(entry.name).parts
                if (
                    not pieces
                    or pieces[0] not in (*CONTENTS, "database.json")
                    or ".." in pieces
                    or not (entry.isfile() or entry.isdir())
                    or (pieces[0] != "artifacts" and len(pieces) != 1)
                ):
                    raise ValueError("备份包含无效条目")
                tar.extract(entry, path, filter="data")
        snapshot = path / "database.json"
        rows = json.loads(snapshot.read_text())
        if set(rows) != set(TABLES):
            raise ValueError("备份表结构不匹配")
        snapshot.unlink()
        for name in CONTENTS[1:]:
            if (path / name).exists():
                (path / name).chmod(0o600)
        configuration = Config("backend/alembic.ini")
        with engine.begin() as db:
            configuration.attributes["connection"] = db
            # Revision 0003 only adds an index. Archives written by 0002 retain the same row shape.
            revision = "0002" if rows["alembic_version"] == [{"version_num": "0002"}] else "head"
            command.upgrade(configuration, revision)
            if rows["alembic_version"] != [
                {"version_num": db.scalar(text("select version_num from alembic_version"))}
            ]:
                raise ValueError("备份与当前迁移版本不一致")
            for table in TABLES[1:]:
                db.execute(
                    text(
                        f"insert into {table} select * from json_populate_recordset(null::{table}, cast(:rows as json))"
                    ),
                    {"rows": json.dumps(rows[table])},
                )
            db.execute(
                text(
                    "select setval(pg_get_serial_sequence('events','id'), coalesce(max(id),1), count(*)>0) from events"
                )
            )
            if revision != "head":
                command.upgrade(configuration, "head")
            destination.mkdir(mode=0o700)
            try:
                for item in path.iterdir():
                    os.rename(item, destination / item.name)
                db.commit()
            except BaseException:
                shutil.rmtree(destination)
                raise
    engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    restore(args.archive, args.destination, os.environ["RESTORE_DATABASE_URL"])
