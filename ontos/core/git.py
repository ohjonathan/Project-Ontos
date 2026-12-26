"""Git helpers shared by commands and MCP tools.

The helpers in this module exist to keep git-shell-out logic in one place so
that both the CLI rename command and the MCP ``rename_document`` tool share a
single source of truth about what "clean" means for workspace mutation paths.

Semantics (v4.1 Track B):

* ``is_workspace_clean`` shells out to ``git status --porcelain``. Any
  non-empty output (including untracked files) is treated as *dirty*, except
  for Ontos' own lock and recovery-journal paths. Rename recovery uses exact
  byte backups and never an unscoped git checkout.
* ``is_workspace_clean`` returns ``False`` (with a reason string) when git
  is unavailable or the repository cannot be inspected — the tool is a
  precondition for destructive multi-file edits, so we fail closed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional, Tuple


def is_workspace_clean(
    root: Path,
    *,
    timeout: float = 10.0,
) -> Tuple[bool, Optional[str]]:
    """Check whether ``root`` is a clean git working tree.

    Args:
        root: Absolute path to the workspace root (passed as ``cwd`` to git).
        timeout: Seconds to wait on the git invocation before giving up.

    Returns:
        ``(True, None)`` when the working tree has no modifications and no
        untracked files; ``(False, reason)`` otherwise, where ``reason``
        is a short human-readable explanation.
    """
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return False, "git executable not found on PATH"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Unable to check git state: {exc}"

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        return False, stderr or "git status failed"

    internal_paths = {".ontos.lock", ".ontos/transactions/"}
    dirty = []
    for line in result.stdout.splitlines():
        rendered = line[3:] if len(line) >= 4 else line
        if any(rendered == item.rstrip("/") or rendered.startswith(item) for item in internal_paths):
            continue
        dirty.append(line)
    if dirty:
        return False, "working tree has uncommitted or untracked changes"
    return True, None


def is_untracked(
    root: Path, relative: Path, *, timeout: float = 10.0
) -> Optional[bool]:
    """Whether Git lists this file as untracked, so that no commit brought it.

    ``None`` if Git gives no answer.

    ``icase`` makes Git compare the names on disk. Otherwise a tracked ``.ONTOS``
    would pass where upper and lower case are the same.
    """
    try:
        result = subprocess.run(
            ["git", "ls-files", "--others", "--", f":(icase){relative.as_posix()}"],
            cwd=str(root),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return bool(result.stdout.strip()) if result.returncode == 0 else None


def find_hooks_folder(root: Path, *, timeout: float = 5.0) -> Tuple[Path, bool]:
    """Return the folder that Git runs hooks from, and whether it is a custom one.

    ``core.hooksPath`` or a link sets a custom folder. It belongs to the user or to
    another tool, and other repositories may use it too.
    """
    default = root / ".git" / "hooks"
    # Used when Git gives no answer. A link still leads to someone else's folder.
    fallback = default, default.resolve() != default.parent.resolve() / "hooks"
    try:
        result = subprocess.run(
            [
                "git",
                "rev-parse",
                "--git-dir",
                "--git-common-dir",
                "--git-path",
                "hooks",
            ],
            cwd=str(root),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return fallback
    lines = os.fsdecode(result.stdout).splitlines()
    if result.returncode != 0 or len(lines) != 3:
        return fallback
    git_dir, common, hooks = (root / line for line in lines)
    own = root / ".git"
    if own.is_dir() and git_dir.resolve() != own.resolve():
        return fallback  # Git found another repository around this folder
    return hooks, hooks.resolve() != common.resolve() / "hooks"
