"""The validator of the execution model (section 11 of ``docs/execution-model.md``): modreg's check of what the model says.

    findings = validate(environment)            # environment: the dict of an AAS JSON file, one AAS or a whole line

``modplan.execution.read`` reads the environment and reports the structure, reference and formula codes as it reads; the
validator adds every other code of section 11 over that reading, and gives all findings sorted as section 15 says (by path, then
code). A rule that needs what is not in the environment (a component's AAS, the vocabulary) leaves it unchecked: a profile of one
module checks what it holds. ``level.derived`` is checked from Phase 5, with modplan's compose.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Iterator, Optional

from modplan.execution import (
    And, Condition, Effect, Exists, Finding, FixedSubject, Fluent, ForAll, FormulaOperand, Literal, Not, OneOf, Or,
    Reading, RequirementSubject, RuntimeSubject, State, SubjectRef, When, Vocabulary, degree, is_implied, piecewise, read,
)

from . import execution_call, execution_levels
from .environment import Environment, children, semantic_id
from .ontology import Finding as Line

SEVERITIES = {
    "operand.type": "error", "operator.cardinality": "error", "operator.unchanged": "error", "operator.during": "error",
    "operator.equal-measured": "warning", "formula.linear": "error", "effect.conflict": "error", "effect.target": "error",
    "declaration.vocabulary": "error", "declaration.kind": "error", "declaration.missing": "error",
    "constraint.state": "error", "call.realized-by": "error", "call.coverage": "error", "call.range": "error",
    "level.widening": "error", "level.incomplete": "warning",
    "dynamics.rate-missing": "error", "dynamics.operator": "error", "dynamics.event-rate": "error",
    "derivation.target": "error", "derivation.value-type": "error", "derivation.missing": "error",
    "goal.time": "error", "metric.unknown": "error",
    "reference.type-element": "error", "reference.meaning": "error", "declaration.type": "warning",
}
RULES = {
    "structure.kind": "a term's semanticId is a known kind and its children are the kind's",
    "structure.meaning": "a Fluent has exactly one supplemental semanticId, a vocabulary property",
    "structure.operand": "a relation or effect has its Fluent and exactly one operand, or none for measured, unchanged, clear and a Process's effect",
    "structure.rate": "a Rate only on an End effect or a Process's effect",
    "structure.not-arity": "Not has exactly one term",
    "structure.placement": "condition kinds in conditions, effect kinds in effects, OneOf at End and not nested",
    "structure.expected-outcome": "at most one Outcome of a OneOf is qualified ExpectedOutcome",
    "structure.subject-name": "every subject (a SubjectContainer, a Subjects item) has an English displayName",
    "reference.unresolved": "the reference does not resolve",
    "reference.subject": "a Fluent's Subject is a subject of its capability (SubjectSet, Subjects) or goal, or an enclosing quantifier's Variable",
    "reference.scope": "a quantifier's Variable is used only inside it",
    "formula.syntax": "the formula does not parse",
    "formula.argument": "an index $i of the formula is not an item of its Arguments",
    "formula.argument-name": "an Argument of the formula has no English displayName",
    "formula.unused": "an Argument is not used by the formula",
    "operand.type": "a literal's valueType, or a Fluent operand's, does not match the first Fluent's property's value type",
    "operator.cardinality": "the operator symbol does not suit the property's cardinality and value type",
    "operator.unchanged": "unchanged only in an Invariant",
    "operator.during": "During allows only assign",
    "operator.equal-measured": "equal on a property that an effect makes measured",
    "formula.linear": "the formula is not linear in the states that change (and has no min or max over one where it is watched over time)",
    "effect.conflict": "two assigns of one variable in one phase",
    "effect.target": "the effect targets a variable that is not declared",
    "declaration.vocabulary": "value type and cardinality are not the vocabulary's",
    "declaration.kind": "more than one mapping sinks into the variable, or one into a variable with a Derivation",
    "declaration.missing": "the subject's property is not declared",
    "constraint.state": "a BasicConstraint names a state property",
    "call.realized-by": "a capability with a SkillInvocation is not realized by exactly one Operation",
    "call.coverage": "the SkillInvocation does not send exactly the inputs of the Operation, or names what is not its output",
    "call.range": "a free input's Range is not within the Minimum and Maximum of the input it is sent to",
    "level.widening": "a specialization widens or contradicts the capability it specializes",
    "level.incomplete": "a specialization lacks a term of the capability it specializes",
    "dynamics.rate-missing": "a Process's effect has no Rate",
    "dynamics.operator": "a Process's effects are increase or decrease only",
    "dynamics.event-rate": "an Event's effect has a Rate",
    "derivation.target": "only a variable whose meaning is derived has a Derivation",
    "derivation.value-type": "a Derivation is on a variable that is neither boolean nor a reference whose value is item 1 of its Subjects, "
                             "known only at run time",
    "derivation.missing": "a derived variable has neither a Derivation nor a mapping that sinks into it",
    "goal.time": "a Within's Time is not a positive number",
    "metric.unknown": "an Argument of the Metric is not total-time, total-cost, a preference of the goal or a subject's state",
    "reference.type-element": "an Argument reads an element its subject's type does not make mandatory",
    "reference.meaning": "an Argument's meaning is not that of the element it reads",
    "declaration.type": "the property is not declared by the subject's type",
}

PROPERTY_CONSTRAINT_CONTAINER = "https://admin-shell.io/idta/CapabilityDescription/PropertyConstraintContainer/1/0"
BASIC_CONSTRAINT = "https://admin-shell.io/idta/CapabilityDescription/PropertyConstraintType/BasicConstraint/1/0"
CONSTRAINT_HAS_PROPERTY = "https://admin-shell.io/idta/CapabilityDescription/ConstraintHasProperty/1/0"
CONDITION_PHASES = ("pre", "invariant", "post")
EFFECT_PHASES = ("start", "during", "end")
SINGLE_OPERATORS = {"eq", "neq", "assign", "unchanged", "measured", "clear"}
NUMERIC_OPERATORS = {"lt", "leq", "gt", "geq", "increase", "decrease"}
SET_OPERATORS = {"in", "notin", "add", "remove"}
CHANGING = {"assign", "increase", "decrease", "measured", "clear", "add", "remove"}
# The phases of the atoms of a Process or an Event (draft 2): its effects, and its condition, which is watched over time.
WATCHED = ("invariant", "watch")


def validate(environment: dict, vocabulary: Optional[Vocabulary] = None) -> list[Finding]:
    """Every finding of section 11 in the environment: the reader's and the validator's, sorted by path, then code.
    ``vocabulary`` is the lab's (read from the ontologies beside this repository if not given); without one, the rules that
    compare with it are not checked."""
    vocabulary = Vocabulary.default() if vocabulary is None else vocabulary
    reading = read(environment, vocabulary)
    model = _Model(Environment(environment), reading, vocabulary)
    found = [*reading.findings]
    for rule in (operand_types, operators, equal_on_measured, linear_formulas, effect_conflicts, declarations_missing,
                 declaration_vocabulary, declaration_kinds, constraints_on_state, calls, specialization,
                 dynamics, derivations, goals, type_elements, declaration_types):
        found += rule(model)
    return sorted(set(found), key=lambda f: (f.path, f.code))


def check(environment: dict, vocabulary: Optional[Vocabulary] = None, partial: bool = False) -> list[Line]:
    """The findings of ``validate`` in the form of modreg's ontology check (``error: <path>: <message>``; the warnings of
    section 11 are ``warning``). A ``partial`` environment (one AAS of a module, whose components are registered apart) does not
    report what it cannot resolve: its references that lead out of it."""
    return [Line(f.severity, f.path, f"{f.code}: {RULES[f.code]}") for f in validate(environment, vocabulary)
            if not (partial and f.code == "reference.unresolved")]


# ── What the rules read ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class Atom:
    """A relation or an effect, the phase it is in (``when`` for the condition of a When, ``goal`` in a Goal) and the
    subjects of the capability or goal it belongs to."""
    term: Condition | Effect
    phase: str
    subjects: tuple


@dataclass
class _Model:
    environment: Environment
    reading: Reading
    vocabulary: Vocabulary

    @cached_property
    def atoms(self) -> list[Atom]:
        found: list[Atom] = []
        for capability in self.reading.capabilities:
            for phase in CONDITION_PHASES + EFFECT_PHASES:
                found += _atoms(getattr(capability, phase), phase, capability.subjects)
        for goal in self.reading.goals:
            found += _atoms(goal.condition, "goal", goal.subjects)
            for constraint in goal.constraints:
                found += _atoms(constraint.condition + constraint.trigger + constraint.witness, "goal", goal.subjects)
            for preference in goal.preferences:
                found += _atoms(preference.condition, "goal", goal.subjects)
        for dynamic in self.reading.dynamics:
            found += _atoms(dynamic.condition, "watch", dynamic.subjects)
            found += _atoms(dynamic.effects, dynamic.kind, dynamic.subjects)
        for variable in self.reading.knowledge:
            if variable.derivation is not None:
                found += _atoms(variable.derivation.holds, "goal", variable.derivation.subjects)
        return found

    @cached_property
    def changed(self) -> set[str]:
        """The properties some effect of the environment changes."""
        return {a.term.property for a in self.atoms if isinstance(a.term, Effect) and a.term.op in CHANGING}

    @cached_property
    def fluents(self) -> list[tuple[Fluent, Atom, str]]:
        """Every Fluent of an atom with its atom and its role: ``target`` (the first child of an effect),
        ``read`` (the first child of a relation) or ``operand`` (the second child of either)."""
        found = []
        for atom in self.atoms:
            term = atom.term
            if term.fluent is not None:
                found.append((term.fluent, atom, "target" if isinstance(term, Effect) else "read"))
            if isinstance(term.operand, Fluent):
                found.append((term.operand, atom, "operand"))
        return found

    @cached_property
    def measured(self) -> set[str]:
        return {a.term.property for a in self.atoms if isinstance(a.term, Effect) and a.term.op == "measured"}

    @cached_property
    def declared(self) -> set[tuple[Optional[str], Optional[str]]]:
        return {(k.subject, k.property) for k in self.reading.knowledge}

    def formulas(self) -> Iterator[tuple[FormulaOperand, str, bool]]:
        """Every formula, the path of its element and whether its condition is watched over time (an Invariant, a Process's or an
        Event's condition: section 5.5)."""
        for atom in self.atoms:
            if isinstance(atom.term, Fluent):
                continue
            if isinstance(atom.term.operand, FormulaOperand):
                yield atom.term.operand, atom.term.operand_path or f"{atom.term.path}/Term_01", atom.phase in WATCHED
            if isinstance(getattr(atom.term, "rate", None), FormulaOperand):
                yield atom.term.rate, f"{atom.term.path}/Rate", atom.phase in WATCHED
        for capability in self.reading.capabilities:
            for name, operand in (("Duration", capability.duration), ("Cost", capability.cost)):
                if isinstance(operand, FormulaOperand):
                    yield operand, f"{capability.path}/CapabilityRelations/{name}/Formula", False
        for goal in self.reading.goals:
            if goal.metric is not None and isinstance(goal.metric.operand, FormulaOperand):
                yield goal.metric.operand, f"{goal.metric.path}/Formula", False

    def property(self, iri: Optional[str]):
        """The vocabulary's entry for a property with a value type and a cardinality (that of a state variable), or None."""
        found = self.vocabulary.properties.get(iri)
        return found if found is not None and found.value_type and found.cardinality else None

    def fixed(self, subjects: tuple, reference) -> Optional[str]:
        """The identity of a fixed subject that is in the environment, where ``reference`` names one."""
        if not isinstance(reference, SubjectRef) or reference.index >= len(subjects):
            return None
        subject = subjects[reference.index]
        return subject.target if isinstance(subject, FixedSubject) and self.environment.holds(subject.target) else None


def _atoms(terms, phase: str, subjects: tuple) -> Iterator[Atom]:
    for term in terms:
        if isinstance(term, (Condition, Effect)):
            yield Atom(term, phase, subjects)
        elif isinstance(term, (And, Or)):
            yield from _atoms(term.terms, phase, subjects)
        elif isinstance(term, Not):
            yield from _atoms((term.term,), phase, subjects)
        elif isinstance(term, (Exists, ForAll)):
            yield from _atoms(term.body, phase, subjects)
        elif isinstance(term, When):
            yield from _atoms(term.condition, "when", subjects)
            yield from _atoms(term.then, phase, subjects)
        elif isinstance(term, OneOf):
            for outcome in term.outcomes:
                yield from _atoms(outcome.condition, "post", subjects)      # D40: what selects it, after the action
                yield from _atoms(outcome.effects, phase, subjects)


def _finding(code: str, path: str) -> Finding:
    return Finding(code, path, SEVERITIES[code])


# ── Atoms: operands and operators ────────────────────────────────────────────

def operand_types(model: _Model) -> list[Finding]:
    """[`operand.type`] A literal's valueType is the first Fluent's property's value type (a reference value is a ValueReference to its
    IRI, never an ``xs:anyURI`` Property: draft 9), a formula gives a number, a Fluent operand has the value type of the first Fluent and is single-valued; reported at the operand."""
    found = []
    for atom in model.atoms:
        term = atom.term
        if isinstance(term, Fluent) or term.operand is None:
            continue
        known = model.vocabulary.properties.get(term.property)
        path = term.operand_path or f"{term.path}/Term_01"
        if known is None or known.value_type is None:
            continue
        if isinstance(term.operand, Literal) and (term.operand.xsd == "xs:anyURI" or term.operand.type != {"reference": "iri"}.get(
                known.value_type, known.value_type)):
            found.append(_finding("operand.type", path))
        elif isinstance(term.operand, FormulaOperand) and known.value_type != "number":
            found.append(_finding("operand.type", path))
        elif isinstance(term.operand, Fluent):
            other = model.vocabulary.properties.get(term.operand.property)
            if other is not None and other.value_type and (other.value_type != known.value_type or other.cardinality == "set"):
                found.append(_finding("operand.type", path))
    return found


def operators(model: _Model) -> list[Finding]:
    """[`operator.unchanged`] ``unchanged`` only in an Invariant, [`operator.during`] During only ``assign``,
    [`operator.cardinality`] the operator suits the property's cardinality and value type (5.4); reported at the relation or effect, whose
    supplemental semanticId the operator is."""
    found = []
    for atom in model.atoms:
        term = atom.term
        if isinstance(term, Fluent):
            continue
        known = model.property(term.property)
        if term.op == "unchanged" and atom.phase != "invariant":
            found.append(_finding("operator.unchanged", term.path))
        if atom.phase == "during" and term.op != "assign":
            found.append(_finding("operator.during", term.path))
        # D40: in/notin of a number with a requirement subject (bound to a Range) as the operand: within it.
        ranged = term.op in ("in", "notin") and isinstance(term.operand, SubjectRef) and \
            term.operand.index < len(atom.subjects) and isinstance(atom.subjects[term.operand.index], RequirementSubject)
        if known is not None and not (ranged and known.value_type == "number") and \
                not _suits(term.op, known.cardinality, known.value_type):
            found.append(_finding("operator.cardinality", term.path))
    return found


def _suits(op: Optional[str], cardinality: str, value_type: str) -> bool:
    """Whether the operator is one of the table of 5.4 for a property of this cardinality and value type (an unknown one is the
    reader's finding)."""
    if op not in SINGLE_OPERATORS | NUMERIC_OPERATORS | SET_OPERATORS:
        return True
    if cardinality == "set":
        return op in SET_OPERATORS
    return op in SINGLE_OPERATORS or op in NUMERIC_OPERATORS and value_type == "number"


def equal_on_measured(model: _Model) -> list[Finding]:
    """[`operator.equal-measured`] A condition does not use ``eq`` on a property that some effect makes ``measured``."""
    return [Finding("operator.equal-measured", a.term.path, "warning") for a in model.atoms
            if isinstance(a.term, Condition) and a.term.op == "eq" and a.term.property in model.measured]


# ── Formulas ─────────────────────────────────────────────────────────────────

def linear_formulas(model: _Model) -> list[Finding]:
    """[`formula.linear`] A formula is linear in every name that reads a state some effect of the environment changes (an effect of
    an action, a Process or an Event); a ``min`` or ``max`` over one is not, where the condition is watched over time (5.5)."""
    found = []
    for formula, path, watched in model.formulas():
        varying = {i for i, argument in enumerate(formula.arguments) if isinstance(argument, State) and argument.property in model.changed}
        if formula.ast is not None and (degree(formula.ast, varying) > 1 or watched and piecewise(formula.ast, varying)):
            found.append(_finding("formula.linear", path))
    return found


# ── Effects ──────────────────────────────────────────────────────────────────

def effect_conflicts(model: _Model) -> list[Finding]:
    """[`effect.conflict`] Effects that are applied together (those of a phase outside a When, and those of one Outcome) do not
    assign one variable different operands; the later term is reported."""
    found = []
    for capability in model.reading.capabilities:
        for phase in EFFECT_PHASES:
            terms = getattr(capability, phase)
            for group in _applied_together(terms):
                for i, later in enumerate(group):
                    if any(_conflict(earlier, later) for earlier in group[:i]):
                        found.append(_finding("effect.conflict", later.path))
    for event in (d for d in model.reading.dynamics if d.kind == "event"):            # an Event's effects apply together (7.1)
        for group in _applied_together(event.effects):
            for i, later in enumerate(group):
                if any(_conflict(earlier, later) for earlier in group[:i]):
                    found.append(_finding("effect.conflict", later.path))
    return found


def _applied_together(terms) -> list[list[Effect]]:
    """The groups of effects that happen together: those that always do, and those with each Outcome of a OneOf."""
    always, outcomes = _always(terms)
    return [always, *[always + group for group in outcomes]]


def _always(terms) -> tuple[list[Effect], list[list[Effect]]]:
    """The effects of ``terms`` that happen whatever else (through And and ForAll, not When), and the effects of each Outcome."""
    always: list[Effect] = []
    outcomes: list[list[Effect]] = []
    for term in terms:
        if isinstance(term, Effect):
            always.append(term)
        elif isinstance(term, (And, ForAll)):
            inner = _always(term.terms if isinstance(term, And) else term.body)
            always += inner[0]
            outcomes += inner[1]
        elif isinstance(term, OneOf):
            outcomes += [[a.term for a in _atoms(o.effects, "end", ()) if isinstance(a.term, Effect) and not _restates(a.term, o)]
                         for o in term.outcomes]
    return always, outcomes


def _restates(effect: Effect, outcome) -> bool:
    """The Outcome's effect assigns what its own Condition says already holds (``InspectionResult = Passed`` where it is
    selected by ``InspectionResult = Passed``, the verdict an End effect wrote from the Operation's output): it changes nothing
    at run time, and says to a planner, which cannot know the output, what the branch leaves."""
    return effect.op == "assign" and any(
        isinstance(c, Condition) and c.op == "eq" and c.subject == effect.subject and c.property == effect.property
        and c.operand == effect.operand for c in outcome.condition)


def _conflict(earlier: Effect, later: Effect) -> bool:
    return (earlier.op == later.op == "assign" and earlier.subject is not None and earlier.subject == later.subject
            and earlier.property == later.property and earlier.operand != later.operand)


# ── Declarations ─────────────────────────────────────────────────────────────

def declarations_missing(model: _Model) -> list[Finding]:
    """[`effect.target`] An effect, and [`declaration.missing`] a condition, a Fluent operand or an Argument, on a fixed subject reads or
    changes a state variable its AAS declares; reported at the Fluent. (A unit's variables are those of its product type, a run-time
    subject's those of whatever it is bound to: checked when the batch is known and when the planner grounds them.) The implied
    occupancy is not checked: the resource's Occupying already checks the declaration of OccupiedBy."""
    found = []
    for fluent, atom, role in model.fluents:
        if is_implied(fluent):
            continue
        identity = model.fixed(atom.subjects, fluent.subject)
        if identity is not None and (identity, fluent.property) not in model.declared:
            found.append(_finding("effect.target" if role == "target" else "declaration.missing", fluent.path))
    for atom in model.atoms:
        term = atom.term
        if isinstance(term, Fluent):
            continue
        for operand, path in ((term.operand, term.operand_path or f"{term.path}/Term_01"), (getattr(term, "rate", None), f"{term.path}/Rate")):
            if isinstance(operand, FormulaOperand):
                found += _reads(model, operand, path, atom.subjects)
    for capability in model.reading.capabilities:
        if isinstance(capability.duration, FormulaOperand):
            found += _reads(model, capability.duration, f"{capability.path}/CapabilityRelations/Duration/Formula", capability.subjects)
    return found


def _reads(model: _Model, formula: FormulaOperand, path: str, subjects: tuple) -> list[Finding]:
    return [_finding("declaration.missing", f"{path}/Arguments/{i}") for i, argument in enumerate(formula.arguments)
            if isinstance(argument, State) and (model.fixed(subjects, argument.subject), argument.property) not in model.declared
            and model.fixed(subjects, argument.subject) is not None]


def declaration_vocabulary(model: _Model) -> list[Finding]:
    """[`declaration.vocabulary`] A state variable's value type and cardinality are the vocabulary's; a property a term is about
    has both there."""
    if not model.vocabulary.properties:
        return []
    found = []
    for variable in model.reading.knowledge:
        known = model.vocabulary.properties.get(variable.property)
        if variable.property and (known is None or (variable.value_type, variable.cardinality) != (known.value_type, known.cardinality)):
            found.append(_finding("declaration.vocabulary", variable.path))
    for fluent, _, _ in model.fluents:
        known = model.vocabulary.properties.get(fluent.property)
        if known is not None and not (known.value_type and known.cardinality):
            found.append(_finding("declaration.vocabulary", fluent.path))
    return found


def declaration_kinds(model: _Model) -> list[Finding]:
    """[`declaration.kind`] At most one AIMC mapping sinks into a variable, and none into one with a Derivation."""
    return [_finding("declaration.kind", k.path) for k in model.reading.knowledge
            if k.mappings > 1 or k.mappings and k.derivation is not None]


def constraints_on_state(model: _Model) -> list[Finding]:
    """[`constraint.state`] A BasicConstraint of a ConstraintSet is about properties of the capability, none of them a state
    property (one with a cardinality in the vocabulary, D5)."""
    found = []

    def walk(element: dict, path: str) -> None:
        if semantic_id(element) == PROPERTY_CONSTRAINT_CONTAINER:
            constraint = next((c for c in children(element) if semantic_id(c) == BASIC_CONSTRAINT), None)
            if constraint is not None and any(model.property(m) for m in _constrained(element, model)):
                found.append(_finding("constraint.state", f"{path}/{constraint.get('idShort')}"))
        for i, child in enumerate(children(element)):
            walk(child, f"{path}/{child.get('idShort', i)}")

    for submodel in model.environment.submodels.values():
        for i, element in enumerate(submodel.get("submodelElements") or ()):
            walk(element, f"{submodel.get('idShort', '')}/{element.get('idShort', i)}")
    return found


def _constrained(container: dict, model: _Model) -> list[Optional[str]]:
    """The meanings of the capability properties that the ConstraintHasProperty relations of a constraint container name."""
    properties = [p for c in model.reading.capabilities for p in c.properties]
    relations = [item for group in children(container) for item in children(group) if semantic_id(item) == CONSTRAINT_HAS_PROPERTY]
    found = []
    for relation in relations:
        keys = [k["value"] for k in (relation.get("second") or {}).get("keys") or ()]
        if keys and keys[0] in model.environment.submodels:
            path = "/".join([model.environment.submodels[keys[0]].get("idShort", ""), *keys[1:]])
            found += [p.meaning for p in properties if path == p.path or path.startswith(p.path + "/")]
    return found


# ── SkillInvocations and levels ──────────────────────────────────────────────────

def calls(model: _Model) -> list[Finding]:
    """[`call.realized-by`], [`call.coverage`] and [`call.range`] (section 9, D40): see ``execution_call``."""
    return [f for c in model.reading.capabilities for f in execution_call.check(c, model.environment)]


def specialization(model: _Model) -> list[Finding]:
    """[`level.widening`] and [`level.incomplete`] (section 10): see ``execution_levels``."""
    return execution_levels.check(model.reading, model.environment)


# ── Processes, events, derivations, goals (draft 2) ──────────────────────────

def dynamics(model: _Model) -> list[Finding]:
    """[`dynamics.operator`] A Process's effects are ``increase`` or ``decrease``, [`dynamics.rate-missing`] each with a Rate, and
    [`dynamics.event-rate`] an Event's effects have none (7.1). (An effect with another operator is reported for its operator only.)"""
    found = []
    for dynamic in model.reading.dynamics:
        for atom in _atoms(dynamic.effects, dynamic.kind, dynamic.subjects):
            term = atom.term
            if isinstance(term, Fluent):
                continue
            if dynamic.kind == "process" and term.op is not None:
                if term.op not in ("increase", "decrease"):
                    found.append(_finding("dynamics.operator", term.path))
                elif term.rate is None and term.rate_path is None:
                    found.append(_finding("dynamics.rate-missing", term.path))
            elif dynamic.kind == "event" and term.rate_path is not None:
                found.append(_finding("dynamics.event-rate", term.rate_path))
    return found


def derivations(model: _Model) -> list[Finding]:
    """[`derivation.target`] Only a variable whose meaning is derived has a Derivation, [`derivation.value-type`] a boolean one or one whose
    value is a reference, which is then the Derivation's second subject, known only at run time, and [`derivation.missing`] every derived
    variable has one, unless a mapping sinks into it: its resource reports it (7.2). Not checked without the vocabulary."""
    if not model.vocabulary.properties:
        return []
    found = []
    for variable in model.reading.knowledge:
        derived = model.vocabulary.is_derived(variable.property)
        if variable.derivation is None:
            if derived and not variable.mappings:
                found.append(_finding("derivation.missing", variable.path))
            continue
        if not derived:
            found.append(_finding("derivation.target", variable.derivation.path))
        subjects = variable.derivation.subjects
        if not (variable.value_type == "boolean" or variable.value_type == "reference" and len(subjects) > 1
                and isinstance(subjects[1], RuntimeSubject)):
            found.append(_finding("derivation.value-type", variable.derivation.path))
    return found


def goals(model: _Model) -> list[Finding]:
    """[`goal.time`] A Within's Time is a positive number, and [`metric.unknown`] every Argument of a Metric's Objective (or its single
    ValueReference) is total-time, total-cost, a preference of the goal or a subject's state (8)."""
    found = []
    for goal in model.reading.goals:
        for constraint in goal.constraints:
            if constraint.kind == "within" and not (constraint.time is not None and constraint.time > 0):
                found.append(_finding("goal.time", constraint.time_path or constraint.path))
        metric = goal.metric
        if metric is None:
            continue
        if isinstance(metric.operand, FormulaOperand):
            found += [_finding("metric.unknown", f"{metric.path}/Formula/Arguments/{i}")
                      for i, argument in enumerate(metric.operand.arguments) if argument is None]
        elif metric.operand is None and metric.reference_path is not None:
            found.append(_finding("metric.unknown", metric.reference_path))
    return found


# ── Through the types (draft 10, D39) ────────────────────────────────────────

LAB = "https://smartproductionlab.aau.dk/semantics/"
POSE = {f"{LAB}AbsoluteX", f"{LAB}AbsoluteY", f"{LAB}AbsoluteZ", f"{LAB}AbsoluteYaw"}   # what an Argument reads of a coordinate


def _type_of(subjects: tuple, reference) -> Optional[dict]:
    """The elements of the Type AAS a run-time subject stands for (``modreg.conformance.type_elements``), or None where it stands
    for no known type (a place kind, a requirement, a fixed subject)."""
    from .conformance import type_elements
    if not isinstance(reference, SubjectRef) or reference.index >= len(subjects):
        return None
    stands_for = getattr(subjects[reference.index], "stands_for", None)
    return type_elements(stands_for) if stands_for else None


def _arguments(model: _Model) -> Iterator[tuple[FormulaOperand, str, tuple]]:
    """Every formula with the path of its Arguments' parent (the Formula) and the subjects its Arguments name."""
    for atom in model.atoms:
        term = atom.term
        if isinstance(term, Fluent):
            continue
        for operand, path in ((term.operand, term.operand_path or f"{term.path}/Term_01"), (getattr(term, "rate", None), f"{term.path}/Rate")):
            if isinstance(operand, FormulaOperand):
                yield operand, path, atom.subjects
    for capability in model.reading.capabilities:
        for name, operand in (("Duration", capability.duration), ("Cost", capability.cost)):
            if isinstance(operand, FormulaOperand):
                yield operand, f"{capability.path}/CapabilityRelations/{name}/Formula", capability.subjects
    for goal in model.reading.goals:
        if goal.metric is not None and isinstance(goal.metric.operand, FormulaOperand):
            yield goal.metric.operand, f"{goal.metric.path}/Formula", goal.subjects


def type_elements(model: _Model) -> list[Finding]:
    """[`reference.type-element`] An Argument that reads a run-time subject's element names an element its Type AAS makes mandatory,
    and [`reference.meaning`] carries that element's meaning (a coordinate's: a component of its absolute pose); at the Argument."""
    found = []
    for formula, path, subjects in _arguments(model):
        for i, argument in enumerate(formula.arguments):
            if not isinstance(argument, State) or argument.element is None:
                continue
            elements = _type_of(subjects, argument.subject)
            if elements is None:
                continue
            where = f"{path}/Arguments/{i}"
            entry = elements.get(argument.element)
            if entry is None or not entry[0]:
                found.append(_finding("reference.type-element", where))
                continue
            allowed = POSE if entry[2] else set(entry[1])
            if argument.property not in allowed:
                found.append(_finding("reference.meaning", where))
    return found


def declaration_types(model: _Model) -> list[Finding]:
    """[`declaration.type`] A Fluent on a capability's run-time subject names a meaning its Type AAS declares as a mandatory element of
    its Variables/Knowledge (a warning; a goal and a product type's dynamics know their product and are not checked so); at the Fluent."""
    found = []
    for fluent, atom, _ in model.fluents:
        if atom.phase not in CONDITION_PHASES + EFFECT_PHASES + ("when",):
            continue
        elements = _type_of(atom.subjects, fluent.subject)
        if elements is None or fluent.property is None:
            continue
        declared = {meaning for path, (mandatory, meanings, _) in elements.items()
                    if mandatory and path.startswith("Variables/Knowledge/") and path.count("/") == 2 for meaning in meanings}
        if fluent.property not in declared:
            found.append(_finding("declaration.type", fluent.path))
    return found
