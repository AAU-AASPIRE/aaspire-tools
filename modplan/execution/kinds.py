"""What kind each input of a SkillInvocation is (D40, section 9 of aas-model's ``docs/execution-model.md``): inferred from what its operand
links, never tagged.

- **constant**: a ``Value``;
- **determined**: a unit or carrier subject, its element or its Fluent, or a requirement: it follows from what the planner binds;
- **station**: a property of the capability with one value, or an element of an AAS: a station constant, changed by
  reconfiguration;
- **free**: a property of the capability that is a Range: the planner chooses it within the Range.

A Formula is free if one of its Arguments is, else determined if one is, else a station constant if one is, else a constant.
"""
from __future__ import annotations

from typing import Optional

from .model import (
    Capability, CapabilityProperty, Element, FixedSubject, Fluent, FormulaOperand, Literal, State, SubjectRef,
)

KINDS = ("constant", "station", "determined", "free")       # a formula takes the last of its Arguments' kinds in this order


def property_of(operand, capability: Capability) -> Optional[CapabilityProperty]:
    """The property of ``capability`` an Element operand is the value of, if it is one."""
    if not isinstance(operand, Element):
        return None
    return next((p for p in capability.properties if operand.path.rpartition("/")[0] == p.path), None)


def kind(operand, capability: Capability) -> Optional[str]:
    """The kind of what ``operand`` sends (None where there is no operand)."""
    if operand is None:
        return None
    if isinstance(operand, Literal):
        return "constant"
    if isinstance(operand, FormulaOperand):
        found = [kind(argument, capability) for argument in operand.arguments]
        return max((k for k in found if k is not None), key=KINDS.index, default="constant")
    if isinstance(operand, Element):
        held = property_of(operand, capability)
        return "free" if held is not None and held.range is not None else "station"
    subject = operand.subject if isinstance(operand, (Fluent, State)) else operand if isinstance(operand, SubjectRef) else None
    if isinstance(operand, State) and operand.static and _fixed(subject, capability):
        return "station"
    if isinstance(operand, SubjectRef) and _fixed(subject, capability):
        return "station"
    return "determined"                                     # a run-time or requirement subject, a state, a parameter


def kinds(capability: Capability) -> dict[str, str]:
    """Each input the capability's SkillInvocation sends (the Operation variable's idShort) and its kind."""
    if capability.call is None:
        return {}
    return {i.variable: kind(i.operand, capability) for i in capability.call.inputs
            if i.variable is not None and i.operand is not None}


def _fixed(subject, capability: Capability) -> bool:
    return (isinstance(subject, SubjectRef) and 0 <= subject.index < len(capability.subjects)
            and isinstance(capability.subjects[subject.index], FixedSubject))


__all__ = ["KINDS", "kind", "kinds", "property_of"]
