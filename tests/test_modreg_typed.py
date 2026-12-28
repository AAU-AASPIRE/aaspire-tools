"""What a generated module's capabilities need and change is its type's (aas-model), not written a second time in modreg, the spec
or the vocabulary (modreg.typed; plan D20, D32)."""
from __future__ import annotations

import copy
import functools

from aas_model.constants import LAB
from aas_model.submodel_templates.capability_description import OFFERED_CAPABILITIES
from aas_model.submodel_templates.execution import OneOfEffects
from aas_model.types import TYPES, type_id
import pytest

from modgen import SPECS, load
from modgen.spec import Point
from modplan import execution
from modplan.execution import read as read_execution_model
from modplan.read import read
from modreg import model, profile as profiles, typed
from modreg.capabilities import vocabulary
from modreg.execution import validate
from modreg.offer import capabilities as derive_anew, point_of
from modsync.aasjson import at, children, submodel

OFFERS = {"filling": ("FillingModule", "Filling", "Fill"), "capping": ("CappingModule", "Capping", "Crimp"),
          "stoppering": ("StopperingModule", "Stoppering", "Press")}
SAME = ("capping", "stoppering")             # filling's instance in aas-model states how fast it fills too, and names its own point
PHASES = ("pre", "invariant", "start", "during", "end")


@functools.cache
def built(name: str, placed: bool = True, kind: str | None = None) -> list[dict]:
    """The AASs of the fixture cell's module (the module's first), of aas-model's type ``kind``; ``placed``: its spec says where the
    shuttle stands for what it offers."""
    spec = load(SPECS / f"{name}.yaml")
    type_name, offered, point = OFFERS[name]
    points = {**spec.points, point: Point(meaning="ProcessingPoint", location={"x": 360.0, "y": 120.0})}
    capability = spec.capabilities[offered].model_copy(update={"at": point if placed else None, "landed": False})
    spec = spec.model_copy(update={"points": points, "capabilities": {**spec.capabilities, offered: capability},
                                   "aas": spec.aas.model_copy(update={"derived_from": kind or type_name})})
    return [model.build(p) for p in profiles.describe_all(spec, next(iter(spec.targets)))]


def merged(envs: list[dict]) -> dict:
    return {key: [item for env in envs for item in env[key]] for key in ("assetAdministrationShells", "submodels")}


def said(capability) -> dict:
    """What a capability says in each phase, with its subjects by name and its own AAS and points told by no name."""
    def bare(node):
        if isinstance(node, execution.SubjectRef):
            return capability.subjects[node.index].name
        if isinstance(node, execution.Element):
            return node.path.rsplit("/", 1)[0]
        if isinstance(node, (list, tuple)):
            return [bare(n) for n in node]
        if hasattr(node, "__dataclass_fields__"):
            return {f: bare(getattr(node, f)) for f in node.__dataclass_fields__ if f not in ("path", "id", "aas", "name", "names")}
        return node
    return {phase: [bare(t) for t in getattr(capability, phase)] for phase in PHASES}


def names(capability, phase: str) -> list[str]:
    return [t.property.rsplit("/", 1)[-1] for t in getattr(capability, phase) if getattr(t, "property", None)]


def offered(envs: list[dict], name: str):
    return read_execution_model(merged(envs)).capability(f"CapabilityDescription/OfferedCapabilities/{name}")


@pytest.mark.parametrize("name", SAME)
def test_a_generated_module_needs_and_changes_what_aas_models_module_of_its_type_does(name):
    from aas_model.builder import build_from_model
    from aas_model.resource_instances import RESOURCE_FACTORIES
    from basyx.aas.adapter.json import json_serialization
    import json
    _, capability, _ = OFFERS[name]
    theirs = json.loads(json_serialization.object_store_to_json(build_from_model(RESOURCE_FACTORIES[f"{name}Module"]())))
    ours = said(offered(built(name), capability))
    assert ours == said(offered([theirs], capability)) and ours["pre"] and ours["start"] and ours["end"]


@pytest.mark.parametrize("name", OFFERS)
def test_what_a_module_says_of_its_capabilities_is_declared_and_valid(name):
    findings = validate(merged(built(name)))
    assert not [f for f in findings if f.severity == "error"], findings


def test_a_spec_that_says_no_point_says_nothing_of_the_place():
    """The type's point has another name in every spec: which it is, the spec's capability says (`at`)."""
    placed, free = offered(built("stoppering"), "Stoppering"), offered(built("stoppering", placed=False), "Stoppering")
    assert {"Location", "Landed"} <= set(names(placed, "invariant")) and not {"Location", "Landed"} & set(names(free, "invariant"))
    assert names(placed, "pre") == names(free, "pre") == ["ContentVolume", "Closed", "MaterialAmount", "Incorporated"]
    box = lambda envs: at(submodel(envs[0], "CapabilityDescription"), "OfferedCapabilities", "Stoppering")     # noqa: E731
    assert point_of(box(built("stoppering"))) is not None and point_of(box(built("stoppering", placed=False))) is None


def test_with_two_points_a_module_is_released_once_the_shuttle_has_left_both():
    from modreg.capabilities import module_control
    pre = module_control(type_id("StopperingModule"), ["Here", "There"]).CapabilityContainer["Releasing"].CapabilityRelations.ConditionSet.Pre
    assert {k.value for t in pre.term.values() for r in typed.references(t) for k in r.key if k.value in ("Here", "There", "Process")} == {
        "Here", "There"}


def test_a_type_without_module_control_has_the_plain_modules():
    assert set(typed.control(type_id("Nest"))) == {"Occupying", "Releasing"}


@pytest.mark.parametrize("kind, released_once_left", [("StopperingModule", True), ("FillingModule", True), ("Module", True),
                                                      ("UnloadingModule", False), ("RejectingModule", False)])
def test_a_module_is_released_once_the_shuttle_has_left_unless_it_keeps_the_unit(kind, released_once_left):
    """D86; where a robot takes the unit off, the empty shuttle stays, and nothing of the unit is needed to be served."""
    from modreg.capabilities import module_control
    control = module_control(type_id(kind), ["Here"]).CapabilityContainer
    pre = {name: control[name].CapabilityRelations.ConditionSet.Pre.term.values() for name in control}
    assert any(typed.of_the_place(t) or any(k.value == "Here" for r in typed.references(t) for k in r.key)
               for t in pre["Releasing"]) == released_once_left
    held = [t for t in pre["Occupying"] if f"{LAB}HeldBy" in (getattr(t, "Term_00", None) and t.Term_00.supplemental_semantic_ids or [])]
    assert bool(held) == released_once_left


@pytest.mark.parametrize("name", OFFERS)
def test_the_offers_derived_anew_from_the_aas_are_the_types_too(name):
    """The skill editor derives them from the AAS alone (modreg.offer) and stores the result: nothing may be lost on the way. One
    written before its type knew what it is loaded with gets that declared, and the place to say it."""
    module, *components = built(name)
    capability = OFFERS[name][1]
    module = copy.deepcopy(module)
    knowledge = at(submodel(module, "Variables"), "Knowledge")
    knowledge["value"] = [v for v in knowledge["value"] if not v["idShort"].startswith("Material")]
    module["submodels"] = [s for s in module["submodels"] if s["idShort"] != "Parameters"]
    mappings = at(submodel(module, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")
    mappings["value"] = [m for m in mappings["value"] if "'MaterialLot'" not in str(m)]
    anew = derive_anew(module, components)
    assert said(offered([anew, *components], capability)) == said(offered(built(name), capability))
    assert {"Material", "MaterialLot", "MaterialAmount"} <= {v["idShort"] for v in children(at(submodel(anew, "Variables"), "Knowledge"))}
    assert at(submodel(anew, "Parameters"), "MaterialLoad") is not None
    assert sum("'MaterialLot'" in str(m) for m in children(at(submodel(anew, "AssetInterfacesMappingConfiguration"), "MappingConfigurations"))) == 1
    again = derive_anew(anew, components)
    assert [s["idShort"] for s in again["submodels"]] == [s["idShort"] for s in anew["submodels"]]
    assert not [f for f in validate(merged([anew, *components])) if f.severity == "error"]


def test_filling_takes_what_its_call_is_sent_and_corrects_the_count_by_the_weight_it_answers():
    """Its type speaks of what the product requires; the call sends that, and what the scale says is of this machine's program."""
    module, *components = built("filling")
    filling = offered([module, *components], "Filling")
    text = lambda terms: [str(t.to_canonical()) for t in terms if t.__class__.__name__ == "Effect"]          # noqa: E731
    (used,), end = text(filling.start), text(filling.end)
    assert "MaterialAmount" in used and "'variable': 'Volume'" in used
    assert any("ContentVolume" in t and "'variable': 'Volume'" in t for t in end)
    (corrected,) = [t for t in end if "MaterialAmount" in t]
    assert "'variable': 'FillWeight'" in corrected and "'variable': 'Volume'" in corrected
    assert {"RequiredFillVolume", "RequiredFillWeight", "RequiredDensity"} <= {
        s["idShort"] for s in children(at(submodel(module, "CapabilityDescription"), "OfferedCapabilities", "Filling", "SubjectSet"))}


@pytest.mark.parametrize("name", OFFERS)
def test_a_module_that_uses_up_a_material_can_be_loaded_and_holds_nothing_yet(name):
    """What it is loaded with is a person's to say; without the place to say it no order could be made with it (D84)."""
    module = built(name)[0]
    load = {e["idShort"]: e.get("value") for e in children(at(submodel(module, "Parameters"), "MaterialLoad"))}
    assert not load["Lot"] and load["Unit"] == ("mL" if name == "filling" else "piece")
    mappings = children(at(submodel(module, "AssetInterfacesMappingConfiguration"), "MappingConfigurations"))
    assert sum("'MaterialLot'" in str(m) for m in mappings) == 1


def test_a_module_is_told_which_place_of_its_nest_a_call_is_about():
    """An input that means ``Slot`` follows from what the type counts (D92): the pieces gone from a full nest, or the places taken,
    this call's own among them: its Start effects are written before its inputs are read."""
    from modreg.call_form import place_of
    from aas_model.resource_template.references import subject_ref
    for kind, capability, text in (("LoadingModule", "Loading", "Capacity - Counted"), ("UnloadingModule", "Unloading", "Counted")):
        relations = typed.offered(type_id(kind), f"{LAB}{capability}")[1].CapabilityRelations
        place = place_of(relations, subject_ref(OFFERED_CAPABILITIES, capability, "Resource"), type_id(kind))
        assert place.text == text
    relations = typed.offered(type_id("StopperingModule"), f"{LAB}Stoppering")[1].CapabilityRelations
    assert place_of(relations, subject_ref(OFFERED_CAPABILITIES, "Stoppering", "Resource"), type_id("StopperingModule")) is None   # a magazine


def test_a_machine_that_needs_the_shuttle_landed_says_so_where_its_type_does_not():
    spec = load(SPECS / "capping.yaml")
    points = {**spec.points, "Crimp": Point(meaning="ProcessingPoint", location={"x": 360.0, "y": 120.0})}
    capability = spec.capabilities["Capping"].model_copy(update={"at": "Crimp", "landed": True})
    spec = spec.model_copy(update={"points": points, "capabilities": {**spec.capabilities, "Capping": capability}})
    capping = offered([model.build(p) for p in profiles.describe_all(spec, next(iter(spec.targets)))], "Capping")
    assert names(capping, "pre").count("Landed") == 1 and "Landed" not in names(capping, "invariant")


def test_what_is_left_of_the_material_is_the_lines_to_plan_not_the_modules():
    """modplan plans the module's skills; its stock it leaves alone, as whom the module serves and what is in the unit."""
    module, *components = built("stoppering")
    stoppering = read(module, components).capabilities["Stoppering"]
    assert {c.var.meaning for c in stoppering.pre} == {"ContentVolume"}
    assert {c.var.meaning for c in stoppering.post} == {"Stoppered"}


@pytest.mark.parametrize("kind", [name for name in TYPES if name.endswith("Module") and name != "Module"])
def test_a_type_says_what_the_vocabulary_says_of_its_capability(kind):
    """The vocabulary still says it for a product's requirements and for planning new skills: what it says of a process capability,
    the type says as well, so the two cannot drift apart unseen."""
    container = typed._type(type_id(kind)).capability_description.CapabilitySet[OFFERED_CAPABILITIES].CapabilityContainer
    for name, stated in container.items():
        assert typed.offered(type_id(kind), f"{LAB}{name}") is not None
        relations = stated.CapabilityRelations

        def about(held) -> set[str]:
            terms = list(held.term.values()) if held is not None else []
            return {i.rsplit("/", 1)[-1] for t in terms if not isinstance(t, OneOfEffects) and hasattr(t, "Term_00")
                    for i in t.Term_00.supplemental_semantic_ids}
        needs = about(relations.ConditionSet.Pre) | about(relations.ConditionSet.Invariant)
        does = about(relations.EffectSet.End)
        for constraint in vocabulary().constraints(name):
            assert constraint.prop in (does if constraint.kind == "Post" else needs), (kind, constraint)
