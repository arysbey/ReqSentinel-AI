"""Render pages of a PDF report to PNG for visual inspection (uses the pypdfium2 development dependency).

Usage: .venv/Scripts/python tools/render_pdf.py <report.pdf> <output dir> [first page] [last page] [scale]
"""
from __future__ import annotations

import sys
from pathlib import Path


def render(pdf: Path, out: Path, first: int = 1, last: int | None = None, scale: float = 1.6) -> list[Path]:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(pdf))
    out.mkdir(parents=True, exist_ok=True)
    last = min(last or len(document), len(document))
    written = []
    for number in range(first, last + 1):
        image = document[number - 1].render(scale=scale).to_pil()
        path = out / f"{pdf.stem}-p{number:02d}.png"
        image.save(path)
        written.append(path)
    print(f"{pdf.name}: {len(document)} pages, rendered {first}..{last} → {out}")
    return written


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 2:
        print(__doc__)
        sys.exit(2)
    render(Path(args[0]), Path(args[1]), int(args[2]) if len(args) > 2 else 1, int(args[3]) if len(args) > 3 else None,
           float(args[4]) if len(args) > 4 else 1.6)
