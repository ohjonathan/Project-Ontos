from pathlib import Path

import pytest

from ontos.core.curation import generate_unique_ids
from ontos.core.schema import validate_document_id


@pytest.mark.parametrize(
    "paths, taken, expected",
    [
        (["docs/a.md", "docs/b.md"], [], ["a", "b"]),
        (["docs/api/index.md", "docs/guides/index.md"], [], ["api_index", "guides_index"]),
        (["docs/index.md", "index.md"], [], ["docs_index", "index"]),
        (["docs/api/index.md"], ["index"], ["api_index"]),
        (["docs/api/index.md"], ["index", "api_index"], ["docs_api_index"]),
        (["docs/a-b.md", "docs/a_b.md"], [], ["a_b", "a_b_2"]),
        (["index.md"], ["index", "index_2"], ["index_3"]),
        (["docs/v1.2/notes.md", "docs/v1.3/notes.md"], [], ["v12_notes", "v13_notes"]),
        (["docs/_draft.md", "docs/\u6f22\u5b57.md"], [], ["draft", "unnamed_doc"]),
    ],
)
def test_generate_unique_ids(paths, taken, expected):
    ids = generate_unique_ids([Path(path) for path in reversed(paths)], taken)

    assert [ids[Path(path)] for path in paths] == expected
    for doc_id in ids.values():
        validate_document_id(doc_id)
