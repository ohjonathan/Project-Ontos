"""A project's own settings and links must not redirect what Ontos writes.

The project may be someone else's, so none of them may lead outside it or into
``.git``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ontos.core.mcp_shared import probe_mcp_initialize

LOG = "---\nid: {0}\ntype: log\nevent_type: chore\n---\n## Goal\nDone\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text("---\nid: a\ntype: atom\n---\n")
    return root


def _run(root: Path, monkeypatch, *args: str) -> int:
    from ontos.cli import main

    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["ontos", *args])
    return main()


def _files(folder: Path) -> dict:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("command", ["map", "activate"])
@pytest.mark.parametrize("target", [".git/config", "meta/HEAD", ".GIT/packed-refs"])
def test_context_map_setting_cannot_name_a_file_in_git(
    project, monkeypatch, capsys, command, target
):
    (project / "meta").symlink_to(".git")
    (project / ".ontos.toml").write_text(f'[paths]\ncontext_map = "{target}"\n')
    before = _files(project / ".git")

    assert _run(project, monkeypatch, command) == 2

    assert "into .git" in "".join(capsys.readouterr())
    assert _files(project / ".git") == before


@pytest.mark.parametrize(
    "link, command",
    [
        ("AGENTS.md", ["agents"]),
        ("CLAUDE.md", ["export", "claude"]),
        (".ontos/environment.md", ["env", "--write", "--force"]),
        (".cursor", ["mcp", "install", "--client", "cursor", "--scope", "project"]),
    ],
)
def test_linked_files_cannot_lead_into_git(project, monkeypatch, link, command):
    (project / ".ontos.toml").write_text("[ontos]\nversion = '5.0'\n")
    path = project / link
    path.parent.mkdir(exist_ok=True)
    path.symlink_to(project / ".git" / ("config" if path.suffix else ""))
    before = _files(project / ".git")

    assert _run(project, monkeypatch, *command) == 2

    assert _files(project / ".git") == before


@pytest.mark.parametrize(
    "settings, command",
    [
        ('logs_dir = ".git/hooks"', ["log", "--title", "work"]),
        ('docs_dir = ".git/docs"', ["consolidate", "--all", "--count", "1"]),
        ("", ["stub", "--id=x", "--type=atom", "--goal=g", "--output=.git/x.md"]),
    ],
)
def test_commands_do_not_write_documents_into_git(
    project, monkeypatch, settings, command
):
    (project / ".ontos.toml").write_text(f"[paths]\n{settings}\n")
    logs = project / "docs" / "logs"
    logs.mkdir()
    for day in ("01", "02"):
        (logs / f"2026-01-{day}_log.md").write_text(LOG.format(f"log_{day}"))
    before = _files(project)

    assert _run(project, monkeypatch, *command) in (2, 5)

    after = _files(project)
    after.pop(".ontos.lock", None)
    assert after == before


@pytest.mark.parametrize("linked", [".ontos.toml", "docs"])
def test_init_does_not_follow_links_out_of_the_project(
    project, monkeypatch, capsys, linked
):
    outside = project.parent / "outside"
    outside.mkdir()
    settings = outside / "settings.toml"
    settings.write_text("mine = true\n")
    if linked == "docs":
        (project / "docs" / "a.md").unlink()
        (project / "docs").rmdir()
        (project / "docs").symlink_to(outside, target_is_directory=True)
    else:
        (project / ".ontos.toml").symlink_to(settings)

    assert _run(project, monkeypatch, "init", "--force", "--yes") == 2

    assert "outside this project" in "".join(capsys.readouterr())
    assert [path.name for path in outside.iterdir()] == ["settings.toml"]
    assert settings.read_text() == "mine = true\n"
    assert not (project / "AGENTS.md").exists()


def test_checking_an_mcp_entry_does_not_run_code_from_the_project(
    project, monkeypatch
):
    (project / "ontos.py").write_text("open('ran', 'w').close()\n")
    monkeypatch.chdir(project)

    probe_mcp_initialize(sys.executable, ["-m", "ontos", "--version"])

    assert not (project / "ran").exists()


def test_checking_an_mcp_entry_accepts_a_command_in_the_project(project, monkeypatch):
    launcher = project / "bin" / "serve"
    launcher.parent.mkdir()
    launcher.write_text(
        "#!/bin/sh\necho '{\"result\": {\"serverInfo\": {}}}'\n"
    )
    launcher.chmod(0o755)
    monkeypatch.chdir(project)

    assert probe_mcp_initialize("bin/serve", []).ok
