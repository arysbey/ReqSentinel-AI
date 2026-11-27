"""FastAPI application of the local workspace. Start with `reqsentinel serve` (binds to 127.0.0.1)."""
from __future__ import annotations

import traceback
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import __version__
from ..config import Settings
from ..errors import ConfigError, InputTooLarge, ReqSentinelError
from ..llm.base import Provider
from ..models import RunMode
from ..pipeline.run import git_revision
from ..report.markdown import render_markdown
from .dryrun import dry_run_provider
from .jobs import MAX_UPLOAD_BYTES, Workspace, WorkspaceBusy
from .registry import Registry, overview, provenance_note, quota_events, sort_key
from .views import graph_view, next_daily_reset

ROOT = Path(__file__).resolve().parents[3]
OFFICIAL_REPORT = ROOT / "reports" / "official-report.json"  # the one fixed file; requests never name a path
MEASURED_RESULTS = ROOT / "reports" / "measured-results-5r.json"  # fixed tracked file; requests never name a path
DATA_NOTICE = ("Бесплатный тариф Gemini: Google может использовать переданный текст для улучшения своих продуктов. "
               "Не отправляйте конфиденциальные банковские документы.")
PAID_DATA_NOTICE = ("Платный API Anthropic: текст документа отправляется в Anthropic, каждый запуск расходует деньги в "
                    "пределах лимита, заданного при запуске сервера. Не отправляйте конфиденциальные банковские документы.")
PROVIDER_TITLES = {"gemini": "Gemini", "anthropic": "Anthropic, платно"}


def data_notice(settings: Settings) -> str:
    return PAID_DATA_NOTICE if settings.provider == "anthropic" else DATA_NOTICE
STATE_HEADER = "x-reqsentinel"  # required on every state-changing request: a cross-site form cannot set it
LOCAL_HOSTS = ("127.0.0.1", "localhost")  # IPv6 [::1] is not offered: Starlette's host check cannot match it
EXPORTS = {"md": ("text/markdown; charset=utf-8", "md"), "json": ("application/json; charset=utf-8", "json"),
           "html": ("text/html; charset=utf-8", "html"), "pdf": ("application/pdf", "pdf")}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
       "form-action 'self'")


@dataclass
class WebConfig:
    artifacts: Path = ROOT / "artifacts"
    ui_dist: Path | None = ROOT / "ui" / "dist"
    settings: Settings = field(default_factory=Settings)
    allow_live: bool = False
    provider_factory: object | None = None  # tests inject providers; None = dry run / the configured provider
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    trace_dir: Path | None = ROOT / "artifacts" / "runs"
    allow_paid: bool = False  # a paid provider additionally needs this server flag and a per-run limit
    max_cost_usd: float | None = None
    # The submitted report kept in the repository. "auto": shown only with the project's own artifacts folder (the
    # `serve` command), so a configuration with another folder (tests) gets it only by naming the file explicitly.
    official_report: Path | str | None = "auto"

    def __post_init__(self) -> None:
        if self.official_report == "auto":
            self.official_report = OFFICIAL_REPORT if self.artifacts == ROOT / "artifacts" else None


def _error(status: int, code: str, message: str, hint: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "hint": hint}}, status_code=status)


def live_state(config: WebConfig) -> dict:
    """Whether a live analysis may start. The key itself never leaves the server: only "configured or not"."""
    settings = config.settings
    paid = settings.provider == "anthropic"
    secret = settings.anthropic_api_key if paid else settings.api_key
    key = bool(secret) and not secret.startswith("your_")
    key_name = "REQSENTINEL_ANTHROPIC_API_KEY" if paid else "GEMINI_API_KEY"
    if not config.allow_live:
        reason = ("Живой режим выключен: сервер запущен без --allow-live. Доступны сохранённые прогоны и структурный "
                  "прогон без LLM (MOCK).")
    elif not key:
        reason = f"Живой режим недоступен: на сервере не задан {key_name} (файл .env)."
    elif paid and not (config.allow_paid and config.max_cost_usd):
        reason = ("Живой режим недоступен: провайдер Anthropic платный, а сервер запущен без --allow-paid и "
                  "--max-cost-usd.")
    elif paid and not settings.anthropic_model:
        reason = "Живой режим недоступен: не выбрана модель Anthropic (--model или REQSENTINEL_ANTHROPIC_MODEL)."
    else:
        reason = None
    return {"enabled": reason is None, "allowed_by_server": config.allow_live, "key_configured": key,
            "provider": settings.provider, "paid": paid, "reason": reason}


def create_app(config: WebConfig | None = None) -> FastAPI:
    config = config or WebConfig()
    settings = config.settings

    def provider_for(mode: str) -> Provider:
        if config.provider_factory is not None:
            return config.provider_factory(mode)  # type: ignore[operator]
        if mode == "dry_run":
            return dry_run_provider()
        if mode == "live" and live_state(config)["enabled"]:
            from ..llm.factory import create_provider

            return create_provider(settings, allow_paid=config.allow_paid, max_cost_usd=config.max_cost_usd)
        raise ConfigError("Живой режим недоступен.", live_state(config)["reason"])

    registry = Registry(config.artifacts, official=Path(config.official_report) if config.official_report else None)
    workspace = Workspace(config.artifacts, settings, provider_for, trace_dir=config.trace_dir)
    commit, dirty = git_revision()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        workspace.shutdown()

    app = FastAPI(title="ReqSentinel AI", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.workspace = workspace
    app.state.registry = registry
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(config.allowed_hosts))

    def secured(request: Request, response: Response) -> Response:
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(STATE_HEADER) != "1":
            return secured(request, _error(403, "FORBIDDEN",
                                           "Запрос отклонён: изменяющие запросы принимаются только от интерфейса."))
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD"):
            host = urlsplit(origin).hostname or ""
            if host not in LOCAL_HOSTS and host not in config.allowed_hosts:
                return secured(request, _error(403, "FORBIDDEN", "Запрос с чужого сайта отклонён."))
        return secured(request, await call_next(request))

    @app.exception_handler(ReqSentinelError)
    async def known_error(request: Request, exc: ReqSentinelError):
        status = 413 if isinstance(exc, InputTooLarge) else 422 if exc.code.startswith("INPUT") else 409
        return _error(status, exc.code, exc.message, exc.hint)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        fields = sorted({str(item.get("loc", ["", "?"])[-1]) for item in exc.errors()})
        return _error(422, "INPUT_INVALID", "Запрос заполнен неверно: " + ", ".join(fields) + ".",
                      "Обновите страницу интерфейса и повторите действие.")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        traceback.print_exc()  # details stay in the server console; the browser gets no stack trace or paths
        return _error(500, "INTERNAL", f"Внутренняя ошибка сервера: {type(exc).__name__}.",
                      "Подробности записаны в консоль сервера.")

    # ------------------------------------------------------------------ status
    @app.get("/api/status")
    def status():
        entries = registry.loaded()
        active = workspace.active_job()
        return {
            "app": "ReqSentinel AI", "version": __version__, "git_commit": commit, "git_dirty": dirty,
            "live": live_state(config), "provider": settings.provider, "model": settings.active_model,
            "fallback_models": settings.fallback_models if settings.provider == "gemini" else [],
            "limits": {"max_requests": settings.max_requests, "max_total_tokens": settings.max_total_tokens,
                       "max_output_tokens": settings.max_output_tokens, "review_batch_size": settings.review_batch_size,
                       "max_upload_bytes": MAX_UPLOAD_BYTES,
                       "semantics": "Попытки — жёсткий лимит; токены — мягкий лимит с резервом на ответ."},
            "modes": [
                {"id": "live", "title": f"Живой анализ ({PROVIDER_TITLES.get(settings.provider, settings.provider)})",
                 "run_mode": RunMode.LIVE.value,
                 "available": live_state(config)["enabled"], "reason": live_state(config)["reason"]},
                {"id": "dry_run", "title": "Структурный прогон без LLM", "run_mode": RunMode.MOCK.value, "available": True,
                 "reason": "Проверяет загрузку, разбор, детерминированные правила и отчёт; модель не вызывается, "
                           "результат помечен MOCK и не является анализом."},
            ],
            "data_notice": data_notice(settings),
            "quota": {"probed": False, "note": "Квота не проверяется автоматически: проверка сама расходует запрос.",
                      "next_reset": next_daily_reset(), "recorded_events": quota_events(entries)[:5]},
            "active_job": active.public() if active else None,
            "runs": len(entries),
        }

    # ------------------------------------------------------------------ saved results
    @app.get("/api/runs")
    def runs():
        entries = sorted(registry.loaded(), key=sort_key, reverse=True)
        return {"runs": [overview(entry) for entry in entries]}

    def _entry(run_id: str):
        entry = registry.get(run_id)
        if entry is None:
            return None, _error(404, "NOT_FOUND", "Прогон не найден.")
        if entry.run is None:
            return None, _error(422, "UNREADABLE", entry.error or "Результат не читается.")
        return entry, None

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        entry, problem = _entry(run_id)
        if problem:
            return problem
        meta = overview(entry)
        meta["provenance"] = provenance_note(entry)
        meta["recorded_reasons"] = entry.recorded.reasons if entry.recorded else None
        return {"meta": meta, "run": entry.run.model_dump(mode="json")}

    @app.get("/api/runs/{run_id}/graph")
    def run_graph(run_id: str):
        entry, problem = _entry(run_id)
        return problem or graph_view(entry.run)

    @app.get("/api/runs/{run_id}/export/{fmt}")
    def export(run_id: str, fmt: str):
        if fmt not in EXPORTS:
            return _error(404, "NOT_FOUND", "Формат не поддерживается: md, json, html, pdf.")
        entry, problem = _entry(run_id)
        if problem:
            return problem
        note = provenance_note(entry)
        if fmt == "md":
            body: bytes = render_markdown(entry.run, note=note).encode("utf-8")
        elif fmt == "json":
            body = entry.run.model_dump_json(indent=2).encode("utf-8")
        elif fmt == "html":
            from ..report.html import render_html

            body = render_html(entry.run, note=note).encode("utf-8")
        else:
            from ..report.pdf import render_pdf

            body = render_pdf(entry.run, note=note)
        media, extension = EXPORTS[fmt]
        filename = f"reqsentinel-{entry.id}.{extension}"
        return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    # ------------------------------------------------------------------ benchmark (aggregates only)
    @app.get("/api/benchmark")
    def benchmark():
        path = config.artifacts / "benchmark" / "benchmark.json"
        if not path.is_file():
            return {"status": "pending", "message": "Сводка оценки ещё не сформирована: живая оценка на отложенном "
                                                     "наборе не выполнена, метрик нет."}
        import json

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _error(422, "UNREADABLE", "Файл сводки оценки повреждён.")
        return data

    @app.get("/api/measured-results")
    def measured_results():
        """Measured results of the submitted engine: one tracked file at a fixed path, read-only."""
        import json

        if not MEASURED_RESULTS.is_file():
            return {"status": "missing", "message": "Файл измеренных результатов не найден."}
        try:
            data = json.loads(MEASURED_RESULTS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _error(422, "UNREADABLE", "Файл измеренных результатов повреждён.")
        if not isinstance(data, dict):
            return _error(422, "UNREADABLE", "Файл измеренных результатов повреждён.")
        return {"status": "ok", **data}

    # ------------------------------------------------------------------ uploads and jobs
    @app.post("/api/uploads")
    async def upload(file: Annotated[UploadFile, File()]):
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise InputTooLarge(f"Файл больше {MAX_UPLOAD_BYTES // 1048576} МБ.", "Разделите документ на части.")
        if not data.strip():
            return _error(422, "INPUT_EMPTY", "Файл пуст.", "Загрузите документ с требованиями.")
        return workspace.add_upload(file.filename or "document", data).info

    @app.delete("/api/uploads/{upload_id}")
    def delete_upload(upload_id: str):
        return {"deleted": workspace.delete_upload(upload_id)}

    @app.post("/api/analyses")
    def start(upload_id: Annotated[str, Form()], mode: Annotated[str, Form()],
              confirm_live: Annotated[bool, Form()] = False, no_confidential_data: Annotated[bool, Form()] = False):
        if mode not in ("live", "dry_run"):
            return _error(422, "BAD_MODE", "Неизвестный режим анализа.")
        if mode == "live":
            state = live_state(config)
            if not state["enabled"]:
                return _error(409, "LIVE_DISABLED", state["reason"])
            if not (confirm_live and no_confidential_data):
                spends = ("расходует деньги и отправляет текст в Anthropic" if settings.provider == "anthropic"
                          else "расходует бесплатную квоту и отправляет текст в Google")
                return _error(422, "LIVE_NOT_CONFIRMED", f"Живой анализ {spends}: подтвердите оба условия.",
                              data_notice(settings))
        try:
            job = workspace.start(upload_id, mode)  # the busy check and the start are one step under the lock
        except WorkspaceBusy:
            return _error(409, "BUSY", "Уже выполняется анализ: одновременно выполняется только один.")
        except KeyError:
            return _error(404, "NOT_FOUND", "Загруженный файл не найден: загрузите документ заново.")
        return job.public()

    @app.get("/api/jobs")
    def jobs():
        return {"jobs": [job.public() for job in sorted(workspace.jobs.values(), key=lambda job: job.created_at, reverse=True)]}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        found = workspace.jobs.get(job_id)
        return found.public() if found else _error(404, "NOT_FOUND", "Задание не найдено.")

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        found = workspace.cancel(job_id)
        return found.public() if found else _error(404, "NOT_FOUND", "Задание не найдено.")

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def unknown(rest: str):
        return _error(404, "NOT_FOUND", "Нет такого метода API.")

    # ------------------------------------------------------------------ interface
    dist = config.ui_dist
    if dist is not None and (dist / "index.html").is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
        index = (dist / "index.html").read_text(encoding="utf-8")

        @app.get("/{rest:path}", response_class=HTMLResponse)
        def spa(rest: str):
            candidate = (dist / rest).resolve() if rest else None
            if candidate and candidate.is_file() and dist.resolve() in candidate.parents and candidate.suffix in (
                    ".svg", ".ico", ".png", ".webmanifest", ".txt"):
                return Response(candidate.read_bytes(), media_type=_media(candidate.suffix))
            return HTMLResponse(index)
    else:
        @app.get("/", response_class=HTMLResponse)
        def missing_ui():
            return HTMLResponse("<!doctype html><meta charset=utf-8><title>ReqSentinel AI</title><p>Интерфейс не собран. "
                                "Выполните <code>.venv/Scripts/python tools/node.py npm ci</code> и "
                                "<code>.venv/Scripts/python tools/node.py npm run build</code>; API доступен по /api/status.")

    return app


def _media(suffix: str) -> str:
    return {".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png",
            ".webmanifest": "application/manifest+json", ".txt": "text/plain; charset=utf-8"}[suffix]
