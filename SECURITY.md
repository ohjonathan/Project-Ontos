# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 5.1.x   | :white_check_mark: |
| < 5.1   | :x:                |

Fixes go into the newest release only.

## Reporting a Vulnerability

If you discover a security vulnerability in Project Ontos, please report it responsibly:

1. **Do not** open a public issue
2. **Email** the maintainers directly or use GitHub's private vulnerability reporting
3. **Include** details about the vulnerability and steps to reproduce

### What to Include

- Description of the vulnerability
- Steps to reproduce
- Potential impact
- Suggested fix (if any)

### Response Timeline

- **Acknowledgment**: Within 48 hours
- **Initial assessment**: Within 7 days
- **Resolution**: Depends on severity and complexity

## Security Considerations

Project Ontos processes local markdown files via the `ontos` Python package. Key security considerations:

### File System Access

- The `ontos` CLI reads/writes within the project root and configured doc directories. An output path that you type yourself, such as `ontos map --output`, may be anywhere
- No network requests are made by any CLI command. The MCP server (`ontos serve`) uses stdio transport only — it does not open network sockets or listen on any port. Communication happens exclusively through stdin/stdout with the host IDE process
- Paths that come from project settings or links are checked against the project root. Ontos refuses to write outside it

### Code in the Project

- The `ontos` command does not load or run Python files from the project it reads. Versions before 5.1.0 ran `ontos_config.py`, or `.ontos/scripts/ontos_config.py`, if the project had one
- `python -m ontos` is different: Python looks in the current folder first, so it runs an `ontos.py` or `ontos/` it finds there. Use the installed `ontos` command in a repository you do not trust. Git hooks that an earlier version installed fall back to `python -m ontos` when `ontos` is not on your `PATH`; `ontos init --force` renews them
- A project can contain settings, links and a journal of an interrupted rename. Ontos does not follow these to write outside the project or into `.git`, and refuses a rename journal that Git tracks. If `.git` itself is a link, Ontos works with the repository it leads to, as Git does. Usage logging, if the project turns it on, goes to `~/.config/ontos/usage.jsonl` or to a `.jsonl` file inside the project

### YAML Parsing

- Uses PyYAML's `safe_load()` exclusively to prevent code execution
- Malformed YAML is handled gracefully with structured error reporting

### MCP Server (`ontos serve`)

- **Stdio transport only** — No TCP/HTTP listeners are opened
- **Read/write mode is explicit** — `ontos serve --read-only` omits write tools. Without `--read-only`, the MCP server exposes write tools for `scaffold_document`, `log_session`, `session_end`, `promote_document`, and `rename_document`
- **Read tools** — Read-only tools never modify workspace files, except `export_graph` with `export_to_file`, which creates a new `.json` file inside the workspace and never overwrites one
- **Path validation** — All path parameters are validated to resolve within the workspace root. Path traversal outside the repo is rejected (`E_PATH_OUTSIDE_WORKSPACE`)
- **Single workspace** — Each server instance is bound to one workspace at startup, and writes only there. With `--portfolio`, `project_registry`, `search` and `get_context_bundle` can also read the other projects in the portfolio index
- **Usage logging** — When `[mcp] usage_logging = true` in `.ontos.toml`, tool invocations are logged to `~/.config/ontos/usage.jsonl` or to a `.jsonl` file inside the project. No document content is logged
- **Optional dependency surface** — MCP mode adds the `mcp` and `pydantic` packages. These are not installed with the base package

### Best Practices for Users

1. **Don't run ontos on untrusted repositories** — Only use Ontos on your own projects
2. **Review generated files** — Always review `Ontos_Context_Map.md` and `AGENTS.md` before committing
3. **Keep dependencies updated** — Run `pip install --upgrade ontos`
4. **Scan for secrets before releases** — Run `gitleaks detect` and `trufflehog git file://. --no-update`

## Scope

This security policy applies to:

- The `ontos` Python package (`ontos/` directory)
  - `ontos/io/yaml.py` — YAML parsing surface
  - `ontos/io/scan_scope.py` — File system scan-scope selection and discovery boundaries
  - `ontos/cli.py` — CLI entry point and argument handling
- The `ontos` CLI entry point (`ontos <command>`)
- The `ontos/mcp/` package:
  - `ontos/mcp/server.py` — MCP server bootstrap and tool registration
  - `ontos/mcp/tools.py` — MCP read-tool implementations
  - `ontos/mcp/writes.py` and `ontos/mcp/rename_tool.py` — MCP write-tool implementations
  - `ontos/mcp/cache.py` — In-memory snapshot cache with file-mtime invalidation
  - `ontos/mcp/schemas.py` — Pydantic schemas for structured output validation
- Generated files: `Ontos_Context_Map.md`, `AGENTS.md`, `.cursorrules`

Third-party dependencies (PyYAML) have their own security policies.
