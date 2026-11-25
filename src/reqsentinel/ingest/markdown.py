"""Markdown → canonical blocks with heading ancestry, tables, lists, code and 1-based line ranges."""
from __future__ import annotations

import re

from markdown_it import MarkdownIt

from ..models import Block, BlockKind, Section


class _Builder:
    """Shared by the Markdown and PDF parsers: assigns stable IDs and maintains the section stack."""

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self.sections: list[Section] = []
        self._stack: list[Section] = []

    @property
    def section(self) -> Section | None:
        return self._stack[-1] if self._stack else None

    def add(self, kind: BlockKind, text: str, **fields) -> Block:
        section = self.section
        block = Block(
            id=f"B{len(self.blocks) + 1:03d}",
            kind=kind,
            text=text,
            section_id=section.id if section else None,
            section_path=list(section.path) if section else [],
            **fields,
        )
        self.blocks.append(block)
        return block

    def heading(self, text: str, level: int, **fields) -> Block:
        while self._stack and self._stack[-1].level >= level:
            self._stack.pop()
        parent = self.section
        section = Section(
            id=f"S{len(self.sections) + 1:02d}",
            title=text,
            level=level,
            path=[*(parent.path if parent else []), text],
            parent_id=parent.id if parent else None,
        )
        self.sections.append(section)
        self._stack.append(section)
        block = self.add(BlockKind.HEADING, text, level=level, **fields)
        section.heading_block_id = block.id
        return block


# e.g. "FR-12. ...", "**НФТ-3:** ...", "REQ_7) ..." — a statement that carries its own identifier
_LABELLED_LINE = re.compile(r"^\s*[*_]{0,2}[A-Za-zА-Яа-яЁё]{1,8}[-_ ]?\d{1,4}(?:\.\d+)*[.:)][*_]{0,2}\s+\S")


def _split_hard_breaks(content: str, first_line: int, last_line: int) -> list[tuple[str, int, int]]:
    """Split a paragraph at hard line breaks and before labelled lines so each statement keeps its own line range."""
    lines = content.split("\n")
    if len(lines) != last_line - first_line + 1:  # lazy continuation etc.: keep one block, do not guess
        return [(" ".join(line.strip() for line in lines), first_line, last_line)]
    parts: list[tuple[str, int, int]] = []
    buffer: list[str] = []
    start = first_line
    for offset, line in enumerate(lines):
        number = first_line + offset
        following = lines[offset + 1] if offset + 1 < len(lines) else ""
        hard_break = line.endswith("  ") or line.endswith("\\") or bool(_LABELLED_LINE.match(following))
        buffer.append(line.rstrip("\\").strip())
        if hard_break or offset == len(lines) - 1:
            text = " ".join(piece for piece in buffer if piece)
            if text:
                parts.append((text, start, number))
            buffer = []
            start = number + 1
    return parts


def parse_markdown(source: str) -> tuple[list[Block], list[Section]]:
    parser = MarkdownIt("commonmark").enable("table")
    tokens = parser.parse(source)
    builder = _Builder()
    list_stack: list[dict] = []
    item_marker: str | None = None
    table_count = 0
    table_id: str | None = None
    headers: list[str] = []
    in_head = False
    row_cells: list[str] | None = None
    row_map: tuple[int, int] | None = None
    row_index = 0
    context: str | None = None  # "heading" | "paragraph" | "cell"
    heading_level = 0

    for token in tokens:
        kind = token.type
        if kind == "heading_open":
            context, heading_level = "heading", int(token.tag[1])
        elif kind == "paragraph_open":
            context = "paragraph"
        elif kind in ("bullet_list_open", "ordered_list_open"):
            list_stack.append({"ordered": kind.startswith("ordered")})
        elif kind in ("bullet_list_close", "ordered_list_close"):
            list_stack.pop()
        elif kind == "list_item_open":
            item_marker = f"{token.info}{token.markup}" if list_stack and list_stack[-1]["ordered"] else token.markup
        elif kind == "list_item_close":
            item_marker = None
        elif kind == "table_open":
            table_count += 1
            table_id, headers, row_index = f"T{table_count:02d}", [], 0
        elif kind == "table_close":
            table_id = None
        elif kind == "thead_open":
            in_head = True
        elif kind == "thead_close":
            in_head = False
        elif kind == "tr_open":
            row_cells = []
            row_map = (token.map[0] + 1, token.map[1]) if token.map else None
        elif kind in ("th_open", "td_open"):
            context = "cell"
        elif kind == "tr_close" and row_cells is not None:
            line_start, line_end = row_map if row_map else (None, None)
            if in_head:
                headers = list(row_cells)
                builder.add(BlockKind.TABLE_HEADER, " | ".join(row_cells), line_start=line_start, line_end=line_end,
                            table_id=table_id, row_index=0, cells=list(row_cells))
            else:
                row_index += 1
                builder.add(BlockKind.TABLE_ROW, " | ".join(row_cells), line_start=line_start, line_end=line_end,
                            table_id=table_id, row_index=row_index, cells=list(row_cells), headers=list(headers))
            row_cells = None
        elif kind == "inline":
            content = token.content
            line_start = token.map[0] + 1 if token.map else None
            line_end = token.map[1] if token.map else None
            if context == "cell" and row_cells is not None:
                row_cells.append(" ".join(content.split()))
            elif context == "heading":
                builder.heading(" ".join(content.split()), heading_level, line_start=line_start, line_end=line_end)
            elif context == "paragraph" and line_start is not None and line_end is not None:
                pieces = _split_hard_breaks(content, line_start, line_end)
                for index, (text, first, last) in enumerate(pieces):
                    if list_stack:
                        builder.add(BlockKind.LIST_ITEM, text, line_start=first, line_end=last, level=len(list_stack),
                                    marker=item_marker if index == 0 else None)
                    else:
                        builder.add(BlockKind.PARAGRAPH, text, line_start=first, line_end=last)
            context = None
        elif kind in ("fence", "code_block"):
            line_start = token.map[0] + 1 if token.map else None
            line_end = token.map[1] if token.map else None
            builder.add(BlockKind.CODE, token.content.rstrip("\n"), line_start=line_start, line_end=line_end,
                        language=(token.info.strip() or None) if kind == "fence" else None)
        elif kind == "html_block":
            text = " ".join(token.content.split())
            if text:
                builder.add(BlockKind.PARAGRAPH, text, line_start=token.map[0] + 1 if token.map else None,
                            line_end=token.map[1] if token.map else None)
    return builder.blocks, builder.sections
