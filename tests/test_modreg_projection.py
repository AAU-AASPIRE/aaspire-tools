"""modreg.projection: the AASs of a module as RDF, with the individuals and relations they describe.

Needs the ``registration`` extra (aas-model, rdflib); skipped without it.
"""
import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from rdflib import Namespace, RDF, URIRef                                   # noqa: E402

from modgen import SPECS, load                                              # noqa: E402
from modreg import model, profile as profiles                               # noqa: E402
from modreg.projection import CSS, PA, PPRL, project                        # noqa: E402

BASE = "https://smartproductionlab.aau.dk"
LAB = Namespace(f"{BASE}/semantics/")
SKILLS = Namespace(f"{BASE}/skills/")
ARSO = Namespace("https://w3id.org/2025/arso#")


@pytest.fixture(scope="module")
def filling():
    spec = load(SPECS / "filling.yaml")
    return project([model.build(p) for p in profiles.describe_all(spec, "pi")])


def skill(aas: str, name: str) -> URIRef:
    """The individual the element of a skill describes."""
    return URIRef(f"{BASE}/aas/{aas}/submodels/Skills/{name}#it")


def parameter(aas: str, name: str, p: str) -> URIRef:
    return URIRef(f"{BASE}/aas/{aas}/submodels/Skills/{name}/Start/Start/{p}#it")


def test_elements_are_named_as_references_address_them_and_typed_by_the_structure(filling):
    element = URIRef(f"{BASE}/aas/FillingModule/submodels/Skills/Filling")
    assert (element, PA.idShort, None) in filling and (element, PA.semanticId, URIRef(f"{BASE}/skill")) in filling
    assert (element, PPRL.describes, skill("FillingModule", "Filling")) in filling
    assert any(str(t).startswith(str(ARSO)) for t in filling.objects(element, RDF.type))
    # A step's reference resolves to the element of the skill it runs, in the component's AAS.
    runs = URIRef(f"{BASE}/aas/FillingModule/submodels/Skills/Filling/Start/Steps/Step_0002/Skill")
    assert filling.value(runs, PA.refersTo) == URIRef(f"{BASE}/aas/FillingPump/submodels/Skills/Dispensing")


def test_skills_are_of_their_kind_and_type_and_use_the_skills_of_their_steps(filling):
    dispensing, dispense = skill("FillingModule", "Filling"), skill("FillingPump", "Dispensing")
    assert {PPRL.CompositeSkill, CSS.Skill} <= set(filling.objects(dispensing, RDF.type))
    assert {PPRL.PrimitiveSkill, CSS.Skill, SKILLS.Dispensing} <= set(filling.objects(dispense, RDF.type))
    used = set(filling.objects(dispensing, PPRL.usesSkill))
    assert used == {skill("FillingScale", "Tare"), skill("FillingLinearAxis", "MoveAxis"), dispense, skill("FillingLinearAxis", "Home"),
                    skill("FillingScale", "Weigh")}
    # The skill type says which capability a step contributes.
    assert (SKILLS.Dispensing, LAB.contributes, LAB.Filling) in filling


def test_parameters_say_what_they_mean_and_where_their_value_comes_from(filling):
    volume, handed = parameter("FillingModule", "Filling", "Volume"), parameter("FillingPump", "Dispensing", "Volume")
    assert (skill("FillingModule", "Filling"), CSS.hasParameter, volume) in filling
    assert {CSS.SkillParameter, CSS.InputParameter} <= set(filling.objects(volume, RDF.type))
    assert filling.value(volume, PPRL.means) == filling.value(handed, PPRL.means) == LAB.FillVolume
    assert (handed, PPRL.handedFrom, volume) in filling
    # FlowRate is a constant of the step: handed nothing. Session and the answer are no parameters.
    assert not set(filling.objects(parameter("FillingPump", "Dispensing", "FlowRate"), PPRL.handedFrom))
    assert (parameter("FillingModule", "Filling", "Session"), RDF.type, CSS.SkillParameter) not in filling
    assert (parameter("FillingModule", "Filling", "FillWeight"), RDF.type, CSS.OutputParameter) in filling


def test_offered_capabilities_are_specified_and_realized_and_provided(filling):
    capability = URIRef(f"{BASE}/aas/FillingModule/submodels/CapabilityDescription/OfferedCapabilities/Filling/Capability#it")
    assert {LAB.Filling, PPRL.OfferedCapability} <= set(filling.objects(capability, RDF.type))
    assert filling.value(capability, CSS.isRealizedBySkill) == skill("FillingModule", "Filling")
    kinds = {k for p in filling.objects(capability, CSS.isSpecifiedBy) for k in filling.objects(p, RDF.type)}
    assert {LAB.FillVolume, LAB.ContainerType, LAB.GraspDiameter, LAB.AbsoluteFillError} <= kinds
    module = URIRef(f"{BASE}/aas/FillingModule#it")
    assert (module, CSS.providesCapability, capability) in filling
    assert (module, CSS.providesSkill, skill("FillingModule", "Filling")) in filling
    assert (URIRef(f"{BASE}/aas/FillingPump#it"), CSS.providesSkill, skill("FillingPump", "Dispensing")) in filling


def test_a_skill_the_program_carries_out_is_not_only_described(filling):
    """Deployment Built (ARSO 0.10): the program carries Filling out; only Described marks a
    skill that is offered after a reconfiguration."""
    assert (skill("FillingModule", "Filling"), RDF.type, PPRL.DescribedSkill) not in filling
    assert not set(filling.subjects(RDF.type, PPRL.DescribedSkill))
