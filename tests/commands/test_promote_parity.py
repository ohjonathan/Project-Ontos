"""Parity tests for promote command."""
import json
import sys

import subprocess
import os
from pathlib import Path

import pytest


def test_promote_check_parity(tmp_path):
    """Promote check identifies L0/L1 documents."""
    # Initialize mock repo
    (tmp_path / ".ontos").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    l0_file = docs_dir / "scaffold.md"
    l0_file.write_text("---\nid: scaffold_doc\ntype: atom\nstatus: scaffold\ncuration_level: 0\nontos_schema: '2.2'\n---\n")

    # Run native command
    env = os.environ.copy()
    env["PYTHONPATH"] = os.getcwd() # Project root
    
    result = subprocess.run(
        [sys.executable, "-m", "ontos.cli", "promote", "--check"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path)
    )

    assert result.returncode == 1
    assert "Found 1 candidate" in result.stdout
    assert "scaffold_doc" in result.stdout
    assert "[L0]" in result.stdout

def test_promote_fails_on_duplicates(tmp_path):
    """VUL-03: promote command must fail on duplicate IDs."""
    (tmp_path / ".ontos").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "doc1.md").write_text("---\nid: collision\ntype: atom\n---\n")
    (docs_dir / "doc2.md").write_text("---\nid: collision\ntype: atom\n---\n")
    
    env = os.environ.copy()
    env["PYTHONPATH"] = os.getcwd()
    
    result = subprocess.run(
        [sys.executable, "-m", "ontos.cli", "promote", "--check"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path)
    )
    
    assert result.returncode != 0
    assert "Duplicate ID 'collision' found" in result.stderr


def test_promote_invalid_utf8_refuses_without_rewrite(tmp_path):
    (tmp_path / ".ontos").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    target = docs_dir / "bad.md"
    original = (
        b"---\nid: bad_doc\ntype: atom\nstatus: scaffold\n"
        b"curation_level: 0\n---\n\ninvalid: \xff\n"
    )
    target.write_bytes(original)

    result = subprocess.run(
        [sys.executable, "-m", "ontos.cli", "--json", "promote", "--all-ready"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.getcwd()},
        cwd=tmp_path,
    )

    assert result.returncode == 5
    payload = json.loads(result.stdout)
    assert result.stderr == ""
    assert payload["error"]["code"] == "E_COMMAND_FAILED"
    assert payload["result"]["exit_category"] == "internal"
    assert str(target) in payload["message"]
    assert "Re-save the file as UTF-8" in payload["message"]
    assert target.read_bytes() == original


def test_promote_updates_quoted_curation_key_without_duplicate(tmp_path):
    (tmp_path / ".ontos").mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    target = docs_dir / "quoted.md"
    target.write_text(
        "---\n"
        "id: quoted_promotion\n"
        "type: atom\n"
        "status: scaffold\n"
        "'curation_level': 0\n"
        "ontos_schema: '2.2'\n"
        "---\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, "-m", "ontos.cli", "promote", "--all-ready"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": os.getcwd()},
        cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    updated = target.read_text(encoding="utf-8")
    assert "'curation_level': 0" not in updated
    assert updated.count("curation_level:") == 1


def test_promote_leaves_out_what_the_config_skips(tmp_path, monkeypatch, capsys):
    from ontos.commands.promote import PromoteOptions, promote_command

    (tmp_path / ".ontos.toml").write_text(
        "[ontos]\nversion = '3.0'\n[scanning]\nskip_patterns = ['drafts/*']\n",
        encoding="utf-8",
    )
    for name in ("docs/note.md", "docs/drafts/early.md"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nid: {path.stem}\ntype: atom\nstatus: draft\n---\n", encoding="utf-8"
        )
    monkeypatch.chdir(tmp_path)

    promote_command(PromoteOptions(check=True))

    shown = "".join(capsys.readouterr())
    assert "note" in shown
    assert "early" not in shown


def _two_drafts(root):
    (root / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    docs = [root / "docs" / name for name in ("a.md", "b.md")]
    docs[0].parent.mkdir()
    for doc in docs:
        doc.write_text(
            f"---\nid: {doc.stem}\ntype: atom\nstatus: draft\n---\n", encoding="utf-8"
        )
    return docs


def test_promote_writes_each_answer_and_keeps_edits_made_meanwhile(
    tmp_path, monkeypatch
):
    from ontos.commands import promote

    first, second = _two_drafts(tmp_path)
    monkeypatch.chdir(tmp_path)
    prompts = []

    def answer(prompt=""):
        prompts.append(prompt)
        if len(prompts) == 3:  # the first question about the second document
            assert "depends_on" in first.read_text(encoding="utf-8")
            with first.open("a", encoding="utf-8") as handle:
                handle.write("New work.\n")
        if len(prompts) == 4:
            raise KeyboardInterrupt
        return "y" if "Promote" in prompt else "b"

    monkeypatch.setattr("builtins.input", answer)

    assert promote.promote_command(promote.PromoteOptions()) == 130

    text = first.read_text(encoding="utf-8")
    assert "depends_on" in text
    assert text.endswith("New work.\n")
    assert "depends_on" not in second.read_text(encoding="utf-8")


def test_promote_uses_the_header_as_it_is_now(tmp_path, monkeypatch):
    from ontos.commands import promote
    from ontos.core.context import FileChangedError

    first, second = _two_drafts(tmp_path)
    third = tmp_path / "docs" / "c.md"
    third.write_text(second.read_text().replace("id: b", "id: c"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    finished = "---\nid: b\ntype: atom\nstatus: active\ndepends_on: [a, c]\n---\n"
    edited = "---\nid: c\ntype: atom\nstatus: draft\ndepends_on: [b]\n---\n"
    prompts = []

    def answer(prompt=""):
        prompts.append(prompt)
        if len(prompts) == 1:  # while the first document waits for an answer
            second.write_text(finished, encoding="utf-8")
        if len(prompts) == 3:  # during the questions about the third
            third.write_text(edited, encoding="utf-8")
        return "y" if "Promote" in prompt else "b"

    monkeypatch.setattr("builtins.input", answer)

    with pytest.raises(FileChangedError, match="c.md was edited"):
        promote.promote_command(promote.PromoteOptions())

    assert "depends_on" in first.read_text(encoding="utf-8")
    assert second.read_text(encoding="utf-8") == finished
    assert third.read_text(encoding="utf-8") == edited
