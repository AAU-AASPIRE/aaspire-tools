"""The pictures of the line's assets, as the default thumbnails of their AASs: those made from the lab's 3D models where the
CAD is at hand (``modreg.cad``), else the drawings beside this file (modreg/pictures, from the figures' own sources).

An AAS server keeps a thumbnail as a file beside the shell. ``modreg.cad.dress`` gives an AAS its picture before it is
published or written to an AASX file; ``modreg pictures`` gives them to the AASs a server has already.
"""
from pathlib import Path
import re

FOLDER = Path(__file__).parent / "pictures"

# By what the shell is called, the first that fits: a filling line is a line, unloading is not loading.
NAMES = [("line$", "line"), ("unloading", "unloading"), ("loading", "loading"), ("rejecting", "rejecting"),
         ("stoppering", "stoppering"), ("filling", "filling"), ("capping", "capping"), ("inspection", "inspection"),
         ("shuttle", "shuttle"), ("table", "table")]
# A vial that is a part, empty, looks as itself; one that is a product, filled and closed.
PRODUCTS = [("syringe", "syringe"), ("cartridge", "cartridge"), ("vial19x65", "vial-19x65"), ("vial12x32", "vial-12x32"), ("vial", "vial")]
# A component by its class, not by the module it belongs to; one without a picture gets none.
COMPONENTS = {"LinearAxis": "axis", "CapCrimper": "crimper", "FillingPump": "pump", "Scale": "scale", "Camera": "camera",
              "StopperArm": "inserter", "StopperingPiston": "piston", "Robot": "robot", "Gripper": "gripper",
              "PlanarShuttle": "shuttle", "Nest": "nest", "Bin": "reject-box"}


def _first(names: list[tuple[str, str]], text: str) -> str | None:
    return next((thing for pattern, thing in names if re.search(pattern, text)), None)


def thing_of(shell: dict) -> str | None:
    """What a shell describes, by the name its picture and its 3D models have; None if there is none for it."""
    kind = (shell.get("assetInformation") or {}).get("assetType") or ""
    name = re.sub("(aas|type)$", "", (shell.get("idShort") or "").lower())
    parts = kind.split("/")
    if "Hardware" in parts:                         # a part without skills: its kind says it
        from .bom import known
        return known()["kinds"].get(parts[-1], {}).get("thing")
    if parts[-1] in COMPONENTS or "Component" in parts:
        return COMPONENTS.get(parts[-1])
    if parts[-1] in ("Order", "ProductionOrder", "Batch"):
        return "batch"
    if "Process" in parts:                          # what a product goes through, by the product
        of = _first(PRODUCTS, name)
        return f"process-{of}" if of in ("syringe", "cartridge") else "process"
    if "Product" in parts:                          # one unit of a product is called by its number: it looks as its type
        made = ((shell.get("derivedFrom") or {}).get("keys") or [{}])[-1].get("value", "")
        return _first(PRODUCTS, name) or _first(PRODUCTS, made.rsplit("/", 1)[-1].lower())
    return _first([*NAMES, *PRODUCTS], name)


def drawing_of(shell: dict) -> Path | None:
    """The drawing (SVG) for a shell; None if there is none for what it describes."""
    thing = thing_of(shell)
    if thing == "robot":                            # drawn with what it does
        thing = next((name for name in ("unloading", "loading", "rejecting") if name in (shell.get("idShort") or "").lower()), None)
    path = FOLDER / f"{(thing or '').split('-')[0]}.svg"
    return path if path.is_file() else None


def send_pictures(server, again: bool = False, only_say: bool = False) -> list[str]:
    """Give every shell on the server its picture, and its 3D models where the CAD is at hand. A shell that has a thumbnail
    keeps it, one that has models keeps those (``again``: replaced where they differ); ``only_say``: send nothing. Returns
    what was, or would be, sent."""
    from . import cad
    done = []
    for shell in server.listing("shells"):
        dressed, files = cad.dress({"assetAdministrationShells": [shell], "submodels": []}, again)
        picture = dressed["assetAdministrationShells"][0]["assetInformation"].get("defaultThumbnail") or {}
        found = [picture["path"].rsplit("/", 1)[-1]] if picture.get("path") in files else []
        found += [name.rsplit("/", 1)[-1] for submodel in dressed["submodels"] for name in cad.models_in(submodel)]
        if not found:
            continue
        if not only_say:
            sent = server.publish(dressed, files)
            if not any(line.startswith(("ATTACH", "THUMBNAIL")) for line in sent):
                continue                            # the server has all of it
        done.append(f"{shell['idShort']}: {', '.join(found)}")
    return done
