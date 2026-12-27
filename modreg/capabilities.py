"""The capabilities a module's planner reads (IDTA 02020, ARSO 0.11; docs/skill-planning.md): each
component's in its own AAS, a Capability Description with one set named after it holding the
capabilities its primitives realize (role NotAssigned: no product asks for them); the module's
offered ones composed of them (``composition``); and the constraints of every capability.

A capability's conditions and effects are what the vocabulary says of its class wherever it is used and, for a
component's capability, what the module spec says holds on this module (a skill's ``capability``:
named values, conditions on another item's state). They are written in the execution model (``execution_form``,
docs/execution-model.md): ConditionSet, EffectSet and Duration in the capability's CapabilityRelations, no state
among its properties, and the states declared in the Knowledge of their subject's AAS. What stays in the ConstraintSet (a
BasicConstraint about a property of the capability, IDTA 02020) is what is for matching: a requirement on the capability's own
properties alone, never a state (rule ``constraint.state``).
"""
from __future__ import annotations

import functools
import re
from collections.abc import Iterable

from aas_model.constants import LAB
from aas_model.submodel_templates.capability_description import MODULE_CONTROL_CAPABILITIES as MODULE_CONTROL
from aas_model.resource_template.operational import ready_for_production
from aas_model.submodel_templates.execution import (
    SkillInvocation, ConditionSet, EffectSet, EndTerms, ExecutionDuration, ExecutionSubject, Not, PreTerms, SubjectSet, TermValue,
    condition, effect, name_capability_terms, type_reference,
)
from aas_pydantic import Capability, Key, ModelReference, Qualifier
from aas_pydantic.submodel_templates import capability_description as cd

from modgen.spec import CapabilityProperty, ModuleSpec, Skill, walk
from modplan.expression import parse
from modplan.vocabulary import Vocabulary

from . import model
from .execution_form import SELF, TASK_REF, UNIT, UNIT_TYPE, Execution, Form, property_meaning, skill_start
from .profile import (CAPABILITIES, CAPABILITY, SKILLS, SMC, capability_property, field_ref, identity, meaning,
                      path)

NOT_ASSIGNED = "https://admin-shell.io/idta/CapabilityDescription/CapabilityRoleQualifier/NotAssigned/1/0"
# What an item with a position publishes of its state (the signals modgen gives it).
SIGNALS = {"Position": "ActualPosition", "Referenced": "Homed"}
DOTTED = re.compile(r"\b([A-Za-z][A-Za-z0-9_]*)\.([A-Za-z][A-Za-z0-9_]*)\b")


@functools.cache
def vocabulary() -> Vocabulary:
    return Vocabulary()


def state_point(spec: ModuleSpec, item: str, meant: str) -> str | None:
    """The value the module publishes that is ``item``'s state ``meant``, if it publishes one: of an
    item with a position its ActualPosition and Homed; of any item its inputs. It is a field of the
    item's series in the module's Variables (``field_ref``)."""
    eq = spec.equipment.get(item)
    if eq is None:
        return None
    if eq.position is not None and meant in SIGNALS:
        return f"{item}_{SIGNALS[meant]}"
    return f"{item}_{meant}" if meant in eq.inputs else None


def state_field(spec: ModuleSpec, item: str, meant: str) -> ModelReference | None:
    """The record field of ``state_point`` in the module's Variables, if the module publishes one."""
    point = state_point(spec, item, meant)
    return field_ref(spec, point, identity(spec)[1]) if point else None


class Container:
    """One capability container being written: its properties, the constraints among them that are for matching, and what it
    needs and changes in the execution model (`execution_form`): a state is no property of the capability."""

    def __init__(self, set_name: str, name: str, properties: dict[str, model.StatedProperty] | None, execution: Execution,
                 spec: ModuleSpec | None = None, own: str | None = None, skill: str | None = None, decl: Skill | None = None):
        self.set_name, self.name = set_name, name
        self.properties = dict(properties or {})
        self.constraints: dict[str, model.BasicConstraintContainer] = {}
        self.form = Form(self, spec, own, skill, decl, execution)

    def relations(self) -> dict:
        """The fields of the CapabilityRelations the execution model adds: ConditionSet, EffectSet, Duration."""
        return self.form.finish()

    def at(self, *steps: tuple[str, str]) -> ModelReference:
        return path(CAPABILITIES, (SMC, self.set_name), (SMC, self.name), *steps)

    def value_of(self, name: str) -> tuple[str, str]:
        """The model type and idShort of the element a property container holds its value in."""
        container = self.properties[name]
        if container.PropertySubmodelList:
            return ("SubmodelElementList", "Value")
        return ("Range", "Value") if container.PropertyRange else ("Property", "Value")

    def add(self, name: str, container: model.StatedProperty, field: ModelReference | None = None) -> None:
        """A property; ``field``: the record field of the module's Variables it is the same as."""
        if name in self.properties:
            return
        self.properties[name] = container
        if field is not None:                                       # one that the module publishes: it is a state of the component too
            self.form.state(name, SELF, property_meaning(container, name), field.key[-1].value)

    def state(self, name: str, meant: str, field: ModelReference | None = None, subject: str = SELF) -> None:
        """A property that is a state: no property of the capability but the property ``meant`` of ``subject`` (SELF, UNIT or an
        item); ``field``: the record field of the module's Variables that is its value, if it is one."""
        if name not in self.properties:
            self.form.state(name, subject, meant, field.key[-1].value if field is not None else None)

    def constrain(self, kind: str, prop: str, expression: str) -> None:
        """A constraint of ``kind`` (Pre, Post, Invariant) about the property ``prop``."""
        named = parse(expression, kind).names                  # of the language, and of its kind
        if not self.matching(kind, prop, named):
            return self.form.constrain(kind, prop, expression)
        for needed in (prop, *named):
            if needed and needed not in self.properties:
                raise ValueError(f"{self.name}: {kind} {prop} {expression}: it has no property {needed}")
        id_short, n = f"{kind}{prop}", 2
        while id_short in self.constraints:
            id_short, n = f"{kind}{prop}{n}", n + 1
        relations = cd.ConstraintPropertyRelations(ConstraintHasProperty={"ConstraintHasProperty": cd.ConstraintHasProperty(
            first=self.at((SMC, "CapabilityRelations"), (SMC, "ConstraintSet"), (SMC, id_short), ("Property", "BasicConstraint")),
            second=self.at((SMC, "PropertySet"), (SMC, prop), self.value_of(prop)))})
        self.constraints[id_short] = model.BasicConstraintContainer(
            id_short=id_short, BasicConstraint=cd.BasicConstraint(value=expression),
            ConstraintType=cd.ConstraintType(value="BasicConstraint"), PropertyConditionalType=cd.PropertyConditionalType(value=kind),
            ConstraintPropertyRelations=relations)

    def matching(self, kind: str, prop: str, named: tuple[str, ...]) -> bool:
        """Whether a constraint is about the capability's own properties alone (a requirement for matching, which stays in the
        ConstraintSet) and not about states, which the execution model states."""
        plain = lambda n: n in self.properties and n not in self.form.states               # noqa: E731
        return kind != "Post" and plain(prop) and all(plain(n) for n in named)

    def constraint_set(self) -> dict[str, model.ModuleConstraintSet]:
        return {"ConstraintSet": model.ModuleConstraintSet(id_short="ConstraintSet", PropertyConstraintContainer=self.constraints)} \
            if self.constraints else {}

    def property_set(self) -> dict[str, model.StatedPropertySet]:
        return {"PropertySet": model.StatedPropertySet(id_short="PropertySet", PropertyContainer=self.properties)} \
            if self.properties else {}


def component_sets(spec: ModuleSpec, execution: Execution) -> dict[str, model.ModuleCapabilitySet]:
    """One CapabilitySet per component, named like it, with the capabilities its primitives realize."""
    sets = {}
    for item in [i for i in spec.equipment if any(d.equipment == i for d in spec.skills.values())]:
        containers = {}
        for name, decl in spec.skills.items():
            if decl.equipment != item or (cls := vocabulary().realized(name)) is None:
                continue
            if cls in containers:
                raise ValueError(f"{spec.module}: {item} has two skills that realize {cls}")
            containers[cls] = component_capability(spec, item, name, decl, cls, execution)
        if containers:
            sets[item] = model.ModuleCapabilitySet(id_short=item, CapabilityContainer=containers)
    return sets


def component_descriptions(spec: ModuleSpec, execution: Execution) -> dict[str, model.ModuleCapabilityDescription]:
    """The Capability Description of each component that has capabilities: its set (``component_sets``)."""
    return {item: model.ModuleCapabilityDescription(id_short="CapabilityDescription", CapabilitySet={item: held})
            for item, held in component_sets(spec, execution).items()}


def realized_in(descriptions: dict[str, model.ModuleCapabilityDescription]) -> dict[str, tuple[str, str, str]]:
    """Of the component Capability Descriptions built here (item -> description): which capability
    each primitive realizes, skill -> (item, set, container)."""
    return {container.CapabilityRelations.CapabilityRealizedBy["RealizedBy"].second.key[-1].value: (item, held, name)
            for item, description in descriptions.items() for held, found in description.CapabilitySet.items()
            for name, container in found.CapabilityContainer.items()}


def composition(spec: ModuleSpec, realized: dict[str, tuple[str, str, str]], aas_ids: dict[str, str]) -> dict[str, dict[str, ModelReference]]:
    """What each module level skill of ``spec`` is composed of: the capabilities the primitives of its
    steps realize, in step order, each a reference into its component's Capability Description,
    named ``<item><capability>``. ``realized``: skill -> (item, set, container) as the components'
    descriptions say; ``aas_ids``: item -> the id of its AAS. A step whose primitive realizes no
    capability (RetractPiston) adds nothing."""
    found = {}
    for name, composite in spec.composites.items():
        parts: dict[str, ModelReference] = {}
        for step in walk(composite.execute):
            if step.skill not in realized or realized[step.skill][0] not in aas_ids:
                continue
            item, held, container = realized[step.skill]
            parts.setdefault(f"{item}{container}", path(f"{aas_ids[item]}/submodels/CapabilityDescription", (SMC, held),
                                                         (SMC, container), ("Capability", "Capability")))
        found[name] = parts
    return found


def component_capability(spec: ModuleSpec, item: str, skill: str, decl: Skill, cls: str,
                         execution: Execution) -> model.ModuleCapabilityContainer:
    """The capability ``cls`` of ``item``, realized by its primitive ``skill``, with what it needs and changes in the execution
    model (``execution_form``; ``execution`` collects the declarations its terms make)."""
    voc, use = vocabulary(), decl.capability
    box = Container(item, cls, None, execution, spec, item, skill, decl)
    # What it is given: the skill's parameters, as the property of the vocabulary of that name if
    # one describes the capability (a dose is a Volume), else as the parameter means.
    for name, p in decl.parameters.items():
        meant = name if cls in voc.characterizes(name) else (p.meaning or name).rsplit("/", 1)[-1]
        if p.minimum is None or p.maximum is None:
            box.state(name, meant, state_field(spec, item, meant))
            continue
        box.add(name, capability_property(name, meaning(meant), CapabilityProperty(minimum=p.minimum, maximum=p.maximum, unit=p.unit),
                                          derived=False), state_field(spec, item, meant))
    for name, value in (use.values.items() if use else ()):
        box.add(name, capability_property(name, meaning(name, value.semantic_id), value, derived=False))
    # An item with a position moves at its speed: the rate of its Position (vocabulary 0.10).
    eq = spec.equipment.get(item)
    if eq is not None and eq.position is not None:
        for rate in (p for p in voc.describing(cls) if voc.rate_of(p) == "Position"):
            box.add(rate, capability_property(rate, meaning(rate), CapabilityProperty(value=eq.position.speed, unit=f"{eq.position.unit}/s"),
                                              derived=False))
    stated = voc.constraints(cls)
    for s in stated:
        for name in filter(None, (s.prop, *s.expression.names)):
            box.state(name, name, None if voc.product(name) else state_field(spec, item, name), UNIT if voc.product(name) else SELF)

    def named(about: str) -> str:
        """The property a condition names: ``<Item>.<meaning>``, the state of an item, becomes the
        property ``<Item><meaning>`` with its data point; a property of the product is a state."""
        other, _, meant = about.rpartition(".")
        if other:
            point = state_point(spec, other, meant)
            if point is None:
                raise ValueError(f"{spec.module}.{skill}: {other} publishes no {meant}, so {cls} cannot be about it")
            box.state(f"{other}{meant}", meant, field_ref(spec, point, identity(spec)[1]), other)
            return f"{other}{meant}"
        if about not in box.properties and voc.product(about):
            box.state(about, about, None, UNIT)
        return about
    conditions = []
    for kind, about, expression in (use.conditions() if use else ()):
        expression = DOTTED.sub(lambda m: named(m.group(0)), expression)
        for name in parse(expression, kind).names:
            named(name)
        conditions.append((kind, named(about), expression))
    for s in stated:
        box.constrain(s.kind, s.prop, str(s.expression))
    for kind, about, expression in conditions:
        box.constrain(kind, about, expression)
    capability = Capability(
        id_short="Capability", semantic_id=CAPABILITY, supplemental_semantic_ids=[meaning(cls)], display_name={"en": cls},
        description=f"{voc.label(cls) or cls} of {item}, realized by {skill}",
        qualifiers=[Qualifier(type_="CapabilityRoleQualifier/NotAssigned", value="true", semantic_id=NOT_ASSIGNED, kind="ConceptQualifier")])
    realized = model.RealizedBySkill(id_short="RealizedBy", first=box.at(("Capability", "Capability")), second=path(SKILLS, (SMC, skill)))
    relations = box.relations()
    return model.ModuleCapabilityContainer(
        id_short=cls, Capability=capability, SubjectSet=box.form.subject_set, PropertySet=box.property_set(),
        CapabilityRelations=model.ModuleCapabilityRelations(id_short="CapabilityRelations", CapabilityRealizedBy={"RealizedBy": realized},
                                                            ConstraintSet=box.constraint_set(), **relations))


def constrain_offer(container: model.ModuleCapabilityContainer, set_name: str, cls: str, execution: Execution) -> None:
    """Add to an offered capability what the vocabulary says it needs and does to the product, in the execution model
    (``execution_form``)."""
    sets = container.PropertySet.get("PropertySet")
    box = Container(set_name, container.id_short, sets.PropertyContainer if sets else {}, execution)
    stated = vocabulary().constraints(cls)
    for s in stated:
        for name in filter(None, (s.prop, *s.expression.names)):
            box.state(name, name, None, UNIT if vocabulary().product(name) else SELF)
    for s in stated:
        box.constrain(s.kind, s.prop, str(s.expression))
    container.PropertySet = box.property_set()
    if box.constraints:
        container.CapabilityRelations.ConstraintSet = box.constraint_set()
    for field, found in box.relations().items():
        setattr(container.CapabilityRelations, field, found)
    container.SubjectSet = box.form.subject_set or container.SubjectSet
    name_capability_terms(container.CapabilityRelations, container.SubjectSet)             # set after the build, so the validator that names the terms did not run


def module_control(points: Iterable[str] = ()) -> model.ModuleCapabilitySet:
    """Occupying (realized by Occupy) and Releasing (Release): the module starts serving the task of the unit on a shuttle and
    stops. Both calls send the task's IRI as the Session (D50) and fail where they answer an error code. Who the module serves
    (OccupiedBy) is observed: the module publishes its occupant's session (Occupation/OccupiedBy) and the AAS's Occupation mapping sinks it
    into the state store, so the tree waits for the End effect rather than writing it (D36, D37). Custody stays at the
    shuttle (D39). ``points``: where a shuttle stands for what the module offers (a capability's ``at``); it is released once
    the shuttle has left them (D86), as aas-model's modules are."""
    # aas-model's ``left``, written here: the images take an older aas-model, which has none
    left = lambda shuttle, point: Not(description="Shuttle has left the point", term={"Term_00": condition(       # noqa: E731
        f"{LAB}Location", shuttle, "eq", path("{aas_id}/submodels/Variables", (SMC, "Measurements"), (SMC, "Coordinates"), (SMC, point)),
        description="Shuttle at the point")})

    def container(name: str, skill: str, carrier: str, unit: str, pre, end) -> model.ModuleCapabilityContainer:
        at = lambda *steps: path(CAPABILITIES, (SMC, MODULE_CONTROL), (SMC, name), *steps)                   # noqa: E731
        subject = lambda s: at((SMC, "SubjectSet"), (SMC, s))                                                  # noqa: E731
        start = lambda v: ModelReference(key=(*skill_start(skill), Key(type_="Property", value=v)))           # noqa: E731
        this, shuttle, held, task = (subject(s) for s in ("Resource", "Shuttle", "Unit", "Task"))
        subjects = SubjectSet.of(
            Resource=ExecutionSubject(display_name={"en": "This module"}, description="The resource owning the capability.",
                                      value=ModelReference(key=(Key(type_="AssetAdministrationShell", value="{aas_id}"),))),
            Shuttle=ExecutionSubject(display_name={"en": carrier}, description="A carrier.", value=type_reference("Shuttle")),
            Unit=ExecutionSubject(display_name={"en": unit}, description="A unit of a product.", value=type_reference(UNIT_TYPE)),
            Task=ExecutionSubject(display_name={"en": "Task served"}, description="The task occupying the resource.", value=TASK_REF))
        relations = model.ModuleCapabilityRelations(
            id_short="CapabilityRelations",
            CapabilityRealizedBy={"RealizedBy": model.RealizedBySkill(id_short="RealizedBy", first=at(("Capability", "Capability")),
                                                                      second=path(SKILLS, (SMC, skill)))},
            ConditionSet=ConditionSet(Pre=PreTerms(term={f"Term_{i:02d}": t for i, t in enumerate(pre(this, shuttle, held, task))})),
            EffectSet=EffectSet(End=EndTerms(term={f"Term_{i:02d}": t for i, t in enumerate(end(this, shuttle, held, task))})),
            Duration=ExecutionDuration(Value=TermValue(value="2.0", value_type="xs:double")),      # nominal, s
            SkillInvocation=SkillInvocation.of([(start("Session"), task)], error_code=start("ErrorID")))
        capability = Capability(id_short="Capability", semantic_id=CAPABILITY, supplemental_semantic_ids=[f"{LAB}{name}"],
                                display_name={"en": name}, description=f"{name}, realized by {skill}")
        return model.ModuleCapabilityContainer(id_short=name, Capability=capability, SubjectSet=subjects, CapabilityRelations=relations)

    occupying = container(
        "Occupying", "Occupy", "Delivering shuttle", "Unit received",
        lambda this, shuttle, unit, task: [condition(f"{LAB}HeldBy", unit, "eq", shuttle, description="Unit on the shuttle"),
                                           *ready_for_production(this).values()],             # ready, in Production (D64)
        lambda this, shuttle, unit, task: [effect(f"{LAB}OccupiedBy", this, "assign", task, description="Serves the task")])
    releasing = container(
        "Releasing", "Release", "Collecting shuttle", "Unit released",
        lambda this, shuttle, unit, task: [condition(f"{LAB}HeldBy", unit, "eq", shuttle, description="Unit on the shuttle"),
                                           condition(f"{LAB}OccupiedBy", this, "eq", task, description="Serves the task"),
                                           *(left(shuttle, p) for p in points)],
        lambda this, shuttle, unit, task: [effect(f"{LAB}OccupiedBy", this, "clear", description="Free again")])
    return model.ModuleCapabilitySet(id_short=MODULE_CONTROL, CapabilityContainer={"Occupying": occupying, "Releasing": releasing})
