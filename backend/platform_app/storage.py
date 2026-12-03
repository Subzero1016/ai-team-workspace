"""Open scoped blobs relative to pinned directory descriptors on the local workspace."""

import os
import re
import stat
from contextlib import ExitStack, contextmanager
from typing import Protocol

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from .db import DATA


class ArtifactStore(Protocol):
    def write(self, org: str, key: str, content: bytes) -> None: ...
    def read(self, org: str, key: str, limit: int) -> bytes: ...
    def download(self, org: str, key: str, name: str) -> Response: ...


class LocalArtifactStore:
    @contextmanager
    def open(self, org, key, *, create=False):
        if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", part) for part in (org, key)):
            raise HTTPException(403, "无效的文件范围")
        with ExitStack() as stack:
            try:
                if os.name == "nt":
                    from .windows_storage import open_file

                    fd = open_file(stack, DATA, org, key, create)
                else:
                    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                    directory = os.open(DATA, flags)
                    stack.callback(os.close, directory)
                    for part in ("artifacts", org):
                        if create:
                            try:
                                os.mkdir(part, 0o700, dir_fd=directory)
                            except FileExistsError:
                                pass
                        directory = os.open(part, flags, dir_fd=directory)
                        stack.callback(os.close, directory)
                    mode = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY | os.O_NONBLOCK
                    fd = os.open(key, mode | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                stack.callback(os.close, fd)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise HTTPException(403, "非法文件类型")
            except FileNotFoundError:
                raise HTTPException(404, "文件不存在") from None
            except OSError:
                raise HTTPException(403, "无法安全打开成果文件") from None
            yield fd

    def write(self, org, key, content):
        with self.open(org, key, create=True) as fd, os.fdopen(fd, "wb", closefd=False) as item:
            item.write(content)

    def read(self, org, key, limit):
        with self.open(org, key) as fd, os.fdopen(fd, "rb", closefd=False) as item:
            return item.read(limit)

    def download(self, org, key, name):
        store = self

        class ScopedFile(FileResponse):
            async def __call__(self, scope, receive, send):
                with store.open(org, key) as fd:
                    self.path = str(DATA / "artifacts" / org / key) if os.name == "nt" else f"/dev/fd/{fd}"
                    self.stat_result = os.fstat(fd)
                    self.set_stat_headers(self.stat_result)
                    # A deferred pathsend would outlive the pinned file descriptor.
                    scope = {
                        **scope,
                        "extensions": {
                            k: v
                            for k, v in scope.get("extensions", {}).items()
                            if k != "http.response.pathsend"
                        },
                    }
                    await super().__call__(scope, receive, send)

        return ScopedFile(key, filename=name, media_type="application/octet-stream")


store: ArtifactStore = LocalArtifactStore()
