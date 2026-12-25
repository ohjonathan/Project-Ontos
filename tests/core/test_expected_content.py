"""A command that rewrites a document must not overwrite a newer edit."""

import ast
from pathlib import Path

import ontos

PACKAGE = Path(ontos.__file__).parent


def test_every_rewrite_says_what_it_expects_to_replace():
    missing = [
        f"{path.relative_to(PACKAGE).as_posix()}:{node.lineno}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "buffer_write"
        and "expected" not in {keyword.arg for keyword in node.keywords}
    ]

    # `ontos stub` only creates new files.
    assert [entry.split(":")[0] for entry in missing] == ["commands/stub.py"]
