"""modplan's writer of the process graph (`modplan.execution.write`): a flat graph (D54) back into its Process AAS, processes
renamed, copied and added included, so that reading it again gives the same graph."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import read_graph
from modplan.execution.graph import BoundSubject, Binding, Edge, Process
from modplan.execution.write import write_graph

from tests.test_modplan_bound import line  # noqa: F401  (the slice on its line)

FIXTURES = Path(__file__).resolve().parents[2] / "aas-model" / "tests" / "fixtures" / "execution"
GRAPHS = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir() and p.name.startswith("g")) if FIXTURES.is_dir() else []
P = "ProcessStructures/Main/Processes"
LAB = "https://smartproductionlab.aau.dk/semantics/"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name / "aas.json").read_text(encoding="utf-8"))


def renamed(graph, old: str, new: str):
    """``graph`` with the process ``old`` renamed ``new`` (its edges along), and the origin that says where it came from."""
    def at(p):
        return f"{P}/{new}" if p == f"{P}/{old}" else p
    processes = {at(p): replace(n, path=at(p)) for p, n in graph.processes.items()}
    edges = tuple(replace(e, first=at(e.first), second=at(e.second)) for e in graph.edges)
    return replace(graph, processes=processes, edges=edges), {at(p): p for p in graph.processes}


UNWRITABLE = {"g12-graph-precedes", "g14-graph-guard", "g15-graph-guard-condition"}    # an edge to what is not there, two guards


@pytest.mark.parametrize("name", [n for n in GRAPHS if n not in UNWRITABLE])
def test_a_graph_written_back_reads_the_same(name):
    """Every group G fixture but those whose edges the writer refuses (``UNWRITABLE``)."""
    environment = fixture(name)
    reading = read_graph(environment)
    again = read_graph(write_graph(reading.graph, environment))
    assert again.to_canonical() == reading.to_canonical()


def test_a_renamed_process_keeps_what_the_graph_does_not_hold():
    """g01's Fill renamed Filling: its edges, guards and binding go along, its RequiredCapability is copied from where it was."""
    environment = fixture("g01-occupancy-and-outcome-guards")
    graph = read_graph(environment).graph
    built, origin = renamed(graph, "Fill", "Filling")
    written = write_graph(built, environment, origin)
    again = read_graph(written)
    assert again.findings == () and again.graph.to_canonical() == built.to_canonical()
    assert _loads(written, built) == 1


def test_a_reference_to_a_renamed_process_moves_with_it():
    """A reference into Processes in an element the writer copies names the process under its new name."""
    environment = fixture("g02-condition-guard")
    submodel, structure = read_graph(environment).graph.submodel, _structure(environment)
    structure["value"].append({"modelType": "ReferenceElement", "idShort": "Note", "value": {
        "type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel},
                                           {"type": "SubmodelElementCollection", "value": "Main"},
                                           {"type": "SubmodelElementCollection", "value": "Processes"},
                                           {"type": "SubmodelElementCollection", "value": "Weigh"}]}})
    graph = read_graph(environment).graph
    built, origin = renamed(graph, "Weigh", "Weighing")
    written = write_graph(built, environment, origin)
    note = next(e for e in _structure(written)["value"] if e["idShort"] == "Note")
    assert note["value"]["keys"][-1]["value"] == "Weighing"
    assert read_graph(written).graph.to_canonical() == built.to_canonical()


@pytest.mark.parametrize("name, path, change", [
    ("g02-condition-guard", "Weigh", lambda n: replace(n, capability=f"{LAB}Dosing")),
    ("g02-condition-guard", "Log", lambda n: replace(n, binding=Binding("Station", ((1, BoundSubject("Station", "Coordinates#Out")),)))),
    ("g01-occupancy-and-outcome-guards", "Fill", lambda n: replace(n, refines="urn:product/submodels/Sequence#Steps.Step_0000")),
])
def test_what_the_graph_changes_is_written_not_the_source(name, path, change):
    environment = fixture(name)
    graph = read_graph(environment).graph
    graph = replace(graph, processes={**graph.processes, f"{P}/{path}": change(graph.processes[f"{P}/{path}"])})
    assert read_graph(write_graph(graph, environment)).graph.to_canonical() == graph.to_canonical()


def test_a_join_is_written_as_the_graph_has_it():
    """Changed, dropped, and stated on a process that had none."""
    environment = fixture("g06-join")
    graph = read_graph(environment).graph
    joins = {f"{P}/Unload": "Any", f"{P}/Reject": None, f"{P}/InspectTop": "All"}
    graph = replace(graph, processes={p: replace(n, join=joins.get(p, n.join)) for p, n in graph.processes.items()})
    again = read_graph(write_graph(graph, environment)).graph
    assert {p: n.join for p, n in again.processes.items() if n.join} == {f"{P}/Unload": "Any", f"{P}/InspectTop": "All"}


def test_a_process_copied_twice_keeps_both_bindings():
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    copied = replace(graph.processes[f"{P}/Pass"], path=f"{P}/Pass2")
    graph = replace(graph, processes={**graph.processes, f"{P}/Pass2": copied},
                    edges=(*graph.edges, Edge("ProcessStructures/Main/Precedes/Weigh_Pass2", f"{P}/Weigh", f"{P}/Pass2",
                                              condition="ProcessStructures/Main/Guards/Heavy")))
    again = read_graph(write_graph(graph, environment, {**{p: p for p in graph.processes}, f"{P}/Pass2": f"{P}/Pass"}))
    assert again.findings == () and again.graph.to_canonical() == graph.to_canonical()


def test_a_new_process_is_made_from_the_classes():
    environment = fixture("g05-open-binding")
    graph = read_graph(environment).graph
    graph = replace(graph, processes={**graph.processes, f"{P}/Release": Process(f"{P}/Release", f"{LAB}Releasing",
                                                                                Binding("Shuttle"))},
                    edges=(*graph.edges, Edge("ProcessStructures/Main/Precedes/Unload_Release", f"{P}/Unload", f"{P}/Release")))
    again = read_graph(write_graph(graph, environment, {**{p: p for p in graph.processes}, f"{P}/Release": None}))
    assert again.findings == () and again.graph.to_canonical() == graph.to_canonical()


@pytest.mark.parametrize("name", sorted(UNWRITABLE - {"g14-graph-guard"}))
def test_an_edge_the_graph_cannot_resolve_is_not_written(name):
    environment = fixture(name)
    with pytest.raises(ValueError, match="cannot be written"):
        write_graph(read_graph(environment).graph, environment)


def test_the_slice_renamed_is_read_back_from_the_aas(line):
    """The slice's Filling renamed, written into the slice's Process AAS: read back the same, strictly AAS JSON, its display
    name copied from where it was."""
    graph, _, _, environment = line
    built, origin = renamed(graph, "Filling", "FillVial")
    written = write_graph(built, environment, origin)
    again = read_graph(written).graph
    assert again.to_canonical() == built.to_canonical() and again.findings == ()
    assert _loads(written, built) == 1
    shown = lambda env, name: next(e for e in _processes(_structure(env, graph.submodel)) if e["idShort"] == name).get("displayName")
    assert shown(written, "FillVial") == shown(environment, "Filling") is not None


def test_a_graph_the_aas_lacks_is_made_from_the_classes():
    """g01 written into its AAS without its ProcessStructures: processes, edges and bindings made new."""
    environment = fixture("g01-occupancy-and-outcome-guards")
    reading = read_graph(environment)
    graph = reading.graph
    empty = dict(environment, submodels=[s for s in environment["submodels"] if s["id"] != graph.submodel])
    for shell in empty["assetAdministrationShells"]:
        shell["submodels"] = [r for r in shell.get("submodels") or () if r["keys"][0]["value"] != graph.submodel]
    again = read_graph(write_graph(graph, empty, {p: None for p in graph.processes}))
    assert again.to_canonical() == reading.to_canonical()


def test_a_second_structure_is_written_beside_the_first_and_keeps_its_references_to_itself():
    """D77 (5): one submodel, a structure per way to make the product; writing one leaves the others as they are."""
    environment = fixture("g02-condition-guard")
    first = read_graph(environment).graph
    q = "ProcessStructures/Other"
    second = replace(first, name=q, guards={}, processes={f"{q}/Processes/{n}": Process(f"{q}/Processes/{n}", f"{LAB}{c}", Binding("Station"))
                                                           for n, c in (("Weigh", "Weighing"), ("Drop", "Unloading"))},
                     edges=(Edge(f"{q}/Precedes/Weigh_Drop", f"{q}/Processes/Weigh", f"{q}/Processes/Drop"),))
    written = write_graph(second, environment, {p: None for p in second.processes})
    again = read_graph(written)
    assert again.findings == () and again.graph is None                                    # several: none is *the* graph
    assert {g.name: g.to_canonical() for g in again.graphs} == {first.name: first.to_canonical(), q: second.to_canonical()}
    assert _structure(written) == _structure(environment) and _loads(written, first) == 1
    strayed = json.loads(json.dumps(written).replace('"value": "Drop"', '"value": "Pass"'))   # Pass is Main's
    assert "graph.precedes" in {f.code for f in read_graph(strayed).findings}


def test_a_guard_is_only_copied():
    environment = fixture("g02-condition-guard")
    graph = read_graph(environment).graph
    empty = dict(environment, submodels=[s for s in environment["submodels"] if s["id"] != graph.submodel])
    for shell in empty["assetAdministrationShells"]:
        shell["submodels"] = [r for r in shell.get("submodels") or () if r["keys"][0]["value"] != graph.submodel]
    with pytest.raises(ValueError, match="Guard can only be copied"):
        write_graph(graph, empty, {p: None for p in graph.processes})


def _loads(environment: dict, graph) -> int:
    """The ProcessStructures, strictly as BaSyx reads AAS JSON: what is written is AAS JSON."""
    import io
    from basyx.aas.adapter.json import json_deserialization
    written = {"submodels": [s for s in environment["submodels"] if s["id"] == graph.submodel]}
    return len(json_deserialization.read_aas_json_file(io.StringIO(json.dumps(written)), failsafe=False))


def _structure(environment: dict, submodel: str = None) -> dict:
    """The structure Main of the environment's ProcessStructures."""
    found = next(s for s in environment["submodels"]
                 if (s["id"] == submodel if submodel else s.get("idShort") == "ProcessStructures"))
    return next(e for e in found["submodelElements"] if e["idShort"] == "Main")


def _processes(structure: dict) -> list:
    return next(e for e in structure["value"] if e["idShort"] == "Processes")["value"]
