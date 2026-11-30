"""The Expression of the execution model (section 5.5 of ``docs/execution-model.md`` in aas-model) written from the text a module
specification states a formula in.

The specification keeps its formulas as text (``Volume / FlowRate``, ``1000 * ContentVolume / (pi * InnerDiameter * InnerDiameter / 4)``,
``max(2, Stroke / Speed)``), in the authoring grammar of ``modplan.grammar``. modreg parses a text once, when it writes the capability,
and the AAS holds the tree: an Apply for each operation (the OpenMath symbol of ``arith1`` or ``minmax1`` as its supplemental
semantic id), a Value for a number, a Symbol for ``pi``, and for a name the reference that the writer binds it to. The root's display
name is the formula as text for people, generated here from the tree and never read.

A chain of one operator (``a + b + c``, ``a * b * c``) is one n-ary ``plus`` or ``times``; ``-`` and ``/`` are binary and left-associative; a group
the text put in brackets stays a node of its own (``a + (b + c)``). The same tree as aas-model's ``Expression.from_text`` builds.
"""
from __future__ import annotations

from typing import Callable

from aas_model.constants import OM_DIVIDE, OM_MAX, OM_MIN, OM_MINUS, OM_PLUS, OM_TIMES, OM_UNARY_MINUS
from aas_model.submodel_templates.execution import ExprApply, ExprReference, ExprSymbol, ExprValue, Expression

from modplan import grammar

SYMBOLS = {"+": OM_PLUS, "-": OM_MINUS, "*": OM_TIMES, "/": OM_DIVIDE, "neg": OM_UNARY_MINUS, "min": OM_MIN, "max": OM_MAX}
DISPLAY_NAME = 128                                          # the longest display name an AAS element may have


def expression(text: str, bind: Callable[[str], ExprReference]) -> Expression:
    """The Expression for the formula ``text``; ``bind`` makes the reference a name stands for (raising ValueError for a name it
    cannot bind). ValueError for a text that is not a formula."""
    try:
        node = grammar.parse(text)
    except grammar.FormulaSyntaxError as e:
        raise ValueError(f"the formula {text!r} is not one: {e}") from None
    tree = _tree(node)
    shown = _render(tree)
    return Expression(display_name={"en": shown if len(shown) <= DISPLAY_NAME else shown[:DISPLAY_NAME - 1] + "…"},
                      term={"Term_00": _build(tree, bind)})


def _tree(node: grammar.Node):
    """The tree of the parser as (kind, ...) tuples with the operations n-ary where a chain makes them so."""
    if isinstance(node, grammar.Number):
        return ("number", node.value)
    if isinstance(node, grammar.Pi):
        return ("pi",)
    if isinstance(node, grammar.Name):
        return ("name", node.name)
    if isinstance(node, grammar.Neg):
        return ("neg", [_tree(node.operand)])
    if isinstance(node, grammar.Function):
        return (node.name, [_tree(a) for a in node.arguments])
    if node.op in "+*":
        parts, left = [node.right], node.left
        while isinstance(left, grammar.Binary) and left.op == node.op and not left.bracketed:
            parts.insert(0, left.right)
            left = left.left
        return (node.op, [_tree(left), *[_tree(p) for p in parts]])
    return (node.op, [_tree(node.left), _tree(node.right)])


def _build(tree, bind: Callable[[str], ExprReference]):
    kind = tree[0]
    if kind == "number":
        return ExprValue(value=repr(float(tree[1])))
    if kind == "pi":
        return ExprSymbol.pi()
    if kind == "name":
        return bind(tree[1])
    return ExprApply.of(SYMBOLS[kind], *(_build(t, bind) for t in tree[1]))


def _render(tree, parent: int = 0) -> str:
    """The text for people: − for minus, · for times, π; brackets only where the tree needs them."""
    kind = tree[0]
    if kind == "number":
        return f"{tree[1]:g}"
    if kind == "pi":
        return "π"
    if kind == "name":
        return tree[1]
    if kind in ("min", "max"):
        return f"{kind}({', '.join(_render(t) for t in tree[1])})"
    if kind == "neg":
        return "−" + _render(tree[1][0], 3)
    precedence = 1 if kind in ("+", "-") else 2
    symbol = {"+": " + ", "-": " − ", "*": " · ", "/": " / "}[kind]
    # the first argument may be of the same precedence (left-associative); the others must be tighter, or bracketed
    text = symbol.join(_render(t, precedence if i == 0 else precedence + 1) for i, t in enumerate(tree[1]))
    return f"({text})" if precedence < parent else text
