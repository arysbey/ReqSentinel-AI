"""Offline performance measurement of the engine without the model:  python tools/perf_offline.py [--quick]

Everything that does not depend on the model is measured on this machine: Markdown and PDF parsing, deterministic
facts and rules, candidate pair generation, the whole pipeline with a scripted zero-latency model (MockProvider),
quotation re-checking, report rendering (MD, HTML, PDF), peak Python memory, and the size of the context sent to the
model per stage (to find redundant transfer). Inputs are synthetic documents generated here plus the organizer
document (read only, as data). The model answers are scripted: every content block becomes a requirement and every
check passes, so the numbers describe the engine's own cost, not the quality of any analysis.

No network access, no model requests. Writes artifacts/perf/offline-<timestamp>.json and prints a summary.
Model latency is NOT measured here: it needs live calls (see docs/LIVE_EVAL_PLAN.md, live instrumentation).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))  # the scripted model of the test suite (tests/test_milestone2.py::scripted)
os.environ.setdefault("REQSENTINEL_NO_DOTENV", "1")

from tests.test_milestone2 import scripted  # noqa: E402

from reqsentinel.analysis.facts import collect  # noqa: E402
from reqsentinel.analysis.graph import build_model  # noqa: E402
from reqsentinel.analysis.rules import run_rules  # noqa: E402
from reqsentinel.config import Settings  # noqa: E402
from reqsentinel.ingest import load_document  # noqa: E402
from reqsentinel.llm.budget import estimate_tokens  # noqa: E402
from reqsentinel.llm.mock import MockProvider  # noqa: E402
from reqsentinel.pipeline.run import analyse  # noqa: E402
from reqsentinel.report.html import render_html  # noqa: E402
from reqsentinel.report.markdown import render_markdown  # noqa: E402
from reqsentinel.report.pdf import render_pdf  # noqa: E402
from reqsentinel.web.registry import integrity_problems  # noqa: E402

OFFICIAL = ROOT / "inputs/official/docs/requirements.md"


def synthetic_markdown(sections: int) -> str:
    """A requirements document that exercises the rules: money, limits, time, states, an API table, acceptance."""
    out = ["# Синтетический документ требований", "", "## 1. Общие положения", "",
           "Документ описывает сервис переводов. Термины: клиент, перевод, лимит.", ""]
    for index in range(1, sections + 1):
        out += [f"## {index + 1}. Раздел {index}", "",
                f"FR-{index}.1. Лимит перевода для клиента категории {index} составляет {index * 1000} тенге в сутки.", "",
                f"FR-{index}.2. Перевод категории {index} обрабатывается в течение {index % 5 + 1} рабочих дней.", "",
                f"FR-{index}.3. Комиссия составляет {index % 3 + 1}% от суммы, но не менее {index * 10} ₸.", "",
                f"FR-{index}.4. Статус перевода меняется с «создан» на «исполнен» после подтверждения оператором.", "",
                "| Поле | Тип | Обязательное | Описание |", "| :--- | :--- | :--- | :--- |",
                f"| amount_{index} | number | да | сумма в тенге |", f"| status_{index} | string | да | статус перевода |", "",
                f"AC-{index}. Перевод на {index * 500} тенге клиента категории {index} исполняется в тот же день.", ""]
    return "\n".join(out) + "\n"


def synthetic_pdf(pages: int) -> bytes:
    from io import BytesIO

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    from reqsentinel.report.pdf import load_fonts

    fonts = load_fonts()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    for page in range(1, pages + 1):
        y = 800
        pdf.setFont(fonts.bold, 14)
        pdf.drawString(50, y, f"Раздел {page}. Переводы и лимиты")
        y -= 28
        pdf.setFont(fonts.regular, 10)
        for line in range(1, 21):
            pdf.drawString(50, y, f"FR-{page}.{line}. Лимит перевода категории {line} составляет {line * 1000} тенге в сутки.")
            y -= 16
        for row in range(4):  # a small API table: three columns with gaps
            cells = ("Поле", "Тип", "Описание") if row == 0 else (f"field_{row}", "string", f"значение {row}")
            for column, text in enumerate(cells):
                pdf.drawString(50 + column * 150, y, text)
            y -= 16
        pdf.drawString(280, 30, str(page))
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def timed(function, repeat: int = 1):
    """(median seconds, last result) over `repeat` runs."""
    samples, result = [], None
    for _ in range(repeat):
        started = time.perf_counter()
        result = function()
        samples.append(time.perf_counter() - started)
    return round(statistics.median(samples), 4), result


def settings() -> Settings:
    return Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=0, review_batch_size=12, fallback_models=[])


def measure_document(path: Path, repeat: int) -> dict:
    parse_s, document = timed(lambda: load_document(path), repeat)
    content = sum(not block.is_blank for block in document.blocks)
    facts_s, facts = timed(lambda: collect(document), repeat)
    rules_s, _ = timed(lambda: run_rules(document, facts), repeat)
    prompts: dict[str, list[int]] = {}
    handler = scripted(document)

    def recording(stage, system, prompt):
        prompts.setdefault(stage, []).append(len(system) + len(prompt))
        return handler(stage, system, prompt)

    run = analyse(path, settings(), MockProvider(recording))  # records the prompt sizes once
    # time and memory are measured in separate runs: tracemalloc slows Python several times and would inflate the time
    pipeline_s, _ = timed(lambda: analyse(path, settings(), MockProvider(handler)), max(1, repeat // 2))
    tracemalloc.start()
    analyse(path, settings(), MockProvider(handler))
    peak_mb = round(tracemalloc.get_traced_memory()[1] / 1048576, 1)
    tracemalloc.stop()
    pairs_s, model = timed(lambda: build_model(document, run.requirements, facts), repeat)
    verify_s, problems = timed(lambda: integrity_problems(run), repeat)
    md_s, _ = timed(lambda: render_markdown(run), repeat)
    html_s, _ = timed(lambda: render_html(run), repeat)
    pdf_s, pdf = timed(lambda: render_pdf(run), 1)
    document_chars = sum(len(block.text) for block in document.blocks)
    sent = sum(sum(values) for values in prompts.values())
    return {
        "document": path.name, "bytes": path.stat().st_size, "blocks": len(document.blocks), "content_blocks": content,
        "requirements": len(run.requirements), "candidate_pairs": len(model.edges),
        "seconds": {"parse": parse_s, "facts": facts_s, "rules": rules_s, "pairs": pairs_s,
                    "pipeline_with_zero_latency_model": pipeline_s, "quote_recheck": verify_s,
                    "render_md": md_s, "render_html": html_s, "render_pdf": pdf_s},
        "peak_python_memory_mb_during_pipeline": peak_mb, "pdf_report_bytes": len(pdf),
        "integrity_problems": len(problems), "status": run.passport.status,
        "context": {"document_chars": document_chars, "model_calls": sum(len(v) for v in prompts.values()),
                    "chars_sent_total": sent, "sent_to_document_ratio": round(sent / max(document_chars, 1), 1),
                    "estimated_prompt_tokens_total": sum(estimate_tokens("", "x" * n) for v in prompts.values() for n in v),
                    "by_stage_chars": {stage: sum(values) for stage, values in sorted(prompts.items())}},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true", help="smaller sizes and fewer repetitions")
    args = parser.parse_args()
    repeat = 3 if args.quick else 5
    sizes = (10, 40) if args.quick else (10, 40, 160)
    pdf_pages = (5, 20) if args.quick else (5, 20, 80)
    results: dict = {"measured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                     "machine": {"python": platform.python_version(), "platform": platform.platform(),
                                 "processor": platform.processor() or "unknown", "cpu_count": os.cpu_count()},
                     "note": "engine cost only: the model is scripted with zero latency; no network, no model requests",
                     "markdown": [], "pdf_parse": []}
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        if OFFICIAL.is_file():
            results["markdown"].append(measure_document(OFFICIAL, repeat) | {"source": "organizer document (read only)"})
        for sections in sizes:
            path = work / f"synthetic-{sections}.md"
            path.write_text(synthetic_markdown(sections), encoding="utf-8")
            results["markdown"].append(measure_document(path, repeat) | {"source": f"synthetic, {sections} sections"})
        for pages in pdf_pages:
            path = work / f"synthetic-{pages}p.pdf"
            path.write_bytes(synthetic_pdf(pages))
            seconds, document = timed(lambda path=path: load_document(path), repeat)
            results["pdf_parse"].append({"pages": pages, "bytes": path.stat().st_size, "seconds": seconds,
                                         "seconds_per_page": round(seconds / pages, 4), "blocks": len(document.blocks),
                                         "table_rows": sum(block.kind.value in ("table_row", "table_header")
                                                           for block in document.blocks),
                                         "warnings": len(document.warnings)})
    target = ROOT / "artifacts/perf" / f"offline-{datetime.now().strftime('%Y%m%dT%H%M%S')}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for item in results["markdown"]:
        s = item["seconds"]
        print(f"{item['source']:<40} blocks {item['blocks']:>5} req {item['requirements']:>4} pairs {item['candidate_pairs']:>5} | "
              f"parse {s['parse']:.4f} rules {s['rules']:.4f} pairs {s['pairs']:.4f} pipeline {s['pipeline_with_zero_latency_model']:.3f} "
              f"md {s['render_md']:.4f} html {s['render_html']:.4f} pdf {s['render_pdf']:.3f} | mem {item['peak_python_memory_mb_during_pipeline']} MB "
              f"| sent/doc {item['context']['sent_to_document_ratio']}x in {item['context']['model_calls']} calls")
    for item in results["pdf_parse"]:
        print(f"PDF {item['pages']:>3} pages: {item['seconds']:.3f} s ({item['seconds_per_page']:.4f} s/page), "
              f"blocks {item['blocks']}, table rows {item['table_rows']}, warnings {item['warnings']}")
    print(f"written: {target.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
