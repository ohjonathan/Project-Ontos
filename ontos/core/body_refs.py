"""Zone-aware body reference scanning shared by link-check and rename."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple


class ZoneType(str, Enum):
    """Body text zones."""

    NORMAL_TEXT = "normal_text"
    INLINE_CODE = "inline_code"
    CODE_FENCE = "code_fence"


class MatchType(str, Enum):
    """Supported body reference match channels."""

    MARKDOWN_LINK_TARGET = "markdown_link_target"
    BARE_ID_TOKEN = "bare_id_token"


@dataclass(frozen=True)
class BodyReferenceMatch:
    """One reference match found in body text."""

    path: Path
    line: int
    col_start: int
    col_end: int
    zone: ZoneType
    match_type: MatchType
    raw_match: str
    normalized_id: str
    line_text: str
    context_before: str
    context_after: str
    rewritable: bool
    skip_reason: Optional[str] = None
    abs_start: int = 0
    abs_end: int = 0


@dataclass(frozen=True)
class BodyReferenceScan:
    """Aggregate body reference scan output."""

    matches: List[BodyReferenceMatch]
    scanned_lines: int


_TOKEN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")

# False-positive filters for generic (no known_ids) scanning mode.
_VERSION_RE = re.compile(r"^v?\d+(\.\d+)+[a-z]?$", re.IGNORECASE)
_BARE_NUMBER_RE = re.compile(r"^\d{1,3}$")
_FILE_EXTENSION_RE = re.compile(
    r"\.(md|py|toml|yaml|yml|json|js|ts|tsx|jsx|css|html|txt|cfg|ini|sh|bash|rs|go|rb)$",
    re.IGNORECASE,
)
_KNOWN_FIELD_NAMES = frozenset({
    "depends_on", "status", "type", "id", "curation_level", "ontos_schema",
    "describes", "describes_verified", "pending_curation", "update_policy",
    "aliases", "scope", "rejected_reason", "rejected_date",
})
_SHORT_LABEL_RE = re.compile(r"^[A-Z]{1,2}-?[A-Z]?\d{1,2}$")
_ALL_CAPS_RE = re.compile(r"^[A-Z][A-Z_]+[A-Z]$")
_VERSION_WILDCARD_RE = re.compile(r"^v?\d+(\.\d+)*\.x$", re.IGNORECASE)
_REFERENCE_DEF_RE = re.compile(r"^\s*\[[^\]]+\]:")
_REFERENCE_STYLE_RE = re.compile(r"\[[^\]]+\]\[[^\]]+\]")
_WIKILINK_RE = re.compile(r"\[\[[^\]]+\]\]")
_HTML_OR_AUTOLINK_RE = re.compile(r"<[^>]+>")
_HARD_BOUNDARY = {" ", "\t", "\n", "[", "]", "(", ")", "`", ","}
_TRAILING_PUNCT_BOUNDARY = {".", ":", ";", "!", "?", "|", "\"", "'", ">"}


@dataclass(frozen=True)
class _MarkdownTarget:
    normalized_id: str
    raw_target: str
    full_start: int
    full_end: int
    target_start: int
    target_end: int


def is_leading_boundary(ch: Optional[str]) -> bool:
    """Return true when a character is a valid leading token boundary."""

    return ch is None or ch in _HARD_BOUNDARY


def is_trailing_boundary(curr: Optional[str], next_ch: Optional[str]) -> bool:
    """Return true when chars form a valid trailing token boundary."""

    if curr is None:
        return True
    if curr in _HARD_BOUNDARY:
        return True
    if curr in _TRAILING_PUNCT_BOUNDARY:
        return next_ch is None or next_ch.isspace() or next_ch in _HARD_BOUNDARY
    return False


def scan_body_references(
    path: Path,
    body: str,
    *,
    context_lines: int = 1,
    rename_target: Optional[str] = None,
    known_ids: Optional[set[str]] = None,
    include_skipped: bool = True,
    include_generic_bare_id_token: bool = True,
) -> BodyReferenceScan:
    """Scan markdown body for reference matches.

    Modes:
    - rename mode: `rename_target` is provided and only exact target matches are emitted.
    - link-check mode: `rename_target` is omitted and all candidate references are emitted.
      If `known_ids` is set, candidates are limited to that known set.

    (#117) Generic-mode prose-token matching (the heuristic that flagged
    11,163 false positives on a 163-doc workspace) is now opt-in via
    `include_generic_bare_id_token`. When False AND `known_ids` is None
    AND `rename_target` is None, BARE_ID_TOKEN matches require an explicit
    `[[id]]` wikilink sigil. Markdown link target detection is unchanged.
    Known-ID and rename modes are unchanged. Default True preserves
    back-compat for existing callers.
    """

    lines = body.splitlines(keepends=True)
    if not lines:
        lines = [""]

    # (#135) Sorting the known-id set used to happen per text segment —
    # O(lines * ids log ids) across a corpus. Hoist it to once per scan.
    ordered_known_ids = (
        _order_known_ids(known_ids)
        if known_ids is not None and rename_target is None
        else None
    )

    line_texts = [_strip_line_ending(line) for line in lines]
    line_offsets: List[int] = []
    cursor = 0
    for line in lines:
        line_offsets.append(cursor)
        cursor += len(line)

    matches: List[BodyReferenceMatch] = []
    in_fence = False
    fence_marker = ""
    fence_len = 0

    for index, line_text in enumerate(line_texts):
        line_no = index + 1
        line_abs_start = line_offsets[index]
        context_before, context_after = _build_context(line_texts, index, context_lines)
        line_is_reference_definition = _is_reference_definition_line(line_text)

        fence = _detect_fence_opener(line_text)
        if in_fence:
            if rename_target and include_skipped:
                matches.extend(
                    _scan_skipped_zone_for_target(
                        path=path,
                        segment_text=line_text,
                        segment_abs_start=line_abs_start,
                        line_no=line_no,
                        line_text=line_text,
                        context_before=context_before,
                        context_after=context_after,
                        zone=ZoneType.CODE_FENCE,
                        rename_target=rename_target,
                    )
                )
            if _is_fence_closer(line_text, fence_marker, fence_len):
                in_fence = False
                fence_marker = ""
                fence_len = 0
            continue

        if fence is not None:
            marker, marker_len = fence
            in_fence = True
            fence_marker = marker
            fence_len = marker_len

            if rename_target and include_skipped:
                matches.extend(
                    _scan_skipped_zone_for_target(
                        path=path,
                        segment_text=line_text,
                        segment_abs_start=line_abs_start,
                        line_no=line_no,
                        line_text=line_text,
                        context_before=context_before,
                        context_after=context_after,
                        zone=ZoneType.CODE_FENCE,
                        rename_target=rename_target,
                    )
                )
            continue

        for zone, seg_start, seg_end in _split_inline_code_segments(line_text):
            segment_text = line_text[seg_start:seg_end]
            segment_abs_start = line_abs_start + seg_start
            if zone == ZoneType.INLINE_CODE:
                if rename_target and include_skipped:
                    matches.extend(
                        _scan_skipped_zone_for_target(
                            path=path,
                            segment_text=segment_text,
                            segment_abs_start=segment_abs_start,
                            line_no=line_no,
                            line_text=line_text,
                            context_before=context_before,
                            context_after=context_after,
                            zone=ZoneType.INLINE_CODE,
                            rename_target=rename_target,
                        )
                    )
                continue

            matches.extend(
                _scan_normal_text_segment(
                    path=path,
                    segment_text=segment_text,
                    segment_abs_start=segment_abs_start,
                    line_no=line_no,
                    line_text=line_text,
                    context_before=context_before,
                    context_after=context_after,
                    rename_target=rename_target,
                    known_ids=known_ids,
                    line_is_reference_definition=line_is_reference_definition,
                    include_generic_bare_id_token=include_generic_bare_id_token,
                    ordered_known_ids=ordered_known_ids,
                )
            )

    return BodyReferenceScan(
        matches=sorted(matches, key=lambda match: (match.abs_start, match.abs_end)),
        scanned_lines=len(line_texts),
    )


def _strip_line_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith("\n") or line.endswith("\r"):
        return line[:-1]
    return line


def _build_context(line_texts: Sequence[str], line_index: int, context_lines: int) -> Tuple[str, str]:
    before_start = max(0, line_index - context_lines)
    before = "\n".join(line_texts[before_start:line_index])

    after_end = min(len(line_texts), line_index + 1 + context_lines)
    after = "\n".join(line_texts[line_index + 1:after_end])
    return before, after


_LIST_ITEM_RE = re.compile(r"[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)+")


def find_code_blocks(text: str) -> Tuple[List[Tuple[int, int]], Optional[int]]:
    """Return the spans of all fenced code blocks, and where an open one starts.

    A code block in a list item ends with that item, so it is never open.
    """
    blocks: List[Tuple[int, int]] = []
    opened = None
    in_item = False
    offset = 0
    for line in text.split("\n"):
        start = offset
        offset += len(line) + 1
        line = line.rstrip()
        if not line:
            continue
        indented = line[0] in " \t"
        if opened and opened[3] and not indented:
            opened = None
        if opened:
            closer = line.lstrip() if opened[3] else line
            if _is_fence_closer(closer, opened[1], opened[2]):
                blocks.append((opened[0], offset))
                opened = None
            continue
        item = _LIST_ITEM_RE.match(line)
        in_item = bool(item) or (in_item and indented)
        if item:
            line = line[item.end():]
        fence = _detect_fence_opener(line.lstrip() if in_item else line)
        if fence:
            opened = (start, *fence, in_item)
    return blocks, opened[0] if opened and not opened[3] else None


def _detect_fence_opener(line_text: str) -> Optional[Tuple[str, int]]:
    # CommonMark fenced blocks may be indented by at most three spaces.  A
    # tab or four-space indent belongs to an indented-code/prose context.
    indent = len(line_text) - len(line_text.lstrip(" "))
    if indent > 3:
        return None
    stripped = line_text[indent:]
    if len(stripped) < 3:
        return None
    marker = stripped[0]
    if marker not in {"`", "~"}:
        return None
    run_len = _count_run(stripped, 0, marker)
    if run_len < 3:
        return None
    # A marker later on the same line makes this an inline code span, not an
    # opening fence.  Without this guard, ```code``` swallowed the remainder
    # of the document from link diagnostics.
    if marker in stripped[run_len:]:
        return None
    return marker, run_len


def _is_fence_closer(line_text: str, marker: str, min_len: int) -> bool:
    indent = len(line_text) - len(line_text.lstrip(" "))
    if indent > 3:
        return False
    stripped = line_text[indent:]
    if not stripped.startswith(marker):
        return False
    run_len = _count_run(stripped, 0, marker)
    if run_len < min_len:
        return False
    # Closing fences contain only the marker run and optional whitespace.
    # An info string such as ```python is another opener/content line, not a
    # closer for the active fence.
    return stripped[run_len:].strip() == ""


def _split_inline_code_segments(line_text: str) -> List[Tuple[ZoneType, int, int]]:
    if not line_text:
        return [(ZoneType.NORMAL_TEXT, 0, 0)]

    segments: List[Tuple[ZoneType, int, int]] = []
    cursor = 0
    while cursor < len(line_text):
        opener = _find_next_unescaped_backtick_run(line_text, cursor)
        if opener is None:
            segments.append((ZoneType.NORMAL_TEXT, cursor, len(line_text)))
            break

        opener_start, run_len = opener
        closer_start = _find_matching_backtick_run(line_text, opener_start + run_len, run_len)
        if closer_start is None:
            segments.append((ZoneType.NORMAL_TEXT, cursor, len(line_text)))
            break

        if opener_start > cursor:
            segments.append((ZoneType.NORMAL_TEXT, cursor, opener_start))
        segments.append((ZoneType.INLINE_CODE, opener_start, closer_start + run_len))
        cursor = closer_start + run_len

    if not segments:
        segments.append((ZoneType.NORMAL_TEXT, 0, len(line_text)))

    return segments


def _find_next_unescaped_backtick_run(text: str, start: int) -> Optional[Tuple[int, int]]:
    idx = start
    while idx < len(text):
        if text[idx] == "`" and not _is_escaped(text, idx):
            return idx, _count_run(text, idx, "`")
        idx += 1
    return None


def _find_matching_backtick_run(text: str, start: int, run_len: int) -> Optional[int]:
    idx = start
    while idx < len(text):
        if text[idx] == "`" and not _is_escaped(text, idx):
            candidate_len = _count_run(text, idx, "`")
            if candidate_len == run_len:
                return idx
            idx += candidate_len
            continue
        idx += 1
    return None


def _is_escaped(text: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _scan_skipped_zone_for_target(
    *,
    path: Path,
    segment_text: str,
    segment_abs_start: int,
    line_no: int,
    line_text: str,
    context_before: str,
    context_after: str,
    zone: ZoneType,
    rename_target: str,
) -> List[BodyReferenceMatch]:
    matches: List[BodyReferenceMatch] = []
    for start, end in _iter_exact_id_matches(segment_text, rename_target):
        matches.append(
            BodyReferenceMatch(
                path=path,
                line=line_no,
                col_start=start + 1,
                col_end=end,
                zone=zone,
                match_type=MatchType.BARE_ID_TOKEN,
                raw_match=segment_text[start:end],
                normalized_id=rename_target,
                line_text=line_text,
                context_before=context_before,
                context_after=context_after,
                rewritable=False,
                skip_reason=f"zone is {zone.value}",
                abs_start=segment_abs_start + start,
                abs_end=segment_abs_start + end,
            )
        )
    return matches


def _scan_normal_text_segment(
    *,
    path: Path,
    segment_text: str,
    segment_abs_start: int,
    line_no: int,
    line_text: str,
    context_before: str,
    context_after: str,
    rename_target: Optional[str],
    known_ids: Optional[set[str]],
    line_is_reference_definition: bool,
    include_generic_bare_id_token: bool = True,
    ordered_known_ids: Optional[List[str]] = None,
) -> List[BodyReferenceMatch]:
    if line_is_reference_definition:
        return []

    matches: List[BodyReferenceMatch] = []
    link_targets = _find_markdown_link_targets(segment_text)
    occupied = [(item.full_start, item.full_end) for item in link_targets]
    # (#117) Wikilink spans `[[…]]` are no longer treated as unsupported —
    # they're now the canonical opt-in source for generic-mode bare-id-token
    # matches when callers disable the prose heuristic.
    occupied.extend(_find_unsupported_spans(segment_text, include_wikilinks=False))
    wikilink_spans = [match.span() for match in _WIKILINK_RE.finditer(segment_text)]
    wikilink_target_ranges = {
        (start, end)
        for start, end, _ in _iter_wikilink_id_candidates(segment_text)
    }

    for link_target in link_targets:
        if rename_target is not None and link_target.normalized_id != rename_target:
            continue
        if rename_target is None and known_ids is not None and link_target.normalized_id not in known_ids:
            continue
        matches.append(
            BodyReferenceMatch(
                path=path,
                line=line_no,
                col_start=link_target.target_start + 1,
                col_end=link_target.target_end,
                zone=ZoneType.NORMAL_TEXT,
                match_type=MatchType.MARKDOWN_LINK_TARGET,
                raw_match=link_target.raw_target,
                normalized_id=link_target.normalized_id,
                line_text=line_text,
                context_before=context_before,
                context_after=context_after,
                rewritable=True,
                abs_start=segment_abs_start + link_target.target_start,
                abs_end=segment_abs_start + link_target.target_end,
            )
        )

    bare_candidates: Iterable[Tuple[int, int, str]]
    if rename_target is not None:
        bare_candidates = _iter_target_id_candidates(segment_text, rename_target)
    elif known_ids is not None:
        bare_candidates = _iter_known_reference_candidates(
            segment_text, ordered_known_ids or _order_known_ids(known_ids)
        )
    elif include_generic_bare_id_token:
        bare_candidates = _iter_generic_id_candidates(segment_text)
    else:
        # (#117) Generic prose-token heuristic disabled — fall back to
        # explicit `[[id]]` wikilink sigils only. Suppresses the 11k-class
        # false positives the prose scanner produced on natural text.
        bare_candidates = _iter_wikilink_id_candidates(segment_text)

    for start, end, normalized_id in bare_candidates:
        if _overlaps_any(start, end, occupied):
            continue
        if (
            _overlaps_any(start, end, wikilink_spans)
            and (start, end) not in wikilink_target_ranges
        ):
            # Alias/heading text is display/navigation metadata, not another
            # document target.  Never diagnose or rewrite identifiers that
            # merely appear there.
            continue
        matches.append(
            BodyReferenceMatch(
                path=path,
                line=line_no,
                col_start=start + 1,
                col_end=end,
                zone=ZoneType.NORMAL_TEXT,
                match_type=MatchType.BARE_ID_TOKEN,
                raw_match=segment_text[start:end],
                normalized_id=normalized_id,
                line_text=line_text,
                context_before=context_before,
                context_after=context_after,
                rewritable=True,
                abs_start=segment_abs_start + start,
                abs_end=segment_abs_start + end,
            )
        )

    return matches


def _find_markdown_link_targets(segment_text: str) -> List[_MarkdownTarget]:
    matches: List[_MarkdownTarget] = []
    cursor = 0
    while cursor < len(segment_text):
        if segment_text[cursor] != "[" or _is_escaped(segment_text, cursor):
            cursor += 1
            continue

        label_end = _find_matching_bracket(segment_text, cursor)
        if label_end is None:
            cursor += 1
            continue
        if label_end + 1 >= len(segment_text) or segment_text[label_end + 1] != "(":
            cursor = label_end + 1
            continue

        parsed = _parse_link_payload(segment_text, label_end + 2)
        if parsed is None:
            cursor = label_end + 1
            continue

        raw_target, normalized_id, rel_target_start, rel_target_end, payload_end = parsed
        matches.append(
            _MarkdownTarget(
                normalized_id=normalized_id,
                raw_target=raw_target,
                full_start=cursor,
                full_end=payload_end + 1,
                target_start=rel_target_start,
                target_end=rel_target_end,
            )
        )
        cursor = payload_end + 1

    return matches


def _find_matching_bracket(text: str, start: int) -> Optional[int]:
    depth = 1
    cursor = start + 1
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return cursor
        cursor += 1
    return None


def _parse_link_payload(
    text: str,
    payload_start: int,
) -> Optional[Tuple[str, str, int, int, int]]:
    depth = 1
    cursor = payload_start
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                payload_end = cursor
                break
        cursor += 1
    else:
        return None

    payload = text[payload_start:payload_end]
    target = _extract_target_from_payload(payload)
    if target is None:
        return None
    target_raw, target_rel_start, target_rel_end = target
    normalized = _normalize_markdown_target(target_raw)
    if normalized is None:
        return None

    return (
        target_raw,
        normalized,
        payload_start + target_rel_start,
        payload_start + target_rel_end,
        payload_end,
    )


def _extract_target_from_payload(payload: str) -> Optional[Tuple[str, int, int]]:
    cursor = 0
    while cursor < len(payload) and payload[cursor].isspace():
        cursor += 1
    if cursor >= len(payload):
        return None

    if payload[cursor] == "<":
        target_start = cursor
        cursor += 1
        while cursor < len(payload):
            if payload[cursor] == ">" and not _is_escaped(payload, cursor):
                target_end = cursor + 1
                break
            cursor += 1
        else:
            return None
    else:
        target_start = cursor
        nested = 0
        while cursor < len(payload):
            char = payload[cursor]
            if char == "\\":
                cursor += 2
                continue
            if char == "(":
                nested += 1
            elif char == ")" and nested > 0:
                nested -= 1
            elif char.isspace() and nested == 0:
                break
            cursor += 1
        target_end = cursor

    raw_target = payload[target_start:target_end].strip()
    if not raw_target:
        return None

    remainder = payload[target_end:]
    if remainder.strip() and not _is_supported_optional_title(remainder):
        return None

    return raw_target, target_start, target_end


def _is_supported_optional_title(remainder: str) -> bool:
    stripped = remainder.strip()
    if not stripped:
        return True
    if stripped[0] not in {"\"", "'"}:
        return False
    quote = stripped[0]
    cursor = 1
    while cursor < len(stripped):
        if stripped[cursor] == "\\":
            cursor += 2
            continue
        if stripped[cursor] == quote:
            tail = stripped[cursor + 1:].strip()
            return tail == ""
        cursor += 1
    return False


def _normalize_markdown_target(raw_target: str) -> Optional[str]:
    target = raw_target.strip()
    if target.startswith("<") and target.endswith(">") and len(target) >= 2:
        target = target[1:-1].strip()
    if not target:
        return None
    if target.startswith("#"):
        return None
    if _SCHEME_RE.match(target):
        return None
    if target.startswith("/") or _WINDOWS_ABS_RE.match(target):
        return None

    target = target.split("#", 1)[0].strip()
    if not target:
        return None
    if "/" in target or "\\" in target:
        target = target.replace("\\", "/").rsplit("/", 1)[-1]
    if target.lower().endswith(".md"):
        target = target[:-3]
    target = target.strip()
    return target or None


def _iter_exact_id_matches(text: str, target: str) -> Iterable[Tuple[int, int]]:
    escaped = re.escape(target)
    for found in re.finditer(escaped, text):
        start, end = found.span()
        prev_ch = text[start - 1] if start > 0 else None
        curr_ch = text[end] if end < len(text) else None
        next_ch = text[end + 1] if end + 1 < len(text) else None
        if is_leading_boundary(prev_ch) and is_trailing_boundary(curr_ch, next_ch):
            yield start, end


def _order_known_ids(known_ids: set[str]) -> List[str]:
    return sorted(known_ids, key=lambda item: (-len(item), item))


def _iter_known_id_candidates(text: str, ids: Sequence[str]) -> Iterable[Tuple[int, int, str]]:
    for doc_id in ids:
        # (#135) C-speed substring gate before the regex: finditer matches
        # iff the literal occurs, so skipping absent ids is lossless and
        # avoids an escape+finditer per (segment, id) pair.
        if doc_id not in text:
            continue
        for start, end in _iter_exact_id_matches(text, doc_id):
            yield start, end, doc_id


def _iter_target_id_candidates(
    text: str,
    target: str,
) -> Iterable[Tuple[int, int, str]]:
    """Yield exact prose/Markdown and wikilink-target matches for rename."""

    seen: set[Tuple[int, int]] = set()
    for start, end in _iter_exact_id_matches(text, target):
        seen.add((start, end))
        yield start, end, target
    for start, end, normalized_id in _iter_wikilink_id_candidates(text):
        if normalized_id == target and (start, end) not in seen:
            seen.add((start, end))
            yield start, end, normalized_id


def _iter_known_reference_candidates(
    text: str,
    ids: Sequence[str],
) -> Iterable[Tuple[int, int, str]]:
    """Yield known IDs, including aliased and heading-qualified wikilinks."""

    known = set(ids)
    seen: set[Tuple[int, int]] = set()
    for start, end, normalized_id in _iter_known_id_candidates(text, ids):
        seen.add((start, end))
        yield start, end, normalized_id
    for start, end, normalized_id in _iter_wikilink_id_candidates(text):
        if normalized_id in known and (start, end) not in seen:
            seen.add((start, end))
            yield start, end, normalized_id


def _iter_generic_id_candidates(text: str) -> Iterable[Tuple[int, int, str]]:
    for found in _TOKEN_RE.finditer(text):
        start, end = found.span()
        token = found.group(0)
        if not _looks_like_doc_id(token):
            continue
        prev_ch = text[start - 1] if start > 0 else None
        curr_ch = text[end] if end < len(text) else None
        next_ch = text[end + 1] if end + 1 < len(text) else None
        if is_leading_boundary(prev_ch) and is_trailing_boundary(curr_ch, next_ch):
            yield start, end, token


def _looks_like_doc_id(token: str) -> bool:
    # Reject bare numbers (e.g. "1", "42", "100")
    if _BARE_NUMBER_RE.match(token):
        return False
    # Reject version strings (e.g. "v3.2", "3.2.1", "v3.2.1")
    if _VERSION_RE.match(token):
        return False
    # Reject known YAML/Ontos field names appearing in prose
    if token in _KNOWN_FIELD_NAMES:
        return False
    # Reject tokens that look like filenames with extensions
    if _FILE_EXTENSION_RE.search(token):
        return False
    # Reject short alphanumeric labels (e.g. "A1", "B2", "X-H1", "NB-1", "L0")
    if _SHORT_LABEL_RE.match(token):
        return False
    # Reject ALL_CAPS config constants (e.g. "AUTO_CONSOLIDATE")
    if _ALL_CAPS_RE.match(token):
        return False
    # Reject version wildcards (e.g. "v2.x", "v3.2.x")
    if _VERSION_WILDCARD_RE.match(token):
        return False
    if "_" in token or "." in token:
        return True
    return any(ch.isdigit() for ch in token)


def _overlaps_any(start: int, end: int, ranges: Sequence[Tuple[int, int]]) -> bool:
    for range_start, range_end in ranges:
        if start < range_end and end > range_start:
            return True
    return False


def _count_run(text: str, index: int, char: str) -> int:
    cursor = index
    while cursor < len(text) and text[cursor] == char:
        cursor += 1
    return cursor - index


def _is_reference_definition_line(line_text: str) -> bool:
    return _REFERENCE_DEF_RE.match(line_text) is not None


def _find_unsupported_spans(
    segment_text: str,
    *,
    include_wikilinks: bool = True,
) -> List[Tuple[int, int]]:
    patterns = [_REFERENCE_STYLE_RE, _HTML_OR_AUTOLINK_RE]
    if include_wikilinks:
        patterns.append(_WIKILINK_RE)
    spans: List[Tuple[int, int]] = []
    for pattern in patterns:
        for match in pattern.finditer(segment_text):
            spans.append(match.span())
    return spans


def _iter_wikilink_id_candidates(text: str) -> Iterable[Tuple[int, int, str]]:
    # (#117) Generic-mode opt-in source for BARE_ID_TOKEN: only emit
    # candidates extracted from explicit `[[id]]` wikilink sigils.
    for match in _WIKILINK_RE.finditer(text):
        raw_inner = match.group(0)[2:-2]
        # Obsidian aliases and headings qualify the target but are not part of
        # its document identity: [[id|Alias]], [[id#Heading]], or both.
        separator_positions = [
            position
            for marker in ("|", "#")
            for position in [raw_inner.find(marker)]
            if position >= 0
        ]
        target_part = raw_inner[: min(separator_positions)] if separator_positions else raw_inner
        target = target_part.strip()
        if not target:
            continue
        offset = target_part.index(target)
        start = match.start() + 2 + offset
        end = start + len(target)
        yield start, end, target
