"""The rules of the process graph that need the leaves' bound capabilities (`modplan.execution.graph.check_bound`,
section 17.8 of aas-model's `docs/execution-model.md`): an Outcome guard's Outcome, and an Until a body's effect changes."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import check_bound, read, read_graph
from modplan.execution.graph import Binding, Edge, Node, Role
from modplan.execution.model import Capability, Effect, FixedSubject, Fluent, OneOf, Outcome, Reading, SubjectRef

AAS_MODEL = Path(__file__).resolve().parents[2] / "aas-model"
FIXTURES = AAS_MODEL / "tests" / "fixtures" / "execution"
EXAMPLES = AAS_MODEL / "examples" / "aas"
LAB = "https://smartproductionlab.aau.dk/semantics/"
E = "ProcessStructure/EntryNode"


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
    return replace(graph, nodes={**graph.nodes, path: replace(graph.nodes[path], **changes)})


def test_the_slices_guards_name_outcomes_of_filling(line):
    graph, reading, envs, _ = line
    from modplan.execution import candidates
    assert candidates(graph, "FillingModule", envs, reading) == ("https://smartproductionlab.aau.dk/aas/FillingModuleAAS",)
    assert check_bound(graph, reading, envs) == ()


def test_an_outcome_the_bound_capability_lacks_is_reported(line):
    graph, reading, envs, _ = line
    edges = tuple(replace(e, outcome=LAB + "Overfilled") if e.path.endswith("Filling_MoveToUnloading") else e
                  for e in graph.nodes[E].edges)
    found = check_bound(edited(graph, E, edges=edges), reading, envs)
    assert [(f.code, f.path.rsplit("/", 1)[-1], f.severity) for f in found] == [
        ("graph.guard-outcome", "Filling_MoveToUnloading", "error")]


def test_a_role_without_a_candidate_read_is_not_judged(line):
    graph, reading, envs, _ = line
    filling = f"{E}/Filling"
    graph = replace(graph, roles={**graph.roles, "Elsewhere": Role("Elsewhere", only=("urn:elsewhere",))})
    assert check_bound(edited(graph, filling, binding=Binding("Elsewhere")), reading, envs) == ()


def dosing(aas: str, changes: str, outcomes: tuple = ()) -> Capability:
    at = "CapabilityDescription/Dosing"
    effect = Effect(f"{at}/End/Term_00", Fluent(f"{at}/End/Term_00/Term_00", changes, SubjectRef(0)), "increase")
    one_of = (OneOf(LAB + "DoseResult", tuple(Outcome(o, LAB + o, ()) for o in outcomes)),) if outcomes else ()
    return Capability(aas, at, LAB + "Dosing", (FixedSubject("This", aas),), end=(effect, *one_of))


def g03():
    """g03 with its pump role restricted to one instance (no environments: the candidates are the role's Only)."""
    graph = read_graph(json.loads((FIXTURES / "g03-repeat-until" / "aas.json").read_text(encoding="utf-8"))).graph
    until = graph.nodes[f"{E}/Dose"].repeat.until
    wanted = next(t.fluent.property for t in until.terms)
    pump = "urn:pump"
    graph = replace(graph, roles={**graph.roles, "Pump": Role("Pump", only=(pump,))})
    return graph, pump, wanted, until.path


def test_an_until_the_body_changes_is_fine():
    graph, pump, wanted, _ = g03()
    assert check_bound(graph, Reading((dosing(pump, wanted),), (), (), ())) == ()


def test_an_until_nothing_in_the_body_changes_is_a_warning():
    graph, pump, _, until = g03()
    found = check_bound(graph, Reading((dosing(pump, LAB + "Temperature"),), (), (), ()))
    assert [(f.code, f.path, f.severity) for f in found] == [("graph.until", until, "warning")]


def test_every_candidate_must_have_the_outcome():
    """A role may be filled by any candidate, so each of their capabilities needs the guard's Outcome."""
    graph, pump, wanted, _ = g03()
    other = pump + "-2"
    dispense = f"{E}/Dose/Dispense"
    graph = replace(graph, roles={**graph.roles, "Pump": Role("Pump", only=(pump, other)), "Last": Role("Last", only=(pump,))})
    root = graph.nodes[E]
    after = f"{E}/After"
    graph = replace(graph, nodes={**graph.nodes, after: Node(after, capability=LAB + "Dosing", binding=Binding("Last")),
                                  E: replace(root, children=(*root.children, after),
                                             edges=(Edge(f"{E}/Dose_After", f"{E}/Dose", after, outcome=LAB + "Full",
                                                         leaf=dispense),))})
    both = Reading((dosing(pump, wanted, ("Full",)), dosing(other, wanted, ("Full",))), (), (), ())
    assert check_bound(graph, both) == ()
    one = Reading((dosing(pump, wanted, ("Full",)), dosing(other, wanted)), (), (), ())
    assert [f.code for f in check_bound(graph, one)] == ["graph.guard-outcome"]
