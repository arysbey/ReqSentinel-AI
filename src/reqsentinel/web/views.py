"""Derived views for the interface. Every node, edge and number comes from the saved result or from the same
deterministic code the pipeline uses; nothing is invented for display."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..analysis.facts import collect
from ..analysis.graph import build_model
from ..models import CONFIRMED, AnalysisRun, Category, Finding

SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2, "info": 3}
CONFLICT_TYPES = {"contradiction", "inconsistency"}


def _edge_from_finding(finding: Finding, a: str, b: str, rejected: bool) -> dict:
    status = "rejected" if rejected else ("established" if finding.assurance in CONFIRMED else "candidate")
    return {"source": a, "target": b, "kind": "finding", "status": status, "finding_id": finding.id,
            "finding_type": finding.type.value, "category": finding.category.value, "severity": finding.severity.value,
            "assurance": finding.assurance.value, "title": finding.title,
            "conflict": finding.type.value in CONFLICT_TYPES}


def graph_view(run: AnalysisRun) -> dict:
    """Requirements as nodes. Edges: published (or rejected) items that name exactly two requirements. Groups: items
    that name three or more; such an item claims something about the whole group, not about every pair, so it is one
    group (drawn as a hub with spokes) rather than a clique of pairwise edges. Relations: pairs the pipeline itself
    selected for comparison (explicit reference, shared terms, shared kinds of facts) — a reason to compare, not a defect."""
    requirement_ids = {requirement.id for requirement in run.requirements}
    per_requirement: dict[str, list[Finding]] = {requirement_id: [] for requirement_id in requirement_ids}
    for finding in run.findings:
        for requirement_id in finding.requirement_ids:
            if requirement_id in per_requirement:
                per_requirement[requirement_id].append(finding)
    nodes = []
    for requirement in run.requirements:
        own = per_requirement[requirement.id]
        defects = [finding for finding in own if finding.category is Category.DEFECT]
        worst = min((finding.severity.value for finding in defects), key=SEVERITY_ORDER.get, default=None)
        section = next((span.section_path for span in requirement.spans if span.section_path), [])
        nodes.append({"id": requirement.id, "original_id": requirement.original_id, "kind": requirement.kind.value,
                      "statement": requirement.statement, "section": section[-1] if section else None,
                      "location": requirement.spans[0].location if requirement.spans else None,
                      "defects": len(defects), "confirmed": sum(finding.assurance in CONFIRMED for finding in defects),
                      "questions": sum(finding.category is Category.QUESTION for finding in own),
                      "worst_severity": worst})
    edges, groups = [], []
    for rejected, findings in ((False, run.findings), (True, run.rejected_findings)):
        for finding in findings:
            if finding.hypothesis_of is not None:  # an unverified hypothesis is not a relation between requirements
                continue
            named = [requirement_id for requirement_id in dict.fromkeys(finding.requirement_ids) if requirement_id in requirement_ids]
            if len(named) == 2:
                edges.append(_edge_from_finding(finding, named[0], named[1], rejected))
            elif len(named) > 2:
                groups.append({**_edge_from_finding(finding, named[0], named[1], rejected), "kind": "group",
                               "members": named})
    relations = []
    if run.requirements:
        model = build_model(run.document, run.requirements, collect(run.document))
        for edge in model.edges:
            relations.append({"source": edge.a, "target": edge.b, "kind": "relation", "status": "relation",
                              "score": edge.score, "reasons": edge.reasons,
                              "explicit_reference": "явная ссылка" in edge.reasons})
    return {"nodes": nodes, "edges": edges, "groups": groups, "relations": relations,
            "legend": {
                "group": "Замечание, которое называет три требования и больше: показано одним узлом-замечанием со "
                         "спицами к каждому требованию, а не попарными связями (замечание не утверждает связь каждой пары).",
                "established": "Связь из замечания, подтверждённого программно или независимым критиком.",
                "candidate": "Связь из опубликованного замечания без семантической проверки: кандидат, не подтверждённый дефект.",
                "rejected": "Связь из отклонённого кандидата: показана для прозрачности, дефектом не считается.",
                "relation": "Пара, которую программа подобрала для сравнения (ссылка, общие термины или виды фактов); "
                            "сама по себе не является дефектом.",
            }}


def _us_pacific_offset(moment: datetime) -> timedelta:
    """UTC offset of US Pacific time (DST from the second Sunday of March 02:00 to the first Sunday of November 02:00)."""
    year = moment.year

    def nth_sunday(month: int, n: int) -> datetime:
        first = datetime(year, month, 1, tzinfo=timezone.utc)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))

    dst_start = nth_sunday(3, 2) + timedelta(hours=10)  # 02:00 PST = 10:00 UTC
    dst_end = nth_sunday(11, 1) + timedelta(hours=9)  # 02:00 PDT = 09:00 UTC
    return timedelta(hours=-7) if dst_start <= moment < dst_end else timedelta(hours=-8)


def next_daily_reset(now: datetime | None = None) -> dict:
    """When free-tier daily quotas reset (midnight US Pacific time), in UTC and in Asia/Almaty (UTC+5, no DST)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    offset = _us_pacific_offset(now)  # transitions happen at 02:00, so the offset at the next midnight is the same
    local = now + offset
    midnight = datetime(local.year, local.month, local.day, tzinfo=timezone.utc) + timedelta(days=1)
    reset = midnight - offset
    almaty = reset + timedelta(hours=5)
    return {"utc": reset.isoformat(timespec="minutes").replace("+00:00", "Z"),
            "almaty": almaty.strftime("%d.%m.%Y %H:%M") + " (Алматы)",
            "rule": "Суточные лимиты бесплатного тарифа сбрасываются в полночь по тихоокеанскому времени США."}
