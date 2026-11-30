"""The execution model as modreg writes it from a module spec (`modreg.execution_form`; `modreg profile --execution`), and what its
validator (`modreg.execution.validate`) says of it. The round trip to modplan's Domain is in test_modplan_roundtrip."""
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

SPECS = Path(__file__).resolve().parents[2] / "aseptic-line" / "cell" / "modules"
NAMES = ["filling", "capping", "stoppering", "filling-2"]
RELATIONS = {"Subjects", "ConditionSet", "EffectSet", "Duration"}


@functools.cache
def built(name: str):
    """The spec of a module of the line and the AASs (the module's first) of its module and components, as the constraints say what
    their capabilities need and change (the old form, the default) and as the execution model says it."""
    spec = load(SPECS / f"{name}.yaml")
    target = next(iter(spec.targets))
    old, new = ([model.build(p) for p in profiles.describe_all(spec, target, execution=execution)] for execution in (False, True))
    return spec, old, new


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
def test_the_default_is_the_old_form_and_the_new_form_adds_the_relations(name):
    _, old, new = built(name)
    for _, _, _, box in containers(old):
        assert not RELATIONS & set(relations(box))
    expected = {(aas, held, own) for aas, held, own, _ in containers(old)}
    assert {(aas, held, own) for aas, held, own, _ in containers(new)} == expected
    assert any(RELATIONS & set(relations(box)) for *_, box in containers(new))
    for aas, held, own, box in containers(new):
        assert "ConditionSet" in relations(box) or "EffectSet" in relations(box) or held == "OfferedCapabilities", (aas, own)


@pytest.mark.parametrize("name", NAMES)
def test_the_constraint_set_keeps_only_what_is_for_matching(name):
    """No property of a capability is a state (no value, no range) and no constraint names one (rule constraint.state)."""
    _, old, new = built(name)
    assert any("ConstraintSet" in relations(box) for *_, box in containers(old))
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
    _, _, new = built(name)
    findings = validate(merged(new))
    assert not [f for f in findings if f.code in ("declaration.missing", "effect.target")]
    declared = {env["assetAdministrationShells"][0]["idShort"]: [e["idShort"] for s in env["submodels"] if s["idShort"] == "Variables"
                                                                 for k in s["submodelElements"] if k["idShort"] == "Knowledge"
                                                                 for e in k["value"] if e["idShort"] != "Target"] for env in new}
    assert declared[next(a for a in declared if a.endswith("LinearAxisAAS"))] == ["Position", "Referenced"]
    assert not declared[next(a for a in declared if a.endswith("ModuleAAS"))]


@pytest.mark.parametrize("name", NAMES)
def test_the_validator_finds_nothing_in_the_new_form(name):
    """The new form of every module spec, with the declarations written from the vocabulary, is valid: no errors, no
    warnings (vocabulary 0.12 gave Referenced, Tared and Weight the cardinality every state property has)."""
    _, _, new = built(name)
    assert validate(merged(new)) == []


def test_the_cli_writes_the_new_form(tmp_path):
    assert main(["profile", str(SPECS / "stoppering.yaml"), "--execution", "--out", str(tmp_path)]) == 0
    text = (tmp_path / "StopperingPistonAAS.json").read_text(encoding="utf-8")
    assert "Subjects" in text and "ConditionSet" in text and "EffectSet" in text
    assert main(["profile", str(SPECS / "stoppering.yaml"), "--out", str(tmp_path / "old")]) == 0
    assert "Subjects" not in (tmp_path / "old" / "StopperingPistonAAS.json").read_text(encoding="utf-8")


def test_a_name_that_is_a_parameter_and_a_state_must_be_named_by_its_item():
    """`Position` of the axis is a parameter of MoveAxis and its position: a Pre about it does not say which of the two is meant,
    so it is refused in the execution model (as <Item>.Position it is the state)."""
    spec = load(SPECS / "filling.yaml")
    spec = copy.deepcopy(spec)
    given = spec.skills["MoveAxis"]
    bare = given.model_copy(update={"capability": CapabilityUse(precondition={"Position": ">= 1"})})
    capabilities.component_capability(spec, "LinearAxis", "MoveAxis", bare, "Positioning")            # the old form takes it
    with pytest.raises(ValueError, match="a parameter and a state"):
        capabilities.component_capability(spec, "LinearAxis", "MoveAxis", bare, "Positioning", Execution())
    through = given.model_copy(update={"capability": CapabilityUse(precondition={"LinearAxis.Position": ">= 1"})})
    capabilities.component_capability(spec, "LinearAxis", "MoveAxis", through, "Positioning", Execution())


def test_a_post_given_needs_the_parameter():
    spec = load(SPECS / "filling.yaml")
    decl = spec.skills["MoveAxis"].model_copy(update={"parameters": {}})
    with pytest.raises(ValueError, match="no parameter Position"):
        capabilities.component_capability(spec, "LinearAxis", "MoveAxis", decl, "Positioning", Execution())


# ── observed state ────────────────────────────────────────────────────────────

def knowledge_kinds(envs) -> dict[tuple[str, str], str]:
    """(the AAS's idShort, the variable's meaning) -> its kind, as the reader of the execution model finds it."""
    return {(k.aas.rsplit("/", 1)[-1], k.property.rsplit("/", 1)[-1]): k.kind for k in read_execution_model(merged(envs)).knowledge}


def linked_points(old) -> set[str]:
    """The data points (record fields of the module's Variables) the old form links a state to with SameProperty."""
    found = set()
    for *_, box in containers(old):
        for prop in box.get("PropertySet", {"value": []})["value"]:
            for same in (e for e in prop["value"] if e["idShort"] == "SameProperty"):
                found |= {r["second"]["keys"][-1]["value"] for r in ([same] if "second" in same else same["value"])}
    return found


@pytest.mark.parametrize("name", NAMES)
def test_what_the_old_form_linked_to_a_data_point_is_observed_and_the_rest_asserted(name):
    """The axis's position and homed flag and the scale's weight were SameProperty links to data points (the old form); in the
    new form a mapping of their AAS sinks into them, so they are observed. What only effects change (a scale's Tared) stays asserted."""
    import re
    spec, old, new = built(name)
    points = linked_points(old)
    assert points >= {"LinearAxis_ActualPosition", "LinearAxis_Homed"}
    sunk = {point for lua in (l for variables in sinks_of(new).values() for l in variables.values()) for point in re.findall(r"= sources\.(\w+)", lua)}
    assert sunk == points
    kinds = knowledge_kinds(new)
    assert {key for key, kind in kinds.items() if kind == "observed"} == {(a, v) for a, vs in sinks_of(new).items() for v in vs}
    assert {kind for kind in kinds.values()} <= {"observed", "asserted"}
    assert kinds[next(k for k in kinds if k[0].endswith("LinearAxisAAS") and k[1] == "Position")] == "observed"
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
    spec, _, new = built(name)
    found = sinks_of(new)
    axis = next(a for a in found if a.endswith("LinearAxisAAS"))
    assert set(found[axis]) == {"Position", "Referenced"}
    assert "Position = sources.LinearAxis_ActualPosition" in found[axis]["Position"]
    assert "Referenced = sources.LinearAxis_Homed" in found[axis]["Referenced"]
    for aas, variables in found.items():                                  # each AAS's own variables, nothing else
        declared = {e["idShort"] for env in new if env["assetAdministrationShells"][0]["idShort"] == aas for s in env["submodels"]
                    if s["idShort"] == "Variables" for k in s["submodelElements"] if k["idShort"] == "Knowledge" for e in k["value"]}
        assert set(variables) <= declared
    assert all("Target" in {e["idShort"] for k in s["submodelElements"] if k["idShort"] == "Knowledge" for e in k["value"]}
               for env in new for s in env["submodels"] if s["idShort"] == "Variables" and any(k["idShort"] == "Knowledge" for k in s["submodelElements"]))


def test_the_old_form_has_no_mapping_into_the_state_store():
    _, old, _ = built("filling")
    assert not sinks_of(old)
