"""Tests for ontos.commands.init module (Phase 3)."""
import os
import pytest
from pathlib import Path
import shutil
import subprocess

from ontos.commands.init import (
    _run_init_command,
    init_command,
    InitOptions,
    ONTOS_HOOK_MARKER,
    _is_ontos_hook,
    _check_git_repo,
)


@pytest.fixture
def git_repo(tmp_path):
    """Create a temporary git repository."""
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    return tmp_path


class TestInitCommand:
    """Tests for _run_init_command() function."""

    def test_init_empty_directory(self, git_repo):
        """Init in empty git repo creates .ontos.toml."""
        options = InitOptions(path=git_repo, no_scaffold=True)
        code, msg = _run_init_command(options)

        # Exit code 0 (success) or 3 (hooks skipped) are both valid
        assert code in (0, 3)
        assert (git_repo / ".ontos.toml").exists()

    def test_init_creates_directory_structure(self, git_repo):
        """Init creates the full type hierarchy directory structure."""
        options = InitOptions(path=git_repo, no_scaffold=True)
        _run_init_command(options)

        assert (git_repo / "docs").is_dir()
        assert (git_repo / "docs" / "logs").is_dir()
        assert (git_repo / "docs" / "kernel").is_dir()
        assert (git_repo / "docs" / "strategy").is_dir()
        assert (git_repo / "docs" / "product").is_dir()
        assert (git_repo / "docs" / "atom").is_dir()
        assert (git_repo / "docs" / "reference").is_dir()
        assert (git_repo / "docs" / "archive").is_dir()

    def test_init_already_initialized(self, git_repo):
        """Init returns exit code 0 if config exists (v3.0.0 LLM-friendly)."""
        (git_repo / ".ontos.toml").write_text("[ontos]\n")

        options = InitOptions(path=git_repo)
        code, msg = _run_init_command(options)

        assert code == 0  # v3.0.0: LLM-friendly exit code
        assert "Already initialized" in msg

    def test_init_force_reinitialize(self, git_repo):
        """Init --force overwrites existing config."""
        (git_repo / ".ontos.toml").write_text("[ontos]\nversion = 'old'\n")

        options = InitOptions(path=git_repo, force=True)
        code, msg = _run_init_command(options)

        # Should succeed (0) or have hooks skipped (3)
        assert code in (0, 3)

        # Config should be overwritten with new content
        content = (git_repo / ".ontos.toml").read_text()
        assert 'version = "3.0"' in content
        # The settings it replaced are not lost.
        backup = git_repo / ".ontos.toml.bak"
        assert backup.read_text() == "[ontos]\nversion = 'old'\n"

    def test_init_not_git_repo(self, tmp_path):
        """Init fails with exit code 2 if not git repo."""
        options = InitOptions(path=tmp_path)
        code, msg = _run_init_command(options)

        assert code == 2
        assert "Not a git repository" in msg


class TestHookDetection:
    """Tests for hook detection functions."""

    def test_hook_marker_detection(self, tmp_path):
        """Hooks with ONTOS_HOOK_MARKER are recognized as ours."""
        hook_file = tmp_path / "pre-commit"
        hook_file.write_text(f"#!/bin/sh\n{ONTOS_HOOK_MARKER}\necho test\n")

        assert _is_ontos_hook(hook_file) is True

    def test_hook_without_marker_not_detected(self, tmp_path):
        """Hooks without marker are not recognized as ours."""
        hook_file = tmp_path / "pre-commit"
        hook_file.write_text("#!/bin/sh\necho other hook\n")

        assert _is_ontos_hook(hook_file) is False

    def test_nonexistent_hook_not_detected(self, tmp_path):
        """Non-existent hook file returns False."""
        hook_file = tmp_path / "pre-commit"
        assert _is_ontos_hook(hook_file) is False


class TestGitRepoCheck:
    """Tests for _check_git_repo() function."""

    def test_check_git_repo_valid(self, git_repo):
        """Valid git repo returns None (no error)."""
        result = _check_git_repo(git_repo)
        assert result is None

    def test_check_git_repo_not_git(self, tmp_path):
        """Non-git directory returns error tuple."""
        result = _check_git_repo(tmp_path)
        assert result is not None
        code, msg = result
        assert code == 2
        assert "Not a git repository" in msg


class TestHookInstallation:
    """Tests for hook installation."""

    def test_hooks_installed(self, git_repo):
        """Init installs hooks in .git/hooks."""
        options = InitOptions(path=git_repo, no_scaffold=True)
        code, _ = _run_init_command(options)

        if code == 0:  # Only check if hooks weren't skipped
            assert (git_repo / ".git" / "hooks" / "pre-commit").exists()
            assert (git_repo / ".git" / "hooks" / "pre-push").exists()

    def test_skip_hooks_option(self, git_repo):
        """--skip-hooks option prevents hook installation."""
        options = InitOptions(path=git_repo, skip_hooks=True)
        code, _ = _run_init_command(options)

        assert code == 0
        # Hooks directory exists but our hooks should not be there
        # (git init creates sample hooks which is fine)
        pre_commit = git_repo / ".git" / "hooks" / "pre-commit"
        if pre_commit.exists():
            content = pre_commit.read_text()
            assert ONTOS_HOOK_MARKER not in content

    def test_hook_collision_does_not_overwrite(self, git_repo):
        """Existing non-Ontos hook is not overwritten without --force."""
        # Create a foreign hook
        hooks_dir = git_repo / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        foreign_hook = hooks_dir / "pre-commit"
        foreign_hook.write_text("#!/bin/sh\necho 'foreign hook'\n")

        options = InitOptions(path=git_repo, no_scaffold=True)
        code, _ = _run_init_command(options)

        # Should exit with code 3 (hooks skipped)
        assert code == 3

        # Foreign hook should be preserved
        content = foreign_hook.read_text()
        assert "foreign hook" in content
        assert ONTOS_HOOK_MARKER not in content

    def test_hook_collision_force_overwrites(self, git_repo):
        """--force overwrites existing non-Ontos hooks."""
        # Create a foreign hook
        hooks_dir = git_repo / ".git" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        foreign_hook = hooks_dir / "pre-commit"
        foreign_hook.write_text("#!/bin/sh\necho 'foreign hook'\n")

        options = InitOptions(path=git_repo, force=True, yes=True)
        code, _ = _run_init_command(options)

        # Should succeed
        assert code == 0

        # Hook should now be ours and the foreign content should be gone
        content = foreign_hook.read_text()
        assert ONTOS_HOOK_MARKER in content
        assert "foreign hook" not in content
        assert "foreign hook" in (hooks_dir / "pre-commit.bak").read_text()

    @pytest.mark.parametrize("target", ["shared", "missing"])
    def test_the_file_behind_a_linked_hook_is_left_alone(
        self, git_repo, tmp_path, target
    ):
        script = tmp_path / "outside" / target
        script.parent.mkdir()
        if target == "shared":
            script.write_text("#!/bin/sh\nour checks\n")
        hook = git_repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.symlink_to(script)

        assert _run_init_command(InitOptions(path=git_repo, yes=True))[0] == 3
        assert hook.is_symlink()

        assert _run_init_command(InitOptions(path=git_repo, yes=True, force=True))[0] == 0
        assert _is_ontos_hook(hook) and not hook.is_symlink()
        if target == "shared":
            assert script.read_text() == "#!/bin/sh\nour checks\n"
            assert "our checks" in hook.with_name("pre-commit.bak").read_text()
        else:
            assert not script.exists()

    @pytest.mark.parametrize("how", ["core.hooksPath", "link"])
    def test_a_custom_hooks_folder_is_left_alone(self, tmp_path, capsys, how):
        from ontos.commands.doctor import check_git_hooks

        root = tmp_path / "repo"
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        shared = tmp_path / "shared"
        shared.mkdir()
        (shared / "pre-commit").write_text("#!/bin/sh\nour checks\n")
        if how == "link":
            shutil.rmtree(root / ".git" / "hooks")
            (root / ".git" / "hooks").symlink_to(shared, target_is_directory=True)
        else:
            subprocess.run(["git", "config", how, str(shared)], cwd=root, check=True)

        for options in ({}, {"force": True}):
            assert _run_init_command(InitOptions(path=root, yes=True, **options))[0] == 3
            assert str(shared) in capsys.readouterr().err

        assert [hook.name for hook in shared.iterdir()] == ["pre-commit"]
        assert "our checks" in (shared / "pre-commit").read_text()
        advice = check_git_hooks(repo_root=root).details
        assert "ontos hook pre-commit" in advice and "init --force" not in advice

    def test_a_script_that_is_hard_linked_as_the_hook_is_left_alone(self, git_repo):
        script = git_repo / "check.sh"
        script.write_text("#!/bin/sh\nour checks\n")
        hook = git_repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        os.link(script, hook)

        assert _run_init_command(InitOptions(path=git_repo, yes=True, force=True))[0] == 0

        assert _is_ontos_hook(hook)
        assert script.read_text() == "#!/bin/sh\nour checks\n"

    def test_hooks_next_to_a_bare_repository_are_installed_in_it(self, tmp_path):
        subprocess.run(
            ["git", "init", "-q", "--bare", str(tmp_path / ".bare")], check=True
        )
        (tmp_path / ".git").write_text("gitdir: ./.bare\n")

        assert _run_init_command(InitOptions(path=tmp_path, yes=True))[0] == 0

        assert _is_ontos_hook(tmp_path / ".bare" / "hooks" / "pre-commit")

    def test_doctor_finds_the_hooks_of_the_repository_around_the_project(self, tmp_path):
        from ontos.commands.doctor import check_git_hooks

        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        project = tmp_path / "handbook"
        project.mkdir()
        (tmp_path / ".git" / "hooks").mkdir(exist_ok=True)
        for name in ("pre-commit", "pre-push"):
            hook = tmp_path / ".git" / "hooks" / name
            hook.write_text(f"#!/bin/sh\ncd handbook && ontos hook {name}\n")

        assert check_git_hooks(repo_root=project).status == "success"

    def test_hooks_of_a_linked_worktree_go_to_the_shared_folder(self, tmp_path):
        main, linked = tmp_path / "main", tmp_path / "linked"
        git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", str(main)], check=True)
        subprocess.run(
            [*git, "commit", "-q", "--allow-empty", "-m", "x"], cwd=main, check=True
        )
        subprocess.run(
            ["git", "worktree", "add", "-q", str(linked)],
            cwd=main, check=True, capture_output=True,
        )

        assert _run_init_command(InitOptions(path=linked, yes=True))[0] == 0

        assert _is_ontos_hook(main / ".git" / "hooks" / "pre-commit")

    def test_an_ontos_hook_that_the_user_extended_is_saved(self, git_repo):
        assert _run_init_command(InitOptions(path=git_repo, yes=True))[0] == 0
        hook = git_repo / ".git" / "hooks" / "pre-push"
        extended = hook.read_text() + "# my own step\n"
        hook.write_text(extended)

        assert _run_init_command(InitOptions(path=git_repo, yes=True, force=True))[0] == 0

        assert "my own step" not in hook.read_text()
        assert hook.with_name("pre-push.bak").read_text() == extended
        # The hook that Ontos wrote itself needs no copy.
        assert not hook.with_name("pre-commit.bak").exists()

class TestHookConfirmation:
    """Tests for hook confirmation flow (v3.0.5 UX-1)."""

    def test_skip_hooks_flag_skips_confirmation(self, git_repo):
        """--skip-hooks bypasses confirmation entirely."""
        options = InitOptions(path=git_repo, skip_hooks=True)
        code, _ = _run_init_command(options)

        assert code == 0
        # No hooks should be installed
        pre_commit = git_repo / ".git" / "hooks" / "pre-commit"
        if pre_commit.exists():
            assert ONTOS_HOOK_MARKER not in pre_commit.read_text()

    def test_yes_flag_skips_confirmation(self, git_repo):
        """--yes installs hooks without prompting."""
        options = InitOptions(path=git_repo, yes=True)
        code, _ = _run_init_command(options)

        assert code in (0, 3)  # 0 success, 3 if collision
        # In clean repo, hooks should be installed
        if code == 0:
            pre_commit = git_repo / ".git" / "hooks" / "pre-commit"
            assert pre_commit.exists()
            assert ONTOS_HOOK_MARKER in pre_commit.read_text()

    def test_skip_hooks_wins_over_yes(self, git_repo):
        """--skip-hooks takes precedence over --yes."""
        options = InitOptions(path=git_repo, skip_hooks=True, yes=True)
        code, _ = _run_init_command(options)

        assert code == 0
        pre_commit = git_repo / ".git" / "hooks" / "pre-commit"
        if pre_commit.exists():
            assert ONTOS_HOOK_MARKER not in pre_commit.read_text()

    def test_ctrl_c_aborts_init_and_cleans_up(self, git_repo, monkeypatch):
        """Ctrl+C during hook confirmation aborts entire init and cleans up all changes."""
        # Simulate KeyboardInterrupt during input()
        def mock_input(prompt):
            raise KeyboardInterrupt()
        monkeypatch.setattr('builtins.input', mock_input)
        monkeypatch.setattr('sys.stdin.isatty', lambda: True)

        options = InitOptions(path=git_repo)
        code, msg = _run_init_command(options)

        # Should return SIGINT exit code
        assert code == 130
        assert "Aborted" in msg

        # Verification of complete cleanup
        assert not (git_repo / ".ontos.toml").exists()
        assert not (git_repo / "docs").exists()
        assert not (git_repo / "Ontos_Context_Map.md").exists()

    def test_ctrl_d_skips_hooks(self, git_repo, monkeypatch):
        """EOF (Ctrl+D) during hook confirmation skips hooks but proceeds with init."""
        # Simulate EOFError during input()
        def mock_input(prompt):
            raise EOFError()
        monkeypatch.setattr('builtins.input', mock_input)
        monkeypatch.setattr('sys.stdin.isatty', lambda: True)

        options = InitOptions(path=git_repo)
        code, msg = _run_init_command(options)

        assert code == 0
        assert (git_repo / ".ontos.toml").exists()
        # Hooks should NOT be installed
        pre_commit = git_repo / ".git" / "hooks" / "pre-commit"
        if pre_commit.exists():
            assert ONTOS_HOOK_MARKER not in pre_commit.read_text()

    def test_non_tty_auto_installs_hooks(self, git_repo, monkeypatch):
        """Non-TTY (CI) environment auto-installs hooks."""
        monkeypatch.setattr('sys.stdin.isatty', lambda: False)
        
        options = InitOptions(path=git_repo, no_scaffold=True)
        code, _ = _run_init_command(options)

        assert code == 0
        assert (git_repo / ".git" / "hooks" / "pre-commit").exists()
        assert ONTOS_HOOK_MARKER in (git_repo / ".git" / "hooks" / "pre-commit").read_text()
