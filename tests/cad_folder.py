"""A stand-in for the lab's CAD (aaspire-internal/cad/aas), which is in a private repository: a few things with small files."""
import json
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n"


def make(folder: Path) -> Path:
    (folder / "files").mkdir(parents=True)
    (folder / "lab").mkdir()
    said = {"about": "what each file is",
            "filling": {"title": "Filling module", "type": "Module", "models": ["files/filling.glb", "lab/filling.step"],
                        "step": "Processing head", "simplified": "Light model for viewing"},
            "axis": {"title": "Linear axis", "type": "Linear axis", "models": ["files/axis.glb"]},
            "vial": {"title": "Vial 2R", "models": ["files/vial.glb"]},
            "pump": {"title": "Filling pump"}}
    (folder / "models.json").write_text(json.dumps(said), encoding="utf-8")
    for name in ("filling", "axis", "vial", "pump"):
        (folder / "files" / f"{name}.png").write_bytes(PNG + name.encode())
        (folder / "files" / f"{name}.glb").write_bytes(b"glTF" + name.encode() * 50)
    (folder / "lab" / "filling.step").write_bytes(b"ISO-10303-21;" + b"x" * 5000)
    return folder
