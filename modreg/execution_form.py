"""A capability's conditions and effects in the execution model (docs/execution-model.md in aas-model), written from the
constraints the module spec and the vocabulary state for it (Phase 2 of the execution plan).

The constraints are first stated as the vocabulary and the module spec give them (`modreg.capabilities.Container`, the strings of
`modplan.expression`): each a Pre, Post or Invariant about a property of the capability, a state of the module or of the product
being a property too (the form of the BasicConstraint of IDTA 02020, which was the only form until 30 Nov 2026). They are written
in the capability's CapabilityRelations:

- a Pre or an Invariant comparison: a Relation of ConditionSet/Pre or /Invariant with the same operator (its symbol the node's
  supplemental semanticId) on the Fluent of the state; a boolean is a Relation `eq` of the Fluent and a True or False literal (draft 8:
  there is no bare Fluent); an Invariant `unchanged`: a Relation `unchanged`;
- a Post `= v`: an Effect `assign` in EffectSet/End; `+= x`: `increase`; `measured`: `measured`; `given`: `assign` of the value of
  the realizing Operation's parameter (left out where the skill takes none and the module publishes no such state: a servo arm
  turned to an angle, a robot's taught job);
- an Invariant `= formula` that no Post sets (a defined quantity: OutletImmersion): an Effect `assign` with the Formula in
  EffectSet/During;
- a property that is the rate of what an End effect changes (lab:rateOf): the Rate of that effect;
- a primitive's Completion After: the Duration, a Value or a Formula over the skill's parameters.

Who a term is about is a **subject** of the capability (its SubjectSet): the component's own AAS for its state, another
component's AAS for the state of that one, the LiquidProduct type for a property of the unit being processed (draft 10). A name of a constraint
that is a state (`LinearAxisPosition`, `ContentVolume`) is a (subject, meaning) of the new; a formula keeps its
text, the names becoming the indexes `$0`, `$1`, ... of its Arguments (draft 7), each an item with the spec's name as its display name that
references the property of the capability or, for a state, the subject and its element (draft 10: a RelationshipElement, the element
in the unit's type or the fixed subject's AAS) with the property as its supplemental semantic id. The display
names of the terms are generated (aas-model's `name_capability_terms`, when the CapabilityRelations is built), not written here. Every state of a fixed subject that a term
reads or changes is declared in that AAS's Variables/Knowledge (`Declarations`): **observed** where the module publishes it as a
data point (the axis's position and homed flag, the scale's weight), the AAS's AIMC mapping (`Describer.observed`) then
reading the data point and sinking it into the variable (a component's AAS has its own mapping, reading the module's interface: the
validator wants the one mapping in the same AAS); **asserted** otherwise (what only effects change: a scale's Tared). A Duration is
written where the skill's Completion is an After (the device runs for exactly that time, so it is the action's duration, spec 5.7);
a move or a closed-loop run has none, and its time is what its Rates imply. What stays in the ConstraintSet is what is for matching: a
constraint about a property that is no state (rule `constraint.state`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from aas_model.submodel_templates.execution import (
    ConditionSet, DuringTerms, EffectSet, EndTerms, ExecutionDuration, ExecutionSubject, FormulaOperand, InvariantTerms, PreTerms, Rate,
    StateEffect, SubjectElement, SubjectSet, TermValue, condition, effect, fluent, formula_fields, operand_fields, operator_name,
    OccupantSubject, type_element, type_reference,
)
from aas_model.submodel_templates.knowledge import Knowledge, StateVariable, StateVariableCardinality, StateVariableValueType
from aas_pydantic import ExternalReference, Key, ModelReference

from modgen.spec import Skill
from modplan.execution import Vocabulary as StateVocabulary
from modplan.expression import Formula, parse

from .profile import SKILLS, SMC, component_identity, meaning, text

SELF, UNIT = "self", "unit"        # the subjects that are no component: the capability's own resource, the unit of the product
UNIT_TYPE = "LiquidProduct"        # the Type AAS a unit stands for (draft 10): its Knowledge declares what the modules read of a unit
# What the occupant stands for (D50): the task, ``lab:Task``. Written out, not as aas-model's OccupantSubject, since a profile
# reads every subject back as an ExecutionSubject, without that class's default value.
TASK_REF = OccupantSubject().value
CONDITIONS = {"=": "eq", "!=": "neq", "<": "lt", "<=": "leq", ">": "gt", ">=": "geq"}   # the names of the symbols (relation1)


def words(name: str) -> str:
    """`LinearAxis` as `linear axis`."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()


def local(iri: str) -> str:
    return iri.rstrip("/").rsplit("/", 1)[-1]


def state_name(about: str) -> str:
    """The property a possibly dotted name is about (`LinearAxis.Position`: Position)."""
    return about.rpartition(".")[2]


def property_meaning(container, name: str) -> str:
    """The meaning (local name) of a capability property: its value's supplemental semantic id, else its name."""
    element = next(iter((container.PropertyProperty or container.PropertyRange or container.PropertySubmodelList).values()), None)
    return local(element.supplemental_semantic_ids[0]) if element is not None and element.supplemental_semantic_ids else name


def posted(spec, classes) -> frozenset[str]:
    """The properties (by meaning) that a Post of some capability of the module sets: what the vocabulary says of the capability
    `classes` and the spec states of its skills. An Invariant `= formula` about any other defines it."""
    from .capabilities import vocabulary
    found = {s.prop for cls in classes for s in vocabulary().constraints(cls) if s.kind == "Post"}
    for decl in spec.skills.values():
        found |= {state_name(about) for kind, about, _ in (decl.capability.conditions() if decl.capability else ()) if kind == "Post"}
    return frozenset(found)


@dataclass
class Declarations:
    """The state variables the terms of a module's capabilities read or change, by the component whose AAS declares them (None:
    the module's): the meanings (local names) in the order the terms found them."""
    found: dict[str | None, dict[str, None]] = field(default_factory=dict)
    points: dict[tuple[str | None, str], str] = field(default_factory=dict)      # (item, meaning) -> the data point that is its value
    # (item, variable) -> its meaning and value type where the variable is no lab term of that name (a signal a skill's Conditions read)
    given: dict[tuple[str | None, str], tuple[str, str | None]] = field(default_factory=dict)

    def add(self, item: str | None, prop: str) -> None:
        self.found.setdefault(item, {})[prop] = None

    def observed(self, item: str | None) -> dict[str, str]:
        """The variables of `item` that are observed: each with the data point whose mapping sinks into it (the data point the module publishes of the state)."""
        return {prop: self.points[(item, prop)] for prop in self.found.get(item, ()) if (item, prop) in self.points}

    def knowledge(self, item: str | None) -> Knowledge | None:
        """The Knowledge that declares `item`'s variables (asserted, or observed if a mapping sinks into it: `observed`), with the value type and cardinality the
        vocabulary gives its meaning (what it does not give is left out); None if there are none."""
        if not self.found.get(item):
            return None
        vocabulary = StateVocabulary.default().properties
        variables = {}
        for prop in self.found[item]:
            iri, value_type = self.given.get((item, prop), (meaning(prop), None))
            known = vocabulary.get(iri)
            variable = StateVariable.own(iri)
            if known is not None and known.value_type and variable.ValueType is None:
                variable.ValueType = StateVariableValueType(value=known.value_type)
            elif known is None and value_type is not None:
                variable.ValueType = StateVariableValueType(value=value_type)
                variable.Cardinality = StateVariableCardinality(value="single")
            if known is not None and known.cardinality and variable.Cardinality is None:
                variable.Cardinality = StateVariableCardinality(value=known.cardinality)
            variables[prop] = variable
        return Knowledge(variable=variables)


@dataclass
class Execution:
    """What writing the new form needs beside the module spec: the properties some Post sets, and the declarations the terms
    make (filled as they are written)."""
    changed: frozenset[str] = frozenset()
    module: str = ""                                          # the id of the module's AAS
    declared: Declarations = field(default_factory=Declarations)


def skill_start(skill: str) -> tuple[Key, ...]:
    """The keys down to the Start Operation of a skill, in the AAS that holds it."""
    return (Key(type_="Submodel", value=SKILLS), Key(type_=SMC, value=skill), Key(type_=SMC, value="Start"),
            Key(type_="Operation", value="Start"))


class Form:
    """The execution model of one capability, built as its constraints are stated (`constrain`) and written out (`finish`).
    `own`: the item of the component whose capability it is (None: the module's); `skill` and `decl`: what realizes it."""

    def __init__(self, box, spec, own: str | None, skill: str | None, decl: Skill | None, execution: Execution):
        self.box, self.spec, self.own, self.skill, self.decl, self.execution = box, spec, own, skill, decl, execution
        self.states: dict[str, tuple[str, str]] = {}          # a name a constraint uses that is a state -> (subject, meaning)
        self.subjects: dict[str, ExecutionSubject] = {}       # by the name of each in the SubjectSet
        self.named: dict[str, str] = {}                       # a subject (SELF, UNIT, an item) -> its name there
        self.pre: list = []
        self.invariant: list = []
        self.during: list = []
        self.end: list = []
        self.subject_set: SubjectSet | None = None            # written by `finish`, where the capability states anything
        self.subject(SELF)                                    # the capability's own resource is always the first

    # -- subjects ---------------------------------------------------------------------------

    def subject(self, key: str) -> str:
        """The name of the subject `key` (SELF, UNIT, or the item of a component), adding it if it is new."""
        if key == self.own:
            key = SELF
        if key not in self.named:
            # Always the base class and its value stated (not SelfSubject's default `{aas_id}`, nor UnitSubject's): a profile keeps
            # only what differs from the class, and could not tell the subjects' classes apart.
            if key == SELF:
                aas = component_identity(self.spec, self.own)[1] if self.own else self.execution.module
                made = ExecutionSubject(display_name={"en": f"This {words(self.own) if self.own else 'module'}"},
                                        value=ModelReference(key=(Key(type_="AssetAdministrationShell", value=aas),)),
                                        description="The resource owning the capability.")
            elif key == UNIT:
                # Draft 10: a unit stands for the Type AAS of its kind; the line's modules work on liquid products.
                made = ExecutionSubject(display_name={"en": "Unit of the product"}, description="A unit of a product.",
                                        value=type_reference(UNIT_TYPE))
            else:
                if key not in [i for i in self.spec.equipment if any(d.equipment == i for d in self.spec.skills.values())]:
                    raise ValueError(f"{self.box.name}: {key} is no component of the module (no skill moves it), so it has no AAS to be a subject")
                made = ExecutionSubject(display_name={"en": words(key).capitalize()}, value=ModelReference(key=(
                    Key(type_="AssetAdministrationShell", value=component_identity(self.spec, key)[1]),)))
            self.named[key] = {SELF: "Resource", UNIT: "Unit"}.get(key, key)
            self.subjects[self.named[key]] = made
        return self.named[key]

    def element_of(self, key: str, prop: str) -> ModelReference:
        """The state variable `prop` of the subject `key`: in the unit's Type AAS, or in the fixed subject's own AAS (where `declare`
        puts it)."""
        if key == UNIT:
            return type_element(UNIT_TYPE, "Variables", "Knowledge", local(meaning(prop)))
        item = self.own if key in (SELF, self.own) else key
        aas = component_identity(self.spec, item)[1] if item else self.execution.module
        return ModelReference(key=(Key(type_="Submodel", value=f"{aas}/submodels/Variables"),
                                   Key(type_=SMC, value="Knowledge"), Key(type_=SMC, value=prop)))

    def subject_ref(self, key: str) -> ModelReference:
        return self.box.at((SMC, "SubjectSet"), (SMC, self.subject(key)))

    def state(self, name: str, subject: str, meant: str | None, point: str | None = None) -> None:
        """The name `name` of a constraint is the property `meant` of `subject`; `point`: the data point that is its value (the module
        publishes it), which makes the variable observed."""
        self.states[name] = (SELF if subject == self.own else subject, meant or name)
        if point is not None:
            self.execution.declared.points[(self.own if subject in (SELF, self.own) else subject, meant or name)] = point

    def declare(self, key: str, prop: str) -> None:
        """The state `prop` of a fixed subject is declared in its AAS (a unit's are its product type's)."""
        if key != UNIT:
            self.execution.declared.add(self.own if key in (SELF, self.own) else key, prop)

    def observed(self, key: str, prop: str) -> bool:
        """Whether the module publishes the state `prop` of the subject `key` as a data point."""
        return (self.own if key in (SELF, self.own) else key, prop) in self.execution.declared.points

    # -- references -------------------------------------------------------------------------

    def operation_variable(self, name: str) -> ModelReference | None:
        """The input of the realizing skill's Operation that is the parameter `name`, if it has one."""
        if self.skill is None or self.decl is None or name not in self.decl.parameters:
            return None
        return ModelReference(key=(*skill_start(self.skill), Key(type_="Property", value=name)))

    def reference(self, name: str) -> ModelReference | None:
        """What a capability property stands for: the realizing skill's parameter, else the property's value."""
        if name not in self.box.properties:
            return None
        return self.operation_variable(name) or self.box.at((SMC, "PropertySet"), (SMC, name), self.box.value_of(name))

    def argument(self, name: str):
        """What the Argument for a name of a formula holds: a property of the capability (its reference), or a property of a subject (the
        subject's reference and the property's meaning)."""
        if name in self.box.properties:
            return self.reference(name)
        if name in self.states:
            subject, meant = self.states[name]
            self.declare(subject, meant)
            # Draft 10: the subject's element, through its type (a unit's) or in its AAS (a fixed subject's), and its meaning.
            return SubjectElement(self.subject_ref(subject), self.element_of(subject, meant), meaning(meant))
        raise ValueError(f"{self.box.name}: {name} is neither a property of the capability nor a state it is about")

    def operand(self, e, duration: bool = False):
        """The operand of a relation or effect for the expression `e` (see `operand_fields`): a literal, a reference, or a formula whose
        Arguments are its names, in order of appearance, named as the spec names them (a Duration has no reference: a name is a
        formula of its own)."""
        o = e.operand
        if isinstance(o, bool):
            return TermValue(value=text(o), value_type="xs:boolean")
        if isinstance(o, (int, float)):
            return TermValue(value=text(float(o)), value_type="xs:double")
        if isinstance(o, str) and o in self.box.properties and not duration:
            return self.reference(o)
        if isinstance(o, str):                                # a name that is a state, or a Duration's: a formula of its own
            return FormulaOperand.of(o, **{o: self.argument(o)})
        assert isinstance(o, Formula)
        return FormulaOperand.of(o.text, **{name: self.argument(name) for name in o.names})

    # -- constraints ------------------------------------------------------------------------

    def constrain(self, kind: str, prop: str, expression: str) -> None:
        """The constraint `expression` of `kind` about `prop`, a state, as a term."""
        e = parse(expression, kind)
        if prop not in self.states:
            raise ValueError(f"{self.box.name}: {kind} {prop} {expression}: {prop} is no state of the capability")
        if kind != "Post" and prop in self.box.properties:
            raise ValueError(f"{self.box.name}: {kind} {prop} {expression}: {prop} is a parameter and a state; name the state "
                             f"through its item (<Item>.{prop}) to say which is meant")
        subject, meant = self.states[prop]
        if kind == "Post" and e.op == "given" and self.operation_variable(prop) is None and not self.observed(subject, meant):
            return                      # nothing gives the value and nothing measures it (a servo arm's or a taught robot job's Position)
        self.declare(subject, meant)
        iri, ref = meaning(meant), self.subject_ref(subject)
        if kind == "Post":
            self.end.append(self.effect(iri, ref, prop, e))
        elif e.op == "unchanged":
            self.invariant.append(condition(iri, ref, "unchanged"))
        elif kind == "Invariant" and e.op == "=" and isinstance(e.operand, Formula) and meant not in self.execution.changed:
            self.during.append(effect(iri, ref, "assign", self.operand(e)))
        else:
            (self.pre if kind == "Pre" else self.invariant).append(condition(iri, ref, CONDITIONS[e.op], self.operand(e)))

    def effect(self, iri: str, ref: ModelReference, prop: str, e) -> StateEffect:
        if e.op == "given":
            reference = self.operation_variable(prop)
            if reference is None:
                raise ValueError(f"{self.box.name}: Post {prop} given: {self.skill} has no parameter {prop}")
            return effect(iri, ref, "assign", reference)
        if e.op == "measured":
            return effect(iri, ref, "measured")
        return effect(iri, ref, "assign" if e.op == "=" else "increase", self.operand(e))

    # -- what the capability adds up to -----------------------------------------------------

    def rates(self) -> None:
        """A property that is the rate of what an End effect changes (a Speed of Position, a FlowRate of ContentVolume, vocabulary
        0.10) is the Rate of that effect."""
        from .capabilities import vocabulary
        for name, container in self.box.properties.items():
            of = vocabulary().rate_of(property_meaning(container, name))
            for end in self.end:
                if of is not None and end.Term_00.supplemental_semantic_ids[0] == meaning(of) and operator_name(end) in ("assign", "increase"):
                    end.Rate = Rate(value=self.reference(name))

    def duration(self) -> ExecutionDuration | None:
        """A primitive's Completion After: a number of seconds, or a formula over its parameters."""
        after = self.decl.after if self.decl is not None and self.decl.postcondition is None else None
        if after is None or self.own is None:
            return None
        e = parse(f"= {text(after)}")
        if isinstance(e.operand, float):
            return ExecutionDuration(Value=TermValue(value=text(e.operand), value_type="xs:double"))
        operand = self.operand(e, duration=True)
        return ExecutionDuration(**formula_fields(operand))

    def finish(self) -> dict:
        """The ConditionSet, EffectSet and Duration of the capability, as fields of its CapabilityRelations (none for what it does
        not state); ``subject_set`` then holds their subjects."""
        duration = self.duration()
        if not (self.pre or self.invariant or self.during or self.end or duration is not None):
            return {}
        self.rates()

        def terms(held, kind):
            return kind(term={f"Term_{i:02d}": term for i, term in enumerate(held)}) if held else None
        found, self.subject_set = {}, SubjectSet.of(**self.subjects)
        if self.pre or self.invariant:
            found["ConditionSet"] = ConditionSet(Pre=terms(self.pre, PreTerms), Invariant=terms(self.invariant, InvariantTerms))
        if self.during or self.end:
            found["EffectSet"] = EffectSet(During=terms(self.during, DuringTerms), End=terms(self.end, EndTerms))
        if duration is not None:
            found["Duration"] = duration
        return found
