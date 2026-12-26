---
id: log_20261225_v5-1-0-file-safety-release
type: log
status: active
event_type: fix
concepts: [hardening, command-safety, agents, release]
source: cli
branch: claude/v5.0.3-4-review-fixes
created: '2026-12-25'
---

# v5.1.0: never damage a user's file

## Goal

Bring the project back after five quiet months: find out where it stands, decide
what to cut, and first fix what can hurt someone who tries it.

## Key Decisions

- **Ontos stays a public tool for others.** Work on it is judged by what a new
  user meets in the first hour.
- **Fix first, then delete.** The bugs that cost users their text were small
  mistakes in short code, so removing features would not have fixed them. v5.1.0
  only repairs. v6.0.0 makes one clean break and removes portfolio mode,
  retrofit, env, the migrate commands and the MCP installer.
- **Instruction files belong to the user.** Ontos writes inside one marked block
  in `AGENTS.md` and `CLAUDE.md` and nowhere else.
- **When Ontos cannot tell who changed a file, it leaves the file alone** and
  says what to check. Recovery used to guess, and guessed wrong.
- **The release is 5.1.0, not 5.0.3 as first planned.** `ontos maintain` now needs
  `--apply` and some IDs change, which is more than a patch release should do. The
  branch names still say 5.0.3.
- **One independent adversarial review per release** replaces the llm-dev
  framework. Each accepted finding is closed by a test that fails without the fix.

## Alternatives Considered

- **Merging #182 as it was.** Its bug fixes are in. The configurable alias
  tables are not: they add settings without a known need.
- **Deprecating features before removing them.** Rejected: it means maintaining
  the old code for another release, with no visible outside users.
- **Rewriting the safe-write code.** Rejected: it looks heavy, but it protects
  documents. Only the cases that lost files were changed.
- **Closing the last gap in replacing a file** (it exists for a moment only under
  a hidden name). Left for v6, because it changes the core of every write.

## Impacts

- `ontos maintain` needs `--apply` to change documents, logs and instruction files.
- `ontos init` exits 3 if Git takes its hooks from a folder of the user's own.
- `ontos_config.py` is never run; `logs_dir` in `.ontos.toml` replaces it.
- Files that share a name now get different IDs.
- The old planning and review documents leave main in the next phase, before v6.
  Tags named `archive/...` keep them.

## Testing

- The full test suite, the golden files, and the suite without MCP on Python 3.9.
- Real packages of 5.0.2 and of this release, then still numbered 5.0.3, on the
  same messy repository: 5.0.2 lost the hand-written `AGENTS.md` text and ran the
  project's own code, this release did neither.
- Interrupting commands with real signals at random moments, with edits made
  meanwhile. One edit in about 300 rapid series was still lost, in the gap of
  about 0.1 ms between checking a file and putting it back.
