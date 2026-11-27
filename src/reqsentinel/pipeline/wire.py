"""Shapes the model must return. They are validated before anything else looks at the answer.

Free-text fields are capped and identifiers are plain strings: existence of block and requirement
identifiers is checked later against the parsed document, not trusted from the model.
"""
from __future__ import annotations

from enum import Enum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from ..models import FindingType, RequirementKind, Severity, Status
from ..rubric import INDIVIDUAL_IDS, SET_IDS

IndividualCriterion = Enum("IndividualCriterion", {name: name for name in INDIVIDUAL_IDS}, type=str)
SetCriterion = Enum("SetCriterion", {name: name for name in SET_IDS}, type=str)


def _clip(limit: int) -> BeforeValidator:
    """Over-long text or lists are trimmed instead of failing the whole answer (the API ignores maxLength)."""
    return BeforeValidator(lambda value: value[:limit] if isinstance(value, (str, list)) else value)


Label = Annotated[str, _clip(60)]
Title = Annotated[str, _clip(200)]
Note = Annotated[str, _clip(800)]
LongText = Annotated[str, _clip(1800)]


class OtherRole(str, Enum):
    CONTEXT = "context"
    EXAMPLE = "example"
    TEMPLATE = "template_placeholder"
    METADATA = "metadata"


class WireRequirement(BaseModel):
    block_ids: Annotated[list[str], _clip(20)] = Field(min_length=1)
    original_id: Label | None = None
    kind: RequirementKind
    statement: Note = Field(min_length=3)
    fragment: Note | None = None


class WireOtherBlock(BaseModel):
    block_id: str
    role: OtherRole


class WireExtraction(BaseModel):
    requirements: list[WireRequirement]
    other_blocks: list[WireOtherBlock] = Field(default_factory=list)


class WireEvidence(BaseModel):
    block_id: Label
    quote: Note = Field(min_length=1)


class WireOwnerQuestion(BaseModel):
    question: Note = Field(min_length=5)
    options: Annotated[list[Note], _clip(5)] = Field(default_factory=list)
    acceptance_scenario: Note | None = None


class WireFinding(BaseModel):
    requirement_id: Label
    criterion: IndividualCriterion
    type: FindingType
    severity: Severity
    title: Title = Field(min_length=3)
    explanation: LongText = Field(min_length=10)
    evidence: Annotated[list[WireEvidence], _clip(6)] = Field(min_length=1)
    impact: Note = ""
    suggestion: Note = ""
    owner_question: WireOwnerQuestion | None = None
    confidence: float = Field(ge=0, le=1)


class WireStatuses(BaseModel):
    necessary: Status
    appropriate: Status
    unambiguous: Status
    complete: Status
    singular: Status
    feasible: Status
    verifiable: Status
    correct: Status
    conforming: Status


class WireRequirementReview(BaseModel):
    requirement_id: Label
    statuses: WireStatuses


class WireReview(BaseModel):
    reviews: list[WireRequirementReview]
    findings: list[WireFinding] = Field(default_factory=list)


class WireSetAssessment(BaseModel):
    criterion: SetCriterion
    status: Status
    note: Note = ""


class WireSetFinding(BaseModel):
    criterion: SetCriterion
    type: FindingType
    severity: Severity
    title: Title = Field(min_length=3)
    explanation: LongText = Field(min_length=10)
    requirement_ids: Annotated[list[Label], _clip(30)] = Field(default_factory=list)
    evidence: Annotated[list[WireEvidence], _clip(8)] = Field(min_length=1)
    inspected_scope: Note | None = None
    impact: Note = ""
    suggestion: Note = ""
    owner_question: WireOwnerQuestion | None = None
    confidence: float = Field(ge=0, le=1)


class ScopeApplicable(str, Enum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


class ScopeStatus(str, Enum):
    COVERED = "covered"
    GAP = "gap"
    NOT_NEEDED = "not_needed"


class WireScopeItem(BaseModel):
    block_id: Label
    applicable: ScopeApplicable
    status: ScopeStatus
    note: Note = ""


class WireSetReview(BaseModel):
    assessments: list[WireSetAssessment]
    findings: list[WireSetFinding] = Field(default_factory=list)
    scope_items: list[WireScopeItem] = Field(default_factory=list)


# --------------------------------------------------------------------------- focused set passes


class Follows(str, Enum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


class WireAcceptanceCheck(BaseModel):
    acceptance_id: Label
    rule_ids: Annotated[list[Label], _clip(8)] = Field(default_factory=list)
    follows: Follows
    reasoning: Note = ""


class WireAcceptanceReview(BaseModel):
    checks: list[WireAcceptanceCheck] = Field(default_factory=list)
    findings: list[WireSetFinding] = Field(default_factory=list)


class PairRelation(str, Enum):
    CONSISTENT = "consistent"
    CONFLICT = "conflict"
    UNCLEAR = "unclear"
    UNRELATED = "unrelated"


class WirePairCheck(BaseModel):
    first: Label
    second: Label
    relation: PairRelation
    reasoning: Note = ""


class Dimension(str, Enum):
    RULES = "rules"
    NUMBERS_UNITS = "numbers_units"
    TIME = "time"
    TERMINOLOGY = "terminology"
    STATES = "states"


class WireDimension(BaseModel):
    dimension: Dimension
    checked: bool
    note: Note = ""


class WireLogicReview(BaseModel):
    pairs: list[WirePairCheck] = Field(default_factory=list)
    # stage 5К: required in the schema sent to the model. As an optional field it was left out of a long answer (the
    # official run of 5И), and all five dimensions were reported as not assessed. An answer without the key is still
    # read (as an empty list: nothing confirmed), so recorded answers and the pass's own accounting keep working.
    dimensions: list[WireDimension]
    findings: list[WireSetFinding] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _dimensions_may_be_absent(cls, data):
        if isinstance(data, dict) and "dimensions" not in data:
            return {**data, "dimensions": []}
        return data


class Aspect(str, Enum):
    METHOD_SEMANTICS = "method_semantics"
    PARAMETERS = "parameters"
    RESPONSE_FIELDS = "response_fields"
    STATUS_CODES = "status_codes"
    ERRORS = "errors"
    EXAMPLES = "examples"
    INTEGRATION_FIT = "integration_fit"
    PRECONDITIONS = "preconditions"


class AspectStatus(str, Enum):
    OK = "ok"
    PROBLEM = "problem"
    NOT_APPLICABLE = "not_applicable"


class WireAspect(BaseModel):
    aspect: Aspect
    status: AspectStatus
    note: Note = ""


class WireInterfaceReview(BaseModel):
    aspects: list[WireAspect] = Field(default_factory=list)
    findings: list[WireSetFinding] = Field(default_factory=list)


# --------------------------------------------------------------------------- semantic critic


class CriticVerdict(str, Enum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED_BY_SOURCE = "CONTRADICTED_BY_SOURCE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REQUIRES_CLARIFICATION = "REQUIRES_CLARIFICATION"
    DUPLICATE = "DUPLICATE"


class CriticCategory(str, Enum):
    DEFECT = "defect"
    QUESTION = "question"
    RECOMMENDATION = "recommendation"


class WireImpact(BaseModel):
    conflicting_obligations: bool = False
    blocks_implementation: bool = False
    blocks_testing: bool = False
    customer_or_money_impact: bool = False
    local_wording_only: bool = False
    core_business_flow: bool = False
    boundary_only: bool = False
    non_behavioural: bool = False


class WireRestatement(BaseModel):
    """A published claim restated without its refuted, unproven or repeated part: every text field the reader sees,
    and the removed part named as it appears in the original wording (code checks both against the original)."""
    title: Title | None = None
    explanation: LongText = Field(min_length=10)
    consequence: Note | None = None
    suggestion: Note | None = None
    owner_question: WireOwnerQuestion | None = None
    removed: Annotated[list[Note], _clip(6)] = Field(default_factory=list)
    nothing_distinct: bool | None = None  # repeat check only: the item's own wording states nothing its cover does not


class Disposition(str, Enum):
    """Stage 5Н: the critic's structured decision on whether an accepted claim is a material requirements defect."""
    CONFIRMED_DEFECT = "confirmed_defect"
    MATERIAL_QUESTION = "material_question"
    OPTIONAL_IMPROVEMENT = "optional_improvement"
    VALID_DESIGN_DECISION = "valid_design_decision"
    REFUTED = "refuted"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class WireMateriality(BaseModel):
    """Stage 5Н, the materiality protocol (one bounded record per accepted candidate, inside the critic's own answer):
    which obligation the claim concerns, whether it is in the document's scope, the concrete consequence, the place of
    the document that depends on the missing or unclear thing, the readings that diverge, and the disposition."""
    # every field is required in the schema sent to the model: Anthropic structured outputs allow at most 24 optional
    # properties per schema, and the critic's answer already uses 23. A record written by hand (tests, tools) may
    # leave fields out; the validator below gives them their neutral values.
    obligation: Note
    in_scope: bool
    consequence: Note
    depends_on: Annotated[list[WireEvidence], _clip(2)]
    interpretations: Annotated[list[Note], _clip(3)]
    blocking: bool
    disposition: Disposition

    @model_validator(mode="before")
    @classmethod
    def _neutral_values(cls, data):
        if isinstance(data, dict):
            return {"obligation": "", "in_scope": True, "consequence": "", "depends_on": [], "interpretations": [],
                    "blocking": False, **data}
        return data


class WireVerdict(BaseModel):
    candidate_id: Label
    verdict: CriticVerdict
    category: CriticCategory
    reasoning: LongText = Field(min_length=5)
    counter_evidence: Annotated[list[WireEvidence], _clip(4)] = Field(default_factory=list)
    duplicate_of: Label | None = None
    impact: WireImpact | None = None  # None = the critic did not assess impact; code never fills in "all False"
    owner_question: WireOwnerQuestion | None = None
    residual_ambiguity: bool | None = None  # refuting verdicts only: the behaviour is still not stated explicitly
    restatement: WireRestatement | None = None  # accepted verdicts only: the claim without its refuted or unproven part
    # stage 5Н: required in the schema sent to the model (no default), null for refuting and duplicate verdicts; an
    # answer recorded before the protocol has no such key and is read as «materiality not assessed»
    materiality: WireMateriality | None

    @model_validator(mode="before")
    @classmethod
    def _materiality_may_be_absent(cls, data):
        if isinstance(data, dict) and "materiality" not in data:
            return {**data, "materiality": None}
        return data


class WireConsolidationGroup(BaseModel):
    keep: Label
    same: Annotated[list[Label], _clip(12)] = Field(min_length=1)
    reasoning: Note = Field(min_length=5)


class WireOverlap(BaseModel):
    """A compact decision: no rewritten text (a partial repeat is restated by a separate, bounded request)."""
    item: Label
    covered_by: Annotated[list[Label], _clip(6)] = Field(min_length=1)
    whole: bool  # true: everything the item states is already stated by covered_by together
    reasoning: Note = Field(min_length=5)


class WireScopeLink(BaseModel):
    place: Label
    items: Annotated[list[Label], _clip(12)] = Field(min_length=1)


class WireConsolidation(BaseModel):
    groups: list[WireConsolidationGroup] = Field(default_factory=list)
    overlaps: list[WireOverlap] = Field(default_factory=list)
    scope_links: list[WireScopeLink] = Field(default_factory=list)


class WireRestated(BaseModel):
    item: Label
    restatement: WireRestatement
    impact: WireImpact | None = None  # flags of the restated claim; None keeps the item's flags


class WireRestatements(BaseModel):
    items: list[WireRestated] = Field(default_factory=list)


class WireCritique(BaseModel):
    verdicts: list[WireVerdict]


# --------------------------------------------------------------------------- single-pass baseline

AnyCriterion = Enum("AnyCriterion", {name: name for name in (*INDIVIDUAL_IDS, *SET_IDS)}, type=str)


class BaselineScope(str, Enum):
    REQUIREMENT = "requirement"
    SET = "set"


class WireBaselineFinding(BaseModel):
    scope: BaselineScope
    criterion: AnyCriterion
    type: FindingType
    severity: Severity
    title: Title = Field(min_length=3)
    explanation: LongText = Field(min_length=10)
    requirement_text: Note = ""
    evidence: Annotated[list[WireEvidence], _clip(8)] = Field(min_length=1)
    impact: Note = ""
    suggestion: Note = ""
    confidence: float = Field(ge=0, le=1)


class WireBaseline(BaseModel):
    requirements_found: int = Field(ge=0)
    findings: list[WireBaselineFinding] = Field(default_factory=list)


assert tuple(WireStatuses.model_fields) == INDIVIDUAL_IDS, "WireStatuses must mirror the individual rubric"
