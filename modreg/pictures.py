"""The pictures of the line's assets: the default thumbnails of their AASs, drawn for modules, robots, products,
components, the table and its shuttles (modreg/pictures, from the figures' own sources).

An AAS server keeps a thumbnail as a file beside the shell, so a picture is sent on its own, after the
shell (``modreg pictures``). ``AasServer.put`` keeps the one the server has when the shell is
registered again.
"""
from pathlib import Path
import re

FOLDER = Path(__file__).parent / "pictures"

# By what the shell is called, the first that fits: a filling line is a line, unloading is not loading.
NAMES = [("line$", "line"), ("^order", "batch"), ("unloading", "unloading"), ("loading", "loading"),
         ("scrapping", "scrapping"), ("stoppering", "stoppering"), ("filling", "filling"), ("capping", "capping"),
         ("inspection", "inspection"), ("shuttle", "shuttle"), ("table", "table"), ("syringe", "syringe"),
         ("cartridge", "cartridge"), ("vial", "vial")]
# A component by its class, not by the module it belongs to; one without a picture gets none.
COMPONENTS = {"LinearAxis": "axis", "CapCrimper": "crimper", "FillingPump": "pump", "Scale": "scale",
              "Camera": "camera", "StopperArm": "inserter"}


def picture_of(shell: dict) -> Path | None:
    """The picture for a shell; None if there is none for what it describes."""
    kind = (shell.get("assetInformation") or {}).get("assetType") or ""
    name = re.sub("aas$", "", (shell.get("idShort") or "").lower())
    if "/Component/" in kind:
        found = COMPONENTS.get(kind.rsplit("/", 1)[-1])
        if found is None and kind.endswith("/Robot"):      # a robot is drawn with what it does
            found = next((picture for picture in ("unloading", "loading", "scrapping") if picture in name), None)
    elif kind.endswith("/Process"):
        found = "process"
    else:
        found = next((picture for pattern, picture in NAMES if re.search(pattern, name)), None)
    return FOLDER / f"{found}.svg" if found else None


def send_pictures(server, again: bool = False, only_say: bool = False) -> list[str]:
    """Give every shell on the server its picture, but not one that has a thumbnail (``again``: also
    those); ``only_say``: send nothing. Returns what was, or would be, sent."""
    done = []
    for shell in server.listing("shells"):
        picture = picture_of(shell)
        if picture is None or ((shell.get("assetInformation") or {}).get("defaultThumbnail") and not again):
            continue
        if not only_say:
            server.thumbnail(shell["id"], picture)
        done.append(f"{shell['idShort']}: {picture.name}")
    return done
