"""First-hour workflow on a realistic, messy repository.

Every step runs the real CLI in a subprocess. The repository looks like the
ones Ontos is pointed at in practice: documents with headers written for other
tools, hand-written agent instructions, repeated file names and one document
whose header does not parse. Ontos must never lose a user's text, and one bad
document must not stop it from being useful.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

SITE_DOC = """---
title: Getting started
tags: [intro, setup]  # used by the site generator
---

# Getting started

Install the app.
"""

BROKEN_DOC = """---
title: Setup: part 2
---

# Setup, part 2
"""

HAND_WRITTEN_AGENTS = """# House rules

- Run `make check` before every commit.
- Never edit files in `generated/`.
"""

HAND_WRITTEN_CLAUDE = """# Claude notes

Always answer in British English.
"""


class Repo:
    """A throwaway repository plus a runner for the real CLI."""

    def __init__(self, root: Path, home: Path) -> None:
        self.root = root
        self.env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PYTHONPATH": str(REPO_ROOT),
            "PYTHONIOENCODING": "utf-8",
        }

    def write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        return path

    def read(self, name: str) -> str:
        return (self.root / name).read_bytes().decode("utf-8")

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return result.stdout

    def commit_all(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "-m", message)

    def changed(self) -> set[str]:
        lines = self.git("status", "--porcelain", "-uall").splitlines()
        return {line[3:].strip('"') for line in lines}

    def ontos(self, *args: str, expect: tuple[int, ...] = (0,)) -> str:
        result = subprocess.run(
            [sys.executable, "-m", "ontos", *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
        )
        output = result.stdout + result.stderr
        assert result.returncode in expect, (
            f"ontos {' '.join(args)} exited {result.returncode}\n{output}"
        )
        assert "Traceback" not in output, output
        return output


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    repo = Repo(root, home)
    repo.git("init", "-q", "--initial-branch=main")
    repo.git("config", "user.name", "Test")
    repo.git("config", "user.email", "test@example.invalid")
    repo.git("config", "core.autocrlf", "false")

    repo.write("docs/getting-started.md", SITE_DOC)
    repo.write("docs/plan.md", "# Plan\n\nShip it.\n")
    repo.write("docs/README.md", "# Docs\n")
    repo.write("docs/api/README.md", "# API docs\n")
    repo.write("docs/guides/index.md", "# Guides\n")
    repo.write("docs/api/index.md", "# API index\n")
    repo.write("AGENTS.md", HAND_WRITTEN_AGENTS)
    repo.write("CLAUDE.md", HAND_WRITTEN_CLAUDE)
    repo.commit_all("initial")
    return repo


def _init(repo: Repo) -> str:
    return repo.ontos("init", "--yes", "--skip-hooks", "--no-scaffold")


def test_init_connects_to_an_existing_agents_file(repo: Repo) -> None:
    output = _init(repo)

    agents = repo.read("AGENTS.md")
    assert agents.startswith(HAND_WRITTEN_AGENTS)
    assert "ontos activate" in agents
    assert "--force" not in output

    # Running it again must not add a second block.
    repo.ontos("agents")
    assert repo.read("AGENTS.md") == agents


def test_export_claude_keeps_hand_written_text(repo: Repo) -> None:
    _init(repo)
    repo.ontos("export", "claude")
    claude = repo.read("CLAUDE.md")
    assert claude.startswith(HAND_WRITTEN_CLAUDE)
    assert "ontos activate" in claude

    repo.ontos("export", "claude", "--force")
    assert repo.read("CLAUDE.md") == claude


def test_scaffold_keeps_the_existing_header(repo: Repo) -> None:
    _init(repo)
    repo.ontos("scaffold", "--apply")

    content = repo.read("docs/getting-started.md")
    header, body = content.split("---\n", 2)[1:]
    assert "title: Getting started" in header
    assert "tags: [intro, setup]  # used by the site generator" in header
    assert "id: getting-started" in header
    assert body == SITE_DOC.split("---\n", 2)[2]


def test_repeated_file_names_do_not_block_the_map(repo: Repo) -> None:
    _init(repo)
    repo.ontos("scaffold", "--apply")
    repo.ontos("map")

    context_map = repo.read("Ontos_Context_Map.md")
    assert "docs/guides/index.md" in context_map
    assert "docs/api/index.md" in context_map
    assert repo.read("docs/README.md") == "# Docs\n"


def test_untagged_files_with_the_same_name_do_not_block_the_map(repo: Repo) -> None:
    _init(repo)
    repo.ontos("map")

    context_map = repo.read("Ontos_Context_Map.md")
    assert "docs/guides/index.md" in context_map
    assert "docs/api/index.md" in context_map


def test_one_broken_header_does_not_hide_the_other_documents(repo: Repo) -> None:
    broken = repo.write("docs/setup-2.md", BROKEN_DOC)
    _init(repo)

    # The finding still fails the command, but the healthy documents are used.
    repo.ontos("scaffold", "--apply", expect=(1, 2))
    output = repo.ontos("map", expect=(1,))

    context_map = repo.read("Ontos_Context_Map.md")
    assert "docs/plan.md" in context_map
    assert "docs/setup-2.md" in context_map
    assert "setup-2.md" in output
    assert broken.read_bytes() == BROKEN_DOC.encode("utf-8")
    assert "id: plan" in repo.read("docs/plan.md")


def test_log_does_not_run_code_from_the_project(repo: Repo) -> None:
    _init(repo)
    repo.write(
        "ontos_config.py",
        "from pathlib import Path\nPath('executed').write_text('yes')\n",
    )
    repo.commit_all("ontos")

    repo.ontos("log", "--title", "First decision")

    assert not (repo.root / "executed").exists()
    changed = repo.changed()
    assert len(changed) == 1, changed
    assert next(iter(changed)).startswith("docs/logs/")


def test_maintain_previews_before_changing_user_files(repo: Repo) -> None:
    _init(repo)
    repo.commit_all("ontos")

    output = repo.ontos("maintain", expect=(0, 1, 3))
    assert repo.changed() <= {"Ontos_Context_Map.md"}
    assert "docs/plan.md" in output
    assert "--apply" in output

    repo.ontos("maintain", "--apply", expect=(0, 1, 3))
    assert "id: plan" in repo.read("docs/plan.md")
    assert repo.read("AGENTS.md").startswith(HAND_WRITTEN_AGENTS)
    assert repo.read("CLAUDE.md") == HAND_WRITTEN_CLAUDE
    assert "title: Getting started" in repo.read("docs/getting-started.md").split("---\n")[1]


def test_maintain_never_replaces_an_unconnected_agents_file(repo: Repo) -> None:
    _init(repo)
    agents = repo.write("AGENTS.md", HAND_WRITTEN_AGENTS)
    os.utime(agents, (0, 0))  # older than everything else, so it looks stale
    repo.commit_all("ontos")

    repo.ontos("maintain", "--apply", expect=(0, 1, 3))
    repo.ontos("map", "--sync-agents", expect=(0, 1, 3))
    assert repo.read("AGENTS.md") == HAND_WRITTEN_AGENTS


def test_scaffold_respects_configured_skip_patterns(repo: Repo) -> None:
    _init(repo)
    vendored = repo.write("docs/third_party/lib/notes.md", "# Vendored\n")
    config = repo.read(".ontos.toml")
    assert "skip_patterns = [" in config
    repo.write(
        ".ontos.toml",
        config.replace("skip_patterns = [", 'skip_patterns = [\n    "third_party/*",', 1),
    )

    repo.ontos("scaffold", "--apply")
    assert vendored.read_text(encoding="utf-8") == "# Vendored\n"
    assert "id: plan" in repo.read("docs/plan.md")


@pytest.mark.parametrize(
    "command",
    [
        "activate",
        "map --json",
        "scaffold --apply",
        "stub --goal g --type atom --id s1 --output docs/s1.md",
        "log --title abc",
    ],
)
def test_piped_output_is_utf8(tmp_path, command):
    """A Windows pipe uses a code page that has neither the letter nor the symbols."""
    root = tmp_path / "\u0141ukasz"
    (root / "docs").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / ".ontos.toml").write_text('[ontos]\nversion = "3.0"\n', encoding="utf-8")
    header = "---\nid: k1\ntype: kernel\nstatus: active\n---\n"
    (root / "docs" / "k1.md").write_text(f"{header}# K\n", encoding="utf-8")
    (root / "docs" / "plain.md").write_text("# Plain\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "ontos", *command.split()],
        cwd=root,
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},
    )

    assert result.returncode == 0, result.stderr
    result.stdout.decode("utf-8")
