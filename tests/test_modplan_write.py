"""modplan's writer of the process graph (`modplan.execution.write`): a graph back into its Process AAS, what the claim
pass placed included, so that reading it again gives the same graph."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import read_graph
from modplan.execution.claims import _build, place_claims
from modplan.execution.graph import GUARD, Binding
from modplan.execution.write import write_graph

from tests.test_modplan_claims import line, scopes, stripped  # noqa: F401  (the slice on its line)

FIXTURES = Path(__file__).resolve().parents[2] / "aas-model" / "tests" / "fixtures" / "execution"
GRAPHS = ["g01-claims-and-outcome-guards", "g02-condition-guard", "g03-repeat-until", "g04-alternatives-and-only-if",
          "g05-open-binding", "g11-graph-leaf", "g12-graph-precedes-siblings", "g13-graph-cycle", "g14-graph-guard-outcome",
          "g15-graph-guard-condition", "g16-graph-alternatives", "g17-graph-binding", "g18-graph-claim-twice"]
E = "ProcessStructure/EntryNode"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name / "aas.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", GRAPHS)
def test_a_graph_written_back_reads_the_same(name):
    environment = fixture(name)
    reading = read_graph(environment)
    again = read_graph(write_graph(reading.graph, environment))
    assert again.to_canonical() == reading.to_canonical()


def test_a_guard_moved_into_a_scope_takes_its_references_along():
    """g02's Guard names its own Subjects through the node that holds it; wrapped in a Claim, the Guard moves into the
    scope and the reference with it."""
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    leaves = frozenset(p for p in graph.nodes if p.endswith(("/Weigh", "/Pass")))
    station = graph.nodes[next(iter(leaves))].binding.resource
    built, origin, placed = _build(graph, {(station, ()): [leaves]})
    written = write_graph(built, environment, origin)
    again = read_graph(written)
    assert again.findings == () and again.graph.to_canonical() == built.to_canonical()
    scope = next(e for e in _all_nodes(_structure(written)) if e["idShort"] == "ClaimStation")
    guard = next(e for e in scope["statements"] if e.get("semanticId", {}).get("keys", [{}])[0].get("value") == GUARD)
    assert "ClaimStation" in json.dumps(guard)
    assert _loads(written, built) == 2


def test_a_guard_both_scopes_use_is_written_twice_each_naming_itself():
    """Weigh → Log guarded by Heavy too: wrapping Weigh and Pass moves the Guard into the scope and keeps it outside."""
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    root = graph.nodes[E]
    edges = tuple(replace(e, condition=f"{E}/Heavy") if e.second.endswith("/Log") else e for e in root.edges)
    graph = replace(graph, nodes={**graph.nodes, E: replace(root, edges=edges)})
    station = graph.nodes[f"{E}/Weigh"].binding.resource
    built, origin, _ = _build(graph, {(station, ()): [frozenset({f"{E}/Weigh", f"{E}/Pass"})]})
    assert [g for g, _ in built.nodes[E].guards] == [g for g, _ in built.nodes[f"{E}/ClaimStation"].guards] == ["Heavy"]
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


def test_a_bindings_subjects_and_inputs_survive_a_claim_placed_around_it():
    """g05's move is bound to two shuttle candidates, with its place and a resolved X: a scope placed over it becomes its
    binding, and its subjects and inputs stay."""
    environment = fixture("g05-open-binding")
    graph = read_graph(environment).graph
    move = f"{E}/Move"
    key = (None, graph.nodes[move].binding.candidates)
    built, origin, _ = _build(graph, {key: [frozenset({move})]})
    scope = next(p for p, n in built.nodes.items() if n.claim is not None)
    binding = built.nodes[f"{scope}/Move"].binding
    assert binding.claim == scope and binding.subjects == graph.nodes[move].binding.subjects
    assert binding.inputs == graph.nodes[move].binding.inputs and binding.inputs[0].value == "0.36"
    again = read_graph(write_graph(built, environment, origin))
    assert again.graph.to_canonical() == built.to_canonical()


def test_a_subject_bound_to_a_claim_node_moves_with_it():
    """A subject may be bound to the Claim node whose resource it is (17.5): wrapped in a new scope, the reference follows."""
    environment = fixture("g01-claims-and-outcome-guards")
    graph = read_graph(environment).graph
    fill = f"{E}/Scope/Module/Fill"
    to_scope = (("Submodel", graph.submodel), ("Entity", "EntryNode"), ("Entity", "Scope"), ("Entity", "Module"))
    graph = replace(graph, nodes={**graph.nodes, fill: replace(graph.nodes[fill], binding=replace(
        graph.nodes[fill].binding, subjects=((1, to_scope),)))})
    module = graph.nodes[fill].binding.resource
    outer = "https://smartproductionlab.aau.dk/aas/OuterAAS"
    built, origin, _ = _build(graph, {(outer, ()): [frozenset({fill, f"{E}/Scope/ToGood"})]})
    moved = next(n for p, n in built.nodes.items() if p.endswith("/Fill")).binding.subjects[0][1]
    assert [v for _, v in moved[1:]] == [*(built.nodes[next(p for p in built.nodes if p.endswith("/Module"))].path.split("/")[1:])]
    again = read_graph(write_graph(built, environment, origin))
    assert again.graph.to_canonical() == built.to_canonical() and module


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
    environment = fixture("g01-claims-and-outcome-guards")
    graph = read_graph(environment).graph
    scope = graph.nodes[f"{E}/Scope"]
    edges = tuple(replace(e, leaf=None) if e.outcome else e for e in scope.edges)
    graph = replace(graph, nodes={**graph.nodes, f"{E}/Scope": replace(scope, edges=edges)})
    with pytest.raises(ValueError, match="cannot be written"):
        write_graph(graph, environment)


def test_the_claims_the_pass_places_are_read_back_from_the_aas(line):
    """The slice without its Claims, written; the pass places them on what is read; written and read again, the graph is
    the pass's, with the leaves' scopes as the slice's author wrote them and nothing left to place."""
    graph, reading, shuttles, environment = line
    bare = stripped(graph)
    claims = {p for p, n in graph.nodes.items() if n.claim is not None}

    def unclaimed(path: str) -> str:
        parts = path.split("/")
        return "/".join(p for i, p in enumerate(parts) if "/".join(parts[:i + 1]) not in claims)
    origin = {unclaimed(p): p for p in graph.nodes if p not in claims}
    plain = read_graph(write_graph(bare, environment, origin))
    assert plain.graph.to_canonical() == bare.to_canonical()

    result = place_claims(plain.graph, reading, holder=shuttles)
    written = write_graph(result.graph, write_graph(bare, environment, origin), result.origin)
    again = read_graph(written).graph
    assert again.to_canonical() == result.graph.to_canonical() and again.findings == ()
    assert scopes(again) == scopes(graph)
    assert place_claims(again, reading, holder=shuttles).placed == ()
    assert _loads(written, graph) == 2
    filling = next(e for e in _all_nodes(_structure(written, graph.submodel)) if e["idShort"] == "Filling")
    assert filling.get("displayName") == next(
        e for e in _all_nodes(_structure(environment, graph.submodel)) if e["idShort"] == "Filling").get("displayName")


def test_a_graph_the_aas_lacks_is_made_from_the_classes():
    """g01 written into its AAS without its ProcessStructure and Bindings: nodes, edges, claims and bindings made new."""
    environment = fixture("g01-claims-and-outcome-guards")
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
