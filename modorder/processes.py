"""The Process AASs orders share: planned once for a product on the modules a line has (plan D95).

A unit's process depends on the product, on what the modules on the line can do and how they are set, and on the planner. It does not
depend on the order (its quantity, sampling, goal and due date), nor on where a module stands, what it is loaded with or what was
learned of its durations: the run finds these out. So a planned process is kept under a name made of the product's and a key of all it
depends on (``key``), and the next order with the same key runs it instead of planning. Anything the key covers that changes, a recipe, a
capability, a calibration (the graph holds the inputs worked out from it), the planner itself, gives another key and so a new plan. The
key says too much rather than too little: at worst an order is planned that need not have been.

A process AAS that is there is never planned over, for orders that ran name it. A person who wants another plan withdraws it (its Status
Withdrawn): the next order is planned anew, under the next number. Who can make an order (D76) is asked for each one."""
from __future__ import annotations

import hashlib
import json
import re
from functools import cache
from pathlib import Path

from modsync.aasjson import HARDWARE

from . import changeover as c
from .order import CHECKED, PLANNING, QUEUED, Order, OrderError
from .planning import _linked, line_environments, on_line

RESOURCE = "https://smartproductionlab.aau.dk/Resource"
WITHDRAWN = "Withdrawn"
NAMED = "the order's own Process AAS"           # what an order's history says where the request named its process
SHARED = re.compile(r".*/[^/]+Process_[0-9a-f]{12}(_\d+)?")
# Of a resource: how it is reached, how it looks and who made it say nothing about what it can do.
NOT_READ = ("AssetInterfacesDescription", "AssetInterfacesMappingConfiguration", "Models3D", "Nameplate")
# What changes from order to order, or with the place a module stands at, and the plan does not depend on.
CHANGES = {"Parameters": ("Installation", "MaterialLoad"), "Variables": ("LearnedVariables",)}
POSE = ("X", "Y", "Yaw")                       # what placing a module writes; its height may be read by a calculated input


def _shell(env: dict) -> dict:
    return env["assetAdministrationShells"][0]


def _is_resource(env: dict) -> bool:
    kind = (_shell(env).get("assetInformation") or {}).get("assetType") or ""
    return kind.startswith(RESOURCE) and not kind.startswith(HARDWARE)      # (a part without skills is only looked at)


def _without_place(element):
    """An element without the pose of a ModuleBase in it."""
    if isinstance(element, list):
        return [_without_place(e) for e in element]
    if not isinstance(element, dict):
        return element
    if element.get("idShort") == "ModuleBase" and isinstance(element.get("value"), list):
        return {**element, "value": [e for e in element["value"] if e.get("idShort") not in POSE]}
    return {k: _without_place(v) for k, v in element.items()}


def _read(env: dict) -> dict:
    """What a plan can depend on of a resource."""
    shell, held = _shell(env), {}
    for sm in env.get("submodels") or []:
        name = sm.get("idShort")
        if name not in NOT_READ:
            held[sm["id"]] = _without_place([e for e in sm.get("submodelElements") or [] if e.get("idShort") not in CHANGES.get(name, ())])
    return {"id": shell["id"], "asset": shell.get("assetInformation"), "type": shell.get("derivedFrom"), "submodels": held}


def _whole(env: dict) -> dict:
    return {"shell": {k: v for k, v in _shell(env).items() if k != "submodels"}, "submodels": {sm["id"]: sm for sm in env.get("submodels") or []}}


def _with_its_parts(product: dict, envs: list[dict]) -> list[dict]:
    """The product and what its bill of material names, their parts too; no other product and no lot."""
    by_asset = {k: e for e in envs if not _is_resource(e) for k in (_shell(e)["id"], (_shell(e).get("assetInformation") or {}).get("globalAssetId")) if k}
    found, todo = {}, [product]
    while todo:
        env = todo.pop()
        if _shell(env)["id"] not in found:
            found[_shell(env)["id"]] = env
            todo += [by_asset[a] for a in _linked(env) if a in by_asset]
    return list(found.values())


@cache
def planner_print(root: Path) -> str:
    """What plans, as a digest: another planner, reader, type catalog or vocabulary may plan another process."""
    import aas_model.types
    import modplan

    from modplan.execution.vocabulary import DEFAULT_FILE
    here, types = Path(__file__).parent, Path(aas_model.types.__file__)
    files = [*sorted((root / "pddl_planner" / "execution").glob("*.py")), *sorted(Path(modplan.__file__).parent.rglob("*.py")),
             here / "planning.py", here / "eligibility.py", *(sorted(types.parent.rglob("*.py")) if types.name == "__init__.py" else [types]), DEFAULT_FILE]
    digest = hashlib.sha256()
    for file in files:
        if file.is_file():
            digest.update(file.name.encode() + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


def key(product_id: str, envs: list[dict], line: str | None, planner: str) -> str | None:
    """What the process of a product on the modules of ``envs`` depends on, as 12 digits; None where the product is not there."""
    product = next((e for e in envs if _shell(e)["id"] == product_id), None)
    if product is None:
        return None
    said = {"product": product_id, "line": line, "planner": planner,
            "parts": sorted((_whole(e) for e in _with_its_parts(product, envs)), key=lambda e: e["shell"]["id"]),
            "resources": sorted((_read(e) for e in envs if _is_resource(e)), key=lambda e: e["id"])}
    return hashlib.sha256(json.dumps(said, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def _field(env: dict | None, name: str):
    information = next((sm for sm in (env or {}).get("submodels") or [] if sm.get("idShort") == "ProcessInformation"), {})
    return next((e.get("value") for e in information.get("submodelElements") or [] if e.get("idShort") == name), None)


def _names(env: dict | None, name: str) -> str | None:
    return ((_field(env, name) or {}).get("keys") or [{}])[-1].get("value")


class Processes:
    """The shared processes of the order manager; what it needs of it is ``manager.Manager``'s."""

    def _asked_for(self, order: Order) -> bool:
        """Whether the request named the process the order runs; else it is the manager's to find or plan."""
        if not order.process or order.process == self.process_id(order):
            return False
        return not SHARED.fullmatch(order.process) or any(h["state"] == PLANNING and h.get("note") == NAMED for h in order.history)

    def _kept(self, product: str, envs: list[dict], line: str | None) -> tuple[str | None, dict | None]:
        """The name a process of this product on these modules has, and the one kept under it (None: to be planned); no name where the
        planner does not say what a plan depends on."""
        made_of = self.planner.key(product, envs, line) if hasattr(self.planner, "key") else None
        if made_of is None:
            return None, None
        name = f"{self.base}/{product.rstrip('/').rsplit('/', 1)[-1]}Process_{made_of}"
        process_id, n = name, 1
        while (env := self._process(process_id)) is not None and _field(env, "Status") == WITHDRAWN:
            n += 1
            process_id = f"{name}_{n}"
        whole = env is not None and {"ProcessInformation", "ProcessStructures"} <= {sm.get("idShort") for sm in env["submodels"]}
        return process_id, env if whole else None                       # half of one, its publishing broken off, is planned again

    def _find_or_plan(self, order: Order, envs: list[dict], reasons: list[str], warnings: list[str]) -> bool:
        """The process of an order that names none: the one kept for its product on these modules, or a new one, kept for the next.
        True where it is one kept."""
        with self.sharing:                          # two orders at once: the second finds what the first has planned
            process_id, kept = self._kept(order.product, envs, self._line_of(order))
            if kept is not None:
                matched = self.planner.match(order, envs, kept)
                if not matched.reasons:
                    warnings += matched.warnings
                    order.process, order.revision, order.eligibility = process_id, "0", matched.eligibility
                    return True
                process_id = None                   # who fills its roles cannot be told from it: a plan of the order's own
            planned = self.planner.plan(order, envs, process_id or self.process_id(order))
            reasons += planned.reasons
            warnings += planned.warnings
            order.eligibility = planned.eligibility
            if planned.environment is not None:
                try:
                    self.aas.publish(planned.environment)
                    order.process, order.revision = planned.process, "0"
                except RuntimeError as e:
                    reasons.append(f"the AAS server did not take the Process AAS: {e}")
            return False

    # ── For a GUI ────────────────────────────────────────────────────────────

    def process_for(self, product: str, configuration: str | None = None) -> dict:
        """What an order of ``product`` would run now: {"process": its id, None where it would be planned}. Nothing is planned or kept."""
        line = getattr(self.planner, "line", None)
        envs = line_environments(self.aas)
        if line:
            envs = on_line(envs, line)
            is_now = c.present(envs, {}, line)
            _, layout = self._layout(Order(0, "", product, 1, configuration=configuration), envs, line, is_now)
            envs = c.laid_out(envs, line, layout)
        if not any(_shell(e)["id"] == product for e in envs):
            raise OrderError(404, [f"the AAS server has no product AAS {product}"])
        process_id, kept = self._kept(product, envs, line)
        return {"process": process_id if kept is not None else None}

    def processes(self) -> list[dict]:
        """The shared processes, each with its product, line and status, the orders that ran or will run it, and whether it is the one an
        order on the line as it stands would run."""
        found, now = [], {}
        for shell in self.aas.listing("shells"):
            if not SHARED.fullmatch(shell["id"]):
                continue
            env = self._process(shell["id"])
            product = _names(env, "Product")
            if product not in now:
                try:
                    now[product] = self.process_for(product)["process"]
                except OrderError:
                    now[product] = None
            found.append({"id": shell["id"], "idShort": shell.get("idShort"), "product": product, "line": _names(env, "Line"),
                          "status": _field(env, "Status"), "current": shell["id"] == now[product],
                          "orders": [o.number for o in sorted(self.orders.values(), key=lambda o: o.number) if o.process == shell["id"]]})
        return sorted(found, key=lambda p: (not p["current"], p["idShort"] or ""))

    def withdraw(self, name: str) -> dict:
        """Withdraw a shared process: the next order is planned anew. An order that is to run it still keeps it, so none may be there."""
        process_id = f"{self.base}/{name}"
        with self.sharing, self.lock:
            env = self._process(process_id) if SHARED.fullmatch(process_id) else None
            if env is None:
                raise OrderError(404, [f"no shared process {name}"])
            waits = [o.id_short for o in self.orders.values() if o.process == process_id and o.state in (CHECKED, QUEUED)]
            if waits:
                raise OrderError(409, [f"{', '.join(sorted(waits))} would still run it: abort, or let run, first"])
            information = next(sm for sm in env["submodels"] if sm.get("idShort") == "ProcessInformation")
            next(e for e in information["submodelElements"] if e.get("idShort") == "Status")["value"] = WITHDRAWN
            try:
                self.aas.publish({"assetAdministrationShells": [], "submodels": [information], "conceptDescriptions": []})
            except RuntimeError as e:
                raise OrderError(503, [f"the AAS server did not take it: {e}"]) from e
            return {"id": process_id, "status": WITHDRAWN}
