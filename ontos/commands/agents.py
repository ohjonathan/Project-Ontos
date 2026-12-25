"""AGENTS.md and .cursorrules generation command."""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from ontos.core.instruction_artifacts import find_repo_root, generate_agents_files


@dataclass
class AgentsOptions:
    """Configuration for agents command."""

    output_path: Optional[Path] = None
    force: bool = False  # accepted and ignored
    format: str = "agents"  # agents|cursor
    all_formats: bool = False


def _run_agents_command(options: AgentsOptions) -> Tuple[int, str]:
    """Create AGENTS.md and/or .cursorrules, or update their Ontos block."""
    repo_root = find_repo_root()
    if repo_root is None:
        return 2, "Error: No repository found. Run from within a git repository or Ontos project."

    return generate_agents_files(
        repo_root=repo_root,
        output_path=options.output_path,
        format=options.format,
        all_formats=options.all_formats,
    )


def agents_command(options: AgentsOptions) -> int:
    """Generate AGENTS.md and/or .cursorrules files and return exit code."""
    exit_code, _ = _run_agents_command(options)
    return exit_code
