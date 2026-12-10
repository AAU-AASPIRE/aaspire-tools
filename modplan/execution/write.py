"""The writer of the process graph: a ``Graph`` back into its Process AAS (aas-model's ``docs/execution-model.md``, section 17),
so that what the claim pass placed, or what a planner made, reaches the executors that read the AAS (D41).

    env = write_graph(graph, environment, origin)      # the environment with its ProcessStructure and Bindings rewritten

The graph decides the structure: the nodes, their Precedes, Claims, Compositions and each leaf's binding. What it reads
but does not hold whole is taken from the element it was read from, found through ``origin`` (a node's path in the graph
to its path in the AAS, None for a node the AAS lacks; by default the same path): a leaf's RequiredCapability, a Guard's
and an Until's terms, Repeat, OnlyIf, Refines, ProcessType, a node's display name and description, a binding's skill and
inputs. Every model reference into the ProcessStructure that it copies is moved with the node or Guard it names. A node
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
from aas_model.submodel_templates.process import bindings as pb

from modplan.execution.graph import (
    BINDING_CANDIDATES, BINDING_INPUTS, BINDING_RESOURCE, BINDING_STEP, BINDING_SUBJECTS, BINDINGS, CLAIM, COMPOSITION, GUARD, NODE, ONLY_IF, PRECEDES,
    PROCESS_STRUCTURE, PROCESS_TYPE, REFINES, REPEAT, UNTIL, Binding, Edge, Graph, Node, _is_node, _keys, _one, _statements,
    read_graph,
)
from modplan.execution.read import _sid

IDTA_CAPABILITY_CONTAINER = "https://admin-shell.io/idta/CapabilityDescription/CapabilityContainer/1/0"
_STRUCTURAL = {NODE, PRECEDES, GUARD, CLAIM, COMPOSITION}     # what the graph decides whole
_WRITTEN = {BINDING_RESOURCE, BINDING_CANDIDATES, BINDING_SUBJECTS, BINDING_INPUTS}   # of a step binding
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
    structure = writer.structure(source)
    for made in (structure, *writer.bindings(_bindings_of(env, graph.aas))):
        at = next((i for i, s in enumerate(submodels) if s.get("id") == made["id"]), None)
        if at is None:
            submodels.append(made)
            _attach(env, graph.aas, made["id"])
        else:
            submodels[at] = made
    return env


def _bindings_of(env: dict, aas: str) -> list[dict]:
    """The AAS's Bindings submodels (the reader takes a leaf's binding from any of them)."""
    shell = next((s for s in env.get("assetAdministrationShells") or () if s.get("id") == aas), None)
    ids = {k["value"] for ref in (shell or {}).get("submodels") or () for k in _keys(ref)[:1]}
    return [s for s in env.get("submodels") or () if s.get("id") in ids and _sid(s) == BINDINGS]


def _attach(env: dict, aas: str, submodel: str) -> None:
    shell = next((s for s in env.get("assetAdministrationShells") or () if s.get("id") == aas), None)
    if shell is None:
        raise ValueError(f"no AAS {aas} in the environment")
    shell.setdefault("submodels", []).append(
        {"type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel}]})


def _json(name: str, element) -> dict:
    """An element of aas-model's classes as AAS JSON."""
    return json.loads(json.dumps(create_submodel_element(name, element), cls=json_serialization.AASToJsonEncoder))


def _shell(aas: str) -> ModelReference:
    return ModelReference(key=(Key(type_="AssetAdministrationShell", value=aas),))


def _candidates(aases: tuple) -> dict:
    """A binding's Candidates: references to the AASs that may run the leaf, in order of preference."""
    return _json("Candidates", pb.Candidates(value=[pb.CandidatesItem(value=_shell(a)) for a in aases]))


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
        for g, terms in node.guards:
            statements.append(self.guard(path, g))
        if node.claim is not None:
            claim = node.claim
            statements.append(_json("Claim", ps.Claim(Resource=ps.ClaimResource(value=_shell(claim.resource)))
                                    if claim.resource is not None else ps.Claim(Candidates=ps.ClaimCandidates(
                                        value=[ReferenceElement(value=_shell(a)) for a in claim.candidates]))))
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

    # ── the Bindings ───────────────────────────────────────────────────────────

    def bindings(self, sources: list[dict]) -> list[dict]:
        """The Bindings submodels with a step binding for each bound leaf: the one it was read from (moved, its Resource or
        Candidates written anew), kept in its submodel, or a new one in the first."""
        name = self.graph.root.split("/")[0]
        if not sources:
            from aas_pydantic import convert_model_to_submodel
            empty = pb.ProcessBindings(id=f"{self.graph.aas}/submodels/Bindings")
            made = json.loads(json.dumps(convert_model_to_submodel(empty), cls=json_serialization.AASToJsonEncoder))
            made["submodelElements"] = []
            sources = [made]
        steps: dict[str, tuple[int, dict]] = {}
        made = []
        for k, source in enumerate(sources):
            made.append({key: copy.deepcopy(v) for key, v in source.items() if key != "submodelElements"})
            made[-1]["submodelElements"] = []
            for element in source.get("submodelElements") or ():
                step = _one(element, BINDING_STEP)
                keys = _keys(step.get("value")) if step else []
                if keys and keys[0].get("value") == self.graph.submodel:
                    steps["/".join([name, *(x["value"] for x in keys[1:])])] = (k, element)
                else:
                    made[-1]["submodelElements"].append(copy.deepcopy(element))
        taken = [{e.get("idShort") for e in m["submodelElements"]} for m in made]
        fresh = []
        for path, node in sorted(self.graph.nodes.items()):
            if not node.leaf or node.binding is None:
                continue
            old = self.origin.get(path)
            if old is not None and old in steps:
                k, element = steps[old]
                element = self.moved(copy.deepcopy(element), (old, path))
                element["value"] = [e for e in _statements(element) if _sid(e) not in _WRITTEN]
                element["value"] += [self.binding(node.binding), *self.with_what(node.binding)]
                self._add(made[k], taken[k], element)
            else:
                fresh.append((path, node))
        for path, node in fresh:                  # after the copies, so that those keep their idShorts
            leaf = path.rsplit("/", 1)[-1]
            element = _json(leaf, pb.ProcessStepBinding(
                id_short=leaf, NodeId=pb.NodeId(value=leaf), Step=pb.BoundStep(value=self.ref(path)),
                ExecutionMode=pb.ExecutionMode(value="station")))
            element["value"] += [self.binding(node.binding), *self.with_what(node.binding)]
            self._add(made[0], taken[0], element)
        return made

    @staticmethod
    def _add(submodel: dict, taken: set, element: dict) -> None:
        base, i = element["idShort"], 2
        while element["idShort"] in taken:
            element["idShort"], i = f"{base}_{i}", i + 1
        taken.add(element["idShort"])
        submodel["submodelElements"].append(element)

    def with_what(self, binding: Binding) -> list[dict]:
        """The binding's Subjects and input Bindings, from the graph (a reference into the ProcessStructure moved)."""
        made = []
        if binding.subjects:
            made.append(_json("Subjects", pb.BoundSubjects(Subject={
                f"Subject_{i:02d}": pb.BoundSubject(id_short=f"Subject_{i:02d}", value=_reference(keys))
                for i, keys in binding.subjects})))
        if binding.inputs:
            made.append(_json("Bindings", pb.InputBindings(Binding={
                f"Binding_{n:02d}": pb.InputBinding(
                    id_short=f"Binding_{n:02d}", Name=pb.Name(value=i.name),
                    Value=pb.Value(value=i.value) if i.value is not None else None,
                    SourceElement=pb.SourceElement(value=_reference(i.source)) if i.source else None,
                    InputReference=pb.InputReference(value=_reference(i.target)))
                for n, i in enumerate(binding.inputs)})))
        return [self.moved(m) for m in made]

    def binding(self, binding: Binding) -> dict:
        if binding.resource is not None:
            return _json("Resource", pb.Resource(value=_shell(binding.resource)))
        if binding.claim is not None:
            return _json("Resource", pb.Resource(value=self.ref(binding.claim)))
        return _candidates(binding.candidates)


def _reference(keys) -> ModelReference:
    return ModelReference(key=tuple(Key(type_=t, value=v) for t, v in keys))


def _identity_ref(identity: str) -> ModelReference:
    """A reference from an element identity (``<submodel id>#<idShortPath>``), as the reader reads it."""
    from modplan.execution.model import split_identity
    submodel, parts = split_identity(identity)
    return ModelReference(key=(Key(type_="Submodel", value=submodel), *(Key(type_="Property", value=p) for p in parts)))
