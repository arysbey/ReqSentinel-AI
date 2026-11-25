"""Text normalisation that keeps a map back to the original characters.

Quotes proposed by the model are matched against the source in a normalised space
(markup, typographic variants, Unicode composition and whitespace are neutralised). The published
quote is then cut out of the ORIGINAL text using the offset map, so the report never prints
model-authored "citations". Matches must start and end on word boundaries: «5 секунд» is not
found inside «15 секунд».
"""
from __future__ import annotations

import re
import unicodedata

_DROP = set("*`_~|")  # emphasis/code markers and table cell separators carry no meaning for matching
_TRANSLATE = {
    "«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "‟": '"',
    "‘": "'", "’": "'", "‚": "'",
    "–": "-", "—": "-", "−": "-", "‑": "-", "‒": "-",
    " ": " ", " ": " ", " ": " ", " ": " ",
    "ё": "е", "Ё": "е",
}
_SENTENCE_END = re.compile(r"[.!?;…](?=\s)")
MAX_EXPANDED_QUOTE = 420


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Return (normalised text, index map); `index_map[i]` is the offset in `text` of normalised char `i`."""
    out: list[str] = []
    index_map: list[int] = []
    pending_space = False
    position = 0
    length = len(text)
    while position < length:
        start = position
        position += 1
        while position < length and unicodedata.combining(text[position]):
            position += 1  # keep a base character together with its combining marks (decomposed «й», «ё»)
        cluster = unicodedata.normalize("NFC", text[start:position])
        for char in cluster:
            char = _TRANSLATE.get(char, char)
            if char in _DROP or unicodedata.category(char) == "Cf":  # Cf: zero-width chars, soft hyphen
                continue
            if char.isspace():
                pending_space = bool(out)
                continue
            if pending_space:
                out.append(" ")
                index_map.append(start - 1)
                pending_space = False
            for piece in _TRANSLATE.get(char.casefold(), char.casefold()):
                out.append(piece)
                index_map.append(start)
    return "".join(out), index_map


def normalize(text: str) -> str:
    return normalize_with_map(text)[0]


def locate(haystack: str, needle: str) -> tuple[int, int] | None:
    """Find `needle` in `haystack` ignoring markup/whitespace/typography; return original [start, end) offsets.

    Only occurrences that begin and end on a word boundary are accepted.
    """
    norm_needle = normalize(needle)
    if not norm_needle:
        return None
    norm_hay, index_map = normalize_with_map(haystack)
    position = norm_hay.find(norm_needle)
    while position >= 0:
        end = position + len(norm_needle)
        left_ok = position == 0 or not (norm_hay[position - 1].isalnum() and norm_needle[0].isalnum())
        right_ok = end == len(norm_hay) or not (norm_hay[end].isalnum() and norm_needle[-1].isalnum())
        if left_ok and norm_needle[0].isdigit() and position >= 2 and norm_hay[position - 2].isdigit() \
                and norm_hay[position - 1] in ".,":
            left_ok = False  # «5 %» must not anchor inside «0,5 %»: the number continues to the left
        if right_ok and norm_needle[-1].isdigit() and end + 1 < len(norm_hay) and norm_hay[end] in ".," \
                and norm_hay[end + 1].isdigit():
            right_ok = False  # «5» must not anchor inside «5,5»
        if left_ok and right_ok:
            last = index_map[end - 1]
            stop = last + 1
            while stop < len(haystack) and unicodedata.combining(haystack[stop]):
                stop += 1
            return index_map[position], stop
        position = norm_hay.find(norm_needle, position + 1)
    return None


def expand_to_markup(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen a span so that it does not cut through emphasis/code markers adjacent to it."""
    while start > 0 and text[start - 1] in "*`_~":
        start -= 1
    while end < len(text) and text[end] in "*`_~":
        end += 1
    return start, end


def expand_to_sentence(text: str, start: int, end: int) -> tuple[int, int]:
    """Widen a span to the sentence(s) that contain it, so a published quote never drops a negation or a condition.

    If the surrounding sentence is very long the original span is kept.
    """
    begin = 0
    for match in _SENTENCE_END.finditer(text, 0, start):
        begin = match.end()
    while begin < start and text[begin].isspace():
        begin += 1
    following = _SENTENCE_END.search(text, max(end - 1, 0))
    finish = following.end() if following else len(text)
    if finish - begin > MAX_EXPANDED_QUOTE:
        return start, end
    return begin, max(finish, end)


def shorten(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
