"""Requirement extraction: the model proposes the split, the code validates it against the source.

A requirement is anchored either to whole blocks or, when one paragraph or cell holds several independent
obligations, to an exact fragment of a block (`fragment`). Several requirements may share a block if their
fragments differ. After extraction the code scans for normative-looking text that no requirement covers.
"""
from __future__ import annotations

import re

from ..llm.base import StructuredClient
from ..models import Block, BlockKind, BlockRole, Document, Requirement, SourceSpan
from ..textnorm import expand_to_markup, expand_to_sentence, locate
from .prompts import SYSTEM, extraction_prompt
from .wire import WireExtraction

NORMATIVE = re.compile(
    r"\b(долж(?:ен|на|но|ны)|обязан\w*|необходимо|требуется|следует|не допускается|запрещ\w+|не должн\w+|"
    r"обеспечива\w+|гарантиру\w+|shall|must|is required|are required|required to)\b", re.IGNORECASE)
_SENTENCES = re.compile(r"[^.!?;\n]+[.!?;]?")


def span_for(document: Document, block: Block, start: int | None = None, end: int | None = None) -> SourceSpan:
    quote = block.text if start is None or end is None else block.text[start:end]
    return SourceSpan(block_id=block.id, quote=quote, location=block.location(), line_start=block.line_start,
                      line_end=block.line_end, page=block.page, section_path=list(block.section_path))


def _fragment_span(block: Block, fragment: str) -> tuple[int, int] | None:
    found = locate(block.text, fragment)
    if not found:
        return None
    start, end = expand_to_sentence(block.text, *found)
    return expand_to_markup(block.text, start, end)


def build_requirements(document: Document, wire: WireExtraction) -> tuple[list[Requirement], dict[str, BlockRole], list[str]]:
    """Return (requirements in document order, role of every block, validation notes)."""
    order = {block.id: index for index, block in enumerate(document.blocks)}
    notes: list[str] = []
    drafts: list[tuple[tuple[int, int], list[str], tuple[int, int] | None, object]] = []
    claimed: set[str] = set()
    fragments: dict[str, list[tuple[int, int]]] = {}
    for item in wire.requirements:
        block_ids = []
        for block_id in item.block_ids:
            block_id = block_id.strip().strip("[]")
            if block_id not in order:
                notes.append(f"Отброшена ссылка на несуществующий блок {block_id} в требовании «{item.statement[:60]}».")
            elif block_id not in block_ids:
                block_ids.append(block_id)
        block_ids = [block_id for block_id in block_ids if not document.block(block_id).is_blank]
        rows = [block_id for block_id in block_ids if document.block(block_id).kind is not BlockKind.TABLE_HEADER]
        if rows:  # a table header is structure: the row blocks already carry their column names
            block_ids = rows
        if not block_ids:
            notes.append(f"Требование без подтверждённого места в документе отброшено: «{item.statement[:60]}».")
            continue
        block_ids.sort(key=order.__getitem__)
        piece = None
        fragment = (getattr(item, "fragment", None) or "").strip()
        if fragment and len(block_ids) == 1:
            piece = _fragment_span(document.block(block_ids[0]), fragment)
            if piece is None:
                notes.append(f"Фрагмент требования «{fragment[:60]}» не найден в блоке {block_ids[0]}; требование привязано "
                             "к блоку целиком.")
            elif piece == (0, len(document.block(block_ids[0]).text)):
                piece = None
        if piece is not None:
            taken = fragments.setdefault(block_ids[0], [])
            if any(start < piece[1] and piece[0] < end for start, end in taken):
                notes.append(f"Повторное выделение того же фрагмента блока {block_ids[0]} отброшено.")
                continue
            if block_ids[0] in claimed and not taken:
                notes.append(f"Фрагмент блока {block_ids[0]}, уже выделенного целиком, отброшен.")
                continue
            taken.append(piece)
        elif set(block_ids) <= claimed:  # exact repeat of blocks that already form requirements
            notes.append(f"Повторное выделение тех же блоков ({', '.join(block_ids)}) отброшено.")
            continue
        claimed.update(block_ids)
        drafts.append(((order[block_ids[0]], piece[0] if piece else 0), block_ids, piece, item))

    drafts.sort(key=lambda draft: draft[0])
    requirements: list[Requirement] = []
    for number, (_, block_ids, piece, item) in enumerate(drafts, start=1):
        blocks = [document.block(block_id) for block_id in block_ids]
        spans = [span_for(document, blocks[0], *piece)] if piece else [span_for(document, block) for block in blocks]
        original_id = (item.original_id or "").strip() or None
        verified = True
        if original_id and not any(locate(block.text, original_id) for block in blocks):
            notes.append(f"Идентификатор «{original_id}» не найден в тексте блоков {', '.join(block_ids)} и не используется.")
            original_id, verified = None, False
        requirements.append(Requirement(
            id=f"REQ-{number:03d}", original_id=original_id, kind=item.kind, statement=" ".join(item.statement.split()),
            block_ids=block_ids, spans=spans, original_id_verified=verified,
        ))

    roles: dict[str, BlockRole] = {}
    declared = {entry.block_id.strip().strip("[]"): entry.role.value for entry in wire.other_blocks}
    for block in document.blocks:
        if block.id in claimed:
            roles[block.id] = BlockRole.REQUIREMENT
        elif block.kind is BlockKind.HEADING:
            roles[block.id] = BlockRole.STRUCTURE
        elif block.is_blank:
            roles[block.id] = BlockRole.TEMPLATE
        elif block.kind is BlockKind.TABLE_HEADER:
            roles[block.id] = BlockRole.STRUCTURE
        elif block.id in declared:
            roles[block.id] = BlockRole(declared[block.id])
        else:
            roles[block.id] = BlockRole.UNCLASSIFIED
    return requirements, roles, notes


def uncovered_normative(document: Document, requirements: list[Requirement], roles: dict[str, BlockRole]) -> list[SourceSpan]:
    """Sentences with obligation wording that no extracted requirement covers (reported, never auto-promoted)."""
    covered: dict[str, list[tuple[int, int]]] = {}
    for requirement in requirements:
        for span in requirement.spans:
            block = document.block(span.block_id)
            start = block.text.find(span.quote)
            covered.setdefault(span.block_id, []).append((start, start + len(span.quote)) if start >= 0 else (0, len(block.text)))
    found: list[SourceSpan] = []
    for block in document.blocks:
        if block.kind in (BlockKind.HEADING, BlockKind.CODE, BlockKind.TABLE_HEADER) or block.is_blank:
            continue
        if roles.get(block.id) in (BlockRole.TEMPLATE, BlockRole.METADATA):
            continue
        for match in _SENTENCES.finditer(block.text):
            # "**ID-1.** Text" splits after "ID-1."; the closing emphasis marks are not part of the sentence
            sentence = match.group(0).strip().lstrip("*_ \t")
            if not sentence or not NORMATIVE.search(sentence):
                continue
            start, end = match.span()
            if any(begin <= start + 1 and end - 1 <= finish for begin, finish in covered.get(block.id, [])):
                continue
            if any(begin < end and start < finish for begin, finish in covered.get(block.id, [])) and block.id in covered:
                continue  # partly inside a requirement span: treated as covered
            offset = block.text.index(sentence, start)
            found.append(span_for(document, block, offset, offset + len(sentence)))
    return found


def extract_requirements(client: StructuredClient, document: Document):
    wire = client.call("extract", SYSTEM, extraction_prompt(document), WireExtraction)
    return build_requirements(document, wire)
