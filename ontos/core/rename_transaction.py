"""Durable recovery journal for multi-file document ID renames.

The journal is intentionally independent of git.  A rename records the exact
pre-write bytes for every destination before :class:`SessionContext` starts
replacing files.  If the process exits mid-commit, the next CLI or MCP rename
restores those bytes while holding the workspace lock.

The journal lies in the working tree, so it can also come from someone else's
repository. Recovery therefore only touches Markdown files outside ``.git``,
and only when each still holds exactly what it held before or after the rename.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple
from uuid import uuid4

from ontos.core.errors import OntosUserError


JOURNAL_RELATIVE_PATH = Path(".ontos") / "transactions" / "rename.json"
_STAGING_NONCE_LENGTH = 24
logger = logging.getLogger(__name__)


def _journal_path(root: Path) -> Path:
    root = root.resolve()
    path = root / JOURNAL_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or root not in path.parent.resolve().parents:
        raise RuntimeError("Rename transaction directory escapes the workspace")
    return path


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_bytes(path: Path, content: bytes, mode: int = 0o600) -> None:
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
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
        os.replace(temp, path)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        raise


@dataclass
class RenameTransaction:
    root: Path
    journal: Path
    staging_token: str
    destinations: Tuple[Path, ...]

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
        destinations = []
        seen = set()
        resolved = [(Path(path).resolve(), old, new) for path, old, new in changes]
        for candidate, old_text, new_text in sorted(resolved, key=lambda item: str(item[0])):
            if candidate in seen:
                raise ValueError(f"Duplicate rename destination: {candidate}")
            seen.add(candidate)
            try:
                relative = candidate.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"Rename destination escapes workspace: {candidate}") from exc
            if candidate.is_symlink() or not candidate.is_file():
                raise ValueError(f"Rename destination is not a regular file: {candidate}")
            content = candidate.read_bytes()
            if content != old_text.encode("utf-8"):
                raise OntosUserError(
                    f"{candidate} was edited while the rename was being planned. "
                    "Nothing was changed; run the rename again.",
                    code="E_FILE_CHANGED",
                )
            destinations.append(candidate)
            entries.append(
                {
                    "path": relative.as_posix(),
                    "content_b64": base64.b64encode(content).decode("ascii"),
                    "new_sha256": hashlib.sha256(new_text.encode("utf-8")).hexdigest(),
                    "mode": stat.S_IMODE(candidate.stat().st_mode),
                }
            )

        staging_token = uuid4().hex
        payload = {
            "schema_version": 3,
            "operation": "rename",
            "state": "prepared",
            "staging_token": staging_token,
            "entries": entries,
        }
        _atomic_bytes(
            journal,
            (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"),
        )
        return cls(
            root=root,
            journal=journal,
            staging_token=staging_token,
            destinations=tuple(destinations),
        )

    def complete(self) -> None:
        _cleanup_staging_artifacts(
            self.destinations,
            staging_token=self.staging_token,
        )
        self.journal.unlink(missing_ok=True)
        _fsync_directory(self.journal.parent)

    def rollback(self) -> List[Path]:
        """Undo this rename, leaving alone any file someone else has edited."""
        return _restore(self.root, keep_edited=True)


def recover_rename_transaction(root: Path) -> List[Path]:
    """Restore and clear an interrupted rename journal, if present.

    Raises, without changing any file, if the journal is not valid or if one
    of its files was edited after the interruption.
    """
    return _restore(root, keep_edited=False)


@dataclass(frozen=True)
class _JournalEntry:
    path: Path
    content: bytes
    new_sha256: Optional[str]
    mode: int

    def is_edited(self) -> bool:
        """Whether the file holds neither the old nor the renamed text."""
        if not self.path.exists():
            return False
        current = self.path.read_bytes()
        return (
            current != self.content
            and hashlib.sha256(current).hexdigest() != self.new_sha256
        )


def _restore(root: Path, *, keep_edited: bool) -> List[Path]:
    root = root.resolve()
    journal = _journal_path(root)
    if not journal.exists():
        return []
    if journal.is_symlink() or not journal.is_file():
        raise RuntimeError("Rename transaction journal is not a regular file")

    # Check every entry before writing any of them.
    entries, staging_token = _read_journal(root, journal)
    edited = [entry.path for entry in entries if entry.is_edited()]
    if edited and not keep_edited:
        names = ", ".join(path.relative_to(root).as_posix() for path in edited[:5])
        if len(edited) > 5:
            names += f" and {len(edited) - 5} more"
        raise OntosUserError(
            f"An earlier rename was interrupted, and these files have changed since: "
            f"{names}. Nothing was changed. Check them with `git diff`, delete "
            f"{JOURNAL_RELATIVE_PATH.as_posix()}, then run the rename again.",
            code="E_RENAME_INTERRUPTED",
        )

    restored: List[Path] = []
    for entry in entries:
        if entry.path in edited:
            continue
        entry.path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_bytes(entry.path, entry.content, entry.mode)
        restored.append(entry.path)

    if staging_token is not None:
        _cleanup_staging_artifacts(restored, staging_token=staging_token)

    journal.unlink()
    _fsync_directory(journal.parent)
    return restored


def _read_journal(
    root: Path, journal: Path
) -> Tuple[List[_JournalEntry], Optional[str]]:
    try:
        payload = json.loads(journal.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Rename transaction journal is unreadable: {exc}") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") not in {1, 2, 3}
        or payload.get("operation") != "rename"
        or payload.get("state") != "prepared"
        or not isinstance(payload.get("entries"), list)
    ):
        raise RuntimeError("Rename transaction journal has an unsupported shape")
    staging_token = None
    if payload["schema_version"] > 1:
        staging_token = payload.get("staging_token")
        if not _valid_staging_token(staging_token):
            raise RuntimeError("Rename transaction journal has an invalid staging token")

    entries = []
    for raw in payload["entries"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            raise RuntimeError("Rename transaction journal contains an invalid entry")
        destination = (root / raw["path"]).resolve()
        try:
            relative = destination.relative_to(root)
        except ValueError as exc:
            raise RuntimeError("Rename transaction entry escapes the workspace") from exc
        if destination.suffix.lower() != ".md" or any(
            part.lower() == ".git" for part in relative.parts
        ):
            raise RuntimeError(
                f"Rename transaction entry is not a document: {relative.as_posix()}"
            )
        if destination.exists() and not destination.is_file():
            raise RuntimeError(f"Rename transaction entry is not a file: {destination}")
        try:
            content = base64.b64decode(raw["content_b64"], validate=True)
        except Exception as exc:
            raise RuntimeError("Rename transaction backup is invalid") from exc
        mode = raw.get("mode")
        if not isinstance(mode, int):
            mode = destination.stat().st_mode if destination.exists() else 0o644
        entries.append(
            _JournalEntry(destination, content, raw.get("new_sha256"), mode & 0o777)
        )
    return entries, staging_token


def _valid_staging_token(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(char in "0123456789abcdef" for char in value)
    )


def _cleanup_staging_artifacts(
    destinations: Sequence[Path],
    *,
    staging_token: str,
) -> None:
    """Best-effort removal of token-bound artifacts for touched paths only."""

    if not _valid_staging_token(staging_token):
        raise RuntimeError("Invalid transaction staging token")

    changed_directories: set[Path] = set()
    for destination in destinations:
        parent = destination.parent
        prefix = f".{destination.name}.{staging_token}."
        try:
            candidates = list(parent.iterdir())
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "Unable to inspect rename staging directory %s: %s",
                parent,
                exc,
            )
            continue
        for candidate in candidates:
            name = candidate.name
            if not name.startswith(prefix):
                continue
            if name.endswith(".tmp"):
                nonce = name[len(prefix) : -len(".tmp")]
            elif name.endswith(".bak"):
                nonce = name[len(prefix) : -len(".bak")]
            else:
                continue
            if len(nonce) != _STAGING_NONCE_LENGTH or any(
                char not in "0123456789abcdef" for char in nonce
            ):
                continue
            try:
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                candidate.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning(
                    "Unable to remove rename staging artifact %s: %s",
                    candidate,
                    exc,
                )
                continue
            changed_directories.add(parent)

    for directory in sorted(changed_directories, key=str):
        try:
            _fsync_directory(directory)
        except OSError as exc:
            logger.warning(
                "Unable to sync rename staging directory %s: %s",
                directory,
                exc,
            )
