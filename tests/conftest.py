"""Shared test helpers. Unit tests never call a real model: they use `MockProvider` with scripted answers."""
from __future__ import annotations

import io
import os
import socket
import uuid
from pathlib import Path

import httpx
import pytest

from reqsentinel.config import Settings
from reqsentinel.llm.mock import MockProvider
from reqsentinel.pipeline.wire import Aspect, Dimension

FIXTURES = Path(__file__).parent / "fixtures"
PASS_ALL = {name: "PASS" for name in ("necessary", "appropriate", "unambiguous", "complete", "singular", "feasible",
                                      "verifiable", "correct", "conforming")}
# A set pass that really examined everything says so: every logic dimension and every interface aspect is reported.
# Fixtures that omit them describe an incomplete answer, which the readiness decision discloses as a coverage gap.
ALL_DIMENSIONS = [{"dimension": dimension.value, "checked": True, "note": ""} for dimension in Dimension]
ALL_ASPECTS = [{"aspect": aspect.value, "status": "ok", "note": ""} for aspect in Aspect]


def pytest_configure(config):
    """`--basetemp=.cache/pytest-tmp` needs its parent to exist; a fresh clone has no .cache directory yet."""
    (Path(config.rootpath) / ".cache").mkdir(exist_ok=True)


def pytest_addoption(parser):
    parser.addoption("--run-live", action="store_true", default=False, help="выполнить тесты с реальными вызовами LLM")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-live"):
        return
    skip = pytest.mark.skip(reason="живые тесты запускаются только с --run-live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def settings() -> Settings:
    return Settings(api_key="test-key-not-real", min_interval_s=0, max_retries=2, review_batch_size=4, fallback_models=[])


def cashback_answers(stage: str, system: str, prompt: str) -> dict:
    """Scripted model answers for tests/fixtures/loyalty_cashback.md, including deliberately bad candidates."""
    if stage == "extract":
        return {
            "requirements": [
                {"block_ids": ["B004"], "original_id": None, "kind": "business_goal", "statement": "Начислять кэшбэк за покупки по карте."},
                {"block_ids": ["B006"], "original_id": "FR-1", "kind": "functional", "statement": "Кэшбэк 1 % от суммы покупки."},
                {"block_ids": ["B007"], "original_id": "FR-2", "kind": "functional", "statement": "Кэшбэк начисляется быстро."},
                {"block_ids": ["B008"], "original_id": "FR-3", "kind": "functional", "statement": "Лимит кэшбэка 5 000 ₸ в месяц."},
                {"block_ids": ["B009"], "original_id": "FR-9", "kind": "functional", "statement": "Кэшбэк за месяц не ограничен."},
                {"block_ids": ["B011"], "original_id": None, "kind": "non_functional", "statement": "Сервис должен быть удобным."},
                {"block_ids": ["B014"], "original_id": None, "kind": "acceptance_criterion", "statement": "Покупка 10 000 ₸ даёт 100 ₸ кэшбэка."},
                {"block_ids": ["B999"], "original_id": None, "kind": "functional", "statement": "Выдуманное требование."},
            ],
            "other_blocks": [{"block_id": "B002", "role": "context"}],
        }
    if stage.startswith("review_"):
        asked = [line.split('"')[1] for line in prompt.splitlines() if line.startswith("<requirement id=")]
        batch = prompt.split("individually: ", 1)[1].split(".", 1)[0].split(", ")
        assert set(batch) <= set(asked)
        reviews, findings = [], []
        for requirement_id in batch:
            statuses = dict(PASS_ALL)
            if requirement_id == "REQ-003":  # FR-2 "быстро": a properly evidenced finding
                statuses["verifiable"] = "FAIL"
                findings.append({
                    "requirement_id": "REQ-003", "criterion": "verifiable", "type": "unverifiable", "severity": "major",
                    "title": "Срок начисления не измерим", "explanation": "Слово «быстро» не задаёт проверяемого срока.",
                    "evidence": [{"block_id": "B007", "quote": "начисляется  быстро после покупки"}],
                    "impact": "Тестировщик не может определить критерий прохождения.", "suggestion": "Указать срок в секундах.",
                    "owner_question": {"question": "За какое время должен начисляться кэшбэк?", "options": ["5 секунд", "1 минута"],
                                       "acceptance_scenario": "Провести покупку и замерить время до начисления."},
                    "confidence": 0.9,
                })
            if requirement_id == "REQ-002":  # fabricated quotation: must be rejected
                statuses["correct"] = "FAIL"
                findings.append({
                    "requirement_id": "REQ-002", "criterion": "correct", "type": "incorrect", "severity": "critical",
                    "title": "Выдуманная цитата", "explanation": "Этого текста нет в документе.",
                    "evidence": [{"block_id": "B006", "quote": "кэшбэк составляет 15 % от суммы"}],
                    "impact": "—", "suggestion": "—", "owner_question": None, "confidence": 0.9,
                })
            if requirement_id == "REQ-006":  # right quote, wrong block id: must be re-anchored
                statuses["verifiable"] = "FAIL"
                findings.append({
                    "requirement_id": "REQ-006", "criterion": "verifiable", "type": "unverifiable", "severity": "minor",
                    "title": "«Удобный» не проверяется", "explanation": "Субъективная характеристика без метрики.",
                    "evidence": [{"block_id": "B002", "quote": "Сервис кэшбэка должен быть удобным"}],
                    "impact": "Нет критерия приёмки.", "suggestion": "Задать метрику.", "owner_question": None, "confidence": 0.4,
                })
            reviews.append({"requirement_id": requirement_id, "statuses": statuses})
        return {"reviews": reviews, "findings": findings}
    if stage == "set_review":
        return {
            "assessments": [
                {"criterion": "set_consistent", "status": "FAIL", "note": "Есть противоречие по лимиту."},
                {"criterion": "set_complete", "status": "FAIL", "note": "Не описаны возвраты."},
                {"criterion": "set_feasible", "status": "PASS", "note": "Осуществимо."},
                {"criterion": "set_comprehensible", "status": "PASS", "note": "Понятно."},
                {"criterion": "set_validatable", "status": "PASS", "note": "Есть критерий приёмки."},
                {"criterion": "set_traceable", "status": "PASS", "note": "Идентификаторы есть."},
                {"criterion": "set_ranked", "status": "NOT_APPLICABLE", "note": "Приоритеты не требуются."},
                {"criterion": "set_modifiable", "status": "PASS", "note": "Дублирования нет."},
            ],
            "findings": [
                {"criterion": "set_consistent", "type": "contradiction", "severity": "critical",
                 "title": "Лимит кэшбэка задан и отменён", "explanation": "FR-3 вводит месячный лимит, FR-4 его отрицает.",
                 "requirement_ids": ["REQ-004", "REQ-404"],
                 "evidence": [{"block_id": "B008", "quote": "Максимальный кэшбэк за календарный месяц составляет 5 000 ₸"},
                              {"block_id": "B009", "quote": "Кэшбэк за месяц не ограничен"}],
                 "inspected_scope": None, "impact": "Невозможно реализовать оба правила.", "suggestion": "Оставить одно правило.",
                 "owner_question": {"question": "Действует ли месячный лимит кэшбэка?", "options": ["Да, 5 000 ₸", "Нет"],
                                    "acceptance_scenario": "Набрать покупок на 600 000 ₸ и проверить начисление."},
                 "confidence": 0.95},
                {"criterion": "set_consistent", "type": "contradiction", "severity": "critical",
                 "title": "Противоречие с одной цитатой", "explanation": "Заявлено противоречие, но место указано одно.",
                 "requirement_ids": ["REQ-002"], "evidence": [{"block_id": "B006", "quote": "1 % от суммы каждой покупки"}],
                 "inspected_scope": None, "impact": "—", "suggestion": "—", "owner_question": None, "confidence": 0.8},
                {"criterion": "set_complete", "type": "omission", "severity": "major",
                 "title": "Не описан возврат покупки", "explanation": "Нет правила для кэшбэка при возврате покупки.",
                 "requirement_ids": ["REQ-002"], "evidence": [{"block_id": "B006", "quote": "от суммы каждой покупки"}],
                 "inspected_scope": None, "impact": "Кэшбэк может остаться после возврата.", "suggestion": "Добавить правило возврата.",
                 "owner_question": None, "confidence": 0.7},
            ],
        }
    if stage == "set_acceptance":
        return {"checks": [], "findings": []}
    if stage == "set_logic":
        return {"pairs": [], "dimensions": [dict(item) for item in ALL_DIMENSIONS], "findings": []}
    if stage == "set_logic_followup":  # the follow-up for skipped pairs answers nothing either: they stay unconfirmed
        return {"pairs": [], "dimensions": [], "findings": []}
    if stage == "consolidate":  # no two accepted cashback findings are the same problem
        return {"groups": []}
    if stage.startswith("critic_"):
        return supporting_critic(prompt)
    raise AssertionError(f"unexpected stage {stage}")


# Impact facts the scripted critic attaches to the cashback candidates. They reproduce the severities the fixture was
# written for (contradiction of a money limit → critical; untestable / unimplementable rule → major; wording → minor).
CRITIC_IMPACT = {
    "Лимит кэшбэка задан и отменён": {"conflicting_obligations": True, "blocks_implementation": True,
                                      "customer_or_money_impact": True, "core_business_flow": True},
    "Срок начисления не измерим": {"blocks_testing": True},
    "Не описан возврат покупки": {"blocks_implementation": True},
}


def critic_candidates(prompt: str) -> list[tuple[str, str]]:
    """(candidate id, title) pairs of the candidates shown to the critic, in prompt order."""
    pairs, current = [], None
    for line in prompt.splitlines():
        if line.startswith('<candidate id="'):
            current = line.split('"')[1]
        elif current and line.startswith("title: "):
            pairs.append((current, line.removeprefix("title: ")))
            current = None
    return pairs


def supporting_critic(prompt: str, verdicts: dict[str, dict] | None = None) -> dict:
    """A critic that confirms every candidate as a defect unless `verdicts` (by title) says otherwise."""
    answers = []
    for candidate_id, heading in critic_candidates(prompt):
        answer = {"candidate_id": candidate_id, "verdict": "SUPPORTED", "category": "defect",
                  "reasoning": "Цитаты подтверждают утверждение; опровержения в документе нет.",
                  "counter_evidence": [], "duplicate_of": None, "impact": CRITIC_IMPACT.get(heading, {}), "owner_question": None,
                  # stage 5О: the scripted critic also shows why the claim is material (two diverging readings); a test
                  # about the protocol itself overrides this record
                  "materiality": {"obligation": "Обязательство процитированного требования",
                                  "consequence": "Реализация и проверка процитированного требования дают разный наблюдаемый результат.",
                                  "interpretations": ["Первое прочтение процитированного требования",
                                                      "Второе прочтение процитированного требования"],
                                  "blocking": False, "disposition": "confirmed_defect"}}
        override = (verdicts or {}).get(heading, {})
        answer.update(override)
        if answer["verdict"] not in ("SUPPORTED", "REQUIRES_CLARIFICATION") and "materiality" not in override:
            answer["materiality"] = None  # a refuting or duplicate verdict carries no materiality record
        answers.append(answer)
    return {"verdicts": answers}


def _loopback(host) -> bool:
    return not isinstance(host, str) or host in ("", "::1", "localhost", "testserver") or host.startswith("127.")


@pytest.fixture(scope="session")
def _session_ledgers(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("paid-ledgers")


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, request, _session_ledgers):
    """No test inherits the developer's credentials, model settings or `.env`, and none can reach the network.

    Two independent network guards: httpx's real transport refuses every request, and every socket refuses to connect
    (or resolve a name) outside the loopback interface — local test servers still work. A paid provider built without
    an explicit ledger writes to a per-test file outside the project, never to artifacts/cost.

    Live tests (`--run-live`) are the only exception: they need the real key and the real transport.
    """
    if request.config.getoption("--run-live") and "live" in request.keywords:
        return
    for name in list(os.environ):
        if name.startswith(("GEMINI_", "REQSENTINEL_", "GOOGLE_", "ANTHROPIC_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REQSENTINEL_NO_DOTENV", "1")
    # stage 5П: scripted answers written before the whole-document pass do not include it; its own tests turn it on
    monkeypatch.setenv("REQSENTINEL_WHOLE_DOCUMENT", "0")

    def refuse(self, request):
        raise AssertionError(f"unit tests must not open network connections (attempted {request.url.host})")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    real_connect, real_connect_ex, real_resolve = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def connect(self, address):
        if not _loopback(address[0] if isinstance(address, tuple) else address):
            raise AssertionError(f"unit tests must not open network connections (socket to {address})")
        return real_connect(self, address)

    def connect_ex(self, address):
        if not _loopback(address[0] if isinstance(address, tuple) else address):
            raise AssertionError(f"unit tests must not open network connections (socket to {address})")
        return real_connect_ex(self, address)

    def resolve(host, *args, **kwargs):
        if not _loopback(host.decode() if isinstance(host, bytes) else host):
            raise AssertionError(f"unit tests must not resolve network names ({host})")
        return real_resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    ledger = _session_ledgers / f"{uuid.uuid4().hex}.jsonl"
    monkeypatch.setattr("reqsentinel.llm.factory.default_ledger_path", lambda root=None: ledger)


@pytest.fixture
def cashback_provider() -> MockProvider:
    return MockProvider(cashback_answers)


def make_pdf(pages: list[list[tuple[str, int]]], password: str | None = None, scanned: bool = False) -> bytes:
    """Build a small text PDF with pypdf: each page is a list of (line, font size). Latin text only (Helvetica).

    `scanned=True` adds a full-page image to every page, as a scanner would.
    """
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica"), NameObject("/Encoding"): NameObject("/WinAnsiEncoding")})
    font_ref = writer._add_object(font)
    for lines in pages:
        page = writer.add_blank_page(width=595, height=842)
        commands = []
        y = 800
        for text, size in lines:
            escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"BT /F1 {size} Tf 1 0 0 1 50 {y} Tm ({escaped}) Tj ET")
            y -= size + 8
        stream = DecodedStreamObject()
        stream.set_data("\n".join(commands).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})})
        if scanned:
            image = DecodedStreamObject()
            image.set_data(b"\x80")
            image.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                          NameObject("/Width"): NumberObject(1), NameObject("/Height"): NumberObject(1),
                          NameObject("/ColorSpace"): NameObject("/DeviceGray"), NameObject("/BitsPerComponent"): NumberObject(8)})
            resources[NameObject("/XObject")] = DictionaryObject({NameObject("/Im1"): writer._add_object(image)})
        page[NameObject("/Resources")] = resources
    if password:
        writer.encrypt(password)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()
