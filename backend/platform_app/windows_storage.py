"""Pin Windows directory and file handles while reading or creating an artifact."""

import msvcrt
import os
import stat
from ctypes import WinError
from pathlib import PureWindowsPath

import pywintypes
import win32con
import win32file


def open_file(stack, data, org, key, create):
    if any(PureWindowsPath(part).is_reserved() for part in (org, key)):
        raise PermissionError("Reserved Windows filename")
    flags = win32con.FILE_FLAG_OPEN_REPARSE_POINT
    try:
        folders = (data, data / "artifacts", data / "artifacts" / org)
        for directory in folders:
            if create and directory != data:
                directory.mkdir(exist_ok=True)
            handle = win32file.CreateFile(
                str(directory), win32con.GENERIC_READ, win32con.FILE_SHARE_READ,
                None, win32con.OPEN_EXISTING, flags | win32con.FILE_FLAG_BACKUP_SEMANTICS, None,
            )
            stack.callback(handle.Close)
            attributes = win32file.GetFileInformationByHandle(handle)[0]
            if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or not attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                raise PermissionError("Invalid artifact directory")
        handle = win32file.CreateFile(
            str(folders[-1] / key), win32con.GENERIC_WRITE if create else win32con.GENERIC_READ,
            win32con.FILE_SHARE_READ, None, win32con.CREATE_NEW if create else win32con.OPEN_EXISTING,
            flags, None,
        )
        try:
            attributes = win32file.GetFileInformationByHandle(handle)[0]
            if attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY):
                raise PermissionError("Invalid artifact file")
            fd = msvcrt.open_osfhandle(int(handle), os.O_BINARY | (os.O_WRONLY if create else os.O_RDONLY))
        except BaseException:
            handle.Close()
            raise
        handle.Detach()  # The CRT now owns this handle.
        return fd
    except pywintypes.error as exc:
        raise WinError(exc.winerror) from None
