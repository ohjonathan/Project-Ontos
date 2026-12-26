# ontos/cli.py
"""
Ontos CLI - Unified command interface.

Full argparse implementation per Spec v1.1 Section 4.1.
"""

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

import ontos
from ontos.command_registry import (
    HIDDEN_COMMANDS,
    command_path,
    get_command_spec,
    handler_name,
    iter_command_specs,
)
from ontos.core.errors import OntosInternalError, OntosUserError
from ontos.commands.map import CompactMode
from ontos.ui.json_output import ExitCode, emit_command_error, emit_command_success


def _first_command(argv: Sequence[str]) -> Optional[str]:
    """Return the first non-flag argument (interpreted as the command)."""
    for token in argv:
        if token == "--":
            continue
        if not token.startswith("-"):
            return token
    return None


def _preparse_json(argv: Sequence[str]) -> bool:
    """Detect the global JSON flag while honoring the ``--`` data boundary."""
    pre_parser = argparse.ArgumentParser(
        add_help=False,
        allow_abbrev=False,
        exit_on_error=False,
    )
    pre_parser.add_argument("--json", action="store_true")
    parsed, _ = pre_parser.parse_known_args(list(argv))
    return bool(parsed.json)


def _argparse_error_message(stderr: str) -> str:
    """Extract argparse's actionable final error without leaking usage prose."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "Invalid command arguments"
    message = lines[-1]
    marker = "error:"
    if marker in message.lower():
        message = message[message.lower().index(marker) + len(marker) :].strip()
    return message


def _emit_handler_result_json(
    *,
    command: str,
    exit_code: int,
    message: str,
    data: Optional[object] = None,
    warnings: Optional[List[str]] = None,
    error_code: str = "E_COMMAND_FAILED",
    execution_succeeded: Optional[bool] = None,
    result_status: Optional[str] = None,
    result_kind: Optional[str] = None,
    exit_category: Optional[str] = None,
) -> None:
    """Emit a structured v4 result for tuple-returning CLI handlers."""
    payload = data if data is not None else {"summary": message}
    if result_kind is None:
        top_level = command.split(" ", 1)[0]
        spec = get_command_spec(top_level)
        result_kind = spec.result_kind.value if spec is not None else None
    if execution_succeeded is None:
        execution_succeeded = exit_code in {
            ExitCode.CLEAN,
            ExitCode.FINDINGS,
            ExitCode.WARNINGS,
        }
    if result_status is None and execution_succeeded:
        result_status = {
            int(ExitCode.CLEAN): "clean",
            int(ExitCode.FINDINGS): "findings",
            int(ExitCode.WARNINGS): "warnings",
        }.get(int(exit_code))
    if exit_code == ExitCode.USAGE and error_code == "E_COMMAND_FAILED":
        error_code = "E_USER_INPUT"

    if execution_succeeded:
        emit_command_success(
            command=command,
            exit_code=exit_code,
            message=message,
            data=payload,
            warnings=warnings,
            result_status=result_status,
            result_kind=result_kind,
            exit_category=exit_category,
        )
        return

    emit_command_error(
        command=command,
        exit_code=exit_code,
        code=error_code,
        message=message,
        data=payload,
        warnings=warnings,
        execution_succeeded=False,
        result_status=result_status,
        result_kind=result_kind,
        exit_category=exit_category,
    )


@contextlib.contextmanager
def _suppress_command_output_for_json(enabled: bool):
    """Keep tuple-returning handlers from leaking extra JSON-mode streams."""
    if not enabled:
        yield
        return
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
        io.StringIO()
    ):
        yield


def _print_handler_message(exit_code: int, message: str, *, quiet: bool) -> None:
    """Route tuple-handler failures to stderr and completed output to stdout."""
    if quiet or not message:
        return
    stream = (
        sys.stderr
        if exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}
        else sys.stdout
    )
    print(message, file=stream)


class _OntosArgumentParser(argparse.ArgumentParser):
    """Normalize suppressed global defaults after the full parse completes."""

    def parse_args(self, args=None, namespace=None):
        parsed = super().parse_args(args=args, namespace=namespace)
        if not hasattr(parsed, "json"):
            parsed.json = False
        if not hasattr(parsed, "quiet"):
            parsed.quiet = False
        return parsed


def create_parser(include_hidden: bool = True) -> argparse.ArgumentParser:
    """Create the main argument parser with all commands."""
    # Parent parser for shared options (used by all subparsers)
    global_parser = argparse.ArgumentParser(add_help=False)
    global_parser.add_argument(
        "--quiet", "-q",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Suppress non-essential output"
    )
    global_parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output in JSON format"
    )

    # Main parser
    parser = _OntosArgumentParser(
        prog="ontos",
        description="Local-first documentation management for AI-assisted development",
        parents=[global_parser],
    )

    # Global-only options (not needed in subparsers)
    parser.add_argument(
        "--version", "-V",
        action="store_true",
        help="Show version and exit"
    )

    # Subcommands (all inherit from global_parser)
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # The registry owns command discovery and ordering.  Registrar functions
    # still own command-specific argparse details, but a mismatch now fails at
    # parser construction instead of silently creating drift.
    for spec in iter_command_specs(include_hidden=include_hidden):
        registrar = globals().get(spec.parser_builder)
        if not callable(registrar):
            raise RuntimeError(
                f"Command {spec.name!r} references missing parser builder {spec.parser_builder!r}"
            )
        before = set(subparsers.choices)
        registrar(subparsers, global_parser)
        added = set(subparsers.choices) - before
        if added != {spec.name}:
            raise RuntimeError(
                f"Parser builder {spec.parser_builder!r} declared {sorted(added)!r}; "
                f"expected only {spec.name!r}"
            )
        subparsers.choices[spec.name].set_defaults(
            _command_name=spec.name,
            _handler_name=spec.handler,
            _result_kind=spec.result_kind.value,
        )

    return parser


# ============================================================================
# Command registration
# ============================================================================


class _StoreWithDeprecatedShortFlag(argparse.Action):
    """Store a value and remember use of the legacy ``-f`` spelling."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        if option_string == "-f":
            setattr(namespace, f"_deprecated_{self.dest}", True)


def _add_scope_argument(
    parser,
    help="Scan scope: docs (default) or library (includes .ontos-internal)",
) -> None:
    """Add shared scan scope argument to a command parser."""
    parser.add_argument(
        "--scope",
        choices=["docs", "library"],
        default=None,
        help=help,
    )

def _register_activate(subparsers, parent):
    """Register activate command."""
    p = subparsers.add_parser(
        "activate",
        help="Best-effort agent activation with structured diagnostics",
        parents=[parent],
    )
    _add_scope_argument(p)
    p.add_argument(
        "--warnings",
        choices=["summary", "grouped", "full"],
        default="grouped",
        dest="warnings_mode",
        help=(
            "Warning detail level: grouped (default) buckets by rule_id with "
            "bounded samples, summary drops samples, full inlines every record"
        ),
    )
    p.add_argument(
        "--warning-rule",
        default=None,
        dest="warning_rule",
        metavar="RULE_ID",
        help="Only report warnings for one rule_id (e.g. orphan)",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Cap inline warning records (applies with --warnings full)",
    )
    p.set_defaults(func=_cmd_activate)

def _register_init(subparsers, parent):
    """Register init command."""
    p = subparsers.add_parser("init", help="Initialize Ontos in a project", parents=[parent])
    p.add_argument("--force", "-f", action="store_true",
                   help="Reset config and hooks; the previous files are saved as .bak")
    p.add_argument("--skip-hooks", action="store_true",
                   help="Don't install git hooks")
    p.add_argument("--yes", "-y", action="store_true",
                   help="Non-interactive mode: accept all defaults")
    # Scaffold flags (mutually exclusive)
    scaffold_group = p.add_mutually_exclusive_group()
    scaffold_group.add_argument("--scaffold", action="store_true",
                                help="Auto-scaffold untagged files (uses docs/ scope)")
    scaffold_group.add_argument("--no-scaffold", action="store_true",
                                help="Skip scaffold prompt")
    p.set_defaults(func=_cmd_init)


def _configure_map_arguments(p) -> None:
    """Add the canonical map arguments to map and its legacy alias."""
    p.add_argument("--strict", action="store_true",
                   help="Treat warnings as errors")
    p.add_argument("--output", "-o", type=Path,
                   help="Output path (default: Ontos_Context_Map.md)")
    p.add_argument("--obsidian", action="store_true",
                   help="Enable Obsidian-compatible output (wikilinks only)")
    p.add_argument("--compact", nargs="?", const="basic", default="off",
                   choices=["basic", "rich", "tiered"],
                   help="Compact output: 'basic' (default), 'rich' (with summaries), or 'tiered' (prose + ranked compact)")
    p.add_argument("--filter", "-F", "-f", metavar="EXPR",
                   action=_StoreWithDeprecatedShortFlag,
                   help="Filter documents by expression (e.g., 'type:strategy'). Use -F; -f is deprecated.")
    p.add_argument("--no-cache", action="store_true",
                   help="Bypass document cache (for debugging)")
    p.add_argument("--sync-agents", action="store_true",
                   help="Also update the Ontos text in AGENTS.md, if it has any")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Show full load diagnostics instead of grouped examples")
    _add_scope_argument(p)


def _register_map(subparsers, parent):
    """Register map command."""
    p = subparsers.add_parser("map", help="Generate context map", parents=[parent])
    _configure_map_arguments(p)
    p.set_defaults(func=_cmd_map)


def _register_log(subparsers, parent):
    """Register log command."""
    p = subparsers.add_parser("log", help="End session logging", parents=[parent])
    p.add_argument("topic", nargs="?",
                   help="Log entry title/topic")
    p.add_argument("--event-type", "-e",
                   help="Session event type (feature, fix, refactor, exploration, chore, decision, release)")
    p.add_argument("--source", "-s",
                   help="Session source (e.g., tool/agent name)")
    p.add_argument("--epoch",
                   help="(Deprecated) Alias for --source")
    p.add_argument("--title", "-t",
                   help="Log entry title (overrides positional topic)")
    p.add_argument("--auto", "--yes", dest="auto", action="store_true",
                   help="Skip confirmation prompt")
    p.set_defaults(func=_cmd_log)


def _register_doctor(subparsers, parent):
    """Register doctor command."""
    p = subparsers.add_parser("doctor", help="Health check and diagnostics", parents=[parent])
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Show detailed output")
    p.add_argument("--frontmatter", action="store_true",
                   help="Include precise frontmatter enum diagnostics")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_doctor)


def _register_maintain(subparsers, parent):
    """Register maintain command."""
    p = subparsers.add_parser(
        "maintain",
        help="Check the project and list routine repairs (--apply makes them)",
        parents=[parent]
    )
    p.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Show detailed output per task"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Run the checks and list file changes, but write nothing (default)"
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Make the listed changes to your files and refresh the context map"
    )
    p.add_argument(
        "--fix-frontmatter-enums",
        action="store_true",
        help="Plan or apply conservative type/status enum repairs"
    )
    p.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="TASK_NAME",
        help=(
            "Skip a maintenance task (repeatable or comma-separated). "
            "Tasks: migrate_untagged, consolidate_logs, regenerate_map, "
            "health_check, curation_stats, promote_check, review_proposals, "
            "check_links, sync_agents"
        )
    )
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_maintain)


def _register_link_check(subparsers, parent):
    """Register link-check command."""
    p = subparsers.add_parser(
        "link-check",
        help="Validate internal document references (frontmatter + body), duplicates, and orphans",
        parents=[parent],
    )
    _add_scope_argument(p)
    p.add_argument(
        "--summary",
        action="store_true",
        help="Fast summary-only mode: counters without findings lists (skips suggestions)",
    )
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Cap each findings list at N entries (summary counters stay complete)",
    )
    p.add_argument(
        "--no-suggestions",
        action="store_true",
        dest="no_suggestions",
        help="Skip fix-suggestion generation for broken references",
    )
    p.add_argument(
        "--frontmatter-only",
        action="store_true",
        dest="frontmatter_only",
        help="Skip body reference scanning (frontmatter refs only); "
             "not recommended for CI gates — body findings are skipped",
    )
    p.add_argument(
        "--no-orphans",
        action="store_true",
        dest="no_orphans",
        help="Skip orphan detection; removes the exit-3 (orphans-only) outcome — "
             "not recommended for CI gates",
    )
    p.set_defaults(func=_cmd_link_check)


def _register_rename(subparsers, parent):
    """Register rename command."""
    p = subparsers.add_parser(
        "rename",
        help="Plan or apply atomic ID rename across frontmatter and body references",
        description=(
            "Plan or apply atomic ID rename across frontmatter and body references.\n"
            "Dry-run by default. Use --apply to write changes."
        ),
        epilog="Dry-run by default. Use --apply to write changes.",
        parents=[parent],
    )
    p.add_argument("old_id", help="Existing document ID to rename")
    p.add_argument("new_id", help="Replacement document ID")
    p.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes (default: dry-run)",
    )
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_rename)


def _register_retrofit(subparsers, parent):
    """Register retrofit command."""
    p = subparsers.add_parser(
        "retrofit",
        help="Bulk-apply computed frontmatter fields (tags, aliases) to existing documents",
        description=(
            "Write computed tags + aliases into on-disk frontmatter.\n"
            "Dry-run by default. Use --apply to write changes."
        ),
        epilog="Dry-run by default. Use --apply to write changes.",
        parents=[parent],
    )
    p.add_argument(
        "--obsidian",
        action="store_true",
        help="Write computed tags + aliases to frontmatter",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes (default: dry-run)",
    )
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_retrofit)


def _register_env(subparsers, parent):
    """Register env command."""
    p = subparsers.add_parser(
        "env",
        help="Detect and document environment manifests",
        parents=[parent]
    )
    p.add_argument(
        "--write", "-w",
        action="store_true",
        help="Write environment documentation to .ontos/environment.md"
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing environment.md (required with --write if file exists)"
    )
    p.add_argument(
        "--format", "-f",
        choices=["text", "json"],
        default="text",
        action=_StoreWithDeprecatedShortFlag,
        help="Output format (default: text). Short flag -f is deprecated."
    )
    p.set_defaults(func=_cmd_env)


def _register_mcp(subparsers, parent):
    """Register MCP client config commands."""
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Manage MCP client configuration",
        parents=[parent],
    )
    mcp_parser.set_defaults(func=_cmd_mcp_root, mcp_command=None, _mcp_parser=mcp_parser)
    mcp_subparsers = mcp_parser.add_subparsers(
        dest="mcp_command",
        title="mcp commands",
        metavar="<command>",
    )

    install_parser = mcp_subparsers.add_parser(
        "install",
        help="Install or update a native MCP client config",
        parents=[parent],
    )
    install_parser.add_argument(
        "--client",
        choices=["antigravity", "cursor"],
        required=True,
        help="Native MCP client to configure",
    )
    install_parser.add_argument(
        "--scope",
        choices=["project", "user"],
        help="Config scope for clients that support multiple scopes",
    )
    install_parser.add_argument(
        "--workspace",
        type=Path,
        help="Workspace path to serve (defaults to the current Ontos project root)",
    )
    install_parser.add_argument(
        "--write-enabled",
        action="store_true",
        help="Generate a writable Ontos server entry (default: read-only)",
    )
    install_parser.add_argument(
        "--config-path",
        type=Path,
        help="Override the target client config path",
    )
    install_parser.set_defaults(func=_cmd_mcp_install)

    uninstall_parser = mcp_subparsers.add_parser(
        "uninstall",
        help="Remove the Ontos entry from a managed MCP client config",
        parents=[parent],
    )
    uninstall_parser.add_argument(
        "--client",
        choices=["antigravity", "cursor"],
        required=True,
        help="Managed MCP client to update",
    )
    uninstall_parser.add_argument(
        "--scope",
        choices=["project", "user"],
        help="Config scope for clients that support multiple scopes",
    )
    uninstall_parser.add_argument(
        "--config-path",
        type=Path,
        help="Override the target client config path",
    )
    uninstall_parser.set_defaults(func=_cmd_mcp_uninstall)

    print_config_parser = mcp_subparsers.add_parser(
        "print-config",
        help="Print a complete MCP config document without writing files",
        parents=[parent],
    )
    print_config_parser.add_argument(
        "--client",
        choices=["antigravity", "cursor", "claude-code", "codex", "vscode"],
        required=True,
        help="MCP client to render a config document for",
    )
    print_config_parser.add_argument(
        "--scope",
        choices=["project", "user"],
        help="Config scope for clients that support multiple scopes",
    )
    print_config_parser.add_argument(
        "--workspace",
        type=Path,
        help="Workspace path to serve (defaults to the current Ontos project root)",
    )
    print_config_parser.add_argument(
        "--write-enabled",
        action="store_true",
        help="Generate a writable Ontos server entry (default: read-only)",
    )
    print_config_parser.add_argument(
        "--config-path",
        type=Path,
        help="Override the reported target config path",
    )
    print_config_parser.set_defaults(func=_cmd_mcp_print_config)


def _register_serve(subparsers, parent):
    """Register serve command."""
    p = subparsers.add_parser(
        "serve",
        help="Start the Ontos MCP server",
        parents=[parent],
    )
    p.add_argument(
        "--workspace",
        type=Path,
        help="Workspace path to serve (defaults to the current working directory)",
    )
    p.add_argument(
        "--portfolio",
        action="store_true",
        help="Enable portfolio mode: index all projects under configured scan roots",
    )
    p.add_argument(
        "--read-only",
        action="store_true",
        help="Expose only read tools on the MCP surface",
    )
    p.set_defaults(func=_cmd_serve)


def _register_agents(subparsers, parent):
    """Register agents command."""
    p = subparsers.add_parser(
        "agents",
        help="Add or update the Ontos block in AGENTS.md or .cursorrules",
        parents=[parent],
    )
    p.add_argument("--force", "-f", action="store_true",
                   help="Accepted for compatibility; existing files are never overwritten")
    p.add_argument("--format", choices=["agents", "cursor"], default="agents",
                   help="Output format (default: agents)")
    p.add_argument("--all", dest="all_formats", action="store_true",
                   help="Add or update the block in both AGENTS.md and .cursorrules")
    p.add_argument("--output", "-o", type=Path,
                   help="Output path for AGENTS.md")
    _add_scope_argument(p, "Accepted for compatibility; has no effect")
    p.set_defaults(func=_cmd_agents)


def _register_agent_export(subparsers, parent):
    """Register agent-export command (deprecated alias for agents)."""
    p = subparsers.add_parser("agent-export", help=argparse.SUPPRESS, parents=[parent])
    p.add_argument("--force", "-f", action="store_true",
                   help="Accepted for compatibility; existing files are never overwritten")
    p.add_argument("--output", "-o", type=Path,
                   help="Output path")
    _add_scope_argument(p, "Accepted for compatibility; has no effect")
    p.set_defaults(func=_cmd_agent_export)


def _register_export(subparsers, parent):
    """Register export command with subcommands."""
    export_parser = subparsers.add_parser(
        "export",
        help="Export documents or instruction artifacts",
        parents=[parent]
    )
    export_parser.add_argument(
        "--all",
        action="store_true",
        help="Add or update the block in AGENTS.md, .cursorrules and CLAUDE.md",
    )
    export_parser.add_argument(
        "--force", "-f",
        action="store_true",
        help="Accepted for compatibility; existing files are never overwritten",
    )
    _add_scope_argument(export_parser, "Accepted for compatibility; has no effect")
    export_subparsers = export_parser.add_subparsers(
        dest="export_command",
        title="export commands",
        metavar="<command>"
    )

    # export data
    data_parser = export_subparsers.add_parser(
        "data",
        help="Export documents as structured JSON (use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    data_parser.add_argument("-o", "--output", type=Path,
                             help="Output file path")
    data_parser.add_argument("--type",
                             help="Filter by document type (comma-separated)")
    data_parser.add_argument("--status",
                             help="Filter by status (comma-separated)")
    data_parser.add_argument("--concept",
                             help="Filter by concept (comma-separated)")
    data_parser.add_argument("--no-content", action="store_true",
                             help="Exclude document content")
    data_parser.add_argument("--deterministic", action="store_true",
                             help="Stable output for testing")
    data_parser.add_argument("--force", "-f", action="store_true",
                             help="Overwrite existing file")
    _add_scope_argument(data_parser)
    data_parser.set_defaults(func=_cmd_export_data)

    # export claude
    claude_parser = export_subparsers.add_parser(
        "claude",
        help="Add or update the Ontos block in CLAUDE.md",
        parents=[parent]
    )
    claude_parser.add_argument("-o", "--output", type=Path,
                               help="Output path (default: CLAUDE.md)")
    claude_parser.add_argument("--force", "-f", action="store_true",
                               help="Accepted for compatibility; existing files are never overwritten")
    claude_parser.set_defaults(func=_cmd_export_claude)

    # Deprecated: bare 'export' defaults to 'export claude' with warning
    export_parser.set_defaults(func=_cmd_export_deprecated)


def _register_hook(subparsers, parent):
    """Register hook command (internal)."""
    p = subparsers.add_parser("hook", help=argparse.SUPPRESS, parents=[parent])
    p.add_argument("hook_type", choices=["pre-push", "pre-commit"],
                   help="Hook type to run")
    p.add_argument("extra_args", nargs="*", help="Extra arguments from git")
    p.set_defaults(func=_cmd_hook)


def _configure_verify_arguments(p) -> None:
    """Add the canonical verify arguments to verify and its legacy alias."""
    p.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="Specific file to verify"
    )
    p.add_argument(
        "--all", "-a",
        action="store_true",
        help="Verify all stale documents interactively (use --scope library to include .ontos-internal)"
    )
    p.add_argument(
        "--date", "-d",
        help="Verification date (YYYY-MM-DD, default: today)"
    )
    p.add_argument(
        "--portfolio",
        action="store_true",
        help="Compare portfolio DB against projects.json and report discrepancies",
    )
    p.add_argument(
        "--workspace-id",
        help="Limit --portfolio comparison to one workspace slug",
    )
    _add_scope_argument(p)


def _register_verify(subparsers, parent):
    """Register verify command."""
    p = subparsers.add_parser(
        "verify",
        help="Verify document describes dates",
        parents=[parent]
    )
    _configure_verify_arguments(p)
    p.set_defaults(func=_cmd_verify)


def _register_query(subparsers, parent):
    """Register query command."""
    p = subparsers.add_parser(
        "query",
        help="Search and analyze document graph (use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--depends-on", metavar="ID",
                       help="What does this document depend on?")
    group.add_argument("--depended-by", metavar="ID",
                       help="What documents depend on this one?")
    group.add_argument("--concept", metavar="TAG",
                       help="Find all documents with this concept")
    group.add_argument("--stale", metavar="DAYS", type=int,
                       help="Find documents not updated in N days")
    group.add_argument("--health", action="store_true",
                       help="Show graph health metrics")
    group.add_argument("--list-ids", action="store_true",
                       help="List all document IDs")
    
    p.add_argument("--dir", type=Path,
                   help="Documentation directory to scan")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_query)


def _register_schema_migrate(subparsers, parent):
    """Register schema migration command."""
    p = subparsers.add_parser(
        "schema-migrate",
        help="Migrate document schema versions (use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true",
                       help="Check which files need migration")
    group.add_argument("--dry-run", "-n", action="store_true",
                       help="Preview changes without applying")
    group.add_argument("--apply", action="store_true",
                       help="Apply schema migrations")
    
    p.add_argument("--dirs", nargs="+", type=Path,
                   help="Directories to scan")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_schema_migrate)


def _register_consolidate(subparsers, parent):
    """Register consolidate command."""
    p = subparsers.add_parser(
        "consolidate",
        help="Archive old session logs",
        parents=[parent]
    )
    p.add_argument(
        "--count",
        type=int,
        default=None,
        help=(
            "Number of newest logs to keep "
            "(default: workflow.log_retention_count, normally 20)"
        ),
    )
    p.add_argument(
        "--by-age",
        action="store_true",
        help="Use age-based instead of count-based"
    )
    p.add_argument(
        "--days",
        type=int,
        default=30,
        help="Age threshold in days, requires --by-age (default: 30)"
    )
    p.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Preview changes without applying"
    )
    p.add_argument(
        "--all", "-a", "--yes",
        action="store_true",
        help="Process all logs without prompting"
    )
    p.set_defaults(func=_cmd_consolidate)


def _register_promote(subparsers, parent):
    """Register promote command."""
    p = subparsers.add_parser(
        "promote",
        help="Promote documents to Level 2 (use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    p.add_argument("files", nargs="*", type=Path, help="Specific files to promote")
    p.add_argument("--check", action="store_true", help="Show promotable documents")
    p.add_argument("--all-ready", action="store_true", help="Promote all ready documents")
    p.add_argument("--yes", action="store_true", help="Auto-confirm interactive prompts")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_promote)


def _register_scaffold(subparsers, parent):
    """Register scaffold command."""
    p = subparsers.add_parser(
        "scaffold",
        help="Add missing Ontos fields to Markdown headers",
        description="Add missing Ontos fields to Markdown headers. Dry-run by default. Use --apply to write.",
        parents=[parent]
    )
    p.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="File(s) or directory to scaffold (default: scan all)"
    )
    mode_group = p.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Apply scaffolding (default: dry-run)"
    )
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying files (default)"
    )
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_scaffold)


def _register_stub(subparsers, parent):
    """Register stub command."""
    p = subparsers.add_parser(
        "stub",
        help="Create new document stub",
        parents=[parent]
    )
    p.add_argument("--goal", "-g", help="Goal description")
    p.add_argument("--type", "-t", dest="doc_type", help="Document type")
    p.add_argument("--id", help="Document ID")
    p.add_argument("--output", "-o", type=Path, help="Output file path")
    p.add_argument("--depends-on", "-d", help="Comma-separated list of dependencies")
    p.set_defaults(func=_cmd_stub)


def _register_migration_report(subparsers, parent):
    """Register migration-report command."""
    p = subparsers.add_parser(
        "migration-report",
        help="Analyze documents for migration safety (use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    p.add_argument("-o", "--output", type=Path,
                   help="Output file path")
    p.add_argument("--format", choices=["md", "json"], default="md",
                   help="Output format (default: md)")
    p.add_argument("--force", "-f", action="store_true",
                   help="Overwrite existing file")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_migration_report)


def _register_migrate_convenience(subparsers, parent):
    """Register migrate convenience command."""
    p = subparsers.add_parser(
        "migrate",
        help="Generate migration artifacts (snapshot + report; use --scope library to include .ontos-internal)",
        parents=[parent]
    )
    p.add_argument("--out-dir", type=Path, default=Path("./migration/"),
                   help="Output directory (default: ./migration/)")
    p.add_argument("--force", "-f", action="store_true",
                   help="Overwrite existing files")
    _add_scope_argument(p)
    p.set_defaults(func=_cmd_migrate_convenience)


def _register_tree_alias(subparsers, parent):
    """Register tree command (deprecated alias for map)."""
    p = subparsers.add_parser("tree", help=argparse.SUPPRESS, parents=[parent])
    _configure_map_arguments(p)
    p.set_defaults(func=_cmd_tree)


def _register_validate_alias(subparsers, parent):
    """Register validate command (deprecated alias for verify)."""
    p = subparsers.add_parser("validate", help=argparse.SUPPRESS, parents=[parent])
    _configure_verify_arguments(p)
    p.set_defaults(func=_cmd_validate)


# ============================================================================
# Command handlers
# ============================================================================

def _cmd_init(args) -> int:
    """Handle init command."""
    from ontos.commands.init import InitOptions, _run_init_command

    json_output = bool(getattr(args, "json", False))
    options = InitOptions(
        path=Path.cwd(),
        force=args.force,
        skip_hooks=getattr(args, "skip_hooks", False),
        yes=getattr(args, "yes", False) or json_output,
        scaffold=getattr(args, "scaffold", False),
        no_scaffold=(
            getattr(args, "no_scaffold", False)
            or (json_output and not getattr(args, "scaffold", False))
        ),
        json_output=json_output,
    )
    if json_output:
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code, msg = _run_init_command(options)
    else:
        code, msg = _run_init_command(options)

    if json_output:
        public_code = code if code in {0, 2, 3, 130} else int(ExitCode.INTERNAL)
        _emit_handler_result_json(
            command="init",
            exit_code=public_code,
            message=msg,
            data={"path": str(options.path)},
            warnings=[
                line.split(": ", 1)[1]
                for line in stderr.getvalue().splitlines()
                if line.startswith("Warning: ")
            ],
            error_code=(
                "E_INTERRUPTED"
                if public_code == ExitCode.INTERRUPTED
                else (
                    "E_USER_INPUT"
                    if public_code == ExitCode.USAGE
                    else "E_INIT_FAILED"
                )
            ),
            execution_succeeded=public_code in {ExitCode.CLEAN, ExitCode.WARNINGS},
            result_status=(
                "warnings" if public_code == ExitCode.WARNINGS else None
            ),
            result_kind="operation",
            exit_category=(
                "interrupted"
                if public_code == ExitCode.INTERRUPTED
                else None
            ),
        )
    else:
        _print_handler_message(code, msg, quiet=args.quiet)

    return public_code if json_output else code


def _cmd_map(args) -> int:
    """Handle map command."""
    from ontos.commands.map import map_command, MapOptions

    options = MapOptions(
        output=args.output,
        strict=args.strict,
        json_output=args.json,
        quiet=args.quiet or args.json,
        obsidian=args.obsidian,
        compact=CompactMode(args.compact) if args.compact != "off" else CompactMode.OFF,
        filter_expr=getattr(args, 'filter', None),
        no_cache=getattr(args, 'no_cache', False),
        sync_agents=getattr(args, 'sync_agents', False),
        scope=getattr(args, "scope", None),
        verbose=getattr(args, "verbose", False),
    )
    if getattr(args, "_deprecated_filter", False) and not args.json:
        invoked = getattr(args, "command", "map")
        print(f"Warning: {invoked} -f is deprecated; use -F.", file=sys.stderr)

    return map_command(options)


def _reject_invalid_limit(command: str, args, limit) -> bool:
    """Emit a usage error for --limit < 1; JSON mode keeps the envelope."""
    if limit is None or limit >= 1:
        return False
    message = "--limit must be >= 1"
    if getattr(args, "json", False):
        from ontos.ui.json_output import emit_command_error

        emit_command_error(
            command=command,
            exit_code=ExitCode.USAGE,
            code="E_USER_INPUT",
            message=message,
            result_kind="diagnostic",
            exit_category="usage",
        )
    else:
        print(f"Error: {message}", file=sys.stderr)
    return True


def _cmd_activate(args) -> int:
    """Handle activate command."""
    from ontos.commands.activate import ActivateOptions, activate_command

    limit = getattr(args, "limit", None)
    if _reject_invalid_limit("activate", args, limit):
        return int(ExitCode.USAGE)
    return activate_command(
        ActivateOptions(
            json_output=args.json,
            quiet=args.quiet,
            scope=getattr(args, "scope", None),
            warnings_mode=getattr(args, "warnings_mode", "grouped"),
            warning_rule=getattr(args, "warning_rule", None),
            limit=limit,
        )
    )


def _cmd_log(args) -> int:
    """Handle log command."""
    from ontos.commands.log import log_command, LogOptions

    options = LogOptions(
        event_type=args.event_type or "",
        source=args.source or "",
        epoch=args.epoch or "",
        title=args.title or "",
        topic=args.topic or "",
        auto=args.auto,
        json_output=args.json,
        quiet=args.quiet,
    )

    return log_command(options)


def _cmd_doctor(args) -> int:
    """Handle doctor command."""
    from ontos.commands.doctor import (
        DoctorOptions,
        _run_doctor_command,
        emit_verbose_config,
        format_doctor_output,
    )
    from ontos.ui.json_output import to_json
    from ontos.ui.output import OutputHandler

    options = DoctorOptions(
        verbose=args.verbose,
        json_output=args.json,
        scope=getattr(args, "scope", None),
        frontmatter=getattr(args, "frontmatter", False),
    )
    output = OutputHandler(quiet=args.quiet or args.json)

    emit_verbose_config(options, output)

    diagnostic_exit_code, result = _run_doctor_command(options)
    exit_code = (
        int(ExitCode.CLEAN)
        if diagnostic_exit_code == ExitCode.WARNINGS
        else diagnostic_exit_code
    )

    if args.json:
        if result.warnings and not result.failed:
            message = "Health check complete with warnings"
        elif exit_code == ExitCode.CLEAN:
            message = "Health check complete"
        else:
            message = "Health check failed"
        payload = {
            "status": result.status,
            "checks": [to_json(c) for c in result.checks],
            "summary": {
                "passed": result.passed,
                "failed": result.failed,
                "warnings": result.warnings
            },
        }
        _emit_handler_result_json(
            command="doctor",
            exit_code=exit_code,
            message=message,
            data=payload,
            execution_succeeded=True,
            result_status=result.status,
        )
    elif not args.quiet:
        output.plain(format_doctor_output(result, verbose=args.verbose))

    return exit_code


def _cmd_maintain(args) -> int:
    """Handle maintain command."""
    from ontos.commands.maintain import maintain_command, MaintainOptions

    options = MaintainOptions(
        verbose=getattr(args, "verbose", False),
        dry_run=getattr(args, "dry_run", False),
        apply=getattr(args, "apply", False),
        fix_frontmatter_enums=getattr(args, "fix_frontmatter_enums", False),
        skip=getattr(args, "skip", []),
        quiet=args.quiet,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )

    return maintain_command(options)


def _cmd_link_check(args) -> int:
    """Handle link-check command."""
    from ontos.commands.link_check import LinkCheckOptions, link_check_command

    limit = getattr(args, "limit", None)
    if _reject_invalid_limit("link-check", args, limit):
        return int(ExitCode.USAGE)
    options = LinkCheckOptions(
        scope=getattr(args, "scope", None),
        json_output=args.json,
        quiet=args.quiet,
        suggestions=not getattr(args, "no_suggestions", False),
        summary=getattr(args, "summary", False),
        limit=limit,
        frontmatter_only=getattr(args, "frontmatter_only", False),
        include_orphans=not getattr(args, "no_orphans", False),
    )
    return link_check_command(options)


def _cmd_rename(args) -> int:
    """Handle rename command."""
    from ontos.commands.rename import RenameOptions, rename_command

    options = RenameOptions(
        old_id=args.old_id,
        new_id=args.new_id,
        apply=getattr(args, "apply", False),
        scope=getattr(args, "scope", None),
        json_output=args.json,
        quiet=args.quiet,
    )
    return rename_command(options)


def _cmd_retrofit(args) -> int:
    """Handle retrofit command."""
    from ontos.commands.retrofit import RetrofitOptions, retrofit_command

    options = RetrofitOptions(
        obsidian=getattr(args, "obsidian", False),
        apply=getattr(args, "apply", False),
        scope=getattr(args, "scope", None),
        json_output=args.json,
        quiet=args.quiet,
    )
    return retrofit_command(options)


def _cmd_env(args) -> int:
    """Handle env command."""
    from ontos.commands.env import EnvOptions, _run_env_command

    options = EnvOptions(
        path=Path.cwd(),
        write=getattr(args, "write", False),
        force=getattr(args, "force", False),  # v1.1: --force flag
        format="json" if args.json else getattr(args, "format", "text"),
        quiet=args.quiet or args.json,
    )
    if getattr(args, "_deprecated_format", False) and not args.json:
        print("Warning: env -f is deprecated; use --format.", file=sys.stderr)

    with _suppress_command_output_for_json(args.json):
        exit_code, output = _run_env_command(options)

    if args.json:
        parsed: object = {}
        if output:
            try:
                parsed = json.loads(output)
            except Exception:
                parsed = {"output": output}
        _emit_handler_result_json(
            command="env",
            exit_code=exit_code,
            message=(
                "Environment detection complete with warnings"
                if exit_code == ExitCode.WARNINGS
                else "Environment detection complete"
                if exit_code == ExitCode.CLEAN
                else output
            ),
            data=parsed,
        )
    elif options.format == "json":
        _print_handler_message(exit_code, output, quiet=args.quiet)
    else:
        _print_handler_message(exit_code, output, quiet=args.quiet)

    return exit_code


def _cmd_mcp_root(args) -> int:
    """Handle bare `ontos mcp` by showing help."""
    parser = getattr(args, "_mcp_parser", None)
    if args.json:
        _emit_handler_result_json(
            command="mcp",
            exit_code=ExitCode.USAGE,
            message="No mcp subcommand specified",
            error_code="E_NO_COMMAND",
            exit_category="usage",
        )
    elif parser is not None and not args.quiet:
        parser.print_help()
    return int(ExitCode.USAGE)


def _cmd_mcp_install(args) -> int:
    """Handle `ontos mcp install`."""
    from ontos.commands.mcp import MCPInstallOptions, _run_mcp_install_command

    options = MCPInstallOptions(
        client=args.client,
        scope=getattr(args, "scope", None),
        workspace=getattr(args, "workspace", None),
        write_enabled=getattr(args, "write_enabled", False),
        config_path=getattr(args, "config_path", None),
    )
    exit_code, message, data = _run_mcp_install_command(options)

    if args.json:
        _emit_handler_result_json(
            command="mcp install",
            exit_code=exit_code,
            message=message,
            data=data,
        )
    elif not args.quiet:
        _print_handler_message(exit_code, message, quiet=False)
        if exit_code != 0 and data.get("fallback_snippet"):
            print("", file=sys.stderr)
            print(data["fallback_snippet"], file=sys.stderr)

    return exit_code


def _cmd_mcp_uninstall(args) -> int:
    """Handle `ontos mcp uninstall`."""
    from ontos.commands.mcp import MCPUninstallOptions, _run_mcp_uninstall_command

    options = MCPUninstallOptions(
        client=args.client,
        scope=getattr(args, "scope", None),
        config_path=getattr(args, "config_path", None),
    )
    exit_code, message, data = _run_mcp_uninstall_command(options)

    if args.json:
        _emit_handler_result_json(
            command="mcp uninstall",
            exit_code=exit_code,
            message=message,
            data=data,
        )
    elif not args.quiet:
        _print_handler_message(exit_code, message, quiet=False)
        if exit_code != 0 and data.get("fallback_snippet"):
            print("", file=sys.stderr)
            print(data["fallback_snippet"], file=sys.stderr)

    return exit_code


def _cmd_mcp_print_config(args) -> int:
    """Handle `ontos mcp print-config`."""
    from ontos.commands.mcp import MCPPrintConfigOptions, _run_mcp_print_config_command

    options = MCPPrintConfigOptions(
        client=args.client,
        scope=getattr(args, "scope", None),
        workspace=getattr(args, "workspace", None),
        write_enabled=getattr(args, "write_enabled", False),
        config_path=getattr(args, "config_path", None),
    )
    exit_code, message, data = _run_mcp_print_config_command(options)

    if args.json:
        _emit_handler_result_json(
            command="mcp print-config",
            exit_code=exit_code,
            message=message,
            data=data,
        )
    elif not args.quiet and exit_code == 0:
        print(data["snippet"], end="")
        print(f"Target path: {data['config_path']}", file=sys.stderr)
    elif not args.quiet:
        _print_handler_message(exit_code, message, quiet=False)

    return exit_code


def _cmd_agents(args) -> int:
    """Handle agents command."""
    from ontos.commands.agents import AgentsOptions, _run_agents_command

    options = AgentsOptions(
        output_path=args.output,
        format=getattr(args, 'format', 'agents'),
        all_formats=getattr(args, 'all_formats', False),
    )

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_agents_command(options)

    if args.json:
        _emit_handler_result_json(
            command="agents",
            exit_code=exit_code,
            message=message,
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_serve(args) -> int:
    """Handle MCP server startup."""
    start_path = args.workspace or Path.cwd()
    resolved_start = start_path.expanduser().resolve()
    if not resolved_start.exists():
        raise OntosUserError(
            f"Workspace path does not exist: {start_path}",
            code="E_WORKSPACE_NOT_FOUND",
        )

    try:
        # Setup-only stdout redirect: stray prints during imports/workspace
        # resolution must not reach the JSON-RPC wire. The redirect MUST end
        # before serve() runs — FastMCP's stdio transport snapshots sys.stdout
        # at server.run() time, so an active redirect routes every response to
        # stderr and breaks the initialize handshake.
        with contextlib.redirect_stdout(sys.stderr):
            from ontos.io.files import find_project_root

            workspace_root = find_project_root(start_path=resolved_start)
            from ontos.mcp import serve
            portfolio = bool(getattr(args, "portfolio", False))
            read_only = bool(getattr(args, "read_only", False))
        return serve(workspace_root, portfolio=portfolio, read_only=read_only)
    except FileNotFoundError as exc:
        raise OntosUserError(str(exc), code="E_WORKSPACE_NOT_FOUND") from exc
    except ModuleNotFoundError as exc:
        if exc.name and (
            exc.name == "mcp"
            or exc.name.startswith("mcp.")
            or exc.name == "pydantic"
            or exc.name.startswith("pydantic.")
        ):
            raise OntosUserError(
                "MCP support is not installed. Run 'pip install ontos[mcp]' and retry.",
                code="E_MCP_NOT_INSTALLED",
            ) from exc
        raise
    except OntosUserError:
        raise
    except Exception as exc:
        raise OntosInternalError(str(exc), code="E_MCP_STARTUP") from exc


def _cmd_agent_export(args) -> int:
    """Handle agent-export command (deprecated - delegates to agents)."""
    import sys
    if not args.json:
        print("Warning: 'ontos agent-export' is deprecated. Use 'ontos agents' instead.", file=sys.stderr)
    
    from ontos.commands.agents import AgentsOptions, _run_agents_command

    options = AgentsOptions(output_path=args.output)

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_agents_command(options)

    if args.json:
        _emit_handler_result_json(
            command="agent-export",
            exit_code=exit_code,
            message=message,
            data={"deprecated": True},
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_export_data(args) -> int:
    """Handle export data command."""
    from ontos.commands.export_data import ExportDataOptions, _run_export_data_command

    options = ExportDataOptions(
        output_path=args.output,
        types=args.type,
        status=args.status,
        concepts=args.concept,
        no_content=args.no_content,
        deterministic=args.deterministic,
        force=args.force,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_export_data_command(options)

    if args.json:
        data = {}
        if exit_code == 0 and not args.output and message:
            try:
                data = json.loads(message)
            except Exception:
                data = {"output": message}
        elif args.output:
            data = {"output_path": str(args.output)}
        _emit_handler_result_json(
            command="export data",
            exit_code=exit_code,
            message=(
                message
                if exit_code != ExitCode.CLEAN or args.output
                else "Exported to stdout"
            ),
            data=data,
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_export_claude(args) -> int:
    """Handle export claude command."""
    from ontos.commands.export_claude import (
        ExportClaudeOptions,
        _run_export_claude_command,
    )

    options = ExportClaudeOptions(
        output_path=args.output,
        quiet=args.quiet,
        json_output=args.json,
    )

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_export_claude_command(options)

    if args.json:
        _emit_handler_result_json(
            command="export claude",
            exit_code=exit_code,
            message=message,
            data={"output_path": str(args.output) if args.output else None},
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_export_deprecated(args) -> int:
    """Handle deprecated bare export command."""
    if getattr(args, "all", False):
        from ontos.core.instruction_artifacts import (
            find_repo_root,
            generate_all_instruction_exports,
        )

        repo_root = find_repo_root()
        if repo_root is None:
            if args.json:
                _emit_handler_result_json(
                    command="export",
                    exit_code=2,
                    message="Error: No repository found. Run from within a git repository or Ontos project.",
                    error_code="E_USER_INPUT",
                )
            elif not args.quiet:
                print(
                    "Error: No repository found. Run from within a git repository or Ontos project.",
                    file=sys.stderr,
                )
            return 2

        with _suppress_command_output_for_json(args.json):
            exit_code, results = generate_all_instruction_exports(repo_root=repo_root)
        artifacts = {
            name: {
                "path": item.path,
                "created": item.created,
                "message": item.message,
            }
            for name, item in results.items()
        }
        message = "Export all completed" if exit_code == 0 else "Export all completed with failures"
        if args.json:
            _emit_handler_result_json(
                command="export",
                exit_code=exit_code,
                message=message,
                data={"artifacts": artifacts},
            )
        elif not args.quiet:
            stream = (
                sys.stderr
                if exit_code in {ExitCode.USAGE, ExitCode.INTERNAL}
                else sys.stdout
            )
            print(message, file=stream)
            for name, item in artifacts.items():
                print(f"  - {name}: {item['message']}", file=stream)
        return exit_code

    if not args.json:
        print("Warning: 'ontos export' is deprecated. Use 'ontos export claude' or 'ontos export data'.", file=sys.stderr)

    # Ensure args has required attributes for _cmd_export_claude
    if not hasattr(args, 'output'):
        setattr(args, 'output', None)

    # Delegate to export claude
    return _cmd_export_claude(args)


def _cmd_schema_migrate(args) -> int:
    """Handle schema-migrate command."""
    from ontos.commands.migrate import MigrateOptions, _run_migrate_command

    options = MigrateOptions(
        check=args.check,
        dry_run=args.dry_run,
        apply=args.apply,
        dirs=args.dirs,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_migrate_command(options)
    if args.json:
        check_completed = args.check and exit_code in {
            ExitCode.CLEAN,
            ExitCode.FINDINGS,
        }
        _emit_handler_result_json(
            command="schema-migrate",
            exit_code=exit_code,
            message=message,
            execution_succeeded=(
                exit_code in {ExitCode.CLEAN, ExitCode.WARNINGS}
                or check_completed
            ),
            result_status=(
                "findings"
                if exit_code == ExitCode.FINDINGS and check_completed
                else "warnings"
                if exit_code == ExitCode.WARNINGS
                else None
            ),
        )
    elif exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}:
        _print_handler_message(exit_code, message, quiet=args.quiet)
    return exit_code


def _cmd_migration_report(args) -> int:
    """Handle migration-report command."""
    from ontos.commands.migration_report import (
        MigrationReportOptions,
        _run_migration_report_command,
    )

    options = MigrationReportOptions(
        output_path=args.output,
        # Global --json selects the structured report dialect just as it does
        # for `env`; otherwise the default Markdown formatter would be
        # suppressed and the command envelope would carry an empty payload.
        format="json" if args.json and not args.output else args.format,
        force=args.force,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_migration_report_command(options)

    if args.json:
        data = {}
        if exit_code == 0 and not args.output and message:
            try:
                data = json.loads(message)
            except Exception:
                data = {"output": message}
        elif args.output:
            data = {"output_path": str(args.output)}
        _emit_handler_result_json(
            command="migration-report",
            exit_code=exit_code,
            message=(
                message
                if exit_code != ExitCode.CLEAN or args.output
                else "Report output to stdout"
            ),
            data=data,
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_migrate_convenience(args) -> int:
    """Handle migrate convenience command."""
    from ontos.commands.migrate_cmd import (
        MigrateOptions,
        _run_migrate_convenience_command,
    )

    options = MigrateOptions(
        out_dir=args.out_dir,
        force=args.force,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )

    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_migrate_convenience_command(options)

    if args.json:
        _emit_handler_result_json(
            command="migrate",
            exit_code=exit_code,
            message=message,
            data={"out_dir": str(args.out_dir)},
        )
    else:
        _print_handler_message(exit_code, message, quiet=args.quiet)

    return exit_code


def _cmd_consolidate(args) -> int:
    """Handle consolidate command."""
    from ontos.commands.consolidate import (
        ConsolidateOptions,
        _run_consolidate_command,
    )

    options = ConsolidateOptions(
        count=args.count,
        by_age=args.by_age,
        days=args.days,
        dry_run=args.dry_run,
        quiet=args.quiet or args.json,
        all=args.all or args.json,
        json_output=args.json,
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_consolidate_command(options)
    if args.json:
        _emit_handler_result_json(
            command="consolidate",
            exit_code=exit_code,
            message=message,
        )
    elif exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}:
        _print_handler_message(exit_code, message, quiet=args.quiet)
    return exit_code


def _cmd_stub(args) -> int:
    """Handle stub command."""
    from ontos.commands.stub import StubOptions, _run_stub_command

    # Parse depends_on
    depends_on = None
    if args.depends_on:
        depends_on = [d.strip() for d in args.depends_on.split(',') if d.strip()]

    options = StubOptions(
        goal=args.goal,
        doc_type=args.doc_type,
        id=args.id,
        output=args.output,
        depends_on=depends_on,
        quiet=args.quiet or args.json,
        json_output=args.json,
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_stub_command(options)
    if args.json:
        _emit_handler_result_json(
            command="stub",
            exit_code=exit_code,
            message=message,
        )
    elif exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}:
        _print_handler_message(exit_code, message, quiet=args.quiet)
    return exit_code


def _cmd_promote(args) -> int:
    """Handle promote command."""
    from ontos.commands.promote import PromoteOptions, _run_promote_command

    options = PromoteOptions(
        files=args.files,
        check=args.check,
        all_ready=args.all_ready,
        quiet=args.quiet or args.json,
        json_output=args.json,
        yes=getattr(args, "yes", False) or args.json,
        scope=getattr(args, "scope", None),
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_promote_command(options)
    if args.json:
        _emit_handler_result_json(
            command="promote",
            exit_code=exit_code,
            message=message,
        )
    elif exit_code in {ExitCode.USAGE, ExitCode.INTERNAL, ExitCode.INTERRUPTED}:
        _print_handler_message(exit_code, message, quiet=args.quiet)
    return exit_code


def _cmd_query(args) -> int:
    """Handle query command."""
    from ontos.commands.query import QueryOptions, _run_query_command
    from ontos.core.config import ConfigError

    options = QueryOptions(
        depends_on=args.depends_on,
        depended_by=args.depended_by,
        concept=args.concept,
        stale=args.stale,
        health=args.health,
        list_ids=args.list_ids,
        directory=args.dir,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )
    try:
        with _suppress_command_output_for_json(args.json):
            exit_code, message = _run_query_command(options)
    except (FileNotFoundError, ConfigError) as exc:
        message = str(exc)
        if args.json:
            _emit_handler_result_json(
                command="query",
                exit_code=ExitCode.USAGE,
                message=message,
                error_code="E_USER_INPUT",
                execution_succeeded=False,
            )
        elif not args.quiet:
            print(f"Error: {message}", file=sys.stderr)
        return int(ExitCode.USAGE)
    except (OSError, TypeError, ValueError) as exc:
        message = str(exc)
        if args.json:
            _emit_handler_result_json(
                command="query",
                exit_code=ExitCode.INTERNAL,
                message=message,
                error_code="E_COMMAND_FAILED",
                execution_succeeded=False,
            )
        elif not args.quiet:
            print(f"Error: {message}", file=sys.stderr)
        return int(ExitCode.INTERNAL)
    if args.json:
        _emit_handler_result_json(
            command="query",
            exit_code=exit_code,
            message=message,
            data=options.runtime_data if options.runtime_data else {},
            error_code=(
                "E_USER_INPUT"
                if exit_code == ExitCode.USAGE
                else "E_COMMAND_FAILED"
            ),
        )
    return exit_code


def _cmd_verify(args) -> int:
    """Handle verify command."""
    if getattr(args, "workspace_id", None) and not getattr(args, "portfolio", False):
        raise OntosUserError(
            "--workspace-id requires --portfolio",
            code="E_USER_INPUT",
        )

    if not getattr(args, "portfolio", False) and not args.path and not args.all:
        raise OntosUserError(
            "Specify a file path or use --all",
            code="E_USER_INPUT",
        )

    if getattr(args, "portfolio", False):
        from ontos.commands.verify import verify_portfolio
        from ontos.mcp.portfolio_config import ensure_portfolio_config, load_portfolio_config

        try:
            # Write-then-read: init the config on first use, then read it.
            ensure_portfolio_config()
            config = load_portfolio_config()
        except OSError as exc:
            message = f"Unable to load portfolio config: {exc}"
            if args.json:
                _emit_handler_result_json(
                    command="verify",
                    exit_code=ExitCode.INTERNAL,
                    message=message,
                    data={"error": True},
                    error_code="E_COMMAND_FAILED",
                )
            else:
                print(message, file=sys.stderr)
            return int(ExitCode.INTERNAL)
        except (ValueError, TypeError) as exc:
            message = f"Invalid portfolio config: {exc}"
            if args.json:
                _emit_handler_result_json(
                    command="verify",
                    exit_code=ExitCode.USAGE,
                    message=message,
                    data={"error": True},
                    error_code="E_USER_INPUT",
                )
            else:
                print(message, file=sys.stderr)
            return int(ExitCode.USAGE)
        if not config.registry_path:
            raise OntosUserError(
                "Portfolio verification requires an explicit "
                "portfolio.registry_path in "
                "~/.config/ontos/portfolio.toml.",
                code="E_PORTFOLIO_REGISTRY_REQUIRED",
            )
        registry_path = Path(config.registry_path).expanduser()
        verify_kwargs = {
            "portfolio_db_path": Path.home() / ".config" / "ontos" / "portfolio.db",
            "registry_path": registry_path,
            "workspace_id": getattr(args, "workspace_id", None),
        }
        if not args.json:
            return verify_portfolio(json_output=False, **verify_kwargs)

        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            exit_code = verify_portfolio(json_output=True, **verify_kwargs)
        raw_payload = captured.getvalue().strip()
        try:
            payload = json.loads(raw_payload) if raw_payload else {}
        except json.JSONDecodeError:
            payload = {"output": raw_payload}
        completed = exit_code in {ExitCode.CLEAN, ExitCode.FINDINGS}
        _emit_handler_result_json(
            command="verify",
            exit_code=exit_code,
            message=str(payload.get("summary", "Portfolio verification complete"))
            if isinstance(payload, dict)
            else "Portfolio verification complete",
            data=payload,
            execution_succeeded=completed,
            result_status=("clean" if exit_code == 0 else "findings")
            if completed
            else None,
            error_code=(
                "E_USER_INPUT"
                if exit_code == ExitCode.USAGE
                else "E_COMMAND_FAILED"
            ),
        )
        return exit_code

    from ontos.commands.verify import VerifyOptions, _run_verify_command

    options = VerifyOptions(
        path=args.path,
        all=args.all,
        date=args.date,
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_verify_command(options)
    if args.json:
        _emit_handler_result_json(
            command="verify",
            exit_code=exit_code,
            message=message,
            error_code=(
                "E_USER_INPUT"
                if exit_code == ExitCode.USAGE
                else "E_COMMAND_FAILED"
            ),
        )
    return exit_code


def _cmd_scaffold(args) -> int:
    """Handle scaffold command."""
    from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

    options = ScaffoldOptions(
        paths=args.paths if args.paths else None,
        apply=args.apply,
        dry_run=(args.dry_run or not args.apply),
        quiet=args.quiet or args.json,
        json_output=args.json,
        scope=getattr(args, "scope", None),
    )
    with _suppress_command_output_for_json(args.json):
        exit_code, message = _run_scaffold_command(options)
    if args.json:
        _emit_handler_result_json(
            command="scaffold",
            exit_code=exit_code,
            message=message,
            data={"failures": options.runtime_failures},
        )
    return exit_code


def _cmd_tree(args) -> int:
    """Handle tree command (deprecated alias for map)."""
    import sys
    if not args.json:
        print("Warning: 'ontos tree' is deprecated. Use 'ontos map' instead.", file=sys.stderr)
    return _cmd_map(args)


def _cmd_validate(args) -> int:
    """Handle validate command (deprecated alias for verify)."""
    import sys
    if not args.json:
        print("Warning: 'ontos validate' is deprecated. Use 'ontos verify' instead.", file=sys.stderr)
    return _cmd_verify(args)


def _cmd_hook(args) -> int:
    """Handle hook command."""
    from ontos.commands.hook import HookOptions, evaluate_hook, hook_command

    options = HookOptions(
        hook_type=args.hook_type,
        args=getattr(args, "extra_args", []),
        json_output=args.json,
    )

    if args.json:
        evaluation = evaluate_hook(options)
        counts = {
            "findings": 1 if evaluation.result_status == "findings" else 0,
            "warnings": 1 if evaluation.result_status == "warnings" else 0,
            "errors": 1 if evaluation.result_status == "error" else 0,
        }
        _emit_handler_result_json(
            command="hook",
            exit_code=evaluation.json_exit_code,
            message=evaluation.message,
            data={
                "hook_type": args.hook_type,
                "allowed": evaluation.human_exit_code == 0,
                "summary": counts,
            },
            error_code=evaluation.error_code or "E_HOOK_FAILED",
            execution_succeeded=evaluation.execution_succeeded,
            result_status=evaluation.result_status,
            result_kind="diagnostic",
        )
        return evaluation.json_exit_code

    return hook_command(options)


# ============================================================================
# Main entry point
# ============================================================================

def main() -> int:
    """Main entry point for CLI."""
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe cannot take every character that a path or message has.
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors=stream.errors)
    argv = sys.argv[1:]
    requested_command = _first_command(argv)
    json_requested = _preparse_json(argv)
    include_hidden = requested_command in HIDDEN_COMMANDS
    parser = create_parser(include_hidden=include_hidden)
    parse_stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(parse_stderr) if json_requested else contextlib.nullcontext():
            args = parser.parse_args()
    except SystemExit as exc:
        if not json_requested or int(exc.code or 0) != int(ExitCode.USAGE):
            raise
        detail = parse_stderr.getvalue()
        emit_command_error(
            command=requested_command or "ontos",
            exit_code=ExitCode.USAGE,
            code="E_USAGE",
            message=_argparse_error_message(detail),
            details=detail.strip() or None,
            exit_category="usage",
        )
        return int(ExitCode.USAGE)

    # Handle --version
    if args.version:
        if args.json:
            emit_command_success(
                command="ontos",
                exit_code=0,
                message="Version",
                data={"version": ontos.__version__},
            )
        else:
            print(f"ontos {ontos.__version__}")
        return 0

    # No command specified
    if not args.command:
        if args.json:
            emit_command_error(
                command="ontos",
                exit_code=ExitCode.USAGE,
                code="E_NO_COMMAND",
                message="No command specified",
                exit_category="usage",
            )
        else:
            parser.print_help()
        return int(ExitCode.USAGE)

    # Route to command handler
    try:
        selected_handler = handler_name(args)
        handler = globals().get(selected_handler) if selected_handler else None
        if handler is None and get_command_spec(args.command) is None:
            injected = getattr(args, "func", None)
            if callable(injected):
                handler = injected
        if not callable(handler):
            raise OntosInternalError(
                f"Command {args.command!r} has no registered handler",
                code="E_COMMAND_REGISTRY",
            )
        return handler(args)
    except OntosUserError as e:
        if args.json:
            emit_command_error(
                command=command_path(args),
                exit_code=ExitCode.USAGE,
                code=e.code,
                message=str(e),
                details=e.details,
                exit_category="usage",
            )
        else:
            print(f"Error: {e}", file=sys.stderr)
        return int(ExitCode.USAGE)
    except OntosInternalError as e:
        if args.json:
            emit_command_error(
                command=command_path(args),
                exit_code=ExitCode.INTERNAL,
                code=e.code,
                message=str(e),
                details=e.details,
                exit_category="internal",
            )
        else:
            print(f"Error: {e}", file=sys.stderr)
        return int(ExitCode.INTERNAL)
    except KeyboardInterrupt:
        if args.json:
            emit_command_error(
                command=command_path(args),
                exit_code=ExitCode.INTERRUPTED,
                code="E_INTERRUPTED",
                message="Interrupted",
                exit_category="interrupted",
            )
        elif not args.quiet:
            print("\nInterrupted", file=sys.stderr)
        return int(ExitCode.INTERRUPTED)
    except Exception as e:
        if args.json:
            emit_command_error(
                command=command_path(args),
                exit_code=ExitCode.INTERNAL,
                code="E_INTERNAL",
                message=f"Internal error: {e}",
                exit_category="internal",
            )
        else:
            print(f"Error: {e}", file=sys.stderr)
        return int(ExitCode.INTERNAL)


if __name__ == "__main__":
    sys.exit(main())
