"""Narrowing a published claim to the part a later check kept, consistently in every field the reader sees.

The critic (an accepted candidate with a refuted or unproven part) and the repeat check (an item that partly repeats
others) return a restatement: title, explanation, consequence, proposal, owner question, and the removed part named as
it appears in the original wording. Code decides whether to trust it — length is not the test of meaning:
- every removed fragment must be traceable to the original wording (otherwise it is ignored);
- the restated text may not introduce numbers or identifiers the original does not contain, and most of its words must
  come from the original (it may remove, never add a claim);
- the restated explanation may not still state a removed fragment.
Then every derived field is checked against the removed part (`mentions`): a field that still states it is replaced by
the restated one or, when there is none, dropped (options, acceptance scenario, proposal, the whole owner question);
"why it matters" always follows the published consequence; a quotation that supports only the removed part leaves the
published evidence (kept in `original_wording.evidence`) when the finding keeps enough evidence without it. The original
wording is kept in full for the audit trail. `sweep` repeats the derived-field check at the end of the run, because a
later step (a merge carrying an owner question over) can bring a removed part back.
"""
from __future__ import annotations

import math
import re

from ..analysis.rules import stems
from ..models import Evidence, Finding, FindingType, OriginalWording, OwnerQuestion
from ..textnorm import normalize
from .wire import WireRestatement

NARROW_SLACK = 1.15  # a restatement may be at most this much longer than the original (plus a little) — a backstop only
OWN_WORDS = 0.6  # share of the restated explanation's words that must occur in the original wording (or its context)
TRACEABLE = 0.6  # share of a removed fragment's words that must occur in the original wording
MENTION = 0.6  # share of a fragment's distinctive words that marks a field as still stating it
_NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*(?![\w])")
_IDENT = re.compile(r"`([^`]{2,60})`|\b([A-Za-z_][A-Za-z0-9_.\-]*[A-Za-z0-9_])\b")
TWO_PLACES = (FindingType.CONTRADICTION, FindingType.INCONSISTENCY)


def keys(text: str | None) -> set[str]:
    """Numbers of two or more digits and identifiers (latin names, `code`): the tokens a rephrasing cannot invent."""
    text = text or ""
    found = {number.replace(",", ".") for number in _NUMBER.findall(text) if len(re.sub(r"\D", "", number)) >= 2}
    for quoted, name in _IDENT.findall(text):
        value = (quoted or name).strip().casefold()
        if len(value) >= 3:
            found.add(value)
    return found


def words(text: str | None) -> set[str]:
    return stems(text or "")


def _norm(text: str | None) -> str:
    return " ".join(normalize(text or "").split())


def mentions(text: str | None, fragment: str, kept: str = "") -> bool:
    """Whether `text` still states the removed `fragment`, beyond what the kept claim `kept` also says."""
    if not text or not fragment.strip():
        return False
    norm_fragment = _norm(fragment)
    if len(norm_fragment) >= 8 and norm_fragment in _norm(text):
        return True
    distinct_keys = keys(fragment) - keys(kept)
    if distinct_keys & keys(text):
        return True
    distinct = words(fragment) - words(kept)
    hit = distinct & words(text)
    return len(distinct) >= 2 and len(hit) >= max(2, math.ceil(MENTION * len(distinct)))


def traceable(fragment: str, original: str) -> bool:
    norm_fragment = _norm(fragment)
    if len(norm_fragment) >= 4 and norm_fragment in _norm(original):
        return True
    own = words(fragment)
    return bool(own) and keys(fragment) <= keys(original) and \
        len(own & words(original)) >= math.ceil(TRACEABLE * len(own))


def _original_text(finding: Finding) -> str:
    parts = [finding.title, finding.explanation, finding.impact or "", finding.suggestion or ""]
    if finding.owner_question is not None:
        question = finding.owner_question
        parts += [question.question, *question.options, question.acceptance_scenario or ""]
    return "\n".join(parts)


def _new_content(text: str | None, source: str, wording: bool = True) -> bool:
    """True when `text` states something the source does not: an unknown number or identifier, or (`wording`) mostly
    new words. Titles, consequences and questions are only held to the first test: they summarise, the explanation is
    the claim."""
    if not text:
        return False
    if keys(text) - keys(source):
        return True
    if not wording:
        return False
    own = words(text)
    return bool(own) and len(own & words(source)) < math.ceil(OWN_WORDS * len(own))


_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_ABBREVIATION = re.compile(r"(?:^|\s)[^\W\d_]{1,3}\.$")  # «См.», «см.», «т.е.»: not the end of a sentence


def _sentences(text: str) -> list[str]:
    pieces: list[str] = []
    for piece in _SENTENCE.split(text):
        if pieces and (len(pieces[-1]) <= 5 or (_ABBREVIATION.search(pieces[-1])
                                               and pieces[-1].split()[-1][:1].islower())):
            pieces[-1] = f"{pieces[-1]} {piece}"  # a short abbreviation belongs to what follows it
        else:
            pieces.append(piece)
    return pieces


def without_labels(restatement: WireRestatement, labels: set[str]) -> WireRestatement:
    """The restatement without the sentences that point at request-local item labels (`C07`, `[C15]`).

    The labels exist only inside one request: they mean nothing to the reader, and they are not claims about the
    document, so `narrow` must not refuse a restatement for "inventing" them (live dev run of stage 5Ж: both partial
    repeats were refused only because the text said "covered by C15"). Whole sentences are dropped, nothing is
    rewritten; the rest is checked by `narrow` as usual, so a restatement can only lose text here, never gain it."""
    names = sorted({label.strip().casefold() for label in labels if label and label.strip()}, key=len, reverse=True)
    if not names:
        return restatement
    label = re.compile(r"(?<![\w])(?:" + "|".join(re.escape(name) for name in names) + r")(?![\w])", re.IGNORECASE)

    def strip(text: str | None) -> str | None:
        if not text or not label.search(text):
            return text
        kept = [sentence for sentence in _sentences(_clean(text)) if not label.search(sentence)]
        return " ".join(kept) or None

    update: dict = {"explanation": strip(restatement.explanation) or "",
                    "title": None if restatement.title and label.search(restatement.title) else restatement.title,
                    "consequence": strip(restatement.consequence), "suggestion": strip(restatement.suggestion)}
    question = restatement.owner_question
    if question is not None:
        update["owner_question"] = question.model_copy(update={
            "question": strip(question.question) or "",
            "options": [option for option in question.options if not label.search(option)],
            "acceptance_scenario": strip(question.acceptance_scenario)})
    return restatement.model_copy(update=update)


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _question(wire, impact: str | None) -> OwnerQuestion | None:
    if wire is None or len(_clean(wire.question)) < 5:
        return None
    return OwnerQuestion(question=_clean(wire.question), options=[_clean(option) for option in wire.options if _clean(option)],
                         acceptance_scenario=_clean(wire.acceptance_scenario) or None, why_it_matters=impact)


def narrow(finding: Finding, restatement: WireRestatement, by: str, note: str, context: str = "") -> str | None:
    """Apply a restatement. Returns None when it was applied, otherwise the reason it was refused (Russian, for the
    finding's notes); a refused restatement leaves the finding exactly as it was. `context`: other text the restatement
    may legitimately draw words from (the critic's reasoning and counter-quotations), never new numbers or names."""
    source = _original_text(finding)
    allowed = f"{source}\n{context}"
    explanation = _clean(restatement.explanation)
    title = _clean(restatement.title)
    consequence = _clean(restatement.consequence)
    if len(explanation) < 10:
        return "переформулировка пустая"
    if len(explanation) > len(finding.explanation) * NARROW_SLACK + 40:
        return "переформулировка длиннее исходной"
    removed = [_clean(item) for item in restatement.removed if _clean(item)]
    removed = [item for item in dict.fromkeys(removed) if traceable(item, source)]
    if _new_content(explanation, allowed) or _new_content(consequence, allowed, wording=False):
        return "переформулировка добавляет утверждения, которых нет в исходной формулировке"
    if any(len(_norm(item)) >= 8 and _norm(item) in _norm(explanation) for item in removed):
        return "переформулировка сохраняет часть, названную убранной"
    if not (3 <= len(title) <= len(finding.title) * 1.3 + 20) or _new_content(title, allowed, wording=False):
        title = ""  # the restated title is not usable: the original title stays, if it does not state the removed part
    kept = f"{title or finding.title} {explanation}"
    dropped_keys = sorted(keys(f"{finding.title} {finding.explanation}") - keys(kept))
    if not title and any(mentions(finding.title, item, explanation) for item in [*removed, *dropped_keys]):
        return "исходный заголовок называет убранную часть, а пригодного нового заголовка нет"
    original = OriginalWording(
        title=finding.title, explanation=finding.explanation, impact=finding.impact, suggestion=finding.suggestion,
        owner_question=finding.owner_question.model_copy(deep=True) if finding.owner_question else None)
    if finding.original_wording is None:
        finding.original_wording = original
    record = finding.original_wording
    record.narrowed_by.append(by)
    record.removed = list(dict.fromkeys([*record.removed, *removed, *dropped_keys]))
    finding.explanation = explanation
    if title:
        finding.title = title
    if consequence and finding.impact and len(consequence) <= len(finding.impact) * NARROW_SLACK + 40:
        finding.impact = consequence
    suggestion = _clean(restatement.suggestion)
    if suggestion and not _new_content(suggestion, allowed, wording=False) and not _states_removed(suggestion, finding):
        finding.suggestion = suggestion
    question = _question(restatement.owner_question, finding.impact)  # options are proposals: only the question is checked
    if question is not None and not _new_content(question.question, allowed, wording=False) \
            and not _states_removed(question.question, finding):
        finding.owner_question = question
    finding.verification_notes.append(note)
    consistent(finding)
    return None


def _states_removed(text: str | None, finding: Finding) -> bool:
    record = finding.original_wording
    if record is None or not text:
        return False
    kept = f"{finding.title} {finding.explanation}"
    return any(mentions(text, item, kept) for item in record.removed)


def consistent(finding: Finding) -> list[str]:
    """Make every derived field of a narrowed finding agree with its published claim. Returns what was changed."""
    record = finding.original_wording
    if record is None:
        return []
    changed: list[str] = []
    if _states_removed(finding.impact, finding):
        finding.impact = None
        changed.append("последствие")
    if _states_removed(finding.suggestion, finding):
        finding.suggestion = None
        changed.append("предложение по исправлению")
    question = finding.owner_question
    if question is not None:
        if _states_removed(question.question, finding):
            finding.owner_question = None
            changed.append("вопрос владельцу")
        else:
            kept_options = [option for option in question.options if not _states_removed(option, finding)]
            if len(kept_options) != len(question.options):
                question.options = kept_options
                changed.append("варианты решения")
            if _states_removed(question.acceptance_scenario, finding):
                question.acceptance_scenario = None
                changed.append("сценарий приёмки")
            if question.why_it_matters != finding.impact:
                question.why_it_matters = finding.impact  # "why it matters" is the published consequence, not a snapshot
    moved = _support_of_removed(finding)
    if moved:
        record.evidence.extend(moved)
        finding.evidence = [item for item in finding.evidence if all(item is not other for other in moved)]
        changed.append(f"опоры только убранной части: {len(moved)}")
    if changed:
        finding.verification_notes.append(
            "Согласовано с сокращённой формулировкой: убраны поля, которые повторяли убранную часть ("
            + ", ".join(changed) + "); исходные значения — в JSON-результате, поле original_wording.")
    return changed


def _support_of_removed(finding: Finding) -> list[Evidence]:
    """Verified quotations that support only the removed part: they mention it and share none of the kept claim's numbers
    or identifiers. Moved out only while the finding keeps enough evidence (two places for a contradiction)."""
    record = finding.original_wording
    if record is None or not record.removed:
        return []
    kept = f"{finding.title} {finding.explanation}"
    kept_keys = keys(kept)
    verified = [item for item in finding.evidence if item.verified and item.span is not None]
    candidates = [item for item in verified
                  if any(mentions(item.span.quote, fragment, kept) for fragment in record.removed)
                  and not (keys(item.span.quote) & kept_keys) and not (words(item.span.quote) & words(finding.explanation)
                                                                        - words(" ".join(record.removed)))]
    rest = [item for item in verified if all(item is not other for other in candidates)]
    places = {item.span.block_id for item in rest}
    needed = 2 if finding.type in TWO_PLACES else 1
    return candidates if candidates and len(places) >= needed else []


def sweep(findings: list[Finding]) -> int:
    """End of run: every narrowed published finding is made consistent again (a later merge may have carried a field
    back). Returns the number of findings changed."""
    return sum(bool(consistent(finding)) for finding in findings if finding.original_wording is not None)
