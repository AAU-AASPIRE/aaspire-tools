"""What a person did to the line's modules, entered into their AASs and the state store (plan D84, D85), and the configurations the
line can be given.

    loaded    a lot put into a module, and how much of it is in there now: what it is loaded with into its AAS (Parameters/
              MaterialLoad, from where a mapping puts part and lot into the store), how much is left into the store. A lot that is
              not released, has expired or is of no part known is not taken, nor a second lot on top of another
    emptied   what was left taken out
    emptied   also: the nest a module puts units into, so that all its places are free again (plan D92)
    counted   (of a nest, by the last place used: a place left out by a failed call stays left out) how much is left corrected, or how many places of the nest are taken, at any time
    placed    the module put at a place of the line, or into the storage: Parameters/Installation and its base's pose

The first, second and fourth only between orders, or while the line is changed over for one. On the operator's page they are the
answer to a task's step; a person may enter them without being asked just as well. What the line is to look like is a line
configuration (an AAS): a name and a module per place, saved from a simulation that did well."""
from __future__ import annotations

import re
from datetime import date

from aas_model.constants import LINE_CONFIGURATION_TYPE
from modreg.service import b64
from modsync.aasjson import at, submodel

from . import changeover as c
from .order import ACTIVE, CHANGING, INTERRUPTED, OrderError, now
from .planning import line_environments, on_line, resource_states
from .stock import AMOUNT, LOT, LOT_STATUS, MATERIAL, TAKEN, _lot_unfit, _name, _said, nest_places

BASE = ("Measurements", "Coordinates", "ModuleBase")


def _in_a_nest(env: dict, load: dict) -> bool:
    """Whether what a module is loaded with stands in a nest it takes units from: its Capacity then says how many places that has, and
    how many are gone which one is next (plan D92)."""
    from modplan.execution import read, takes_in
    return bool(_text(at(load, "Capacity"))) and any(takes_in(cap) is not None for cap in read(env).capabilities)


def _text(element: dict | None) -> str:
    return (element or {}).get("value") or ""


def _derived(env: dict) -> str | None:
    return ((env["assetAdministrationShells"][0].get("derivedFrom") or {}).get("keys") or [{}])[-1].get("value")


def _title(env: dict) -> str:
    shell = env["assetAdministrationShells"][0]
    names = {n.get("language"): n.get("text") for n in shell.get("displayName") or []}
    return names.get("en") or shell.get("idShort") or shell["id"]


class Modules:
    """The modules of the order manager's line; what it needs (its lock, AAS server, planner) is ``manager.Manager``'s."""

    def _the_line(self, line: str | None = None) -> tuple[str, list[dict]]:
        line = line or getattr(self.planner, "line", None)
        if not line:
            raise OrderError(409, ["the order manager has no line"])
        return line, on_line(line_environments(self.aas), line)

    def modules(self) -> dict:
        """The line's modules that can be moved or loaded: where each is, what it is loaded with and how much is left; the places, and
        the lots a module can be loaded from, each with why it may not be used."""
        line, envs = self._the_line()
        store, where = self._store(), c.places(envs, line)
        movable, by_iri = c.movable(envs), {p["iri"]: name for name, p in where.items()}
        mine = [e for e in envs if c._id(e) in movable or at(submodel(e, "Parameters"), "MaterialLoad") is not None
                or nest_places(e) is not None]
        kept = [e for e in envs if at(submodel(e, "Variables"), "Knowledge", "LotStatus") is not None]
        states = resource_states(store, sorted(c._id(e) for e in (*mine, *kept))) if store is not None else {}
        values = lambda i: (states.get(i) or {}).get("values") or {}                                  # noqa: E731
        found = []
        for env in mine:
            i, load = c._id(env), at(submodel(env, "Parameters"), "MaterialLoad")
            entry = {"id": i, "idShort": env["assetAdministrationShells"][0].get("idShort"), "name": _title(env),
                     "place": by_iri.get(values(i).get(c.INSTALLED_AT) or movable.get(i) or ""), "movable": i in movable}
            if load is not None:
                has = values(i)
                entry |= {"material": has.get(MATERIAL) or None, "lot": has.get(LOT) or None,
                          "left": float(has[AMOUNT]) if AMOUNT in has else None, "unit": _text(at(load, "Unit")),
                          "capacity": float(_text(at(load, "Capacity")) or 0) or None, "loaded": float(_text(at(load, "Amount")) or 0),
                          "nest": _in_a_nest(env, load),
                          "loadedAt": _text(at(load, "LoadedAt")) or None, "loadedBy": _text(at(load, "LoadedBy")) or None}
            elif (places := nest_places(env)) is not None:
                entry |= {"places": places, "taken": float(values(i)[TAKEN]) if TAKEN in values(i) else None}
            found.append(entry)
        lots = []
        for env in kept:
            i, part = c._id(env), _derived(env)
            why = _lot_unfit(i, values(i).get(LOT_STATUS), env, part or "", date.today())
            lots.append({"id": i, "idShort": _name(i), "name": _title(env), "material": part,
                         "expires": _text(at(submodel(env, "Parameters"), "ExpiryDate"))[:10] or None,
                         "unfit": why.removeprefix("is loaded from ") if why else None})
        return {"line": line, "modules": sorted(found, key=lambda m: m["idShort"] or ""), "lots": sorted(lots, key=lambda x: x["idShort"]),
                "places": [{"name": name, "iri": p["iri"], "storage": p["storage"]} for name, p in where.items()]}

    def _module(self, name: str, envs: list[dict]) -> dict:
        """The module named by its idShort or its id."""
        found = next((e for e in envs if name in (c._id(e), e["assetAdministrationShells"][0].get("idShort"))), None)
        if found is None:
            raise OrderError(404, [f"the line has no module {name}"])
        return found

    def _between_orders(self, what: str) -> None:
        running = [o.id_short for o in self.orders.values()
                   if (o.state in ACTIVE and o.state not in (CHANGING, INTERRUPTED)) or o.number in self.preparing]
        if running:
            raise OrderError(409, [f"{', '.join(running)} runs: a module is {what} between orders"])
        if self.recovering is not None:
            raise OrderError(409, [f"the line is being brought back for {self.orders[self.recovering].id_short}: a module is {what} after it"])

    def _number(self, amount, name: str = "amount") -> float:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 <= amount < 1e9:
            raise OrderError(400, [f"{name}: how much is in the module now, a number"])
        return float(amount)

    def _loadable(self, name: str, envs: list[dict]) -> tuple[dict, dict, dict]:
        """A module that uses a material up: its AAS, its MaterialLoad, and what the store has of it."""
        env = self._module(name, envs)
        load = at(submodel(env, "Parameters"), "MaterialLoad")
        if load is None:
            raise OrderError(409, [f"{_name(c._id(env))} is loaded with nothing"])
        if (store := self._store()) is None:
            raise OrderError(409, ["no state store: how much is left is kept there"])
        try:
            return env, load, (resource_states(store, [c._id(env)]).get(c._id(env)) or {}).get("values") or {}
        except RuntimeError as e:
            raise OrderError(503, [str(e)]) from e

    def _write(self, env: dict, held: str, path: tuple[str, ...]) -> None:
        """An element of an AAS as it was changed here, back to the server."""
        sm = submodel(env, held)
        element = at(sm, *path)
        try:
            if self.aas.call("PUT", f"submodels/{b64(sm['id'])}/submodel-elements/{'.'.join(path)}", element) == 404:
                raise RuntimeError(f"no {'.'.join(path)} in {sm['id']}")
        except RuntimeError as e:
            raise OrderError(503, [f"the AAS server did not take it: {e}"]) from e

    def _set_amount(self, module: str, amount: float, of: str = AMOUNT) -> None:
        try:
            self._store().set_amount(module, of, amount)
        except RuntimeError as e:
            raise OrderError(503, [f"the state store did not take the amount: {e}"]) from e
        self._look_again()

    def load(self, name: str, lot, amount, by: str = "", material: str | None = None, emptied: bool = False) -> dict:
        """``name`` was loaded from ``lot`` and holds ``amount`` now; ``material``: the part it was asked to be loaded with, where it was;
        ``emptied``: what was left in it was taken out before."""
        amount = self._number(amount)
        if not isinstance(lot, str) or not lot:
            raise OrderError(400, ["lot: the lot it was loaded from"])
        with self.lock:
            self._between_orders("loaded")
            _, envs = self._the_line()
            env, load, has = self._loadable(name, envs)
            module = c._id(env)
            of = next((e for e in envs if lot in (c._id(e), e["assetAdministrationShells"][0].get("idShort"))), None)
            if of is None:
                raise OrderError(409, [f"the AAS server has no lot {lot}"])
            lot, part = c._id(of), _derived(of)
            try:
                status = ((resource_states(self._store(), [lot]).get(lot) or {}).get("values") or {}).get(LOT_STATUS)
            except RuntimeError as e:
                raise OrderError(503, [str(e)]) from e
            if why := _lot_unfit(lot, status, of, material or part or "", date.today()):
                raise OrderError(409, [f"not to be used: {why.removeprefix('is loaded from ')}"])
            left, unit = float(has.get(AMOUNT) or 0.0), _text(at(load, "Unit"))
            if left > 0 and has.get(LOT) != lot and emptied is not True:
                raise OrderError(409, [f"{_name(module)} still holds {_said(left, unit)} of {_name(has.get(LOT) or 'a lot nobody knows')}: "
                                       "one lot at a time, empty it first"])
            most = _text(at(load, "Capacity"))
            if most and amount > float(most):
                raise OrderError(409, [f"{_name(module)} takes {_said(float(most), unit)} at most"])
            if amount != float(most or 0) and _in_a_nest(env, load):
                raise OrderError(409, [f"{_name(module)} counts the places of its nest from a full one: put in a full nest, {_said(float(most), unit)}"])
            for key, value in {"Material": part, "Lot": lot, "Amount": amount, "LoadedAt": now(), "LoadedBy": by}.items():
                c._set(load, key, value)
            self._write(env, "Parameters", ("MaterialLoad",))
            self._set_amount(module, amount)
            return {"module": module, "material": part, "lot": lot, "left": amount, "unit": unit}

    def empty(self, name: str, by: str = "") -> dict:
        """What was left in ``name`` was taken out, or what it had put into its nest."""
        with self.lock:
            self._between_orders("emptied")
            _, envs = self._the_line()
            if nest_places(env := self._module(name, envs)) is not None:
                return self._nest(env, 0.0)
            env, load, _ = self._loadable(name, envs)
            for key, value in {"Material": "", "Lot": "", "Amount": 0.0, "LoadedAt": now(), "LoadedBy": by}.items():
                c._set(load, key, value)
            self._write(env, "Parameters", ("MaterialLoad",))
            self._set_amount(c._id(env), 0.0)
            return {"module": c._id(env), "material": None, "lot": None, "left": 0.0, "unit": _text(at(load, "Unit"))}

    def count(self, name: str, amount) -> dict:
        """``name`` was looked into and holds ``amount`` of what it is loaded with, or has so many places of its nest taken."""
        amount = self._number(amount)
        with self.lock:
            _, envs = self._the_line()
            if nest_places(env := self._module(name, envs)) is not None:
                return self._nest(env, amount)
            env, load, has = self._loadable(name, envs)
            if not has.get(LOT) and amount > 0:
                raise OrderError(409, [f"{_name(c._id(env))} is loaded with nothing known: say from which lot it is"])
            self._set_amount(c._id(env), amount)
            return {"module": c._id(env), "material": has.get(MATERIAL), "lot": has.get(LOT), "left": amount, "unit": _text(at(load, "Unit"))}

    def _nest(self, env: dict, taken: float) -> dict:
        """So many places of the nest a module fills are taken."""
        module, places = c._id(env), nest_places(env)
        if taken != int(taken) or taken > places:
            raise OrderError(409, [f"the nest of {_name(module)} has {places:g} places"])
        if self._store() is None:
            raise OrderError(409, ["no state store: how many places are taken is kept there"])
        self._set_amount(module, taken, TAKEN)
        return {"module": module, "places": places, "taken": taken}

    def place(self, name: str, place, by: str = "") -> dict:
        """``name`` was put at ``place``, a place of the line or its storage."""
        with self.lock:
            self._between_orders("moved")
            line, envs = self._the_line()
            env, where = self._module(name, envs), c.places(envs, line)
            module, movable = c._id(env), c.movable(envs)
            named = next((n for n, p in where.items() if place in (n, n.removeprefix("Place_"), p["iri"])), None)
            if module not in movable:
                raise OrderError(409, [f"{_name(module)} is not one of the modules that can be moved"])
            if named is None:
                raise OrderError(400, [f"place: one of {', '.join(where)}"])
            there = [m for m, p in movable.items() if m != module and p == where[named]["iri"]]
            if there and not where[named]["storage"]:
                raise OrderError(409, [f"{_name(there[0])} is at {c.said_place(named)}: take it off first"])
            c.put_at(env, where[named], now(), by)
            if not where[named]["storage"] and at(submodel(env, "Variables"), *BASE) is not None:
                self._write(env, "Variables", BASE)
            self._write(env, "Parameters", ("Installation",))       # last: it is what the changeover waits for
            self._look_again()
            return {"module": module, "place": named}

    # ── The line configurations ──────────────────────────────────────────────

    def configurations(self) -> list[dict]:
        """The line configurations on the AAS server, each with why the line cannot be given it."""
        shells = [s for s in self.aas.listing("shells") if (s.get("assetInformation") or {}).get("assetType") == LINE_CONFIGURATION_TYPE]
        if not shells:
            return []
        found = [self._configuration(s["id"]) for s in shells]
        line, envs = self._the_line()
        return [{**f, "problems": c.unfit(f, envs, line)} for f in sorted(found, key=lambda f: f["createdAt"] or "", reverse=True)]

    def configure(self, request: dict) -> dict:
        """Keep a layout as a line configuration: {"name", "modules": {module: place}, optionally "note"}; a module it does not name is in
        storage. The layout is not brought about by this: an order that asks for it is."""
        from aas_model.configuration_template import line_configuration
        from aas_model.id_injector import inject_ids
        from modreg.model import environment
        name, modules = (request or {}).get("name"), (request or {}).get("modules")
        if not isinstance(name, str) or not name.strip() or not isinstance(modules, dict) or not modules \
                or not all(isinstance(p, str) for p in modules.values()):
            raise OrderError(400, ["name, and modules: a place for each module on the line"])
        with self.lock:
            line, envs = self._the_line()
            where = c.places(envs, line)
            placed = {c._id(self._module(m, envs)): p if p in where else f"Place_{p}" for m, p in modules.items()}
            chosen = {"name": name.strip(), "line": line, "modules": placed}
            if why := c.unfit(chosen, envs, line):
                raise OrderError(409, why)
            taken = [int(m[1]) for s in self.aas.listing("shells") if (m := re.fullmatch(rf"{re.escape(self.base)}/LineConfiguration(\d+)", s["id"]))]
            made = line_configuration(f"{self.base}/LineConfiguration{max(taken, default=0) + 1:02d}", chosen["name"], line, placed,
                                      now(), request.get("note") or "")
            inject_ids(made)
            env = environment(made)
            try:
                self.aas.publish(env)
            except RuntimeError as e:
                raise OrderError(503, [f"the AAS server did not take it: {e}"]) from e
            return {**c.configuration(env["assetAdministrationShells"][0], env["submodels"]), "problems": []}
