"""What a module's capabilities need and change, as its type states it (plan D20, D32; the Type AAS its spec names, aas-model's).

The conditions, the effects, who takes part and the nominal duration of what a kind of module offers are written once, in that
kind's class in aas-model (``resource_template.resources``). A module generated from its spec takes them from there, as an
instance aas-model builds does, and adds what only its program knows: the skill that realizes the capability and how it is called,
the values its parameters take, what it is composed of and what it measures (``profile.capability_description``, ``call_form``). The
vocabulary's constraints of the class are read only where the type offers no such capability: a module of the plain type Module.

A type speaks of its own point (``POINT``: where the unit is for the module's process). A spec has names of its own for its points:
the one its capability states (``at``) takes that place. A spec that states none says nothing of where the shuttle stands, so what
the type says of the place is left out.
"""
from __future__ import annotations

import functools
from typing import Callable, Iterable

from aas_model.constants import LAB
from aas_model.resource_template.resources import load_mapping
from aas_model.submodel_templates.capability_description import (AUXILIARY_CAPABILITIES, MODULE_CONTROL_CAPABILITIES,
                                                                 OFFERED_CAPABILITIES)
from aas_model.submodel_templates.execution import ExecutionSubject, RequirementSubject, name_capability_terms
from aas_model.types import TYPES, content, type_id
from aas_pydantic import Key, ModelReference
from pydantic import BaseModel

POINT = "Process"                       # aas-model's AtAProcessingPoint
LOAD, NEST = "MaterialLoad", "NestPlaces"
STATES = ("ConditionSet", "EffectSet", "Duration", "Cost")       # of the CapabilityRelations: what the capability needs and does
PHASES = (("ConditionSet", ("Pre", "Invariant", "Post")), ("EffectSet", ("Start", "During", "End")))
LANDED = f"{LAB}Landed"


@functools.cache
def _type(identifier: str | None):
    """aas-model's type of that id, as its pydantic AAS; the plain Module's for an id that is no type of aas-model's."""
    name = next((name for name in TYPES if type_id(name) == identifier), "Module")
    return content(name)


def _held(identifier: str | None, capability_set: str) -> dict:
    description = _type(identifier).capability_description
    found = description.CapabilitySet.get(capability_set) if description is not None else None
    return found.CapabilityContainer if found is not None else {}


def loaded(identifier: str | None):
    """What a module of the type that uses up a material states of it (D84): its MaterialLoad, with nothing in it yet (a person loads
    the module), and the mapping that puts the part and the lot into the state store; None for a type that uses up none."""
    parameters = _type(identifier).parameters
    found = parameters.parameter.get(LOAD) if parameters is not None else None
    return None if found is None else (found.model_copy(deep=True), load_mapping())


def nest(identifier: str | None):
    """The nest a module of the type puts units into (D92): its NestPlaces; None for a type that has none."""
    parameters = _type(identifier).parameters
    found = parameters.parameter.get(NEST) if parameters is not None else None
    return None if found is None else found.model_copy(deep=True)


def offered(identifier: str | None, meaning: str):
    """The capability of the class ``meaning`` the type offers: (its idShort there, its container); None where it offers none, or
    states no effects of it."""
    for name, container in _held(identifier, OFFERED_CAPABILITIES).items():
        if meaning in container.Capability.supplemental_semantic_ids:
            return (name, container) if container.CapabilityRelations.EffectSet is not None else None
    return None


def knowledge(identifier: str | None) -> dict:
    """The state variables the type declares of the module itself (what it is loaded with, how much is left), but those about one
    of its points: a spec's points have their own (``Describer.places``)."""
    declared = _type(identifier).variables.Knowledge
    return {name: variable.model_copy(deep=True) for name, variable in (declared.variable if declared is not None else {}).items()
            if not at_the_point(variable.Subject.value)}


def references(node) -> Iterable[ModelReference]:
    """Every model reference in ``node``."""
    if isinstance(node, ModelReference):
        yield node
    elif isinstance(node, BaseModel):
        for field in type(node).model_fields:
            yield from references(getattr(node, field))
    elif isinstance(node, dict):
        for value in node.values():
            yield from references(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from references(value)


def at_the_point(reference: ModelReference) -> bool:
    return [k.value for k in reference.key[-2:]] == ["Coordinates", POINT]


def of_the_place(term) -> bool:
    """Whether a term says something of the place the shuttle stands at: that it is there, that it has left, that it is set down."""
    about = getattr(getattr(term, "Term_00", None), "supplemental_semantic_ids", None) or []
    return LANDED in about or any(at_the_point(r) for r in references(term))


def said(term) -> object:
    """What a term says, whatever it is called."""
    def bare(node):
        if isinstance(node, dict):
            return {k: bare(v) for k, v in node.items() if k not in ("id_short", "display_name", "description")}
        return [bare(v) for v in node] if isinstance(node, (list, tuple)) else node
    return bare(term.model_dump(mode="json"))


def states(relations, term) -> bool:
    """Whether the capability has the condition ``term`` already, before it starts or while it runs."""
    held = relations.ConditionSet
    return held is not None and any(said(t) == said(term) for phase in (held.Pre, held.Invariant) if phase is not None
                                    for t in phase.term.values())


def give(container, source, at: str | None, capability_set: str = OFFERED_CAPABILITIES, placed: bool = False) -> None:
    """Give ``container`` who takes part, what is needed and changed, and how long it nominally takes, as the type's capability
    ``source`` (its idShort, its container) has them. ``at``: the module's point for it; ``placed``: what it says of a shuttle's
    place and height stays without one (a shuttle's own capability)."""
    name, stated = source
    subjects, relations = stated.SubjectSet.model_copy(deep=True), stated.CapabilityRelations.model_copy(deep=True)
    for held in subjects.SubjectContainer.values():
        # The base class, its value stated: a profile keeps only what differs from the class, and could not tell the subjects'
        # classes apart. What a product requires is told by its semantic id.
        if not isinstance(held.Subject, RequirementSubject):
            held.Subject = ExecutionSubject(id_short="Subject", value=held.Subject.value, description=held.Subject.description)
    if at is None and not placed:
        for group, phases in PHASES:
            _keep(getattr(relations, group), phases, lambda term: not of_the_place(term))

    def renamed(keys: tuple[Key, ...]) -> tuple[Key, ...]:
        values = [k.value for k in keys]
        if values[-2:] == ["Coordinates", POINT]:
            return (*keys[:-1], keys[-1].model_copy(update={"value": at}))
        if values[1:3] == [capability_set, name]:
            return (*keys[:2], keys[2].model_copy(update={"value": container.id_short}), *keys[3:])
        return keys
    for reference in references([subjects, *(getattr(relations, field) for field in STATES)]):
        reference.key = renamed(tuple(reference.key))
    container.SubjectSet = subjects
    for field in STATES:
        setattr(container.CapabilityRelations, field, getattr(relations, field))
    name_capability_terms(container.CapabilityRelations, container.SubjectSet)


def _keep(group, phases: tuple[str, ...], kept: Callable) -> None:
    """The terms of a ConditionSet or EffectSet that are ``kept``, numbered anew; a phase without any is left out."""
    for phase in phases if group is not None else ():
        held = getattr(group, phase)
        if held is not None and not all(kept(t) for t in held.term.values()):
            terms = [t for t in held.term.values() if kept(t)]
            for i, term in enumerate(terms):
                term.id_short = f"Term_{i:02d}"
            setattr(group, phase, type(held)(term={t.id_short: t for t in terms}) if terms else None)


def control(identifier: str | None) -> dict:
    """The type's module control, by idShort: Occupying and Releasing; the plain Module's for a type that has none."""
    return _held(identifier, MODULE_CONTROL_CAPABILITIES) or _held(None, MODULE_CONTROL_CAPABILITIES)


def auxiliary(identifier: str | None) -> dict:
    """What the type does to help others' steps, by idShort: a shuttle's moves, its landing and levitating."""
    return _held(identifier, AUXILIARY_CAPABILITIES)
