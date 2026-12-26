"""Whether the line holds what an order uses up (plan D84, 4.18): asked when the order is released, which it stops, and when
it is checked, where it is a warning: what is loaded can change until then.

What one unit takes is what the capabilities say that fill the roles of its planned graph (``needs``): the
``lab:MaterialAmount`` a call uses up when it starts. ``check`` compares it with what the state store has of the modules: a
material of the product's bill of material, from a lot that is released and not expired, and enough of it for the whole
order at the worst: quantity x (amount + the error the capability states) and a reserve. A module loaded with anything
else does not make this order (its role goes to the others). A line whose capabilities use nothing up needs nothing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from modsync.aasjson import at, submodel

from .planning import LAB, resource_states

MATERIAL, LOT, AMOUNT = f"{LAB}Material", f"{LAB}MaterialLot", f"{LAB}MaterialAmount"
LOT_STATUS, LOT_RELEASED = f"{LAB}LotStatus", f"{LAB}LotReleased"
FILL_ERROR = f"{LAB}AbsoluteFillError"          # how far a fill may be off, as the capability states it
PIECE = "piece"
# What an order needs beyond its units. Both are guesses until measured; then they are the module's, in its AAS.
SPARE_PIECES = 2                                # stoppers, caps: some drop or jam
UNDRAWN = 0.0                                   # of a liquid: what the pump cannot draw from container and tubing


@dataclass
class Need:
    """What a module that may fill a role takes of its material for one unit."""
    role: str
    module: str
    amount: float
    error: float = 0.0                          # how much more it may take
    unit: str = ""


@dataclass
class Stocked:
    """What stops the order now, what to know, and the instances that may fill each role with what they are loaded with."""
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    roles: dict[str, list[str]] = field(default_factory=dict)


def _name(iri: str) -> str:
    return iri.rsplit("/", 1)[-1]


def _said(amount: float, unit: str) -> str:
    return f"{round(amount, 3):g} {unit}{'s' if unit == PIECE and amount != 1 else ''}".rstrip()


def _amount(operand, capability, product: dict, requirement) -> float:
    """What an effect's operand comes to for this product, before the call: a number, what the call is given, what the
    product requires."""
    from modplan.execution import model as m
    if isinstance(operand, m.Literal):
        return float(operand.value)
    if isinstance(operand, m.Parameter) and not operand.output and capability.call is not None:
        given = next((i.operand for i in capability.call.inputs if i.target == f"{operand.operation}/{operand.variable}"), None)
        if given is not None:
            return _amount(given, capability, product, requirement)
    if isinstance(operand, m.SubjectRef) and isinstance(s := capability.subjects[operand.index], m.RequirementSubject):
        value = requirement(product, s.meaning, capability.meaning)[0]
        return float(max(value) if isinstance(value, tuple) else value)
    raise ValueError(f"{_name(capability.aas)}, {_name(capability.path)}: what one unit takes is not known before the call")


def _taken(capability, product: dict, requirement) -> float:
    """What one call uses up of its module's material: its Start effects (what it measured corrects them at its end)."""
    from modplan.execution import model as m

    def effects(terms):
        for t in terms:
            if isinstance(t, m.And):
                yield from effects(t.terms)
            elif isinstance(t, m.Effect):
                yield t
    return sum(_amount(e.operand, capability, product, requirement) for e in effects(capability.start)
               if e.property == AMOUNT and e.op == "decrease")


def needs(graphs, reading, envs: list[dict], roles: dict[str, list[str]], product: dict, requirement) -> list[Need]:
    """What each module that may fill a role takes for one unit. Every process of the graph counts, one a rejected unit
    skips too: rather too much than too little. ``requirement``: pddl-planner's reading of what the product requires."""
    by_id = {e["assetAdministrationShells"][0]["id"]: e for e in envs}
    found = []
    for graph in graphs:
        for role, modules in roles.items():
            wanted = [p.capability for p in graph.processes.values() if p.binding is not None and p.binding.role == role]
            for module in modules:
                amount = error = 0.0
                for c in (c for w in wanted for c in reading.capabilities if c.aas == module and c.meaning == w):
                    if taken := _taken(c, product, requirement):
                        amount += taken
                        error += sum(float(p.value.value) for p in c.properties if p.meaning == FILL_ERROR and p.value is not None)
                if amount:
                    unit = at(submodel(by_id[module], "Parameters"), "MaterialLoad", "Unit") or {}
                    found.append(Need(role, module, amount, error, unit.get("value") or ""))
    return found


def _lot_unfit(lot: str | None, status: str | None, env: dict | None, material: str, today: date) -> str | None:
    """Why the lot a module is loaded with may not be used, None where it may."""
    if not lot:
        return "is loaded from a lot that is not known"
    if env is None:
        return f"is loaded from {_name(lot)}, which is not on the AAS server"
    derived = ((env["assetAdministrationShells"][0].get("derivedFrom") or {}).get("keys") or [{}])[-1].get("value")
    if derived != material:
        return f"is loaded from {_name(lot)}, which is no lot of {_name(material)}"
    if status != LOT_RELEASED:
        return f"is loaded from {_name(lot)}, which is {_name(status).removeprefix('Lot').lower() if status else 'not known to be released'}"
    expires = (at(submodel(env, "Parameters"), "ExpiryDate") or {}).get("value") or ""
    try:
        expired = date.fromisoformat(expires[:10]) < today
    except ValueError:
        return f"is loaded from {_name(lot)}, whose expiry date is not known"
    return f"is loaded from {_name(lot)}, which expired on {expires[:10]}" if expired else None


def check(quantity: int, needed: list[Need], roles: dict[str, list[str]], envs: list[dict], materials: set[str], store,
          today: date | None = None) -> Stocked:
    """Whether the modules hold what ``quantity`` units take, as the store has it now. ``materials``: the parts the product's
    bill of material names. RuntimeError where the store does not answer."""
    found = Stocked(roles=dict(roles))
    if not needed:
        return found
    by_id = {e["assetAdministrationShells"][0]["id"]: e for e in envs}
    held = {r: s["values"] for r, s in resource_states(store, sorted({n.module for n in needed})).items()}
    lots = resource_states(store, sorted({v[LOT] for v in held.values() if v.get(LOT)}))
    for role in dict.fromkeys(n.role for n in needed):
        fit, unfit, left = [], [], {}
        for n in (n for n in needed if n.role == role):
            has = held.get(n.module) or {}
            material, lot = has.get(MATERIAL), has.get(LOT)
            if not material:
                why = "is loaded with nothing"
            elif material not in materials:
                why = f"is loaded with {_name(material)}, which the product's bill of material does not name"
            elif AMOUNT not in has:
                why = "does not say how much it has left"
            else:
                why = _lot_unfit(lot, (lots.get(lot) or {}).get("values", {}).get(LOT_STATUS), by_id.get(lot), material, today or date.today())
            if why:
                unfit.append(f"{_name(n.module)} {why}")
            else:
                fit.append(n)
                left[n.module] = float(has[AMOUNT])
        if not fit:
            found.reasons += unfit
            continue
        most = max(fit, key=lambda n: n.amount + n.error)
        reserve = SPARE_PIECES if most.unit == PIECE else UNDRAWN
        total, has = quantity * (most.amount + most.error) + reserve, sum(left.values())
        able = [n for n in fit if left[n.module] >= n.amount + n.error]
        if has < total or not able:
            parts = [f"{quantity} x {_said(most.amount, most.unit)}"]
            parts += [f"each up to {_said(most.error, most.unit)} more"] if most.error else []
            parts += [f"{_said(reserve, most.unit)} in reserve"] if reserve else []
            found.reasons.append(f"{_name(held[most.module][MATERIAL])}: {_said(total, most.unit)} needed ({', '.join(parts)}), "
                                 f"{_said(has, most.unit)} left in {', '.join(_name(n.module) for n in fit)}")
            continue
        found.warnings += [f"{w}: left out" for w in unfit]
        found.warnings += [f"{_name(n.module)} has {_said(left[n.module], n.unit)} left, not enough for one unit: left out"
                           for n in fit if n not in able]
        if len(able) > 1:
            found.warnings += [f"{_name(n.module)} has {_said(left[n.module], n.unit)} left, not enough for the whole order: the "
                               f"schedule does not count it, so it may run out" for n in able if left[n.module] < total]
        found.roles[role] = [n.module for n in able]
    return found
