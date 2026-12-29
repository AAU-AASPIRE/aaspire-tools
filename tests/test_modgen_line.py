"""A line program: the whole line controlled by one IEC 61499 program (modgen.line). Run against the modules' own programs and
the planar table in simulation: aseptic-line/cell/tests/test_line_live.py."""
import xml.etree.ElementTree as ET

import pytest
import yaml

from iec61499_mgmt.sysfile import load_application
from modgen import LINES, generate, line_specs, load_any, load_line, project_dir, spec_file
from modgen.line import PARK
from modgen.linespec import LineSpec

ASEPTIC = LINES / "aseptic.yaml"


@pytest.fixture(scope="module")
def spec() -> LineSpec:
    return load_line(ASEPTIC)


def changed(spec: LineSpec, change) -> LineSpec:
    data = yaml.safe_load(ASEPTIC.read_text(encoding="utf-8"))
    change(data)
    return LineSpec.model_validate({**data, "modules": {n: spec.modules.get(n) or spec.modules["Stoppering"] for n in data["stations"]}})


def test_a_steps_skill_is_read_from_its_modules_specification(spec):
    assert ASEPTIC in line_specs() and isinstance(load_any(ASEPTIC), LineSpec)
    assert [s.step for s in spec.steps] == ["Load", "Fill", "Stopper", "Cap", "Inspect", "Unload", "Reject"]
    fill, inspect = spec.process[1], spec.process[4]
    assert set(spec.parameters(fill)) == {"Volume", "InsertPosition"}
    assert spec.results(inspect)["Passed"]["type"] == "BOOL"
    assert spec.modules["Stoppering2"].module != spec.modules["Stoppering"].module
    assert load_any(spec_file("filling")).module == "Filling"


@pytest.mark.parametrize("change, message", [
    (lambda d: d["process"][1].update(skill="Labelling"), "offers no skill Labelling"),
    (lambda d: d["process"][1].update({"with": {"Colour": 1}}), "has no parameter Colour"),
    (lambda d: d["process"][1].update({"with": {"Volume": "Amount"}}), "the batch has no parameter Amount"),
    (lambda d: d["process"][4].update(passes="Clean"), "Clean is no result of Inspection"),
    (lambda d: d["process"][2].update(stations=["Stoppering", "Stoppering3"]), "no station Stoppering3"),
    (lambda d: d["process"][2].update(stations=["Stoppering"]), "Stoppering2 must do one step"),
    (lambda d: d["process"][2].update(stations=["Stoppering", "Stoppering2", "Capping"]), "Capping must do one step"),
    (lambda d: d["process"][2].update(step="Fill"), "Fill is taken or used twice"),
    (lambda d: d["table"].update(shuttles=4), "a parking place of its own"),
    (lambda d: d["table"]["parking"].pop("ParkEast"), "a parking place of its own"),
    (lambda d: d.update(targets={**d["targets"], "lab": {"host": "lab"}}), "no endpoint for the target lab"),
])
def test_what_does_not_fit_is_an_error(spec, change, message):
    with pytest.raises(ValueError, match=message):
        changed(spec, change)


def test_as_many_shuttles_as_docks_could_lock_each_other_in(spec):
    def short(d):
        d["process"] = [s for s in d["process"] if s["step"] in ("Load", "Cap", "Unload")]
        for name in ("Filling", "Stoppering", "Stoppering2", "Inspection"):
            del d["stations"][name]
    with pytest.raises(ValueError, match="3 shuttles for 3 docks can lock each other in"):
        changed(spec, short)

    def fewer(d):
        short(d)
        d["table"]["shuttles"] = 2
    assert changed(spec, fewer).table.shuttles == 2


def test_the_project_in_the_line_is_what_its_specification_gives(spec, tmp_path):
    """Nobody edited the generated project, and the generator still writes the same."""
    made = generate(spec, tmp_path / spec.project)
    committed = project_dir(spec.project)
    files = sorted(p.relative_to(made.root).as_posix() for p in made.root.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(committed).as_posix() for p in committed.rglob("*") if p.is_file())
    different = [f for f in files if (made.root / f).read_bytes().replace(b"\r\n", b"\n") != (committed / f).read_bytes().replace(b"\r\n", b"\n")]
    assert different == []


@pytest.fixture(scope="module")
def app(spec):
    return load_application(project_dir(spec.project) / f"{spec.project}.sys", spec.line)


def test_a_shuttles_route_is_the_process(spec, app):
    """Each shuttle has the steps in their order; what does not pass goes to the reject, what nobody can tell of keeps its shuttle."""
    events = set(app.event_connections)
    names = [s.step for s in spec.process]
    for n in range(1, spec.table.shuttles + 1):
        at = f"Shuttle{n}."
        assert (f"{at}Unit.MAKE", f"{at}{names[0]}.START") in events and (f"{at}{names[-1]}.DONE", f"{at}Unit.GOOD") in events
        for a, z in zip(names, names[1:]):
            assert (f"{at}{a}.DONE", f"{at}{z}.START") in events
        for step in names[1:-1]:
            assert {(f"{at}{step}.{how}", f"{at}Reject.START") for how in ("REFUSED", "FAILED")} <= events
        for step in (names[0], names[-1], "Reject", PARK):
            assert (f"{at}{step}.FAILED", f"{at}Unit.LOST") in events
        assert app.parameters[f"{at}Shuttle.MemberRoot"].strip('"') == f"/Objects/2:PlanarShuttle{n}"


def test_every_station_names_its_pool_and_a_place_of_its_own_in_it(spec, app):
    seats = {}
    for step in spec.steps:
        for name in step.stations:
            assert app.parameters[f"{name}.Pool"] == f'"{step.step}"' == app.parameters[f"Pool{step.step}.Pool"]
            seats.setdefault(step.step, []).append(app.parameters[f"{name}.Seat"])
    assert seats["Stopper"] == ['"1"', '"2"'] and all(len(set(s)) == len(s) for s in seats.values())
    answers = 3 + len(spec.stations) + len(spec.table.parking)
    assert app.parameters["AllTaken.Expected"] == app.parameters["AllGiven.Expected"] == str(answers)


def test_a_second_station_or_another_order_is_a_change_of_the_specification_only(spec, tmp_path):
    """The types stay as they are: what is new is blocks and lines, which a FORTE that runs can take."""
    def other(d):
        d["stations"]["Stoppering3"] = {**d["stations"]["Stoppering2"], "dock": [120, 780, 0]}
        d["process"][2]["stations"].append("Stoppering3")
        d["process"][3], d["process"][4] = d["process"][4], d["process"][3]
    made = generate(changed(spec, other), tmp_path / "Other")
    before, after = ({k: f.read_bytes() for f in (root / "Type Library").rglob("*.fbt") for k in [f.name]}
                     for root in (project_dir(spec.project), made.root))
    same = lambda b: b.replace(b"\r\n", b"\n")  # noqa: E731
    assert {k for k in before if same(before[k]) != same(after[k])} == set()
    app = load_application(made.root / f"{spec.project}.sys", spec.line)
    assert ("Shuttle1.Stopper.DONE", "Shuttle1.Inspect.START") in set(app.event_connections)
    assert app.parameters["Stoppering3.Seat"] == '"3"'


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
