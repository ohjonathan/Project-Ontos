"""Ontos never runs a project's ``ontos_config.py``."""

import os
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]

CALL_EVERY_FORMER_IMPORT_SITE = """
from pathlib import Path
from ontos.commands.log import EndSessionOptions, create_session_log
from ontos.core.config import get_source
from ontos.core.context import SessionContext
from ontos.core.frontmatter import load_common_concepts
from ontos.core.paths import resolve_config

root = Path.cwd()
SessionContext.from_repo(root)
load_common_concepts()
get_source()
print(resolve_config("LOGS_DIR", "fallback"))
_, path = create_session_log(root, EndSessionOptions(topic="t"), {"branch": "main"})
print(path.parent.relative_to(root).as_posix())
"""


def test_project_config_code_is_never_run(tmp_path):
    planted = "from pathlib import Path\nPath('executed').touch()\nLOGS_DIR = 'elsewhere'\n"
    scripts = tmp_path / ".ontos" / "scripts"
    scripts.mkdir(parents=True)
    for folder in (tmp_path, scripts):
        for name in ("ontos_config.py", "ontos_config_defaults.py"):
            (folder / name).write_text(planted, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-c", CALL_EVERY_FORMER_IMPORT_SITE],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        # Both folders are importable, as they were for a v2 installation.
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                [str(PROJECT_ROOT), str(tmp_path), str(scripts)]
            ),
        },
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["fallback", "docs/logs"]
    assert not (tmp_path / "executed").exists()


def test_proposals_exports_ontos_version_constant():
    """ontos.core.proposals should export ONTOS_VERSION."""
    from ontos import __version__
    from ontos.core.proposals import ONTOS_VERSION

    assert ONTOS_VERSION == __version__
