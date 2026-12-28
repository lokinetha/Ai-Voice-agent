"""
ChunkingAdapter implementing ChunkingPort.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata

from processing.domain.ports.chunking_port import ChunkingPort
from processing.domain.value_objects.chunking_strategy import ChunkingStrategy

# Places to end a chunk, best first. Includes the danda used by Indian scripts.
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
_SENTENCE_END = re.compile(r"[.!?…।॥]+[\"'”’)\]]*\s")
_LINE_BREAK = re.compile(r"\n")
_WORD_BREAK = re.compile(r"\s")

_JOINERS = "\u200c\u200d"
_VIRAMA_COMBINING_CLASS = 9


class ChunkingAdapter(ChunkingPort):
    """Splits text at paragraph, sentence or word boundaries, in that order of preference."""

    async def chunk_text(
        self, text: str, strategy: ChunkingStrategy
    ) -> list[str]:
        """Segment text into chunks of at most ``chunk_size`` characters.

        Each chunk repeats up to ``chunk_overlap`` characters of the previous one, starting at a
        word, so a statement cut in two is still found.

        Args:
            text: Input raw text string.
            strategy: ChunkingStrategy parameters.

        Returns:
            List of text chunk strings.
        """
        return await asyncio.to_thread(
            _split, text.strip(), strategy.chunk_size, strategy.chunk_overlap
        )


def _split(text: str, size: int, overlap: int) -> list[str]:
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = _chunk_end(text, start, size, overlap)
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = _overlap_start(text, start, end, overlap)
        # Leading white space is stripped anyway and would only take up room.
        while text[start].isspace():
            start += 1
    return chunks


def _chunk_end(text: str, start: int, size: int, overlap: int) -> int:
    """Find the best place to end the chunk that begins at ``start``."""
    limit = start + size
    if limit >= len(text):
        return len(text)
    # Ending no earlier keeps chunks reasonably full and guarantees progress past the overlap.
    earliest = start + max(size // 2, overlap + 1)
    for boundary in (_PARAGRAPH_BREAK, _SENTENCE_END, _LINE_BREAK):
        ends = [match.end() for match in boundary.finditer(text, earliest, limit)]
        if ends:
            return ends[-1]
    # A word may end exactly at the limit, so the character after it counts too.
    ends = [match.start() for match in _WORD_BREAK.finditer(text, start + overlap + 1, limit + 1)]
    return ends[-1] if ends else _cluster_boundary(text, start, limit)


def _overlap_start(text: str, start: int, end: int, overlap: int) -> int:
    """Start the next chunk at the first word that begins within the overlap."""
    if overlap == 0:
        return end
    match = _WORD_BREAK.search(text, max(start, end - overlap - 1), end)
    return match.end() if match else end


def _cluster_boundary(text: str, start: int, limit: int) -> int:
    """Move a cut inside a very long word back to where it does not tear a character apart.

    In Telugu one visible character can consist of consonants joined by a virama plus vowel
    signs; splitting them changes the text.
    """
    for cut in range(limit, start + 1, -1):
        before, after = text[cut - 1], text[cut]
        joined = (
            unicodedata.category(after).startswith("M")
            or after in _JOINERS
            or before in _JOINERS
            or unicodedata.combining(before) == _VIRAMA_COMBINING_CLASS
        )
        if not joined:
            return cut
    return limit
