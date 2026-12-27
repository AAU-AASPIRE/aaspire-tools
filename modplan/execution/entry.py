"""Where a unit comes onto the line (aas-model's ``docs/execution-model.md`` 8.4, plan D89).

A unit is made from a piece of what a resource is loaded with (an empty container). The capability that takes it in says so: it
uses up one piece of its own resource's material as it starts, and hands the unit on from where it was. Where that is, the unit
starts: the resource itself (a person, a conveyor), or a holder that meets what the capability asks of it (the nest mounted at the
module, for supply). Nothing here knows a nest, and what the pieces are is the load's to say, not asked here.
"""
from __future__ import annotations

from typing import Iterable, Optional

from aas_model.constants import LAB

from .model import And, Capability, Condition, Effect, FixedSubject, Literal, Reading, SubjectRef

HELD_BY, MATERIAL_AMOUNT = f"{LAB}HeldBy", f"{LAB}MaterialAmount"


def _leaves(terms: Iterable) -> Iterable:
    for term in terms:
        if isinstance(term, And):
            yield from _leaves(term.terms)
        else:
            yield term


def _about(term, kind) -> Optional[int]:
    """The item of the capability's subjects that ``term``, a ``kind``, is about."""
    subject = term.fluent.subject if isinstance(term, kind) and term.fluent is not None else None
    return subject.index if isinstance(subject, SubjectRef) else None


def takes_in(capability: Capability) -> Optional[int]:
    """The item of its subjects ``capability`` takes a unit from as it makes the unit of a piece of what its own resource is loaded
    with; None where it does not (a closing step uses a stopper up, but the unit stays where it is)."""
    own = {i for i, s in enumerate(capability.subjects) if isinstance(s, FixedSubject) and s.target == capability.aas}
    if not any(_about(e, Effect) in own and e.property == MATERIAL_AMOUNT and e.op == "decrease" for e in _leaves(capability.start)):
        return None
    moved = {_about(e, Effect) for e in _leaves(capability.end) if isinstance(e, Effect) and e.property == HELD_BY and e.op == "assign"}
    return next((c.operand.index for c in _leaves(capability.pre) if isinstance(c, Condition) and c.property == HELD_BY and c.op == "eq"
                 and _about(c, Condition) in moved and isinstance(c.operand, SubjectRef)), None)


def starts(reading: Reading, among: Optional[Iterable[str]] = None) -> list[str]:
    """What a unit can start in: for each capability that takes one in (of the resources ``among``, where given), its resource, or
    every holder whose asserted values are what its Pre asks of it."""
    asserted = {(k.aas, k.property): k.initial.value for k in reading.knowledge
                if k.kind == "asserted" and k.initial is not None and k.subject in (None, k.aas)}
    holders, among, found = {aas for aas, _ in asserted}, None if among is None else set(among), set()
    for capability in reading.capabilities:
        if (among is not None and capability.aas not in among) or (of := takes_in(capability)) is None:
            continue
        if isinstance(capability.subjects[of], FixedSubject):
            found.add(capability.subjects[of].target)
            continue

        def value(operand):
            if isinstance(operand, SubjectRef):
                return getattr(capability.subjects[operand.index], "target", None)
            return operand.value if isinstance(operand, Literal) else None
        asked = [(c.property, value(c.operand)) if c.op == "eq" else None for c in _leaves(capability.pre)
                 if isinstance(c, Condition) and _about(c, Condition) == of]
        if asked and None not in asked:
            found |= {h for h in holders if all(v is not None and asserted.get((h, p)) == v for p, v in asked)}
    return sorted(found)
