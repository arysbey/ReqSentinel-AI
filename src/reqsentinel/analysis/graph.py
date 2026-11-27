"""Requirement relationship model and lexical retrieval.

The model is deterministic and small on purpose: requirements are nodes; an edge records WHY two
requirements are worth comparing (an explicit reference, shared terms, shared kinds of facts such as
monetary values, periods, frequency limits, statuses or interface fields). The focused LLM passes are given
the strongest edges as "pairs to examine first" — they still see the whole document, so a pair that the
model misses is a recall loss, never a silent skip: coverage of every pass is recorded.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from ..models import Block, Document, Requirement, RequirementKind
from .facts import DocumentFacts
from .rules import stems

FACT_TAGS = ("money", "percent", "duration", "range", "period", "frequency", "state", "field", "method")


@dataclass
class Node:
    requirement: Requirement
    terms: Counter
    tags: set[str]
    labels: set[str]
    references: set[str]


@dataclass
class Edge:
    a: str
    b: str
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class RelationshipModel:
    nodes: dict[str, Node]
    edges: list[Edge]

    def related(self, requirement_id: str, limit: int = 3, kinds: set[RequirementKind] | None = None) -> list[Edge]:
        found = []
        for edge in self.edges:
            if requirement_id not in (edge.a, edge.b):
                continue
            other = edge.b if edge.a == requirement_id else edge.a
            if kinds and self.nodes[other].requirement.kind not in kinds:
                continue
            found.append(edge)
        return sorted(found, key=lambda edge: -edge.score)[:limit]


def _text(document: Document, requirement: Requirement) -> str:
    return " ".join(span.quote for span in requirement.spans)


def _tags(document: Document, requirement: Requirement, facts: DocumentFacts) -> set[str]:
    tags: set[str] = set()
    for block_id in requirement.block_ids:
        local = facts.by_block(block_id)
        kinds = {quantity.kind for quantity in local["quantities"]}
        if kinds & {"money_major", "money_minor"}:
            tags.add("money")
        if "percent" in kinds:
            tags.add("percent")
        if "duration" in kinds:
            tags.add("duration")
        if local["ranges"]:
            tags.add("range")
        if any(fact.kind == "temporal" for fact in local["text"]):
            tags.add("period")
        if any(fact.kind == "frequency" for fact in local["text"]):
            tags.add("frequency")
        if local["transitions"]:
            tags.add("state")
        if local["methods"]:
            tags.add("method")
    names = {fact.name for fact in facts.fields}
    text = _text(document, requirement)
    if any(re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text) for name in names):
        tags.add("field")
    return tags


def build_model(document: Document, requirements: list[Requirement], facts: DocumentFacts) -> RelationshipModel:
    nodes: dict[str, Node] = {}
    for requirement in requirements:
        text = _text(document, requirement)
        labels = {label.label for label in facts.labels if label.block_id in requirement.block_ids and label.role == "definition"}
        if requirement.original_id:
            labels.add(requirement.original_id)
        references = {label.label for label in facts.labels if label.block_id in requirement.block_ids and label.role == "reference"}
        nodes[requirement.id] = Node(requirement, Counter(stems(text)), _tags(document, requirement, facts), labels, references)
    frequency = Counter(term for node in nodes.values() for term in node.terms)
    total = max(len(nodes), 1)
    idf = {term: math.log(1 + total / count) for term, count in frequency.items()}
    edges: list[Edge] = []
    ids = list(nodes)
    for index, first in enumerate(ids):
        for second in ids[index + 1:]:
            a, b = nodes[first], nodes[second]
            if set(a.requirement.block_ids) & set(b.requirement.block_ids) and a.requirement.spans == b.requirement.spans:
                continue
            reasons: list[str] = []
            score = 0.0
            if a.references & b.labels or b.references & a.labels:
                score += 3.0
                reasons.append("явная ссылка")
            shared = set(a.terms) & set(b.terms)
            if shared:
                weight = sum(idf[term] for term in shared)
                norm = math.sqrt(sum(idf[t] for t in a.terms) * sum(idf[t] for t in b.terms)) or 1.0
                lexical = weight / norm
                score += 2.0 * lexical
                if lexical >= 0.15:
                    # stage 5И: ties broken by the term itself — set order depends on PYTHONHASHSEED, so without it
                    # the prompt (and its request hash) changed from process to process and resume/replay failed
                    top = sorted(shared, key=lambda term: (-idf[term], term))[:3]
                    reasons.append("общие термины: " + ", ".join(top))
            common = (a.tags & b.tags) - {"range"}
            if common:
                score += 0.4 * len(common)
                reasons.append("общие виды фактов: " + ", ".join(sorted(common)))
            if score >= 0.35:
                edges.append(Edge(first, second, round(score, 3), reasons))
    return RelationshipModel(nodes, sorted(edges, key=lambda edge: -edge.score))


# --------------------------------------------------------------------------- retrieval


@dataclass
class BlockIndex:
    blocks: list[Block]
    terms: list[Counter]
    idf: dict[str, float]
    average: float

    @classmethod
    def build(cls, document: Document) -> BlockIndex:
        blocks = [block for block in document.blocks if not block.is_blank]
        terms = [Counter(stems(block.text + " " + " ".join(block.section_path[-1:]))) for block in blocks]
        frequency = Counter(term for counter in terms for term in counter)
        total = max(len(blocks), 1)
        idf = {term: math.log(1 + (total - count + 0.5) / (count + 0.5)) for term, count in frequency.items()}
        average = sum(sum(counter.values()) for counter in terms) / total
        return cls(blocks, terms, idf, average or 1.0)

    def search(self, query: str, exclude: set[str] = frozenset(), limit: int = 3) -> list[tuple[Block, float]]:
        """BM25 over blocks; used to surface places that may resolve or refute a candidate finding."""
        wanted = stems(query)
        scored = []
        for block, counter in zip(self.blocks, self.terms, strict=True):
            if block.id in exclude:
                continue
            length = sum(counter.values())
            score = 0.0
            for term in wanted:
                count = counter.get(term, 0)
                if count:
                    score += self.idf[term] * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * length / self.average))
            if score > 0:
                scored.append((block, score))
        scored.sort(key=lambda item: -item[1])
        return scored[:limit]
