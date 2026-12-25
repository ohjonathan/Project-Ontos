"""Composable weekly maintenance runner.

Implements the `ontos maintain` command using a task registry so maintenance
steps can be extended without rewriting command orchestration.
"""

from __future__ import annotations

import os
import re
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Literal, Optional, Sequence, Tuple, cast

import ontos
from ontos.core.config import ConfigError, OntosConfig
from ontos.core.curation import CurationLevel, detect_curation_level
from ontos.core.errors import OntosUserError
from ontos.core.link_diagnostics import run_link_diagnostics
from ontos.io.config import load_project_config
from ontos.io.files import find_project_root
from ontos.io.scan_scope import collect_scoped_documents, resolve_scan_scope
from ontos.ui.json_output import ExitCode, emit_command_error, emit_command_success
from ontos.ui.output import OutputHandler

STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_WARNINGS = "warnings"
STATUS_SKIPPED = "skipped"
TaskStatus = Literal["success", "failed", "warnings", "skipped"]


@dataclass
class MaintainOptions:
    """Configuration for maintain command."""

    verbose: bool = False
    dry_run: bool = False
    apply: bool = False
    fix_frontmatter_enums: bool = False
    skip: List[str] = field(default_factory=list)
    quiet: bool = False
    json_output: bool = False
    scope: Optional[str] = None

    @property
    def changes_files(self) -> bool:
        """Whether tasks may change the user's files, or only list the changes."""
        return self.apply and not self.dry_run


@dataclass
class TaskResult:
    """Result returned by each task."""

    status: TaskStatus
    message: str
    details: List[str] = field(default_factory=list)
    metrics: Dict[str, int] = field(default_factory=dict)
    exit_code: int = 0
    changes: List[str] = field(default_factory=list)  # files changed, or to change


@dataclass(frozen=True)
class MaintainTask:
    """Maintenance task definition."""

    name: str
    order: int
    description: str
    run: Callable[["MaintainContext"], TaskResult]
    condition: Optional[Callable[["MaintainContext"], Tuple[bool, str]]] = None


@dataclass
class TaskExecution:
    """Execution record for one task."""

    name: str
    status: TaskStatus
    message: str
    details: List[str] = field(default_factory=list)
    metrics: Dict[str, int] = field(default_factory=dict)
    duration_ms: int = 0
    exit_code: int = 0
    changes: List[str] = field(default_factory=list)


@dataclass
class MaintainContext:
    """Shared execution context for all maintenance tasks."""

    repo_root: Path
    config: OntosConfig
    options: MaintainOptions
    output: OutputHandler


class MaintainTaskRegistry:
    """Registry for maintain tasks."""

    def __init__(self) -> None:
        self._tasks: Dict[str, MaintainTask] = {}

    def register(self, task: MaintainTask) -> None:
        """Register one task by name."""
        if task.name in self._tasks:
            raise ValueError(f"Task '{task.name}' is already registered")
        self._tasks[task.name] = task

    def ordered_tasks(self) -> List[MaintainTask]:
        """Return tasks in deterministic execution order."""
        return sorted(self._tasks.values(), key=lambda t: t.order)

    def names(self) -> List[str]:
        """Return all registered task names in execution order."""
        return [task.name for task in self.ordered_tasks()]


# NOTE: This registry is intentionally scoped to `ontos maintain` only.
# It is not yet a project-wide orchestration precedent for other commands.
DEFAULT_TASK_REGISTRY = MaintainTaskRegistry()


def register_maintain_task(
    name: str,
    order: int,
    description: str,
    condition: Optional[Callable[[MaintainContext], Tuple[bool, str]]] = None,
) -> Callable[[Callable[[MaintainContext], TaskResult]], Callable[[MaintainContext], TaskResult]]:
    """Decorator for registry-backed maintenance tasks."""

    def decorator(func: Callable[[MaintainContext], TaskResult]) -> Callable[[MaintainContext], TaskResult]:
        DEFAULT_TASK_REGISTRY.register(
            MaintainTask(
                name=name,
                order=order,
                description=description,
                run=func,
                condition=condition,
            )
        )
        return func

    return decorator


def list_registered_tasks(registry: Optional[MaintainTaskRegistry] = None) -> List[str]:
    """List task names for active registry."""
    active_registry = registry or DEFAULT_TASK_REGISTRY
    return active_registry.names()


def _ok(
    message: str,
    details: Optional[List[str]] = None,
    metrics: Optional[Dict[str, int]] = None,
    changes: Optional[List[str]] = None,
) -> TaskResult:
    return TaskResult(
        status=STATUS_SUCCESS,
        message=message,
        details=details or [],
        metrics=metrics or {},
        changes=changes or [],
    )


def _warn(message: str, details: Optional[List[str]] = None, metrics: Optional[Dict[str, int]] = None) -> TaskResult:
    return TaskResult(
        status=STATUS_WARNINGS,
        message=message,
        details=details or [],
        metrics=metrics or {},
        exit_code=int(ExitCode.WARNINGS),
    )


def _fail(
    message: str,
    details: Optional[List[str]] = None,
    metrics: Optional[Dict[str, int]] = None,
    *,
    changes: Optional[List[str]] = None,
    internal: bool = False,
) -> TaskResult:
    return TaskResult(
        status=STATUS_FAILED,
        message=message,
        details=details or [],
        metrics=metrics or {},
        changes=changes or [],
        exit_code=int(ExitCode.INTERNAL if internal else ExitCode.FINDINGS),
    )


def _parse_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default

    normalized = str(value).strip().lower()
    accepted = "'1', 'true', 'yes', 'on', '0', 'false', 'no', 'off'"
    if normalized == "":
        warnings.warn(
            f"Unrecognized boolean value {value!r}; using default={default}. Accepted values: {accepted}.",
            RuntimeWarning,
            stacklevel=2,
        )
        return default

    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    warnings.warn(
        f"Unrecognized boolean value {value!r}; using default={default}. Accepted values: {accepted}.",
        RuntimeWarning,
        stacklevel=2,
    )
    return default


def _normalize_task_status(status: object) -> Tuple[TaskStatus, Optional[str]]:
    """Normalize runtime status values to the TaskStatus contract."""
    if status in {STATUS_SUCCESS, STATUS_FAILED, STATUS_WARNINGS, STATUS_SKIPPED}:
        return cast(TaskStatus, status), None
    return (
        STATUS_FAILED,
        f"invalid task status {status!r}; expected one of "
        f"{STATUS_SUCCESS!r}, {STATUS_FAILED!r}, {STATUS_WARNINGS!r}, "
        f"{STATUS_SKIPPED!r}",
    )


def _normalize_task_exit_code(
    status: TaskStatus,
    declared_exit_code: object,
    status_error: Optional[str],
) -> int:
    """Map task outcomes onto the public v5 process taxonomy."""
    if status_error is not None:
        return int(ExitCode.INTERNAL)
    if status == STATUS_WARNINGS:
        return int(ExitCode.WARNINGS)
    if status == STATUS_FAILED:
        if declared_exit_code in {ExitCode.FINDINGS, ExitCode.INTERNAL}:
            return int(declared_exit_code)
        if declared_exit_code == ExitCode.CLEAN:
            # Legacy registry extensions commonly returned TaskResult("failed", ...)
            # without a numeric code. Preserve that as a completed finding.
            return int(ExitCode.FINDINGS)
        return int(ExitCode.INTERNAL)
    if declared_exit_code != ExitCode.CLEAN:
        return int(ExitCode.INTERNAL)
    return int(ExitCode.CLEAN)


def _auto_consolidate_enabled() -> bool:
    """Resolve AUTO_CONSOLIDATE from the environment."""
    return _parse_bool(os.environ.get("AUTO_CONSOLIDATE"), default=True)


def _condition_auto_consolidate(_ctx: MaintainContext) -> Tuple[bool, str]:
    enabled = _auto_consolidate_enabled()
    if enabled:
        return True, ""
    return False, "AUTO_CONSOLIDATE is disabled"


def _condition_agents_stale(ctx: MaintainContext) -> Tuple[bool, str]:
    """Run only for an AGENTS.md whose Ontos text is out of date."""
    from ontos.core.instruction_artifacts import (
        InstructionFileState,
        inspect_instruction_file,
    )

    state = inspect_instruction_file(ctx.repo_root / "AGENTS.md")
    if state is InstructionFileState.MISSING:
        return False, "AGENTS.md not found"
    if state is InstructionFileState.CURRENT:
        return False, "AGENTS.md is up to date"
    if state is InstructionFileState.UNCONNECTED:
        return False, (
            "AGENTS.md has no Ontos block; left unchanged. "
            "Run `ontos agents` to add one"
        )
    return True, "The Ontos block in AGENTS.md is out of date"


def _relative_paths(ctx: MaintainContext, paths: Sequence[Path]) -> List[str]:
    root = ctx.repo_root.resolve()
    return [
        (path.relative_to(root) if path.is_relative_to(root) else path).as_posix()
        for path in (item.resolve() for item in paths)
    ]


def _scan_docs(ctx: MaintainContext) -> List[Path]:
    scope = resolve_scan_scope(ctx.options.scope, ctx.config.scanning.default_scope)
    return collect_scoped_documents(
        ctx.repo_root,
        ctx.config,
        scope,
        base_skip_patterns=list(ctx.config.scanning.skip_patterns),
    )


@register_maintain_task(
    name="migrate_untagged",
    order=10,
    description="Migrate untagged markdown files",
)
def _task_migrate_untagged(ctx: MaintainContext) -> TaskResult:
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    apply = ctx.options.changes_files
    options = ScaffoldOptions(
        apply=apply,
        dry_run=not apply,
        quiet=True,
        scope=ctx.options.scope,
        repo_root=ctx.repo_root,
    )
    exit_code, _ = _run_scaffold_command(options)
    changes = _relative_paths(ctx, options.changed)
    count = len(changes)
    metrics = {"untagged_files": count}
    if count == 0:
        message = "No untagged markdown files found."
    elif apply:
        message = f"Scaffolded {count} untagged file(s)."
    else:
        message = f"Would add Ontos fields to the header of {count} file(s)."
    if exit_code == 0:
        return _ok(message, metrics=metrics, changes=changes)

    failures = options.runtime_failures
    if changes:
        failures = [*failures, message]
    return _fail(
        "Some files cannot be scaffolded: " + "; ".join(failures),
        metrics=metrics,
        changes=changes,
        internal=exit_code == ExitCode.INTERNAL,
    )


@register_maintain_task(
    name="consolidate_logs",
    order=15,  # before the map, so the map shows where the logs went
    description="Consolidate logs when AUTO_CONSOLIDATE is enabled",
    condition=_condition_auto_consolidate,
)
def _task_consolidate_logs(ctx: MaintainContext) -> TaskResult:
    from ontos.commands.consolidate import (
        ConsolidateOptions,
        _run_consolidate_command,
    )

    metrics = {
        "retention_count": max(1, int(ctx.config.workflow.log_retention_count))
    }
    options = ConsolidateOptions(
        count=metrics["retention_count"],
        dry_run=not ctx.options.changes_files,
        quiet=True,
        all=True,
    )
    exit_code, message = _run_consolidate_command(options)
    if exit_code == 0:
        return _ok(
            message or "Consolidation complete.",
            metrics=metrics,
            changes=_relative_paths(ctx, options.changed),
        )
    return _fail(
        message or "Consolidation failed.",
        metrics=metrics,
        changes=_relative_paths(ctx, options.changed),
        internal=True,
    )


@register_maintain_task(
    name="regenerate_map",
    order=20,
    description="Regenerate Ontos context map",
)
def _task_regenerate_map(ctx: MaintainContext) -> TaskResult:
    if ctx.options.dry_run:
        return _ok("Would run `ontos map`.")

    from ontos.commands.map import MapOptions, map_command

    exit_code = map_command(
        MapOptions(
            quiet=True,
            json_output=False,
            scope=ctx.options.scope,
        )
    )
    if exit_code == 0:
        return _ok("Regenerated context map.")
    if exit_code == ExitCode.FINDINGS:
        return _fail("Regenerated context map with errors; run `ontos map` to see them.")
    return _fail(f"Context map regeneration failed (exit code {exit_code}).", internal=True)


@register_maintain_task(
    name="health_check",
    order=30,
    description="Run health checks",
)
def _task_health_check(ctx: MaintainContext) -> TaskResult:
    if ctx.options.dry_run:
        return _ok("Would run `ontos doctor`.")

    from ontos.commands.doctor import DoctorOptions, _run_doctor_command

    exit_code, result = _run_doctor_command(
        DoctorOptions(
            verbose=ctx.options.verbose,
            json_output=False,
            scope=ctx.options.scope,
        )
    )

    message = f"{result.passed} passed, {result.failed} failed, {result.warnings} warnings"
    details = []
    if ctx.options.verbose:
        for check in result.checks:
            details.append(f"{check.name}: {check.status} - {check.message}")

    metrics = {
        "passed": result.passed,
        "failed": result.failed,
        "warnings": result.warnings,
    }

    if exit_code == ExitCode.CLEAN:
        return _ok(message, details=details, metrics=metrics)
    if exit_code == ExitCode.WARNINGS:
        return _warn(message, details=details, metrics=metrics)
    if exit_code == ExitCode.FINDINGS:
        return _fail(message, details=details, metrics=metrics)
    return _fail(message, details=details, metrics=metrics, internal=True)


@register_maintain_task(
    name="curation_stats",
    order=40,
    description="Report curation levels (L0/L1/L2)",
)
def _task_curation_stats(ctx: MaintainContext) -> TaskResult:
    if ctx.options.dry_run:
        return _ok("Would report curation stats (L0/L1/L2).")

    counts = {
        CurationLevel.SCAFFOLD: 0,
        CurationLevel.STUB: 0,
        CurationLevel.FULL: 0,
    }

    from ontos.io.files import load_documents
    from ontos.io.yaml import parse_frontmatter_content
    
    load_result = load_documents(_scan_docs(ctx), parse_frontmatter_content)

    for doc in load_result.documents.values():
        level = detect_curation_level(doc.frontmatter)
        counts[level] += 1

    total = sum(counts.values())
    l0 = counts[CurationLevel.SCAFFOLD]
    l1 = counts[CurationLevel.STUB]
    l2 = counts[CurationLevel.FULL]
    message = f"L0={l0}, L1={l1}, L2={l2}, total={total}"

    return _ok(
        message,
        details=[
            f"[L0] Scaffold: {l0}",
            f"[L1] Stub: {l1}",
            f"[L2] Full: {l2}",
        ],
        metrics={
            "l0": l0,
            "l1": l1,
            "l2": l2,
            "total": total,
        },
    )


@register_maintain_task(
    name="promote_check",
    order=45,
    description="Report documents ready for promotion",
)
def _task_promote_check(ctx: MaintainContext) -> TaskResult:
    if ctx.options.dry_run:
        return _ok("Would run `ontos promote --check`.")

    from ontos.commands.promote import PromoteOptions, _run_promote_command

    exit_code, message = _run_promote_command(
        PromoteOptions(
            check=True,
            quiet=True,
            json_output=False,
            scope=ctx.options.scope,
            repo_root=ctx.repo_root,
        )
    )

    if exit_code == 0:
        return _ok(message or "No documents to promote.")
    return _fail(message or "Promote check failed.")


@dataclass
class DraftProposal:
    """Draft proposal candidate for graduation review."""

    id: str
    path: Path
    age_days: int
    version: Optional[str]
    version_match: bool


def _find_draft_proposals(ctx: MaintainContext) -> List[DraftProposal]:
    from ontos.io.files import load_documents
    from ontos.io.yaml import parse_frontmatter_content

    proposal_dirs: List[Path] = []
    
    # ... Same directory detection logic ...
    contributor_dir = ctx.repo_root / ".ontos-internal" / "strategy" / "proposals"
    if contributor_dir.exists():
        proposal_dirs.append(contributor_dir)

    docs_dir = ctx.repo_root / ctx.config.paths.docs_dir / "strategy" / "proposals"
    if docs_dir.exists() and docs_dir not in proposal_dirs:
        proposal_dirs.append(docs_dir)

    if not proposal_dirs:
        return []

    # Use canonical loader (#1)
    all_files: List[Path] = []
    for d in proposal_dirs:
        all_files.extend(d.rglob("*.md"))
    
    load_result = load_documents(all_files, parse_frontmatter_content)
    
    proposals: List[DraftProposal] = []
    version_pattern = re.compile(r"v?(\d+)[._-](\d+)")

    for doc in load_result.documents.values():
        if doc.frontmatter.get("status") != "draft":
            continue

        version_match = version_pattern.search(str(doc.filepath)) or version_pattern.search(doc.id)
        version = None
        if version_match:
            version = f"{version_match.group(1)}.{version_match.group(2)}"

        current_version = ontos.__version__ or ""
        matches_current = bool(version and current_version.startswith(version))
        age_days = int(max(0, (time.time() - doc.filepath.stat().st_mtime) / 86400))

        proposals.append(
            DraftProposal(
                id=doc.id,
                path=doc.filepath,
                age_days=age_days,
                version=version,
                version_match=matches_current,
            )
        )

    proposals.sort(key=lambda p: (not p.version_match, -p.age_days, p.id))
    return proposals


@register_maintain_task(
    name="review_proposals",
    order=60,
    description="Review draft proposals for graduation",
)
def _task_review_proposals(ctx: MaintainContext) -> TaskResult:
    proposals = _find_draft_proposals(ctx)
    count = len(proposals)

    if count == 0:
        return _ok("No draft proposals to review.", metrics={"draft_proposals": 0})

    details = []
    for proposal in proposals[:5]:
        version_note = f" (v{proposal.version})" if proposal.version else ""
        stale_note = " [matches current version]" if proposal.version_match else ""
        details.append(f"{proposal.id}{version_note} - {proposal.age_days} days old{stale_note}")
    if count > 5:
        details.append(f"... and {count - 5} more")

    if ctx.options.dry_run:
        return _ok(
            f"Would review {count} draft proposal(s).",
            details=details,
            metrics={"draft_proposals": count},
        )

    return _ok(
        (
            f"Found {count} draft proposal(s). "
            "Review manually and graduate by moving approved proposals out of proposals/."
        ),
        details=details,
        metrics={"draft_proposals": count},
    )


@register_maintain_task(
    name="check_links",
    order=70,
    description="Validate internal dependency links",
)
def _task_check_links(ctx: MaintainContext) -> TaskResult:
    if ctx.options.dry_run:
        return _ok("Would validate dependency links.")

    scope = resolve_scan_scope(ctx.options.scope, ctx.config.scanning.default_scope)
    doc_paths = _scan_docs(ctx)
    from ontos.io.files import load_documents
    from ontos.io.yaml import parse_frontmatter_content

    load_result = load_documents(doc_paths, parse_frontmatter_content)

    diagnostics = run_link_diagnostics(
        repo_root=ctx.repo_root,
        config=ctx.config,
        doc_paths=doc_paths,
        scope=scope,
        include_body=True,
        include_external_scope_resolution=True,
        # (#135) maintain never surfaces finding.suggestions in its output, so
        # skipping suggestion generation is a free speedup with identical results.
        include_suggestions=False,
        load_result=load_result,
    )

    details: List[str] = []
    for issue in diagnostics.load_warnings[:10]:
        details.append(f"LOAD {issue.code.upper()}: {issue.message}")
    if len(diagnostics.load_warnings) > 10:
        details.append(f"... and {len(diagnostics.load_warnings) - 10} more load warnings")

    for finding in diagnostics.broken_references[:10]:
        details.append(f"❌ {finding.source_doc_id} [{finding.field}] -> {finding.value}")
    if len(diagnostics.broken_references) > 10:
        details.append(f"... and {len(diagnostics.broken_references) - 10} more broken references")

    for duplicate_id, paths in list(sorted(diagnostics.duplicates.items()))[:5]:
        details.append(f"❌ duplicate_id {duplicate_id}: {', '.join(str(path) for path in paths)}")
    if len(diagnostics.duplicates) > 5:
        details.append(f"... and {len(diagnostics.duplicates) - 5} more duplicate IDs")

    # (#134 review) Unallowlisted file deps drive exit 1 — they must be
    # visible in the failure details, not just the metrics.
    unallowlisted = [
        item for item in diagnostics.file_dependencies if not item.allowlisted
    ]
    for item in unallowlisted[:10]:
        details.append(
            f"❌ {item.source_doc_id} [depends_on] -> {item.value} "
            f"(file exists at {item.resolved_path}; not in "
            "allowed_external_dependency_paths)"
        )
    if len(unallowlisted) > 10:
        details.append(
            f"... and {len(unallowlisted) - 10} more unallowlisted file dependencies"
        )

    metrics = {
        "broken_links": diagnostics.summary.broken_references,
        "orphans": diagnostics.summary.orphans,
        "external_refs": diagnostics.summary.external_references,
        "duplicates": diagnostics.summary.duplicate_ids,
        "load_issues": diagnostics.summary.load_warnings,
        # (#134) Resolved-on-disk deps re-bucketed out of broken_links;
        # surfaced here so the broken_links drop is not silent.
        "file_dependencies": diagnostics.summary.file_dependencies,
        "unallowlisted_file_dependencies": (
            diagnostics.summary.unallowlisted_file_dependencies
        ),
    }

    if diagnostics.exit_code == 1:
        return _fail(
            (
                "Found broken references, duplicate IDs, or unallowlisted "
                "file dependencies "
                f"(broken={diagnostics.summary.broken_references}, "
                f"duplicates={diagnostics.summary.duplicate_ids}, "
                "unallowlisted_file_deps="
                f"{diagnostics.summary.unallowlisted_file_dependencies})."
            ),
            details=details,
            metrics=metrics,
        )

    if diagnostics.exit_code == ExitCode.WARNINGS:
        details.extend(
            [f"⚠️ orphan {orphan.doc_id} ({orphan.doc_type})" for orphan in diagnostics.orphans[:10]]
        )
        if len(diagnostics.orphans) > 10:
            details.append(f"... and {len(diagnostics.orphans) - 10} more orphans")
        return _warn(
            (
                f"No broken references or duplicates. Found {diagnostics.summary.orphans} "
                "scope-relative orphan(s)."
            ),
            details=details,
            metrics=metrics,
        )

    return _ok(
        "No broken references, duplicates, or scope-relative orphans.",
        details=details,
        metrics=metrics,
    )


@register_maintain_task(
    name="sync_agents",
    order=80,
    description="Update the Ontos block in AGENTS.md",
    condition=_condition_agents_stale,
)
def _task_sync_agents(ctx: MaintainContext) -> TaskResult:
    from ontos.core.instruction_artifacts import (
        InstructionFileState,
        generate_agents_files,
        inspect_instruction_file,
    )
    from ontos.core.paths import is_inside

    agents_file = ctx.repo_root / "AGENTS.md"
    state = inspect_instruction_file(agents_file)
    if state is not InstructionFileState.DAMAGED and not os.access(agents_file, os.W_OK):
        return _warn("AGENTS.md is out of date, but it is read-only.")
    # These files are never changed, so report them the same way either time.
    refused = state is InstructionFileState.DAMAGED or not is_inside(
        agents_file, ctx.repo_root
    )
    if not ctx.options.changes_files and not refused:
        if state is InstructionFileState.GENERATED:
            message = (
                "Would convert AGENTS.md so that Ontos only manages its own block, "
                "and save the current file as AGENTS.md.bak."
            )
        else:
            message = "Would update the Ontos block in AGENTS.md."
        return _ok(message, changes=["AGENTS.md"])

    exit_code, message = generate_agents_files(repo_root=ctx.repo_root, connect=False)
    if exit_code == 0:
        return _ok(message, changes=["AGENTS.md"])
    return _fail(message, internal=exit_code == 5)


def _normalize_skip(skip_args: Sequence[str]) -> List[str]:
    names: List[str] = []
    for raw in skip_args:
        for token in str(raw).split(","):
            task_name = token.strip()
            if task_name:
                names.append(task_name)
    return names


def _emit_task_line(ctx: MaintainContext, execution: TaskExecution) -> None:
    if ctx.options.json_output:
        return
    label = execution.name
    line = f"{label}: {execution.message}"

    if execution.status == STATUS_SUCCESS:
        ctx.output.success(line)
    elif execution.status == STATUS_WARNINGS:
        ctx.output.warning(line)
    elif execution.status == STATUS_SKIPPED:
        ctx.output.info(f"{label}: skipped ({execution.message})")
    else:
        ctx.output.error(line)

    shown = execution.changes if ctx.options.verbose else execution.changes[:10]
    for change in shown:
        ctx.output.detail(change)
    if len(execution.changes) > len(shown):
        ctx.output.detail(f"... and {len(execution.changes) - len(shown)} more")

    if ctx.options.verbose:
        for detail in execution.details:
            ctx.output.detail(detail)
        if execution.duration_ms > 0:
            ctx.output.detail(f"duration: {execution.duration_ms}ms")


def _json_summary(
    executions: List[TaskExecution],
    unknown_skips: List[str],
    options: MaintainOptions,
) -> Dict[str, object]:
    if any(e.status == STATUS_FAILED for e in executions):
        status = STATUS_FAILED
    elif any(e.status == STATUS_WARNINGS for e in executions):
        status = STATUS_WARNINGS
    else:
        status = STATUS_SUCCESS
    return {
        "status": status,
        "dry_run": options.dry_run,
        "applied": options.changes_files,
        "tasks": [
            {
                "name": e.name,
                "status": e.status,
                "message": e.message,
                "details": e.details,
                "changes": e.changes,
                "metrics": e.metrics,
                "duration_ms": e.duration_ms,
                "exit_code": e.exit_code,
            }
            for e in executions
        ],
        "unknown_skips": unknown_skips,
        "summary": {
            STATUS_SUCCESS: sum(1 for e in executions if e.status == STATUS_SUCCESS),
            STATUS_FAILED: sum(1 for e in executions if e.status == STATUS_FAILED),
            STATUS_WARNINGS: sum(1 for e in executions if e.status == STATUS_WARNINGS),
            STATUS_SKIPPED: sum(1 for e in executions if e.status == STATUS_SKIPPED),
        },
    }


def maintain_command(options: MaintainOptions, registry: Optional[MaintainTaskRegistry] = None) -> int:
    """Execute `ontos maintain` with registry-based task orchestration."""
    active_registry = registry or DEFAULT_TASK_REGISTRY
    quiet = options.quiet or options.json_output
    output = OutputHandler(quiet=quiet)

    try:
        repo_root = find_project_root()
    except FileNotFoundError as exc:
        if options.json_output:
            emit_command_error(
                command="maintain",
                exit_code=ExitCode.USAGE,
                code="E_USER_INPUT",
                message=str(exc),
            )
        elif not options.quiet:
            output.error(str(exc))
        return int(ExitCode.USAGE)

    try:
        config = load_project_config(repo_root=repo_root)
    except ConfigError as exc:
        if options.json_output:
            emit_command_error(
                command="maintain",
                exit_code=ExitCode.USAGE,
                code="E_USER_INPUT",
                message=f"Config error: {exc}",
            )
        elif not options.quiet:
            output.error(f"Config error: {exc}")
        return int(ExitCode.USAGE)
    except Exception as exc:
        if options.json_output:
            emit_command_error(
                command="maintain",
                exit_code=ExitCode.INTERNAL,
                code="E_COMMAND_FAILED",
                message=f"Config error: {exc}",
            )
        elif not options.quiet:
            output.error(f"Config error: {exc}")
        return int(ExitCode.INTERNAL)

    context = MaintainContext(
        repo_root=repo_root,
        config=config,
        options=options,
        output=output,
    )

    if options.fix_frontmatter_enums:
        return _run_frontmatter_enum_repair(context)

    skip_names = set(_normalize_skip(options.skip))
    known_names = set(active_registry.names())
    unknown_skips = sorted(skip_names - known_names)
    if unknown_skips:
        known_label = ", ".join(active_registry.names())
        raise OntosUserError(
            f"Unknown task(s): {', '.join(unknown_skips)}. Valid tasks: {known_label}",
            code="E_USER_INPUT",
            details=known_label,
        )

    executions: List[TaskExecution] = []

    if not quiet:
        mode_label = (
            "dry-run"
            if options.dry_run
            else "apply" if options.apply else "preview"
        )
        output.info(f"Running Ontos maintenance ({mode_label})...")

    for task in active_registry.ordered_tasks():
        start = time.perf_counter()

        if task.name in skip_names:
            execution = TaskExecution(
                name=task.name,
                status=STATUS_SKIPPED,
                message="skipped by --skip",
            )
            executions.append(execution)
            _emit_task_line(context, execution)
            continue

        if task.condition is not None:
            try:
                should_run, reason = task.condition(context)
            except Exception as exc:
                execution = TaskExecution(
                    name=task.name,
                    status=STATUS_FAILED,
                    message=f"condition check failed: {exc}",
                    exit_code=int(ExitCode.INTERNAL),
                )
                execution.duration_ms = int((time.perf_counter() - start) * 1000)
                executions.append(execution)
                _emit_task_line(context, execution)
                continue

            if not should_run:
                execution = TaskExecution(
                    name=task.name,
                    status=STATUS_SKIPPED,
                    message=reason or "condition not met",
                )
                execution.duration_ms = int((time.perf_counter() - start) * 1000)
                executions.append(execution)
                _emit_task_line(context, execution)
                continue

        try:
            result = task.run(context)
            status, status_error = _normalize_task_status(result.status)
            details = list(result.details)
            if status_error:
                details.insert(0, status_error)
            task_exit_code = _normalize_task_exit_code(
                status, result.exit_code, status_error
            )
            execution = TaskExecution(
                name=task.name,
                status=status,
                message=result.message,
                details=details,
                metrics=result.metrics,
                exit_code=task_exit_code,
                changes=result.changes,
            )
        except Exception as exc:
            execution = TaskExecution(
                name=task.name,
                status=STATUS_FAILED,
                message=f"task raised exception: {exc}",
                exit_code=int(ExitCode.INTERNAL),
            )

        execution.duration_ms = int((time.perf_counter() - start) * 1000)
        executions.append(execution)
        _emit_task_line(context, execution)

    success_count = sum(1 for execution in executions if execution.status == STATUS_SUCCESS)
    failure_count = sum(1 for execution in executions if execution.status == STATUS_FAILED)
    warning_count = sum(1 for execution in executions if execution.status == STATUS_WARNINGS)
    skipped_count = sum(1 for execution in executions if execution.status == STATUS_SKIPPED)

    if any(execution.exit_code == ExitCode.INTERNAL for execution in executions):
        exit_code = int(ExitCode.INTERNAL)
    elif any(execution.exit_code == ExitCode.FINDINGS for execution in executions):
        exit_code = int(ExitCode.FINDINGS)
    elif warning_count > 0:
        exit_code = int(ExitCode.WARNINGS)
    else:
        exit_code = int(ExitCode.CLEAN)
    if options.json_output:
        payload = _json_summary(executions, unknown_skips, options)
        if exit_code in {ExitCode.CLEAN, ExitCode.FINDINGS, ExitCode.WARNINGS}:
            result_status = {
                int(ExitCode.CLEAN): "clean",
                int(ExitCode.FINDINGS): "findings",
                int(ExitCode.WARNINGS): "warnings",
            }[exit_code]
            emit_command_success(
                command="maintain",
                exit_code=exit_code,
                message=(
                    "Maintenance run complete"
                    if exit_code == ExitCode.CLEAN
                    else "Maintenance run completed with diagnostic results"
                ),
                data=payload,
                result_status=result_status,
            )
        else:
            emit_command_error(
                command="maintain",
                exit_code=ExitCode.INTERNAL,
                code="E_COMMAND_FAILED",
                message="Maintenance run failed internally",
                data=payload,
                execution_succeeded=False,
            )
    elif not options.quiet:
        output.plain("")
        summary = (
            f"Maintenance summary: {success_count} succeeded, "
            f"{failure_count} failed, {warning_count} warnings, "
            f"{skipped_count} skipped"
        )
        if failure_count > 0:
            output.warning(summary)
        else:
            output.success(summary)
        waiting = sum(len(execution.changes) for execution in executions)
        if waiting and not options.changes_files:
            output.info(
                f"{waiting} file(s) listed above were not changed. "
                "Run `ontos maintain --apply` to change them."
            )

    return exit_code


def _run_frontmatter_enum_repair(ctx: MaintainContext) -> int:
    from ontos.core.frontmatter_edit import _check_clean_git_state
    from ontos.core.frontmatter_repair import (
        apply_enum_repair_plan,
        build_enum_repair_plan,
    )

    files = _scan_docs(ctx)
    plan = build_enum_repair_plan(files)
    mode = "apply" if ctx.options.changes_files else "dry-run"
    payload = plan.to_dict(root=ctx.repo_root)
    payload["mode"] = mode
    quiet = ctx.options.quiet or ctx.options.json_output

    if not quiet:
        ctx.output.info(f"Frontmatter enum repair ({mode})")
        ctx.output.plain(
            f"Scanned {plan.files_scanned} files; "
            f"{len(plan.diagnostics)} invalid enum value(s); "
            f"{len(plan.repairable_edits)} repairable; "
            f"{len(plan.unresolved_edits)} unresolved."
        )
        for edit in plan.edits[:10]:
            new_value = edit.new_value if edit.new_value is not None else "unresolved"
            ctx.output.detail(
                f"{edit.path.relative_to(ctx.repo_root)}:{edit.line or '?'} "
                f"{edit.field} {edit.old_value!r} -> {new_value!r}"
            )
        if len(plan.edits) > 10:
            ctx.output.detail(f"... and {len(plan.edits) - 10} more")

    if not ctx.options.changes_files:
        exit_code = int(
            ExitCode.FINDINGS if plan.diagnostics else ExitCode.CLEAN
        )
        if ctx.options.json_output:
            emit_command_success(
                command="maintain",
                exit_code=exit_code,
                message="Frontmatter enum repair plan complete",
                data=payload,
                result_status="findings" if plan.diagnostics else "clean",
            )
        return exit_code

    clean, git_error = _check_clean_git_state(ctx.repo_root)
    if not clean:
        exit_code = _git_guard_exit_code(git_error)
        if ctx.options.json_output:
            emit_command_error(
                command="maintain",
                exit_code=exit_code,
                code=(
                    "E_DIRTY_WORKSPACE"
                    if exit_code == ExitCode.USAGE
                    else "E_COMMAND_FAILED"
                ),
                message=git_error or "Git working tree must be clean for --apply.",
                data=payload,
                execution_succeeded=False,
            )
        elif not quiet:
            ctx.output.error(git_error or "Git working tree must be clean for --apply.")
        return exit_code
    if plan.unresolved_edits:
        message = "Unresolved enum values remain; refusing partial apply."
        if ctx.options.json_output:
            emit_command_error(
                command="maintain",
                exit_code=ExitCode.USAGE,
                code="E_UNRESOLVED_ENUMS",
                message=message,
                data=payload,
                execution_succeeded=False,
            )
        elif not quiet:
            ctx.output.error(message)
        return int(ExitCode.USAGE)

    modified = apply_enum_repair_plan(plan, repo_root=ctx.repo_root)
    payload["modified_files"] = [str(path.relative_to(ctx.repo_root)) for path in modified]
    if ctx.options.json_output:
        emit_command_success(
            command="maintain",
            exit_code=0,
            message="Frontmatter enum repair applied",
            data=payload,
        )
        return 0
    if not quiet:
        ctx.output.success(f"Updated {len(modified)} file(s).")
    return 0


def _git_guard_exit_code(reason: Optional[str]) -> int:
    """Distinguish an expected workspace refusal from a guard failure."""
    normalized = (reason or "").lower()
    if "working tree has uncommitted" in normalized or "not a git repository" in normalized:
        return int(ExitCode.USAGE)
    return int(ExitCode.INTERNAL)
