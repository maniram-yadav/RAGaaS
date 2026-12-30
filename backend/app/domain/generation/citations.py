"""Resolves the `[n]` markers in an answer to the chunks they cite."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.generation.markdown import lines_with_code_flag
from app.domain.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)

NO_SOURCES_NOTE = "_No sources were cited for this answer._"

# Inline code is matched first so that `items[1]` in it is not taken for a
# citation. "[1](url)" is a link. Four digits are more likely a year.
_CODE_OR_MARKER = re.compile(
    r"(?P<code>(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`))"
    r"|(?P<space> ?)\[(?P<numbers>\d{1,3}(?:\s*,\s*\d{1,3})*)\](?!\()"
)
_LINK_DEFINITION = re.compile(r"^( {0,3}\[\d+\]):")


@dataclass(frozen=True, slots=True)
class Citation:
    """A source cited by an answer; `number` is the `n` of its `[n]` markers."""

    number: int
    chunk: RetrievedChunk


def cite_sources(
    markdown: str, sources: Sequence[RetrievedChunk]
) -> tuple[str, tuple[Citation, ...]]:
    """Resolve the markers in `markdown` and append a list of the cited sources.

    `[n]` cites `sources[n - 1]`. Markers matching no source are removed, so
    every marker left can be looked up. If none is left the answer gets a note
    saying so, and the returned citations are empty.
    """
    cited: set[int] = set()
    unknown: set[int] = set()

    def resolve(match: re.Match[str]) -> str:
        if match["code"]:
            return match["code"]
        numbers = [int(number) for number in match["numbers"].split(",")]
        known = [number for number in numbers if 1 <= number <= len(sources)]
        cited.update(known)
        unknown.update(set(numbers) - set(known))
        if not known:
            return ""
        return match["space"] + "".join(f"[{number}]" for number in known)

    lines = []
    for line, is_code in lines_with_code_flag(markdown.split("\n")):
        if not is_code:
            # "[1]: x" would define a link target and hide the line.
            line = _LINK_DEFINITION.sub(r"\1 :", line)
            line = _CODE_OR_MARKER.sub(resolve, line)
        lines.append(line)

    if unknown:
        logger.warning("Removed citations of unknown sources: %s", sorted(unknown))

    citations = tuple(Citation(number, sources[number - 1]) for number in sorted(cited))
    if citations:
        footer = "## Sources\n\n" + "\n".join(_source_line(citation) for citation in citations)
    else:
        logger.warning("Answer cites none of its %d sources", len(sources))
        footer = NO_SOURCES_NOTE
    return "\n".join([*lines, "", footer]).lstrip("\n"), citations


def _source_line(citation: Citation) -> str:
    # File names are user input: inside a code span they can't add Markdown.
    name = " ".join(citation.chunk.source.split()).replace("`", "'")
    page = f", page {citation.chunk.page}" if citation.chunk.page is not None else ""
    return f"- [{citation.number}] `{name}`{page}"
