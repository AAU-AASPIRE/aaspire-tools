"""modreg: a module's profile on the lab's shared AAS model and the AAS built from it.

Needs the ``registration`` extra (aas-model, rdflib); skipped without it.
"""
import base64
import json
from pathlib import Path

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from aas_model.constants import LAB                                         # noqa: E402
from aas_model.resource_template import Resource, Module, mqtt_contract      # noqa: E402
from modgen import SPECS, library_specs, load, read_spec                   # noqa: E402
from modgen.spec import ModuleSpec                                          # noqa: E402
from modreg import model, profile as profiles                               # noqa: E402
from modreg.ontology import Blueprint, check                                # noqa: E402
from modsync.compare import compare, expected, expected_values              # noqa: E402
from modsync.device import Snapshot                                         # noqa: E402

ARSO = Path(__file__).resolve().parents[2] / "ontologies" / "ARSO"
BASE = "https://smartproductionlab.aau.dk"
RECORD_FIELD = "https://smartproductionlab.aau.dk/timeseries/RecordField/1/0"      # a field of a time series (aas-model)
WOT_NAME = "https://www.w3.org/2019/wot/td#name"


# What an AAS environment holds -----------------------------------------------------------------

def children(element: dict) -> list[dict]:
    """The elements an element holds; of an Operation, its variables."""
    if element.get("modelType") == "Operation":
        return [v["value"] for kind in ("inputVariables", "inoutputVariables", "outputVariables") for v in element.get(kind) or []]
    held = element.get("submodelElements") or element.get("statements") or element.get("value")
    return [c for c in held if isinstance(c, dict) and "modelType" in c] if isinstance(held, list) else []


CONTROL = ["Occupy", "Release", "Reset", "Start", "Stop", "Abort", "Clear", "SetMode"]   # the module's own commands


def submodel(env: dict, id_short: str) -> dict:
    return next(s for s in env["submodels"] if s["idShort"] == id_short)


def at(element: dict, *path: str) -> dict:
    for step in path:
        element = next(c for c in children(element) if c.get("idShort") == step)
    return element


def names(element: dict) -> list[str]:
    return [c.get("idShort") for c in children(element)]


def references(element: dict, path: str):
    for key, value in element.items():
        if isinstance(value, dict) and value.get("type") == "ModelReference":
            yield f"{path}/{key}", value
    for child in children(element):
        yield from references(child, f"{path}/{child.get('idShort', '-')}")


def resolve(env: dict | list, reference: dict) -> dict | None:
    """The element a model reference names, in an AAS or in several (a module and its components)."""
    keys = reference["keys"]
    envs = env if isinstance(env, list) else [env]
    if keys[0]["type"] == "AssetAdministrationShell":                  # a subject of a capability: an AAS
        return next((a for e in envs for a in e["assetAdministrationShells"] if a["id"] == keys[0]["value"]), None) if len(keys) == 1 else None
    node = next((s for e in envs for s in e["submodels"] if s["id"] == keys[0]["value"]), None)
    for key in keys[1:]:
        if node is None:
            return None
        if node["modelType"] == "SubmodelElementList" and key["value"].isdigit():              # an item of a list, by its index
            items = children(node)
            node = items[int(key["value"])] if int(key["value"]) < len(items) else None
            continue
        node = next((c for c in children(node) if c.get("idShort") == key["value"] and c["modelType"] == key["type"]), None)
    return node


# The modules ------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stoppering():
    spec = load(SPECS / "stoppering.yaml")
    return spec, profiles.describe(spec, "pi", spec_path="cell/modules/stoppering.yaml")


@pytest.fixture(scope="module")
def stoppering_aas(stoppering):
    return model.build(stoppering[1])


def described(spec, target="pi", *more, **options) -> dict[str, dict]:
    """The AASs of a module and of its components, by idShort; the module's first."""
    envs = [model.build(profile) for profile in profiles.describe_all(spec, target, *more, **options)]
    return {env["assetAdministrationShells"][0]["idShort"]: env for env in envs}


def record(spec, target="pi", *more, **options) -> dict:
    """The record of what was built on a module (a Control Configuration submodel, outside its AAS)."""
    return profiles.describe_with_record(spec, target, *more, **options)[1]


@pytest.fixture(scope="module")
def stoppering_all(stoppering):
    return described(stoppering[0], spec_path="cell/modules/stoppering.yaml")


def variables(operation: dict, kind: str) -> list[str]:
    return [v["value"]["idShort"] for v in operation.get(kind) or []]


def fields(env: dict) -> dict[str, dict]:
    """The values a module publishes, by name: the fields of the records of the time series in its
    Variables (no value is kept in the AAS itself), with the series each is in as ``series``. Not the
    Log: it holds the calls of the commands."""
    found = {}
    for group in [g for g in children(submodel(env, "Variables")) if g["idShort"] not in ("Log", "Knowledge")]:
        for series in [c for c in children(group) if c["idShort"] != "Coordinates"]:
            for field in children(at(series, "Metadata", "Record")):
                if field["idShort"] != "Time":
                    found[field["idShort"]] = {**field, "series": f"{group['idShort']}/{series['idShort']}"}
    return found


def ids(element: dict) -> list[str]:
    refs = [element.get("semanticId"), *element.get("supplementalSemanticIds", [])]
    return [r["keys"][0]["value"] for r in refs if r]


def test_a_profile_is_small_and_gives_the_module_back(stoppering):
    spec, profile = stoppering
    assert profile["aas_type"] == "Module" and profile["id_short"] == "StopperingModule"
    assert profile["global_asset_id"] == f"{BASE}/aas/StopperingModule"
    text = json.dumps(profile)                                  # plain JSON
    full = model.asset(profile).model_dump(mode="json")
    assert len(text) < len(json.dumps(full)) / 3.5              # what the types say is not repeated
    # Reading it gives the model it was written from (model.profile checks that when it writes),
    # and writing that model again gives the same profile.
    assert model.profile(model.validated(profile), global_asset_id=profile["global_asset_id"]) == profile


def test_a_module_speaks_opc_ua_only(stoppering, stoppering_aas):
    spec, _ = stoppering
    interfaces = submodel(stoppering_aas, "AssetInterfacesDescription")
    assert names(interfaces) == ["interface_opcua"]
    assert at(interfaces, "interface_opcua", "EndpointMetadata", "base")["value"] == "opc.tcp://" + spec.targets["pi"].host + ":4840"
    actions = at(interfaces, "interface_opcua", "InteractionMetadata", "actions")
    offered = [n for n, s in [*spec.skills.items(), *spec.composites.items()] if s.offered]
    for skill in offered:
        assert {f"{skill}_{m}" for m in ("Start", "Stop", "Abort", "Reset")} <= set(names(actions))
    assert {"Occupation_Occupy", "Occupation_Release", "Module_Reset", "Module_Clear"} <= set(names(actions))
    start = at(actions, "MoveAxis_Start")
    path = "/0:Objects/1:Stoppering/1:Skills/1:MoveAxis/1:Start"
    assert at(start, "forms", "href")["value"] == at(start, "forms", "uav_browsePath")["value"] == path
    # The arguments in call order, named as FORTE names them (the DMP calls by name): the session,
    # then the skill's parameters; each one's title says what it is.
    arguments = children(at(start, "input", "properties"))
    assert [a["idShort"] for a in arguments] == ["RD_1", "RD_2"]
    assert [at(a, "title")["value"] for a in arguments] == ["Session", *spec.skills["MoveAxis"].parameters]
    answer = children(at(start, "output", "properties"))
    assert [(a["idShort"], at(a, "title")["value"]) for a in answer] == [("SD_1", "Accepted"), ("SD_2", "ErrorID")]
    # An action of aas-model's AID extension (a WoT action named by its idShort); which command it
    # carries out, and of which skill.
    assert start["semanticId"]["keys"][0]["value"] == f"{BASE}/aid/ActionDefinition/1/0"
    assert [ref["keys"][0]["value"] for ref in start["supplementalSemanticIds"]] == [
        WOT_NAME, f"{BASE}/skill/Start", f"{BASE}/skills/MoveAxis"]
    assert at(start, "uav_componentOf")["value"] == path.rpartition("/")[0]
    stop = at(actions, "MoveAxis_Stop")
    assert [ref["keys"][0]["value"] for ref in stop["supplementalSemanticIds"]] == [
        WOT_NAME, f"{BASE}/skill/Stop", f"{BASE}/skills/MoveAxis"]
    state = at(interfaces, "interface_opcua", "InteractionMetadata", "properties", "Module_State")
    assert at(state, "forms", "href")["value"] == "/0:Objects/1:Stoppering/1:Module/1:State"


def test_a_skill_is_its_commands(stoppering, stoppering_all):
    """Start, Stop, Abort and Reset, each with the action that calls it, an Operation named like it
    and, for a module level skill, the steps it runs. Nothing else describes a skill."""
    spec, _ = stoppering
    envs = list(stoppering_all.values())
    described_ = submodel(stoppering_all["StopperingModule"], "Skills")
    # The module's own skills are those it composes and its own commands (the primitives are with
    # their components), then the errors they report: a property each, its value the code.
    assert names(described_) == [*spec.composites, *CONTROL, "RuleSet", "Errors"] == ["Stoppering", *CONTROL, "RuleSet", "Errors"]
    assert described_["semanticId"]["keys"][0]["value"] == f"{BASE}/ARSO/Skills/1/0/Submodel"
    timeout = at(described_, "Errors", "Timeout")
    assert (timeout["modelType"], timeout["valueType"], timeout["value"]) == ("Property", "xs:integer", "3")
    stoppering_ = at(described_, "Stoppering")
    # A skill, what kind of skill, and what it does: the element's semantic id, then its supplemental ones.
    assert ids(stoppering_) == [f"{BASE}/skill", f"{BASE}/skill/Composite", f"{BASE}/skills/Stoppering"]
    assert names(stoppering_) == ["Deployment", "Start", "Stop", "Abort", "Reset", "ExpectedDuration"]
    for command in ("Start", "Stop", "Abort", "Reset"):
        held = at(stoppering_, command)
        assert ids(held) == [f"{BASE}/skill/{command}"]                          # the same on every skill
        action = resolve(envs, at(held, "InterfaceReference")["value"])
        assert at(action, "forms", "href")["value"] == f"/0:Objects/1:Stoppering/1:Skills/1:Stoppering/1:{command}"
        operation = at(held, command)
        assert operation["modelType"] == "Operation" and variables(operation, "inputVariables") == ["Session"]
        assert variables(operation, "outputVariables") == ["Accepted", "ErrorID"]
    # Start and Stop run steps; Abort and Reset run nothing.
    assert names(at(stoppering_, "Start")) == ["InterfaceReference", "Start", "Steps"]
    assert names(at(stoppering_, "Abort")) == ["InterfaceReference", "Abort"]
    # The steps are a flow in the planner's elements: identifier, kind, name and order, then the skill.
    steps = children(at(stoppering_, "Start", "Steps"))
    assert [s["idShort"] for s in steps] == ["Step_0000", "Step_0001", "Step_0002", "Step_0003"]
    assert [(at(s, "NodeId")["value"], at(s, "Kind")["value"], at(s, "Order")["value"]) for s in steps] == \
        [("LoadStopper", "step", "0"), ("Approach", "step", "1"), ("InsertStopper", "step", "2"), ("Home", "step", "3")]
    assert [resolve(envs, at(s, "Skill")["value"])["idShort"] for s in steps] == ["LoadStopper", "MoveAxis", "InsertStopper", "Home"]
    # A step's bindings say what its skill's inputs are handed: here a constant, as it was bound.
    assert names(steps[1]) == ["NodeId", "Kind", "Name", "Order", "Skill", "Bindings"]
    bound = at(steps[1], "Bindings", "Binding_0000")
    assert at(bound, "Name")["value"] == "Position" and float(at(bound, "Value")["value"]) == 40.0
    assert resolve(envs, at(bound, "InputReference")["value"])["idShort"] == "Position"
    assert names(steps[0]) == ["NodeId", "Kind", "Name", "Order", "Skill"]
    # What a step is called in the program is its meaning: its state is the data point named from there.
    PS = f"{BASE}/ProductionSequence"
    assert ids(at(stoppering_, "Start", "Steps")) == [f"{PS}/Steps/1/0"]
    assert ids(steps[0]) == [f"{PS}/Step/1/0", f"{BASE}/skills/Stoppering/Execute/LoadStopper"]
    assert ids(at(steps[0], "Kind")) == [f"{PS}/Kind/1/0"]
    data = fields(stoppering_all["StopperingModule"])
    assert ids(data["Stoppering_Execute_LoadStopper_State"]) == [RECORD_FIELD, f"{BASE}/skills/Stoppering/Execute/LoadStopper/State"]
    assert data["Stoppering_Execute_LoadStopper_State"]["series"] == "State/Stoppering"           # the skill's run
    assert [resolve(envs, at(s, "Skill")["value"])["idShort"] for s in children(at(stoppering_, "Stop", "Steps"))] == ["Home"]


def test_an_offered_skill_says_how_long_it_is_expected_to_take_where_its_spec_does():
    from modgen.timing import evaluate, expected as takes
    for name in ("filling", "stoppering", "capping"):
        spec = load(SPECS / f"{name}.yaml")
        skills = {s["idShort"]: s for s in submodel(next(iter(described(spec).values())), "Skills")["submodelElements"]}
        for skill in {**spec.skills, **spec.composites}:
            if skill not in skills:
                continue                                                    # in its component's AAS
            offered, estimate = (spec.skills.get(skill) or spec.composites[skill]).offered, takes(spec, skill)
            said = next((c["value"] for c in children(skills[skill]) if c["idShort"] == "ExpectedDuration"), None)
            assert said == (str(estimate.expression) if offered and estimate.complete else None), (name, skill)
            if said:                                                          # what an agent makes of it with the deployed values
                values = {p: float(d.default or 0) for p, d in (spec.skills.get(skill) or spec.composites[skill]).parameters.items()
                          if isinstance(d.default, (int, float))}
                assert evaluate(said, values) >= 0


def test_a_primitive_is_in_the_aas_of_its_component(stoppering, stoppering_all):
    spec, _ = stoppering
    assert list(stoppering_all) == ["StopperingModule", "StopperingLinearAxis", "StopperingArm"]
    axis = stoppering_all["StopperingLinearAxis"]
    shell = axis["assetAdministrationShells"][0]
    # What kind of component it is, every axis shares; which one it is, is its own.
    assert shell["assetInformation"]["assetType"] == f"{BASE}/Resource/Component/LinearAxis"
    assert shell["assetInformation"]["globalAssetId"] == f"{BASE}/aas/StopperingLinearAxis"
    # Beside its capabilities and skills, the states of its capabilities' terms are declared in it (Knowledge) and observed (the mapping).
    assert sorted(s["idShort"] for s in axis["submodels"]) == ["AssetInterfacesMappingConfiguration", "CapabilityDescription", "Skills", "Variables"]
    assert names(submodel(axis, "Variables")) == ["Knowledge"]
    assert names(submodel(axis, "Skills")) == ["Home", "MoveAxis", "InsertStopper", "Errors"]
    move, decl = at(submodel(axis, "Skills"), "MoveAxis"), spec.skills["MoveAxis"]
    assert ids(move) == [f"{BASE}/skill", f"{BASE}/skill/Primitive", f"{BASE}/skills/MoveAxis"] and "Steps" not in names(at(move, "Start"))
    # The module carries the skill out: the command's action is in the module's interface.
    action = at(move, "Start", "InterfaceReference")["value"]
    assert action["keys"][0]["value"] == submodel(stoppering_all["StopperingModule"], "AssetInterfacesDescription")["id"]
    assert resolve(list(stoppering_all.values()), action)["idShort"] == "MoveAxis_Start"
    # The parameter is a variable of the Operation: its value, unit and limits are on it, and it means
    # what the data point showing it means.
    start = at(move, "Start", "Start")
    assert variables(start, "inputVariables") == ["Session", "Position"]
    position = at(start, "Position")
    declared = {q["type"]: q["value"] for q in position["qualifiers"]}
    assert float(position["value"]) == decl.parameters["Position"].default
    assert float(declared["Maximum"]) == decl.parameters["Position"].maximum and declared["Unit"] == "mm"
    assert position["embeddedDataSpecifications"][0]["dataSpecificationContent"]["unit"] == "mm"
    data = fields(stoppering_all["StopperingModule"])
    assert ids(position)[:1] == ids(data["MoveAxis_Parameter_Position"])[1:] == [f"{BASE}/skills/MoveAxis/Parameters/Position"]
    assert ids(position)[1:] == [f"{BASE}/semantics/Position"]              # what it means, as the spec says
    # What starts, ends and bounds it: its conditions, and how it completes.
    # ARSO 0.16: the execution model's terms over the axis's own Knowledge (its signals, observed) and the Start's inputs.
    conditions = at(move, "Conditions")
    assert names(conditions) == ["Subjects", "Pre", "Post"]                     # no Invariant
    assert children(at(conditions, "Subjects"))[0]["value"]["keys"][0]["value"] == shell["id"]          # the axis itself
    meant = lambda e: e["supplementalSemanticIds"][0]["keys"][0]["value"].rsplit("/", 1)[-1]  # noqa: E731
    pre, post = children(at(conditions, "Pre")), children(at(conditions, "Post"))
    assert [(meant(at(t, "Term_00")), meant(t)) for t in pre] == [("Referenced", "relation1#eq")]   # an axis that knows where it is
    # NOT Moving AND ABS(ActualPosition - Position) < 0.001: stopped, within the tolerance of the target on either side.
    assert [(meant(at(t, "Term_00")), meant(t)) for t in post] == [
        ("Moving", "relation1#eq"), ("Position", "relation1#gt"), ("Position", "relation1#lt")]
    assert at(post[0], "Term_01")["value"] == "false"
    assert [at(t, "Term_01", "Text")["value"] for t in post[1:]] == ["$0 - 0.001", "$0 + 0.001"]
    argument = children(at(post[1], "Term_01", "Arguments"))[0]
    assert [k["value"] for k in argument["second"]["keys"]][-2:] == ["Start", "Position"]       # MoveAxis's input
    # Each state the terms read is declared in the axis's Knowledge and observed from the signal's data point.
    assert {"Referenced", "Moving", "Position"} <= set(names(at(submodel(axis, "Variables"), "Knowledge")))
    observed = at(submodel(axis, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")
    assert "LinearAxis_Homed" in json.dumps(observed) and "LinearAxis_Moving" in json.dumps(observed)
    # ARSO 0.15: a Timeout where its Postcondition ends it, a Duration where a time does, each a Value in seconds (or a Formula).
    assert at(move, "Timeout", "Value")["value"] == "30.0" and "Duration" not in names(move)
    load_ = at(submodel(stoppering_all["StopperingArm"], "Skills"), "LoadStopper")
    assert at(load_, "Duration", "Value")["value"] == "5.0" and "Timeout" not in names(load_)
    assert at(load_, "Duration")["semanticId"]["keys"][0]["value"] == f"{BASE}/execution/Duration/1/0"
    # The module lists its components as its parts, each found by its asset id, then its points of
    # interest, which have none (ARSO 0.12).
    nodes = children(at(submodel(stoppering_all["StopperingModule"], "HierarchicalStructures"), "EntryNode"))
    assert [(n["idShort"], n["entityType"], n.get("globalAssetId")) for n in nodes] == [
        ("LinearAxis", "SelfManagedEntity", f"{BASE}/aas/StopperingLinearAxis"),
        ("Arm", "SelfManagedEntity", f"{BASE}/aas/StopperingArm")]          # its points are coordinates


def test_a_step_is_connected_to_the_variables_of_its_command():
    """Filling: the volume is handed down from the command to the step that dispenses, the flow
    rate is a constant of that step, and the weight the last step reads becomes the command's result."""
    spec = load(SPECS / "filling.yaml")
    found = described(spec)
    envs, module_aas = list(found.values()), found["FillingModule"]
    assert list(found) == ["FillingModule", "FillingLinearAxis", "FillingPump", "FillingScale"]
    dispensing = at(submodel(module_aas, "Skills"), "Filling")
    start = at(dispensing, "Start", "Start")
    # Only what its mechanics need (plan 4.14 step 6f): no Density, no product's tolerance.
    # And where the needle goes, the planner's: the module knows neither shuttles nor vials (12-15).
    assert variables(start, "inputVariables") == ["Session", "Volume", "InsertPosition"]
    assert variables(start, "outputVariables") == ["Accepted", "ErrorID", "FillWeight"]
    volume, weight = at(start, "Volume"), at(start, "FillWeight")
    assert float(volume["value"]) == 1.0 and {q["type"]: q["value"] for q in volume["qualifiers"]}["Unit"] == "mL"
    assert weight["embeddedDataSpecifications"][0]["dataSpecificationContent"]["unit"] == "g"
    steps = children(at(dispensing, "Start", "Steps"))
    assert [resolve(envs, at(s, "Skill")["value"])["idShort"] for s in steps] == ["Tare", "MoveAxis", "Dispensing", "Home", "Weigh"]
    dispense = steps[2]
    handed = {at(b, "Name")["value"]: b for b in children(at(dispense, "Bindings"))}
    assert list(handed) == ["Volume", "FlowRate"]
    assert float(at(handed["FlowRate"], "Value")["value"]) == 1.0 and "SourceElement" not in names(handed["FlowRate"])
    source = at(handed["Volume"], "SourceElement")
    assert resolve(envs, source["value"]) is volume                           # a variable of the Operation
    assert [k["type"] for k in source["value"]["keys"]][-2:] == ["Operation", "Property"]
    # The last step gives the command's results: the output is named, and where it comes from, or how it is computed.
    given = at(steps[4], "Outputs", "Output_0000")
    assert at(given, "OutputId")["value"] == "FillWeight" == weight["idShort"] and at(given, "Unit")["value"] == "g"
    assert resolve(envs, at(given, "ResultReference")["value"])["idShort"] == "Weight"
    assert at(given, "ResultReference")["value"]["keys"][0]["value"].endswith("FillingScale/submodels/Skills")
    # The step's skill takes what it is handed under the same name.
    pump = at(submodel(found["FillingPump"], "Skills"), "Dispensing")
    assert variables(at(pump, "Start", "Start"), "inputVariables") == ["Session", "Volume", "FlowRate"]
    # Its Duration (ARSO 0.15) is the formula over its Start's inputs, its Arguments RelationshipElements to them.
    duration = at(pump, "Duration", "Formula")
    assert at(duration, "Text")["value"] == "$0 / $1"
    assert [a["second"]["keys"][-1]["value"] for a in at(duration, "Arguments")["value"]] == ["Volume", "FlowRate"]
    # The primitive says what its parameters mean; the skill handing Volume on means the same.
    assert ids(at(pump, "Start", "Start", "Volume"))[1:] == [f"{BASE}/semantics/FillVolume"]
    assert ids(at(pump, "Start", "Start", "FlowRate"))[1:] == [f"{BASE}/semantics/FlowRate"]
    # Nothing points from the skill to the capability: the parameter means what the capability's
    # property means, which is how a product's value finds it.
    assert ids(volume) == [f"{BASE}/skills/Filling/Parameters/Volume", f"{BASE}/semantics/FillVolume"]
    capability = at(submodel(module_aas, "CapabilityDescription"), "OfferedCapabilities", "Filling")
    assert f"{BASE}/semantics/FillVolume" in ids(at(capability, "PropertySet", "FillVolume", "Value"))
    assert not [r for path, r in references(submodel(module_aas, "Skills"), "") if "CapabilityDescription" in r["keys"][0]["value"]]
    # A result carries the unit of the equipment input behind it, through the step for a composite.
    properties = at(submodel(module_aas, "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata", "properties")
    for key in ("Weigh_Result_Weight", "Filling_Result_FillWeight"):
        assert at(properties, key, "unit")["value"] == spec.equipment["Scale"].inputs["Weight"].unit == "g"
        assert at(properties, key, "type")["value"] == "number"
    # Its Parameters are what a person loads it with (D84), nothing of its skills.
    assert names(submodel(module_aas, "Parameters")) == ["MaterialLoad"]


def test_a_result_that_is_a_formula_is_computed_in_the_unit_of_what_it_is_named_after():
    """A composite's result may be computed from its steps' outputs and its parameters (here a volume read from the weight,
    which the line's filling module no longer answers: plan 4.14 step 6f)."""
    data = read_spec(SPECS / "filling.yaml")
    data["composites"]["Filling"]["results"]["ContentVolume"] = "Weigh.Weight / Volume"
    found = described(ModuleSpec.model_validate(data))
    module_aas = found["FillingModule"]
    dispensing = at(submodel(module_aas, "Skills"), "Filling")
    computed = at(children(at(dispensing, "Start", "Steps"))[4], "Outputs", "Output_0001")
    assert at(computed, "OutputId")["value"] == "ContentVolume" and at(computed, "Unit")["value"] == "mL"
    assert "ResultReference" not in names(computed) and at(computed, "Formula", "Text")["value"] == "$0 / $1"
    properties = at(submodel(module_aas, "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata", "properties")
    assert at(properties, "Filling_Result_ContentVolume", "unit")["value"] == "mL"


def test_a_skill_the_module_does_not_offer_has_a_start_nothing_calls():
    data = read_spec(SPECS / "filling.yaml")
    data["skills"]["Dispensing"]["offered"] = False
    found = described(ModuleSpec.model_validate(data))
    pump = at(submodel(found["FillingPump"], "Skills"), "Dispensing")
    # Nothing has to hold for it, so it has no Conditions; a time ends it (its Duration, ARSO 0.15).
    assert names(pump) == ["Start", "Duration"] and names(at(pump, "Start")) == ["Start"]
    assert ids(pump)[1:] == [f"{BASE}/skill/Primitive", f"{BASE}/skills/Dispensing"]   # its kind and its type
    assert variables(at(pump, "Start", "Start"), "inputVariables") == ["Session", "Volume", "FlowRate"]
    actions = at(submodel(found["FillingModule"], "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata", "actions")
    assert not [a for a in names(actions) if a.startswith("Dispensing_")]
    # It still runs as a step, and the block that is that step is known.
    step = children(at(submodel(found["FillingModule"], "Skills"), "Filling", "Start", "Steps"))[2]
    assert resolve(list(found.values()), at(step, "Skill")["value"]) is pump
    assert "ControlConfiguration" not in names({"submodelElements": found["FillingModule"]["submodels"]})
    instances = at(record(ModuleSpec.model_validate(data)), "Instances")
    assert "Dispensing" not in names(instances) and "Filling_Execute_Dispensing" in names(instances)


def test_steps_publish_like_skills_where_the_program_puts_them():
    """A step's State, ErrorID, parameters and results are in the interface, at the path its
    instance publishes them in the generated program; which instance a step is, is in the record of
    what was built."""
    spec = load(SPECS / "filling.yaml")
    env = model.build(profiles.describe(spec, "pi"))
    values = expected_values(spec, expected(spec, "pi"))
    dispensing = at(submodel(env, "Skills"), "Filling")
    steps = [*children(at(dispensing, "Start", "Steps")), *children(at(dispensing, "Stop", "Steps"))]
    assert len(steps) == len(spec.composites["Filling"].execute) + len(spec.composites["Filling"].stop)
    instances = {i["idShort"]: i for i in children(at(record(spec), "Instances"))}
    by_step = {id(resolve(env, at(i, "Skill")["value"])): i for i in instances.values()}
    properties = at(submodel(env, "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata", "properties")
    for step in steps:
        instance = at(by_step[id(step)], "InstancePath")["value"]
        ua_path = values[instance + ".UaPath"].strip('"')
        state = at(properties, instance.replace(".Stop.", ".Stopping.").replace(".", "_") + "_State")
        assert at(state, "forms", "href")["value"] == profiles.browse_path(spec, f"{ua_path}/State")
    assert at(instances["Filling_Execute_NeedleDown"], "FBType")["value"] == "filling::SK_MoveAxis"
    # A module level skill has no type of its own: it is its Control block. A primitive is its instance.
    control = instances["Filling_Control"]
    assert at(control, "FBType")["value"] == "modlib::SKILL_Core" and resolve(env, at(control, "Skill")["value"]) is dispensing
    assert at(instances["MoveAxis"], "Skill")["value"]["keys"][0]["value"] == f"{BASE}/aas/FillingLinearAxis/submodels/Skills"
    assert "TypeHash" not in names(control)                       # only a module that was read has it
    assert at(properties, "Filling_Execute_Dispensing_Parameter_FlowRate", "unit")["value"] == "mL/s"
    assert at(properties, "Filling_Execute_Weigh_Result_Weight", "unit")["value"] == "g"
    assert at(properties, "Filling_Stopping_Home_ErrorID", "forms", "href")["value"].endswith(
        "/1:Filling/1:Stopping/1:Home/1:ErrorID")
    # Their State and ErrorID are data points, fed like those of the skills.
    data = fields(env)
    assert {"Filling_Execute_Weigh_State", "Filling_Stopping_Home_ErrorID"} <= set(data)


def test_the_modules_own_commands_are_skills_of_a_kind_of_their_own(stoppering, stoppering_all):
    """Occupy, Release and the commands of the state machine: skills like the others, of the kind
    ModuleControl, each called by its Start. There is no Module submodel."""
    spec, _ = stoppering
    envs, env = list(stoppering_all.values()), stoppering_all["StopperingModule"]
    assert "Module" not in [s["idShort"] for s in env["submodels"]]
    skills = submodel(env, "Skills")
    root = "/0:Objects/1:Stoppering"
    for command in CONTROL:
        held = at(skills, command)
        assert ids(held)[:2] == [f"{BASE}/skill", f"{BASE}/skill/ModuleControl"]
        assert names(held) == ["Start"] and ids(at(held, "Start")) == [f"{BASE}/skill/Start"]
        node = f"Occupation/1:{command}" if command in ("Occupy", "Release") else f"Module/1:{command}"
        action = resolve(envs, at(held, "Start", "InterfaceReference")["value"])
        assert at(action, "forms", "href")["value"] == f"{root}/1:{node}"
        assert variables(at(held, "Start", "Start"), "outputVariables") == ["Accepted", "ErrorID"]
    # SetMode takes the unit mode after the session, as the module's method takes it (RD_2, a Byte).
    assert variables(at(skills, "SetMode", "Start", "Start"), "inputVariables") == ["Session", "Mode"]
    mode = at(skills, "SetMode", "Start", "Start")["inputVariables"][1]["value"]
    assert mode["value"] == "1" and ids(mode)[0] == "https://w3id.org/2026/apex/semantic/state/mode"   # Production
    action = resolve(envs, at(skills, "SetMode", "Start", "InterfaceReference")["value"])
    arguments = children(at(action, "input", "properties"))
    assert [(a["idShort"], at(a, "title")["value"]) for a in arguments] == [("RD_1", "Session"), ("RD_2", "Mode")]
    assert ids(at(skills, "SetMode"))[2:] == ["https://w3id.org/2026/apex/semantic/state/mode/SetMode"]
    assert ids(at(skills, "Reset"))[2:] == ["https://w3id.org/2026/apex/semantic/state/operational/Reset"]
    assert ids(at(skills, "Occupy"))[2:] == [f"{BASE}/skills/Occupy"]
    # What the module runs itself while resetting and stopping are the steps of Reset and of Stop.
    ran = {c: [resolve(envs, at(s, "Skill")["value"])["idShort"] for s in children(at(skills, c, "Start", "Steps"))]
           for c in ("Reset", "Stop")}
    assert ran == {"Reset": [s.skill for s in spec.procedures["Resetting"]], "Stop": [s.skill for s in spec.procedures["Stopping"]]}
    assert ran == {"Reset": ["Home", "TurnArm"], "Stop": ["Home"]}
    assert "Steps" not in names(at(skills, "Start", "Start"))
    assert ids(children(at(skills, "Reset", "Start", "Steps"))[0])[1] == f"{BASE}/procedures/Resetting/Home"
    # A skill of the module cannot be called like one of its own commands.
    data = read_spec(SPECS / "stoppering.yaml")
    data["composites"]["Stop"] = data["composites"].pop("Stoppering")
    data["capabilities"] = {}
    with pytest.raises(ValueError, match="Stop is a command of the module itself"):
        profiles.describe(ModuleSpec.model_validate(data), "pi")
    # Its state and its occupation are data points, as are the states of those steps.
    data = fields(env)
    assert {"PackMLState", "PackMLMode", "OccupationState", "Procedure_Resetting_ArmBack_State", "Procedure_Stopping_Home_ErrorID"} <= set(data)
    assert {data["PackMLState"]["series"], data["Procedure_Stopping_Home_ErrorID"]["series"]} == {"State/Module", "State/Procedures"}
    assert data["PackMLMode"]["series"] == "State/Module"
    values = expected_values(spec, expected(spec, "pi"))
    assert values["Resetting.ArmBack.UaPath"].strip('"') == "/Procedures/Resetting/ArmBack"
    instance = at(record(spec), "Instances", "Resetting_ArmBack")
    assert resolve(env, at(instance, "Skill")["value"]) is children(at(skills, "Reset", "Start", "Steps"))[1]


IDTA_CAPABILITY = "https://admin-shell.io/idta/CapabilityDescription"


def semantic(element: dict) -> str:
    keys = (element.get("semanticId") or {}).get("keys") or []
    return keys[0]["value"] if keys else ""


def offered_capabilities(env: dict) -> list[dict]:
    """The offered capabilities of an AAS read the way the BaSyx web UI's process sequence module
    reads them (utils/capabilities.ts): standard containers by semanticId, the role by its boolean
    qualifier, the meaning by supplemental semanticId (none for a property container's SameProperty),
    units from the first IEC 61360 data specification, and the realizing skill by the
    CapabilityRealizedBy whose first is the capability. Its matching takes the role Offered only."""
    found = []
    for sm in env["submodels"]:
        if semantic(sm) != "https://admin-shell.io/idta/SubmodelTemplate/CapabilityDescription/1/0":
            continue
        for cset in (c for c in children(sm) if semantic(c) == f"{IDTA_CAPABILITY}/CapabilitySet/1/0"):
            for box in (c for c in children(cset) if semantic(c) == f"{IDTA_CAPABILITY}/CapabilityContainer/1/0"):
                cap = next(c for c in children(box) if c["modelType"] == "Capability"
                           and semantic(c) == f"{IDTA_CAPABILITY}/Capability/1/0")
                role = [q for q in cap.get("qualifiers", []) if semantic(q).startswith(f"{IDTA_CAPABILITY}/CapabilityRoleQualifier/")
                        and q["valueType"] == "xs:boolean" and q["value"] in ("true", "1")]
                reference = {"type": "ModelReference", "keys": [
                    {"type": "Submodel", "value": sm["id"]}, {"type": "SubmodelElementCollection", "value": cset["idShort"]},
                    {"type": "SubmodelElementCollection", "value": box["idShort"]}, {"type": "Capability", "value": cap["idShort"]}]}
                properties = {}
                for pset in (c for c in children(box) if semantic(c) == f"{IDTA_CAPABILITY}/PropertySet/1/0"):
                    for item in (c for c in children(pset) if semantic(c) == f"{IDTA_CAPABILITY}/PropertyContainer/1/0"):
                        for prop in children(item):
                            meaning = ((prop.get("supplementalSemanticIds") or [{}])[0].get("keys") or [{}])[0].get("value", "")
                            unit = ((prop.get("embeddedDataSpecifications") or [{}])[0].get("dataSpecificationContent") or {}).get("unit", "")
                            properties[meaning] = {"kind": prop["modelType"], "unit": unit, "value": prop.get("value"),
                                                   "min": prop.get("min"), "max": prop.get("max"), "type": prop.get("valueType")}
                realized = [r["second"] for rel in children(box) if semantic(rel) == f"{IDTA_CAPABILITY}/CapabilityRelations/1/0"
                            for r in children(rel) if r["modelType"] == "RelationshipElement"
                            and semantic(r) == f"{IDTA_CAPABILITY}/CapabilityRealizedBy/1/0" and r["first"] == reference]
                found.append({"role": [semantic(q).rsplit("/", 3)[-3] for q in role], "reference": reference,
                              "meanings": [r["keys"][0]["value"] for r in cap.get("supplementalSemanticIds", [])],
                              "properties": properties, "realized_by": realized})
    return [c for c in found if c["role"] == ["Offered"]]


def test_offered_capabilities_are_realized_by_skills_as_a_planner_reads_them():
    spec = load(SPECS / "filling.yaml")
    env = model.build(profiles.describe(spec, "pi"))
    [filling] = offered_capabilities(env)
    assert filling["role"] == ["Offered"]
    assert filling["meanings"] == [f"{BASE}/semantics/Filling"]
    # The capability is realized by the Filling skill of the Skills submodel: a reference.
    [skill] = filling["realized_by"]
    assert resolve(env, skill)["idShort"] == "Filling"
    assert skill["keys"][0]["value"] == submodel(env, "Skills")["id"]
    volume = filling["properties"][f"{BASE}/semantics/FillVolume"]
    assert (volume["kind"], volume["min"], volume["max"], volume["unit"]) == ("Range", "0.5", "10.0", "mL")
    takes = filling["properties"][f"{BASE}/semantics/ContainerType"]
    assert takes["kind"] == "SubmodelElementList" and [v["value"] for v in takes["value"]] == ["vial", "syringe", "cartridge"]
    # A product's Vial 2 mL filling requirement (the planner's pharma example): the required value
    # lies in the offered range, the required error range holds the offered error, the container is
    # one the module takes.
    required = {"FillVolume": 2.0, "ContainerType": "vial"}
    assert float(volume["min"]) <= required["FillVolume"] <= float(volume["max"])
    assert 0.0 <= float(filling["properties"][f"{BASE}/semantics/AbsoluteFillError"]["value"]) <= 0.1
    assert required["ContainerType"] in [v["value"] for v in takes["value"]]
    # The shell lists the submodel, and the profile gives the capabilities back.
    assert submodel(env, "CapabilityDescription")["id"] in [r["keys"][0]["value"] for r in
                                                           env["assetAdministrationShells"][0]["submodels"]]


def test_capabilities_are_derived_from_the_skills_and_the_spec_adds_the_facts():
    """Without the facts the spec states, Filling still offers Filling with the range of its
    Volume: what a skill sets is derived (marked so), the machine's facts are not."""
    data = read_spec(SPECS / "filling.yaml")
    data.pop("capabilities")
    [bare] = offered_capabilities(model.build(profiles.describe(ModuleSpec.model_validate(data), "pi")))
    # What its skill sets; the state of the product its terms are about (ContentVolume) is no property of the capability.
    # The module is sent where the needle goes, no rim (12-15): which vials it admits, the axis's travel decides.
    assert list(bare["properties"]) == [f"{BASE}/semantics/FillVolume"]
    env = model.build(profiles.describe(load(SPECS / "filling.yaml"), "pi"))
    capability = at(submodel(env, "CapabilityDescription"), "OfferedCapabilities", "Filling")
    marked = lambda element: {q["type"]: q["value"] for q in element.get("qualifiers", [])}  # noqa: E731
    assert marked(at(capability, "Capability"))["Derived"] == "true" and "Availability" not in marked(at(capability, "Capability"))
    assert marked(at(capability, "PropertySet", "FillVolume", "Value"))["Derived"] == "true"
    assert "Derived" not in marked(at(capability, "PropertySet", "ContainerType", "Value"))


def test_a_module_whose_skills_offer_nothing_has_no_capability_description():
    """The generator's test module: its skill types are in no vocabulary, so nothing is derived."""
    spec = next(load(p) for p in library_specs())
    env = model.build(profiles.describe(spec, next(iter(spec.targets))))
    assert "CapabilityDescription" not in [s["idShort"] for s in env["submodels"]]


def test_a_capability_the_spec_states_that_no_skill_offers_is_refused():
    data = read_spec(SPECS / "filling.yaml")
    data["capabilities"]["Capping"] = {"properties": {"CapDiameter": {"minimum": 13.0, "maximum": 20.0, "unit": "mm"}}}
    with pytest.raises(ValueError, match=r"states the capabilities \['Capping'\], which none of its skills offers"):
        profiles.describe(ModuleSpec.model_validate(data), "pi")


def interaction(env: dict, kind: str) -> dict:
    return at(submodel(env, "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata", kind)


def href(env: dict, reference: dict) -> str:
    return at(resolve(env, reference), "forms", "href")["value"]


def test_the_aimc_maps_every_action_and_property_onto_an_element(stoppering_all):
    envs, env = list(stoppering_all.values()), stoppering_all["StopperingModule"]
    configs = children(at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations"))
    fed: dict[str, list[dict]] = {}          # interface property -> the elements it feeds
    invoked: dict[str, list[dict]] = {}      # interface action -> the Operations invoking it
    for config in configs:
        sources = [resolve(envs, at(s, "Source")["value"]) for s in children(at(config, "Sources"))]
        sinks = [resolve(envs, at(s, "Sink")["value"]) for s in children(at(config, "Sinks"))]
        assert None not in sources and None not in sinks
        if all(k["value"] == "Knowledge" for s in children(at(config, "Sinks")) for k in at(s, "Sink")["value"]["keys"][1:2]):
            # the module's places into the line's frame and whom it serves (the occupant it publishes), its Knowledge
            for s in sources:
                if s["idShort"] in names(interaction(env, "properties")):
                    fed.setdefault(s["idShort"], []).extend(sinks)
            continue
        if "InfluxDb2Target" in names(sinks[0]):
            # A row of a time series: each property is the field its source is named after.
            keys = at(children(at(config, "Sinks"))[0], "Sink")["value"]["keys"]
            record = at(resolve(envs, {**at(children(at(config, "Sinks"))[0], "Sink")["value"], "keys": keys[:-2]}),
                        "Metadata", "Record")
            for entry, found_source in zip(children(at(config, "Sources")), sources):
                fed.setdefault(found_source["idShort"], []).append(at(record, at(entry, "SourceId")["value"]))
            continue
        for found_source, found_sink, entry in zip(sources, sinks, children(at(config, "Sinks"))):
            assert found_source["modelType"] == "Operation"
            # The call goes into the action's input; the method's answer comes back to the Operation.
            action = at(entry, "Sink")["value"]["keys"]
            assert action[-1]["value"] == "input" and found_sink is at(resolve(envs, {"type": "ModelReference", "keys": action[:-1]}), "input")
            invoked.setdefault(action[-2]["value"], []).append(found_source)
            [reply] = children(at(config, "ResponseSources"))
            assert at(reply, "Source")["value"]["keys"][:-1] == action[:-1]
            assert at(reply, "Source")["value"]["keys"][-1]["value"] == "output"
            answered, logged = children(at(config, "ResponseSinks"))
            assert resolve(envs, at(answered, "Sink")["value"]) is found_source
            # Every call is logged: a series in Variables/Log whose record refers to the Operation.
            keys = at(logged, "Sink")["value"]["keys"]
            assert [k["value"] for k in keys[1:]] == ["Log", action[-2]["value"], "Segments", "Live"]
            log = resolve(envs, {"type": "ModelReference", "keys": keys[:-2]})
            assert resolve(envs, at(log, "Metadata", "Record", "Operation")["value"]) is found_source
            # BaSyx delegates the Operation to the DMP, at the path the AAS API invokes it at.
            [delegation] = [q["value"] for q in found_source["qualifiers"] if q["type"] == "invocationDelegation"]
            assert delegation.startswith("http://dmp:8080/submodels/") and delegation.endswith("/invoke")
    assert sorted(fed) == sorted(names(interaction(env, "properties")))
    assert all(sinks and None not in sinks for sinks in fed.values())    # the PackML state also into Knowledge (D64)
    assert sorted(invoked) == sorted(names(interaction(env, "actions")))
    assert all(len(ops) == 1 for ops in invoked.values())
    # A parameter, result or state is a field of its series; an action is invoked by the Operation of
    # its command, in the module's AAS or in a component's.
    assert fed["MoveAxis_Parameter_Position"][0]["idShort"] == "MoveAxis_Parameter_Position"
    assert fed["Stoppering_Execute_Approach_Parameter_Position"][0]["idShort"] == "Stoppering_Execute_Approach_Parameter_Position"
    axis = at(submodel(stoppering_all["StopperingLinearAxis"], "Skills"), "MoveAxis")
    assert invoked["MoveAxis_Stop"][0] is at(axis, "Stop", "Stop")
    assert invoked["Module_Reset"][0] is at(submodel(env, "Skills"), "Reset", "Start", "Start")
    assert invoked["Occupation_Occupy"][0] is at(submodel(env, "Skills"), "Occupy", "Start", "Start")
    assert invoked["Stoppering_Start"][0] is at(submodel(env, "Skills"), "Stoppering", "Start", "Start")


def test_equipment_data_points_and_mappings(stoppering, stoppering_aas):
    spec, _ = stoppering
    structure = submodel(stoppering_aas, "HierarchicalStructures")
    assert at(structure, "EntryNode")["globalAssetId"] == stoppering_aas["assetAdministrationShells"][0]["assetInformation"]["globalAssetId"]
    assert names(at(structure, "EntryNode")) == [*spec.equipment]
    data = submodel(stoppering_aas, "Variables")
    assert data["semanticId"]["keys"][0]["value"] == f"{BASE}/submodels/Variables/1/0"
    # No value is kept in the AAS: each is a field of a time series, its rows in the database.
    assert names(data) == ["State", "Measurements", "Log", "Knowledge"]       # Knowledge: where its places are
    points = fields(stoppering_aas)
    inputs = [f"{item}_{s}" for item, eq in spec.equipment.items() for s in eq.inputs]
    assert {"PackMLState", "OccupationState", *inputs} <= set(points)
    assert {points[name]["series"] for name in inputs} == {f"Measurements/{item}" for item, eq in spec.equipment.items() if eq.inputs}
    # A field is a decimal, but the module's PackML state and unit mode, written by name (as aas-model's modules' are),
    # and the concept it stands for (its supplemental id).
    named = {"PackMLState", "PackMLMode"}
    assert all(d["valueType"] == ("xs:string" if n in named else "xs:decimal") and ids(d)[0] == RECORD_FIELD
               and len(ids(d)) == 2 for n, d in points.items())
    # A series says where its rows are: a measurement of the database, tagged with the module.
    series = at(data, "Measurements", "LinearAxis")
    target = at(series, "Segments", "Live", "InfluxDb2Target")
    assert at(target, "Measurement")["value"] == "measurements_linearaxis"
    assert at(target, "Tags", "asset")["value"] == "StopperingModule"
    # A measurement is written without waiting for each point (the DMP batches it); a state change
    # waits for the database to acknowledge it (no WriteMode: Synchronous, the default).
    assert at(target, "WriteMode")["value"] == "Asynchronous"
    assert "WriteMode" not in names(at(data, "State", "Module", "Segments", "Live", "InfluxDb2Target"))
    # The module's own series, with strings, in a measurement of its own (not beside state_module's numbers).
    assert at(data, "State", "Module", "Segments", "Live", "InfluxDb2Target", "Measurement")["value"] == "module_state"
    # Beside the series, where the module and its points are.
    assert names(at(data, "Measurements"))[-1] == "Coordinates"
    # Every field has a source: the property of the interface that publishes it.
    mappings = at(submodel(stoppering_aas, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")
    rows = [c for c in children(mappings) if at(children(at(c, "Sinks"))[0], "Sink")["value"]["keys"][-1]["value"] == "Live"]
    assert sum(len(children(at(c, "Sources"))) for c in rows) == len(points)
    # A skill parameter of the current or last run is a field as well, not a Parameters entry.
    assert ids(points["MoveAxis_Parameter_Position"])[1] == f"{BASE}/skills/MoveAxis/Parameters/Position"
    assert names(submodel(stoppering_aas, "Parameters")) == ["MaterialLoad"]


def test_the_dmp_reads_the_mappings_as_written(stoppering_all):
    """The DMP refuses elements of a mapping it does not know, and writes a field of a series as its
    type: what aas_pydantic keeps of a list item's idShort is not published, and a Boolean (the
    occupation) goes into its decimal field as 0 or 1."""
    env = stoppering_all["StopperingModule"]
    assert "temp_id_short_attribute" not in json.dumps(stoppering_all)
    mappings = at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")
    module = next(c for c in children(mappings)
                  if [k["value"] for k in at(children(at(c, "Sinks"))[0], "Sink")["value"]["keys"]][1:3] == ["State", "Module"])
    lua = base64.b64decode(at(module, "Transformation")["value"]).decode("utf-8")
    assert "OccupationState = number(sources.OccupationState)," in lua
    # The module's state and mode by name, in capitals, as aas-model's modules write theirs.
    assert 'PackMLState = named("PackMLState", sources.PackMLState),' in lua and '[6] = "EXECUTE"' in lua
    assert 'PackMLMode = named("PackMLMode", sources.PackMLMode),' in lua and '[3] = "MANUAL"' in lua
    assert 'if type(value) ~= "number" then return nil end' in lua           # JSON null is no state


def test_every_reference_resolves(stoppering_all):
    envs = list(stoppering_all.values())
    found = [(path, ref) for env in envs for sm in env["submodels"] for path, ref in references(sm, sm["idShort"])]
    assert len(found) > 50 and [path for path, ref in found if resolve(envs, ref) is None] == []


def test_a_module_that_was_read_shows_what_runs_there():
    spec = load(SPECS / "stoppering.yaml")
    app = expected(spec, "pi")
    values = expected_values(spec, app)
    snap = Snapshot("192.168.0.50", 61499, fbs=dict(app.fbs), hashes={t: f"v2:{t}" for t in set(app.fbs.values())},
                    connections=set(app.event_connections + app.data_connections),
                    values={**values, "MoveAxis.Position": "5.5"}, read_at="2026-10-02T10:00:00+00:00")
    drift = compare(app, values, snap, set())
    found = described(spec, "pi", snap, drift, "cell/modules/stoppering.yaml", "opc.tcp://192.168.0.50:4840")
    env = found["StopperingModule"]
    config = record(spec, "pi", snap, drift, "cell/modules/stoppering.yaml", "opc.tcp://192.168.0.50:4840")
    assert at(config, "SyncState")["value"] == "Drift" and len(names(at(config, "Differences"))) == 1
    assert at(config, "Rules")["value"] == f"{BASE}/rules/module/2"          # docs/module-rules.md
    # The AAS states the rule set and that its module level skills are built; the rest is the record's.
    assert at(submodel(env, "Skills"), "RuleSet")["value"] == f"{BASE}/rules/module/2"
    assert at(submodel(env, "Skills"), "Stoppering", "Deployment")["value"] == "Built"
    assert "ControlConfiguration" not in [sm["idShort"] for sm in env["submodels"]]
    assert at(config, "Runtime", "ManagementEndpoint")["value"] == "192.168.0.50:61499"
    assert len(names(at(config, "Types"))) == len(set(app.fbs.values()))
    # A parameter shows the value the module runs with; a block the type and hash it has there.
    axis = submodel(found["StopperingLinearAxis"], "Skills")
    assert float(at(axis, "MoveAxis", "Start", "Start", "Position")["value"]) == 5.5
    instance = at(config, "Instances", "MoveAxis")
    assert at(instance, "FBType")["value"] == app.fbs["MoveAxis"]
    assert at(instance, "TypeHash")["value"] == f"v2:{app.fbs['MoveAxis']}"
    # The program digest is of the spec, not of what was read.
    assert at(config, "ProgramDigest")["value"] == profiles.program_digest(spec, "pi")


def test_every_resource_is_the_labs_resource(stoppering_all):
    """A line, a module and a component are aas-model's Resource; what ARSO's Skills replace (the
    Control Component Instance) is not in their AAS, and a component's Variables hold only the Knowledge of its states."""
    for cls in (model.Module, model.Component, model.ProductionSystem):
        assert issubclass(cls, Resource)
    for name, env in stoppering_all.items():
        held = set(names({"submodelElements": env["submodels"]}))
        assert "ControlComponentInstance" not in held and ("Variables" in held or not name.endswith("Module")), name
        if not name.endswith("Module") and "Variables" in held:
            assert names(submodel(env, "Variables")) == ["Knowledge"], name


def test_the_labs_own_resources_go_the_same_way():
    # A module as aas-model authors it, exported as the plain Resource the lab's modules register.
    module = Module(id_short="SomeModuleAAS", id=f"{BASE}/aas/SomeModuleAAS", **mqtt_contract())
    env = model.build(json.loads(module.model_dump_json()))
    assert names(submodel(env, "AssetInterfacesDescription")) == ["interface_mqtt"]
    assert {"Halt", "Occupy", "Release"} == set(names(submodel(env, "Skills"))) - {"Errors"}


def test_what_is_not_a_profile_is_refused():
    with pytest.raises(model.ProfileError, match="id_short"):
        model.asset({"aas_type": "ModuleTypeAAS"})
    with pytest.raises(model.ProfileError, match="unknown AAS type"):
        model.asset({"aas_type": "Nothing", "id_short": "X"})
    with pytest.raises(model.ProfileError, match="[Ee]xtra"):
        model.asset({"aas_type": "ModuleTypeAAS", "id_short": "X", "control_software": {}})


@pytest.mark.skipif(not ARSO.exists(), reason="the ontologies are a local working document (ontology/ARSO)")
def test_a_module_and_its_components_break_no_restriction_of_arso(stoppering_all):
    blueprint = Blueprint(ARSO)
    for name, env in stoppering_all.items():
        report = check(env, blueprint)
        assert report.errors == [], (name, report.lines()[:20])
    # A component is asked for less than a module: its skills.
    assert check(stoppering_all["StopperingArm"], blueprint).classes["StopperingArm"] == ["ComponentAAS"]
    assert check(stoppering_all["StopperingModule"], blueprint).classes["StopperingModule"] == ["ResourceAAS"]


def test_the_module_publishes_whom_it_serves_and_the_line_plans_occupying_it():
    """Who occupies the module is observed (D36, 4 Dec 2026): the module publishes its occupant's session
    (Occupation/OccupiedBy), the Occupation mapping sinks it into Variables/Knowledge/OccupiedBy as the unit's IRI, and the
    line plans Occupying and Releasing (ModuleControl), each sending the unit's uuid as the Session. What the module offers
    needs it to serve the unit, and fails where the module answers an error code."""
    env = model.build(profiles.describe(load(SPECS / "filling.yaml"), "pi"))
    assert "Occupation_OccupiedBy" in names(interaction(env, "properties"))
    knowledge = at(submodel(env, "Variables"), "Knowledge", "OccupiedBy")
    configs = children(at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations"))
    [occupation] = [c for c in configs if c["displayName"][0]["text"] == "Occupation"]
    assert [[k["value"] for k in at(entry, "Sink")["value"]["keys"][1:]] for entry in children(at(occupation, "Sinks"))] == [
        ["Knowledge", "OccupiedBy"], ["Knowledge", "PackMLState"], ["Knowledge", "UnitMode"]] and knowledge
    assert [at(entry, "Source")["value"]["keys"][-1]["value"] for entry in children(at(occupation, "Sources"))] == [
        "Occupation_OccupiedBy", "Module_State"]
    # sampled and published every 0.1 s: without an interval of its own the DMP publishes a source once a second
    assert [at(entry, "PollingInterval")["value"] for entry in children(at(occupation, "Sources"))] == ["0.1", "0.1"]
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime()
    lua.execute(base64.b64decode(at(occupation, "Transformation")["value"]).decode())
    run = lambda owner: dict(lua.globals().aimc_main(lua.table_from({"OccupiedBy": owner, "State": 6})))  # noqa: E731
    task = "https://smartproductionlab.aau.dk/aas/Vial2mLProcess/tasks/0b9c"            # the task's IRI, as it is (D50)
    ready = {"PackMLState": LAB + "PackMLExecute", "UnitMode": LAB + "ProductionMode"}  # Execute (6), no mode: Production
    assert run(task) == {"OccupiedBy": task, **ready} and run("") == ready

    control = at(submodel(env, "CapabilityDescription"), "ModuleControl")
    assert names(control) == ["Occupying", "Releasing"]
    for name, skill in (("Occupying", "Occupy"), ("Releasing", "Release")):
        call = at(control, name, "CapabilityRelations", "SkillInvocation")
        [sent] = children(at(call, "Inputs"))
        assert at(sent, "Variable")["value"]["keys"][1]["value"] == skill
        assert at(sent, "ValueReference")["value"]["keys"][-1]["value"] == "Task"        # the task, as its IRI (D50)
        assert not sent.get("supplementalSemanticIds")                                # no uuid conversion
        assert at(call, "ErrorCode")["value"]["keys"][-1]["value"] == "ErrorID"
    # released once the shuttle has left the point the vial is filled at (D86)
    *_, left = children(at(control, "Releasing", "CapabilityRelations", "ConditionSet", "Pre"))
    assert left["displayName"][0]["text"] == "Not" and '"Fill"' in json.dumps(left) and '"Shuttle"' in json.dumps(left)
    assert "left" not in json.dumps(at(control, "Occupying"))
    filling = at(submodel(env, "CapabilityDescription"), "OfferedCapabilities", "Filling", "CapabilityRelations")
    serves = [t for t in children(at(filling, "ConditionSet", "Invariant")) if t["description"][0]["text"] == "Serves the task"]
    assert serves and at(filling, "SkillInvocation", "ErrorCode")["value"]["keys"][-1]["value"] == "ErrorID"


def test_a_skills_start_answers_when_its_run_has_ended_with_its_results():
    """Start is an action (D9, 7 Dec 2026): FORTE answers it when the run it started has ended, with Accepted, ErrorID and
    the run's results after them (SD_3, ...). The response mapping hands the results of a run that succeeded to the
    Operation's outputs; a refused or failed run gives none (its values are stale)."""
    env = model.build(profiles.describe(load(SPECS / "filling.yaml"), "pi"))
    start = at(interaction(env, "actions"), "Filling_Start")
    answer = children(at(start, "output", "properties"))
    assert [(a["idShort"], at(a, "title")["value"]) for a in answer] == [
        ("SD_1", "Accepted"), ("SD_2", "ErrorID"), ("SD_3", "FillWeight")]
    configs = children(at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations"))
    [mapping] = [c for c in configs if c["displayName"][0]["text"] == "Filling_Start"]
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime()
    lua.execute(base64.b64decode(at(mapping, "ResponseTransformation")["value"]).decode())
    lua.globals().meta = lua.table_from({"invocation": lua.table_from({"outcome": "Succeeded", "durationMs": 9000})})

    def run(*reply):
        given = lua.table_from({f"SD_{i}": v for i, v in enumerate(reply, 1)})
        found = lua.globals().aimc_main(lua.table_from({"Reply": given}), lua.table_from({}))
        return dict(found["Filling_Start"])
    assert run(True, 0, 2.0) == {"Accepted": True, "ErrorID": 0, "FillWeight": 2.0}
    assert run(True, 7, 0.4) == {"Accepted": True, "ErrorID": 7}                       # the run was interrupted
    assert run(False, 6, 2.0) == {"Accepted": False, "ErrorID": 6}                     # refused: busy
    # The DMP waits for the run as long as the AAS server waits for the DMP; other commands answer at once.
    assert at(mapping, "InvocationTimeout")["value"] == "PT15M"
    [stop] = [c for c in configs if c["displayName"][0]["text"] == "Filling_Stop"]
    assert "InvocationTimeout" not in names(stop)


def test_a_shell_lists_its_submodels_in_their_own_order(stoppering_all):
    """BaSyx keeps the references in a set, whose order changes from process to process: the same module then gave
    another file every time it was built."""
    for name, env in stoppering_all.items():
        [shell] = env["assetAdministrationShells"]
        assert [ref["keys"][-1]["value"] for ref in shell["submodels"]] == [sm["id"] for sm in env["submodels"]], name
