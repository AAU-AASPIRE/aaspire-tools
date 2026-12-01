"""A primitive's Conditions (ARSO 0.16): the module spec's ST expressions over the signals of its equipment and the skill's
parameters, written as the execution model's terms.

``Subjects`` holds the resource whose skill it is (item 0: its own AAS); a signal is a Fluent of it, the variable of its Knowledge
the signal means (``ActualPosition`` is lab:Position, ``Homed`` lab:Referenced, ``Moving`` lab:Moving, an axis's home switch
lab:AtHome, an input the meaning its spec gives it), which the module's data point of the signal keeps observed. A parameter is
a ValueReference to the input of the Start Operation, an expression over parameters a Formula whose Arguments they are.

What the module rules' programs check is written so: ``Done`` (a BOOL signal) is ``Done = true``, ``NOT Done`` ``Done = false``,
``JobDone = 1`` a relation; AND, OR and NOT of more are And, Or and Not; ``ABS(ActualPosition - Position) < 0.001``, the signal
within a tolerance of a target, the two relations ``Position > Position - 0.001`` and ``Position < Position + 0.001`` (the
first the axis's, the second the parameter's), so formulas need no ``abs``. A comparison has a signal on one side and none on
the other; an expression the terms cannot state is refused (``NotTerms``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from aas_pydantic import Key, ModelReference

from modgen.spec import ACTUAL, HOMED, MOVING

SMC = "SubmodelElementCollection"
# What the signals of an item with a position mean (modgen adds them to it), by the local name of their lab term.
POSITION_SIGNALS = {ACTUAL: "Position", HOMED: "Referenced", MOVING: "Moving"}
HOME_SWITCH = "AtHome"                                  # what the input an axis's position names as its home switch means
RELATIONS = {"=": "eq", "<>": "neq", "<": "lt", "<=": "leq", ">": "gt", ">=": "geq"}
FLIPPED = {"eq": "eq", "neq": "neq", "lt": "gt", "leq": "geq", "gt": "lt", "geq": "leq"}
XSD = {"BOOL": "xs:boolean", "LREAL": "xs:double"}
_TOKEN = re.compile(r"\s*(?:(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<op><>|<=|>=|[=<>+\-*/(),]))")
KEYWORDS = {"AND", "OR", "NOT", "TRUE", "FALSE", "ABS"}


class NotTerms(ValueError):
    """A condition of the spec that the execution model's terms cannot state."""


# -- ST, as the module rules' programs read it -------------------------------------------------

def _tokens(text: str) -> list[tuple[str, str]]:
    found, at = [], 0
    while at < len(text):
        match = _TOKEN.match(text, at)
        if match is None:
            if text[at:].strip():
                raise NotTerms(f"{text!r}: {text[at:].strip()[0]!r} is not part of a condition")
            break
        kind = match.lastgroup
        value = match.group(kind)
        found.append(("keyword", value.upper()) if kind == "name" and value.upper() in KEYWORDS else (kind, value))
        at = match.end()
    return found


class _Parser:
    """``or := and (OR and)*; and := not (AND not)*; not := NOT not | compare; compare := sum (relation sum)?;
    sum := product ((+|-) product)*; product := factor ((*|/) factor)*; factor := number | TRUE | FALSE | name |
    ABS ( sum ) | ( or ) | - factor``. Nodes are tuples: (op, *parts), ("name", n), ("number", x), ("bool", b)."""

    def __init__(self, text: str):
        self.text, self.tokens, self.at = text, _tokens(text), 0

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else (None, None)

    def take(self, *values):
        kind, value = self.peek()
        if values and value not in values:
            raise NotTerms(f"{self.text!r}: {values[0]!r} expected, not {value!r}")
        self.at += 1
        return kind, value

    def parse(self):
        node = self.or_()
        if self.peek()[0] is not None:
            raise NotTerms(f"{self.text!r}: {self.peek()[1]!r} after the end of the condition")
        return node

    def or_(self):
        parts = [self.and_()]
        while self.peek() == ("keyword", "OR"):
            self.take()
            parts.append(self.and_())
        return parts[0] if len(parts) == 1 else ("or", *parts)

    def and_(self):
        parts = [self.not_()]
        while self.peek() == ("keyword", "AND"):
            self.take()
            parts.append(self.not_())
        return parts[0] if len(parts) == 1 else ("and", *parts)

    def not_(self):
        if self.peek() == ("keyword", "NOT"):
            self.take()
            return ("not", self.not_())
        return self.compare()

    def compare(self):
        left = self.sum()
        kind, value = self.peek()
        if kind == "op" and value in RELATIONS:
            self.take()
            return ("compare", RELATIONS[value], left, self.sum())
        return left

    def sum(self):
        node = self.product()
        while self.peek()[1] in ("+", "-") and self.peek()[0] == "op":
            node = (self.take()[1], node, self.product())
        return node

    def product(self):
        node = self.factor()
        while self.peek()[1] in ("*", "/") and self.peek()[0] == "op":
            node = (self.take()[1], node, self.factor())
        return node

    def factor(self):
        kind, value = self.take()
        if kind == "number":
            return ("number", float(value))
        if kind == "name":
            return ("name", value)
        if (kind, value) in (("keyword", "TRUE"), ("keyword", "FALSE")):
            return ("bool", value == "TRUE")
        if (kind, value) == ("keyword", "ABS"):
            self.take("(")
            node = self.sum()
            self.take(")")
            return ("abs", node)
        if value == "(":
            node = self.or_()
            self.take(")")
            return node
        if value == "-":
            return ("neg", self.factor())
        raise NotTerms(f"{self.text!r}: {value!r} where a value belongs")


def parse(text: str):
    """The tree of an ST condition (``NotTerms`` where it is none)."""
    return _Parser(text).parse()


PRECEDENCE = {"+": 1, "-": 1, "*": 2, "/": 2}


def formula_text(node, outer: int = 0, right: bool = False) -> str:
    """An arithmetic node as the text of a formula over names (the execution model's grammar, 5.5)."""
    kind = node[0]
    if kind == "number":
        return repr(node[1]).removesuffix(".0") if float(node[1]).is_integer() else repr(node[1])
    if kind == "name":
        return node[1]
    if kind == "neg":
        return f"-{formula_text(node[1], 3)}"
    if kind in PRECEDENCE:
        own = PRECEDENCE[kind]
        text = f"{formula_text(node[1], own)} {kind} {formula_text(node[2], own, True)}"
        return f"({text})" if own < outer or (right and own == outer) else text
    raise NotTerms(f"{kind} in a formula")


def names(node) -> set[str]:
    """The names an arithmetic node uses."""
    if node[0] == "name":
        return {node[1]}
    if node[0] in ("number", "bool"):
        return set()
    return set().union(*(names(part) for part in node[1:] if isinstance(part, tuple)))


# -- the terms ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Signal:
    """A signal a condition reads: the variable of the resource's Knowledge it is (its idShort and meaning), its IEC type and
    unit, and the data point that keeps it observed."""
    name: str
    variable: str
    meaning: str
    type: str
    unit: str | None
    point: str


def signal_of(spec, equipment: str, name: str, lab: str, own: str) -> Signal | None:
    """The signal ``name`` of the item ``equipment`` (None if it has none): what it means is the lab's term for an item's position
    signals and home switch, else what its input says (``meaning``, a lab term's local name or an IRI), else its data point's
    concept ``own`` (a signal no vocabulary term means: its variable is named after the signal)."""
    item = spec.equipment.get(equipment)
    if item is None or name not in item.inputs:
        return None
    given = item.inputs[name].meaning
    if given is None and item.position is not None:
        given = POSITION_SIGNALS.get(name) or (HOME_SWITCH if item.position.home == name else None)
    if given is None:
        meaning, variable = own, name
    elif "://" in given:
        meaning, variable = given, given.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1]
    else:
        meaning, variable = f"{lab}{given}", given
    return Signal(name, variable, meaning, item.inputs[name].type, item.inputs[name].unit, f"{equipment}_{name}")


class Conditions:
    """The Conditions of one primitive: ``terms(text)`` the terms of one of its ST conditions; ``used`` the signals they read."""

    def __init__(self, skill: str, decl, signal, start: tuple[Key, ...], subject: ModelReference):
        self.skill, self.decl, self.signal, self.start, self.subject = skill, decl, signal, start, subject
        self.used: dict[str, Signal] = {}

    def _signal(self, node) -> Signal | None:
        if node[0] != "name":
            return None
        found = self.signal(node[1])
        if found is not None:
            self.used[found.name] = found
        return found

    def _parameter(self, name: str) -> ModelReference:
        if name not in self.decl.parameters:
            raise NotTerms(f"{self.skill}: {name} is neither a signal of its equipment nor a parameter")
        return ModelReference(key=(*self.start, Key(type_="Property", value=name)))

    def _operand(self, node, signal: Signal):
        """The other side of a relation: a Value, a parameter, or a formula over parameters (in the signal's unit)."""
        from aas_model.submodel_templates.execution import FormulaOperand, TermValue

        if node[0] == "bool":
            return TermValue(value="true" if node[1] else "false", value_type="xs:boolean")
        if node[0] == "number" or (node[0] == "neg" and node[1][0] == "number"):
            value = node[1] if node[0] == "number" else -node[1][1]
            return TermValue(value=repr(float(value)), value_type="xs:double") if signal.type == "LREAL" else \
                TermValue(value=str(int(value)), value_type="xs:int")
        if node[0] == "name":
            return self._parameter(node[1])
        if any(self.signal(n) is not None for n in names(node)):
            raise NotTerms(f"{self.skill}: a comparison has a signal on one side only")
        used = sorted(names(node))
        return FormulaOperand.of(formula_text(node), **{n: self._parameter(n) for n in used}).typed(unit=signal.unit)

    def _relation(self, op: str, signal: Signal, operand, about: str):
        from aas_model.submodel_templates.execution import condition

        return condition(signal.meaning, self.subject, op, operand, description=about)

    def _compare(self, op: str, left, right, text: str):
        signal = self._signal(left)
        if signal is None and (signal := self._signal(right)) is not None:
            op, left, right = FLIPPED[op], right, left
        if signal is not None:
            return [self._relation(op, signal, self._operand(right, signal), text)]
        # The signal within a tolerance of a target: ABS(signal - target) < tolerance.
        if left[0] == "abs" and op in ("lt", "leq") and left[1][0] == "-":
            inner, tolerance = left[1], right
            signal, target = self._signal(inner[1]), inner[2]
            if signal is None:
                signal, target = self._signal(inner[2]), inner[1]
            if signal is not None:
                low, high = ("-", target, tolerance), ("+", target, tolerance)
                return [self._relation("gt" if op == "lt" else "geq", signal, self._operand(low, signal), f"Not short of {formula_text(target)}"),
                        self._relation(op, signal, self._operand(high, signal), f"Not past {formula_text(target)}")]
        raise NotTerms(f"{self.skill}: {text!r} compares no signal of its equipment with a value")

    def _terms(self, node, text: str) -> list:
        from aas_model.submodel_templates.execution import Not, Or, TermValue

        kind = node[0]
        if kind == "and":
            return [t for part in node[1:] for t in self._terms(part, text)]
        if kind == "or":
            return [Or(term=numbered([self._one(part, text) for part in node[1:]]))]
        if kind == "not":
            inner = node[1]
            if (signal := self._signal(inner)) is not None and signal.type == "BOOL":
                return [self._relation("eq", signal, TermValue(value="false", value_type="xs:boolean"), f"Not {words(signal.name)}")]
            return [Not(term=numbered([self._one(inner, text)]))]
        if kind == "compare":
            return self._compare(node[1], node[2], node[3], text)
        if (signal := self._signal(node)) is not None and signal.type == "BOOL":
            return [self._relation("eq", signal, TermValue(value="true", value_type="xs:boolean"), words(signal.name).capitalize())]
        if node == ("bool", True):
            return []
        raise NotTerms(f"{self.skill}: {text!r} is no condition on a signal of its equipment")

    def _one(self, node, text: str):
        from aas_model.submodel_templates.execution import And

        found = self._terms(node, text)
        return found[0] if len(found) == 1 else And(term=numbered(found))

    def terms(self, text: str | None) -> dict:
        """The terms of the ST condition ``text`` as a section holds them (Term_00, ...); empty for none or TRUE."""
        if text is None or text.strip().upper() == "TRUE":
            return {}
        return numbered(self._terms(parse(text), text))


def numbered(terms: list) -> dict:
    return {f"Term_{i:02d}": t for i, t in enumerate(terms)}


def words(name: str) -> str:
    """``AtHome`` as ``at home``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).lower()


def skill_conditions(spec, name: str, decl, aas: str, lab: str, own) -> tuple[object | None, dict[str, Signal]]:
    """The Conditions of the primitive ``name`` in the AAS ``aas`` (its id; None if it states none) and the signals they read.
    ``own(item, signal)`` is the concept of a signal's data point."""
    from aas_model.submodel_templates.execution import ExecutionSubject, InvariantTerms, PostTerms, PreTerms, Subjects
    from aas_model.submodel_templates.skills import SkillConditions, skill_subject

    from .profile import SKILLS

    start = (Key(type_="Submodel", value=SKILLS), Key(type_=SMC, value=name), Key(type_=SMC, value="Start"),
             Key(type_="Operation", value="Start"))
    made = Conditions(name, decl, lambda s: signal_of(spec, decl.equipment, s, lab, own(decl.equipment, s)), start,
                      skill_subject(SKILLS, name))
    pre, invariant, post = (made.terms(getattr(decl, k)) for k in ("precondition", "invariant", "postcondition"))
    if not (pre or invariant or post):
        return None, {}
    item = words(decl.equipment or "module")
    return SkillConditions(
        # The base class with its value stated, as a capability's own subject (a profile keeps only what differs from the class).
        Subjects=Subjects(value=[ExecutionSubject(description="The resource whose skill it is.", display_name={"en": f"This {item}"},
                                                  value=ModelReference(key=(Key(type_="AssetAdministrationShell", value=aas),)))]),
        Pre=PreTerms(term=pre) if pre else None, Invariant=InvariantTerms(term=invariant) if invariant else None,
        Post=PostTerms(term=post) if post else None), made.used
