"""A combined module: one software module out of several physical ones it commands over OPC UA (modgen.members).
Against its members on real FORTEs: aseptic-line/cell/tests/test_combined_live.py."""
import pytest

from modgen import SPECS, combined_specs, generate, load, spec_file
from modgen.components import joined
from modgen.spec import ModuleSpec
from modpy.run import unsupported
from modsync.compare import expected

FILL_STOP = SPECS / "combined" / "fill-stop.yaml"


def written() -> dict:
    """The combined module's specification as it is written, before its members' are read into it."""
    import yaml
    return yaml.safe_load(FILL_STOP.read_text(encoding="utf-8"))


def made(data: dict) -> ModuleSpec:
    return ModuleSpec.model_validate(joined(data, FILL_STOP.parent, list(data["targets"])))


def links(spec: ModuleSpec, target: str = "pi") -> set[tuple[str, str]]:
    return set(expected(spec, target).event_connections)


def test_what_a_members_specification_says_is_read_from_it():
    spec, filling = load(FILL_STOP), load(SPECS / "filling.yaml")
    assert spec_file("fill-stop") == FILL_STOP and FILL_STOP in combined_specs()
    filler, press = spec.members["Filler"], spec.members["StopperPress"]
    assert (filler.module, filler.opcua_root) == ("Filling", "/Objects/Filling")
    assert filler.endpoints == {"pc": "opc.tcp://localhost:4841", "pi": f"opc.tcp://{filling.targets['pi'].host}:4840"}
    its, at_home = spec.skills["Filling"], filling.composites["Filling"]
    assert {n: (p.type, p.minimum, p.maximum) for n, p in its.parameters.items()} == \
        {n: (p.type, p.minimum, p.maximum) for n, p in at_home.parameters.items()}
    assert (its.result_types["FillWeight"].type, its.result_types["FillWeight"].unit) == ("LREAL", "g")
    assert set(spec.capabilities) >= {"Filling", "Stoppering"}
    # The second member stands one flyway further along y, and so do its points.
    stoppering = load(SPECS / "stoppering.yaml")
    for name, point in stoppering.points.items():
        assert spec.points[name].location.y == point.location.y + press.location.y == point.location.y + 240.0
        assert spec.points[name].location.x == point.location.x


@pytest.mark.parametrize("change, message", [
    (lambda d: d["skills"]["Filling"].update(skill="Labelling"), "offers no skill Labelling"),
    (lambda d: d["skills"]["Filling"].update(member="Labeller"), "unknown member Labeller"),
    (lambda d: d["skills"]["Filling"].update(equipment="Pump"), "carried out by the member"),
    (lambda d: d["skills"]["Filling"].update(parameters={"Volume": {"maximum": 20.0}}), "beyond the member's own limits"),
    (lambda d: d["skills"]["Filling"].update(parameters={"Colour": {"default": 1.0}}), "no such parameter"),
    (lambda d: d["members"]["Filler"].update(module="labelling"), "no specification labelling.yaml"),
    (lambda d: d["members"]["Filler"].update(endpoints={"pc": "http://localhost"}), "opc.tcp"),
    (lambda d: d["members"].update(Third={"module": "capping"}), "no skill of this module is carried out by it"),
    (lambda d: d["targets"].update(bench={"host": "bench"}), "no endpoint on target"),
    (lambda d: d["members"]["StopperPress"].update(location={"rz": 90.0}), "x, y and z only"),
    (lambda d: d["composites"]["FillAndStopper"].update(execute=[{"parallel": [["Filling"], ["Filling"]]}], results={}),
     "two branches use"),
])
def test_what_does_not_fit_is_an_error(change, message):
    data = written()
    change(data)
    with pytest.raises(ValueError, match=message):
        made(data)


def test_a_parameter_may_be_narrower_than_the_members():
    data = written()
    data["skills"]["Filling"]["parameters"] = {"Volume": {"maximum": 5.0}}
    data["composites"]["FillAndStopper"]["parameters"]["Volume"]["maximum"] = 5.0
    spec = made(data)
    assert (spec.skills["Filling"].parameters["Volume"].minimum, spec.skills["Filling"].parameters["Volume"].maximum) == (0.5, 5.0)


def test_the_members_are_taken_while_resetting_and_given_back_while_stopping():
    """At the same time; the module goes on when all are, and aborts when one cannot be."""
    found = links(load(FILL_STOP))
    for run, done, ask, told, join in (("RESETTING", "RESETTING_DONE", "TAKE", "TAKEN", "AllTaken"),
                                       ("STOPPING", "STOPPING_DONE", "GIVE", "GIVEN", "AllGiven")):
        for k, member in enumerate(("Filler", "StopperPress"), 1):
            assert {(f"Module.RUN_{run}", f"{member}.{ask}"), (f"{member}.{told}", f"{join}.DONE_{k}"),
                    (f"{member}.FAILED", f"{join}.FAILED_{k}")} <= found
        assert {(f"Module.RUN_{run}", f"{join}.START"), (f"{join}.DONE", f"Module.{done}"),
                (f"{join}.FAILED", f"Module.{run}_FAILED")} <= found


def test_one_member_needs_no_join_and_the_modules_own_procedures_run_inside():
    """The member is taken before the module's own reset, and given back after its own stop."""
    data = written()
    del data["members"]["StopperPress"], data["skills"]["Stoppering"]
    data["composites"]["FillAndStopper"]["execute"] = [{"Filling": {"Volume": "Volume", "InsertPosition": "InsertPosition"}}]
    data["skills"]["Settle"] = {"description": "Wait for the drop", "after": 1.0, "offered": False}
    data["procedures"] = {"Resetting": ["Settle"], "Stopping": ["Settle"]}
    found = links(made(data))
    assert {("Module.RUN_RESETTING", "Filler.TAKE"), ("Filler.TAKEN", "Resetting.Settle.START"),
            ("Resetting.Settle.SUCCESS", "Module.RESETTING_DONE"), ("Module.RUN_STOPPING", "Stopping.Settle.START"),
            ("Stopping.Settle.SUCCESS", "Filler.GIVE"), ("Filler.GIVEN", "Module.STOPPING_DONE")} <= found


def test_each_target_reaches_the_members_at_its_own_addresses():
    spec = load(FILL_STOP)
    for target in spec.targets:
        values = expected(spec, target).parameters
        for port in ("StopperPress.Endpoint", "Stoppering.Endpoint", "FillAndStopper.Execute.Stoppering.Endpoint"):
            assert values[port].strip('"') == spec.members["StopperPress"].endpoints[target]


def test_the_members_keep_their_programs(tmp_path):
    """Nothing of a member is generated into the combined module: no equipment, no contract, no IO."""
    generate(load(FILL_STOP), tmp_path)
    assert not [p.name for p in tmp_path.rglob("*.fbt") if p.name.startswith(("EQ_", "EP_", "SC_"))]
    assert not [n for n in expected(load(FILL_STOP), "pi").parameters if n.endswith("_Address")]


def test_python_does_not_run_a_combined_module():
    assert any("commanded over OPC UA" in why for why in unsupported(load(FILL_STOP)))


def test_a_combined_module_is_no_member_of_another():
    data = written()
    data["members"]["Filler"]["module"] = "combined/fill-stop"
    with pytest.raises(ValueError, match="itself a combined module"):
        made(data)


def test_its_aas_names_the_members_as_modules_of_their_own():
    pytest.importorskip("aas_model")
    from modreg import model, profile
    from modsync.described import NotDescribed, described
    spec = load(FILL_STOP)
    module, *components = [model.build(p) for p in profile.describe_all(spec, "pi")]
    assert components == []                              # no equipment of its own
    structure = next(s for s in module["submodels"] if s["idShort"] == "HierarchicalStructures")
    nodes = {n["idShort"]: n for n in structure["submodelElements"][0]["statements"] if n["modelType"] == "Entity"}
    assert {n: (e["entityType"], e["globalAssetId"].rpartition("/")[2]) for n, e in nodes.items()} == {
        "Filler": ("SelfManagedEntity", "FillingModule"), "StopperPress": ("SelfManagedEntity", "StopperingModule")}
    # Which member carries out a skill is not in it, so the program is kept in step with the specification only.
    with pytest.raises(NotDescribed, match="one of its members carries it out"):
        described(module, components, spec.module, spec.package, spec.opcua_root)
