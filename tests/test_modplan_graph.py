"""modplan's reader of the process graph (``modplan.execution.graph``) against aas-model's group G fixtures (section 17.9 of
its ``docs/execution-model.md``) and its example Process AAS. Needs aas-model beside this repository (or $AAS_MODEL) and the
lab vocabulary (ontologies beside it)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from modplan.execution import read_graph

AAS_MODEL = Path(os.environ.get("AAS_MODEL") or Path(__file__).resolve().parents[2] / "aas-model")
FIXTURES = AAS_MODEL / "tests" / "fixtures" / "execution"
if not FIXTURES.is_dir():
    pytest.skip(f"no shared execution fixtures at {FIXTURES} (clone aas-model beside aaspire-tools)", allow_module_level=True)
GRAPHS = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir() and p.name.startswith("g"))


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", [n for n in GRAPHS if n[1] == "0"])
def test_a_valid_graph_reads_as_its_expected_json_says(name):
    assert read_graph(_json(FIXTURES / name / "aas.json")).to_canonical() == _json(FIXTURES / name / "expected.json")


@pytest.mark.parametrize("name", [n for n in GRAPHS if n[1] == "1"])
def test_an_invalid_graph_reads_with_exactly_its_finding(name):
    found = read_graph(_json(FIXTURES / name / "aas.json")).to_canonical()["findings"]
    assert found == _json(FIXTURES / name / "expected.json")["findings"]


def test_the_example_slice_reads_without_a_finding_and_binds_every_process():
    reading = read_graph(_json(AAS_MODEL / "examples" / "aas" / "Vial2mLFillingSlice.json"))
    graph = reading.graph
    assert reading.findings == () and graph is not None
    processes = list(graph.processes.values())
    assert len(processes) == 14 and all(p.binding is not None and p.capability for p in processes)
    e = "ProcessStructures/Main/Processes"
    assert graph.bound(f"{e}/MoveToModule").role == graph.bound(f"{e}/ReleaseShuttle").role == "Shuttle"
    assert graph.roles["Shuttle"].type.endswith("/types/PlanarShuttle")
    assert graph.leaves_of("FillingModule") == [f"{e}/Filling", f"{e}/OccupyModule", f"{e}/ReleaseModule"]
    assert graph.before(f"{e}/OccupyShuttle", f"{e}/ReleaseShuttle") and not graph.before(f"{e}/OccupyModule", f"{e}/MoveToModule")


@pytest.mark.parametrize("version", ["1/0", "2/0"])
def test_a_process_structure_that_is_a_submodel_is_refused(version):
    """1.0 (nested, before D54) and 2.0 (a submodel per graph, before D77) are not read [graph.version]."""
    environment = {"submodels": [{"modelType": "Submodel", "id": "urn:old", "idShort": "ProcessStructure", "semanticId": {
        "type": "ExternalReference", "keys": [{"type": "GlobalReference",
                                               "value": f"https://smartproductionlab.aau.dk/ProcessStructure/{version}/Submodel"}]}}]}
    reading = read_graph(environment)
    assert reading.graphs == () and [f.code for f in reading.findings] == ["graph.version"]


@pytest.mark.parametrize("change", ["a role it lacks", "a subject's role it lacks"])
def test_a_process_is_bound_only_to_a_role_of_the_graph(change):
    """D53: a process's Resource, and each of its Subjects' Role, is one of the Roles [graph.binding]."""
    from dataclasses import replace
    from modplan.execution.graph import BoundSubject
    graph = read_graph(_json(FIXTURES / "g01-occupancy-and-outcome-guards" / "aas.json")).graph
    node = graph.processes["ProcessStructures/Main/Processes/ToModule"]
    assert graph.bound(node.path) is not None
    binding = (replace(node.binding, role="Crane") if change == "a role it lacks"
               else replace(node.binding, subjects=((1, BoundSubject("Crane", "Coordinates#Fill")),)))
    graph = replace(graph, processes={**graph.processes, node.path: replace(node, binding=binding)})
    assert graph.bound(node.path) is None


def test_a_roles_candidates_are_the_instances_of_its_type_that_offer_its_leaves_capabilities():
    """D53 (3): by derivedFrom along the type tree, narrowed by what the role's leaves require and by Only."""
    from dataclasses import replace
    from types import SimpleNamespace
    from modplan.execution import candidates
    graph = read_graph(_json(AAS_MODEL / "examples" / "aas" / "Vial2mLFillingSlice.json")).graph
    types = "https://smartproductionlab.aau.dk/aas/types/"

    def shell(aas, derived, kind="Instance"):
        return {"assetAdministrationShells": [{"id": aas, "assetInformation": {"assetKind": kind},
                                               "derivedFrom": {"keys": [{"type": "AssetAdministrationShell", "value": derived}]}}]}
    envs = [shell("urn:s1", types + "PlanarShuttle"), shell("urn:s2", types + "PlanarShuttle"),
            shell("urn:module", types + "Module"), shell("urn:stopper", types + "StopperingModule"),
            shell("urn:type", types + "PlanarShuttle", kind="Type")]
    lab = "https://smartproductionlab.aau.dk/semantics/"
    offers = [("urn:s1", m) for m in ("Occupying", "Transporting", "Releasing")] + [
        ("urn:s2", m) for m in ("Occupying", "Transporting", "Releasing")] + [
        ("urn:module", m) for m in ("Occupying", "Filling", "Releasing")] + [
        ("urn:stopper", m) for m in ("Occupying", "Releasing")]
    reading = SimpleNamespace(capabilities=[SimpleNamespace(aas=a, meaning=lab + m) for a, m in offers])
    assert candidates(graph, "Shuttle", envs, reading) == ("urn:s1", "urn:s2")
    assert candidates(graph, "FillingModule", envs, reading) == ("urn:module",)     # the stopperer offers no Filling
    only = replace(graph, roles={**graph.roles, "Shuttle": replace(graph.roles["Shuttle"], only=("urn:s2",))})
    assert candidates(only, "Shuttle", envs, reading) == ("urn:s2",)


def judged(edges: dict, joins: dict = {}) -> list[str]:
    """The processes of a graph of ``edges`` ((first, second) -> the outcome that guards it, or None) that must state a
    Join and do not (17.8); ``joins``: those stated."""
    from modplan.execution.graph import Edge, Graph, Process, _join_missing
    names = sorted({n for ends in edges for n in ends})
    graph = Graph("urn:p", "urn:p/s", "S", {n: Process(n, "urn:c", join=joins.get(n)) for n in names},
                  tuple(Edge(f"{a}_{b}", a, b, outcome=o) for (a, b), o in edges.items()))
    return [n for n in names if _join_missing(graph, n)]


INSPECTED = {("Top", "Unload"): "Passed", ("Side", "Unload"): "Passed", ("Top", "Reject"): "Failed", ("Side", "Reject"): "Failed"}


@pytest.mark.parametrize("edges, joins, missing", [
    ({("A", "C"): None, ("B", "C"): None}, {}, []),                                                  # after both, in parallel
    ({("Fill", "Unload"): "In", ("Fill", "Reject"): "Out", ("Unload", "Release"): None, ("Reject", "Release"): None}, {}, []),
    ({("Fill", "Release"): "In", ("Fill", "Reject"): "Out", ("Reject", "Release"): None}, {}, []),   # alternatives, one longer
    (INSPECTED, {}, ["Reject", "Unload"]),                                                           # choices made in parallel
    (INSPECTED, {"Unload": "All"}, ["Reject"]),
    (INSPECTED, {"Unload": "All", "Reject": "Any"}, []),
    ({("Top", "A"): "Passed", ("Side", "B"): "Passed", ("A", "C"): None, ("B", "C"): None}, {}, ["C"]),   # unguarded, so too
    ({("Fill", "Next"): "In", ("Clean", "Next"): None}, {}, ["Next"]),                               # beside a guard, past it
    ({("Fill", "Next"): "In", ("Clean", "Next"): None}, {"Next": "All"}, []),
    ({(f"I{n}", "End"): "Passed" for n in range(13)}, {}, ["End"]),                                  # more runs than are judged
])
def test_a_join_is_stated_where_what_was_decided_before_leaves_it_open(edges, joins, missing):
    """17.2 (3), 17.8: without a Join, in every run either all edges into a process are true or exactly one is."""
    assert judged(edges, joins) == missing


def test_a_timed_precedes_orders_other_ends_of_its_processes():
    """17.1 (D82): the move overlaps the station's Occupying, inside its order."""
    graph = read_graph(_json(FIXTURES / "g07-timed-precedes" / "aas.json")).graph
    occupy, move, leave, fill = (f"ProcessStructures/Main/Processes/{n}" for n in ("OccupyStation", "ToStation", "LeaveDepot", "Fill"))
    assert not graph.before(occupy, move) and graph.before(occupy, move, ("start", "start")) and graph.before(occupy, move, ("end", "end"))
    assert graph.before(occupy, fill) and not graph.before(occupy, leave) and not graph.before(move, leave, ("start", "start"))


@pytest.mark.parametrize("change", ["an unknown relation", "a guard beside it"])
def test_a_relation_is_one_of_two_and_has_no_guard(change):
    environment = _json(FIXTURES / "g07-timed-precedes" / "aas.json")
    structure = next(s for s in environment["submodels"] if s["idShort"] == "ProcessStructures")["submodelElements"][0]
    edges = next(e for e in structure["value"] if e["idShort"] == "Precedes")["value"]
    timed = next(e for e in edges if e["idShort"] == "OccupyStation_LeaveDepot_StartToStart")
    if change == "an unknown relation":
        timed["annotations"][0]["value"] = "StartToEnd"
    else:
        timed["annotations"].append({"modelType": "ReferenceElement", "idShort": "Outcome", "semanticId": {
            "type": "ExternalReference", "keys": [{"type": "GlobalReference", "value":
                "https://smartproductionlab.aau.dk/ProcessStructure/Precedes/Outcome/1/0"}]},
            "value": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": "urn:taken"}]}})
    (finding,) = read_graph(environment).findings
    assert (finding.code, finding.path.rsplit("/", 1)[-1]) == ("graph.relation", "OccupyStation_LeaveDepot_StartToStart")


def test_a_join_that_is_neither_any_nor_all_is_refused():
    environment = _json(FIXTURES / "g06-join" / "aas.json")
    structures = next(s for s in environment["submodels"] if s["idShort"] == "ProcessStructures")
    processes = next(e for e in structures["submodelElements"][0]["value"] if e["idShort"] == "Processes")
    unload = next(p for p in processes["value"] if p["idShort"] == "Unload")
    next(e for e in unload["value"] if e["idShort"] == "Join")["value"] = "Most"
    assert [(f.code, f.path) for f in read_graph(environment).findings] == [("graph.join", "ProcessStructures/Main/Processes/Unload")]


def test_an_environment_without_a_process_structure_has_no_graph():
    assert read_graph({"assetAdministrationShells": [], "submodels": []}).graphs == ()
