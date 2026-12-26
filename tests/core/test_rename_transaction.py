import json
import os
import subprocess
from pathlib import Path

import pytest

from ontos.core import rename_transaction
from ontos.core.context import FileChangedError, SessionContext
from ontos.core.errors import OntosUserError
from ontos.core.rename_transaction import (
    JOURNAL_RELATIVE_PATH,
    RenameTransaction,
    recover_rename_transaction,
)


@pytest.fixture(autouse=True)
def _git_repository(tmp_path: Path) -> None:
    """Recovery asks Git whether the journal came with the repository."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)


def _start_rename(root: Path, *names: str) -> tuple[RenameTransaction, list[Path]]:
    """Record a rename of small documents from "before" to "after"."""
    docs = [root / name for name in names]
    for doc in docs:
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_bytes(b"before\n")
    changes = [(doc, "before\n", "after\n") for doc in docs]
    return RenameTransaction.prepare(root, changes), docs


def test_interrupted_rename_restores_all_original_bytes(tmp_path: Path) -> None:
    first = tmp_path / "docs" / "first.md"
    second = tmp_path / "docs" / "second.md"
    waiting = tmp_path / "docs" / "waiting.md"
    first.parent.mkdir()
    first.write_bytes(b"first-before\r\n")
    second.write_bytes(b"second-before\n")
    waiting.write_bytes(b"waiting\n")

    first.chmod(0o644)
    RenameTransaction.prepare(
        tmp_path,
        [
            (first, "first-before\r\n", "first-after\n"),
            (second, "second-before\n", "second-after\n"),
            (waiting, "waiting\n", "renamed\n"),
        ],
    )
    first.write_bytes(b"first-after\n")
    second.write_bytes(b"second-after\n")

    restored = recover_rename_transaction(tmp_path)

    assert restored == [first, second]
    assert first.read_bytes() == b"first-before\r\n"
    assert second.read_bytes() == b"second-before\n"
    if os.name != "nt":
        assert first.stat().st_mode & 0o777 == 0o644
    assert not (tmp_path / JOURNAL_RELATIVE_PATH).exists()


def test_successful_transaction_removes_journal_without_rollback(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_text("before", encoding="utf-8")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before", "after")]
    )
    doc.write_text("after", encoding="utf-8")

    transaction.complete()

    assert recover_rename_transaction(tmp_path) == []
    assert doc.read_text(encoding="utf-8") == "after"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_successful_transaction_skips_non_regular_staging_artifacts(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_text("before", encoding="utf-8")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before", "after")]
    )
    symlink = doc.parent / (
        f".{doc.name}.{transaction.staging_token}.{'1' * 24}.tmp"
    )
    directory = doc.parent / (
        f".{doc.name}.{transaction.staging_token}.{'2' * 24}.bak"
    )
    try:
        symlink.symlink_to(doc)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")
    directory.mkdir()
    doc.write_text("after", encoding="utf-8")

    transaction.complete()

    assert not transaction.journal.exists()
    assert symlink.is_symlink()
    assert directory.is_dir()
    assert doc.read_text(encoding="utf-8") == "after"


def test_duplicate_destinations_are_rejected_before_journal_write(tmp_path: Path) -> None:
    doc = tmp_path / "doc.md"
    doc.write_text("before", encoding="utf-8")

    with pytest.raises(ValueError, match="Duplicate rename destination"):
        RenameTransaction.prepare(
            tmp_path, [(doc, "before", "after"), (doc, "before", "after")]
        )

    assert not (tmp_path / JOURNAL_RELATIVE_PATH).exists()


@pytest.mark.parametrize("schema_version", [1, 2])
def test_older_journal_does_not_say_whether_a_file_was_edited(
    tmp_path: Path, schema_version: int
) -> None:
    """Older journals do not say what the renamed file looks like."""
    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_bytes(b"before\n")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n")]
    )
    payload = json.loads(transaction.journal.read_text(encoding="utf-8"))
    payload["schema_version"] = schema_version
    if schema_version == 1:
        payload.pop("staging_token")
    for entry in payload["entries"]:
        del entry["new_sha256"]
    transaction.journal.write_text(json.dumps(payload), encoding="utf-8")
    doc.write_bytes(b"after\n")

    with pytest.raises(OntosUserError, match="older version.*docs/doc.md"):
        recover_rename_transaction(tmp_path)

    assert doc.read_bytes() == b"after\n"
    assert transaction.journal.exists()

    doc.unlink()  # by the undo of those versions, or by the user
    with pytest.raises(OntosUserError, match="Missing now: docs/doc.md.*rename.json"):
        recover_rename_transaction(tmp_path)
    assert not doc.exists()
    assert transaction.journal.exists()

    doc.write_bytes(b"before\n")
    assert recover_rename_transaction(tmp_path) == []
    assert not transaction.journal.exists()


def test_recovery_removes_only_token_bound_session_staging_artifacts(
    tmp_path: Path,
) -> None:
    transaction, (doc, _) = _start_rename(tmp_path, "docs/doc.md", "docs/waiting.md")
    ctx = SessionContext(
        repo_root=tmp_path,
        config={},
        staging_token=transaction.staging_token,
    )

    anchor = ctx._open_parent_anchor(doc, create=False)
    try:
        temp_name, _ = ctx._stage_text(anchor, doc.name, "after\n")
        backup_name, _ = ctx._reserve_backup(anchor, doc.name)
    finally:
        ctx._close_anchor(anchor)

    unrelated = doc.parent / f".{doc.name}.{'0' * 32}.{'1' * 24}.tmp"
    unrelated.write_text("keep", encoding="utf-8")
    doc.write_bytes(b"after\n")

    restored = recover_rename_transaction(tmp_path)

    assert restored == [doc]
    assert doc.read_bytes() == b"before\n"
    assert not (doc.parent / temp_name).exists()
    assert not (doc.parent / backup_name).exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / JOURNAL_RELATIVE_PATH).exists()


def test_recovery_tolerates_staging_artifact_unlink_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transaction, (doc, _) = _start_rename(tmp_path, "docs/doc.md", "docs/waiting.md")
    artifact = doc.parent / (
        f".{doc.name}.{transaction.staging_token}.{'3' * 24}.tmp"
    )
    artifact.write_text("staged", encoding="utf-8")
    doc.write_bytes(b"after\n")

    original_unlink = Path.unlink
    raced = False

    def unlink_with_race(path: Path, *args: object, **kwargs: object) -> None:
        nonlocal raced
        if path == artifact and not raced:
            raced = True
            original_unlink(path)
            raise FileNotFoundError(path)
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_with_race)

    restored = recover_rename_transaction(tmp_path)

    assert raced is True
    assert restored == [doc]
    assert doc.read_bytes() == b"before\n"
    assert not transaction.journal.exists()

    next_transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n")]
    )
    next_transaction.complete()
    assert not next_transaction.journal.exists()


def test_recovery_keeps_work_done_after_the_interruption(tmp_path: Path) -> None:
    transaction, docs = _start_rename(
        tmp_path, "done.md", "waiting.md", "edited.md", "moved.md"
    )
    done, _, edited, moved = docs
    done.write_bytes(b"after\n")
    edited.write_bytes(b"after\nnew work\n")
    moved.unlink()

    with pytest.raises(OntosUserError, match="edited.md, moved.md") as caught:
        recover_rename_transaction(tmp_path)

    assert caught.value.code == "E_RENAME_INTERRUPTED"
    assert done.read_bytes() == b"before\n"
    assert edited.read_bytes() == b"after\nnew work\n"
    assert not moved.exists()
    # The user has seen the message, so the next rename can go ahead.
    assert not transaction.journal.exists()
    assert recover_rename_transaction(tmp_path) == []


def test_edit_saved_while_recovery_runs_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (doc, _) = _start_rename(tmp_path, "doc.md", "waiting.md")
    doc.write_bytes(b"after\n")
    write_temp = rename_transaction._write_temp

    def write_then_edit(path: Path, *args: object) -> Path:
        temp = write_temp(path, *args)
        doc.write_bytes(b"after\nnew work\n")
        return temp

    monkeypatch.setattr(rename_transaction, "_write_temp", write_then_edit)

    with pytest.raises(OntosUserError, match="doc.md"):
        recover_rename_transaction(tmp_path)

    assert doc.read_bytes() == b"after\nnew work\n"
    assert not list(tmp_path.glob(".doc.md.*"))


def test_rename_that_had_finished_is_not_undone(tmp_path: Path) -> None:
    transaction, docs = _start_rename(tmp_path, "a.md", "b.md")
    for doc in docs:
        doc.write_bytes(b"after\n")

    assert recover_rename_transaction(tmp_path) == []

    assert [doc.read_bytes() for doc in docs] == [b"after\n", b"after\n"]
    assert not transaction.journal.exists()


def test_file_left_only_under_its_backup_name_is_put_back(tmp_path: Path) -> None:
    transaction, (doc, _) = _start_rename(tmp_path, "doc.md", "waiting.md")
    doc.write_bytes(b"saved just before the crash\n")
    hidden = f".doc.md.{transaction.staging_token}.{'1' * 24}"
    doc.rename(tmp_path / f"{hidden}.bak")
    (tmp_path / f"{hidden}.tmp").write_bytes(b"after\n")

    with pytest.raises(OntosUserError, match="doc.md"):
        recover_rename_transaction(tmp_path)

    assert doc.read_bytes() == b"saved just before the crash\n"
    assert not list(tmp_path.glob(".doc.md.*"))


@pytest.mark.parametrize("running", [False, True])
def test_file_deleted_after_its_rename_does_not_come_back(
    tmp_path: Path, running: bool
) -> None:
    transaction, (doc, other) = _start_rename(tmp_path, "doc.md", "other.md")
    backup = tmp_path / f".doc.md.{transaction.staging_token}.{'1' * 24}.bak"
    doc.rename(backup)  # replaced by the rename, then deleted by the user
    other.write_bytes(b"after\n")

    if running:
        message = transaction.rollback()
    else:
        with pytest.raises(OntosUserError) as caught:
            recover_rename_transaction(tmp_path)
        message = str(caught.value)

    assert not doc.exists()
    # It may be the last copy: the staged version could also have been removed by
    # something else than the rename.
    assert backup.read_bytes() == b"before\n"
    assert backup.name in message
    # Only the rename that is still running is undone. The other had finished.
    assert other.read_bytes() == (b"before\n" if running else b"after\n")


def test_half_finished_rename_is_undone_when_the_waiting_file_was_edited(
    tmp_path: Path,
) -> None:
    transaction, (doc, waiting) = _start_rename(tmp_path, "doc.md", "waiting.md")
    doc.write_bytes(b"after\n")
    waiting.write_bytes(b"before\nnew work\n")
    staged = tmp_path / f".waiting.md.{transaction.staging_token}.{'1' * 24}.tmp"
    staged.write_bytes(b"after\n")

    with pytest.raises(OntosUserError, match="now undone.*waiting.md"):
        recover_rename_transaction(tmp_path)

    assert doc.read_bytes() == b"before\n"
    assert waiting.read_bytes() == b"before\nnew work\n"
    assert not staged.exists()


def test_file_that_the_commit_could_not_put_back_is_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction, (doc,) = _start_rename(tmp_path, "doc.md")
    ctx = SessionContext(
        repo_root=tmp_path, config={}, staging_token=transaction.staging_token
    )
    ctx.buffer_write(doc, "after\n", expected="before\n")
    real_replace = os.replace

    def only_make_the_backup(source: str, target: str, **kwargs: object) -> None:
        if not str(target).endswith(".bak"):
            raise OSError("disk error")
        real_replace(source, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", only_make_the_backup)
        with pytest.raises(OSError, match="disk error"):
            ctx.commit()
    assert not doc.exists()

    assert transaction.rollback() == "Nothing was changed; run the rename again."

    assert doc.read_bytes() == b"before\n"
    assert not list(tmp_path.glob(".doc.md.*"))


def test_rollback_of_a_rename_that_wrote_nothing_needs_no_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction, _ = _start_rename(tmp_path, "a.md", "b.md")

    def fail(*args: object) -> Path:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(rename_transaction, "_write_temp", fail)

    assert transaction.rollback() == "Nothing was changed; run the rename again."
    assert not transaction.journal.exists()


def test_leftover_of_an_unwritten_journal_is_removed(tmp_path: Path) -> None:
    folder = tmp_path / JOURNAL_RELATIVE_PATH.parent
    folder.mkdir(parents=True)
    leftover = folder / f".rename.json.{'a' * 24}.tmp"
    other = folder / ".rename.json.notes.tmp"
    leftover.write_text("{", encoding="utf-8")
    other.write_text("keep", encoding="utf-8")

    assert recover_rename_transaction(tmp_path) == []
    assert not leftover.exists()
    assert other.exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_linked_state_folder_is_refused_before_anything_is_created(
    tmp_path: Path,
) -> None:
    outside, root = tmp_path / "outside", tmp_path / "project"
    outside.mkdir()
    root.mkdir()
    (root / ".ontos").symlink_to(outside, target_is_directory=True)

    with pytest.raises(RuntimeError, match="escapes the workspace"):
        recover_rename_transaction(root)

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "path",
    [".git/config", ".GIT/x.md", "sub/.git/hooks/x.md", "run.sh", "../outside.md"],
)
def test_planted_journal_cannot_write_outside_documents(
    tmp_path: Path, path: str
) -> None:
    """A cloned repository can contain a journal, so it is not trusted."""
    root = tmp_path / "project"
    good = root / "docs" / "good.md"
    good.parent.mkdir(parents=True)
    good.write_text("before\n", encoding="utf-8")
    transaction = RenameTransaction.prepare(root, [(good, "before\n", "after\n")])
    payload = json.loads(transaction.journal.read_text(encoding="utf-8"))
    payload["entries"].append({**payload["entries"][0], "path": path})
    transaction.journal.write_text(json.dumps(payload), encoding="utf-8")
    good.write_text("after\n", encoding="utf-8")

    with pytest.raises(OntosUserError, match="rename.json") as caught:
        recover_rename_transaction(root)

    assert caught.value.code == "E_RENAME_JOURNAL"
    assert good.read_text(encoding="utf-8") == "after\n"
    assert not (root / path).exists()


def test_prepare_refuses_a_file_edited_since_it_was_read(tmp_path: Path) -> None:
    doc = tmp_path / "doc.md"
    doc.write_text("before\nnew work\n", encoding="utf-8")

    with pytest.raises(FileChangedError, match="Nothing was changed"):
        RenameTransaction.prepare(tmp_path, [(doc, "before\n", "after\n")])

    assert doc.read_text(encoding="utf-8") == "before\nnew work\n"
    assert not (tmp_path / JOURNAL_RELATIVE_PATH).exists()


def test_rollback_undoes_the_rename_but_keeps_an_edited_file(tmp_path: Path) -> None:
    renamed, edited = tmp_path / "a.md", tmp_path / "b.md"
    for doc in (renamed, edited):
        doc.write_text("before\n", encoding="utf-8")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n") for doc in (renamed, edited)]
    )
    renamed.write_text("after\n", encoding="utf-8")
    edited.write_text("new work\n", encoding="utf-8")

    assert "b.md. Check which ID they use" in transaction.rollback()

    assert renamed.read_text(encoding="utf-8") == "before\n"
    assert edited.read_text(encoding="utf-8") == "new work\n"
    assert not transaction.journal.exists()


@pytest.mark.parametrize("visible", [b"before\n", b"another text\n"])
def test_backup_with_text_that_is_nowhere_else_stays(tmp_path: Path, visible: bytes) -> None:
    transaction, (doc, _) = _start_rename(tmp_path, "doc.md", "waiting.md")
    hidden = f".doc.md.{transaction.staging_token}.{'1' * 24}"
    backup = tmp_path / f"{hidden}.bak"
    backup.write_bytes(b"saved just before the crash\n")
    (tmp_path / f"{hidden}.tmp").write_bytes(b"after\n")
    doc.write_bytes(visible)  # by the user, for example with git checkout

    with pytest.raises(OntosUserError, match="doc.md") as caught:
        recover_rename_transaction(tmp_path)

    assert backup.name in str(caught.value)
    assert backup.read_bytes() == b"saved just before the crash\n"
    assert doc.read_bytes() == visible
    assert not (tmp_path / f"{hidden}.tmp").exists()
    assert not transaction.journal.exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_broken_link_named_like_a_backup_does_not_stop_recovery(tmp_path: Path) -> None:
    transaction, (doc, other) = _start_rename(tmp_path, "doc.md", "other.md")
    doc.unlink()
    other.write_bytes(b"after\n")
    link = tmp_path / ".doc.md.x.bak"
    link.symlink_to("missing")

    with pytest.raises(OntosUserError, match="doc.md"):
        recover_rename_transaction(tmp_path)

    assert link.is_symlink()
    assert not transaction.journal.exists()


@pytest.mark.parametrize("name", [".ontos", ".ONTOS"])
def test_journal_from_a_commit_is_refused(tmp_path: Path, name: str) -> None:
    """Whoever made the repository would otherwise choose the text of a file."""
    transaction, (doc, _) = _start_rename(tmp_path, "AGENTS.md", "waiting.md")
    doc.write_bytes(b"after\n")
    (tmp_path / ".ontos").rename(tmp_path / name)
    if not transaction.journal.exists():
        pytest.skip("upper and lower case are different here")
    subprocess.run(["git", "add", "-f", name], cwd=tmp_path, check=True)

    with pytest.raises(OntosUserError, match="rename.json") as caught:
        recover_rename_transaction(tmp_path)

    assert caught.value.code == "E_RENAME_JOURNAL"
    assert doc.read_bytes() == b"after\n"
    assert transaction.journal.exists()


def test_transaction_works_where_a_folder_cannot_be_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to open a folder."""
    real_open = os.open

    def windows_open(path, flags, *args, **kwargs):  # noqa: ANN001
        if os.path.isdir(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", windows_open)
    transaction, (doc, _) = _start_rename(tmp_path, "doc.md", "waiting.md")
    doc.write_bytes(b"after\n")

    assert recover_rename_transaction(tmp_path) == [doc]
    assert doc.read_bytes() == b"before\n"
    assert not transaction.journal.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
@pytest.mark.parametrize("mode", [False, 0o777])
def test_journal_cannot_choose_the_permissions_of_a_file(tmp_path: Path, mode: int) -> None:
    transaction, (doc, _) = _start_rename(tmp_path, "doc.md", "waiting.md")
    doc.write_bytes(b"after\n")
    doc.chmod(0o640)
    payload = json.loads(transaction.journal.read_text(encoding="utf-8"))
    payload["entries"][0]["mode"] = mode
    transaction.journal.write_text(json.dumps(payload), encoding="utf-8")

    assert recover_rename_transaction(tmp_path) == [doc]
    assert doc.stat().st_mode & 0o777 == 0o640


def test_recovery_says_when_git_gives_no_answer(tmp_path, monkeypatch):
    journal = tmp_path / JOURNAL_RELATIVE_PATH
    journal.parent.mkdir(parents=True)
    journal.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))  # no git here

    with pytest.raises(OntosUserError) as caught:
        recover_rename_transaction(tmp_path)

    assert "Git gave no answer" in str(caught.value)
    assert "git rm" not in str(caught.value)
    assert journal.exists()
