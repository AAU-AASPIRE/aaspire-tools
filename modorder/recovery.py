"""The recovery of a deviation (plan D66 (5)): what a failed task leaves in question, put right by a task of its own.

``unresolved`` says from the state store what of a deviation still is not in order: the unit it concerns, if a carrier
still holds it, and the resources it concerns that the line can command and that do not run in Production. ``plan``
has pddl-planner plan a task to that goal (aas-model's ``recovery_task``) from the store's state, as the tasks that failed
leave it once they let go what they still hold (``freed``: bt-controller has them do so before the recovery's first step, a
device takes commands from its occupant only); which steps it takes follows from what the resources and the operator offer. Nothing unresolved, there is nothing to plan: a person's approval
closes the deviation. What else of the line stands still and comes back without a person at it (``standing``) the plan
brings back too (D87): it may be what the recovery's own carrier has to pass. ``in_words`` tells a person what is unresolved before they close one without a recovery. The
manager keeps the plan, its approval and its end with the deviation (``modorder.manager``)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from aas_model.constants import OPERATOR_TYPE

from .order import Order
from .planning import (EXECUTE, LAB, MAINTENANCE, RESETTING, RESOURCE_TYPE, STATE_GRAPH, Planned, merged, plan_task,
                       task_skeleton, to_bring_up)

PRODUCTION = f"{LAB}ProductionMode"
OCCUPANCY, HELD_BY = f"{LAB}Occupancy", f"{LAB}HeldBy"
OCCUPIED_BY, PACKML_STATE, UNIT_MODE = f"{LAB}OccupiedBy", f"{LAB}PackMLState", f"{LAB}UnitMode"
STOPPED = f"{LAB}PackMLStopped"
POINT, MOUNT = f"{LAB}ProcessingPoint", f"{LAB}Mount"
CARRIER = 120.0                     # mm, a planar shuttle's side: two closer than this on both axes overlap
# The two ways the operator takes a unit off a carrier: at the service point, or where it stands, when it cannot get there.
AT_SERVICE_POINT, IN_PLACE = "RemoveUnit", "RemoveUnitInPlace"


@dataclass
class Unresolved:
    """What of a deviation is not in order: the carrier its unit is still on, the resources to bring back, what the line
    cannot put right itself, and the resources the tasks that failed still occupy. ``also``: what the deviation does not
    concern and its recovery brings back beside it (``standing``); that alone leaves nothing unresolved."""
    unit_on: str | None = None
    resources: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    claimed: list[str] = field(default_factory=list)
    also: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.planned or self.claimed)

    @property
    def planned(self) -> bool:
        """Whether it takes a plan: what is only occupied is let go without one."""
        return bool(self.unit_on or self.resources or self.reasons)


def _name(iri: str) -> str:
    return iri.rsplit("/", 1)[-1]


def unit_values(store, unit: str | None) -> dict[str, str]:
    """What the store has of a unit: property -> value."""
    if not unit:
        return {}
    return {row["p"]: row["v"] for row in store.select(
        f"SELECT ?p ?v WHERE {{ GRAPH <{STATE_GRAPH}> {{ <{unit}> ?p ?v }} }}")}


def unresolved(deviation: dict, envs: list[dict], states: dict[str, dict], unit: dict[str, str]) -> Unresolved:
    """What of ``deviation`` is not in order, given the line's ``envs``, its resources' ``states`` and the unit's values."""
    from aas_model.resource_template.operational import IN_PRODUCTION_CYCLE
    from modplan.execution import read
    commandable = {c.aas for c in read(merged(envs)).capabilities if c.meaning == RESETTING}
    cycle = {f"{LAB}PackML{s}" for s in IN_PRODUCTION_CYCLE}
    found = Unresolved()
    holder = unit.get(HELD_BY)
    if holder in commandable:
        found.unit_on = holder
    elif holder in states and states[holder].get("state"):       # a module: not a nest, which reports no state
        found.reasons.append(f"the unit is still in {_name(holder)}, which the line cannot empty: take it out by hand")
    for r in dict.fromkeys([*([found.unit_on] if found.unit_on else []), *deviation["concerns"]]):
        s = states.get(r)
        if s is None or not s.get("state"):
            continue                                              # the unit, a nest
        if r in commandable:
            if s["state"] != EXECUTE or s.get("mode") != PRODUCTION:
                found.resources.append(r)
        elif s["state"] not in cycle:
            found.reasons.append(f"{_name(r)} is {s['state'].rsplit('PackML', 1)[-1]}: start it at the machine")
    return found


def standing(envs: list[dict], states: dict[str, dict], left: Unresolved, tried: set[str] | frozenset = frozenset()) -> list[str]:
    """What else of the line stands still and may be brought back beside the recovery (D87), as an order's readiness would:
    what the line can command, out of its production cycle, in Production, that nothing occupies and no unit is on. Not what
    an earlier recovery failed on (``tried``)."""
    from modplan.execution import read
    named = {*left.resources, left.unit_on, *tried}

    def free(s: dict) -> bool:
        values = s.get("values") or {}
        return not values.get(OCCUPIED_BY) and float(values.get(OCCUPANCY) or 0) == 0
    return [r for r in to_bring_up(read(merged(envs)), states) if r not in named and states[r].get("mode") == PRODUCTION
            and free(states[r])]


def in_words(left: Unresolved, states: dict[str, dict]) -> list[str]:
    """What is unresolved, for a person: one line for each."""
    said = [f"the unit is still on {_name(left.unit_on)}"] if left.unit_on else []
    for r in left.resources:
        s = states.get(r) or {}
        state, mode = _name(s.get("state") or "").removeprefix("PackML"), _name(s.get("mode") or "").removesuffix("Mode")
        said.append(f"{_name(r)} is {state or 'in no known state'}" + (f", in {mode}" if mode else ""))
    said += [f"{_name(r)} is still occupied by the task that failed" for r in left.claimed]
    return said + list(left.reasons)


def claimed(states: dict[str, dict], tasks: list[str]) -> list[str]:
    """The resources that ``tasks`` occupy, as the store shows them."""
    return sorted(r for r, s in states.items() if (s.get("values") or {}).get(OCCUPIED_BY) in tasks)


def freed(states: dict[str, dict], left: Unresolved) -> tuple[dict[str, dict], list[str]]:
    """The states once the tasks that failed have let go what they hold, as bt-controller has them do it, and the steps that
    takes: each resource released, but the unit's carrier, which is stopped where it runs and taken into Maintenance."""
    steps = [f"{_name(r)}: Releasing" for r in left.claimed if r != left.unit_on]
    states = {r: {**s, "values": {p: v for p, v in (s.get("values") or {}).items() if p != OCCUPIED_BY or r not in left.claimed}}
              for r, s in states.items()}
    carrier = states.get(left.unit_on or "")
    if carrier and carrier.get("state") == EXECUTE:
        steps.append(f"{_name(left.unit_on)}: Stopping")
        carrier["state"] = carrier["values"][PACKML_STATE] = STOPPED
    if carrier and carrier.get("mode") != MAINTENANCE:
        steps.append(f"{_name(left.unit_on)}: ToMaintenance")
        carrier["mode"] = carrier["values"][UNIT_MODE] = MAINTENANCE
    return states, steps


def concerned(envs: list[dict], left: Unresolved) -> list[dict]:
    """Of the line, what a recovery may use: the resources it is to put right, the people, the other resources the line can
    command that are not of the same type (the table, not the other shuttles), and all that offers nothing (the line with
    its service point, the products). The modules have no part in it; without them the plan is found in seconds."""
    from modplan.execution import read
    capabilities = read(merged(envs)).capabilities
    offering, commandable = {c.aas for c in capabilities}, {c.aas for c in capabilities if c.meaning == RESETTING}
    named = {*left.resources, *left.also, *([left.unit_on] if left.unit_on else [])}
    shells = {e["assetAdministrationShells"][0]["id"]: e["assetAdministrationShells"][0] for e in envs}

    def kind(aas: str) -> str:
        return (((shells.get(aas) or {}).get("derivedFrom") or {}).get("keys") or [{}])[0].get("value", aas)
    named_kinds = {kind(r) for r in named}

    def kept(aas: str) -> bool:
        asset = (shells[aas].get("assetInformation") or {}).get("assetType") or ""
        return (aas in named or aas not in offering or asset == OPERATOR_TYPE
                or (aas in commandable and kind(aas) not in named_kinds))
    return [e for e in envs if kept(e["assetAdministrationShells"][0]["id"])]


def plan(planner, order: Order, envs: list[dict], states: dict[str, dict], unit: dict[str, str], left: Unresolved,
         process_id: str, in_place: bool = False) -> Planned:
    """The task that puts ``left`` right, planned: its Process and Task AAS and its steps, those of the tasks that failed
    before them (``freed``); or the reasons there is none."""
    from aas_model.task_template import recovery_task
    if left.reasons:
        return Planned(reasons=list(left.reasons))
    product = next((e for e in envs if e["assetAdministrationShells"][0]["id"] == order.product), None)
    if product is None:
        return Planned(reasons=[f"the AAS server has no product AAS {order.product}"])
    task_id = process_id.removesuffix("Process")
    states, first = freed(states, left)

    def planned(left: Unresolved):
        """One after another where there is more than what the deviation concerns: the search over all of it at once does not end."""
        used = concerned(envs, left)
        there = {e["assetAdministrationShells"][0]["id"] for e in used}
        return plan_task(planner, product, used, {r: s for r, s in states.items() if r in there},
                         recovery_task(task_id, _name(task_id), [*left.resources, *left.also], left.unit_on),
                         task_skeleton(process_id, task_id, order.line or planner.line, "Recover from a deviation"),
                         unit=unit if left.unit_on else None, without={AT_SERVICE_POINT if in_place else IN_PLACE},
                         goal_by_goal=bool(left.also))
    try:
        found = planned(left)
        if found is None and left.also:             # what it concerns matters, the rest only helps: what comes back alone
            able = [r for r in left.also if planned(Unresolved(resources=[r])) is not None]
            found = planned(replace(left, also=able)) if able and able != left.also else None
            found = found or planned(replace(left, also=[]))
    except Exception as e:  # noqa: BLE001 - the planner's refusals: no recovery is planned, and why is said
        return Planned(reasons=[f"the recovery: {planner.name}: {type(e).__name__}: {e}"])
    if found is None:
        return Planned(reasons=["no plan puts this right from what the store shows" + (
            ": to remove the unit where its carrier stands, the table has to be stopped and an operator take tasks" if in_place
            else ": the carrier has to reach the service point and an operator take tasks" if left.unit_on else "")])
    exported, task = found
    return Planned(process=process_id, environment=exported.environment, task=task,
                   warnings=[f"{f.code} {f.path}" for f in exported.findings],
                   steps=first + [f"{_name(s.capability.aas)}: {s.capability.path.rsplit('/', 1)[-1]}" for s in exported.plan])


def _centre(x: float, y: float, yaw: float, mount: dict[str, float]) -> tuple[float, float]:
    """Where a carrier's centre is while its ``mount`` (its place on the carrier) is at x, y, turned to yaw (D81)."""
    r = math.radians(yaw - mount.get("Yaw", 0.0))
    mx, my = mount.get("X", 0.0), mount.get("Y", 0.0)
    return x - mx * math.cos(r) + my * math.sin(r), y - mx * math.sin(r) - my * math.cos(r)


def blocking(store, envs: list[dict], states: dict[str, dict]) -> list[str]:
    """The resources in Maintenance that stand on a module's point: no unit gets there until they are out of the way
    (D67 (7)). Why, for each. A place and a carrier's position are where the unit is; what overlaps are the carriers
    around it (``_centre``), the one to come like the one that stands there."""
    out = {r: s["values"] for r, s in states.items() if s.get("mode") == MAINTENANCE
           and {f"{LAB}AbsoluteX", f"{LAB}AbsoluteY"} <= set(s.get("values") or {})}
    if not out:
        return []
    points, mounts = {}, {}

    def walk(sm, elements, path):
        for e in elements or []:
            at = [*path, e.get("idShort") or ""]
            if any(k.get("value") == POINT for ref in e.get("supplementalSemanticIds") or [] for k in ref.get("keys", [])):
                points[f"{sm['id']}#{'.'.join(at)}"] = sm["id"].split("/submodels/")[0]
            if path[-1:] == ["Coordinates"] and any(k.get("value") == MOUNT for ref in e.get("supplementalSemanticIds") or []
                                                    for k in ref.get("keys", [])):
                mounts[sm["id"].split("/submodels/")[0]] = {c["idShort"]: float(c["value"]) for c in e.get("value") or []
                                                            if c.get("idShort") in ("X", "Y", "Yaw") and c.get("value")}
            if isinstance(e.get("value"), list):
                walk(sm, e["value"], at)
    for env in envs:
        if ((env["assetAdministrationShells"][0].get("assetInformation") or {}).get("assetType") or "").startswith(RESOURCE_TYPE):
            for sm in env.get("submodels", []):
                walk(sm, sm.get("submodelElements"), [])
    found = []
    rows = store.select(f"SELECT ?p ?x ?y ?yaw WHERE {{ VALUES ?p {{ {' '.join(f'<{p}>' for p in points)} }} GRAPH <{STATE_GRAPH}> "
                        f"{{ ?p <{LAB}AbsoluteX> ?x ; <{LAB}AbsoluteY> ?y . "
                        f"OPTIONAL {{ ?p <{LAB}AbsoluteYaw> ?yaw }} }} }}") if points else []
    for r, values in sorted(out.items()):
        mount = mounts.get(r, {})
        x, y = _centre(*(float(values.get(f"{LAB}Absolute{a}") or 0) for a in ("X", "Y", "Yaw")), mount)
        there = {row["p"]: _centre(float(row["x"]), float(row["y"]), float(row.get("yaw") or 0), mount) for row in rows}
        at = sorted({_name(points[p]) for p, (px, py) in there.items()
                     if abs(px - x) < CARRIER - 0.5 and abs(py - y) < CARRIER - 0.5})      # (side by side is not in the way)
        if at:
            found.append(f"{_name(r)} is in Maintenance and stands in the way at {', '.join(at)}: recover its deviation first")
    return found
