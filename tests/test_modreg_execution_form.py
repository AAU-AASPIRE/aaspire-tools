"""The execution model as modreg writes it from a module spec (`modreg.execution_form`), and what its validator
(`modreg.execution.validate`) says of it. The plans modplan finds from it are in test_modplan_plans."""
from __future__ import annotations

import copy
import functools
from pathlib import Path

import pytest

from modgen import load
from modgen.spec import CapabilityUse

from modreg import capabilities, model, profile as profiles
from modreg.__main__ import main
from modreg.execution import validate
from modreg.execution_form import Execution
from modplan.execution import read as read_execution_model

from aas_model.resource_template.resources import stock

from modgen import SPECS                         # the fixture cell's specs (conftest)  # noqa: E402
NAMES = ["filling", "capping", "stoppering", "filling-2"]
RELATIONS = {"Subjects", "ConditionSet", "EffectSet", "Duration"}


@functools.cache
def built(name: str):
    """The spec of a module of the line and the AASs (the module's first) of its module and components, as the execution model says
    what their capabilities need and change."""
    spec = load(SPECS / f"{name}.yaml")
    return spec, [model.build(p) for p in profiles.describe_all(spec, next(iter(spec.targets)))]


def containers(envs):
    """Every capability container of the AASs: (the AAS's idShort, the set's, its own, the container's elements by idShort)."""
    for env in envs:
        for submodel in env["submodels"]:
            if submodel["idShort"] == "CapabilityDescription":
                for held in submodel["submodelElements"]:
                    for box in held["value"]:
                        yield env["assetAdministrationShells"][0]["idShort"], held["idShort"], box["idShort"], \
                            {e["idShort"]: e for e in box["value"]}


def relations(box: dict) -> dict:
    return {e["idShort"]: e for e in box["CapabilityRelations"]["value"]}


def merged(envs) -> dict:
    return {key: [item for env in envs for item in env[key]] for key in ("assetAdministrationShells", "submodels")}


@pytest.mark.parametrize("name", NAMES)
def test_every_capability_says_what_it_needs_and_changes_in_the_execution_model(name):
    _, new = built(name)
    assert any(RELATIONS & set(relations(box)) for *_, box in containers(new))
    for aas, held, own, box in containers(new):
        assert "ConditionSet" in relations(box) or "EffectSet" in relations(box) or held == "OfferedCapabilities", (aas, own)


@pytest.mark.parametrize("name", NAMES)
def test_the_constraint_set_keeps_only_what_is_for_matching(name):
    """No property of a capability is a state (no value, no range) and no constraint names one (rule constraint.state)."""
    _, new = built(name)
    for aas, held, own, box in containers(new):
        assert "ConstraintSet" not in relations(box), (aas, own)
        for prop in box.get("PropertySet", {"value": []})["value"]:
            value = next(e for e in prop["value"] if e["idShort"] == "Value")
            assert value["modelType"] == "Range" or value.get("value") is not None, (aas, own, prop["idShort"])
        assert not any("SameProperty" in {e["idShort"] for e in prop["value"]} for prop in box.get("PropertySet", {"value": []})["value"])


@pytest.mark.parametrize("name", NAMES)
def test_every_state_a_term_reads_or_changes_is_declared_in_the_aas_of_its_subject(name):
    """The validator finds no declaration.missing and no effect.target, and the Knowledge declares what the terms are about, in the
    components (the module's own states are none here)."""
    _, new = built(name)
    findings = validate(merged(new))
    assert not [f for f in findings if f.code in ("declaration.missing", "effect.target")]
    declared = {env["assetAdministrationShells"][0]["idShort"]: [e["idShort"] for s in env["submodels"] if s["idShort"] == "Variables"
                                                                 for k in s["submodelElements"] if k["idShort"] == "Knowledge"
                                                                 for e in k["value"] if e["idShort"] != "Target"] for env in new}
    # Its capabilities' states, then what its skills' Conditions read besides (ARSO 0.16): the home switch, whether it moves.
    assert declared[next(a for a in declared if a.endswith("LinearAxis"))] == ["Position", "Referenced", "AtHome", "Moving"]
    # The module's own: whom it serves and its PackML state and mode (observed: the Occupation mapping sinks them, D64), what its
    # type knows of what it is loaded with (D84), and where its places are in the line's frame (observed: the Places mapping composes them).
    spec = built(name)[0]
    assert declared[next(a for a in declared if a.endswith("Module"))] == ["OccupiedBy", "PackMLState", "UnitMode", *stock(), *(
        f"{p}{axis}" for p, point in spec.points.items() if point.meaning in ("TransferPoint", "ProcessingPoint")
        for axis in ("X", "Y", "Yaw"))]


@pytest.mark.parametrize("name", NAMES)
def test_the_validator_finds_nothing_in_the_new_form(name):
    """The new form of every module spec, with the declarations written from the vocabulary, is valid: no errors, no
    warnings (vocabulary 0.12 gave Referenced, Tared and Weight the cardinality every state property has)."""
    _, new = built(name)
    assert validate(merged(new)) == []


def test_the_custody_capabilities_of_the_shuttles_and_the_robots_validate_clean():
    """Receiving and Releasing (a shuttle's, a robot's) are written in the execution model like every capability: no finding."""
    from modreg import planar, pymodules
    envs = [[model.build(p) for p in planar.describe_all(planar.Table(columns=4, rows=3, shuttles=(1,)))][1]]
    robots = SPECS / "python" / "loading.yaml"
    envs.append([model.build(p) for p in pymodules.describe_all(load(robots))][0])
    for env in envs:
        assert [f for f in validate(merged([env])) if f.code != "reference.unresolved"] == []


def test_the_cli_writes_the_execution_model(tmp_path):
    assert main(["profile", str(SPECS / "stoppering.yaml"), "--out", str(tmp_path)]) == 0
    text = (tmp_path / "StopperingPiston.json").read_text(encoding="utf-8")
    assert "Subjects" in text and "ConditionSet" in text and "EffectSet" in text
    assert "PropertyConditionalType" not in text                      # no state in a ConstraintSet: no Pre, Post or Invariant of the old form


def test_a_name_that_is_a_parameter_and_a_state_must_be_named_by_its_item():
    """`Position` of the axis is a parameter of MoveAxis and its position: a Pre about it does not say which of the two is meant,
    so it is refused (as <Item>.Position it is the state)."""
    spec = load(SPECS / "filling.yaml")
    spec = copy.deepcopy(spec)
    given = spec.skills["MoveAxis"]
    bare = given.model_copy(update={"capability": CapabilityUse(precondition={"Position": ">= 1"})})
    with pytest.raises(ValueError, match="a parameter and a state"):
        capabilities.component_capability(spec, "LinearAxis", "MoveAxis", bare, "Positioning", Execution())
    through = given.model_copy(update={"capability": CapabilityUse(precondition={"LinearAxis.Position": ">= 1"})})
    capabilities.component_capability(spec, "LinearAxis", "MoveAxis", through, "Positioning", Execution())


def test_a_post_given_needs_the_parameter():
    spec = load(SPECS / "filling.yaml")
    decl = spec.skills["MoveAxis"].model_copy(update={"parameters": {}})
    with pytest.raises(ValueError, match="no parameter Position"):
        capabilities.component_capability(spec, "LinearAxis", "MoveAxis", decl, "Positioning", Execution())


def test_a_post_given_is_left_out_where_nothing_gives_or_measures_it():
    """A robot's taught job realizes Positioning without a Position and reports none: no effect says one."""
    from modreg import pymodules
    envs = [model.build(p) for p in pymodules.describe_all(load(SPECS / "python" / "loading.yaml"))]
    positioning = next(c for c in read_execution_model(merged(envs)).capabilities if c.path.endswith("Robot/Positioning"))
    assert positioning.pre and "Position" not in {e.property.rsplit("/", 1)[-1] for e in positioning.end}


# ── observed state ────────────────────────────────────────────────────────────

def knowledge_kinds(envs) -> dict[tuple[str, str], str]:
    """(the AAS's idShort, the variable's meaning) -> its kind, as the reader of the execution model finds it."""
    return {(k.aas.rsplit("/", 1)[-1], k.property.rsplit("/", 1)[-1]): k.kind for k in read_execution_model(merged(envs)).knowledge}


@pytest.mark.parametrize("name", NAMES)
def test_what_the_module_publishes_of_a_state_is_observed_and_the_rest_asserted(name):
    """The axis's position and homed flag and the scale's weight are values the module publishes (data points); a mapping of their
    AAS sinks into them, so they are observed. What only effects change (a scale's Tared) stays asserted."""
    import re
    spec, new = built(name)
    sunk = {point for lua in (l for variables in sinks_of(new).values() for l in variables.values()) for point in re.findall(r"= sources\.(\w+)", lua)}
    assert sunk >= {"LinearAxis_ActualPosition", "LinearAxis_Homed"}
    kinds = knowledge_kinds(new)
    places = {f"{p}{axis}": f"Absolute{axis}" for p in spec.points for axis in ("X", "Y", "Yaw")}            # a place's variable means its position
    assert {key for key, kind in kinds.items() if kind == "observed"} == {(a, places.get(v, v)) for a, vs in sinks_of(new).items() for v in vs}
    assert {kind for kind in kinds.values()} <= {"observed", "asserted"}
    assert kinds[next(k for k in kinds if k[0].endswith("LinearAxis") and k[1] == "Position")] == "observed"
    assert validate(merged(new)) == []                                    # no declaration.kind, no warning


def sinks_of(envs) -> dict[str, dict[str, str]]:
    """AAS idShort -> variable sunk into -> the Lua that returns it, of every mapping that sinks into a Knowledge variable."""
    import base64
    found: dict[str, dict[str, str]] = {}

    def walk(element, hold):
        if element.get("idShort") == "Sink" and element.get("modelType") == "ReferenceElement":
            keys = [k["value"] for k in element["value"]["keys"]]
            if keys[1:2] == ["Knowledge"]:
                hold.append(keys[-1])
        for child in element.get("value") or []:
            if isinstance(child, dict):
                walk(child, hold)
    for env in envs:
        for submodel in env["submodels"]:
            if submodel["idShort"] != "AssetInterfacesMappingConfiguration":
                continue
            for mapping in submodel["submodelElements"][0]["value"]:
                sunk = []
                walk(mapping, sunk)
                lua = base64.b64decode(next(e for e in mapping["value"] if e.get("idShort") == "Transformation")["value"]).decode()
                for variable in sunk:
                    found.setdefault(env["assetAdministrationShells"][0]["idShort"], {})[variable] = lua
    return found


@pytest.mark.parametrize("name", NAMES)
def test_the_mapping_that_reads_the_data_point_sinks_into_the_variable_returning_its_value_under_the_sink_id(name):
    spec, new = built(name)
    found = sinks_of(new)
    axis = next(a for a in found if a.endswith("LinearAxis"))
    assert set(found[axis]) == {"Position", "Referenced", "AtHome", "Moving"}
    assert "Position = sources.LinearAxis_ActualPosition" in found[axis]["Position"]
    assert "Referenced = sources.LinearAxis_Homed" in found[axis]["Referenced"]
    assert "AtHome = sources.LinearAxis_AtHome" in found[axis]["AtHome"] and "Moving = sources.LinearAxis_Moving" in found[axis]["Moving"]
    for aas, variables in found.items():                                  # each AAS's own variables, nothing else
        declared = {e["idShort"] for env in new if env["assetAdministrationShells"][0]["idShort"] == aas for s in env["submodels"]
                    if s["idShort"] == "Variables" for k in s["submodelElements"] if k["idShort"] == "Knowledge" for e in k["value"]}
        assert set(variables) <= declared
    assert all("Target" in {e["idShort"] for k in s["submodelElements"] if k["idShort"] == "Knowledge" for e in k["value"]}
               for env in new for s in env["submodels"] if s["idShort"] == "Variables" and any(k["idShort"] == "Knowledge" for k in s["submodelElements"]))
