"""The AASs' pictures and 3D models: which an AAS gets, what the submodel says, how they are sent, and that they stay."""
import json

import pytest

pytest.importorskip("aas_model")

from cad_folder import PNG, make                                            # noqa: E402
from modreg import cad                                                      # noqa: E402
from modreg.pictures import COMPONENTS, FOLDER, NAMES, PRODUCTS, drawing_of, send_pictures, thing_of   # noqa: E402
from modreg.service import AasServer, files                                 # noqa: E402
from test_modreg_service import aas_server                                  # noqa: E402, F401  (the fixture)

LAB = "https://smartproductionlab.aau.dk/"


def shell(name, kind="Resource/Module", **more):
    info = {"assetType": LAB + kind if "/" in kind or kind == "Product" else kind, **more.pop("info", {})}
    return {"id": f"urn:{name}", "idShort": name, "modelType": "AssetAdministrationShell", "assetInformation": info, **more}


def env(*shells):
    return {"assetAdministrationShells": list(shells), "submodels": []}


@pytest.fixture
def at_hand(tmp_path, monkeypatch):
    monkeypatch.setenv("AASPIRE_CAD", str(make(tmp_path / "cad")))


@pytest.mark.parametrize("name, kind, thing", [
    ("FillingModule", "Resource/Module/FillingModule", "filling"),
    ("FillingModuleAAS", "Resource/Module", "filling"),
    ("Stoppering2ModuleAAS", "Resource/Module", "stoppering"),
    ("UnloadingModule", "Resource/Module/UnloadingModule", "unloading"),
    ("PlanarTable", "Resource/System/PlanarTable", "table"),
    ("PlanarShuttle1", "Resource/Component/Shuttle/PlanarShuttle", "shuttle"),
    ("PlanarShuttle1AAS", "Resource/Module", "shuttle"),
    ("AAUFillingLine", "Resource/System/FillingLine", "line"),
    ("FillingModuleType", "Resource/Module/FillingModule", "filling"),
    ("FillingLinearAxis", "Resource/Component/LinearAxis", "axis"),
    ("UnloadingRobot", "Resource/Component/Robot", "robot"),
    ("LoadingGripper", "Resource/Component/Gripper", "gripper"),
    ("InputNest", "Resource/Nest", "nest"),
    ("PrefilledSyringe1mL", "Product/LiquidProduct", "syringe"),
    ("Vial2mLOnFillingLine", "Process", "process"),
    ("Cartridge3mLOnFillingLine", "Process", "process-cartridge"),
    ("Order_18f98227", "ProductionOrder", "batch"),
    ("Vial2mLBatch0001", "Batch/", None), ("Vial2mLOrder", "Resource/x/Order", "batch"),
    ("StrangeThing", "Resource/Component/Wrench", None),
    ("Orchestrator", "Resource/Software/Orchestrator", None),
    ("Product_0aba19af", "Product", None)])
def test_what_a_shell_describes(name, kind, thing):
    if name == "Vial2mLBatch0001":
        kind, thing = "Resource/../Batch", "batch"
    assert thing_of(shell(name, kind)) == thing


def test_an_empty_vial_looks_as_itself_and_a_product_of_it_as_the_filled_one():
    assert [thing_of(shell(name, "Part/Container/Vial")) for name in ("Vial19x65", "Vial19x65LotA", "Vial12x32")] == [
        "vial-19x65", "vial-19x65", "vial-12x32"]
    assert drawing_of(shell("Vial12x32", "Part/Container/Vial")).name == "vial.svg"          # without the CAD at hand


def test_a_unit_looks_as_its_product_type():
    made = {"type": "ModelReference", "keys": [{"type": "AssetAdministrationShell", "value": LAB + "aas/Vial2mL"}]}
    assert thing_of(shell("Unit_17", "Product/VialProduct", derivedFrom=made)) == "vial"


def test_the_drawings_are_there():
    for name in {thing for _, thing in [*NAMES, *PRODUCTS]} | {"process", "batch"} | (set(COMPONENTS.values()) - {"piston", "robot", "gripper", "nest", "reject-box"}):
        assert (FOLDER / f"{name.split('-')[0]}.svg").read_text(encoding="utf-8").lstrip().startswith("<svg"), name
    assert drawing_of(shell("UnloadingRobot", "Resource/Component/Robot")).name == "unloading.svg"
    assert drawing_of(shell("Cartridge3mLOnFillingLine", "Process")).name == "process.svg"
    assert drawing_of(shell("LoadingGripper", "Resource/Component/Gripper")) is None


def test_an_aas_is_dressed_with_its_picture_and_its_models(at_hand):
    given = env(shell("FillingModule", "Resource/Module/FillingModule"))
    before = json.dumps(given)
    dressed, found = cad.dress(given)
    assert json.dumps(given) == before
    (module,), (submodel,) = dressed["assetAdministrationShells"], dressed["submodels"]
    assert module["assetInformation"]["defaultThumbnail"] == {"path": "/aasx/files/filling.png", "contentType": "image/png"}
    assert module["submodels"][-1]["keys"] == [{"type": "Submodel", "value": "urn:FillingModule/submodels/Models3D"}]
    assert submodel["semanticId"]["keys"][0]["value"] == "https://admin-shell.io/idta/Models3D/1/0"
    assert cad.models_in(submodel) == ["/aasx/files/filling.glb", "/aasx/files/filling.step"]     # the first one to look at
    named = {element["value"] for _, element in files(submodel["submodelElements"])}
    assert named == set(found) == {"/aasx/files/filling.png", "/aasx/files/filling.glb", "/aasx/files/filling.step"}
    assert found["/aasx/files/filling.png"].startswith(PNG)


def test_a_thing_without_cad_and_one_unit_of_a_product_get_a_picture_only(at_hand):
    pump, unit = shell("FillingPump", "Resource/Component/FillingPump"), shell("Vial2mL_7", "Product", info={"assetKind": "Instance"})
    for given, picture in ((pump, "pump.png"), (unit, "vial.png")):
        dressed, found = cad.dress(env(given))
        assert dressed["submodels"] == [] and list(found) == [f"/aasx/files/{picture}"]
    dressed, found = cad.dress(env(shell("Wrench", "Resource/Component/Wrench")))
    assert found == {} and "defaultThumbnail" not in dressed["assetAdministrationShells"][0]["assetInformation"]


def test_without_the_cad_an_aas_gets_its_drawing(monkeypatch):
    monkeypatch.setenv("AASPIRE_CAD", "nowhere")
    dressed, found = cad.dress(env(shell("FillingModule")))
    assert list(found) == ["/aasx/files/filling.svg"] and dressed["submodels"] == []


def test_the_server_has_each_file_once(at_hand, aas_server):              # noqa: F811
    server = AasServer(aas_server.url)
    dressed = cad.dress(env(shell("FillingModule")))
    first = server.publish(*dressed)
    assert [line.split()[0] for line in first] == ["POST"] + ["ATTACH"] * 4 + ["POST", "THUMBNAIL"]
    assert server.publish(*dressed) == ["PUT shells urn:FillingModule"]        # the files are not sent again
    held = server.get("shells/dXJuOkZpbGxpbmdNb2R1bGU")
    assert held["assetInformation"]["defaultThumbnail"]["path"] == "stored-1.png"
    (cad.folder() / "files" / "filling.glb").write_bytes(b"glTF, another one")
    again = server.publish(*cad.dress(env(shell("FillingModule"))))
    assert [line.split()[0] for line in again] == ["PUT"] + ["ATTACH"] * 4 + ["PUT"]


def test_an_aas_published_again_without_them_keeps_its_picture_and_models(at_hand, aas_server):       # noqa: F811
    server = AasServer(aas_server.url)
    server.publish(*cad.dress(env(shell("FillingModule"))))
    server.publish(env(shell("FillingModule")))                             # by a computer without the CAD
    held, = server.listing("shells")
    assert held["assetInformation"]["defaultThumbnail"] and held["submodels"][0]["keys"][0]["value"].endswith("/Models3D")


def test_a_drawing_does_not_replace_a_picture(at_hand, aas_server, monkeypatch):       # noqa: F811
    server = AasServer(aas_server.url)
    server.publish(*cad.dress(env(shell("FillingModule"))))
    monkeypatch.setenv("AASPIRE_CAD", "nowhere")
    server.publish(*cad.dress(env(shell("FillingModule"))))
    assert aas_server.thumbnails["urn:FillingModule"].startswith(PNG)


def test_a_file_too_large_for_the_server_is_said_and_the_rest_published(at_hand, aas_server, capsys):       # noqa: F811
    aas_server.largest = 2000
    done = AasServer(aas_server.url).publish(*cad.dress(env(shell("FillingModule"))))
    assert sum(line.startswith("TOO LARGE") for line in done) == 1 and done[-1].startswith("THUMBNAIL")
    assert "filling.step" in capsys.readouterr().err
    aas_server.largest = None                                               # sent as soon as the server takes it
    assert any("ATTACH" in line for line in AasServer(aas_server.url).publish(*cad.dress(env(shell("FillingModule")))))


def test_the_aass_a_server_has_are_given_what_they_lack(at_hand, aas_server):       # noqa: F811
    server = AasServer(aas_server.url)
    server.publish(env(shell("FillingModule"), shell("FillingPump", "Resource/Component/FillingPump"), shell("Orchestrator", "Resource/Software/x")))
    said = ["FillingModule: filling.png, filling.glb, filling.step", "FillingPump: pump.png"]
    assert send_pictures(server, only_say=True) == said and not aas_server.thumbnails
    assert send_pictures(server) == said and len(aas_server.thumbnails) == 2
    assert send_pictures(server) == [] and send_pictures(server, again=True) == []        # it has them all
