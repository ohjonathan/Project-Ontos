"""Shared scan scope utilities for markdown document discovery."""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from ontos.core.config import OntosConfig
from ontos.core.types import DocumentData
from ontos.io.files import load_documents, scan_documents
from ontos.io.yaml import parse_frontmatter_content


class ScanScope(str, Enum):
    """Supported document scan scopes."""

    DOCS = "docs"
    LIBRARY = "library"


@dataclass(frozen=True)
class ScanScopePlan:
    """Resolved scan plan for a command invocation."""

    scope: ScanScope
    roots: List[Path]
    skip_patterns: List[str]


_VALID_SCOPES = {ScanScope.DOCS.value, ScanScope.LIBRARY.value}


def _normalize_scope_value(scope_value: Optional[str]) -> Optional[str]:
    if scope_value is None:
        return None
    return str(scope_value).strip().lower()


def resolve_scan_scope(
    cli_scope: Optional[str],
    config_default_scope: Optional[str],
) -> ScanScope:
    """Resolve effective scope with precedence: CLI > config > docs."""

    candidate = _normalize_scope_value(cli_scope)
    if candidate is None:
        candidate = _normalize_scope_value(config_default_scope)
    if candidate is None:
        candidate = ScanScope.DOCS.value

    if candidate not in _VALID_SCOPES:
        warnings.warn(
            (
                f"Invalid scanning.default_scope '{candidate}'. "
                "Falling back to 'docs'."
            ),
            RuntimeWarning,
            stacklevel=2,
        )
        return ScanScope.DOCS

    return ScanScope(candidate)


def build_scope_roots(
    repo_root: Path,
    config: OntosConfig,
    scope: ScanScope,
) -> List[Path]:
    """Build root directories for the selected scope."""

    roots: List[Path] = [repo_root / config.paths.docs_dir]
    roots.extend(repo_root / path for path in config.scanning.scan_paths)

    if scope == ScanScope.LIBRARY:
        roots.append(repo_root / ".ontos-internal")

    deduped: List[Path] = []
    seen = set()
    for root in roots:
        resolved = root.resolve()
        if resolved in seen:
            continue
        deduped.append(root)
        seen.add(resolved)

    return deduped


def collect_scoped_documents(
    repo_root: Path,
    config: OntosConfig,
    scope: ScanScope,
    *,
    base_skip_patterns: Optional[List[str]] = None,
    extra_skip_patterns: Optional[List[str]] = None,
    explicit_dirs: Optional[List[Path]] = None,
) -> List[Path]:
    """Collect markdown documents for a scope or explicit directory override."""

    plan = build_scan_scope_plan(
        repo_root,
        config,
        scope,
        base_skip_patterns=base_skip_patterns,
        extra_skip_patterns=extra_skip_patterns,
        explicit_dirs=explicit_dirs,
    )
    workspace_root = None if explicit_dirs else repo_root
    documents = scan_documents(
        plan.roots,
        skip_patterns=plan.skip_patterns,
        workspace_root=workspace_root,
        pattern_root=repo_root,
        named=bool(explicit_dirs),
        exclude_transient=True,
    )
    generated_map = (repo_root / config.paths.context_map).resolve(strict=False)
    return [
        path
        for path in documents
        if path.resolve(strict=False) != generated_map
    ]


def load_all_documents(
    repo_root: Path, config: OntosConfig, scope: ScanScope = ScanScope.LIBRARY
) -> Dict[str, DocumentData]:
    """Load every document of the project, whatever the configured scope."""
    paths = collect_scoped_documents(
        repo_root,
        config,
        scope,
        base_skip_patterns=config.scanning.skip_patterns,
    )
    return load_documents(paths, parse_frontmatter_content).documents


def build_scan_scope_plan(
    repo_root: Path,
    config: OntosConfig,
    scope: ScanScope,
    *,
    base_skip_patterns: Optional[List[str]] = None,
    extra_skip_patterns: Optional[List[str]] = None,
    explicit_dirs: Optional[List[Path]] = None,
) -> ScanScopePlan:
    """Build a full scan plan (scope, roots, skips) for command use."""

    if explicit_dirs:
        roots = []
        for directory in explicit_dirs:
            roots.append(directory if directory.is_absolute() else repo_root / directory)
    else:
        roots = build_scope_roots(repo_root, config, scope)

    skip_patterns: List[str] = []
    if base_skip_patterns:
        skip_patterns.extend(base_skip_patterns)
    if extra_skip_patterns:
        skip_patterns.extend(extra_skip_patterns)

    return ScanScopePlan(
        scope=scope,
        roots=roots,
        skip_patterns=skip_patterns,
    )
