"""
IO-layer wrapper for runtime snapshot assembly.
"""

from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Callable

import ontos
from ontos.core.types import DocumentData
from ontos.core.snapshot import DocumentSnapshot, SnapshotFilters, matches_filter
from ontos.core.graph import build_graph
from ontos.core.validation import ValidationOrchestrator
from ontos.io.config import load_project_config
from ontos.io.concepts import load_known_concepts
from ontos.io.files import load_documents
from ontos.io.scan_scope import collect_scoped_documents, resolve_scan_scope
from ontos.io.yaml import parse_frontmatter_content

def create_snapshot(
    root: Path,
    include_content: bool = True,
    filters: Optional[SnapshotFilters] = None,
    git_commit_provider: Optional[Callable[[], Optional[str]]] = None,
    scope: Optional[str] = None,
) -> DocumentSnapshot:
    """
    Create a snapshot of all documents using the canonical loader.

    Args:
        root: Project root directory
        include_content: Whether to include document content
        filters: Optional filters (type, status, concept)
        git_commit_provider: Optional callback to get git commit hash

    Returns:
        Immutable DocumentSnapshot
    """
    # Load config
    config = load_project_config(config_path=root / ".ontos.toml", repo_root=root)

    # Scan documents
    skip_patterns = config.scanning.skip_patterns if config.scanning else ["_template.md", "archive/*"]
    effective_scope = resolve_scan_scope(scope, config.scanning.default_scope)
    doc_paths = collect_scoped_documents(
        root,
        config,
        effective_scope,
        base_skip_patterns=skip_patterns,
    )

    # Load documents using unified loader
    load_result = load_documents(doc_paths, parse_frontmatter_content)
    documents = load_result.documents
    warnings = [issue.message for issue in load_result.issues]

    # Apply filters
    filtered_docs: Dict[str, DocumentData] = {}
    for doc_id, doc in documents.items():
        if matches_filter(doc, filters):
            if not include_content:
                # Strip content
                doc = DocumentData(
                    id=doc.id,
                    type=doc.type,
                    status=doc.status,
                    filepath=doc.filepath,
                    frontmatter=doc.frontmatter,
                    content="",
                    depends_on=doc.depends_on,
                    impacts=doc.impacts,
                    tags=doc.tags,
                    aliases=doc.aliases,
                    describes=doc.describes
                )
            filtered_docs[doc_id] = doc

    # Build graph (workspace_root threaded for #117 path-fallback resolution).
    graph, _ = build_graph(filtered_docs, workspace_root=root)

    # Run the same project validation settings used by map and activation so
    # cached/MCP counts cannot drift from command counts.
    orchestrator = ValidationOrchestrator(
        filtered_docs,
        {
            "max_dependency_depth": config.validation.max_dependency_depth,
            "allowed_orphan_types": config.validation.allowed_orphan_types,
            "allowed_orphan_paths": config.validation.allowed_orphan_paths,
            "allowed_external_dependency_paths": (
                config.validation.allowed_external_dependency_paths
            ),
            "known_concepts": load_known_concepts(root),
        },
        workspace_root=root,
    )
    validation_result = orchestrator.validate_all()
    
    # Get git commit
    git_commit = None
    if git_commit_provider:
        try:
            git_commit = git_commit_provider()
        except Exception:
            pass

    return DocumentSnapshot(
        timestamp=datetime.now(),
        project_root=root,
        documents=filtered_docs,
        graph=graph,
        validation_result=validation_result,
        git_commit=git_commit,
        ontos_version=ontos.__version__,
        warnings=warnings,
        load_result=load_result,
    )
