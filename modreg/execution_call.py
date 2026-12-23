"""[`call.realized-by`], [`call.coverage`], [`call.range`] and [`call.link`] of the execution model (section 9 of ``docs/execution-model.md``, D40):
a capability with a Call is realized by exactly one Operation, and its Call fits that Operation: one Input for every input (and
InOut) that is not optional, none for a variable it lacks, Success and ErrorCode name its outputs, and a free Input's Range lies
within the Minimum and Maximum of the input it is sent to. A property linked to an input (its PropertyRealizedBy, 9.1) that has
an Input too gives it the same operand.
"""
from __future__ import annotations

from typing import Optional

from modplan.execution import Capability, Finding
from modplan.execution.kinds import kind, property_of

from .environment import Environment, children


def check(capability: Capability, environment: Environment) -> list[Finding]:
    """[`call.realized-by`] and [`call.coverage`] for a capability with a Call."""
    call = capability.call
    if call is None:
        return []
    found = _operation(capability, environment)
    if found is None:
        return [Finding("call.realized-by", call.path, "error")]
    operation, path = found
    inputs = {_variable(v): v for kind in ("inputVariables", "inoutputVariables", "inoutVariables")
              for v in operation.get(kind) or () if _variable(v)}
    outputs = {_variable(v) for kind in ("outputVariables", "inoutputVariables", "inoutVariables")
               for v in operation.get(kind) or () if _variable(v)}
    within = lambda target: target is not None and target.rpartition("/")[0] == path  # noqa: E731
    sent = [i.variable for i in call.inputs if within(i.target)]
    required = {name for name, v in inputs.items() if not _optional(v)}
    fits = (len(sent) == len(call.inputs) and len(set(sent)) == len(sent) and set(sent) <= set(inputs)
            and required <= set(sent)
            and (call.success is None or (within(call.success[0]) and call.success[0].rpartition("/")[2] in outputs
                                          and call.success[1] is not None))
            and (call.error_code is None or (within(call.error_code) and call.error_code.rpartition("/")[2] in outputs)))
    if not fits:
        return [Finding("call.coverage", call.path, "error")]
    stated = {i.target: _reading(i) for i in call.inputs}
    differing = [Finding("call.link", link.path, "error") for link in capability.links if stated.get(link.target) != _reading(link)]
    return differing + [Finding("call.range", i.path, "error") for i in call.inputs
            if kind(i.operand, capability) == "free" and not _within(property_of(i.operand, capability), inputs.get(i.variable))]


def _reading(sent) -> tuple:
    """What an input is sent, to compare."""
    return sent.uuid, None if sent.operand is None else sent.operand.to_canonical()


def _within(held, entry: Optional[dict]) -> bool:
    """Whether a Range property lies within an input's Minimum and Maximum qualifiers (a bound not stated holds); a free Formula
    is not checked here."""
    if held is None or entry is None:
        return True
    limits = {q.get("type"): q.get("value") for q in (entry.get("value") or {}).get("qualifiers") or ()}
    low, high = held.range
    minimum, maximum = _number(limits.get("Minimum")), _number(limits.get("Maximum"))
    return ((minimum is None or (low is not None and low >= minimum))
            and (maximum is None or (high is not None and high <= maximum)))


def _number(text) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _variable(entry: dict) -> Optional[str]:
    return (entry.get("value") or {}).get("idShort")


def _optional(entry: dict) -> bool:
    return any(q.get("type") == "Optional" and str(q.get("value")).lower() == "true"
               for q in (entry.get("value") or {}).get("qualifiers") or ())


def _operation(capability: Capability, environment: Environment) -> Optional[tuple[dict, str]]:
    """The Operation of the one skill that realizes the capability, and its idShort path: its only one, or the one of its Start
    command."""
    if len(capability.realized_by) != 1:
        return None
    keys = capability.realized_by[0].keys
    nodes = environment.resolve(keys)
    if nodes is None:
        return None
    rest = [k for k in keys if k[0] != "AssetAdministrationShell"][1:]
    base = "/".join([nodes[0].get("idShort", ""), *(k[1] for k in rest)])       # as the reader writes idShort paths
    operations, pending = [], [(nodes[-1], base)]
    while pending:
        element, at = pending.pop()
        if element.get("modelType") == "Operation":
            operations.append((element, at))
        else:
            pending.extend((child, f"{at}/{child.get('idShort')}") for child in children(element))
    if len(operations) > 1:                   # a skill with a command each (Start, Stop, Abort, ...): its Start is what is called
        operations = [(op, at) for op, at in operations if at.rsplit("/", 2)[-2:-1] == ["Start"]]
    return operations[0] if len(operations) == 1 else None
