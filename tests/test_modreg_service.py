"""modreg.service: registering a profile validates it, builds its AAS, checks it against the
ontology and publishes it.

Needs the ``registration`` extra (aas-model, rdflib); skipped without it. The AAS server is a
stand-in that records what is published; nothing here talks to the lab's.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")

from modgen import SPECS, load                                              # noqa: E402
from modreg import model, profile as profiles                               # noqa: E402
from modreg.__main__ import main                                            # noqa: E402
from modreg.ontology import Blueprint                                       # noqa: E402
from modreg.service import AasServer, Refused, Registry, b64, files, send, serve   # noqa: E402
from skill_editor import edited_skills                                      # noqa: E402
from test_modreg_ontology import SHELL, TINY                                # noqa: E402


@pytest.fixture(scope="module")
def stoppering():
    return profiles.describe(load(SPECS / "stoppering.yaml"), "pi", spec_path="cell/modules/stoppering.yaml")


def blueprint(folder, text: str) -> Blueprint:
    (folder / "tiny.ttl").write_text(text, encoding="utf-8")
    return Blueprint(folder)


@pytest.fixture(scope="module")
def tiny(tmp_path_factory):
    """Asks every resource AAS for a submodel that no module has."""
    return blueprint(tmp_path_factory.mktemp("ontology"), TINY + SHELL)


@pytest.fixture(scope="module")
def loose(tmp_path_factory):
    """Knows none of a module's submodels, and asks nothing of the shell."""
    return blueprint(tmp_path_factory.mktemp("ontology"), TINY)


class FakeAasServer:
    """Keeps what is PUT, POSTed and DELETEd, with the status codes of a BaSyx AAS environment."""

    def __init__(self):
        fake = self
        self.items: dict[tuple[str, str], dict] = {}
        self.attachments: dict[tuple[str, str], bytes] = {}     # (submodel id, idShortPath): what was uploaded
        self.thumbnails: dict[str, bytes] = {}                  # shell id: its picture
        self.largest = None                                     # the largest upload taken, in bytes
        self.calls: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self):
                url = urllib.parse.urlsplit(self.path)
                if url.path.endswith(("/attachment", "/thumbnail")):
                    return self.attach(url.path)
                kind, _, encoded = self.path.strip("/").partition("/")
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
                key = (kind, encoded or b64(body["id"]))
                fake.calls.append(f"{self.command} {kind}")
                if self.command == "POST":
                    status = 409 if key in fake.items else 201
                else:
                    status = 204 if key in fake.items else 404
                if status in (201, 204):
                    fake.items.pop(key, None) if self.command == "DELETE" else fake.items.__setitem__(key, body)
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def attach(self, path: str):
                kind, encoded, *element, what = path.strip("/").split("/")
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.calls.append(f"{self.command} {what}")
                held = fake.items.get((kind, encoded)) if self.command == "PUT" else None
                fits = fake.largest is None or len(body) <= fake.largest
                if held is not None and fits:               # stored under a name of the server's own, which the AAS then holds
                    content = body.split(b"\r\n\r\n", 2)[2].rsplit(b"\r\n--", 1)[0]
                    if what == "thumbnail":
                        fake.thumbnails[held["id"]] = content
                        held["assetInformation"]["defaultThumbnail"] = {"path": "stored-1.png", "contentType": "image/png"}
                    else:
                        name = urllib.parse.unquote(element[-1])
                        fake.attachments[(held["id"], name)] = body
                        dict(files(held["submodelElements"]))[name]["value"] = "stored-2"
                self.send_response(404 if held is None else 204 if fits else 413)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_PUT = do_POST = do_DELETE = handle_one       # noqa: N815

            def do_GET(self):                               # noqa: N802
                url = urllib.parse.urlsplit(self.path)
                kind, _, encoded = url.path.strip("/").partition("/")
                if encoded.endswith("/thumbnail"):
                    held = fake.items.get((kind, encoded.split("/")[0])) or {}
                    data = fake.thumbnails.get(held.get("id"))
                    self.send_response(200 if data else 404)
                    self.send_header("Content-Length", str(len(data or b"")))
                    self.end_headers()
                    return self.wfile.write(data or b"")
                if encoded:
                    found = fake.items.get((kind, encoded))
                else:
                    found = {"result": [v for (k, _), v in fake.items.items() if k == kind], "paging_metadata": {}}
                data = json.dumps(found).encode()
                self.send_response(200 if found is not None else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def aas_server():
    fake = FakeAasServer()
    yield fake
    fake.close()


@pytest.fixture
def service(tmp_path, aas_server):
    """A running registration service that publishes to the stand-in server; no ontology."""
    registry = Registry(tmp_path / "registry", server=AasServer(aas_server.url))
    http = serve(registry, "127.0.0.1", 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_address[1]}", registry
    http.shutdown()
    http.server_close()


def get(url: str):
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.loads(response.read())


def test_registering_a_module_publishes_its_aas(service, aas_server, stoppering):
    url, registry = service
    profile = stoppering
    status, answer = send(url, profile)
    assert status == 201 and answer["id_short"] == "StopperingModule" and not answer["unchanged"]
    assert len(answer["submodels"]) == 8      # with the Capability Description and what it is loaded with, without what was built
    # Created on the AAS server: every submodel, then the shell.
    assert aas_server.calls.count("POST submodels") == 8 and aas_server.calls[-1] == "POST shells"
    shell = aas_server.items[("shells", b64(answer["id"]))]
    assert shell["assetInformation"]["globalAssetId"] == profile["global_asset_id"]
    # Kept by the service: the profile as sent and the AAS built from it.
    assert get(f"{url}/profiles/StopperingModule/profile") == profile
    assert [r["id_short"] for r in get(f"{url}/profiles")] == ["StopperingModule"]
    assert get(f"{url}/profiles/StopperingModule/aas")["assetAdministrationShells"][0]["id"] == answer["id"]

    # The same profile again: answered from what is kept, nothing published.
    before = len(aas_server.calls)
    status, again = send(url, profile)
    assert status == 200 and again["unchanged"] and again["registered_at"] == answer["registered_at"]
    assert len(aas_server.calls) == before
    # The record of what was built on the module is kept beside it, not in its AAS.
    record = {"idShort": "ControlConfiguration", "modelType": "Submodel", "id": f"{answer['id']}/submodels/ControlConfiguration",
              "submodelElements": [{"idShort": "ReadAt", "modelType": "Property", "valueType": "xs:string",
                                    "value": "2026-10-02T12:00:00+00:00"}]}
    with pytest.raises(urllib.error.HTTPError):
        get(f"{url}/build/StopperingModule")
    request = urllib.request.Request(f"{url}/build/StopperingModule", json.dumps(record).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        assert json.loads(response.read()) == {"kept": "StopperingModule"}
    assert get(f"{url}/build/StopperingModule") == record and len(aas_server.calls) == before

    # A changed profile replaces the AAS.
    changed = json.loads(json.dumps(profile))
    changed["nameplate"] = {"SerialNumber": {"value": "STOP-0002"}}
    status, renewed = send(url, changed)
    assert status == 201 and renewed["digest"] != answer["digest"]
    assert aas_server.calls[before:].count("PUT submodels") == 8 and "POST submodels" not in aas_server.calls[before:]

    request = urllib.request.Request(f"{url}/profiles/StopperingModule", method="DELETE")
    with urllib.request.urlopen(request, timeout=30) as response:
        assert len(json.loads(response.read())["published"]) == 9
    assert aas_server.items == {} and get(f"{url}/profiles") == []
    with pytest.raises(urllib.error.HTTPError):                    # the record goes with it
        get(f"{url}/build/StopperingModule")


def test_publishing_uploads_the_files_aas_model_ships(aas_server):
    """A File naming a file aas-model ships (the AP2030 logo) has it uploaded as its attachment, so the server
    serves it; a File naming anything else (a URL, a file uploaded on the server) is left as it is."""
    from aas_model.attachments import packaged
    from aas_model.resource_template.modules.submodels import AP2030_LOGO
    logo = {"idShort": "CompanyLogo", "modelType": "File", "contentType": "image/png", "value": AP2030_LOGO}
    nameplate = {"id": "urn:x:submodels/Nameplate", "idShort": "Nameplate", "modelType": "Submodel", "submodelElements": [
        logo,
        {"idShort": "Markings", "modelType": "SubmodelElementList", "value": [
            {"modelType": "SubmodelElementCollection", "value": [{**logo, "idShort": "MarkingFile"}]}]},
        {"idShort": "Manual", "modelType": "File", "contentType": "application/pdf", "value": "https://example.org/m.pdf"}]}
    done = AasServer(aas_server.url).publish({"submodels": [nameplate], "assetAdministrationShells": []})
    assert done == ["POST submodels urn:x:submodels/Nameplate", "ATTACH urn:x:submodels/Nameplate CompanyLogo",
                    "ATTACH urn:x:submodels/Nameplate Markings[0].MarkingFile"]
    uploaded = aas_server.attachments[("urn:x:submodels/Nameplate", "CompanyLogo")]
    assert packaged(AP2030_LOGO) in uploaded and b'name="fileName"' in uploaded


def test_the_skill_editor_has_the_capabilities_derived_anew(service, aas_server):
    """After the skill editor saved the Skills submodel, it asks the service to derive the module's
    capabilities anew: the service reads the module and its components from the AAS server and
    puts the Capability Description back."""
    url, _ = service
    for profile in profiles.describe_all(load(SPECS / "filling.yaml"), "pi"):
        assert send(url, profile)[0] == 201

    def derive() -> dict:
        request = urllib.request.Request(f"{url}/capabilities/FillingModule", b"", method="POST")
        with urllib.request.urlopen(request, timeout=60) as response:
            assert response.headers["Access-Control-Allow-Origin"] == "*"         # the web UI is another origin
            return json.loads(response.read())

    answer = derive()
    assert [(c["idShort"], c["skill"], c.get("Availability")) for c in answer["capabilities"]] == [("Filling", "Filling", None)]
    assert answer["stored"].endswith(": ")                                     # nothing changed, nothing put
    edited = edited_skills()
    aas_server.items[("submodels", b64(edited["id"]))] = edited                 # as the skill editor saves it
    answer = derive()
    assert sorted((c["idShort"], c["skill"], c.get("Availability") or "") for c in answer["capabilities"]) == \
           [("Filling", "Filling", ""), ("Filling_DoubleDose", "DoubleDose", "AfterReconfiguration")]
    assert answer["stored"].endswith(": CapabilityDescription") and aas_server.calls[-1] == "PUT submodels"
    stored = aas_server.items[("submodels", b64(f"{profiles.identity(load(SPECS / 'filling.yaml'))[1]}/submodels/CapabilityDescription"))]
    assert sorted(box["idShort"] for box in stored["submodelElements"][0]["value"]) == ["Filling", "Filling_DoubleDose"]


def test_checking_registers_nothing(service, aas_server):
    url, _ = service
    status, answer = send(url, {"aas_type": "ModuleTypeAAS", "id_short": "EmptyModuleAAS"}, check_only=True)
    assert status == 200 and answer["checked_only"] and aas_server.calls == [] and get(f"{url}/profiles") == []


def test_an_invalid_profile_is_refused(service, aas_server):
    url, _ = service
    status, answer = send(url, {"aas_type": "ModuleTypeAAS", "id_short": "BadModuleAAS", "nameplate": {"Colour": {"value": "red"}}})
    assert status == 400 and answer["step"] == "read" and "Colour" in "\n".join(answer["reasons"])
    assert aas_server.calls == [] and get(f"{url}/profiles") == []


def test_an_aas_that_breaks_the_ontology_is_refused(tmp_path, tiny, aas_server):
    registry = Registry(tmp_path / "registry", tiny, AasServer(aas_server.url))
    with pytest.raises(Refused) as refused:
        registry.register({"aas_type": "ModuleTypeAAS", "id_short": "EmptyModuleAAS"})
    assert refused.value.status == 422 and refused.value.step == "check"
    assert "ResourceAAS needs exactly 1 Plate" in refused.value.reasons[0]
    assert aas_server.calls == [] and registry.registrations() == []


def test_strict_refuses_what_the_ontology_does_not_describe(tmp_path, loose):
    # Derived from no type (as modreg's own modules still are): an empty module would not conform to the Module type.
    profile = {"aas_type": "ModuleTypeAAS", "id_short": "EmptyModuleAAS", "derived_from": model.RESOURCE_TEMPLATE}
    registration = Registry(tmp_path / "lenient", loose).register(profile)
    assert len(registration.unknown) == len(registration.submodels) == 6       # the tiny ontology knows none of them
    with pytest.raises(Refused, match="is not in the ontology") as refused:
        Registry(tmp_path / "strict", loose, strict=True).register(profile)
    assert refused.value.status == 422


def test_an_unreachable_aas_server_refuses_the_registration(tmp_path):
    registry = Registry(tmp_path / "registry", server=AasServer("http://127.0.0.1:9", timeout=2))
    with pytest.raises(Refused) as refused:
        registry.register({"aas_type": "ModuleTypeAAS", "id_short": "EmptyModuleAAS"})
    assert refused.value.status == 502 and registry.registrations() == []


def test_the_command_line(service, tmp_path, capsys):
    url, _ = service
    assert main(["profile", "stoppering", "--target", "pi", "--out", str(tmp_path / "profiles")]) == 0
    written = tmp_path / "profiles" / "StopperingModule.json"
    assert json.loads(written.read_text(encoding="utf-8"))["aas_type"] == "Module"
    assert main(["build", str(written), "--out", str(tmp_path / "aas")]) == 0
    assert len(json.loads((tmp_path / "aas" / "StopperingModule.json").read_text(encoding="utf-8"))["submodels"]) == 8
    assert main(["register", str(written), "--service", url]) == 0
    assert "registered: StopperingModule" in capsys.readouterr().out
    assert main(["register", str(written), "--service", url]) == 0
    assert "unchanged: StopperingModule" in capsys.readouterr().out


def test_modsync_registers_the_module_it_describes(service, aas_server, tmp_path, monkeypatch, capsys):
    from modsync.__main__ import main as modsync

    url, registry = service
    monkeypatch.setattr("sys.argv", ["modsync", "describe", "stoppering", "--target", "pi", "--out", str(tmp_path / "aas"),
                                     "--register", url])
    modsync()
    assert f"registration: registered StopperingModule at {url}" in capsys.readouterr().out
    # The module and, with it, the components whose skills it carries out, and its parts without skills.
    kinds = {r["id_short"]: r["aas_type"] for r in registry.registrations()}
    assert sorted(name for name, kind in kinds.items() if "/Hardware/" not in kind) == ["StopperingArm", "StopperingLinearAxis", "StopperingModule"]
    assert "StopperingRaspberryPi" in kinds
    assert aas_server.calls[-2:] == ["POST shells", "PUT thumbnail"]
    assert aas_server.thumbnails[next(r["id"] for r in registry.registrations() if r["id_short"] == "StopperingModule")].startswith(b"<svg")


def post(url: str, body: dict | None = None):
    request = urllib.request.Request(url, json.dumps(body).encode() if body is not None else b"", method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_the_skill_editor_has_a_flow_checked_and_a_skill_planned(service, aas_server):
    """The editor's two questions (G7): what does not hold in a flow it holds, saved or not, and
    which skill carries out a capability, described on the AAS server when asked to."""
    pytest.importorskip("gtpyhop")
    url, _ = service
    for profile in profiles.describe_all(load(SPECS / "filling.yaml"), "pi"):
        assert send(url, profile)[0] == 201
    status, answer = post(f"{url}/check/FillingModule")
    assert status == 200 and answer["skills"] == {"Filling": []}
    # Filling as the editor holds it, without its first step (the needle down): dispensing then
    # happens with the needle up, which the checker says, with what would fix it.
    skills_id = f"{profiles.identity(load(SPECS / 'filling.yaml'))[1]}/submodels/Skills"
    dispensing = next(e for e in aas_server.items[("submodels", b64(skills_id))]["submodelElements"]
                      if e["idShort"] == "Filling")
    edited = json.loads(json.dumps(dispensing))
    steps = next(c for c in next(c for c in edited["value"] if c["idShort"] == "Start")["value"] if c["idShort"] == "Steps")
    steps["value"] = [s for s in steps["value"]
                      if not any(c["idShort"] == "Name" and c.get("value") == "NeedleDown" for c in s["value"])]
    assert post(f"{url}/check/FillingModule", {"skill": {"value": []}})[0] == 400
    status, answer = post(f"{url}/check/FillingModule", {"skill": edited})
    assert status == 200 and list(answer["skills"]) == ["Filling"]
    [finding] = answer["skills"]["Filling"]
    assert finding["step"] == "Dispensing" and finding["what"] == "needs FillingLinearAxis.Position >= 40.0, but it is 0.0"
    assert finding["fix"] == ["MoveAxis(Position=40.0)"]
    # A skill planned and described on the server, then checked there with the others. Its values as
    # the skill editor may send them (text; one not given); what the module offers is derived anew.
    status, answer = post(f"{url}/plan/FillingModule", {"capability": "Filling", "results": ["FillWeight"], "name": "FillTwo",
                                                          "values": {"FillVolume": "2.0", "ContainerType": "vial", "GraspDiameter": None},
                                                          "write": True})
    assert status == 200 and [s["skill"] for s in answer["steps"]] == ["MoveAxis", "Dispensing", "Home", "Weigh"]
    assert answer["name"] == "FillTwo" and answer["stored"].endswith("Skills")
    assert ("FillTwo", "AfterReconfiguration") in [(c["skill"], c.get("Availability")) for c in answer["derived"]["capabilities"]]
    # The volume it is planned for, a constant of the skill, is stated as the number it is.
    described = aas_server.items[("submodels", b64(f"{profiles.identity(load(SPECS / 'filling.yaml'))[1]}/submodels/CapabilityDescription"))]
    two = next(c for c in described["submodelElements"][0]["value"] if c["idShort"] == "Filling_FillTwo")
    volume = next(v for p in next(c for c in two["value"] if c["idShort"] == "PropertySet")["value"] if p["idShort"] == "FillVolume"
                  for v in p["value"] if v["idShort"] == "Value")
    assert (volume["modelType"], volume.get("valueType"), volume.get("value")) == ("Property", "xs:double", "2.0")
    # The call sends no volume: what it fills in and takes from the liquid left is that number, not what the product requires (a skill
    # that fills another volume is not matched).
    changes = json.dumps(next(c for c in next(c for c in two["value"] if c["idShort"] == "CapabilityRelations")["value"]
                              if c["idShort"] == "EffectSet"))
    assert "RequiredFillVolume" not in changes and changes.count('{"type": "SubmodelElementCollection", "value": "FillVolume"}') == 3
    status, answer = post(f"{url}/check/FillingModule")
    assert answer["skills"] == {"Filling": [], "FillTwo": []}
    assert post(f"{url}/plan/FillingModule", {"capability": "Filling", "values": {"FillVolume": 2.0},
                                                 "results": ["Nothing"]})[0] == 422


def test_the_web_ui_asks_which_resources_offer_what_a_step_requires(service, aas_server):
    """Match resources and Match and plan ask the service (modreg.match) with the step's required
    capability, a model reference into the product's AAS, and the recipe's parameters: per resource
    whether it matches and why, where a skill can be planned, and what a plan is asked with."""
    from test_modreg_match import LAB, aas, container, element
    url, registry = service
    for profile in profiles.describe_all(load(SPECS / "filling.yaml"), "pi"):
        assert send(url, profile)[0] == 201
    module = profiles.identity(load(SPECS / "filling.yaml"))[1]
    vial = aas("vial", container("vial", "Filling", "Filling", [element("FillVolume", 2.0, "mL"), element("ContainerType", "vial", kind="xs:string")],
                                 role="Required", held_in="RequiredCapabilities"), held_in="RequiredCapabilities")
    registry.server.publish(vial)
    step = {"name": "Filling", "reference": {"type": "ModelReference", "keys": [
        {"type": "Submodel", "value": "vial/submodels/CapabilityDescription"}, {"type": "SubmodelElementCollection", "value": "RequiredCapabilities"},
        {"type": "SubmodelElementCollection", "value": "Filling"}, {"type": "Capability", "value": "Capability"}]}}
    status, answer = post(f"{url}/match", {"requirements": [step]})
    assert status == 200, answer
    [found] = answer["matches"]                              # the product offers nothing: not answered
    assert (found["aasId"], found["availability"], found["reconfigure"]) == (module, "Now", [])
    assert found["capabilities"][0]["realizedBy"][0]["keys"][-1]["value"] == "Filling"
    assert "FillVolume: required 2.0, offered 0.5–10.0 mL" in found["reasons"]
    assert answer["candidates"] == [module]
    assert answer["requirement"] == {"capability": "Filling", "values": {"FillVolume": 2.0, "ContainerType": "vial"}}
    # The recipe's 12 mL in place of the required 2: Filling does not take it.
    twelve = {"name": "FillVolume", "semanticIds": [f"{LAB}/FillVolume"], "value": "12", "unit": "mL", "dataType": "xs:double"}
    status, answer = post(f"{url}/match", {"requirements": [step], "parameters": [twelve], "aasIds": [module, "nowhere"]})
    assert answer["matches"][0]["status"] == "mismatch" and answer["requirement"]["values"]["FillVolume"] == 12.0
    # A requirement named by its meaning alone; none asked of no resource; a request that is not one.
    status, answer = post(f"{url}/match", {"requirements": [{"name": "F", "reference": {"type": "ExternalReference", "keys": [
        {"type": "GlobalReference", "value": f"{LAB}/Filling"}]}}], "aasIds": []})
    assert (status, answer["matches"], answer["requirement"]) == (200, [], {"capability": "Filling", "values": {}})
    assert post(f"{url}/match", {"requirements": "Filling"})[0] == 400


SYRINGE = {"FillVolume": 1.0, "InnerDiameter": 6.35, "InnerBottomHeight": 11.0, "RimHeight": 66.0,
           "MinImmersion": -2.0, "MaxImmersion": 3.0}


def test_a_narrower_capability_is_planned_and_skills_are_checked_against_a_requirement(service, aas_server):
    """What the process planner's Match and plan asks (6 Nov): which classes a required one narrows
    (BottomUpFilling is a Filling, so a module offering Filling is the one to plan it on); a plan for it
    there, the needle rising alongside the dose; and whether the module's skills keep what it requires
    (Filling does not: the needle stays at 40 mm and the syringe's bottom is 59 mm down)."""
    pytest.importorskip("gtpyhop")
    url, _ = service
    for profile in profiles.describe_all(load(SPECS / "filling.yaml"), "pi"):
        assert send(url, profile)[0] == 201
    with urllib.request.urlopen(f"{url}/vocabulary/BottomUpFilling") as response:
        assert json.loads(response.read()) == {"name": "BottomUpFilling", "label": "Bottom-up filling", "process": True,
                                               "lineage": ["BottomUpFilling", "Filling"], "results": ["FillWeight"]}
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"{url}/vocabulary/Nothing")
    status, answer = post(f"{url}/plan/FillingModule", {"capability": "BottomUpFilling", "values": SYRINGE, "results": ["FillWeight"]})
    assert status == 200, answer
    assert [(s["skill"], s.get("along")) for s in answer["steps"]] == [
        ("MoveAxis", None), ("Dispensing", None), ("MoveAxis", "Dosing"), ("Home", None), ("Weigh", None)]
    assert "parallel" in answer["flow"][1]
    # The needle at 40 mm starts 19 mm above the liquid and ends 12.6 mm in it: both bounds broken.
    status, answer = post(f"{url}/check/FillingModule", {"capability": "BottomUpFilling", "values": SYRINGE})
    assert status == 200 and [(f["step"], f["what"]) for f in answer["skills"]["Filling"]] == [
        ("Dispensing", "BottomUpFilling keeps OutletImmersion >= -2.0, but it comes to -19.0"),
        ("Dispensing", "BottomUpFilling keeps OutletImmersion <= 3.0, but it comes to 12.576")]
    assert post(f"{url}/check/FillingModule", {"capability": "Nothing", "values": {}})[0] == 422


def test_the_planner_has_the_process_aas_of_a_product_written(service, aas_server):
    """F6: after the planner saves a product's recipe with its bindings, the service writes the
    product's process AAS on the line that holds the bound modules, its Validation the plan check's."""
    from conftest import EXAMPLES, need_line
    from test_modreg_process import BOUND, planned
    need_line()
    sys.path.insert(0, str(EXAMPLES))
    try:
        import example_line
        resources, products = example_line.build()
        system = example_line.line(resources)
    finally:
        sys.path.remove(str(EXAMPLES))
    url, registry = service
    for env in [system, *resources.values(), planned(products["Vial2mL"], BOUND)]:
        registry.server.publish(env)
    status, answer = post(f"{url}/process/Vial2mL")
    assert status == 200, answer
    assert answer["idShort"] == "Vial2mLOnFillingLine" and answer["result"] == "Fits" and answer["findings"] == []
    held = aas_server.items[("shells", b64(answer["process"]))]
    assert held["idShort"] == "Vial2mLOnFillingLine"
    # A product whose recipe is bound to nothing yet has no process AAS.
    registry.server.publish(products["Cartridge3mL"])
    status, answer = post(f"{url}/process/Cartridge3mL")
    assert status == 422 and "no step" in answer["reasons"][0]
