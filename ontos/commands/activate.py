"""Agent-friendly best-effort activation command."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ontos
from ontos.commands.map import (
    GenerateMapOptions,
    _write_context_map_if_changed,
    build_map_config,
    generate_context_map,
    map_path_problem,
)
from ontos.core.config import (
    ConfigError,
    InvalidRequiredVersionError,
    format_invalid_required_version,
    required_version_incompatibility,
)
from ontos.core.frontmatter_repair import enum_issue_summary
from ontos.core.types import DocumentData
from ontos.core.warning_groups import (
    format_group_lines,
    group_warning_records,
    groups_to_payload,
    select_warning_records,
)
from ontos.io.config import load_project_config
from ontos.io.concepts import load_known_concepts
from ontos.io.files import DocumentLoadIssue, find_project_root, load_documents
from ontos.io.scan_scope import collect_scoped_documents, resolve_scan_scope
from ontos.io.yaml import parse_frontmatter_content
from ontos.ui.json_output import ExitCode, emit_command_error, emit_command_success


@dataclass
class ActivateOptions:
    json_output: bool = False
    quiet: bool = False
    scope: Optional[str] = None
    # (#132) Warning output budget: "grouped" (default) summarizes by rule_id
    # with bounded samples, "summary" drops samples too, "full" inlines the
    # complete record list (optionally rule-filtered / limit-capped).
    warnings_mode: str = "grouped"
    warning_rule: Optional[str] = None
    limit: Optional[int] = None


def activate_command(options: ActivateOptions) -> int:
    exit_code, payload = run_activation(
        options.scope,
        write_map=True,
        warnings_mode=options.warnings_mode,
        warning_rule=options.warning_rule,
        limit=options.limit,
    )
    if options.json_output:
        if exit_code in {ExitCode.CLEAN, ExitCode.FINDINGS, ExitCode.WARNINGS}:
            if exit_code == ExitCode.FINDINGS:
                result_status = "findings"
            elif (
                exit_code == ExitCode.WARNINGS
                or payload.get("status") == "usable_with_warnings"
            ):
                result_status = "warnings"
            else:
                result_status = "clean"
            emit_command_success(
                command="activate",
                exit_code=exit_code,
                message="Activation context available",
                data=payload,
                result_status=result_status,
            )
        else:
            emit_command_error(
                command="activate",
                exit_code=exit_code,
                code="E_ACTIVATION_UNUSABLE",
                message="Activation context unavailable",
                data=payload,
            )
    elif not options.quiet:
        output = (
            sys.stderr
            if exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}
            else sys.stdout
        )
        for line in format_activation_output(payload):
            print(line, file=output)
    return exit_code


def run_activation(
    scope: Optional[str],
    *,
    write_map: bool,
    root: Optional[Path] = None,
    warnings_mode: str = "grouped",
    warning_rule: Optional[str] = None,
    limit: Optional[int] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Return best-effort activation payload and exit code."""
    try:
        project_root = root or find_project_root()
    except FileNotFoundError as exc:
        return int(ExitCode.USAGE), _not_usable(str(exc))

    try:
        config = load_project_config(repo_root=project_root)
    except InvalidRequiredVersionError as exc:
        return int(ExitCode.USAGE), _not_usable(
            format_invalid_required_version(exc.detail),
            project_root=project_root,
        )
    except ConfigError as exc:
        return int(ExitCode.USAGE), _not_usable(
            f"Config error: {exc}", project_root=project_root
        )
    except OSError as exc:
        return int(ExitCode.INTERNAL), _not_usable(
            f"Unable to read project config: {exc}", project_root=project_root
        )
    except Exception as exc:
        return int(ExitCode.INTERNAL), _not_usable(
            f"Config error: {exc}", project_root=project_root
        )

    version_issue = required_version_incompatibility(
        config.ontos.required_version,
        ontos.__version__,
    )
    if version_issue:
        return int(ExitCode.USAGE), _not_usable(
            version_issue, project_root=project_root
        )

    effective_scope = resolve_scan_scope(scope, config.scanning.default_scope)
    output_path = project_root / config.paths.context_map
    problem = map_path_problem(output_path, project_root) if write_map else None
    if problem:
        return int(ExitCode.USAGE), _not_usable(problem, project_root=project_root)
    doc_paths = collect_scoped_documents(
        project_root,
        config,
        effective_scope,
        base_skip_patterns=list(config.scanning.skip_patterns),
    )
    load_result = load_documents(doc_paths, parse_frontmatter_content)
    docs = load_result.documents

    gen_config = build_map_config(project_root, config, effective_scope, load_result)
    skipped = gen_config["skipped_files"]
    if not docs and (skipped or not output_path.exists()):
        return int(ExitCode.USAGE), _not_usable(
            "None of the documents could be loaded. The context map was left unchanged. "
            f"Fix {skipped[0][0]}: {skipped[0][1]}"
            if skipped
            else "No Ontos documents loaded and no existing context map is available.",
            project_root=project_root,
            files_scanned=len(doc_paths),
            issues=load_result.issues,
        )

    map_refreshed = False
    validation_errors = []
    validation_warnings = []
    validation_infos = []
    if docs:
        content, validation = generate_context_map(
            docs,
            gen_config,
            GenerateMapOptions(max_dependency_depth=config.validation.max_dependency_depth),
            known_concepts=load_known_concepts(project_root),
        )
        validation_errors = [issue.to_dict() for issue in validation.errors]
        validation_warnings = [issue.to_dict() for issue in validation.warnings]
        validation_infos = [issue.to_dict() for issue in validation.infos]
        if write_map:
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                map_refreshed = _write_context_map_if_changed(output_path, content)
            except OSError as exc:
                return int(ExitCode.INTERNAL), _not_usable(
                    f"Unable to refresh context map at {output_path}: {exc}",
                    project_root=project_root,
                    files_scanned=len(doc_paths),
                    issues=load_result.issues,
                )

    # Status / summary counts always derive from the FULL untruncated lists,
    # so the warning budget below never changes activation semantics (#132).
    warning_count = len(load_result.issues) + len(validation_warnings) + len(validation_errors)
    status = "usable" if warning_count == 0 else "usable_with_warnings"
    loaded_ids = _select_loaded_ids(docs)

    groups = group_warning_records(validation_warnings, rule_id=warning_rule)
    if warnings_mode == "full":
        warnings_page, warnings_total, warnings_truncated = select_warning_records(
            validation_warnings, rule_id=warning_rule, limit=limit
        )
        info_page, info_total, _ = select_warning_records(
            validation_infos, rule_id=warning_rule, limit=limit
        )
    else:
        _, warnings_total, _ = select_warning_records(
            validation_warnings, rule_id=warning_rule
        )
        warnings_page = []
        warnings_truncated = warnings_total > 0
        info_page = []
        # info_total honors the rule filter just like warnings_total
        # (Codex review finding 7 on #140).
        _, info_total, _ = select_warning_records(
            validation_infos, rule_id=warning_rule
        )
    # (#134) Info records (allowlisted external file deps) get the same
    # grouping budget — 188 inline records would re-create the #132 flood.
    info_groups = group_warning_records(validation_infos, rule_id=warning_rule)

    payload = {
        "status": status,
        "map": {
            "path": str(output_path),
            "refreshed": map_refreshed,
            "exists": output_path.exists(),
        },
        "scope": effective_scope.value,
        "files_scanned": len(doc_paths),
        "documents": len(docs),
        "loaded_ids": loaded_ids,
        "skipped_files": [
            {"path": path, "reason": reason}
            for path, reason in skipped
        ],
        "diagnostics": [issue.to_dict(root=project_root) for issue in load_result.issues],
        "validation": {
            "errors": validation_errors,
            "warnings": warnings_page,
            "warnings_total": warnings_total,
            "warnings_truncated": warnings_truncated,
            "warning_groups": groups_to_payload(
                groups, include_samples=(warnings_mode != "summary")
            ),
            "info": info_page,
            "info_total": info_total,
            "info_groups": groups_to_payload(
                info_groups, include_samples=(warnings_mode != "summary")
            ),
        },
        "summary": {
            "load_issues": len(load_result.issues),
            "validation_errors": len(validation_errors),
            "validation_warnings": len(validation_warnings),
            "validation_info": len(validation_infos),
        },
        "recommendation": (
            "continue; use direct reads for task-critical docs"
            if status == "usable_with_warnings"
            else "continue"
        ),
    }
    if validation_errors:
        exit_code = ExitCode.FINDINGS
    elif warning_count:
        exit_code = ExitCode.CLEAN
    else:
        exit_code = ExitCode.CLEAN
    return int(exit_code), payload


def format_activation_output(payload: Dict[str, Any]) -> List[str]:
    lines = [
        f"Activation status: {payload['status']}",
    ]
    reason = payload.get("reason")
    if (
        payload.get("status") == "not_usable"
        and isinstance(reason, str)
        and reason.strip()
    ):
        lines.append(f"Reason: {reason.strip()}")
    lines.extend(
        [
            f"Map: {'refreshed' if payload['map']['refreshed'] else 'existing'}"
            + (f" ({payload['map']['path']})" if payload["map"]["path"] else ""),
            f"Docs scanned: {payload.get('files_scanned', 0)}",
            f"Documents loaded: {payload.get('documents', 0)}",
        ]
    )
    summary = payload.get("summary", {})
    if summary:
        lines.append(
            "Issues: "
            f"load={summary.get('load_issues', 0)}, "
            f"validation_errors={summary.get('validation_errors', 0)}, "
            f"validation_warnings={summary.get('validation_warnings', 0)}"
        )
    skipped = payload.get("skipped_files", [])
    if skipped:
        lines.append("Skipped files:")
        lines.extend(f"  - {item['path']}: {item['reason']}" for item in skipped[:5])
        if len(skipped) > 5:
            lines.append(f"  - ... and {len(skipped) - 5} more, listed in the map")
    diagnostics = payload.get("diagnostics", [])
    enum_diagnostics = [
        _dict_to_issue(item) for item in diagnostics if item.get("code") == "invalid_enum"
    ]
    if enum_diagnostics:
        lines.append("Top enum diagnostics:")
        lines.extend(f"  - {item}" for item in enum_issue_summary(enum_diagnostics, limit=5))
    warning_groups = payload.get("validation", {}).get("warning_groups", [])
    if warning_groups:
        lines.append("Top warning groups:")
        lines.extend(f"  - {item}" for item in format_group_lines(warning_groups, limit=5))
    lines.append(f"Recommended agent action: {payload.get('recommendation', 'continue')}")
    lines.append(f"Loaded: {payload.get('loaded_ids', [])}")
    return lines


def _select_loaded_ids(docs: Dict[str, DocumentData]) -> List[str]:
    in_degree: Dict[str, int] = {}
    for doc in docs.values():
        for dep_id in doc.depends_on:
            if dep_id in docs:
                in_degree[dep_id] = in_degree.get(dep_id, 0) + 1
    ranked = sorted(docs.values(), key=lambda doc: (-in_degree.get(doc.id, 0), doc.id))
    return [doc.id for doc in ranked[:5]]


def _not_usable(
    reason: str,
    *,
    project_root: Optional[Path] = None,
    files_scanned: int = 0,
    issues: Optional[List[DocumentLoadIssue]] = None,
) -> Dict[str, Any]:
    return {
        "status": "not_usable",
        "reason": reason,
        "map": {"path": None, "refreshed": False, "exists": False},
        "files_scanned": files_scanned,
        "documents": 0,
        "loaded_ids": [],
        "diagnostics": [
            issue.to_dict(root=project_root) for issue in (issues or [])
        ],
        "validation": {
            "errors": [],
            "warnings": [],
            "warnings_total": 0,
            "warnings_truncated": False,
            "warning_groups": [],
            "info": [],
            "info_total": 0,
            "info_groups": [],
        },
        "summary": {
            "load_issues": len(issues or []),
            "validation_errors": 0,
            "validation_warnings": 0,
            "validation_info": 0,
        },
        "recommendation": "halt; no usable Ontos context is available",
    }


def _dict_to_issue(item: Dict[str, Any]) -> DocumentLoadIssue:
    return DocumentLoadIssue(
        code=item["code"],
        path=Path(item["path"]),
        message=item["message"],
        doc_id=item.get("doc_id"),
        field=item.get("field"),
        value=item.get("observed_value"),
        line=item.get("line"),
        allowed_values=item.get("allowed_values"),
        suggested_fix=item.get("suggested_fix"),
        severity=item.get("severity", "warning"),
        blocking=bool(item.get("blocking", False)),
    )
