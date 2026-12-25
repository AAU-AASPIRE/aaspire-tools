"""The writer of the process graph: a ``Graph`` back into its Process AAS (aas-model's ``docs/execution-model.md``, section 17),
so that what a planner made reaches the executors that read the AAS (D41).

    env = write_graph(graph, environment, origin)      # the environment with this structure rewritten

The graph decides the structure (flat, D54): the Roles, the Processes with each one's Binding, and the Precedes, plain and
guarded (D53; a Bindings submodel of before D53 that the AAS still has is removed). What it reads but does not hold whole
is taken from the element it was read from, found through ``origin`` (a process's path in the graph to its path in the AAS,
None for a process the AAS lacks; by default the same path): a process's RequiredCapability, Refines, display name and
description, and the Guards' terms. Every model reference into the structure that it copies is moved with the
process it names. A process new to the AAS is made from aas-model's classes; a Guard can only be copied, as the graph holds
its terms as read, not as written.
"""

from __future__ import annotations

import copy
import json
from typing import Optional

from aas_pydantic import Key, ModelReference
from aas_pydantic.convert_pydantic_model import create_submodel_element
from basyx.aas.adapter.json import json_serialization

from aas_model.submodel_templates import process_structure as ps

from modplan.execution.graph import (
    BINDING, BINDINGS, GUARD, GUARDS, JOIN, PRECEDES_SET, PROCESS, PROCESS_STRUCTURES, PROCESSES, REFINES, ROLES, Binding, Edge,
    Graph, Process, _all, _keys, _statements, read_graph,
)
from modplan.execution.read import _sid

_STRUCTURAL = {BINDING, JOIN}                     # what the graph decides whole, inside a process


def write_graph(graph: Graph, environment: dict, origin: Optional[dict] = None) -> dict:
    """A copy of ``environment`` with the graph's structure (``graph.structure`` in the ProcessStructures ``graph.submodel``)
    written from ``graph``; the submodel's other structures stay as they are.
    ``origin`` maps a process's path to its path in ``environment`` (None: a process it lacks)."""
    env = copy.deepcopy(environment)
    origin = {path: path for path in graph.processes} if origin is None else origin
    submodels = env.setdefault("submodels", [])
    source = next((s for s in submodels if s.get("id") == graph.submodel), None)
    if source is not None and _sid(source) != PROCESS_STRUCTURES:
        raise ValueError(f"{graph.submodel} is not a ProcessStructures (1.0)")
    if graph.name.count("/") != 1 or (source is not None and source.get("idShort") != graph.name.split("/")[0]):
        raise ValueError(f"the graph's paths start with {graph.name}, not {(source or {}).get('idShort', 'ProcessStructures')}"
                         f"/<structure> ({graph.submodel})")
    before = next((g for g in read_graph(environment).graphs if (g.submodel, g.name) == (graph.submodel, graph.name)), None)
    made = _structures(graph, source)
    structures = made.setdefault("submodelElements", [])
    n = next((i for i, e in enumerate(structures) if e.get("idShort") == graph.structure), None)
    one = _Writer(graph, origin, structures[n] if n is not None else None, before).structure()
    if n is None:
        structures.append(one)
    else:
        structures[n] = one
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


def _structures(graph: Graph, source: Optional[dict]) -> dict:
    """The ProcessStructures submodel to write into: a copy of ``source``, or a new one without structures."""
    if source is not None:
        return copy.deepcopy(source)
    from aas_pydantic import convert_model_to_submodel
    empty = ps.ProcessStructures(id=graph.submodel, id_short=graph.name.split("/")[0])
    return json.loads(json.dumps(convert_model_to_submodel(empty), cls=json_serialization.AASToJsonEncoder))


def _bindings_of(env: dict, aas: str) -> list[dict]:
    """The AAS's Bindings submodels (of before D53)."""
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


def _name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


class _Writer:
    def __init__(self, graph: Graph, origin: dict, source: Optional[dict], before: Optional[Graph]):
        self.graph, self.origin, self.source = graph, origin, source
        self.before: dict[str, Process] = before.processes if before is not None else {}
        top = _statements(source or {})
        self.refs = dict(submodel_id=graph.submodel, structure=graph.structure)
        self.top = {_sid(e): e for e in top}
        prefix = f"{graph.name}/Processes/"
        # (an ``origin`` in another structure is not copied from: that process is written new)
        self.sources = {prefix + e.get("idShort", ""): e for e in _all(self.top.get(PROCESSES) or {}, PROCESS)}
        self.moves: dict[str, set] = {}             # an old process's idShort -> the new ones made from it
        for new, old in origin.items():
            if old is not None:
                self.moves.setdefault(_name(old), set()).add(_name(new))

    def moved(self, value):
        """``value`` (copied AAS JSON) with every model reference to a process moved to the one process made from it."""
        if isinstance(value, list):
            return [self.moved(v) for v in value]
        if not isinstance(value, dict):
            return value
        value = {k: self.moved(v) for k, v in value.items()}
        keys = value.get("keys")
        if (value.get("type") != "ModelReference" or not keys or len(keys) < 4 or [k.get("value") for k in keys[:3]]
                != [self.graph.submodel, self.graph.structure, "Processes"] or keys[3].get("value") not in self.moves):
            return value
        news = self.moves[keys[3]["value"]]
        if len(news) > 1:
            raise ValueError(f"a reference to {keys[3]['value']}, which is written as {sorted(news)}: which is meant?")
        return {**value, "keys": [*keys[:3], {**keys[3], "value": next(iter(news))}, *keys[4:]]}

    # ── the structure ───────────────────────────────────────────────────

    def structure(self) -> dict:
        source = self.source
        if source is not None:
            made = {k: copy.deepcopy(v) for k, v in source.items() if k != "value"}
            kept = [self.moved(copy.deepcopy(e)) for e in _statements(source)
                    if _sid(e) not in (ROLES, PROCESSES, PRECEDES_SET, GUARDS)]
        else:
            made, kept = _json(self.graph.structure, ps.ProcessStructure(id_short=self.graph.structure)), []
        elements = [*kept]
        if self.graph.roles:
            elements.append(self.roles())
        elements.append(self.processes())
        elements.append(self.precedes())
        if self.graph.guards:
            elements.append(self.guards())
        made["value"] = elements
        return made

    def collection(self, name: str, cls, value: list) -> dict:
        made = self.top.get(cls) if isinstance(cls, str) else None
        made = {k: copy.deepcopy(v) for k, v in made.items() if k != "value"} if made else None
        if made is None:
            made = _json(name, {PROCESSES: ps.Processes, PRECEDES_SET: ps.PrecedesSet, GUARDS: ps.Guards}[cls]())
        made["value"] = value
        return made

    def processes(self) -> dict:
        return self.collection("Processes", PROCESSES,
                               [self.process(path) for path in sorted(self.graph.processes)])

    def process(self, path: str) -> dict:
        process: Process = self.graph.processes[path]
        name = _name(path)
        old = self.origin.get(path)
        source = self.sources.get(old) if old is not None else None
        if source is not None:
            made = {k: self.moved(copy.deepcopy(v)) for k, v in source.items() if k != "value"}
            kept = [self.moved(copy.deepcopy(s)) for s in _statements(source)
                    if not self._dropped(s, process, self.before.get(old))]
        else:
            made = _json(name, ps.GraphProcess(id_short=name))
            kept = []
        made["idShort"] = name
        made["value"] = kept + self.missing(process, kept)
        if process.binding is not None:
            made["value"].append(self.binding(process.binding))
        if process.join is not None:
            made["value"].append(_json("Join", ps.Join(value=process.join)))
        return made

    @staticmethod
    def _dropped(element: dict, process: Process, before: Optional[Process]) -> bool:
        """Whether the source's element is left out: the graph decides it whole, or has it no more, or has it changed
        (it is then made anew)."""
        sid = _sid(element)
        if sid in _STRUCTURAL:
            return True
        if sid == REFINES:
            return process.refines is None or before is None or process.refines != before.refines
        if element.get("modelType") == "SubmodelElementCollection" and any(
                x.get("modelType") == "Capability" for x in _statements(element)):
            return process.capability is None or before is None or process.capability != before.capability
        return False

    @staticmethod
    def missing(process: Process, kept: list) -> list:
        """The attributes the graph has and the source element lacks, made from aas-model's classes."""
        have = {_sid(s) for s in kept}
        made = []
        if process.capability is not None and not any(
                s.get("modelType") == "SubmodelElementCollection" and any(x.get("modelType") == "Capability"
                                                                          for x in _statements(s)) for s in kept):
            from aas_model.required_capability import required_capability
            made.append(_json("RequiredCapability",
                              ps.NodeRequiredCapability(Capability=required_capability(process.capability).Capability)))
        if process.refines is not None and REFINES not in have:
            made.append(_json("Refines", ps.Refines(value=_identity_ref(process.refines))))
        return made

    def precedes(self) -> dict:
        return self.collection("Precedes", PRECEDES_SET, [self.edge(e) for e in self.graph.edges])

    def edge(self, edge: Edge) -> dict:
        name = _name(edge.path)
        if (edge.first not in self.graph.processes or edge.second not in self.graph.processes
                or (edge.condition is not None and edge.condition not in self.graph.guards)):
            raise ValueError(f"{edge.path}: an edge whose processes or guard the graph does not have cannot be written")
        made = ps.precedes(_name(edge.first), _name(edge.second), when=edge.outcome,
                           condition=_name(edge.condition) if edge.condition is not None else None,
                           relation=edge.relation, **self.refs)
        return _json(name, made.model_copy(update={"id_short": name}))

    def guards(self) -> dict:
        found = {e.get("idShort"): e for e in _all(self.top.get(GUARDS) or {}, GUARD)}
        value = []
        for path in sorted(self.graph.guards):
            if _name(path) not in found:
                raise ValueError(f"{path}: a Guard can only be copied from the AAS it was read from")
            value.append(self.moved(copy.deepcopy(found[_name(path)])))
        return self.collection("Guards", GUARDS, value)

    # ── roles and bindings (D53) ───────────────────────────────────────────────

    def roles(self) -> dict:
        return _json("Roles", ps.Roles(Role={name: ps.role(r.type, r.only, r.distinct_from, **self.refs)
                                             for name, r in sorted(self.graph.roles.items())}))

    def binding(self, binding: Binding) -> dict:
        return _json("Binding", ps.binding(
            binding.role, {i: (s.role, s.path) for i, s in binding.subjects},
            [(i.name, i.variable, i.value if i.value is not None else _reference(i.source)) for i in binding.inputs],
            **self.refs))


def _reference(keys) -> ModelReference:
    return ModelReference(key=tuple(Key(type_=t, value=v) for t, v in keys))


def _identity_ref(identity: str) -> ModelReference:
    """A reference from an element identity (``<submodel id>#<idShortPath>``), as the reader reads it."""
    from modplan.execution.model import split_identity
    submodel, parts = split_identity(identity)
    return ModelReference(key=(Key(type_="Submodel", value=submodel), *(Key(type_="Property", value=p) for p in parts)))
