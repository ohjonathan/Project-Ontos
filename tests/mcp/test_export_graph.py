import json

import pytest

from ontos.core.errors import OntosUserError
from ontos.mcp import tools

from tests.mcp_helpers import build_cache, create_workspace


def test_export_graph_summary_and_full_payloads(tmp_path):
    cache = build_cache(create_workspace(tmp_path))

    summary_payload = tools.export_graph(cache, summary_only=True)
    full_payload = tools.export_graph(cache, summary_only=False)

    assert isinstance(summary_payload, dict)
    assert summary_payload["summary"]["total_documents"] == 8
    assert isinstance(summary_payload["graph"]["nodes"][0], dict)
    assert "validation" in full_payload
    assert full_payload["schema_version"] == "ontos-export-v1"


def test_export_graph_file_write_takes_precedence(tmp_path):
    root = create_workspace(tmp_path)
    cache = build_cache(root)

    payload = tools.export_graph(
        cache,
        summary_only=False,
        export_to_file="exports/graph.json",
    )

    export_path = root / "exports/graph.json"
    assert payload == {
        "success": True,
        "path": "exports/graph.json",
        "doc_count": 8,
    }
    written = json.loads(export_path.read_text(encoding="utf-8"))
    assert written["schema_version"] == "ontos-export-v1"


@pytest.mark.parametrize("target", ["docs/kernel.md", "package.json", ".git/new.json", ".GIT/new.json", "new.md"])
def test_export_graph_only_creates_new_json_files(tmp_path, target):
    root = create_workspace(tmp_path)
    (root / "package.json").write_text('{"name": "mine"}', encoding="utf-8")
    (root / ".git").mkdir(exist_ok=True)
    before = {
        path: path.read_bytes() for path in root.rglob("*") if path.is_file()
    }

    with pytest.raises(OntosUserError):
        tools.export_graph(build_cache(root), export_to_file=target)

    after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    assert after == before


def test_export_graph_writes_dates_from_headers(tmp_path):
    root = create_workspace(tmp_path)
    (root / "docs/dated.md").write_text(
        "---\nid: dated\ntype: atom\ndecision_summary: 2026-01-02\n---\n", encoding="utf-8"
    )

    tools.export_graph(build_cache(root), summary_only=False, export_to_file="new.json")

    assert "2026-01-02" in json.dumps(json.loads((root / "new.json").read_text()))


def test_a_failed_export_leaves_nothing_behind(tmp_path, monkeypatch):
    from ontos.core import context

    root = create_workspace(tmp_path)
    cache = build_cache(root)

    def failing_sync(fd):
        raise OSError("disk full")

    monkeypatch.setattr(context.os, "fsync", failing_sync)
    with pytest.raises(OSError, match="disk full"):
        tools.export_graph(cache, export_to_file="new.json")

    assert not (root / "new.json").exists()


@pytest.mark.parametrize("target", ["folder.json", "docs/kernel.md/new.json"])
def test_export_graph_names_a_target_it_cannot_create(tmp_path, target):
    root = create_workspace(tmp_path)
    (root / "folder.json").mkdir()

    with pytest.raises(OntosUserError) as caught:
        tools.export_graph(build_cache(root), export_to_file=target)

    assert caught.value.code == "E_INVALID_PATH"
