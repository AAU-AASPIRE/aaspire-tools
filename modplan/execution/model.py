"""What the reader makes of an AAS environment: frozen dataclasses for the capabilities, goals and knowledge of the execution
model (``docs/execution-model.md``), and the findings where the model is not as it says.

Every class that section 15 (the canonical reading) states has a ``to_canonical()`` that gives exactly that JSON: IRIs
written with the prefixes ``lab:``, ``exec:`` and ``fixture:``, terms in idShort order. What the validator needs and the
canonical reading leaves out (the ``path`` of every element, RealizedBy and GeneralizedBy, the SkillInvocation, the property
set, the number of mappings that sink into a variable) is in the fields beside.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Union

from aas_model.constants import BASE_URL, LAB

FIXTURE_NAMESPACE = "urn:fixture:"
_EXEC = f"{BASE_URL}/execution/"
_VERSION = re.compile(r"/\d+/\d+$")

# The severities of the codes the reader reports (section 11); the validator adds the others.
SEVERITIES = {
    "structure.kind": "error", "structure.meaning": "error", "structure.operand": "error", "structure.rate": "error",
    "structure.not-arity": "error", "structure.placement": "error", "structure.subject-name": "error",
    "structure.expected-outcome": "error",
    "reference.unresolved": "error", "reference.subject": "error", "reference.scope": "error",
    "formula.syntax": "error", "formula.argument": "error", "formula.argument-name": "error", "formula.unused": "warning",
}


def compact(iri: str) -> str:
    """``iri`` with the prefix section 15 gives it: ``lab:``, ``fixture:``, or ``exec:`` (without the version suffix)."""
    if iri.startswith(LAB):
        return "lab:" + iri[len(LAB):]
    if iri.startswith(FIXTURE_NAMESPACE):
        return "fixture:" + iri[len(FIXTURE_NAMESPACE):]
    if iri.startswith(_EXEC):
        return "exec:" + _VERSION.sub("", iri[len(_EXEC):])
    return iri


def _compact(iri: Optional[str]) -> Optional[str]:
    return None if iri is None else compact(iri)


# ── Identities (section 13) ──────────────────────────────────────────────────
# An element is named `<submodel id>#<idShortPath>`, the idShortPath as the AAS API defines it (IDTA-01002 Part 2,
# `IdShortPath`, `PathItem`): idShorts joined by `.`, an item of a SubmodelElementList as `[n]`
# (`Measurements.Coordinates.TransferPoint`, `Steps[0].Value`), as the DMP names the state it projects.

_PATH_ITEM = re.compile(r"\.?([A-Za-z][A-Za-z0-9_]*)|\[([0-9]+)\]")


def id_short_path(parts) -> str:
    """The idShortPath of the parts of a path below a submodel (an item of a list is its index, `"0"`)."""
    out = ""
    for part in parts:
        part = str(part)
        out += f"[{part}]" if part.isdigit() else (f".{part}" if out else part)
    return out


def path_parts(path: str) -> list[str]:
    """The parts of an idShortPath, a list item as its index: `Steps[0].Value` -> `["Steps", "0", "Value"]`."""
    parts, at = [], 0
    while at < len(path):
        found = _PATH_ITEM.match(path, at)
        if found is None or (at == 0 and path.startswith(".")):
            raise ValueError(f"not an idShortPath: {path!r}")
        parts.append(found.group(1) or found.group(2))
        at = found.end()
    return parts


def element_identity(submodel_id: str, parts) -> str:
    """`<submodel id>#<idShortPath>`; the submodel's id where there are no parts."""
    path = id_short_path(parts)
    return f"{submodel_id}#{path}" if path else submodel_id


def split_identity(identity: str) -> tuple[str, list[str]]:
    """The submodel id and the path parts of an element's identity."""
    held, _, path = identity.partition("#")
    return held, (path_parts(path) if path else [])


# ── Findings ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Finding:
    """A rule of section 11 that the model breaks, at the idShort path (from the submodel) of the smallest element the
    rule is about."""
    code: str
    path: str
    severity: str = ""

    def __post_init__(self):
        if not self.severity:
            object.__setattr__(self, "severity", SEVERITIES[self.code])

    def to_canonical(self) -> dict:
        return {"code": self.code, "severity": self.severity, "path": self.path}


# ── Subjects ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class FixedSubject:
    """A particular asset or place: the identity of the AAS, or of the element (``<submodel id>#<idShortPath>``)."""
    name: str
    target: str

    def to_canonical(self) -> dict:
        return {"name": self.name, "fixed": self.target}


@dataclass(frozen=True)
class RuntimeSubject:
    """What the planner chooses and the behaviour tree binds: it stands for an asset type, a place kind."""
    name: str
    stands_for: str

    def to_canonical(self) -> dict:
        return {"name": self.name, "standsFor": compact(self.stands_for)}


@dataclass(frozen=True)
class RequirementSubject:
    """What the unit's product requires: the element of its product type with this meaning."""
    name: str
    meaning: str

    def to_canonical(self) -> dict:
        return {"name": self.name, "requirement": compact(self.meaning)}


Subject = Union[FixedSubject, RuntimeSubject, RequirementSubject]


# ── Operands ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Literal:
    """A value: ``type`` is number, boolean, string or iri; ``xsd`` the valueType the element declares. An ``iri`` is a vocabulary
    individual, read from a ValueReference to its IRI (an ExternalReference, ``xsd`` empty); one read from an ``xs:anyURI`` Property
    has ``xsd`` ``xs:anyURI``, which draft 9 does not allow (``operand.type``)."""
    type: str
    value: Union[float, bool, str]
    xsd: str = ""

    def to_canonical(self) -> dict:
        return {self.type: compact(self.value) if self.type == "iri" else self.value}


@dataclass(frozen=True)
class SubjectRef:
    """An item of the capability's (or goal's) Subjects, by index."""
    index: int

    def to_canonical(self) -> dict:
        return {"subject": self.index}


@dataclass(frozen=True)
class VariableRef:
    """The variable of an enclosing quantifier, by the number the reader gave it (``v0``, ``v1``)."""
    id: str

    def to_canonical(self) -> dict:
        return {"variable": self.id}


@dataclass(frozen=True)
class Parameter:
    """An Operation variable: ``operation`` is the idShort path of the Operation, ``variable`` the variable's idShort;
    ``output`` where it is an output (D40: what the call answered, known once the action has run)."""
    operation: str
    variable: str
    output: bool = False

    def to_canonical(self) -> dict:
        return {"parameter": {"operation": self.operation, "variable": self.variable, **({"output": True} if self.output else {})}}


@dataclass(frozen=True)
class Element:
    """A constant read with the model: an idShort path from the submodel's own, or ``<submodel id>#<idShortPath>`` where the
    element is in another AAS. ``property``: what is read of it, where an Argument says (draft 10: a coordinate's ``lab:AbsoluteZ``)."""
    path: str
    property: Optional[str] = None

    def to_canonical(self) -> dict:
        return {"element": self.path, **({"property": compact(self.property)} if self.property else {})}


@dataclass(frozen=True)
class State:
    """A subject's element read in a formula's Arguments (draft 10): its ``property`` (a meaning) and the ``element`` read, its
    idShort path in the subject's Type AAS (or, for a fixed subject, in its AAS). ``static``: the element is no state variable (not in
    the type's Variables/Knowledge) and is read from the AAS bound to the subject, not from the store."""
    subject: Union[SubjectRef, VariableRef]
    property: str
    element: Optional[str] = None
    static: bool = False

    def to_canonical(self) -> dict:
        reference = self.subject.to_canonical()
        key, value = next(iter(reference.items()))
        body = {key: value, "property": compact(self.property), **({"element": self.element} if self.element else {})}
        return {"static" if self.static else "state": body}


@dataclass(frozen=True)
class FormulaOperand:
    """A formula (``text`` over ``$0``, ``$1``, ..., and ``ast`` where it parses) and the operand each index stands for (its
    Arguments, in order). ``names`` are the English display names of the Arguments (None where one has none): not in the canonical
    reading, which nothing binds by them, but what a consumer calls an argument."""
    text: str
    ast: Optional[object]                                   # a grammar.Node
    arguments: tuple[Optional["Operand"], ...]
    names: tuple[Optional[str], ...] = ()
    meaning: Optional[str] = None                           # draft 10: what the result is, and its unit
    unit: Optional[str] = None

    def to_canonical(self) -> dict:
        found = {"formula": None if self.ast is None else self.ast.to_canonical()}
        if self.meaning:
            found["meaning"] = compact(self.meaning)
        if self.unit:
            found["unit"] = self.unit
        found["arguments"] = [None if argument is None else argument.to_canonical() for argument in self.arguments]
        return found


@dataclass(frozen=True)
class Fluent:
    """One property of one subject and nothing else (draft 6). As a term of a condition it holds where the boolean value is known true;
    as the first child of a relation or effect it is what the operator applies to; as the second it is an operand: the value of that
    property of that subject in the state the term is evaluated in. ``path`` is its own."""
    path: str
    property: Optional[str]
    subject: Optional[Union[SubjectRef, VariableRef]]

    def to_canonical(self) -> dict:
        return {"fluent": {"subject": None if self.subject is None else self.subject.to_canonical(),
                           "property": _compact(self.property)}}


@dataclass(frozen=True)
class MetricValue:
    """What an Argument of a goal's Metric stands for besides a subject's state: the plan's ``total-time`` or ``total-cost`` (8.3)."""
    metric: str                                             # total-time or total-cost

    def to_canonical(self) -> dict:
        return {"metric": self.metric}


@dataclass(frozen=True)
class Violations:
    """The violation count of a Preference of the goal (the number of units that violate it), by the preference's idShort."""
    preference: str

    def to_canonical(self) -> dict:
        return {"violations": self.preference}


Operand = Union[Literal, SubjectRef, VariableRef, Parameter, Element, State, FormulaOperand, MetricValue, Violations, Fluent]
Reference = Union[SubjectRef, VariableRef]


# ── Terms ────────────────────────────────────────────────────────────────────

class _Relation:
    """What a relation and an effect share: the Fluent (``Term_00``), the operator, and the operand (``Term_01``, none for
    ``unchanged``, ``measured`` and ``clear``). The subject and the property are those of the Fluent."""

    @property
    def subject(self) -> Optional[Union[SubjectRef, VariableRef]]:
        return None if self.fluent is None else self.fluent.subject

    @property
    def meaning(self) -> Optional[str]:
        return None if self.fluent is None else self.fluent.property

    def _args(self) -> list:
        return [*([] if self.fluent is None else [self.fluent.to_canonical()]),
                *([] if self.operand is None else [self.operand.to_canonical()])]


@dataclass(frozen=True)
class Condition(_Relation):
    """A relation (draft 6): its operator applied to a Fluent and an operand (none for ``unchanged``). ``path`` is the relation's."""
    path: str
    fluent: Optional[Fluent]
    op: Optional[str]
    operand: Optional[Operand] = None
    operand_path: Optional[str] = None                      # the path of the operand ``Term_01``, where there is one

    @property
    def property(self) -> Optional[str]:
        return self.meaning

    def to_canonical(self) -> dict:
        return {"condition": {"op": self.op, "args": self._args()}}


@dataclass(frozen=True)
class Effect(_Relation):
    """An effect (draft 6): its operator applied to a Fluent and an operand; an End effect may run at a ``rate``."""
    path: str
    fluent: Optional[Fluent]
    op: Optional[str]
    operand: Optional[Operand] = None
    rate: Optional[Operand] = None
    rate_path: Optional[str] = None                         # the path of the Rate element, where there is one
    operand_path: Optional[str] = None

    @property
    def property(self) -> Optional[str]:
        return self.meaning

    def to_canonical(self) -> dict:
        atom = {"op": self.op, "args": self._args()}
        if self.rate is not None:
            atom["rate"] = self.rate.to_canonical()
        return {"effect": atom}


@dataclass(frozen=True)
class And:
    terms: tuple["Term", ...]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"and": [t.to_canonical() for t in self.terms]}


@dataclass(frozen=True)
class Or:
    terms: tuple["Term", ...]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"or": [t.to_canonical() for t in self.terms]}


@dataclass(frozen=True)
class Not:
    """The negation of ``term``; where the model gives it more or fewer than one (a finding), the implicit And of them."""
    term: "Term"
    path: str = ""

    def to_canonical(self) -> dict:
        return {"not": self.term.to_canonical()}


@dataclass(frozen=True)
class Variable:
    """What a quantifier ranges over: its number in the capability, its name, and what it stands for."""
    id: str
    name: str
    stands_for: Optional[str]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"id": self.id, "name": self.name, "standsFor": _compact(self.stands_for)}


@dataclass(frozen=True)
class Exists:
    variable: Optional[Variable]
    body: tuple["Term", ...]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"exists": _quantified(self)}


@dataclass(frozen=True)
class ForAll:
    variable: Optional[Variable]
    body: tuple["Term", ...]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"forall": _quantified(self)}


def _quantified(term) -> dict:
    return {"variable": None if term.variable is None else term.variable.to_canonical(),
            "body": [t.to_canonical() for t in term.body]}


@dataclass(frozen=True)
class When:
    """The effects of ``then`` apply where the conditions of ``condition`` hold before the phase."""
    condition: tuple["Term", ...]
    then: tuple["Term", ...]
    path: str = ""

    def to_canonical(self) -> dict:
        return {"when": {"if": [t.to_canonical() for t in self.condition], "then": [t.to_canonical() for t in self.then]}}


@dataclass(frozen=True)
class Outcome:
    id: str                                                 # its idShort
    meaning: Optional[str]
    effects: tuple["Term", ...]
    path: str = ""
    condition: tuple["Term", ...] = ()                      # D40: what selects it, on the state after the action
    expected: bool = False                                  # draft 25: the one that normally happens (ExpectedOutcome)

    def to_canonical(self) -> dict:
        return {"id": self.id, "meaning": _compact(self.meaning), **({"expected": True} if self.expected else {}),
                **({"condition": [t.to_canonical() for t in self.condition]} if self.condition else {}),
                "effects": [t.to_canonical() for t in self.effects]}


@dataclass(frozen=True)
class OneOf:
    meaning: Optional[str]                                  # what is decided
    outcomes: tuple[Outcome, ...]
    path: str = ""

    @property
    def expected(self) -> Optional[Outcome]:
        """The Outcome that normally happens, where the capability says one (draft 25)."""
        return next((o for o in self.outcomes if o.expected), None)

    def to_canonical(self) -> dict:
        return {"oneOf": {"meaning": _compact(self.meaning), "outcomes": [o.to_canonical() for o in self.outcomes]}}


Term = Union[Condition, Effect, And, Or, Not, Exists, ForAll, When, OneOf]


# ── Capabilities, goals, knowledge ───────────────────────────────────────────

@dataclass(frozen=True)
class ModelReference:
    """A reference of the model as it is (``keys`` are (type, value)), and the identity of what it resolves to, if it does."""
    keys: tuple[tuple[str, str], ...]
    target: Optional[str] = None


@dataclass(frozen=True)
class CapabilityProperty:
    """A property of the capability's PropertySet: its idShort, its meaning and, where it is a Property, its value; where it is
    a Range, its bounds (D40: an input sent a Range is free)."""
    path: str
    id_short: str
    meaning: Optional[str]
    value: Optional[Literal] = None
    range: Optional[tuple[Optional[float], Optional[float]]] = None


@dataclass(frozen=True)
class CallInput:
    """One input of a SkillInvocation (D40): the Operation's variable it is sent to (its idShort; ``target`` the variable's idShort path,
    None where the reference resolves to nothing) and its operand; ``uuid`` where the uuid of the operand's IRI is sent."""
    variable: Optional[str]
    target: Optional[str]
    operand: Optional["Operand"]
    uuid: bool = False
    path: str = ""


@dataclass(frozen=True)
class SkillInvocation:
    """How the behaviour tree calls the realizing Operation (D40, replacing the Lua Translation): an operand per input, the
    output and value that say it succeeded, the output with an error code (each an output's idShort path)."""
    inputs: tuple[CallInput, ...] = ()
    success: Optional[tuple[Optional[str], Optional["Literal"]]] = None
    error_code: Optional[str] = None
    path: str = ""


@dataclass(frozen=True)
class Capability:
    """A capability: who takes part, what must hold, what changes. ``path`` is its idShort path from the submodel; the
    fields after ``features`` are not in the canonical reading."""
    aas: str
    path: str
    meaning: Optional[str]
    subjects: tuple[Subject, ...]
    pre: tuple[Term, ...] = ()
    invariant: tuple[Term, ...] = ()
    post: tuple[Term, ...] = ()
    start: tuple[Term, ...] = ()
    during: tuple[Term, ...] = ()
    end: tuple[Term, ...] = ()
    duration: Optional[Operand] = None
    features: tuple[str, ...] = ()
    cost: Optional[Operand] = None                          # draft 2 (5.8)
    realized_by: tuple[ModelReference, ...] = ()
    generalized_by: tuple[ModelReference, ...] = ()
    call: Optional[SkillInvocation] = None
    properties: tuple[CapabilityProperty, ...] = ()

    def to_canonical(self) -> dict:
        return {
            "aas": self.aas, "meaning": _compact(self.meaning), "subjects": [s.to_canonical() for s in self.subjects],
            **{phase: [t.to_canonical() for t in getattr(self, phase)]
               for phase in ("pre", "invariant", "post", "start", "during", "end")},
            "duration": None if self.duration is None else self.duration.to_canonical(),
            "features": list(self.features),
            **({} if self.cost is None else {"cost": self.cost.to_canonical()}),
        }


@dataclass(frozen=True)
class Constraint:
    """A trajectory constraint of a goal (8.1): ``kind`` is always, sometime, atMostOnce, sometimeBefore, sometimeAfter or
    within; ``path`` is its idShort path, ``time`` a Within's seconds (None where it is not a number)."""
    id: str
    kind: str
    path: str
    condition: tuple[Term, ...] = ()
    trigger: tuple[Term, ...] = ()
    witness: tuple[Term, ...] = ()
    time: Optional[float] = None
    time_path: Optional[str] = None                         # the path of the Time element, None where there is none

    def to_canonical(self) -> dict:
        found: dict = {"id": self.id, "kind": self.kind}
        if self.kind in ("sometimeBefore", "sometimeAfter"):
            found["trigger"] = [t.to_canonical() for t in self.trigger]
            found["witness"] = [t.to_canonical() for t in self.witness]
        else:
            found["condition"] = [t.to_canonical() for t in self.condition]
        if self.kind == "within" and self.time is not None:
            found["time"] = self.time
        return found


@dataclass(frozen=True)
class Preference:
    """A soft goal (8.2): satisfied where its terms (an implicit And) hold at the end; it has no weight (draft 9: a metric argument that
    references it is its violation count, the coefficients are in the formula)."""
    id: str
    path: str
    condition: tuple[Term, ...]

    def to_canonical(self) -> dict:
        return {"id": self.id, "condition": [t.to_canonical() for t in self.condition]}


@dataclass(frozen=True)
class Metric:
    """What a plan is judged by (8.3): the direction of its Objective (Minimize, Maximize) and its operand, a formula whose Arguments are
    metric values, violation counts and states, or one such value alone. An Argument (or the single reference) that is none of these has
    the operand None (the validator's ``metric.unknown``). ``path`` is the Objective's, ``reference_path`` that of the single reference."""
    direction: Optional[str]
    operand: Optional[Operand]
    path: str = ""
    reference_path: Optional[str] = None

    def to_canonical(self) -> dict:
        return {"direction": self.direction, "operand": None if self.operand is None else self.operand.to_canonical()}


@dataclass(frozen=True)
class Goal:
    """What a batch (or any AAS that states a task) wants to hold at the end, for each of its subjects; since draft 2 also
    constraints on the whole plan, soft goals and a metric (section 8). ``features`` are those of draft 2's parts and their
    terms, not of the condition (a reading of draft 1 is unchanged)."""
    aas: str
    path: str
    subjects: tuple[Subject, ...]
    condition: tuple[Term, ...]
    constraints: tuple[Constraint, ...] = ()
    preferences: tuple[Preference, ...] = ()
    metric: Optional[Metric] = None
    features: tuple[str, ...] = ()

    def to_canonical(self) -> dict:
        found: dict = {"aas": self.aas, "subjects": [s.to_canonical() for s in self.subjects],
                       "condition": [t.to_canonical() for t in self.condition]}
        if self.constraints:
            found["constraints"] = [c.to_canonical() for c in self.constraints]
        if self.preferences:
            found["preferences"] = [p.to_canonical() for p in self.preferences]
        if self.metric is not None:
            found["metric"] = self.metric.to_canonical()
        if self.features:
            found["features"] = list(self.features)
        return found


@dataclass(frozen=True)
class Dynamics:
    """A Process or an Event of a Knowledge (7.1): what the world does without an action. ``path`` is its idShort path from the
    Variables submodel; the paths of its terms are the terms' own."""
    aas: str
    path: str
    kind: str                                               # process or event
    subjects: tuple[Subject, ...]
    condition: tuple[Term, ...]
    effects: tuple[Term, ...]
    features: tuple[str, ...] = ()

    def to_canonical(self) -> dict:
        return {"aas": self.aas, "kind": self.kind, "subjects": [s.to_canonical() for s in self.subjects],
                "condition": [t.to_canonical() for t in self.condition], "effects": [t.to_canonical() for t in self.effects],
                "features": list(self.features)}


@dataclass(frozen=True)
class Derivation:
    """The terms a derived boolean variable is true exactly when they hold (7.2); ``path`` is the idShort path of its SMC."""
    path: str
    subjects: tuple[Subject, ...]
    holds: tuple[Term, ...]
    features: tuple[str, ...] = ()

    def to_canonical(self) -> dict:
        return {"subjects": [s.to_canonical() for s in self.subjects], "holds": [t.to_canonical() for t in self.holds],
                "features": list(self.features)}


@dataclass(frozen=True)
class Knowledge:
    """The declaration of a state variable (section 7). ``mappings`` is the number of AIMC mapping sinks of the AAS that
    reference it; it is not in the canonical reading."""
    aas: str
    path: str
    subject: Optional[str]
    property: Optional[str]
    value_type: Optional[str]
    cardinality: Optional[str]
    initial: Optional[Literal]
    kind: str                                               # observed, asserted or derived
    mappings: int = 0
    derivation: Optional[Derivation] = None                 # draft 2 (7.2)

    def to_canonical(self) -> dict:
        found = {"aas": self.aas, "subject": self.subject, "property": _compact(self.property),
                 "valueType": self.value_type, "cardinality": self.cardinality,
                 "initial": None if self.initial is None else self.initial.to_canonical(), "kind": self.kind}
        if self.derivation is not None:
            found["derivation"] = self.derivation.to_canonical()
        return found


@dataclass(frozen=True)
class Reading:
    """Everything the reader found in an environment."""
    capabilities: tuple[Capability, ...]
    goals: tuple[Goal, ...]
    knowledge: tuple[Knowledge, ...]
    findings: tuple[Finding, ...]
    dynamics: tuple[Dynamics, ...] = ()

    def capability(self, path: str, aas: Optional[str] = None) -> Capability:
        """The capability at ``path`` (of ``aas``, where several AASs have one there); KeyError if there is none."""
        for capability in self.capabilities:
            if capability.path == path and aas in (None, capability.aas):
                return capability
        raise KeyError(path)

    @property
    def goal(self) -> Optional[Goal]:
        """The environment's goal, if it has exactly one."""
        return self.goals[0] if len(self.goals) == 1 else None

    def to_canonical(self) -> dict:
        """Section 15: capabilities keyed by path (by ``<aas id>#<path>`` where two AASs have one at the same), the goal
        (a list of them where the environment has several), knowledge sorted by AAS, subject and property, findings sorted
        by path and code."""
        paths = [c.path for c in self.capabilities]
        unique = len(set(paths)) == len(paths)
        goals = [g.to_canonical() for g in self.goals]
        dynamic_paths = [d.path for d in self.dynamics]
        dynamic_unique = len(set(dynamic_paths)) == len(dynamic_paths)
        found = {
            "capabilities": {(c.path if unique else f"{c.aas}#{c.path}"): c.to_canonical() for c in self.capabilities},
            "goal": goals[0] if len(goals) == 1 else (goals or None),
            "knowledge": [k.to_canonical() for k in sorted(
                self.knowledge, key=lambda k: (k.aas, k.subject or "", _compact(k.property) or ""))],
            "findings": [f.to_canonical() for f in sorted(self.findings, key=lambda f: (f.path, f.code))],
        }
        if self.dynamics:
            found["dynamics"] = {(d.path if dynamic_unique else f"{d.aas}#{d.path}"): d.to_canonical() for d in self.dynamics}
        return found
