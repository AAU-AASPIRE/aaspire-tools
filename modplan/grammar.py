"""The text grammar of formulas (section 5.5 of ``docs/execution-model.md``): the formula of an AAS (the reader of ``modplan.execution``
and the validator), a module specification's, and the vocabulary's constraints (``modplan.expression``).

    Formula ::= Term (("+" | "-") Term)*
    Term    ::= Factor (("*" | "/") Factor)*
    Factor  ::= Number | "pi" | Alias | Function | "(" Formula ")" | "-" Factor
    Function ::= ("min" | "max") "(" Formula ("," Formula)+ ")"     two or more arguments
               | "sqrt" "(" Formula ")"                             the square root (18 Dec: a distance)
    Number  ::= Digit+ ("." Digit+)? ([eE] [+-]? Digit+)?
    Alias   ::= "$" Digit+                        the 0-based index of an item of the formula's Arguments (draft 7)

An AAS formula refers to its Arguments by index (``$0``, ``$1``). The texts of an authoring file (a module specification, the
vocabulary's constraints) still name them: ``parse(text, named=True)`` reads a name `[A-Za-z_][A-Za-z0-9_]*` (not ``pi``, ``min``,
``max``, ``sqrt``) in place of the index.

Whitespace between tokens is ignored. ``parse`` gives the tree, operators left-associative as parsed (``Binary.bracketed`` marks a
group the text put in brackets); a formula that does not parse raises a ``FormulaSyntaxError`` that says where. ``arguments`` are
the indexes a formula uses (``aliases`` the names of a named one), ``degree`` its degree in some of them (what the validator's ``formula.linear`` asks: a ``sqrt`` over one is not linear) and
``piecewise`` whether a ``min`` or ``max`` is over one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable, Union

_TOKEN = re.compile(r"\s*(?:(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<index>\$\d+)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<other>\S))")


class FormulaSyntaxError(ValueError):
    """A formula that is not one; ``position`` is the offset (from 0) of the character where it went wrong."""

    def __init__(self, message: str, position: int):
        super().__init__(f"{message} (at {position})")
        self.message, self.position = message, position


@dataclass(frozen=True)
class Number:
    value: float

    def to_canonical(self) -> dict:
        return {"number": self.value}


@dataclass(frozen=True)
class Pi:
    def to_canonical(self) -> dict:
        return {"pi": True}


@dataclass(frozen=True)
class Name:
    name: str

    def to_canonical(self) -> dict:
        return {"alias": self.name}


@dataclass(frozen=True)
class Argument:
    """``$i``: the i-th item of the formula's Arguments (draft 7)."""
    index: int

    def to_canonical(self) -> dict:
        return {"argument": self.index}


@dataclass(frozen=True)
class Neg:
    operand: "Node"

    def to_canonical(self) -> dict:
        return {"neg": self.operand.to_canonical()}


@dataclass(frozen=True)
class Binary:
    op: str                     # + - * /
    left: "Node"
    right: "Node"
    bracketed: bool = field(default=False, compare=False)       # the text put it in brackets

    def to_canonical(self) -> dict:
        return {self.op: [self.left.to_canonical(), self.right.to_canonical()]}


@dataclass(frozen=True)
class Function:
    """``min`` or ``max`` of two or more arguments (draft 2), ``sqrt`` of one (18 Dec)."""
    name: str                   # min max sqrt
    arguments: tuple["Node", ...]

    def to_canonical(self) -> dict:
        return {self.name: [a.to_canonical() for a in self.arguments]}


FUNCTIONS = ("min", "max", "sqrt")
Node = Union[Number, Pi, Name, Argument, Neg, Binary, Function]


def _tokens(text: str) -> list[tuple[str, str, int]]:
    found, at = [], 0
    while at < len(text):
        match = _TOKEN.match(text, at)
        if match is None:                                   # only trailing whitespace is left
            break
        kind = match.lastgroup
        if kind == "other" and match.group(kind) not in "+-*/(),":
            raise FormulaSyntaxError(f"{match.group(kind)!r} is not part of a formula", match.start(kind))
        found.append((kind, match.group(kind), match.start(kind)))
        at = match.end()
    return found


class _Parser:
    def __init__(self, text: str, named: bool = False):
        self.tokens, self.at, self.end, self.named = _tokens(text), 0, len(text), named

    def peek(self) -> tuple[str | None, str | None, int]:
        return self.tokens[self.at] if self.at < len(self.tokens) else (None, None, self.end)

    def take(self) -> tuple[str, str, int]:
        self.at += 1
        return self.tokens[self.at - 1]

    def is_symbol(self, *symbols: str) -> bool:
        kind, value, _ = self.peek()
        return kind == "other" and value in symbols

    def formula(self) -> Node:
        node = self.term()
        while self.is_symbol("+", "-"):
            node = Binary(self.take()[1], node, self.term())
        return node

    def term(self) -> Node:
        node = self.factor()
        while self.is_symbol("*", "/"):
            node = Binary(self.take()[1], node, self.factor())
        return node

    def factor(self) -> Node:
        kind, value, position = self.peek()
        if kind is None:
            raise FormulaSyntaxError("the formula ends where a value belongs", position)
        self.take()
        if kind == "number":
            return Number(float(value))
        if kind == "index":
            if self.named:
                raise FormulaSyntaxError(f"{value!r}: an authoring text names its arguments", position)
            return Argument(int(value[1:]))
        if kind == "name":
            if value in FUNCTIONS:
                return self.function(value, position)
            if value == "pi":
                return Pi()
            if not self.named:
                raise FormulaSyntaxError(f"{value!r} is no value: an argument is written $0, $1, ...", position)
            return Name(value)
        if value == "-":
            return Neg(self.factor())
        if value == "(":
            node = self.formula()
            if not self.is_symbol(")"):
                raise FormulaSyntaxError("a bracket is not closed", self.peek()[2])
            self.take()
            return replace(node, bracketed=True) if isinstance(node, Binary) else node
        raise FormulaSyntaxError(f"{value!r} where a value belongs", position)


    def function(self, name: str, position: int) -> Node:
        if not self.is_symbol("("):
            raise FormulaSyntaxError(f"{name!r} is a function: it needs its arguments in brackets", self.peek()[2])
        self.take()
        arguments = [self.formula()]
        while self.is_symbol(","):
            self.take()
            arguments.append(self.formula())
        if not self.is_symbol(")"):
            raise FormulaSyntaxError("a bracket is not closed", self.peek()[2])
        if name == "sqrt" and len(arguments) != 1:
            raise FormulaSyntaxError("'sqrt' takes one argument", self.peek()[2])
        if name != "sqrt" and len(arguments) < 2:
            raise FormulaSyntaxError(f"{name!r} needs two or more arguments", self.peek()[2])
        self.take()
        return Function(name, tuple(arguments))


def parse(text: str, named: bool = False) -> Node:
    """The tree of ``text`` (arguments by index ``$i``; with ``named``, by name); a FormulaSyntaxError where it is not a formula."""
    parser = _Parser(text, named)
    node = parser.formula()
    kind, value, position = parser.peek()
    if kind is not None:
        raise FormulaSyntaxError(f"{value!r} after the end of the formula", position)
    return node


def arguments(node: Node) -> tuple[int, ...]:
    """The indexes of the Arguments the formula uses, in order of appearance, each once."""
    found: list[int] = []

    def walk(n: Node) -> None:
        if isinstance(n, Argument) and n.index not in found:
            found.append(n.index)
        elif isinstance(n, Neg):
            walk(n.operand)
        elif isinstance(n, Binary):
            walk(n.left)
            walk(n.right)
        elif isinstance(n, Function):
            for argument in n.arguments:
                walk(argument)

    walk(node)
    return tuple(found)


def aliases(node: Node) -> tuple[str, ...]:
    """The names a named formula uses, in order of appearance, each once (``pi`` is none)."""
    found: list[str] = []

    def walk(n: Node) -> None:
        if isinstance(n, Name) and n.name not in found:
            found.append(n.name)
        elif isinstance(n, Neg):
            walk(n.operand)
        elif isinstance(n, Binary):
            walk(n.left)
            walk(n.right)
        elif isinstance(n, Function):
            for argument in n.arguments:
                walk(argument)

    walk(node)
    return tuple(found)


def degree(node: Node, varying: Iterable[str]) -> int:
    """The degree of the formula in the names ``varying``: 0 for a constant, 1 for a linear formula; a product of two of them has
    degree 2, and so has a division by one."""
    varying = frozenset(varying)

    def deg(n: Node) -> int:
        if isinstance(n, Name):
            return int(n.name in varying)
        if isinstance(n, Argument):
            return int(n.index in varying)
        if isinstance(n, Neg):
            return deg(n.operand)
        if isinstance(n, Function) and n.name == "sqrt":
            return 0 if deg(n.arguments[0]) == 0 else 2     # a root of what varies is not linear
        if isinstance(n, Function):
            return max(deg(a) for a in n.arguments)         # piecewise linear: as linear as its arguments
        if isinstance(n, Binary):
            left, right = deg(n.left), deg(n.right)
            if n.op in "+-":
                return max(left, right)
            if n.op == "*":
                return left + right
            return left if right == 0 else 2
        return 0

    return deg(node)


def piecewise(node: Node, varying: Iterable[str]) -> bool:
    """Whether a ``min`` or ``max`` has an argument that depends on one of the names ``varying`` (a state that changes): linear
    pieces, but not a linear formula, where the condition is watched over time (section 5.5)."""
    varying = frozenset(varying)
    if isinstance(node, Function) and node.name != "sqrt":
        return degree(node, varying) > 0 or any(piecewise(a, varying) for a in node.arguments)
    if isinstance(node, Function):
        return piecewise(node.arguments[0], varying)
    if isinstance(node, Neg):
        return piecewise(node.operand, varying)
    if isinstance(node, Binary):
        return piecewise(node.left, varying) or piecewise(node.right, varying)
    return False
