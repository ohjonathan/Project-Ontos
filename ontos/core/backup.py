"""Backups of files that Ontos is about to replace."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import BinaryIO


def open_private(path: Path) -> BinaryIO:
    """Create a file that only the user can read until its permissions are set."""
    return open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))


def back_up(path: Path) -> Path:
    """Copy path to a .bak file next to it, never replacing an earlier backup."""
    content = path.read_bytes()
    number = 0
    while True:
        suffix = ".bak" if number == 0 else f".bak.{number}"
        backup = path.with_name(path.name + suffix)
        try:
            handle = open_private(backup)
        except FileExistsError:
            if _is_copy(backup, content):
                return backup
            number += 1
            continue
        try:
            with handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            shutil.copymode(path, backup)
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        return backup


def _is_copy(backup: Path, content: bytes) -> bool:
    """Whether an existing backup holds this content in a file of its own."""
    try:
        info = backup.lstat()
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and backup.read_bytes() == content
        )
    except OSError:
        return False
