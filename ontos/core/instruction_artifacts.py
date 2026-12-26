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
from ontos.core.backup import back_up, open_private
from ontos.core.body_refs import find_code_blocks
from ontos.core.instruction_protocol import BLOCK_END, INSTRUCTION_BLOCK
from ontos.core.paths import is_inside

_BLOCK_START_RE = re.compile(r"(?m)^<!-- ontos:start\b[^\r\n]*-->(?=[ \t]*\r?$)")
_BLOCK_END_RE = re.compile(rf"(?m)^{re.escape(BLOCK_END)}(?=[ \t]*\r?$)")
# Ontos writes this inside its start marker. It tells the block apart from a
# pair of markers that the user wrote as an example.
_BLOCK_NOTICE = "Ontos rewrites this block"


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
    try:
        original: Optional[bytes] = target.read_bytes()
    except FileNotFoundError:
        original = None
    try:
        return _update(path, target, original, title=title, connect=connect)
    except UnicodeDecodeError:
        return 2, f"{path} is not valid UTF-8. Nothing was changed."
    except _ChangedMeanwhile:
        return 2, f"{path} changed during the update, so it was left alone. Try again."


class _ChangedMeanwhile(Exception):
    """Someone saved the file after Ontos read it."""


def _update(
    path: Path, target: Path, original: Optional[bytes], *, title: str, connect: bool
) -> Tuple[int, str]:
    if original is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        _replace_file(target, f"{title}\n\n{INSTRUCTION_BLOCK}\n".encode("utf-8"), None)
        return 0, f"Created {path}"

    text = original.decode("utf-8")

    state = _classify(text)
    if state is InstructionFileState.CURRENT:
        return 0, f"Unchanged {path}"
    if state is InstructionFileState.UNCONNECTED and not connect:
        return 0, f"Left {path} unchanged: it has no Ontos block"
    open_code = find_code_blocks(text)[1]
    if open_code is not None and state in (
        InstructionFileState.UNCONNECTED, InstructionFileState.DAMAGED
    ):
        line = text.count("\n", 0, open_code) + 1
        return 2, (
            f"{path}: the code block that starts on line {line} is never closed. "
            "Close it, then run the command again. Nothing was changed."
        )
    if state is InstructionFileState.DAMAGED:
        return 2, (
            f"{path}: the Ontos block markers are incomplete or repeated. Repair "
            "them, or delete the whole Ontos block, then run the command again. "
            "Nothing was changed."
        )
    if not os.access(target, os.W_OK):
        return 5, f"{path} is read-only. Nothing was changed."

    newline = "\r\n" if "\r\n" in text else "\n"
    block = INSTRUCTION_BLOCK.replace("\n", newline)

    if state is InstructionFileState.OUTDATED:
        start, end = _find_blocks(text)[0][0]
        _replace_file(target, (text[:start] + block + text[end:]).encode("utf-8"), original)
        return 0, f"Updated the Ontos block in {path}"

    if state is InstructionFileState.UNCONNECTED:
        message = f"Added the Ontos block to {path}; your text is unchanged"
        if re.search(r"(?m)^#{2,3} Ontos Activation", text):
            message += (
                ". It still has instructions from an older Ontos version above "
                "the block, which you can delete"
            )
        if not text.strip():
            text, gap = title, newline * 2
        elif text.endswith(newline * 2):
            gap = ""
        elif text.endswith("\n"):
            gap = newline
        else:
            gap = newline * 2
        _replace_file(target, (text + gap + block + newline).encode("utf-8"), original)
        return 0, message

    backup = back_up(target)
    parts = [title, INSTRUCTION_BLOCK]
    user_text = old_instruction_files.user_text(text)
    if user_text:
        parts.append(user_text)
    converted = "\n\n".join(parts) + "\n"
    _replace_file(target, converted.replace("\n", newline).encode("utf-8"), original)
    return 0, (
        f"Converted {path}: Ontos now only manages its own block. "
        f"The previous file is saved as {backup.name}; compare the two if you "
        "had added your own text"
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
    # Outside a project, the user may name any file.
    in_project = (repo_root / ".git").exists() or (repo_root / ".ontos.toml").exists()
    return _update_all(
        [(output_path or repo_root / "CLAUDE.md", "# CLAUDE.md")],
        repo_root=repo_root if in_project or output_path is None else None,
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
            if not is_inside(path, repo_root):
                return 2, (
                    f"Error: {path} must be within repository root ({repo_root}) "
                    "and outside .git"
                )
        try:
            code, message = update_instruction_file(path, title=title, connect=connect)
        except OSError as exc:
            code, message = 5, f"Error writing {path}: {exc}"
        worst = max(worst, code)
        messages.append(message)
    return worst, "\n".join(messages)


def _classify(text: str) -> InstructionFileState:
    blocks, has_loose_marker = _find_blocks(text)
    if has_loose_marker or len(blocks) > 1:
        return InstructionFileState.DAMAGED
    if blocks:
        start, end = blocks[0]
        if text[start:end].replace("\r\n", "\n") == INSTRUCTION_BLOCK:
            return InstructionFileState.CURRENT
        open_code = find_code_blocks(text)[1]
        if open_code is not None and open_code < start:
            return InstructionFileState.DAMAGED  # it may be an example
        return InstructionFileState.OUTDATED
    if old_instruction_files.is_generated_file(text):
        return InstructionFileState.GENERATED
    return InstructionFileState.UNCONNECTED


def _find_blocks(text: str) -> Tuple[List[Tuple[int, int]], bool]:
    """Locate the Ontos blocks, and say whether a marker is out of place."""
    # Markers in a code block are an example.
    code_blocks, _ = find_code_blocks(text)

    def find(pattern: re.Pattern) -> List[re.Match]:
        return [
            match
            for match in pattern.finditer(text)
            if not any(start < match.start() < end for start, end in code_blocks)
        ]

    starts = find(_BLOCK_START_RE)
    markers = sorted([*starts, *find(_BLOCK_END_RE)], key=lambda m: m.start())
    blocks = []
    opened = None
    has_loose_marker = False
    for marker in markers:
        if marker in starts:
            has_loose_marker |= opened is not None
            opened = marker
        elif opened is None:
            has_loose_marker = True
        else:
            if _BLOCK_NOTICE in opened.group():
                blocks.append((opened.start(), marker.end()))
            opened = None
    return blocks, has_loose_marker or opened is not None


def _replace_file(path: Path, content: bytes, original: Optional[bytes]) -> None:
    """Replace a file in one step, or create it if ``original`` is None.

    Text that someone saved in the meantime is never overwritten.
    """
    if original is None:
        try:
            handle = open(path, "xb")
        except FileExistsError:
            raise _ChangedMeanwhile() from None
        try:
            with handle:
                handle.write(content)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with open_private(temp) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        shutil.copymode(path, temp)
        if path.read_bytes() != original:
            raise _ChangedMeanwhile()
        os.replace(temp, path)
    except FileNotFoundError:
        temp.unlink(missing_ok=True)
        raise _ChangedMeanwhile() from None
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
