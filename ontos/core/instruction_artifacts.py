"""Connect AGENTS.md, CLAUDE.md and .cursorrules to Ontos.

Ontos owns one marked block in each file and never changes anything outside
it. The only exception is a file that Ontos v5.0.2 or older generated as a
whole: it is converted once, and the previous file is kept as a backup.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from uuid import uuid4

from ontos.core import old_instruction_files
from ontos.core.instruction_protocol import BLOCK_END, INSTRUCTION_BLOCK

_BLOCK_START_RE = re.compile(r"(?m)^<!-- ontos:start\b[^\r\n]*-->(?=[ \t]*\r?$)")
_BLOCK_END_RE = re.compile(rf"(?m)^{re.escape(BLOCK_END)}(?=[ \t]*\r?$)")


class InstructionFileState(Enum):
    """How an instruction file relates to Ontos."""

    MISSING = "missing"
    CURRENT = "current"
    OUTDATED = "outdated"
    GENERATED = "generated"  # written as a whole by Ontos v5.0.2 or older
    UNCONNECTED = "unconnected"
    DAMAGED = "damaged"


@dataclass(frozen=True)
class InstructionArtifactResult:
    """Result payload for one generated artifact."""

    path: str
    created: bool
    message: str


def find_repo_root() -> Optional[Path]:
    """Find the repository root using Ontos and git markers."""
    current = Path.cwd()

    for parent in [current] + list(current.parents):
        if (parent / ".ontos.toml").exists():
            return parent

    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip())
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass

    for parent in [current] + list(current.parents):
        if (parent / ".git").exists():
            return parent

    return None


def inspect_instruction_file(path: Path) -> InstructionFileState:
    """Report how an instruction file relates to Ontos without changing it."""
    if not path.exists():
        return InstructionFileState.MISSING
    try:
        return _classify(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        return InstructionFileState.DAMAGED


def update_instruction_file(
    path: Path,
    *,
    title: str,
    connect: bool,
) -> Tuple[int, str]:
    """Create a file or bring its Ontos block up to date.

    ``connect`` allows adding the block to a file that has none. Commands the
    user ran for that purpose pass True; background syncs pass False.
    """
    # Write through a symlink instead of replacing it with a regular file.
    target = path.resolve()
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        _replace_file(target, f"{title}\n\n{INSTRUCTION_BLOCK}\n".encode("utf-8"))
        return 0, f"Created {path}"

    original = target.read_bytes()
    try:
        text = original.decode("utf-8")
    except UnicodeDecodeError:
        return 2, f"{path} is not valid UTF-8. Nothing was changed."

    state = _classify(text)
    if state is InstructionFileState.CURRENT:
        return 0, f"Unchanged {path}"
    if state is InstructionFileState.DAMAGED:
        return 2, (
            f"{path}: the Ontos block markers are incomplete or repeated. "
            "Repair or delete them, then run the command again. Nothing was changed."
        )

    newline = "\r\n" if "\r\n" in text else "\n"
    block = INSTRUCTION_BLOCK.replace("\n", newline)

    if state is InstructionFileState.OUTDATED:
        start, end = _block_span(text)
        _replace_file(target, (text[:start] + block + text[end:]).encode("utf-8"))
        return 0, f"Updated the Ontos block in {path}"

    if state is InstructionFileState.UNCONNECTED:
        if not connect:
            return 0, f"Left {path} unchanged: it has no Ontos block"
        if not text.strip():
            text, gap = title, newline * 2
        elif text.endswith(newline * 2):
            gap = ""
        elif text.endswith("\n"):
            gap = newline
        else:
            gap = newline * 2
        _replace_file(target, (text + gap + block + newline).encode("utf-8"))
        return 0, f"Added the Ontos block to {path}; your text is unchanged"

    backup = _back_up(target, original)
    parts = [title, INSTRUCTION_BLOCK]
    user_text = old_instruction_files.user_text(text)
    if user_text:
        parts.append(user_text)
    converted = "\n\n".join(parts) + "\n"
    _replace_file(target, converted.replace("\n", newline).encode("utf-8"))
    return 0, (
        f"Converted {path}: Ontos now only manages its own block. "
        f"The previous file is saved as {backup.name}"
    )


def generate_agents_files(
    *,
    repo_root: Path,
    output_path: Optional[Path] = None,
    format: str = "agents",
    all_formats: bool = False,
    connect: bool = True,
) -> Tuple[int, str]:
    """Create or update AGENTS.md and/or .cursorrules."""
    targets: List[Tuple[Path, str]] = []
    if format == "agents" or all_formats:
        targets.append((output_path or repo_root / "AGENTS.md", "# AGENTS.md"))
    if format == "cursor" or all_formats:
        targets.append((repo_root / ".cursorrules", "# Ontos Protocol for Cursor"))
    return _update_all(targets, repo_root=repo_root, connect=connect)


def generate_claude_file(
    *,
    repo_root: Path,
    output_path: Optional[Path] = None,
) -> Tuple[int, str]:
    """Create or update CLAUDE.md."""
    in_project = (repo_root / ".git").exists() or (repo_root / ".ontos.toml").exists()
    return _update_all(
        [(output_path or repo_root / "CLAUDE.md", "# CLAUDE.md")],
        repo_root=repo_root if in_project else None,
        connect=True,
    )


def generate_all_instruction_exports(
    *,
    repo_root: Path,
) -> Tuple[int, Dict[str, InstructionArtifactResult]]:
    """Create or update AGENTS.md, .cursorrules, and CLAUDE.md in one operation."""
    agents_missing = any(
        not (repo_root / name).exists() for name in ("AGENTS.md", ".cursorrules")
    )
    claude_missing = not (repo_root / "CLAUDE.md").exists()

    agents_code, agents_message = generate_agents_files(
        repo_root=repo_root, all_formats=True
    )
    claude_code, claude_message = generate_claude_file(repo_root=repo_root)
    results = {
        "agents_bundle": InstructionArtifactResult(
            path=str(repo_root),
            created=agents_code == 0 and agents_missing,
            message=agents_message,
        ),
        "claude": InstructionArtifactResult(
            path=str(repo_root / "CLAUDE.md"),
            created=claude_code == 0 and claude_missing,
            message=claude_message,
        ),
    }
    return max(agents_code, claude_code), results


def _update_all(
    targets: List[Tuple[Path, str]],
    *,
    repo_root: Optional[Path],
    connect: bool,
) -> Tuple[int, str]:
    messages = []
    worst = 0
    for path, title in targets:
        if repo_root is not None:
            if not path.resolve().is_relative_to(repo_root.resolve()):
                return 2, f"Error: Output path must be within repository root ({repo_root})"
        try:
            code, message = update_instruction_file(path, title=title, connect=connect)
        except OSError as exc:
            code, message = 5, f"Error writing {path}: {exc}"
        worst = max(worst, code)
        messages.append(message)
    return worst, "\n".join(messages)


def _classify(text: str) -> InstructionFileState:
    if _BLOCK_START_RE.search(text) or _BLOCK_END_RE.search(text):
        span = _block_span(text)
        if span is None:
            return InstructionFileState.DAMAGED
        block = text[span[0]:span[1]].replace("\r\n", "\n")
        if block == INSTRUCTION_BLOCK:
            return InstructionFileState.CURRENT
        return InstructionFileState.OUTDATED
    if old_instruction_files.is_generated_file(text):
        return InstructionFileState.GENERATED
    return InstructionFileState.UNCONNECTED


def _block_span(text: str) -> Optional[Tuple[int, int]]:
    """Locate the block, or return None unless there is exactly one."""
    starts = list(_BLOCK_START_RE.finditer(text))
    ends = list(_BLOCK_END_RE.finditer(text))
    if len(starts) != 1 or len(ends) != 1 or ends[0].start() < starts[0].end():
        return None
    return starts[0].start(), ends[0].end()


def _back_up(path: Path, content: bytes) -> Path:
    """Save content next to path without replacing an earlier backup."""
    number = 0
    while True:
        suffix = ".bak" if number == 0 else f".bak.{number}"
        backup = path.with_name(path.name + suffix)
        try:
            with open(backup, "xb") as handle:
                handle.write(content)
            return backup
        except FileExistsError:
            if backup.is_file() and backup.read_bytes() == content:
                return backup
            number += 1


def _replace_file(path: Path, content: bytes) -> None:
    """Replace a file in one step, so a crash cannot leave half of it."""
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with open(temp, "xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            shutil.copymode(path, temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
