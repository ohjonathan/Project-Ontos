"""Tests for registry-based maintain command."""

import json
import os
import subprocess
import sys
import warnings
from types import SimpleNamespace
from pathlib import Path

from ontos.commands.maintain import (
    MaintainContext,
    MaintainOptions,
    MaintainTask,
    MaintainTaskRegistry,
    TaskResult,
    _condition_agents_stale,
    _condition_auto_consolidate,
    _parse_bool,
    _scan_docs,
    _task_check_links,
    _task_consolidate_logs,
    _task_curation_stats,
    _task_promote_check,
    _task_review_proposals,
    _task_sync_agents,
    list_registered_tasks,
    maintain_command,
)
from ontos.io.config import load_project_config
from ontos.ui.output import OutputHandler


def _init_project(tmp_path: Path) -> None:
    (tmp_path / ".ontos.toml").write_text("[ontos]\nversion = '3.0'\n", encoding="utf-8")
    (tmp_path / "docs").mkdir(exist_ok=True)


def _build_context(tmp_path: Path, **option_overrides) -> MaintainContext:
    options = MaintainOptions(**option_overrides)
    config = load_project_config(config_path=tmp_path / ".ontos.toml", repo_root=tmp_path)
    return MaintainContext(
        repo_root=tmp_path,
        config=config,
        options=options,
        output=OutputHandler(quiet=True),
    )


def test_default_registry_has_expected_order():
    assert list_registered_tasks() == [
        "migrate_untagged",
        "consolidate_logs",
        "regenerate_map",
        "health_check",
        "curation_stats",
        "promote_check",
        "review_proposals",
        "check_links",
        "sync_agents",
    ]


def test_maintain_skip_excludes_task(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    executed = []
    registry = MaintainTaskRegistry()
    registry.register(
        MaintainTask(
            name="first",
            order=10,
            description="first",
            run=lambda _ctx: executed.append("first") or TaskResult("success", "ok"),
        )
    )
    registry.register(
        MaintainTask(
            name="second",
            order=20,
            description="second",
            run=lambda _ctx: executed.append("second") or TaskResult("success", "ok"),
        )
    )

    exit_code = maintain_command(
        MaintainOptions(skip=["first"], quiet=True),
        registry=registry,
    )

    assert exit_code == 0
    assert executed == ["second"]


def test_maintain_error_isolation_runs_remaining_tasks(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    executed = []
    registry = MaintainTaskRegistry()
    registry.register(
        MaintainTask(
            name="fail_fast",
            order=10,
            description="fail",
            run=lambda _ctx: TaskResult("failed", "boom"),
        )
    )
    registry.register(
        MaintainTask(
            name="still_runs",
            order=20,
            description="runs",
            run=lambda _ctx: executed.append("still_runs") or TaskResult("success", "ok"),
        )
    )

    exit_code = maintain_command(MaintainOptions(quiet=True), registry=registry)

    assert exit_code == 1
    assert executed == ["still_runs"]


def test_maintain_exception_isolation_runs_remaining_tasks(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    executed = []
    registry = MaintainTaskRegistry()

    def _boom(_ctx):
        raise RuntimeError("unexpected")

    registry.register(
        MaintainTask(
            name="explode",
            order=10,
            description="explode",
            run=_boom,
        )
    )
    registry.register(
        MaintainTask(
            name="still_runs",
            order=20,
            description="runs",
            run=lambda _ctx: executed.append("still_runs") or TaskResult("success", "ok"),
        )
    )

    exit_code = maintain_command(MaintainOptions(quiet=True), registry=registry)

    assert exit_code == 5
    assert executed == ["still_runs"]


def test_maintain_json_distinguishes_findings_warnings_and_internal_failures(
    tmp_path, monkeypatch, capsys
):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    cases = [
        (TaskResult("failed", "diagnostic finding"), 1, "success", "findings"),
        (TaskResult("warnings", "warning only", exit_code=3), 3, "success", "warnings"),
    ]
    for task_result, expected_code, expected_status, expected_category in cases:
        registry = MaintainTaskRegistry()
        registry.register(
            MaintainTask(
                name="diagnostic",
                order=10,
                description="diagnostic",
                run=lambda _ctx, result=task_result: result,
            )
        )

        exit_code = maintain_command(
            MaintainOptions(json_output=True), registry=registry
        )
        captured = capsys.readouterr()
        payload = json.loads(captured.out)

        assert exit_code == payload["exit_code"] == expected_code
        assert payload["status"] == expected_status
        assert payload["result"]["status"] == expected_category
        assert payload["result"]["exit_category"] == expected_category
        assert captured.err == ""


def test_auto_consolidate_condition_respects_env(tmp_path, monkeypatch):
    _init_project(tmp_path)
    ctx = _build_context(tmp_path)

    monkeypatch.setenv("AUTO_CONSOLIDATE", "false")
    should_run, reason = _condition_auto_consolidate(ctx)
    assert should_run is False
    assert "disabled" in reason.lower()

    monkeypatch.setenv("AUTO_CONSOLIDATE", "true")
    should_run, _ = _condition_auto_consolidate(ctx)
    assert should_run is True


def test_maintain_consolidate_self_heals_generated_narrative_history(
    tmp_path, monkeypatch
):
    (tmp_path / ".ontos.toml").write_text(
        "[ontos]\n"
        "version = '3.0'\n"
        "[paths]\n"
        "docs_dir = 'docs'\n"
        "logs_dir = 'docs/logs'\n"
        "[workflow]\n"
        "log_retention_count = 1\n",
        encoding="utf-8",
    )
    logs_dir = tmp_path / "docs" / "logs"
    logs_dir.mkdir(parents=True)
    for day in (1, 2):
        (logs_dir / f"2020-01-0{day}-log-{day}.md").write_text(
            "---\n"
            f"id: log_{day}\n"
            "type: log\n"
            "event_type: chore\n"
            "impacts: []\n"
            "---\n"
            "## Goal\n"
            f"Maintain goal {day}\n",
            encoding="utf-8",
        )
    history_path = tmp_path / "docs" / "strategy" / "decision_history.md"
    history_path.parent.mkdir(parents=True)
    original_history = (
        "<!--\n"
        "GENERATED FILE - DO NOT EDIT MANUALLY\n"
        "Regenerated by: legacy history generator\n"
        "-->\n\n"
        "---\n"
        "id: decision_history\n"
        "type: strategy\n"
        "status: active\n"
        "depends_on: []\n"
        "---\n\n"
        "# Decision History\n\n"
        "Existing narrative content.\n"
    )
    history_path.write_text(original_history, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    preview = _task_consolidate_logs(_build_context(tmp_path))
    assert preview.changes == [
        "docs/logs/2020-01-01-log-1.md",
        "docs/strategy/decision_history.md",
    ]
    assert history_path.read_text(encoding="utf-8") == original_history
    assert len(list(logs_dir.glob("*.md"))) == 2
    assert not (tmp_path / "docs" / "archive").exists()

    result = _task_consolidate_logs(_build_context(tmp_path, apply=True))

    history = history_path.read_text(encoding="utf-8")
    assert result.status == "success"
    assert result.exit_code == 0
    assert result.message == "Consolidated 1 logs"
    assert result.metrics == {"retention_count": 1}
    assert history.startswith(original_history)
    assert history.count("## History Ledger") == 1
    assert (
        "| Date | Slug | Event | Decision / Outcome | Impacts | Archive Path |"
        in history
    )
    assert len(list(logs_dir.glob("*.md"))) == 1
    assert len(list((tmp_path / "docs" / "archive" / "logs").glob("*.md"))) == 1


def test_sync_agents_runs_only_for_an_outdated_block(tmp_path):
    _init_project(tmp_path)
    ctx = _build_context(tmp_path, apply=True)
    agents_path = tmp_path / "AGENTS.md"
    assert _condition_agents_stale(ctx) == (False, "AGENTS.md not found")

    hand_written = "# My own agent instructions\n\nDo not touch.\n"
    agents_path.write_text(hand_written, encoding="utf-8")
    should_run, reason = _condition_agents_stale(ctx)
    assert should_run is False
    assert "left unchanged" in reason
    # Even if the task is reached another way, the file stays as it is.
    assert _task_sync_agents(ctx).status == "success"
    assert agents_path.read_text(encoding="utf-8") == hand_written

    agents_path.write_text(
        hand_written
        + "\n<!-- ontos:start - Ontos rewrites this block. -->\nold\n<!-- ontos:end -->\n",
        encoding="utf-8",
    )
    assert _condition_agents_stale(ctx)[0] is True
    outdated = agents_path.read_text(encoding="utf-8")
    agents_path.chmod(0o444)
    for context in (ctx, _build_context(tmp_path)):
        result = _task_sync_agents(context)
        assert (result.status, result.changes) == ("warnings", [])
        assert "read-only" in result.message
    agents_path.chmod(0o644)
    assert _task_sync_agents(_build_context(tmp_path)).changes == ["AGENTS.md"]
    assert agents_path.read_text(encoding="utf-8") == outdated
    assert _task_sync_agents(ctx).status == "success"
    assert agents_path.read_text(encoding="utf-8").startswith(hand_written)
    assert _condition_agents_stale(ctx) == (False, "AGENTS.md is up to date")


def test_check_links_task_reports_broken_dependencies(tmp_path):
    _init_project(tmp_path)
    docs = tmp_path / "docs"
    (docs / "a.md").write_text(
        "---\nid: a\ntype: atom\nstatus: active\ndepends_on: [missing_doc]\n---\n",
        encoding="utf-8",
    )

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_check_links(ctx)

    assert result.status == "failed"
    assert result.metrics["broken_links"] == 1
    assert "broken references" in result.message.lower()


def test_check_links_task_uses_shared_link_diagnostics(tmp_path, monkeypatch):
    _init_project(tmp_path)
    (tmp_path / "docs" / "a.md").write_text("---\nid: a\ntype: atom\nstatus: active\n---\n", encoding="utf-8")
    ctx = _build_context(tmp_path, quiet=True)
    observed = {}

    def _fake_run_link_diagnostics(**kwargs):
        observed.update(kwargs)
        return SimpleNamespace(
            exit_code=0,
            load_warnings=[],
            broken_references=[],
            duplicates={},
            external_references=[],
            parse_failed_candidates=[],
            orphans=[],
            file_dependencies=[],
            summary=SimpleNamespace(
                broken_references=0,
                orphans=0,
                external_references=0,
                duplicate_ids=0,
                load_warnings=0,
                file_dependencies=0,
                unallowlisted_file_dependencies=0,
            ),
        )

    monkeypatch.setattr("ontos.commands.maintain.run_link_diagnostics", _fake_run_link_diagnostics)
    result = _task_check_links(ctx)

    assert result.status == "success"
    assert observed["include_body"] is True
    assert observed["include_external_scope_resolution"] is True


def test_check_links_task_reports_broken_body_references(tmp_path):
    _init_project(tmp_path)
    (tmp_path / "docs" / "a.md").write_text(
        "---\nid: a\ntype: atom\nstatus: active\n---\n"
        "See [[missing_body_doc]].\n",
        encoding="utf-8",
    )

    result = _task_check_links(_build_context(tmp_path, quiet=True))

    assert result.status == "failed"
    assert result.exit_code == 1
    assert result.metrics["broken_links"] == 1
    assert any("missing_body_doc" in detail for detail in result.details)


def test_maintain_scan_docs_default_scope_excludes_internal(tmp_path):
    _init_project(tmp_path)
    (tmp_path / "docs" / "a.md").write_text("---\nid: docs_only\ntype: atom\nstatus: active\n---\n")
    (tmp_path / ".ontos-internal").mkdir()
    (tmp_path / ".ontos-internal" / "b.md").write_text("---\nid: internal_only\ntype: atom\nstatus: active\n---\n")

    ctx = _build_context(tmp_path, quiet=True)
    paths = _scan_docs(ctx)

    names = {p.name for p in paths}
    assert "a.md" in names
    assert "b.md" not in names


def test_maintain_scan_docs_library_scope_includes_internal(tmp_path):
    _init_project(tmp_path)
    (tmp_path / "docs" / "a.md").write_text("---\nid: docs_only\ntype: atom\nstatus: active\n---\n")
    (tmp_path / ".ontos-internal").mkdir()
    (tmp_path / ".ontos-internal" / "b.md").write_text("---\nid: internal_only\ntype: atom\nstatus: active\n---\n")

    ctx = _build_context(tmp_path, quiet=True, scope="library")
    paths = _scan_docs(ctx)

    names = {p.name for p in paths}
    assert "a.md" in names
    assert "b.md" in names


def test_curation_stats_task_counts_l0_l1_l2(tmp_path):
    _init_project(tmp_path)
    docs = tmp_path / "docs"
    (docs / "untagged.md").write_text("# no frontmatter\n", encoding="utf-8")
    (docs / "stub.md").write_text(
        "---\nid: stub\ntype: atom\nstatus: pending_curation\n---\n",
        encoding="utf-8",
    )
    (docs / "full.md").write_text(
        "---\nid: full\ntype: atom\nstatus: active\ndepends_on: [stub]\n---\n",
        encoding="utf-8",
    )

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_curation_stats(ctx)

    assert result.status == "success"
    assert result.metrics["l0"] == 1
    assert result.metrics["l1"] == 1
    assert result.metrics["l2"] == 1
    assert result.metrics["total"] == 3


def test_curation_stats_dry_run_skips_disk_scan(tmp_path, monkeypatch):
    _init_project(tmp_path)
    ctx = _build_context(tmp_path, quiet=True, dry_run=True)

    def _should_not_scan(_ctx):
        raise AssertionError("dry-run should not scan documents")

    monkeypatch.setattr("ontos.commands.maintain._scan_docs", _should_not_scan)
    result = _task_curation_stats(ctx)

    assert result.status == "success"
    assert "would report" in result.message.lower()


def test_review_proposals_reports_without_prompting(tmp_path, monkeypatch):
    _init_project(tmp_path)
    proposal_dir = tmp_path / ".ontos-internal" / "strategy" / "proposals" / "v3.2.2"
    proposal_dir.mkdir(parents=True, exist_ok=True)
    (proposal_dir / "sample.md").write_text(
        "---\nid: v3_2_2_sample\nstatus: draft\ntype: strategy\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "builtins.input",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("input() should not be called")),
    )

    ctx = _build_context(tmp_path, quiet=True, dry_run=False)
    result = _task_review_proposals(ctx)

    assert result.status == "success"
    assert result.metrics["draft_proposals"] == 1
    assert "manually" in result.message.lower()


def test_maintain_json_reports_skipped_tasks(tmp_path, monkeypatch, capsys):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    registry = MaintainTaskRegistry()
    registry.register(
        MaintainTask(
            name="conditional",
            order=10,
            description="conditional",
            condition=lambda _ctx: (False, "not needed"),
            run=lambda _ctx: TaskResult("success", "should not run"),
        )
    )

    exit_code = maintain_command(
        MaintainOptions(json_output=True, quiet=True),
        registry=registry,
    )
    assert exit_code == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["data"]["summary"]["skipped"] == 1
    assert payload["data"]["tasks"][0]["status"] == "skipped"
    assert "details" in payload["data"]["tasks"][0]


def test_maintain_skip_accepts_comma_separated_list(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    executed = []
    registry = MaintainTaskRegistry()
    registry.register(
        MaintainTask(
            name="first",
            order=10,
            description="first",
            run=lambda _ctx: executed.append("first") or TaskResult("success", "ok"),
        )
    )
    registry.register(
        MaintainTask(
            name="second",
            order=20,
            description="second",
            run=lambda _ctx: executed.append("second") or TaskResult("success", "ok"),
        )
    )

    exit_code = maintain_command(
        MaintainOptions(skip=["first,second"], quiet=True),
        registry=registry,
    )

    assert exit_code == 0
    assert executed == []


def test_maintain_lists_changes_and_writes_only_with_apply(tmp_path, monkeypatch, capsys):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    note = tmp_path / "docs" / "note.md"
    note.write_text("# Note\n", encoding="utf-8")

    for options in (
        MaintainOptions(json_output=True),
        MaintainOptions(json_output=True, dry_run=True, apply=True),
    ):
        maintain_command(options)
        data = json.loads(capsys.readouterr().out)["data"]
        assert data["applied"] is False
        assert data["tasks"][0]["changes"] == ["docs/note.md"]
        assert note.read_text(encoding="utf-8") == "# Note\n"

    maintain_command(MaintainOptions(json_output=True, apply=True))
    assert json.loads(capsys.readouterr().out)["data"]["applied"] is True
    assert "id: note" in note.read_text(encoding="utf-8")


def test_scaffold_preview_reports_what_would_fail(tmp_path):
    from ontos.commands.maintain import _task_migrate_untagged

    _init_project(tmp_path)
    (tmp_path / "docs" / "good.md").write_text("# Good\n", encoding="utf-8")
    broken = tmp_path / "docs" / "broken.md"
    broken.write_text("---\ntitle: Setup: part 2\n---\n", encoding="utf-8")

    for apply in (False, True):
        result = _task_migrate_untagged(_build_context(tmp_path, apply=apply))
        assert result.status == "failed"
        assert result.exit_code == 1  # the user can fix it, so not internal
        assert "broken.md" in result.message
        assert result.changes == ["docs/good.md"]
    assert broken.read_text(encoding="utf-8") == "---\ntitle: Setup: part 2\n---\n"


def test_preview_says_that_a_generated_agents_file_is_converted(tmp_path):
    _init_project(tmp_path)
    (tmp_path / "AGENTS.md").write_text(
        "# AGENTS.md\n\nThis project uses **Ontos** for documentation management.\n\n"
        "Generated by Ontos v5.0.2 on 2026-07-15 02:20:00 UTC\n\n"
        "## Trigger Phrases\n",
        encoding="utf-8",
    )

    result = _task_sync_agents(_build_context(tmp_path))

    assert result.changes == ["AGENTS.md"]
    assert "AGENTS.md.bak" in result.message
    assert not (tmp_path / "AGENTS.md.bak").exists()


def test_maintain_dry_run_cli_executes(tmp_path):
    _init_project(tmp_path)
    (tmp_path / "docs" / "doc.md").write_text(
        "---\nid: sample\ntype: atom\nstatus: active\n---\n",
        encoding="utf-8",
    )
    project_root = Path(__file__).resolve().parents[2]

    result = subprocess.run(
        [sys.executable, "-m", "ontos", "maintain", "--dry-run"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(project_root),
        },
    )

    assert result.returncode == 0
    assert "maintenance" in result.stdout.lower()


def test_parse_bool_warns_on_empty_and_unknown():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert _parse_bool("", default=True) is True
        assert _parse_bool("maybe", default=False) is False

    messages = [str(item.message) for item in caught]
    assert any("Unrecognized boolean value" in msg and "''" in msg for msg in messages)
    assert any("Unrecognized boolean value" in msg and "'maybe'" in msg for msg in messages)


def test_parse_bool_valid_values_emit_no_warning():
    valid_cases = [
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("false", False),
        ("no", False),
        ("off", False),
    ]

    for raw, expected in valid_cases:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert _parse_bool(raw, default=not expected) is expected
        assert not caught


def test_maintain_invalid_task_status_becomes_failed(tmp_path, monkeypatch, capsys):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    registry = MaintainTaskRegistry()
    registry.register(
        MaintainTask(
            name="bad_status",
            order=10,
            description="bad",
            run=lambda _ctx: TaskResult(status="unexpected", message="oops"),  # type: ignore[arg-type]
        )
    )

    exit_code = maintain_command(
        MaintainOptions(json_output=True, quiet=True),
        registry=registry,
    )

    assert exit_code == 5
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "error"
    assert payload["result"]["exit_category"] == "internal"
    assert captured.err == ""
    assert payload["data"]["tasks"][0]["status"] == "failed"
    assert "invalid task status" in payload["data"]["tasks"][0]["details"][0]


def test_promote_check_task_reports_promotable_docs(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    docs = tmp_path / "docs"
    # L0 scaffold document — not promotable (missing depends_on for atom)
    (docs / "scaffold.md").write_text(
        "---\nid: scaffold_doc\ntype: atom\nstatus: scaffold\n---\n",
        encoding="utf-8",
    )
    # L2 full document — not a candidate
    (docs / "full.md").write_text(
        "---\nid: full_doc\ntype: atom\nstatus: active\ndepends_on: [scaffold_doc]\n---\n",
        encoding="utf-8",
    )

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_promote_check(ctx)

    assert result.status == "failed"
    assert "1 candidates" in result.message


def test_promote_check_dry_run_skips_scan(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    ctx = _build_context(tmp_path, quiet=True, dry_run=True)

    monkeypatch.setattr(
        "ontos.commands.promote._run_promote_command",
        lambda _opts: (_ for _ in ()).throw(AssertionError("dry-run should not call promote")),
    )
    result = _task_promote_check(ctx)

    assert result.status == "success"
    assert "would run" in result.message.lower()


def test_promote_check_reports_failure(tmp_path, monkeypatch):
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    ctx = _build_context(tmp_path, quiet=True)
    monkeypatch.setattr(
        "ontos.commands.promote._run_promote_command",
        lambda _opts: (1, "Document load failed"),
    )
    result = _task_promote_check(ctx)
    assert result.status == "failed"
    assert "Document load failed" in result.message


def test_promote_check_uses_repo_root_not_cwd(tmp_path, monkeypatch):
    """Regression: promote_check must use ctx.repo_root, not process CWD."""
    _init_project(tmp_path)
    docs = tmp_path / "docs"
    (docs / "candidate.md").write_text(
        "---\nid: candidate\ntype: atom\nstatus: scaffold\n---\n",
        encoding="utf-8",
    )

    # Set CWD to a completely different directory
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_promote_check(ctx)

    # Should succeed scanning tmp_path, not fail looking for project at other_dir
    assert result.status == "failed"
    assert "candidates" in result.message


def test_promote_check_excludes_non_ready_from_ready_count(tmp_path, monkeypatch):
    """Non-promotable L0/L1 docs should not be counted as 'ready'."""
    _init_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    docs = tmp_path / "docs"

    # L0 atom without depends_on — NOT ready (has blocker)
    (docs / "blocked.md").write_text(
        "---\nid: blocked\ntype: atom\nstatus: scaffold\n---\n",
        encoding="utf-8",
    )
    # L1 kernel — ready (kernels don't need depends_on)
    (docs / "ready_kernel.md").write_text(
        "---\nid: ready_kernel\ntype: kernel\nstatus: pending_curation\n---\n",
        encoding="utf-8",
    )

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_promote_check(ctx)

    assert result.status == "failed"
    # Should report 1 ready out of 2 candidates
    assert "1 ready for promotion" in result.message
    assert "2 candidates" in result.message



def test_consolidate_preview_lists_the_logs_next_to_a_refused_one(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".ontos.toml").write_text(
        "[workflow]\nlog_retention_count = 1\n", encoding="utf-8"
    )
    logs = tmp_path / "docs" / "logs"
    logs.mkdir(parents=True)
    text = "---\nid: log_{0}\ntype: log\nevent_type: chore\n---\n## Goal\nGoal {0}\n"
    for day in (1, 3, 4):
        (logs / f"2020-01-0{day}-x.md").write_text(text.format(day), encoding="utf-8")
    (tmp_path / "elsewhere.md").write_text(text.format(2), encoding="utf-8")
    (logs / "2020-01-02-x.md").symlink_to(tmp_path / "elsewhere.md")

    preview = _task_consolidate_logs(_build_context(tmp_path, quiet=True))

    assert preview.status == "failed"
    assert set(preview.changes) == {
        "docs/logs/2020-01-01-x.md",
        "docs/logs/2020-01-03-x.md",
        "docs/strategy/decision_history.md",
    }


def test_sync_agents_preview_reports_a_file_outside_the_project(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _init_project(project)
    outside = tmp_path / "shared.md"
    outside.write_text(
        "<!-- ontos:start - Ontos rewrites this block. -->\nold\n<!-- ontos:end -->\n",
        encoding="utf-8",
    )
    (project / "AGENTS.md").symlink_to(outside)

    for options in ({}, {"apply": True}):
        result = _task_sync_agents(_build_context(project, **options))
        assert (result.status, result.changes) == ("failed", [])
        assert "must be within" in result.message


def test_check_links_task_reports_unallowlisted_file_dependencies(tmp_path):
    """(#140 review) Exit 1 caused by unallowlisted file deps must name the
    cause in the message and list the offending deps in details."""
    _init_project(tmp_path)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "real.py").write_text("code", encoding="utf-8")
    (tmp_path / "docs" / "handoff.md").write_text(
        "---\nid: handoff_doc\ntype: atom\nstatus: active\n"
        "depends_on: [tools/real.py]\n---\n",
        encoding="utf-8",
    )

    ctx = _build_context(tmp_path, quiet=True)
    result = _task_check_links(ctx)

    assert result.status == "failed"
    assert result.metrics["broken_links"] == 0
    assert result.metrics["unallowlisted_file_dependencies"] == 1
    assert "unallowlisted_file_deps=1" in result.message
    assert any("tools/real.py" in line for line in result.details)


def test_maintain_after_init_has_no_deprecation_warnings(tmp_path, monkeypatch):
    """`ontos init` creates docs/archive/, which is not a legacy layout."""
    from ontos.commands.init import InitOptions, _run_init_command
    from ontos.core import paths

    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(paths, "_deprecation_warned", set())
    _run_init_command(InitOptions(path=tmp_path, skip_hooks=True, no_scaffold=True))

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        result = _task_consolidate_logs(_build_context(tmp_path, quiet=True))

    assert result.status == "success"
