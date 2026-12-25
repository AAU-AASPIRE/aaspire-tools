"""What an inspection judged the product to be, from its module's Boolean answer (plan D79 (1), vocabulary 0.39): the Operation
answers the verdict's IRI beside it, and the capability's outcomes are told apart by it."""
import base64
import copy

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from aas_model.constants import LAB                                         # noqa: E402
from modgen import SPECS, load                                              # noqa: E402
from modplan.execution import read                                          # noqa: E402
from modplan.vocabulary import Vocabulary                                   # noqa: E402
from modreg import model, profile as profiles                               # noqa: E402
from modsync.described import described                                     # noqa: E402

RESULT = f"{LAB}InspectionResult"


def spec():
    """The planned inspection module, its one verdict the side camera's."""
    found = load(SPECS / "planned" / "inspection.yaml")
    composite = found.composites["Inspection"].model_copy(update={"results": {"Passed": "CaptureSide.Passed"}})
    return found.model_copy(update={"composites": {**found.composites, "Inspection": composite}})


@pytest.fixture(scope="module")
def environments():
    return [model.build(p) for p in profiles.describe_all(spec(), "pc")]


def elements(element, name):
    """Every element named ``name`` below ``element``."""
    for key in ("submodelElements", "value", "statements"):
        for child in element.get(key) if isinstance(element.get(key), list) else ():
            if isinstance(child, dict):
                if child.get("idShort") == name:
                    yield child
                yield from elements(child, name)


def submodel(env, name):
    return next(s for s in env["submodels"] if s["idShort"] == name)


def test_the_vocabulary_names_both_values_of_a_judgement():
    vocabulary = Vocabulary()
    assert vocabulary.judged("Inspection") == vocabulary.judged("Imaging") == {"InspectionResult": ("Passed", "Failed")}
    assert vocabulary.judged("Filling") == {}               # FillResult classifies a measured weight


def test_only_a_result_named_after_the_good_value_judges():
    assert profiles.judgements(spec(), "Inspection") == {"InspectionResult": ("Passed", "Passed", "Failed")}
    assert profiles.judgements(load(SPECS / "filling.yaml"), "Filling") == {}


def test_the_operation_answers_the_verdict_beside_the_boolean(environments):
    skill = next(elements(submodel(environments[0], "Skills"), "Inspection"))
    operation = next(e for e in elements(skill, "Start") if e.get("modelType") == "Operation")
    outputs = {v["value"]["idShort"]: v["value"] for v in operation["outputVariables"]}
    assert list(outputs) == ["Accepted", "ErrorID", "Passed", "InspectionResult"]
    assert outputs["InspectionResult"]["supplementalSemanticIds"][0]["keys"][0]["value"] == RESULT
    # The program does not know it: the mapping makes it of the answer, and the interface's action has no such output.
    transformations = elements(submodel(environments[0], "AssetInterfacesMappingConfiguration"), "ResponseTransformation")
    mapping = next(text for t in transformations if "InspectionResult" in (text := base64.b64decode(t["value"]).decode()))
    assert f'answer.InspectionResult = answer.Passed and "{LAB}Passed" or "{LAB}Failed"' in mapping
    assert "reply.SD_4" not in mapping
    assert not list(elements(submodel(environments[0], "AssetInterfacesDescription"), "InspectionResult"))


def test_the_outcomes_are_told_apart_by_the_verdict(environments):
    from modplan.execution.model import OneOf

    whole = {k: [x for env in environments for x in env.get(k) or []] for k in ("assetAdministrationShells", "submodels")}
    capability = next(c for c in read({**whole, "conceptDescriptions": []}).capabilities if c.path.endswith("OfferedCapabilities/Inspection"))
    one_of = next(e for e in capability.end if isinstance(e, OneOf))
    assert {o.meaning: o.expected for o in one_of.outcomes} == {f"{LAB}Passed": True, f"{LAB}Failed": False}
    assert all(o.condition for o in one_of.outcomes)


def test_the_program_read_back_has_no_such_result(environments):
    module, *components = copy.deepcopy(environments)
    assert described(module, components).composites["Inspection"].results == {"Passed": "CaptureSide.Passed"}
