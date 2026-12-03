"""Provision a private PostgreSQL cluster and data directory for one labelled test batch."""

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
BATCHES = ROOT / ".runtime" / "sandboxes"
PG = ROOT / ".runtime/pg/native/bin"


def unused_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def create(environment, source):
    ident = uuid.uuid4().hex
    base = BATCHES / ident
    base.mkdir(mode=0o700, parents=True)
    secret = secrets.token_hex(24)
    pw = base / "password"
    pw.write_text(secret)
    try:
        subprocess.run(
            [
                PG / "initdb",
                "-D",
                base / "pg",
                "-U",
                "sandbox",
                "-A",
                "scram-sha-256",
                "--pwfile",
                pw,
                "--no-locale",
                "--encoding=UTF8",
            ],
            stdout=sys.stderr,
            check=True,
        )
    finally:
        pw.unlink(missing_ok=True)
    port = unused_port()
    subprocess.run(
        [
            PG / "pg_ctl",
            "-D",
            base / "pg",
            "-l",
            base / "postgres.log",
            "-o",
            f"-h 127.0.0.1 -p {port} -k ''",
            "-w",
            "start",
        ],
        stdout=sys.stderr,
        check=True,
    )
    dsn = f"postgresql://sandbox:{secret}@127.0.0.1:{port}/postgres"
    with psycopg.connect(dsn) as db:
        system = db.execute("select system_identifier from pg_control_system()").fetchone()[0]
    (base / "data").mkdir(mode=0o700)
    info = dict(
        batch=ident,
        source=source,
        environment=environment,
        created=datetime.now(UTC).isoformat(),
        system=system,
        dsn=dsn,
    )
    with psycopg.connect(dsn) as db:
        stamp_database(db, info)
    (base / "manifest.json").write_text(json.dumps(info))
    print(ident)


def provenance(info):
    return {k: info[k] for k in ("environment", "batch", "source", "created", "system")}


def stamp_database(db, info):
    note = sql.Literal(json.dumps(provenance(info), sort_keys=True))
    db.execute(sql.SQL("COMMENT ON DATABASE postgres IS {}").format(note))


def require_test(data, dsn):
    ident = os.getenv("PLATFORM_BATCH")
    if not ident:
        raise SystemExit("请先用 scripts/sandbox.py create test 创建批次，再使用 run 启动评测")
    base, info = load(ident)
    if (
        info["environment"] != "test"
        or data != base / "data"
        or dsn != info["dsn"].replace("postgresql:", "postgresql+psycopg:")
    ):
        raise SystemExit("评测环境与独立测试数据库不匹配")


def load(ident):
    if uuid.UUID(hex=ident).hex != ident:
        raise ValueError("无效批次")
    base = BATCHES / ident
    if base.is_symlink() or base.resolve().parent != BATCHES.resolve():
        raise ValueError("批次路径无效")
    info = json.loads((base / "manifest.json").read_text())
    if info["batch"] != ident or info["environment"] not in {"test", "dev"}:
        raise ValueError("未识别的环境")
    with psycopg.connect(info["dsn"]) as db:
        system, directory = db.execute(
            "select system_identifier,current_setting('data_directory') from pg_control_system()"
        ).fetchone()
        if system != info["system"] or Path(directory).resolve() != base / "pg":
            raise ValueError("数据库与批次不匹配")
        marker = db.execute(
            "select shobj_description(oid, 'pg_database') from pg_database where datname=current_database()"
        ).fetchone()[0]
        if not marker or json.loads(marker) != provenance(info):
            raise ValueError("数据库来源与清单不匹配")
    return base, info


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    create_cmd = sub.add_parser("create")
    create_cmd.add_argument("environment", choices=("test", "dev"))
    create_cmd.add_argument("source")
    for name in ("run", "preview", "clean", "start"):
        cmd = sub.add_parser(name)
        cmd.add_argument("batch")
        if name == "run":
            cmd.add_argument("command", nargs=argparse.REMAINDER)
        if name == "clean":
            cmd.add_argument("--confirm", required=True)
    args = parser.parse_args()
    if args.action == "create":
        return create(args.environment, args.source)
    if args.action == "start":
        if uuid.UUID(hex=args.batch).hex != args.batch:
            raise ValueError("无效批次")
        base = BATCHES / args.batch
        if base.is_symlink() or base.resolve().parent != BATCHES.resolve():
            raise ValueError("批次路径无效")
        marker = json.loads((base / "manifest.json").read_text())
        if marker["batch"] != args.batch or marker["environment"] not in {"dev", "test"}:
            raise ValueError("未识别的环境")
        from urllib.parse import urlsplit

        port = urlsplit(marker["dsn"]).port
        subprocess.run(
            [
                PG / "pg_ctl",
                "-D",
                base / "pg",
                "-l",
                base / "postgres.log",
                "-o",
                f"-h 127.0.0.1 -p {port} -k ''",
                "-w",
                "start",
            ],
            check=True,
        )
        load(args.batch)
        return
    base, info = load(args.batch)
    if args.action == "run":
        env = {
            **os.environ,
            "DATA_DIR": str(base / "data"),
            "DATABASE_URL": info["dsn"].replace("postgresql:", "postgresql+psycopg:"),
            "CREWAI_STORAGE_DIR": str(base / "data/crewai"),
            "REDIS_URL": "",
            "EMBEDDING_MODEL": "",
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONPATH": str(ROOT / "backend"),
            "PLATFORM_ENV": info["environment"],
            "PLATFORM_BATCH": info["batch"],
        }
        for key in ("PLATFORM_KEY", "PLATFORM_ORG", "TEST_REAL_API_KEY"):
            env.pop(key, None)
        os.execvpe(args.command[0], args.command, env)
    with psycopg.connect(info["dsn"]) as db:
        counts = {
            table: db.execute(f"select count(*) from {table}").fetchone()[0]
            for table in ("events", "records", "runs")
            if db.execute("select to_regclass(%s)", (table,)).fetchone()[0]
        }
        others = db.execute(
            "select count(*) from pg_stat_activity where datname is not null and pid<>pg_backend_pid() and backend_type='client backend'"
        ).fetchone()[0]
        kinds = (
            dict(db.execute("select kind,count(*) from records group by kind")) if "records" in counts else {}
        )
    print(
        json.dumps(
            {
                **{k: info[k] for k in ("environment", "batch", "created", "source")},
                "rows": counts,
                "records": kinds,
                "connections": others,
                "directory": str(base),
            },
            ensure_ascii=False,
        )
    )
    if args.action == "clean":
        if args.confirm != info["batch"] or others:
            raise SystemExit("确认批次不匹配或有活动连接")
        subprocess.run(
            [PG / "pg_ctl", "-D", base / "pg", "-m", "smart", "-w", "-t", "10", "stop"], check=True
        )
        target = BATCHES / (args.batch + ".tar.gz")
        with tarfile.open(target, "x:gz") as tar:
            tar.add(base, arcname=args.batch)
        shutil.rmtree(base)
        print(target)


if __name__ == "__main__":
    main()
