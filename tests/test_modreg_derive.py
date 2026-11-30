"""modreg.derive: the capabilities a module offers, derived from its skills and the lab's vocabulary.

Needs the ``registration`` extra (aas-model, rdflib); skipped without it.
"""
import copy

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from modgen import SPECS, load                                              # noqa: E402
from modreg.derive import offers                                            # noqa: E402
from modreg.offer import capabilities                                       # noqa: E402
from modreg.profile import lean                                             # noqa: E402
from modreg.projection import project                                       # noqa: E402
from test_modsync import composed                                           # noqa: E402
from modreg import model, profile as profiles                               # noqa: E402
from modsync import desired                                                 # noqa: E402
from modsync.aasjson import at, submodel                                    # noqa: E402
from test_modreg_execution_form import NAMES, built as execution_built      # noqa: E402
from test_modsync_desired import aas, wanting                               # noqa: E402

BASE = "https://smartproductionlab.aau.dk"
# What each module of the line offers, as its specs stated it by hand before 26 Oct: the capability,
# the skill realizing it, and the properties a parameter of that skill sets (name, limits, unit).
LINE = {"filling": ("Filling", "Dispensing", [("FillVolume", "0.5", "10.0", "mL", "Volume")]),
        "stoppering": ("Stoppering", "Stoppering", []),
        "capping": ("Capping", "Capping", []),
        "planned/inspection": ("Inspection", "Inspection", [])}


@pytest.mark.parametrize("name", LINE)
def test_what_is_derived_is_what_the_modules_offered_before(name):
    """The capability, the skill realizing it and the ranges of the properties a parameter sets are
    derived from the skills; the facts of the machine (the container it takes) are not the skills'."""
    spec = load(SPECS / f"{name}.yaml")
    capability, skill, properties = LINE[name]
    [offer] = offers(project(lean(spec), structure=False))
    assert (offer.name, offer.skill_name, offer.built) == (capability, skill, True)
    assert offer.keys == [("Submodel", f"{BASE}/aas/{spec.module}ModuleAAS/submodels/Skills"),
                          ("SubmodelElementCollection", skill)]
    assert [(p.meaning, p.minimum, p.maximum, p.unit) for p in offer.properties] == \
           [(f"{BASE}/semantics/{p}", low, high, unit) for p, low, high, unit, _ in properties]
    for prop, (*_, parameter) in zip(offer.properties, properties):
        assert prop.parameter.endswith(f"/Skills/{skill}/Start/Start/{parameter}")


def test_a_skill_described_but_not_built_is_offered_after_a_reconfiguration():
    """DoubleDose is described in the Skills submodel, not built (Deployment Described): no block of
    the program carries it out, so it offers Filling only once it is built. Its parameter Dose states
    no meaning; it hands its value to Dispense's Volume, which means FillVolume, so the offer has
    that range."""
    module, *components = lean(composed().spec)
    skills = next(s for s in module["submodels"] if s["idShort"] == "Skills")
    double = next(s for s in skills["submodelElements"] if s["idShort"] == "DoubleDose")
    next(e for e in double["value"] if e["idShort"] == "Deployment")["value"] = "Described"
    found = {(o.skill_name, o.name): o for o in offers(project([module, *components], structure=False))}
    assert set(found) == {("Dispensing", "Filling"), ("DoubleDose", "Filling")}
    assert found["Dispensing", "Filling"].built and not found["DoubleDose", "Filling"].built
    (volume,) = found["DoubleDose", "Filling"].properties
    assert (volume.meaning, volume.minimum, volume.maximum, volume.unit) == (f"{BASE}/semantics/FillVolume", "0.5", "10.0", "mL")
    assert volume.parameter.endswith("/Skills/DoubleDose/Start/Start/Dose")


# Derived anew from an AAS alone (modreg.offer.capabilities) ---------------------------------------

def capability_set(env: dict) -> dict:
    """The offered capabilities of an AAS by container, without the ids aas-model draws anew."""
    def bare(element):
        if isinstance(element, dict):
            return {k: bare(v) for k, v in element.items() if k != "embeddedDataSpecifications"}
        return [bare(v) for v in element] if isinstance(element, list) else element
    description = next(s for s in env["submodels"] if s["idShort"] == "CapabilityDescription")
    return {box["idShort"]: bare(box) for box in description["submodelElements"][0]["value"]}


def marks(box: dict, *path: str) -> dict:
    element = box
    for step in path:
        element = next(c for c in element["value"] if c["idShort"] == step)
    return {q["type"]: q["value"] for q in element.get("qualifiers", [])}


@pytest.fixture(scope="module")
def delivered():
    return aas(load(SPECS / "filling.yaml"))


def test_a_delivered_module_derives_what_it_was_delivered_with(delivered):
    module, components = delivered
    assert capability_set(capabilities(module, components)) == capability_set(module)


def test_a_skill_described_in_the_aas_gets_a_capability_of_its_own(delivered):
    """DoubleDose described (as the skill editor saves it), not built: Filling keeps its container
    and facts; DoubleDose offers Filling in a container of its own, after a reconfiguration."""
    module, components = wanting(composed().spec, delivered[0])
    module["submodels"] = [next(s for s in delivered[0]["submodels"] if s["idShort"] == "CapabilityDescription")
                           if s["idShort"] == "CapabilityDescription" else s for s in module["submodels"]]
    found = capability_set(capabilities(module, components))
    assert list(found) == ["Filling", "Filling_DoubleDose"]
    assert found["Filling"] == capability_set(delivered[0])["Filling"]
    double = found["Filling_DoubleDose"]
    assert marks(double, "Capability") == {"CapabilityRoleQualifier/Offered": "true", "Derived": "true",
                                           "Availability": "AfterReconfiguration"}
    facts = {c["idShort"] for c in next(c for c in double["value"] if c["idShort"] == "PropertySet")["value"]}
    # The facts, what it sets, and the state of the product its constraints are about (ContentVolume).
    assert facts == {"ContainerType", "GraspDiameter", "AbsoluteFillError", "FillVolume", "ContentVolume"}
    assert marks(double, "PropertySet", "FillVolume", "Value")["Derived"] == "true"
    realized = next(c for c in double["value"] if c["idShort"] == "CapabilityRelations")["value"][0]["second"]
    assert realized["keys"][-1]["value"] == "DoubleDose"


def test_a_capability_written_by_hand_stays_and_one_no_skill_offers_goes(delivered):
    module, components = delivered
    module = copy.deepcopy(module)
    boxes = next(s for s in module["submodels"] if s["idShort"] == "CapabilityDescription")["submodelElements"][0]["value"]
    by_hand = copy.deepcopy(boxes[0])
    by_hand["idShort"] = "Weighing"
    capability = next(c for c in by_hand["value"] if c["idShort"] == "Capability")
    capability["supplementalSemanticIds"][0]["keys"][0]["value"] = f"{BASE}/semantics/Weighing"
    capability["qualifiers"] = [q for q in capability["qualifiers"] if q["type"] != "Derived"]
    gone = copy.deepcopy(boxes[0])
    gone["idShort"] = "Stoppering"
    next(c for c in gone["value"] if c["idShort"] == "Capability")["supplementalSemanticIds"][0]["keys"][0]["value"] = \
        f"{BASE}/semantics/Stoppering"
    boxes += [by_hand, gone]
    assert list(capability_set(capabilities(module, components))) == ["Filling", "Weighing"]


def test_a_flow_offers_what_its_steps_on_every_path_contribute():
    """Rule set 2: a step in a parallel branch runs whenever the skill succeeds, so its capability
    is offered; one inside a decision may not run, so it is not."""
    from test_modsync_flow import composed
    parallel = composed([{"parallel": [["Home"], [{"Dispense": {"Volume": "Volume", "FlowRate": 1.0}}]], "as": "AtOnce"}, "Weigh"])
    found = {(o.skill_name, o.name): o for o in offers(project(lean(parallel), structure=False))}
    assert ("Flow", "Filling") in found
    (volume,) = found["Flow", "Filling"].properties
    assert (volume.minimum, volume.maximum) == ("0.5", "5.0")
    maybe = composed(["Weigh", {"if": {"operand": "Weigh.Weight", "op": "lt", "value": 0.1},
                                "then": [{"Dispense": {"Volume": "Volume", "FlowRate": 1.0}}], "as": "Empty"}])
    assert ("Flow", "Filling") not in {(o.skill_name, o.name) for o in offers(project(lean(maybe), structure=False))}


# The execution model: a module described with `modreg profile --execution` is re-derived the same way ------------------

def relations(box: dict) -> set[str]:
    return {e["idShort"] for e in next(c for c in box["value"] if c["idShort"] == "CapabilityRelations")["value"]}


@pytest.mark.parametrize("name", NAMES)
def test_a_module_in_the_execution_model_derives_what_it_was_described_with(name):
    """Reconfiguration reads the planning domain from the form the capabilities are written in (offer.uses_execution) and writes the
    offered capabilities in it: the module's Capability Description is derived anew, unchanged."""
    _, _, new = execution_built(name)
    module, components = new[0], new[1:]
    found = capability_set(capabilities(module, components))
    assert found == capability_set(module)
    for box in found.values():                                    # in the new form: effects and conditions, no ConstraintSet
        assert {"ConditionSet", "EffectSet", "Subjects"} <= relations(box) and "ConstraintSet" not in relations(box)


def test_the_ranges_a_skill_reaches_are_the_same_from_either_form():
    """The offered ranges follow the capabilities' Posts (`reached_offers`): read from the execution model they are those the
    constraints give."""
    old, new = execution_built("filling")[1:]
    for envs in (old, new):
        (box,) = capability_set(capabilities(envs[0], envs[1:])).values()
        ranges = {c["idShort"]: (c["value"][0].get("min"), c["value"][0].get("max"))
                  for c in next(c for c in box["value"] if c["idShort"] == "PropertySet")["value"] if c["value"][0]["modelType"] == "Range"}
        assert ranges["FillVolume"] == ("0.5", "10.0")


def test_a_skill_described_in_a_module_of_the_execution_model_gets_a_capability_of_its_own():
    """As the same with the constraints (above): DoubleDose described, not built, offers Filling in a container of its own, written in
    the execution model, with the facts and ranges the old form gives it."""
    spec = composed().spec
    _, _, delivered = execution_built("filling")
    module, *components = [model.build(p) for p in profiles.describe_all(spec, "pi", execution=True)]
    have = {s["idShort"] for s in desired.skills_in(submodel(delivered[0], "Skills"))}
    for skill in desired.skills_in(submodel(module, "Skills")):
        if skill["idShort"] not in have:
            at(skill, "Deployment")["value"] = "Described"
    module["submodels"] = [next(s for s in delivered[0]["submodels"] if s["idShort"] == "CapabilityDescription")
                           if s["idShort"] == "CapabilityDescription" else s for s in module["submodels"]]
    found = capability_set(capabilities(module, components))
    assert list(found) == ["Filling", "Filling_DoubleDose"]
    assert found["Filling"] == capability_set(delivered[0])["Filling"]
    double = found["Filling_DoubleDose"]
    assert marks(double, "Capability")["Availability"] == "AfterReconfiguration"
    assert {"ConditionSet", "EffectSet", "Subjects"} <= relations(double) and "ConstraintSet" not in relations(double)
    facts = {c["idShort"] for c in next(c for c in double["value"] if c["idShort"] == "PropertySet")["value"]}
    assert facts == {"ContainerType", "GraspDiameter", "AbsoluteFillError", "FillVolume"}        # the state ContentVolume is no property
    old_double = capability_set(capabilities(*aas_of(spec)))["Filling_DoubleDose"]
    assert facts - {"ContentVolume"} == {c["idShort"] for c in next(c for c in old_double["value"] if c["idShort"] == "PropertySet")["value"]} - {"ContentVolume"}


def aas_of(spec):
    module, *components = [model.build(p) for p in profiles.describe_all(spec, "pi")]
    delivered_module, _ = aas(load(SPECS / "filling.yaml"))
    have = {s["idShort"] for s in desired.skills_in(submodel(delivered_module, "Skills"))}
    for skill in desired.skills_in(submodel(module, "Skills")):
        if skill["idShort"] not in have:
            at(skill, "Deployment")["value"] = "Described"
    module["submodels"] = [next(s for s in delivered_module["submodels"] if s["idShort"] == "CapabilityDescription")
                           if s["idShort"] == "CapabilityDescription" else s for s in module["submodels"]]
    return module, components


def test_the_projection_of_the_execution_model_derives_the_offers_of_the_constraints():
    old, new = execution_built("filling")[1:]
    shape = lambda envs: [(o.capability, o.skill, o.built, [(p.meaning, p.minimum, p.maximum, p.value) for p in o.properties])   # noqa: E731
                          for o in offers(project(envs))]
    assert shape(new) == shape(old) != []
