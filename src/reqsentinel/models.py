"""Typed domain model shared by the CLI, the pipeline, the report renderers and (later) the UI."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, computed_field


class StrEnum(str, Enum):
    def __str__(self) -> str:  # stable rendering on every supported Python version
        return self.value


# --------------------------------------------------------------------------- document


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE_HEADER = "table_header"
    TABLE_ROW = "table_row"
    CODE = "code"


class Block(BaseModel):
    """Smallest addressable unit of the source document."""

    id: str
    kind: BlockKind
    text: str = Field(description="Source text of the block without structural markers; quotes are cut from it.")
    line_start: int | None = None
    line_end: int | None = None
    page: int | None = None
    page_end: int | None = Field(default=None, description="Last page of a paragraph continued across a page break.")
    section_id: str | None = None
    section_path: list[str] = Field(default_factory=list)
    level: int | None = Field(default=None, description="Heading level or list nesting depth.")
    marker: str | None = Field(default=None, description="List marker as written in the source, e.g. '*' or '3.'.")
    table_id: str | None = None
    row_index: int | None = None
    cells: list[str] | None = None
    headers: list[str] | None = None
    language: str | None = None

    @property
    def is_blank(self) -> bool:
        return not any(char.isalnum() for char in self.text)

    def location(self) -> str:
        """Human-readable Russian reference to the place in the source."""
        if self.page is not None and self.page_end not in (None, self.page):
            return f"стр. {self.page}, строка {self.line_start} — стр. {self.page_end}, строка {self.line_end}"
        if self.page is not None:
            where = f"стр. {self.page}"
            if self.line_start is not None:
                where += f", строка {self.line_start}" if self.line_start == self.line_end else f", строки {self.line_start}–{self.line_end}"
            return where
        if self.line_start is None:
            return self.id
        return f"строка {self.line_start}" if self.line_start == self.line_end else f"строки {self.line_start}–{self.line_end}"


class Section(BaseModel):
    id: str
    title: str
    level: int
    path: list[str]
    heading_block_id: str | None = None
    parent_id: str | None = None


class Document(BaseModel):
    name: str
    format: str
    sha256: str
    size_bytes: int
    pages: int | None = None
    line_count: int | None = None
    blocks: list[Block]
    sections: list[Section]
    warnings: list[str] = Field(default_factory=list)
    extraction_complete: bool = True
    _block_index: dict[str, Block] | None = PrivateAttr(default=None)

    def block(self, block_id: str) -> Block | None:
        if self._block_index is None:
            self._block_index = {block.id: block for block in self.blocks}
        return self._block_index.get(block_id)


# --------------------------------------------------------------------------- analysis


class RequirementKind(StrEnum):
    BUSINESS_GOAL = "business_goal"
    FUNCTIONAL = "functional"
    NON_FUNCTIONAL = "non_functional"
    DATA = "data"
    INTEGRATION = "integration"
    INTERFACE = "interface"
    UI = "ui"
    CONSTRAINT = "constraint"
    ACCEPTANCE = "acceptance_criterion"


class BlockRole(StrEnum):
    REQUIREMENT = "requirement"
    CONTEXT = "context"
    EXAMPLE = "example"
    TEMPLATE = "template_placeholder"
    METADATA = "metadata"
    STRUCTURE = "structure"
    UNCLASSIFIED = "unclassified"


class SourceSpan(BaseModel):
    """A verified location in the source. `quote` is cut from the source text, never taken from the model."""

    block_id: str
    quote: str
    location: str
    line_start: int | None = None
    line_end: int | None = None
    page: int | None = None
    section_path: list[str] = Field(default_factory=list)


class Requirement(BaseModel):
    id: str
    original_id: str | None = None
    kind: RequirementKind
    statement: str
    block_ids: list[str]
    spans: list[SourceSpan]
    original_id_verified: bool = True


class Status(StrEnum):
    PASS = "PASS"  # noqa: S105 - a status name, not a credential
    FAIL = "FAIL"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNCERTAIN = "UNCERTAIN"


class Severity(StrEnum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    INFO = "info"


class FindingType(StrEnum):
    AMBIGUITY = "ambiguity"
    UNVERIFIABLE = "unverifiable"
    INCOMPLETE = "incomplete"
    CONTRADICTION = "contradiction"
    INCONSISTENCY = "inconsistency"
    OMISSION = "omission"
    NOT_SINGULAR = "not_singular"
    DESIGN_CONSTRAINT = "design_constraint"
    INFEASIBLE = "infeasible"
    INCORRECT = "incorrect"
    UNNECESSARY = "unnecessary"
    TRACEABILITY_GAP = "traceability_gap"
    TERMINOLOGY = "terminology"
    REDUNDANCY = "redundancy"
    NONCONFORMING = "nonconforming"
    OTHER = "other"


class Scope(StrEnum):
    REQUIREMENT = "requirement"
    SET = "set"


class Verification(StrEnum):
    VERIFIED = "verified"
    PARTIAL = "partially_verified"
    REJECTED = "rejected"


class Origin(StrEnum):
    LLM = "llm"
    RULE = "rule"


class Category(StrEnum):
    """What a published item is: a defect, a question only the owner can settle, or an optional improvement."""

    DEFECT = "defect"
    QUESTION = "question"
    RECOMMENDATION = "recommendation"


class SemanticVerdict(StrEnum):
    """Outcome of the semantic check of a candidate whose citations were found in the source."""

    SUPPORTED = "SUPPORTED"
    CONTRADICTED_BY_SOURCE = "CONTRADICTED_BY_SOURCE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REQUIRES_CLARIFICATION = "REQUIRES_CLARIFICATION"
    DUPLICATE = "DUPLICATE"
    NOT_CHECKED = "NOT_CHECKED"


class Assurance(StrEnum):
    """How far a published item is proven; shown next to its category in every report format and in the UI.

    Only ESTABLISHED_BY_RULE and CRITIC_SUPPORTED count as confirmed. An item without a semantic verdict (NOT_CHECKED,
    or a run made before the semantic check existed) is UNVERIFIED: a candidate whose citations exist, never a
    confirmed defect. So is an item the critic supported only in part, when the refuted or unproven part could not be
    separated from its wording (`Finding.unconfirmed_parts`, stage 5И): the critic did not support the claim as
    published, so it counts nowhere as confirmed (counters, criteria, scope, readiness, evaluation predictions).
    """

    ESTABLISHED_BY_RULE = "established_by_rule"
    CRITIC_SUPPORTED = "critic_supported"
    UNVERIFIED = "unverified"
    REJECTED = "rejected"


CONFIRMED = (Assurance.ESTABLISHED_BY_RULE, Assurance.CRITIC_SUPPORTED)


class Impact(BaseModel):
    """Impact facts from which the code derives severity (see pipeline/severity.py)."""

    conflicting_obligations: bool = False
    blocks_implementation: bool = False
    blocks_testing: bool = False
    customer_or_money_impact: bool = False
    local_wording_only: bool = False
    core_business_flow: bool = Field(default=False, description=(
        "The consequence hits the main scenario the specification exists for during ordinary use, not only an error "
        "branch, a rare boundary case, an integrator's handling of a response or the wording of a message. Absent "
        "(False) in results written before Stage E."))
    boundary_only: bool = Field(default=False, description=(
        "The consequence occurs only for inputs at a boundary (a period or day change, an exact limit value, a time-zone "
        "edge) or in a rare combination of conditions. Absent (False) in results written before stage 5Д."))
    non_behavioural: bool = Field(default=False, description=(
        "The consequence concerns document metadata, layout or naming, or an environment or configuration value, and not "
        "the behaviour of the system. Absent (False) in results written before stage 5Д."))


class ScopeCheck(BaseModel):
    """The completeness pass's explicit answer for one checklist or process place that code pointed it to."""

    block_id: str
    location: str
    item: str
    applicable: str = Field(description="yes / no / unclear: is the topic needed for the scope of this document")
    status: str = Field(description="covered / gap / not_needed / not_answered (the completeness pass's first answer)")
    note: str = ""
    finding_ids: list[str] = Field(default_factory=list, description=(
        "Published findings about this place: those citing it and those the repeat check linked to its topic."))
    rejected_ids: list[str] = Field(default_factory=list, description=(
        "Rejected (not merged) candidates citing this place. Absent in results written before stage 5Е."))
    finding_kinds: dict[str, str] = Field(default_factory=dict, description=(
        "What each published item about this place establishes (decide.scope_kind): confirmed (a defect proven by a "
        "rule or supported by the critic), question (an owner decision), unverified (a candidate without a semantic "
        "verdict), recommendation. Empty in results written before stage 5Ж."))
    outcome: str = Field(default="", description=(
        "Final outcome after all checks, computed by code (decide.scope_outcome): not_answered, not_needed, "
        "not_needed_with_findings, gap_confirmed, gap_question, gap_unverified, gap_recommendation, gap_refuted, "
        "gap_unreported, covered, covered_with_findings, covered_with_question, covered_with_unverified, "
        "covered_with_recommendation. Only a confirmed defect makes gap_confirmed or covered_with_findings (stage 5Ж). "
        "Empty in results written before stage 5Е."))


class MergedCandidate(BaseModel):
    """A candidate folded into a published finding because it states the same problem; its evidence was carried over."""

    candidate_id: str
    title: str
    scope: Scope
    criterion: str
    type: FindingType
    found_by: str | None = None
    requirement_ids: list[str] = Field(default_factory=list)
    reason: str


class Evidence(BaseModel):
    block_id: str
    claimed_quote: str = Field(description="Fragment proposed by the model or rule; kept for the audit trail only.")
    verified: bool = False
    span: SourceSpan | None = None
    reason: str | None = None
    inherited_from: str | None = Field(
        default=None, description="Stage 5М: the merged candidate this quotation was carried over from. It is provenance "
                                  "of a duplicate, not proof of the published claim; None for the item's own quotations.")


class Materiality(BaseModel):
    """Stage 5Н: the critic's materiality record of an accepted claim, as code checked it. `depends_on` holds only
    quotations found in the source; `established` is code's decision that the record contains what the protocol
    requires (an obligation, the scope, a concrete consequence and — for a claim of absence or vagueness — the place
    that depends on it or two diverging readings); `reason` says what is missing otherwise."""
    obligation: str = ""
    in_scope: bool = True
    consequence: str = ""
    depends_on: list[Evidence] = Field(default_factory=list)
    interpretations: list[str] = Field(default_factory=list)
    blocking: bool = False
    disposition: str = ""
    established: bool = False
    reason: str | None = None


class OwnerQuestion(BaseModel):
    question: str
    why_it_matters: str | None = None
    options: list[str] = Field(default_factory=list, description="Proposals only; the owner decides.")
    acceptance_scenario: str | None = None


class OriginalWording(BaseModel):
    """A candidate's own wording before a later check removed a refuted, unsupported or repeated part of the claim."""

    title: str
    explanation: str
    impact: str | None = None
    narrowed_by: list[str] = Field(default_factory=list)
    suggestion: str | None = Field(default=None, description="Absent in results written before stage 5Ж.")
    owner_question: OwnerQuestion | None = Field(default=None, description="Absent in results written before stage 5Ж.")
    removed: list[str] = Field(default_factory=list, description=(
        "The removed part as named by the check (fragments of the original wording that code traced back to it) and "
        "the numbers and identifiers the published claim no longer contains; every published field of the finding is "
        "checked against them (pipeline/narrowing.py). Absent in results written before stage 5Ж."))
    evidence: list[Evidence] = Field(default_factory=list, description=(
        "Verified quotations that supported only the removed part, taken out of the published evidence. Absent in "
        "results written before stage 5Ж."))


class SemanticCheck(BaseModel):
    verdict: SemanticVerdict
    method: str = Field(description="llm_critic | rule | arithmetic | not_run")
    reasoning: str | None = None
    counter_evidence: list[Evidence] = Field(default_factory=list)
    duplicate_of: str | None = None


class Finding(BaseModel):
    id: str = ""
    candidate_id: str = ""
    scope: Scope
    criterion: str
    type: FindingType
    severity: Severity
    title: str
    explanation: str
    impact: str | None = None
    suggestion: str | None = None
    requirement_ids: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    inspected_scope: str | None = Field(default=None, description="For omissions: where the missing information was looked for.")
    owner_question: OwnerQuestion | None = None
    confidence: float | None = None
    origin: Origin = Origin.LLM
    verification: Verification = Verification.REJECTED
    verification_notes: list[str] = Field(default_factory=list)
    materiality: Materiality | None = None  # stage 5Н: None — not assessed (rule findings, results written before 5Н)
    duplicate: bool = Field(default=False, description="Rejected only because the same claim is already published.")
    category: Category = Category.DEFECT
    semantic: SemanticCheck | None = None
    impact_flags: Impact | None = None
    model_severity: Severity | None = Field(default=None, description="Severity proposed by the model or rule; advisory only.")
    severity_basis: str | None = Field(default=None, description="Why the code assigned this severity (Russian).")
    rule_id: str | None = None
    found_by: str | None = None
    merged: list[MergedCandidate] = Field(default_factory=list, description=(
        "Candidates that state the same problem and were folded into this finding; their verified quotations and "
        "requirement ids were added to it."))
    original_wording: OriginalWording | None = Field(default=None, description=(
        "Set when the critic or the repeat check narrowed the published claim to its supported or distinct part; the "
        "wording before that. Absent in results written before stage 5Е."))
    unconfirmed_parts: list[str] = Field(default_factory=list, description=(
        "Parts of the wording the critic found refuted or unproven that code could not separate from the claim without "
        "changing its meaning: they stay in the text, are shown as not confirmed and are not a finding of the report. "
        "Absent before stage 5З."))
    proposed_claims: list[str] = Field(default_factory=list, description=(
        "New propositions a check wrote while restating this finding that are not in its wording; never published as "
        "part of it (they become hypothesis entries among the rejected candidates). Absent before stage 5З."))
    hypothesis_of: str | None = Field(default=None, description=(
        "Set on a hypothesis entry: the candidate id whose restatement proposed this claim. Such an entry is not a "
        "candidate, defect or prediction and was not semantically checked. Absent before stage 5З."))

    @property
    def verified_spans(self) -> list[SourceSpan]:
        return [item.span for item in self.evidence if item.verified and item.span]

    @property
    def primary_spans(self) -> list[SourceSpan]:
        """Stage 5М: the quotations that prove the published claim — the item's own. Quotations carried over from merged
        duplicates (`Evidence.inherited_from`) stay in the result as provenance but are not shown or counted as proof:
        accumulated, they made one claim cite four unrelated places (stage D, the only miss of the pipeline)."""
        # stage 5Н: no fallback to inherited quotations — an item whose own quotations are gone shows none as proof.
        # Results written before 5М have no `inherited_from` at all, so every quotation of theirs is the item's own.
        return [item.span for item in self.evidence if item.verified and item.span and item.inherited_from is None]

    @property
    def inherited_spans(self) -> list[SourceSpan]:
        primary = {(span.block_id, span.quote) for span in self.primary_spans}
        return [item.span for item in self.evidence if item.verified and item.span and item.inherited_from is not None
                and (item.span.block_id, item.span.quote) not in primary]

    @property
    def anchored(self) -> bool:
        """All published citations exist in the source (anchor verification passed)."""
        return self.verification in (Verification.VERIFIED, Verification.PARTIAL)

    @property
    def published(self) -> bool:  # kept for callers that predate the semantic check
        return self.anchored

    @computed_field  # serialised with the run, so every consumer (CLI JSON, HTML, PDF, UI) reads the same value
    @property
    def assurance(self) -> Assurance:
        if not self.anchored or self.duplicate:
            return Assurance.REJECTED
        check = self.semantic
        if check is None or check.verdict is SemanticVerdict.NOT_CHECKED:
            return Assurance.UNVERIFIED
        if check.verdict in (SemanticVerdict.CONTRADICTED_BY_SOURCE, SemanticVerdict.INSUFFICIENT_EVIDENCE,
                             SemanticVerdict.DUPLICATE):
            return Assurance.REJECTED
        if self.unconfirmed_parts:  # stage 5И: a part the critic did not support stays inseparably in the claim
            return Assurance.UNVERIFIED
        if check.verdict is SemanticVerdict.SUPPORTED and check.method == "rule":
            return Assurance.ESTABLISHED_BY_RULE
        if check.method == "llm_critic":  # SUPPORTED or REQUIRES_CLARIFICATION by the independent critic
            return Assurance.CRITIC_SUPPORTED
        return Assurance.UNVERIFIED


class CriterionAssessment(BaseModel):
    criterion: str
    status: Status
    note: str | None = None
    finding_ids: list[str] = Field(default_factory=list)
    model_status: Status | None = Field(default=None, description="Status proposed by the model before verification.")


class RequirementReview(BaseModel):
    requirement_id: str
    assessments: list[CriterionAssessment]
    reviewed: bool = True


class Readiness(StrEnum):
    READY = "READY"
    READY_WITH_CONDITIONS = "READY_WITH_CONDITIONS"
    NOT_READY = "NOT_READY"
    INCOMPLETE = "INCOMPLETE_ANALYSIS"


class ReadinessDecision(BaseModel):
    verdict: Readiness
    reasons: list[str]
    fix_first: list[str] = Field(default_factory=list, description="Finding IDs in the order they should be resolved.")


class RunMode(StrEnum):
    LIVE = "LIVE"
    MOCK = "MOCK"
    REPLAY = "REPLAY"


class LLMCallRecord(BaseModel):
    stage: str
    model: str
    attempts: int = Field(description="Requests sent to the service for this call, failed ones included.")
    duration_s: float
    source: str = Field(default="live", description="live | mock | replay | resumed")
    failed_attempts: int = 0
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = Field(default=None, description="Input tokens written to the provider's prompt cache.")
    cost_usd: float | None = Field(default=None, description=(
        "Paid providers only: token-based cost estimate of this call's attempts (observed usage × price table; the "
        "whole reservation for an attempt whose outcome is unknown). Not the provider's invoice."))
    repaired: bool = False
    resumed: bool = False
    failed: bool = False
    error: str | None = None
    response_sha256: str | None = Field(default=None, description=(
        "SHA-256 of the answer text; the same value is written to the trace file of this call, which lets the release "
        "check tie the result to the recorded answers."))
    ended_at_s: float | None = Field(default=None, description=(
        "Seconds from the start of the run (document parsing included) to the end of this call: the timeline of a "
        "live run — time to the requirement list, to the first assessments, stage latencies. Measured, not estimated."))
    max_output_tokens: int | None = Field(default=None, description=(
        "The answer length limit of this call when the stage sets its own (thinking included); None: the run's global "
        "limit. Absent in results written before stage 5Ж."))
    diagnostics: dict | None = Field(default=None, description=(
        "Failed calls only: safe facts about the answer that was cut or refused — stop reason, token counts, lengths of "
        "the answer and of the model's thinking, the structure of the JSON (element counts and repeats per list) and "
        "the SHA-256 of the answer. Never the answer text. Absent in results written before stage 5Ж."))


class StageUsage(BaseModel):
    stage_group: str
    calls: int = 0
    attempts: int = 0
    failed_attempts: int = 0
    duration_s: float = 0.0
    total_tokens: int | None = 0


class CostSummary(BaseModel):
    """Money accounting of a paid run: token-based ESTIMATES from the service's usage report and the price table, not
    the provider's invoice (only the provider's console shows that)."""

    currency: str = "USD"
    provider_id: str
    model: str
    pricing_source: str
    pricing_verified: str
    prices_per_mtok: dict[str, float]
    run_limit_usd: float = Field(description="Per-run limit (--max-cost-usd).")
    budget_usd: float = Field(description="Cumulative paid budget (REQSENTINEL_PAID_BUDGET_USD).")
    spent_before_usd: float = Field(description="Ledger total when the run started: settled charges + open reservations.")
    observed_usd: float = Field(default=0.0, description="Attempts with final usage reported: usage × price.")
    unknown_outcome_upper_usd: float = Field(default=0.0, description=(
        "Attempts whose outcome is unknown (timeout, dropped stream): their whole reservation is counted."))
    charged_usd: float = Field(default=0.0, description="observed_usd + unknown_outcome_upper_usd.")
    max_reservation_usd: float = Field(default=0.0, description="Largest reservation made before a single attempt.")
    reservations: int = 0
    refused_reservations: int = Field(default=0, description="Attempts NOT sent because the reservation did not fit.")
    open_reservations: int = 0
    ledger: str | None = None
    ledger_problem: str | None = None
    note: str = "Оценка по токенам из отчёта сервиса и таблице цен; фактический счёт — только в консоли провайдера."


class UsageSummary(BaseModel):
    """API usage of one run. Observed numbers come from the service; nothing here is estimated unless named so."""

    fresh_attempts: int = 0
    fresh_failed_attempts: int = 0
    fresh_successful_calls: int = 0
    fresh_prompt_tokens: int = 0
    fresh_output_tokens: int = 0
    fresh_thinking_tokens: int = 0
    fresh_total_tokens: int = 0
    fresh_cached_tokens: int = 0
    fresh_cache_write_tokens: int = 0
    fresh_usage_complete: bool = True
    estimated_tokens_without_usage: int = 0
    resumed_calls: int = 0
    resumed_total_tokens: int = 0
    replayed_calls: int = 0
    replayed_total_tokens: int = 0
    mock_calls: int = 0
    max_requests: int = Field(default=0, description="HARD cap: no attempt is sent beyond it.")
    max_total_tokens: int = Field(default=0, description="SOFT pre-flight cap: prompt estimate + answer allowance are "
                                                         "reserved before each attempt; the real total may differ.")
    output_allowance: int = Field(default=0, description="Answer allowance reserved per attempt (maxOutputTokens).")
    token_overrun: int = Field(default=0, description="Tokens used above the soft cap, after the fact.")
    cancelled: str | None = Field(default=None, description="Set when the user stopped the run.")
    budget_exhausted: bool = False
    fallback_events: list[str] = Field(default_factory=list)
    by_stage: list[StageUsage] = Field(default_factory=list)
    cost: CostSummary | None = Field(default=None, description="Paid providers only; absent for free-tier and offline runs.")


class PassStatus(StrEnum):
    DONE = "done"
    NOT_APPLICABLE = "not_applicable"
    FAILED = "failed"
    SKIPPED = "skipped"


class AnalysisPass(BaseModel):
    """Coverage record of one analysis dimension; a dimension is never silently skipped."""

    id: str
    title: str
    method: str = Field(description="llm | rules | llm+rules")
    status: PassStatus
    reason: str | None = None
    stage: str | None = None
    unit_name: str | None = None
    units_total: int | None = Field(default=None, description=(
        "Units this pass is responsible for, including those it could not send (see units_excluded)."))
    units_checked: int | None = Field(default=None, description="Units the model's answers confirmed as checked.")
    units_failed: int | None = Field(default=None, description=(
        "Units whose only remaining request failed (stage 5Ж). Units given to the model in a successful request and "
        "still not answered are units_total - units_checked - units_failed - units_excluded. None: not counted."))
    units_excluded: int | None = Field(default=None, description=(
        "Units not sent to the model by design, e.g. beyond a per-request limit (stage 5Ж). They are never checked "
        "pairwise and are disclosed as a coverage gap."))
    candidates: int = 0
    notes: list[str] = Field(default_factory=list)
    unconfirmed: list[str] = Field(default_factory=list, description=(
        "Required coverage items of this pass that the model's answer did not confirm (logic dimensions, interface "
        "aspects, set criteria, acceptance criteria). A schema-valid answer that omits them is disclosed, never silent."))


class RunPassport(BaseModel):
    run_id: str
    started_at: str
    finished_at: str | None = None
    duration_s: float | None = None
    document_name: str
    document_title: str | None = None
    document_sha256: str
    document_format: str
    agent_name: str = "ReqSentinel AI"
    agent_version: str
    git_commit: str | None = None
    git_dirty: bool | None = None
    engine_fingerprint: str | None = Field(default=None, description="SHA-256 of the analysis engine files at the start "
                                                                     "of the run (see reqsentinel.provenance).")
    mode: RunMode
    provider: str
    provider_id: str | None = Field(default=None, description=(
        "Stable provider identifier: gemini | anthropic | mock | replay source. Absent in results written before "
        "Milestone 4B, which were all Gemini or offline runs."))
    model: str
    generation: dict[str, str | int | None] | None = Field(default=None, description=(
        "Generation settings that change the model's behaviour or cost (effort, answer allowance, prompt caching)."))
    model_versions: list[str] = Field(default_factory=list)
    rubric_version: str
    status: str = Field(default="COMPLETED", description=(
        "Analysis status: COMPLETED only when every request succeeded and analytical coverage met its thresholds; "
        "otherwise INCOMPLETE and incomplete_reasons say why."))
    execution_status: str | None = Field(default=None, description=(
        "Execution of the model requests alone (stage 5Ж): COMPLETED (every pass ran), FAILED (a pass failed or was "
        "skipped) or STOPPED (requests stopped by a budget, quota or provider stop). None in earlier results."))
    coverage_reasons: list[str] = Field(default_factory=list, description=(
        "Analytical coverage below a threshold although the requests succeeded (stage 5Ж): too many unclassified "
        "blocks, too many candidates without a semantic verdict. Also listed in incomplete_reasons."))
    incomplete_reasons: list[str] = Field(default_factory=list)
    resumed_calls: int = 0
    usage: UsageSummary | None = None


class Summary(BaseModel):
    """Every number here is computed from validated results in `pipeline.summary`."""

    requirements_total: int = 0
    requirements_with_violations: int = 0
    findings_total: int = Field(default=0, description="Published DEFECTS with verified citations, confirmed or not "
                                                       "(questions and recommendations excluded).")
    defects_established: int = Field(default=0, description="Defects proven by a deterministic rule.")
    defects_critic_supported: int = Field(default=0, description="Defects supported by the independent LLM critic.")
    defects_unverified: int = Field(default=0, description="Defect candidates without a semantic verdict: not confirmed.")
    questions_total: int = 0
    recommendations_total: int = 0
    findings_by_severity: dict[str, int] = Field(default_factory=dict)
    findings_by_type: dict[str, int] = Field(default_factory=dict)
    findings_requirement_scope: int = 0
    findings_set_scope: int = 0
    critical_finding_ids: list[str] = Field(default_factory=list)
    candidates_total: int = 0
    candidates_rejected: int = Field(default=0, description=(
        "Candidates rejected by a check (quotation not found, refuted, not proven). Since stage 5Е merged duplicates are "
        "counted separately in candidates_merged; before it they were included here."))
    candidates_merged: int = Field(default=0, description=(
        "Candidates folded into another item as the same problem (not a rejection). Absent before stage 5Е."))
    hypotheses_total: int = Field(default=0, description=(
        "New claims checks proposed while restating findings, kept unpublished and unverified (not candidates). "
        "Absent before stage 5З."))
    evidence_total: int = 0
    evidence_verified: int = 0
    blocks_total: int = 0
    blocks_in_requirements: int = 0
    blocks_unclassified: int = 0
    llm_requests: int = 0
    llm_total_tokens: int | None = None


class AnalysisRun(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    schema_version: str = "2.0"
    passport: RunPassport
    document: Document
    block_roles: dict[str, BlockRole] = Field(default_factory=dict)
    requirements: list[Requirement] = Field(default_factory=list)
    reviews: list[RequirementReview] = Field(default_factory=list)
    set_assessments: list[CriterionAssessment] = Field(default_factory=list)
    scope_checks: list[ScopeCheck] = Field(default_factory=list, description=(
        "Applicability and assessment of each checklist or process place given to the completeness pass."))
    findings: list[Finding] = Field(default_factory=list, description="Published items of every category, verified.")
    rejected_findings: list[Finding] = Field(default_factory=list)
    passes: list[AnalysisPass] = Field(default_factory=list)
    uncovered_normative: list[SourceSpan] = Field(default_factory=list,
                                                  description="Normative-looking text that no extracted requirement covers.")
    summary: Summary = Field(default_factory=Summary)
    readiness: ReadinessDecision | None = None
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
