"""A module's planning domain from its AAS alone (ARSO 0.11; docs/skill-planning.md, sections 2 to 4; docs/execution-model.md).

- The Capability Descriptions: each component's, in its own AAS, holds in a set named after it the
  component's capabilities, the actions; the module's OfferedCapabilities hold the tasks. A
  capability is realized by the skill its CapabilityRealizedBy names. (A module's AAS written before
  the components had their own holds their sets itself; those are read as well.)
- A capability's properties: one with a Range is a parameter (its default the realizing skill's);
  one with a value is a named value.
- What a capability needs and changes is read from the execution model: its Subjects, ConditionSet, EffectSet and Duration, as
  ``modplan.execution`` reads them. A state variable (``Var``) is a property (a meaning) of a subject, the AAS of a fixed subject
  or the product's unit; the constraints of a ConstraintSet are for matching only (``modreg.match``) and are not read here.
- The results a task can give: the vocabulary's properties of its class that say when they are
  known (a fill weight: once the container is weighed).
- The rest state: what the module's Reset procedure leaves (``Domain.after`` its steps).
- Time (vocabulary 0.10): a property whose meaning is the rate of another (a Speed, a FlowRate) makes
  the capability change the state of that meaning at that rate (the Rate of an End effect); a Duration, an explicit time, wins over
  the time the rates imply (specification 5.7).
"""
from __future__ import annotations

import re

from aas_model.types import TYPES, type_id


def _product_types() -> frozenset:
    """The Type AASs a unit may stand for (draft 10): the Product type and every type below it."""
    def root(name):
        while TYPES[name].parent:
            name = TYPES[name].parent
        return name
    return frozenset(type_id(name) for name in TYPES if root(name) == "Product")


PRODUCT_TYPES = _product_types()
from modsync.aasjson import at, children, submodel
from modsync.described import described

from . import execution as model
from .domain import PRODUCT, Capability, Constraint, Domain, Parameter, Var
from .expression import NAME, Expression, formula
from .vocabulary import Vocabulary, local

OFFERED_SET = "OfferedCapabilities"
# What a capability says of the module as a whole that is the line's to plan, not the module's: whom it serves (its occupation,
# Occupying), how much is left of what it is loaded with (D84), how full its nest is (D92), and what is in the unit already and whether that closes it, which its
# product's steps say (D91).
OF_THE_LINE = frozenset({"OccupiedBy", "MaterialAmount", "PlacesTaken", "Incorporated", "Closed"})
RESET = "Resetting"


def _meaning(element: dict) -> str | None:
    ids = element.get("supplementalSemanticIds") or []
    return local(ids[0]["keys"][0]["value"]) if ids else None


def _value(element: dict):
    text, kind = element.get("value"), element.get("valueType")
    if text is None:
        return None
    if kind == "xs:boolean":
        return str(text).lower() == "true"
    return float(text) if kind in ("xs:double", "xs:float", "xs:decimal") else text


def _head(container: dict, component: str | None, spec) -> tuple[Capability, dict[str, str]] | None:
    """What a container says of a capability beside its conditions and effects: its name, class and skill, its parameters (a Range:
    the realizing skill's default is the parameter's) and named values; also the meaning of each property of its PropertySet."""
    element = at(container, "Capability")
    if element is None:
        return None
    relations = at(container, "CapabilityRelations")
    realized = [r for r in children(relations) if r.get("modelType") == "RelationshipElement" and r.get("second")]
    skill = realized[0]["second"]["keys"][-1]["value"] if realized else None
    cap = Capability(name=container["idShort"], meaning=_meaning(element) or container["idShort"], skill=skill, component=component)
    decl = spec.skills.get(skill) or spec.composites.get(skill)
    meanings: dict[str, str] = {}
    for prop in children(at(container, "PropertySet")):
        value = at(prop, "Value")
        if value is None:
            continue
        name, meant = prop["idShort"], _meaning(value) or prop["idShort"]
        meanings[name] = meant
        if value.get("modelType") == "Range":
            given = decl.parameters.get(name) if decl is not None else None
            cap.parameters[name] = Parameter(_number(value.get("min")), _number(value.get("max")),
                                             given.default if given is not None else None)
        elif value.get("value") is not None:
            cap.values[name] = _value(value)
    return cap, meanings


def _number(text) -> float | None:
    return None if text is None else float(text)


class Unsupported(ValueError):
    """The execution model says something a module's planning domain cannot hold (docs/execution-model.md, section 12: what modplan
    supports); the capability is refused by name, with the feature."""


CONDITIONS = {"eq": "=", "neq": "!=", "lt": "<", "leq": "<=", "gt": ">", "geq": ">="}   # the names of relation1's symbols


def read(module: dict, components: list[dict], vocabulary: Vocabulary | None = None) -> Domain:
    """The planning domain of the module ``module`` (its AAS, as JSON) with its ``components``, from what the execution model says of
    each capability (the reading of ``modplan.execution``).

    A state variable (``Var``) is a property (its meaning) of a subject: the name of the AAS of a fixed subject, or ``PRODUCT`` for
    the products' unit. A capability's ``variables`` name the states its formulas read (the alias of an Argument) and its constraints are
    about (the meaning). Unsupported: ValueError naming the feature."""
    voc = vocabulary or Vocabulary()
    spec = described(module, components)
    shell = module["assetAdministrationShells"][0]
    merged = {key: [item for env in (module, *components) for item in env.get(key, [])]
              for key in ("assetAdministrationShells", "submodels")}
    reading = model.read(merged)
    names = {a["id"]: a["idShort"] for a in merged["assetAdministrationShells"]}
    _refuse_world(reading, {env["assetAdministrationShells"][0]["id"] for env in (module, *components)}, names)
    derived = {(k.subject, k.property) for k in reading.knowledge if k.derivation is not None}
    caps = {}
    for env in (module, *components):
        aas = env["assetAdministrationShells"][0]["id"]
        description = submodel(env, "CapabilityDescription")
        for capability_set in children(description):
            if capability_set["idShort"] == "ModuleControl":
                continue                 # Occupying and Releasing: whom the module serves is the line's to plan, not the module's
            component = None if capability_set["idShort"] == OFFERED_SET else capability_set["idShort"]
            for container in children(capability_set):
                path = f"{description['idShort']}/{capability_set['idShort']}/{container['idShort']}"
                cap = _capability(container, component, spec, voc, _found(reading, path, aas), names, derived)
                if cap is not None:
                    if cap.name in caps:         # another component's of the same name (an axis and an arm, both Positioning)
                        cap.name = f"{component}{cap.name}"
                    caps[cap.name] = cap
    domain = Domain(shell["idShort"], caps)
    reset = spec.procedures.get(RESET, [])
    domain.rest = domain.after([(step.skill, {k: v for k, v in step.bind.items() if not isinstance(v, str)}) for step in reset])
    return domain


def _found(reading: model.Reading, path: str, aas: str):
    return next((c for c in reading.capabilities if c.path == path and c.aas == aas), None)


def _refuse_world(reading: model.Reading, aases: set[str], names: dict[str, str]) -> None:
    """What the execution model says of the world or of a batch that modplan cannot plan with (spec 12: it plans a module's
    skills for time, with no goal of its own): the Processes and Events of the module's or its components' Knowledge, and a
    Goal's Constraints, Preferences and Metric, are refused by name."""
    for dynamics in reading.dynamics:
        if dynamics.aas in aases:
            feature = "processes" if dynamics.kind == "process" else "events"
            raise Unsupported(f"{names.get(dynamics.aas, dynamics.aas)}: modplan does not plan with {feature} ({dynamics.path})")
    for goal in reading.goals:
        if goal.aas in aases:
            for feature, stated in (("trajectory constraints", goal.constraints), ("preferences", goal.preferences),
                                    ("a metric", goal.metric)):
                if stated:
                    raise Unsupported(f"{names.get(goal.aas, goal.aas)}: modplan does not plan with {feature} (a goal of "
                                      f"{goal.path}: it plans a module's skill and has no batch goal)")


def _capability(container: dict, component: str | None, spec, voc: Vocabulary, found, names: dict[str, str],
                derived: set | None = None) -> Capability | None:
    head = _head(container, component, spec)
    if head is None:
        return None
    cap, meanings = head
    if found is not None:
        _Terms(cap, found, names, meanings, voc, derived or set()).read()
        meant = {s.prop for s in voc.constraints(cap.meaning) if s.kind == "Post"}
        if component is not None and meant:                 # a class that says what it is for
            cap.aside = frozenset(c.var for c in cap.post if c.var.meaning not in meant)
    if component is None:
        for result in voc.results(cap.meaning):
            cap.results[result] = [Constraint(s.prop, Var(PRODUCT if voc.product(s.prop) else "module", s.prop), s.expression)
                                   for s in voc.needs(result)]
    return cap


class _Terms:
    """The conditions, effects and duration of one capability, read into the constraints of its domain."""

    def __init__(self, cap: Capability, found, names: dict[str, str], meanings: dict[str, str], voc: Vocabulary,
                 derived: set = frozenset()):
        self.cap, self.found, self.meanings, self.voc, self.names = cap, found, meanings, voc, names
        self.derived = derived                                    # (subject identity or None, property) of variables with a Derivation
        self.properties = f"{found.path}/PropertySet/"
        self.subjects = [self.subject(s) for s in found.subjects]
        self.rated: list[tuple[Constraint, str]] = []              # what an End effect's Rate says: the Post and the rate's name

    def refuse(self, feature: str, where: str = "") -> Unsupported:
        return Unsupported(f"{self.cap.name}: modplan does not plan with {feature}{' (' + where + ')' if where else ''}")

    def subject(self, subject) -> str | None:
        """The subject of a variable: the AAS of a fixed subject (by idShort), PRODUCT for the unit; None for what modplan has no
        variables of."""
        if isinstance(subject, model.FixedSubject):
            return self.names.get(subject.target, subject.target)
        if isinstance(subject, model.RuntimeSubject) and subject.stands_for in PRODUCT_TYPES:
            return PRODUCT
        return None

    def carrier(self, reference) -> bool:
        """Whether a subject is a carrier modplan has no variables of (the shuttle holding the unit)."""
        stated = self.found.subjects[reference.index] if reference.index < len(self.found.subjects) else None
        return isinstance(stated, model.RuntimeSubject) and self.subjects[reference.index] is None

    def var(self, reference, meant: str, where: str) -> Var:
        if not isinstance(reference, model.SubjectRef):
            raise self.refuse("a quantifier's variable", where)
        subject = self.subjects[reference.index] if reference.index < len(self.subjects) else None
        stated = self.found.subjects[reference.index] if reference.index < len(self.subjects) else None
        if (getattr(stated, "target", None), meant) in self.derived:      # a unit's (type-level) variable has no identity: None
            raise self.refuse(f"the derived variable {local(meant)} (a Derivation is not expanded)", where)
        if subject is None:
            raise self.refuse(f"the subject {self.found.subjects[reference.index].name!r}, which is not a unit of the product or an AAS", where)
        return Var(subject, local(meant))

    def read(self) -> None:
        found, cap = self.found, self.cap
        for phase, kind in (("pre", "Pre"), ("invariant", "Invariant")):
            for term in self.atoms(getattr(found, phase)):
                if not self.of_the_line(term):
                    self.condition(term, kind)
        for term in self.atoms(found.during):                    # a definition that holds while it runs: an Invariant "="
            self.effect(term, "Invariant", during=True)
        for term in self.atoms([t for t in found.end if not isinstance(t, model.OneOf)]):
            if not self.of_the_line(term):
                self.effect(term, "Post")        # an outcome (in or out of tolerance) classifies a result: the line's to plan on, not modplan's
        for term in self.atoms(found.post):
            self.post_condition(term)
        if any(not self.of_the_line(term) for term in found.start):
            raise self.refuse("a Start effect")
        if found.duration is not None:
            cap.after, cap.stated = self.expression("=", found.duration, "Duration"), True      # an explicit Duration wins (spec 5.7)
        if found.cost is not None:                               # kept, not planned with; one that modplan cannot express is dropped
            try:
                cap.cost = self.expression("=", found.cost, "Cost")
            except Unsupported:
                cap.cost = None
        # A property that is the rate of what a Post changes: the change goes at that rate (0.10), as the End effect's Rate says.
        for c, rate in self.rated:
            cap.rates[c.var] = rate

    def of_the_line(self, term) -> bool:
        """What the line plans, not the module: ``OF_THE_LINE``, and what holds the unit (a shuttle, D40; a nest) and where that is."""
        return isinstance(term, (model.Condition, model.Effect)) and (
            isinstance(term.operand, model.SubjectRef) and self.carrier(term.operand)
            or isinstance(term.fluent.subject, model.SubjectRef) and self.carrier(term.fluent.subject)
            or local(term.property) in OF_THE_LINE)

    def atoms(self, terms):
        """The atoms of a phase: a conjunction is its terms; the negation of a boolean `eq` is an atom too (not known to be that value)."""
        for term in terms:
            if isinstance(term, model.And):
                yield from self.atoms(term.terms)
            elif isinstance(term, (model.Condition, model.Effect)) or (
                    isinstance(term, model.Not) and isinstance(term.term, model.Condition) and term.term.op == "eq"
                    and isinstance(term.term.operand, model.Literal) and term.term.operand.type == "boolean"):
                yield term
            else:
                raise self.refuse({model.Or: "a disjunction", model.Not: "a negation", model.Exists: "a quantifier",
                                   model.ForAll: "a quantifier", model.When: "a conditional effect",
                                   model.OneOf: "a non-deterministic outcome"}[type(term)], term.path)

    def state(self, alias: str, var: Var) -> str:
        """The name of a state in this capability's formulas: the alias, unless that is taken by another."""
        taken = lambda n: n in self.cap.variables and self.cap.variables[n] != var or n in self.meanings    # noqa: E731
        name, n = alias, 2
        while taken(name):
            name, n = f"{alias}_{n}", n + 1
        self.cap.variables[name] = var
        return name

    def element(self, operand, where: str) -> str:
        """The name of a property of the capability or of a parameter of the realizing skill that an operand refers to."""
        if isinstance(operand, model.Parameter):
            # An input of the Operation is named by what the SkillInvocation sends it (D40): a requirement by its meaning (FillVolume), a
            # property of the capability by its name; else by the variable.
            required = self.required(operand)
            if required is not None:
                return required
            call = self.found.call
            sent = next((i.operand for i in (call.inputs if call else ()) if i.target == f"{operand.operation}/{operand.variable}"), None)
            if not operand.output and isinstance(sent, model.Element):
                try:
                    return self.element(sent, where)
                except Unsupported:
                    pass
            return operand.variable
        if isinstance(operand, model.Element):
            parts = operand.path.split("/")
            if operand.path.startswith(self.properties) and len(parts) == len(self.properties.split("/")) + 1 and parts[-1] == "Value":
                return parts[-2]
        raise self.refuse("an operand that is not a property of the capability or a parameter of its skill", where)

    def required(self, operand) -> str | None:
        """The meaning of the requirement the SkillInvocation sends an input of the Operation (FillVolume), if it sends one."""
        call = self.found.call
        if not isinstance(operand, model.Parameter) or operand.output or call is None:
            return None
        sent = next((i.operand for i in call.inputs if i.target == f"{operand.operation}/{operand.variable}"), None)
        if isinstance(sent, model.SubjectRef) and sent.index < len(self.found.subjects) \
                and isinstance(self.found.subjects[sent.index], model.RequirementSubject):
            return local(self.found.subjects[sent.index].meaning)
        return None

    def expression(self, op: str, operand, where: str) -> Expression:
        """The expression of an operator and an operand."""
        if isinstance(operand, model.Literal):
            if operand.type not in ("number", "boolean"):
                raise self.refuse(f"a {operand.type} operand", where)
            return Expression(op, float(operand.value) if operand.type == "number" else operand.value)
        if isinstance(operand, model.FormulaOperand):
            return Expression(op, self.formula(operand, where))
        if isinstance(operand, model.Fluent):         # the state of another property or subject, in the state the term is evaluated in
            return Expression(op, self.state(local(operand.property), self.var(operand.subject, operand.property, operand.path)))
        return Expression(op, self.element(operand, where))

    def formula(self, operand: model.FormulaOperand, where: str):
        """A formula over its Arguments (the indexes ``$i`` of its text): each is a property, a parameter, or the state of a subject, and
        is named in the domain's formula by that (a state by its Argument's display name where that is a name, else its meaning); a
        formula of one name (or a number) is that name (or number), as the vocabulary's expressions say it."""
        if operand.ast is None:
            raise self.refuse("a formula that does not parse", where)
        renamed = {}
        for i, argument in enumerate(operand.arguments):
            if isinstance(argument, model.State):
                given = operand.names[i] if i < len(operand.names) else None
                label = given if given and NAME.fullmatch(given) else local(argument.property)
                renamed[i] = self.state(label, self.var(argument.subject, argument.property, f"{where}/Arguments/{i}"))
            elif argument is None:
                raise self.refuse("an argument that does not resolve", f"{where}/Arguments/{i}")
            else:
                renamed[i] = self.element(argument, f"{where}/Arguments/{i}")
        parsed = formula(re.sub(r"\$(\d+)", lambda m: renamed[int(m.group(1))], operand.text))
        if isinstance(parsed.tree, (str, float)):
            return parsed.tree
        return parsed

    def condition(self, term: model.Condition | model.Not, kind: str) -> None:
        if isinstance(term, model.Not):                      # Not(Equals(Fluent, v)): not known to be v (5.6)
            inner = term.term
            self.add(kind, self.var(inner.subject, inner.property, inner.path), Expression("!=", inner.operand.value))
            return
        var = self.var(term.subject, term.property, term.path)
        if term.op == "unchanged":
            e = Expression("unchanged")
        elif term.op in CONDITIONS:
            e = self.expression(CONDITIONS[term.op], term.operand, term.path)
        else:
            raise self.refuse(f"the operator {term.op}", term.path)
        self.add(kind, var, e)

    def post_condition(self, term: model.Condition | model.Not) -> None:
        """A Post condition (checked, not caused: spec 5.6). A Post was once both what a capability does and what it has to
        reach, and the planner's goals are its ``=`` Posts (``plan.goals``): a Post condition ``= v`` is read as such a goal, planned
        for and not checked afterwards; one that an End effect of the capability already establishes (the same state, the same
        value) is that effect's check and adds nothing. Another operator has no goal in modplan: refused."""
        if isinstance(term, model.Not):
            raise self.refuse("the Post condition not (a Post is a goal, an equality)", term.path)
        if term.op != "eq":
            raise self.refuse(f"the Post condition {term.op} (a Post is a goal, an equality)", term.path)
        var = self.var(term.subject, term.property, term.path)
        e = self.expression("=", term.operand, term.path)
        if not any(c.var == var and c.expression == e for c in self.cap.post):
            self.add("Post", var, e)

    def effect(self, term: model.Effect, kind: str, during: bool = False) -> None:
        if term.operand is None and term.op != "measured" and self.cap.component is None:
            # What the module's skill was sent (D40), where that skill is no longer in its AAS (taken out, to be planned again): the
            # vocabulary's Post says what the capability reaches (its results).
            return
        var = self.var(term.subject, term.property, term.path)
        if term.op == "assign" and isinstance(term.operand, model.Parameter) and term.operand.output and not during:
            self.add(kind, var, Expression("measured"))     # D40: what the call answered, known once it has run
        elif term.op == "assign":
            e = self.expression("=", term.operand, term.path)
            # The property ends at the value the capability was given, unless the SkillInvocation sends it what the product requires: then
            # it ends at that requirement (= FillVolume), as the vocabulary's Post says.
            given = isinstance(term.operand, model.Parameter) and term.operand.operation == f"Skills/{self.cap.skill}/Start/Start" \
                and self.required(term.operand) is None
            if given and not during:
                e = Expression("given")
            self.add(kind, var, e, prop=term.operand.variable if given and not during else None)
        elif term.op == "increase" and not during:
            self.add(kind, var, self.expression("+=", term.operand, term.path))
        elif term.op == "measured" and not during:
            self.add(kind, var, Expression("measured"))
        else:
            raise self.refuse(f"the effect {term.op}", term.path)
        if term.rate is not None and kind == "Post":
            self.rated.append((self.cap.post[-1], self.element(term.rate, f"{term.path}/Rate")))

    def add(self, kind: str, var: Var, e: Expression, prop: str | None = None) -> None:
        """A constraint about ``var``, named for what it is about: the parameter it is given, else the state's meaning."""
        name = prop or self.state(var.meaning, var)
        self.cap.variables.setdefault(name, var)
        {"Pre": self.cap.pre, "Post": self.cap.post, "Invariant": self.cap.invariant}[kind].append(Constraint(name, var, e))

