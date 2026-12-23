"""A capability's properties linked to the inputs of its skill (02020's PropertyRealizedBy and the lab's PropertyCalculatedBy;
section 9.1 of aas-model's ``docs/execution-model.md``, D74), on the filling module's Filling: they say what its Call's Inputs say,
so that nothing changes where the Inputs are left out."""
from __future__ import annotations

import copy

from test_modplan_resolve import VIAL, filling, line, shuttle

from modplan.execution import SubjectRef, kinds, planned, read
from modreg.execution import validate

RELATION = "https://admin-shell.io/idta/CapabilityDescription/PropertyRealizedBy/1/0"


def container(envs: list[dict]) -> dict:
    """Filling's capability container in the line's AASs."""
    module = next(e for e in envs if e["assetAdministrationShells"][0]["idShort"] == "FillingModule")
    description = next(s for s in module["submodels"] if s["idShort"] == "CapabilityDescription")
    return child(child({"value": description["submodelElements"]}, "OfferedCapabilities"), "Filling")


def child(element: dict, *names: str) -> dict:
    for name in names:
        element = next(e for e in element["value"] if e["idShort"] == name)
    return element


def without_inputs(envs: list[dict]) -> list[dict]:
    """The line with Filling's Call holding no Inputs."""
    bare = copy.deepcopy(envs)
    call = child(container(bare), "CapabilityRelations", "Call")
    call["value"] = [e for e in call["value"] if e["idShort"] != "Inputs"]
    return bare


def sent(inputs) -> dict:
    return {i.target: (i.variable, i.uuid, i.operand.to_canonical()) for i in inputs}


def merged(envs: list[dict]) -> dict:
    return {k: [x for e in envs for x in e.get(k, [])] for k in ("assetAdministrationShells", "submodels", "conceptDescriptions")}


def findings(envs: list[dict]) -> list[tuple[str, str]]:
    return [(f.code, f.path) for f in validate(merged(envs)) if f.path.startswith("CapabilityDescription/OfferedCapabilities/Filling")]


def test_the_links_give_every_input_the_operand_the_call_gives_it():
    capability = filling(line())
    assert set(sent(capability.links)) == {"Skills/Filling/Start/Start/Volume", "Skills/Filling/Start/Start/InsertPosition"}
    assert sent(capability.links) == sent(capability.call.inputs)
    assert len(capability.call.inputs) == 2                     # an input the Call states is not sent twice


def test_without_the_calls_inputs_the_links_give_the_same_call_and_plan():
    envs = line()
    stated, linked = filling(envs), filling(without_inputs(envs))
    assert sent(linked.call.inputs) == sent(stated.call.inputs)
    assert linked.call.error_code == stated.call.error_code
    assert kinds(linked) == kinds(stated) == {"Volume": "determined", "InsertPosition": "determined"}
    bound = {1: VIAL, 4: shuttle(envs)["assetAdministrationShells"][0]["id"]}
    assert planned(linked, envs, bound) == planned(stated, envs, bound) == {"InsertPosition": 40.0}
    assert findings(without_inputs(envs)) == findings(envs)


def test_a_link_that_gives_another_operand_than_the_call_is_found():
    envs = line()
    text = child(container(envs), "SkillParameters", "InsertPosition", "PropertyCalculatedBy", "Text")
    text["value"] = text["value"].replace("+", "-")
    assert ("call.link", "CapabilityDescription/OfferedCapabilities/Filling/SkillParameters/InsertPosition/PropertyRealizedBy"
            ) in findings(envs)


def test_a_range_no_product_states_a_requirement_of_is_free():
    """FillVolume without its requirement subject: the planner chooses within the Range."""
    envs = without_inputs(line())
    subjects = child(container(envs), "CapabilityRelations", "Subjects")
    subjects["value"][2].pop("supplementalSemanticIds")
    capability = filling(envs)
    volume = next(i for i in capability.call.inputs if i.variable == "Volume")
    assert not isinstance(volume.operand, SubjectRef) and kinds(capability)["Volume"] == "free"


def test_only_filling_is_linked_so_far():
    assert [c.path.rpartition("/")[2] for c in read(merged(line())).capabilities if c.links] == ["Filling"]
