"""Semantic review stages: each requirement individually, then the requirement set as a whole."""
from __future__ import annotations

from ..llm.base import StructuredClient
from ..models import (
    Block,
    CriterionAssessment,
    Document,
    Finding,
    Requirement,
    RequirementReview,
    Status,
)
from ..rubric import INDIVIDUAL_IDS, SET_IDS
from .prompts import SYSTEM, review_prompt, set_review_prompt
from .verify import LOW_CONFIDENCE, out_of_scope_candidate, verify_requirement_finding, verify_set_finding
from .wire import WireReview, WireSetReview

FULL_CONTEXT_CHAR_LIMIT = 120_000  # documents up to this size are always shown to the model in full
NO_PROOF_NOTE = "(Замечание модели без подтверждённой цитаты: нарушением не считается, требует взгляда человека.)"
NOT_REVIEWED_NOTE = "Модель не вернула оценку по этому требованию — проверка не выполнена."


def _context_blocks(document: Document, batch: list[Requirement]) -> list[Block] | None:
    """Whole document when it fits; otherwise the sections that contain the batch plus document preamble."""
    if sum(len(block.text) for block in document.blocks) <= FULL_CONTEXT_CHAR_LIMIT:
        return None
    wanted = {block_id for requirement in batch for block_id in requirement.block_ids}
    sections = {document.block(block_id).section_id for block_id in wanted}
    return [block for block in document.blocks if block.section_id in sections or block.section_id is None]


def review_requirements(client: StructuredClient, document: Document, requirements: list[Requirement],
                        batch_size: int) -> tuple[list[RequirementReview], list[Finding], list[str]]:
    by_id = {requirement.id: requirement for requirement in requirements}
    model_status: dict[tuple[str, str], Status] = {}
    candidates: list[Finding] = []
    problems: list[str] = []
    for start in range(0, len(requirements), batch_size):
        batch = requirements[start:start + batch_size]
        stage = f"review_{start // batch_size + 1:02d}"
        wire = client.call(stage, SYSTEM, review_prompt(document, _context_blocks(document, batch), batch, requirements),
                           WireReview)
        batch_ids = {requirement.id for requirement in batch}
        for entry in wire.reviews:
            requirement_id = entry.requirement_id.strip()
            if requirement_id in batch_ids:
                for criterion in INDIVIDUAL_IDS:
                    model_status[(requirement_id, criterion)] = getattr(entry.statuses, criterion)
        for item in wire.findings:
            if item.requirement_id.strip() not in batch_ids:
                candidates.append(out_of_scope_candidate(
                    item, f"Модель дала замечание по требованию «{item.requirement_id.strip()[:40]}», которого не было в "
                          f"запрошенной группе ({stage}) — кандидат не рассматривался."))
                continue
            candidates.append(verify_requirement_finding(document, item, by_id, {}))

    reviews: list[RequirementReview] = []
    for requirement in requirements:
        reviewed = (requirement.id, INDIVIDUAL_IDS[0]) in model_status
        if not reviewed:
            problems.append(f"Требование {requirement.id} не получило оценки модели.")
        assessments = [
            CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN,
                                model_status=model_status.get((requirement.id, criterion)),
                                note=None if reviewed else NOT_REVIEWED_NOTE)
            for criterion in INDIVIDUAL_IDS
        ]
        reviews.append(RequirementReview(requirement_id=requirement.id, assessments=assessments, reviewed=reviewed))
    return reviews, candidates, problems


def review_set(client: StructuredClient, document: Document,
               requirements: list[Requirement]) -> tuple[list[CriterionAssessment], list[Finding], list[str]]:
    by_id = {requirement.id: requirement for requirement in requirements}
    block_owner = {block_id: requirement.id for requirement in requirements for block_id in requirement.block_ids}
    wire = client.call("set_review", SYSTEM, set_review_prompt(document, requirements), WireSetReview)
    candidates = [verify_set_finding(document, item, by_id, block_owner) for item in wire.findings]
    proposed = {entry.criterion.value: entry for entry in wire.assessments}
    problems = [f"Критерий набора «{criterion}» не получил оценки модели." for criterion in SET_IDS if criterion not in proposed]
    assessments = [
        CriterionAssessment(criterion=criterion, status=Status.UNCERTAIN,
                            model_status=proposed[criterion].status if criterion in proposed else None,
                            note=(proposed[criterion].note.strip() or None) if criterion in proposed else NOT_REVIEWED_NOTE)
        for criterion in SET_IDS
    ]
    return assessments, candidates, problems


def settle_statuses(reviews: list[RequirementReview], set_assessments: list[CriterionAssessment],
                    published: list[Finding]) -> None:
    """Final statuses come from VERIFIED findings; the model's own status is only a starting point."""

    def settle(assessment: CriterionAssessment, findings: list[Finding], reviewed: bool) -> None:
        assessment.finding_ids = [finding.id for finding in findings]
        if findings:
            confident = any((finding.confidence or 0) >= LOW_CONFIDENCE for finding in findings)
            assessment.status = Status.FAIL if confident else Status.UNCERTAIN
        elif not reviewed or assessment.model_status is None:
            assessment.status = Status.UNCERTAIN
        elif assessment.model_status in (Status.FAIL, Status.UNCERTAIN):
            assessment.status = Status.UNCERTAIN
            assessment.note = f"{assessment.note} {NO_PROOF_NOTE}" if assessment.note else NO_PROOF_NOTE
        else:
            assessment.status = assessment.model_status

    for review in reviews:
        for assessment in review.assessments:
            matching = [finding for finding in published if finding.scope.value == "requirement"
                        and finding.criterion == assessment.criterion and review.requirement_id in finding.requirement_ids]
            settle(assessment, matching, review.reviewed)
    for assessment in set_assessments:
        matching = [finding for finding in published if finding.scope.value == "set" and finding.criterion == assessment.criterion]
        settle(assessment, matching, assessment.model_status is not None)
