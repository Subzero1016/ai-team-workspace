"""Run the Windows desktop workspace inside the launcher's private Python environment."""

import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".runtime/windows"
WEB = ROOT / "web"
URL = "http://127.0.0.1:3000"


def require_free_port(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise RuntimeError(f"本机端口 {port} 已被占用，请关闭占用端口的服务后重试。") from exc


@contextmanager
def initdb_share_path(install):
    share = install / "share"
    if not (share / "postgres.bki").is_file():
        share = share / "postgresql"
    if not (share / "postgres.bki").is_file():
        raise RuntimeError(f"找不到 PostgreSQL 初始化文件 postgres.bki，请检查 {install / 'share'}。")
    if str(share).isascii():
        yield share
        return

    # initdb embeds an absolute share filename in a UTF-8 SQL COPY statement.
    # A temporary drive alias keeps those bytes ASCII on legacy Windows code pages.
    subst = Path(os.environ["SystemRoot"]) / "System32" / "subst.exe"
    occupied = {drive[:2].upper() for drive in os.listdrives()}
    for letter in "ZYXWVUTSRQPONMLKJIHGFED":
        drive = letter + ":"
        if drive in occupied:
            continue
        mapped = subprocess.run([subst, drive, install], capture_output=True)
        if mapped.returncode == 0:
            try:
                yield Path(drive + "/") / share.relative_to(install)
            finally:
                subprocess.run([subst, drive, "/D"], check=True)
            return
    raise RuntimeError("无法为 PostgreSQL 初始化建立临时盘符，请检查是否有可用盘符，或使用纯英文项目路径。")


@contextmanager
def database(data):
    if os.environ.get("DATABASE_URL"):
        yield
        return

    bin_dir = Path(os.environ["WORKSPACE_PG_BIN"])
    ctl = bin_dir / "pg_ctl.exe"
    cluster = data / "windows-postgres"
    password_file = data / "windows-postgres.password"
    if not (cluster / "PG_VERSION").exists():
        if cluster.exists() and any(cluster.iterdir()):
            raise RuntimeError(f"发现未完成的数据库初始化，请检查 {cluster}。")
        if not password_file.exists():
            with password_file.open("x", encoding="ascii") as stream:
                stream.write(secrets.token_hex(32))
        with initdb_share_path(bin_dir.parent) as share:
            subprocess.run(
                [bin_dir / "initdb.exe", "-L", share, "-D", cluster, "-U", "workspace", "-A", "scram-sha-256",
                 "--pwfile", password_file, "--encoding=UTF8", "--no-locale"], check=True
            )
    password = password_file.read_text(encoding="ascii").strip()
    active = subprocess.run([ctl, "status", "-D", cluster], stdout=subprocess.DEVNULL).returncode == 0
    if not active:
        require_free_port(55432)
        subprocess.run([ctl, "start", "-w", "-D", cluster, "-l", STATE / "postgres.log",
                        "-o", "-h 127.0.0.1 -p 55432"], check=True)
    os.environ["DATABASE_URL"] = f"postgresql+psycopg://workspace:{password}@127.0.0.1:55432/postgres"
    try:
        yield
    finally:
        if not active:
            subprocess.run([ctl, "stop", "-w", "-m", "fast", "-D", cluster], check=True)


def install_web(node):
    npm = node.parent / "node_modules/npm/bin/npm-cli.js"
    signature = hashlib.sha256((WEB / "package-lock.json").read_bytes() + node.parent.name.encode()).hexdigest()
    stamp = STATE / "npm-install"
    if (WEB / "node_modules/next/dist/bin/next").is_file() and stamp.exists() and stamp.read_text() == signature:
        return
    subprocess.run([node, npm, "ci", "--include=dev", "--registry=https://registry.npmjs.org",
                    "--replace-registry-host=always", "--no-audit", "--no-fund"], cwd=WEB, check=True)
    stamp.write_text(signature)


def own_child_processes():
    import win32api
    import win32job

    job = win32job.CreateJobObject(None, f"AI-Team-Workspace-{secrets.token_hex(16)}")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, kind, limits)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    # Keep the non-inheritable handle until process exit, including a console-window close.
    job.Detach()


def check_processes(processes):
    for name, proc in processes.items():
        if proc.poll() is not None:
            raise RuntimeError(f"{name} 已退出（{proc.returncode}），请查看此窗口的输出。")


def wait_for_workspace(processes, build):
    client = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        check_processes(processes)
        try:
            with client.open(URL + "/api/health", timeout=3) as response:
                health = json.load(response)
            if health.get("api_build") == health.get("worker_build") == build and health["queue"]["available"]:
                with client.open(URL, timeout=10) as response:
                    if response.status == 200:
                        return
        except (URLError, TimeoutError, ValueError, ConnectionError):
            pass
        time.sleep(1)
    raise RuntimeError("服务在三分钟内未就绪，请检查上方的数据库、API、Worker 和网页输出。")


def main():
    os.chdir(ROOT)
    load_dotenv(ROOT / ".env")
    os.environ["REDIS_URL"] = ""
    os.environ["API_ORIGIN"] = "http://127.0.0.1:8000"
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]
    data = Path(os.environ.get("DATA_DIR") or ROOT / ".data").resolve()
    data.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("CREWAI_STORAGE_DIR", str(data / "crewai"))
    require_free_port(3000)
    require_free_port(8000)
    node_path = shutil.which("node.exe")
    if not node_path:
        raise RuntimeError("未找到启动器下载的 Node.js。")
    node = Path(node_path)
    install_web(node)
    with database(data), ExitStack() as services:
        from platform_app.release import BUILD_ID

        subprocess.run([sys.executable, "-m", "alembic", "-c", "backend/alembic.ini", "upgrade", "head"], check=True)
        own_child_processes()
        commands = {
            "API": [sys.executable, "-m", "uvicorn", "platform_app.api:app", "--host", "127.0.0.1", "--port", "8000"],
            "Worker": [sys.executable, "-m", "platform_app.worker"],
            "Web": [node, WEB / "node_modules/next/dist/bin/next", "dev", "--webpack", "--hostname", "127.0.0.1", "--port", "3000"],
        }
        processes = {}
        for name, command in commands.items():
            proc = subprocess.Popen(command, cwd=WEB if name == "Web" else ROOT)
            services.callback(proc.terminate)
            processes[name] = proc
        wait_for_workspace(processes, BUILD_ID)
        ready = STATE / "ready"
        ready.touch()
        services.callback(ready.unlink, missing_ok=True)
        print(f"协作台已就绪：{URL}。保持此窗口打开，按 Ctrl+C 停止。", flush=True)
        webbrowser.open(URL)
        while True:
            check_processes(processes)
            time.sleep(1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("正在退出协作台。")
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"启动失败：{exc}")
