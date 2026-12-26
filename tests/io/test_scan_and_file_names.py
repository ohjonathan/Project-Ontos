"""Which files are scanned, and which file or ID a name stands for."""

import os
from pathlib import Path

import pytest

from ontos.core.config import default_config
from ontos.core.graph import build_graph
from ontos.io.files import load_documents, scan_documents
from ontos.io.scan_scope import ScanScope, collect_scoped_documents
from ontos.io.yaml import parse_frontmatter_content
from tests.commands.test_rename import _init_git_repo, _init_repo, _run_ontos, _write_doc
from tests.core import test_link_diagnostics as links
from tests.io.test_scan_skip_patterns import DEFAULT_SKIPS, _touch
from tests.mcp_helpers import build_cache, create_workspace, write_file


def test_rename_leaves_an_archived_file_alone_when_a_link_names_it(tmp_path):
    _init_repo(tmp_path)
    archived = tmp_path / "docs" / "archive" / "logs" / "old.md"
    _write_doc(tmp_path / "docs" / "guide.md", "live")
    _write_doc(archived, "old", depends_on="[live]")
    (tmp_path / "docs" / "latest.md").symlink_to("archive/logs/old.md")
    _init_git_repo(tmp_path)
    before = archived.read_bytes()

    result = _run_ontos(tmp_path, "rename", "live", "revised", "--apply")

    assert result.returncode == 0, result.stderr
    assert archived.read_bytes() == before


def test_a_scan_folder_may_be_a_link_into_a_skipped_folder(tmp_path):
    _touch(tmp_path, "releases/v2/keep.md")
    _touch(tmp_path, "releases/v2/archive/old.md")
    (tmp_path / "releases/v2/latest.md").symlink_to("archive/old.md")
    (tmp_path / "current").symlink_to("releases/v2", target_is_directory=True)

    found = scan_documents(
        [tmp_path / "current"], [*DEFAULT_SKIPS, "releases/*"], workspace_root=tmp_path
    )

    assert [p.name for p in found] == ["keep.md"]


@pytest.mark.parametrize("pattern", ["*draft*", "*/draft*", "*/drafts/*", "**/drafts/**"])
@pytest.mark.parametrize("checkout", ["work", "drafts/work"])
def test_only_folders_inside_the_project_are_matched(tmp_path, checkout, pattern):
    project = tmp_path / checkout
    _touch(project, "docs/keep.md")
    _touch(project, "docs/drafts/d.md")
    _touch(project, "docs/team/drafts/deep/e.md")
    _touch(project, "drafts/f.md")

    found = scan_documents(
        [project / "docs", project / "drafts"], [pattern], workspace_root=project
    )

    assert [p.name for p in found] == ["keep.md"]


def test_a_named_folder_is_read_whatever_the_pattern_style(tmp_path):
    _touch(tmp_path, "docs/drafts/d.md")

    for pattern in ("*drafts*", "*/drafts/*", "drafts/*"):
        found = collect_scoped_documents(
            tmp_path,
            default_config(),
            ScanScope.DOCS,
            base_skip_patterns=[pattern],
            explicit_dirs=[tmp_path / "docs" / "drafts"],
        )
        assert [p.name for p in found] == ["d.md"], pattern


def test_a_warning_names_the_id_that_the_document_got(tmp_path):
    for folder, status in (("api", "bogus"), ("guides", "active")):
        path = tmp_path / folder / "index.md"
        path.parent.mkdir()
        path.write_text(f"---\ntype: atom\nstatus: {status}\n---\n", encoding="utf-8")

    result = load_documents(sorted(tmp_path.rglob("*.md")), parse_frontmatter_content)

    (issue,) = result.issues
    assert issue.code == "invalid_enum"
    assert result.documents[issue.doc_id].filepath == issue.path


def test_an_ambiguous_file_name_lists_the_files(tmp_path):
    links._init_project(tmp_path)
    links._write_doc(tmp_path / "docs/reader.md", "reader", depends_on="[Makefile]")
    (tmp_path / "Makefile").write_text("a:\n", encoding="utf-8")
    (tmp_path / "docs/Makefile").write_text("b:\n", encoding="utf-8")

    result = links._run(tmp_path, ScanScope.DOCS)

    (finding,) = result.broken_references
    assert [s.candidate for s in finding.suggestions] == ["./Makefile", "./docs/Makefile"]


def test_an_id_in_the_other_scope_wins_over_a_file_name(tmp_path):
    links._init_project(tmp_path)
    links._write_doc(tmp_path / "docs/reader.md", "reader", depends_on="[Makefile]")
    links._write_doc(tmp_path / ".ontos-internal/code.md", "Makefile")
    (tmp_path / "Makefile").write_text("a:\n", encoding="utf-8")

    result = links._run(tmp_path, ScanScope.DOCS)

    assert result.exit_code == 0
    assert [item.value for item in result.external_references] == ["Makefile"]


def test_a_bare_file_name_must_have_the_same_case(tmp_path):
    (tmp_path / "LICENSE").write_text("x", encoding="utf-8")
    write_file(tmp_path / "docs/a.md", "---\nid: a\ndepends_on: [license]\n---\n")
    docs = load_documents([tmp_path / "docs/a.md"], parse_frontmatter_content).documents

    _, errors = build_graph(docs, workspace_root=tmp_path)

    assert [error.error_type.value for error in errors] == ["broken_link"]


def test_cache_notices_a_file_dependency_that_comes_or_goes(tmp_path):
    root = create_workspace(tmp_path)
    write_file(
        root / "docs/build.md",
        "---\nid: build\ntype: atom\nstatus: active\ndepends_on: [pyproject.toml]\n---\n",
    )
    cache = build_cache(root)

    def broken():
        errors = cache.get_fresh_snapshot().validation_result.errors
        return any("'pyproject.toml'" in error.message for error in errors)

    assert broken()
    (root / "docs/pyproject.toml").write_text("", encoding="utf-8")
    assert not broken()
    (root / "docs/pyproject.toml").unlink()
    assert broken()
