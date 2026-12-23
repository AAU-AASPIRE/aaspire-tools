"""modorder.eligibility (plan D76): who can carry out each step of a product, which instances behave alike and which may fill
a role of the planned graph, on aas-model's line and variants of it made here."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("rdflib")

from aas_model.id_injector import inject_ids
from aas_model.product_instances.vial_2ml import vial_2ml
from aas_model.resource_instances.modules.filling_module import filling_module
from aas_model.resource_instances.nests import NESTS
from aas_model.resource_instances.stations.capping_station import capping_station
from aas_model.resource_instances.stations.inspection_station import inspection_station
from aas_model.resource_instances.stations.stoppering_station import stoppering_station
from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1, planar_shuttle_2
from modorder import eligibility as e
from modorder.aas import order_environment, read_order
from modorder.order import requested
from modorder.planning import Planner, merged
from modplan.execution import read
from modreg import model

AAS = "https://smartproductionlab.aau.dk/aas/"
FILLING = ("OfferedCapabilities", "Filling")


def built(make) -> dict:
    asset = make()
    inject_ids(asset)
    return model.environment(asset)


@pytest.fixture(scope="module")
def base():
    return {name: built(make) for name, make in {
        "vial": vial_2ml, "filling": filling_module, "stoppering": stoppering_station, "capping": capping_station,
        "inspection": inspection_station, "shuttle1": planar_shuttle_1, "shuttle2": planar_shuttle_2}.items()}


@pytest.fixture
def line(base):
    return copy.deepcopy(base)


def twin(env: dict, old: str, new: str) -> dict:
    """The same resource under another name."""
    return json.loads(json.dumps(env).replace(f"{AAS}{old}", f"{AAS}{new}").replace(f'"idShort": "{old}"', f'"idShort": "{new}"'))


def prop(env: dict, capability: tuple[str, str], name: str) -> dict:
    """The value element of a property of a capability."""
    sm = next(s for s in env["submodels"] if s["idShort"] == "CapabilityDescription")
    at = sm["submodelElements"]
    for key in (*capability, "PropertySet", name):
        at = next(x for x in at if x["idShort"] == key)["value"]
    return at[0]


def drop(env: dict, capability: tuple[str, str], name: str) -> None:
    sm = next(s for s in env["submodels"] if s["idShort"] == "CapabilityDescription")
    at = sm["submodelElements"]
    for key in (*capability, "PropertySet"):
        at = next(x for x in at if x["idShort"] == key)["value"]
    at[:] = [x for x in at if x["idShort"] != name]


def ids(envs) -> set[str]:
    return {env["assetAdministrationShells"][0]["id"].removeprefix(AAS) for env in envs}


def planned(line: dict, *extra: dict) -> tuple[set[str], list]:
    envs = [*line.values(), *extra]
    judged = e.verdicts(line["vial"], envs)
    return ids(e.planned_on(envs, read(merged(envs)), e.barred(judged))), judged


def test_every_step_of_the_vial_can_be_done_by_its_station(line):
    judged = e.verdicts(line["vial"], list(line.values()))
    assert {(v.step, v.resource.removeprefix(AAS)): v.eligible for v in judged} == {
        ("Filling", "FillingModule"): True, ("Stoppering", "StopperingModule"): True,
        ("Capping", "CappingModule"): True, ("Inspection", "InspectionModule"): True}
    assert e.unmet(line["vial"], judged) == [] and e.notes(judged) == []       # Density and FillWeight are not asked


def test_a_vial_no_module_can_fill_is_refused_with_why(line):
    prop(line["vial"], ("RequiredCapabilities", "Filling"), "FillVolume")["value"] = "20.0"
    (said,) = e.unmet(line["vial"], e.verdicts(line["vial"], list(line.values())))
    assert said.startswith("Filling: no resource can do it: FillingModule: ") and "required 20.0" in said


def test_a_property_a_station_does_not_state_leaves_it_out(line):
    drop(line["capping"], ("OfferedCapabilities", "Capping"), "CapDiameter")
    (said,) = e.unmet(line["vial"], e.verdicts(line["vial"], list(line.values())))
    assert said.startswith("Capping: ") and "not described" in said


def test_a_capability_nobody_offers_is_said(line):
    del line["inspection"]
    assert e.unmet(line["vial"], e.verdicts(line["vial"], list(line.values()))) == [
        "Inspection: no resource on the line offers Inspection"]


def test_of_two_modules_with_other_ranges_only_the_fitting_one_is_planned_on(line):
    small = twin(line["filling"], "FillingModule", "ASmallFiller")             # before it by id
    prop(small, FILLING, "FillVolume")["max"] = "1.0"
    kept, judged = planned(line, small)
    assert "FillingModule" in kept and "ASmallFiller" not in kept
    assert e.unmet(line["vial"], judged) == []
    (note,) = e.notes(judged)
    assert note.startswith("Filling: ASmallFiller left out: ") and "1.0" in note


def test_modules_that_differ_in_values_only_are_planned_on_as_one(line):
    other = twin(line["filling"], "FillingModule", "OtherFiller")
    prop(other, FILLING, "FillVolume")["max"] = "5.0"
    kept, _ = planned(line, other)
    assert len({"FillingModule", "OtherFiller"} & kept) == 1


def test_modules_that_behave_differently_are_both_planned_on(line):
    other = twin(line["filling"], "FillingModule", "OtherFiller")
    changed(other)
    kept, _ = planned(line, other)
    assert {"FillingModule", "OtherFiller"} <= kept


def test_interchangeable_shuttles_are_one_and_nests_all_stay(line):
    nests = [built(make) for make in NESTS]
    kept, _ = planned(line, *nests)
    assert "PlanarShuttle1" in kept and "PlanarShuttle2" not in kept and ids(nests) <= kept


def graph(**roles):
    """A graph with a role per name: (its type, the capability its one process needs)."""
    return SimpleNamespace(
        roles={name: SimpleNamespace(type=f"{AAS}types/{kind}", only=()) for name, (kind, _) in roles.items()},
        processes={f"P/{name}": SimpleNamespace(capability=needs, binding=SimpleNamespace(role=name))
                   for name, (_, needs) in roles.items() if needs})


def test_a_role_is_filled_by_the_eligible_instances_of_its_class(line):
    small, other = (twin(line["filling"], "FillingModule", name) for name in ("ASmallFiller", "OtherFiller"))
    prop(small, FILLING, "FillVolume")["max"] = "1.0"
    prop(other, FILLING, "FillVolume")["max"] = "5.0"
    nests = [built(make) for make in NESTS]
    envs = [*line.values(), small, other, *nests]
    out = e.barred(e.verdicts(line["vial"], envs))
    lab = "https://smartproductionlab.aau.dk/semantics/"
    nest = sorted(ids(nests))[0]
    asked = graph(FillingModule=("FillingModule", f"{lab}Filling"), PlanarShuttle=("PlanarShuttle", f"{lab}Transporting"),
                  **{nest: ("Nest", None)})
    fills = {"FillingModule": [f"{AAS}FillingModule", f"{AAS}OtherFiller"],
             "PlanarShuttle": [f"{AAS}PlanarShuttle1", f"{AAS}PlanarShuttle2"], nest: [f"{AAS}{nest}"]}
    planned_on = {"FillingModule": f"{AAS}FillingModule", "PlanarShuttle": f"{AAS}PlanarShuttle1", nest: f"{AAS}{nest}"}
    assert e.roles(asked, envs, read(merged(envs)), out, planned_on) == (fills, [])
    assert e.roles(asked, envs, read(merged(envs)), out) == (fills, [])                   # a named Process AAS: by the names


def changed(env: dict) -> dict:
    """The filling module with one condition fewer: it behaves differently."""
    sm = next(s for s in env["submodels"] if s["idShort"] == "CapabilityDescription")
    at = sm["submodelElements"]
    for key in (*FILLING, "CapabilityRelations", "ConditionSet", "Pre"):
        at = next(x for x in at if x["idShort"] == key)["value"]
    at.pop()
    return env


def test_a_role_is_of_the_class_it_was_planned_on_not_of_the_instance_its_name_reads_like(line):
    second = changed(twin(line["filling"], "FillingModule", "FillingModule2"))       # its role is named FillingModule too
    envs = [*line.values(), second]
    asked = graph(FillingModule=("FillingModule", "https://smartproductionlab.aau.dk/semantics/Filling"))
    reading = read(merged(envs))
    for one in ("FillingModule", "FillingModule2"):
        assert e.roles(asked, envs, reading, planned={"FillingModule": f"{AAS}{one}"}) == ({"FillingModule": [f"{AAS}{one}"]}, [])
    able, (said,) = e.roles(asked, envs, reading)                                      # a named Process AAS does not tell
    assert able == {"FillingModule": []} and "FillingModule, FillingModule2" in said


def test_a_step_that_requires_two_capabilities_needs_both(line):
    steps = next(s for s in line["vial"]["submodels"] if s["idShort"] == "ProductionSequence")["submodelElements"]
    steps = next(x for x in steps if x["idShort"] == "Steps")["value"]
    asks = [next(x for x in s["value"] if x["idShort"] == "RequiredCapabilities")["value"] for s in steps]
    asks[0].extend(asks[2])                                                            # Filling's step asks for Capping too
    del line["capping"]
    said = e.unmet(line["vial"], e.verdicts(line["vial"], list(line.values())))
    assert "Filling: no resource on the line offers Capping" in said


def test_an_order_that_cannot_be_made_is_refused_before_it_is_planned_and_keeps_why(line):
    prop(line["vial"], ("RequiredCapabilities", "Filling"), "FillVolume")["value"] = "20.0"
    order = requested(1, f"{AAS}Order0001", {"product": f"{AAS}Vial2mL", "quantity": 1})
    found = Planner(root="/nowhere").plan(order, list(line.values()), f"{AAS}Order0001Process")      # no planner is loaded
    assert len(found.reasons) == 1 and found.environment is None
    order.progress = {"admitted": 0, "running": 0, "finished": 0, "failed": 0}
    order.eligibility = {**found.eligibility, "roles": {"FillingModule": [f"{AAS}FillingModule"]}}
    env = order_environment(order)
    assert read_order(env["assetAdministrationShells"][0], env["submodels"]) == order
    filling = next(v for v in order.eligibility["steps"] if v["step"] == "Filling")
    assert not filling["eligible"] and "required 20.0" in filling["reasons"][0]
