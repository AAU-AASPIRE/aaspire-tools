"""The text grammar of formulas: the authoring grammar of section 5.5 of ``docs/execution-model.md`` (it is not a model rule: no
reader of an AAS parses text), and the vocabulary's constraints (``modplan.expression``).

    Formula ::= Term (("+" | "-") Term)*
    Term    ::= Factor (("*" | "/") Factor)*
    Factor  ::= Number | "pi" | Name | Function | "(" Formula ")" | "-" Factor
    Function ::= ("min" | "max") "(" Formula ("," Formula)+ ")"     two or more arguments
    Number  ::= Digit+ ("." Digit+)? ([eE] [+-]? Digit+)?
    Name    ::= [A-Za-z_] [A-Za-z0-9_]*          bound by the format to what it stands for; "pi", "min" and "max" are not names

Whitespace between tokens is ignored. ``parse`` gives the tree, operators left-associative as parsed (``Binary.bracketed`` marks a
group the text put in brackets); a formula that does not parse raises a ``FormulaSyntaxError`` that says where. modreg turns the tree
into the Expression of the AAS when it writes a module specification (``modreg.expressions``), and modplan's ``expression`` into the
tuples of its constraints.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Union

_TOKEN = re.compile(r"\s*(?:(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<other>\S))")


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
        return {"name": self.name}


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
    """``min`` or ``max`` of two or more arguments (draft 2)."""
    name: str                   # min max
    arguments: tuple["Node", ...]

    def to_canonical(self) -> dict:
        return {self.name: [a.to_canonical() for a in self.arguments]}


FUNCTIONS = ("min", "max")
Node = Union[Number, Pi, Name, Neg, Binary, Function]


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
    def __init__(self, text: str):
        self.tokens, self.at, self.end = _tokens(text), 0, len(text)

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
        if kind == "name":
            if value in FUNCTIONS:
                return self.function(value, position)
            return Pi() if value == "pi" else Name(value)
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
        if len(arguments) < 2:
            raise FormulaSyntaxError(f"{name!r} needs two or more arguments", self.peek()[2])
        self.take()
        return Function(name, tuple(arguments))


def parse(text: str) -> Node:
    """The tree of ``text``; a FormulaSyntaxError where it is not a formula."""
    parser = _Parser(text)
    node = parser.formula()
    kind, value, position = parser.peek()
    if kind is not None:
        raise FormulaSyntaxError(f"{value!r} after the end of the formula", position)
    return node
