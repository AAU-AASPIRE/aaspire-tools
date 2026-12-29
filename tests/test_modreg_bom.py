"""modreg.bom: the bills of materials (IDTA 02011-1-1) of modules, robots and the parts without skills."""
import copy
import json
from pathlib import Path
import struct

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from modgen import SPECS, load                                              # noqa: E402
from modreg import aasx, bom, model, planar, profile as profiles, pymodules  # noqa: E402
from modreg.ontology import Blueprint, check                                # noqa: E402
from modsync.aasjson import HARDWARE, parts, submodel                       # noqa: E402
from modsync.described import described                                     # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CAD = ROOT / "aaspire-internal" / "cad" / "aas"
ARSO = ROOT / "ontologies" / "ARSO"


def names(envs):
    return [env["assetAdministrationShells"][0]["idShort"] for env in envs]


def of(envs, name):
    return envs[names(envs).index(name)]


def nodes(env):
    return {n["idShort"]: n for n in bom.nodes_of(bom.entry_of(bom.structures(env)[0]))}


@pytest.fixture(scope="module")
def given():
    """The module's AAS and its components', as its spec has them."""
    return [model.build(profile) for profile in profiles.describe_all(load(SPECS / "filling.yaml"), "pi")]


@pytest.fixture(scope="module")
def filling(given):
    return bom.complete(given)


def test_a_module_names_what_it_is_made_of_and_each_part_has_an_aas(given, filling):
    module = nodes(of(filling, "FillingModule"))
    assert {"LinearAxis", "ElectricalBox", "EnclosureTop", "ProcessingHead"} <= set(module)
    assert {"PowerSupply12V", "PowerSupply5V", "RaspberryPi", "DinRail"} <= set(nodes(of(filling, "FillingElectricalBox")))
    assert {"Stage", "StepperMotor", "LimitSwitch"} <= set(nodes(of(filling, "FillingLinearAxis")))
    there = {env["assetAdministrationShells"][0]["assetInformation"]["globalAssetId"] for env in filling}
    for env in filling:
        if bom.archetype_of(bom.structures(env)[0]) == "OneDown":
            assert all(n["globalAssetId"] in there for n in nodes(env).values() if n["entityType"] == "SelfManagedEntity")
    assert "globalAssetId" not in module["Tube"] and module["Tube"]["entityType"] == "CoManagedEntity"
    assert names(filling)[0] == names(given)[0] and set(names(given)) < set(names(filling))


def test_they_follow_the_template(filling):
    assert bom.problems(filling) == []
    for env in filling:
        [structure] = bom.structures(env)                                   # ARSO: a resource holds one
        kinds = {r["semanticId"]["keys"][0]["value"].split("/")[-3] for r in bom.entry_of(structure)["statements"] if r["modelType"] == "RelationshipElement"}
        assert kinds == ({"IsPartOf"} if bom.archetype_of(structure) == "OneUp" else {"HasPart"})
    rail = nodes(of(filling, "FillingElectricalBox"))["DinRail"]
    count = next(e for e in rail["statements"] if e["idShort"] == "BulkCount")
    assert (count["valueType"], count["value"]) == ("xs:unsignedLong", "2")
    assert of(filling, "DinRail")["assetAdministrationShells"][0]["assetInformation"]["assetKind"] == "Type"


def test_what_is_wrong_is_found(filling):
    def spoiled(change):
        envs = copy.deepcopy(filling)
        change(bom.structures(of(envs, "FillingElectricalBox"))[0])
        return bom.problems(envs)
    entry = lambda s: bom.entry_of(s)["statements"]                         # noqa: E731
    assert spoiled(lambda s: entry(s).remove(next(e for e in entry(s) if e["idShort"] == "HasPart_Door")))
    assert spoiled(lambda s: entry(s)[0].pop("globalAssetId"))
    assert spoiled(lambda s: s["submodelElements"][1].update(value="OneUp"))
    assert spoiled(lambda s: s.pop("administration"))


def test_complete_again_changes_nothing_and_leaves_what_it_is_given(given, filling):
    before = json.dumps(given)
    assert bom.complete(filling) == filling and bom.complete(given) == filling
    assert json.dumps(given) == before


def test_the_program_and_the_planner_see_only_what_has_skills(given, filling):
    module, whole = given[0], of(filling, "FillingModule")
    assert [n["idShort"] for n in parts(submodel(whole, "HierarchicalStructures"))] == [n["idShort"] for n in parts(submodel(module, "HierarchicalStructures"))]
    assert described(whole, given[1:]).model_dump() == described(module, given[1:]).model_dump()


def test_the_planner_does_not_read_the_parts_without_skills(filling):
    from modorder.planning import line_environments
    from modreg.service import b64

    class Server:
        def listing(self, kind):
            return [env["assetAdministrationShells"][0] for env in filling]

        def get(self, path):
            return next(s for env in filling for s in env["submodels"] if path == f"submodels/{b64(s['id'])}")
    assert names(line_environments(Server())) == ["FillingModule", "FillingLinearAxis", "FillingPump", "FillingScale"]


@pytest.mark.skipif(not ARSO.is_dir(), reason="the ontologies are not beside this repository")
@pytest.mark.parametrize("spec", [*sorted(SPECS.glob("*.yaml")), *sorted((SPECS / "python").glob("*.yaml"))], ids=lambda p: p.stem)
def test_every_module_is_complete_and_holds_against_the_ontology(spec):
    module = load(spec)
    target = next((t for t in ("pi", "lab") if t in module.targets), next(iter(module.targets)))
    by = pymodules if spec.parent.name == "python" else profiles
    envs = [model.build(profile) for profile in by.describe_all(module, target)]
    done, blueprint = bom.complete(envs), Blueprint(ARSO)
    assert bom.problems(done) == [] and bom.complete(done) == done
    for env in done:
        if bom.HARDWARE in env["assetAdministrationShells"][0]["assetInformation"]["assetType"]:
            assert check(env, blueprint).errors == []


def test_the_table_and_its_shuttles():
    done = bom.complete([model.build(found) for found in planar.describe_all(planar.Table(columns=3, rows=4, shuttles=(1, 2)))])
    assert bom.problems(done) == []
    assert {"PlanarShuttle1", "PlanarShuttle2", "Frame", "PlanarMotorController"} <= set(nodes(of(done, "PlanarTable")))
    assert set(nodes(of(done, "PlanarShuttle2"))) == {"Xbot", "Pedestal", "VialHolder"}      # its mover, as the controller names it


def test_the_line_names_all_its_modules():
    from aas_model.resource_instances.systems.aau_filling_line import aau_filling_line
    line = aau_filling_line()
    model.inject_ids(line)
    [done] = bom.complete([model.environment(line)])                                        # the modules' AASs come with them, not here
    assert bom.problems([done]) == [] and bom.complete([done]) == [done]
    second = nodes(done)["Stoppering2Module"]
    assert {"StopperingModule", "PlanarTable"} < set(nodes(done))
    assert bom.relations_of(second, "SameAs")[0]["second"]["keys"][0]["value"].endswith("/Stoppering2Module/submodels/HierarchicalStructures")
    assert second in parts(bom.structures(done)[0])                                         # equipment, as the other modules


def test_every_kind_is_used_and_every_kind_named_is_there():
    said = bom.known()
    named = {p if isinstance(p, str) else p.get("kind") for found in [*said["made_of"].values(), *(k.get("parts") or {} for k in said["kinds"].values())] for p in found.values()} - {None}
    assert named == set(said["kinds"])


@pytest.mark.skipif(not (CAD / "models.json").is_file(), reason="the lab's CAD is in a private repository")
def test_every_kind_has_its_picture_and_the_views_name_their_parts():
    said, things = bom.known(), json.loads((CAD / "models.json").read_text(encoding="utf-8"))
    for name, kind in said["kinds"].items():
        assert "thing" not in kind or kind["thing"] is None or kind["thing"] in things, name

    def held(thing):
        data = (CAD / "files" / f"{thing}.glb").read_bytes()
        length, = struct.unpack("<I", data[12:16])
        return {n["extras"]["part"] for n in json.loads(data[20:20 + length])["nodes"] if "part" in n.get("extras", {})}
    assert set(said["kinds"]["ElectricalBox"]["parts"]) <= held("electrical-box")
    for module in ("filling", "stoppering", "capping", "inspection"):          # its insides are in it, not only its shell
        shown = {n for n, p in said["made_of"][module].items() if (kind := p if isinstance(p, str) else p.get("kind")) and said["kinds"][kind].get("thing")}
        assert shown <= held(module), module


def test_a_package_holds_the_module_with_all_its_parts(filling):
    package = aasx.read(aasx.packed(filling, "Filling"))
    assert sorted(names(package.shells())) == sorted(names(filling)) and bom.problems(package.shells()) == []
    assert all(HARDWARE not in s["id"] for s in package.env["assetAdministrationShells"])
