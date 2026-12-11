"""modplan's writer of the process graph (`modplan.execution.write`): a graph back into its Process AAS, nodes moved
into a new composite included, so that reading it again gives the same graph."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import read_graph
from modplan.execution.graph import GUARD, Binding, Edge, Graph, Node
from modplan.execution.write import write_graph

from tests.test_modplan_bound import line  # noqa: F401  (the slice on its line)

FIXTURES = Path(__file__).resolve().parents[2] / "aas-model" / "tests" / "fixtures" / "execution"
GRAPHS = ["g01-occupancy-and-outcome-guards", "g02-condition-guard", "g03-repeat-until", "g04-alternatives-and-only-if",
          "g05-open-binding", "g11-graph-leaf", "g12-graph-precedes-siblings", "g13-graph-cycle", "g14-graph-guard-outcome",
          "g15-graph-guard-condition", "g16-graph-alternatives", "g17-graph-binding", "g18-graph-binding-reference"]
E = "ProcessStructure/EntryNode"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name / "aas.json").read_text(encoding="utf-8"))


def group(graph: Graph, members: frozenset, name: str) -> tuple[Graph, dict]:
    """``graph`` with the sibling nodes ``members`` moved into a new composite ``name`` beside them (as the Bill of
    Process steps a planner's leaves refine will be): edges among them go along, edges in or out now meet the new node,
    and a Guard a moved edge names is copied in. Returns the graph and its origin (new path -> old path, None: new)."""
    parent = graph.parent(next(iter(members)))
    new = f"{parent}/{name}"

    def up(p):
        if p is None:
            return None
        hit = next((m for m in members if p == m or p.startswith(m + "/")), None)
        return new + p[len(parent):] if hit else p

    def keys(k):
        path = "/".join([graph.root.split("/")[0], *(v for t, v in k[1:] if t == "Entity")])
        moved = up(path)
        if not k or k[0][1] != graph.submodel or moved == path:
            return k
        rest = [x for x in k[1:] if x[0] != "Entity"]
        return (k[0], *(("Entity", x) for x in moved.split("/")[1:]), *rest)

    def bound(b):
        if b is None:
            return None
        return replace(b, resource_of=up(b.resource_of), subjects=tuple((i, keys(k)) for i, k in b.subjects))

    root = graph.nodes[parent]
    inside = [e for e in root.edges if e.first in members and e.second in members]
    used = {e.condition for e in inside if e.condition}
    nodes, origin = {}, {}
    for p, n in graph.nodes.items():
        if p == parent:
            continue
        nodes[up(p)] = replace(n, path=up(p), children=tuple(up(c) for c in n.children), binding=bound(n.binding),
                               edges=tuple(replace(e, path=up(e.path), first=up(e.first), second=up(e.second), leaf=up(e.leaf),
                                                   condition=up(e.condition)) for e in n.edges))
        origin[up(p)] = p
    outer = tuple(replace(e, first=new if e.first in members else e.first, second=new if e.second in members else e.second,
                          leaf=up(e.leaf)) for e in root.edges if e not in inside)
    keep = {e.condition for e in outer if e.condition}
    nodes[new] = Node(new, tuple(sorted(up(m) for m in members)),
                      tuple(replace(e, path=new + e.path[len(parent):], first=up(e.first), second=up(e.second),
                                    leaf=up(e.leaf), condition=e.condition and new + e.condition[len(parent):])
                            for e in inside),
                      tuple((g, t) for g, t in root.guards if f"{parent}/{g}" in used))
    nodes[parent] = replace(root, children=tuple(sorted([c for c in root.children if c not in members] + [new])),
                            edges=outer, guards=tuple((g, t) for g, t in root.guards if f"{parent}/{g}" in keep or
                                                      f"{parent}/{g}" not in used))
    origin[parent], origin[new] = parent, None
    return replace(graph, nodes=nodes), origin


@pytest.mark.parametrize("name", GRAPHS)
def test_a_graph_written_back_reads_the_same(name):
    environment = fixture(name)
    reading = read_graph(environment)
    again = read_graph(write_graph(reading.graph, environment))
    assert again.to_canonical() == reading.to_canonical()


def test_a_guard_moved_into_a_new_node_takes_its_references_along():
    """g02's Guard names its own Subjects through the node that holds it; grouped, the Guard moves into the new node and
    the reference with it."""
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    built, origin = group(graph, frozenset(p for p in graph.nodes if p.endswith(("/Weigh", "/Pass"))), "Check")
    written = write_graph(built, environment, origin)
    again = read_graph(written)
    assert again.findings == () and again.graph.to_canonical() == built.to_canonical()
    scope = next(e for e in _all_nodes(_structure(written)) if e["idShort"] == "Check")
    guard = next(e for e in scope["statements"] if e.get("semanticId", {}).get("keys", [{}])[0].get("value") == GUARD)
    assert "Check" in json.dumps(guard)
    assert _loads(written, built) == 2


def test_a_guard_both_nodes_use_is_written_twice_each_naming_itself():
    """Weigh → Log guarded by Heavy too: grouping Weigh and Pass moves the Guard into the new node and keeps it outside."""
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    root = graph.nodes[E]
    edges = tuple(replace(e, condition=f"{E}/Heavy") if e.second.endswith("/Log") else e for e in root.edges)
    graph = replace(graph, nodes={**graph.nodes, E: replace(root, edges=edges)})
    built, origin = group(graph, frozenset({f"{E}/Weigh", f"{E}/Pass"}), "Check")
    assert [g for g, _ in built.nodes[E].guards] == [g for g, _ in built.nodes[f"{E}/Check"].guards] == ["Heavy"]
    again = read_graph(write_graph(built, environment, origin))
    assert again.findings == () and again.graph.to_canonical() == built.to_canonical()


@pytest.mark.parametrize("name, path, change", [
    ("g02-condition-guard", "Weigh", lambda n: replace(n, capability="https://smartproductionlab.aau.dk/semantics/Dosing")),
    ("g03-repeat-until", "Dose", lambda n: replace(n, repeat=replace(n.repeat, count=5))),
    ("g04-alternatives-and-only-if", "Inspect", lambda n: replace(n, only_if=(n.only_if[0], "false"))),
    ("g04-alternatives-and-only-if", "Close", lambda n: replace(n, alternatives=False)),
    ("g02-condition-guard", "Log", lambda n: replace(n, binding=Binding(candidates=("urn:a", "urn:b")))),
])
def test_what_the_graph_changes_is_written_not_the_source(name, path, change):
    environment = fixture(name)
    graph = read_graph(environment).graph
    graph = replace(graph, nodes={**graph.nodes, f"{E}/{path}": change(graph.nodes[f"{E}/{path}"])})
    assert read_graph(write_graph(graph, environment)).graph.to_canonical() == graph.to_canonical()


def test_a_bindings_subjects_and_inputs_survive_a_move():
    """g05's move is bound to two shuttle candidates, with its place and a resolved X: moved into a new node, its subjects
    and inputs stay."""
    environment = fixture("g05-open-binding")
    graph = read_graph(environment).graph
    move = graph.nodes[f"{E}/Move"].binding
    built, origin = group(graph, frozenset({f"{E}/Move"}), "Transport")
    binding = built.nodes[f"{E}/Transport/Move"].binding
    assert binding.subjects == move.subjects and binding.inputs == move.inputs and binding.inputs[0].value == "0.36"
    again = read_graph(write_graph(built, environment, origin))
    assert again.graph.to_canonical() == built.to_canonical()


def test_a_binding_and_a_subject_that_name_a_leaf_move_with_it():
    """g01's moves run on the shuttle OccupyShuttle takes (17.5), and Fill's second subject is bound to that leaf: with
    OccupyShuttle and ToModule moved into a new node, the references follow."""
    environment = fixture("g01-occupancy-and-outcome-guards")
    graph = read_graph(environment).graph
    fill = f"{E}/Fill"
    to_leaf = (("Submodel", graph.submodel), ("Entity", "EntryNode"), ("Entity", "OccupyShuttle"))
    graph = replace(graph, nodes={**graph.nodes, fill: replace(graph.nodes[fill], binding=replace(
        graph.nodes[fill].binding, subjects=((1, to_leaf),)))})
    built, origin = group(graph, frozenset({f"{E}/OccupyShuttle", f"{E}/ToModule"}), "Arrive")
    assert built.nodes[f"{E}/ToGood"].binding.resource_of == f"{E}/Arrive/OccupyShuttle"
    assert [v for _, v in built.nodes[fill].binding.subjects[0][1][1:]] == ["EntryNode", "Arrive", "OccupyShuttle"]
    assert built.bound(f"{E}/ToGood").candidates == graph.bound(f"{E}/ToGood").candidates
    again = read_graph(write_graph(built, environment, origin))
    assert again.findings == () and again.graph.to_canonical() == built.to_canonical()


def test_a_node_copied_twice_keeps_both_bindings():
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    root = graph.nodes[E]
    copied = replace(graph.nodes[f"{E}/Pass"], path=f"{E}/Pass2")
    graph = replace(graph, nodes={**graph.nodes, f"{E}/Pass2": copied,
                                  E: replace(root, children=tuple(sorted((*root.children, f"{E}/Pass2"))))})
    again = read_graph(write_graph(graph, environment, {**{p: p for p in graph.nodes}, f"{E}/Pass2": f"{E}/Pass"}))
    assert again.graph.to_canonical() == graph.to_canonical()


def test_an_edge_the_graph_cannot_resolve_is_not_written():
    environment = fixture("g01-occupancy-and-outcome-guards")
    graph = read_graph(environment).graph
    root = graph.nodes[E]
    edges = tuple(replace(e, leaf=None) if e.outcome else e for e in root.edges)
    graph = replace(graph, nodes={**graph.nodes, E: replace(root, edges=edges)})
    with pytest.raises(ValueError, match="cannot be written"):
        write_graph(graph, environment)


def test_the_slice_moved_into_a_new_node_is_read_back_from_the_aas(line):
    """The slice's Filling with its Occupying and Releasing grouped, written into the slice's Process AAS: read back the
    same, strictly AAS JSON, Filling's display name copied from where it was."""
    graph, _, _, environment = line
    members = frozenset(f"{E}/{n}" for n in ("OccupyModule", "Filling", "ReleaseModule"))
    built, origin = group(graph, members, "AtTheModule")
    written = write_graph(built, environment, origin)
    again = read_graph(written).graph
    assert again.to_canonical() == built.to_canonical() and again.findings == ()
    assert _loads(written, built) == 2
    filling = next(e for e in _all_nodes(_structure(written, graph.submodel)) if e["idShort"] == "Filling")
    assert filling.get("displayName") == next(
        e for e in _all_nodes(_structure(environment, graph.submodel)) if e["idShort"] == "Filling").get("displayName")


def test_a_graph_the_aas_lacks_is_made_from_the_classes():
    """g01 written into its AAS without its ProcessStructure and Bindings: nodes, edges and bindings made new."""
    environment = fixture("g01-occupancy-and-outcome-guards")
    reading = read_graph(environment)
    graph = reading.graph
    bindings = {s["id"] for s in environment["submodels"] if s.get("idShort") == "Bindings"}
    empty = dict(environment, submodels=[s for s in environment["submodels"]
                                         if s["id"] != graph.submodel and s["id"] not in bindings])
    for shell in empty["assetAdministrationShells"]:
        shell["submodels"] = [r for r in shell.get("submodels") or ()
                              if r["keys"][0]["value"] != graph.submodel and r["keys"][0]["value"] not in bindings]
    again = read_graph(write_graph(graph, empty, {p: None for p in graph.nodes}))
    assert again.to_canonical() == reading.to_canonical()


def test_a_guard_is_only_copied():
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    with pytest.raises(ValueError, match="Guard can only be copied"):
        write_graph(graph, environment, {p: None for p in graph.nodes})


def _loads(environment: dict, graph) -> int:
    """The ProcessStructure and the Bindings, strictly as BaSyx reads AAS JSON: what is written is AAS JSON."""
    import io
    from basyx.aas.adapter.json import json_deserialization
    ids = {graph.submodel, *(s["id"] for s in environment["submodels"] if s.get("idShort") == "Bindings")}
    written = {"submodels": [s for s in environment["submodels"] if s["id"] in ids]}
    return len(json_deserialization.read_aas_json_file(io.StringIO(json.dumps(written)), failsafe=False))


def _structure(environment: dict, submodel: str = None) -> dict:
    return next(s for s in environment["submodels"]
                if (s["id"] == submodel if submodel else s.get("idShort") == "ProcessStructure"))


def _all_nodes(element: dict):
    for child in element.get("submodelElements") or element.get("statements") or ():
        if child.get("modelType") == "Entity":
            yield child
            yield from _all_nodes(child)
