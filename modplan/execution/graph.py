"""The reader of the process graph (``docs/execution-model.md`` of aas-model, section 17): the structures of a Process AAS's
ProcessStructures (plan D77), each flat (D54) with its roles and the bindings of its processes (17.5, D53), and the findings where it breaks a rule of
section 17.8 that the graph alone decides.

    graphs = read_graph(environment)       # one per structure of the environment's ProcessStructures
    graph.processes["ProcessStructures/Main/Processes/..."], graph.edges, graph.findings
    graph.to_canonical()                   # section 17.9, as JSON
    check_bound(graph, reading)            # the rules that need the processes' bound capabilities

Processes, edges and guards are named by their idShort path from the submodel, as capabilities are (section 15). A Guard's
terms are read by the reader of the execution model, so they are what a capability's would be. What needs the resources'
capabilities (an outcome the bound capability has) is ``check_bound``'s. Occupying and Releasing are processes like any
other (section 17.4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from math import prod
from typing import Optional

from aas_model import constants as c

from modplan.execution.model import And, Effect, Exists, Finding, ForAll, Not, OneOf, Or, When, compact
from modplan.execution.read import _Reader, _children as _collection_children, _named, _sid, _supplemental
from modplan.execution.vocabulary import Vocabulary

STRUCTURE = "https://smartproductionlab.aau.dk/ProcessStructure"
PROCESS_STRUCTURES = "https://smartproductionlab.aau.dk/ProcessStructures/1/0/Submodel"      # the graphs' submodel (D77)
PROCESS_STRUCTURE = f"{STRUCTURE}/3/0"                          # one graph, a collection in it
PROCESS_STRUCTURE_2 = f"{STRUCTURE}/2/0/Submodel"         # a submodel per graph, before D77: refused
PROCESS_STRUCTURE_1 = f"{STRUCTURE}/1/0/Submodel"          # nested (D52), before D54: refused
PROCESSES, PROCESS = f"{STRUCTURE}/Processes/1/0", f"{STRUCTURE}/Process/1/0"
PRECEDES_SET, PRECEDES = f"{STRUCTURE}/PrecedesSet/1/0", f"{STRUCTURE}/Precedes/1/0"
OUTCOME, CONDITION, RELATION = (f"{STRUCTURE}/Precedes/{n}/1/0" for n in ("Outcome", "Condition", "Relation"))
START_TO_START, END_TO_END = "StartToStart", "EndToEnd"      # a Relation's values; an edge without one: end to start
GUARDS, GUARD = f"{STRUCTURE}/Guards/1/0", f"{STRUCTURE}/Guard/1/0"
REFINES = f"{STRUCTURE}/Refines/1/0"
JOIN, ANY, ALL = f"{STRUCTURE}/Process/Join/1/0", "Any", "All"
JOIN_RUNS = 4096                                          # combinations of outcomes a Join is judged by (section 17.8)
BINDINGS = "https://smartproductionlab.aau.dk/ProcessBindings/1/0/Submodel"     # before D53: no longer read or written
ROLES, ROLE = f"{STRUCTURE}/Roles/1/0", f"{STRUCTURE}/Role/1/0"
ROLE_TYPE, ROLE_ONLY, ROLE_DISTINCT = (f"{STRUCTURE}/Role/{n}/1/0" for n in ("Type", "Only", "DistinctFrom"))
BINDING = f"{STRUCTURE}/Binding/1/0"
BINDING_RESOURCE, BINDING_SUBJECTS, BINDING_SUBJECT, BINDING_INPUTS, BINDING_INPUT = (
    f"{STRUCTURE}/Binding/{n}/1/0" for n in ("Resource", "Subjects", "Subject", "Inputs", "Input"))
SUBJECT_ROLE, SUBJECT_PATH = f"{STRUCTURE}/Binding/Subject/Role/1/0", f"{STRUCTURE}/Binding/Subject/Path/1/0"
INPUT_NAME, INPUT_VARIABLE, INPUT_VALUE, INPUT_SOURCE = (f"{STRUCTURE}/Binding/Input/{n}/1/0"
                                                         for n in ("Name", "Variable", "Value", "SourceElement"))

GRAPH_SEVERITIES = {
    "graph.leaf": "error", "graph.precedes": "error", "graph.cycle": "error", "graph.guard": "error",
    "graph.guard-outcome": "error", "graph.guard-condition": "error", "graph.binding": "error", "graph.version": "error",
    "graph.join": "error", "graph.relation": "error",
}


# ── The reading ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Edge:
    """A Precedes between two processes: first ends before second starts; guarded by an Outcome of first's capability or
    by a Guard (``condition``, its path). With a ``relation`` (17.1, D82) it orders other ends of the two: START_TO_START,
    second starts once first has started; END_TO_END, second ends once first has ended."""
    path: str
    first: str
    second: str
    outcome: Optional[str] = None
    condition: Optional[str] = None
    relation: Optional[str] = None

    @property
    def guarded(self) -> bool:
        return self.outcome is not None or self.condition is not None

    def to_canonical(self) -> dict:
        found = {"first": self.first, "second": self.second}
        if self.outcome is not None:
            found["outcome"] = compact(self.outcome)
        if self.condition is not None:
            found["condition"] = self.condition
        if self.relation is not None:
            found["relation"] = self.relation
        return found


@dataclass(frozen=True)
class Terms:
    """A Guard: its subjects and its condition terms, read as a capability's."""
    path: str
    subjects: tuple = ()
    terms: tuple = ()

    def to_canonical(self) -> dict:
        return {"subjects": [s.to_canonical() for s in self.subjects], "terms": [t.to_canonical() for t in self.terms]}


Keys = tuple[tuple[str, str], ...]          # a model reference's keys, (type, value) each


@dataclass(frozen=True)
class Input:
    """A value handed to an input of the leaf's SkillInvocation: a constant (``value``, what the planner resolved) or a product's
    element (``source``), for the Operation's variable at ``variable`` in the resource's AAS (``<submodel idShort>#<path>``)."""
    name: str
    variable: str = ""
    value: Optional[str] = None
    source: Keys = ()

    def to_canonical(self) -> dict:
        found = {"name": self.name, "variable": self.variable}
        if self.value is not None:
            found["value"] = self.value
        if self.source:
            found["source"] = _render(self.source)
        return found


@dataclass(frozen=True)
class BoundSubject:
    """What a run-time subject of the leaf's capability is: the instance filling ``role``, or the element at ``path`` in
    its AAS (``<submodel idShort>#<idShort path>``)."""
    role: str
    path: Optional[str] = None

    def to_canonical(self) -> dict:
        return {"role": self.role, **({"path": self.path} if self.path else {})}


@dataclass(frozen=True)
class Binding:
    """Who runs a leaf, the ``role`` whose instance does (D53), and with what: ``subjects`` (the capability's subject index
    -> a BoundSubject) and the ``inputs`` handed to its SkillInvocation."""
    role: str
    subjects: tuple[tuple[int, BoundSubject], ...] = ()
    inputs: tuple[Input, ...] = ()

    def to_canonical(self) -> dict:
        found: dict = {"role": self.role}
        if self.subjects:
            found["subjects"] = {str(i): s.to_canonical() for i, s in self.subjects}
        if self.inputs:
            found["inputs"] = [i.to_canonical() for i in self.inputs]
        return found


@dataclass(frozen=True)
class Role:
    """A resource the process needs (D53): its ``type`` (the type AAS its instances are derived from), the instances it is
    restricted to (``only``) and the roles it must be another instance than (``distinct_from``)."""
    name: str
    type: Optional[str] = None
    only: tuple[str, ...] = ()
    distinct_from: tuple[str, ...] = ()

    def to_canonical(self) -> dict:
        found: dict = {}
        if self.type:
            found["type"] = self.type
        if self.only:
            found["only"] = list(self.only)
        if self.distinct_from:
            found["distinctFrom"] = sorted(self.distinct_from)
        return found


def _render(keys: Keys) -> str:
    """A reference as the canonical reading writes it: an AAS's id, else the element's identity (``<submodel>#<path>``)."""
    if not keys:
        return ""
    if keys[0][0] == "AssetAdministrationShell":
        return keys[0][1]
    from modplan.execution.model import element_identity
    return element_identity(keys[0][1], [v for _, v in keys[1:]])


@dataclass(frozen=True)
class Process:
    """A process of the graph: the capability it requires, its binding (D53), the product step it refines, if any, and
    whether it needs one of the edges into it to be true or ``All`` (its ``join``, None where it states none: one)."""
    path: str
    capability: Optional[str] = None
    binding: Optional[Binding] = None
    refines: Optional[str] = None
    join: Optional[str] = None

    def runs(self, edges: list[bool]) -> bool:
        """Whether it runs once the edges into it are decided (section 17.2 (3)); else it is skipped."""
        return not edges or (all(edges) if self.join == ALL else any(edges))

    def to_canonical(self) -> dict:
        found: dict = {}
        if self.capability is not None:
            found["capability"] = compact(self.capability)
        if self.binding is not None:
            found["binding"] = self.binding.to_canonical()
        if self.refines is not None:
            found["refines"] = self.refines
        if self.join is not None:
            found["join"] = self.join
        return found


@dataclass(frozen=True)
class Graph:
    aas: str
    submodel: str
    name: str                                               # its path, ``<submodel idShort>/<structure>``: the paths start with it
    processes: dict = field(default_factory=dict)           # path -> Process
    edges: tuple[Edge, ...] = ()
    guards: dict = field(default_factory=dict)              # path -> Terms
    findings: tuple[Finding, ...] = ()
    roles: dict = field(default_factory=dict)               # name -> Role

    @property
    def structure(self) -> str:
        """The structure's idShort in its submodel."""
        return self.name.rsplit("/", 1)[-1]

    def after(self) -> dict[str, set]:
        """Each process -> the processes an edge leads to from it."""
        found: dict[str, set] = {}
        for e in self.edges:
            found.setdefault(e.first, set()).add(e.second)
        return found

    def before(self, first: str, second: str, ends: tuple[str, str] = ("end", "start")) -> bool:
        """Whether ``first`` ends before ``second`` starts by the order, whatever each edge's relation; ``ends``: which
        end of each is meant instead, ``start`` or ``end``."""
        after: dict[tuple, list] = {(p, "start"): [(p, "end")] for p in self.processes}
        for e in self.edges:
            of, to = {START_TO_START: ("start", "start"), END_TO_END: ("end", "end")}.get(e.relation, ("end", "start"))
            after.setdefault((e.first, of), []).append((e.second, to))
        stack, seen, goal = [(first, ends[0])], set(), (second, ends[1])
        while stack:
            for m in after.get(stack.pop(), ()):
                if m == goal:
                    return True
                if m not in seen:
                    seen.add(m)
                    stack.append(m)
        return False

    def bound(self, path: str) -> Optional[Binding]:
        """The binding of the process at ``path`` where it names a role the graph has (and its subjects too), else None."""
        process = self.processes.get(path)
        binding = process.binding if process is not None else None
        if binding is None or binding.role not in self.roles or any(s.role not in self.roles for _, s in binding.subjects):
            return None
        return binding

    def leaves_of(self, role: str) -> list[str]:
        """The processes the instance filling ``role`` runs."""
        return sorted(p for p, n in self.processes.items() if n.binding is not None and n.binding.role == role)

    def to_canonical(self) -> dict:
        found = {"aas": self.aas,
                 "processes": {path: p.to_canonical() for path, p in sorted(self.processes.items())},
                 "precedes": [e.to_canonical() for e in sorted(self.edges, key=lambda e: (e.first, e.second, e.path))]}
        if self.guards:
            found["guards"] = {path: g.to_canonical() for path, g in sorted(self.guards.items())}
        if self.roles:
            found["roles"] = {name: role.to_canonical() for name, role in sorted(self.roles.items())}
        return found


@dataclass(frozen=True)
class GraphReading:
    graphs: tuple[Graph, ...]
    findings: tuple[Finding, ...]

    @property
    def graph(self) -> Optional[Graph]:
        return self.graphs[0] if len(self.graphs) == 1 else None

    def to_canonical(self) -> dict:
        """Section 17.9: graphs keyed by their path (by their identity where two have the same), findings sorted."""
        names = [g.name for g in self.graphs]
        unique = len(set(names)) == len(names)
        return {"graphs": {(name if unique else f"{g.submodel}#{g.structure}"): g.to_canonical() for name, g in zip(names, self.graphs)},
                "findings": [f.to_canonical() for f in sorted(self.findings, key=lambda f: (f.path, f.code))]}


def read_graph(environment: dict, vocabulary: Optional[Vocabulary] = None) -> GraphReading:
    """The process graphs of an AAS environment (each structure of a ProcessStructures with its roles and its processes'
    bindings), with the findings of the graph's own rules and of the reader of the execution model in its Guards. A
    ProcessStructure that is a submodel (2.0, before D77; 1.0, before D54) is refused [`graph.version`]."""
    reader = _GraphReader(environment, Vocabulary.default() if vocabulary is None else vocabulary)
    graphs = tuple(reader.graph(s, one) for s in reader.submodels.values() if _sid(s) == PROCESS_STRUCTURES
                   for one in s.get("submodelElements") or () if _sid(one) == PROCESS_STRUCTURE)
    old = [Finding("graph.version", s.get("idShort", ""), GRAPH_SEVERITIES["graph.version"])
           for s in reader.submodels.values() if _sid(s) in (PROCESS_STRUCTURE_1, PROCESS_STRUCTURE_2)]
    findings = sorted(set(reader.findings) | {f for g in graphs for f in g.findings} | set(old), key=lambda f: (f.path, f.code))
    return GraphReading(graphs, tuple(findings))


# ── Reading the AAS JSON ──────────────────────────────────────────────────────

def _statements(element: dict) -> list[dict]:
    if element.get("modelType") == "AnnotatedRelationshipElement":
        return element.get("annotations") or []
    return _collection_children(element)


def _one(element: dict, semantic_id: str) -> Optional[dict]:
    return next((child for child in _statements(element) if _sid(child) == semantic_id), None)


def _all(element: dict, semantic_id: str) -> list[dict]:
    return [child for child in _statements(element) if _sid(child) == semantic_id]


def _keys(reference: Optional[dict]) -> list[dict]:
    return (reference or {}).get("keys") or []


class _GraphReader(_Reader):
    def __init__(self, environment: dict, vocabulary: Vocabulary):
        super().__init__(environment, vocabulary)
        self.local: list[Finding] = []

    def report(self, code: str, path: str) -> None:
        self.local.append(Finding(code, path, GRAPH_SEVERITIES.get(code, "")))

    @staticmethod
    def _step(node: dict, value: str) -> tuple[Optional[dict], str]:
        """As the reader's, and into a relationship's annotations."""
        if node.get("modelType") == "AnnotatedRelationshipElement":
            return next((child for child in _statements(node) if child.get("idShort") == value), None), value
        return _Reader._step(node, value)

    @staticmethod
    def in_collection(reference: Optional[dict], at: tuple[str, str], collection: str) -> Optional[str]:
        """The idShort of the element of ``collection`` of the structure ``at`` (submodel id, its idShort) a model reference
        names; None where it names anything else, another structure's element too."""
        keys = [k.get("value") for k in _keys(reference)]
        if (reference or {}).get("type") != "ModelReference" or len(keys) != 4 or tuple(keys[:3]) != (*at, collection):
            return None
        return keys[3]

    @staticmethod
    def shell(reference: Optional[dict]) -> Optional[str]:
        keys = _keys(reference)
        return keys[0]["value"] if len(keys) == 1 and keys[0].get("type") == "AssetAdministrationShell" else None

    def graph(self, submodel: dict, structure: dict) -> Graph:
        self.local = []
        name = f"{submodel.get('idShort', '')}/{structure.get('idShort', '')}"
        at = (submodel["id"], structure.get("idShort", ""))
        top = _statements(structure)
        processes_sm = next((e for e in top if _sid(e) == PROCESSES), None)
        precedes_sm = next((e for e in top if _sid(e) == PRECEDES_SET), None)
        guards_sm = next((e for e in top if _sid(e) == GUARDS), None)
        roles_sm = next((e for e in top if _sid(e) == ROLES), None)
        processes = {}
        for element in _all(processes_sm or {}, PROCESS):
            path = f"{name}/Processes/{element.get('idShort')}"
            capability = None                         # the meaning of the Capability in the RequiredCapability
            for container in _statements(element):
                if container.get("modelType") == "SubmodelElementCollection":
                    found = next((x for x in _statements(container) if x.get("modelType") == "Capability"), None)
                    if found is not None:
                        capability = next(iter(_supplemental(found)), "")
            refines, binding, join = (_one(element, sid) for sid in (REFINES, BINDING, JOIN))
            processes[path] = Process(
                path, capability, self.binding(at, binding) if binding is not None else None,
                self.identity_of_keys(_keys(refines.get("value"))) if refines and _keys(refines.get("value")) else None,
                str(join.get("value")) if join is not None else None)
        guards = {f"{name}/Guards/{g.get('idShort')}": self.terms(submodel, g, f"{name}/Guards/{g.get('idShort')}")
                  for g in _all(guards_sm or {}, GUARD)}
        edges = tuple(self.edge(at, name, e, f"{name}/Precedes/{e.get('idShort')}")
                      for e in sorted(_all(precedes_sm or {}, PRECEDES), key=lambda e: e.get("idShort", "")))
        roles = self.roles(at, roles_sm) if roles_sm is not None else {}
        graph = Graph(self.owner(submodel["id"]), submodel["id"], name, processes, edges, guards, roles=roles)
        _check(graph, {e.path: e for e in edges}, {p: e for p, e in zip(
            (f"{name}/Precedes/{e.get('idShort')}" for e in _all(precedes_sm or {}, PRECEDES)),
            _all(precedes_sm or {}, PRECEDES))}, self.report)
        from dataclasses import replace
        return replace(graph, findings=tuple(sorted(set(self.local), key=lambda f: (f.path, f.code))))

    def edge(self, at: tuple[str, str], name: str, element: dict, path: str) -> Edge:
        first, second = (self.in_collection(element.get(k), at, "Processes") for k in ("first", "second"))
        outcome, condition, relation = (_one(element, sid) for sid in (OUTCOME, CONDITION, RELATION))
        outcome_iri = _keys(outcome.get("value"))[0]["value"] if outcome and _keys(outcome.get("value")) else None
        guard = self.in_collection(condition.get("value"), at, "Guards") if condition else None
        return Edge(path, f"{name}/Processes/{first}" if first else "", f"{name}/Processes/{second}" if second else "",
                    outcome=outcome_iri, condition=(f"{name}/Guards/{guard}" if guard else "") if condition else None,
                    relation=str(relation.get("value", "")) if relation else None)

    def terms(self, submodel: dict, element: dict, path: str) -> Terms:
        context = self._context(submodel, element, path)
        before = len(self.findings)
        terms = self._direct(element, path, context, skip=(c.EXECUTION_SUBJECTS,))
        for finding in self.findings[before:]:
            self.local.append(finding)
        del self.findings[before:]
        return Terms(path, self._subjects(element, path), terms)

    def role_name(self, reference: Optional[dict], at: tuple[str, str]) -> Optional[str]:
        """The name of the role a model reference names (``Roles/<name>`` of the structure ``at``), or None."""
        return self.in_collection(reference, at, "Roles")

    def roles(self, at: tuple[str, str], roles: dict) -> dict[str, Role]:
        found: dict[str, Role] = {}
        for role in _statements(roles):
            if _sid(role) != ROLE:
                continue
            kind, only, distinct = (_one(role, sid) for sid in (ROLE_TYPE, ROLE_ONLY, ROLE_DISTINCT))
            name = role.get("idShort", "")
            found[name] = Role(
                name, self.shell(kind.get("value")) if kind else None,
                tuple(s for s in (self.shell(i.get("value")) for i in _statements(only or {})) if s),
                tuple(r for r in (self.role_name(i.get("value"), at) for i in _statements(distinct or {})) if r))
        return found

    def binding(self, at: tuple[str, str], element: dict) -> Binding:
        """A process's Binding; a role it names that is not one of the roles leaves it unbound (``Graph.bound``)."""
        resource = _one(element, BINDING_RESOURCE)
        role = (self.role_name(resource.get("value"), at) if resource else None) or ""
        subjects = []
        for item in _statements(_one(element, BINDING_SUBJECTS) or {}):
            name = item.get("idShort", "")
            if _sid(item) != BINDING_SUBJECT or not (name.startswith("Subject_") and name[8:].isdigit()):
                continue
            of, path = _one(item, SUBJECT_ROLE), _one(item, SUBJECT_PATH)
            subjects.append((int(name[8:]), BoundSubject((self.role_name(of.get("value"), at) if of else None) or "",
                                                          str(path.get("value")) if path and path.get("value") else None)))
        inputs = []
        for item in _statements(_one(element, BINDING_INPUTS) or {}):
            if _sid(item) != BINDING_INPUT:
                continue
            name, variable, value, source = (_one(item, sid) for sid in (INPUT_NAME, INPUT_VARIABLE, INPUT_VALUE, INPUT_SOURCE))
            inputs.append(Input(str((name or {}).get("value", "")), str((variable or {}).get("value", "")),
                                value.get("value") if value is not None else None,
                                tuple((k["type"], k["value"]) for k in _keys((source or {}).get("value")))))
        return Binding(role, tuple(sorted(subjects)), tuple(inputs))



# ── The rules the graph alone decides (section 17.8) ──────────────────────────

def _check(graph: Graph, edges: dict, elements: dict, report) -> None:
    if not graph.processes:
        report("graph.leaf", graph.name)
    for path, process in graph.processes.items():
        if not process.capability:
            report("graph.leaf", path)
        elif graph.bound(path) is None:
            report("graph.binding", path)
    order: dict[str, set] = {p: set() for p in graph.processes}
    sound = True                                        # the edges: whether the joins can be judged
    for path, edge in edges.items():
        if edge.first not in graph.processes or edge.second not in graph.processes or edge.first == edge.second:
            report("graph.precedes", path)
            sound = False
            continue
        order[edge.first].add(edge.second)
        annotated = elements[path].get("modelType") == "AnnotatedRelationshipElement"
        if edge.relation is not None:                   # between other ends: it has no guard
            if edge.relation not in (START_TO_START, END_TO_END) or edge.guarded:
                report("graph.relation", path)
                sound = False
        elif annotated and (edge.outcome is None) == (edge.condition is None):
            report("graph.guard", path)                 # guarded: by an Outcome or a Condition, one of them
            sound = False
        if edge.condition is not None and edge.condition not in graph.guards:
            report("graph.guard-condition", path)
            sound = False
    if _cyclic(order):
        report("graph.cycle", graph.name)
        sound = False
    for path, edge in edges.items():                    # second waits at its end only for what is on its way by then
        if sound and edge.relation == END_TO_END and not graph.before(edge.first, edge.second, ("start", "start")):
            report("graph.relation", path)
    for path, process in graph.processes.items():
        if process.join not in (None, ANY, ALL) or (sound and _join_missing(graph, path)):
            report("graph.join", path)


def _join_missing(graph: Graph, path: str) -> bool:
    """Whether the process at ``path`` has to state a Join and does not (section 17.8): what is decided before it can make
    the edges into it true in more than one way, neither always all of them nor always exactly one."""
    into: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        if edge.relation != END_TO_END:                  # it decides nothing at second's start
            into.setdefault(edge.second, []).append(edge)
    if graph.processes[path].join is not None or len(into.get(path, ())) < 2:
        return False
    before: list[str] = []                               # the processes before it, each after those before itself

    def visit(p: str) -> None:
        for edge in into.get(p, ()):
            if edge.first not in before:
                visit(edge.first)
        if p != path:
            before.append(p)

    visit(path)
    options: dict[tuple, list] = {}                      # (process, None): its outcome; (process, guard): whether it holds
    for edge in (e for p in (*before, path) for e in into.get(p, ())):
        if edge.outcome is not None:
            named = options.setdefault((edge.first, None), [None])      # None: an outcome no guard names
            if edge.outcome not in named:
                named.append(edge.outcome)
        elif edge.condition is not None:
            options[edge.first, edge.condition] = [True, False]
    if prod(len(o) for o in options.values()) > JOIN_RUNS:
        return True
    counts = set()
    for run in product(*options.values()):
        decided, ran = dict(zip(options, run)), {}

        def true(edge: Edge) -> bool:
            if not ran[edge.first]:
                return False
            if edge.outcome is not None:
                return decided[edge.first, None] == edge.outcome
            return edge.condition is None or decided[edge.first, edge.condition]

        for p in before:
            ran[p] = graph.processes[p].runs([true(e) for e in into.get(p, ())])
        counts.add(sum(true(e) for e in into[path]))
    counts.discard(0)
    return not (counts <= {1} or counts <= {len(into[path])})


def _cyclic(order: dict[str, set]) -> bool:
    state: dict[str, int] = {}

    def visit(n: str) -> bool:
        state[n] = 1
        for m in order.get(n, ()):
            if state.get(m) == 1 or (state.get(m) is None and visit(m)):
                return True
        state[n] = 2
        return False

    return any(state.get(n) is None and visit(n) for n in order)


# ── The rules that need the bound capabilities (section 17.8) ─────────────────

def check_bound(graph: Graph, reading, envs=None) -> tuple[Finding, ...]:
    """The rule of section 17.8 that needs the processes' bound capabilities (``reading``: read() of the resources' AASs;
    ``envs``: their environments, for the roles' candidates, D53): an Outcome guard names an Outcome of first's capability on
    every instance that may fill its role [`graph.guard-outcome`]. A process whose role has no candidate known (no ``envs``
    and no Only) is not judged."""
    from modplan.execution.roles import candidates
    capabilities = {}
    for capability in reading.capabilities:
        capabilities.setdefault((capability.aas, capability.meaning), capability)
    found: list[Finding] = []

    def offered(path: str) -> Optional[list]:
        """The capabilities that may run the process at ``path``, or None where they are not known."""
        process = graph.processes.get(path)
        binding = graph.bound(path)
        if process is None or binding is None:
            return None
        role = graph.roles[binding.role]
        aases = candidates(graph, binding.role, envs, reading) if envs is not None else role.only
        offers = [capabilities.get((aas, process.capability)) for aas in aases]
        return None if not offers or None in offers else offers

    for edge in graph.edges:
        if edge.outcome is None:
            continue
        those = offered(edge.first)
        if those is not None and any(edge.outcome not in _outcomes(c) for c in those):
            found.append(Finding("graph.guard-outcome", edge.path, GRAPH_SEVERITIES["graph.guard-outcome"]))
    return tuple(sorted(set(found), key=lambda f: (f.path, f.code)))


def _flat(terms):
    """Every term below ``terms``: through And, Or, Not, the quantifiers, When and the Outcomes of a OneOf."""
    for term in terms:
        yield term
        if isinstance(term, (And, Or)):
            yield from _flat(term.terms)
        elif isinstance(term, Not):
            yield from _flat((term.term,))
        elif isinstance(term, (Exists, ForAll)):
            yield from _flat(term.body)
        elif isinstance(term, When):
            yield from _flat(term.condition + term.then)
        elif isinstance(term, OneOf):
            for outcome in term.outcomes:
                yield from _flat(outcome.effects)


def _outcomes(capability) -> set:
    return {o.meaning for t in _flat(capability.start + capability.end) if isinstance(t, OneOf) for o in t.outcomes}


def _changed(capability) -> set:
    """The properties the capability's effects change (its Start, During and End, an Outcome's included)."""
    return {t.fluent.property for t in _flat(capability.start + capability.during + capability.end)
            if isinstance(t, Effect) and t.fluent is not None}
