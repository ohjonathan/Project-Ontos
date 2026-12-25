
import json

import pytest
import sys
from pathlib import Path
from ontos.core.instruction_protocol import INSTRUCTION_BLOCK
from ontos.commands.map import (
    _format_critical_path,
    map_command,
    MapOptions,
    GenerateMapOptions,
    generate_context_map,
)

def test_map_sync_agents_updates_the_ontos_block(tmp_path, monkeypatch):
    """--sync-agents replaces an outdated block and nothing else."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'test'\n")
    (tmp_path / ".git").mkdir()
    agents_path = tmp_path / "AGENTS.md"
    agents_path.write_text(
        "Mine.\n\n<!-- ontos:start - Ontos rewrites this block. -->\nold\n"
        "<!-- ontos:end -->\n\nAlso mine.\n"
    )

    map_command(MapOptions(sync_agents=True))

    assert agents_path.read_text(encoding="utf-8") == (
        f"Mine.\n\n{INSTRUCTION_BLOCK}\n\nAlso mine.\n"
    )


def test_map_sync_agents_never_overwrites_user_managed_file(tmp_path, monkeypatch):
    """(#173) --sync-agents must skip an AGENTS.md Ontos did not generate."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'test'\n")
    (tmp_path / ".ontos-internal").mkdir()
    (tmp_path / ".git").mkdir()

    agents_path = tmp_path / "AGENTS.md"
    hand_authored = "# My own agent instructions\n\nPrecious content.\n"
    agents_path.write_text(hand_authored)

    map_command(MapOptions(sync_agents=True))

    assert agents_path.read_text() == hand_authored
    assert not (tmp_path / "AGENTS.md.bak").exists()


def test_map_vocabulary_check_uses_authoritative_source(tmp_path, monkeypatch):
    """VUL-06: Vocabulary check should use Common_Concepts.md, not self-reference."""
    # Set up minimal project structure
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    # Create a doc with a concept NOT in Common_Concepts.md
    (docs_dir / "test.md").write_text(
        "---\nid: test_doc\ntype: atom\nconcepts: [auth, totally_unknown_concept]\n---\nBody"
    )

    # Create Common_Concepts.md with only 'auth'
    ref_dir = tmp_path / ".ontos-internal" / "reference"
    ref_dir.mkdir(parents=True)
    (ref_dir / "Common_Concepts.md").write_text(
        "---\nid: common_concepts\ntype: atom\n---\n"
        "# Common Concepts\n\n"
        "| Concept | Covers |\n|:---|:---|\n| `auth` | Authentication |\n"
    )

    # _load_known_concepts should return {'auth'}
    from ontos.commands.map import _load_known_concepts
    concepts = _load_known_concepts(tmp_path)
    assert concepts == {"auth"}


def test_map_vocabulary_loader_tolerates_invalid_utf8(tmp_path):
    reference = tmp_path / ".ontos-internal" / "reference"
    reference.mkdir(parents=True)
    (reference / "Common_Concepts.md").write_bytes(b"\xff\xfe")

    from ontos.commands.map import _load_known_concepts

    assert _load_known_concepts(tmp_path) == set()


def test_map_sync_agents_no_create_if_missing(tmp_path, monkeypatch):
    """When --sync-agents is set but AGENTS.md doesn't exist, don't create it."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'test'\n")
    (tmp_path / ".ontos-internal").mkdir()

    agents_path = tmp_path / "AGENTS.md"
    assert not agents_path.exists()

    map_command(MapOptions(sync_agents=True))

    # AGENTS.md should NOT be created
    assert not agents_path.exists()


def test_tiered_context_map_has_tier_markers(tmp_path, monkeypatch):
    """Context map includes Tier 1, 2, 3 section markers."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'test'\n")
    (tmp_path / ".ontos-internal").mkdir()

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "## Tier 1: Essential Context" in content
    assert "## Tier 2: Document Index" in content
    assert "## Tier 3: Full Graph Details" in content


def test_tier1_contains_project_summary(tmp_path, monkeypatch):
    """Tier 1 includes project summary section."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'TestProject'\n")
    (tmp_path / ".ontos-internal").mkdir()

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "### Project Summary" in content
    assert "TestProject" in content or "Doc Count" in content


def test_tier1_key_documents_format(tmp_path, monkeypatch):
    """Key Documents lists top dependents with rel path format."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'TestProject'\n")
    (tmp_path / ".ontos-internal").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    (docs_dir / "b.md").write_text("---\nid: b\ntype: atom\nstatus: active\n---\n")
    (docs_dir / "a.md").write_text("---\nid: a\ntype: atom\nstatus: active\ndepends_on: [b]\n---\n")
    (docs_dir / "c.md").write_text("---\nid: c\ntype: atom\nstatus: active\ndepends_on: [b]\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "### Key Documents" in content
    assert "- `b` (2 dependents) — docs/b.md" in content


def test_tier1_key_documents_omitted_when_empty(tmp_path, monkeypatch):
    """Key Documents section omitted when no dependents exist."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'TestProject'\n")
    (tmp_path / ".ontos-internal").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()

    (docs_dir / "solo.md").write_text("---\nid: solo\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "### Key Documents" not in content


def test_critical_paths_user_mode_excludes_ontos_internal(tmp_path, monkeypatch):
    """User mode should not expose .ontos-internal strategy path."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'TestProject'\n")
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "### Critical Paths" in content
    assert ".ontos-internal/strategy/" not in content


def test_critical_paths_contributor_mode_includes_strategy(tmp_path, monkeypatch):
    """Contributor mode should include .ontos-internal strategy path."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[project]\nname = 'TestProject'\n")
    (tmp_path / ".ontos-internal" / "strategy").mkdir(parents=True)
    (tmp_path / ".ontos-internal" / "reference").mkdir(parents=True)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert ".ontos-internal/strategy/" in content
    assert ".ontos-internal/reference/" in content


def test_critical_paths_uses_custom_logs_dir(tmp_path, monkeypatch):
    """Critical Paths should reflect custom logs_dir from config."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[project]\nname = 'TestProject'\n[paths]\nlogs_dir = 'custom/logs'\n"
    )
    (tmp_path / "custom" / "logs").mkdir(parents=True)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "custom/logs/" in content


def test_critical_paths_missing_annotation(tmp_path, monkeypatch):
    """Missing paths should be annotated as (missing)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[project]\nname = 'TestProject'\n[paths]\nlogs_dir = 'custom/logs'\n"
    )
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    logs_line = next(
        line for line in content.splitlines() if line.startswith("- **Logs:**")
    )
    assert "custom/logs/" in logs_line
    assert logs_line.endswith("(missing)")


def test_critical_paths_sanitizes_backticks(tmp_path, monkeypatch):
    """Backticks in config paths should be sanitized."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[project]\nname = 'TestProject'\n[paths]\ndocs_dir = 'docs`evil'\n"
    )
    docs_dir = tmp_path / "docs`evil"
    docs_dir.mkdir()
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    docs_root_line = next(
        line for line in content.splitlines() if line.startswith("- **Docs Root:**")
    )
    assert "docs`evil" not in docs_root_line
    assert "docs'evil/" in docs_root_line


def test_critical_paths_uses_custom_docs_dir(tmp_path, monkeypatch):
    """Docs root should reflect custom docs_dir from config."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[project]\nname = 'TestProject'\n[paths]\ndocs_dir = 'custom/docs'\n"
    )
    docs_dir = tmp_path / "custom" / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "doc.md").write_text("---\nid: doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions())

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "custom/docs/" in content


def test_critical_paths_rejects_absolute_path(tmp_path):
    """Absolute paths should be marked invalid."""
    root_path = tmp_path.resolve()
    assert _format_critical_path("/etc", root_path) == "`(invalid path)`"


def test_critical_paths_rejects_traversal_path(tmp_path):
    """Traversal paths should be marked invalid."""
    root_path = tmp_path.resolve()
    assert _format_critical_path("../escape", root_path) == "`(invalid path)`"


def test_critical_paths_unset_values(tmp_path):
    """Unset paths should be marked as (unset)."""
    root_path = tmp_path.resolve()
    assert _format_critical_path(None, root_path) == "`(unset)`"
    assert _format_critical_path("", root_path) == "`(unset)`"
    assert _format_critical_path("   ", root_path) == "`(unset)`"


def test_critical_paths_root_path_none():
    """Without root_path, formatting should still be safe."""
    assert _format_critical_path("docs", None) == "`docs/`"


def test_map_and_activate_write_what_loaded_and_list_the_rest(
    tmp_path, monkeypatch, capsys
):
    from ontos.commands.activate import run_activation

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").touch()
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("---\nid: same_id\ntype: atom\nstatus: active\n---\n")
    (docs / "b.md").write_text("---\nid: same_id\ntype: atom\nstatus: active\n---\n")
    (docs / "c.md").write_text("---\ntitle: Setup: part 2\n---\n")
    map_path = tmp_path / "Ontos_Context_Map.md"

    assert map_command(MapOptions(json_output=True, quiet=True)) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload["result"]["status"] == "incomplete"
    assert payload["data"]["documents"] == 1
    assert payload["data"]["errors"] == 2
    written = map_path.read_text(encoding="utf-8")
    assert "- `docs/b.md`: its ID 'same_id' is already used by docs/a.md\n" in written
    assert "- `docs/c.md`: Invalid YAML frontmatter: " in written
    assert "unicode string" not in written
    assert str(tmp_path) not in written

    exit_code, activation = run_activation(None, write_map=True)

    assert exit_code == 0
    assert [item["path"] for item in activation["skipped_files"]] == [
        "docs/b.md",
        "docs/c.md",
    ]
    assert map_path.read_text(encoding="utf-8") == written


def test_map_json_outside_project_is_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    exit_code = map_command(MapOptions(json_output=True))

    assert exit_code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit_code"] == 2
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "E_WORKSPACE_NOT_FOUND"
    assert payload["result"]["kind"] == "diagnostic"
    assert payload["result"]["exit_category"] == "usage"


def test_map_json_config_failure_is_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")

    def fail_config(*_args, **_kwargs):
        raise ValueError("bad config")

    monkeypatch.setattr("ontos.io.config.load_project_config", fail_config)

    exit_code = map_command(MapOptions(json_output=True))

    assert exit_code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit_code"] == 2
    assert payload["error"]["code"] == "E_CONFIG_ERROR"
    assert payload["result"]["exit_category"] == "usage"


def test_map_json_fatal_load_is_incomplete_findings(tmp_path, monkeypatch):
    from ontos.io.files import DocumentLoadIssue, DocumentLoadResult

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    issue = DocumentLoadIssue(
        code="parse_error",
        path=tmp_path / "docs" / "broken.md",
        message="invalid frontmatter",
        severity="error",
        blocking=True,
    )
    monkeypatch.setattr(
        "ontos.io.files.load_documents",
        lambda *_args, **_kwargs: DocumentLoadResult(
            documents={},
            issues=[issue],
            duplicate_ids={},
        ),
    )
    emitted = []
    monkeypatch.setattr(
        "ontos.commands.map.emit_command_success",
        lambda **kwargs: emitted.append(kwargs),
    )

    exit_code = map_command(MapOptions(json_output=True, quiet=True))

    assert exit_code == 1
    assert len(emitted) == 1
    assert emitted[0]["exit_code"] == 1
    assert emitted[0]["result_status"] == "incomplete"
    assert emitted[0]["result_kind"] == "diagnostic"
    assert emitted[0]["diagnostic_counts"]["load_issues"] == 1


def test_map_default_scope_excludes_internal_docs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / ".ontos-internal").mkdir()
    (tmp_path / "docs" / "doc.md").write_text("---\nid: docs_doc\ntype: atom\nstatus: active\n---\n")
    (tmp_path / ".ontos-internal" / "internal.md").write_text("---\nid: internal_doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions(quiet=True))

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "docs_doc" in content
    assert "internal_doc" not in content


def test_map_library_scope_includes_internal_docs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / ".ontos-internal").mkdir()
    (tmp_path / "docs" / "doc.md").write_text("---\nid: docs_doc\ntype: atom\nstatus: active\n---\n")
    (tmp_path / ".ontos-internal" / "internal.md").write_text("---\nid: internal_doc\ntype: atom\nstatus: active\n---\n")

    map_command(MapOptions(quiet=True, scope="library"))

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    assert "docs_doc" in content
    assert "internal_doc" in content


# --- #136: generator provenance in the map header ---

def test_generate_header_renders_installed_version_and_metadata():
    """Header must report the installed package version, not a config string."""
    from ontos import __version__
    from ontos.commands.map import _generate_header

    header = _generate_header({"project_name": "Demo", "scope": "docs"}, document_count=7)

    assert f"> Auto-generated by Ontos {__version__}" in header
    assert f"generator_version: {__version__}" in header
    assert "scope: docs" in header
    assert "documents_loaded: 7" in header
    # Map schema version is independent of the package version.
    assert "ontos_map_version: 2" in header


def test_map_command_writes_generator_metadata(tmp_path, monkeypatch):
    """End-to-end: generated map frontmatter carries provenance fields."""
    from ontos import __version__
    from ontos.io.yaml import parse_frontmatter_content

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "doc.md").write_text(
        "---\nid: docs_doc\ntype: atom\nstatus: active\n---\n"
    )

    map_command(MapOptions(quiet=True))

    content = (tmp_path / "Ontos_Context_Map.md").read_text()
    frontmatter, _ = parse_frontmatter_content(content)
    assert str(frontmatter["generator_version"]) == __version__
    assert frontmatter["scope"] == "docs"
    assert frontmatter["documents_loaded"] == 1
    assert frontmatter["ontos_map_version"] == 2
    # The config-format version ("3.0") must not be displayed as the product.
    assert "Auto-generated by Ontos 3.0" not in content
    assert f"Auto-generated by Ontos {__version__}" in content


def test_map_custom_output_is_excluded_from_its_own_scan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[ontos]\nversion = '3.0'\n",
        encoding="utf-8",
    )
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "doc.md").write_text(
        "---\nid: docs_doc\ntype: atom\nstatus: active\n---\n",
        encoding="utf-8",
    )
    custom_output = docs / "custom-map.md"
    custom_output.write_text(
        "---\nid: stale_generated_map\ntype: strategy\nstatus: complete\n---\n",
        encoding="utf-8",
    )

    exit_code = map_command(MapOptions(output=custom_output, quiet=True))

    assert exit_code == 0
    assert "documents_loaded: 1" in custom_output.read_text(encoding="utf-8")


# --- #131: map --json result_status + grouped diagnostics ---

def _run_map_json(tmp_path, *extra):
    import json as _json
    import os
    import subprocess

    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    result = subprocess.run(
        [sys.executable, "-m", "ontos", "--json", "map", *extra],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
    )
    return result, _json.loads(result.stdout)


def test_map_json_clean_repo_reports_clean_status(tmp_path):
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("---\nid: a\ntype: atom\nstatus: active\n---\n")

    result, envelope = _run_map_json(tmp_path)

    assert result.returncode == 0
    data = envelope["data"]
    assert data["result_status"] == "clean"
    assert data["strict"] is False
    assert data["diagnostics"] == []


def test_map_strict_json_carries_grouped_diagnostics(tmp_path):
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    # A kernel orphan (not in default allowed_orphan_types) -> strict warning.
    (tmp_path / "docs" / "kernel.md").write_text(
        "---\nid: kernel_doc\ntype: kernel\nstatus: active\n---\n"
    )

    result, envelope = _run_map_json(tmp_path, "--strict")

    assert result.returncode == 3
    data = envelope["data"]
    assert data["result_status"] == "warnings"
    assert data["strict"] is True
    groups = data["diagnostics"]
    assert groups, "strict failure must carry grouped diagnostics, not bare counts"
    orphan_group = next(g for g in groups if g["rule_id"] == "orphan")
    assert orphan_group["count"] >= 1
    assert orphan_group["samples"]
    sample = orphan_group["samples"][0]
    assert sample["document_id"] == "kernel_doc"
    assert {"severity", "message", "rule_id"} <= set(sample)


def test_map_json_non_strict_warnings_report_warnings_status(tmp_path):
    """(#139 review) Non-strict runs exit 0 with warnings; result_status
    must still say "warnings", not "clean"."""
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "kernel.md").write_text(
        "---\nid: kernel_doc\ntype: kernel\nstatus: active\n---\n"
    )

    result, envelope = _run_map_json(tmp_path)  # no --strict

    assert result.returncode == 0
    data = envelope["data"]
    assert data["warnings"] >= 1
    assert data["result_status"] == "warnings"
    assert data["diagnostics"], "diagnostics must accompany the warnings status"
