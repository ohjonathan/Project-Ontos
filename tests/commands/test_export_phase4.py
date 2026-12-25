"""Tests for export command (Phase 4)."""

from pathlib import Path

from ontos.commands.export import (
    ExportOptions,
    _run_export_command,
    export_command,
    find_repo_root,
)


class TestExportCommand:
    """Tests for export_command."""

    def test_public_command_returns_exit_code(self, tmp_path, monkeypatch):
        """Public export_command should return int exit code only."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        options = ExportOptions(output_path=tmp_path / "claude_public.md")
        result = export_command(options)
        assert isinstance(result, int)
        assert result == 0

    def test_creates_claude_md(self, tmp_path, monkeypatch):
        """Should create CLAUDE.md in repo root."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")

        options = ExportOptions()
        exit_code, message = _run_export_command(options)

        assert exit_code == 0
        assert "Created" in message
        assert (tmp_path / "CLAUDE.md").exists()

    def test_rejects_path_outside_repo(self, tmp_path, monkeypatch):
        """Should reject output path outside repo root."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")

        options = ExportOptions(output_path=tmp_path.parent / "evil.md")
        exit_code, message = _run_export_command(options)

        assert exit_code == 2
        assert "within repository root" in message

    def test_custom_output_path_within_repo(self, tmp_path, monkeypatch):
        """Should allow custom output path within repo."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'")
        subdir = tmp_path / "subdir"
        subdir.mkdir()

        options = ExportOptions(output_path=subdir / "AI_INSTRUCTIONS.md")
        exit_code, message = _run_export_command(options)

        assert exit_code == 0
        assert (subdir / "AI_INSTRUCTIONS.md").exists()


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
