"""Standalone Russian HTML report: one file, inline styles, no scripts, no external resources.

Every text — document quotes, model wording, file names — is escaped with `html.escape`; nothing is inserted as markup.
"""
from __future__ import annotations

from html import escape

from ..models import AnalysisRun
from .view import Bullets, Callout, Card, Para, Quote, ReportView, Sub, Table, build_view

CSS = """
:root{--bg:#f6f7f9;--paper:#fff;--ink:#141a23;--muted:#5b6574;--line:#dde2e8;--navy:#14233a;--teal:#0f766e;
--ok:#0f7a4a;--warn:#9a5b00;--danger:#b42318;--info:#1d5c8f}
*{box-sizing:border-box}html{font-size:15px}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Segoe UI",system-ui,-apple-system,"Helvetica Neue",Arial,sans-serif;line-height:1.5}
main{max-width:1080px;margin:0 auto;padding:24px 16px 64px}
header.top{background:var(--navy);color:#e8eef6;padding:22px 24px;border-radius:10px;margin-bottom:18px}
header.top .brand{font-size:.8rem;letter-spacing:.08em;text-transform:uppercase;color:#7dd3c8}
header.top h1{margin:.3rem 0 .4rem;font-size:1.45rem;line-height:1.25}
header.top .meta{font-size:.85rem;color:#b8c4d4}
.verdict{display:inline-block;margin-top:10px;padding:6px 12px;border-radius:6px;font-weight:600;font-size:.9rem}
.tone-ok{background:#e6f4ec;color:var(--ok);border:1px solid #b7dfc8}.tone-warn{background:#fdf3e2;color:var(--warn);border:1px solid #f1d39b}
.tone-danger{background:#fdecea;color:var(--danger);border:1px solid #f3c1bc}.tone-info{background:#e8f1f9;color:var(--info);border:1px solid #bcd6ec}
.tone-muted{background:#eef0f3;color:var(--muted);border:1px solid var(--line)}
nav.toc{background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:12px 18px;margin-bottom:18px;font-size:.9rem}
nav.toc ol{margin:.3rem 0 0;padding-left:1.2rem;columns:2;column-gap:28px}nav.toc a{color:var(--info);text-decoration:none}
section{background:var(--paper);border:1px solid var(--line);border-radius:10px;padding:18px 22px;margin-bottom:16px}
h2{font-size:1.2rem;margin:0 0 .8rem;color:var(--navy);border-bottom:2px solid var(--teal);padding-bottom:.35rem}
h3{font-size:1rem;margin:1.1rem 0 .4rem;color:var(--navy)}
p{margin:.45rem 0}.muted{color:var(--muted);font-size:.92rem}.lead{font-size:1.05rem}.strong{font-weight:600}
.callout{border-radius:8px;padding:10px 14px;margin:.6rem 0}.callout b{margin-right:.4rem}
table{width:100%;border-collapse:collapse;margin:.6rem 0;font-size:.88rem}
th,td{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
th{background:#eef2f6;color:var(--navy);font-weight:600}table.small{font-size:.8rem}
.table-wrap{overflow-x:auto}
blockquote{margin:.4rem 0;padding:6px 12px;border-left:3px solid var(--teal);background:#f3f8f7;font-size:.9rem}
blockquote .loc{display:block;color:var(--muted);font-size:.8rem;margin-top:2px}
.card{border:1px solid var(--line);border-radius:8px;padding:12px 16px;margin:.8rem 0;break-inside:avoid}
.card.unverified{border-style:dashed;border-color:#d9a441}
.card h3{margin-top:0}.badges{margin:.2rem 0 .6rem}.badge{display:inline-block;font-size:.75rem;padding:2px 8px;border-radius:999px;margin-right:6px}
dl{margin:0;display:grid;grid-template-columns:minmax(140px,220px) 1fr;gap:4px 12px;font-size:.9rem}dt{color:var(--muted)}dd{margin:0}
ul,ol{margin:.4rem 0;padding-left:1.3rem}li{margin:.2rem 0}
footer{color:var(--muted);font-size:.8rem;text-align:center;margin-top:24px}
@media (max-width:640px){nav.toc ol{columns:1}dl{grid-template-columns:1fr}section{padding:14px}}
@media print{body{background:#fff}main{max-width:none;padding:0}section,nav.toc{border:none;padding:0 0 8px}
header.top{border-radius:0}thead{display:table-header-group}tr,blockquote,.card{break-inside:avoid}nav.toc{display:none}}
"""


def _e(text: str | None) -> str:
    return escape(text or "", quote=True)


def _block(item) -> str:
    if isinstance(item, Para):
        return f'<p class="{_e(item.tone)}">{_e(item.text)}</p>' if item.tone else f"<p>{_e(item.text)}</p>"
    if isinstance(item, Callout):
        label = f"<b>{_e(item.label)}.</b>" if item.label else ""
        return f'<div class="callout tone-{_e(item.tone)}" role="note">{label}{_e(item.text)}</div>'
    if isinstance(item, Bullets):
        tag = "ol" if item.ordered else "ul"
        return f"<{tag}>" + "".join(f"<li>{_e(text)}</li>" for text in item.items) + f"</{tag}>"
    if isinstance(item, Table):
        head = "".join(f'<th scope="col">{_e(cell)}</th>' for cell in item.header)
        body = "".join("<tr>" + "".join(f"<td>{_e(cell)}</td>" for cell in row) + "</tr>" for row in item.rows)
        css = ' class="small"' if item.small else ""
        return f'<div class="table-wrap"><table{css}><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'
    if isinstance(item, Quote):
        return f'<blockquote>«{_e(item.text)}»<span class="loc">{_e(item.location)}</span></blockquote>'
    if isinstance(item, Sub):
        anchor = f' id="{_e(item.anchor)}"' if item.anchor else ""
        return f"<h3{anchor}>{_e(item.text)}</h3>"
    if isinstance(item, Card):
        unverified = any(tone == "warn" and text == "не проверено" for text, tone in item.badges)
        badges = "".join(f'<span class="badge tone-{_e(tone)}">{_e(text)}</span>' for text, tone in item.badges)
        fields = "".join(f"<dt>{_e(name)}</dt><dd>{_e(value)}</dd>" for name, value in item.fields)
        quotes = "".join(_block(quote) for quote in item.quotes)
        notes = "".join(f"<li>{_e(note)}</li>" for note in item.notes)
        return (f'<article class="card{" unverified" if unverified else ""}" id="{_e(item.anchor)}"><h3>{_e(item.title)}</h3>'
                f'<div class="badges">{badges}</div><dl>{fields}</dl>'
                + (f'<p class="strong">Доказательства из документа:</p>{quotes}' if quotes else "")
                + (f'<ul class="muted">{notes}</ul>' if notes else "") + "</article>")
    raise TypeError(f"unknown report block {type(item).__name__}")


def render_view_html(view: ReportView) -> str:
    toc = "".join(f'<li><a href="#{_e(section.anchor)}">{_e(section.title)}</a></li>' for section in view.sections)
    body = "".join(f'<section id="{_e(section.anchor)}"><h2>{_e(section.title)}</h2>'
                   + "".join(_block(item) for item in section.blocks) + "</section>" for section in view.sections)
    banner = ""
    if not view.live:
        banner += (f'<div class="callout tone-danger" role="alert"><b>Режим {_e(view.mode)}.</b>Это не результат живого '
                   "обращения к LLM; отчёт не может сдаваться как итоговый.</div>")
    if view.provenance:
        banner += f'<div class="callout tone-info" role="note"><b>Происхождение отчёта.</b>{_e(view.provenance)}</div>'
    return ("<!doctype html>\n<html lang=\"ru\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">"
            f"<title>{_e(view.title)}</title><style>{CSS}</style></head><body><main>"
            f'<header class="top"><div class="brand">ReqSentinel AI — FinTech Requirements Intelligence &amp; Quality Gate</div>'
            f"<h1>{_e(view.title)}</h1><div class=\"meta\">{_e(view.header_line)}</div>"
            f'<div class="verdict tone-{_e(view.verdict_tone)}">{_e(view.verdict)}</div></header>'
            f"{banner}<nav class=\"toc\" aria-label=\"Содержание\"><b>Содержание</b><ol>{toc}</ol></nav>{body}"
            "<footer>Отчёт сформирован агентом ReqSentinel AI. Цитаты вырезаны из исходного документа; количества, "
            "критичность и вывод вычислены программно.</footer></main></body></html>\n")


def render_html(run: AnalysisRun, note: str | None = None) -> str:
    return render_view_html(build_view(run, note))
