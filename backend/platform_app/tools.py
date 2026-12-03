import asyncio
import shutil
import subprocess
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from . import storage
from .access import allowed_artifact, get
from .network import PinnedTransport, network_slot
from .project_api import store_artifact


class ToolAdapter(Protocol):
    def __call__(self, db, run, args) -> str: ...


TOOL_LABELS = {
    "file.read": "读取已授权文本附件",
    "file.write": "写入项目成果文件",
    "terminal.stats": "终端文字统计",
    "http.get": "读取已登记的 HTTPS 资源",
}
APPROVAL = {"terminal.stats", "http.get", "file.write"}


def check_url(url):
    target = urlsplit(url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username
        or target.password
        or target.port not in {None, 443}
    ):
        raise HTTPException(422, "网络工具仅接受标准 HTTPS 地址")
    return target


@network_slot()
def fetch(url):
    check_url(url)
    try:
        return asyncio.run(read_resource(url))
    except (TimeoutError, OSError, httpx.HTTPError):
        raise HTTPException(502, "无法连接到已登记的资源或读取超时") from None


async def read_resource(url):
    async with (
        asyncio.timeout(8),
        httpx.AsyncClient(
            transport=PinnedTransport(url), timeout=8, trust_env=False, follow_redirects=False
        ) as client,
    ):
        async with client.stream("GET", url, headers={"Accept": "text/*, application/json"}) as response:
            mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if response.status_code != 200 or not (mime.startswith("text/") or mime == "application/json"):
                raise HTTPException(422, f"远端返回无法读取的响应（HTTP {response.status_code}）")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk[: 16000 - len(body)])
                if len(body) == 16000:
                    break
            return body.decode("utf-8", errors="replace")


def read_file(db, run, args):
    row = allowed_artifact(db, run, str(args.get("id", "")))
    try:
        return storage.store.read(run.org, row.id, 16000).decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "文件工具当前支持 UTF-8 文本") from None


def write_file(db, run, args):
    text = args.get("text")
    if not isinstance(text, str) or len(text) > 32000:
        raise HTTPException(422, "成果须为最多 32000 字符的文本")
    row = store_artifact(
        db, run.org, run.project, run.agent, str(args.get("name") or "成果.md"), text.encode(), run.id
    )
    return f"成果文件已保存，ID {row.id}，名称 {row.data['name']}"


def terminal_stats(db, run, args):
    wc = shutil.which("wc")
    if not wc:
        raise HTTPException(503, "执行环境缺少 wc")
    data = str(args.get("text", ""))[:32000].encode()
    result = subprocess.run([wc, "-lwc"], input=data, capture_output=True, check=True, timeout=5, env={})
    lines, words, bytes_ = result.stdout.decode().split()
    return f"行数 {lines}，单词数 {words}，字节数 {bytes_}"


def http_get(db, run, args):
    endpoint = get(db, run.org, "endpoint", str(args.get("endpoint", "")))
    return fetch(endpoint.data["url"])


REGISTRY: dict[str, ToolAdapter] = {
    "file.read": read_file,
    "file.write": write_file,
    "terminal.stats": terminal_stats,
    "http.get": http_get,
}
