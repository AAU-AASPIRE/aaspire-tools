"""A line program: the whole line controlled by one IEC 61499 program (modgen.line), made from the process graph and the line's
AASs (modgen.lineflow, modgen.lineaas). Run against the modules' own programs and the planar table in simulation:
aseptic-line/cell/tests/test_line_live.py."""
import itertools
import json
import xml.etree.ElementTree as ET

import pytest
import yaml

from iec61499_mgmt.sysfile import load_application
from modgen import LINES, generate, line_specs, load_any, load_line, project_dir, spec_file
from modgen.fbxml import Wiring, subscribe
from modgen.line import PARK
from modgen.lineaas import derive, dock, environments, shell, stations_of, with_process
from modgen.lineflow import HANDLING, OUTCOMES, Walk, flow, local
from modgen.linespec import LineSpec, line_spec
from modplan.execution import read_graph

ASEPTIC = LINES / "aseptic.yaml"
AASS = LINES / "aas"
ORDERS = ("Order0014", "Order0001")


@pytest.fixture(scope="module")
def spec() -> LineSpec:
    return load_line(ASEPTIC)


@pytest.fixture(scope="module")
def modules() -> list[dict]:
    return environments(AASS / "modules.json")


def base() -> dict:
    return yaml.safe_load(ASEPTIC.read_text(encoding="utf-8"))


def made(modules, order: str, configuration=None, line=None):
    envs, process = with_process(modules, AASS / f"{order}.json")
    return derive(envs, process, line or base(), configuration)


def graph(order: str):
    return read_graph(next(e for e in environments(AASS / f"{order}.json") if shell(e)["idShort"] == f"{order}Process")).graph


def changed(spec: LineSpec, change) -> LineSpec:
    data = base()
    change(data)
    return LineSpec.model_validate({**data, "modules": {n: spec.modules.get(n) or spec.modules["Stoppering"] for n in data["stations"]}})


# The flow of a process graph ---------------------------------------------------------------------------------------------

def test_a_graph_is_drawn_with_every_outcome():
    """Of the two rejections the plan has, one after each judgement, one block is made: nothing else is left to do after them."""
    assert [(s.name, s.then) for s in flow(graph("Order0014"))] == [
        ("Loading", (("", "Filling"),)), ("Filling", (("InTolerance", "Stoppering"), ("OutOfTolerance", "Rejecting"))),
        ("Stoppering", (("", "Capping"),)), ("Capping", (("", "Inspection"),)),
        ("Inspection", (("Passed", "Unloading"), ("Failed", "Rejecting"))), ("Unloading", (("", "good"),)), ("Rejecting", (("", "rejected"),))]
    assert [s.name for s in flow(graph("Order0001"))] == ["Loading", "Filling", "Stoppering", "Filling_2", "Stoppering_2", "Inspection", "Unloading",
                                                          "Rejecting"]


@pytest.mark.parametrize("order", ORDERS)
def test_a_unit_goes_the_way_the_agents_take_it(order):
    """Every combination of outcomes, walked by the agents' own reading of the graph and by the flow: the same steps, the same end."""
    agents = pytest.importorskip("aaspire_mas.line.graph")
    env = next(e for e in environments(AASS / f"{order}.json") if shell(e)["idShort"] == f"{order}Process")
    steps = {s.name: s for s in flow(graph(order))}
    guarded = [n for n, s in steps.items() if len(s.then) > 1]
    for outcomes in itertools.product(*[[o for o, _ in steps[n].then] for n in guarded]):
        came = dict(zip(guarded, outcomes))
        walk, at, way = agents.GraphWalk(agents.read(env)), next(iter(steps)), []
        while True:
            walk.passing()
            ready = walk.ready()
            while ready and ready[0].name in HANDLING:                  # landing and lifting: the program's shuttles do them for the step
                walk.complete(ready[0].id)
                walk.passing()
                ready = walk.ready()
            if not ready:
                break
            step = steps[at]
            assert local(step.process.capability) == ready[0].name and (step.process.refines or "")[-9:] == ready[0].refines[-9:]
            how = came.get(at, "")
            result = {"Passed": how == "Passed"} if how in OUTCOMES[0] else {"FillResult": f"https://smartproductionlab.aau.dk/semantics/{how}"} if how else {}
            walk.complete(ready[0].id, result)
            way.append(at)
            at = next(to for o, to in step.then if o == how)
        assert at in ("good", "rejected") and walk.finished, way
        assert (at == "rejected") == ("Rejecting" in way)


class Shape:
    """A graph by hand: processes with their capability, edges (first, second, outcome)."""

    def __init__(self, processes, edges, joins=()):
        from modplan.execution.graph import Edge, Graph, Process
        about = "https://smartproductionlab.aau.dk/semantics/"
        self.graph = Graph("aas", "sm", "G/Main", {p: Process(p, about + c, refines=p if c not in ("Rejecting", "Unloading") else None,
                                                             join=dict(joins).get(p)) for p, c in processes.items()},
                           tuple(Edge(f"e{i}", a, z, about + o if o else None) for i, (a, z, o) in enumerate(edges)))


def test_steps_side_by_side_are_done_one_after_the_other_and_joined():
    """Two inspections that both have to pass (Join All), and a rejection that either leads to (any)."""
    from modplan.execution.graph import Process
    alls = next((v for v in ("All", "https://smartproductionlab.aau.dk/ExecutionModel/ProcessStructures/Join/All/1/0")
                 if Process("p", join=v).runs([True, False]) is False), None)
    assert alls is not None
    shape = Shape({"Filling": "Stoppering", "Top": "Inspection", "Side": "Inspection", "Unloading": "Unloading", "Rejecting": "Rejecting"},
                  [("Filling", "Top", ""), ("Filling", "Side", ""), ("Top", "Unloading", "Passed"), ("Side", "Unloading", "Passed"),
                   ("Top", "Rejecting", "Failed"), ("Side", "Rejecting", "Failed")], [("Unloading", alls)])
    steps = {s.name: dict(s.then) for s in flow(shape.graph)}
    assert steps["Filling"] == {"": "Top"} and steps["Top"]["Passed"] == "Side"
    assert steps["Side"] == {"Passed": "Unloading", "Failed": "Rejecting"}
    after_top_failed = steps["Top"]["Failed"]                    # the other inspection is in the graph whatever this one says
    assert after_top_failed == "Side_way2" and steps[after_top_failed] == {"": "Rejecting"}


def test_a_condition_nobody_evaluates_is_refused():
    from dataclasses import replace
    shape = Shape({"A": "Filling", "B": "Stoppering"}, [("A", "B", "")]).graph
    with pytest.raises(ValueError, match="guarded by a condition"):
        Walk(replace(shape, edges=(replace(shape.edges[0], condition="Dry"),)))


# The line from its AASs --------------------------------------------------------------------------------------------------

def test_the_cells_line_is_what_its_aass_and_the_order_give(modules):
    """Nobody wrote the stations and the process of the specification by hand."""
    derived = made(modules, "Order0014")
    assert derived.data == base() and derived.notes == []


def test_the_modules_stand_where_the_agents_have_them(modules):
    aas, table = pytest.importorskip("aaspire_mas.line.aas"), pytest.importorskip("aaspire_mas.line.table")
    for station in stations_of(modules, None, []):
        name = shell(station.env)["idShort"]
        assert dock(modules, station.env)[:2] == aas.dock_point(modules, name)[:2], name
        assert station.dock[2] in (None, table.facing(modules, name)), name


def test_an_order_filled_twice_is_another_flow_of_the_same_types(spec, modules, tmp_path):
    """The values of each fill are the product's; a FORTE with the line's types takes the other flow without a build."""
    derived = made(modules, "Order0001")
    other = derived.spec()
    first, second = other.step("Filling"), other.step("Filling_2")
    assert (first.with_["Volume"], second.with_["Volume"]) == (0.5, 1) and other.pool(first) == other.pool(second)
    assert [(o.least, o.most, o.next) for o in second.outcomes.values()] == [(0.9, 1.1, "Stoppering_2"), (None, None, "Rejecting")]
    assert other.makes_room == {"Loading", "Filling_2"} and spec.makes_room == {"Loading"}
    assert any("different parts" in note for note in derived.notes)
    # The order's plan lands the shuttle for each fill and each stopper; the other order's does not.
    assert [s.step for s in other.process if s.landed] == ["Filling", "Stoppering", "Filling_2", "Stoppering_2"] and not any(s.landed for s in spec.process)
    before, after = ({f.name: f.read_bytes().replace(b"\r\n", b"\n") for f in (root / "Type Library").rglob("*.fbt")}
                     for root in (project_dir(spec.project), generate(other, tmp_path / "Other").root))
    assert set(before) - set(after) == {"SK_Capping.fbt", "SV_Capping.fbt", "ST_Capping.fbt"} and set(after) <= set(before)
    assert {k for k in after if before[k] != after[k]} == set()


def test_the_modules_elsewhere_are_other_docks_and_waiting_places(modules):
    pytest.importorskip("planar.autolayout")
    line = json.loads((AASS / "moved.json").read_text(encoding="utf-8"))
    spec = made(modules, "Order0014", line).spec()
    assert spec.stations["Filling"].dock == (60, 600, 90) and spec.stations["Stoppering2"].dock == (360, 840, 0)
    assert spec.stations["Loading"].dock[:2] == (120, 120) and len(spec.table.parking) == 3
    line["modules"] = [m for m in line["modules"] if m["id"] != "Stoppering 2"]
    assert made(modules, "Order0014", line).spec().step("Stoppering").stations == ["Stoppering"]
    line["modules"] = [m for m in line["modules"] if m["kind"] != "capping"]
    with pytest.raises(ValueError, match="Capping: no module on the line offers"):
        made(modules, "Order0014", line)


def test_a_line_configurations_aas_moves_the_modules(modules):
    """The web UI's line configurations (LineConfiguration AAS) say at which of the line's places each module stands."""
    from modgen.lineaas import configured
    from modreg import frames
    moved = {"Filling": (500.0, 1000.0)}
    line, place = "urn:line", "Place_North"
    where = {"idShort": place, "supplementalSemanticIds": [{"keys": [{"value": "https://smartproductionlab.aau.dk/semantics/ModulePlace"}]}],
             "value": [{"idShort": k, "value": str(v)} for k, v in zip(("X", "Y", "Yaw"), (*moved["Filling"], -90.0))]}
    the_line = {"assetAdministrationShells": [{"id": line, "idShort": "TheLine", "assetInformation": {}}], "submodels": [
        {"id": "urn:vars", "idShort": "Variables", "submodelElements": [{"idShort": "Measurements", "value": [{"idShort": "Coordinates", "value": [where]}]}]}]}
    envs = json.loads(json.dumps(modules))
    filling = next(e for e in envs if shell(e)["idShort"] == "FillingModule")
    filling["submodels"].append({"id": "urn:par", "idShort": "Parameters", "submodelElements": [{"idShort": "Installation", "value": [{"idShort": "Place", "value": ""}]}]})
    key = lambda *ids: {"value": {"keys": [{"value": i} for i in ids]}}                              # noqa: E731
    from aas_model.constants import LINE_CONFIGURATION_TYPE
    configuration = {"assetAdministrationShells": [{"id": "urn:c", "idShort": "C", "assetInformation": {"assetType": LINE_CONFIGURATION_TYPE}}],
                     "submodels": [{"idShort": "LineLayout", "submodelElements": [
                         {"idShort": "Line", **key(line)},
                         {"idShort": "Modules", "value": [{"value": [{"idShort": "Module", **key(shell(filling)["id"])}, {"idShort": "Place", **key(place)}]}]}]}]}
    before = frames.where(envs, "FillingModule", "ModuleBase").position[:2]
    after, rest = configured([*envs, the_line], configuration)
    assert rest is None and frames.where(after, "FillingModule", "ModuleBase").position[:2] == moved["Filling"] != before


def test_what_nobody_can_do_is_an_error_that_says_why(modules):
    without = [e for e in modules if shell(e)["idShort"] != "InspectionModule"]
    with pytest.raises(ValueError, match="Inspection: no module on the line offers"):
        made(without, "Order0014")
    with pytest.raises(ValueError, match="no AAS Order9"):
        derive(modules, "Order9", base())


# The specification -------------------------------------------------------------------------------------------------------

def test_a_steps_skill_is_read_from_its_modules_specification(spec):
    assert ASEPTIC in line_specs() and isinstance(load_any(ASEPTIC), LineSpec)
    assert [s.step for s in spec.way] == ["Loading", "Filling", "Stoppering", "Capping", "Inspection", "Unloading"]
    filling, inspection = spec.pool(spec.step("Filling")), spec.pool(spec.step("Inspection"))
    assert set(spec.parameters(filling)) == {"Volume", "InsertPosition"}
    assert spec.results(inspection)["Passed"]["type"] == "BOOL"
    assert spec.modules["Stoppering2"].module != spec.modules["Stoppering"].module
    assert load_any(spec_file("filling")).module == "Filling"


@pytest.mark.parametrize("change, message", [
    (lambda d: d["process"][1].update(skill="Labelling"), "offers no skill Labelling"),
    (lambda d: d["process"][1].update({"with": {"Colour": 1}}), "has no parameter Colour"),
    (lambda d: d["process"][1].update({"with": {"Volume": 20}}), "Volume = 20 is not from 0.5 to 10"),
    (lambda d: d["process"][4]["outcomes"]["Passed"].update(result="Clean"), "Clean is no result of Inspection"),
    (lambda d: d["process"][4]["outcomes"]["Failed"].update(result="Passed", most=0), "the last holds otherwise"),
    (lambda d: d["process"][4]["outcomes"]["Failed"].update(next="Reworking"), "no step Reworking"),
    (lambda d: d["process"][3].update(next="Filling"), "a unit goes forwards only"),
    (lambda d: d["process"][2].update(next="Inspection"), "nothing leads to Capping"),
    (lambda d: d["process"][2].update(stations=["Stoppering", "Stoppering3"]), "no station Stoppering3"),
    (lambda d: d["process"][2].update(stations=["Stoppering"]), "Stoppering2 has nothing to do"),
    (lambda d: d["process"][2].update(stations=["Stoppering", "Stoppering2", "Capping"]), "Capping must do one skill"),
    (lambda d: d["process"][2].update(step="Filling"), "Filling is taken or used twice"),
    (lambda d: d["table"]["parking"].pop("ParkEast"), "a parking place of its own"),
    (lambda d: d["stations"]["Filling"].update(counts={"Slot": 25}), "Filling has no parameter Slot"),
    (lambda d: d.update(targets={**d["targets"], "lab": {"host": "lab"}}), "no endpoint for the target lab"),
])
def test_what_does_not_fit_is_an_error(spec, change, message):
    with pytest.raises(ValueError, match=message):
        changed(spec, change)


def test_the_project_in_the_line_is_what_its_specification_gives(spec, tmp_path):
    """Nobody edited the generated project, and the generator still writes the same."""
    made = generate(spec, tmp_path / spec.project)
    committed = project_dir(spec.project)
    files = sorted(p.relative_to(made.root).as_posix() for p in made.root.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(committed).as_posix() for p in committed.rglob("*") if p.is_file())
    different = [f for f in files if (made.root / f).read_bytes().replace(b"\r\n", b"\n") != (committed / f).read_bytes().replace(b"\r\n", b"\n")]
    assert different == []


# The program -------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app(spec):
    return load_application(project_dir(spec.project) / f"{spec.project}.sys", spec.line)


def test_a_shuttles_route_is_the_process(spec, app):
    """Each shuttle has the steps with what follows each outcome; what nobody can tell of keeps its shuttle."""
    events = set(app.event_connections)
    for n in range(1, spec.table.shuttles + 1):
        at = f"Shuttle{n}."
        wired = {(a.removeprefix(at), z.removeprefix(at)) for a, z in events if a.startswith(at) and z.startswith(at)}
        assert {("Unit.MAKE", "Loading.START"), ("Loading.DONE", "Filling.START"), ("Filling.DONE", "Filling_InTolerance.REQ"),
                ("Filling_InTolerance.YES", "Stoppering.START"), ("Filling_InTolerance.NO", "Rejecting.START"), ("Stoppering.DONE", "Capping.START"),
                ("Capping.DONE", "Inspection.START"), ("Inspection.DONE", "Inspection_Passed.REQ"), ("Inspection_Passed.YES", "Unloading.START"),
                ("Inspection_Passed.NO", "Rejecting.START"), ("Unloading.DONE", "Unit.GOOD"), ("Rejecting.DONE", "Unit.REJECTED")} <= wired
        assert {(f"{s}.FAILED", "Rejecting.START") for s in ("Filling", "Stoppering", "Capping", "Inspection")} <= wired
        assert {(f"{s}.FAILED", "Unit.LOST") for s in ("Loading", "Unloading", "Rejecting")} <= wired
        assert {(f"{s.step}.LOST", "Unit.LOST") for s in spec.process} <= wired and (f"{PARK}.DONE", "Unit.HOME") in wired
        assert app.parameters[f"{at}Filling.V1"] == "2.0" and app.parameters[f"{at}Filling_InTolerance.Least"] == "1.9"
        assert app.parameters[f"{at}Shuttle.MemberRoot"].strip('"') == f"/Objects/2:PlanarShuttle{n}"
    homes = {tuple(app.parameters[f"Shuttle{n}.Shuttle.Home{k}"] for k in ("X", "Y")) for n in (1, 2, 3)}
    assert len(homes) == 3


def test_every_station_names_its_pool_and_a_place_of_its_own_in_it(spec, app):
    seats = {}
    for pool in spec.pools:
        for name in pool.stations:
            assert app.parameters[f"{name}.Pool"] == f'"{pool.name}"' == app.parameters[f"Pool{pool.name}.Pool"]
            seats.setdefault(pool.name, []).append(app.parameters[f"{name}.Seat"])
    assert seats["Stoppering"] == ['"1"', '"2"'] and all(len(set(s)) == len(s) for s in seats.values())
    assert app.parameters["AllTaken.Expected"] == app.parameters["AllGiven.Expected"] == str(3 + len(spec.stations))
    assert app.parameters["Loading.Count_Slot"] == "25"


def test_a_second_station_or_another_order_is_a_change_of_the_specification_only(spec, tmp_path):
    """The types stay as they are: what is new is blocks and lines, which a FORTE that runs can take."""
    def other(d):
        d["stations"]["Stoppering3"] = {**d["stations"]["Stoppering2"], "dock": [120, 780, 0]}
        d["process"][2]["stations"].append("Stoppering3")
        d["process"][2]["next"], d["process"][3]["next"] = "Inspection", "Unloading"
        d["process"][4]["outcomes"]["Passed"]["next"] = "Capping"
    made = generate(changed(spec, other), tmp_path / "Other")
    before, after = ({k: f.read_bytes() for f in (root / "Type Library").rglob("*.fbt") for k in [f.name]}
                     for root in (project_dir(spec.project), made.root))
    same = lambda b: b.replace(b"\r\n", b"\n")  # noqa: E731
    assert {k for k in before if same(before[k]) != same(after[k])} == set()
    app = load_application(made.root / f"{spec.project}.sys", spec.line)
    assert ("Shuttle1.Stoppering.DONE", "Shuttle1.Inspection.START") in set(app.event_connections)
    assert app.parameters["Stoppering3.Seat"] == '"3"'


def test_a_specification_can_be_read_from_data(spec):
    assert line_spec(base()).way == spec.way


def test_every_block_and_pin_says_what_it_is_for(spec):
    root = project_dir(spec.project)
    for path in (root / "Type Library").rglob("*.fbt"):
        if {"Std", "Generic"} & set(path.parts):
            continue
        tree = ET.parse(path).getroot()
        pins = [el for el in tree.find("InterfaceList").iter() if el.tag in ("Event", "VarDeclaration")]
        assert [p.get("Name") for p in pins if not p.get("Comment")] == [], path.name
        names = [p.get("Name").upper() for p in pins]
        assert len(set(names)) == len(names), path.name                  # IEC names do not tell case apart
    system = ET.parse(root / f"{spec.project}.sys").getroot()
    assert [b.get("Name") for b in system.iter() if b.tag in ("FB", "SubApp") and not b.get("Comment")] == []


def test_a_channel_with_a_loose_value_is_not_generated(tmp_path):
    """FORTE refuses a local channel whose ends differ in one type, and a value nothing is connected to has no type."""
    net = Wiring()
    net.fb("From", subscribe(2), QI="TRUE")
    net.da("Ids.Id", "From.ID")
    net.da("From.RD_1", "Logic.Where")
    with pytest.raises(ValueError, match="RD_2"):
        net.check_channels()
    net.da("From.RD_2", "Logic.Phase")
    net.check_channels()
