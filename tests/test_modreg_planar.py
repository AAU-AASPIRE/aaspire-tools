"""The planar table's AASs (H3): the table and each shuttle described as modules of the planar
controller, with the flyway layout; a shuttle run from its AAS alone on the controller's simulation."""
import asyncio
import base64
import json
from pathlib import Path
import socket
import sys
import time

import pytest

from modsync.aasjson import at, children, submodel

from modreg import model
from modreg.frames import chain, coordinates, where
from modreg.ontology import Blueprint, check
from modreg.planar import ERRORS, NotShown, Table, _read, describe_all

ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = ROOT / "planar-controller"                # beside this repository; no dependency: skipped without it
SIM = Table(columns=4, rows=3, holes=frozenset({(2, 1)}), shuttles=(1, 2))


def envs_of(table: Table) -> dict[str, dict]:
    return {(env := model.build(p))["assetAdministrationShells"][0]["idShort"]: env for p in describe_all(table)}


def test_the_table_lists_its_shuttles_and_its_flyways_with_where_they_are():
    envs = envs_of(SIM)
    # A shuttle is its xbot: no AAS of the xbot apart from the shuttle's.
    assert list(envs) == ["PlanarTable", "PlanarShuttle1", "PlanarShuttle2"]
    nodes = {n["idShort"]: n for n in children(at(submodel(envs["PlanarTable"], "HierarchicalStructures"), "EntryNode"))}
    assert nodes["PlanarShuttle1"]["globalAssetId"] == envs["PlanarShuttle1"]["assetAdministrationShells"][0]["assetInformation"]["globalAssetId"]
    flyways = sorted(name for name in nodes if name.startswith("Flyway_"))
    assert len(flyways) == 11 and "Flyway_2_1" not in flyways                  # 4 x 3, the hole left out
    assert where(list(envs.values()), "PlanarTable", "Flyway_3_2").position == (840.0, 600.0, 0.0)
    assert nodes["Flyway_0_0"]["supplementalSemanticIds"][0]["keys"][0]["value"].endswith("/semantics/Flyway")
    # The frame the flyways are in, as the PMC is set up: the hole is a position without a flyway.
    frame = {e["idShort"]: at(e, "Value")["value"] for e in children(submodel(envs["PlanarTable"], "Parameters"))}
    assert frame == {"Columns": "4", "Rows": "3", "FlywaySize": "240.0", "Speed": "500.0", "Acceleration": "2000.0",
                     "TurnSpeed": "171.9", "TurnAcceleration": "573.0", "TravelSlack": "1.3", "TravelOverhead": "0.0",
                     "TravelTime": "Route * TravelSlack + TravelOverhead"}
    # The table's base is the root; a shuttle's xbot is relative to it and follows the controller's pose.
    assert chain(list(envs.values()), "PlanarShuttle1", "Xbot") == [("PlanarShuttle1", "Xbot"), ("PlanarTable", "TableBase")]
    xbot = coordinates(envs["PlanarShuttle1"])["Xbot"]
    assert {e["idShort"]: e["value"]["keys"][-1]["value"] for e in children(xbot) if e["idShort"].endswith("Source")} == {
        "XSource": "Xbot_X", "YSource": "Xbot_Y", "YawSource": "Xbot_Rz"}
    # Nothing of a FORTE program: no rule set; the controller's own errors beside the rules'.
    skills = submodel(envs["PlanarShuttle1"], "Skills")
    assert at(submodel(envs["PlanarShuttle1"], "Skills"), "RuleSet") is None
    assert {"NotOnTable", "XbotNotDetected", "NotPermitted"} <= {e["idShort"] for e in children(at(skills, "Errors"))}
    move = at(skills, "MoveToPosition")
    assert at(move, "Conditions") is None and at(move, "Completion") is None
    start = at(move, "Start", "Start")
    assert [v["value"]["idShort"] for v in start["outputVariables"]] == ["Accepted", "ErrorID", "ReachedX", "ReachedY", "ReachedRz"]
    # The controller names a method's arguments by what they are (FORTE by its block's ports); the DMP
    # calls a method with its arguments by name.
    action = at(submodel(envs["PlanarShuttle1"], "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata",
                "actions", "MoveToPosition_Start")
    inputs = [v["value"]["idShort"] for v in start["inputVariables"]]
    assert [p["idShort"] for p in children(at(action, "input", "properties"))] == inputs
    assert [p["idShort"] for p in children(at(action, "output", "properties"))] == ["Accepted", "ErrorID"]
    blueprint = Blueprint(ROOT / "ontologies" / "ARSO")
    for name, env in envs.items():
        assert check(env, blueprint).ok, name


def test_a_shuttle_lands_and_levitates_as_its_type_says():
    """Landing and Levitating (D81) for a planner: what they need and change is aas-model's PlanarShuttle's, the call the
    shuttle's own skill; its state Landed is observed from the xbot's."""
    from aas_model.id_injector import inject_ids
    from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
    from modplan.execution.read import read
    typed = planar_shuttle_1()
    inject_ids(typed)
    env = envs_of(SIM)["PlanarShuttle1"]

    def heights(environment) -> dict:
        found = {c.path.rsplit("/", 1)[-1]: c.to_canonical() for c in read(environment).capabilities}
        return {name: {k: v for k, v in found[name].items() if k != "aas"} for name in ("Landing", "Levitating")}
    ours = heights(env)
    assert ours == heights(model.environment(typed)) and ours["Landing"] != ours["Levitating"]
    knowledge = {v["idShort"] for v in children(at(submodel(env, "Variables"), "Knowledge"))}
    configured = at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")["value"]
    landed = next(c for c in configured if c["displayName"][0]["text"] == "Landed")
    assert "Landed" in knowledge and b"XBOT_LANDED" in base64.b64decode(at(landed, "Transformation")["value"])
    height = at(submodel(env, "Skills"), "Levitate", "Start", "Start")["inputVariables"]
    assert [(v["value"]["idShort"], v["value"].get("value")) for v in height][1:] == [("Z", "1.0")]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def controllers():
    """Makes the planar controller on its simulated driver, in this process (as its own tests run it):
    ``controllers(xbots, **speeds)`` gives the controller, its OPC UA server (not started) and endpoint."""
    if not (CONTROLLER / "planar").is_dir():
        pytest.skip("needs the planar controller beside this repository")
    sys.path[:0] = [str(CONTROLLER), str(CONTROLLER / "tests")]
    from planar.layout import Layout
    from planar.modules import PlanarController
    from planar.opcua_server import OpcUaServer
    from planar.sim_driver import SimDriver
    made = []

    def make(xbots: dict, **speeds):
        # The controller gives each straight move its speed (planar-controller, 10 Nov); the simulated table turns at its own.
        turns = {k: v for k, v in speeds.items() if k.startswith("turn_")}
        sim = SimDriver(Layout(cols=SIM.columns, rows=SIM.rows, holes=SIM.holes), xbots, **turns)
        ctl = PlanarController(sim, sorted(xbots), **{k: v for k, v in speeds.items() if k not in turns})
        ctl.coordinator.on_tick.insert(0, lambda: sim.advance(time.monotonic()))
        endpoint = f"opc.tcp://127.0.0.1:{free_port()}/"
        made.append(ctl)
        return ctl, OpcUaServer(ctl, endpoint), endpoint

    try:
        yield make
    finally:
        for ctl in made:
            ctl.shutdown()
        del sys.path[:2]


@pytest.fixture
def controller(controllers):
    return controllers({1: (0.06, 0.06, 0.0), 2: (0.90, 0.66, 0.0)})


def test_a_shuttle_is_moved_from_its_aas_alone(controller):
    ctl, server, endpoint = controller
    asyncio.run(_serving(ctl, server, _move(endpoint)))


def test_the_table_is_read_from_the_controller(controller):
    """Its layout once the PMC is connected, and the shuttles it offers."""
    ctl, server, endpoint = controller
    asyncio.run(_serving(ctl, server, _layout(endpoint)))


def test_the_line_runs_to_the_docks_its_aass_say(controllers):
    """H5: the planar controller's line scenario (product agents taking shuttles through Infeed,
    Filling, Stoppering, Capping, Outfeed) with each dock where the AASs of the line and its
    modules put it, in the table's frame, instead of the scenario's own."""
    import inspect
    from line_scenario import run_line, summary
    if "places" not in inspect.signature(run_line).parameters:
        pytest.skip("the planar controller in the submodule takes no docks from outside yet")
    from conftest import EXAMPLES, need_line
    need_line()
    sys.path.insert(0, str(EXAMPLES))
    try:
        import example_line
        resources, _ = example_line.build()
        places = example_line.docks([example_line.table(), example_line.line(resources), *resources.values()])
    finally:
        sys.path.remove(str(EXAMPLES))
    # Three xbots on the flyway centres of the left column, fast moves: as the scenario's own test.
    ctl, server, endpoint = controllers({1: (0.12, 0.12, 0.0), 2: (0.12, 0.36, 0.0), 3: (0.12, 0.60, 0.0)},
                                        speed=2.0, accel=10.0, turn_speed=20.0, turn_accel=200.0)
    found = {}

    async def line():
        found["report"] = await run_line(endpoint, agents=2, products=2, process_s=(0.1, 0.2), fail_p=0.0,
                                         sample=False, places=places)

    asyncio.run(_serving(ctl, server, line()))
    report = found["report"]
    assert not report.problems, summary(report)
    assert [p.outcome for p in report.products] == ["finished"] * 4
    assert {dock for p in report.products for dock, _ in p.steps} == set(places)


async def _serving(ctl, server, work):
    await server.init()
    ctl.start()
    serving = asyncio.create_task(server.run())
    try:
        await asyncio.sleep(0.5)
        await work
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)


def resources_of(envs: dict[str, dict]) -> dict:
    """The modules of the AASs as modlink reads them from one environment."""
    from modlink import aas
    whole = {"assetAdministrationShells": [e["assetAdministrationShells"][0] for e in envs.values()],
             "submodels": [s for e in envs.values() for s in e["submodels"]]}
    return {r.id_short: r for r in (aas.describe(e) for e in aas.environments(json.loads(json.dumps(whole))) if e.is_module)}


async def _to_execute(table) -> None:
    from modlink.module import Module
    async with table.connect() as link:
        assert await link.wait_connected(10)
        await Module(link, table.root, "agent-1", table).bring_to_execute(30)


async def _move(endpoint: str):
    from modlink.codes import ModuleState
    from modlink.module import Module, Refused
    resources = resources_of(envs_of(Table(SIM.columns, SIM.rows, SIM.shuttles, SIM.holes, endpoint)))
    assert set(resources) == {"PlanarTable", "PlanarShuttle1", "PlanarShuttle2"}
    await _to_execute(resources["PlanarTable"])
    shuttle = resources["PlanarShuttle1"]
    assert shuttle.skills["MoveToPosition"].held_by == ""                  # the shuttle's own skill
    async with shuttle.connect() as link:
        assert await link.wait_connected(10)
        moved = Module(link, shuttle.root, "agent-1", shuttle)
        await moved.wait_state(ModuleState.EXECUTE, timeout=30)
        await moved.occupy()
        run = await moved.run("MoveToPosition", 780.0, 660.0, 90.0, timeout=60)
        assert run.succeeded, run
        assert run.results["ReachedX"] == 780.0 and run.results["ReachedY"] == 660.0
        assert (await moved.run("Land", timeout=10)).succeeded              # set down, it does not move until it is lifted
        with pytest.raises(Refused, match=f"ErrorID {ERRORS['XbotLanded']}"):
            await moved.run("MoveToPosition", 120.0, 120.0, 90.0, timeout=10)
        assert (await moved.run("Levitate", 3.0, timeout=10)).succeeded
        assert (await moved.run("MoveToPosition", 120.0, 120.0, 90.0, timeout=60)).succeeded
        await moved.release()


async def _layout(endpoint: str):
    try:
        await _read(endpoint, 10)
    except NotShown as e:
        if "shows no" in str(e):
            pytest.skip("the planar controller in the submodule does not show its layout yet")
        assert "not been connected" in str(e)
    await _to_execute(resources_of(envs_of(Table(SIM.columns, SIM.rows, SIM.shuttles, SIM.holes, endpoint)))["PlanarTable"])
    assert await _read(endpoint, 10) == Table(SIM.columns, SIM.rows, SIM.shuttles, SIM.holes, endpoint, 2, 240.0)
