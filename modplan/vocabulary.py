"""What holds of each kind of capability wherever it is used, as the lab's vocabulary states it
(``ontology/Vocabulary``, 0.2): a capability class's constraints (PPRL's pre, post and invariant),
the capability a skill type realizes, which properties are the product's, and what a result needs.
A module's Capability Description states the same for its components' capabilities, and adds what
holds on that module only. What holds of a capability class holds of every class narrowing it
(BottomUpFilling is a Filling).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from rdflib import Graph, Namespace, RDFS, URIRef

from .expression import Expression, parse

ONTOLOGY = Path(os.environ.get("AASPIRE_ONTOLOGIES") or Path(__file__).resolve().parents[2] / "ontologies")   # beside this repository
LAB = Namespace("https://smartproductionlab.aau.dk/semantics/")
SKILLS = Namespace("https://smartproductionlab.aau.dk/skills/")
PPRL = Namespace("https://w3id.org/2025/pprl#")
KINDS = {"Pre": PPRL.pre, "Post": PPRL.post, "Invariant": PPRL.invariant}


def local(iri) -> str:
    return str(iri).rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


@dataclass(frozen=True)
class Stated:
    kind: str                       # Pre, Post or Invariant
    prop: str                       # the property class it is about, by local name
    expression: Expression


class Vocabulary:
    def __init__(self, graph: Graph | None = None, ontology: Path = ONTOLOGY):
        if graph is None:
            graph = Graph()
            for path in sorted((ontology / "Vocabulary").glob("*.ttl")):
                graph.parse(path, format="turtle")
        self.graph = graph

    def _stated(self, subject: URIRef, kind: str, predicate) -> list[Stated]:
        found = []
        for node in self.graph.objects(subject, predicate):
            prop, text = self.graph.value(node, PPRL.onProperty), self.graph.value(node, PPRL.expression)
            found.append(Stated(kind, local(prop), parse(str(text), kind)))
        return sorted(found, key=lambda s: s.prop)

    def lineage(self, capability: str) -> list[str]:
        """The capability class and the lab's classes it narrows, nearest first (BottomUpFilling,
        Filling)."""
        return [local(c) for c in self.graph.transitive_objects(LAB[capability], RDFS.subClassOf)
                if str(c).startswith(str(LAB)) and c not in (LAB.ProcessCapability, LAB.AuxiliaryCapability)]

    def specializes(self, capability: str) -> str | None:
        """The capability a class narrows, if it narrows one (BottomUpFilling: Filling)."""
        return next(iter(self.lineage(capability)[1:]), None)

    def constraints(self, capability: str) -> list[Stated]:
        """What a capability of the class needs, does and keeps, its own and those of the classes it
        narrows (the nearest says it for a property and kind); Post constraints on the product last,
        so that a planner reaches them after the state of the resource."""
        found: dict[tuple[str, str], list[Stated]] = {}
        for cls in self.lineage(capability):
            stated: dict[tuple[str, str], list[Stated]] = {}
            for kind, predicate in KINDS.items():
                for s in self._stated(LAB[cls], kind, predicate):
                    stated.setdefault((s.kind, s.prop), []).append(s)
            found = {**stated, **found}
        return sorted((s for group in found.values() for s in group),
                      key=lambda s: (list(KINDS).index(s.kind), self.product(s.prop), s.prop))

    def needs(self, result: str) -> list[Stated]:
        """The state that holds once a result is known (pprl:knownWhen), as goals."""
        return self._stated(LAB[result], "Pre", PPRL.knownWhen)

    def results(self, capability: str) -> list[str]:
        """The properties describing ``capability`` that say when they are known: what a requirement
        can ask of it as a result (a fill weight)."""
        return sorted({local(p) for cls in self.lineage(capability) for p in self.graph.subjects(LAB.characterizes, LAB[cls])
                       if self.graph.value(p, PPRL.knownWhen) is not None})

    def realized(self, skill_type: str) -> str | None:
        """The capability of its component a primitive of the type realizes (lab:realizes)."""
        found = self.graph.value(SKILLS[skill_type], LAB.realizes)
        return local(found) if found is not None else None

    def contributed(self, skill_type: str) -> str | None:
        found = self.graph.value(SKILLS[skill_type], LAB.contributes)
        return local(found) if found is not None else None

    def _below(self, cls: URIRef, top: URIRef) -> bool:
        return top in set(self.graph.transitive_objects(cls, RDFS.subClassOf))

    def product(self, prop: str) -> bool:
        """A property of the product (pprl:ProductProperty), not of a resource."""
        return self._below(LAB[prop], PPRL.ProductProperty)

    def process(self, capability: str) -> bool:
        return self._below(LAB[capability], LAB.ProcessCapability)

    def narrower(self, prop: str) -> set[str]:
        """The properties narrower than ``prop`` (its subclasses: NestPosition, FillPosition of Position)."""
        return {local(c) for c in self.graph.transitive_subjects(RDFS.subClassOf, LAB[prop])} - {prop}

    def characterizes(self, prop: str) -> set[str]:
        return {local(c) for c in self.graph.objects(LAB[prop], LAB.characterizes)}

    def describing(self, capability: str) -> list[str]:
        """The properties that describe the capability class (lab:characterizes), by local name."""
        return sorted(local(p) for p in self.graph.subjects(LAB.characterizes, LAB[capability]))

    def rate_of(self, prop: str) -> str | None:
        """The property ``prop`` is the rate of, per second (FlowRate: ContentVolume; 0.10)."""
        found = self.graph.value(LAB[prop], LAB.rateOf)
        return local(found) if found is not None else None

    def classifying(self, prop: str) -> list[str]:
        """The properties that classify the measured property ``prop`` against the product's requirement (lab:classifies, 0.18:
        FillResult of FillWeight)."""
        return sorted(local(p) for p in self.graph.subjects(LAB.classifies, LAB[prop]))

    def judged(self, capability: str) -> dict[str, tuple[str, str]]:
        """What a resource judges the product to be with a capability of the class (0.39): the properties that describe it and name
        both values, the one given where the product meets what is asked and the other (InspectionResult: Passed, Failed)."""
        found = {}
        for cls in self.lineage(capability):
            for prop in self.describing(cls):
                values = [self.graph.value(LAB[prop], p) for p in (LAB.conformingValue, LAB.nonconformingValue)]
                if None not in values:
                    found.setdefault(prop, (local(values[0]), local(values[1])))
        return found

    def unit(self, prop: str) -> str | None:
        found = self.graph.value(LAB[prop], LAB.unit)
        return str(found) if found is not None else None

    def value_type(self, prop: str) -> str | None:
        found = self.graph.value(LAB[prop], LAB.valueType)
        return str(found) if found is not None else None

    def compared_as(self, prop: str) -> str | None:
        """How what a product requires of a property is compared with what a resource states of it (lab:comparedAs)."""
        found = self.graph.value(LAB[prop], LAB.comparedAs)
        return str(found) if found is not None else None

    def label(self, iri_name: str) -> str | None:
        found = self.graph.value(LAB[iri_name], RDFS.label)
        return str(found) if found is not None else None

    def skill_types(self) -> list[str]:
        return sorted(local(s) for s in self.graph.subjects(RDFS.subClassOf, URIRef("http://www.w3id.org/hsu-aut/css#Skill"))
                      if str(s).startswith(str(SKILLS)))
