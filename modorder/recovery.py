"""Bringing the line back to where an order starts from (plan D66 (5), D88), after something failed.

What that is, the AASs say: every resource's Knowledge gives the values it starts with (Initial). A recovery brings back each that
is not so now, but what is set up between orders (``lab:setUp`` in the vocabulary: material used stays used), and takes every
unit that did not end off the line. Nothing here names a kind of resource, a place or a value: which steps it takes follows from
what the resources and the operator offer.

``World`` is the line as the store has it, or as it is expected to be after a part. ``Line.part`` plans one part: one unit off
the line, with what it is on as that starts; or, for no unit, everything else. Each is a task of its own, as an executor is told of
one unit at most. ``Line.ahead`` plans them all, each from what the one before is expected to leave, for a person to approve;
when its turn comes each is planned again from the store (``recovering``). Before its first step a part has the tasks that failed
let go what they still hold (bt-controller's Frees: a device takes commands from its occupant only), and what a unit is on is
taken out of production.

``blocking``: what stands in the way of an order that is to be released."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from aas_model.constants import MODULE_TYPE, OPERATOR_TYPE
from modsync.aasjson import at, submodel

from .order import Order
from .planning import (EXECUTE, LAB, MAINTENANCE, NUMERIC, RESETTING, RESOURCE_TYPE, STATE_GRAPH, Planned, merged, plan_task,
                       task_skeleton)

OCCUPANCY, HELD_BY, REJECTED = f"{LAB}Occupancy", f"{LAB}HeldBy", f"{LAB}Rejected"
OCCUPIED_BY, PACKML_STATE, UNIT_MODE = f"{LAB}OccupiedBy", f"{LAB}PackMLState", f"{LAB}UnitMode"
STOPPED, TO_MAINTENANCE = f"{LAB}PackMLStopped", f"{LAB}ToMaintenance"
XS = {"reference": "xs:anyURI", "number": "xs:double"}         # the vocabulary's value types that XSD names otherwise
RUNS = "/runs/"                                                # in what a module is occupied for by a run, for all its units (D93)
POINT, MOUNT = f"{LAB}ProcessingPoint", f"{LAB}Mount"


def _name(iri: str) -> str:
    return iri.rsplit("/", 1)[-1]


def _text(value) -> str:
    """A value of a model as the store has it."""
    return str(value).lower() if isinstance(value, bool) else f"{value:g}" if isinstance(value, float) else str(value)


def _shell(env: dict) -> dict:
    return env["assetAdministrationShells"][0]


def _asset_type(env: dict) -> str:
    return (_shell(env).get("assetInformation") or {}).get("assetType") or ""


class Unplanned(Exception):
    """What a recovery cannot be planned for, and why."""


@dataclass
class Unit:
    """A unit that did not end: the tasks that were about it, and what it is on or in."""
    unit: str
    tasks: list[str] = field(default_factory=list)
    held_by: str | None = None


@dataclass
class World:
    """The line at one moment: each resource's state, mode and values (``planning.resource_states``), and the units on it that did
    not end."""
    states: dict[str, dict]
    units: list[Unit] = field(default_factory=list)

    def on(self, resource: str | None) -> list[Unit]:
        return [u for u in self.units if resource and u.held_by == resource]

    def claims(self) -> dict[str, list[str]]:
        """The tasks, and the runs (D93), that occupy something, and what. Nothing runs while the line is brought back, so all of
        them have ended."""
        found: dict[str, list[str]] = {}
        for r, s in sorted(self.states.items()):
            if by := (s.get("values") or {}).get(OCCUPIED_BY):
                found.setdefault(by, []).append(r)
        return found

    def after(self, plan, unit: str | None) -> "World":
        """The line as ``plan`` is expected to leave it: what each of its steps sets, clears or counts, at its start and its end.
        ``unit``: the one it is about."""
        world = self
        for step in plan:
            for e in (*step.capability.start, *step.capability.end):
                fluent, value = getattr(e, "fluent", None), getattr(getattr(e, "operand", None), "value", None)
                about = step.bound.get(getattr(getattr(fluent, "subject", None), "index", None))
                if fluent.__class__.__name__ != "Fluent" or not hasattr(e, "op"):
                    continue
                if fluent.property == HELD_BY and e.op == "clear":
                    world = replace(world, units=[replace(u, held_by=None) if u.unit == unit else u for u in world.units])
                elif about in world.states and e.op == "clear":
                    world = world.with_(about, {fluent.property: None})
                elif about in world.states and value is not None and e.op == "assign":
                    world = world.with_(about, {fluent.property: _text(value)})
                elif about in world.states and value is not None and e.op in ("increase", "decrease"):
                    was = float((world.states[about].get("values") or {}).get(fluent.property) or 0)
                    world = world.with_(about, {fluent.property: _text(was + value if e.op == "increase" else was - value)})
        return world

    def with_(self, resource: str, values: dict[str, str | None]) -> "World":
        """This world, ``resource`` with other ``values`` (None: none)."""
        s = self.states.get(resource) or {}
        held = {**(s.get("values") or {}), **values}
        s = {**s, "values": {p: v for p, v in held.items() if v is not None}}
        for prop, key in ((PACKML_STATE, "state"), (UNIT_MODE, "mode")):
            if prop in values:
                s[key] = values[prop]
        return replace(self, states={**self.states, resource: s})


@dataclass
class Part:
    """One task of a recovery: its steps, the tasks that let go what they hold before it (``frees``), its plan (none: only that),
    and the line as it is expected to leave it."""
    steps: list[str]
    after: World
    unit: str | None = None
    frees: list[str] = field(default_factory=list)
    planned: Planned | None = None


def units_left(store, holders: list[str], failed: list[str] = ()) -> list[Unit]:
    """The units that one of ``holders`` has (what of the line they can be on or in, no nest), and those of ``failed`` tasks wherever
    they are, with the tasks that were about each."""
    values = f"VALUES ?u {{ {' '.join(f'<{u}>' for u in failed)} }}" if failed else ""
    held = f"GRAPH <{STATE_GRAPH}> {{ ?u <{LAB}HeldBy> ?h }}"
    task = f"OPTIONAL {{ GRAPH <{STATE_GRAPH}> {{ ?t <{LAB}Serves> ?u }} }}"
    rows = store.select(f"SELECT ?u ?h ?t WHERE {{ VALUES ?h {{ {' '.join(f'<{r}>' for r in holders)} }} "
                        f"{held} {task} }} ORDER BY ?u ?t")
    rows += store.select(f"SELECT ?u ?h ?t WHERE {{ {values} OPTIONAL {{ {held} }} {task} }} ORDER BY ?u ?t") if failed else []
    found: dict[str, Unit] = {}
    for row in rows:
        unit = found.setdefault(row["u"], Unit(row["u"]))
        unit.held_by = unit.held_by or row.get("h")
        if row.get("t") and row["t"] not in unit.tasks:
            unit.tasks.append(row["t"])
    return list(found.values())


def _changes(terms):
    """The properties ``terms`` (a capability's effects) are on, in whatever outcome."""
    for t in terms:
        if hasattr(t, "outcomes"):
            for outcome in t.outcomes:
                yield from _changes(outcome.effects)
        elif getattr(t, "property", None):
            yield t.property
        else:
            yield from _changes(getattr(t, "terms", None) or getattr(t, "body", None) or ())


class Line:
    """The line of an order as its AASs describe it (``envs``), and how it is brought back."""

    def __init__(self, planner, order: Order, envs: list[dict]):
        from aas_model.resource_template.operational import IN_PRODUCTION_CYCLE
        from modplan.execution import read
        from modplan.execution.vocabulary import Vocabulary
        self.planner, self.order, self.envs = planner, order, envs
        reading, vocabulary = read(merged(envs)), Vocabulary.default()
        self.cycle = {f"{LAB}PackML{s}" for s in IN_PRODUCTION_CYCLE}
        self.offering = {c.aas for c in reading.capabilities}
        self.commandable = {c.aas for c in reading.capabilities if c.meaning == RESETTING}
        self.taken_out = {c.aas for c in reading.capabilities if c.meaning == TO_MAINTENANCE}
        changed = {p for c in reading.capabilities for p in _changes((*c.start, *c.during, *c.end))}
        self.starts: dict[str, list[tuple[str, str, str]]] = {}         # what a resource starts with: (property, value, its type)
        for k in reading.knowledge:
            if (k.initial is not None and k.kind != "derived" and k.subject in (None, k.aas) and k.property in changed
                    and not vocabulary.is_set_up(k.property)):
                kind = k.value_type or "string"
                self.starts.setdefault(k.aas, []).append((k.property, _text(k.initial.value), XS.get(kind, f"xs:{kind}")))

    # ── What is not as an order finds it ──────────────────────────────────

    def _differs(self, resource: str, prop: str, value: str, kind: str, held: str | None) -> bool:
        if held is None:                                                  # nothing is known of it
            return False
        if prop == PACKML_STATE and resource not in self.commandable and held in self.cycle:
            return False                                                  # a module goes through its cycle by itself
        if kind.split(":")[-1] in NUMERIC:
            try:
                return float(held) != float(value)
            except ValueError:
                return True
        return held.lower() != value.lower() if kind == "xs:boolean" else held != value

    def gone(self, world: World) -> dict[str, list[tuple[str, str]]]:
        """The resources that are not as they start: resource -> (property, the value it has)."""
        found = {}
        for r, starts in sorted(self.starts.items()):
            values = (world.states.get(r) or {}).get("values") or {}
            if wrong := [(p, values[p]) for p, v, kind in starts if self._differs(r, p, v, kind, values.get(p))]:
                found[r] = wrong
        return found

    def said(self, resource: str, wrong: list[tuple[str, str]]) -> str:
        """What of a resource is not as it starts, for a person."""
        values = dict(wrong)
        state, mode = (_name(values.pop(p, "")) for p in (PACKML_STATE, UNIT_MODE))
        said = [state.removeprefix("PackML"), f"in {mode.removesuffix('Mode')}" if mode else "",
                *(f"{_name(p)} {_name(v)}" for p, v in values.items())]
        return f"{_name(resource)} is {', '.join(filter(None, said))}"

    def holders(self) -> list[str]:
        """What a unit can be on or in: what counts what it carries, and the modules."""
        carriers = {r for r, starts in self.starts.items() if any(p == OCCUPANCY for p, *_ in starts)}
        return sorted(carriers | {_shell(e)["id"] for e in self.envs if _asset_type(e).startswith(MODULE_TYPE)})

    def unresolved(self, deviation: dict, world: World) -> list[str]:
        """What a deviation leaves in question and is not in order, in words: its unit, what it concerns, what its task occupies."""
        held_by = next((u.held_by for u in world.units if u.unit == deviation.get("unit")), None)
        found = [f"the unit is still {'on' if held_by in self.taken_out else 'in'} {_name(held_by)}"] if held_by else []
        found += [self.said(r, wrong) for r, wrong in self.gone(world).items() if r in deviation["concerns"] or r == held_by]
        found += [f"{_name(r)} is still occupied by the task that failed" for r in world.claims().get(deviation["task"], [])]
        return found + [f"{_name(r)} is still occupied by the run it failed in" for task, held in world.claims().items() if RUNS in task
                        for r in held if r in deviation["concerns"] or r == held_by]

    # ── One part, and all of them ─────────────────────────────────────────

    def _let_go(self, world: World, tasks: list[str], holder: str | None = None) -> tuple[World, list[str]]:
        """The line once ``tasks`` have let go what they hold, as bt-controller has them do it, and the steps that takes: each
        resource released, but what the unit is on (``holder``): that is stopped where it runs and taken out of production.
        What cannot be (a module with the unit in it) stays occupied until the unit is out, and so does what another unit is on: a
        run has all of the line, the carriers of its other units too (D94)."""
        steps = []
        for task in tasks:
            for r in world.claims().get(task, []):
                if r != holder and world.on(r):
                    continue
                if r != holder:
                    steps.append(f"{_name(r)}: Releasing")
                elif r not in self.taken_out:
                    continue
                world = world.with_(r, {OCCUPIED_BY: None})
        if holder in self.taken_out:
            if (world.states.get(holder) or {}).get("state") == EXECUTE:
                steps.append(f"{_name(holder)}: Stopping")
                world = world.with_(holder, {PACKML_STATE: STOPPED})
            if (world.states.get(holder) or {}).get("mode") != MAINTENANCE:
                steps.append(f"{_name(holder)}: ToMaintenance")
                world = world.with_(holder, {UNIT_MODE: MAINTENANCE})
        return world, steps

    def asks(self, world: World, unit: Unit | None, left_out=(), in_place: bool = False):
        """What a part is to do: (the tasks that let go first, the line then, the steps of that, what is brought back: resource -> the
        values it starts with). For a ``unit``: what it is on, once it is the last there; not ``in_place``, where the units go
        first and everything is brought back after them. For none: all that no unit is on."""
        if unit is not None:
            holder = unit.held_by
            tasks = [t for t, held in world.claims().items() if t in unit.tasks or holder in held]
            then, steps = self._let_go(world, tasks, holder)
            if steps and not tasks:                                       # none holds anything: one of them takes it out
                tasks = unit.tasks[:1] or [f"{self.order.id}/tasks/none"]
            back = holder in self.starts and not in_place and holder not in left_out and len(world.on(holder)) == 1
            return tasks, then, steps, {holder: self.starts[holder]} if back else {}
        theirs = {t for u in world.units if u.held_by for t in u.tasks}   # and nothing is let go that a unit is on
        tasks = [t for t, held in world.claims().items() if t not in theirs and not all(world.on(r) for r in held)]
        then, steps = self._let_go(world, tasks)
        return tasks, then, steps, {r: self.starts[r] for r in self.gone(then) if not world.on(r) and r not in left_out}

    def part(self, world: World, unit: Unit | None, process_id: str, left_out=(), in_place: bool = False) -> Part | None:
        """The part planned: None where there is no plan. ``Unplanned`` where the planner refuses or fails."""
        frees, then, steps, restored = self.asks(world, unit, left_out, in_place)
        if unit is None and not restored:
            return Part(steps, then, frees=frees)
        found = self._planned(then, restored, unit, process_id, in_place)
        if found is None:
            return None
        planned, plan = found
        return Part([*steps, *planned.steps], then.after(plan, unit and unit.unit), unit and unit.unit, frees, planned)

    def ahead(self, world: World, process_ids, left_out=(), in_place: bool = False) -> tuple[list[Part], list[str], list[str]]:
        """Every part, in the order they are to be run, each planned from what the one before is expected to leave: what no unit is
        on first (what is in the way of the others among it), then unit by unit, the shortest first; where units are taken off
        ``in_place`` they come first, while everything stands. Then what the units left occupied. With them, what nothing brings back
        and is left as it is, and why there is no plan."""
        parts, reasons, units = [], [], [u for u in world.units if u.held_by]
        left_out = list(left_out)

        def line() -> None:
            nonlocal world
            process, wanted = next(process_ids), self.asks(world, None, left_out)[3]
            part = self.part(world, None, process, left_out)
            if part is None:                                              # one at a time: which of them nothing brings back
                able = [r for r in wanted if self.part(world, None, process, {*left_out, *wanted} - {r}) is not None]
                left_out.extend(r for r in wanted if r not in able)
                part = self.part(world, None, process, left_out)
            if part is None:
                reasons.append(f"no plan brings back {', '.join(_name(r) for r in wanted if r not in left_out)}")
            elif part.steps:
                parts.append(part)
                world = part.after
        if not in_place:
            line()
        found, before = [], world
        for unit in units:
            part = self.part(world, unit, next(process_ids), left_out, in_place)
            if part is None:
                reasons.append(f"no plan takes the unit {'off' if unit.held_by in self.taken_out else 'out of'} {_name(unit.held_by)}"
                               + ("" if unit.held_by not in self.taken_out else ": to remove it where it stands, what it moves on has to be at "
                                  "rest (a person stops it there) and an operator take tasks" if in_place else
                                  ": it has to reach the service point and an operator take tasks"))
            else:
                found.append((unit, part))
        for unit, part in sorted(found, key=lambda f: len(f[1].steps)):
            if len(before.on(unit.held_by)) > 1:                          # what holds several is only brought back with the last
                part = self.part(world, unit, part.planned.process, left_out, in_place) or part
            parts.append(part)
            changed = {r: s for r, s in part.after.states.items() if s is not before.states.get(r)}
            world = replace(world, states={**world.states, **changed},
                            units=[replace(u, held_by=None) if u.unit == unit.unit else u for u in world.units])
        if not reasons:
            line()
        return parts, left_out, reasons

    def _concerned(self, named: set[str]) -> list[dict]:
        """Of the line, what a part may use: what it is about (``named``), the people, what else the line can command that is not of the
        same type (the table, not the other shuttles), and all that offers nothing (the line with its service point) or is no resource (a
        product, which says of what kind the unit's properties are). What has no part in it is left out: without it the plan is found in
        seconds."""
        shells = {_shell(e)["id"]: e for e in self.envs}

        def kind(aas: str) -> str:
            return ((_shell(shells[aas]).get("derivedFrom") or {}).get("keys") or [{}])[0].get("value", aas) if aas in shells else aas
        kinds = {kind(r) for r in named}

        def kept(aas: str) -> bool:
            return (aas in named or aas not in self.offering or not _asset_type(shells[aas]).startswith(RESOURCE_TYPE)
                    or _asset_type(shells[aas]) == OPERATOR_TYPE
                    or (aas in self.commandable and kind(aas) not in kinds))
        return [e for i, e in shells.items() if kept(i)]

    def _planned(self, world: World, restored: dict, unit: Unit | None, process_id: str, in_place: bool) -> tuple[Planned, list] | None:
        from aas_model.task_template import recovery_task
        product = next((e for e in self.envs if _shell(e)["id"] == self.order.product), None)
        if product is None:
            raise Unplanned(f"the AAS server has no product AAS {self.order.product}")
        holder = unit.held_by if unit else None
        used = self._concerned({*restored, *([holder] if holder else [])})
        there, task_id = {_shell(e)["id"] for e in used}, process_id.removesuffix("Process")
        try:
            found = plan_task(self.planner, product, used, {r: s for r, s in world.states.items() if r in there},
                              recovery_task(task_id, _name(task_id), restored, holder),
                              task_skeleton(process_id, task_id, self.order.line or self.planner.line, "Bring the line back"),
                              unit={HELD_BY: holder} if unit else None, goal_by_goal=len(restored) > 1, recovering=True, on_request=in_place)
        except Exception as e:  # noqa: BLE001 - the planner's refusals: no recovery is planned, and why is said
            raise Unplanned(f"{self.planner.name}: {type(e).__name__}: {e}") from e
        if found is None:
            return None
        exported, task = found
        about = {*restored, holder}

        def said(step) -> str:                                            # who does it, what, and to what of the line
            to = [_name(b) for b in step.bound.values() if b in about] if step.capability.aas not in about else []
            return f"{_name(step.capability.aas)}: {' '.join([_name(step.capability.path), *to])}"
        return Planned(process=process_id, environment=exported.environment, task=task, steps=[said(s) for s in exported.plan],
                       warnings=[f"{f.code} {f.path}" for f in exported.findings]), exported.plan


# ── What stands in the way of an order ────────────────────────────────────────────────────────────────────────────

def _centre(x: float, y: float, yaw: float, mount: dict[str, float]) -> tuple[float, float]:
    """Where a carrier's centre is while its ``mount`` (its place on the carrier) is at x, y, turned to yaw (D81)."""
    r = math.radians(yaw - mount.get("Yaw", 0.0))
    mx, my = mount.get("X", 0.0), mount.get("Y", 0.0)
    return x - mx * math.cos(r) + my * math.sin(r), y - mx * math.sin(r) - my * math.cos(r)


def _carriers_out(states: dict[str, dict]) -> dict[str, dict]:
    """What is in Maintenance and says where it is on the table: its values."""
    return {r: s["values"] for r, s in states.items() if s.get("mode") == MAINTENANCE
            and {f"{LAB}AbsoluteX", f"{LAB}AbsoluteY"} <= set(s.get("values") or {})}


def _footprint(env: dict) -> tuple[float, float] | None:
    """How large a carrier is along its own X and Y, as its AAS says (Parameters/Footprint)."""
    covers = [(at(submodel(env, "Parameters"), "Footprint", axis) or {}).get("value") for axis in ("X", "Y")]
    return (float(covers[0]), float(covers[1])) if all(covers) else None


def _reach(size: tuple[float, float], yaw: float) -> tuple[float, float]:
    """How far a carrier turned by ``yaw`` reaches from its centre along the table's X and Y."""
    c, s = abs(math.cos(math.radians(yaw))), abs(math.sin(math.radians(yaw)))
    return (size[0] * c + size[1] * s) / 2, (size[0] * s + size[1] * c) / 2


def not_judged(envs: list[dict], states: dict[str, dict]) -> list[str]:
    """What is out of production on the table and does not say how large it is: whether it stands in the way ``blocking`` cannot say."""
    sizes = {_shell(e)["id"]: _footprint(e) for e in envs}
    return [f"{_name(r)} is in Maintenance, and whether it stands in the way is not known: its AAS has no Footprint"
            for r in sorted(_carriers_out(states)) if sizes.get(r) is None]


def blocking(store, envs: list[dict], states: dict[str, dict]) -> list[str]:
    """The resources in Maintenance that stand on a module's point: no unit gets there until they are out of the way
    (D67 (7)). Why, for each. A place and a carrier's position are where the unit is; what overlaps are the carriers
    around it (``_centre``), the one to come like the one that stands there: as large as its AAS says (Parameters/Footprint). Of one
    that does not say so nothing is known."""
    out = _carriers_out(states)
    if not out:
        return []
    points, mounts, sizes = {}, {}, {}

    def walk(sm, elements, path):
        for e in elements or []:
            here = [*path, e.get("idShort") or ""]
            if any(k.get("value") == POINT for ref in e.get("supplementalSemanticIds") or [] for k in ref.get("keys", [])):
                points[f"{sm['id']}#{'.'.join(here)}"] = sm["id"].split("/submodels/")[0]
            if path[-1:] == ["Coordinates"] and any(k.get("value") == MOUNT for ref in e.get("supplementalSemanticIds") or []
                                                    for k in ref.get("keys", [])):
                mounts[sm["id"].split("/submodels/")[0]] = {c["idShort"]: float(c["value"]) for c in e.get("value") or []
                                                            if c.get("idShort") in ("X", "Y", "Yaw") and c.get("value")}
            if isinstance(e.get("value"), list):
                walk(sm, e["value"], here)
    for env in envs:
        if ((env["assetAdministrationShells"][0].get("assetInformation") or {}).get("assetType") or "").startswith(RESOURCE_TYPE):
            for sm in env.get("submodels", []):
                walk(sm, sm.get("submodelElements"), [])
            if size := _footprint(env):
                sizes[_shell(env)["id"]] = size
    found = []
    rows = store.select(f"SELECT ?p ?x ?y ?yaw WHERE {{ VALUES ?p {{ {' '.join(f'<{p}>' for p in points)} }} GRAPH <{STATE_GRAPH}> "
                        f"{{ ?p <{LAB}AbsoluteX> ?x ; <{LAB}AbsoluteY> ?y . "
                        f"OPTIONAL {{ ?p <{LAB}AbsoluteYaw> ?yaw }} }} }}") if points else []
    for r, values in sorted(out.items()):
        if r not in sizes:
            continue
        mount = mounts.get(r, {})

        def covers(px, py, yaw):
            """Its centre with its mount at that pose, and how far it reaches from there."""
            return *_centre(px, py, yaw, mount), *_reach(sizes[r], yaw - mount.get("Yaw", 0.0))      # noqa: B023
        x, y, wide, deep = covers(*(float(values.get(f"{LAB}Absolute{a}") or 0) for a in ("X", "Y", "Yaw")))
        there = {row["p"]: covers(float(row["x"]), float(row["y"]), float(row.get("yaw") or 0)) for row in rows}
        near = sorted({_name(points[p]) for p, (px, py, w, d) in there.items()
                       if abs(px - x) < wide + w - 0.5 and abs(py - y) < deep + d - 0.5})          # (side by side is not in the way)
        if near:
            found.append(f"{_name(r)} is in Maintenance and stands in the way at {', '.join(near)}: recover the line first")
    return found
