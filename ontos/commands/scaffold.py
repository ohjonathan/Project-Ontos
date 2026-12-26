"""Native scaffold command implementation."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from ontos.core.config import ConfigError
from ontos.core.context import SessionContext
from ontos.core.curation import (
    create_scaffold,
    generate_unique_ids,
    load_ontosignore,
)
from ontos.core.errors import OntosUserError
from ontos.core.frontmatter_edit import (
    add_header_fields,
    read_header,
    read_utf8_for_mutation,
)
from ontos.core.schema import DOCUMENT_ID_PATTERN, validate_document_id
from ontos.io.config import load_project_config
from ontos.io.files import (
    find_project_root,
    is_document_only_with_id,
    lost_file_name_id,
    scan_documents,
)
from ontos.io.scan_scope import (
    collect_scoped_documents,
    load_all_documents,
    resolve_scan_scope,
)
from ontos.ui.json_output import ExitCode
from ontos.ui.output import OutputHandler

# Hardcoded exclusion patterns for dependency directories.
# These are always skipped regardless of .ontosignore presence.
# Mirrors legacy _scripts/ontos_scaffold.py behavior.
DEFAULT_IGNORES = [
    'node_modules', '.venv', 'venv', 'vendor',
    '__pycache__', '.pytest_cache', '.mypy_cache',
    'dist', 'build', '.tox', '.eggs',
]

# Agents read these files themselves; they are not documents to catalogue.
INSTRUCTION_FILES = {"agents.md", "claude.md"}


@dataclass
class ScaffoldOptions:
    """Options for scaffold command."""
    paths: List[Path] = None  # File(s) or directory to scaffold
    apply: bool = False
    dry_run: bool = True
    quiet: bool = False
    json_output: bool = False
    scope: Optional[str] = None
    repo_root: Optional[Path] = None
    runtime_failures: List[str] = field(default_factory=list)
    changed: List[Path] = field(default_factory=list)  # filled in by the run


@dataclass(frozen=True)
class ScaffoldFailure:
    """One failed scaffold operation with its public exit classification."""

    message: str
    exit_code: ExitCode


def _failure_exit_code(failures: List[ScaffoldFailure]) -> int:
    """Return the most severe public exit code represented by failures."""
    if any(failure.exit_code == ExitCode.INTERNAL for failure in failures):
        return int(ExitCode.INTERNAL)
    if failures:
        return int(ExitCode.USAGE)
    return int(ExitCode.CLEAN)


def _find_untagged_files_with_failures(
    paths: Optional[List[Path]] = None,
    root: Optional[Path] = None,
    scope: Optional[str] = None,
) -> Tuple[List[Path], List[ScaffoldFailure]]:
    """Find markdown files whose header has no ``id``.

    A file that cannot be read is reported and does not hide the others.

    Args:
        paths: Specific files/directories, or None for default scan
        root: Project root to use (falls back to search)

    Returns:
        Tuple of (paths needing scaffolding, classified failures)
    """
    root = (root or find_project_root()).resolve()
    failures: List[ScaffoldFailure] = []
    named: Set[Path] = set()  # files the caller asked for by name
    found: Set[Path] = set()
    try:
        config = load_project_config(repo_root=root)
        skip_patterns = [*config.scanning.skip_patterns, *load_ontosignore(root)]
        if not paths:
            found.update(
                collect_scoped_documents(
                    root,
                    config,
                    resolve_scan_scope(scope, config.scanning.default_scope),
                    base_skip_patterns=skip_patterns,
                )
            )
    except ConfigError as exc:
        return [], [ScaffoldFailure(str(exc), ExitCode.USAGE)]
    except Exception as exc:
        return [], [ScaffoldFailure(str(exc), ExitCode.INTERNAL)]

    for path in paths or []:
        if not path.is_absolute():
            path = root / path
        if path.is_file() and path.suffix == ".md":
            named.add(path.resolve())
        elif path.is_dir():
            try:
                found.update(
                    scan_documents(
                        [path.resolve()],
                        skip_patterns=skip_patterns,
                        workspace_root=root,
                        exclude_transient=True,
                    )
                )
            except Exception as exc:
                failures.append(ScaffoldFailure(f"{path}: {exc}", ExitCode.INTERNAL))
        else:
            failures.append(
                ScaffoldFailure(
                    f"Path is not an existing Markdown file or directory: {path}",
                    ExitCode.USAGE,
                )
            )

    context_map = (root / config.paths.context_map).resolve()
    untagged = []
    for path in sorted(named | found):
        rel_path = path.relative_to(root) if path.is_relative_to(root) else path

        # Skip hidden directories except .ontos and .ontos-internal
        if any(
            part.startswith('.') and part not in ('.ontos', '.ontos-internal')
            for part in rel_path.parts[:-1]
        ):
            continue

        # Skip DEFAULT_IGNORES directories (safety: prevents modifying dependency files)
        if any(ignore in rel_path.parts for ignore in DEFAULT_IGNORES):
            continue

        if path == context_map:
            continue
        if path not in named and (
            is_document_only_with_id(path) or path.name.lower() in INSTRUCTION_FILES
        ):
            continue

        try:
            content = read_utf8_for_mutation(path)
            header = read_header(content)
            if "id" in header:
                validate_document_id(header["id"])
            elif content.strip("\ufeff \t\r\n"):
                untagged.append(path)
        except OSError as exc:
            failures.append(ScaffoldFailure(f"{rel_path}: {exc}", ExitCode.INTERNAL))
        except (OntosUserError, ValueError) as exc:
            failures.append(ScaffoldFailure(f"{rel_path}: {exc}", ExitCode.USAGE))

    return untagged, failures


def find_untagged_files(
    paths: Optional[List[Path]] = None,
    root: Optional[Path] = None,
    scope: Optional[str] = None,
) -> List[Path]:
    """Find markdown files whose header has no ``id``."""
    files, _ = _find_untagged_files_with_failures(paths=paths, root=root, scope=scope)
    return files


def _scaffold_file_with_failure(
    path: Path,
    ctx: SessionContext,
    dry_run: bool = True,
    doc_id: Optional[str] = None,
) -> Tuple[bool, Optional[dict], Optional[ScaffoldFailure]]:
    """Add scaffold frontmatter to a file.

    Args:
        path: File to scaffold
        ctx: SessionContext for buffering writes
        dry_run: If True, return preview without modifying
        doc_id: ID to write (generated from the file name if not provided)

    Returns:
        (success, fm_dict, error_message) tuple
    """
    try:
        content = read_utf8_for_mutation(path)
        new_content = add_header_fields(
            content, create_scaffold(path, content, doc_id)
        )
        if not dry_run:
            ctx.buffer_write(path, new_content, expected=content)
        return True, dict(read_header(new_content)), None
    except OSError as exc:
        return False, None, ScaffoldFailure(str(exc), ExitCode.INTERNAL)
    except (OntosUserError, ValueError) as exc:
        return False, None, ScaffoldFailure(str(exc), ExitCode.USAGE)
    except Exception as exc:
        return False, None, ScaffoldFailure(str(exc), ExitCode.INTERNAL)


def _choose_ids(
    root: Path, untagged: List[Path]
) -> Tuple[Dict[Path, str], List[ScaffoldFailure]]:
    """Choose an ID for every file that no other document in the project has.

    Leaves out files whose new ID would take away the one another file has now.
    """
    config = load_project_config(repo_root=root)
    everything = load_all_documents(root, config)
    shown = load_all_documents(
        root, config, resolve_scan_scope(None, config.scanning.default_scope)
    )
    pending = set(untagged)
    used = {doc_id for doc_id, doc in everything.items() if "id" in doc.frontmatter}
    # Other documents may already refer to the ID that the map shows for a file
    # without a header, so it stays unless a header has it or it is not valid.
    ids = {}
    for doc_id, doc in [*shown.items(), *everything.items()]:
        path = doc.filepath
        if path in pending and path not in ids and doc_id not in used:
            if DOCUMENT_ID_PATTERN.fullmatch(doc_id):
                ids[path] = doc_id
                used.add(doc_id)
    relative = {
        path: path.relative_to(root) if path.is_relative_to(root) else path
        for path in untagged
        if path not in ids
    }
    new_ids = generate_unique_ids(relative.values(), taken={*everything, *used})
    ids.update((path, new_ids[relative[path]]) for path in relative)
    failures = []
    while True:
        lost = lost_file_name_id(shown, ids)
        if lost is None:
            return ids, failures
        path, lost_id, reason = lost
        reason = reason.replace(f"{root}{os.sep}", "")
        same_name = [other for other in ids if other.stem == path.stem]
        if not same_name:
            raise ValueError(f"{reason} Add `id: {lost_id}` to its header first.")
        for other in same_name:
            del ids[other]
        failures.append(
            ScaffoldFailure(
                f"{reason} Files with that name were left as they are. Scaffold them "
                f"in one run, or add `id: {lost_id}` to its header.",
                ExitCode.USAGE,
            )
        )


def _stop(
    options: ScaffoldOptions, output: OutputHandler, exc: Exception
) -> Tuple[int, str]:
    """Report why nothing was scaffolded."""
    options.runtime_failures.append(str(exc))
    if not options.quiet:
        output.error(str(exc))
    usage = isinstance(exc, (ConfigError, FileNotFoundError, ValueError))
    return int(ExitCode.USAGE if usage else ExitCode.INTERNAL), str(exc)


def scaffold_file(
    path: Path,
    ctx: SessionContext,
    dry_run: bool = True,
) -> Tuple[bool, Optional[dict], Optional[str]]:
    """Compatibility wrapper returning the historical string error value."""
    success, frontmatter, failure = _scaffold_file_with_failure(path, ctx, dry_run)
    return success, frontmatter, failure.message if failure is not None else None


def _run_scaffold_command(options: ScaffoldOptions) -> Tuple[int, str]:
    """Execute scaffold command.

    Args:
        options: Command options

    Returns:
        (exit_code, message) tuple
    """
    output = OutputHandler(quiet=options.quiet)
    options.runtime_failures = []

    # 1. Find untagged files
    try:
        root = (
            options.repo_root.expanduser().resolve()
            if options.repo_root is not None
            else find_project_root()
        )
    except OSError as exc:
        return _stop(options, output, exc)

    untagged, discovery_failures = _find_untagged_files_with_failures(
        options.paths,
        root=root,
        scope=options.scope,
    )
    if not untagged:
        options.runtime_failures.extend(
            failure.message for failure in discovery_failures
        )
        if not options.quiet:
            for failure in discovery_failures:
                output.error(f"Failed to inspect: {failure.message}")
            if not discovery_failures:
                output.success("No files need scaffolding")
        if discovery_failures:
            return _failure_exit_code(discovery_failures), "Scaffold discovery failed"
        return int(ExitCode.CLEAN), "No files need scaffolding"

    if not options.quiet:
        if options.dry_run:
            output.info("Scaffold preview (use --apply to execute)")
        else:
            output.info("Applying scaffolds...")
        output.info(f"Found {len(untagged)} file(s) needing scaffolding")

    # 2. Process each file
    try:
        ctx = SessionContext.from_repo(root)
        ids, clashes = _choose_ids(root.resolve(), untagged)
    except Exception as exc:
        return _stop(options, output, exc)
    changed: List[Path] = []
    failures: List[ScaffoldFailure] = [*discovery_failures, *clashes]

    for path in ids:
        try:
            rel_path = path.relative_to(root)
        except ValueError:
            rel_path = path

        if options.dry_run:
            success, fm, failure = _scaffold_file_with_failure(
                path, ctx, dry_run=True, doc_id=ids[path]
            )
            if success and fm:
                if not options.quiet:
                    print(f"\n  {rel_path}")
                    print(f"    id: {fm.get('id')}")
                    print(f"    type: {fm.get('type')}")
                    print(f"    status: {fm.get('status')}")
                changed.append(path)
            else:
                failure = failure or ScaffoldFailure("unknown error", ExitCode.INTERNAL)
                failure = ScaffoldFailure(
                    f"{rel_path}: {failure.message}", failure.exit_code
                )
                failures.append(failure)
                if not options.quiet:
                    output.error(f"Failed to scaffold {failure.message}")
        else:
            success, _, failure = _scaffold_file_with_failure(
                path, ctx, dry_run=False, doc_id=ids[path]
            )
            if success:
                changed.append(path)
            else:
                failure = failure or ScaffoldFailure("unknown error", ExitCode.INTERNAL)
                failure = ScaffoldFailure(
                    f"{rel_path}: {failure.message}", failure.exit_code
                )
                failures.append(failure)
                output.error(f"Failed to scaffold {failure.message}")

    # 3. Commit if not dry run
    if not options.dry_run:
        try:
            ctx.commit()
        except Exception as exc:
            changed = []
            output.error(f"No file was scaffolded: {exc}")
            failures.append(
                ScaffoldFailure(f"commit: {exc}", ExitCode.INTERNAL)
            )
        for path in changed:
            shown = path.relative_to(root) if path.is_relative_to(root) else path
            output.success(f"Scaffolded: {shown}")

    options.changed = changed
    options.runtime_failures.extend(failure.message for failure in failures)

    # 4. Summary
    if options.dry_run:
        if not options.quiet:
            print()
            output.info("Run with --apply to execute scaffolding")
            for failure in failures:
                output.error(f"Failed: {failure.message}")
        exit_code = _failure_exit_code(failures)
        return exit_code, f"Dry run: {len(changed)} files would be scaffolded"
    else:
        if not options.quiet:
            output.success(f"Scaffolded {len(changed)}/{len(untagged)} files")
            for failure in failures:
                output.error(f"Failed: {failure.message}")
        return _failure_exit_code(failures), f"Processed {len(changed)} files"


def scaffold_command(options: ScaffoldOptions) -> int:
    """Run scaffold command and return exit code only."""
    exit_code, _ = _run_scaffold_command(options)
    return exit_code
