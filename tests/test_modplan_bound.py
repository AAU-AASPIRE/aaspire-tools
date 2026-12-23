"""The rule of the process graph that needs the processes' bound capabilities (`modplan.execution.graph.check_bound`,
section 17.8 of aas-model's `docs/execution-model.md`): an Outcome guard's Outcome is one of first's capability."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import check_bound, read, read_graph
from modplan.execution.graph import Binding, Edge, Process, Role
from modplan.execution.model import Capability, Effect, FixedSubject, Fluent, OneOf, Outcome, Reading, SubjectRef

AAS_MODEL = Path(__file__).resolve().parents[2] / "aas-model"
FIXTURES = AAS_MODEL / "tests" / "fixtures" / "execution"
EXAMPLES = AAS_MODEL / "examples" / "aas"
LAB = "https://smartproductionlab.aau.dk/semantics/"
P = "ProcessStructures/Main/Processes"


@pytest.fixture(scope="module")
def line():
    """The slice's Process AAS with the resources it runs on (aas-model's examples, a shuttle, the unloading station):
    its graph, the resources' reading, the shuttles it may take, and the merged environment."""
    if not EXAMPLES.is_dir():
        pytest.skip(f"no aas-model examples at {EXAMPLES} (clone aas-model beside aaspire-tools)")
    from aas_model.id_injector import inject_ids
    from aas_model.resource_instances.stations.unloading_station import unloading_station
    from aas_model.resource_instances.systems.planar_table import planar_table
    from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
    from modreg import model

    def built(asset):
        inject_ids(asset)
        return model.environment(asset)
    envs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(EXAMPLES.glob("*.json"))]
    envs += [built(planar_table()), built(planar_shuttle_1()), built(unloading_station())]
    environment = {k: [x for e in envs for x in e.get(k, [])] for k in ("assetAdministrationShells", "submodels", "conceptDescriptions")}
    return read_graph(environment).graph, read(environment), [environment], environment


def edited(graph, path, **changes):
    return replace(graph, processes={**graph.processes, path: replace(graph.processes[path], **changes)})


def test_the_slices_guards_name_outcomes_of_filling(line):
    graph, reading, envs, _ = line
    from modplan.execution import candidates
    assert candidates(graph, "FillingModule", envs, reading) == ("https://smartproductionlab.aau.dk/aas/FillingModule",)
    assert check_bound(graph, reading, envs) == ()


def test_an_outcome_the_bound_capability_lacks_is_reported(line):
    graph, reading, envs, _ = line
    edges = tuple(replace(e, outcome=LAB + "Overfilled") if e.path.endswith("Filling_MoveToUnloading") else e
                  for e in graph.edges)
    found = check_bound(replace(graph, edges=edges), reading, envs)
    assert [(f.code, f.path.rsplit("/", 1)[-1], f.severity) for f in found] == [
        ("graph.guard-outcome", "Filling_MoveToUnloading", "error")]


def test_a_role_without_a_candidate_read_is_not_judged(line):
    graph, reading, envs, _ = line
    filling = f"{P}/Filling"
    graph = replace(graph, roles={**graph.roles, "Elsewhere": Role("Elsewhere", only=("urn:elsewhere",))})
    assert check_bound(edited(graph, filling, binding=Binding("Elsewhere")), reading, envs) == ()


def dosing(aas: str, changes: str, outcomes: tuple = ()) -> Capability:
    at = "CapabilityDescription/Dosing"
    effect = Effect(f"{at}/End/Term_00", Fluent(f"{at}/End/Term_00/Term_00", changes, SubjectRef(0)), "increase")
    one_of = (OneOf(LAB + "DoseResult", tuple(Outcome(o, LAB + o, ()) for o in outcomes)),) if outcomes else ()
    return Capability(aas, at, LAB + "Dosing", (FixedSubject("This", aas),), end=(effect, *one_of))


def test_every_candidate_must_have_the_outcome():
    """A role may be filled by any candidate, so each of their capabilities needs the guard's Outcome."""
    pump, other = "urn:pump", "urn:pump-2"
    from modplan.execution.graph import Graph
    dose, after = f"{P}/Dose", f"{P}/After"
    graph = Graph("urn:process", "urn:process/submodels/ProcessStructures", "ProcessStructures/Main",
                  {dose: Process(dose, LAB + "Dosing", Binding("Pump")), after: Process(after, LAB + "Dosing", Binding("Last"))},
                  (Edge("ProcessStructures/Main/Precedes/Dose_After", dose, after, outcome=LAB + "Full"),),
                  roles={"Pump": Role("Pump", only=(pump, other)), "Last": Role("Last", only=(pump,))})
    wanted = LAB + "FillWeight"
    both = Reading((dosing(pump, wanted, ("Full",)), dosing(other, wanted, ("Full",))), (), (), ())
    assert check_bound(graph, both) == ()
    one = Reading((dosing(pump, wanted, ("Full",)), dosing(other, wanted)), (), (), ())
    assert [f.code for f in check_bound(graph, one)] == ["graph.guard-outcome"]
