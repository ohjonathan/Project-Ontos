"""IDs: which one a file gets, keeps or may not take."""

import sys
from pathlib import Path

import pytest

from tests.commands.test_rename import _init_git_repo, _init_repo, _run_ontos, _write_doc
from tests.commands.test_scaffold_parity import _init_scaffold_workspace, _scaffold
from tests.commands.test_promote_parity import _two_drafts


def test_rename_stops_when_a_file_without_an_id_would_lose_its_name(tmp_path: Path):
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    _write_doc(docs / "target.md", "index")
    _write_doc(docs / "api" / "index.md", None)
    _write_doc(docs / "reader.md", "reader", depends_on="[index, api_index]")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "index", "overview", "--apply")

    assert result.returncode == 2
    assert str(Path("api") / "index.md") in result.stderr
    assert "id: index\n" in (docs / "target.md").read_text(encoding="utf-8")
    assert _run_ontos(tmp_path, "map").returncode == 0


@pytest.mark.parametrize("first, second", [("api", "guides"), ("guides", "api")])
def test_scaffold_stops_when_the_other_file_would_lose_its_id(
    tmp_path: Path, capsys, first: str, second: str
) -> None:
    from ontos.core.config import OntosConfig
    from ontos.io.scan_scope import load_all_documents

    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    files = [docs / folder / "index.md" for folder in (first, second)]
    for path in files:
        path.parent.mkdir()
        path.write_text("# Hello\n", encoding="utf-8")
    (docs / "uses.md").write_text(
        "---\nid: uses\ntype: atom\ndepends_on: [api_index, guides_index]\n---\n",
        encoding="utf-8",
    )

    assert _scaffold(tmp_path, files[0])[0] == 2
    assert f"{second}_index" in "".join(capsys.readouterr())
    assert files[0].read_text(encoding="utf-8") == "# Hello\n"

    assert _scaffold(tmp_path, *files)[0] == 0
    assert set(load_all_documents(tmp_path, OntosConfig())) == {
        "api_index", "guides_index", "uses"
    }


def test_promote_check_names_files_without_an_id(tmp_path, monkeypatch, capsys):
    from ontos.commands.promote import PromoteOptions, promote_command

    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    for folder in ("api", "guides"):
        path = tmp_path / "docs" / folder / "index.md"
        path.parent.mkdir(parents=True)
        path.write_text("# Hello\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert promote_command(PromoteOptions(check=True)) == 1

    shown = capsys.readouterr().out
    assert "docs/api/index.md" in shown and "docs/guides/index.md" in shown


@pytest.mark.parametrize(
    "document",
    [
        "---\ntitle: Reader\ntags: [guide]\n...\n\n# Reader\n",
        "---\ntitle: Reader\n\n# Reader\n",
        "---\r\ntitle: Reader\r\n ---\r\n# Reader\r\n",
        '+++\ntitle = "Reader"\n+++\n# Reader\n',
    ],
    ids=["dots", "not closed", "indented", "toml"],
)
def test_an_unclear_header_is_refused(document):
    from ontos.core.frontmatter_edit import add_header_fields

    with pytest.raises(ValueError, match="header"):
        add_header_fields(document, {"id": "guide"})


def test_a_line_at_the_top_is_not_a_header():
    from ontos.core.frontmatter_edit import add_header_fields

    text = "---\n\nNote: only a line.\n"
    assert add_header_fields(text, {"id": "guide"}) == f"---\nid: guide\n---\n\n{text}"


@pytest.mark.parametrize("value", ["", '""', '"not valid!"', "42"])
def test_scaffold_reports_an_id_that_is_not_valid(tmp_path: Path, value: str) -> None:
    _init_scaffold_workspace(tmp_path)
    path = tmp_path / "docs" / "note.md"
    path.write_text(f"---\nid: {value}\n---\n# Note\n", encoding="utf-8")

    exit_code, options = _scaffold(tmp_path)

    assert exit_code == 2
    assert "note.md" in options.runtime_failures[0]


def test_hidden_folders_are_skipped_below_a_folder_named_ontos(tmp_path: Path) -> None:
    root = tmp_path / "my.ontos"
    root.mkdir()
    _init_scaffold_workspace(root)
    for name in (".github/PULL.md", ".ontos-internal/note.md", "docs/note.md"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("# Hello\n", encoding="utf-8")

    _, options = _scaffold(root, root)

    shown = {path.relative_to(root.resolve()).as_posix() for path in options.changed}
    assert shown == {".ontos-internal/note.md", "docs/note.md"}


@pytest.mark.parametrize("name", ["getting-started", "Setup", "v1.2", "2025-01-01"])
def test_scaffold_writes_the_file_name_if_it_is_a_valid_id(tmp_path: Path, name: str) -> None:
    from ontos.io.yaml import parse_frontmatter_content

    _init_scaffold_workspace(tmp_path)
    path = tmp_path / "docs" / f"{name}.md"
    path.write_text("# Hello\n", encoding="utf-8")

    assert _scaffold(tmp_path)[0] == 0
    header, _ = parse_frontmatter_content(path.read_text(encoding="utf-8"))
    assert header["id"] == name


def test_stub_never_replaces_a_file_that_just_appeared(tmp_path, monkeypatch):
    from ontos.commands import stub
    from ontos.core.errors import OntosUserError

    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    target = tmp_path / "docs" / "new.md"
    target.parent.mkdir()
    load_all_documents = stub.load_all_documents

    def slow_load(*args, **kwargs):
        target.write_text("Saved by an editor.\n", encoding="utf-8")
        return load_all_documents(*args, **kwargs)

    monkeypatch.setattr(stub, "load_all_documents", slow_load)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(OntosUserError) as caught:
        stub.stub_command(
            stub.StubOptions(goal="Goal", doc_type="atom", id="fresh", output=target)
        )

    assert caught.value.code == "E_FILE_EXISTS"
    assert target.read_text(encoding="utf-8") == "Saved by an editor.\n"


def test_init_names_the_files_it_could_not_scaffold(tmp_path, capsys):
    from ontos.commands.init import _run_scaffold

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "good.md").write_text("# Good\n", encoding="utf-8")
    (docs / "broken.md").write_text("---\ntitle: [a\n---\n", encoding="utf-8")

    _run_scaffold(tmp_path, [docs])

    shown = capsys.readouterr().err
    assert f"{Path('docs/broken.md')}: Invalid YAML" in shown


def test_promote_refuses_a_header_edited_meanwhile(tmp_path, monkeypatch, capsys):
    from ontos.cli import main

    _, second = _two_drafts(tmp_path)
    prompts = []

    def answer(prompt=""):
        prompts.append(prompt)
        if len(prompts) == 4:  # "Promote this document?" for the second one
            second.write_text(
                "---\nid: b\ntype: atom\nstatus: active\n---\n", encoding="utf-8"
            )
        return "y" if "Promote" in prompt else "b"

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "argv", ["ontos", "promote"])
    monkeypatch.chdir(tmp_path)

    assert main() == 2

    captured = capsys.readouterr()
    assert "Promoted: a" in captured.out
    assert "run the command again" in captured.err
    assert "status: active" in second.read_text(encoding="utf-8")


def test_scaffold_says_why_it_stopped(tmp_path, monkeypatch, capsys):
    from ontos.cli import main

    monkeypatch.setattr("ontos.commands.scaffold.find_project_root", lambda: (_ for _ in ()).throw(FileNotFoundError("No Ontos project found.")))
    monkeypatch.setattr(sys, "argv", ["ontos", "scaffold"])
    assert main() == 2
    assert "No Ontos project" in capsys.readouterr().err


@pytest.mark.parametrize("other", ["", '+++\ntitle = "x"\n+++\n', "---\ntitle: x\n...\n"])
def test_a_file_that_scaffold_leaves_alone_does_not_stop_the_others(tmp_path, other):
    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    (docs / "api").mkdir()
    (docs / "index.md").write_text("# Home\n", encoding="utf-8")
    (docs / "api/index.md").write_text(other, encoding="utf-8")
    (docs / "other.md").write_text("# Other\n", encoding="utf-8")
    (docs / "uses.md").write_text(
        "---\nid: uses\ntype: atom\ndepends_on: [api_index]\n---\n", encoding="utf-8"
    )

    exit_code, options = _scaffold(tmp_path)

    assert exit_code == 2
    assert [path.name for path in options.changed] == ["other.md"]
    assert (docs / "index.md").read_text(encoding="utf-8") == "# Home\n"
    assert any("add `id: api_index`" in reason for reason in options.runtime_failures)


@pytest.mark.parametrize(
    "document",
    [
        '+++\n# front matter\ntitle = "Post"\n+++\n',
        "+++\n[cascade]\n  draft = true\n+++\n",
        "+++\n+++\n",
        '+++\r\n\r\n"title" = "Post"\r\n+++\r\n',
    ],
)
def test_every_toml_header_is_refused(document):
    from ontos.core.frontmatter_edit import add_header_fields

    with pytest.raises(ValueError, match="header"):
        add_header_fields(document, {"id": "guide"})


@pytest.mark.parametrize("text", ["---\n# Title\n\nStatus: draft\n", "+++ b/file\n"])
def test_an_ordinary_first_line_is_not_a_header(text):
    from ontos.core.frontmatter_edit import add_header_fields

    assert add_header_fields(text, {"id": "guide"}).endswith(text)


@pytest.mark.parametrize("text, code", [
    ("Call `token_setup()` first.\n", 0),
    ("See en_setup_old.\n", 0),
    ("See en_setup.\n", 2),
    ("[[en_setup]]\n", 2),
])
def test_part_of_a_longer_word_is_not_a_reference(tmp_path, text, code):
    _init_scaffold_workspace(tmp_path)
    docs = tmp_path / "docs"
    for folder in ("en", "de"):
        (docs / folder).mkdir()
        (docs / folder / "setup.md").write_text("# Setup\n", encoding="utf-8")
    (docs / "auth.md").write_text(text, encoding="utf-8")

    assert _scaffold(tmp_path, docs / "de")[0] == code


def test_promote_check_shows_the_path_of_a_file_without_an_id(tmp_path, monkeypatch, capsys):
    from ontos.commands.promote import PromoteOptions, promote_command

    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    for folder in ("", "api"):
        path = tmp_path / "docs" / folder / "index.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\ntype: atom\n---\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    promote_command(PromoteOptions(check=True, files=[tmp_path / "docs" / "index.md"]))

    assert "] docs/index.md " in capsys.readouterr().out


@pytest.mark.parametrize("output", ["docs", "docs/link.md"])
def test_stub_output_that_exists_is_a_usage_error(tmp_path, monkeypatch, output):
    from ontos.commands.stub import StubOptions, stub_command
    from ontos.core.errors import OntosUserError

    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a.md").write_text("# A\n", encoding="utf-8")
    (tmp_path / "docs/link.md").symlink_to("a.md")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(OntosUserError) as caught:
        stub_command(StubOptions(goal="g", doc_type="atom", id="dd", output=Path(output)))

    assert caught.value.code == "E_FILE_EXISTS"


@pytest.mark.parametrize(
    "text, code",
    [
        ("See the table api_index_table.\n", 0),
        ("See [[api_index]].\n", 2),
        ("See api_index.\n", 2),
        ("\ub0b4\uc6a9\uc740 api_index\ub97c \ucc38\uace0.\n", 2),  # Korean
        ("\u8bf7\u770bapi_index\u3002\n", 2),  # Chinese
    ],
)
def test_only_the_whole_id_counts_as_a_reference(tmp_path, text, code):
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    _write_doc(docs / "target.md", "index")
    _write_doc(docs / "api" / "index.md", None)
    (docs / "db.md").write_text(text, encoding="utf-8")
    _init_git_repo(tmp_path)

    result = _run_ontos(tmp_path, "rename", "index", "overview", "--apply")

    assert result.returncode == code, result.stderr


def test_rename_leaves_links_to_files(tmp_path):
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    _write_doc(docs / "design.md", "design")
    home = docs / "home.md"
    files = "[a](design.md) [b](../docs/design.md#x) [c](./design.md) [d](../pages/design)\n"
    home.write_text(f"{files}[e](design#x) [f](<design>) [[design]]\n", encoding="utf-8")
    _init_git_repo(tmp_path)

    preview = _run_ontos(tmp_path, "rename", "design", "plan")
    result = _run_ontos(tmp_path, "rename", "design", "plan", "--apply")

    assert result.returncode == 0, result.stderr
    assert "design.md ->" not in preview.stdout
    assert preview.stdout.count("a link to a file, which keeps its name") == 4
    assert home.read_text(encoding="utf-8") == f"{files}[e](plan#x) [f](<plan>) [[plan]]\n"


def test_rename_does_not_count_a_file_that_it_leaves(tmp_path):
    _init_repo(tmp_path)
    docs = tmp_path / "docs"
    _write_doc(docs / "design.md", "design")
    (docs / "home.md").write_text("[a](design.md)\n", encoding="utf-8")
    _init_git_repo(tmp_path)

    preview = _run_ontos(tmp_path, "rename", "design", "plan")
    result = _run_ontos(tmp_path, "rename", "design", "plan", "--apply")

    assert "Planned file edits: 1" in preview.stdout
    assert "(1 file(s) updated)" in result.stdout
    assert (docs / "home.md").read_text(encoding="utf-8") == "[a](design.md)\n"


@pytest.mark.parametrize("encoding, code", [("utf-8-sig", 0), ("utf-16", 2), ("cp1252", 2)])
def test_ontosignore_saved_by_a_windows_editor(tmp_path, encoding, code):
    _init_repo(tmp_path)
    (tmp_path / "docs" / "priv\u00e9").mkdir(parents=True)
    page = tmp_path / "docs" / "priv\u00e9" / "a.md"
    page.write_text("# Mine\n", encoding="utf-8")
    (tmp_path / ".ontosignore").write_bytes("priv\u00e9/*\n".encode(encoding))

    result = _run_ontos(tmp_path, "scaffold", "--apply")

    assert result.returncode == code, result.stderr
    assert code == 0 or ".ontosignore is not UTF-8" in result.stdout + result.stderr
    assert page.read_text(encoding="utf-8") == "# Mine\n"
    if code:
        for command in (["promote", "--check"], ["schema-migrate", "--check"]):
            result = _run_ontos(tmp_path, *command)
            assert result.returncode == code, command
            assert ".ontosignore is not UTF-8" in result.stdout + result.stderr
