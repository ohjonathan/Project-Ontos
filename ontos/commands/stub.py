"""Native stub command implementation."""

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from ontos.core.curation import create_stub, generate_id_from_path
from ontos.core.schema import serialize_frontmatter, validate_document_id
from ontos.core.config import ConfigError
from ontos.core.context import SessionContext
from ontos.core.errors import OntosUserError
from ontos.core.ontology import get_valid_types
from ontos.io.config import load_project_config
from ontos.io.files import find_project_root
from ontos.io.scan_scope import load_all_documents
from ontos.ui.output import OutputHandler

_VALID_DOC_TYPES = frozenset(get_valid_types())


@dataclass
class StubOptions:
    """Options for stub command."""
    goal: Optional[str] = None
    doc_type: Optional[str] = None
    id: Optional[str] = None
    output: Optional[Path] = None
    depends_on: Optional[List[str]] = None
    quiet: bool = False
    json_output: bool = False


def interactive_stub(output: OutputHandler) -> dict:
    """Interactively create a stub."""
    print()
    output.info("Create Level 1 Stub Document")
    print("-" * 40)
    
    doc_id = input("Document ID (e.g., checkout_flow): ").strip()
    if not doc_id:
        output.error("Document ID is required")
        return {}
    
    valid_types_str = ', '.join(sorted(_VALID_DOC_TYPES))
    print(f"\nValid types: {valid_types_str}")
    doc_type = input("Document type: ").strip().lower()
    if doc_type not in _VALID_DOC_TYPES:
        output.error(f"Invalid type '{doc_type}'. Must be one of: {valid_types_str}")
        return {}
    
    goal = input("\nGoal (what does this document aim to describe?): ").strip()
    
    deps = input("\nDepends on (comma-separated IDs, or empty): ").strip()
    depends_on = [d.strip() for d in deps.split(',') if d.strip()] if deps else None
    
    output_path = input("\nOutput file path (or empty for stdout): ").strip()
    
    return {
        'id': doc_id,
        'type': doc_type,
        'goal': goal,
        'depends_on': depends_on,
        'output': Path(output_path) if output_path else None
    }


def write_stub_to_context(
    filepath: Path,
    frontmatter: dict,
    ctx: SessionContext,
    output: OutputHandler
) -> bool:
    """Generate content and buffer write for stub."""
    try:
        fm_yaml = serialize_frontmatter(frontmatter)
        title = frontmatter.get('id', 'Untitled').replace('_', ' ').title()
        goal = frontmatter.get('goal', '')
        
        content = f"""---
{fm_yaml}
---

# {title}

## Goal

{goal if goal else '<!-- Describe the goal of this document -->'}

## Content

<!-- Add your content here -->
"""
        ctx.buffer_write(filepath, content)
        return True
    except Exception as e:
        output.error(f"Failed to prepare stub: {e}")
        return False


def _run_stub_command(options: StubOptions) -> Tuple[int, str]:
    """Execute stub command."""
    output = OutputHandler(quiet=options.quiet)
    try:
        root = find_project_root()
    except FileNotFoundError as exc:
        return 2, str(exc)
    
    # Determine if interactive mode needed
    # Legacy logic: interactive if either goal or type is missing
    interactive = not (options.goal and options.doc_type)

    if interactive:
        if options.json_output:
            return 2, "JSON mode requires --goal and --type"
        try:
            params = interactive_stub(output)
        except EOFError:
            return 2, "Cancelled"
        except KeyboardInterrupt:
            return 130, "Interrupted"
        if not params:
            return 2, "Cancelled"
    else:
        doc_id = options.id
        if not doc_id and options.output:
            doc_id = generate_id_from_path(options.output)
            
        if not doc_id:
            raise OntosUserError(
                "Document ID required (via --id or --output)",
                code="E_USER_INPUT",
            )
            
        params = {
            'id': doc_id,
            'type': options.doc_type,
            'goal': options.goal,
            'depends_on': options.depends_on,
            'output': options.output
        }

    _validate_stub_params(params)

    # Create stub frontmatter
    fm = create_stub(
        doc_id=params['id'],
        doc_type=params['type'],
        goal=params.get('goal', ''),
        depends_on=params.get('depends_on')
    )
    
    if params.get('output'):
        dest = params['output']
        if not dest.is_absolute():
            dest = root / dest
        _check_stub_is_new(root, dest, params['id'])

        ctx = SessionContext.from_repo(root)
        if write_stub_to_context(dest, fm, ctx, output):
            try:
                ctx.commit()
            except Exception as exc:
                output.error(f"Failed to commit stub changes: {exc}")
                return 5, f"Commit failed: {exc}"
            output.success(f"Created stub: {dest}")
            return 0, f"Created {dest}"
        else:
            return 5, "Failed to write stub"
    else:
        # Print to stdout only in human mode. The CLI wrapper owns the single
        # schema-v4 envelope in JSON mode.
        fm_yaml = serialize_frontmatter(fm)
        title = fm.get('id', 'Untitled').replace('_', ' ').title()
        goal = fm.get('goal', '')
        if not options.json_output:
            print("\n" + "-" * 40)
            print("---")
            print(fm_yaml)
            print("---")
            print(f"\n# {title}")
            print("\n## Goal")
            print(f"\n{goal if goal else '<!-- Describe the goal of this document -->'}")
            print("\n## Content")
            print("\n<!-- Add your content here -->")
            print("-" * 40)
            return 0, "Stub printed to stdout"
        return 0, "Stub generated"


def stub_command(options: StubOptions) -> int:
    """Run stub command and return exit code only."""
    exit_code, _ = _run_stub_command(options)
    return exit_code


def _check_stub_is_new(root: Path, dest: Path, doc_id: str) -> None:
    """Refuse to replace a file, or to use an ID that a document has."""
    if dest.exists():
        raise OntosUserError(
            f"File already exists: {dest}. Choose another --output.",
            code="E_FILE_EXISTS",
        )
    try:
        documents = load_all_documents(root, load_project_config(repo_root=root))
    except ConfigError as exc:
        raise OntosUserError(f"Config error: {exc}", code="E_CONFIG_ERROR") from exc
    if doc_id in documents:
        raise OntosUserError(
            f"{documents[doc_id].filepath} already has the ID '{doc_id}'. "
            "Choose another --id.",
            code="E_DUPLICATE_ID",
        )


def _validate_stub_params(params: dict) -> None:
    """Validate non-interactive and interactive stub payload before create_stub."""
    try:
        params["id"] = validate_document_id(params.get("id"))
    except ValueError as exc:
        raise OntosUserError(str(exc), code="E_USER_INPUT") from exc

    doc_type = str(params.get("type", "")).strip().lower()
    if doc_type not in _VALID_DOC_TYPES:
        raise OntosUserError(
            f"Invalid --type '{doc_type}'. Valid types: {', '.join(sorted(_VALID_DOC_TYPES))}",
            code="E_USER_INPUT",
        )

    depends_on = params.get("depends_on")
    if depends_on is None:
        return
    if not isinstance(depends_on, list):
        raise OntosUserError("--depends-on must be a comma-separated list.", code="E_USER_INPUT")
    for item in depends_on:
        if not isinstance(item, str) or not item.strip():
            raise OntosUserError("--depends-on contains an empty dependency.", code="E_USER_INPUT")
