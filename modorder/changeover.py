"""The line made ready for an order (plan D85, aaspire-internal's docs/plan-bco.md): the modules where the order needs them, the
others in storage, each loaded with what the order takes of its material.

Three things come together. How the line is (``present``): where each module that can be moved stands, and what it holds, as
the state store has it. Which modules the order is made with (``target``): a line configuration's, chosen from a simulation,
or those that are there. What each of them is to hold (``wanted``): what the order's units take of the part its product's
process uses in that step. ``plan`` has pddl-planner plan from the first to the other two
with what a person does for it (the operator's ChangeoverCapabilities); nothing here says how a module is moved. The plan is
a Process AAS run as any task: what does not wait for anything else is asked of the person at once, to be done in any order.

``after`` says what an order is expected to leave, so that the changeover of the one behind it can be planned before it runs.
A person approves each; it is planned again from the store when its turn comes (``modorder.manager``)."""
from __future__ import annotations

from collections.abc import Iterable
import copy
from dataclasses import dataclass, field
from datetime import date

from aas_model.constants import LINE_CONFIGURATION_TYPE, RESOURCE_TYPE
from modsync.aasjson import at, submodel

from .order import Order
from .planning import LAB, Planned, merged, plan_task, task_skeleton
from .stock import AMOUNT, LOT, LOT_STATUS, MATERIAL, PLACE, TAKEN, Need, _lot_unfit, _meanings, _name, _said, nest_places, too_much

INSTALLED_AT, AMOUNT_WANTED = f"{LAB}InstalledAt", f"{LAB}AmountWanted"
OCCUPIED_BY, AVAILABLE = f"{LAB}OccupiedBy", f"{LAB}Available"
MODULE_PLACE, STORAGE_PLACE = f"{LAB}ModulePlace", f"{LAB}StoragePlace"
CHANGEOVER_SET = "ChangeoverCapabilities"


@dataclass
class Line:
    """How the line is, or is expected to be."""
    places: dict[str, str] = field(default_factory=dict)       # a module that can be moved -> the line's coordinate it is at
    # a module that uses a material up -> material, lot, amount; one that fills a nest -> the free places as its amount, of so many "places"
    holds: dict[str, dict] = field(default_factory=dict)


@dataclass
class Wanted:
    """What a module is to hold for an order; of a module that fills a nest (unit ``PLACE``, no material): the places to be free."""
    material: str | None
    amount: float
    unit: str = ""
    per_order: float = 0.0                      # what the order is expected to take of it
    full: float | None = None                   # of a nest: what it holds once exchanged. It is put in full, not topped up: the module counts its places

    def asked(self, has: dict | None, lot_barred: bool = False) -> float:
        """How much is to be in it: once it is refilled, all of a nest; otherwise what the order takes."""
        return self.full if self.full is not None and self.short(has, lot_barred) else self.amount

    def short(self, has: dict | None, lot_barred: bool = False) -> bool:
        """Whether something is to be done, where it holds ``has``."""
        has = has or {"material": None, "amount": 0.0}
        return lot_barred or has["amount"] < self.amount or (has["material"] if has["amount"] > 0 else None) != self.material


def _id(env: dict) -> str:
    return env["assetAdministrationShells"][0]["id"]


def _env(envs: list[dict], aas: str | None) -> dict | None:
    return next((e for e in envs if _id(e) == aas), None)


def _value(env: dict, *path: str) -> str | None:
    found = (at(submodel(env, "Parameters"), *path) or {}).get("value")
    return found if isinstance(found, str) and found else None


# ── The places ───────────────────────────────────────────────────────────────

def places(envs: list[dict], line: str) -> dict[str, dict]:
    """Where a module of ``line`` can be: each coordinate that is a place for one, or the storage, by its idShort: ``iri`` as the
    state store names it, whether it is the ``storage``, and its ``pose``."""
    env = _env(envs, line)
    variables = submodel(env, "Variables") if env else None
    coordinates = (at(variables, "Measurements", "Coordinates") or {}).get("value") if variables else None
    found = {}
    for c in coordinates or []:
        kinds = set(_meanings(c))
        if kinds & {MODULE_PLACE, STORAGE_PLACE}:
            pose = {e["idShort"]: e.get("value") for e in c.get("value") or [] if e.get("idShort") in ("X", "Y", "Yaw")}
            found[c["idShort"]] = {"iri": f"{variables['id']}#Measurements.Coordinates.{c['idShort']}",
                                   "storage": STORAGE_PLACE in kinds, "pose": pose}
    return found


def storage(where: dict[str, dict]) -> str | None:
    return next((name for name, p in where.items() if p["storage"]), None)


def said_place(name: str) -> str:
    return name.removeprefix("Place_")


def movable(envs: list[dict]) -> dict[str, str]:
    """The modules that can be moved, each with where its AAS says it is (Parameters/Installation/Place)."""
    return {_id(e): _value(e, "Installation", "Place") or "" for e in envs
            if at(submodel(e, "Parameters"), "Installation") is not None}


def in_storage(envs: list[dict], line: str | None) -> set[str]:
    """The modules of ``line`` that are in its storage: switched off, and serving no order."""
    away = {p["iri"] for p in places(envs, line).values() if p["storage"]} if line else set()
    return {m for m, place in movable(envs).items() if place in away} if away else set()


def on_the_line(envs: list[dict], line: str | None) -> list[dict]:
    """The line as it stands: ``envs`` without the modules in its storage."""
    away = in_storage(envs, line)
    return [e for e in envs if _id(e) not in away]


def laid_out(envs: list[dict], line: str, target: dict[str, str]) -> list[dict]:
    """The line as ``target`` has it (module -> the line's coordinate), for an order planned on it before it is so: the modules
    in storage left out, the others with their base and their Installation there, in copies."""
    where, found = places(envs, line), []
    for env in envs:
        place = where.get(target.get(_id(env), ""))
        if place is None:
            found.append(env)
        elif not place["storage"]:
            env = copy.deepcopy(env)
            put_at(env, place)
            found.append(env)
    return found


def put_at(env: dict, place: dict, when: str | None = None, by: str | None = None) -> list[dict]:
    """Write into a module's AAS that it is at ``place``: its Installation and, on the line, its base's pose. The submodels changed."""
    installation = at(submodel(env, "Parameters"), "Installation")
    _set(installation, "Place", place["iri"])
    if when is not None:
        _set(installation, "PlacedAt", when)
        _set(installation, "PlacedBy", by or "")
    changed = [submodel(env, "Parameters")]
    base = at(submodel(env, "Variables"), "Measurements", "Coordinates", "ModuleBase")
    if not place["storage"] and base is not None:
        for axis, value in place["pose"].items():
            _set(base, axis, value)
        changed.append(submodel(env, "Variables"))
    return changed


def _set(parent: dict, name: str, value) -> None:
    found = next((e for e in parent.get("value") or [] if e.get("idShort") == name), None)
    if found is None:
        raise ValueError(f"{parent.get('idShort')} has no {name}")
    found["value"] = "" if value is None else str(value)


# ── The configurations ───────────────────────────────────────────────────────

def configuration(shell: dict, submodels: list[dict]) -> dict | None:
    """A line configuration read from its AAS: id, idShort, name, line, createdAt, note, modules (module -> the line's
    coordinate); None where it is none."""
    if (shell.get("assetInformation") or {}).get("assetType") != LINE_CONFIGURATION_TYPE:
        return None
    layout = next((sm for sm in submodels if sm.get("idShort") == "LineLayout"), {})
    fields = {e["idShort"]: e for e in layout.get("submodelElements") or []}
    target = lambda e: ((e or {}).get("value") or {}).get("keys") or [{}]                            # noqa: E731
    text = lambda name: (fields.get(name) or {}).get("value")                                        # noqa: E731
    modules = {}
    for item in (fields.get("Modules") or {}).get("value") or []:
        parts = {e["idShort"]: e for e in item.get("value") or []}
        modules[target(parts.get("Module"))[-1].get("value")] = target(parts.get("Place"))[-1].get("value")
    names = {n.get("language"): n.get("text") for n in shell.get("displayName") or []}
    return {"id": shell["id"], "idShort": shell.get("idShort"), "name": names.get("en") or shell.get("idShort"),
            "line": target(fields.get("Line"))[-1].get("value"), "createdAt": text("CreatedAt"), "note": text("Note"),
            "modules": modules}


def target(chosen: dict | None, now: Line, where: dict[str, dict]) -> dict[str, str]:
    """Where every module that can be moved is to be: as the configuration ``chosen`` has it, what it does not name in storage;
    without one where they are."""
    away = storage(where)
    return {m: chosen["modules"].get(m, away) for m in now.places} if chosen else dict(now.places)


def unplaced(now: Line, envs: list[dict]) -> list[str]:
    """The modules that can be moved of which nobody knows where they are: one of them may stand where another is to go."""
    return [f"nobody has said where {_name(m)} is: enter its place, or the storage, on the operator's page" for m in movable(envs) if m not in now.places]


def unfit(chosen: dict, envs: list[dict], line: str) -> list[str]:
    """Why the line cannot be set up as ``chosen`` says."""
    where, can = places(envs, line), movable(envs)
    found = [f"{chosen['name']} is a configuration of {_name(chosen['line'] or 'no line')}, not of {_name(line)}"] \
        if chosen["line"] != line else []
    found += [f"{chosen['name']} has {_name(m)}, which is no module of the line that can be moved" for m in chosen["modules"] if m not in can]
    found += [f"{chosen['name']} has {_name(m)} at {said_place(p or '')}, which is no place of the line" for m, p in chosen["modules"].items()
              if p not in where]
    at_one = list(chosen["modules"].values())
    return found + [f"{chosen['name']} has more than one module at {said_place(p)}" for p in sorted(set(at_one)) if at_one.count(p) > 1]


# ── How it is, what is wanted, what it leaves ────────────────────────────────

def present(envs: list[dict], states: dict[str, dict], line: str) -> Line:
    """How the line is: from the state store; where a module is, from its AAS where the store does not say (yet)."""
    by_iri = {p["iri"]: name for name, p in places(envs, line).items()}
    found = Line()
    for module, said in movable(envs).items():
        values = (states.get(module) or {}).get("values") or {}
        if (name := by_iri.get(values.get(INSTALLED_AT) or said)) is not None:
            found.places[module] = name
    for env in envs:
        if at(submodel(env, "Parameters"), "MaterialLoad") is not None:
            values = (states.get(_id(env)) or {}).get("values") or {}
            material, lot = values.get(MATERIAL), values.get(LOT)
            known = bool(material and lot)          # what is in it of a lot nobody knows may not be used: it is taken out, not filled up
            found.holds[_id(env)] = {"material": material if known else None, "lot": lot if known else None,
                                     "amount": float(values.get(AMOUNT) or 0.0)}
        elif (nest := nest_places(env)) is not None:             # what nobody has counted is not taken to be free
            taken = float((states.get(_id(env)) or {}).get("values", {}).get(TAKEN, nest))
            found.holds[_id(env)] = {"material": None, "lot": None, "amount": max(nest - taken, 0.0), "places": nest}
    return found


def lots(now: Line) -> list[str]:
    return sorted({h["lot"] for h in now.holds.values() if h.get("lot")})


def _each_its_own(needed: list[Need], now: Line | None) -> tuple[list[Need], list[str]]:
    """``needed`` with the modules that could fill roles taking different parts (two fillings with a compound each, D91) given to one
    of them each, one that holds its part already before another; the others are left as they are. And why that cannot be."""
    from .eligibility import _one_each
    shared = {n.module for n in needed for o in needed if o.module == n.module and o.material != n.material}
    if not shared:
        return needed, []
    inside = {m: h.get("material") for m, h in (now.holds if now else {}).items()}
    of = {role: [n for n in needed if n.role == role] for role in dict.fromkeys(n.role for n in needed if n.module in shared)}
    parts = {n.material for mine in of.values() for n in mine}
    given = _one_each({role: [n.module for n in sorted(mine, key=lambda n: (  # its part first, then one that holds no other's
        inside.get(n.module) != n.material, inside.get(n.module) in parts, n.module))] for role, mine in of.items()})
    if given is None:
        return needed, [f"{', '.join(sorted(_name(m) for m in shared))}: not enough to load each of {', '.join(sorted(_name(p) for p in parts if p))} into one"]
    return [n for n in needed if given.get(n.role, n.module) == n.module], []


def wanted(quantity: int, needed: list[Need], now: Line | None = None) -> tuple[dict[str, Wanted], list[str]]:
    """What each module that may fill a role is to hold for ``quantity`` units, and why one cannot. Which of several does how many
    the schedule decides when the order runs, so each is to hold enough for all; what is left over stays in it for the next."""
    needed, reasons = _each_its_own(needed, now)
    found = {}
    sharing = {n.role: sum(1 for o in needed if o.role == n.role) for n in needed}
    for n in needed:
        material = n.material
        if material is None and n.unit != PLACE:
            reasons.append(f"the product's process does not say what {_name(n.module)} uses for it")
            continue
        if why := too_much([n], quantity):
            reasons.append(why)
            continue
        total = round(quantity * (n.amount + n.error), 6)
        found[n.module] = Wanted(material, total, n.unit, total / sharing[n.role], n.capacity if n.nest else None)
    return found, reasons


def after(now: Line, layout: dict[str, str], holds: dict[str, Wanted], lots: Iterable[str] = ()) -> Line:
    """How an order is expected to leave the line: laid out as it needed it, each module holding what it was given or had, less
    what the order takes of it. ``lots``: the modules whose lot may not stay in them."""
    left = Line(dict(layout), {m: dict(h) for m, h in now.holds.items()})
    for module, want in holds.items():
        has = left.holds.setdefault(module, {"material": None, "lot": None, "amount": 0.0})
        stays = has["material"] == want.material and module not in lots
        then = max(has["amount"] if stays else 0.0, want.asked(has, module in lots))
        if has["material"] != want.material:
            has |= {"material": want.material, "lot": None, "amount": 0.0}
        elif module in lots or has["amount"] < want.amount:
            has["lot"] = None                   # topped up from the same lot, or emptied and loaded from another: not known yet
        has["amount"] = round(then - want.per_order, 6)
    return left


def used(now: Line, holds: dict[str, Wanted]) -> Line:
    """What an order that runs is expected to leave: ``now`` less what its units still to come take."""
    left = Line(dict(now.places), {m: dict(h) for m, h in now.holds.items()})
    for module, want in holds.items():
        if module in left.holds:
            left.holds[module]["amount"] = round(max(left.holds[module]["amount"] - want.per_order, 0.0), 6)
    return left


def question(now: Line, layout: dict[str, str], holds: dict[str, Wanted], lots: dict[str, str]) -> tuple:
    """What is to be done, as far as a plan depends on it: the same question has the same plan, though a module holds a few pieces
    more or less than expected. Empty where the line is ready."""
    moved = tuple(sorted((m, now.places.get(m) or "", p) for m, p in layout.items() if now.places.get(m) != p))
    short = []
    for module, want in sorted(holds.items()):
        has = now.holds.get(module) or {"material": None, "amount": 0.0}
        if want.short(has, module in lots):
            short.append((module, want.material, want.asked(has, module in lots), has["material"] if has["material"] and has["amount"] > 0 else "", module in lots))
    return (moved, tuple(short)) if moved or short else ()


def not_as_wanted(asked: tuple) -> list[str]:
    """What of a ``question`` is still open, in words."""
    moved, short = asked or ((), ())
    return [f"{_name(m)} is not known to be {'in storage' if p == 'Storage' else f'at {said_place(p)}'}" for m, _, p in moved] + [
        f"{_name(m)} is not known to hold {round(amount, 3):g} of {_name(material)} from a lot that may be used" if material
        else f"the nest of {_name(m)} is not known to be empty" for m, material, amount, *_ in short]


# ── The plan ─────────────────────────────────────────────────────────────────

def concerned(envs: list[dict], line: str) -> list[dict]:
    """Of the line what a changeover is about: the modules that can be moved or loaded, who does it, the line itself with its
    places, and what is no resource (the parts and their lots, the products)."""
    def kept(env: dict) -> bool:
        kind = (env["assetAdministrationShells"][0].get("assetInformation") or {}).get("assetType") or ""
        parameters = submodel(env, "Parameters")
        return (_id(env) == line or not kind.startswith(RESOURCE_TYPE) or at(parameters, "Installation") is not None
                or at(parameters, "MaterialLoad") is not None or nest_places(env) is not None or at(submodel(env, "CapabilityDescription"), CHANGEOVER_SET) is not None)
    return [e for e in envs if kept(e)]


def people(envs: list[dict]) -> list[str]:
    """Who can change the line over."""
    return [_id(e) for e in envs if at(submodel(e, "CapabilityDescription"), CHANGEOVER_SET) is not None]


def serving(asked: tuple, states: dict[str, dict]) -> list[str]:
    """The modules a ``question`` is about that still serve a task: nobody works on them until that is put right."""
    moved, short = asked or ((), ())
    return [f"{_name(m)} still serves {_name(task)}: put the line right first (its deviation, or free it)"
            for m in sorted({m for m, *_ in (*moved, *short)})
            if (task := ((states.get(m) or {}).get("values") or {}).get(OCCUPIED_BY))]


def _expected(states: dict[str, dict], envs: list[dict], line: str, now: Line, holds: dict[str, Wanted], lots: dict[str, str]) -> dict[str, dict]:
    """The state the changeover is planned from: ``now``, everybody free (at its turn ``serving`` has seen to that), whoever does it
    there to do it."""
    where, found = places(envs, line), {}
    for env in envs:
        module = _id(env)
        values = {p: v for p, v in ((states.get(module) or {}).get("values") or {}).items() if p != OCCUPIED_BY}
        if module in now.places:
            values[INSTALLED_AT] = where[now.places[module]]["iri"]
        if "places" in now.holds.get(module, ()):
            values[TAKEN] = str(now.holds[module]["places"] - now.holds[module]["amount"])
        elif module in now.holds:
            has = now.holds[module]
            for prop, value in ((MATERIAL, has["material"]), (LOT, has["lot"])):
                values.pop(prop, None)
                if value:
                    values[prop] = value
            values |= {AMOUNT: str(has["amount"]), AMOUNT_WANTED: str(float(holds[module].asked(has, module in lots))) if module in holds else "0.0"}
        if AVAILABLE in values or module in people(envs):
            values[AVAILABLE] = "true"
        found[module] = {"values": values}
    return found


def barred_lots(now: Line, holds: dict[str, Wanted], envs: list[dict], lot_states: dict[str, dict], today: date | None = None) -> dict[str, str]:
    """The lots that may not stay in their module though the part is the right one: module -> lot (not released, expired)."""
    found = {}
    for module, want in holds.items():
        has = now.holds.get(module) or {}
        if has.get("lot") and has.get("material") == want.material and has["amount"] > 0 and _lot_unfit(
                has["lot"], ((lot_states.get(has["lot"]) or {}).get("values") or {}).get(LOT_STATUS), _env(envs, has["lot"]),
                want.material, today or date.today()):
            found[module] = has["lot"]
    return found


SAID = {"MountModule": "Put {module} at {place} and start it", "DismountModule": "Stop {module} and take it from {place} to the storage",
        "Replenish": "Load {module} with {material}: at least {amount} in it", "RemoveMaterial": "Take what is left of {material} out of {module}",
        "EmptyNest": "Empty the nest of {module}, or put an empty one in"}
A_NEST = "Load {module} with {material}: a full nest, {amount}"         # where the module counts the places of its nest


def in_words(steps, holds: dict[str, Wanted], now: Line) -> list[str]:
    """What a changeover's plan asks of a person, in order; that they take and leave the task goes without saying."""
    said, inside = [], {m: h["material"] for m, h in now.holds.items()}
    for step in steps:
        does = step.capability.path.rsplit("/", 1)[-1]
        if does not in SAID:
            continue
        of = {str(getattr(s, "stands_for", "")).rsplit("/", 1)[-1]: step.bound.get(i) for i, s in enumerate(step.capability.subjects)}
        module, place = of.get("Module") or "", (of.get("ModulePlace") or "").rsplit(".", 1)[-1]
        if does == "Replenish":
            inside[module] = of.get("Part")
        want = holds.get(module)
        said.append((A_NEST if does == "Replenish" and want and want.full is not None else SAID[does]).format(module=_name(module), place=said_place(place), material=_name(inside.get(module) or "it"),
                                      amount=_said(want.full or want.amount, want.unit) if want else "enough"))
    return said


def plan(planner, order: Order, envs: list[dict], states: dict[str, dict], lot_states: dict[str, dict], now: Line,
         layout: dict[str, str], holds: dict[str, Wanted], process_id: str, today: date | None = None) -> Planned:
    """The task that takes the line from ``now`` to ``layout`` with ``holds`` in its modules, planned: its Process and Task AAS and its
    steps in words; without either where there is nothing to do; or the reasons there is none."""
    from aas_model.task_template import Hold, changeover_task
    line = order.line or planner.line
    lots = barred_lots(now, holds, envs, lot_states, today)
    if not (asked := question(now, layout, holds, lots)):
        return Planned()
    moved, missing = {m: p for m, _, p in asked[0]}, {m: holds[m] for m, *_ in asked[1]}
    if not people(envs):
        return Planned(reasons=["nobody on the line can change it over: no operator offers it"])
    product = _env(envs, order.product)
    if product is None:
        return Planned(reasons=[f"the AAS server has no product AAS {order.product}"])
    task_id = process_id.removesuffix("Process")
    envs = concerned(envs, line)
    # Everything it is to be, not only what changes: a module that stays is not to be moved on the way.
    task = changeover_task(task_id, task_id.rsplit("/", 1)[-1], line, layout,
                           {m: Hold(w.material, w.asked(now.holds.get(m), m in lots), lots.get(m)) for m, w in holds.items() if w.unit != PLACE},
                           {m: (w.full or w.amount) - w.amount for m, w in holds.items() if w.unit == PLACE})
    try:
        planned = plan_task(planner, product, envs, _expected(states, envs, line, now, holds, lots), task,
                            task_skeleton(process_id, task_id, line, f"Make the line ready for {order.id_short}"),
                            goal_by_goal=True, changeover=True)
    except Exception as e:  # noqa: BLE001 - as in Planner.plan: what cannot be planned stops the order, and why is said
        return Planned(reasons=[f"the changeover: {type(e).__name__}: {e}"])
    if planned is None:
        return Planned(reasons=["no way was found to make the line ready for the order: " + "; ".join(
            [*(f"{_name(m)} to {said_place(p)}" for m, p in moved.items()),
             *(f"{_name(m)} with {_said(w.amount, w.unit)} {f'of {_name(w.material)}' if w.material else 'free'}" for m, w in missing.items())])])
    exported, task_env = planned
    return Planned(process=process_id, environment=exported.environment, task=task_env, steps=in_words(exported.plan, holds, now),
                   warnings=[f"{f.code} {f.path}" for f in exported.findings])


def wanted_by(planner, order: Order, envs: list[dict], process: dict, roles: dict[str, list[str]], now: Line) -> tuple[dict[str, Wanted], list[str]]:
    """What ``order``'s modules are to hold for it, by its planned graph and what its product's process uses (``wanted``)."""
    from modplan.execution import read, read_graph

    from .stock import needs
    product = _env(envs, order.product)
    if product is None:
        return {}, [f"the AAS server has no product AAS {order.product}"]
    try:
        _, _, problem = planner._load()
        needed = needs(read_graph(process).graphs, read(merged(envs)), envs, roles, product, problem.requirement)
        return wanted(order.quantity, needed, now)
    except Exception as e:  # noqa: BLE001 - as in Planner.plan: what cannot be read stops the order, and why is said
        return {}, [f"what the order uses up: {type(e).__name__}: {e}"]
