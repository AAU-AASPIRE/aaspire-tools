"""AASX files: the AASs of a module and its components in one file, with their pictures and their CAD.

An AASX file is the exchange format of the AAS (IDTA 01005): a ZIP file with the AASs as XML and beside them every file they
name. A module carries its own (``deploy/pi.py module`` writes it) and the registration service takes it, so what a module says
of itself and what it looks like arrive together; the AASX Package Explorer and BaSyx open the same file.

    data = write(envs, files, title="FillingModule")       # the AASs, the first shell's picture as the file's own
    package = read(data)                                   # package.env, package.files, package.shells()

``of(profiles)`` makes one from a module's profiles: each AAS built (``modreg.model``) and dressed with what the lab's CAD has
of it (``modreg.cad``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime
import hashlib
import io
import json
import zipfile

from basyx.aas import model as basyx
from basyx.aas.adapter.aasx import AASXReader, AASXWriter, DictSupplementaryFileContainer
from basyx.aas.adapter.json import json_deserialization, json_serialization
import pyecma376_2

from aas_model.attachments import packaged

from .cad import IN_PACKAGE, content_type, dress
from .model import no_empty_ids

CONTENT_TYPE = "application/asset-administration-shell-package"
SUFFIX = ".aasx"
CAPABILITY = "https://admin-shell.io/idta/CapabilityDescription/Capability/1/0"
MODULE = "/Resource/Module/"                # in the type of a module's asset


class NotAPackage(ValueError):
    """What was given is not an AASX file with an AAS in it."""


@dataclass
class Package:
    """AASs as one AAS environment, and the files they name, by their path in the package."""
    env: dict
    files: dict[str, bytes] = field(default_factory=dict)

    def shells(self) -> list[dict]:
        """Each shell with its submodels as an environment of its own, as the registration publishes them."""
        held = {sm["id"]: sm for sm in self.env.get("submodels", [])}
        return [{"assetAdministrationShells": [shell],
                 "submodels": [held[ref["keys"][-1]["value"]] for ref in shell.get("submodels") or [] if ref["keys"][-1]["value"] in held]}
                for shell in self.env.get("assetAdministrationShells", [])]

    def module(self) -> str | None:
        """The id of the AAS of the module itself, among its components'; None if there is no module."""
        return next((s["id"] for s in self.env.get("assetAdministrationShells", [])
                     if MODULE in (s.get("assetInformation") or {}).get("assetType", "") + "/"), None)

    def digest(self) -> str:
        return digest(self.env, self.files)


def digest(env: dict, files: dict[str, bytes]) -> str:
    """SHA-256 of what AASs say and of the files they name; not of the AASX file, whose bytes differ each time it is written."""
    text = json.dumps(env, sort_keys=True)
    named = {path: hashlib.sha256(content).hexdigest() for path, content in files.items() if json.dumps(path) in text}
    return hashlib.sha256(json.dumps([env, named], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _with_shipped(env: dict, files: dict[str, bytes]) -> tuple[dict, dict[str, bytes]]:
    """``env`` with the files aas-model ships (the logo on a nameplate) named by a path in the package, and those files."""
    from .service import files as elements
    env, files = json.loads(json.dumps(env)), dict(files)
    for submodel in env.get("submodels", []):
        for _, element in elements(submodel.get("submodelElements") or []):
            value = element.get("value")
            if value and value not in files and (content := packaged(value)) is not None:
                element["value"] = IN_PACKAGE + value.rsplit("/", 1)[-1]
                files[element["value"]] = content
    return env, files


def _with_meaning(element) -> None:
    """Every capability that only says which one it is (its supplemental semantic id) with the template's own semantic id as well:
    the metamodel has no second without a first (AASd-118), and the SDK refuses to write one. aas-model leaves it out."""
    for child in element.values() if isinstance(element, dict) else element:
        if isinstance(child, (dict, list)):
            _with_meaning(child)
    if isinstance(element, dict) and element.get("modelType") == "Capability" and element.get("supplementalSemanticIds") and not element.get("semanticId"):
        element["semanticId"] = {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": CAPABILITY}]}


def write(envs: list[dict], files: dict[str, bytes] | None = None, title: str = "") -> bytes:
    """An AASX file with the AASs of ``envs``, in their order, and the ``files`` they name."""
    env = {key: [item for env in envs for item in env.get(key, [])] for key in ("assetAdministrationShells", "submodels")}
    env, files = _with_shipped(env, files or {})
    _with_meaning(env)
    objects = json_deserialization.read_aas_json_file(io.StringIO(json.dumps({**env, "conceptDescriptions": []})), failsafe=False)
    store = DictSupplementaryFileContainer()
    for path, content in files.items():
        store.add_file(path, io.BytesIO(content), content_type(path))
    out, shells = io.BytesIO(), env["assetAdministrationShells"]
    with AASXWriter(out) as writer:
        writer.write_aas([shell["id"] for shell in shells], objects, store)
        said = pyecma376_2.OPCCoreProperties()
        said.title, said.creator, said.created = title or shells[0]["idShort"], "AASPIRE", datetime.datetime.now(datetime.timezone.utc)
        writer.write_core_properties(said)
        cover = (shells[0]["assetInformation"].get("defaultThumbnail") or {}).get("path")
        if cover in files:
            writer.write_thumbnail(f"/Thumbnail.{cover.rsplit('.', 1)[-1]}", bytearray(files[cover]), content_type(cover))
    return out.getvalue()


def read(data: bytes) -> Package:
    """What an AASX file holds. Refuses (``NotAPackage``) what is none, and one without an AAS."""
    objects, store = basyx.DictObjectStore(), DictSupplementaryFileContainer()
    try:
        with AASXReader(io.BytesIO(data), failsafe=False) as reader:
            reader.read_into(objects, store)
    except (ValueError, KeyError, TypeError, zipfile.BadZipFile, OSError) as e:
        raise NotAPackage(f"not an AASX file with AASs: {type(e).__name__}: {e}") from e
    env = json.loads(json_serialization.object_store_to_json(objects))
    no_empty_ids(env)
    if not env.get("assetAdministrationShells"):
        raise NotAPackage("the AASX file holds no AAS")
    for shell in env["assetAdministrationShells"]:          # the SDK keeps them as a set, in another order each time
        shell.get("submodels", []).sort(key=lambda ref: ref["keys"][-1]["value"])
    files = {}
    for path in store:
        content = io.BytesIO()
        store.write_file(path, content)
        files[path] = content.getvalue()
    return Package({key: env.get(key, []) for key in ("assetAdministrationShells", "submodels")}, files)


def of(profiles: list[dict], title: str = "") -> bytes:
    """The AASX file of a module: the AASs its ``profiles`` describe (its own and its components') and those of all its other parts
    (``modreg.bom``), with their pictures and 3D models."""
    from . import bom, model
    return packed(bom.complete([model.build(profile) for profile in profiles]), title)


def packed(found: list[dict], title: str = "") -> bytes:
    """An AASX file with the AASs ``found``, each with its picture and its 3D models."""
    envs, files = [], {}
    for env in found:
        env, more = dress(env)
        envs.append(env)
        files.update(more)
    return write(envs, files, title)
