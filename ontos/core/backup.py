"""Backups of files that Ontos is about to replace."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def back_up(path: Path) -> Path:
    """Copy path to a .bak file next to it, never replacing an earlier backup."""
    content = path.read_bytes()
    number = 0
    while True:
        suffix = ".bak" if number == 0 else f".bak.{number}"
        backup = path.with_name(path.name + suffix)
        try:
            # Private until it has the permissions of the original.
            handle = open(backup, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))
        except FileExistsError:
            if backup.is_file() and backup.read_bytes() == content:
                return backup
            number += 1
            continue
        with handle:
            handle.write(content)
        shutil.copymode(path, backup)
        return backup
