"""modreg.aasx: a module's AASs in one AASX file and back, and registered from it."""
import io
import json
import zipfile

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from cad_folder import PNG, make                                            # noqa: E402
from modgen import SPECS, load                                              # noqa: E402
from modreg import aasx, bom, cad, model, profile as profiles                    # noqa: E402
from modreg.__main__ import main                                            # noqa: E402
from modreg.service import send                                             # noqa: E402
from test_modreg_service import aas_server, service                         # noqa: E402, F401  (the fixtures)


@pytest.fixture(scope="module", autouse=True)
def at_hand(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("AASPIRE_CAD", str(make(tmp_path_factory.mktemp("cad") / "aas")))
        yield


@pytest.fixture(scope="module")
def filling():
    return profiles.describe_all(load(SPECS / "filling.yaml"), "pi")


@pytest.fixture(scope="module")
def data(filling, at_hand):
    return aasx.of(filling, "Filling")


def test_a_file_holds_what_was_written(filling, data):
    package, files = aasx.read(data), {}
    want = {"assetAdministrationShells": [], "submodels": []}
    for whole in (found := bom.complete([model.build(profile) for profile in filling])):
        env, more = cad.dress(whole)
        files.update(more)
        for kind in want:
            want[kind] += env[kind]
    want, files = aasx._with_shipped(want, files)
    for shell in want["assetAdministrationShells"]:                         # a set: their order says nothing
        shell["submodels"].sort(key=lambda ref: ref["keys"][-1]["value"])
    by_id = lambda items: sorted(items, key=lambda item: item["id"])       # noqa: E731
    for kind in want:
        assert json.loads(json.dumps(by_id(package.env[kind]))) == json.loads(json.dumps(by_id(want[kind])))
    assert package.files == files and any(name.endswith(".step") for name in files)
    assert package.module().endswith("/FillingModule") and len(package.shells()) == len(found) > 4


def test_the_file_is_a_zip_with_the_modules_picture_as_its_own(data):
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert "Thumbnail.png" in names and "aasx/files/filling.glb" in names


def test_the_digest_is_of_what_it_says_not_of_the_file(filling, data):
    again = aasx.of(filling, "Filling")
    assert aasx.read(again).digest() == aasx.read(data).digest()
    package = aasx.read(data)
    package.files["/aasx/files/filling.glb"] += b"!"
    assert package.digest() != aasx.read(data).digest()
    # Of one AAS: only its own files count.
    pump = next(env for env in package.shells() if env["assetAdministrationShells"][0]["idShort"] == "FillingPump")
    assert aasx.digest(pump, package.files) == aasx.digest(pump, aasx.read(data).files)


@pytest.mark.parametrize("wrong", [b"", b"no zip", b'{"profiles": []}'])
def test_what_is_no_aasx_file_is_refused(wrong):
    with pytest.raises(aasx.NotAPackage):
        aasx.read(wrong)


def test_a_module_is_registered_from_its_file(service, aas_server, data):              # noqa: F811
    url, registry = service
    status, answer = send(url, data, check_only=True)
    assert status == 200 and all(r["checked_only"] for r in answer) and registry.registrations() == [] and aas_server.calls == []
    status, answer = send(url, data)
    assert status == 201 and [r["id_short"] for r in answer][-1] == "FillingModule" and len(answer) == len(aasx.read(data).shells())
    kinds = {r["id_short"]: r["aas_type"] for r in answer}
    assert (kinds["FillingModule"], kinds["FillingPump"]) == ("Module", "Component") and kinds["FillingElectricalBox"].endswith("/Hardware/ElectricalBox")
    module = answer[-1]["id"]
    assert aas_server.thumbnails[module].startswith(PNG) and len(aas_server.thumbnails) >= 4
    assert (f"{module}/submodels/Models3D", "Model3D[1].File.FileVersion[0].DigitalFile") in aas_server.attachments
    before = len(aas_server.calls)
    status, again = send(url, data)
    assert status == 200 and all(r["unchanged"] for r in again) and len(aas_server.calls) == before
    status, answer = send(url, b"no zip")
    assert status == 400 and answer["step"] == "read"


def test_the_command_line_writes_a_file_and_registers_it(service, tmp_path, capsys, monkeypatch, filling):       # noqa: F811
    url, registry = service
    monkeypatch.setattr("modreg.__main__.module_profiles", lambda args: filling)
    assert main(["package", "filling", "--target", "pi", "--out", str(tmp_path)]) == 0
    assert main(["register", str(tmp_path / "Filling.aasx"), "--service", url]) == 0
    assert "registered: FillingModule" in capsys.readouterr().out and {"FillingModule", "FillingElectricalBox"} <= {r["id_short"] for r in registry.registrations()}
