"""Text normalisation that keeps a map back to the original characters.

Quotes proposed by the model are matched against the source in a normalised space
(markup, typographic variants and whitespace are neutralised). The published quote is
then cut out of the ORIGINAL text using the offset map, so the report never prints
model-authored "citations".
"""
from __future__ import annotations

import unicodedata

_DROP = set("*`_~|")  # emphasis/code markers and table cell separators carry no meaning for matching
_TRANSLATE = {
    "«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "‟": '"',
    "‘": "'", "’": "'", "‚": "'",
    "–": "-", "—": "-", "−": "-", "‑": "-", "‒": "-",
    " ": " ", " ": " ", " ": " ", " ": " ",
    "ё": "е", "Ё": "е",
}


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Return (normalised text, index map); `index_map[i]` is the offset in `text` of normalised char `i`."""
    out: list[str] = []
    index_map: list[int] = []
    pending_space = False
    for offset, char in enumerate(text):
        char = _TRANSLATE.get(char, char)
        if char in _DROP or unicodedata.category(char) == "Cf":  # Cf: zero-width chars, soft hyphen
            continue
        if char.isspace():
            pending_space = bool(out)
            continue
        if pending_space:
            out.append(" ")
            index_map.append(offset - 1)
            pending_space = False
        for piece in char.casefold():
            out.append(piece)
            index_map.append(offset)
    return "".join(out), index_map


def normalize(text: str) -> str:
    return normalize_with_map(text)[0]


def locate(haystack: str, needle: str) -> tuple[int, int] | None:
    """Find `needle` in `haystack` ignoring markup/whitespace/typography; return original [start, end) offsets."""
    norm_needle = normalize(needle)
    if not norm_needle:
        return None
    norm_hay, index_map = normalize_with_map(haystack)
    position = norm_hay.find(norm_needle)
    if position < 0:
        return None
    start = index_map[position]
    end = index_map[position + len(norm_needle) - 1] + 1
    return start, end


def expand_to_markup(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen a span so that it does not cut through emphasis/code markers adjacent to it."""
    while start > 0 and text[start - 1] in _DROP:
        start -= 1
    while end < len(text) and text[end] in _DROP:
        end += 1
    return start, end


def shorten(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
