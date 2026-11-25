"""Requirement extraction: the model proposes the split, the code validates it against the source."""
from __future__ import annotations

from ..llm.base import StructuredClient
from ..models import Block, BlockKind, BlockRole, Document, Requirement, SourceSpan
from ..textnorm import locate
from .prompts import SYSTEM, extraction_prompt
from .wire import WireExtraction


def span_for(document: Document, block: Block, start: int | None = None, end: int | None = None) -> SourceSpan:
    quote = block.text if start is None or end is None else block.text[start:end]
    return SourceSpan(block_id=block.id, quote=quote, location=block.location(), line_start=block.line_start,
                      line_end=block.line_end, page=block.page, section_path=list(block.section_path))


def build_requirements(document: Document, wire: WireExtraction) -> tuple[list[Requirement], dict[str, BlockRole], list[str]]:
    """Return (requirements in document order, role of every block, validation notes)."""
    order = {block.id: index for index, block in enumerate(document.blocks)}
    notes: list[str] = []
    drafts: list[tuple[int, list[str], object]] = []
    claimed: set[str] = set()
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
        if set(block_ids) <= claimed:  # exact repeat of blocks that already form requirements
            notes.append(f"Повторное выделение тех же блоков ({', '.join(block_ids)}) отброшено.")
            continue
        claimed.update(block_ids)
        drafts.append((order[block_ids[0]], block_ids, item))

    drafts.sort(key=lambda draft: draft[0])
    requirements: list[Requirement] = []
    for number, (_, block_ids, item) in enumerate(drafts, start=1):
        blocks = [document.block(block_id) for block_id in block_ids]
        original_id = (item.original_id or "").strip() or None
        verified = True
        if original_id and not any(locate(block.text, original_id) for block in blocks):
            notes.append(f"Идентификатор «{original_id}» не найден в тексте блоков {', '.join(block_ids)} и не используется.")
            original_id, verified = None, False
        requirements.append(Requirement(
            id=f"REQ-{number:03d}", original_id=original_id, kind=item.kind, statement=" ".join(item.statement.split()),
            block_ids=block_ids, spans=[span_for(document, block) for block in blocks], original_id_verified=verified,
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


def extract_requirements(client: StructuredClient, document: Document):
    wire = client.call("extract", SYSTEM, extraction_prompt(document), WireExtraction)
    return build_requirements(document, wire)
