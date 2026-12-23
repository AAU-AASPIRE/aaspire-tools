"""The AASs' default thumbnails: which picture a shell gets, how it is sent, and that it stays."""
import re

import pytest

from modreg.pictures import FOLDER, picture_of, send_pictures
from modreg.service import AasServer

LAB = "https://smartproductionlab.aau.dk/"


def shell(name, kind="Resource/Module", **info):
    return {"id": f"urn:{name}", "idShort": name, "assetInformation": {"assetType": LAB + kind, **info}}


@pytest.mark.parametrize("name, kind, picture", [
    ("FillingModuleAAS", "Resource/Module", "filling"),
    ("Stoppering2ModuleAAS", "Resource/Module", "stoppering"),
    ("UnloadingModuleAAS", "Resource/Module", "unloading"),
    ("PlanarTableAAS", "Resource/Module", "table"),
    ("PlanarShuttle1AAS", "Resource/Module", "shuttle"),
    ("FillingLineAAS", "Resource/System", "line"),
    ("FillingLinearAxisAAS", "Resource/Component/LinearAxis", "axis"),
    ("UnloadingRobotAAS", "Resource/Component/Robot", "unloading"),
    ("PrefilledSyringe1mLAAS", "Product", "syringe"),
    ("Vial2mLOnFillingLineAAS", "Process", "process"),
    ("LoadingGripperAAS", "Resource/Component/Gripper", None),
    ("Product_0aba19af", "Product", None)])
def test_a_shell_gets_the_picture_of_what_it_describes(name, kind, picture):
    assert picture_of(shell(name, kind)) == (FOLDER / f"{picture}.svg" if picture else None)


def test_every_picture_is_there_and_is_an_svg():
    from modreg import pictures
    for name in {*(picture for _, picture in pictures.NAMES), *pictures.COMPONENTS.values(), "process"}:
        assert (FOLDER / f"{name}.svg").read_text(encoding="utf-8").lstrip().startswith("<svg"), name


class Recorder(AasServer):
    """An AAS server that keeps its shells in memory and notes what is sent."""

    def __init__(self, *shells):
        super().__init__("http://nowhere")
        self.shells, self.sent = list(shells), []

    def get(self, path, query=None):
        return {"result": self.shells} if path == "shells" else self.shells[0]

    def call(self, method, path, body=None, content_type="application/json"):
        self.sent.append((method, path, body, content_type))
        return 204


def test_only_shells_without_a_thumbnail_are_given_one():
    has = shell("CappingModuleAAS", defaultThumbnail={"path": "own.png"})
    server = Recorder(shell("FillingModuleAAS"), has, shell("PumpX", "Resource/Component/Gripper"))
    assert send_pictures(server, only_say=True) == ["FillingModuleAAS: filling.svg"] and server.sent == []
    assert send_pictures(server) == ["FillingModuleAAS: filling.svg"]
    (method, path, body, content_type), = server.sent
    assert method == "PUT" and path.endswith("/asset-information/thumbnail")
    mark = re.fullmatch("multipart/form-data; boundary=(.+)", content_type)[1].encode()
    parts = body.split(b"--" + mark)
    assert b'name="fileName"' in parts[1] and parts[1].strip().endswith(b"filling.svg")
    assert (FOLDER / "filling.svg").read_bytes() in parts[2]
    assert len(send_pictures(server, again=True, only_say=True)) == 2


def test_a_shell_registered_again_keeps_its_thumbnail():
    thumbnail = {"path": "/tmp/1.svg", "contentType": "image/svg+xml"}
    server = Recorder(shell("FillingModuleAAS", defaultThumbnail=thumbnail))
    given = shell("FillingModuleAAS")
    server.put("shells", given)
    assert server.sent[0][2]["assetInformation"]["defaultThumbnail"] == thumbnail
    assert "defaultThumbnail" not in given["assetInformation"]
    server.put("shells", shell("FillingModuleAAS", defaultThumbnail={"path": "own.png"}))
    assert server.sent[1][2]["assetInformation"]["defaultThumbnail"] == {"path": "own.png"}
