"""A module level skill as a step of another: its steps are written into the one that uses it.

    composites:
      Filling: {...}
      FillTwice:
        parameters: {Volume: {...}}
        execute: [{Filling: {Volume: Volume}, as: First}, {Filling: {Volume: Volume}, as: Second}]
        results: {FillWeight: Second.FillWeight}

The program, the AAS and modsync see primitives only (``First_Tare``, ``First_NeedleDown``, ...), so nothing after the reader
knows of it, and what holds of a flow (equipment of parallel branches, limits, results on every path) is checked on the steps
that run. An alternative is a skill instance inside a skill instance; it would give each level a state machine and a hold on
the equipment of its own, for the same steps.

- A parameter of the used skill is replaced by what the step hands it: a constant, a parameter, an earlier result or a
  formula; one that is not handed takes its default. It has to stay within the used skill's limits.
- ``<step>.<result>`` reads the used skill's result, wherever that comes from.
- Without a ``stop`` of its own, a skill runs the stop flows of the skills it uses, each step once.
- A procedure may use a module level skill too. An ``offered: false`` skill serves as a building block only.
"""
from __future__ import annotations

import copy
import re

from . import binding
from .spec import NUMERIC, Parameter, steps

NAME = re.compile(r"(?<![A-Za-z0-9_.$])[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)?(?![A-Za-z0-9_(])")


def inner(node: dict) -> list[list]:
    """The flows inside a block."""
    return node["branches"] if "branches" in node else [node["then"], node["otherwise"]] if "condition" in node else []


def every(nodes: list) -> list[dict]:
    """Every step and block of a flow."""
    return [found for node in nodes for found in [node, *(n for flow in inner(node) for n in every(flow))]]


def put(value, env: dict, prefix: str = "", own: frozenset | set = frozenset()):
    """``value`` with every name ``env`` knows replaced by what it stands for, and the steps ``own`` renamed."""
    if not isinstance(value, str):
        return value

    def of(name: str):
        step, _, result = name.partition(".")
        return env[name] if name in env else f"{prefix}{name}" if result and step in own else name

    if NAME.fullmatch(value):
        return of(value)

    def text(match):
        given = of(match[0])
        whole = isinstance(given, str) and NAME.fullmatch(given) or isinstance(given, (int, float)) and given >= 0
        return (given if isinstance(given, str) else repr(float(given))) if whole else f"({given})"
    return NAME.sub(text, value)


def fits(where: str, value, takes: Parameter, parameters: dict[str, Parameter]) -> None:
    """What a used skill is handed stays within its limits, whatever the parameters of the one that uses it are."""
    how = binding.kind(value, parameters)
    if how == "constant":
        found = (value, value)
    elif how == "parameter":
        if parameters[value].type != takes.type:
            raise ValueError(f"{where}: {value} is {parameters[value].type}, the parameter {takes.type}")
        found = (parameters[value].minimum, parameters[value].maximum)
    elif how == "formula":
        found = binding.bounds(binding.parse(value), {p: (pr.minimum, pr.maximum) for p, pr in parameters.items()}) or (None, None)
    else:
        found = (None, None)
    if takes.type in NUMERIC and any(limit is not None and (given is None or beyond) for limit, given, beyond in (
            (takes.minimum, found[0], found[0] is not None and takes.minimum is not None and found[0] < takes.minimum),
            (takes.maximum, found[1], found[1] is not None and takes.maximum is not None and found[1] > takes.maximum))):
        raise ValueError(f"{where}: {value} goes beyond the limits of the skill used ({takes.minimum} to {takes.maximum})")


class Nested:
    """The module level skills of a specification (plain data), each written out in primitives when asked for."""

    def __init__(self, composites: dict):
        self.given = composites
        self.done: dict[str, dict] = {}
        self.under_way: list[str] = []

    def uses(self, flow) -> bool:
        flow = steps(flow)
        return isinstance(flow, list) and any(node.get("skill") in self.given for node in every(flow))

    def skill(self, name: str) -> dict:
        """The skill in primitives; the specification's own data when it uses no other."""
        if name not in self.done:
            if name in self.under_way:
                raise ValueError(f"{' uses '.join([*self.under_way[self.under_way.index(name):], name])}: a skill cannot use itself")
            self.under_way.append(name)
            data = self.given[name]
            if self.uses(data.get("execute")) or self.uses(data.get("stop")):
                parameters = {p: Parameter.model_validate(d) for p, d in (data.get("parameters") or {}).items()}
                stops: list[dict] = []
                execute, env = self.flow(name, data.get("execute"), parameters, stops)
                stop = self.flow(name, data["stop"], parameters, [])[0] if data.get("stop") else once(stops)
                data = {**data, "execute": execute, "results": {r: put(v, env) for r, v in (data.get("results") or {}).items()},
                        **({"stop": stop} if stop else {})}
            self.done[name] = data
            self.under_way.pop()
        return self.done[name]

    def flow(self, owner: str, flow, parameters: dict[str, Parameter], stops: list[dict]) -> tuple[list[dict], dict]:
        """A flow in primitives, and what each result of a used skill (``<step>.<result>``) stands for; the stop flows of
        the skills it uses are added to ``stops``."""
        env: dict = {}

        def written(nodes: list) -> list[dict]:
            out = []
            for node in nodes:
                if inner(node):
                    node = dict(node)
                    if "condition" in node:
                        node["condition"] = compared(f"{owner}.{node['name']}", node["condition"], env)
                        node["then"], node["otherwise"] = written(node["then"]), written(node["otherwise"])
                    else:
                        node["branches"] = [written(branch) for branch in node["branches"]]
                    out.append(node)
                    continue
                bind = {p: put(v, env) for p, v in node["bind"].items()}
                if node["skill"] not in self.given:
                    out.append({**node, "bind": bind})
                    continue
                out += self.written_in(f"{owner}.{node['name']}", node, bind, parameters, env, stops)
            return out

        return written(steps(flow)), env

    def written_in(self, where: str, node: dict, bind: dict, parameters, env: dict, stops: list[dict]) -> list[dict]:
        """The steps of the skill ``node`` runs, handed ``bind``; its results go into ``env``."""
        used = self.skill(node["skill"])
        takes = {p: Parameter.model_validate(d) for p, d in (used.get("parameters") or {}).items()}
        if unknown := set(bind) - set(takes):
            raise ValueError(f"{where}: {node['skill']} has no parameter {', '.join(sorted(unknown))}")
        for p, value in bind.items():
            fits(f"{where}.{p}", value, takes[p], parameters)
        handed = {p: bind.get(p, pr.default) for p, pr in takes.items()}
        prefix = f"{node['name']}_"
        execute = steps(used.get("execute"))
        own = {n["name"] for n in every(execute)}

        def renamed(nodes: list) -> list[dict]:
            nodes = copy.deepcopy(nodes)
            for n in every(nodes):
                n["name"] = prefix + n["name"]
                if "condition" in n:
                    n["condition"] = compared(f"{where}.{n['name']}", n["condition"], handed, prefix, own)
                elif "skill" in n:
                    n["bind"] = {p: put(v, handed, prefix, own) for p, v in n["bind"].items()}
            return nodes

        env |= {f"{node['name']}.{r}": put(v, handed, prefix, own) for r, v in (used.get("results") or {}).items()}
        stops += renamed(steps(used.get("stop")))
        return renamed(execute)


def compared(where: str, condition: dict, env: dict, prefix: str = "", own=frozenset()) -> dict:
    """A decision's condition with its operands replaced: by a parameter or a result, which is what a condition compares."""
    for kind in ("all", "any"):
        if kind in condition:
            return {kind: [compared(where, c, env, prefix, own) for c in condition[kind]]}
    operand = put(condition["operand"], env, prefix, own)
    if not (isinstance(operand, str) and NAME.fullmatch(operand)):
        raise ValueError(f"{where}: its condition would compare {operand!r}; a condition compares a parameter or a step's result")
    return {**condition, "operand": operand}


def once(nodes: list[dict]) -> list[dict]:
    """The steps, each that does the same as one before it left out."""
    seen, out = [], []
    for node in nodes:
        what = {k: v for k, v in node.items() if k != "name"}
        if what not in seen:
            seen.append(what)
            out.append(node)
    return out


def flat(data: dict) -> dict:
    """The specification with every module level skill, and every procedure, in primitives."""
    composites = data.get("composites") or {}
    nested = Nested(composites)
    procedures = data.get("procedures") or {}
    if not any(nested.uses(flow) for c in composites.values() for flow in (c.get("execute"), c.get("stop"))) and \
            not any(nested.uses(flow) for flow in procedures.values()):
        return data
    return {**data, "composites": {name: nested.skill(name) for name in composites},
            "procedures": {name: nested.flow(name, flow, {}, [])[0] if nested.uses(flow) else flow for name, flow in procedures.items()}}
