"""Text extraction for search. Never executes document content.

Markdown and plain text are extracted with heading anchors; PDF text with
page anchors when ``pypdf`` is installed. Everything else is ``unsupported``
and stays downloadable.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .objectstore import TEXT_TYPES

EXTRACTOR = "vuoro-workspace-extract"
EXTRACTOR_VERSION = "1"
# Types that should have searchable text. A PDF stored while ``pypdf`` was not
# installed is ``unsupported`` but still belongs here: its text is missing.
EXTRACTABLE_TYPES = TEXT_TYPES | {"application/pdf"}
# Stored extracted text is capped (the schema CHECKs it); only a 200k-char
# prefix is indexed, because a PostgreSQL tsvector is limited to 1 MB.
MAX_TEXT_CHARS = 1_000_000
MAX_HEADING_CHARS = 300
_HEADING_RE = re.compile(r"(#{1,6})[ \t]+(?=\S)")
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)", re.DOTALL)
_SNIPPET_SPLIT_RE = re.compile(r"(<b>|</b>|\s+)")


@dataclass(frozen=True, slots=True)
class Extraction:
    state: str  # ready | unsupported | failed
    text: str = ""
    anchors: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    truncated: bool = False


def _bounded(state: str, text: str, anchors: list[dict[str, Any]]) -> Extraction:
    if len(text) <= MAX_TEXT_CHARS:
        return Extraction(state, text, anchors)
    kept = [a for a in anchors if a.get("offset", 0) < MAX_TEXT_CHARS]
    return Extraction(state, text[:MAX_TEXT_CHARS], kept, truncated=True)


def _markdown_anchors(text: str) -> list[dict[str, Any]]:
    """ATX headings outside fenced code. Linear in the text: search runs it too."""
    anchors: list[dict[str, Any]] = []
    fence = ""
    offset = 0
    for line in text.split("\n"):
        mark = _FENCE_RE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence) and not mark.group(2).strip():
                fence = ""
        elif mark and not (mark.group(1)[0] == "`" and "`" in mark.group(2)):
            fence = mark.group(1)
        elif heading := _HEADING_RE.match(line):
            title = line[heading.end():].strip()
            bare = title.rstrip("#")
            if bare != title and (not bare or bare[-1].isspace()):
                title = bare.rstrip()
            if title:
                anchors.append({"kind": "heading", "level": len(heading.group(1)), "text": title, "offset": offset})
        offset += len(line) + 1
    return anchors


def locate(text: str, snippet: str | None, *, markdown: bool = False,
           stored: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any] | None:
    """Where the first highlighted word of a ``ts_headline`` snippet is in ``text``.

    ``{"page": n}`` for a paged document, otherwise ``{"line": n, "heading":
    nearest Markdown heading or None}``; the keys that do not apply are None.
    None when the snippet highlights nothing (the match was in the title) or
    cannot be placed: a wrong location is worse than none.
    """
    if not snippet or "<b>" not in snippet:
        return None
    pattern, marked = [], False
    for part in _SNIPPET_SPLIT_RE.split(snippet.strip()):
        if part == "<b>" and not marked:
            pattern.append("()")
            marked = True
        elif part.isspace():
            # ts_headline prints a markup tag as a space.
            pattern.append(r"(?:\s|<[^<>]*>)+")
        elif part not in ("<b>", "</b>"):
            pattern.append(re.escape(part))
    found = re.search("".join(pattern), text)
    if found is None:
        return None
    position = found.start(1)
    pages = [a["page"] for a in stored if a.get("kind") == "page" and a["offset"] <= position]
    if pages:
        return {"page": pages[-1], "line": None, "heading": None}
    headings = [a["text"] for a in _markdown_anchors(text) if a["offset"] <= position] if markdown else []
    return {"page": None, "line": text.count("\n", 0, position) + 1,
            "heading": headings[-1][:MAX_HEADING_CHARS] if headings else None}


def _pdf(data: bytes) -> Extraction:
    try:
        import pypdf  # type: ignore[import-not-found]
    except ImportError:
        return Extraction("unsupported", error="pypdf not installed")
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        parts: list[str] = []
        anchors: list[dict[str, Any]] = []
        offset = 0
        for number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            anchors.append({"kind": "page", "page": number, "offset": offset})
            parts.append(text)
            offset += len(text) + 1
        return _bounded("ready", "\n".join(parts), anchors)
    except Exception as exc:  # malformed PDFs must not break finalize
        return Extraction("failed", error=f"{type(exc).__name__}: {exc}"[:500])


def extract(media_type: str, data: bytes) -> Extraction:
    if media_type in TEXT_TYPES:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            return Extraction("failed", error=str(exc)[:500])
        text = text.replace("\x00", "")
        anchors = _markdown_anchors(text) if "markdown" in media_type else []
        return _bounded("ready", text, anchors)
    if media_type == "application/pdf":
        return _pdf(data)
    return Extraction("unsupported")
