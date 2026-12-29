"""The lab's CAD in the AASs: a picture as the thumbnail, and the 3D models as the IDTA submodel "Provision of 3D Models"
(IDTA 02026-1-0, ``Models3D``), each model a file with what it is, its format, and what it is good for.

The CAD is not in this repository, which is public: it is read from the private ``aaspire-internal`` beside it
(``cad/aas``: ``models.json`` says which thing has which files), or from the folder ``$AASPIRE_CAD`` names. Without it an AAS
gets a drawing as its picture (``modreg.pictures``) and no models. What an AAS describes is decided in one place,
``modreg.pictures.thing_of``.

    env, files = dress(env)                 # the AASs with their pictures and models; the files, by their path in a package
    AasServer(url).publish(env, files)      # ... on a server
    aasx.write(env, files, ...)             # ... or in an AASX file
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
from pathlib import Path

from .pictures import drawing_of, thing_of

SUBMODEL = "Models3D"
SEMANTIC = "https://admin-shell.io/idta/Models3D"
IN_PACKAGE = "/aasx/files/"                 # where a package keeps its files
CONTENT_TYPES = {".glb": "model/gltf-binary", ".step": "model/step", ".stl": "model/stl", ".png": "image/png", ".svg": "image/svg+xml",
                 ".jpg": "image/jpeg", ".pdf": "application/pdf"}
FORMATS = {".glb": ("glTF", "2.0", "binary (.glb)"), ".step": ("STEP", "ISO 10303-21", "CAD exchange (.step)"),
           ".stl": ("STL", "1.0", "mesh for 3D printing (.stl)")}


def folder() -> Path | None:
    """Where the CAD for the AASs is; None if it is not at hand."""
    at = os.environ.get("AASPIRE_CAD")
    at = Path(at) if at is not None else Path(__file__).resolve().parents[2] / "aaspire-internal" / "cad" / "aas"
    return at if (at / "models.json").is_file() else None


def things() -> dict[str, dict]:
    at = folder()
    return {k: v for k, v in json.loads((at / "models.json").read_text(encoding="utf-8")).items() if isinstance(v, dict)} if at else {}


@functools.lru_cache(maxsize=128)
def _hash(path: Path, changed: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def content_type(name: str) -> str:
    return CONTENT_TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


# ---- the submodel ----------------------------------------------------------------------------------------

def _element(kind: str, name: str | None, meaning: str, value, **more) -> dict:
    return {"modelType": kind, **({"idShort": name} if name else {}), "value": value,
            "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": f"{SEMANTIC}/{meaning}/1/0"}]}, **more}


def _text(name: str | None, meaning: str, value: str, kind: str = "xs:string") -> dict:
    return _element("Property", name, meaning, value, valueType=kind)


def _collection(name: str | None, meaning: str, *value: dict) -> dict:
    return _element("SubmodelElementCollection", name, meaning, list(value))


def _list(name: str, meaning: str, value: list[dict], of: str = "SubmodelElementCollection") -> dict:
    return _element("SubmodelElementList", name, meaning, value, orderRelevant=True, typeValueListElement=of,
                    **({"valueTypeListElement": "xs:string"} if of == "Property" else {}))


def _model(thing: str, said: dict, path: Path, primary: bool, picture: str | None, several: bool = False) -> dict:
    """One model: its file, what it is for, its geometry; ``several``: there are more in its format,
    told apart by their files' names. The names of the semantic ids are the template's, with its
    spelling (FileDomaniId, NegModelPurpos)."""
    file, version = "Model3D/File", "Model3D/File/FileVersion"
    step, stl = path.suffix == ".step", path.suffix == ".stl"
    title = said["title"] + (f": {said['step']} (CAD)" if step and said.get("step") else " (CAD)" if step else
                             f": {said['print']} (for printing)" if stl and said.get("print") else " (for printing)" if stl else "")
    title += f", {path.stem}" if several else ""
    name, number, qualifier = FORMATS[path.suffix]
    purposes = ("Design", "Manufacturing") if step else ("Manufacturing",) if stl else ("Visualisation", "Simulation")
    against = "Visualisation in the browser" if step else "Design (a mesh, not a CAD model)" if stl else "Manufacturing (not a CAD model)"
    simplified = [] if step or stl or not said.get("simplified") else [
        _collection("Simplification", "Model3D/Capability/Simplification",
                    _text("Description", "Model3D/Capability/Simplification/LevelDescription", said["simplified"]))]
    return _collection(None, "Model3D",
        _collection("File", file,
            _list("FileId", f"{file}/FileId", [_collection(None, f"{file}/FileId",
                _text("FileDomainId", f"{file}/FileId/FileDomaniId", "AASPIRE"),
                _text("ValueId", f"{file}/FileId/ValueId", f"{path.stem if several else thing}-{'cad' if step else 'print' if stl else 'view'}"),
                _text("IsPrimary", f"{file}/FileId/IsPrimary", "true" if primary else "false", "xs:boolean"))]),
            _list("FileVersion", version, [_collection(None, version,
                _element("MultiLanguageProperty", "Title", f"{version}/Title", [{"language": "en", "text": title}]),
                _text("FileName", f"{version}/FileName", path.name),
                _text("FileVersionId", f"{version}/FileVersionID", _hash(path, path.stat().st_mtime_ns)),
                _text("StatusValue", f"{version}/StatusValue", "Released"),
                *([_element("File", "PreviewFile", f"{version}/PreviewFile", picture, contentType="image/png")] if picture else []),
                _element("File", "DigitalFile", f"{version}/DigitalFile", IN_PACKAGE + path.name, contentType=content_type(path.name)),
                _collection("FileFormat", f"{version}/FileFormat",
                    _text("FormatName", f"{version}/FileFormat/FormatName", name),
                    _text("FormatVersion", f"{version}/FileFormat/FormatVersion", number),
                    _text("FormatQualifier", f"{version}/FileFormat/FormatQualifier", qualifier)),
                _collection("ProvidingOrganization", f"{version}/ProvidingOrganization",
                    _text("OrganizationName", f"{version}/ProvidingOrganization/OrganizationName", "AAU"),
                    _text("OrganizationOfficialName", f"{version}/ProvidingOrganization/OrganizationOfficialName", "Aalborg University")))]),
            _list("FileClassification", f"{file}/FileClassification", [_collection(None, f"{file}/FileClassification",
                _text("ClassId", f"{file}/FileClassification/ClassId", "3D-CAD" if step else "3D-PRINT" if stl else "3D-VIS"),
                _element("MultiLanguageProperty", "ClassName", f"{file}/FileClassification/ClassName",
                         [{"language": "en", "text": "3D CAD model" if step else "3D printing model" if stl else "3D visualisation model"}]),
                _text("ClassificationSystem", f"{file}/ClassificationSystem", "AASPIRE"))])),
        _collection("Capability", "Model3D/Capability",
            _list("PosModelPurpose", "Model3D/Capability/PosModelPurpose",
                  [_text(None, "Model3D/Capability/PosModelPurpose", p) for p in purposes], "Property"),
            _list("NegModelPurpose", "Model3D/Capability/NegModelPurpos",
                  [_text(None, "Model3D/Capability/NegModelPurpos", against)], "Property"),
            *([_text("ObjectType", "Model3D/Capability/ObjectType", said["type"])] if said.get("type") else []),
            _text("Origin", "Model3D/Capability/Origin", "Designed"), *simplified),
        _collection("Geometry", "Model3D/Geometry",
            _text("Representation", "Model3D/Geometry/Representation", "Boundary representation" if step else "Mesh"),
            _text("LengthUnit", "Model3D/Geometry/LengthUnit", "mm" if step or stl else "m")))


def submodel_id(shell_id: str) -> str:
    return f"{shell_id}/submodels/{SUBMODEL}"


def models(shell_id: str, thing: str) -> tuple[dict | None, dict[str, bytes]]:
    """The submodel with a thing's 3D models, and their files by their path in a package; None if it has none."""
    at, said = folder(), things().get(thing) or {}
    paths = [(at / name).resolve() for name in said.get("models") or []] if at else []
    if not paths:
        return None, {}
    picture = at / "files" / f"{thing}.png"
    shown = IN_PACKAGE + picture.name if picture.is_file() else None
    found = [_model(thing, said, path, i == 0, shown, sum(p.suffix == path.suffix for p in paths) > 1) for i, path in enumerate(paths)]
    files = {IN_PACKAGE + path.name: path.read_bytes() for path in [*paths, *([picture] if shown else [])]}
    reference = {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": f"{SEMANTIC}/1/0"}]}
    return {"modelType": "Submodel", "idShort": SUBMODEL, "id": submodel_id(shell_id), "semanticId": reference,
            "administration": {"version": "1", "revision": "0", "templateId": "https://admin-shell.io/idta/SubmodelTemplate/ProvisionOf3DModels/1/0"},
            "description": [{"language": "en", "text": "The 3D models of the asset: one to look at, and CAD files where there are any."}],
            "submodelElements": [_list("Model3D", "Model3D", found)]}, files


def models_in(submodel: dict) -> list[str]:
    """The models a ``Models3D`` submodel holds, by their files."""
    from .service import files
    return [element["value"] for path, element in files(submodel.get("submodelElements") or [])
            if path.endswith(".DigitalFile") and element.get("value")]


# ---- the AASs --------------------------------------------------------------------------------------------

def picture(shell: dict) -> tuple[str, bytes] | None:
    """A shell's picture: from the 3D models, else the drawing; its file name and content."""
    at, thing = folder(), thing_of(shell)
    path = at / "files" / f"{thing}.png" if at and thing else None
    if path is None or not path.is_file():
        path = drawing_of(shell)
    return (path.name, path.read_bytes()) if path else None


def dress(env: dict, again: bool = True) -> tuple[dict, dict[str, bytes]]:
    """The AASs of ``env`` with their pictures as thumbnails and their 3D models as a submodel, as far as there are any, and
    the files both name, by their path in a package. ``env`` itself is not changed. A shell that has a thumbnail or models
    of its own keeps them, unless ``again``. One unit of a product has its type's models, not its own."""
    shells, submodels, files = [], list(env.get("submodels", [])), {}
    for shell in env.get("assetAdministrationShells", []):
        shell = {**shell, "assetInformation": {**(shell.get("assetInformation") or {})}}
        info, thing = shell["assetInformation"], thing_of(shell)
        if (again or not info.get("defaultThumbnail")) and (found := picture(shell)):
            path = IN_PACKAGE + found[0]
            info["defaultThumbnail"], files[path] = {"path": path, "contentType": content_type(path)}, found[1]
        a_unit = "Product" in (info.get("assetType") or "").split("/") and info.get("assetKind") == "Instance"
        submodel, more = models(shell["id"], thing) if thing and not a_unit else (None, {})
        has = any(ref["keys"][-1]["value"] == submodel_id(shell["id"]) for ref in shell.get("submodels") or [])
        if submodel and (again or not has):
            files.update(more)
            submodels = [*(sm for sm in submodels if sm["id"] != submodel["id"]), submodel]
            if not has:
                shell["submodels"] = [*(shell.get("submodels") or []),
                                      {"type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel["id"]}]}]
        shells.append(shell)
    return {**env, "assetAdministrationShells": shells, "submodels": submodels}, files
