"""modreg's conformance check (D39): an AAS against the Type AAS it is derived from, before the execution model's."""
import copy
import json

from basyx.aas.adapter.json import json_serialization

from aas_model import build_from_model
from aas_model.resource_instances import RESOURCE_FACTORIES
from aas_model.types import type_id

from modreg.conformance import check, type_environment


def environment(name: str) -> dict:
    return json.loads(json_serialization.object_store_to_json(build_from_model(RESOURCE_FACTORIES[name]())))


def test_an_aas_that_conforms_to_its_type_has_no_findings():
    assert check(environment("stopperingStation")) == []
    assert check(environment("planarShuttle1")) == []


def test_a_mandatory_element_it_lacks_is_an_error_at_its_path():
    env = environment("stopperingStation")
    variables = next(s for s in env["submodels"] if s["idShort"] == "Variables")
    variables["submodelElements"] = [e for e in variables["submodelElements"] if e["idShort"] != "Knowledge"]
    found = [str(f) for f in check(env)]
    assert "error: StopperingStationAAS/Variables/Knowledge/OccupiedBy: conformance: missing, mandatory in " \
           "StopperingStationType" in found
    assert all(f.startswith("error: ") for f in found)


def test_derived_from_no_known_type_is_a_warning_and_from_nothing_says_nothing():
    env = environment("stopperingStation")
    old = copy.deepcopy(env)
    old["assetAdministrationShells"][0]["derivedFrom"]["keys"][0]["value"] = "https://smartproductionlab.aau.dk/aas/templates/resource"
    [finding] = check(old)
    assert finding.severity == "warning" and "conformance.type" in finding.message
    del env["assetAdministrationShells"][0]["derivedFrom"]
    assert check(env) == []


def test_a_type_passed_by_the_caller_is_used():
    env = environment("stopperingStation")
    module = type_environment(type_id("Module"))
    env["assetAdministrationShells"][0]["derivedFrom"]["keys"][0]["value"] = "urn:registry:module-type"
    assert check(env, {"urn:registry:module-type": module}) == []


def test_a_module_is_derived_from_the_station_type_its_spec_names_and_conforms_to_it():
    """Each module's spec names its station's type (aas.derived_from): the AAS is derived from it, of its class."""
    from aas_model.types import TYPES
    from modgen import SPECS, load
    from modreg import model, profile as profiles

    for name, kind in (("filling.yaml", "FillingStation"), ("capping.yaml", "CappingStation"),
                       ("stoppering.yaml", "StopperingStation")):
        spec = load(SPECS / name)
        env = model.build(profiles.describe(spec, next(iter(spec.targets))))
        shell = env["assetAdministrationShells"][0]
        assert shell["derivedFrom"]["keys"][0]["value"] == type_id(kind)
        assert shell["assetInformation"]["assetType"] == TYPES[kind].kind
        assert [str(f) for f in check(env)] == []
