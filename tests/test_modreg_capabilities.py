"""The capabilities a module's planner reads (ARSO 0.11; docs/skill-planning.md, section 4): in each
component's AAS the capabilities its primitives realize, in the module's the offered ones composed of
them, and the constraints of every capability, as the vocabulary and the module spec state them."""
import re

import pytest

from modgen import load, read_spec
from modgen.spec import ModuleSpec
from modsync.aasjson import at, children, submodel

from modplan import execution
from modplan.execution import read

from modreg import model, profile as profiles
from modreg.capabilities import state_point
from modreg.offer import capabilities as derive_anew

from modgen import SPECS                         # the fixture cell's specs (conftest)  # noqa: E402
BASE = "https://smartproductionlab.aau.dk"


def resolve(envs: list[dict], reference: dict) -> dict | None:
    """The element a model reference names, in one of the environments."""
    keys = reference["keys"]
    for env in envs:
        found = next((s for s in env["submodels"] if s["id"] == keys[0]["value"]), None)
        for key in keys[1:] if found else ():
            found = next((c for c in children(found) if c.get("idShort") == key["value"]), None)
        if found is not None:
            return found
    return None


def terms(envs: list[dict], item: str, name: str) -> list[tuple[str, str, str, str]]:
    """What the capability ``item``/``name`` needs, does and keeps, as the execution model says it: (phase, the property of the
    state, the operator, the operand: a value, the property or parameter it names, or the formula), sorted."""
    capability = read(merged(envs)).capability(f"CapabilityDescription/{item}/{name}")

    def operand(o):
        if o is None:
            return ""
        if isinstance(o, execution.Literal) and o.type == "iri":                         # a vocabulary individual: by its name
            return str(o.value).rsplit("/", 1)[-1]
        if isinstance(o, execution.Literal):
            return str(o.value).lower() if isinstance(o.value, bool) else str(o.value)
        if isinstance(o, execution.Element):
            return o.path.split("/")[-2]
        if isinstance(o, execution.FormulaOperand):                                     # the text over the Arguments' names
            return re.sub(r"\$(\d+)", lambda m: o.names[int(m.group(1))], o.text)
        if isinstance(o, execution.SubjectRef):                                         # another subject: by its name
            return capability.subjects[o.index].name
        return o.variable
    # a bare Fluent (a boolean that holds) is the `eq` true it abbreviates
    def flat(phase, t):
        if isinstance(t, execution.OneOf):                                              # each outcome: what selects it, what it does
            for o in t.outcomes:
                for u in (*o.condition, *o.effects):
                    yield from flat(f"{phase} {(o.meaning or o.id).rsplit('/', 1)[-1]}", u)
            return
        yield phase, t.property.rsplit("/", 1)[-1], getattr(t, "op", "eq"), operand(getattr(t, "operand", execution.Literal("boolean", True)))
    found = [f for phase in ("pre", "invariant", "during", "end") for t in getattr(capability, phase) for f in flat(phase, t)]
    return sorted(found)


def merged(envs: list[dict]) -> dict:
    return {key: [item for env in envs for item in env[key]] for key in ("assetAdministrationShells", "submodels")}


@pytest.fixture(scope="module")
def filling() -> list[dict]:
    return [model.build(p) for p in profiles.describe_all(load(SPECS / "filling.yaml"), "pi")]


def capabilities_of(envs: list[dict], item: str) -> dict:
    """The capability container ``item``/name of a component's AAS: its Capability Description holds
    one set, named after the component."""
    return {"value": [s for env in envs for s in children(submodel(env, "CapabilityDescription")) if s["idShort"] == item]}


def test_each_component_has_the_capabilities_its_primitives_realize_in_its_own_aas(filling):
    module = filling[0]
    assert [s["idShort"] for s in children(submodel(module, "CapabilityDescription"))] == ["OfferedCapabilities", "ModuleControl"]
    sets = {env["assetAdministrationShells"][0]["idShort"]: {s["idShort"]: [c["idShort"] for c in children(s)]
                                                             for s in children(submodel(env, "CapabilityDescription"))}
            for env in filling[1:]}
    assert sets == {"FillingLinearAxis": {"LinearAxis": ["Referencing", "Positioning"]},
                    "FillingPump": {"Pump": ["Dosing"]}, "FillingScale": {"Scale": ["Taring", "Weighing"]}}
    description = capabilities_of(filling, "Pump")
    dosing = at(description, "Pump", "Dosing")
    capability = at(dosing, "Capability")
    assert {q["type"]: q["value"] for q in capability["qualifiers"]} == {"CapabilityRoleQualifier/NotAssigned": "true"}
    assert capability["supplementalSemanticIds"][0]["keys"][0]["value"] == f"{BASE}/semantics/Dosing"
    # Realized by the pump's primitive, in the pump's AAS.
    (realized,) = [r for r in children(at(dosing, "CapabilityRelations")) if r["idShort"] == "RealizedBy"]
    skill = resolve(filling, realized["second"])
    assert skill["idShort"] == "Dispensing" and realized["second"]["keys"][0]["value"].endswith("FillingPump/submodels/Skills")


def test_an_offered_capability_is_composed_of_what_its_skills_steps_realize(filling):
    """Filling, realized by Filling: its steps tare the scale, home and move the axis, dose and weigh; each a
    capability of a component, in that component's AAS (IDTA 02020 CapabilityComposedOf)."""
    offered = at(submodel(filling[0], "CapabilityDescription"), "OfferedCapabilities", "Filling")
    (composition,) = children(at(offered, "CapabilityRelations", "ComposedOfSet"))
    assert composition["idShort"] == "Filling"
    parts = {r["idShort"]: resolve(filling, r["second"]) for r in children(composition)}
    assert sorted(parts) == ["LinearAxisPositioning", "LinearAxisReferencing", "PumpDosing", "ScaleTaring", "ScaleWeighing"]
    assert all(found is not None and found["modelType"] == "Capability" for found in parts.values())
    (relation,) = [r for r in children(composition) if r["idShort"] == "PumpDosing"]
    assert relation["second"]["keys"][0]["value"].endswith("FillingPump/submodels/CapabilityDescription")
    assert resolve(filling, relation["first"]) is at(offered, "Capability")


def test_offers_derived_anew_are_composed_as_built(filling):
    """After the skill editor saved the skills, the offers are derived from the AASs alone
    (``modreg.offer.capabilities``): the same composition, read from the components' descriptions."""
    module = {**filling[0], "submodels": [s for s in filling[0]["submodels"] if s["idShort"] != "CapabilityDescription"]}
    derived = derive_anew(module, filling[1:])
    composition = at(submodel(derived, "CapabilityDescription"), "OfferedCapabilities", "Filling", "CapabilityRelations", "ComposedOfSet",
                     "Filling")
    built = at(submodel(filling[0], "CapabilityDescription"), "OfferedCapabilities", "Filling", "CapabilityRelations", "ComposedOfSet",
               "Filling")
    assert [(r["idShort"], r["second"]) for r in children(composition)] == [(r["idShort"], r["second"]) for r in children(built)]


def test_a_capability_says_what_it_needs_does_and_keeps(filling):
    """The vocabulary's (Dosing adds to the content, the vial is no longer weighed) and the module's (the needle in the vial, below
    its rim, and how deep it is in the liquid; and still), as conditions and effects: no state is a property of the capability."""
    dosing = at(capabilities_of(filling, "Pump"), "Pump", "Dosing")
    assert terms(filling, "Pump", "Dosing") == [
        ("during", "OutletImmersion", "assign", "LinearAxisPosition - NestPosition + InnerBottomHeight + 1000 * ContentVolume / "
                                                "(pi * InnerDiameter * InnerDiameter / 4)"),
        ("end", "ContentVolume", "increase", "Volume"), ("end", "Weighed", "assign", "false"),
        ("invariant", "Position", "geq", "NestPosition - RimHeight + InsertDepth"),
        ("pre", "Position", "geq", "FillPosition")]
    assert at(dosing, "PropertySet", "FillPosition", "Value")["value"] == "40.0"
    # The container's geometry is the product's: a state of it is no property of the capability, so no property here has no value.
    assert at(dosing, "PropertySet", "InnerDiameter") is None and at(dosing, "PropertySet", "ContentVolume") is None
    assert at(dosing, "CapabilityRelations", "ConstraintSet") is None                          # nothing there is for matching
    positioning = at(capabilities_of(filling, "LinearAxis"), "LinearAxis", "Positioning")
    assert at(positioning, "PropertySet", "Speed", "Value")["value"] == "12.5"           # the axis's, its rate
    volume = at(dosing, "PropertySet", "Volume", "Value")
    assert (volume["modelType"], volume["min"], volume["max"]) == ("Range", "0.5", "10.0")
    assert volume["supplementalSemanticIds"][0]["keys"][0]["value"] == f"{BASE}/semantics/Volume"   # a dose
    assert terms(filling, "Scale", "Weighing") == [
        ("end", "Weighed", "assign", "true"), ("end", "Weight", "measured", ""), ("invariant", "Position", "unchanged", ""),
        ("pre", "Position", "eq", "0.0"), ("pre", "Tared", "eq", "true")]
    offered = at(submodel(filling[0], "CapabilityDescription"), "OfferedCapabilities", "Filling")
    # What its type says (aas-model's FillingModule): an open container, without what the step puts in, on a shuttle that stands still at the
    # Fill point, and enough liquid left. It ends with that in it, with what
    # the SkillInvocation sends Filling's Volume (the required FillVolume), what Weigh measured (FillWeight, Weighed) and whether that is in
    # the required tolerance (FillResult, which classifies FillWeight). The weight corrects how much liquid is left.
    assert terms(filling, "OfferedCapabilities", "Filling") == [
        ("end", "ContentVolume", "assign", "Volume"), ("end", "FillWeight", "assign", "FillWeight"), ("end", "Incorporated", "add", "What the step puts in"),
        ("end", "MaterialAmount", "decrease", "Weight / Density - Volume"), ("end", "Weighed", "assign", "true"),
        ("end InTolerance", "FillResult", "assign", "InTolerance"), ("end InTolerance", "FillWeight", "in", "Required FillWeight"),
        ("end OutOfTolerance", "FillResult", "assign", "OutOfTolerance"), ("end OutOfTolerance", "FillWeight", "notin", "Required FillWeight"),
        ("invariant", "HeldBy", "eq", "Shuttle holding it"), ("invariant", "Landed", "eq", "true"), ("invariant", "Location", "eq", "Coordinates"),
        ("invariant", "OccupiedBy", "eq", "Task served"), ("pre", "Closed", "eq", "false"),
        ("pre", "Incorporated", "notin", "What the step puts in"), ("pre", "MaterialAmount", "geq", "Required fill volume")]
    assert at(offered, "CapabilityRelations", "ConstraintSet") is None
    (classified,) = [t for t in read(merged(filling)).capability("CapabilityDescription/OfferedCapabilities/Filling").end
                     if isinstance(t, execution.OneOf)]
    assert classified.expected.id == "InTolerance"                                             # D77 (3): what normally happens


def test_a_state_of_a_component_is_the_property_of_its_subject_whichever_capability_names_it(filling):
    """The axis's position is one state, whichever capability names it: the property Position of the axis's AAS, declared there and
    observed from the module's data point (the scale's weight the same)."""
    reading = read(merged(filling))
    axis = next(a["id"] for env in filling for a in env["assetAdministrationShells"] if a["idShort"] == "FillingLinearAxis")
    for item, name in (("LinearAxis", "Positioning"), ("LinearAxis", "Referencing"), ("Pump", "Dosing"), ("Scale", "Weighing")):
        capability = reading.capability(f"CapabilityDescription/{item}/{name}")
        about = {capability.subjects[t.subject.index].target for phase in ("pre", "invariant", "end") for t in getattr(capability, phase)
                 if t.property.endswith("/Position")}
        assert about == {axis}, (item, name)
    kinds = {(k.aas, k.property.rsplit("/", 1)[-1]): k.kind for k in reading.knowledge}
    assert kinds[(axis, "Position")] == "observed" and kinds[(axis, "Referenced")] == "observed"
    scale = next(a["id"] for env in filling for a in env["assetAdministrationShells"] if a["idShort"] == "FillingScale")
    assert kinds[(scale, "Weight")] == "observed" and kinds[(scale, "Tared")] == "asserted"      # only effects change it


def test_a_condition_on_a_state_no_item_publishes_or_changes_is_refused():
    data = read_spec(SPECS / "filling.yaml")
    data["skills"]["Dispensing"]["capability"]["precondition"] = {"Pump.Tared": "= true"}
    with pytest.raises(ValueError, match="Pump publishes no Tared"):
        profiles.describe(ModuleSpec.model_validate(data), "pi")
    # A state only a skill changes will do: the scale is tared, though nothing publishes it.
    data["skills"]["Dispensing"]["capability"]["precondition"] = {"Scale.Tared": "= true"}
    envs = [model.build(p) for p in profiles.describe_all(ModuleSpec.model_validate(data), "pi")]
    dosing = read(merged(envs)).capability("CapabilityDescription/Pump/Dosing")
    [tared] = [t for t in dosing.pre if t.property.endswith("/Tared")]
    scale = next(a["id"] for env in envs for a in env["assetAdministrationShells"] if a["idShort"] == "FillingScale")
    assert dosing.subjects[tared.subject.index].target == scale
    spec = load(SPECS / "filling.yaml")
    assert (state_point(spec, "LinearAxis", "Referenced"), state_point(spec, "Scale", "Weight"), state_point(spec, "Pump", "Volume")) == (
        "LinearAxis_Homed", "Scale_Weight", None)
