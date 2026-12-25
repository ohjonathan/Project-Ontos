import re
from pathlib import Path

import ontos


def test_source_and_packaging_versions_match() -> None:
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    declared = re.search(
        r'^version = "(.+)"$', pyproject.read_text(encoding="utf-8"), re.MULTILINE
    )
    assert declared is not None
    assert declared.group(1) == ontos.__version__
