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
    assert graph.nodes[f"{e}/MoveToModule"].binding.resource_of == f"{e}/OccupyShuttle"
    assert len(graph.bound(f"{e}/ReleaseShuttle").candidates) == 3
    assert graph.ancestors(f"{e}/Filling") == [e]


@pytest.mark.parametrize("leaf, of, ok", [
    ("ToModule", "OccupyShuttle", True),       # as g01 has it: the Occupying comes first
    ("ToGood", "ToBad", False),                # the other outcome's branch: skipped whenever ToGood runs
    ("ToModule", "ToGood", False),             # a leaf that runs after it
])
def test_a_leaf_runs_on_the_resource_of_a_leaf_before_it(leaf, of, ok):
    from dataclasses import replace
    reading = read_graph(_json(FIXTURES / "g01-occupancy-and-outcome-guards" / "aas.json"))
    graph = reading.graph
    e = "ProcessStructure/EntryNode"
    node = graph.nodes[f"{e}/{leaf}"]
    graph = replace(graph, nodes={**graph.nodes, node.path: replace(node, binding=replace(node.binding, resource_of=f"{e}/{of}"))})
    assert (graph.bound(node.path) is not None) == ok


def test_an_environment_without_a_process_structure_has_no_graph():
    assert read_graph({"assetAdministrationShells": [], "submodels": []}).graphs == ()
