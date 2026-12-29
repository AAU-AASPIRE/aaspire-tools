"""A line of the web UI's simulation in the lab's AASs: its modules at their docks, their step times, its shuttles and how
they drive. Everything else (capabilities, conditions, effects, skills, the process graph) is as published."""
from __future__ import annotations

import copy
import json
import math
import re

AAS = "https://smartproductionlab.aau.dk/aas/"
KIND = {"filling": ("FillingModule", "Filling"), "stoppering": ("StopperingModule", "Stoppering"),
        "capping": ("CappingModule", "Capping"), "inspection": ("InspectionModule", "Inspection")}
MOUNT = 30.0                       # mm: the vial stands this far from the shuttle's centre, towards the module (D81)
#: The modules at the line's ends: AAS idShort, its skill, the end, the line's time for it. (No RejectingModule: before 25 Dec 2026
#: the unloading module rejected too.)
ENDS = (("LoadingModule", "Loading", "Infeed", "load"), ("UnloadingModule", "Unloading", "Outfeed", "unload"),
        ("RejectingModule", "Rejecting", "Outfeed", "unload"))
LINE, TABLE = "AAUFillingLine", "PlanarTable"


def place(dock):
    """Where the vial is at a dock (x, y mm, the shuttle's turn in degrees), as the AASs name a place."""
    x, y, rz = dock
    yaw = math.radians(rz + 90.0)
    return x + MOUNT * math.cos(yaw), y + MOUNT * math.sin(yaw), (rz + 90.0 + 180.0) % 360.0 - 180.0


def dock(x, y, theta):
    """The shuttle's centre and turn for a vial's place: what the DMP's mapping makes of a call."""
    yaw = math.radians(theta)
    return x - MOUNT * math.cos(yaw), y - MOUNT * math.sin(yaw), (theta - 90.0 + 180.0) % 360.0 - 180.0


def child(element, *path):
    for name in path:
        element = next(e for e in (element.get("submodelElements") or element.get("value") or element.get("statements") or [])
                       if e.get("idShort") == name)
    return element


def children(element):
    return element.setdefault("submodelElements", []) if element.get("modelType") == "Submodel" else element["value"]


def number(element, **values):
    for name, value in values.items():
        child(element, name)["value"] = str(float(value))


def copied(thing, base, name):
    """What describes ``base``, said of ``name``: its type stays the same."""
    return json.loads(re.sub(rf"(?<!types/)(?<!Resource/Module/)(?<![A-Za-z]){base}(?![A-Za-z0-9])", name, json.dumps(thing)))


def problem(line: dict) -> str:
    """Why this control does not run the line; "" if it does. The rest of a line is checked as for the agents' runs."""
    missing = [name for kind, (_, name) in KIND.items() if kind not in line["recipe"]]
    if missing and not line.get("product"):          # (a product's own process has the steps it has)
        return f"the lab's process has every step, and this line leaves out {', '.join(missing).lower()}"
    if any(m.get("faultEvery") for m in line["modules"]):       # D62, D66
        return ("after a fault this control leaves the vial on its shuttle for an operator to see to, and no operator is simulated: "
                "take the modules' faults away")
    return ""


def describe(lab: dict, line: dict) -> dict:
    """{"shells": {id: shell}, "submodels": {id: submodel}, "modules": {the line's module id: AAS idShort}, "ends": [AAS idShort],
    "process": id} of ``line`` (what a line is: ``aaspire_mas.baby.simulate``), from the lab's AASs (``lab.read``)."""
    shells = {s["id"]: copy.deepcopy(s) for s in lab["shells"]}
    submodels = copy.deepcopy(lab["submodels"])
    of = lambda name, submodel: submodels[f"{AAS}{name}/submodels/{submodel}"]

    def drop(name):
        shell = shells.pop(AAS + name)
        for r in shell.get("submodels", []):
            submodels.pop(r["keys"][-1]["value"], None)

    # Learned at the lab's line: what a claim and a release take holds here too (the calls' own time); how long its
    # modules' steps and its shuttles' moves take does not.
    for submodel in submodels.values():
        if submodel["idShort"] != "Variables":
            continue
        for learned in [e for e in submodel.get("submodelElements", []) if e.get("idShort") == "LearnedVariables"]:
            learned["value"] = [e for e in learned["value"] if e["idShort"] in ("Occupying", "Releasing", "Dismissing")
                                or (line.get("landing") and e["idShort"] in ("Landing", "Levitating"))]
            if not learned["value"]:
                submodel["submodelElements"].remove(learned)

    duration = child(of("LoadingModule", "CapabilityDescription"), "ModuleControl", "Occupying", "CapabilityRelations", "Duration")

    def takes(name, capability, seconds):
        relations = child(of(name, "CapabilityDescription"), "OfferedCapabilities", capability, "CapabilityRelations")
        mine = copy.deepcopy(duration)
        number(mine, Value=seconds)
        relations["value"] = [e for e in relations["value"] if e.get("idShort") != "Duration"] + [mine]

    def stands(name, at):
        coordinates = child(of(name, "Variables"), "Measurements", "Coordinates")
        known = {e["idShort"] for e in child(of(name, "Variables"), "Knowledge")["value"]}
        point = next(f["idShort"] for f in coordinates["value"] if f"{f['idShort']}X" in known)     # where the vial is served
        x, y, yaw = place(at)
        number(child(coordinates, "ModuleBase"), X=x, Y=y, Z=0, Roll=0, Pitch=0, Yaw=yaw)
        number(child(coordinates, point), X=0, Y=0, Roll=0, Pitch=0, Yaw=0)

    modules, used = {}, {}
    for m in line["modules"]:
        base, _ = KIND[m["kind"]]
        used[m["kind"]] = n = used.get(m["kind"], 0) + 1
        modules[m["id"]] = base if n == 1 else f"{base}{n}"
    hierarchy = child(of(LINE, "HierarchicalStructures"), "EntryNode")
    for m in line["modules"]:                       # the copies first, from the module as published
        name, base = modules[m["id"]], KIND[m["kind"]][0]
        if name == base:
            continue
        shell = copied(shells[AAS + base], base, name)
        shells[shell["id"]] = shell
        for r in lab_submodels(shells[AAS + base]):
            if r in submodels:
                submodel = copied(submodels[r], base, name)
                submodels[submodel["id"]] = submodel
        hierarchy["statements"] += [copied(s, base, name) for s in list(hierarchy["statements"]) if s["idShort"] in (base, f"HasPart_{base}")]
    for m in line["modules"]:
        stands(modules[m["id"]], m["dock"])
        takes(modules[m["id"]], KIND[m["kind"]][1], m["seconds"])
    for kind, (base, _) in KIND.items():            # a module the line has none of: its product has no such step
        if kind not in used and AAS + base in shells:
            drop(base)
            hierarchy["statements"] = [s for s in hierarchy["statements"] if s["idShort"] not in (base, f"HasPart_{base}")]
    # The ends, where the agents' shuttles may stand turned as they like: as the way on needs them.
    first = next(m for k in line["recipe"][:1] for m in line["modules"] if m["kind"] == k)
    last = next(m for k in line["recipe"][-1:] for m in line["modules"] if m["kind"] == k)
    ends = line.get("ends") or {"Infeed": [120, 120, first["dock"][2]], "Outfeed": [600, 120, last["dock"][2]]}
    # A rejected vial leaves where the others do, as in the agents' runs: the line has one Outfeed.
    at_ends = [(n, skill, at, line.get(time, 2)) for n, skill, at, time in ENDS if AAS + n in shells]
    for name, skill, at, seconds in at_ends:
        stands(name, ends[at])
        takes(name, skill, seconds)

    # The shuttles: as many as the line has, each a copy of the first where the lab has fewer.
    table = child(of(TABLE, "HierarchicalStructures"), "EntryNode")
    lab_shuttles = sorted(n for n in (s["idShort"] for s in shells.values()) if n.startswith("PlanarShuttle") and n[13:].isdigit())
    for name in lab_shuttles:
        if int(name[13:]) > line["shuttles"]:
            drop(name)
            table["statements"] = [s for s in table["statements"] if s["idShort"] not in (name, f"HasPart_{name}")]
    for k in range(len(lab_shuttles) + 1, line["shuttles"] + 1):
        name, base = f"PlanarShuttle{k}", "PlanarShuttle1"
        shell = copied(shells[AAS + base], base, name)
        shells[shell["id"]] = shell
        for r in lab_submodels(shells[AAS + base]):
            if r in submodels:
                submodel = copied(submodels[r], base, name)
                submodels[submodel["id"]] = submodel
        table["statements"] += [copied(s, base, name) for s in table["statements"] if s["idShort"] in (base, f"HasPart_{base}")]
    for k in range(1, line["shuttles"] + 1):
        does = child(of(f"PlanarShuttle{k}", "CapabilityDescription"), "AuxiliaryCapabilities")
        if not line.get("landing"):                 # the shuttles stay up: the call's own time
            for name in ("Landing", "Levitating"):
                number(child(does, name, "CapabilityRelations", "Duration"), Value=0.1)
        if line.get("motion"):
            drives(child(does, "MoveToPosition", "PropertySet"), line["motion"])
    return {"shells": shells, "submodels": submodels, "modules": modules, "ends": [name for name, *_ in at_ends],
            "process": lab["process"]}


def drives(properties: dict, motion: dict) -> None:
    """A shuttle's speeds as its AAS gives them: how fast it turns as the mean over a quarter turn, speeding up included."""
    for name, key in (("Speed", "speed"), ("Acceleration", "accel")):
        if key in motion:
            number(child(properties, name), Value=motion[key])
    if "turnSpeed" in motion and "turnAccel" in motion:
        speed, accel, turn = motion["turnSpeed"], motion["turnAccel"], math.pi / 2
        seconds = turn / speed + speed / accel if turn > speed ** 2 / accel else 2 * math.sqrt(turn / accel)
        number(child(properties, "RotationSpeed"), Value=round(90.0 / seconds, 1))


def answers(submodels: dict) -> dict:
    """{(AAS idShort, skill): the outputs its Start declares}."""
    found = {}
    for id_, submodel in submodels.items():
        if submodel.get("idShort") == "Skills":
            for skill in submodel.get("submodelElements", []):
                try:
                    start = child(skill, "Start", "Start")
                except (StopIteration, AttributeError, TypeError):       # (no skill, or one without a Start)
                    continue
                found[(id_.split("/aas/")[1].split("/")[0], skill["idShort"])] = \
                    {v["value"]["idShort"] for v in start.get("outputVariables") or []}
    return found


def lab_submodels(shell):
    return [r["keys"][-1]["value"] for r in shell.get("submodels", [])]


def places(env: dict) -> list[tuple[str, str, float]]:
    """The absolute coordinates of the line's places, (subject, X or Y or Yaw, value), as modreg seeds them in the store."""
    frames = {}
    for submodel in env["submodels"].values():
        if submodel["idShort"] != "Variables":
            continue
        try:
            coordinates = child(submodel, "Measurements", "Coordinates")
        except StopIteration:
            continue
        for frame in coordinates["value"]:
            values = {e["idShort"]: e for e in frame["value"]}
            keys = values["RelativeTo"]["value"]["keys"] if values.get("RelativeTo", {}).get("value") else None
            frames[(submodel["id"], frame["idShort"])] = (
                (keys[0]["value"], keys[-1]["value"]) if keys else None,
                {n: float(values[n]["value"]) for n in ("X", "Y", "Yaw") if n in values and values[n].get("value") is not None},
                "XSource" in values)

    def absolute(key, seen=()):
        parent, own, live = frames[key]
        if live or key in seen:
            return None
        x, y, yaw = own.get("X", 0.0), own.get("Y", 0.0), own.get("Yaw", 0.0)
        if parent is None or parent not in frames:
            return x, y, yaw
        above = absolute(parent, (*seen, key))
        if above is None:
            return None
        a = math.radians(above[2])
        return (above[0] + x * math.cos(a) - y * math.sin(a), above[1] + x * math.sin(a) + y * math.cos(a),
                (above[2] + yaw + 180.0) % 360.0 - 180.0)

    found = []
    for (submodel, frame) in frames:
        if frame in ("ModuleBase", "TableBase", "Mount", "Mover"):
            continue
        at = absolute((submodel, frame))
        if at:
            found += [(f"{submodel}#Measurements.Coordinates.{frame}", n, v) for n, v in zip(("X", "Y", "Yaw"), at)]
    return found


