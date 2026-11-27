"""Narrowing a published claim to the part a later check kept, consistently in every field the reader sees.

The critic (an accepted candidate with a refuted or unproven part) and the repeat check (an item that partly repeats
others) return a restatement: title, explanation, consequence, proposal, owner question, and the removed part named as
it appears in the original wording. Code decides whether to trust it (stage 5З — the document is the only factual
authority, the critic's reasoning is a hypothesis, and lexical overlap is no proof of meaning):
- the restated claim (title and explanation) must be a deletion of the published wording (`derivation`): every sentence
  is a sentence of it with words deleted in order, keeping its negations and every condition, time or scope marker;
- the restated explanation may delete only what the check named as removed (plus connectors and function words): an
  unexplained deletion can drop an actor, a quantity or an exception (stage 5И);
- the derived fields (consequence, proposal, owner question, options, acceptance scenario) may only be their own previous
  text with words deleted (`_deletion_of`, stage 5И): a shared vocabulary can still reverse a relation or move a
  condition, a deletion of the field's own text cannot add one;
- a refused restatement that named the removed part is replaced by code's own verbatim cut (`cut`); a refused text's
  new propositions are kept as hypotheses of the check (`Finding.proposed_claims`), never published in the finding;
- a critic's refuted part that cannot be separated stays in the text but is flagged (`flag_unconfirmed`): it is listed,
  the card says it is not a finding of the report, and the fields stating it (the consequence included) are removed and
  quoted in the notes; a part the critic disputed without naming it verbatim marks the whole wording (`flag_disputed`).
  Such an item is never a confirmed defect (`Finding.assurance`), never critical, never fails a criterion on its own.
Then every derived field is checked against the removed part (`mentions`): a field that still states it is dropped;
"why it matters" always follows the published consequence; a quotation that supports only the removed part leaves the
published evidence (kept in `original_wording.evidence`) when the finding keeps enough evidence without it. The original
wording is kept in full for the audit trail. `sweep` repeats the derived-field check at the end of the run, because a
later step (a merge carrying an owner question over) can bring a removed part back.
"""
from __future__ import annotations

import math
import re

from ..analysis.rules import stems
from ..models import Category, Evidence, Finding, FindingType, OriginalWording, OwnerQuestion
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


_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_ABBREVIATION = re.compile(r"(?:^|\s)[^\W\d_]{1,3}\.$")  # «См.», «см.», «т.е.»: not the end of a sentence


_QUOTED = re.compile(r"«[^«»]{0,200}»|`[^`]{0,200}`|\"[^\"]{0,200}\"|“[^“”]{0,200}”")
_HELD = "⁠"  # stands for a space inside a quotation while the text is split into sentences
_ABBREVIATIONS = {"см", "т", "д", "п", "пп", "ст", "рис", "табл", "стр", "гл", "др", "пр", "напр", "тыс", "млн", "млрд",
                  "руб", "тг", "г", "гг", "ул", "им", "ср", "etc", "vs", "cf", "fig", "sec"}  # go on whatever follows


def _sentences(text: str) -> list[str]:
    """The sentences of `text`.

    Stage 5К (both defects refused valid deletions in the official run of 5И, so partial repeats stayed published):
    - a full stop inside a quotation («#### 404. Unsuccessful — …») does not end a sentence;
    - a short last word is an abbreviation («см.», «т.е.») only when the text goes on in lower case or with a digit:
      «…или оба. Не определено…» is two sentences."""
    held = _QUOTED.sub(lambda match: re.sub(r"\s", _HELD, match.group(0)), text)
    pieces: list[str] = []
    for piece in _SENTENCE.split(held):
        last = pieces[-1].split()[-1] if pieces and pieces[-1].split() else ""
        goes_on = piece[:1].islower() or piece[:1].isdigit() or last.rstrip(".").lower() in _ABBREVIATIONS
        if pieces and (len(pieces[-1]) <= 5 or (_ABBREVIATION.search(pieces[-1]) and goes_on and last[:1].islower())):
            pieces[-1] = f"{pieces[-1]} {piece}"  # a short abbreviation belongs to what follows it
        else:
            pieces.append(piece)
    return [piece.replace(_HELD, " ") for piece in pieces]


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


# --------------------------------------------------------------------------- stage 5З: narrowing only by deletion
#
# The document is the only factual authority; the critic's reasoning is a hypothesis about it. A narrowed claim may
# therefore only be the published wording with parts deleted — never words, numbers, actors or relations taken from
# the critic, and never a shared vocabulary judged "close enough". `derivation` is the test: every sentence of the new
# text must be a sentence of the current wording with words deleted, in the original order (so actors and relations
# cannot be swapped), without dropping a negation of a clause it keeps or any condition, time or scope marker of the
# sentence (dropping "после трёх попыток" or "только" widens the claim). Lexical overlap is used only to tell a
# paraphrase from a new proposition when the text is refused: a new proposition is kept as a hypothesis of the check
# (`Finding.proposed_claims`), never published as part of the finding.

_TOKEN = re.compile(r"[A-Za-zА-Яа-яЁё]+|\d+(?:[.,]\d+)*|[,;:()—–]")
_BOUNDARY = set(",;:()—–")
NEGATIONS = {"не", "нет", "ни", "без", "not", "no", "never", "without", "nor"}
MARKERS = {"если", "при", "после", "до", "когда", "пока", "только", "лишь", "кроме", "исключением", "случае", "течение",
           "раньше", "позже", "позднее", "if", "when", "after", "before", "until", "unless", "only", "except", "within"}
NEUTRAL = {"и", "а", "но", "также", "and", "but", "also"}  # connectors a deletion may need to stay grammatical
# numbers and quantity words: dropped from a kept clause they change the claim («после трёх попыток» → «после попыток»)
QUANTITY = {"один", "одна", "одно", "одного", "одной", "одну", "два", "две", "двух", "три", "трех", "трем", "четыре",
            "четырех", "пять", "пяти", "шесть", "шести", "семь", "семи", "восемь", "девять", "десять", "десяти", "сто",
            "тысяча", "тысяч", "дважды", "трижды", "однократно", "первый", "первая", "первое", "первые", "первых",
            "двумя", "тремя", "пятью", "десятью", "одним", "одном", "сотни", "тысячи",
            "последний", "последняя", "последние", "все", "всех", "всем", "весь", "вся", "каждый", "каждая",
            "каждое", "каждого", "каждой", "любой", "любая", "любое", "любого", "более", "менее", "больше", "меньше",
            "свыше", "максимум", "минимум", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
            "once", "twice", "first", "last", "all", "every", "each", "any", "more", "less", "fewer", "least", "most"}
NEW_CLAIM = "переформулировка добавляет утверждения, которых нет в исходной формулировке"
UNNAMED = "переформулировка удаляет части, которые проверка не назвала убранными"
PROGRAM_CUT = " (сокращено программой)"
DISPUTED = "часть утверждения, оспоренная критиком без дословного указания"
NOTHING_LEFT = "после удаления названных частей в формулировке не осталось собственного утверждения"


def _stem(word: str) -> str:
    """The word as compared: lower case, «ё» as «е», a decimal comma as a point (no ending is cut here — `_same`
    compares inflected forms)."""
    word = word.lower().replace("ё", "е")
    return word.replace(",", ".") if word[0].isdigit() else word


def _same(first: str, second: str) -> bool:
    """The same word in another inflection: equal, sharing the first six letters, or sharing at least three first
    letters and all but the last two letters of the shorter one, with an ending of at most four letters on the longer
    one («код» — «коды», «кода» — «кодом», «платежа» — «платежом», «возвращается» — «возвращаются»; not «коды» —
    «кодировка», «отменить» — «отметить»). Numbers, words of one or two letters, negations and markers compare
    exactly."""
    if first == second:
        return True
    shorter, longer = min(len(first), len(second)), max(len(first), len(second))
    if shorter <= 2 or first[0].isdigit() or second[0].isdigit():
        return False
    if first in NEGATIONS or second in NEGATIONS or first in MARKERS or second in MARKERS:
        return False
    common = next((index for index, (a, b) in enumerate(zip(first, second, strict=False)) if a != b), shorter)
    if common >= 6:  # the project's stem convention (`analysis.rules.stems`): «возвращается» — «возвращаются»
        return True
    return common >= max(3, shorter - 2) and longer - common <= 4


def _tokens(sentence: str) -> list[tuple[str, int]]:
    """(stem, clause number) of every word and number; clauses are cut at commas, semicolons, colons, brackets, dashes."""
    found, clause = [], 0
    for piece in _TOKEN.findall(sentence):
        if piece in _BOUNDARY:
            clause += 1
        else:
            found.append((_stem(piece), clause))
    return found


SOFT_NEGATIONS = {"не", "нет", "ни", "not", "no", "nor"}  # may leave with a named conjunct; «без», «never» may not


def _named(source: str, removed: list[str] | None) -> set[int]:
    """Positions of `source` covered by a fragment the check named as removed (the fragment's words in a row)."""
    src = [stem for stem, _ in _tokens(source)]
    found: set[int] = set()
    for fragment in removed or []:
        part = [stem for stem, _ in _tokens(fragment)]
        if len(part) < 2:
            continue
        for start in range(len(src) - len(part) + 1):
            if all(_same(src[start + step], word) for step, word in enumerate(part)):
                found.update(range(start, start + len(part)))
    return found


def derivation(sentence: str, source: str, named: set[int] | None = None) -> str | None:
    """None when `sentence` is `source` with words deleted, in order, keeping every negation of a clause it keeps, at
    least one negation when the source has one, every condition, time or scope marker of a clause it keeps, and every
    clause that opens with such a marker («если код неверен, …», «после отмены, …») while another clause is kept: it
    conditions the rest. A whole clause without such an opening may go (a conjunct named as removed); otherwise the
    reason it is not a deletion."""
    src = _tokens(source)
    kept: list[int] = []
    drawn: dict[int, set[int]] = {}  # clause of the new sentence -> the source clauses its words come from
    position = 0
    for stem, own in _tokens(sentence):
        match = next((index for index in range(position, len(src)) if _same(src[index][0], stem)), None)
        if match is None:
            if stem in NEUTRAL:
                continue
            return "new"
        kept.append(match)
        drawn.setdefault(own, set()).add(src[match][1])
        position = match + 1
    if not kept:
        return "empty"
    chosen = set(kept)
    clauses = {src[index][1] for index in kept}
    negations = [index for index, (stem, _) in enumerate(src) if stem in NEGATIONS]
    if negations and not chosen & set(negations):
        return "negation"
    opening = {}
    for index, (stem, clause) in enumerate(src):
        if clause not in opening and stem not in NEUTRAL:
            opening[clause] = index  # the first word of each clause, connectors aside
    for index, (stem, clause) in enumerate(src):
        if index in chosen:
            continue
        if stem in NEGATIONS and clause in clauses:
            # stage 5К: a negated conjunct the check named as removed, in full («…нет строки с описанием и нет
            # заголовка…» without «и нет заголовка»), may go: the negation leaves together with the word it negates,
            # so nothing that stays is reversed. A negation dropped from words that stay is refused as before.
            if named and stem in SOFT_NEGATIONS and index in named and index + 1 in named:
                continue
            return "negation"
        if stem in MARKERS and (clause in clauses or opening.get(clause) == index):
            return "condition"
    listed = _listed(src)
    # stage 5И: one clause of the new text built from pieces of two source clauses can reverse the claim («запрос с
    # неверным токеном отклоняется, запрос с истёкшим токеном не отклоняется» → «запрос с неверным токеном не
    # отклоняется»; «счёт выставляется клиенту, партнёру не выставляется» → «счёт клиенту партнёру не выставляется»):
    # words of different clauses may be joined only when those clauses are kept whole. The one exception is a list of
    # numbers trimmed before a connector («коды 400, 403 и 404 и тело ошибки» → «код 400 и тело ошибки»).
    for touched in drawn.values():
        if len(touched) > 1 and any(_partial(src, chosen, clause, listed) for clause in touched):
            return "stitch"
    # a number or quantity word may not leave a kept clause while a word it qualifies stays («после трёх неверных
    # попыток» → «после неверных попыток», «все запросы» → «запросы»); an item of a list of numbers may
    # («коды 400, 403 и 404» → «коды 400»), and «и 48 часов в примере» may go whole
    for index, (stem, clause) in enumerate(src):
        if index in chosen or clause not in clauses or index in listed or not (stem[0].isdigit() or stem in QUANTITY):
            continue
        if any(0 <= other < len(src) and src[other][1] == clause and other in chosen and src[other][0] not in NEUTRAL
               for other in (index - 1, index + 1)):
            return "quantity"
    if len(kept) < 3 and len(kept) < len(src):
        return "too_short"
    return None


def _listed(src: list[tuple[str, int]]) -> set[int]:
    """Positions of numbers that are items of a list of numbers («400, 403 и 404»): the nearest word on one side,
    connectors aside, is a number too."""
    numbers = {index for index, (stem, _) in enumerate(src) if stem[0].isdigit()}
    found = set()
    for index in numbers:
        for step in (-1, 1):
            other = index + step
            while 0 <= other < len(src) and src[other][0] in NEUTRAL:
                other += step
            if other in numbers:
                found.add(index)
    return found


def _partial(src: list[tuple[str, int]], chosen: set[int], clause: int, listed: set[int]) -> bool:
    """Whether a source clause lost words other than connectors — unless it only lost list numbers and what is kept of it
    starts with a connector (a trimmed list joined to the next conjunct)."""
    members = [index for index, (_, own) in enumerate(src) if own == clause]
    lost = [index for index in members if index not in chosen and src[index][0] not in NEUTRAL]
    if not lost:
        return False
    kept = [index for index in members if index in chosen]
    return not (all(index in listed for index in lost) and kept and src[kept[0]][0] in NEUTRAL)


def _sources(*texts: str | None) -> list[str]:
    return [sentence for text in texts if text for sentence in _sentences(_clean(text)) if sentence]


LOST = ("negation", "condition", "stitch", "quantity", "too_short", "empty")  # a subsequence that lost something
REFUSAL = {"new": NEW_CLAIM, "negation": "переформулировка теряет отрицание исходной формулировки",
           "condition": "переформулировка теряет условие, срок или ограничение исходной формулировки",
           "stitch": "переформулировка соединяет куски разных частей предложения и может изменить их смысл",
           "quantity": "переформулировка теряет число или количественное ограничение исходной формулировки",
           "too_short": "от предложения исходной формулировки в переформулировке осталось меньше трёх слов",
           "empty": "переформулировка пустая"}


def refusals(text: str | None, sources: list[str], removed: list[str] | None = None) -> list[tuple[str, str]]:
    """(sentence, why) for each sentence of `text` that is not a deletion of one of `sources` (empty: all derived).
    `why` is the loss when the sentence is a subsequence of some source that lost a negation or a condition, else
    "new"."""
    found = []
    for sentence in _sentences(_clean(text)):
        if not sentence:
            continue
        reasons = [derivation(sentence, source, _named(source, removed)) for source in sources]
        if None in reasons:
            continue
        found.append((sentence, next((why for why in LOST if why in reasons), "new")))
    return found


def derived(text: str | None, sources: list[str]) -> list[str]:
    """The sentences of `text` that are not a deletion of one of `sources` (empty list: all derived)."""
    return [sentence for sentence, _ in refusals(text, sources)]


def _is_new_claim(sentence: str, source: str) -> bool:
    """A refused sentence that is mostly not the original's vocabulary states something new (a hypothesis of the
    check); a refused paraphrase is just refused."""
    own = words(sentence)
    return bool(own) and len(own & words(source)) < math.ceil(OWN_WORDS * len(own))


def _fragment_pattern(fragment: str) -> re.Pattern | None:
    parts = [re.escape(piece) for piece in re.findall(r"[A-Za-zА-Яа-яЁё]+|\d+(?:[.,]\d+)*", fragment)]
    return re.compile(r"\W*".join(parts), re.IGNORECASE) if parts else None


_EDGE = re.compile(r"^(?:[\s,;:—–-]|(?:и|а|но|and|but)\b)+|(?:[\s,;:—–-]|\b(?:и|а|но|and|but))+$", re.IGNORECASE)


def _tidy(text: str) -> str:
    text = _EDGE.sub("", " ".join(text.split()))
    text = re.sub(r"\s+([,;:.])", r"\1", text).strip(" ,;:")
    # stage 5К: what a cut leaves hanging — a comma twice, or a comma, colon, dash or connector before the end of the
    # sentence («…в том же месяце,.», «…поля field_1, и.»). No word of the claim and no boundary between two kept
    # words is removed.
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)
    text = re.sub(r"(?:\s|[,;:—–]|(?<![\w-])(?:и|а|но|или|and|but|or)(?![\w-]))+([.!?…])(?=\s|$)", r"\1", text)
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "?", "!", "…")) else text + "."


def cut(finding: Finding, removed: list[str]) -> str | None:
    """Code's own narrowing, used when the model's restatement is refused: the explanation with the removed fragments
    cut out of it verbatim. A sentence that does not mention a fragment stays as it is; a fragment is cut only where it
    occurs verbatim and the rest of the sentence is still a valid deletion (no negation or condition lost); a sentence
    that says almost nothing beyond the fragments (two content words at most) is dropped. Returns the narrowed
    explanation, "" when nothing of the item's own claim is left, or None when the fragments cannot be separated."""
    if not removed:
        return None
    kept: list[str] = []
    for sentence in _sentences(_clean(finding.explanation)):
        hits = [fragment for fragment in removed if mentions(sentence, fragment)]
        if not hits:
            kept.append(sentence)
            continue
        rest: str | None = sentence
        for fragment in hits:
            pattern = _fragment_pattern(fragment)
            if rest is None or pattern is None or not pattern.search(rest):
                rest = None
                break
            rest = pattern.sub(" ", rest, count=1)
        if rest is not None:
            rest = _tidy(rest)
            valid = bool(rest) and derivation(rest, sentence, _named(sentence, hits)) is None
            if valid and not any(mentions(rest, fragment) for fragment in hits):
                if not _dangling(rest, sentence):  # stage 5К: a condition whose main clause was cut states nothing
                    kept.append(rest)
                continue
        if len(words(sentence) - words(" ".join(hits))) <= 2:
            continue
        return None
    return " ".join(kept)


_SUBORDINATE = {"если", "когда", "пока", "хотя", "if", "when", "while", "although"}


def _dangling(rest: str, sentence: str) -> bool:
    """Stage 5К: what a cut left of `sentence` opens with «если», «когда»… and keeps nothing of the sentence's last
    clause — the condition stayed without the statement it conditions («Если порог достигнут и достигнут снова, правила
    требуют противоположного.» → «Если порог достигнут и достигнут снова.»). Such a sentence is dropped whole, which is
    always a valid deletion; half of it would read as a claim of the report."""
    own, src = _tokens(rest), _tokens(sentence)
    if not own or not src or own[0][0] not in _SUBORDINATE:
        return False
    last = src[-1][1]
    return not any(src[index][1] == last for index in _kept(rest, src))


_ASKING = {_stem(word) for word in (
    "какой", "какая", "какое", "какие", "каких", "каким", "какую", "каков", "когда", "сколько", "кто", "кем", "где",
    "почему", "зачем", "нужно", "нужен", "нужна", "следует", "должен", "должна", "должно", "должны", "указать", "уточнить",
    "what", "which", "when", "who", "whom", "how", "whether", "should", "must")}
_FUNCTION = {"в", "во", "на", "по", "с", "со", "к", "ко", "о", "об", "от", "из", "за", "для", "что", "это", "как", "его",
             "ее", "их", "то", "же", "бы", "ли", "или", "the", "a", "an", "of", "to", "in", "on", "for", "is", "be", "by",
             "or", "it"}


def _deletion_of(text: str | None, previous: str | None) -> bool:
    """Stage 5И (was `_within`, a vocabulary test): a derived field (consequence, proposal, owner question, acceptance
    scenario) may only be its own previous text with words deleted (`derivation`, with every rule on negations,
    conditions, joined clauses and quantities). The same words can reverse a relation or move a condition; a deletion of
    the field's own text cannot add either."""
    if not text or not previous:
        return False
    return _clean(text) == _clean(previous) or not refusals(text, _sources(previous))


def _kept(sentence: str, src: list[tuple[str, int]]) -> set[int]:
    """The positions of `src` that `sentence` keeps, aligned as in `derivation` (in order, connectors aside)."""
    kept, position = set(), 0
    for stem, _ in _tokens(sentence):
        match = next((index for index in range(position, len(src)) if _same(src[index][0], stem)), None)
        if match is not None:
            kept.add(match)
            position = match + 1
    return kept


def _unnamed(original: str, text: str, removed: list[str]) -> list[str]:
    """Stage 5И: words a restatement deleted from INSIDE a clause it keeps without the check naming them as removed
    (connectors and function words aside) — an actor, an object or a qualifier lost by a word-level edit. A whole
    sentence or a whole clause may go unnamed (the conservative cut); a word-level deletion must be named."""
    named = [stem for item in removed for stem, _ in _tokens(item)]
    sources = _sources(original)
    gone: list[str] = []
    for sentence in _sentences(_clean(text)):
        source = next((item for item in sources if derivation(sentence, item, _named(item, removed)) is None), None)
        if source is None:
            continue  # derived from the title, or refused elsewhere
        src = _tokens(source)
        chosen = _kept(sentence, src)
        clauses = {src[index][1] for index in chosen}
        gone += [stem for index, (stem, clause) in enumerate(src)
                 if index not in chosen and clause in clauses and stem not in NEUTRAL and stem not in _FUNCTION
                 and not any(_same(stem, word) for word in named)]
    return list(dict.fromkeys(gone))


def _stale_title(finding: Finding, explanation: str, removed: list[str]) -> bool:
    """Whether the current title still states what the narrowed explanation no longer says: a number or identifier only
    the deleted text had, a removed fragment, or a word of its own (in any inflection, `_same`) that only the deleted
    text had. A false alarm costs little — the title becomes a sentence of the kept claim, verbatim."""
    deleted_keys = keys(finding.explanation) - keys(explanation)
    if keys(finding.title) & deleted_keys or any(mentions(finding.title, item, explanation) for item in removed):
        return True
    kept = _content(explanation)
    gone = [word for word in _content(finding.explanation) if not any(_same(word, other) for other in kept)]
    own = [word for word in _content(finding.title) if not any(_same(word, other) for other in kept)]
    return any(_same(word, other) for word in own for other in gone)


def _content(text: str) -> list[str]:
    return [stem for stem, _ in _tokens(text) if len(stem) >= 4 and not stem[0].isdigit() and stem not in _FUNCTION]


def _title_from(explanation: str, longest: float) -> str:
    """The first sentence of the narrowed explanation as the title (verbatim, without the final full stop), or "" when
    it is too long for a title."""
    sentences = _sentences(_clean(explanation))
    first = sentences[0].rstrip(" .…") if sentences else ""
    return first if 3 <= len(first) <= longest else ""


def narrow(finding: Finding, restatement: WireRestatement, by: str, note: str) -> str | None:
    """Apply a restatement. Returns None when it was applied, otherwise the reason it was refused (Russian, for the
    finding's notes); a refused restatement leaves the published text exactly as it was.

    Stage 5З: only a deletion of the current wording is accepted (`derivation`); the critic's reasoning is no source of
    words or facts. When the model's text is refused but it named the removed part, code cuts that part out itself
    (`cut`). Sentences of a refused text that state something new are kept as hypotheses (`proposed_claims`)."""
    source = _original_text(finding)
    removed = [_clean(item) for item in restatement.removed if _clean(item)]
    removed = [item for item in dict.fromkeys(removed) if traceable(item, source)]
    explanation = _clean(restatement.explanation)
    claim_sources = _sources(finding.explanation, finding.title)
    refused = refusals(explanation, claim_sources, removed)
    reason = None
    if len(explanation) < 10:
        reason = "переформулировка пустая"
    elif refused:
        reason = "; ".join(dict.fromkeys(REFUSAL[why] for _, why in refused))
        claims = [sentence for sentence, why in refused if why == "new" and _is_new_claim(sentence, source)]
        finding.proposed_claims = list(dict.fromkeys([*finding.proposed_claims, *claims]))
    elif unnamed := _unnamed(finding.explanation, explanation, removed):
        reason = f"{UNNAMED} ({', '.join(unnamed[:6])})"
    elif len(explanation) > len(finding.explanation) * NARROW_SLACK + 40:
        reason = "переформулировка длиннее исходной"
    contradictory = any(len(_norm(item)) >= 8 and _norm(item) in _norm(explanation) for item in removed)
    if reason is None and contradictory:
        reason = "переформулировка сохраняет часть, названную убранной"
    by_code = False
    if reason is not None:
        # an answer that keeps what it calls removed gives no reliable signal of what to cut: nothing is cut
        fallback = None if contradictory else cut(finding, removed)
        if fallback is None:
            return reason
        if not fallback:
            return NOTHING_LEFT
        explanation, by_code, refused_text = fallback, True, reason
    # stage 5К: the restated title is judged on its own, also when code cut the explanation itself — a title that is a
    # deletion of the published one and names no removed part is better than a sentence of the claim promoted to a title
    title = _clean(restatement.title)
    longest = len(finding.title) * 1.3 + 20
    if title and (not 3 <= len(title) <= longest or derived(title, _sources(finding.title, finding.explanation))
                  or (by_code and any(mentions(title, item, explanation) for item in removed))):
        title = ""  # the restated title is not usable: the original title stays, if it does not state the removed part
    if not title and _stale_title(finding, explanation, removed):
        title = _title_from(explanation, longest)  # a sentence of the narrowed claim itself, verbatim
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
    record.narrowed_by.append(by + (PROGRAM_CUT if by_code else ""))
    record.removed = list(dict.fromkeys([*record.removed, *removed, *dropped_keys]))
    previous = {"impact": finding.impact, "suggestion": finding.suggestion, "question": finding.owner_question}
    finding.explanation = explanation
    if title:
        finding.title = title
    if not by_code:
        consequence = _clean(restatement.consequence)
        if _deletion_of(consequence, previous["impact"]):
            finding.impact = consequence
        suggestion = _clean(restatement.suggestion)
        if _deletion_of(suggestion, previous["suggestion"]) and not _states_removed(suggestion, finding):
            finding.suggestion = suggestion
        question = _question(restatement.owner_question, finding.impact)
        old = previous["question"]
        if question is not None and old is not None and _deletion_of(question.question, old.question) \
                and not _states_removed(question.question, finding):
            olds = {_clean(option) for option in old.options}
            question.options = [option for option in question.options
                                if _clean(option) in olds or any(_deletion_of(option, item) for item in old.options)]
            if question.acceptance_scenario and not _deletion_of(question.acceptance_scenario, old.acceptance_scenario):
                question.acceptance_scenario = None
            finding.owner_question = question
    finding.verification_notes.append(note if not by_code else
                                      f"{note} Переформулировку модели программа не приняла ({refused_text}); из "
                                      "исходной формулировки вырезаны только части, названные проверкой.")
    consistent(finding)
    recheck_materiality(finding, relocated=by == RELOCATED_BY)
    return None


STALE_RECORD = ("запись существенности относилась к части формулировки, убранной при сужении; оставшаяся часть "
                "существенной не показана")
STALE_DEMOTED_NOTE = ("То, что осталось после сужения, существенным не показано, поэтому замечание опубликовано как "
                      "необязательное улучшение: не как дефект и не как вопрос владельцу.")
SHOWN_BY_QUOTATIONS = (FindingType.CONTRADICTION, FindingType.INCONSISTENCY)
RELOCATED_BY = "проверка повторов"
RELOCATED_NOTE = ("Убранная при проверке повторов часть не опровергнута, а описана в другом замечании, поэтому категория "
                  "замечания сохранена.")


def recheck_materiality(finding: Finding, relocated: bool = False) -> bool:
    """Stage 5О: after a narrowing the materiality record is kept only if it does not speak about the removed part —
    in its obligation, consequence, readings or the place it quotes as dependent. Otherwise it is invalidated (not
    rewritten: code cannot re-judge it): the item stays published with what is left, but can no longer be critical or
    count as shown-material. Returns whether the record was invalidated. One bounded check, no further model request.

    Found on the clean control document of stage 5О (gate 1): the invalidated record left an owner question without a
    question and without a shown basis. What is left is in the position of any claim whose materiality is not shown —
    an optional improvement; a conflict keeps its category, because its two quoted places show it."""
    record, wording = finding.materiality, finding.original_wording
    if record is None or wording is None or not wording.removed:
        return False
    kept = f"{finding.title} {finding.explanation}"
    stated = " ".join([record.obligation, record.consequence, *record.interpretations])
    quoted = " ".join(item.span.quote for item in record.depends_on if item.span is not None)
    if not any(mentions(stated, part, kept) or mentions(quoted, part, kept) for part in wording.removed):
        return False
    record.established, record.blocking, record.reason = False, False, STALE_RECORD
    finding.verification_notes.append(f"Существенность после сужения не подтверждена: {STALE_RECORD}.")
    if finding.type in SHOWN_BY_QUOTATIONS or finding.category is Category.RECOMMENDATION:
        return True
    if relocated and not (finding.category is Category.QUESTION and finding.owner_question is None):
        # stage 5П: the repeat check moved the common part to another published item — it was not refuted. The claim the
        # critic confirmed keeps its category; only its record no longer counts as shown.
        finding.verification_notes.append(RELOCATED_NOTE)
        return True
    if True:
        finding.category = Category.RECOMMENDATION
        if finding.owner_question is not None:
            finding.verification_notes.append(
                f"Вопрос владельцу снят вместе с категорией: «{finding.owner_question.question}».")
            finding.owner_question = None
        finding.verification_notes.append(STALE_DEMOTED_NOTE)
    return True


def flag_unconfirmed(finding: Finding, restatement: WireRestatement, reason: str) -> list[str]:
    """A critic's restatement that code could neither accept nor replace by a verbatim cut: the refuted or unproven part
    (the removed fragments the critic named, traced to the wording) stays in the text, but is never presented as a
    finding of the report — it is listed in `unconfirmed_parts`, the card says so, and the derived fields that state it
    (proposal, options, acceptance scenario, the owner question itself) are removed. Returns the flagged parts."""
    source = _original_text(finding)
    parts = [item for item in dict.fromkeys(_clean(raw) for raw in restatement.removed if _clean(raw))
             if traceable(item, source)]
    if not parts:
        return []
    finding.unconfirmed_parts = list(dict.fromkeys([*finding.unconfirmed_parts, *parts]))
    dropped: list[str] = []  # "field: «text»" — the audit trail of every removed field (stage 5И)

    def states(text: str | None) -> bool:
        return bool(text) and any(mentions(text, part) for part in parts)

    if states(finding.impact):  # stage 5И: the consequence of an unproven part does not stay as the consequence
        dropped.append(f"последствие: «{finding.impact}»")
        finding.impact = None
    if states(finding.suggestion):
        dropped.append(f"предложение по исправлению: «{finding.suggestion}»")
        finding.suggestion = None
    question = finding.owner_question
    if question is not None:
        if states(question.question):
            dropped.append(f"вопрос владельцу: «{question.question}»")
            finding.owner_question = None
        else:
            options = [option for option in question.options if not states(option)]
            if len(options) != len(question.options):
                dropped.append("варианты решения: " + "; ".join(f"«{option}»" for option in question.options
                                                                 if option not in options))
                question.options = options
            if states(question.acceptance_scenario):
                dropped.append(f"сценарий приёмки: «{question.acceptance_scenario}»")
                question.acceptance_scenario = None
            if question.why_it_matters != finding.impact:  # "why it matters" is the published consequence
                question.why_it_matters = finding.impact
    finding.verification_notes.append(
        "Часть утверждения критик счёл опровергнутой или не доказанной: " + "; ".join(f"«{part}»" for part in parts)
        + f". Сократить формулировку без изменения смысла программа не смогла ({reason}), поэтому эта часть оставлена "
        "в тексте и помечена как неподтверждённая: выводом отчёта она не является, а замечание целиком не считается "
        "подтверждённым дефектом и не может быть критичным."
        + (f" Убраны поля, которые её повторяли (исходный текст сохранён здесь): {'; '.join(dropped)}." if dropped else ""))
    return parts


def flag_disputed(finding: Finding) -> None:
    """Stage 5И: the critic disputed a part of the claim, but neither its restatement nor a verbatim cut nor a
    traceable removed part could be used. The extent of the disputed part is unknown, so the whole wording is unconfirmed:
    the item is published (its evidence stays), but not as a confirmed defect."""
    finding.unconfirmed_parts = list(dict.fromkeys([*finding.unconfirmed_parts, DISPUTED]))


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
