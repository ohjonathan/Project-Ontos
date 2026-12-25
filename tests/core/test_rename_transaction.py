import json
import os
from pathlib import Path

import pytest

from ontos.core.context import SessionContext
from ontos.core.errors import OntosUserError
from ontos.core.rename_transaction import (
    JOURNAL_RELATIVE_PATH,
    RenameTransaction,
    recover_rename_transaction,
)


def test_interrupted_rename_restores_all_original_bytes(tmp_path: Path) -> None:
    first = tmp_path / "docs" / "first.md"
    second = tmp_path / "docs" / "second.md"
    first.parent.mkdir()
    first.write_bytes(b"first-before\r\n")
    second.write_bytes(b"second-before\n")

    first.chmod(0o644)
    RenameTransaction.prepare(
        tmp_path,
        [
            (first, "first-before\r\n", "first-after\n"),
            (second, "second-before\n", "second-after\n"),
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
def test_older_journal_is_recovered_only_when_nothing_would_be_lost(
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
        del entry["new_sha256"], entry["mode"]
    transaction.journal.write_text(json.dumps(payload), encoding="utf-8")
    doc.write_bytes(b"after\n")

    with pytest.raises(OntosUserError, match="docs/doc.md"):
        recover_rename_transaction(tmp_path)
    assert doc.read_bytes() == b"after\n"
    assert transaction.journal.exists()

    doc.write_bytes(b"before\n")
    assert recover_rename_transaction(tmp_path) == [doc]
    assert not transaction.journal.exists()


def test_recovery_removes_only_token_bound_session_staging_artifacts(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_bytes(b"before\n")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n")]
    )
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
    doc = tmp_path / "docs" / "doc.md"
    doc.parent.mkdir()
    doc.write_bytes(b"before\n")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n")]
    )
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
    names = ("done.md", "waiting.md", "edited.md")
    docs = [tmp_path / name for name in names]
    for doc in docs:
        doc.write_text("before\n", encoding="utf-8")
    transaction = RenameTransaction.prepare(
        tmp_path, [(doc, "before\n", "after\n") for doc in docs]
    )
    docs[0].write_text("after\n", encoding="utf-8")
    docs[2].write_text("before\nnew work\n", encoding="utf-8")

    with pytest.raises(OntosUserError, match="edited.md") as caught:
        recover_rename_transaction(tmp_path)

    assert caught.value.code == "E_RENAME_INTERRUPTED"
    assert [doc.read_text(encoding="utf-8") for doc in docs] == [
        "after\n",
        "before\n",
        "before\nnew work\n",
    ]
    assert transaction.journal.exists()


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

    with pytest.raises(RuntimeError):
        recover_rename_transaction(root)

    assert good.read_text(encoding="utf-8") == "after\n"
    assert not (root / path).exists()


def test_prepare_refuses_a_file_edited_since_it_was_read(tmp_path: Path) -> None:
    doc = tmp_path / "doc.md"
    doc.write_text("before\nnew work\n", encoding="utf-8")

    with pytest.raises(OntosUserError, match="edited while"):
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

    assert transaction.rollback() == [renamed]

    assert renamed.read_text(encoding="utf-8") == "before\n"
    assert edited.read_text(encoding="utf-8") == "new work\n"
    assert not transaction.journal.exists()
