"""Remove only catalogued artifacts or rebuildable index stamps in a workspace."""

import os
import stat
from contextlib import ExitStack

from fastapi import HTTPException

from .db import DATA


def storage_path(org, area):
    if not org.isalnum() or area not in {"artifacts", "vectors"}:
        raise HTTPException(422, "无效的工作空间路径")
    path = DATA / area / org
    if path.resolve() != path or any(p.is_mount() for p in (path.parent, path)):
        raise HTTPException(409, "存储目录不是当前工作空间的独立目录")
    return path


def stamps(org):
    root = storage_path(org, "vectors")
    return [p.relative_to(DATA) for p in root.rglob("indexed-versions")]


def unlink_scoped(relative):
    if relative.is_absolute() or ".." in relative.parts or len(relative.parts) < 3:
        raise HTTPException(422, "无效的清理路径")
    path = DATA / relative
    try:
        if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
            raise HTTPException(409, "仅可清理此空间的普通文件")
        with ExitStack() as stack:
            if os.name == "nt":
                import win32con
                import win32file

                for directory in reversed(path.parents):
                    if directory != DATA and not directory.is_relative_to(DATA):
                        continue
                    handle = win32file.CreateFile(
                        str(directory),
                        win32con.GENERIC_READ,
                        win32con.FILE_SHARE_READ,
                        None,
                        win32con.OPEN_EXISTING,
                        win32con.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS,
                        None,
                    )
                    stack.callback(handle.Close)
                    if win32file.GetFileInformationByHandle(handle)[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        raise HTTPException(409, "无法清理重解析目录")
                path.unlink()
            else:
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                fd = os.open(DATA, flags)
                stack.callback(os.close, fd)
                device = os.fstat(fd).st_dev
                for part in relative.parts[:-1]:
                    fd = os.open(part, flags, dir_fd=fd)
                    stack.callback(os.close, fd)
                    if os.fstat(fd).st_dev != device:
                        raise HTTPException(409, "无法跨存储设备清理")
                os.unlink(relative.name, dir_fd=fd)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise HTTPException(409, "文件正在使用或无法安全清理") from exc
    return True
