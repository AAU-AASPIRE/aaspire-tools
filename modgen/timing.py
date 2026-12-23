"""How long a skill is expected to take, from the module spec: an expression over the skill's own parameters, in
seconds (``Volume / FlowRate + 6.6`` for a filling), which the module's AAS carries (``ExpectedDuration``) and an
agent evaluates for the values a step asks for (``evaluate``). The model is static and the value is the
agent's: a station quotes it for the step at hand (the user, 17 Dec 2026).

A primitive takes:

- its ``after`` (open loop: a number of seconds, or an expression over its parameters);
- a move to a position (``move_to``): the distance from where the item is to the target over the item's speed;
- a move ended by the home switch (``postcondition`` on the item's ``home`` with its ``decrease`` command): the
  distance from where the item is to home over its speed;
- a command ended by nothing (no ``after``, no ``postcondition``): no time.

Anything else ended by a sensor has no time the spec gives: the estimate is then partial (``complete`` False),
and what the module measures has to say. A composite takes the sum of its steps (each with its bindings: a
constant, or a parameter of the composite), a parallel block the longest of its branches, a decision the
longer of its two; where each item with a position is follows the steps, starting at home (every operation
ends by homing, so a skill starts there). After a block an item moved in it is where nobody knows.

The expressions are ST's arithmetic (``+ - * /``, parentheses, ``ABS``, ``MIN``, ``MAX``, ``SQRT``).
"""
from __future__ import annotations

import ast
import math
import operator
import re
from dataclasses import dataclass, field

from .spec import Decision, ModuleSpec, Parallel, Step

Term = float | str                     # a number of seconds, or an expression over the skill's parameters

_FUNCTIONS = {"ABS": abs, "MIN": min, "MAX": max, "SQRT": math.sqrt}
_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_NAME = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")


def evaluate(expression: str | float, values: dict[str, float] | None = None) -> float:
    """``expression`` (ST arithmetic) with ``values`` for its names. KeyError: a name without a value; ValueError:
    anything but arithmetic."""
    if isinstance(expression, (int, float)):
        return float(expression)
    values = values or {}

    def value(node) -> float:
        if isinstance(node, ast.Expression):
            return value(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id not in values:
                raise KeyError(node.id)
            return float(values[node.id])
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](value(node.left), value(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            return -value(node.operand) if isinstance(node.op, ast.USub) else value(node.operand)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.upper() in _FUNCTIONS \
                and node.args and not node.keywords:
            return float(_FUNCTIONS[node.func.id.upper()](*(value(a) for a in node.args)))
        raise ValueError(f"not arithmetic: {ast.dump(node)[:80]}")

    return value(ast.parse(str(expression).strip(), mode="eval"))


def names(expression: str | float) -> set[str]:
    """The names an expression uses (not its functions)."""
    if isinstance(expression, (int, float)):
        return set()
    return {n for n in _NAME.findall(str(expression)) if n.upper() not in _FUNCTIONS}


def _number(x: float) -> str:
    return f"{round(x, 6):g}"


def _term(x: Term) -> str:
    return _number(x) if isinstance(x, (int, float)) else str(x)


def _grouped(x: Term) -> str:
    """A term as an operand of ``-``, ``*`` or ``/``: in parentheses if it is a sum."""
    text = _term(x)
    return f"({text})" if isinstance(x, str) and re.search(r"[+\-]", text) else text


def _simplified(x: Term) -> Term:
    """An expression without names, as its number."""
    if isinstance(x, str) and not names(x):
        return evaluate(x)
    return x


def _substitute(expression: str | float, bound: dict[str, Term]) -> Term:
    """``expression`` with each of its names that ``bound`` has replaced (a number, or a name of the caller's)."""
    if isinstance(expression, (int, float)):
        return float(expression)
    found = _NAME.sub(lambda m: _grouped(bound[m.group(0)]) if m.group(0) in bound else m.group(0), str(expression))
    return _simplified(found)


@dataclass
class Estimate:
    """A sum: a number of seconds and the terms that depend on parameters; ``complete`` False where a part has no
    time the spec gives (``unknown``: which steps)."""
    seconds: float = 0.0
    terms: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    def add(self, x: Term) -> None:
        x = _simplified(x)
        if isinstance(x, (int, float)):
            self.seconds += float(x)
        else:
            self.terms.append(x)

    def merge(self, other: "Estimate") -> None:
        self.seconds += other.seconds
        self.terms += other.terms
        self.unknown += other.unknown

    @property
    def complete(self) -> bool:
        return not self.unknown

    @property
    def expression(self) -> Term:
        if not self.terms:
            return round(self.seconds, 6)
        parts = list(self.terms) + ([_number(self.seconds)] if self.seconds else [])
        return " + ".join(parts)


def _longest(estimates: list[Estimate]) -> Estimate:
    """The longest of branches: a number where every branch is one, else ``MAX`` of them."""
    found = Estimate(unknown=[u for e in estimates for u in e.unknown])
    if all(not e.terms for e in estimates):
        found.seconds = max(e.seconds for e in estimates)
    else:
        found.terms.append(f"MAX({', '.join(_term(e.expression) for e in estimates)})")
    return found


class _Timer:
    def __init__(self, spec: ModuleSpec):
        self.spec = spec
        # where each item with a position is (a number, an expression, or None: not known)
        self.at: dict[str, Term | None] = {name: float(eq.position.home_at) for name, eq in spec.equipment.items()
                                           if eq.position is not None}

    def skill(self, name: str, bound: dict[str, Term], label: str) -> Estimate:
        spec = self.spec
        if name in spec.composites:
            decl = spec.composites[name]
            own = {p: bound.get(p, float(pr.default)) for p, pr in decl.parameters.items()}
            return self.flow(decl.execute, own)
        decl = spec.skills[name]
        values = {p: bound.get(p, float(pr.default)) for p, pr in decl.parameters.items()}
        found = Estimate()
        item = spec.equipment.get(decl.equipment) if decl.equipment else None
        position = item.position if item is not None else None
        if decl.move_to and position is not None and position.speed:
            target, start = values.get(decl.move_to), self.at.get(decl.equipment)
            if target is None or start is None:
                found.unknown.append(label)
                self.at[decl.equipment] = target
            else:
                found.add(_distance(start, target, position.speed))
                self.at[decl.equipment] = target
        elif decl.postcondition is not None:
            homing = (position is not None and position.speed and decl.command == position.decrease
                      and position.home in names(decl.postcondition))
            start = self.at.get(decl.equipment) if homing else None
            if homing and start is not None:
                found.add(_distance(start, float(position.home_at), position.speed))
                self.at[decl.equipment] = float(position.home_at)
            else:
                found.unknown.append(label)
                if decl.equipment in self.at:
                    self.at[decl.equipment] = None
        if decl.after is not None:
            found.add(_substitute(decl.after, values))
        return found

    def flow(self, nodes: list, bound: dict[str, Term]) -> Estimate:
        found = Estimate()
        for node in nodes:
            if isinstance(node, Step):
                inner = {p: (_substitute(v, bound) if isinstance(v, str) else float(v)) for p, v in node.bind.items()}
                found.merge(self.skill(node.skill, inner, node.name))
                continue
            branches = [node.branches] if isinstance(node, Parallel) else [[node.then, node.otherwise]]
            before, ends = dict(self.at), []
            for flows in branches:
                for flow in flows:
                    self.at = dict(before)
                    ends.append((self.flow(flow, bound), dict(self.at)))
            found.merge(_longest([e for e, _ in ends]))
            first = ends[0][1]                        # where every branch left an item: known; else not
            self.at = {k: first.get(k) if all(at.get(k) == first.get(k) for _, at in ends) else None for k in before}
        return found


def _distance(start: Term, target: Term, speed: float) -> Term:
    if isinstance(start, (int, float)) and isinstance(target, (int, float)):
        return abs(float(target) - float(start)) / speed
    return f"ABS({_term(target)} - {_grouped(start)}) / {_number(speed)}"


def expected(spec: ModuleSpec, skill: str) -> Estimate:
    """How long ``skill`` (a primitive or a composite of ``spec``) is expected to take, over its own parameters."""
    if skill not in spec.skills and skill not in spec.composites:
        raise KeyError(f"{spec.module} has no skill {skill}")
    decl = spec.skills.get(skill) or spec.composites[skill]
    return _Timer(spec).skill(skill, {p: p for p in decl.parameters}, skill)
