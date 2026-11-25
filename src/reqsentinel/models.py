"""Typed domain model shared by the CLI, the pipeline, the report renderers and (later) the UI."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr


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


class Evidence(BaseModel):
    block_id: str
    claimed_quote: str = Field(description="Fragment proposed by the model or rule; kept for the audit trail only.")
    verified: bool = False
    span: SourceSpan | None = None
    reason: str | None = None


class OwnerQuestion(BaseModel):
    question: str
    why_it_matters: str | None = None
    options: list[str] = Field(default_factory=list, description="Proposals only; the owner decides.")
    acceptance_scenario: str | None = None


class Finding(BaseModel):
    id: str = ""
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
    duplicate: bool = Field(default=False, description="Rejected only because the same claim is already published.")

    @property
    def verified_spans(self) -> list[SourceSpan]:
        return [item.span for item in self.evidence if item.verified and item.span]

    @property
    def published(self) -> bool:
        return self.verification in (Verification.VERIFIED, Verification.PARTIAL)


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
    attempts: int
    duration_s: float
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    repaired: bool = False
    resumed: bool = False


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
    mode: RunMode
    provider: str
    model: str
    model_versions: list[str] = Field(default_factory=list)
    rubric_version: str
    status: str = "COMPLETED"
    incomplete_reasons: list[str] = Field(default_factory=list)
    resumed_calls: int = 0


class Summary(BaseModel):
    """Every number here is computed from validated results in `pipeline.summary`."""

    requirements_total: int = 0
    requirements_with_violations: int = 0
    findings_total: int = 0
    findings_by_severity: dict[str, int] = Field(default_factory=dict)
    findings_by_type: dict[str, int] = Field(default_factory=dict)
    findings_requirement_scope: int = 0
    findings_set_scope: int = 0
    critical_finding_ids: list[str] = Field(default_factory=list)
    candidates_total: int = 0
    candidates_rejected: int = 0
    evidence_total: int = 0
    evidence_verified: int = 0
    blocks_total: int = 0
    blocks_in_requirements: int = 0
    blocks_unclassified: int = 0
    llm_requests: int = 0
    llm_total_tokens: int | None = None


class AnalysisRun(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    schema_version: str = "1.0"
    passport: RunPassport
    document: Document
    block_roles: dict[str, BlockRole] = Field(default_factory=dict)
    requirements: list[Requirement] = Field(default_factory=list)
    reviews: list[RequirementReview] = Field(default_factory=list)
    set_assessments: list[CriterionAssessment] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list, description="Published, evidence-verified findings.")
    rejected_findings: list[Finding] = Field(default_factory=list)
    summary: Summary = Field(default_factory=Summary)
    readiness: ReadinessDecision | None = None
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
