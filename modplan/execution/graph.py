"""The reader of the process graph (``docs/execution-model.md`` of aas-model, section 17): a Process AAS's ProcessStructure
with its roles and the bindings of its leaves (17.5, D53), and the findings where it breaks a rule of section 17.8 that the
graph alone decides.

    graphs = read_graph(environment)       # one per ProcessStructure of the environment
    graph.nodes["ProcessStructure/EntryNode/..."], graph.findings
    graph.to_canonical()                   # section 17.9, as JSON
    check_bound(graph, reading)            # the rules that need the leaves' bound capabilities

Nodes are named by their idShort path from the submodel, as capabilities are (section 15). A Guard's and an Until's
terms are read by the reader of the execution model, so they are what a capability's would be. What needs the
resources' capabilities (an outcome the bound capability has, an Until an effect can change) is ``check_bound``'s.
Occupying and Releasing are leaves like any other (section 17.4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from aas_model import constants as c

from modplan.execution.model import And, Effect, Exists, Finding, ForAll, Not, OneOf, Or, When, compact
from modplan.execution.read import _Reader, _children as _collection_children, _named, _sid, _supplemental
from modplan.execution.vocabulary import Vocabulary

STRUCTURE = "https://smartproductionlab.aau.dk/ProcessStructure"
PROCESS_STRUCTURE = f"{STRUCTURE}/1/0/Submodel"
NODE = "https://admin-shell.io/idta/HierarchicalStructures/Node/1/0"
ENTRY_NODE = "https://admin-shell.io/idta/HierarchicalStructures/EntryNode/1/0"
PRECEDES = f"{STRUCTURE}/Precedes/1/0"
OUTCOME, LEAF, CONDITION = (f"{STRUCTURE}/Precedes/{n}/1/0" for n in ("Outcome", "Leaf", "Condition"))
GUARD = f"{STRUCTURE}/Guard/1/0"
COMPOSITION = f"{STRUCTURE}/Composition/1/0"
REPEAT, COUNT, COUNT_FROM, UNTIL = (f"{STRUCTURE}/Repeat{n}/1/0" for n in ("", "/Count", "/CountFrom", "/Until"))
ONLY_IF, ONLY_IF_PARAMETER, ONLY_IF_EQUALS = (f"{STRUCTURE}/OnlyIf{n}/1/0" for n in ("", "/Parameter", "/Equals"))
PROCESS_TYPE, REFINES = f"{STRUCTURE}/ProcessType/1/0", f"{STRUCTURE}/Refines/1/0"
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
    "graph.leaf": "error", "graph.precedes-siblings": "error", "graph.cycle": "error", "graph.guard-outcome": "error",
    "graph.guard-condition": "error", "graph.until": "warning", "graph.alternatives": "error", "graph.binding": "error",
}


# ── The reading ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Edge:
    """A Precedes between two children of a node; guarded by an Outcome of a leaf's capability or by a Guard."""
    path: str
    first: str
    second: str
    outcome: Optional[str] = None
    leaf: Optional[str] = None
    condition: Optional[str] = None

    @property
    def guarded(self) -> bool:
        return self.outcome is not None or self.condition is not None

    def to_canonical(self) -> dict:
        found = {"first": self.first, "second": self.second}
        if self.outcome is not None:
            found.update(outcome=compact(self.outcome), leaf=self.leaf)
        if self.condition is not None:
            found["condition"] = self.condition
        return found


@dataclass(frozen=True)
class Terms:
    """A Guard or an Until: its subjects and its condition terms, read as a capability's."""
    path: str
    subjects: tuple = ()
    terms: tuple = ()

    def to_canonical(self) -> dict:
        return {"subjects": [s.to_canonical() for s in self.subjects], "terms": [t.to_canonical() for t in self.terms]}


@dataclass(frozen=True)
class Repeat:
    count: Optional[int] = None
    count_from: Optional[str] = None
    until: Optional[Terms] = None

    def to_canonical(self) -> dict:
        found = {}
        if self.count is not None:
            found["count"] = self.count
        if self.count_from is not None:
            found["countFrom"] = self.count_from
        if self.until is not None:
            found["until"] = self.until.to_canonical()
        return found


Keys = tuple[tuple[str, str], ...]          # a model reference's keys, (type, value) each


@dataclass(frozen=True)
class Input:
    """A value handed to an input of the leaf's Call: a constant (``value``, what the planner resolved) or a product's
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
    -> a BoundSubject) and the ``inputs`` handed to its Call."""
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
class Node:
    path: str
    children: tuple[str, ...] = ()
    edges: tuple[Edge, ...] = ()
    guards: tuple[tuple[str, Terms], ...] = ()
    alternatives: bool = False
    repeat: Optional[Repeat] = None
    only_if: Optional[tuple[str, str]] = None
    capability: Optional[str] = None
    binding: Optional[Binding] = None
    refines: Optional[str] = None
    process_type: Optional[str] = None

    @property
    def leaf(self) -> bool:
        return not self.children

    def to_canonical(self) -> dict:
        found: dict = {"kind": "leaf" if self.leaf else "composite"}
        if self.children:
            found["children"] = list(self.children)
        if self.edges:
            found["edges"] = [e.to_canonical() for e in self.edges]
        if self.guards:
            found["guards"] = {name: g.to_canonical() for name, g in self.guards}
        if self.alternatives:
            found["composition"] = "alternatives"
        if self.repeat is not None:
            found["repeat"] = self.repeat.to_canonical()
        if self.only_if is not None:
            found["onlyIf"] = {"parameter": self.only_if[0], "equals": self.only_if[1]}
        if self.capability is not None:
            found["capability"] = compact(self.capability)
        if self.binding is not None:
            found["binding"] = self.binding.to_canonical()
        if self.refines is not None:
            found["refines"] = self.refines
        if self.process_type is not None:
            found["processType"] = self.process_type
        return found


@dataclass(frozen=True)
class Graph:
    aas: str
    submodel: str
    root: str
    nodes: dict = field(default_factory=dict)
    findings: tuple[Finding, ...] = ()
    roles: dict = field(default_factory=dict)               # name -> Role (the EntryNode's)

    def parent(self, path: str) -> Optional[str]:
        return next((n.path for n in self.nodes.values() if path in n.children), None)

    def ancestors(self, path: str) -> list[str]:
        found, at = [], self.parent(path)
        while at is not None:
            found.append(at)
            at = self.parent(at)
        return found

    def inside(self, path: str, node: str) -> bool:
        """Whether ``path`` is ``node`` or lies below it."""
        return path == node or path.startswith(node + "/") and path in self.nodes

    def before(self, first: str, second: str) -> bool:
        """Whether ``first`` ends before ``second`` starts by the order: a Precedes path between them, or between the
        children of one node that contain them."""
        a = [first, *self.ancestors(first)]
        b = [second, *self.ancestors(second)]
        for x in a:
            parent = self.parent(x)
            y = next((n for n in b if parent is not None and self.parent(n) == parent), None)
            if y is None or y == x:
                continue
            after = {}
            for e in self.nodes[parent].edges:
                after.setdefault(e.first, set()).add(e.second)
            stack, seen = [x], set()
            while stack:
                n = stack.pop()
                for m in after.get(n, ()):
                    if m == y:
                        return True
                    if m not in seen:
                        seen.add(m)
                        stack.append(m)
            return False
        return False

    def bound(self, path: str) -> Optional[Binding]:
        """The binding of the leaf at ``path`` where it names a role the graph has (and its subjects too), else None."""
        node = self.nodes.get(path)
        binding = node.binding if node is not None and node.leaf else None
        if binding is None or binding.role not in self.roles or any(s.role not in self.roles for _, s in binding.subjects):
            return None
        return binding

    def leaves_of(self, role: str) -> list[str]:
        """The leaves the instance filling ``role`` runs."""
        return sorted(p for p, n in self.nodes.items() if n.leaf and n.binding is not None and n.binding.role == role)

    def to_canonical(self) -> dict:
        found = {"aas": self.aas, "root": self.root,
                 "nodes": {path: node.to_canonical() for path, node in sorted(self.nodes.items())}}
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
        """Section 17.9: graphs keyed by the submodel's idShort (by its id where two have the same), findings sorted."""
        names = [g.root.split("/")[0] for g in self.graphs]
        unique = len(set(names)) == len(names)
        return {"graphs": {(name if unique else g.submodel): g.to_canonical() for name, g in zip(names, self.graphs)},
                "findings": [f.to_canonical() for f in sorted(self.findings, key=lambda f: (f.path, f.code))]}


def read_graph(environment: dict, vocabulary: Optional[Vocabulary] = None) -> GraphReading:
    """The process graphs of an AAS environment (each ProcessStructure with its roles and its leaves' bindings), with the findings of
    the graph's own rules and of the reader of the execution model in its Guards and Untils."""
    reader = _GraphReader(environment, Vocabulary.default() if vocabulary is None else vocabulary)
    graphs = tuple(reader.graph(s) for s in reader.submodels.values() if _sid(s) == PROCESS_STRUCTURE)
    findings = sorted(set(reader.findings) | {f for g in graphs for f in g.findings}, key=lambda f: (f.path, f.code))
    return GraphReading(graphs, tuple(findings))


# ── Reading the AAS JSON ──────────────────────────────────────────────────────

def _statements(element: dict) -> list[dict]:
    if element.get("modelType") == "Entity":
        return element.get("statements") or []
    if element.get("modelType") == "AnnotatedRelationshipElement":
        return element.get("annotations") or []
    return _collection_children(element)


def _one(element: dict, semantic_id: str) -> Optional[dict]:
    return next((child for child in _statements(element) if _sid(child) == semantic_id), None)


def _all(element: dict, semantic_id: str) -> list[dict]:
    return [child for child in _statements(element) if _sid(child) == semantic_id]


def _is_node(element: dict) -> bool:
    return element.get("modelType") == "Entity" and _sid(element) in (NODE, ENTRY_NODE)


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
        """As the reader's, and into an Entity's statements and a relationship's annotations (a Guard below a node)."""
        if node.get("modelType") in ("Entity", "AnnotatedRelationshipElement"):
            return next((child for child in _statements(node) if child.get("idShort") == value), None), value
        return _Reader._step(node, value)

    def node_path(self, reference: Optional[dict], submodel: dict) -> Optional[str]:
        """The path of the node (or Guard) a model reference into ``submodel`` names, or None."""
        keys = _keys(reference)
        if not keys or reference.get("type") != "ModelReference" or keys[0].get("value") != submodel["id"]:
            return None
        return "/".join([submodel.get("idShort", ""), *(k["value"] for k in keys[1:])])

    @staticmethod
    def shell(reference: Optional[dict]) -> Optional[str]:
        keys = _keys(reference)
        return keys[0]["value"] if len(keys) == 1 and keys[0].get("type") == "AssetAdministrationShell" else None

    def graph(self, submodel: dict) -> Graph:
        self.local = []
        name = submodel.get("idShort", "")
        entry = next((e for e in submodel.get("submodelElements") or () if _sid(e) == ENTRY_NODE), None)
        nodes: dict[str, Node] = {}
        elements: dict[str, dict] = {}
        if entry is not None:
            self.walk(submodel, entry, f"{name}/{entry.get('idShort')}", nodes, elements)
        aas = self.owner(submodel["id"])
        roles = self.roles(submodel, entry) if entry is not None else {}
        for path, element in elements.items():
            found = _one(element, BINDING)
            if found is not None and path in nodes:
                nodes[path] = _replace(nodes[path], binding=self.binding(submodel, found))
        graph = Graph(aas, submodel["id"], f"{name}/{entry.get('idShort')}" if entry else name, nodes, roles=roles)
        _check(graph, elements, self.report)
        return Graph(graph.aas, graph.submodel, graph.root, nodes,
                     tuple(sorted(set(self.local), key=lambda f: (f.path, f.code))), roles)

    def walk(self, submodel: dict, element: dict, path: str, nodes: dict, elements: dict) -> None:
        elements[path] = element
        children = [child for child in _statements(element) if _is_node(child)]
        child_paths = tuple(sorted(f"{path}/{child.get('idShort')}" for child in children))
        edges = tuple(self.edge(submodel, e, f"{path}/{e.get('idShort')}")
                      for e in sorted(_all(element, PRECEDES), key=lambda e: e.get("idShort", "")))
        guards = tuple((g.get("idShort", ""), self.terms(submodel, g, f"{path}/{g.get('idShort')}"))
                       for g in sorted(_all(element, GUARD), key=lambda g: g.get("idShort", "")))
        composition = _one(element, COMPOSITION)
        repeat = _one(element, REPEAT)
        only_if = _one(element, ONLY_IF)
        capability = None                         # the meaning of the Capability in the leaf's RequiredCapability
        for container in _statements(element):
            if container.get("modelType") == "SubmodelElementCollection":
                found = next((x for x in _statements(container) if x.get("modelType") == "Capability"), None)
                if found is not None:
                    capability = next(iter(_supplemental(found)), "")
        refines = _one(element, REFINES)
        process_type = _one(element, PROCESS_TYPE)
        nodes[path] = Node(
            path, child_paths, edges, guards,
            alternatives=composition is not None and composition.get("value") == "Alternatives",
            repeat=self.repeat(submodel, repeat, f"{path}/{repeat.get('idShort')}") if repeat is not None else None,
            only_if=self.only_if(only_if) if only_if is not None else None,
            capability=capability,
            refines=self.identity_of_keys(_keys(refines.get("value"))) if refines and _keys(refines.get("value")) else None,
            process_type=process_type.get("value") if process_type else None)
        for child in children:
            self.walk(submodel, child, f"{path}/{child.get('idShort')}", nodes, elements)

    def edge(self, submodel: dict, element: dict, path: str) -> Edge:
        first, second = (self.node_path(element.get(k), submodel) for k in ("first", "second"))
        outcome, leaf, condition = (_one(element, sid) for sid in (OUTCOME, LEAF, CONDITION))
        outcome_iri = _keys(outcome.get("value"))[0]["value"] if outcome and _keys(outcome.get("value")) else None
        return Edge(path, first or "", second or "", outcome=outcome_iri,
                    leaf=self.node_path(leaf.get("value"), submodel) if leaf else None,
                    condition=self.node_path(condition.get("value"), submodel) or "" if condition else None)

    def terms(self, submodel: dict, element: dict, path: str) -> Terms:
        context = self._context(submodel, element, path)
        before = len(self.findings)
        terms = self._direct(element, path, context, skip=(c.EXECUTION_SUBJECTS,))
        for finding in self.findings[before:]:
            self.local.append(finding)
        del self.findings[before:]
        return Terms(path, self._subjects(element, path), terms)

    def repeat(self, submodel: dict, element: dict, path: str) -> Repeat:
        count, count_from, until = (_one(element, sid) for sid in (COUNT, COUNT_FROM, UNTIL))
        return Repeat(int(count["value"]) if count and str(count.get("value", "")).isdigit() else None,
                      self.identity_of_keys(_keys(count_from.get("value"))) if count_from and _keys(count_from.get("value")) else None,
                      self.terms(submodel, until, f"{path}/{until.get('idShort')}") if until else None)

    def only_if(self, element: dict) -> tuple[str, str]:
        parameter, equals = _one(element, ONLY_IF_PARAMETER), _one(element, ONLY_IF_EQUALS)
        keys = _keys(parameter.get("value")) if parameter else []
        return (self.identity_of_keys(keys) if keys else "", str(equals.get("value", "")) if equals else "")

    def role_name(self, reference: Optional[dict], submodel: dict) -> Optional[str]:
        """The name of the role a model reference names (``<EntryNode>/Roles/<name>`` of ``submodel``), or None."""
        keys = _keys(reference)
        if (len(keys) == 4 and keys[0].get("value") == submodel["id"] and keys[1].get("type") == "Entity"
                and keys[2].get("value") == "Roles"):
            return keys[3]["value"]
        return None

    def roles(self, submodel: dict, entry: dict) -> dict[str, Role]:
        found: dict[str, Role] = {}
        for role in _statements(_one(entry, ROLES) or {}):
            if _sid(role) != ROLE:
                continue
            kind, only, distinct = (_one(role, sid) for sid in (ROLE_TYPE, ROLE_ONLY, ROLE_DISTINCT))
            name = role.get("idShort", "")
            found[name] = Role(
                name, self.shell(kind.get("value")) if kind else None,
                tuple(s for s in (self.shell(i.get("value")) for i in _statements(only or {})) if s),
                tuple(r for r in (self.role_name(i.get("value"), submodel) for i in _statements(distinct or {})) if r))
        return found

    def binding(self, submodel: dict, element: dict) -> Binding:
        """A leaf's Binding; a role it names that is not one of the roles leaves it unbound (``Graph.bound``)."""
        resource = _one(element, BINDING_RESOURCE)
        role = (self.role_name(resource.get("value"), submodel) if resource else None) or ""
        subjects = []
        for item in _statements(_one(element, BINDING_SUBJECTS) or {}):
            name = item.get("idShort", "")
            if _sid(item) != BINDING_SUBJECT or not (name.startswith("Subject_") and name[8:].isdigit()):
                continue
            of, path = _one(item, SUBJECT_ROLE), _one(item, SUBJECT_PATH)
            subjects.append((int(name[8:]), BoundSubject((self.role_name(of.get("value"), submodel) if of else None) or "",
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


def _replace(node: Node, **changes) -> Node:
    from dataclasses import replace
    return replace(node, **changes)


# ── The rules the graph alone decides (section 17.8) ──────────────────────────

def _check(graph: Graph, elements: dict, report) -> None:
    nodes = graph.nodes
    for path, node in nodes.items():
        if path == graph.root:
            if not node.children:
                report("graph.leaf", path)
            continue
        if node.leaf and node.capability is None:
            report("graph.leaf", path)
        if not node.leaf and node.capability is not None:
            report("graph.leaf", path)
        if node.leaf and node.capability is not None and graph.bound(path) is None:
            report("graph.binding", path)
    for path, node in nodes.items():
        children = set(node.children)
        guards = {f"{path}/{name}" for name, _ in node.guards}
        order: dict[str, set] = {child: set() for child in children}
        for edge in node.edges:
            if edge.first not in children or edge.second not in children or edge.first == edge.second:
                report("graph.precedes-siblings", edge.path)
                continue
            order[edge.first].add(edge.second)
            if edge.outcome is not None and (edge.leaf is None or edge.leaf not in nodes or not nodes[edge.leaf].leaf
                                             or not graph.inside(edge.leaf, edge.first)):
                report("graph.guard-outcome", edge.path)
            if edge.condition is not None and edge.condition not in guards:
                report("graph.guard-condition", edge.path)
            if node.alternatives:
                report("graph.alternatives", edge.path)
        if _cyclic(order):
            report("graph.cycle", path)
        if node.alternatives and len(node.children) < 2:
            report("graph.alternatives", path)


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
    """The rules of section 17.8 that need the leaves' bound capabilities (``reading``: read() of the resources' AASs;
    ``envs``: their environments, for the roles' candidates, D53): an Outcome guard names an Outcome of the leaf's capability
    on every instance that may fill its role [`graph.guard-outcome`], and a Repeat's Until can be changed by an effect of a
    leaf in its body [`graph.until`]. A leaf whose role has no candidate known (no ``envs`` and no Only) is not judged."""
    from modplan.execution.roles import candidates
    capabilities = {}
    for capability in reading.capabilities:
        capabilities.setdefault((capability.aas, capability.meaning), capability)
    found: list[Finding] = []

    def offered(path: str) -> Optional[list]:
        """The capabilities that may run the leaf at ``path``, or None where they are not known."""
        node = graph.nodes.get(path)
        binding = graph.bound(path)
        if node is None or binding is None:
            return None
        role = graph.roles[binding.role]
        aases = candidates(graph, binding.role, envs, reading) if envs is not None else role.only
        offers = [capabilities.get((aas, node.capability)) for aas in aases]
        return None if not offers or None in offers else offers

    for node in graph.nodes.values():
        for edge in node.edges:
            if edge.outcome is None or edge.leaf is None:
                continue
            those = offered(edge.leaf)
            if those is not None and any(edge.outcome not in _outcomes(c) for c in those):
                found.append(Finding("graph.guard-outcome", edge.path, GRAPH_SEVERITIES["graph.guard-outcome"]))
        if node.repeat is not None and node.repeat.until is not None:
            changed: set = set()
            for path in graph.nodes:
                if graph.nodes[path].leaf and graph.inside(path, node.path):
                    those = offered(path)
                    if those is None:
                        changed = None
                        break
                    for c in those:
                        changed |= _changed(c)
            wanted = {t.fluent.property for t in _flat(node.repeat.until.terms)
                      if getattr(t, "fluent", None) is not None}
            if changed is not None and not wanted & changed:
                found.append(Finding("graph.until", node.repeat.until.path, GRAPH_SEVERITIES["graph.until"]))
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
