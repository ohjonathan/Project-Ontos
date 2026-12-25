"""Tests for agents command (v3.0.0)."""

import re
from pathlib import Path

from ontos.command_registry import get_command_spec
from ontos.commands.agents import (
    AgentsOptions,
    _run_agents_command,
    agents_command,
    find_repo_root,
)
from ontos.core.instruction_protocol import INSTRUCTION_BLOCK


class TestAgentsCommand:
    """Tests for agents_command."""

    def test_public_command_returns_exit_code(self, tmp_path, monkeypatch):
        """agents_command should return int exit code only."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()
        options = AgentsOptions()
        result = agents_command(options)
        assert isinstance(result, int)
        assert result == 0

    def test_creates_agents_md(self, tmp_path, monkeypatch):
        """Should create AGENTS.md in repo root."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()

        options = AgentsOptions()
        exit_code, message = _run_agents_command(options)

        assert exit_code == 0
        assert "Created" in message
        assert (tmp_path / "AGENTS.md").exists()

    def test_format_cursor_creates_cursorrules(self, tmp_path, monkeypatch):
        """Should create .cursorrules when format=cursor."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()

        options = AgentsOptions(format="cursor")
        exit_code, message = _run_agents_command(options)

        assert exit_code == 0
        assert (tmp_path / ".cursorrules").exists()
        # Should NOT create AGENTS.md when format=cursor
        assert not (tmp_path / "AGENTS.md").exists()

    def test_all_formats_creates_both(self, tmp_path, monkeypatch):
        """Should create both AGENTS.md and .cursorrules when all_formats=True."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()

        options = AgentsOptions(all_formats=True)
        exit_code, message = _run_agents_command(options)

        assert exit_code == 0
        assert (tmp_path / "AGENTS.md").exists()
        assert (tmp_path / ".cursorrules").exists()

    def test_rejects_path_outside_repo(self, tmp_path, monkeypatch):
        """Should reject output path outside repo root."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")

        options = AgentsOptions(output_path=tmp_path.parent / "evil.md")
        exit_code, message = _run_agents_command(options)

        assert exit_code == 2
        assert "within repository root" in message

    def test_rejects_path_traversal_attack(self, tmp_path, monkeypatch):
        """Should reject path traversal attempts like ../../etc/passwd."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")

        # Attempt path traversal
        options = AgentsOptions(output_path=Path("../../etc/passwd"))
        exit_code, message = _run_agents_command(options)

        assert exit_code == 2
        assert "within repository root" in message

    def test_custom_output_path_within_repo(self, tmp_path, monkeypatch):
        """Should allow custom output path within repo."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()
        subdir = tmp_path / "subdir"
        subdir.mkdir()

        options = AgentsOptions(output_path=subdir / "AI_INSTRUCTIONS.md")
        exit_code, message = _run_agents_command(options)

        assert exit_code == 0
        assert (subdir / "AI_INSTRUCTIONS.md").exists()


def test_block_only_mentions_commands_that_exist():
    mentioned = set(re.findall(r"`(?:python3 -m )?ontos ([a-z-]+)", INSTRUCTION_BLOCK))
    assert mentioned >= {"activate", "map", "log"}
    assert all(get_command_spec(name) for name in mentioned)


def test_force_is_accepted_but_never_overwrites(tmp_path, monkeypatch):
    from ontos.cli import create_parser

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
    for name in ("AGENTS.md", ".cursorrules", "CLAUDE.md"):
        (tmp_path / name).write_text("My rules.\n")

    for argv in (
        ["agents", "--all", "--force"],
        ["export", "claude", "--force"],
        ["export", "--all", "--force"],
    ):
        args = create_parser().parse_args(argv)
        assert args.func(args) == 0

    for name in ("AGENTS.md", ".cursorrules", "CLAUDE.md"):
        content = (tmp_path / name).read_text(encoding="utf-8")
        assert content == f"My rules.\n\n{INSTRUCTION_BLOCK}\n"


class TestFindRepoRoot:
    """Tests for find_repo_root."""

    def test_finds_ontos_toml(self, tmp_path, monkeypatch):
        """Should find directory with .ontos.toml."""
        (tmp_path / ".ontos.toml").write_text("")
        subdir = tmp_path / "a" / "b"
        subdir.mkdir(parents=True)
        monkeypatch.chdir(subdir)

        root = find_repo_root()

        assert root == tmp_path

    def test_finds_git_dir(self, tmp_path, monkeypatch):
        """Should find directory with .git."""
        (tmp_path / ".git").mkdir()
        subdir = tmp_path / "a" / "b"
        subdir.mkdir(parents=True)
        monkeypatch.chdir(subdir)

        root = find_repo_root()

        assert root == tmp_path

    def test_prefers_ontos_toml_over_git(self, tmp_path, monkeypatch):
        """Should prefer .ontos.toml over .git."""
        (tmp_path / ".git").mkdir()
        subdir = tmp_path / "project"
        subdir.mkdir()
        (subdir / ".ontos.toml").write_text("")
        monkeypatch.chdir(subdir)

        root = find_repo_root()

        assert root == subdir


class TestExportAlias:
    """Tests for deprecated export alias."""

    def test_export_dispatches_to_live_deprecated_handler(
        self, tmp_path, monkeypatch, capsys
    ):
        """Bare ``ontos export`` should use the registered CLAUDE exporter."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        (tmp_path / ".ontos-internal").mkdir()

        from ontos.cli import _cmd_export_deprecated, create_parser

        args = create_parser().parse_args(["export"])
        assert args.func is _cmd_export_deprecated

        exit_code = args.func(args)

        captured = capsys.readouterr()
        assert "deprecated" in captured.err.lower()
        assert "export claude" in captured.err
        assert "v3.4" not in captured.err
        assert exit_code == 0
        assert (tmp_path / "CLAUDE.md").is_file()
        assert not (tmp_path / "AGENTS.md").exists()
