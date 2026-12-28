"""Whether the line holds what an order uses up (plan D84, 4.18): asked when the order is released, which it stops, and when
it is checked, where it is a warning: what is loaded can change until then.

What one unit takes is what the capabilities say that fill the roles of its planned graph (``needs``): the
``lab:MaterialAmount`` a call uses up when it starts. ``check`` compares it with what the state store has of the modules: a
material of the product's bill of material (the one its process uses there, where it says so), from a lot that is released and
not expired, and enough of it for the whole order: quantity x (amount + the error the capability states), nothing in reserve. A
module loaded with anything else does not make this order (its role goes to the others). A line whose capabilities use nothing
up needs nothing. The empty containers are such a material too, the loading module's (D89).

A module is filled up between orders only, so what fits into it (its load's Capacity) is the most an order can take: a larger one
is refused when it is checked.

The other end is counted the same way (D92): a module that puts units into a nest takes one of its places for each
(``lab:PlacesTaken``), and an order needs as many free as it has units. A person empties the nest, between orders only."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from modsync.aasjson import at, children, submodel

from .planning import LAB, resource_states

MATERIAL, LOT, AMOUNT = f"{LAB}Material", f"{LAB}MaterialLot", f"{LAB}MaterialAmount"
LOT_STATUS, LOT_RELEASED = f"{LAB}LotStatus", f"{LAB}LotReleased"
TAKEN = f"{LAB}PlacesTaken"                     # places of the nest a module puts units into
FILL_ERROR = f"{LAB}AbsoluteFillError"          # how far a fill may be off, as the capability states it
PIECE, PLACE = "piece", "place"
# What a step of a product's process does with a material (ProcessParameters' Role): puts it into the unit, or works on it.
INCORPORATED, WORKPIECE = "incorporated", "workpiece"


@dataclass
class Need:
    """What a module that may fill a role takes of its material for one unit, or of the places free in its nest (unit ``PLACE``)."""
    role: str
    module: str
    amount: float
    error: float = 0.0                          # how much more it may take
    unit: str = ""
    capacity: float | None = None               # the most that fits in (its load's Capacity); None where nobody has said
    material: str | None = None                 # the part the product's process uses here; None where it does not say
    nest: bool = False                          # it stands in a nest, or goes into one: exchanged whole, never topped up


@dataclass
class Stocked:
    """What stops the order now, what to know, and the instances that may fill each role with what they are loaded with;
    ``never``: what stops it however they are loaded."""
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    roles: dict[str, list[str]] = field(default_factory=dict)
    never: list[str] = field(default_factory=list)


def _name(iri: str) -> str:
    return iri.rsplit("/", 1)[-1]


def _said(amount: float, unit: str) -> str:
    return f"{round(amount, 3):g} {unit}{'s' if unit in (PIECE, PLACE) and amount != 1 else ''}".rstrip()


def _amount(operand, capability, product: dict, requirement, within: str | None = None) -> float:
    """What an effect's operand comes to for this product, before the call: a number, what the call is given, what the
    product requires (in the step whose required capability is at ``within``)."""
    from modplan.execution import model as m
    if isinstance(operand, m.Literal):
        return float(operand.value)
    if isinstance(operand, m.Parameter) and not operand.output and capability.call is not None:
        given = next((i.operand for i in capability.call.inputs if i.target == f"{operand.operation}/{operand.variable}"), None)
        if given is not None:
            return _amount(given, capability, product, requirement, within)
    if isinstance(operand, m.SubjectRef) and isinstance(s := capability.subjects[operand.index], m.RequirementSubject):
        value = requirement(product, s.meaning, capability.meaning, within)[0]
        return float(max(value) if isinstance(value, tuple) else value)
    raise ValueError(f"{_name(capability.aas)}, {_name(capability.path)}: what one unit takes is not known before the call")


def _using(capability, what: str = AMOUNT, op: str = "decrease") -> list:
    """The Start effects with which a call uses its module's material up (what it measured corrects them at its end), or (``TAKEN``,
    increased) the places of its nest."""
    from modplan.execution import model as m

    def effects(terms):
        for t in terms:
            if isinstance(t, m.And):
                yield from effects(t.terms)
            elif isinstance(t, m.Effect):
                yield t
    return [e for e in effects(capability.start) if e.property == what and e.op == op]


def uses_up(capability) -> bool:
    """Whether a capability takes of what its module is loaded with."""
    return bool(_using(capability))


def _taken(capability, product: dict, requirement, within: str | None = None) -> float:
    """What one call uses up of its module's material, for the step whose required capability is at ``within``."""
    return sum(_amount(e.operand, capability, product, requirement, within) for e in _using(capability))


def nest_places(env: dict) -> float | None:
    """How many places the nest has that a module puts units into; None for a module that has none."""
    said = (at(submodel(env, "Parameters"), "NestPlaces", "Capacity") or {}).get("value")
    return float(said) if said else None


def required_at(product: dict, node: str) -> str | None:
    """Where the capability a step (its NodeId) requires is described: its idShort path in the product's AAS, as pddl-planner names it."""
    for sm in product.get("submodels", []):
        if sm.get("idShort") != "ProductionSequence":
            continue
        for step in children(at(sm, "Steps")):
            parts = {e.get("idShort"): e for e in children(step)}
            if ((parts.get("NodeId") or {}).get("value") or step["idShort"]) != node:
                continue
            for reference in children(parts.get("RequiredCapabilities")):
                keys = [k["value"] for k in (reference.get("value") or {}).get("keys") or []]
                held = next((s for s in product["submodels"] if keys and s["id"] == keys[0]), None)
                if held is not None:
                    return "/".join([held["idShort"], *keys[1:-1]])         # the last: its Capability element
    return None


def part_of(product: dict, node: str) -> str | None:
    """The part a step of the product (its NodeId) puts into the unit; None where it says none."""
    within = required_at(product, node)
    return material_of(product, None, within=within) if within else None


def _meanings(element: dict | None) -> list[str]:
    return [k["value"] for r in (element or {}).get("supplementalSemanticIds") or [] for k in r.get("keys", [])]


def material_of(product: dict, capability: str | None, uses_as: str = INCORPORATED, within: str | None = None) -> str | None:
    """The part a product's process takes in the step that requires ``capability`` (its ProcessParameters' bill of process), as
    its bill of material names it: its asset. ``within``: in the one step whose required capability is described there (``required_at``:
    two steps may require the same capability for two parts, D91). ``uses_as``: what the step does with it, puts it into the unit or works on it (the
    empty container the unit is made from, which no step brings; ``capability`` None: any step)."""
    required, uses = {}, []
    for sm in product.get("submodels", []):
        def walk(elements, path=()):
            for e in elements or []:
                here = (*path, e.get("idShort"))
                yield here, e
                if e.get("modelType") == "Entity":
                    yield from walk(e.get("statements"), here)
                elif isinstance(e.get("value"), list):
                    yield from walk(e["value"], here)
        elements = {path: e for path, e in walk(sm.get("submodelElements"))}
        for path, e in elements.items():
            required[(sm["id"], *path)] = e
            if e.get("idShort") == "RequiredCapability" and isinstance(e.get("value"), dict):
                uses.append((sm["id"], elements, path[:-1], e["value"]))
    resolve = lambda reference: required.get(tuple(k["value"] for k in (reference or {}).get("keys") or []))   # noqa: E731
    named = {sm["id"]: sm.get("idShort") for sm in product.get("submodels", [])}
    for _, elements, step, reference in uses:
        if capability is not None and capability not in _meanings(resolve(reference)):
            continue
        keys = [k["value"] for k in reference.get("keys") or []]
        if within is not None and "/".join([named.get(keys[0]) or "", *keys[1:-1]] if keys else []) != within:
            continue
        for path, e in elements.items():
            if path[:len(step)] == step and e.get("idShort") == "MaterialReference":
                role = elements.get((*path[:-1], "Role")) or {}
                part = resolve(e.get("value"))
                if role.get("value") == uses_as and part is not None and part.get("globalAssetId"):
                    return part["globalAssetId"]
    return None


def needs(graphs, reading, envs: list[dict], roles: dict[str, list[str]], product: dict, requirement) -> list[Need]:
    """What each module that may fill a role takes for one unit. Every process of the graph counts, one a rejected unit
    skips too: rather too much than too little. ``requirement``: pddl-planner's reading of what the product requires."""
    from modplan.execution import takes_in

    from .planning import steps_of
    by_id = {e["assetAdministrationShells"][0]["id"]: e for e in envs}
    described = {identity: required_at(product, node) for node, identity in steps_of(product).items()}
    found = []
    for graph in graphs:
        for role, modules in roles.items():
            wanted = [(p.capability, described.get(getattr(p, "refines", None))) for p in graph.processes.values()
                      if p.binding is not None and p.binding.role == role]
            for module in modules:
                amount, error, itself, places = 0.0, 0.0, False, 0.0
                for c, within in ((c, within) for w, within in wanted for c in reading.capabilities if c.aas == module and c.meaning == w):
                    if taken := _taken(c, product, requirement, within):
                        amount, itself = amount + taken, itself or takes_in(c) is not None
                        error += sum(float(p.value.value) for p in c.properties if p.meaning == FILL_ERROR and p.value is not None)
                    places += sum(_amount(e.operand, c, product, requirement, within) for e in _using(c, TAKEN, "increase"))
                if places:
                    found.append(Need(role, module, places, 0.0, PLACE, nest_places(by_id[module]), nest=True))
                if amount:
                    load = lambda name: (at(submodel(by_id[module], "Parameters"), "MaterialLoad", name) or {}).get("value") or ""  # noqa: E731, B023
                    parts = dict.fromkeys(m for w, within in wanted if (m := material_of(product, w, within=within)))
                    if len(parts) > 1 and not itself:
                        raise ValueError(f"{_name(module)} would be needed for {' and '.join(_name(p) for p in parts)}, and it is loaded with one of them")
                    part = material_of(product, None, WORKPIECE) if itself else next(iter(parts), None)     # the workpiece: no step brings it
                    found.append(Need(role, module, amount, error, load("Unit"), float(load("Capacity")) if load("Capacity") else None, part,
                                      nest=itself and bool(load("Capacity"))))
    return found


def too_much(of: list[Need], quantity: int) -> str | None:
    """Why the modules ``of`` one role cannot take in together what ``quantity`` units need; None where they can, or where nobody has
    said how much fits into one of them."""
    if any(n.capacity is None for n in of):
        return None
    most = max(of, key=lambda n: n.amount + n.error)
    total, room = round(quantity * (most.amount + most.error), 6), sum(n.capacity for n in of)
    if most.unit == PLACE and total > room:
        return (f"the nest{'s' if len(of) > 1 else ''} of {', '.join(_name(n.module) for n in of)} ha{'ve' if len(of) > 1 else 's'} {_said(room, PLACE)}; "
                f"the order needs {_said(total, PLACE)}: make it as smaller orders")
    return None if total <= room else (f"{', '.join(_name(n.module) for n in of)} take{'s' if len(of) == 1 else ''} {_said(room, most.unit)} of "
                                       f"{_name(most.material or 'the material')} at most; the order needs {_said(total, most.unit)}: make it as smaller orders")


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
    found = Stocked(roles=dict(roles), never=[why for role in dict.fromkeys(n.role for n in needed)
                                              if (why := too_much([n for n in needed if n.role == role], quantity))])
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
            if n.unit == PLACE:
                why = None if TAKEN in has and n.capacity is not None else "does not say how many places of its nest are free"
            elif not material:
                why = "is loaded with nothing"
            elif material not in materials:
                why = f"is loaded with {_name(material)}, which the product's bill of material does not name"
            elif n.material and material != n.material:
                why = f"is loaded with {_name(material)}, not with {_name(n.material)}, which the product's process uses there"
            elif AMOUNT not in has:
                why = "does not say how much it has left"
            else:
                why = _lot_unfit(lot, (lots.get(lot) or {}).get("values", {}).get(LOT_STATUS), by_id.get(lot), material, today or date.today())
            if why:
                unfit.append(f"{_name(n.module)} {why}")
            else:
                fit.append(n)
                left[n.module] = n.capacity - float(has[TAKEN]) if n.unit == PLACE else float(has[AMOUNT])
        if not fit:
            found.reasons += unfit
            continue
        most = max(fit, key=lambda n: n.amount + n.error)
        total, has = quantity * (most.amount + most.error), sum(left.values())
        able = [n for n in fit if left[n.module] >= n.amount + n.error]
        if most.unit == PLACE and (has < total or not able):
            found.reasons.append(f"{_said(total, PLACE)} needed in the nest of {', '.join(_name(n.module) for n in fit)}, {_said(max(has, 0.0), PLACE)} free: "
                                 "what was delivered has to be taken out")
            continue
        if has < total or not able:
            parts = [f"{quantity} x {_said(most.amount, most.unit)}"]
            parts += [f"each up to {_said(most.error, most.unit)} more"] if most.error else []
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
