import json
import os
import shutil
import subprocess
import sys

import pytest

from ontos.cli import main
from ontos.commands.init import InitOptions, _is_ontos_hook, _run_init_command, _shim_text


@pytest.fixture
def git_repo(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    return tmp_path


@pytest.mark.parametrize("problem", ["broken config", "no git", "timeout"])
def test_a_linked_hooks_folder_is_left_alone_when_git_fails(
    tmp_path, monkeypatch, problem
):
    root, shared = tmp_path / "repo", tmp_path / "shared"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    shared.mkdir()
    shutil.rmtree(root / ".git" / "hooks")
    (root / ".git" / "hooks").symlink_to(shared, target_is_directory=True)
    if problem == "broken config":
        (root / ".git" / "config").write_text("[core\n")
    else:
        error = (
            FileNotFoundError("git")
            if problem == "no git"
            else subprocess.TimeoutExpired("git", 5)
        )

        def fail(*_args, **_kwargs):
            raise error

        monkeypatch.setattr("ontos.core.git.subprocess.run", fail)

    assert _run_init_command(InitOptions(path=root, yes=True))[0] == 3

    assert list(shared.iterdir()) == []


def test_hooks_of_a_linked_git_folder_go_to_that_repository(tmp_path):
    main_repo, copy = tmp_path / "main", tmp_path / "copy"
    subprocess.run(["git", "init", "-q", str(main_repo)], check=True)
    copy.mkdir()
    (copy / ".git").symlink_to(main_repo / ".git", target_is_directory=True)

    assert _run_init_command(InitOptions(path=copy, yes=True))[0] == 0

    assert _is_ontos_hook(main_repo / ".git" / "hooks" / "pre-commit")


def test_init_does_not_offer_hooks_it_will_not_install(git_repo, monkeypatch, capsys):
    subprocess.run(["git", "config", "core.hooksPath", "ours"], cwd=git_repo, check=True)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail(prompt))

    assert _run_init_command(InitOptions(path=git_repo, no_scaffold=True))[0] == 3

    output = capsys.readouterr()
    assert "Git takes its hooks from" in output.err
    assert "Hooks location" not in output.out


@pytest.mark.parametrize("case", ["core.hooksPath", "existing hook"])
def test_init_json_says_why_hooks_were_not_installed(
    git_repo, monkeypatch, capsys, case
):
    if case == "existing hook":
        (git_repo / ".git" / "hooks").mkdir(exist_ok=True)
        (git_repo / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
    else:
        subprocess.run(["git", "config", case, "ours"], cwd=git_repo, check=True)
    monkeypatch.chdir(git_repo)
    monkeypatch.setattr("sys.argv", ["ontos", "init", "--json"])

    assert main() == 3

    output = capsys.readouterr()
    warnings = json.loads(output.out)["warnings"]
    assert len(warnings) == 1
    assert ("hooks from" if case == "core.hooksPath" else "pre-commit hook") in warnings[0]
    assert output.err == ""


@pytest.mark.parametrize("installed", [True, False])
def test_a_hook_without_the_command_never_runs_or_blocks_on_the_project(
    tmp_path, installed
):
    import ontos

    project = tmp_path / "project"
    project.mkdir()
    (project / "ontos.py").write_text("open('ran', 'w').close()\nraise SystemExit(1)\n")
    hook = tmp_path / "pre-commit"
    hook.write_text(_shim_text("pre-commit"))
    env = {"PATH": str(tmp_path)}
    if installed:
        env["PYTHONPATH"] = str(ontos.__path__[0])[: -len("/ontos")]

    # -S hides an installed Ontos.
    flags = [] if installed else ["-S"]
    result = subprocess.run(
        [sys.executable, *flags, str(hook)],
        cwd=project, env=env, capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stderr
    assert not (project / "ran").exists()
    assert ("ontos not found" in result.stderr) is not installed


def test_the_cli_check_does_not_run_an_ontos_from_the_current_folder(
    tmp_path, monkeypatch
):
    from ontos.commands.doctor import check_cli_availability

    script = tmp_path / "ontos"
    script.write_text("#!/bin/sh\ntouch ran\necho 'ontos 5.0.3'\n")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".", prepend=os.pathsep)

    check_cli_availability(tmp_path)

    assert not (tmp_path / "ran").exists()


def test_doctor_reports_an_interrupted_rename(tmp_path, monkeypatch):
    from ontos.commands.doctor import DoctorOptions, _run_doctor_command
    from ontos.core.rename_transaction import JOURNAL_RELATIVE_PATH

    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n")
    monkeypatch.chdir(tmp_path)
    _, before = _run_doctor_command(DoctorOptions())
    journal = tmp_path / JOURNAL_RELATIVE_PATH
    journal.parent.mkdir(parents=True)
    journal.write_text("{}")

    _, after = _run_doctor_command(DoctorOptions())

    assert "interrupted_rename" not in [check.name for check in before.checks]
    assert [check.status for check in after.checks if check.name == "interrupted_rename"] == ["warning"]
    assert after.warnings == before.warnings + 1


@pytest.mark.parametrize("problem", ["open fence", "half a block", "broken document"])
def test_init_json_lists_what_went_wrong(git_repo, monkeypatch, capsys, problem):
    if problem == "broken document":
        (git_repo / "docs").mkdir()
        (git_repo / "docs" / "bad.md").write_text("---\ntitle: [a\n---\n")
    else:
        text = "```\nopen\n" if problem == "open fence" else "<!-- ontos:start -->\nold\n"
        (git_repo / "AGENTS.md").write_text(text)
    monkeypatch.chdir(git_repo)
    monkeypatch.setattr("sys.argv", ["ontos", "init", "--json", "--scaffold"])

    main()

    warnings = " ".join(json.loads(capsys.readouterr().out)["warnings"])
    expected = {
        "open fence": "never closed",
        "half a block": "markers are incomplete",
        "broken document": "Scaffold completed with errors",
    }
    assert expected[problem] in warnings


@pytest.mark.parametrize("problem", ["error", "map folder is missing"])
def test_init_goes_on_when_the_map_cannot_be_written(git_repo, monkeypatch, capsys, problem):
    from ontos.commands import map as map_module

    def fail(options):
        raise PermissionError("no")

    if problem == "error":
        monkeypatch.setattr(map_module, "map_command", fail)
    else:
        try:
            (git_repo / "Ontos_Context_Map.md").symlink_to("missing/map.md")
        except OSError as exc:
            pytest.skip(f"no links here: {exc}")

    code, _ = _run_init_command(InitOptions(path=git_repo, yes=True, no_scaffold=True))

    assert code == 0
    assert (git_repo / "AGENTS.md").exists()
    assert (git_repo / ".git" / "hooks" / "pre-commit").exists()
    assert "Could not generate context map" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["Caf\u00e9", "\u00c1"])
def test_paths_from_git_are_utf8(tmp_path, monkeypatch, name):
    from ontos.core.git import find_hooks_folder
    from ontos.core.instruction_artifacts import find_repo_root
    from ontos.io.git import get_git_root

    main_tree, second, run = tmp_path / name / "main", tmp_path / name / "second", subprocess.run
    main_tree.mkdir(parents=True)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for args in (
        ["init", "-q"],
        ["commit", "-q", "--allow-empty", "-m", "x"],
        ["worktree", "add", "-q", str(second)],
    ):
        run([*git, *args], cwd=main_tree, check=True)

    def windows_run(*args, **kwargs):  # text without a named encoding is cp1252 there
        if kwargs.get("text") and not kwargs.get("encoding"):
            kwargs["encoding"] = "cp1252"
        return run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", windows_run)
    hooks, custom = find_hooks_folder(second)
    assert (hooks.resolve(), custom) == ((main_tree / ".git" / "hooks").resolve(), False)
    monkeypatch.chdir(main_tree)
    assert find_repo_root().resolve() == get_git_root().resolve() == main_tree.resolve()
