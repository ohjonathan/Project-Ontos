"""FastMCP bootstrap, registration, and shared tool wrappers for Ontos."""

from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import subprocess
import sys
import traceback
from typing import Any, Callable, Dict, Optional, Union

import ontos
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, Tool as MCPTool, ToolAnnotations

from ontos.core.errors import OntosInternalError, OntosUserError
from ontos.core.paths import is_inside
from ontos.io.config import load_project_config
from ontos.io.snapshot import create_snapshot
from ontos.mcp._types import PortfolioIndexLike
from ontos.mcp.cache import SnapshotCache
from ontos.mcp.scanner import slugify
from ontos.mcp.schemas import (
    READ_WARNING_TOOL_NAMES,
    WARNINGS_LIST_TOOL_NAMES,
    ToolErrorEnvelope,
    ToolErrorTextItem,
    WriteToolError,
    WriteToolErrorEnvelope,
    output_schema_for,
    validate_success_payload,
)
from ontos.mcp import tools as tool_impl

_PRE_ACTIVATE_WARNING = (
    "Ontos activation not performed this MCP session; call activate first."
)


class ToolMode(str, Enum):
    READ = "read"
    WRITE = "write"
    PORTFOLIO = "portfolio"


@dataclass(frozen=True)
class ToolInvocationSpec:
    """Declarative policy consumed by the single MCP invocation boundary."""

    name: str
    mode: ToolMode
    ensure_fresh: bool = True
    use_live_cache: bool = False


def _attach_pre_activate_warning(tool_name: str, validated: Dict[str, Any]) -> None:
    # Route via the channel each tool's schema declares: legacy
    # `_ontos_warning` property for READ_WARNING_TOOL_NAMES; the declared
    # `warnings: List[str]` field for WARNINGS_LIST_TOOL_NAMES. Strict schemas
    # forbid undeclared keys (#115).
    if tool_name in READ_WARNING_TOOL_NAMES:
        validated["_ontos_warning"] = _PRE_ACTIVATE_WARNING
        return
    if tool_name in WARNINGS_LIST_TOOL_NAMES:
        warnings_field = validated.setdefault("warnings", [])
        if isinstance(warnings_field, list) and _PRE_ACTIVATE_WARNING not in warnings_field:
            warnings_field.append(_PRE_ACTIVATE_WARNING)


DEFAULT_USAGE_LOG_PATH = "~/.config/ontos/usage.jsonl"
_REFUSED_USAGE_LOGS: set[str] = set()  # paths already warned about
DEFAULT_PORTFOLIO_DB_PATH = Path.home() / ".config" / "ontos" / "portfolio.db"
CORE_TOOL_NAMES = {
    "activate",
    "workspace_overview",
    "context_map",
    "get_document",
    "list_documents",
    "export_graph",
    "query",
    "health",
    "refresh",
}
PORTFOLIO_MODE_TOOL_NAMES = {"project_registry", "search"}


class OntosFastMCP(FastMCP):
    """FastMCP variant that advertises explicit output schemas per tool."""

    def __init__(self, *args: Any, version: Optional[str] = None, **kwargs: Any) -> None:
        self._output_schemas: Dict[str, Dict[str, Any]] = {}
        super().__init__(*args, **kwargs)
        # FastMCP does not forward `version` to its inner MCPServer; without this,
        # initialize responses advertise the `mcp` SDK version as serverInfo.version.
        if version is not None:
            self._mcp_server.version = version

    def set_output_schema(self, tool_name: str, schema: Dict[str, Any]) -> None:
        self._output_schemas[tool_name] = schema

    async def list_tools(self) -> list[MCPTool]:
        tools = self._tool_manager.list_tools()
        return [
            MCPTool(
                name=info.name,
                title=info.title,
                description=info.description,
                inputSchema=info.parameters,
                outputSchema=self._output_schemas.get(info.name),
                annotations=info.annotations,
                icons=info.icons,
                _meta=info.meta,
            )
            for info in tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            return await super().call_tool(name, arguments)
        except ToolError as exc:
            if (
                name in PORTFOLIO_MODE_TOOL_NAMES
                and str(exc).startswith("Unknown tool:")
            ):
                return _tool_error_result(
                    "E_PORTFOLIO_REQUIRED: Tool is available only in portfolio mode."
                )
            raise


def serve(
    workspace_root: Path,
    *,
    portfolio: bool = False,
    read_only: bool = False,
) -> int:
    """Build cache/index state and start the stdio MCP runtime."""
    workspace_root = workspace_root.resolve()
    cache = _build_cache(workspace_root)

    portfolio_index: Optional[PortfolioIndexLike] = None
    try:
        if portfolio:
            portfolio_index = _build_portfolio_index(read_only=read_only)
        server = create_server(
            cache,
            portfolio_index=portfolio_index,
            read_only=read_only,
            include_bundle_tool=True,
        )
        server.run(transport="stdio")
        return 0
    finally:
        if portfolio_index is not None:
            close = getattr(portfolio_index, "close", None)
            if callable(close):
                close()


def create_server(
    cache: SnapshotCache,
    *,
    portfolio_index: Optional[PortfolioIndexLike] = None,
    read_only: bool = False,
    include_bundle_tool: bool = False,
) -> FastMCP:
    """Create and register the Ontos MCP server."""
    workspace_name = cache.workspace_root.name
    portfolio_mode = portfolio_index is not None

    # Tool implementations infer scope behavior from these cache attributes.
    setattr(cache, "portfolio_mode", portfolio_mode)
    setattr(cache, "portfolio_index", portfolio_index)
    setattr(cache, "primary_workspace_slug", _workspace_slug(cache.workspace_root))
    setattr(cache, "read_only", read_only)
    setattr(cache, "activation_performed", False)

    server = OntosFastMCP(
        name="Ontos",
        version=ontos.__version__,
        instructions=_render_instructions(
            cache,
            portfolio_mode=portfolio_mode,
            include_bundle_tool=include_bundle_tool,
        ),
        log_level="ERROR",
    )

    def register(
        *,
        name: str,
        title: str,
        description: str,
        handler: Callable[..., Any],
        annotations: ToolAnnotations,
        meta: Dict[str, Any],
    ) -> None:
        server.tool(
            name=name,
            title=title,
            description=description,
            annotations=annotations,
            meta=meta,
            structured_output=False,
        )(handler)
        schema = output_schema_for(name)
        if schema is not None:
            server.set_output_schema(name, schema)

    _register_core_tools(
        cache=cache,
        workspace_name=workspace_name,
        register_fn=register,
    )

    if not read_only:
        _register_write_tools(
            cache=cache,
            workspace_name=workspace_name,
            portfolio_index=portfolio_index,
            read_only=read_only,
            register_fn=register,
        )

    if portfolio_index is not None:
        _register_portfolio_tools(
            cache=cache,
            portfolio_index=portfolio_index,
            register_fn=register,
        )

    if include_bundle_tool:
        _register_bundle_tool(
            cache=cache,
            portfolio_index=portfolio_index,
            register_fn=register,
        )

    return server


def _register_core_tools(
    *,
    cache: SnapshotCache,
    workspace_name: str,
    register_fn: Callable[..., None],
) -> None:
    def handle_activate(
        warnings: str = "grouped",
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "activate",
            cache,
            tool_impl.activate,
            ensure_fresh=False,
            use_live_cache=True,
            warnings=warnings,
            workspace_id=workspace_id,
        )

    def handle_list_validation_warnings(
        rule_id: str | None = None,
        severity: str | None = None,
        offset: int = 0,
        limit: int = 50,
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "list_validation_warnings",
            cache,
            tool_impl.list_validation_warnings,
            rule_id=rule_id,
            severity=severity,
            offset=offset,
            limit=limit,
            workspace_id=workspace_id,
        )

    def handle_workspace_overview(
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "workspace_overview",
            cache,
            tool_impl.workspace_overview,
            workspace_id=workspace_id,
        )

    def handle_context_map(
        compact: str = "tiered",
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "context_map",
            cache,
            tool_impl.context_map,
            compact=compact,
            workspace_id=workspace_id,
        )

    def handle_get_document(
        document_id: str | None = None,
        path: str | None = None,
        include_content: bool = True,
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "get_document",
            cache,
            tool_impl.get_document,
            document_id=document_id,
            path=path,
            include_content=include_content,
            workspace_id=workspace_id,
        )

    def handle_list_documents(
        type: str | None = None,
        status: str | None = None,
        offset: int = 0,
        limit: int = 100,
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "list_documents",
            cache,
            tool_impl.list_documents,
            type=type,
            status=status,
            offset=offset,
            limit=limit,
            workspace_id=workspace_id,
        )

    def handle_export_graph(
        summary_only: bool = True,
        export_to_file: str | None = None,
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "export_graph",
            cache,
            tool_impl.export_graph,
            use_live_cache=True,
            summary_only=summary_only,
            export_to_file=export_to_file,
            workspace_id=workspace_id,
        )

    def handle_query(
        entity_id: str,
        workspace_id: str | None = None,
    ) -> CallToolResult:
        return _invoke_read_tool(
            "query",
            cache,
            tool_impl.query,
            entity_id=entity_id,
            workspace_id=workspace_id,
        )

    def handle_health(workspace_id: str | None = None) -> CallToolResult:
        return _invoke_read_tool(
            "health",
            cache,
            tool_impl.health,
            workspace_id=workspace_id,
        )

    def handle_refresh(workspace_id: str | None = None) -> CallToolResult:
        return _invoke_read_tool(
            "refresh",
            cache,
            tool_impl.refresh,
            ensure_fresh=False,
            use_live_cache=True,
            workspace_id=workspace_id,
        )

    register_fn(
        name="activate",
        title="Activate Ontos",
        description=f"Performs mandatory agent activation for the {workspace_name} workspace.",
        handler=handle_activate,
        annotations=_readonly_annotations(),
        # (#132) Grouped worst case is ~18 rule buckets x 3 samples x ~250
        # chars; 16000 covers it with headroom while summary mode remains
        # the guaranteed-fit fallback.
        meta={"anthropic/maxResultSizeChars": 16000},
    )
    register_fn(
        name="list_validation_warnings",
        title="List Validation Warnings",
        description=(
            f"Pages full validation warning records for the {workspace_name} "
            "workspace; filter by rule_id/severity."
        ),
        handler=handle_list_validation_warnings,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 32000},
    )
    register_fn(
        name="workspace_overview",
        title="Workspace Overview",
        description=f"Returns a structured overview of the {workspace_name} workspace.",
        handler=handle_workspace_overview,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="context_map",
        title="Context Map",
        description=f"Returns the context map for the {workspace_name} workspace.",
        handler=handle_context_map,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 64000},
    )
    register_fn(
        name="get_document",
        title="Get Document",
        description=f"Returns a canonical Ontos document from the {workspace_name} workspace.",
        handler=handle_get_document,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 120000},
    )
    register_fn(
        name="list_documents",
        title="List Documents",
        description=f"Lists canonical Ontos documents from the {workspace_name} workspace.",
        handler=handle_list_documents,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 32000},
    )
    register_fn(
        name="export_graph",
        title="Export Graph",
        description=f"Exports the canonical Ontos graph for the {workspace_name} workspace.",
        handler=handle_export_graph,
        annotations=(
            _readonly_annotations()
            if getattr(cache, "read_only", False)
            else ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=False,
                openWorldHint=False,
            )
        ),
        meta={"anthropic/maxResultSizeChars": 200000},
    )
    register_fn(
        name="query",
        title="Query Document",
        description=(
            f"Returns dependency details for one canonical document in the {workspace_name} workspace."
        ),
        handler=handle_query,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 8000},
    )
    register_fn(
        name="health",
        title="Server Health",
        description=f"Returns cache and runtime health for the {workspace_name} workspace.",
        handler=handle_health,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="refresh",
        title="Refresh Cache",
        description=f"Rebuilds the in-memory Ontos snapshot for the {workspace_name} workspace.",
        handler=handle_refresh,
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        ),
        meta={"anthropic/maxResultSizeChars": 4000},
    )


def _register_write_tools(
    *,
    cache: SnapshotCache,
    workspace_name: str,
    portfolio_index: Any,
    read_only: bool,
    register_fn: Callable[..., None],
) -> None:
    """Register the v4.1 Track B single-file write tools (Dev 2) and the
    multi-file ``rename_document`` tool (Dev 3)."""
    from ontos.mcp import writes as write_impl
    from ontos.mcp import rename_tool as rename_impl

    def handle_scaffold_document(
        path: str,
        content: str = "",
        workspace_id: Optional[str] = None,
    ) -> CallToolResult:
        return _invoke_write_tool(
            "scaffold_document",
            cache,
            write_impl.scaffold_document,
            portfolio_index=portfolio_index,
            read_only=read_only,
            path=path,
            content=content,
            workspace_id=workspace_id,
        )

    def handle_log_session(
        title: str,
        event_type: str = "chore",
        source: str = "mcp",
        branch: str = "unknown",
        body: str = "",
        workspace_id: Optional[str] = None,
    ) -> CallToolResult:
        return _invoke_write_tool(
            "log_session",
            cache,
            write_impl.log_session,
            portfolio_index=portfolio_index,
            read_only=read_only,
            title=title,
            event_type=event_type,
            source=source,
            branch=branch,
            body=body,
            workspace_id=workspace_id,
        )

    def handle_session_end(
        title: str,
        goal: str,
        key_decisions: str = "",
        alternatives_considered: str = "",
        impacts: str = "",
        testing: str = "",
        source: str = "mcp",
        branch: str = "unknown",
        workspace_id: Optional[str] = None,
    ) -> CallToolResult:
        return _invoke_write_tool(
            "session_end",
            cache,
            write_impl.session_end,
            portfolio_index=portfolio_index,
            read_only=read_only,
            title=title,
            goal=goal,
            key_decisions=key_decisions,
            alternatives_considered=alternatives_considered,
            impacts=impacts,
            testing=testing,
            source=source,
            branch=branch,
            workspace_id=workspace_id,
        )

    def handle_promote_document(
        document_id: str,
        new_level: int,
        workspace_id: Optional[str] = None,
    ) -> CallToolResult:
        return _invoke_write_tool(
            "promote_document",
            cache,
            write_impl.promote_document,
            portfolio_index=portfolio_index,
            read_only=read_only,
            document_id=document_id,
            new_level=new_level,
            workspace_id=workspace_id,
        )

    def handle_rename_document(
        document_id: str,
        new_id: str,
        workspace_id: Optional[str] = None,
    ) -> CallToolResult:
        return _invoke_write_tool(
            "rename_document",
            cache,
            rename_impl.rename_document,
            portfolio_index=portfolio_index,
            read_only=read_only,
            document_id=document_id,
            new_id=new_id,
            workspace_id=workspace_id,
        )

    write_annotations = ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    )

    register_fn(
        name="scaffold_document",
        title="Scaffold Document",
        description=(
            f"Creates a new scaffolded Markdown document in the {workspace_name} "
            "workspace."
        ),
        handler=handle_scaffold_document,
        annotations=write_annotations,
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="log_session",
        title="Log Session",
        description=(
            f"Creates a dated session log under logs_dir in the {workspace_name} "
            "workspace."
        ),
        handler=handle_log_session,
        annotations=write_annotations,
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="session_end",
        title="Session End",
        description=(
            f"Creates a structured session-end log in the {workspace_name} workspace."
        ),
        handler=handle_session_end,
        annotations=write_annotations,
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="promote_document",
        title="Promote Document",
        description=(
            f"Updates a document's curation_level frontmatter in the "
            f"{workspace_name} workspace."
        ),
        handler=handle_promote_document,
        annotations=write_annotations,
        meta={"anthropic/maxResultSizeChars": 4000},
    )
    register_fn(
        name="rename_document",
        title="Rename Document",
        description=(
            f"Renames a document ID in the {workspace_name} workspace and "
            "rewrites every referencing file. Requires a clean git working "
            "tree; mutations use a durable recovery journal and restore only "
            "the touched paths if commit is interrupted or fails."
        ),
        handler=handle_rename_document,
        annotations=write_annotations,
        meta={"anthropic/maxResultSizeChars": 8000},
    )


def _invoke_write_tool(
    tool_name: str,
    cache: SnapshotCache,
    tool_fn: Callable[..., CallToolResult],
    *,
    portfolio_index: Any,
    read_only: bool,
    **kwargs: Any,
) -> CallToolResult:
    return _invoke_boundary(
        ToolInvocationSpec(tool_name, ToolMode.WRITE),
        cache,
        tool_fn,
        portfolio_index=portfolio_index,
        read_only=read_only,
        **kwargs,
    )


def _register_portfolio_tools(
    *,
    cache: SnapshotCache,
    portfolio_index: PortfolioIndexLike,
    register_fn: Callable[..., None],
) -> None:
    def handle_project_registry(workspace_id: str | None = None) -> CallToolResult:
        _ = workspace_id
        return _invoke_portfolio_tool(
            "project_registry",
            portfolio_index,
            tool_impl.project_registry,
            cache=cache,
        )

    def handle_search(
        query_string: str,
        workspace_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> CallToolResult:
        return _invoke_portfolio_tool(
            "search",
            portfolio_index,
            tool_impl.search,
            cache=cache,
            query_string=query_string,
            workspace_id=workspace_id,
            offset=offset,
            limit=limit,
        )

    register_fn(
        name="project_registry",
        title="Project Registry",
        description="Returns indexed portfolio project metadata.",
        handler=handle_project_registry,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 32000},
    )
    register_fn(
        name="search",
        title="Search Portfolio",
        description="Searches indexed portfolio documents using full-text search.",
        handler=handle_search,
        annotations=_readonly_annotations(),
        meta={"anthropic/maxResultSizeChars": 120000},
    )


def _register_bundle_tool(
    *,
    cache: SnapshotCache,
    portfolio_index: Optional[PortfolioIndexLike],
    register_fn: Callable[..., None],
) -> None:
    if portfolio_index is None:
        def handle_get_context_bundle(
            workspace_id: str | None = None,
            token_budget: Optional[int] = None,
        ) -> CallToolResult:
            return _invoke_read_tool(
                "get_context_bundle",
                cache,
                _get_context_bundle_single_workspace,
                ensure_fresh=False,
                use_live_cache=True,
                workspace_id=workspace_id,
                token_budget=token_budget,
            )
    else:
        def handle_get_context_bundle(
            workspace_id: str | None = None,
            token_budget: Optional[int] = None,
        ) -> CallToolResult:
            return _invoke_portfolio_tool(
                "get_context_bundle",
                portfolio_index,
                tool_impl.get_context_bundle,
                cache=cache,
                cache_input=cache,
                workspace_id=workspace_id,
                token_budget=token_budget,
            )

    register_fn(
        name="get_context_bundle",
        title="Get Context Bundle",
        description="Returns a token-budgeted context package for a workspace.",
        handler=handle_get_context_bundle,
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        ),
        meta={"anthropic/maxResultSizeChars": 200000},
    )


def _get_context_bundle_single_workspace(
    cache: SnapshotCache,
    *,
    workspace_id: str | None = None,
    token_budget: Optional[int] = None,
) -> dict[str, Any]:
    return tool_impl.get_context_bundle(
        None,
        cache,
        workspace_id=workspace_id,
        token_budget=token_budget,
    )


def _invoke_read_tool(
    tool_name: str,
    cache: SnapshotCache,
    tool_fn: Callable[..., Dict[str, Any]],
    *,
    ensure_fresh: bool = True,
    use_live_cache: bool = False,
    **kwargs: Any,
) -> Union[Dict[str, Any], CallToolResult]:
    return _invoke_boundary(
        ToolInvocationSpec(
            tool_name,
            ToolMode.READ,
            ensure_fresh=ensure_fresh,
            use_live_cache=use_live_cache,
        ),
        cache,
        tool_fn,
        **kwargs,
    )


def _invoke_portfolio_tool(
    tool_name: str,
    portfolio_index: Optional[PortfolioIndexLike],
    tool_fn: Callable[..., Dict[str, Any]],
    *,
    cache: SnapshotCache | None = None,
    **kwargs: Any,
) -> Union[Dict[str, Any], CallToolResult]:
    return _invoke_boundary(
        ToolInvocationSpec(tool_name, ToolMode.PORTFOLIO),
        cache,
        tool_fn,
        portfolio_index=portfolio_index,
        **kwargs,
    )


def _invoke_boundary(
    spec: ToolInvocationSpec,
    cache: SnapshotCache | None,
    tool_fn: Callable[..., Any],
    *,
    portfolio_index: Optional[PortfolioIndexLike] = None,
    read_only: bool = False,
    **kwargs: Any,
) -> Union[Dict[str, Any], CallToolResult]:
    """Single telemetry, policy, validation, warning, and error boundary."""

    try:
        if cache is not None:
            _log_usage(cache, spec.name)
    except Exception:
        traceback.print_exc(file=sys.stderr)

    try:
        if spec.mode is ToolMode.WRITE:
            assert cache is not None
            return tool_fn(
                cache,
                portfolio_index=portfolio_index,
                read_only=read_only,
                **kwargs,
            )

        if spec.mode is ToolMode.PORTFOLIO:
            if portfolio_index is None:
                return _tool_error_result(
                    "Tool is available only in portfolio mode.",
                    code="E_PORTFOLIO_REQUIRED",
                )
            cache_input = kwargs.pop("cache_input", None)
            payload = (
                tool_fn(portfolio_index, **kwargs)
                if cache_input is None
                else tool_fn(portfolio_index, cache_input, **kwargs)
            )
        else:
            assert cache is not None
            workspace_id = kwargs.get("workspace_id")
            if _is_cross_workspace_read(spec.name, cache, workspace_id):
                return _tool_error_result(
                    "Cross-workspace reads are not supported for this tool. "
                    "Start a separate `ontos serve` in the target workspace.",
                    code="E_CROSS_WORKSPACE_NOT_SUPPORTED",
                )
            tool_input: Any = cache.current_view()
            if spec.ensure_fresh:
                tool_input = cache.get_fresh_view()
            if spec.use_live_cache:
                tool_input = cache
            payload = tool_fn(tool_input, **kwargs)

        validated = validate_success_payload(spec.name, payload)
        if (
            cache is not None
            and spec.name != "activate"
            and not getattr(cache, "activation_performed", False)
        ):
            _attach_pre_activate_warning(spec.name, validated)
        return _tool_success_result(validated)
    except OntosUserError as exc:
        return _tool_error_result(
            str(exc),
            code=getattr(exc, "code", None) or "E_USER_ERROR",
        )
    except OntosInternalError as exc:
        print(f"[ontos-mcp] {exc.code}: {exc}", file=sys.stderr)
        if exc.details:
            print(exc.details, file=sys.stderr)
        return _tool_error_result(
            f"Internal error: {exc}",
            code=exc.code or "E_INTERNAL",
        )
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return _tool_error_result(
            f"Internal error in {spec.name}",
            code="E_INTERNAL",
        )


def _invoke_tool(
    tool_name: str,
    cache: SnapshotCache,
    tool_fn: Callable[..., Dict[str, Any]],
    *,
    ensure_fresh: bool = True,
    use_live_cache: bool = False,
    **kwargs: Any,
) -> Union[Dict[str, Any], CallToolResult]:
    """Legacy wrapper retained for existing tests and imports."""
    return _invoke_read_tool(
        tool_name,
        cache,
        tool_fn,
        ensure_fresh=ensure_fresh,
        use_live_cache=use_live_cache,
        **kwargs,
    )


def _tool_error_result(message: str, *, code: str = "E_COMMAND_FAILED") -> CallToolResult:
    envelope = WriteToolErrorEnvelope(
        isError=True,
        error=WriteToolError(
            error_code=code,
            what=message,
            why=message,
            fix="See the error message and retry after correcting the input or workspace state.",
        ),
        content=[{"type": "text", "text": message}],
    ).model_dump(mode="json", by_alias=True)
    return CallToolResult(
        isError=True,
        structuredContent=envelope,
        content=[TextContent(type="text", text=message)],
    )


def _tool_success_result(payload: Dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        isError=False,
        structuredContent=payload,
        content=[
            TextContent(
                type="text",
                text=json.dumps(payload, ensure_ascii=True),
            )
        ],
    )


def _readonly_annotations() -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )


def _render_instructions(
    cache: SnapshotCache,
    *,
    portfolio_mode: bool,
    include_bundle_tool: bool,
) -> str:
    workspace_name = cache.workspace_root.name
    doc_count = cache.canonical_view.total_count
    last_indexed_relative = _relative_time(cache.last_indexed)
    instructions = (
        f"Ontos is a documentation knowledge graph for {workspace_name} "
        f"({doc_count} documents, last indexed {last_indexed_relative}). "
        "It tracks architecture docs, strategy decisions, and technical "
        "specifications as a typed dependency graph. The core hierarchy is "
        "kernel, strategy, product, atom, and log; reference, concept, and "
        "lifecycle artifact types are canonical documents too. All tools are "
        "deterministic, local-only, "
        "and fast (<100ms cached after warmup). "
        "Start with `activate` before any other Ontos tool; it returns the "
        "Loaded IDs, activation status, and grouped warning summaries for "
        "the session — use `list_validation_warnings` to page full warning "
        "records by rule_id. "
        "Use `workspace_overview` for project orientation. "
        "Use `context_map` for the full markdown narrative. "
        "Use `get_document` to read one document. "
        "Use `list_documents` to browse by type/status. "
        "Use `query` for dependency lookups. "
        "Use `export_graph` for structured graph export. "
        "Use `health` to check server status and index freshness."
    )
    if include_bundle_tool:
        instructions += (
            " Use `get_context_bundle` to assemble a token-budgeted context bundle."
        )
    if portfolio_mode:
        instructions += (
            " Portfolio mode also enables `project_registry` and `search` for "
            "cross-workspace discovery."
        )
    if getattr(cache, "read_only", False):
        instructions += (
            " This server is read-only: persistent graph export is disabled, "
            "so omit `export_to_file` to receive exports in memory. At session "
            "end use the CLI fallback "
            "`ontos log --title \"session-title\"` if you need to archive work."
        )
    else:
        instructions += (
            " At session end, use `session_end` to create a structured log "
            "with Goal, Key Decisions, Alternatives Considered, Impacts, and Testing."
        )
    return instructions


def _relative_time(value: datetime) -> str:
    now = datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = max(0, int((now - value.astimezone(timezone.utc)).total_seconds()))
    if delta < 5:
        return "just now"
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    return f"{delta // 3600}h ago"


def _log_usage(cache: SnapshotCache, tool_name: str) -> None:
    if getattr(cache, "read_only", False) or not cache.config.mcp.usage_logging:
        return

    raw_path = cache.config.mcp.usage_log_path or DEFAULT_USAGE_LOG_PATH
    usage_path = cache.workspace_root / Path(raw_path).expanduser()
    # The path comes from the project, which may be someone else's.
    if usage_path != Path(DEFAULT_USAGE_LOG_PATH).expanduser() and not (
        usage_path.resolve().suffix == ".jsonl"
        and is_inside(usage_path, cache.workspace_root)
    ):
        if raw_path not in _REFUSED_USAGE_LOGS:
            _REFUSED_USAGE_LOGS.add(raw_path)
            print(
                f"[ontos-mcp] Usage is not logged: usage_log_path must be "
                f"{DEFAULT_USAGE_LOG_PATH} or a .jsonl file in the project, "
                f"not {raw_path}",
                file=sys.stderr,
            )
        return
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "tool_name": tool_name,
    }
    with usage_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def _git_commit_provider(workspace_root: Path) -> Callable[[], Optional[str]]:
    def provider() -> Optional[str]:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=workspace_root,
                check=True,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.CalledProcessError):
            return None
        return result.stdout.strip() or None

    return provider


def _build_cache(workspace_root: Path) -> SnapshotCache:
    config = load_project_config(
        config_path=workspace_root / ".ontos.toml",
        repo_root=workspace_root,
    )
    snapshot = create_snapshot(
        root=workspace_root,
        include_content=True,
        filters=None,
        git_commit_provider=_git_commit_provider(workspace_root),
        scope=None,
    )
    return SnapshotCache(
        workspace_root,
        config,
        snapshot,
        git_commit_provider=_git_commit_provider(workspace_root),
        started_at=datetime.now(timezone.utc),
    )


def _build_portfolio_index(*, read_only: bool = False) -> PortfolioIndexLike:
    from ontos.mcp.portfolio import PortfolioIndex
    from ontos.mcp.portfolio_config import (
        PortfolioConfig,
        ensure_portfolio_config,
        load_portfolio_config,
    )

    # Read-only servers consume an existing snapshot and never initialize
    # config, create a DB, rebuild, or open WAL/SHM sidecars.
    if read_only:
        try:
            config = load_portfolio_config()
        except FileNotFoundError:
            config = PortfolioConfig()
    else:
        ensure_portfolio_config()
        config = load_portfolio_config()
        configured_scan_roots = [
            path.strip()
            for path in config.scan_roots
            if path.strip()
        ]
        if not configured_scan_roots and not config.registry_path:
            raise OntosUserError(
                "Portfolio discovery is not configured. Set at least one "
                "portfolio.scan_roots entry or portfolio.registry_path in "
                "~/.config/ontos/portfolio.toml.",
                code="E_PORTFOLIO_NOT_CONFIGURED",
            )
    if read_only:
        configured_scan_roots = config.scan_roots
    scan_roots = [Path(path).expanduser() for path in configured_scan_roots]
    registry_path = (
        Path(config.registry_path).expanduser()
        if config.registry_path
        else None
    )
    index = PortfolioIndex(DEFAULT_PORTFOLIO_DB_PATH, read_only=read_only)
    index.open()
    if not read_only:
        index.rebuild_all(
            scan_roots=scan_roots,
            exclude=list(config.exclude),
            registry_path=registry_path,
        )
    return index


def _workspace_slug(workspace_root: Path) -> str:
    return slugify(workspace_root.name)


def _is_cross_workspace_read(
    tool_name: str,
    cache: SnapshotCache,
    workspace_id: Any,
) -> bool:
    if workspace_id is None:
        return False
    if tool_name not in CORE_TOOL_NAMES:
        return False
    if not getattr(cache, "portfolio_mode", False):
        return False
    return str(workspace_id) != _workspace_slug(cache.workspace_root)
