"""
File system operations for Ontos.

Provides file I/O utilities that core modules should NOT call directly.
This module handles the type normalization boundary - converting strings to enums.

Phase 2 Decomposition - Created from Phase2-Implementation-Spec.md Section 4.7
"""

import os
import re
import warnings
from collections import Counter
from fnmatch import fnmatch
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Any
from dataclasses import dataclass, replace

from ontos.core.types import DocumentType, DocumentStatus, DocumentData
from ontos.core.cache import DocumentCache
from ontos.core.config import ScanningConfig


@dataclass
class DocumentLoadIssue:
    code: str  # parse_error | duplicate_id | invalid_enum | invalid_reference_type
    path: Path
    message: str
    doc_id: Optional[str] = None
    field: Optional[str] = None
    value: Optional[Any] = None
    line: Optional[int] = None
    allowed_values: Optional[List[str]] = None
    suggested_fix: Optional[str] = None
    severity: str = "warning"
    blocking: bool = False

    def to_dict(self, *, root: Optional[Path] = None) -> Dict[str, Any]:
        """Return a machine-readable diagnostic payload."""
        if root is None:
            path_text = str(self.path)
        else:
            try:
                path_text = (
                    self.path.resolve(strict=False)
                    .relative_to(root.resolve(strict=False))
                    .as_posix()
                )
            except ValueError:
                path_text = str(self.path)
        return {
            "code": self.code,
            "path": path_text,
            "line": self.line,
            "doc_id": self.doc_id,
            "field": self.field,
            "observed_value": self.value,
            "allowed_values": self.allowed_values or [],
            "suggested_fix": self.suggested_fix,
            "severity": self.severity,
            "blocking": self.blocking,
            "message": self.message,
        }


@dataclass
class DocumentLoadResult:
    documents: Dict[str, DocumentData]
    issues: List[DocumentLoadIssue]
    duplicate_ids: Dict[str, List[Path]]  # sorted; first path is canonical kept doc

    @property
    def has_errors(self) -> bool:
        """True if any issues were found during loading."""
        return len(self.issues) > 0

    @property
    def has_fatal_errors(self) -> bool:
        """True if any fatal issues (parse/IO errors) were found. Duplicates are handled by commands."""
        fatal_codes = {"parse_error", "io_error"}
        return any(issue.code in fatal_codes for issue in self.issues)


def find_project_root(start_path: Path = None) -> Path:
    """Find Ontos project root by walking up from start_path.

    Resolution precedence:
    1. Nearest `.ontos.toml` file
    2. Directory containing `.ontos/` or `.ontos-internal/`
    3. Git repository root (`.git/` directory)
    4. Raises FileNotFoundError

    Args:
        start_path: Starting directory (defaults to cwd)

    Returns:
        Path to project root

    Raises:
        FileNotFoundError: If no project root found
    """
    if start_path is None:
        start_path = Path.cwd()

    current = start_path.resolve()

    while current != current.parent:
        # Check for .ontos.toml
        if (current / ".ontos.toml").exists():
            return current
        # Check for .ontos or .ontos-internal directories
        if (current / ".ontos").exists() or (current / ".ontos-internal").exists():
            return current
        # Check for .git
        if (current / ".git").exists():
            return current
        current = current.parent

    raise FileNotFoundError(
        f"No Ontos project found. Run 'ontos init' to initialize, "
        f"or ensure you're in a git repository."
    )


def scan_documents(
    dirs: List[Path],
    skip_patterns: List[str] = None,
    *,
    workspace_root: Optional[Path] = None,
    pattern_root: Optional[Path] = None,
    exclude_transient: bool = False,
    named: bool = False,
) -> List[Path]:
    """Recursively find markdown files.

    Args:
        dirs: Directories to scan
        skip_patterns: Glob patterns to skip
        workspace_root: Leave out files that are really outside this folder
        pattern_root: The project folder that the patterns start from, if it is
            not workspace_root
        named: The user asked for these folders, so a pattern that covers a whole
            folder of dirs does not apply to it

    Returns:
        List of markdown file paths
    """
    skip_patterns = skip_patterns or []
    results = set()
    workspace_resolved = workspace_root.resolve() if workspace_root is not None else None

    for dir_path in dirs:
        if not dir_path.exists():
            continue
        for md_file in dir_path.rglob("*.md"):
            if exclude_transient and is_transient_markdown(md_file):
                continue
            root = pattern_root or workspace_root
            if matches_skip_pattern(md_file, skip_patterns, root, dir_path, named):
                continue
            resolved = md_file.resolve()
            if workspace_resolved is not None and not resolved.is_relative_to(workspace_resolved):
                continue
            # A link does not bring in a file that its own path leaves out.
            if resolved != md_file and matches_skip_pattern(
                resolved, skip_patterns, root, dir_path.resolve(), named=True
            ):
                continue
            results.add(resolved)

    return sorted(list(results))


def matches_skip_pattern(
    path: Path,
    skip_patterns: List[str],
    workspace_root: Optional[Path],
    scan_root: Path,
    named: bool = False,
) -> bool:
    """Whether a configured skip pattern excludes this file."""
    rel_parts = _relative_segments(path, workspace_root, scan_root)
    root_width = 0
    if path.is_relative_to(scan_root):
        root_width = max(len(rel_parts) - len(path.relative_to(scan_root).parts), 0)
    in_project = "/" + "/".join(rel_parts)
    scan_folder = "/".join(("", *rel_parts[:root_width], ""))
    defaults = ScanningConfig().skip_patterns
    return any(
        # As one text too, where * spans folders: */private/* covers all of private.
        fnmatch(str(path) if os.path.isabs(pattern) else in_project, pattern)
        and not (named and fnmatch(scan_folder, pattern))
        or _matches_segment_run(
            rel_parts,
            pattern,
            root_width if named or pattern in defaults else 0,
        )
        for pattern in skip_patterns
    )


def _relative_segments(
    md_file: Path,
    workspace_root: Optional[Path],
    scan_root: Path,
) -> Tuple[str, ...]:
    """Return md_file's path segments relative to the workspace (or scan) root.

    Skip-pattern matching must never see ancestor directories OUTSIDE the
    repository: a checkout under ``…/archive/project/`` must not have the
    default ``archive/*`` pattern wipe out the whole scan.
    """
    for base in (workspace_root, scan_root):
        if base is None:
            continue
        try:
            return md_file.relative_to(base).parts
        except ValueError:
            pass
        try:  # one of the two may have been given through a link
            return md_file.resolve().relative_to(base.resolve()).parts
        except ValueError:
            continue
    return (md_file.name,)


def _matches_segment_run(
    rel_parts: Tuple[str, ...], pattern: str, root_width: int = 0
) -> bool:
    """Match a skip pattern against contiguous runs of relative path segments.

    (#181) ``Path.match`` is right-anchored, so a directory pattern such as
    the default ``archive/*`` only matched files DIRECTLY under an
    ``archive/`` directory — the nested layout that ``ontos consolidate``
    itself writes (``docs/archive/logs/…``) was scanned straight back into
    the live graph, as was every nested file under ``node_modules/*``.

    Semantics: the pattern's segments are matched segment-by-segment
    (``*`` never crosses ``/``) against every contiguous run of the file's
    workspace-relative segments. Because a run may end at a directory,
    ``archive/*`` excludes the whole subtree under any ``archive/``
    directory, while ``reviews/*.md`` only excludes entries whose own name
    matches ``*.md`` directly inside a ``reviews/`` directory — it does NOT
    become recursive. ``drafts/`` and ``drafts/**`` mean the same as
    ``drafts/*``: everything below that folder.

    A pattern without a slash, such as ``draft*``, is about file names, so it
    never matches a folder.

    ``root_width`` is given for the patterns that every project starts with, and
    for a folder that the user named. The first ``root_width`` segments are the
    scan folder itself. A match that covers all of it is ignored: a project that
    keeps its documents in ``archive`` wants them read. ``docs/*/*`` still leaves
    out the subfolders of ``docs``.
    """
    written = pattern.replace("\\", "/")
    pattern_parts = [part for part in written.split("/") if part not in ("", ".")]
    if not pattern_parts:
        return False
    if pattern_parts[-1] == "**":
        pattern_parts[-1] = "*"
    elif written.endswith("/"):
        pattern_parts.append("*")
    if len(pattern_parts) == 1:
        return fnmatch(rel_parts[-1], pattern_parts[0])
    width = len(pattern_parts)
    for start in range(max(root_width - width + 1, 0), len(rel_parts) - width + 1):
        below_root = pattern_parts[max(root_width - start, 0):]
        if start < root_width and below_root == ["*"]:
            continue
        window = rel_parts[start:start + width]
        if all(
            fnmatch(segment, pattern_segment)
            for segment, pattern_segment in zip(window, pattern_parts)
        ):
            return True
    return False


def is_transient_markdown(path: Path) -> bool:
    """Whether a scan leaves out this file as an editor's temporary file."""
    name = path.name
    return name.startswith(".") or name.startswith("#") or name.endswith("~")


def read_document(path: Path) -> str:
    """Read document content.

    Args:
        path: Path to document

    Returns:
        Document content as string
    """
    return path.read_text(encoding="utf-8")


def load_frontmatter(
    path: Path,
    frontmatter_parser: Callable[[str], Tuple[Dict[str, Any], str]],
    on_issue: Optional[Callable[[DocumentLoadIssue], None]] = None
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Load and return frontmatter and body from a file.

    Args:
        path: Path to document
        frontmatter_parser: Function to parse frontmatter from content
        on_issue: Optional callback for recording parse/IO issues

    Returns:
        Tuple of (frontmatter_dict, body_string). Returns (None, None) on parse/IO failure.
    """
    try:
        content = path.read_text(encoding="utf-8")
        return frontmatter_parser(content)
    except (ValueError, UnicodeDecodeError) as exc:
        issue = DocumentLoadIssue(
            code="parse_error",
            path=path,
            message=f"Error parsing {path.name}: {exc}"
        )
    except OSError as exc:
        issue = DocumentLoadIssue(
            code="io_error",
            path=path,
            message=f"IO error reading {path.name}: {exc}"
        )

    if on_issue is not None:
        on_issue(issue)
    else:
        warnings.warn(issue.message, RuntimeWarning, stacklevel=2)

    # Align with load_documents contract: parse/IO failures are non-fatal.
    return None, None


def is_document_only_with_id(path: Path) -> bool:
    # (#117) README.md / *_template.md sit alongside data docs in typed
    # subdirs but rarely declare valid frontmatter; treating them as docs
    # produces noise like "Log missing fields: branch" on README.md.
    name = path.name.lower()
    return name == "readme.md" or name.endswith("_template.md")


def _has_explicit_id(doc: DocumentData) -> bool:
    # An explicit id: in frontmatter opts a README/_template into being
    # treated as a regular doc. doc.frontmatter holds the raw frontmatter
    # dict; the loader fills doc.id from path.stem as a fallback, so we
    # check the raw dict, not doc.id.
    return isinstance(doc.frontmatter, dict) and "id" in doc.frontmatter


def _content_has_explicit_id(
    content: str,
    frontmatter_parser: Callable[[str], Tuple[Dict[str, Any], str]],
) -> bool:
    """Check the template/README opt-in before validating a fallback ID."""
    try:
        frontmatter, _ = frontmatter_parser(content)
    except (TypeError, ValueError):
        return False
    return isinstance(frontmatter, dict) and "id" in frontmatter


def load_documents(
    paths: List[Path],
    frontmatter_parser: Callable[[str], Tuple[Dict[str, Any], str]],
    cache: Optional[DocumentCache] = None
) -> DocumentLoadResult:
    """Load multiple documents with duplicate detection and error tracking.

    Args:
        paths: List of file paths to load
        frontmatter_parser: Parser function (S4 contract)
        cache: Optional DocumentCache for mtime-based optimization

    Returns:
        DocumentLoadResult containing docs, issues, and collision details
    """
    loaded: List[DocumentData] = []
    issues: List[DocumentLoadIssue] = []
    
    # Determinism: paths processed in sorted order
    sorted_paths = sorted(paths)
    
    for path in sorted_paths:
        try:
            doc = None
            mtime = None
            
            if cache:
                try:
                    mtime = path.stat().st_mtime
                    doc = cache.get(path, mtime)
                except OSError:
                    pass # Handled below by catch-all
            
            if doc is None:
                # Lenient read (BOM stripping and leading lstrip for frontmatter detection)
                raw_bytes = path.read_bytes()
                if raw_bytes.startswith(b'\xef\xbb\xbf'):
                    raw_bytes = raw_bytes[3:]
                # .lstrip() intentionally strips leading whitespace/BOM before frontmatter detection.
                # This is more lenient than the legacy parser (core/frontmatter.py) which required
                # content.startswith('---') with no leading whitespace. The leniency handles BOM
                # artifacts and minor formatting issues in imported/external files.
                content = raw_bytes.decode('utf-8', errors='replace').lstrip()

                # Apply the existing README/template exclusion before the
                # canonical validator sees fallback stems such as `_template`.
                if (
                    is_document_only_with_id(path)
                    and not _content_has_explicit_id(content, frontmatter_parser)
                ):
                    continue

                doc, doc_issues = load_document_from_content(path, content, frontmatter_parser)

                # (#117) README.md and *_template.md files are typically not
                # data docs. Skip them unless they declare an explicit `id:`
                # frontmatter field (escape hatch for repos that intentionally
                # track these). Silently drop both the doc and any parser
                # warnings the file produced so the loader stays quiet.
                if is_document_only_with_id(path) and not _has_explicit_id(doc):
                    continue

                issues.extend(doc_issues)

                if cache and mtime is not None:
                    cache.set(path, doc, mtime)

            loaded.append(doc)

        except (ValueError, UnicodeDecodeError) as e:
            # S4: parse failures skip with warning
            issues.append(DocumentLoadIssue(
                code="parse_error",
                path=path,
                message=f"Error parsing {path.name}: {e}"
            ))
        except OSError as e:
            issues.append(DocumentLoadIssue(
                code="io_error",
                path=path,
                message=f"IO error reading {path.name}: {e}"
            ))

    # Duplicate ID detection is case-sensitive by design.
    # YAML keys are case-sensitive per spec, so 'my_doc' and 'MY_DOC' are distinct IDs.
    # Track B rename should preserve this behavior.
    documents: Dict[str, DocumentData] = {}
    duplicate_ids: Dict[str, List[Path]] = {}
    separated = _separate_filename_ids(loaded)
    final_ids = {doc.filepath: doc.id for doc in separated}
    for issue in issues:
        issue.doc_id = final_ids.get(issue.path, issue.doc_id)
    for doc in separated:
        kept = documents.setdefault(doc.id, doc)
        if kept is not doc:
            duplicate_ids.setdefault(doc.id, [kept.filepath]).append(doc.filepath)
            issues.append(DocumentLoadIssue(
                code="duplicate_id",
                path=doc.filepath,
                message=f"Duplicate ID '{doc.id}' found in {doc.filepath}. Keeping original from {kept.filepath}.",
                doc_id=doc.id
            ))

    return DocumentLoadResult(
        documents=documents,
        issues=issues,
        duplicate_ids=duplicate_ids
    )


def _separate_filename_ids(docs: List[DocumentData]) -> List[DocumentData]:
    """Give documents that only have a file name for an ID different IDs.

    An ID written in a header always wins. Two files called ``index.md`` with
    no ``id`` are not a mistake the user has to fix.
    """
    uses = Counter(doc.id for doc in docs)
    unclear = [doc for doc in docs if uses[doc.id] > 1 and not _has_explicit_id(doc)]
    if not unclear:
        return docs

    from ontos.core.curation import generate_unique_ids
    from ontos.core.frontmatter import normalize_aliases

    resolved = {doc.filepath: doc.filepath.resolve() for doc in docs}
    try:
        folder = Path(os.path.commonpath([path.parent for path in resolved.values()]))
        root = find_project_root(folder).resolve()
    except FileNotFoundError:
        root = folder
    except ValueError:  # files on different Windows drives
        root = None
    relative = {
        doc.filepath: (
            resolved[doc.filepath].relative_to(root) if root else resolved[doc.filepath]
        )
        for doc in unclear
    }
    new_ids = generate_unique_ids(
        relative.values(),
        taken={doc.id for doc in docs if doc.filepath not in relative},
    )
    separated = []
    for doc in docs:
        if doc.filepath in relative:
            doc_id = new_ids[relative[doc.filepath]]
            doc = replace(
                doc, id=doc_id, aliases=normalize_aliases(doc.frontmatter, doc_id)
            )
        separated.append(doc)
    return separated


def lost_file_name_id(
    documents: Dict[str, DocumentData], written: Dict[Path, str]
) -> Optional[Tuple[Path, str, str]]:
    """Find a document that would lose an ID in use if headers got the ``written`` IDs.

    A file without an ``id`` is ``api_index`` only while another one is ``index``.
    Returns the file, its ID and the reason.
    """
    after = _separate_filename_ids([
        replace(doc, id=written[doc.filepath], frontmatter={"id": written[doc.filepath]})
        if doc.filepath in written
        else doc if _has_explicit_id(doc) else replace(doc, id=doc.filepath.stem)
        for doc in documents.values()
    ])
    for old_id, doc in zip(documents, after):
        if doc.id == old_id or doc.filepath in written:
            continue
        # Only ASCII letters continue an ID: Korean text puts particles right after it.
        mention = re.compile(rf"(?<![\w-]){re.escape(old_id)}(?![\w-])", re.ASCII)
        for user in documents.values():
            if old_id in [
                *user.depends_on, *user.impacts, *user.describes
            ] or (old_id in user.content and mention.search(user.content)):
                return doc.filepath, old_id, (
                    f"{doc.filepath} has no id in its header. Its ID would change "
                    f"from '{old_id}' to '{doc.id}', but {user.filepath} refers to "
                    f"'{old_id}'."
                )
    return None


def load_document(
    path: Path,
    frontmatter_parser: Callable[[str], Tuple[Dict[str, Any], str]]
) -> DocumentData:
    """Load and normalize a document file.

    This is the type normalization boundary - strings become enums here.

    Args:
        path: Path to document
        frontmatter_parser: Function to parse frontmatter from content

    Returns:
        DocumentData with normalized types
    """
    raw_bytes = path.read_bytes()
    if raw_bytes.startswith(b'\xef\xbb\xbf'):
        raw_bytes = raw_bytes[3:]
    # .lstrip() intentionally strips leading whitespace/BOM before frontmatter detection.
    # This is more lenient than the legacy parser (core/frontmatter.py) which required
    # content.startswith('---') with no leading whitespace. The leniency handles BOM
    # artifacts and minor formatting issues in imported/external files.
    content = raw_bytes.decode('utf-8', errors='replace').lstrip()
    doc, _ = load_document_from_content(path, content, frontmatter_parser)
    return doc


def load_document_from_content(
    path: Path,
    content: str,
    frontmatter_parser: Callable[[str], Tuple[Dict[str, Any], str]]
) -> Tuple[DocumentData, List[DocumentLoadIssue]]:
    """Load and normalize a document from provided content.

    Args:
        path: Original file path (for ID fallback and metadata)
        content: File content string
        frontmatter_parser: Function to parse frontmatter from content

    Returns:
        Tuple of (DocumentData, List[DocumentLoadIssue])
    """
    from ontos.core.frontmatter import (
    normalize_depends_on, 
    normalize_type, 
    normalize_status, 
    normalize_tags, 
    normalize_aliases
    )
    from ontos.core.staleness import normalize_describes
    from ontos.core.schema import validate_document_id
    from ontos.core.cache import DocumentCache # This import is not used in this function, but kept as per instruction.
    
    fm, body = frontmatter_parser(content)
    issues: List[DocumentLoadIssue] = []

    def report_warning(msg: str, field_name: str):
        issues.append(DocumentLoadIssue(
            code="invalid_reference_type",
            path=path,
            message=msg,
            doc_id=fm.get('id', path.stem),
            field=field_name,
            suggested_fix=f"Use a scalar string or list of strings for '{field_name}'.",
        ))

    def report_enum_error(field_name: str):
        def inner(msg: str, val: Any, options: List[str]):
            line = _frontmatter_line_for_field(content, field_name)
            location = f"{path}:{line}" if line is not None else str(path)
            issues.append(DocumentLoadIssue(
                code="invalid_enum",
                path=path,
                message=(
                    f"{location}: invalid frontmatter field '{field_name}' value "
                    f"{val!r}. Expected one of: {', '.join(options)}"
                ),
                doc_id=fm.get('id', path.stem),
                field=field_name,
                value=val,
                line=line,
                allowed_values=options,
                suggested_fix=(
                    f"Change '{field_name}' to one of: {', '.join(options)}. "
                    f"Preserve the old value as original_{field_name} if it carries lifecycle nuance."
                ),
                severity="warning",
                blocking=False,
            ))
        return inner

    # Core fields (B1 Canonical Mapping)
    # Explicit IDs are a document contract and must obey the documented
    # grammar.  A missing ID keeps the historical filename-stem fallback:
    # applying the explicit-ID grammar to an existing filename would make
    # documents such as ``My Notes.md`` disappear from the canonical loader.
    doc_id = validate_document_id(fm['id']) if 'id' in fm else path.stem
    doc_type = normalize_type(fm.get('type'), on_error=report_enum_error("type"))
    doc_status = normalize_status(fm.get('status'), on_error=report_enum_error("status"))
    depends_on = normalize_depends_on(
        fm.get('depends_on'),
        on_warning=lambda msg: report_warning(msg, "depends_on"),
    )
    impacts = normalize_depends_on(
        fm.get('impacts'),
        on_warning=lambda msg: report_warning(msg, "impacts"),
    )
    tags = normalize_tags(fm)
    aliases = normalize_aliases(fm, doc_id)
    describes = normalize_describes(
        fm.get('describes'),
        on_warning=lambda msg: report_warning(msg, "describes"),
    )

    doc_data = DocumentData(
        id=doc_id,
        type=doc_type,
        status=doc_status,
        filepath=path,
        frontmatter=fm,
        content=body,
        depends_on=depends_on,
        impacts=impacts,
        tags=tags,
        aliases=aliases,
        describes=describes
    )
    
    return doc_data, issues


def _frontmatter_line_for_field(content: str, field_name: str) -> Optional[int]:
    """Return the 1-based line number for a top-level frontmatter field."""
    normalized = content.lstrip()
    leading_offset = content[: len(content) - len(normalized)].count("\n")
    if not normalized.startswith("---"):
        return None
    for index, line in enumerate(normalized.splitlines()[1:], start=2):
        if line.strip() == "---":
            return None
        if line.startswith((" ", "\t")):
            continue
        if ":" not in line:
            continue
        if line.split(":", 1)[0].strip() == field_name:
            return leading_offset + index
    return None


def get_file_mtime(path: Path) -> Optional[datetime]:
    """Get file modification time from filesystem.

    Args:
        path: Path to file

    Returns:
        Datetime or None if file doesn't exist
    """
    try:
        stat = path.stat()
        return datetime.fromtimestamp(stat.st_mtime)
    except OSError:
        return None


def write_text_file(
    path: Path,
    content: str,
    encoding: str = "utf-8"
) -> None:
    """Write text content to file.

    For simple writes. Use SessionContext for transactional multi-file writes.

    Args:
        path: Destination path
        content: Content to write
        encoding: File encoding
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)
