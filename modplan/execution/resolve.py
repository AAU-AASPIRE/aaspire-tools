"""What the planner resolves of a SkillInvocation (D40, 4.13 step 4): an input whose operand the behaviour tree cannot evaluate at run
time, as a coordinate's absolute position read through the frame chain (``lab:AbsoluteZ``: Filling's ``InsertPosition``,
``AxisOrigin - Mount - RimHeight + InsertDepth``), is evaluated for the action the planner plans, with the subjects it binds,
and written into the plan as a parameter of the action; the tree sends the plan's value in place of the operand
(bt-controller's Skill ``parameters``).

Everything else the tree evaluates itself (the unit's state, a requirement, a station property), so it is not resolved here.
Resolving needs the AASs of what the action is bound to: the module's, those of the subjects the frames pass through (the
shuttle holding the unit, its table), and, where such a formula also reads the unit's state, the product's: the unit's
variable as the product states it (its Initial, as the vial's RimHeight, a constant of the product; 12-15).

    planned(capability, envs, {1: product_aas_id, 4: shuttle_aas_id})      # {"InsertPosition": 40.0}
"""
from __future__ import annotations

from typing import Mapping, Optional

from aas_model.constants import LAB
from modplan import grammar

from .model import Capability, Element, FixedSubject, Fluent, FormulaOperand, Literal, State, SubjectRef, split_identity

# What only a reading through the frame chain gives: the planner resolves it.
THROUGH_FRAMES = {f"{LAB}AbsoluteZ": 2}                  # meaning -> the axis of the composed pose (X 0, Y 1, Z 2)


class Unresolved(ValueError):
    """An operand the planner has to resolve over something it cannot read before the run (the unit's state)."""


def needs_plan(operand) -> bool:
    """Whether the tree cannot evaluate ``operand``: it, or an Argument of its formula, is read through the frame chain."""
    if isinstance(operand, FormulaOperand):
        return any(needs_plan(a) for a in operand.arguments)
    return isinstance(operand, (Element, State)) and operand.property in THROUGH_FRAMES


def planned(capability: Capability, envs: list[dict], bound: Mapping[int, str] | None = None) -> dict[str, float]:
    """The inputs of ``capability``'s SkillInvocation the planner resolves, and their values; ``envs``: the AAS environments (one AAS
    each) of the line, ``bound``: subject index -> the id of the AAS the action binds it to (a fixed subject is its own)."""
    if capability.call is None:
        return {}
    return {i.variable: _value(i.operand, capability, envs, dict(bound or {}))
            for i in capability.call.inputs if i.variable is not None and needs_plan(i.operand)}


def _value(operand, capability: Capability, envs: list[dict], bound: dict[int, str]) -> float:
    if isinstance(operand, Literal):
        return float(operand.value)
    if isinstance(operand, FormulaOperand):
        values = [_value(a, capability, envs, bound) for a in operand.arguments]
        return _evaluate(operand.ast if operand.ast is not None else grammar.parse(operand.text), values)
    if isinstance(operand, Element):
        return _read(envs, capability.aas, operand.path, operand.property)
    if isinstance(operand, State) and operand.element and isinstance(operand.subject, SubjectRef) and (
            operand.static or operand.subject.index in bound):  # a state variable: as the AAS bound to it states it
        return _read(envs, _aas(operand.subject.index, capability, bound), operand.element, operand.property)
    what = operand.property if isinstance(operand, (State, Fluent)) else type(operand).__name__
    raise Unresolved(f"{what}: known only at run time, not when planning")


def _aas(index: int, capability: Capability, bound: dict[int, str]) -> str:
    if index in bound:
        return bound[index]
    subject = capability.subjects[index] if 0 <= index < len(capability.subjects) else None
    if isinstance(subject, FixedSubject):
        return subject.target
    raise Unresolved(f"subject {index} of {capability.path} is not bound")


def _read(envs: list[dict], aas: str, path: str, meaning: Optional[str]) -> float:
    """The element at ``path`` (from a submodel's idShort, or ``<submodel id>#<path>`` in another AAS) of the AAS ``aas``; read as a coordinate's absolute position where
    the meaning says so."""
    from modreg import frames                            # where the frame chain is composed
    from modsync.aasjson import at, submodel
    if "#" in path:                                     # an element of another AAS: <submodel id>#<idShortPath>
        held, parts = split_identity(path)
        env = frames._env(envs, held)
        aas = env["assetAdministrationShells"][0]["id"]
        sm = next((s for s in env["submodels"] if s["id"] == held), None)
    else:
        env = frames._env(envs, aas)
        first, *parts = path.split("/")
        sm = submodel(env, first)
    if meaning in THROUGH_FRAMES:
        return round(frames.where(envs, aas, parts[-1]).position[THROUGH_FRAMES[meaning]], 9)
    element = at(sm or {}, *parts)
    if element is not None and isinstance(element.get("value"), list):     # a state variable: its Initial
        element = next((e for e in element["value"] if isinstance(e, dict) and e.get("idShort") == "Initial"), None)
    if element is None or element.get("value") in (None, ""):
        raise Unresolved(f"{aas} has no value at {path}")
    return float(element["value"])


def _evaluate(node, values: list[float]) -> float:
    if isinstance(node, grammar.Number):
        return node.value
    if isinstance(node, grammar.Pi):
        import math
        return math.pi
    if isinstance(node, grammar.Argument):
        return values[node.index]
    if isinstance(node, grammar.Neg):
        return -_evaluate(node.operand, values)
    if isinstance(node, grammar.Function) and node.name == "sqrt":
        import math
        return math.sqrt(_evaluate(node.arguments[0], values))
    if isinstance(node, grammar.Function):
        return (min if node.name == "min" else max)(_evaluate(a, values) for a in node.arguments)
    a, b = _evaluate(node.left, values), _evaluate(node.right, values)
    return {"+": a + b, "-": a - b, "*": a * b}.get(node.op) if node.op != "/" else a / b


__all__ = ["THROUGH_FRAMES", "Unresolved", "needs_plan", "planned"]
