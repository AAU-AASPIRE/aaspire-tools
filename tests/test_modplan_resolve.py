"""What the planner resolves of a Call (``modplan.execution.resolve``, D40, 4.13 step 4): an input read through the frame
chain, evaluated for the action with the subjects it binds; everything else is left to the tree."""
from __future__ import annotations

import copy

import pytest

from test_modplan_execution import EXAMPLES, _json                                               # noqa: E402

from aas_model.resource_instances.systems.planar_table import planar_table
from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
from modplan.execution import Literal, State, SubjectRef, Unresolved, needs_plan, planned, read
from modreg import model
from modsync.aasjson import at, submodel

LAB = "https://smartproductionlab.aau.dk/semantics/"


def line() -> list[dict]:
    """The examples' AASs (the filling module, its components, the vial), the planar table and a shuttle on it."""
    return [*(_json(p) for p in sorted(EXAMPLES.glob("*.json"))), built(planar_table()), built(planar_shuttle_1())]


def built(asset) -> dict:
    model.inject_ids(asset)
    return model.environment(asset)


def filling(envs: list[dict]):
    merged = {k: [x for e in envs for x in e.get(k, [])] for k in ("assetAdministrationShells", "submodels", "conceptDescriptions")}
    return next(c for c in read(merged).capabilities if c.path.endswith("OfferedCapabilities/Filling"))


def shuttle(envs: list[dict]) -> dict:
    return next(e for e in envs if e["assetAdministrationShells"][0]["idShort"] == "planarTableShuttle1AAS")


def test_the_nest_position_is_the_axis_origin_less_the_mount_of_the_shuttle_holding_the_unit():
    envs = line()
    capability = filling(envs)
    holder = shuttle(envs)["assetAdministrationShells"][0]["id"]
    # Only NestPosition is read through the frames; the volume, the rim and the insert depth the tree evaluates.
    assert [i.variable for i in capability.call.inputs if needs_plan(i.operand)] == ["NestPosition"]
    assert planned(capability, envs, {4: holder}) == {"NestPosition": 70.0}
    # A shuttle whose mount is higher (a taller nest on it) puts the nest nearer the needle.
    raised = copy.deepcopy(envs)
    mount = at(submodel(shuttle(raised), "Variables"), "Measurements", "Coordinates", "Mount")
    z = next(e for e in mount["value"] if e["idShort"] == "Z") if any(e["idShort"] == "Z" for e in mount["value"]) else None
    if z is None:
        mount["value"].append(z := {"idShort": "Z", "modelType": "Property", "valueType": "xs:double", "value": "0.0"})
    z["value"] = "42.5"                                 # 12.5 above the shuttles' 30
    assert planned(filling(raised), raised, {4: holder}) == {"NestPosition": 57.5}


def test_the_lab_module_on_the_table_takes_the_mount_of_a_planar_shuttle():
    """The lab's filling module as modreg describes it (its Call written by meaning, call_form) and put on the line: the nest
    position is its needle axis's origin less the mount of the shuttle holding the unit, the shuttle the planar table's."""
    import sys
    from pathlib import Path
    from test_modreg_planar import SIM, envs_of
    examples = Path(__file__).resolve().parents[2] / "aseptic-line" / "cell" / "examples"
    if not examples.exists():
        pytest.skip("aseptic-line is not beside aaspire-tools")
    sys.path.insert(0, str(examples))
    try:
        import example_line
        resources, _ = example_line.build()
    finally:
        sys.path.remove(str(examples))
    table = envs_of(SIM)
    capability = next(c for c in read(resources["FillingModuleAAS"]).capabilities if c.path.endswith("OfferedCapabilities/Filling"))
    shuttle_id = table["PlanarShuttle1AAS"]["assetAdministrationShells"][0]["id"]
    holder = next(i for i, s in enumerate(capability.subjects) if getattr(s, "stands_for", "").endswith("/types/Shuttle"))
    assert planned(capability, [*resources.values(), *table.values()], {holder: shuttle_id}) == {"NestPosition": 70.0}


def test_what_the_planner_cannot_read_before_the_run_is_refused():
    envs = line()
    capability = filling(envs)
    with pytest.raises(Unresolved, match="not bound"):
        planned(capability, envs)                                  # which shuttle holds the unit: the plan's to say
    assert not needs_plan(Literal("number", 1.0)) and not needs_plan(State(SubjectRef(1), f"{LAB}RimHeight", "x"))
