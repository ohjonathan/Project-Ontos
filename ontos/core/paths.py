"""Path resolution helpers.

This module contains functions for resolving Ontos directory and file paths
with mode-awareness (contributor vs user mode) and backward compatibility.

The legacy path constants and ``get_*`` helpers remain available throughout
the Ontos 5.x release line for import compatibility. They are deprecated in
5.0.1 and scheduled for removal in 6.0.0. New code should load project
configuration, resolve the project root at runtime, and construct paths with
``pathlib.Path``.

IMPURE: Many functions use os.path.exists().
"""

import os
import warnings
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from typing import Optional, Union


# Deprecated in 5.0.1; retained without an import-time warning for compatibility
# through the Ontos 5.x release line. Scheduled for removal in 6.0.0. New code
# should call resolve_project_root() at runtime instead.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _warn_v2_path_api(name: str, replacement: str) -> None:
    """Warn when a callable from the v2 path-compatibility API is used."""
    warnings.warn(
        f"ontos.core.paths.{name}() is deprecated in Ontos 5.0.1 and will be "
        f"removed in v6.0.0; use {replacement} instead.",
        DeprecationWarning,
        stacklevel=3,
    )


def _normalize_start_path(start_path: Optional[Union[Path, str]] = None) -> str:
    """Normalize root-discovery start path for cache keys."""
    if start_path is None:
        return str(Path.cwd().resolve())
    return str(Path(start_path).expanduser().resolve())


@lru_cache(maxsize=128)
def _discover_runtime_root_cached(start_path: str) -> str:
    """Discover project root using runtime precedence from a normalized start path."""
    current = Path(start_path)
    while True:
        if (current / ".ontos.toml").exists():
            return str(current)
        if (current / ".ontos").exists() or (current / ".ontos-internal").exists():
            return str(current)
        if (current / ".git").exists():
            return str(current)
        if current.parent == current:
            break
        current = current.parent

    raise FileNotFoundError(
        "Not in an Ontos project. No .ontos.toml, .ontos/.ontos-internal, or .git found."
    )


def resolve_project_root(
    repo_root: Optional[Union[Path, str]] = None,
    *,
    start_path: Optional[Union[Path, str]] = None,
) -> Path:
    """Resolve runtime project root.

    If repo_root is provided, it is used directly. Otherwise, root is discovered
    from start_path/cwd using cached precedence-based lookup.
    """
    if repo_root is not None:
        return Path(repo_root).expanduser().resolve()
    return Path(_discover_runtime_root_cached(_normalize_start_path(start_path)))


def is_inside(path: Path, root: Path) -> bool:
    """Whether a path is below root, outside ``.git``, once links are followed."""
    path, root = path.resolve(), root.resolve()
    return path.is_relative_to(root) and not is_git_internal(path.relative_to(root))


def is_git_internal(relative: Path) -> bool:
    """Whether a path leads into a ``.git`` folder, in any letter case."""
    return any(part.lower() == ".git" for part in relative.parts)


def is_ontos_repo(repo_root: Optional[Union[Path, str]] = None) -> bool:
    """Check if this is the Ontos repository itself (contributor mode).

    Returns:
        True if .ontos-internal/ exists (contributor mode),
        False otherwise (user mode).
    """
    root = resolve_project_root(repo_root=repo_root)
    return (root / ".ontos-internal").exists()


def resolve_config(setting_name: str, default=None, warn_legacy: bool = True):
    """Return ``default``.

    Kept for import compatibility until v6.0.0. Ontos no longer runs a
    project's ``ontos_config.py``; settings come from ``.ontos.toml``.
    """
    return default


# Track deprecation warnings to avoid spam
_deprecation_warned = set()


def _warn_deprecated(old_path: str, new_path: str) -> None:
    """Issue deprecation warning using Python's warnings system.

    Uses stdlib warnings module for proper filtering, deduplication,
    and CLI suppression. No caller changes required.
    """
    if old_path in _deprecation_warned:
        return
    _deprecation_warned.add(old_path)
    warnings.warn(
        f"Using deprecated path '{old_path}'. "
        f"Expected: '{new_path}'. "
        "Create the expected location and move the legacy data there using "
        "pathlib.Path or your normal filesystem tools.",
        FutureWarning,
        stacklevel=3  # Point to caller's caller
    )


def _runtime_docs_and_logs_dirs(root: Path) -> tuple[str, Optional[str]]:
    """Resolve docs/logs dirs from runtime project config, or the defaults."""
    try:
        from ontos.io.config import load_project_config

        config = load_project_config(repo_root=root)
        docs_dir = str(config.paths.docs_dir).strip() or "docs"
        logs_dir = str(config.paths.logs_dir).strip() if getattr(config.paths, "logs_dir", None) else None
        return docs_dir, logs_dir
    except Exception:
        return "docs", None


def _get_logs_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Implement legacy logs-directory resolution without a nested warning."""
    root = resolve_project_root(repo_root=repo_root)

    # Contributor mode uses .ontos-internal/logs
    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "logs")

    docs_dir, logs_dir = _runtime_docs_and_logs_dirs(root)

    # Try LOGS_DIR first (most explicit)
    if logs_dir and os.path.isabs(logs_dir):
        return logs_dir

    # User mode: derive from LOGS_DIR or DOCS_DIR
    if logs_dir:
        return str(root / logs_dir)

    return str(root / docs_dir / "logs")


def get_logs_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get the logs directory path based on config.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    Respects LOGS_DIR config setting if set, otherwise derives from DOCS_DIR.
    Handles both contributor mode (.ontos-internal) and user mode (docs/logs).

    Returns:
        Absolute path to logs directory.
    """
    _warn_v2_path_api(
        "get_logs_dir",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    return _get_logs_dir(repo_root=repo_root)


def get_log_count(repo_root: Optional[Union[Path, str]] = None) -> int:
    """Count active session logs in logs directory.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Iterate the configured logs directory
       with ``pathlib.Path`` instead.

    Only counts markdown files starting with a digit (date-prefixed logs).

    Returns:
        Number of active log files.
    """
    _warn_v2_path_api(
        "get_log_count",
        "load_project_config() and pathlib.Path iteration",
    )
    logs_dir = _get_logs_dir(repo_root=repo_root)
    if not os.path.exists(logs_dir):
        return 0

    return len([f for f in os.listdir(logs_dir)
                if f.endswith('.md') and f[0].isdigit()])


def get_logs_older_than(days: int, repo_root: Optional[Union[Path, str]] = None) -> list:
    """Get list of log filenames older than N days.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Iterate the configured logs directory
       with ``pathlib.Path`` and compare dates explicitly instead.

    Args:
        days: Age threshold in days.

    Returns:
        List of log filenames (not full paths) older than threshold.
    """
    _warn_v2_path_api(
        "get_logs_older_than",
        "load_project_config() and explicit pathlib.Path/date operations",
    )
    from datetime import timedelta
    logs_dir = _get_logs_dir(repo_root=repo_root)
    if not os.path.exists(logs_dir):
        return []

    cutoff = datetime.now() - timedelta(days=days)
    old_logs = []

    for filename in os.listdir(logs_dir):
        if not filename.endswith('.md') or not filename[0].isdigit():
            continue
        try:
            log_date = datetime.strptime(filename[:10], '%Y-%m-%d')
            if log_date < cutoff:
                old_logs.append(filename)
        except ValueError:
            continue

    return old_logs


def get_archive_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get the archive directory path based on config.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    Returns:
        Absolute path to archive directory.
    """
    _warn_v2_path_api(
        "get_archive_dir",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "archive")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)
    return str(root / docs_dir / "archive")


def get_decision_history_path(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get decision_history.md path with backward compatibility.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    v2.5.2: Uses nested structure (docs/strategy/decision_history.md)
    Pre-v2.5.2: Falls back to flat structure (docs/decision_history.md)

    Returns:
        Absolute path to decision_history.md.
    """
    _warn_v2_path_api(
        "get_decision_history_path",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "reference" / "decision_history.md")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)

    # Try new location first (v2.5.2+)
    new_path = str(root / docs_dir / "strategy" / "decision_history.md")
    if os.path.exists(new_path):
        return new_path

    # Fall back to old location (pre-v2.5.2)
    old_path = str(root / docs_dir / "decision_history.md")
    if os.path.exists(old_path):
        _warn_deprecated(f'{docs_dir}/decision_history.md', f'{docs_dir}/strategy/decision_history.md')
        return old_path

    # Return new location for creation
    return new_path


def get_proposals_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get proposals directory path (mode-aware).

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    Returns:
        Absolute path to proposals directory.
    """
    _warn_v2_path_api(
        "get_proposals_dir",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "strategy" / "proposals")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)
    return str(root / docs_dir / "strategy" / "proposals")


def get_archive_logs_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get archive/logs directory path with backward compatibility.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    v2.5.2: Uses nested structure (docs/archive/logs/)
    Pre-v2.5.2: Falls back to flat structure (docs/archive/)

    Returns:
        Absolute path to archive/logs directory.
    """
    _warn_v2_path_api(
        "get_archive_logs_dir",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "archive" / "logs")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)

    # Try new location first (v2.5.2+)
    new_path = str(root / docs_dir / "archive" / "logs")
    if os.path.exists(new_path):
        return new_path

    # Fall back to old location (pre-v2.5.2: logs directly in archive/)
    old_path = str(root / docs_dir / "archive")
    if os.path.exists(old_path):
        _warn_deprecated(f'{docs_dir}/archive/', f'{docs_dir}/archive/logs/')
        return old_path

    # Return new location for creation
    return new_path


def get_archive_proposals_dir(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get archive/proposals directory path (mode-aware).

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    New in v2.5.2 - no backward compatibility needed.

    Returns:
        Absolute path to archive/proposals directory.
    """
    _warn_v2_path_api(
        "get_archive_proposals_dir",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "archive" / "proposals")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)
    return str(root / docs_dir / "archive" / "proposals")


def get_concepts_path(repo_root: Optional[Union[Path, str]] = None) -> str:
    """Get Common_Concepts.md path with backward compatibility.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Load project config, resolve the
       project root, and construct the path explicitly instead.

    v2.5.2: Uses nested structure (docs/reference/Common_Concepts.md)
    Pre-v2.5.2: Falls back to flat structure (docs/Common_Concepts.md)

    Returns:
        Absolute path to Common_Concepts.md.
    """
    _warn_v2_path_api(
        "get_concepts_path",
        "load_project_config(), resolve_project_root(), and pathlib.Path operations",
    )
    root = resolve_project_root(repo_root=repo_root)

    if is_ontos_repo(repo_root=root):
        return str(root / ".ontos-internal" / "reference" / "Common_Concepts.md")

    docs_dir, _ = _runtime_docs_and_logs_dirs(root)

    # Try new location first (v2.5.2+)
    new_path = str(root / docs_dir / "reference" / "Common_Concepts.md")
    if os.path.exists(new_path):
        return new_path

    # Fall back to old location (pre-v2.5.2)
    old_path = str(root / docs_dir / "Common_Concepts.md")
    if os.path.exists(old_path):
        _warn_deprecated(f'{docs_dir}/Common_Concepts.md', f'{docs_dir}/reference/Common_Concepts.md')
        return old_path

    # Return new location for creation
    return new_path


def find_last_session_date(
    logs_dir: Optional[str] = None,
    repo_root: Optional[Union[Path, str]] = None,
) -> str:
    """Find the date of the most recent session log.

    .. deprecated:: 5.0.1
       Scheduled for removal in v6.0.0. Iterate the configured logs directory
       with ``pathlib.Path`` instead.

    Args:
        logs_dir: Directory containing log files. If None, uses LOGS_DIR from config.

    Returns:
        Date string in YYYY-MM-DD format, or empty string if no logs found.
    """
    _warn_v2_path_api(
        "find_last_session_date",
        "load_project_config() and explicit pathlib.Path operations",
    )
    if logs_dir is None:
        logs_dir = _get_logs_dir(repo_root=repo_root)

    if not os.path.exists(logs_dir):
        return ""

    log_files = []
    for filename in os.listdir(logs_dir):
        if filename.endswith('.md') and len(filename) >= 10:
            date_part = filename[:10]
            if date_part.count('-') == 2:
                log_files.append(date_part)

    if not log_files:
        return ""

    return sorted(log_files)[-1]
