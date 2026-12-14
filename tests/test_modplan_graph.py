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


def test_the_example_slice_reads_without_a_finding_and_binds_every_leaf():
    reading = read_graph(_json(AAS_MODEL / "examples" / "aas" / "Vial2mLFillingSliceAAS.json"))
    graph = reading.graph
    assert reading.findings == () and graph is not None
    leaves = [n for n in graph.nodes.values() if n.leaf]
    assert len(leaves) == 14 and all(n.binding is not None and n.capability for n in leaves)
    e = "ProcessStructure/EntryNode"
    assert graph.bound(f"{e}/MoveToModule").role == graph.bound(f"{e}/ReleaseShuttle").role == "Shuttle"
    assert graph.roles["Shuttle"].type.endswith("/types/PlanarShuttle")
    assert graph.leaves_of("FillingModule") == [f"{e}/Filling", f"{e}/OccupyModule", f"{e}/ReleaseModule"]
    assert graph.ancestors(f"{e}/Filling") == [e]


@pytest.mark.parametrize("change", ["a role it lacks", "a subject's role it lacks"])
def test_a_leaf_is_bound_only_to_a_role_of_its_entry_node(change):
    """D53: a leaf's Resource, and each of its Subjects' Role, is one of the EntryNode's roles [graph.binding]."""
    from dataclasses import replace
    from modplan.execution.graph import BoundSubject
    graph = read_graph(_json(FIXTURES / "g01-occupancy-and-outcome-guards" / "aas.json")).graph
    node = graph.nodes["ProcessStructure/EntryNode/ToModule"]
    assert graph.bound(node.path) is not None
    binding = (replace(node.binding, role="Crane") if change == "a role it lacks"
               else replace(node.binding, subjects=((1, BoundSubject("Crane", "Coordinates#Fill")),)))
    graph = replace(graph, nodes={**graph.nodes, node.path: replace(node, binding=binding)})
    assert graph.bound(node.path) is None


def test_a_roles_candidates_are_the_instances_of_its_type_that_offer_its_leaves_capabilities():
    """D53 (3): by derivedFrom along the type tree, narrowed by what the role's leaves require and by Only."""
    from dataclasses import replace
    from types import SimpleNamespace
    from modplan.execution import candidates
    graph = read_graph(_json(AAS_MODEL / "examples" / "aas" / "Vial2mLFillingSliceAAS.json")).graph
    types = "https://smartproductionlab.aau.dk/aas/types/"

    def shell(aas, derived, kind="Instance"):
        return {"assetAdministrationShells": [{"id": aas, "assetInformation": {"assetKind": kind},
                                               "derivedFrom": {"keys": [{"type": "AssetAdministrationShell", "value": derived}]}}]}
    envs = [shell("urn:s1", types + "PlanarShuttle"), shell("urn:s2", types + "PlanarShuttle"),
            shell("urn:module", types + "Module"), shell("urn:stopper", types + "StopperingStation"),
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


def test_an_environment_without_a_process_structure_has_no_graph():
    assert read_graph({"assetAdministrationShells": [], "submodels": []}).graphs == ()
