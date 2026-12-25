"""Parity tests for scaffold command."""
import json
import sys

import subprocess
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


def _init_scaffold_workspace(root: Path) -> None:
    (root / ".ontos.toml").write_text(
        "[ontos]\nversion = '5.0.0'\n",
        encoding="utf-8",
    )
    (root / "docs").mkdir()


def test_scaffold_dry_run_parity(tmp_path):
    """Dry-run output matches legacy format."""
    # Create test file without frontmatter
    test_file = tmp_path / "test.md"
    test_file.write_text("# Test\n\nContent here.")

    # Run native command
    result = subprocess.run(
        [sys.executable, "-m", "ontos.cli", "scaffold", str(test_file), "--dry-run"],
        capture_output=True,
        text=True,
        env=os.environ.copy()
    )

    assert result.returncode == 0
    assert result.returncode == 0
    # Legacy format check
    assert "id: test" in result.stdout
    assert "status: scaffold" in result.stdout


def test_scaffold_tolerates_duplicate_ids(tmp_path):
    """OBS-03: Scaffold should continue despite duplicate IDs."""
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    (docs_dir / "a.md").write_text("---\nid: collision\ntype: atom\n---\n")
    (docs_dir / "b.md").write_text("---\nid: collision\ntype: atom\n---\n")
    (docs_dir / "untagged.md").write_text("# No frontmatter\nJust content")

    # scaffold should still find untagged.md despite the duplicate collision
    from ontos.commands.scaffold import find_untagged_files
    untagged = find_untagged_files(paths=[docs_dir], root=tmp_path)
    
    assert any("untagged.md" in str(p) for p in untagged)


def test_scaffold_missing_user_path_returns_usage(tmp_path: Path) -> None:
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    _init_scaffold_workspace(tmp_path)
    options = ScaffoldOptions(
        paths=[Path("missing.md")],
        repo_root=tmp_path,
        quiet=True,
    )

    exit_code, message = _run_scaffold_command(options)

    assert exit_code == 2
    assert message == "Scaffold discovery failed"
    assert len(options.runtime_failures) == 1
    assert "missing.md" in options.runtime_failures[0]


def test_scaffold_parse_failure_returns_usage(tmp_path: Path) -> None:
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    _init_scaffold_workspace(tmp_path)
    invalid = tmp_path / "docs" / "invalid.md"
    invalid.write_bytes(b"---\nid: \xff\n---\n")
    options = ScaffoldOptions(
        paths=[invalid],
        repo_root=tmp_path,
        quiet=True,
    )

    exit_code, _ = _run_scaffold_command(options)

    assert exit_code == 2
    assert options.runtime_failures


def test_scaffold_discovery_io_failure_returns_internal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    _init_scaffold_workspace(tmp_path)
    document = tmp_path / "docs" / "doc.md"
    document.write_text("# Document\n", encoding="utf-8")

    def unreadable(_path):
        raise OSError("disk read failed")

    monkeypatch.setattr("ontos.commands.scaffold.read_utf8_for_mutation", unreadable)
    options = ScaffoldOptions(
        paths=[document],
        repo_root=tmp_path,
        quiet=True,
    )

    exit_code, _ = _run_scaffold_command(options)

    assert exit_code == 5
    assert options.runtime_failures
    assert "disk read failed" in options.runtime_failures[0]


def test_scaffold_usage_json_has_one_error_envelope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ontos.cli import _cmd_scaffold

    _init_scaffold_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        paths=[Path("missing.md")],
        apply=False,
        dry_run=True,
        quiet=False,
        json=True,
        scope=None,
    )

    exit_code = _cmd_scaffold(args)

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out.count("\n") == 1
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["status"] == "error"
    assert payload["exit_code"] == 2
    assert payload["error"]["code"] == "E_USER_INPUT"
    assert payload["result"]["exit_category"] == "usage"


def test_scaffold_commit_failure_json_is_internal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ontos.cli import _cmd_scaffold
    from ontos.core.context import SessionContext

    _init_scaffold_workspace(tmp_path)
    document = tmp_path / "docs" / "doc.md"
    document.write_text("# Document\n", encoding="utf-8")
    original = document.read_bytes()
    monkeypatch.chdir(tmp_path)

    def fail_commit(_self) -> None:
        raise OSError("disk unavailable")

    monkeypatch.setattr(SessionContext, "commit", fail_commit)
    args = SimpleNamespace(
        paths=[document],
        apply=True,
        dry_run=False,
        quiet=False,
        json=True,
        scope=None,
    )

    exit_code = _cmd_scaffold(args)

    captured = capsys.readouterr()
    assert exit_code == 5
    assert captured.out.count("\n") == 1
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["status"] == "error"
    assert payload["exit_code"] == 5
    assert payload["error"]["code"] == "E_COMMAND_FAILED"
    assert payload["result"]["exit_category"] == "internal"
    assert "commit: disk unavailable" in payload["data"]["failures"]
    assert document.read_bytes() == original


def test_one_broken_file_does_not_stop_the_others(tmp_path: Path) -> None:
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    (docs / "broken.md").write_text("---\ntitle: Setup: part 2\n---\n", encoding="utf-8")
    (docs / "good.md").write_text("# Good\n", encoding="utf-8")
    (docs / "README.md").write_text("# Read me\n", encoding="utf-8")
    options = ScaffoldOptions(
        repo_root=tmp_path, apply=True, dry_run=False, quiet=True
    )

    exit_code, _ = _run_scaffold_command(options)

    assert exit_code == 2
    assert [text for text in options.runtime_failures if "broken.md" in text]
    assert "id: good" in (docs / "good.md").read_text(encoding="utf-8")
    assert (docs / "broken.md").read_text(encoding="utf-8").startswith("---\ntitle: Setup")
    # The loader leaves README files out unless they declare an ID.
    assert (docs / "README.md").read_text(encoding="utf-8") == "# Read me\n"


def _scaffold(root: Path, *paths: Path, apply: bool = True):
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    options = ScaffoldOptions(
        paths=list(paths) or None, repo_root=root, apply=apply, dry_run=not apply
    )
    exit_code, _ = _run_scaffold_command(options)
    return exit_code, options


def test_editor_leftovers_in_a_named_folder_are_skipped(tmp_path: Path) -> None:
    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    leftover = docs / ".#note.md"
    leftover.write_text("# Lock file\n", encoding="utf-8")
    (docs / "note.md").write_text("# Note\n", encoding="utf-8")

    _, options = _scaffold(tmp_path, docs)

    assert options.changed == [(docs / "note.md").resolve()]
    assert leftover.read_text(encoding="utf-8") == "# Lock file\n"


def test_nothing_is_reported_as_done_when_the_write_fails(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from ontos.core.context import SessionContext

    _init_scaffold_workspace(tmp_path)
    (tmp_path / "docs" / "note.md").write_text("# Note\n", encoding="utf-8")

    def fail(_self) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(SessionContext, "commit", fail)
    exit_code, options = _scaffold(tmp_path)

    captured = "".join(capsys.readouterr())
    assert exit_code == 5
    assert options.changed == []
    assert "Scaffolded: " not in captured
    assert "disk full" in captured


def test_scaffold_keeps_the_id_that_other_documents_already_use(tmp_path: Path) -> None:
    from ontos.io.files import load_documents, scan_documents
    from ontos.io.yaml import parse_frontmatter_content

    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    for name in ("setup.md", "api/index.md", "guides/index.md", "getting-started.md"):
        path = docs / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"# {name}\n", encoding="utf-8")
    (docs / "uses.md").write_text(
        "---\nid: uses\ntype: atom\ndepends_on: [setup, api_index]\n---\n",
        encoding="utf-8",
    )
    # This one already has the ID that getting-started.md would get.
    (docs / "taken.md").write_text(
        "---\nid: getting_started\ntype: atom\n---\n", encoding="utf-8"
    )

    def ids():
        loaded = load_documents(scan_documents([docs]), parse_frontmatter_content)
        assert not loaded.duplicate_ids
        return {
            doc.filepath.relative_to(docs.resolve()).as_posix(): doc_id
            for doc_id, doc in loaded.documents.items()
        }

    before = ids()
    assert _scaffold(tmp_path)[0] == 0
    after = ids()

    assert before["getting-started.md"] == "getting-started"
    assert after.pop("getting-started.md") == "docs_getting_started"
    del before["getting-started.md"]
    assert after == before
    assert after["api/index.md"] == "api_index"


def test_scaffolding_one_of_several_files_keeps_its_id(tmp_path: Path) -> None:
    _init_scaffold_workspace(tmp_path)
    for folder in ("api", "guides"):
        path = tmp_path / "docs" / folder / "index.md"
        path.parent.mkdir()
        path.write_text(f"# {folder}\n", encoding="utf-8")
    api = tmp_path / "docs" / "api" / "index.md"

    assert _scaffold(tmp_path, api)[0] == 0

    # Both were known by their folder; "index" would break links to api_index.
    assert "id: api_index\n" in api.read_text(encoding="utf-8")


def test_scaffold_leaves_instruction_files_alone(tmp_path: Path) -> None:
    _init_scaffold_workspace(tmp_path)
    for name in ("AGENTS.md", "CLAUDE.md"):
        (tmp_path / "docs" / name).write_text("# Rules\n", encoding="utf-8")

    _, options = _scaffold(tmp_path, tmp_path / "docs")

    assert options.changed == []
    for name in ("AGENTS.md", "CLAUDE.md"):
        assert (tmp_path / "docs" / name).read_text(encoding="utf-8") == "# Rules\n"


@pytest.mark.parametrize("header", ["", "---\nid: internal_index\ntype: atom\n---\n"])
def test_scaffold_keeps_the_id_that_the_map_shows(tmp_path: Path, header: str) -> None:
    """A file outside the default scope must not change IDs that are in use."""
    _init_scaffold_workspace(tmp_path)
    internal = tmp_path / ".ontos-internal" / "index.md"
    internal.parent.mkdir()
    internal.write_text(f"{header}# Internal\n", encoding="utf-8")
    index = tmp_path / "docs" / "index.md"
    index.write_text("# Home\n", encoding="utf-8")

    assert _scaffold(tmp_path, index)[0] == 0

    assert "id: index\n" in index.read_text(encoding="utf-8")


def test_scaffold_never_takes_an_id_from_a_header_in_another_scope(
    tmp_path: Path,
) -> None:
    _init_scaffold_workspace(tmp_path)
    internal = tmp_path / ".ontos-internal" / "guide.md"
    internal.parent.mkdir()
    internal.write_text("---\nid: guide\ntype: atom\n---\n", encoding="utf-8")
    guide = tmp_path / "docs" / "guide.md"
    guide.write_text("# Guide\n", encoding="utf-8")

    assert _scaffold(tmp_path, guide)[0] == 0

    assert "id: docs_guide\n" in guide.read_text(encoding="utf-8")
