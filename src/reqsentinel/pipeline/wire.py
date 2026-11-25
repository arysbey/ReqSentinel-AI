"""Shapes the model must return. They are validated before anything else looks at the answer.

Free-text fields are capped and identifiers are plain strings: existence of block and requirement
identifiers is checked later against the parsed document, not trusted from the model.
"""
from __future__ import annotations

from enum import Enum
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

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


class WireSetReview(BaseModel):
    assessments: list[WireSetAssessment]
    findings: list[WireSetFinding] = Field(default_factory=list)


assert tuple(WireStatuses.model_fields) == INDIVIDUAL_IDS, "WireStatuses must mirror the individual rubric"
