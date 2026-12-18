"""What a step's binding hands to an input of its skill (aaspire-internal D40: every value handed to an input is an operand):

- a constant (a number or a Boolean);
- a parameter of the composite whose step it is (its name);
- the result of an earlier step of the same flow (``<step>.<result>``);
- a formula over those (``NestPosition - InnerBottomHeight - 1.0``, ``max(0.0, Weigh.Weight - 0.2)``), in the execution
  model's grammar (``modplan.grammar``, section 5.5 of aas-model's ``docs/execution-model.md``), whose names may be dotted.

``kind`` tells them apart; ``parse`` reads a formula with its names as written; ``bounds`` is the interval a formula's value
stays in, given each name's (what modgen checks against the limits of the input); ``st`` the formula in Structured Text, its
names the pins of the block that computes it (``pin``).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from modplan import grammar

RESULT = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)\.([A-Za-z][A-Za-z0-9_]*)$")
DOTTED = re.compile(r"(?<![A-Za-z0-9_.$])([A-Za-z][A-Za-z0-9_]*)\.([A-Za-z][A-Za-z0-9_]*)")
JOIN = "__"                     # a dotted name while it is parsed (``Weigh.Weight`` as ``Weigh__Weight``)


def kind(value, parameters) -> str:
    """``constant``, ``parameter`` (a parameter of the composite), ``result`` (``<step>.<result>``) or ``formula``."""
    if not isinstance(value, str):
        return "constant"
    if value in parameters:
        return "parameter"
    if RESULT.match(value):
        return "result"
    return "formula"


@dataclass(frozen=True)
class Formula:
    text: str                   # as written
    node: object                # the grammar's tree, dotted names joined (JOIN)
    names: tuple[str, ...]      # the names it uses, as written, in order of appearance


def parse(text: str) -> Formula:
    """A binding's formula; a ValueError says where it is none."""
    joined = DOTTED.sub(lambda m: f"{m.group(1)}{JOIN}{m.group(2)}", text)
    try:
        node = grammar.parse(joined, named=True)
    except grammar.FormulaSyntaxError as e:
        raise ValueError(f"{text!r} is no formula: {e.message}") from None
    return Formula(text, node, tuple(n.replace(JOIN, ".", 1) for n in grammar.aliases(node)))


def pin(name: str) -> str:
    """The input of the computing block a name is read through (``Weigh.Weight``: ``Weigh_Weight``)."""
    return name.replace(".", "_")


def bounds(formula: Formula, known: dict[str, tuple[float | None, float | None]]) -> tuple[float, float] | None:
    """The interval the formula's value stays in, each name in the interval ``known`` gives it (None for an end it does not
    have: unbounded that way); None if the value is unbounded either way. Interval arithmetic: sound, not tight (``x - x``
    is not 0); ``min`` and ``max`` with a constant bound an unbounded value (``min(60.0, max(0.0, Weigh.Weight))``)."""
    inf = math.inf

    def of(node):
        if isinstance(node, grammar.Number):
            return node.value, node.value
        if isinstance(node, grammar.Pi):
            return math.pi, math.pi
        if isinstance(node, grammar.Name):
            low, high = known.get(node.name.replace(JOIN, ".", 1), (None, None))
            return (-inf if low is None else float(low)), (inf if high is None else float(high))
        if isinstance(node, grammar.Neg):
            low, high = of(node.operand)
            return -high, -low
        if isinstance(node, grammar.Function) and node.name == "sqrt":
            low, high = of(node.arguments[0])
            return math.sqrt(max(low, 0.0)), (inf if math.isinf(high) else math.sqrt(max(high, 0.0)))
        if isinstance(node, grammar.Function):
            parts = [of(a) for a in node.arguments]
            pick = min if node.name == "min" else max
            return pick(p[0] for p in parts), pick(p[1] for p in parts)
        a, b = of(node.left), of(node.right)
        if node.op == "+":
            return a[0] + b[0], a[1] + b[1]
        if node.op == "-":
            return a[0] - b[1], a[1] - b[0]
        if node.op == "/":
            if b[0] <= 0 <= b[1]:
                return -inf, inf
            b = (1 / b[1], 1 / b[0])
        products = [x * y for x in a for y in b]
        if any(math.isnan(p) for p in products):       # 0 times an unbounded end
            return -inf, inf
        return min(products), max(products)

    low, high = of(formula.node)
    return None if math.isinf(low) or math.isinf(high) else (low, high)


def st(formula: Formula) -> str:
    """The formula in Structured Text over the pins of its block (LREAL throughout)."""
    def lit(value: float) -> str:
        text = repr(float(value))
        return text if ("." in text or "e" in text) else f"{text}.0"

    def of(node, outer: int = 0) -> str:
        if isinstance(node, grammar.Number):
            return lit(node.value)
        if isinstance(node, grammar.Pi):
            return lit(math.pi)
        if isinstance(node, grammar.Name):
            return pin(node.name.replace(JOIN, ".", 1))
        if isinstance(node, grammar.Neg):
            return f"-{of(node.operand, 3)}"
        if isinstance(node, grammar.Function):
            return f"{node.name.upper()}({', '.join(of(a) for a in node.arguments)})"
        own = 1 if node.op in "+-" else 2
        text = f"{of(node.left, own)} {node.op} {of(node.right, own + 1)}"
        return f"({text})" if own < outer else text

    return of(formula.node)
