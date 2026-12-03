"""Control workspace-owned processes without storing logins in command lines."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".runtime"


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def owned(pid, command, service):
    current = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
    title = current.stdout.strip()
    if service == "web" and title.startswith("next-server"):
        return True
    if service == "redis" and title.startswith("valkey-server"):
        return True
    return bool(title and all(part in title for part in command[1:3]))


def health(url):
    for _ in range(45):
        try:
            with urlopen(url, timeout=4) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError):
            time.sleep(0.5)
    raise SystemExit(f"服务未响应：{url}。查看 .runtime 目录中的日志。")


def main():
    action, service, *args = sys.argv[1:]
    if action == "health":
        for url in (service, *args):
            health(url)
        return
    if service not in {"api", "worker", "web", "model", "redis"}:
        raise SystemExit("未知服务")
    path = STATE / f"{service}.pid"
    entry = path.read_text().splitlines() if path.is_file() else []
    pid = int(entry[0]) if entry else None
    running = bool(pid and process_alive(pid) and owned(pid, entry[1:], service))
    if action == "stop":
        if running:
            os.killpg(pid, signal.SIGTERM)
        path.unlink(missing_ok=True)
    elif action == "start" and not running:
        cwd, *command = args
        with (STATE / f"{service}.log").open("ab") as log:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        path.write_text("\n".join((str(process.pid), *command)))


if __name__ == "__main__":
    main()
