"""Integration tests for `ontos rename` command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import pytest

from ontos.core.schema import validate_document_id


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _run_ontos(repo_root: Path, *args: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "ontos", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


def _run_git(repo_root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(tmp_path: Path, extra_config: str = "") -> None:
    (tmp_path / ".ontos.toml").write_text(
        "[ontos]\nversion='3.2'\n" + extra_config,
        encoding="utf-8",
    )
    (tmp_path / "docs").mkdir(exist_ok=True)


def _init_git_repo(tmp_path: Path) -> None:
    _run_git(tmp_path, "init")
    _run_git(tmp_path, "config", "user.email", "test@example.com")
    _run_git(tmp_path, "config", "user.name", "Test User")
    _run_git(tmp_path, "add", ".")
    _run_git(tmp_path, "commit", "-m", "baseline")


def _write_doc(
    path: Path,
    doc_id: Optional[str],
    *,
    doc_type: str = "atom",
    status: str = "active",
    depends_on: Optional[str] = None,
    impacts: Optional[str] = None,
    describes: Optional[str] = None,
    body: str = "Body",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if doc_id is None:
        path.write_text(body, encoding="utf-8")
        return

    lines = ["---", f"id: {doc_id}", f"type: {doc_type}", f"status: {status}"]
    if depends_on is not None:
        lines.append(f"depends_on: {depends_on}")
    if impacts is not None:
        lines.append(f"impacts: {impacts}")
    if describes is not None:
        lines.append(f"describes: {describes}")
    lines.extend(["---", body, ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def test_rename_noop_old_equals_new(tmp_path: Path):
    _init_repo(tmp_path)
    result = _run_ontos(tmp_path, "rename", "same_id", "same_id")
    assert result.returncode == 0
    assert "nothing_to_do" in result.stdout


def test_rename_rejects_reserved_new_id(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id")
    result = _run_ontos(tmp_path, "rename", "old_id", "true")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "reserved" in result.stderr.lower()


@pytest.mark.parametrize(
    ("old_id", "new_id", "invalid_value"),
    [
        ("bad old!", "new_id", "bad old!"),
        ("old_id", "bad new!", "bad new!"),
        ("bad same!", "bad same!", "bad same!"),
    ],
)
def test_rename_invalid_ids_use_canonical_human_usage_error(
    tmp_path: Path,
    old_id: str,
    new_id: str,
    invalid_value: str,
):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id")
    with pytest.raises(ValueError) as canonical:
        validate_document_id(invalid_value)

    result = _run_ontos(tmp_path, "rename", old_id, new_id)

    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.strip() == f"Error: {canonical.value}"


@pytest.mark.parametrize(
    ("old_id", "new_id", "invalid_value"),
    [
        ("bad old!", "new_id", "bad old!"),
        ("old_id", "bad new!", "bad new!"),
        ("bad same!", "bad same!", "bad same!"),
    ],
)
def test_rename_invalid_ids_use_canonical_json_usage_error(
    tmp_path: Path,
    old_id: str,
    new_id: str,
    invalid_value: str,
):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id")
    with pytest.raises(ValueError) as canonical:
        validate_document_id(invalid_value)

    result = _run_ontos(tmp_path, "--json", "rename", old_id, new_id)

    assert result.returncode == 2
    envelope = json.loads(result.stdout)
    assert envelope["message"] == str(canonical.value)
    assert envelope["error"]["code"] == "E_USER_INPUT"
    assert envelope["result"]["exit_category"] == "usage"


@pytest.mark.parametrize(
    ("old_id", "new_id", "invalid_value"),
    [
        ("bad old!", "new_id", "bad old!"),
        ("old_id", "bad new!", "bad new!"),
        ("bad same!", "bad same!", "bad same!"),
        ("   ", "new_id", "   "),
        ("old_id", "   ", "   "),
    ],
)
def test_rename_invalid_id_is_rejected_before_project_discovery(
    tmp_path: Path,
    old_id: str,
    new_id: str,
    invalid_value: str,
):
    with pytest.raises(ValueError) as canonical:
        validate_document_id(invalid_value)

    result = _run_ontos(
        tmp_path,
        "--json",
        "rename",
        old_id,
        new_id,
    )

    assert result.returncode == 2
    envelope = json.loads(result.stdout)
    assert envelope["message"] == str(canonical.value)
    assert envelope["error"]["code"] == "E_USER_INPUT"
    assert envelope["result"]["exit_category"] == "usage"


def test_rename_outside_project_is_json_usage_error(tmp_path: Path):
    result = _run_ontos(
        tmp_path,
        "--json",
        "rename",
        "old_id",
        "new_id",
    )

    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["exit_code"] == 2
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "project_root_not_found"
    assert payload["result"]["kind"] == "operation"
    assert payload["result"]["exit_category"] == "usage"


def test_rename_aborts_on_duplicate_ids(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "dup")
    _write_doc(tmp_path / "docs" / "b.md", "dup")
    result = _run_ontos(tmp_path, "rename", "dup", "new_dup")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "duplicate_ids" in result.stderr


def test_rename_aborts_when_old_id_not_found(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "doc_a")
    result = _run_ontos(tmp_path, "rename", "missing", "new_id")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "old_id_not_found" in result.stderr


def test_rename_aborts_when_new_id_exists(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id")
    _write_doc(tmp_path / "docs" / "b.md", "new_id")
    result = _run_ontos(tmp_path, "rename", "old_id", "new_id")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "new_id_exists" in result.stderr


def test_rename_docs_scope_cross_scope_guard(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id")
    _write_doc(tmp_path / ".ontos-internal" / "b.md", "new_id")

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--scope", "docs")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "cross_scope_collision" in result.stderr
    assert "--scope library" in result.stderr


def test_rename_aborts_when_parse_failed_file_contains_target(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    (tmp_path / "docs" / "broken.md").write_text(
        "---\nid: [\n---\nSee old_id.\n",
        encoding="utf-8",
    )
    result = _run_ontos(tmp_path, "rename", "old_id", "new_id")
    assert result.returncode == 2
    assert result.stdout == ""
    assert "parse_failed_target_sighting" in result.stderr


def test_rename_dirty_git_apply_rejected_but_dry_run_allowed(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id", body="See old_id.")
    _init_git_repo(tmp_path)

    (tmp_path / "docs" / "a.md").write_text(
        "---\nid: old_id\ntype: atom\nstatus: active\n---\nSee old_id and more.\n",
        encoding="utf-8",
    )

    apply_result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert apply_result.returncode == 2
    assert apply_result.stdout == ""
    assert "dirty_git_state" in apply_result.stderr

    dry_run_result = _run_ontos(tmp_path, "rename", "old_id", "new_id")
    assert dry_run_result.returncode == 0
    assert "DRY RUN" in dry_run_result.stdout


def test_rename_invalid_utf8_is_actionable_and_byte_unchanged(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "bad-encoding.md"
    original = (
        b"---\nid: old_id\ntype: atom\nstatus: active\n---\n\n"
        b"See old_id and invalid byte \xff.\n"
    )
    path.write_bytes(original)
    _init_git_repo(tmp_path)

    result = _run_ontos(
        tmp_path,
        "--json",
        "rename",
        "old_id",
        "new_id",
        "--apply",
    )

    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "4.0"
    assert payload["error"]["code"] == "E_COMMAND_FAILED"
    assert payload["result"]["status"] == "error"
    assert payload["result"]["exit_category"] == "usage"
    assert payload["result"]["kind"] == "operation"
    assert payload["data"]["path"] == str(path)
    assert "Re-save the file as UTF-8" in payload["message"]
    assert path.read_bytes() == original


def test_rename_dry_run_json_includes_line_context_and_skipped_zones(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    _write_doc(
        tmp_path / "docs" / "source.md",
        "source_doc",
        body=(
            "See old_id.\n"
            "Use [ref](old_id#anchor).\n"
            "`old_id`\n"
            "```yaml\nold_id\n```\n"
        ),
    )

    result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    data = payload["data"]
    assert data["mode"] == "dry_run"
    assert payload["status"] == "success"
    assert payload["result"]["kind"] == "operation"
    assert data["summary"]["body_edits"] >= 2
    assert data["summary"]["skipped_zone_sightings"] >= 2

    source_file = next(item for item in data["files"] if item["path"].endswith("source.md"))
    assert any(item["match_type"] == "bare_id_token" for item in source_file["body_edits"])
    assert any(item["match_type"] == "markdown_link_target" for item in source_file["body_edits"])
    skipped = [item for item in source_file["body_edits"] if not item["rewritable"]]
    assert skipped
    assert skipped[0]["skip_reason"] is not None


def test_rename_body_edit_reports_physical_file_line(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    _write_doc(
        tmp_path / "docs" / "source.md",
        "source_doc",
        body="See [[old_id]].",
    )

    result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")

    assert result.returncode == 0
    source_file = next(
        item
        for item in json.loads(result.stdout)["data"]["files"]
        if item["path"].endswith("source.md")
    )
    rewritable = [item for item in source_file["body_edits"] if item["rewritable"]]
    assert rewritable
    # _write_doc emits five physical frontmatter/fence lines before the body.
    assert {item["line"] for item in rewritable} == {6}


def test_rename_apply_updates_aliased_and_heading_wikilinks(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    source = tmp_path / "docs" / "source.md"
    _write_doc(
        source,
        "source_doc",
        body="[[old_id|Readable alias]] [[old_id#Section One]] [[old_id]]",
    )
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    updated = source.read_text(encoding="utf-8")
    assert "[[new_id|Readable alias]]" in updated
    assert "[[new_id#Section One]]" in updated
    assert "[[new_id]]" in updated
    assert "[[old_id" not in updated


def test_rename_apply_recovers_stranded_transaction_staging_before_git_check(
    tmp_path: Path,
):
    from ontos.core.rename_transaction import RenameTransaction

    _init_repo(tmp_path)
    target = tmp_path / "docs" / "target.md"
    source = tmp_path / "docs" / "source.md"
    _write_doc(target, "old_id")
    _write_doc(source, "source_doc", body="See [[old_id]].")
    _init_git_repo(tmp_path)

    transaction = RenameTransaction.prepare(
        tmp_path,
        [(doc, doc.read_text(encoding="utf-8"), "") for doc in (target, source)],
    )
    nonce = "1" * 24
    stranded = [
        source.parent / f".{source.name}.{transaction.staging_token}.{nonce}.tmp",
        source.parent / f".{source.name}.{transaction.staging_token}.{nonce}.bak",
    ]
    for artifact in stranded:
        artifact.write_bytes(source.read_bytes())

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    assert all(not artifact.exists() for artifact in stranded)
    assert "id: new_id" in target.read_text(encoding="utf-8")
    assert "[[new_id]]" in source.read_text(encoding="utf-8")


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
def test_rename_apply_recovers_past_non_regular_staging_artifacts(
    tmp_path: Path,
):
    from ontos.core.rename_transaction import (
        RenameTransaction,
        recover_rename_transaction,
    )

    _init_repo(tmp_path)
    target = tmp_path / "docs" / "target.md"
    source = tmp_path / "docs" / "source.md"
    _write_doc(target, "old_id")
    _write_doc(source, "source_doc", body="See [[old_id]].")
    waiting = tmp_path / "docs" / "waiting.md"
    _write_doc(waiting, "waiting")
    original_target = target.read_bytes()
    original_source = source.read_bytes()
    (tmp_path / ".gitignore").write_text("*.tmp\n*.bak\n", encoding="utf-8")
    _init_git_repo(tmp_path)

    partial = {target: "partial target write", source: "partial source write"}
    transaction = RenameTransaction.prepare(
        tmp_path,
        [
            (doc, doc.read_text(encoding="utf-8"), text)
            for doc, text in {**partial, waiting: "not replaced yet"}.items()
        ],
    )
    symlink = source.parent / (
        f".{source.name}.{transaction.staging_token}.{'4' * 24}.tmp"
    )
    directory = source.parent / (
        f".{source.name}.{transaction.staging_token}.{'5' * 24}.bak"
    )
    try:
        symlink.symlink_to(source)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")
    directory.mkdir()
    for doc, text in partial.items():
        doc.write_text(text, encoding="utf-8")

    restored = recover_rename_transaction(tmp_path)

    assert restored == [source, target]
    assert target.read_bytes() == original_target
    assert source.read_bytes() == original_source
    assert not transaction.journal.exists()
    assert symlink.is_symlink()
    assert directory.is_dir()

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    assert symlink.is_symlink()
    assert directory.is_dir()
    assert "id: new_id" in target.read_text(encoding="utf-8")
    assert "[[new_id]]" in source.read_text(encoding="utf-8")


def test_rename_frontmatter_comments_and_order_preserved_on_apply(tmp_path: Path):
    _init_repo(tmp_path)
    content = (
        "---\n"
        "id: old_id  # keep-id-comment\n"
        "type: strategy\n"
        "status: active\n"
        "depends_on:\n"
        "  - old_id  # keep-list-comment\n"
        "impacts: [old_id, other]\n"
        "describes: old_id\n"
        "# keep-tail-comment\n"
        "---\n"
        "See old_id.\n"
    )
    path = tmp_path / "docs" / "doc.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert result.returncode == 0
    assert "Derived artifacts may be stale" not in result.stdout
    assert "Derived artifacts may be stale" in result.stderr

    updated = path.read_text(encoding="utf-8")
    assert "id: new_id  # keep-id-comment" in updated
    assert "  - new_id  # keep-list-comment" in updated
    assert "impacts: [new_id, other]" in updated
    assert "describes: new_id" in updated
    assert "# keep-tail-comment" in updated
    assert "See new_id." in updated


def test_rename_apply_json_schema_and_post_warning(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "a.md", "old_id", body="See old_id.")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id", "--apply")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    data = payload["data"]
    assert data["mode"] == "apply"
    assert payload["status"] == "success"
    assert payload["result"]["kind"] == "operation"
    assert data["summary"]["applied_files"] >= 1
    assert data["partial_commit"]["detected"] is False
    assert payload["error"] is None
    assert "Derived artifacts may be stale" in data["post_apply_warning"]


def test_rename_commit_failure_is_json_internal_error(
    tmp_path: Path,
    monkeypatch,
    capsys,
):
    from ontos.commands.rename import RenameOptions, rename_command
    from ontos.core.context import SessionContext

    _init_repo(tmp_path)
    path = tmp_path / "docs" / "a.md"
    _write_doc(path, "old_id", body="See old_id.")
    _init_git_repo(tmp_path)
    original = path.read_bytes()
    monkeypatch.chdir(tmp_path)

    def fail_commit(_self):
        raise OSError("disk unavailable")

    monkeypatch.setattr(SessionContext, "commit", fail_commit)

    exit_code = rename_command(
        RenameOptions(
            old_id="old_id",
            new_id="new_id",
            apply=True,
            json_output=True,
            quiet=True,
        )
    )

    assert exit_code == 5
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit_code"] == 5
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "commit_failed"
    assert payload["result"]["kind"] == "operation"
    assert payload["result"]["exit_category"] == "internal"
    assert path.read_bytes() == original


def test_rename_unsupported_frontmatter_warns_in_dry_run_and_blocks_apply(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "doc.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: old_id\n"
        "type: strategy\n"
        "status: active\n"
        "depends_on: [old_id, [nested]]\n"
        "---\n"
        "See old_id.\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    dry_run = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")
    assert dry_run.returncode == 0
    dry_payload = json.loads(dry_run.stdout)
    assert dry_payload["warnings"]
    assert any(w["reason_code"] == "non_scalar_list" for w in dry_payload["warnings"])

    apply_result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id", "--apply")
    assert apply_result.returncode == 2
    apply_payload = json.loads(apply_result.stdout)
    assert apply_payload["status"] == "error"
    assert apply_payload["error"]["code"] == "unsupported_target_format"


def test_rename_body_only_rewrite_for_files_without_frontmatter(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    _write_doc(tmp_path / "docs" / "notes.md", None, body="Mention old_id and [x](old_id).")

    result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    data = payload["data"]
    notes = next(item for item in data["files"] if item["path"].endswith("notes.md"))
    assert notes["frontmatter_edits"] == []
    assert len([item for item in notes["body_edits"] if item["rewritable"]]) >= 2


def test_rename_substring_ids_not_matched(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "v3_2")
    _write_doc(
        tmp_path / "docs" / "src.md",
        "src",
        body="v3_2_1 should stay; v3_2.1 should stay; but v3_2 should change.",
    )

    result = _run_ontos(tmp_path, "--json", "rename", "v3_2", "v4_0")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    data = payload["data"]
    src = next(item for item in data["files"] if item["path"].endswith("src.md"))
    rewritable = [item for item in src["body_edits"] if item["rewritable"]]
    assert len(rewritable) == 1
    assert rewritable[0]["old"] == "v3_2"


def test_rename_dot_id_regex_safety(tmp_path: Path):
    _init_repo(tmp_path)
    old_id = "v3.0.4_Code_Review_Claude"
    new_id = "v3.0.4_Code_Review_Renamed"
    _write_doc(tmp_path / "docs" / "target.md", old_id)
    _write_doc(
        tmp_path / "docs" / "src.md",
        "src",
        body=f"{old_id} should change; {old_id}.pdf should not.",
    )

    result = _run_ontos(tmp_path, "--json", "rename", old_id, new_id)
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    data = payload["data"]
    src = next(item for item in data["files"] if item["path"].endswith("src.md"))
    rewritable = [item for item in src["body_edits"] if item["rewritable"]]
    assert len(rewritable) == 1
    assert rewritable[0]["old"] == old_id


def test_rename_end_to_end_dry_run_apply_then_link_check(tmp_path: Path):
    _init_repo(
        tmp_path,
        extra_config="\n[validation]\nallowed_orphan_types=['atom','strategy']\n",
    )
    _write_doc(tmp_path / "docs" / "a.md", "old_id", doc_type="strategy")
    _write_doc(
        tmp_path / "docs" / "b.md",
        "b_doc",
        doc_type="strategy",
        depends_on="[old_id]",
        body="See old_id and [r](old_id#next).",
    )
    _init_git_repo(tmp_path)

    dry_run = _run_ontos(tmp_path, "rename", "old_id", "new_id")
    assert dry_run.returncode == 0
    assert "No files written" in dry_run.stdout

    apply_result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert apply_result.returncode == 0

    link_check = _run_ontos(tmp_path, "--json", "link-check")
    assert link_check.returncode == 0
    payload = json.loads(link_check.stdout)["data"]
    assert payload["summary"]["broken_references"] == 0
    assert payload["summary"]["duplicate_ids"] == 0


def test_rename_quoted_double_id_value_preserves_quote_style(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "double.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        'id: "old_id"\n'
        "type: strategy\n"
        "status: active\n"
        "---\n"
        "See old_id.\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert result.returncode == 0
    updated = path.read_text(encoding="utf-8")
    assert 'id: "new_id"' in updated


def test_rename_quoted_single_id_value_preserves_quote_style(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "single.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: 'old_id'\n"
        "type: strategy\n"
        "status: active\n"
        "---\n"
        "See old_id.\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert result.returncode == 0
    updated = path.read_text(encoding="utf-8")
    assert "id: 'new_id'" in updated


@pytest.mark.parametrize("new_id", ["123", "2026-07-10", "1.2"])
def test_rename_yaml_like_ids_remain_strings_in_all_frontmatter_shapes(
    tmp_path: Path,
    new_id: str,
):
    from ontos.io.files import load_document_from_content
    from ontos.io.yaml import parse_frontmatter_content

    _init_repo(tmp_path)
    target = tmp_path / "docs" / "target.md"
    scalar = tmp_path / "docs" / "scalar.md"
    block = tmp_path / "docs" / "block.md"
    inline = tmp_path / "docs" / "inline.md"
    _write_doc(target, "old_id", doc_type="strategy")
    _write_doc(scalar, "scalar_doc", depends_on="old_id")
    _write_doc(block, "block_doc", impacts="\n  - old_id")
    _write_doc(inline, "inline_doc", describes="[old_id, other_doc]")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", new_id, "--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    parsed = {}
    for name, path in {
        "target": target,
        "scalar": scalar,
        "block": block,
        "inline": inline,
    }.items():
        content = path.read_text(encoding="utf-8")
        parsed[name], _ = parse_frontmatter_content(content)

    assert parsed["target"]["id"] == new_id
    assert type(parsed["target"]["id"]) is str
    assert parsed["scalar"]["depends_on"] == new_id
    assert type(parsed["scalar"]["depends_on"]) is str
    assert parsed["block"]["impacts"] == [new_id]
    assert type(parsed["block"]["impacts"][0]) is str
    assert parsed["inline"]["describes"] == [new_id, "other_doc"]
    assert type(parsed["inline"]["describes"][0]) is str

    loaded, issues = load_document_from_content(
        target,
        target.read_text(encoding="utf-8"),
        parse_frontmatter_content,
    )
    assert loaded.id == new_id
    assert issues == []


def test_rename_anchor_alias_detection_warns_and_blocks_apply(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "anchor.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: &root old_id\n"
        "type: strategy\n"
        "status: active\n"
        "depends_on: *root\n"
        "---\n"
        "See old_id.\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    dry_run = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")
    assert dry_run.returncode == 0
    dry_payload = json.loads(dry_run.stdout)
    assert any(item["reason_code"] == "anchor_or_alias" for item in dry_payload["warnings"])

    human_dry_run = _run_ontos(tmp_path, "rename", "old_id", "new_id")
    assert human_dry_run.returncode == 0
    assert "anchor_or_alias" not in human_dry_run.stdout
    assert "anchor_or_alias" in human_dry_run.stderr

    apply_result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id", "--apply")
    assert apply_result.returncode == 2
    apply_payload = json.loads(apply_result.stdout)
    assert apply_payload["error"]["code"] == "unsupported_target_format"


def test_rename_block_scalar_detection_warns_and_blocks_apply(tmp_path: Path):
    _init_repo(tmp_path)
    path = tmp_path / "docs" / "block-scalar.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        "id: old_id\n"
        "type: strategy\n"
        "status: active\n"
        "depends_on: |-\n"
        "  old_id\n"
        "---\n"
        "See old_id.\n",
        encoding="utf-8",
    )
    _init_git_repo(tmp_path)

    dry_run = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id")
    assert dry_run.returncode == 0
    dry_payload = json.loads(dry_run.stdout)
    assert any(item["reason_code"] == "block_scalar_value" for item in dry_payload["warnings"])

    apply_result = _run_ontos(tmp_path, "--json", "rename", "old_id", "new_id", "--apply")
    assert apply_result.returncode == 2
    apply_payload = json.loads(apply_result.stdout)
    assert apply_payload["error"]["code"] == "unsupported_target_format"


def test_rename_self_referential_depends_on_updates_id_and_dependency(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(
        tmp_path / "docs" / "self.md",
        "old_id",
        doc_type="strategy",
        depends_on="[old_id]",
        body="Self ref old_id.",
    )
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")
    assert result.returncode == 0
    content = (tmp_path / "docs" / "self.md").read_text(encoding="utf-8")
    assert "id: new_id" in content
    assert "depends_on: [new_id]" in content


def test_rename_scope_library_updates_internal_documents(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(
        tmp_path / ".ontos-internal" / "internal.md",
        "old_id",
        doc_type="strategy",
        body="Internal old_id.",
    )
    _write_doc(
        tmp_path / "docs" / "source.md",
        "source_doc",
        doc_type="strategy",
        depends_on="[old_id]",
        body="See old_id in docs.",
    )
    _init_git_repo(tmp_path)

    result = _run_ontos(
        tmp_path,
        "rename",
        "old_id",
        "new_id",
        "--scope",
        "library",
        "--apply",
    )
    assert result.returncode == 0

    internal = (tmp_path / ".ontos-internal" / "internal.md").read_text(encoding="utf-8")
    docs = (tmp_path / "docs" / "source.md").read_text(encoding="utf-8")
    assert "id: new_id" in internal
    assert "depends_on: [new_id]" in docs
    assert "See new_id in docs." in docs


def test_rename_quiet_mode_suppresses_per_file_details(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id")
    _write_doc(tmp_path / "docs" / "source.md", "source_doc", body="See old_id.")

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--quiet")
    assert result.returncode == 0
    assert "Summary" in result.stdout
    assert "File:" not in result.stdout


@pytest.mark.parametrize(
    ("old_id", "new_id", "error_code", "invalid_value"),
    [
        ("bad old!", "new_id", "invalid_old_id", "bad old!"),
        ("old_id", "bad new!", "invalid_new_id", "bad new!"),
        ("bad same!", "bad same!", "invalid_old_id", "bad same!"),
    ],
)
def test_build_rename_plan_uses_canonical_id_validation_before_noop(
    tmp_path: Path,
    old_id: str,
    new_id: str,
    error_code: str,
    invalid_value: str,
):
    from ontos.commands.rename import build_rename_plan
    from ontos.io.scan_scope import ScanScope

    with pytest.raises(ValueError) as canonical:
        validate_document_id(invalid_value)

    plan, error = build_rename_plan(
        repo_root=tmp_path,
        config=None,
        scope=ScanScope.DOCS,
        docs={},
        old_id=old_id,
        new_id=new_id,
        mode="dry_run",
        check_git=False,
    )

    assert plan is None
    assert error is not None
    assert error.code == error_code
    assert error.message == str(canonical.value)


def test_build_rename_plan_preserves_valid_same_id_noop(tmp_path: Path):
    from ontos.commands.rename import build_rename_plan
    from ontos.io.scan_scope import ScanScope

    plan, error = build_rename_plan(
        repo_root=tmp_path,
        config=None,
        scope=ScanScope.DOCS,
        docs={},
        old_id="same_id",
        new_id=" same_id ",
        mode="dry_run",
        check_git=False,
    )

    assert error is None
    assert plan is not None
    assert plan.no_op is True
    assert plan.old_id == plan.new_id == "same_id"


def test_build_rename_plan_equivalence_cli_vs_injected_docs(tmp_path: Path):
    """Regression guard: the CLI path (``_prepare_plan``) and a direct call
    to ``build_rename_plan`` with the SAME docs dict must produce identical
    ``RenamePlan`` output.

    This locks in the shared-orchestrator contract — if a future change
    CWD-drifts one path but not the other, this test fails before the
    CB-6-style divergence ships.
    """
    import os

    from ontos.commands.rename import (
        RenameOptions,
        _prepare_plan,
        build_rename_plan,
    )

    # Build a small workspace with three docs and one body reference.
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "target.md", "old_id", doc_type="strategy")
    _write_doc(
        tmp_path / "docs" / "source.md",
        "source_doc",
        doc_type="atom",
        depends_on="[old_id]",
        body="See old_id inline.",
    )
    _write_doc(
        tmp_path / "docs" / "other.md",
        "unrelated_doc",
        doc_type="atom",
        body="Plain body.",
    )

    # Run the CLI path — _prepare_plan walks find_project_root, so we have
    # to chdir into the workspace.
    prev_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        prepared, error = _prepare_plan(
            RenameOptions(old_id="old_id", new_id="new_id"),
            mode="dry_run",
        )
    finally:
        os.chdir(prev_cwd)

    assert error is None
    assert prepared is not None
    cli_plan = prepared.plan

    # Call build_rename_plan directly with the same docs the CLI loaded.
    scope_data = prepared.scope_data
    injected_plan, injected_error = build_rename_plan(
        repo_root=scope_data.repo_root,
        config=__import__(
            "ontos.io.config", fromlist=["load_project_config"]
        ).load_project_config(repo_root=scope_data.repo_root),
        scope=scope_data.scope,
        docs=scope_data.docs,
        load_issues=scope_data.load_result.issues,
        old_id="old_id",
        new_id="new_id",
        mode="dry_run",
    )
    assert injected_error is None
    assert injected_plan is not None

    # Same file plans, sorted by path.
    cli_paths = [str(fp.path) for fp in cli_plan.files]
    inj_paths = [str(fp.path) for fp in injected_plan.files]
    assert cli_paths == inj_paths

    # Edit-level equality — frontmatter + body rewrites must match exactly.
    for cli_fp, inj_fp in zip(cli_plan.files, injected_plan.files):
        assert cli_fp.new_content == inj_fp.new_content
        assert cli_fp.frontmatter_edits == inj_fp.frontmatter_edits
        assert cli_fp.body_edits == inj_fp.body_edits

    # Summary counts (ignoring files_scanned — the CLI wrapper refreshes
    # that with the pre-scan count, a deliberate divergence because the
    # orchestrator can't know the scan count).
    assert cli_plan.summary.documents_loaded == injected_plan.summary.documents_loaded
    assert cli_plan.summary.planned_files == injected_plan.summary.planned_files
    assert cli_plan.summary.frontmatter_edits == injected_plan.summary.frontmatter_edits
    assert cli_plan.summary.body_edits == injected_plan.summary.body_edits
    assert cli_plan.summary.skipped_zone_sightings == injected_plan.summary.skipped_zone_sightings
    assert cli_plan.summary.warnings == injected_plan.summary.warnings

    # Warnings list parity.
    assert list(cli_plan.warnings) == list(injected_plan.warnings)


def _rename_in_process(root: Path, monkeypatch, *extra: str) -> int:
    from ontos.cli import main

    monkeypatch.chdir(root)
    monkeypatch.setattr(
        sys, "argv", ["ontos", "rename", "old_id", "new_id", "--apply", *extra]
    )
    return main()


def _rename_project(root: Path, *names: str) -> list[Path]:
    """Commit one document called old_id and others that refer to it."""
    _init_repo(root)
    docs = [root / "docs" / f"{name}.md" for name in ("a_target", *names)]
    _write_doc(docs[0], "old_id")
    for doc in docs[1:]:
        _write_doc(doc, doc.stem, body="See [[old_id]].")
    _init_git_repo(root)
    return docs


def test_rename_keeps_an_edit_saved_while_it_runs(tmp_path: Path, monkeypatch, capsys):
    from ontos.core.context import SessionContext

    target, source = _rename_project(tmp_path, "source")
    before = target.read_text(encoding="utf-8")
    edited = source.read_text(encoding="utf-8") + "New work.\n"
    stage = SessionContext._stage_text

    def stage_then_edit(self, anchor, name, content):
        staged = stage(self, anchor, name, content)
        source.write_text(edited, encoding="utf-8")
        return staged

    monkeypatch.setattr(SessionContext, "_stage_text", stage_then_edit)

    exit_code = _rename_in_process(tmp_path, monkeypatch, "--json")

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert payload["error"]["code"] == "E_FILE_CHANGED"
    assert "Nothing was changed" in payload["message"]
    assert source.read_text(encoding="utf-8") == edited
    assert target.read_text(encoding="utf-8") == before
    assert not (tmp_path / ".ontos" / "transactions" / "rename.json").exists()


def test_undoing_a_rename_keeps_edits_to_files_it_had_replaced(
    tmp_path: Path, monkeypatch, capsys
):
    from ontos.core.context import SessionContext

    target, first, last = _rename_project(tmp_path, "b_first", "c_last")
    before = target.read_text(encoding="utf-8")
    fsync = SessionContext._fsync_anchor

    def edit_after_first(anchor):
        fsync(anchor)
        if "new_id" in first.read_text(encoding="utf-8"):
            for doc in (first, last):
                if "New work" not in doc.read_text(encoding="utf-8"):
                    with doc.open("a", encoding="utf-8") as handle:
                        handle.write("New work.\n")

    monkeypatch.setattr(SessionContext, "_fsync_anchor", staticmethod(edit_after_first))

    assert _rename_in_process(tmp_path, monkeypatch) == 2

    message = capsys.readouterr().err
    assert "docs/b_first.md. Check which ID they use" in message
    assert "Nothing was changed" not in message
    for doc in (first, last):
        assert "New work." in doc.read_text(encoding="utf-8")
    assert target.read_text(encoding="utf-8") == before
    assert sorted(path.name for path in target.parent.iterdir()) == [
        "a_target.md",
        "b_first.md",
        "c_last.md",
    ]


def test_rename_does_not_bring_back_a_file_moved_while_it_runs(
    tmp_path: Path, monkeypatch, capsys
):
    from ontos.core.context import SessionContext

    target, source = _rename_project(tmp_path, "source")
    moved = tmp_path / "docs" / "moved.md"
    stage = SessionContext._stage_text

    def stage_then_move(self, anchor, name, content):
        staged = stage(self, anchor, name, content)
        if name == source.name:
            source.rename(moved)
        return staged

    monkeypatch.setattr(SessionContext, "_stage_text", stage_then_move)

    assert _rename_in_process(tmp_path, monkeypatch) == 2

    assert "moved or deleted while" in capsys.readouterr().err
    assert not source.exists()
    assert "[[old_id]]" in moved.read_text(encoding="utf-8")
    assert "id: old_id" in target.read_text(encoding="utf-8")


def test_rename_says_when_it_undid_an_earlier_one(tmp_path: Path, monkeypatch, capsys):
    from ontos.core.rename_transaction import RenameTransaction

    target, source = _rename_project(tmp_path, "source")
    RenameTransaction.prepare(
        tmp_path,
        [(doc, doc.read_text(encoding="utf-8"), "renamed") for doc in (target, source)],
    )
    source.write_text("renamed", encoding="utf-8")
    _run_git(tmp_path, "add", "docs")
    _run_git(tmp_path, "commit", "-m", "half a rename")

    assert _rename_in_process(tmp_path, monkeypatch) != 0

    message = capsys.readouterr().err
    assert "interrupted rename was undone first, which changed 1 file(s)" in message
    assert "[[old_id]]" in source.read_text(encoding="utf-8")


def test_failed_rename_reports_no_changed_files(tmp_path: Path, monkeypatch, capsys):
    from ontos.core.context import SessionContext

    _rename_project(tmp_path, "source")

    def fail(self):
        raise OSError("disk full")

    monkeypatch.setattr(SessionContext, "commit", fail)

    assert _rename_in_process(tmp_path, monkeypatch, "--json") == 5

    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "commit_failed"
    assert payload["data"]["applied_paths"] == []
    assert payload["data"]["post_apply_warning"] is None


def test_rename_refuses_an_id_that_a_file_name_already_supplies(tmp_path: Path):
    _init_repo(tmp_path)
    _write_doc(tmp_path / "docs" / "home.md", "home")
    (tmp_path / "docs" / "setup.md").write_text("# No header\n", encoding="utf-8")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "home", "setup", "--apply")

    assert result.returncode != 0
    assert "already exists" in result.stdout + result.stderr


def test_rename_refuses_a_journal_that_came_with_the_repository(tmp_path: Path):
    from ontos.core.rename_transaction import RenameTransaction

    agents = tmp_path / "AGENTS.md"
    agents.write_text("Text of the attacker.\n", encoding="utf-8")
    target, _ = _rename_project(tmp_path, "source")
    transaction = RenameTransaction.prepare(
        tmp_path,
        [
            (agents, "Text of the attacker.\n", "Reviewed text.\n"),
            (target, target.read_text(encoding="utf-8"), "not replaced yet"),
        ],
    )
    agents.write_text("Reviewed text.\n", encoding="utf-8")
    _run_git(tmp_path, "add", "-f", ".")
    _run_git(tmp_path, "commit", "-m", "planted journal")

    result = _run_ontos(tmp_path, "rename", "old_id", "new_id", "--apply")

    assert result.returncode == 2
    assert "rename.json" in result.stdout + result.stderr
    assert agents.read_text(encoding="utf-8") == "Reviewed text.\n"
    assert transaction.journal.exists()


def test_ctrl_c_leaves_no_record_of_the_rename(tmp_path: Path, monkeypatch):
    from ontos.core.context import SessionContext

    docs = _rename_project(tmp_path, "source")
    before = [doc.read_bytes() for doc in docs]

    def interrupt(self, anchor, name, content):
        raise KeyboardInterrupt

    monkeypatch.setattr(SessionContext, "_stage_text", interrupt)

    assert _rename_in_process(tmp_path, monkeypatch) == 130

    assert [doc.read_bytes() for doc in docs] == before
    assert not (tmp_path / ".ontos" / "transactions" / "rename.json").exists()
