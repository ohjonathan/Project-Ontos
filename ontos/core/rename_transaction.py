"""Durable recovery journal for multi-file document ID renames.

The journal is intentionally independent of git.  A rename records the exact
pre-write bytes for every destination before :class:`SessionContext` starts
replacing files.  If the process exits mid-commit, the next CLI or MCP rename
restores those bytes while holding the workspace lock.

The journal lies in the working tree, so it can also come from someone else's
repository. Recovery therefore needs Git to call it untracked, and only touches
Markdown files outside ``.git``.
It changes a file only while that file holds exactly the renamed text, so work
done after the interruption is never overwritten.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from uuid import uuid4

from ontos.core.context import FileChangedError, SessionContext, _DirectoryAnchor
from ontos.core.errors import OntosUserError
from ontos.core.git import is_untracked
from ontos.core.paths import is_git_internal, is_inside


JOURNAL_RELATIVE_PATH = Path(".ontos") / "transactions" / "rename.json"
_STAGING_NONCE_LENGTH = 24
logger = logging.getLogger(__name__)


def _journal_path(root: Path) -> Path:
    root = root.resolve()
    path = root / JOURNAL_RELATIVE_PATH
    if path.parent.is_symlink() or not is_inside(path.parent, root):
        raise RuntimeError("Rename transaction directory escapes the workspace")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _fsync_directory(path: Path) -> None:
    """Best effort: Windows cannot open a folder."""
    SessionContext._fsync_anchor(_DirectoryAnchor(path))


def _write_temp(path: Path, content: bytes, mode: int, token: str = "") -> Path:
    """Write a hidden file next to ``path``, ready to replace it."""
    label = f"{token}." if token else ""
    nonce = uuid4().hex[:_STAGING_NONCE_LENGTH]
    temp = path.with_name(f".{path.name}.{label}{nonce}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(temp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=True) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, mode)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


@dataclass
class RenameTransaction:
    root: Path
    journal: Path
    staging_token: str
    entries: Tuple[_JournalEntry, ...]

    @classmethod
    def prepare(
        cls, root: Path, changes: Iterable[Tuple[Path, str, str]]
    ) -> "RenameTransaction":
        """Record a rename that is about to be written.

        ``changes`` holds (path, current text, new text) for every file.
        """
        root = root.resolve()
        journal = _journal_path(root)
        if journal.exists():
            raise RuntimeError(
                "An incomplete rename transaction already exists; recover it first"
            )

        entries = []
        seen = set()
        resolved = [(Path(path).resolve(), old, new) for path, old, new in changes]
        for candidate, old_text, new_text in sorted(resolved, key=lambda item: str(item[0])):
            if candidate in seen:
                raise ValueError(f"Duplicate rename destination: {candidate}")
            seen.add(candidate)
            if not candidate.is_relative_to(root):
                raise ValueError(f"Rename destination escapes workspace: {candidate}")
            if candidate.is_symlink() or not candidate.is_file():
                raise ValueError(f"Rename destination is not a regular file: {candidate}")
            content = candidate.read_bytes()
            if content != old_text.encode("utf-8"):
                raise FileChangedError(
                    candidate, "Nothing was changed; run the rename again."
                )
            new_sha256 = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
            entries.append(_JournalEntry(candidate, content, new_sha256))

        staging_token = uuid4().hex
        payload = {
            "schema_version": 3,
            "operation": "rename",
            "state": "prepared",
            "staging_token": staging_token,
            "entries": [
                {
                    "path": entry.path.relative_to(root).as_posix(),
                    "content_b64": base64.b64encode(entry.content).decode("ascii"),
                    "new_sha256": entry.new_sha256,
                }
                for entry in entries
            ],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"
        temp = _write_temp(journal, encoded.encode("utf-8"), 0o600)
        try:
            os.replace(temp, journal)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        _fsync_directory(journal.parent)
        return cls(
            root=root,
            journal=journal,
            staging_token=staging_token,
            entries=tuple(entries),
        )

    def complete(self) -> None:
        _cleanup_staging_artifacts(self.entries, self.staging_token)
        self.journal.unlink(missing_ok=True)
        _fsync_directory(self.journal.parent)

    def rollback(self, unwritten: Optional[Path] = None) -> str:
        """Undo this rename and say in a sentence what the result is.

        ``unwritten`` is a file that stopped the rename before it was replaced.
        """
        _, changed, kept = _restore(self.root, self.journal, always_undo=True)
        changed = [path for path in changed if path != unwritten]
        where = _where_text_is_kept(kept, self.root)
        if not changed:
            return f"Nothing was changed; run the rename again.{where}"
        return (
            "The rename was undone, except in files that changed while it ran: "
            f"{_name_some(changed, self.root)}. Check which ID they use, then "
            f"run the rename again.{where}"
        )


def recover_rename_transaction(root: Path) -> List[Path]:
    """Undo an interrupted rename, if there is one, and return those files.

    A rename that had already changed every file only needs its leftovers
    removed. Raises if a file changed after the interruption: that file is left
    alone, and the user has to look at it.
    """
    root = root.resolve()
    journal = _journal_path(root)
    for leftover in journal.parent.glob(f".{journal.name}.*.tmp"):
        if re.fullmatch(r"[0-9a-f]{24,32}", leftover.name.split(".")[-2]):
            leftover.unlink(missing_ok=True)
    if not journal.exists():
        return []

    untracked = is_untracked(root, JOURNAL_RELATIVE_PATH)
    if untracked is None:
        raise _journal_error(
            "cannot be checked, because Git gave no answer. If it is yours, make "
            "sure that git status works here and try again"
        )
    if not untracked:
        raise _journal_error(
            "may come from someone else, because Git does not list it as untracked. "
            f"If it is yours, run git rm --cached {JOURNAL_RELATIVE_PATH.as_posix()} "
            "and try again"
        )

    restored, changed, kept = _restore(root, journal, always_undo=False)
    if changed:
        what = (
            "and is now undone, except in files that changed since"
            if restored
            else "and these files changed since"
        )
        raise OntosUserError(
            f"An earlier rename was interrupted, {what}: "
            f"{_name_some(changed, root)}. Check which ID they use, then run the "
            f"rename again.{_where_text_is_kept(kept, root)}",
            code="E_RENAME_INTERRUPTED",
        )
    return restored


def _kept_copies(entries: Sequence[_JournalEntry], token: str) -> Dict[Path, Path]:
    """The hidden backups whose text is nowhere else, and the files they are of."""
    originals = {entry.path: entry.content for entry in entries}
    kept = {}
    for path, backup in _staging_artifacts(originals, token):
        if backup.suffix == ".bak":
            text = backup.read_bytes()
            elsewhere = [originals[path], path.read_bytes()] if path.is_file() else []
            if text and text not in elsewhere:
                kept[backup] = path
    return kept


def _where_text_is_kept(kept: Dict[Path, Path], root: Path) -> str:
    if not kept:
        return ""
    return (
        f" Text that is missing from them is still in {_name_some(list(kept), root)}. "
        "Take back what you need, then delete the copy."
    )


def _name_some(paths: Sequence[Path], root: Path) -> str:
    names = ", ".join(path.relative_to(root).as_posix() for path in paths[:5])
    return names + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")


class _FileState(Enum):
    ORIGINAL = "original"
    RENAMED = "renamed"
    CHANGED = "changed"  # edited, moved or deleted by someone else


@dataclass(frozen=True)
class _JournalEntry:
    path: Path
    content: bytes
    new_sha256: Optional[str]

    def state(self) -> _FileState:
        try:
            current = self.path.read_bytes()
        except FileNotFoundError:
            return _FileState.CHANGED
        if current == self.content:
            return _FileState.ORIGINAL
        if hashlib.sha256(current).hexdigest() == self.new_sha256:
            return _FileState.RENAMED
        return _FileState.CHANGED


def _restore(
    root: Path, journal: Path, *, always_undo: bool
) -> Tuple[List[Path], List[Path], Dict[Path, Path]]:
    """Return the files that were put back, those that someone changed, and the
    hidden copies that stay."""
    if journal.is_symlink() or not journal.is_file():
        raise _journal_error("is not a regular file")

    # Check every entry before writing any of them.
    entries, staging_token = _read_journal(root, journal)
    paths = [entry.path for entry in entries]
    not_replaced: Set[Path] = set()
    if staging_token is not None:
        not_replaced = _put_back_moved_files(paths, staging_token)
    states = [entry.state() for entry in entries]
    if any(
        entry.new_sha256 is None and state is not _FileState.ORIGINAL
        for entry, state in zip(entries, states)
    ):
        unclear = [
            path for path, state in zip(paths, states)
            if state is not _FileState.ORIGINAL
        ]
        name = JOURNAL_RELATIVE_PATH.as_posix()
        # The undo of older versions could delete files, but the user may also
        # have moved or deleted them.
        missing = [path for path in unclear if not os.path.lexists(path)]
        raise OntosUserError(
            "A rename by an older version of Ontos was interrupted. Ontos cannot "
            "tell whether these files were edited since, so it left them alone: "
            f"{_name_some(unclear, root)}. "
            + (
                f"Missing now: {_name_some(missing, root)}. If you did not move or "
                "delete them yourself, take them back from Git first. Their earlier "
                f"text is also in {name}, encoded as base64. "
                if missing
                else ""
            )
            + "If some documents still use the old ID, change the renamed document's "
            f"own ID back to it. Then delete {name} and the hidden .tmp and .bak "
            "files next to your documents, and run the rename again.",
            code="E_RENAME_INTERRUPTED",
        )
    undo = always_undo or bool(not_replaced) or _FileState.ORIGINAL in states

    restored: List[Path] = []
    changed: List[Path] = []
    for entry in entries:
        state = entry.state()
        if undo and state is _FileState.RENAMED:
            try:
                state = _put_back(entry, staging_token or "")
            except OSError as exc:
                raise RuntimeError(
                    f"Could not undo the rename in {entry.path}: {exc}. Its earlier "
                    f"text is kept in {JOURNAL_RELATIVE_PATH.as_posix()}, and the "
                    "next rename tries again."
                ) from exc
            if state is _FileState.RENAMED:
                restored.append(entry.path)
        if state is _FileState.CHANGED:
            changed.append(entry.path)

    kept: Dict[Path, Path] = {}
    if staging_token is not None:
        kept = _cleanup_staging_artifacts(entries, staging_token)
    changed.extend(path for path in kept.values() if path not in changed)
    journal.unlink()
    _fsync_directory(journal.parent)
    return restored, changed, kept


def _put_back(entry: _JournalEntry, token: str) -> _FileState:
    """Replace a renamed file, unless it changes first. Return what it was."""
    mode = stat.S_IMODE(entry.path.stat().st_mode)
    temp = _write_temp(entry.path, entry.content, mode, token)
    try:
        state = entry.state()
        if state is _FileState.RENAMED:
            os.replace(temp, entry.path)
            _fsync_directory(entry.path.parent)
        return state
    finally:
        temp.unlink(missing_ok=True)


def _put_back_moved_files(paths: Sequence[Path], token: str) -> Set[Path]:
    """Restore files that a crash left only under their hidden backup name.

    Returns the files that the rename had not replaced yet: their staged new
    version still exists. A missing file without one had been replaced, so
    someone else moved or deleted it.
    """
    staged: Set[Path] = set()
    backups: Dict[Path, Path] = {}
    for path, artifact in _staging_artifacts(paths, token):
        if artifact.suffix == ".tmp":
            staged.add(path)
        elif artifact.stat().st_size:
            backups[path] = artifact
    for path in staged & set(backups):
        if not path.exists():
            os.replace(backups[path], path)
    return staged


def _journal_error(problem: str) -> OntosUserError:
    return OntosUserError(
        f"The record of an interrupted rename {problem}. Nothing was changed. If you "
        f"did not start a rename, delete {JOURNAL_RELATIVE_PATH.as_posix()}.",
        code="E_RENAME_JOURNAL",
    )


def _read_journal(
    root: Path, journal: Path
) -> Tuple[List[_JournalEntry], Optional[str]]:
    try:
        payload = json.loads(journal.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise _journal_error(f"is unreadable ({exc})") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") not in {1, 2, 3}
        or payload.get("operation") != "rename"
        or payload.get("state") != "prepared"
        or not isinstance(payload.get("entries"), list)
    ):
        raise _journal_error("has a format this version does not know")
    staging_token = None
    if payload["schema_version"] > 1:
        staging_token = payload.get("staging_token")
        if not _valid_staging_token(staging_token):
            raise _journal_error("has an invalid staging token")

    entries = []
    for raw in payload["entries"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            raise _journal_error("contains an invalid entry")
        try:
            destination = (root / raw["path"]).resolve()
            relative = destination.relative_to(root)
        except (OSError, RuntimeError, ValueError) as exc:
            raise _journal_error("names a file outside the project") from exc
        if destination.suffix.lower() != ".md" or is_git_internal(relative):
            raise _journal_error(f"names {relative.as_posix()}, which is not a document")
        if os.path.exists(destination) and not destination.is_file():
            raise _journal_error(f"names {relative.as_posix()}, which is not a file")
        try:
            content = base64.b64decode(raw["content_b64"], validate=True)
        except Exception as exc:
            raise _journal_error("contains an invalid backup") from exc
        entries.append(_JournalEntry(destination, content, raw.get("new_sha256")))
    return entries, staging_token


def _valid_staging_token(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(char in "0123456789abcdef" for char in value)
    )


def _staging_artifacts(
    destinations: Iterable[Path], token: str
) -> List[Tuple[Path, Path]]:
    """List the files with the hidden .tmp and .bak files this rename made for them."""
    pattern = re.compile(
        rf"\.(.+)\.{token}\.[0-9a-f]{{{_STAGING_NONCE_LENGTH}}}\.(?:tmp|bak)"
    )
    names: Dict[Path, Set[str]] = {}
    for destination in destinations:
        names.setdefault(destination.parent, set()).add(destination.name)

    artifacts = []
    for directory in sorted(names, key=str):
        try:
            candidates = sorted(directory.iterdir())
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "Unable to inspect rename staging directory %s: %s", directory, exc
            )
            continue
        for candidate in candidates:
            match = pattern.fullmatch(candidate.name)
            if (
                match
                and match.group(1) in names[directory]
                and not candidate.is_symlink()
                and candidate.is_file()
            ):
                artifacts.append((directory / match.group(1), candidate))
    return artifacts


def _cleanup_staging_artifacts(
    entries: Sequence[_JournalEntry], staging_token: str
) -> Dict[Path, Path]:
    """Best-effort removal of token-bound artifacts for touched paths only.

    Returns the copies that stay, because their text is nowhere else.
    """

    if not _valid_staging_token(staging_token):
        raise RuntimeError("Invalid transaction staging token")

    changed_directories: Set[Path] = set()
    kept = _kept_copies(entries, staging_token)
    paths = [entry.path for entry in entries]
    for _, candidate in _staging_artifacts(paths, staging_token):
        if candidate in kept:
            continue
        try:
            candidate.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "Unable to remove rename staging artifact %s: %s", candidate, exc
            )
            continue
        changed_directories.add(candidate.parent)

    for directory in sorted(changed_directories, key=str):
        _fsync_directory(directory)
    return kept
