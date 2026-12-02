"""[`call.realized-by`] and [`call.coverage`] of the execution model (section 9 of ``docs/execution-model.md``, D40): a capability
with a Call is realized by exactly one Operation, and its Call fits that Operation: one Input for every input (and InOut) that is
not optional, none for a variable it lacks, and Success and ErrorCode name its outputs.
"""
from __future__ import annotations

from typing import Optional

from modplan.execution import Capability, Finding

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
    return [] if fits else [Finding("call.coverage", call.path, "error")]


def _variable(entry: dict) -> Optional[str]:
    return (entry.get("value") or {}).get("idShort")


def _optional(entry: dict) -> bool:
    return any(q.get("type") == "Optional" and str(q.get("value")).lower() == "true"
               for q in (entry.get("value") or {}).get("qualifiers") or ())


def _operation(capability: Capability, environment: Environment) -> Optional[tuple[dict, str]]:
    """The one Operation of the one skill that realizes the capability, and its idShort path."""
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
    return operations[0] if len(operations) == 1 else None
