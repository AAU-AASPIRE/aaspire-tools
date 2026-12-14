"""The writer of the process graph: a ``Graph`` back into its Process AAS (aas-model's ``docs/execution-model.md``, section 17),
so that what a planner made reaches the executors that read the AAS (D41).

    env = write_graph(graph, environment, origin)      # the environment with its ProcessStructure and Bindings rewritten

The graph decides the structure: the nodes, their Precedes, Compositions, each leaf's Binding and the EntryNode's Roles
(D53; a Bindings submodel of before D53 that the AAS still has is removed). What it reads
but does not hold whole is taken from the element it was read from, found through ``origin`` (a node's path in the graph
to its path in the AAS, None for a node the AAS lacks; by default the same path): a leaf's RequiredCapability, a Guard's
and an Until's terms, Repeat, OnlyIf, Refines, ProcessType, a node's display name and description, a binding's skill and
Every model reference into the ProcessStructure that it copies is moved with the node or Guard it names. A node
new to the AAS is made from aas-model's classes; a Guard or an Until can only be copied, as the graph holds its terms as
read, not as written.
"""

from __future__ import annotations

import copy
import json
from typing import Optional

from aas_pydantic import Key, ModelReference, ReferenceElement
from aas_pydantic.convert_pydantic_model import create_submodel_element
from basyx.aas.adapter.json import json_serialization

from aas_model.submodel_templates import process_structure as ps

from modplan.execution.graph import (
    BINDING, BINDINGS, COMPOSITION, GUARD, NODE, ONLY_IF, PRECEDES, PROCESS_STRUCTURE, PROCESS_TYPE, REFINES, REPEAT, ROLES,
    UNTIL, Binding, Edge, Graph, Node, _is_node, _keys, _one, _statements, read_graph,
)
from modplan.execution.read import _sid

IDTA_CAPABILITY_CONTAINER = "https://admin-shell.io/idta/CapabilityDescription/CapabilityContainer/1/0"
_STRUCTURAL = {NODE, PRECEDES, GUARD, COMPOSITION, BINDING, ROLES}     # what the graph decides whole
_KEPT = {REPEAT: "repeat", ONLY_IF: "only_if", REFINES: "refines", PROCESS_TYPE: "process_type"}


def write_graph(graph: Graph, environment: dict, origin: Optional[dict] = None) -> dict:
    """A copy of ``environment`` with the graph's ProcessStructure (the submodel ``graph.submodel``) and the Bindings of
    its AAS written from ``graph``. ``origin`` maps a node's path to its path in ``environment`` (None: a node it lacks)."""
    env = copy.deepcopy(environment)
    origin = {path: path for path in graph.nodes} if origin is None else origin
    submodels = env.setdefault("submodels", [])
    source = next((s for s in submodels if s.get("id") == graph.submodel), None)
    if source is not None and _sid(source) != PROCESS_STRUCTURE:
        raise ValueError(f"{graph.submodel} is not a ProcessStructure")
    name = graph.root.split("/")[0]
    if source is not None and source.get("idShort") != name:
        raise ValueError(f"the graph's root {graph.root} is not in {graph.submodel} ({source.get('idShort')})")
    before = next((g for g in read_graph(environment).graphs if g.submodel == graph.submodel), None)
    writer = _Writer(graph, origin, source, before)
    made = writer.structure(source)
    at = next((i for i, s in enumerate(submodels) if s.get("id") == made["id"]), None)
    if at is None:
        submodels.append(made)
        _attach(env, graph.aas, made["id"])
    else:
        submodels[at] = made
    for old in _bindings_of(env, graph.aas):            # before D53 the bindings had a submodel of their own
        submodels.remove(old)
        _detach(env, graph.aas, old["id"])
    return env


def _bindings_of(env: dict, aas: str) -> list[dict]:
    """The AAS's Bindings submodels (the reader takes a leaf's binding from any of them)."""
    shell = next((s for s in env.get("assetAdministrationShells") or () if s.get("id") == aas), None)
    ids = {k["value"] for ref in (shell or {}).get("submodels") or () for k in _keys(ref)[:1]}
    return [s for s in env.get("submodels") or () if s.get("id") in ids and _sid(s) == BINDINGS]


def _detach(env: dict, aas: str, submodel: str) -> None:
    for shell in env.get("assetAdministrationShells", []):
        if shell.get("id") == aas:
            shell["submodels"] = [r for r in shell.get("submodels") or [] if (_keys(r) or [{}])[0].get("value") != submodel]


def _attach(env: dict, aas: str, submodel: str) -> None:
    shell = next((s for s in env.get("assetAdministrationShells") or () if s.get("id") == aas), None)
    if shell is None:
        raise ValueError(f"no AAS {aas} in the environment")
    shell.setdefault("submodels", []).append(
        {"type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel}]})


def _json(name: str, element) -> dict:
    """An element of aas-model's classes as AAS JSON."""
    return json.loads(json.dumps(create_submodel_element(name, element), cls=json_serialization.AASToJsonEncoder))


class _Writer:
    def __init__(self, graph: Graph, origin: dict, source: Optional[dict], before: Optional[Graph]):
        self.graph, self.origin = graph, origin
        self.before: dict[str, Node] = before.nodes if before is not None else {}
        self.sources: dict[str, dict] = {}
        if source is not None:
            name = source.get("idShort", "")
            for element in source.get("submodelElements") or ():
                if _is_node(element):
                    self._index(element, f"{name}/{element.get('idShort')}")
        self.moves: dict[str, set] = {}
        for new, old in origin.items():
            if old is not None:
                self.moves.setdefault(old, set()).add(new)

    def _index(self, element: dict, path: str) -> None:
        self.sources[path] = element
        for child in _statements(element):
            if _is_node(child):
                self._index(child, f"{path}/{child.get('idShort')}")

    # ── references ─────────────────────────────────────────────────────────────

    def ref(self, path: str, guard: Optional[str] = None) -> ModelReference:
        names = path.split("/")[1:]
        keys = [Key(type_="Submodel", value=self.graph.submodel), *(Key(type_="Entity", value=n) for n in names)]
        if guard is not None:
            keys.append(Key(type_="SubmodelElementCollection", value=guard))
        return ModelReference(key=tuple(keys))

    def ref_json(self, path: str, guard: Optional[str] = None) -> dict:
        return _json("x", ReferenceElement(value=self.ref(path, guard)))["value"]

    def moved(self, value, here: tuple = ()):
        """``value`` (copied AAS JSON) with every model reference into the ProcessStructure moved with what it names.
        ``here`` is what the copy is of: (old node path, new node path), or (old node path, new node path, Guard name) for a
        Guard; a reference into it goes to this copy, any other to the one node that came from where it points."""
        if isinstance(value, list):
            return [self.moved(v, here) for v in value]
        if not isinstance(value, dict):
            return value
        value = {k: self.moved(v, here) for k, v in value.items()}
        keys = value.get("keys")
        if value.get("type") != "ModelReference" or not keys or keys[0].get("value") != self.graph.submodel:
            return value
        name = self.graph.root.split("/")[0]
        entities = 0
        while entities + 1 < len(keys) and keys[entities + 1].get("type") == "Entity":
            entities += 1
        at = ["/".join([name, *(k["value"] for k in keys[1:i + 1])]) for i in range(1, entities + 1)]
        target, i = None, 0
        if here:
            old_here, new_here = here[0], here[1]
            if len(here) == 3:          # a Guard: what is inside it, through the node that held it
                i = next((j for j in range(entities, 0, -1) if at[j - 1] == old_here and j + 1 < len(keys)
                          and keys[j + 1].get("value") == here[2]), 0)
            else:                       # a node: what is in its own element (its Repeat's Until), not below it
                i = next((j for j in range(entities, 0, -1) if at[j - 1] == old_here), 0)
            if i:
                target = new_here + at[i - 1][len(old_here):]
        if target is None:
            i = next((j for j in range(entities, 0, -1) if at[j - 1] in self.moves), 0)
            if not i:
                return value
            news = self.moves[at[i - 1]]
            if len(news) > 1:
                raise ValueError(f"a reference to {at[i - 1]}, which is written as {sorted(news)}: which is meant?")
            target = next(iter(news))
        new = [keys[0], *({"type": "Entity", "value": n} for n in target.split("/")[1:]), *keys[i + 1:]]
        return {**value, "keys": new}

    # ── the ProcessStructure ───────────────────────────────────────────────────

    def structure(self, source: Optional[dict]) -> dict:
        if source is not None:
            made = {k: copy.deepcopy(v) for k, v in source.items() if k != "submodelElements"}
            elements = [copy.deepcopy(e) for e in source.get("submodelElements") or () if not _is_node(e)]
        else:
            entry = ps.ProcessEntryNode(global_asset_id=f"{self.graph.aas}/asset")
            empty = ps.ProcessStructure(id=self.graph.submodel, EntryNode=entry)
            from aas_pydantic import convert_model_to_submodel
            made = json.loads(json.dumps(convert_model_to_submodel(empty), cls=json_serialization.AASToJsonEncoder))
            elements = [e for e in made.pop("submodelElements", []) if not _is_node(e)]
        made["submodelElements"] = [*elements, self.node(self.graph.root)]
        return made

    def node(self, path: str) -> dict:
        node: Node = self.graph.nodes[path]
        name = path.rsplit("/", 1)[-1]
        old = self.origin.get(path)
        source = self.sources.get(old) if old is not None else None
        if source is not None:
            made = {k: self.moved(copy.deepcopy(v), (old, path)) for k, v in source.items() if k != "statements"}
            kept = [s for s in _statements(source) if not self._dropped(s, node, self.before.get(old))]
        elif path == self.graph.root:
            made = _json(name, ps.ProcessEntryNode(id_short=name, global_asset_id=f"{self.graph.aas}/asset"))
            kept = []
        else:
            made = _json(name, ps.ProcessNode(id_short=name))
            kept = []
        made["idShort"] = name
        statements = [self.moved(copy.deepcopy(s), (old, path)) for s in kept]
        statements += self.missing(node, kept, path, source)
        statements += [self.node(child) for child in node.children]
        statements += [self.edge(edge) for edge in node.edges]
        if path == self.graph.root and self.graph.roles:
            statements.append(self.roles())
        if node.binding is not None:
            statements.append(self.binding(node.binding))
        for g, terms in node.guards:
            statements.append(self.guard(path, g))
        if node.alternatives:
            statements.append(_json("Composition", ps.Composition(value=ps.ALTERNATIVES)))
        elif source is not None and _one(source, COMPOSITION) is not None:
            statements.append(copy.deepcopy(_one(source, COMPOSITION)))
            statements[-1]["value"] = "All"
        made["statements"] = statements
        return made

    @staticmethod
    def _dropped(element: dict, node: Node, before: Optional[Node]) -> bool:
        """Whether the source's element is left out: the graph decides it whole, or has it no more, or has it changed
        (it is then made anew). A Guard's or an Until's terms are the source's: the graph cannot change them."""
        sid = _sid(element)
        if sid in _STRUCTURAL:
            return True
        if sid == REPEAT:
            return node.repeat is None or before is None or before.repeat is None or (
                (node.repeat.count, node.repeat.count_from, node.repeat.until is None)
                != (before.repeat.count, before.repeat.count_from, before.repeat.until is None))
        if sid in _KEPT:
            return getattr(node, _KEPT[sid]) is None or before is None or getattr(node, _KEPT[sid]) != getattr(before, _KEPT[sid])
        if element.get("modelType") == "SubmodelElementCollection" and any(
                x.get("modelType") == "Capability" for x in _statements(element)):
            return node.capability is None or before is None or node.capability != before.capability
        return False

    def missing(self, node: Node, kept: list, path: str, source: Optional[dict]) -> list:
        """The attributes the graph has and the source element lacks, made from aas-model's classes."""
        have = {_sid(s) for s in kept}
        made = []
        if node.capability is not None and not any(
                s.get("modelType") == "SubmodelElementCollection" and any(x.get("modelType") == "Capability"
                                                                          for x in _statements(s)) for s in kept):
            from aas_model.open_time_instances import _required
            made.append(_json("RequiredCapability", ps.NodeRequiredCapability(Capability=_required(node.capability).Capability)))
        if node.only_if is not None and ONLY_IF not in have:
            parameter, equals = node.only_if
            made.append(_json("OnlyIf", ps.OnlyIf(Parameter=ps.OnlyIfParameter(value=_identity_ref(parameter)),
                                                  Equals=ps.OnlyIfEquals(value=equals))))
        if node.refines is not None and REFINES not in have:
            made.append(_json("Refines", ps.Refines(value=_identity_ref(node.refines))))
        if node.process_type is not None and PROCESS_TYPE not in have:
            made.append(_json("ProcessType", ps.ProcessType(value=node.process_type)))
        if node.repeat is not None and REPEAT not in have:
            repeat = _json("Repeat", ps.Repeat(
                Count=ps.RepeatCount(value=str(node.repeat.count)) if node.repeat.count is not None else None,
                CountFrom=ps.RepeatCountFrom(value=_identity_ref(node.repeat.count_from)) if node.repeat.count_from else None))
            if node.repeat.until is not None:
                until = _one(_one(source, REPEAT) or {}, UNTIL) if source is not None else None
                if until is None:
                    raise ValueError(f"{path}: an Until can only be copied from the AAS it was read from")
                repeat.setdefault("value", []).append(self.moved(copy.deepcopy(until), (self.origin.get(path), path)))
            made.append(repeat)
        return made

    def edge(self, edge: Edge) -> dict:
        name = edge.path.rsplit("/", 1)[-1]
        if (edge.first not in self.graph.nodes or edge.second not in self.graph.nodes
                or (edge.outcome is not None and edge.leaf not in self.graph.nodes) or edge.condition == ""):
            raise ValueError(f"{edge.path}: an edge whose nodes or guard the graph does not have cannot be written")
        made = ps.Precedes(
            id_short=name, first=self.ref(edge.first), second=self.ref(edge.second),
            Outcome=ps.outcome(edge.outcome) if edge.outcome is not None else None,
            Leaf=ps.GuardLeaf(value=self.ref(edge.leaf)) if edge.outcome is not None else None,
            Condition=(ps.GuardCondition(value=self.ref(*edge.condition.rsplit("/", 1)))
                       if edge.condition is not None else None))
        return _json(name, made)

    def guard(self, path: str, name: str) -> dict:
        owner = path
        while self.origin.get(owner) is None and self.graph.parent(owner) is not None:
            owner = self.graph.parent(owner)
        old = self.origin.get(owner)
        source = self.sources.get(old) if old is not None else None
        for element in _statements(source or {}):
            if _sid(element) == GUARD and element.get("idShort") == name:
                return self.moved(copy.deepcopy(element), (old, path, name))
        raise ValueError(f"{path}/{name}: a Guard can only be copied from the AAS it was read from")

    # ── roles and bindings (D53) ───────────────────────────────────────────────

    def roles(self) -> dict:
        sid = self.graph.submodel
        return _json("Roles", ps.Roles(Role={name: ps.role(r.type, r.only, r.distinct_from, submodel_id=sid)
                                             for name, r in sorted(self.graph.roles.items())}))

    def binding(self, binding: Binding) -> dict:
        return _json("Binding", ps.binding(
            binding.role, {i: (s.role, s.path) for i, s in binding.subjects},
            [(i.name, i.variable, i.value if i.value is not None else _reference(i.source)) for i in binding.inputs],
            submodel_id=self.graph.submodel))


def _reference(keys) -> ModelReference:
    return ModelReference(key=tuple(Key(type_=t, value=v) for t, v in keys))


def _identity_ref(identity: str) -> ModelReference:
    """A reference from an element identity (``<submodel id>#<idShortPath>``), as the reader reads it."""
    from modplan.execution.model import split_identity
    submodel, parts = split_identity(identity)
    return ModelReference(key=(Key(type_="Submodel", value=submodel), *(Key(type_="Property", value=p) for p in parts)))
