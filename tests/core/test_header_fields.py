"""Adding Ontos fields to a header must not change anything else in the file."""

import pytest

from ontos.core.frontmatter_edit import add_header_fields, read_header

FIELDS = {"id": "guide", "type": "atom", "status": "scaffold"}


@pytest.mark.parametrize(
    "document, expected",
    [
        (
            "---\ntitle: Guide  # shown in the menu\ntags:\n  - a\n---\n\n# Guide\n",
            "---\ntitle: Guide  # shown in the menu\ntags:\n  - a\n"
            "id: guide\ntype: atom\nstatus: scaffold\n---\n\n# Guide\n",
        ),
        (
            "---\nid: mine\nstatus: active\n---\nText\n",
            "---\nid: mine\nstatus: active\ntype: atom\n---\nText\n",
        ),
        (
            "\ufeff\n---\r\ntitle: Guide\r\n---\r\nText\r\n",
            "\ufeff\n---\r\ntitle: Guide\r\nid: guide\r\ntype: atom\r\n"
            "status: scaffold\r\n---\r\nText\r\n",
        ),
        (
            "\ufeff# Guide\r\n",
            "\ufeff---\r\nid: guide\r\ntype: atom\r\nstatus: scaffold\r\n---\r\n"
            "\r\n# Guide\r\n",
        ),
    ],
    ids=["other fields", "own values win", "bom and crlf", "no header"],
)
def test_add_header_fields(document, expected):
    result = add_header_fields(document, FIELDS)

    assert result == expected
    assert set(FIELDS) <= set(read_header(result))
    assert add_header_fields(result, FIELDS) == result


def test_a_broken_header_is_refused():
    with pytest.raises(ValueError):
        add_header_fields("---\ntitle: Setup: part 2\n---\n", FIELDS)


@pytest.mark.parametrize(
    "header",
    [
        '{\n  "title": "J"\n}\n',
        '{"title": "J", "tags": ["web"]}\n',
        '{ "title": "J",\n  "tags": ["web"] }\n',
    ],
)
def test_a_json_header_is_left_alone(header):
    with pytest.raises(ValueError, match="not YAML"):
        add_header_fields(f"{header}\nBody.\n", {"id": "post"})


@pytest.mark.parametrize("text", ["{% include x %}\nBody.\n", "{{< x >}}\n", "{\n  just text\n}\n"])
def test_a_page_that_starts_with_a_brace_gets_a_header(text):
    assert add_header_fields(text, {"id": "post"}).endswith(text)
