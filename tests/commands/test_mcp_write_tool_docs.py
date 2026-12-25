from __future__ import annotations

from pathlib import Path

from ontos.core.instruction_protocol import INSTRUCTION_BLOCK


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_manual_mentions_mcp_write_tools_and_contracts() -> None:
    content = (REPO_ROOT / "docs" / "reference" / "Ontos_Manual.md").read_text(encoding="utf-8")

    for token in (
        "scaffold_document",
        "log_session",
        "promote_document",
        "rename_document",
        "read_only",
        "workspace_id",
    ):
        assert token in content


def test_instruction_block_mentions_mcp_write_tools_and_contracts() -> None:
    content = INSTRUCTION_BLOCK

    for token in (
        "scaffold_document",
        "log_session",
        "promote_document",
        "rename_document",
        "read_only",
        "workspace_id",
    ):
        assert token in content
