"""The reader of the execution model: an AAS environment (the JSON a server or a file gives, several AASs and submodels) into
the capabilities, goals and knowledge of ``docs/execution-model.md``, as the typed reading of ``model``.

What an element is, is its semanticId (section 2): a capability is a container whose CapabilityRelations hold Subjects,
a ConditionSet or an EffectSet, a goal is the submodel with the Goal's semanticId, a declaration an SMC with the
Knowledge's; nothing is found by idShort but the names of a formula's Arguments. References are resolved inside the
environment: a subject by its index, a quantifier's variable by containment, an Operation's variable by passing through
the Operation, a constant by its idShort path, an element's identity as ``<submodel id>#<idShortPath>``.

The reader is lenient: it never raises on a broken model. Where it cannot read something it records a finding with the code
of section 11 (the structure, reference and formula codes are the reader's, the others the validator's) and goes on,
leaving out what it could not read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from aas_model import constants as c
from modplan import grammar as formulas
from aas_model.submodel_templates import execution as _templates
from modplan.execution.model import (
    And, Capability, CapabilityProperty, Condition, Constraint, Derivation, Dynamics, Effect, Element, Exists, FixedSubject,
    Finding, Fluent, ForAll, FormulaOperand, Goal, Knowledge, Literal, Metric, MetricValue, ModelReference, Not, OneOf, Operand, Or,
    Outcome, Parameter, Preference, Reading, RequirementSubject, RuntimeSubject, State, SubjectRef, Call, CallInput, Variable,
    VariableRef, Violations, When, element_identity,
)
from modplan.execution.vocabulary import Vocabulary

_IDTA = "https://admin-shell.io/idta"
CAPABILITY = f"{_IDTA}/CapabilityDescription/Capability/1/0"
CAPABILITY_RELATIONS = f"{_IDTA}/CapabilityDescription/CapabilityRelations/1/0"
PROPERTY_SET = f"{_IDTA}/CapabilityDescription/PropertySet/1/0"
PROPERTY_CONTAINER = f"{_IDTA}/CapabilityDescription/PropertyContainer/1/0"
REALIZED_BY = f"{_IDTA}/CapabilityDescription/CapabilityRealizedBy/1/0"
PROPERTY_REALIZED_BY = f"{_IDTA}/CapabilityDescription/PropertyRealizedBy/1/0"
GENERALIZED_BY_SET = f"{_IDTA}/CapabilityDescription/GeneralizedBySet/1/0"
GENERALIZED_BY = f"{_IDTA}/CapabilityDescription/CapabilityGeneralizedBy/1/0"
# The elements of an AIMC mapping that sink into the model: an action's Sinks, and a response's.
SINKS = {f"{_IDTA}/AssetInterfacesMappingConfiguration/2/0/MappingConfiguration/Sink/Sink",
         c.AIMC_RESPONSE_SINK_REFERENCE}

TERM_KINDS = {
    c.EXECUTION_FLUENT: "fluent", c.EXECUTION_RELATION: "condition", c.EXECUTION_EFFECT: "effect", c.EXECUTION_AND: "and", c.EXECUTION_OR: "or",
    c.EXECUTION_NOT: "not", c.EXECUTION_EXISTS: "exists", c.EXECUTION_FOR_ALL: "forall", c.EXECUTION_WHEN: "when",
    c.EXECUTION_ONE_OF: "oneof",
}
CONDITION_ONLY = {"fluent", "condition", "or", "not", "exists"}
EFFECT_ONLY = {"effect", "when", "oneof"}
# Draft 6: a relation's or effect's operator is its supplemental semanticId, a symbol's IRI; the reading's "op" is its name in its
# dictionary (section 15), the same names as aas-model's.
CONDITION_OPERATORS = {iri: name for name, iri in _templates.CONDITION_OPERATORS.items()}
EFFECT_OPERATORS = {iri: name for name, iri in _templates.EFFECT_OPERATORS.items()}
NO_OPERAND = {"unchanged", "measured", "clear"}
NUMERIC_OPERATORS = {"lt", "leq", "gt", "geq", "increase", "decrease"}
SET_OPERATORS = {"in", "notin", "add", "remove"}
# The symbol a connective carries as a supplemental semanticId (5.2), by its kind; a goal's constraints carry theirs (8.1).
CONNECTIVE_SYMBOLS = {
    "and": c.OM_AND, "or": c.OM_OR, "not": c.OM_NOT, "exists": c.OM_EXISTS, "forall": c.OM_FORALL, "when": c.EXEC_WHEN,
    "oneof": c.EXEC_ONE_OF}
CONSTRAINT_SYMBOLS = {
    "always": c.EXEC_ALWAYS, "sometime": c.EXEC_SOMETIME, "atMostOnce": c.EXEC_AT_MOST_ONCE,
    "sometimeBefore": c.EXEC_SOMETIME_BEFORE, "sometimeAfter": c.EXEC_SOMETIME_AFTER, "within": c.EXEC_WITHIN}
SYMBOL_PREFIXES = (c.OPENMATH, c.CD_BASE + "/")
NUMBER_TYPES = {f"xs:{name}" for name in (
    "double", "float", "decimal", "integer", "int", "long", "short", "byte", "nonNegativeInteger", "positiveInteger",
    "negativeInteger", "nonPositiveInteger", "unsignedLong", "unsignedInt", "unsignedShort", "unsignedByte")}
CONDITION_PHASES = ((c.EXECUTION_PRE, "pre"), (c.EXECUTION_INVARIANT, "invariant"), (c.EXECUTION_POST, "post"))
EFFECT_PHASES = ((c.EXECUTION_START, "start"), (c.EXECUTION_DURING, "during"), (c.EXECUTION_END, "end"))
# Draft 2: the kinds of a goal's trajectory constraints (8.1), and where a Rate may stand: End effects, a Process's, and an
# Event's (where it is the validator's `dynamics.event-rate`).
CONSTRAINT_KINDS = {
    c.GOAL_CONSTRAINT_ALWAYS: "always", c.GOAL_CONSTRAINT_SOMETIME: "sometime", c.GOAL_CONSTRAINT_AT_MOST_ONCE: "atMostOnce",
    c.GOAL_CONSTRAINT_SOMETIME_BEFORE: "sometimeBefore", c.GOAL_CONSTRAINT_SOMETIME_AFTER: "sometimeAfter",
    c.GOAL_CONSTRAINT_WITHIN: "within",
}
METRIC_VALUES = {c.METRIC_TOTAL_TIME: "total-time", c.METRIC_TOTAL_COST: "total-cost"}
RATE_PHASES = ("end", "process", "event")


def read(environment: dict, vocabulary: Optional[Vocabulary] = None) -> Reading:
    """The capabilities, goals and knowledge of an AAS environment (the JSON of ``assetAdministrationShells`` and
    ``submodels``), with the findings of the reader's rules. ``vocabulary`` is the lab's (read from the ontologies beside
    this repository if not given)."""
    return _Reader(environment, Vocabulary.default() if vocabulary is None else vocabulary).read()


# ── Elements of the AAS JSON ─────────────────────────────────────────────────

def _sid(element: dict) -> Optional[str]:
    keys = (element.get("semanticId") or {}).get("keys")
    return keys[0]["value"] if keys else None


def _symbols(element: dict) -> list[str]:
    """The supplemental semanticIds of an element that are symbols (a connective's, a constraint's): they begin with a CDBase."""
    return [s for s in _supplemental(element) if s.startswith(SYMBOL_PREFIXES)]


def _meanings(element: dict) -> list[str]:
    """The supplemental semanticIds that are no symbols: the meaning of a OneOf."""
    return [s for s in _supplemental(element) if not s.startswith(SYMBOL_PREFIXES)]


def _supplemental(element: dict) -> list[str]:
    return [r["keys"][0]["value"] for r in element.get("supplementalSemanticIds") or () if r.get("keys")]


def _children(element: dict) -> list[dict]:
    value = element.get("value")
    return value if element.get("modelType") in ("SubmodelElementCollection", "SubmodelElementList") \
        and isinstance(value, list) else []


def _named(element: dict, index: int) -> str:
    return element.get("idShort") or str(index)


def _data(entry: dict) -> Optional[dict]:
    """The value of a PropertyContainer: its data element with a meaning."""
    return next((v for v in _children(entry) if _supplemental(v) and _sid(v) != c.EXECUTION_PROPERTY_CALCULATED_BY), None)


def _find(element: dict, semantic_id: str) -> Optional[dict]:
    return next((child for child in _children(element) if _sid(child) == semantic_id), None)


def _top(submodel: dict) -> dict:
    """A submodel as the collection of its elements, for the lookups elements have."""
    return {"modelType": "SubmodelElementCollection", "value": submodel.get("submodelElements") or []}


def _float(element: Optional[dict]) -> Optional[float]:
    """The number a Property holds, None where there is none."""
    try:
        return None if element is None or element.get("value") is None else float(element["value"])
    except (TypeError, ValueError):
        return None


def _english(element: dict) -> Optional[str]:
    for text in element.get("displayName") or ():
        if str(text.get("language", "")).lower().split("-")[0] == "en" and str(text.get("text", "")).strip():
            return text["text"]
    return None


def _reference_value(element: dict) -> Optional[dict]:
    value = element.get("value")
    return value if isinstance(value, dict) and value.get("keys") else None


# ── Resolving references ─────────────────────────────────────────────────────

@dataclass
class _Target:
    """What a ModelReference resolves to: an AAS, a submodel, or an element (``path`` is its idShorts from the submodel's,
    a list item's index where it has no idShort; ``nodes`` the elements down to it)."""
    kind: str
    aas: Optional[str] = None
    submodel: Optional[dict] = None
    path: tuple[str, ...] = ()
    nodes: tuple[dict, ...] = ()
    operation_at: Optional[int] = None                      # where in ``path`` the Operation passed through is

    @property
    def text(self) -> str:
        return "/".join(self.path)


@dataclass
class _Context:
    """Where terms are read: the submodel, the AAS, the subjects, the quantifier variables of the capability or goal."""
    submodel: str
    aas: str
    subjects: str = ""
    subject_count: int = 0
    variables: frozenset = frozenset()                      # the paths of every quantifier variable here
    scope: dict = field(default_factory=dict)               # the paths of those that enclose, with their numbers
    declared: int = 0


class _Reader:
    def __init__(self, environment: dict, vocabulary: Vocabulary):
        self.vocabulary = vocabulary
        self.aases = {a["id"]: a for a in environment.get("assetAdministrationShells") or ()}
        self.submodels = {s["id"]: s for s in environment.get("submodels") or ()}
        self.owners: dict[str, list[str]] = {}
        for aas in self.aases.values():
            for reference in aas.get("submodels") or ():
                if reference.get("keys"):
                    self.owners.setdefault(reference["keys"][-1]["value"], []).append(aas["id"])
        self.findings: list[Finding] = []
        self.dynamics: list[Dynamics] = []
        self.mappings: dict[tuple[str, str, str], int] = {}

    def read(self) -> Reading:
        capabilities, goals, knowledge = [], [], []
        for submodel in self.submodels.values():
            self._sinks(submodel)
        for submodel in self.submodels.values():
            path = submodel.get("idShort", "")
            for i, element in enumerate(submodel.get("submodelElements") or ()):
                self._scan(submodel, element, f"{path}/{_named(element, i)}", capabilities, knowledge)
            if _sid(submodel) == c.SM_GOAL:
                goals.append(self._goal(submodel))
        findings = sorted(set(self.findings), key=lambda f: (f.path, f.code))
        return Reading(tuple(capabilities), tuple(goals), tuple(knowledge), tuple(findings), tuple(self.dynamics))

    def report(self, code: str, path: str) -> None:
        self.findings.append(Finding(code, path))

    def owner(self, submodel: str) -> str:
        return (self.owners.get(submodel) or [""])[0]

    def occupiable(self) -> frozenset:
        """The AASs that offer Occupying: the resources one occupies (section 17.4). A component the module drives offers none, so
        its capabilities have no implied occupancy: occupying the module covers it."""
        if getattr(self, "_occupiable", None) is None:
            def offers(node) -> bool:
                return any((child.get("modelType") == "Capability" and OCCUPYING in _supplemental(child)) or offers(child)
                           for child in _children(node))
            self._occupiable = frozenset(self.owner(i) for i, s in self.submodels.items()
                                         if offers({"modelType": "SubmodelElementCollection", "value": s.get("submodelElements") or []}))
        return self._occupiable

    # ── references ───────────────────────────────────────────────────────────

    def resolve(self, reference: Optional[dict]) -> Optional[_Target]:
        keys = (reference or {}).get("keys") or []
        if not keys or reference.get("type") != "ModelReference":
            return None
        aas, at = None, 0
        if keys[0]["type"] == "AssetAdministrationShell":
            if keys[0]["value"] not in self.aases:
                return None
            aas, at = keys[0]["value"], 1
            if len(keys) == 1:
                return _Target("aas", aas)
        submodel = self.submodels.get(keys[at]["value"]) if keys[at]["type"] == "Submodel" else None
        if submodel is None:
            return None
        node, nodes, path, operation = submodel, [submodel], [submodel.get("idShort", "")], None
        for key in keys[at + 1:]:
            child, name = self._step(node, key["value"])
            if child is None:
                return None
            if child.get("modelType") == "Operation":
                operation = len(path)
            node = child
            nodes.append(child)
            path.append(name)
        return _Target("element" if len(keys) > at + 1 else "submodel", aas or self.owner(submodel["id"]), submodel,
                       tuple(path), tuple(nodes), operation)

    @staticmethod
    def _step(node: dict, value: str) -> tuple[Optional[dict], str]:
        if "submodelElements" in node:
            children = node["submodelElements"]
        elif node.get("modelType") == "Operation":
            children = [v["value"] for kind in ("inputVariables", "outputVariables", "inoutVariables")
                        for v in node.get(kind) or () if v.get("value")]
        else:
            children = _children(node)
        if node.get("modelType") == "SubmodelElementList":
            if value.isdigit() and int(value) < len(children):
                return children[int(value)], value
            return None, value
        return next((child for child in children if child.get("idShort") == value), None), value

    def identity(self, target: _Target) -> str:
        """What the state store calls it (section 13): the AAS's id, or ``<submodel id>#<idShortPath>``."""
        if target.kind == "aas":
            return target.aas
        if target.kind == "submodel":
            return target.submodel["id"]
        return element_identity(target.submodel["id"], target.path[1:])

    @staticmethod
    def identity_of_keys(keys: list[dict]) -> str:
        """The identity a reference names, resolved or not."""
        if keys[0]["type"] == "AssetAdministrationShell":
            return keys[0]["value"]
        return element_identity(keys[0]["value"], [k["value"] for k in keys[1:]])

    def render(self, target: _Target, count: int, home: str) -> str:
        """The first ``count`` parts of the target's path: from the submodel's idShort within the AAS ``home``, else as an
        identity."""
        parts = target.path[:count]
        if home in self.owners.get(target.submodel["id"], ()):
            return "/".join(parts)
        return element_identity(target.submodel["id"], parts[1:])

    # ── the elements that are read ───────────────────────────────────────────

    def _sinks(self, submodel: dict) -> None:
        """Count, per AAS, the AIMC sinks that reference each element."""
        def walk(element: dict, path: str) -> None:
            if _sid(element) in SINKS and element.get("modelType") == "ReferenceElement":
                target = self.resolve(_reference_value(element))
                if target is None:
                    self.report("reference.unresolved", path)
                elif target.kind == "element":
                    for aas in self.owners.get(submodel["id"], ()):
                        key = (aas, target.submodel["id"], target.text)
                        self.mappings[key] = self.mappings.get(key, 0) + 1
            for i, child in enumerate(_children(element)):
                walk(child, f"{path}/{_named(child, i)}")

        for i, element in enumerate(submodel.get("submodelElements") or ()):
            walk(element, f"{submodel.get('idShort', '')}/{_named(element, i)}")

    def _scan(self, submodel: dict, element: dict, path: str, capabilities: list, knowledge: list) -> None:
        if element.get("modelType") not in ("SubmodelElementCollection", "SubmodelElementList"):
            return
        relations = _find(element, CAPABILITY_RELATIONS)
        if relations is not None and any(child.get("modelType") == "Capability" for child in _children(element)):
            if any(_find(relations, sid) for sid in (c.EXECUTION_SUBJECTS, c.EXECUTION_CONDITION_SET, c.EXECUTION_EFFECT_SET)):
                capabilities.append(self._capability(submodel, element, relations, path))
            return
        if _sid(element) == c.VARIABLES_KNOWLEDGE:
            for i, variable in enumerate(_children(element)):
                variable_path = f"{path}/{_named(variable, i)}"
                if _sid(variable) == c.STATE_VARIABLE:
                    knowledge.append(self._knowledge(submodel, variable, variable_path))
                elif _sid(variable) in (c.STATE_PROCESSES, c.STATE_EVENTS):
                    process = _sid(variable) == c.STATE_PROCESSES
                    for j, item in enumerate(_children(variable)):
                        if _sid(item) == (c.STATE_PROCESS if process else c.STATE_EVENT):
                            self.dynamics.append(self._dynamics(
                                submodel, item, f"{variable_path}/{_named(item, j)}", "process" if process else "event"))
            return
        for i, child in enumerate(_children(element)):
            self._scan(submodel, child, f"{path}/{_named(child, i)}", capabilities, knowledge)

    # ── capabilities and goals ───────────────────────────────────────────────

    def _context(self, submodel: dict, scope: dict, scope_path: str) -> _Context:
        """The context of the capability (or goal) whose elements are ``scope`` at ``scope_path``."""
        subjects = _find(scope, c.EXECUTION_SUBJECTS)
        variables: set[str] = set()

        def walk(element: dict, path: str) -> None:
            for i, child in enumerate(_children(element)):
                child_path = f"{path}/{_named(child, i)}"
                if _sid(child) == c.EXECUTION_QUANTIFIED_VARIABLE:
                    variables.add(child_path)
                walk(child, child_path)

        walk(scope, scope_path)
        return _Context(submodel["id"], self.owner(submodel["id"]),
                        f"{scope_path}/{subjects.get('idShort')}" if subjects else "",
                        len(_children(subjects)) if subjects else 0, frozenset(variables))

    def _subjects(self, scope: dict, scope_path: str) -> tuple:
        element = _find(scope, c.EXECUTION_SUBJECTS)
        if element is None:
            return ()
        found = []
        for i, item in enumerate(_children(element)):
            path = f"{scope_path}/{element.get('idShort')}/{i}"
            name = _english(item)
            if name is None:
                self.report("structure.subject-name", path)
            name = name or ""
            reference = item.get("value") if isinstance(item.get("value"), dict) else None
            keys = (reference or {}).get("keys") or []
            if not keys:
                self.report("structure.kind", path)
                found.append(RuntimeSubject(name, ""))
            elif reference.get("type") == "ModelReference":
                target = self.resolve(reference)
                if target is None:
                    self.report("reference.unresolved", path)
                found.append(FixedSubject(name, self.identity(target) if target else self.identity_of_keys(keys)))
            elif c.EXECUTION_SUBJECT_REQUIREMENT in _supplemental(item):
                found.append(RequirementSubject(name, keys[0]["value"]))
            else:
                found.append(RuntimeSubject(name, keys[0]["value"]))
        return tuple(found)

    def _capability(self, submodel: dict, container: dict, relations: dict, path: str) -> Capability:
        relations_path = f"{path}/{relations.get('idShort')}"
        context = self._context(submodel, relations, relations_path)
        subjects = self._subjects(relations, relations_path)
        phases: dict[str, tuple] = {name: () for _, name in CONDITION_PHASES + EFFECT_PHASES}
        for parent_id, table, mode in ((c.EXECUTION_CONDITION_SET, CONDITION_PHASES, "condition"),
                                       (c.EXECUTION_EFFECT_SET, EFFECT_PHASES, "effect")):
            parent = _find(relations, parent_id)
            for phase_id, name in table:
                phase = _find(parent, phase_id) if parent else None
                if phase is not None:
                    phases[name] = self._terms(
                        phase, f"{relations_path}/{parent.get('idShort')}/{phase.get('idShort')}", context, mode, name)
        duration = _find(relations, c.EXECUTION_DURATION)
        duration_operand = None
        if duration is not None:
            duration_operand = self._operand(duration, f"{relations_path}/{duration.get('idShort')}", context, True)
        cost = _find(relations, c.EXECUTION_COST)
        cost_operand = None
        if cost is not None:
            cost_operand = self._operand(cost, f"{relations_path}/{cost.get('idShort')}", context, True)
        meaning = next((_supplemental(child)[:1] or [None])[0] for child in _children(container)
                       if child.get("modelType") == "Capability")
        implied, occupant = (_implied_occupancy(self.owner(submodel["id"]), meaning, subjects, relations_path)
                             if self.owner(submodel["id"]) in self.occupiable() else (None, None))
        if implied is not None and implied.to_canonical() not in [t.to_canonical() for t in phases["invariant"]]:
            phases["invariant"] = (*phases["invariant"], implied)
            if occupant is not None:                   # the occupant the model left out, added with the term (D50)
                subjects = (*subjects, occupant)
        links = self._links(container, path, subjects, context)
        return Capability(
            aas=self.owner(submodel["id"]), path=path, meaning=meaning, subjects=subjects, **phases,
            duration=duration_operand, cost=cost_operand,
            features=_features(phases, duration_operand, cost is not None, cost_operand),
            **self._relations(relations, relations_path),
            call=self._call(_find(relations, c.EXECUTION_CALL), f"{relations_path}/Call", context, links)
            if _find(relations, c.EXECUTION_CALL) is not None else None,
            properties=self._properties(container, path), links=links)

    def _relations(self, relations: dict, path: str) -> dict:
        found = {"realized_by": [], "generalized_by": [], "call": None}
        for i, child in enumerate(_children(relations)):
            child_path = f"{path}/{_named(child, i)}"
            if _sid(child) == REALIZED_BY:
                found["realized_by"].append(self._relation(child, child_path))
            elif _sid(child) == GENERALIZED_BY_SET:
                found["generalized_by"] += [self._relation(g, f"{child_path}/{_named(g, j)}")
                                            for j, g in enumerate(_children(child)) if _sid(g) == GENERALIZED_BY]
            elif _sid(child) == c.EXECUTION_CALL:
                found["call"] = child_path
        return {"realized_by": tuple(found["realized_by"]), "generalized_by": tuple(found["generalized_by"])}

    def _links(self, container: dict, path: str, subjects: tuple, context: _Context) -> tuple[CallInput, ...]:
        """The inputs the capability's properties are sent to (9.1, D74): each PropertyRealizedBy's second, with the operand its
        property gives: the Formula of its PropertyCalculatedBy; else, for a Range the product states a requirement of (a
        requirement subject with its meaning), that requirement; else the property's own value."""
        found = []
        for entry, entry_path in self._property_containers(container, path):
            relations = [(e, f"{entry_path}/{_named(e, i)}") for i, e in enumerate(_children(entry)) if _sid(e) == PROPERTY_REALIZED_BY]
            calculated, value = _find(entry, c.EXECUTION_PROPERTY_CALCULATED_BY), _data(entry)
            for relation, relation_path in relations:
                target = self.resolve(relation.get("second"))
                if target is None:
                    self.report("reference.unresolved", relation_path)
                required = next((i for i, s in enumerate(subjects) if isinstance(s, RequirementSubject)
                                 and value is not None and s.meaning in _supplemental(value)), None)
                if calculated is not None:
                    operand = self._formula(calculated, f"{entry_path}/{calculated.get('idShort')}", context)
                elif required is not None and value.get("modelType") == "Range":
                    operand = SubjectRef(required)
                else:
                    operand = self._operand_of(relation.get("first"), relation_path, context)
                found.append(CallInput(target.path[-1] if target else None, target.text if target else None, operand,
                                       path=relation_path))
        return tuple(found)

    def _call(self, element: dict, path: str, context: _Context, links: tuple[CallInput, ...] = ()) -> Call:
        """A Call (D40): each Input's Variable and operand (a Value, ValueReference, Formula or Fluent), Success, ErrorCode; and,
        for an input it has no Input for, what a property is linked to it with (9.1)."""
        inputs = []
        listed = _find(element, c.EXECUTION_CALL_INPUTS)
        for i, item in enumerate(_children(listed) if listed is not None else ()):
            item_path = f"{path}/{listed.get('idShort')}/{_named(item, i)}"
            variable = _find(item, c.EXECUTION_CALL_VARIABLE)
            target = self.resolve(_reference_value(variable)) if variable is not None else None
            if variable is None:
                self.report("structure.operand", item_path)
            elif target is None:
                self.report("reference.unresolved", f"{item_path}/{variable.get('idShort')}")
            fluent = _find(item, c.EXECUTION_FLUENT)
            operand = (self._fluent(fluent, f"{item_path}/{fluent.get('idShort')}", context) if fluent is not None
                       else self._operand(item, item_path, context, True))
            inputs.append(CallInput(target.path[-1] if target else None, target.text if target else None, operand,
                                    c.EXECUTION_CALL_UUID in _supplemental(item), item_path))
        stated = {i.target for i in inputs}
        inputs += [link for link in links if link.target is None or link.target not in stated]
        success, code = _find(element, c.EXECUTION_CALL_SUCCESS), _find(element, c.EXECUTION_CALL_ERROR_CODE)
        output = lambda holder: self.resolve(_reference_value(holder)) if holder is not None else None  # noqa: E731
        answered = None
        if success is not None:
            value = _find(success, c.EXECUTION_TERM_VALUE)
            target = output(_find(success, c.EXECUTION_CALL_OUTPUT))
            answered = (target.text if target else None,
                        self._literal(value, f"{path}/{success.get('idShort')}/{value.get('idShort')}") if value else None)
        coded = output(code)
        return Call(tuple(inputs), answered, coded.text if coded else (None if code is None else ""), path)

    def _relation(self, element: dict, path: str) -> ModelReference:
        """What a RealizedBy or GeneralizedBy points at (its ``second``)."""
        reference = element.get("second") or {}
        target = self.resolve(reference)
        if target is None:
            self.report("reference.unresolved", path)
        return ModelReference(tuple((k["type"], k["value"]) for k in reference.get("keys") or ()),
                              None if target is None else self.identity(target))

    def _properties(self, container: dict, path: str) -> tuple:
        found = []
        for entry, entry_path in self._property_containers(container, path):
            value = _data(entry)
            found.append(CapabilityProperty(
                entry_path, entry_path.rpartition("/")[2], _supplemental(value)[0] if value else None,
                self._literal(value, f"{entry_path}/{value.get('idShort')}")
                if value and value.get("modelType") == "Property" else None,
                (_bound(value.get("min")), _bound(value.get("max"))) if value and value.get("modelType") == "Range" else None))
        return tuple(found)

    @staticmethod
    def _property_containers(container: dict, path: str) -> list[tuple[dict, str]]:
        """The PropertyContainers of all the capability's PropertySets, each with its path."""
        return [(entry, f"{path}/{_named(held, i)}/{_named(entry, j)}")
                for i, held in enumerate(_children(container)) if _sid(held) == PROPERTY_SET
                for j, entry in enumerate(_children(held)) if _sid(entry) == PROPERTY_CONTAINER]

    def _goal(self, submodel: dict) -> Goal:
        path = submodel.get("idShort", "")
        top = _top(submodel)
        context = self._context(submodel, top, path)
        condition = _find(top, c.GOAL_CONDITION)
        terms = self._terms(condition, f"{path}/{condition.get('idShort')}", context, "condition", "goal") if condition else ()
        subjects = self._subjects(top, path)
        constraints = self._constraints(_find(top, c.GOAL_CONSTRAINTS), path, context)
        preferences = self._preferences(_find(top, c.GOAL_PREFERENCES), path, context)
        metric = self._metric(_find(top, c.GOAL_METRIC), path, context)
        found: set[str] = set()
        if constraints:
            found.add("trajectory-constraints")
            for constraint in constraints:
                _collect(found, constraint.condition + constraint.trigger + constraint.witness, "condition")
        if preferences:
            found.add("preferences")
            for preference in preferences:
                _collect(found, preference.condition, "condition")
        if metric is not None:
            found.add("metric")
            _operand_features(found, metric.operand)
        return Goal(self.owner(submodel["id"]), path, subjects, terms, constraints, preferences, metric, tuple(sorted(found)))

    def _conditions(self, parent: dict, semantic_id: str, path: str, context: _Context) -> Optional[tuple]:
        """The condition terms of the child of ``parent`` with this semanticId, or None where it has none."""
        child = _find(parent, semantic_id)
        if child is None:
            return None
        return self._terms(child, f"{path}/{child.get('idShort')}", context, "condition", "goal")

    def _direct(self, item: dict, item_path: str, context: _Context, skip: tuple[str, ...] = ()) -> tuple:
        """The terms an element holds directly (draft 9: an implicit And, as a phase's), but for the children with the semanticIds
        in ``skip`` (a Within's Time)."""
        rest = {"modelType": "SubmodelElementCollection", "value": [child for child in _children(item) if _sid(child) not in skip]}
        return self._terms(rest, item_path, context, "condition", "goal")

    def _constraints(self, element: Optional[dict], path: str, context: _Context) -> tuple[Constraint, ...]:
        found = []
        for i, item in enumerate(_children(element) if element else ()):
            item_path = f"{path}/{element.get('idShort')}/{_named(item, i)}"
            kind = CONSTRAINT_KINDS.get(_sid(item))
            if kind is None:
                self.report("structure.kind", item_path)
                continue
            if _symbols(item) != [CONSTRAINT_SYMBOLS[kind]]:
                self.report("structure.kind", item_path)
            parts = {}
            if kind in ("sometimeBefore", "sometimeAfter"):             # the two roles are named: their order matters
                for name, semantic_id in (("trigger", c.GOAL_CONSTRAINT_TRIGGER), ("witness", c.GOAL_CONSTRAINT_WITNESS)):
                    terms = self._conditions(item, semantic_id, item_path, context)
                    if terms is None:
                        self.report("structure.kind", item_path)
                    parts[name] = terms or ()
            else:                                                       # Always, Sometime, AtMostOnce, Within: the terms are its own
                parts["condition"] = self._direct(item, item_path, context, (c.GOAL_CONSTRAINT_TIME,))
            time = _find(item, c.GOAL_CONSTRAINT_TIME) if kind == "within" else None
            found.append(Constraint(_named(item, i), kind, item_path, **parts,
                                    time=_float(time), time_path=None if time is None else f"{item_path}/{time.get('idShort')}"))
        return tuple(found)

    def _preferences(self, element: Optional[dict], path: str, context: _Context) -> tuple[Preference, ...]:
        found = []
        for i, item in enumerate(_children(element) if element else ()):
            item_path = f"{path}/{element.get('idShort')}/{_named(item, i)}"
            if _sid(item) != c.GOAL_PREFERENCE:
                self.report("structure.kind", item_path)
                continue
            found.append(Preference(_named(item, i), item_path, self._direct(item, item_path, context)))
        return tuple(found)

    def _metric(self, element: Optional[dict], path: str, context: _Context) -> Optional[Metric]:
        """The Metric (8.3): one Objective (Minimize or Maximize: its symbol says which) wrapping the operand, a Formula with its
        Arguments or a single ValueReference."""
        if element is None:
            return None
        metric_path = f"{path}/{element.get('idShort')}"
        objectives = [child for child in _children(element) if _sid(child) == c.METRIC_OBJECTIVE]
        if len(objectives) != 1 or len(_children(element)) != 1:
            self.report("structure.kind", metric_path)
        if not objectives:
            return Metric(None, None, metric_path)
        objective = objectives[0]
        objective_path = f"{metric_path}/{objective.get('idShort')}"
        symbols = _symbols(objective)
        direction = {c.EXEC_MINIMIZE: "minimize", c.EXEC_MAXIMIZE: "maximize"}.get(symbols[0]) if len(symbols) == 1 else None
        if direction is None:
            self.report("structure.kind", objective_path)
        formula, reference = _find(objective, c.EXECUTION_TERM_FORMULA), _find(objective, c.EXECUTION_TERM_VALUE_REFERENCE)
        if (formula is None) == (reference is None):
            self.report("structure.operand", objective_path)
        if formula is not None:
            return Metric(direction, self._formula(formula, f"{objective_path}/{formula.get('idShort')}", context, self._metric_use),
                          objective_path)
        if reference is not None:
            reference_path = f"{objective_path}/{reference.get('idShort')}"
            return Metric(direction, self._metric_use(reference, reference_path, context), objective_path, reference_path)
        return Metric(direction, None, objective_path)

    def _metric_use(self, element: dict, path: str, context: _Context) -> Optional[Operand]:
        """An Argument of a Metric (8.3): total-time or total-cost (an external reference), a Preference of this goal, or a subject's
        state. None for anything else, which is the validator's `metric.unknown`, not the reader's. An Argument is a
        RelationshipElement (draft 10): a subject's element is read as any Argument's, the rest by its ``second``; the Objective's
        single ValueReference by its value."""
        if element.get("modelType") == "RelationshipElement":
            if self._argument_owner(element, context) is not None:
                return self._argument(element, path, context)
            reference = element.get("second") if isinstance(element.get("second"), dict) and element["second"].get("keys") else None
        else:
            reference = _reference_value(element)
        if reference is None:
            return None
        if reference.get("type") != "ModelReference":
            values = [key["value"] for key in reference["keys"]]
            return MetricValue(METRIC_VALUES[values[0]]) if len(values) == 1 and values[0] in METRIC_VALUES else None
        target = self.resolve(reference)
        if target is None or target.kind != "element":
            return None
        if (target.submodel["id"] == context.submodel and len(target.nodes) == 3
                and _sid(target.nodes[1]) == c.GOAL_PREFERENCES and _sid(target.nodes[2]) == c.GOAL_PREFERENCE):
            return Violations(target.path[-1])
        kind, subject = self._classify(target, context)
        supplemental = _supplemental(element)
        if kind == "ok" and isinstance(subject, SubjectRef) and supplemental:
            return State(subject, supplemental[0])
        return None

    # ── what the world does without an action: processes, events, derivations (draft 2) ──────────────────────

    def _dynamics(self, submodel: dict, element: dict, path: str, kind: str) -> Dynamics:
        context = self._context(submodel, element, path)
        subjects = self._subjects(element, path)
        condition, effects = _find(element, c.STATE_DYNAMICS_CONDITION), _find(element, c.STATE_DYNAMICS_EFFECTS)
        conditions = self._terms(condition, f"{path}/{condition.get('idShort')}", context, "condition", kind) if condition else ()
        changes = self._terms(effects, f"{path}/{effects.get('idShort')}", context, "effect", kind) if effects else ()
        found = {"processes" if kind == "process" else "events"}
        _collect(found, conditions, "condition")
        _collect(found, changes, "effect")
        return Dynamics(self.owner(submodel["id"]), path, kind, subjects, conditions, changes, tuple(sorted(found)))

    def _derivation(self, submodel: dict, element: dict, path: str) -> Derivation:
        context = self._context(submodel, element, path)
        subjects = self._subjects(element, path)
        holds = _find(element, c.STATE_DERIVATION_HOLDS)
        terms = self._terms(holds, f"{path}/{holds.get('idShort')}", context, "condition", "derivation") if holds else ()
        found = {"derived"}
        _collect(found, terms, "condition")
        return Derivation(path, subjects, terms, tuple(sorted(found)))

    # ── terms ────────────────────────────────────────────────────────────────

    def _terms(self, parent: dict, path: str, context: _Context, mode: str, phase: str, nested: bool = False) -> tuple:
        children = sorted(enumerate(_children(parent)), key=lambda pair: _named(pair[1], pair[0]))
        found = (self._term(child, f"{path}/{_named(child, i)}", context, mode, phase, nested) for i, child in children)
        return tuple(term for term in found if term is not None)

    def _term(self, element: dict, path: str, context: _Context, mode: str, phase: str, nested: bool):
        kind = TERM_KINDS.get(_sid(element))
        if kind is None:
            self.report("structure.kind", path)
            return None
        if kind not in ("fluent", "condition", "effect") and _symbols(element) != [CONNECTIVE_SYMBOLS[kind]]:
            self.report("structure.kind", path)
        if (mode == "condition" and kind in EFFECT_ONLY) or (mode == "effect" and kind in CONDITION_ONLY):
            self.report("structure.placement", path)
        elif kind == "oneof" and (phase != "end" or nested):
            self.report("structure.placement", path)
        if kind == "fluent":                          # draft 8: a Fluent is the child of a relation or an effect only
            self.report("structure.placement", path)
            return None
        if kind in ("condition", "effect"):
            return self._atom(element, path, context, kind, phase)
        if kind in ("and", "or"):
            terms = self._terms(element, path, context, mode, phase, nested)
            if kind == "or" and len(terms) < 2:
                self.report("structure.kind", path)
            return (And if kind == "and" else Or)(terms, path)
        if kind == "not":
            terms = self._terms(element, path, context, mode, phase, nested)
            if len(terms) != 1:
                self.report("structure.not-arity", path)
            return Not(terms[0] if len(terms) == 1 else And(terms, path), path)
        if kind in ("exists", "forall"):
            return self._quantifier(element, path, context, mode, phase, kind)
        if kind == "when":
            condition, then = _find(element, c.EXECUTION_WHEN_CONDITION), _find(element, c.EXECUTION_WHEN_THEN)
            if condition is None or then is None:
                self.report("structure.kind", path)
            return When(
                self._terms(condition, f"{path}/{condition.get('idShort')}", context, "condition", phase, True)
                if condition else (),
                self._terms(then, f"{path}/{then.get('idShort')}", context, "effect", phase, True) if then else (), path)
        outcomes = sorted(((i, o) for i, o in enumerate(_children(element)) if _sid(o) == c.EXECUTION_OUTCOME),
                          key=lambda pair: _named(pair[1], pair[0]))
        if len(outcomes) < 2 or len(outcomes) != len(_children(element)):
            self.report("structure.kind", path)
        def selects(o: dict, at: str) -> tuple:
            """D40: the Outcome's Condition, conditions on the state after the action."""
            condition = _find(o, c.EXECUTION_OUTCOME_CONDITION)
            return self._terms(condition, f"{at}/{condition.get('idShort')}", context, "condition", "post", True) \
                if condition is not None else ()

        def effects(o: dict) -> dict:
            return {**o, "value": [e for e in _children(o) if _sid(e) != c.EXECUTION_OUTCOME_CONDITION]}

        return OneOf((_meanings(element) or [None])[0], tuple(Outcome(
            _named(o, i), (_supplemental(o) or [None])[0],
            self._terms(effects(o), f"{path}/{_named(o, i)}", context, "effect", phase, True), f"{path}/{_named(o, i)}",
            selects(o, f"{path}/{_named(o, i)}"))
            for i, o in outcomes), path)

    def _quantifier(self, element: dict, path: str, context: _Context, mode: str, phase: str, kind: str):
        declared, body = _find(element, c.EXECUTION_QUANTIFIED_VARIABLE), _find(element, c.EXECUTION_BODY)
        variable = None
        if declared is None or body is None:
            self.report("structure.kind", path)
        if declared is not None:
            keys = (_reference_value(declared) or {}).get("keys") or []
            variable = Variable(f"v{context.declared}", _english(declared) or "", keys[0]["value"] if keys else None,
                                f"{path}/{declared.get('idShort')}")
            context.declared += 1
        outer = context.scope
        if variable is not None:
            context.scope = {**outer, variable.path: variable.id}
        terms = self._terms(body, f"{path}/{body.get('idShort')}", context, mode, phase, True) if body else ()
        context.scope = outer
        return (Exists if kind == "exists" else ForAll)(variable, terms, path)

    # ── atoms ────────────────────────────────────────────────────────────────

    def _fluent(self, element: dict, path: str, context: _Context) -> Fluent:
        """A Fluent (5.1): the property's meaning, one vocabulary property, and its Subject; nothing else."""
        supplemental = _supplemental(element)
        meaning = supplemental[0] if supplemental else None
        if len(supplemental) != 1 or not self.vocabulary.knows(meaning):
            self.report("structure.meaning", path)
        children = _children(element)
        if any(_sid(child) != c.EXECUTION_TERM_SUBJECT for child in children) or len(children) > 1:
            self.report("structure.kind", path)
        subject = None
        subject_element = _find(element, c.EXECUTION_TERM_SUBJECT)
        if subject_element is None:
            self.report("reference.subject", path)
        else:
            subject = self._subject(subject_element, f"{path}/{subject_element.get('idShort')}", context)
        return Fluent(path, meaning, subject)

    def _atom(self, element: dict, path: str, context: _Context, kind: str, phase: str):
        """A relation (``condition``) or an effect: the operator is its supplemental semanticId; its positional children are the Fluent
        (``Term_00``) and the operand (``Term_01``: a Value, a ValueReference, a Formula with the sibling Arguments, or a Fluent); an
        effect may have a Rate."""
        symbols = _supplemental(element)
        table = CONDITION_OPERATORS if kind == "condition" else EFFECT_OPERATORS
        operator = table.get(symbols[0]) if len(symbols) == 1 else None
        if operator is None:
            self.report("structure.kind", path)
        positional = [(i, child) for i, child in sorted(enumerate(_children(element)), key=lambda pair: _named(pair[1], pair[0]))
                      if _sid(child) not in (c.EXECUTION_FORMULA_ARGUMENTS, c.EXECUTION_RATE)]
        fluent = None
        if positional and _sid(positional[0][1]) == c.EXECUTION_FLUENT:
            first = positional.pop(0)[1]
            fluent = self._fluent(first, f"{path}/{first.get('idShort')}", context)
        else:
            self.report("structure.kind", path)
        wanted = 0 if operator in NO_OPERAND or (phase == "process" and kind == "effect") else 1
        operand, operand_path = None, None
        if len(positional) != wanted:
            self.report("structure.operand", path)
        if positional:
            child = positional[0][1]
            operand_path = f"{path}/{child.get('idShort')}"
            operand = self._operand_term(element, child, operand_path, context)
        if kind == "condition":
            rate_element = _find(element, c.EXECUTION_RATE)
            if rate_element is not None:
                self.report("structure.rate", f"{path}/{rate_element.get('idShort')}")
            return Condition(path, fluent, operator, operand, operand_path)
        rate_element, rate, rate_path = _find(element, c.EXECUTION_RATE), None, None
        if rate_element is not None:
            rate_path = f"{path}/{rate_element.get('idShort')}"
            if phase not in RATE_PHASES:
                self.report("structure.rate", rate_path)
            rate = self._reference_operand(rate_element, rate_path, context)
        return Effect(path, fluent, operator, operand, rate, rate_path, operand_path)

    def _operand_term(self, parent: dict, child: dict, path: str, context: _Context) -> Optional[Operand]:
        """``Term_01`` of a relation or effect: its kind is its semanticId."""
        sid = _sid(child)
        if sid == c.EXECUTION_TERM_VALUE:
            return self._literal(child, path)
        if sid == c.EXECUTION_TERM_VALUE_REFERENCE:
            return self._value_reference(child, path, context)
        if sid == c.EXECUTION_TERM_FORMULA:
            return self._formula(child, path, context)
        if sid == c.EXECUTION_FLUENT:
            return self._fluent(child, path, context)
        self.report("structure.operand", path)
        return None

    def _classify(self, target: _Target, context: _Context) -> tuple[str, Optional[object]]:
        """Whether ``target`` is a subject or a variable in scope of this context (``ok``, with the reference), a variable
        out of scope (``scope``), or neither (``other``)."""
        if target.kind == "element" and target.submodel["id"] == context.submodel:
            if target.text in context.scope:
                return "ok", VariableRef(context.scope[target.text])
            if target.text in context.variables:
                return "scope", None
            parent, _, last = target.text.rpartition("/")
            if parent == context.subjects and last.isdigit() and int(last) < context.subject_count:
                return "ok", SubjectRef(int(last))
        return "other", None

    def _subject(self, element: dict, path: str, context: _Context):
        target = self.resolve(_reference_value(element))
        if target is None:
            self.report("reference.unresolved", path)
            return None
        kind, reference = self._classify(target, context)
        if kind != "ok":
            self.report("reference.scope" if kind == "scope" else "reference.subject", path)
        return reference

    def _reference_operand(self, element: dict, path: str, context: _Context) -> Optional[Operand]:
        """A ValueReference (or Rate): a subject, a variable, an Operation variable, or a constant."""
        return self._operand_of(_reference_value(element), path, context)

    def _operand_of(self, reference: Optional[dict], path: str, context: _Context) -> Optional[Operand]:
        target = self.resolve(reference)
        if target is None:
            self.report("reference.unresolved", path)
            return None
        kind, reference = self._classify(target, context)
        if kind == "ok":
            return reference
        if kind == "scope" or (len(target.nodes) > 1 and _sid(target.nodes[-2]) == c.EXECUTION_SUBJECTS):
            self.report("reference.scope" if kind == "scope" else "reference.subject", path)
            return None
        if target.operation_at is not None and len(target.path) > target.operation_at + 1:
            operation, name = target.nodes[target.operation_at], target.path[target.operation_at + 1]
            output = any((v.get("value") or {}).get("idShort") == name for v in operation.get("outputVariables") or ())
            return Parameter(self.render(target, target.operation_at + 1, context.aas), name, output)
        return Element(self.identity(target) if target.kind == "aas" else self.render(target, len(target.path), context.aas))

    def _operand(self, element: dict, path: str, context: _Context, expected: bool) -> Optional[Operand]:
        """The operand of an atom or a Duration: one of Value, ValueReference, Formula (with Arguments), and none where
        ``expected`` is false (``measured``, ``unchanged``, ``clear``)."""
        value = _find(element, c.EXECUTION_TERM_VALUE)
        reference = _find(element, c.EXECUTION_TERM_VALUE_REFERENCE)
        formula = _find(element, c.EXECUTION_TERM_FORMULA)
        stated = sum(found is not None for found in (value, reference, formula))
        if stated != (1 if expected else 0):
            self.report("structure.operand", path)
        if value is not None:
            return self._literal(value, f"{path}/{value.get('idShort')}")
        if reference is not None:
            return self._value_reference(reference, f"{path}/{reference.get('idShort')}", context)
        if formula is not None:
            return self._formula(formula, f"{path}/{formula.get('idShort')}", context)
        return None

    def _value_reference(self, element: dict, path: str, context: _Context) -> Optional[Operand]:
        """A ValueReference: a vocabulary individual (draft 9: an ExternalReference whose one key is its IRI; the reading is its
        ``iri`` literal), else a reference to an element (``_reference_operand``)."""
        reference = _reference_value(element)
        if reference is not None and reference.get("type") == "ExternalReference":
            keys = reference["keys"]
            if len(keys) != 1 or keys[0].get("type") != "GlobalReference" or not keys[0].get("value"):
                self.report("structure.operand", path)
                return None
            return Literal("iri", str(keys[0]["value"]))
        return self._reference_operand(element, path, context)

    def _literal(self, element: dict, path: str) -> Optional[Literal]:
        declared = element.get("valueType") or "xs:string"
        raw = element.get("value")
        kind = "number" if declared in NUMBER_TYPES else {"xs:boolean": "boolean", "xs:anyURI": "iri"}.get(declared, "string")
        try:
            if raw is None:
                raise ValueError
            if kind == "number":
                return Literal(kind, float(raw), declared)
            if kind == "boolean":
                return Literal(kind, {"true": True, "1": True, "false": False, "0": False}[str(raw).lower()], declared)
            return Literal(kind, str(raw), declared)
        except (ValueError, KeyError):
            self.report("structure.operand", path)
            return None

    def _formula(self, formula: dict, formula_path: str, context: _Context, argument_reader=None) -> FormulaOperand:
        """A formula (5.5; draft 10 an SMC): its ``Text`` parsed, its ``Arguments`` read into operands, and what its result is (its
        meaning, the supplemental semanticId; its unit, the ``Unit`` qualifier). ``argument_reader`` reads an Argument where it is not
        the usual one (a Metric's)."""
        text_element = _find(formula, c.EXECUTION_FORMULA_TEXT)
        if formula.get("modelType") != "SubmodelElementCollection" or text_element is None:
            self.report("structure.kind", formula_path)               # draft 9's Formula Property, or a Formula without its Text
        text = str(text_element.get("value") or "") if text_element else ""
        try:
            ast = formulas.parse(text)
        except formulas.FormulaSyntaxError:
            self.report("formula.syntax", formula_path)
            ast = None
        meanings = _supplemental(formula)
        unit = next((str(q.get("value")) for q in formula.get("qualifiers") or () if q.get("type") == "Unit"), None)
        arguments_element = _find(formula, c.EXECUTION_FORMULA_ARGUMENTS)
        arguments_path = f"{formula_path}/{arguments_element.get('idShort')}" if arguments_element else None
        arguments, names = [], []
        for i, argument in enumerate(_children(arguments_element) if arguments_element else ()):
            argument_path = f"{arguments_path}/{i}"
            name = _english(argument)
            if name is None:
                self.report("formula.argument-name", argument_path)
            names.append(name)
            operand = None
            if argument.get("modelType") == "RelationshipElement":
                operand = (argument_reader or self._argument)(argument, argument_path, context)
            else:
                self.report("structure.kind", argument_path)          # draft 10: every Argument is a RelationshipElement
            arguments.append(operand)
        if ast is not None:
            used = formulas.arguments(ast)
            if any(index >= len(arguments) for index in used):
                self.report("formula.argument", formula_path)
            for i in range(len(arguments)):
                if i not in used:
                    self.report("formula.unused", f"{arguments_path}/{i}")
        return FormulaOperand(text, ast, tuple(arguments), tuple(names), meanings[0] if meanings else None, unit)

    def _argument_owner(self, argument: dict, context: _Context):
        """The subject or quantifier variable an Argument's ``first`` names, or None where it names this AAS (or anything else)."""
        first = argument.get("first")
        if not isinstance(first, dict) or not first.get("keys") or first["keys"][0].get("type") == "AssetAdministrationShell":
            return None
        target = self.resolve(first)
        if target is None:
            return None
        kind, reference = self._classify(target, context)
        return reference if kind == "ok" else None

    def _argument(self, argument: dict, path: str, context: _Context) -> Optional[Operand]:
        """An Argument (draft 10): ``first`` whose value it is, ``second`` the element read. Of this AAS: the element (with the meaning
        it is read as, where the Argument carries one). Of a subject (an item of Subjects, a quantifier's variable): its element in the
        subject's type, a state variable where it is in Variables/Knowledge (read from the store), else static (read from the AAS)."""
        first, second = argument.get("first"), argument.get("second")
        meanings = _supplemental(argument)
        if not isinstance(first, dict) or not first.get("keys") or not isinstance(second, dict) or not second.get("keys"):
            self.report("reference.unresolved", path)
            return None
        if first["keys"][0].get("type") == "AssetAdministrationShell":            # one of this AAS's own elements
            operand = self._operand_of(second, path, context)
            if meanings and isinstance(operand, Element):
                return Element(operand.path, meanings[0])
            return operand
        target = self.resolve(first)
        if target is None:
            self.report("reference.unresolved", path)
            return None
        kind, subject = self._classify(target, context)
        if kind != "ok":
            self.report("reference.scope" if kind == "scope" else "reference.subject", path)
            return None
        if not meanings:
            self.report("structure.meaning", path)
            return None
        keys = [str(key.get("value")) for key in second["keys"]]
        submodel = keys[0].rsplit("/submodels/", 1)[-1] if "/submodels/" in keys[0] else keys[0]
        element = "/".join([submodel, *keys[1:]])
        return State(subject, meanings[0], element, static=not element.startswith("Variables/Knowledge/"))

    # ── knowledge ────────────────────────────────────────────────────────────

    def _knowledge(self, submodel: dict, variable: dict, path: str) -> Knowledge:
        aas = self.owner(submodel["id"])
        supplemental = _supplemental(variable)
        meaning = supplemental[0] if supplemental else None
        if meaning is None:
            self.report("structure.meaning", path)
        subject, subject_element = None, _find(variable, c.STATE_VARIABLE_SUBJECT)
        if subject_element is not None and _reference_value(subject_element):
            reference = _reference_value(subject_element)
            target = self.resolve(reference)
            if target is None:
                self.report("reference.unresolved", f"{path}/{subject_element.get('idShort')}")
            subject = self.identity(target) if target else self.identity_of_keys(reference["keys"])

        def text(semantic_id: str) -> Optional[str]:
            found = _find(variable, semantic_id)
            return None if found is None or found.get("value") is None else str(found["value"])

        derivation = _find(variable, c.STATE_DERIVATION)
        initial = _find(variable, c.STATE_VARIABLE_INITIAL)
        mappings = self.mappings.get((aas, submodel["id"], path), 0)
        kind = "observed" if mappings == 1 else "derived" if meaning and self.vocabulary.is_derived(meaning) else "asserted"
        return Knowledge(aas, path, subject, meaning, text(c.STATE_VARIABLE_VALUE_TYPE),
                         text(c.STATE_VARIABLE_CARDINALITY),
                         self._literal(initial, f"{path}/{initial.get('idShort')}") if initial is not None else None,
                         kind, mappings, self._derivation(submodel, derivation, f"{path}/{derivation.get('idShort')}")
                         if derivation is not None else None)


# ── Features (section 12, as section 15 refines them) ────────────────────────

def _operand_features(found: set, value) -> None:
    """`numeric` where a formula reads a subject's state (a `min` or `max` over one included)."""
    if isinstance(value, FormulaOperand) and any(isinstance(argument, State) for argument in value.arguments):
        found.add("numeric")


def _collect(found: set, terms, mode: str) -> None:
    """The features of terms (`condition` or `effect` mode)."""
    def walk(term, mode: str) -> None:
        if isinstance(term, (Condition, Effect)):
            if term.op in NUMERIC_OPERATORS:
                found.add("numeric")
            if term.op in SET_OPERATORS:
                found.add("set-valued")
            if term.op == "unchanged":
                found.add("locks")
            if term.op == "measured" or (isinstance(term, Effect) and isinstance(term.operand, Parameter)
                                         and term.operand.output):  # D40: known once the action has run
                found.add("non-deterministic")
            _operand_features(found, term.operand)
            if isinstance(term, Effect) and term.rate is not None:
                found.add("continuous")
                _operand_features(found, term.rate)
        elif isinstance(term, (And, Or, Not)):
            if isinstance(term, Or):
                found.add("disjunctive-conditions")
            if isinstance(term, Not):
                found.add("negative-conditions")
            for part in (term.terms if not isinstance(term, Not) else (term.term,)):
                walk(part, mode)
        elif isinstance(term, (Exists, ForAll)):
            found.add("existential-conditions" if isinstance(term, Exists) else
                      "universal-conditions" if mode == "condition" else "universal-effects")
            for part in term.body:
                walk(part, mode)
        elif isinstance(term, When):
            found.add("conditional-effects")
            for part in term.condition:
                walk(part, "condition")
            for part in term.then:
                walk(part, "effect")
        else:
            found.add("non-deterministic")
            for outcome in term.outcomes:
                for part in outcome.effects:
                    walk(part, "effect")

    for term in terms:
        walk(term, mode)


OCCUPYING = f"{c.LAB}Occupying"
RELEASING = f"{c.LAB}Releasing"
OCCUPIED_BY = f"{c.LAB}OccupiedBy"
# The PackML commands as capabilities (vocabulary 0.29, lab:ModuleControlCapability; D64 (4)): commands to the module
# itself, as Occupy and Release are, which a free device takes from anyone; a stopped device cannot be claimed first.
MODULE_COMMANDS = frozenset(f"{c.LAB}{name}" for name in
                            ("Clearing", "Resetting", "Starting", "Stopping", "ChangingMode", "ToMaintenance",
                             "ToProduction"))
TASK = f"{c.LAB}Task"                             # what the occupant stands for (draft 16, D50)
IMPLIED = "(implied)"
_PRODUCT_TYPES: Optional[frozenset] = None


def _product_types() -> frozenset:
    """The ids of the Type AASs of products: Product and every kind below it (aas-model's types, D39)."""
    global _PRODUCT_TYPES
    if _PRODUCT_TYPES is None:
        from aas_model.types import TYPES, type_id

        def is_product(name: Optional[str]) -> bool:
            while name is not None:
                if name == "Product":
                    return True
                name = TYPES[name].parent if name in TYPES else None
            return False
        _PRODUCT_TYPES = frozenset(type_id(name) for name in TYPES if is_product(name))
    return _PRODUCT_TYPES


def _implied_occupancy(aas: str, meaning: Optional[str], subjects: tuple, path: str
                       ) -> tuple[Optional[Condition], Optional[RuntimeSubject]]:
    """The occupancy rule (D45, section 17.4): whoever runs a skill on a resource has occupied it, so every capability but
    Occupying and Releasing has the Invariant ``OccupiedBy(this resource) = occupant`` (Releasing ends the occupancy, so it
    cannot hold while Releasing runs; its Pre has the releaser hold it), the resource its subject that is its own AAS and
    the occupant its run-time subject standing for ``lab:Task`` (draft 16, D50: the task, not the unit). It is read as the
    last term of the Invariant, where the model has not written it. A capability with a unit subject but no occupant gets
    one, last, returned beside the term; a capability with neither has none. The module's own commands (Occupying,
    Releasing and the PackML commands, ``MODULE_COMMANDS``) have none."""
    if meaning in (OCCUPYING, RELEASING) or meaning in MODULE_COMMANDS:
        return None, None
    resource = next((i for i, s in enumerate(subjects) if isinstance(s, FixedSubject) and s.target == aas), None)
    if resource is None:
        return None, None
    occupant = next((i for i, s in enumerate(subjects) if isinstance(s, RuntimeSubject) and s.stands_for == TASK), None)
    added = None
    if occupant is None:
        if not any(isinstance(s, RuntimeSubject) and s.stands_for in _product_types() for s in subjects):
            return None, None
        occupant, added = len(subjects), RuntimeSubject(f"Task served {IMPLIED}", TASK)
    at = f"{path}/Invariant/{IMPLIED}"
    return Condition(at, Fluent(f"{at}/Term_00", OCCUPIED_BY, SubjectRef(resource)), "eq", SubjectRef(occupant),
                     f"{at}/Term_01"), added


def is_implied(term) -> bool:
    """Whether `term` (a term or Fluent) is the implied occupancy, which the reader adds rather than the model writes. The
    resource's Occupying already checks the declaration of OccupiedBy, and each level of a capability occupies its own resource, so
    neither the declaration check nor the comparison of levels applies to it."""
    return f"/{IMPLIED}" in (term.path or "")


def _bound(text) -> Optional[float]:
    """A Range's min or max as a number (None where it is not one)."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _features(phases: dict, duration: Optional[Operand], has_cost: bool = False, cost: Optional[Operand] = None) -> tuple[str, ...]:
    found: set[str] = set()
    for name, terms in phases.items():
        _collect(found, terms, "condition" if name in ("pre", "invariant", "post") else "effect")
    _operand_features(found, duration)
    if has_cost:
        found.add("action-costs")
        _operand_features(found, cost)
    if phases["invariant"] or phases["during"] or phases["start"] or duration is not None:
        found.add("durative")
    return tuple(sorted(found))
