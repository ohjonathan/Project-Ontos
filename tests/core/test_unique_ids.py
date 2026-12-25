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
        (["docs/api/index.md", "docs/api_index.md", "index.md"], [], ["docs_api_index", "api_index", "index"]),
        (["docs/v1.2/notes.md", "docs/v1.3/notes.md"], [], ["v12_notes", "v13_notes"]),
        (["docs/_draft.md", "docs/\u6f22\u5b57.md"], [], ["draft", "unnamed_doc"]),
    ],
)
def test_generate_unique_ids(paths, taken, expected):
    ids = generate_unique_ids([Path(path) for path in reversed(paths)], taken)

    assert [ids[Path(path)] for path in paths] == expected
    for doc_id in ids.values():
        validate_document_id(doc_id)


@pytest.mark.parametrize(
    "paths, taken, prefix",
    [
        (["docs/a-b.md", "docs/a_b.md"], [], "a_b_"),
        (["index.md"], ["index"], "index_"),
        (["docs/\u6f22/index.md", "docs/\u5b57/index.md"], ["docs_index"], "index_"),
        (["docs/\u6f22.md", "docs/\u5b57.md"], [], "unnamed_doc_"),
    ],
)
def test_files_that_folders_cannot_tell_apart_get_a_stable_code(paths, taken, prefix):
    paths = [Path(path) for path in paths]
    ids = generate_unique_ids(paths, taken)

    assert len(set(ids.values())) == len(paths)
    for path, doc_id in ids.items():
        assert doc_id.startswith(prefix)
        validate_document_id(doc_id)
        # The code comes from the path alone, so another file cannot change it.
        more = generate_unique_ids([*paths, path.with_name("other.md")], taken)
        assert more[path] == doc_id


def test_both_unicode_spellings_of_a_path_give_the_same_id():
    composed, decomposed = Path("caf\u00e9/a.md"), Path("cafe\u0301/a.md")
    assert (
        generate_unique_ids([composed], ["a", "caf_a", "cafe_a"])[composed]
        == generate_unique_ids([decomposed], ["a", "caf_a", "cafe_a"])[decomposed]
    )


def test_many_files_with_one_name_are_fast():
    paths = [Path(f"docs/\u6f22/{'-' * n}.md") for n in range(1, 3000)]
    assert len(set(generate_unique_ids(paths).values())) == len(paths)
