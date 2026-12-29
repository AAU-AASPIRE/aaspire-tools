"""A line program's specification made from the AASs: the process graph says what happens to a unit, the modules' AASs and the
line's configuration who does it and where. The agents (aaspire-mas) and the central control (modorder) follow the same graph
with the same modules; here it becomes blocks and lines (``modgen.line``).

    python -m modgen.lineaas order.json modules.json --into cell/lines/aseptic.yaml       # its process and stations, anew
    python -m modgen.lineaas Order0014Process --server http://localhost:8081 --configuration line.json -o other.yaml

What is taken from where:

- **the flow** from the Process AAS's graph (``lineflow.flow``), with every outcome its edges name. An outcome a skill reports
  though the graph says nothing about it (a vial that did not pass) and a skill that failed lead to a step that takes the unit
  off, whoever offers Rejecting, as the agents do it;
- **the stations** of a step: the modules on the line whose offered capability meets the one the product's step requires
  (``modreg.match``), of those a role's ``Only`` leaves. The skill is the one that realizes it;
- **the values** of a step's skill: the required property of the same meaning (FillVolume: Volume), then the inputs the graph
  binds, by their name. The weights a fill may have are the product's (FillWeight, or FillVolume give or take
  AbsoluteFillError);
- **where a module stands**: its point (ProcessingPoint, or a robot's PlacePoint or PickPoint) in the planar table's frame; a
  shuttle there faces the module, at a robot's as it comes from the step before (as it goes on, where it is loaded);
- **the configuration**: a LineConfiguration AAS (each module at one of the line's places), or a line as the web UI's
  simulation has it (JSON: ``modules`` with ``id`` and ``dock``, ``shuttles``). Without one the modules are where their AASs say.

The file it goes into keeps what no AAS says: the program's name, its targets, the addresses there, and the waiting places as
long as the modules stand where they stood; otherwise planar-controller chooses them.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
import urllib.parse

import yaml

from modreg import frames
from modreg.match import Capability, canonical, evaluate, meanings, offered, required
from modsync.aasjson import at, children, submodel

from .lineflow import HANDLING, OUTCOMES, REJECTED, REJECTING, UNFINISHED, UNLOADING, Step, flow, local
from .linespec import ENDS, MOST, LineSpec, line_spec

MEANS = "https://smartproductionlab.aau.dk/semantics/"
POINTS = ("ProcessingPoint", "PlacePoint", "PickPoint", "TransferPoint")        # where a shuttle stands, in the order looked for
LOADING = "Loading"
NEST = 25                                       # places of a nest: what a module's Slot counts to
KEEP = (LOADING, UNLOADING, REJECTING)          # after one of these failed only a person can tell where the unit is
PLANAR = Path(__file__).resolve().parents[2] / "planar-controller"


def shell(env: dict) -> dict:
    return env["assetAdministrationShells"][0]


def name_of(env: dict) -> str:
    """A module as people name it: its AAS's idShort without Module (Stoppering2)."""
    return re.sub(r"(Module)?(AAS)?$", "", shell(env)["idShort"]) or shell(env)["idShort"]


@dataclass
class Station:
    """A module of the line: its AAS, its specification's name, and its dock (rz None: turned any way)."""
    name: str
    env: dict
    spec: str
    dock: tuple[float, float, float | None]


@dataclass
class Derived:
    """The specification's data, and what somebody should know about how it came about."""
    data: dict
    notes: list[str] = field(default_factory=list)

    def spec(self) -> LineSpec:
        return line_spec(self.data)


# ---------------------------------------------------------------------------------------- the modules and where they stand

def spec_names() -> dict[str, str]:
    """The cell's modules: an AAS's idShort (the specification's ``project``) -> the specification's name."""
    from . import SPECS
    found = {}
    for path in [*SPECS.glob("*.yaml"), *(SPECS / "combined").glob("*.yaml"), *(SPECS / "python").glob("*.yaml")]:
        found.setdefault((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("project"), path.stem)
    return found


def _named(env: dict, kinds) -> str | None:
    """The env's coordinate of the first of these meanings."""
    there = frames.coordinates(env)
    return next((n for kind in kinds for n, c in there.items() if MEANS + kind in meanings(c)), None)


def _held(envs: list[dict]) -> frames.Pose | None:
    """Where a shuttle holds the product, off its centre, where the shuttles' AASs say so (the coordinate ``Mount``)."""
    for env in envs:
        if "/Shuttle" in str(shell(env).get("assetInformation", {}).get("assetType")) and (name := _named(env, ["Mount"])):
            pose = frames.pose_of(frames.coordinates(env)[name])
            if any(pose.position[:2]) or pose.heading:
                return pose
    return None


def dock(envs: list[dict], env: dict) -> tuple[float, float, float | None] | None:
    """Where a shuttle stands at the module, in the table's frame (mm, degrees); None where the AASs do not place it there."""
    root = next(((shell(e)["idShort"], n) for e in envs if (n := _named(e, ["TableBase"]))), None)
    point, name = _named(env, POINTS), shell(env)["idShort"]
    if root is None or point is None:
        return None
    try:
        pose = frames.relative(envs, root, (name, point))
        base = frames.relative(envs, root, (name, "ModuleBase")).heading
    except (KeyError, ValueError, StopIteration):
        return None
    found = frames.coordinates(env)[point]
    if frames.pose_of(found).heading and (held := _held(envs)) is not None:       # the point is the product's, not the shuttle's
        pose = pose @ held.inverse()
        return round(pose.position[0], 3) + 0.0, round(pose.position[1], 3) + 0.0, 180.0 - (180.0 - pose.heading) % 360.0
    x, y = (round(v, 3) + 0.0 for v in pose.position[:2])
    if MEANS + "ProcessingPoint" not in meanings(found):
        return x, y, None                                                         # a robot's corner: turned any way
    turned = (base + 90.0 + 180.0) % 360.0 - 180.0                                # it faces the side the module stands on
    return x, y, next((rz for rz in (0.0, 90.0, 180.0, -90.0) if abs((turned - rz + 180.0) % 360.0 - 180.0) < 1.0), None)


def stations_of(envs: list[dict], configuration: dict | None, notes: list[str]) -> list[Station]:
    """The modules on the line, each at its dock: as ``configuration`` has them, else as their AASs say."""
    specs = spec_names()
    given = {m["id"].replace(" ", ""): m for m in (configuration or {}).get("modules") or [] if isinstance(m, dict)}
    ends = {"Loading": "Infeed", "Unloading": "Outfeed", "Rejecting": "Reject"}
    moved = (configuration or {}).get("ends") or {}
    found = []
    for env in envs:
        if "/Resource/Module" not in str(shell(env).get("assetInformation", {}).get("assetType")) or not offered(env):
            continue
        name, spec = name_of(env), specs.get(shell(env)["idShort"])
        if spec is None:
            if not shell(env)["idShort"].startswith("PlanarShuttle"):
                notes.append(f"{shell(env)['idShort']} is left out: the cell has no specification of it (project {shell(env)['idShort']})")
            continue
        place = given.pop(name, None)
        if configuration is not None and place is None and name not in ends:
            continue                                                              # not on the line in this configuration
        at_table = tuple(place["dock"]) if place else tuple(moved[ends[name]]) if ends.get(name) in moved else dock(envs, env)
        if at_table is None:
            notes.append(f"{shell(env)['idShort']} is left out: its AAS does not place it at the table")
            continue
        found.append(Station(name, env, spec, tuple(at_table)))
    if given:
        raise ValueError(f"the configuration has {', '.join(sorted(given))}, of which there is no AAS")
    return found


def configured(envs: list[dict], configuration: dict | None) -> tuple[list[dict], dict | None]:
    """The line as ``configuration`` has it: a LineConfiguration AAS puts the modules at the line's places (into copies of their
    AASs), a line of the simulation is looked at module by module (``stations_of``)."""
    if configuration is None or "assetAdministrationShells" not in configuration:
        return envs, configuration
    from modorder.changeover import configuration as read, laid_out, movable, places, storage
    chosen = read(shell(configuration), configuration["submodels"])
    if chosen is None:
        raise ValueError(f"{shell(configuration)['idShort']} is no line configuration")
    away = storage(places(envs, chosen["line"]))
    return laid_out(envs, chosen["line"], {m: chosen["modules"].get(m, away) for m in movable(envs)}), None


# ---------------------------------------------------------------------------------------- what a step asks for

def requirement(process, envs: list[dict]) -> Capability:
    """What a step of the graph requires: the capability of the product's step it refines, else its meaning alone."""
    if process.refines and "#" in process.refines:
        held_in, _, path = process.refines.partition("#")
        steps = next((s for e in envs for s in e["submodels"] if s.get("id") == held_in), None)
        for ref in children(at(at(steps, *path.split(".")), "RequiredCapabilities")):
            found = required(ref.get("value"), envs)
            if canonical(process.capability) in found.meanings:
                return found
    return Capability(local(process.capability), [canonical(process.capability)])


def offers(station: Station, asked: Capability) -> str | None | list[str]:
    """The skill with which a module does what is asked: its name, or why it does not (None: it offers nothing of the kind)."""
    against, found = [], []
    for candidate in evaluate(asked, offered(station.env), narrower=True):
        missing = [c.reason for c in candidate.checks if c.status != "match" and c.why != "undescribed"]
        skills = [k["keys"][-1]["value"] for k in candidate.capability.realized_by]
        built = [s for s in skills if (at(submodel(station.env, "Skills"), s, "Deployment") or {}).get("value") != "Described"]
        if missing or not built:
            against += missing or [f"no skill realizes {candidate.capability.name} yet"]
        else:
            found.append((not candidate.exact, built[0]))
    return min(found)[1] if found else against or None


def values(station: Station, skill: str, asked: Capability, process) -> dict[str, float]:
    """The skill's parameters: the required value of the same meaning, then what the graph binds by name."""
    wanted = {p.meaning: float(p.value) for p in asked.properties if p.kind == "value" and _number(p.value)}
    bound = {i.name: float(i.value) for i in (process.binding.inputs if process.binding else ()) if _number(i.value)}
    found = {}
    for variable in (at(submodel(station.env, "Skills"), skill, "Start", "Start") or {}).get("inputVariables") or []:
        pin = variable["value"]
        meant = next((wanted[m] for m in meanings(pin) if m in wanted), bound.get(pin["idShort"]))
        if meant is not None:
            found[pin["idShort"]] = meant
    return found


def _number(text) -> bool:
    try:
        float(text)
    except (TypeError, ValueError):
        return False
    return True


def weights(asked: Capability) -> tuple[float, float] | None:
    """What a unit's fill may weigh (g): the product's FillWeight, else its FillVolume give or take AbsoluteFillError."""
    said = {local(p.meaning): p for p in asked.properties}
    if (range_ := said.get("FillWeight")) is not None and _number(range_.min) and _number(range_.max):
        return float(range_.min), float(range_.max)
    volume, off = said.get("FillVolume"), said.get("AbsoluteFillError")
    off = None if off is None else off.max or off.value
    if volume is None or not _number(volume.value) or not _number(off):
        return None
    density = float(said["Density"].value) if "Density" in said and _number(said["Density"].value) else 1.0
    return tuple(round((float(volume.value) + d) * density, 6) for d in (-float(off), float(off)))


def conditions(outcomes: list[str], limits: tuple[float, float] | None, name: str) -> dict[str, dict]:
    """Each outcome with the result that tells it; the last holds when none before it does."""
    found = {}
    for outcome in outcomes[:-1]:
        if outcome in OUTCOMES[0]:
            found[outcome] = {"result": "Passed", "least": 1.0}
        elif limits is None:
            raise ValueError(f"{name}: goes on by {', '.join(outcomes)}, but the product does not say what it may weigh (FillWeight)")
        else:
            found[outcome] = {"result": "FillWeight", "most": limits[0]} if outcome == "Underfilled" else \
                {"result": "FillWeight", "least": limits[0], "most": limits[1]}
    return {**found, outcomes[-1]: {}}


# ---------------------------------------------------------------------------------------- the specification

def derive(envs: list[dict], process: str, base: dict, configuration: dict | None = None) -> Derived:
    """``base`` (a line specification's data) with the stations, the process and the table the AASs ``envs`` give for the
    process graph of the AAS ``process`` (its idShort or id)."""
    from modplan.execution import read_graph

    notes: list[str] = []
    its = next((e for e in envs if process in (shell(e)["idShort"], shell(e)["id"])), None)
    if its is None:
        raise ValueError(f"no AAS {process}")
    graph = read_graph(its).graph
    if graph is None:
        raise ValueError(f"{process} has no process graph")
    envs, configuration = configured(envs, configuration)
    there = stations_of(envs, configuration, notes)
    asked = {p: requirement(n, envs) for p, n in graph.processes.items() if local(n.capability) not in HANDLING}

    # Who can do each step. The steps of one skill share their stations, so a station does all of them or none.
    who: dict[str, dict[str, str]] = {}
    for p, wanted in asked.items():
        only = graph.roles[r].only if (b := graph.processes[p].binding) and (r := b.role) in graph.roles else ()
        said = {s.name: offers(s, wanted) for s in there if not only or shell(s.env)["id"] in only or shell(s.env)["idShort"] in only}
        who[p] = {s: skill for s, skill in said.items() if isinstance(skill, str)}
        if not who[p]:
            against = "; ".join(f"{s}: {', '.join(why)}" for s, why in said.items() if why)
            raise ValueError(f"{p.rsplit('/', 1)[-1]}: no module on the line offers {wanted.name}" + (f" ({against})" if against else ""))
    chosen: dict[str, str] = {}                                                   # process -> its skill
    pools: dict[str, list[str]] = {}
    for p, can in who.items():
        chosen[p] = skill = next(iter(can.values()))
        its_own = [s for s, k in can.items() if k == skill]
        pools[skill] = [s for s in pools.get(skill, its_own) if s in its_own]
        if not pools[skill]:
            raise ValueError(f"{skill}: no module can do every step that needs it")
    for skill, names in pools.items():
        if len(names) > MOST:
            notes.append(f"{skill}: {', '.join(names[MOST:])} left out, a pool has {MOST} places")
            del names[MOST:]
    at_line = {s.name: s for s in there}

    def path(process) -> str:
        return next(p for p, n in graph.processes.items() if n is process)

    def judged(process) -> tuple[str, ...]:
        """What a skill reports though no edge of the graph asks for it."""
        p = path(process)
        results = _results(at_line[pools[chosen[p]][0]], chosen[p])
        if "Passed" in results:
            return OUTCOMES[0]
        return ("InTolerance", "OutOfTolerance") if "FillWeight" in results and weights(asked[p]) else ()

    steps = flow(graph, judged)
    ends = dict(zip(("good", REJECTED), ENDS))
    off = next((s.name for s in steps if local(s.process.capability) == REJECTING and [to for _, to in s.then] == [REJECTED]), None)
    if off is None:                                                               # the graph has none: whoever offers it
        wanted = Capability(REJECTING, [MEANS + REJECTING])
        can = {s.name: skill for s in there if isinstance(skill := offers(s, wanted), str) and all(s.name not in names for names in pools.values())}
        if can:
            off = REJECTING
            pools[next(iter(can.values()))] = [s for s, k in can.items() if k == next(iter(can.values()))][:MOST]
            notes.append(f"{shell(its)['idShort']} takes no unit off: one that did not pass, or whose step failed, goes to {next(iter(can))}")
    lines = []
    for step in steps:
        lines.append(_line(step, path(step.process), asked, chosen, pools, at_line, off, ends))
    if off == REJECTING and all(s.name != off for s in steps):
        lines.append({"step": off, "skill": next(k for k, names in pools.items() if names == list(can)[:MOST]), "stations": list(can)[:MOST], "next": REJECTED})
    if off is None and any(s.get("failed") is None and s["skill"] not in KEEP for s in lines):
        notes.append("nobody on the line takes a unit off: a shuttle whose step fails stands still until a person comes")
    for skill, names in pools.items():
        parts = {str(p.value) for q, k in chosen.items() if k == skill for p in asked[q].properties if local(p.meaning) == "Component"}
        if len(parts) > 1 and len(names) == 1:
            notes.append(f"{skill}: {len(parts)} steps put different parts in at {names[0]}, which is loaded with one at a time")

    used = [s for s in dict.fromkeys(x for line in lines for x in line["stations"])]
    before = {name: tuple(map(float, s["dock"])) for name, s in (base.get("stations") or {}).items()}
    open_ = {s: at_line[s].dock for s in used}                                    # one that has not moved stays turned as it is
    docks = turned({s: before[s] if d[2] is None and before.get(s, ())[:2] == d[:2] else d for s, d in open_.items()}, lines)
    table = dict(base["table"])
    table["shuttles"] = min(MOST, int((configuration or {}).get("shuttles") or table.get("shuttles") or 1))
    if before != {s: tuple(map(float, d)) for s, d in docks.items()} or len(table.get("parking") or {}) < table["shuttles"]:
        table["parking"], tight = waiting(docks, table["shuttles"])
        notes += tight
    data = {**{k: v for k, v in base.items() if k not in ("batch", "reject")}, "follows": shell(its)["idShort"], "table": table,
            "stations": {}, "process": lines}
    for s in used:
        old = (base.get("stations") or {}).get(s, {})
        data["stations"][s] = {"module": at_line[s].spec, "endpoints": old.get("endpoints") or endpoints(at_line[s], data, base), "dock": _short(docks[s]),
                               **{k: v for k, v in old.items() if k not in ("module", "endpoints", "dock", "counts")}}
        if "Slot" in _inputs(at_line[s], next(line["skill"] for line in lines if s in line["stations"])):
            data["stations"][s]["counts"] = old.get("counts") or {"Slot": NEST}
    return Derived(data, notes)


def _inputs(station: Station, skill: str) -> list[str]:
    return [v["value"]["idShort"] for v in (at(submodel(station.env, "Skills"), skill, "Start", "Start") or {}).get("inputVariables") or []]


def _results(station: Station, skill: str) -> set[str]:
    return {v["value"]["idShort"] for v in (at(submodel(station.env, "Skills"), skill, "Start", "Start") or {}).get("outputVariables") or []}


def _line(step: Step, p: str, asked, chosen, pools, at_line, off: str | None, ends: dict) -> dict:
    """A step of the flow as the specification has it."""
    skill, stations = chosen[p], pools[chosen[p]]
    line = {"step": step.name, "skill": skill, "stations": stations}
    if given := values(at_line[stations[0]], skill, asked[p], step.process):
        line["with"] = {k: _short(v) for k, v in given.items()}

    def leads(to: str) -> str:
        if to == UNFINISHED and off is None:
            raise ValueError(f"{step.name}: a unit can end there unfinished, and nobody on the line takes it off (Rejecting)")
        return off if to == UNFINISHED else ends.get(to, to)
    if len(step.then) == 1:
        line["next"] = leads(step.then[0][1])
    else:
        how = conditions([o for o, _ in step.then], weights(asked[p]), step.name)
        line["outcomes"] = {o: {**{k: _short(v) for k, v in how[o].items()}, "next": leads(to)} for o, to in step.then}
    if off is not None and local(step.process.capability) not in KEEP:
        line["failed"] = off
    if step.landed:
        line["landed"] = True
    if step.process.refines:
        line["refines"] = step.process.refines.rsplit(".", 1)[-1]
    return line


def turned(docks: dict[str, tuple], lines: list[dict]) -> dict[str, tuple[float, float, float]]:
    """How a shuttle is turned at a dock that leaves it open: as at the next one where the unit's way begins, else as at the
    one it comes from, so that it does not turn for nothing."""
    after = {line["step"]: [line.get("next"), *[o["next"] for o in line.get("outcomes", {}).values()], line.get("failed")] for line in lines}
    at_step = {line["step"]: line["stations"] for line in lines}
    found = {s: d for s, d in docks.items() if d[2] is not None}
    for _ in docks:
        for line in lines:
            for s in line["stations"]:
                if s in found:
                    continue
                before = [x for step, to in after.items() if line["step"] in to for x in at_step[step]]
                near = [x for x in (*before, *[y for to in after[line["step"]] for y in at_step.get(to, ())]) if x in found]
                if near:
                    found[s] = (*docks[s][:2], found[near[-1] if before and before[-1] in found else near[0]][2])
    return {s: found.get(s, (*d[:2], 0.0)) for s, d in docks.items()}


def waiting(docks: dict[str, tuple[float, float, float]], shuttles: int) -> tuple[dict[str, list], list[str]]:
    """A waiting place for each shuttle, out of everybody's way, as planar-controller lays the agents' table out, and where the
    docks leave little room."""
    try:
        import planar.autolayout  # noqa: F401
    except ImportError:
        if not PLANAR.exists():
            raise ValueError("the modules have moved: give the shuttles' waiting places (table.parking), or put planar-controller beside this repository") from None
        sys.path.append(str(PLANAR))
    from planar.autolayout import lay_out
    from planar.layout import Layout
    named = {**{s: tuple(d) for s, d in docks.items()}}
    first = next(iter(named))                                                     # where the unit's way begins
    laid = lay_out(Layout(3, 4), {"Infeed": named.pop(first), **named}, shuttles)
    places = [*laid.spec.get("buffers", []), *laid.spec["docks"]["Infeed"].get("queue", [])]
    if len(places) < shuttles:
        raise ValueError(f"no room for {shuttles} shuttles beside these docks: {len(places)} waiting places")
    return {f"Waiting{i}": [*_short(p[:2]), 0] for i, p in enumerate(places[:shuttles], 1)}, [str(p).replace("Infeed", first) for p in laid.problems]


def endpoints(station: Station, data: dict, base: dict) -> dict[str, str]:
    """The address of a module the base does not know: on this computer the next port, else the one its AAS gives."""
    said = str((at(submodel(station.env, "AssetInterfacesDescription"), "interface_opcua", "EndpointMetadata", "base") or {}).get("value") or "")
    given = [e for s in [base["table"], *(base.get("stations") or {}).values(), *data["stations"].values()] for e in s["endpoints"].values()]
    ports = [int(m[1]) for e in given if (m := re.search(r":(\d+)$", e))]
    found = {}
    for target, where in base["targets"].items():
        here = where.get("host") in ("localhost", "127.0.0.1")
        found[target] = f"opc.tcp://localhost:{max(ports) + 1}" if here else (re.match(r"opc\.tcp://[^/]+", said) or [said])[0]
    return found


def _short(value):
    """10.0 as 10, in lists too: as somebody would write it."""
    if isinstance(value, (list, tuple)):
        return [_short(v) for v in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def as_text(derived: Derived, header: str) -> str:
    """The specification's file: one line for a station and for a step."""
    def one(value) -> str:
        return yaml.safe_dump(value, default_flow_style=True, sort_keys=False, width=10_000, allow_unicode=True).strip().removesuffix("\n...")
    data, out = derived.data, [header.rstrip("\n")]
    for key, value in data.items():
        if key in ("table", "stations", "process"):
            continue
        out.append(f"{key}:" + ("\n" + "\n".join(f"  {k}: {one(v)}" for k, v in value.items()) if isinstance(value, dict) else f" {one(value)}"))
    out += ["", "table:", *[f"  {k}: {one(v)}" for k, v in data["table"].items()],
            "", "stations:", *[f"  {k}: {one(v)}" for k, v in data["stations"].items()], "",
            f"# The way of a unit, from {data['follows']}: the good one first, then what turns off it.", "process:",
            *[f"  - {one(step)}" for step in data["process"]]]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------------- reading the AASs

def environments(where: str | Path) -> list[dict]:
    """The AASs of a file (one environment, a list, or ``{"envs": [...]}``) or of a folder of them, one shell each."""
    path = Path(where)
    if path.is_dir():
        return [e for f in sorted(path.glob("*.json")) for e in environments(f)]
    read = json.loads(path.read_text(encoding="utf-8"))
    given = read if isinstance(read, list) else read.get("envs") or [read]
    found = []
    for env in given:
        for one in env["assetAdministrationShells"]:
            its = {r["keys"][-1]["value"] for r in one.get("submodels") or []}
            held = [s for s in env["submodels"] if s["id"] in its] if len(env["assetAdministrationShells"]) > 1 else env["submodels"]
            found.append({"assetAdministrationShells": [one], "submodels": held})
    return found


def from_server(url: str) -> list[dict]:
    """Every AAS of a server (BaSyx' repositories, as the modules' registration writes them)."""
    import base64
    import urllib.request

    def get(path: str, **query):
        full = f"{url.rstrip('/')}/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        with urllib.request.urlopen(urllib.request.Request(full, headers={"Accept": "application/json"}), timeout=30) as answer:
            return json.loads(answer.read())

    def everything(path: str):
        cursor, more = None, True
        while more:
            page = get(path, limit=100, **({"cursor": cursor} if cursor else {}))
            yield from page.get("result", [])
            cursor = (page.get("paging_metadata") or {}).get("cursor")
            more = bool(cursor)
    encoded = lambda i: base64.urlsafe_b64encode(i.encode()).decode().rstrip("=")                    # noqa: E731
    found = []
    for one in everything("shells"):
        held = []
        for ref in one.get("submodels") or []:
            try:
                held.append(get(f"submodels/{encoded(ref['keys'][-1]['value'])}"))
            except OSError:
                continue
        found.append({"assetAdministrationShells": [one], "submodels": held})
    return found


def main():
    parser = argparse.ArgumentParser(description="Make a line program's specification from the AASs: " + __doc__.splitlines()[0].partition(": ")[2])
    parser.add_argument("process", help="the Process AAS (its idShort or id), or a file with it: the first one there with a process graph")
    parser.add_argument("aas", nargs="*", type=Path, help="files or folders with the AASs of the modules, the table and the product (JSON)")
    parser.add_argument("--server", help="... or an AAS server that has them")
    parser.add_argument("--configuration", type=Path, help="which modules stand where: a LineConfiguration AAS, or a line of the web UI's simulation (JSON)")
    parser.add_argument("--into", type=Path, help="the line specification to bring up to date (default: the cell's)")
    parser.add_argument("-o", "--out", type=Path, help="write another file instead")
    args = parser.parse_args()
    from . import LINES
    into = args.into or LINES / "aseptic.yaml"
    envs = [e for path in args.aas for e in environments(path)] + (from_server(args.server) if args.server else [])
    process = args.process
    if Path(process).suffix == ".json":
        envs, process = with_process(envs, process)
    text = into.read_text(encoding="utf-8")
    configuration = json.loads(args.configuration.read_text(encoding="utf-8")) if args.configuration else None
    derived = derive(envs, process, yaml.safe_load(text), configuration)
    derived.spec()                                                                # it fits, or says why not
    for note in derived.notes:
        print(note, file=sys.stderr)
    (args.out or into).write_text(as_text(derived, text[:re.search(r"^\w", text, re.M).start()]), encoding="utf-8", newline="\n")
    print(f"{args.out or into}: {' - '.join(s['step'] for s in derived.data['process'])}")


def with_process(envs: list[dict], path: str | Path) -> tuple[list[dict], str]:
    """``envs`` and the AASs of the file ``path`` (an order's process and its product), and the process's name. An AAS that both
    have is ``envs``'s: the line's own modules, not those the order was planned with."""
    more = environments(path)
    process = next((shell(e)["idShort"] for e in more if submodel(e, "ProcessStructures")), None)
    if process is None:
        raise ValueError(f"{path}: no process graph in it")
    has = {shell(e)["id"] for e in envs}
    asked = [e for e in more if shell(e)["idShort"] == process or "/Product" in str(shell(e).get("assetInformation", {}).get("assetType"))]
    return [*envs, *[e for e in asked if shell(e)["id"] not in has]], process


if __name__ == "__main__":
    main()
