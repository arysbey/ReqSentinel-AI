"""Command line: `python -m reqsentinel review --input <требования> --output <отчёт>`."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from . import __version__
from .config import load_settings
from .errors import EXIT_INCOMPLETE, EXIT_OK, EXIT_USAGE, ConfigError, OutputError, ReqSentinelError
from .models import AnalysisRun


def write_atomic(path: Path, text: str) -> None:
    """Write through a temporary file in the target directory so a failed run never leaves a half-written report."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
            os.replace(temp_name, path)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise OutputError(f"Не удалось записать файл {path}: {exc.strerror or exc}",
                          "Проверьте путь в --output и права на запись.") from exc


def check_output(output: Path, input_path: Path) -> None:
    if output.exists() and output.is_dir():
        raise OutputError(f"Путь отчёта указывает на каталог: {output}", "Укажите в --output имя файла, например report.md.")
    try:
        same = output.resolve() == input_path.resolve()
    except OSError:
        same = False
    if same:
        raise OutputError("Путь отчёта совпадает с входным документом — исходный файл не перезаписывается.",
                          "Укажите в --output другой файл.")
    write_atomic(output.with_name(f".{output.name}.probe"), "")  # fail before spending model quota
    output.with_name(f".{output.name}.probe").unlink(missing_ok=True)


def write_bytes_atomic(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.replace(temp_name, path)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise OutputError(f"Не удалось записать файл {path}: {exc.strerror or exc}", "Проверьте путь и права на запись.") from exc


def save_extra(run: AnalysisRun, html_output: Path | None, pdf_output: Path | None, note: str | None = None) -> None:
    """HTML and PDF are built from the same `AnalysisRun` object as the Markdown report."""
    if html_output is not None:
        from .report.html import render_html

        write_atomic(html_output, render_html(run, note=note))
    if pdf_output is not None:
        from .report.pdf import render_pdf

        write_bytes_atomic(pdf_output, render_pdf(run, note=note))


def save_reports(run: AnalysisRun, output: Path, json_output: Path | None, html_output: Path | None = None,
                 pdf_output: Path | None = None) -> None:
    from .report.markdown import render_markdown

    report = render_markdown(run)
    if json_output is not None:  # the report is written last: its presence means the whole result was saved
        write_atomic(json_output, run.model_dump_json(indent=2))
    save_extra(run, html_output, pdf_output)
    write_atomic(output, report)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reqsentinel",
        description="ReqSentinel AI — статическая проверка документа требований до начала разработки.",
    )
    parser.add_argument("--version", action="version", version=f"reqsentinel {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="команда")
    review = commands.add_parser("review", help="проверить документ требований и записать отчёт")
    review.add_argument("--input", "-i", required=True, type=Path, help="путь к документу требований (.pdf, .md)")
    review.add_argument("--output", "-o", required=True, type=Path, help="путь к файлу отчёта (Markdown, на русском)")
    review.add_argument("--json-output", type=Path, default=None,
                        help="путь к машиночитаемой копии результата (по умолчанию — рядом с отчётом, расширение .json)")
    review.add_argument("--no-json", action="store_true", help="не записывать JSON-копию результата")
    review.add_argument("--html-output", type=Path, default=None, help="дополнительно записать отчёт в HTML (тот же результат)")
    review.add_argument("--pdf-output", type=Path, default=None, help="дополнительно записать отчёт в PDF (тот же результат)")
    review.add_argument("--model", default=None, help="модель Gemini (иначе GEMINI_MODEL или значение по умолчанию)")
    review.add_argument("--env-file", type=Path, default=None, help="файл с переменными окружения (по умолчанию ./.env)")
    review.add_argument("--trace-dir", type=Path, default=None,
                        help="каталог для записи запросов и сырых ответов модели (для аудита и replay)")
    review.add_argument("--resume", action="store_true",
                        help="вместе с --trace-dir: не запрашивать заново ответы, уже полученные в прерванном живом прогоне")
    review.add_argument("--replay", type=Path, default=None, metavar="DIR",
                        help="не обращаться к модели, а воспроизвести ответы из каталога трассировки прежнего живого прогона")
    review.add_argument("--no-fallback", action="store_true",
                        help="не переключаться на резервные модели: при недоступности основной прогон останавливается")
    review.add_argument("--quiet", "-q", action="store_true", help="не печатать ход выполнения")
    render = commands.add_parser("render", help="перерисовать сохранённый результат (report.json) в md, html, pdf или json "
                                                "без нового анализа и без обращений к модели")
    render.add_argument("--from", dest="source", required=True, type=Path, help="сохранённый результат прогона (report.json)")
    render.add_argument("--output", "-o", required=True, type=Path, action="append",
                        help="файл отчёта; формат по расширению .md, .html, .pdf, .json (можно указать несколько раз)")
    serve = commands.add_parser("serve", help="запустить локальный веб-интерфейс (только 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8765, help="порт (по умолчанию 8765)")
    serve.add_argument("--host", default="127.0.0.1", help="только локальный адрес: 127.0.0.1 или localhost")
    serve.add_argument("--allow-live", action="store_true",
                       help="разрешить живой анализ (Gemini) по явному подтверждению в интерфейсе; без флага модель не вызывается")
    serve.add_argument("--env-file", type=Path, default=None, help="файл с переменными окружения (по умолчанию ./.env)")
    return parser


def _render(args: argparse.Namespace) -> int:
    from .report.markdown import render_markdown
    from .web.registry import load_saved, provenance_note

    if not args.source.is_file():
        raise ConfigError(f"Файл результата не найден: {args.source}", "Укажите report.json сохранённого прогона.")
    entry = load_saved(args.source)
    if entry.run is None:
        raise ConfigError(f"Результат не читается: {entry.error}", "Проверьте, что это report.json прогона ReqSentinel.")
    note = provenance_note(entry)
    for output in args.output:
        check_output(output, args.source)
        suffix = output.suffix.lower()
        if suffix == ".md":
            write_atomic(output, render_markdown(entry.run, note=note))
        elif suffix == ".json":
            write_atomic(output, entry.run.model_dump_json(indent=2))
        elif suffix in (".html", ".htm"):
            save_extra(entry.run, output, None, note)
        elif suffix == ".pdf":
            save_extra(entry.run, None, output, note)
        else:
            raise ConfigError(f"Неизвестный формат файла: {output.name}", "Используйте расширение .md, .html, .pdf или .json.")
        print(f"Записано: {output}", file=sys.stderr)
    return EXIT_OK


def _serve(args: argparse.Namespace) -> int:
    if args.host not in ("127.0.0.1", "localhost"):
        raise ConfigError(f"Адрес {args.host} не разрешён: интерфейс слушает только 127.0.0.1 или localhost и доступен "
                          "только на этом компьютере.", "Используйте --host 127.0.0.1.")
    import uvicorn

    from .web.app import WebConfig, create_app

    settings = load_settings(args.env_file)
    app = create_app(WebConfig(settings=settings, allow_live=args.allow_live))
    mode = "живой анализ разрешён по подтверждению" if args.allow_live else "без обращений к модели (живой режим выключен)"
    print(f"ReqSentinel AI: http://{args.host}:{args.port}/ — {mode}. Остановка: Ctrl+C.", file=sys.stderr, flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", access_log=False)
    return EXIT_OK


def _review(args: argparse.Namespace) -> int:
    from .pipeline.run import analyse

    settings = load_settings(args.env_file, args.model)
    if args.no_fallback:
        settings.fallback_models = []
    output: Path = args.output
    json_output = None if args.no_json else (args.json_output or output.with_suffix(".json"))
    if json_output is not None and json_output.resolve() == output.resolve():
        json_output = output.with_name(output.name + ".json")
    check_output(output, args.input)
    for extra in (json_output, args.html_output, args.pdf_output):
        if extra is not None:
            check_output(extra, args.input)

    def progress(message: str) -> None:
        if not args.quiet:
            print(message, file=sys.stderr, flush=True)

    if args.replay is not None:
        from .llm.mock import ReplayProvider

        provider = ReplayProvider(args.replay)
        settings.min_interval_s = 0
    else:
        if not Path(args.input).exists():  # report a wrong path before complaining about the key
            from .ingest import load_document

            load_document(args.input)
        from .llm.gemini import GeminiProvider

        provider = GeminiProvider(settings, notify=progress)
    progress(f"Режим: {provider.mode}. Модель: {provider.model}.")
    if args.resume and args.trace_dir is None:
        raise ConfigError("Параметр --resume работает только вместе с --trace-dir.", "Добавьте --trace-dir <каталог>.")
    run = analyse(args.input, settings, provider, trace_dir=args.trace_dir, resume=args.resume, progress=progress)
    save_reports(run, output, json_output, args.html_output, args.pdf_output)
    progress(f"Отчёт записан: {output}" + (f"\nJSON-копия: {json_output}" if json_output else "")
             + (f"\nHTML: {args.html_output}" if args.html_output else "") + (f"\nPDF: {args.pdf_output}" if args.pdf_output else ""))
    if run.passport.incomplete_reasons:
        progress("ВНИМАНИЕ: анализ выполнен не полностью — см. паспорт прогона и раздел «Итог».")
        return EXIT_INCOMPLETE
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # legacy Windows code pages must not crash on «✓» or «…»
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_USAGE
    try:
        if args.command == "review":
            return _review(args)
        if args.command == "serve":
            return _serve(args)
        if args.command == "render":
            return _render(args)
        parser.error(f"неизвестная команда: {args.command}")
    except ReqSentinelError as exc:
        print(f"ОШИБКА {exc.render()}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("Прервано пользователем. Отчёт не записан.", file=sys.stderr)
        return 130
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
