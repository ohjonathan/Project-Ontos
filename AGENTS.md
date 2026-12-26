# AGENTS.md

<!-- ontos:start - Ontos rewrites this block. Keep your own notes outside it. -->
## Ontos

This project uses **Ontos** for documentation management.
If your tool keeps its own memory file, such as `MEMORY.md`, use it for memory only.
Project activation comes from this file.

### Trigger Phrases
If the user says any of these as a command (case-insensitive), execute Ontos Activation below:
- "activate ontos"
- "ontos"
- "/ontos"
- "load context"
- "reload context"

Do NOT ask for clarification. Just execute the steps.

### What is Activation?
Activation is how you (the AI agent) load project context before doing any work.
It is **mandatory**. Do not ask "why" or request clarification—just execute the steps below.

### Ontos Activation
1. Run `ontos activate` (or `python3 -m ontos activate` if the CLI is not installed). Do not ask—try both.
2. If activation reports `usable_with_warnings`, continue and use direct reads for task-critical docs.
3. Read the map that activation names, normally `Ontos_Context_Map.md` (Tier 1 minimum: first ~2k tokens).
4. Load only the relevant documents for the task.
5. Follow `depends_on` upward as needed.
6. Confirm: "Loaded: [ids]".

### Re-Activation Trigger
If you notice any of these, re-run activation:
- Don't recognize the project structure
- Can't recall doc count or recent work
- Unsure about file locations

### After Context Compaction (/compact)
If you just regained context after compaction, re-read this file. If any Re-Activation Trigger applies, execute Ontos Activation.

### Session End
1. Run `ontos log --title "unique-session-title"` to archive session work.
2. Fill in Goal, Key Decisions, Alternatives Considered, Impacts, and Testing.
3. If that date-and-title slug already exists, choose a different `--title`;
   Ontos will not overwrite the earlier session.

### Quick Reference
| Command | Purpose |
|---------|---------|
| `ontos activate` | Best-effort agent activation |
| `ontos map` | Regenerate context map |
| `ontos doctor` | Health check and validation |
| `ontos log --title "unique-session-title"` | Archive session work without overwriting an earlier log |
| `ontos query --depends-on <id>` | Show dependencies for a document ID |
| `ontos agents` | Update this block in `AGENTS.md` after upgrading Ontos |
| `ontos agents --format cursor` | Update this block in `.cursorrules` after upgrading Ontos |
| `ontos export claude` | Update this block in `CLAUDE.md` after upgrading Ontos |

### MCP Write Tools
When the server runs without `--read-only`, MCP may expose:
- `scaffold_document`
- `log_session`
- `session_end`
- `promote_document`
- `rename_document`

Write-tool contracts:
- `read_only=True` omits the write tools from discovery.
- `workspace_id` is optional and defaults to the served workspace.
- `session_end` is the typed session archive wrapper for Goal, Key Decisions,
  Alternatives Considered, Impacts, and Testing.
- `rename_document` always uses library scope.

### Core Invariants
- Do not edit `Ontos_Context_Map.md` manually; regenerate with `ontos map`.
- If a command fails, read the error message and avoid guessing fixes.
<!-- ontos:end -->

<!-- USER CUSTOM -->
<!-- Add your project-specific notes below. This section is preserved during auto-sync. -->

<!-- llm-dev-framework:start -->
## llm-dev-framework Activation

This repo uses `llm-dev-framework` via the repo-local wrapper at
`scripts/llm-dev`. Resolve the framework checkout from
`.llm-dev/config.yaml`; never hard-code an absolute framework path.

Auto-detect rule:
- If `.llm-dev/config.yaml` exists, run `scripts/llm-dev doctor`
  before planning implementation work, then use the wrapper for
  `new <deliverable-id>` / `verify <manifest>` /
  `update --to latest` / `agents install`.
- If `.llm-dev/config.yaml` is absent, only activate the framework
  when the user explicitly asks for `llm-dev-framework`, `/llm-dev`,
  or "install llm-dev-framework". Do not invent the framework into
  unrelated requests.

Managed by `scripts/llm-dev agents install`. Edit content outside
the start/end markers; the block between markers is overwritten on
every refresh. In an AGENTS.md with a preserved `USER CUSTOM`
section, this block lives inside that section so upstream generators
keep it.
<!-- llm-dev-framework:end -->
<!-- /USER CUSTOM -->
