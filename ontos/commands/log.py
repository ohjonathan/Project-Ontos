"""
Session log creation command.

Orchestrates the creation of session logs using
extracted core and io modules.

Phase 2 Decomposition - Created from Phase2-Implementation-Spec.md Section 4.11
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Set, Tuple

from ontos.core.suggestions import suggest_impacts, load_document_index, validate_concepts
from ontos.core.config import ConfigError, PathsConfig
from ontos.core.context import SessionContext
from ontos.core.schema import serialize_frontmatter
from ontos.core.types import TEMPLATES, SECTION_TEMPLATES
from ontos.io.config import load_project_config
from ontos.ui.json_output import ExitCode, emit_command_error, emit_command_success
from ontos.ui.output import OutputHandler


# Event type aliases for common shorthand names
EVENT_TYPE_ALIASES = {
    "feat": "feature",
    "docs": "chore",
    "test": "chore",
    "perf": "refactor",
    "release": "chore",
}


def _get_template(event_type: str) -> str:
    """Get template for event type, handling aliases."""
    canonical = EVENT_TYPE_ALIASES.get(event_type, event_type)
    return TEMPLATES.get(canonical, TEMPLATES.get("chore", ""))


@dataclass
class EndSessionOptions:
    """Configuration options for session log creation."""
    event_type: str = "chore"
    topic: Optional[str] = None
    auto_mode: bool = False
    source: Optional[str] = None
    concepts: List[str] = field(default_factory=list)
    impacts: List[str] = field(default_factory=list)
    branch: Optional[str] = None


@dataclass
class LogOptions:
    """CLI-level options for log command."""
    event_type: str = ""
    source: str = ""
    epoch: str = ""  # Deprecated: alias for source
    title: str = ""
    topic: str = ""
    auto: bool = False
    json_output: bool = False
    quiet: bool = False


def _legacy_logs_dir_notice(project_root: Path) -> Optional[str]:
    """Say so when LOGS_DIR is set in an ``ontos_config.py`` Ontos no longer reads."""
    if load_project_config(repo_root=project_root).paths.logs_dir != PathsConfig().logs_dir:
        return None  # already moved to .ontos.toml
    for relative in ("ontos_config.py", ".ontos/scripts/ontos_config.py"):
        try:
            text = (project_root / relative).read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        if re.search(r"^[ \t]*LOGS_DIR\s*[:=]", text, re.MULTILINE):
            return (
                f"Ontos no longer runs {relative}, so its LOGS_DIR is ignored. "
                "Set logs_dir under [paths] in .ontos.toml instead."
            )
    return None


def create_session_log(
    project_root: Path,
    options: EndSessionOptions,
    git_info: Dict[str, Any]
) -> Tuple[str, Path]:
    """Create a session log file.

    Args:
        project_root: Path to project root
        options: Session log options
        git_info: Dictionary with git information (branch, commits, changed_files)

    Returns:
        Tuple of (log content, output path)
    """
    # Determine log metadata
    branch = options.branch or git_info.get("branch", "unknown")
    date_str = datetime.now().strftime("%Y-%m-%d")
    
    # Generate topic slug
    topic = options.topic or _generate_auto_topic(git_info.get("commits", []))
    topic_slug = _slugify(topic)
    
    # Generate log ID
    log_id = f"log_{date_str.replace('-', '')}_{topic_slug}"
    
    # Build frontmatter
    frontmatter = _build_frontmatter(
        log_id=log_id,
        event_type=options.event_type,
        source=options.source or "unknown",
        branch=branch,
        concepts=options.concepts,
        impacts=options.impacts,
    )
    
    # Get template body (with alias support for Bug 3 fix)
    template = _get_template(options.event_type)
    
    # Fill in section placeholders
    body = f"# {topic}\n\n{template}"
    for section, placeholder in SECTION_TEMPLATES.items():
        body = body.replace(f"## {section}\n\n", f"## {section}\n\n{placeholder}\n\n")
    
    # Combine content
    content = f"---\n{frontmatter}\n---\n\n{body}"
    
    config = load_project_config(repo_root=project_root)
    configured_logs_dir = Path(config.paths.logs_dir)

    # Keep the configured path lexical so the no-follow writer can reject
    # symlinked path components instead of resolving through them.
    logs_dir = (
        configured_logs_dir
        if configured_logs_dir.is_absolute()
        else project_root / configured_logs_dir
    )
    
    filename = f"{date_str}_{topic_slug}.md"
    output_path = logs_dir / filename
    
    return content, output_path


def suggest_session_impacts(
    context_map_path: Path,
    changed_files: List[str],
    commit_messages: List[str]
) -> List[str]:
    """Suggest impacts for a session log.

    Args:
        context_map_path: Path to context map file
        changed_files: List of changed file paths
        commit_messages: List of commit messages

    Returns:
        List of suggested impact doc_ids
    """
    if not context_map_path.exists():
        return []
    
    content = context_map_path.read_text(encoding="utf-8")
    doc_index = load_document_index(content)
    
    return suggest_impacts(changed_files, doc_index, commit_messages)


def validate_session_concepts(
    context_map_path: Path,
    concepts: List[str]
) -> Tuple[List[str], List[str]]:
    """Validate concepts for a session log.

    Args:
        context_map_path: Path to context map file
        concepts: List of concepts to validate

    Returns:
        Tuple of (valid_concepts, unknown_concepts)
    """
    if not context_map_path.exists():
        return concepts, []
    
    from ontos.core.suggestions import load_common_concepts
    content = context_map_path.read_text(encoding="utf-8")
    known = load_common_concepts(content)
    
    return validate_concepts(concepts, known)


def _build_frontmatter(
    log_id: str,
    event_type: str,
    source: str,
    branch: str,
    concepts: List[str],
    impacts: List[str]
) -> str:
    """Build safely quoted YAML frontmatter for a session log."""
    frontmatter: Dict[str, Any] = {
        "id": log_id,
        "type": "log",
        "status": "active",
        "event_type": event_type,
        "source": source,
        "branch": branch,
        "created": datetime.now().strftime("%Y-%m-%d"),
    }
    if concepts:
        frontmatter["concepts"] = list(concepts)
    if impacts:
        frontmatter["impacts"] = list(impacts)
    return serialize_frontmatter(frontmatter)


def _slugify(text: str) -> str:
    """Convert text to URL-friendly slug."""
    if not text:
        return "session"
    
    # Lowercase and replace non-alphanumeric with hyphens
    slug = re.sub(r'[^a-z0-9]+', '-', text.lower())
    # Remove leading/trailing hyphens
    slug = slug.strip('-')
    # Limit length
    if len(slug) > 50:
        slug = slug[:50].rstrip('-')
    
    return slug or "session"


def _generate_auto_topic(commits: List[str]) -> str:
    """Generate topic from commit messages."""
    if not commits:
        return "session"

    # Use first commit message as topic basis
    first_commit = commits[0]

    # Clean up common prefixes
    prefixes = ["feat:", "fix:", "chore:", "docs:", "refactor:", "test:"]
    for prefix in prefixes:
        if first_commit.lower().startswith(prefix):
            first_commit = first_commit[len(prefix):].strip()
            break

    # Take first 50 chars
    return first_commit[:50] if first_commit else "session"


def log_command(options: LogOptions) -> int:
    """Execute log command from CLI.

    Orchestrates git info gathering, log creation, and file writing.

    Args:
        options: CLI-level log options

    Returns:
        Exit code (0 for success)
    """
    from ontos.io.git import (
        get_git_root,
        get_current_branch,
        get_commits_since_push,
        get_changed_files_since_push,
    )

    output = OutputHandler(quiet=options.quiet or options.json_output)

    # Get project root
    project_root = get_git_root()
    if not project_root:
        if options.json_output:
            emit_command_error(
                command="log",
                exit_code=ExitCode.USAGE,
                code="E_WORKSPACE_NOT_FOUND",
                message="Not in a git repository",
            )
        else:
            output.error("Not in a git repository")
        return int(ExitCode.USAGE)

    # Gather git info
    git_info = {
        "branch": get_current_branch() or "unknown",
        "commits": get_commits_since_push(),
        "changed_files": get_changed_files_since_push(),
    }

    # Map CLI options to session options
    event_type = options.event_type or "chore"
    if options.epoch and not options.source:
        options.source = options.epoch

    session_options = EndSessionOptions(
        event_type=event_type,
        topic=options.title or options.topic or None,
        auto_mode=options.auto,
        source=options.source or "cli",
    )

    try:
        content, output_path = create_session_log(
            project_root,
            session_options,
            git_info,
        )
    except (ConfigError, ValueError) as exc:
        if isinstance(exc, ConfigError) and "logs_dir" in str(exc):
            message = (
                f"Refusing unsafe paths.logs_dir configuration: {exc}. "
                "Configure [paths].logs_dir as a real directory inside the "
                "workspace, then retry."
            )
        else:
            message = f"Unable to prepare session log: {exc}"
        if options.json_output:
            emit_command_error(
                command="log",
                exit_code=ExitCode.USAGE,
                code=(
                    "E_CONFIG_ERROR"
                    if isinstance(exc, ConfigError)
                    else "E_USER_INPUT"
                ),
                message=message,
            )
        else:
            output.error(message)
        return int(ExitCode.USAGE)
    except OSError as exc:
        message = f"Unable to prepare session log: {exc}"
        if options.json_output:
            emit_command_error(
                command="log",
                exit_code=ExitCode.INTERNAL,
                code="E_COMMAND_FAILED",
                message=message,
                execution_succeeded=False,
            )
        else:
            output.error(message)
        return int(ExitCode.INTERNAL)

    try:
        _write_log_exclusively(project_root, output_path, content)
    except FileExistsError:
        message = (
            f"Session log already exists: {output_path}. "
            "Choose a different --title, or intentionally move/remove the "
            "existing log before retrying."
        )
        if options.json_output:
            emit_command_error(
                command="log",
                exit_code=ExitCode.USAGE,
                code="E_FILE_EXISTS",
                message=message,
                data={"path": str(output_path)},
            )
        else:
            output.error(message)
        return int(ExitCode.USAGE)
    except (OSError, ValueError, RuntimeError) as exc:
        unsafe_path_failure = any(
            marker in str(exc).lower()
            for marker in (
                "outside the workspace", "inside .git", "symlink", "reparse point"
            )
        )
        if unsafe_path_failure:
            exit_code = ExitCode.USAGE
            error_code = "E_CONFIG_ERROR"
            message = (
                f"Refusing unsafe logs_dir for {output_path}: {exc}. "
                "Configure [paths].logs_dir as a real directory "
                "inside the workspace, then retry."
            )
        else:
            exit_code = ExitCode.INTERNAL
            error_code = "E_COMMAND_FAILED"
            message = f"Unable to create session log {output_path}: {exc}"
        if options.json_output:
            emit_command_error(
                command="log",
                exit_code=exit_code,
                code=error_code,
                message=message,
                execution_succeeded=False,
            )
        else:
            output.error(message)
        return int(exit_code)

    notice = _legacy_logs_dir_notice(project_root)

    # Output result
    if options.json_output:
        emit_command_success(
            command="log",
            exit_code=int(ExitCode.CLEAN),
            message="Session log created",
            data={
                "path": str(output_path),
                "log_id": output_path.stem,
            },
            warnings=[notice] if notice else [],
            result_status="clean",
        )
    elif not options.quiet:
        output.success(f"Session log created: {output_path}")
        if notice:
            output.warning(notice)

    return int(ExitCode.CLEAN)


def _write_log_exclusively(
    project_root: Path,
    output_path: Path,
    content: str,
) -> None:
    """Create a UTF-8 log through the workspace-safe exclusive writer."""
    context = SessionContext(repo_root=project_root, config={})
    context.create_text_file_exclusively(output_path, content)
