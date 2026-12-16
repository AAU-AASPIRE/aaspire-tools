"""The backends an order runs on (plan D56 (2)): one contract, check, submit, progress, hold and abort.

``BtController`` runs an order on bt-controller (its REST API, ``docs/ARCHITECTURE.md`` there): the order's Process
AAS, found and pinned when the order is checked, is started as one batch of ``quantity`` units. The scheduler (CP-SAT,
plan step 8) is not between them yet, so Scheduled passes straight on; bt-controller's batch admits the units in
turn. An adapter for AAS-MAS's agents (its manager's ``POST /orders``) is to come, without changing AAS-MAS.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Protocol

from modreg.service import AasServer, b64

from .order import Order

PROCESS_INFORMATION = "https://smartproductionlab.aau.dk/ProcessInformation/1/0/Submodel"


@dataclass
class Checked:
    """What a backend found: the Process AAS it will run (pinned with its revision), and what stops the order."""
    process: str | None = None
    revision: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Backend(Protocol):
    name: str

    def check(self, order: Order) -> Checked: ...
    def submit(self, order: Order, units: list[dict]) -> None: ...
    def progress(self, order: Order) -> dict: ...        # admitted, running, finished, failed, done, state
    def hold(self, order: Order) -> None: ...
    def unhold(self, order: Order) -> None: ...
    def abort(self, order: Order) -> None: ...


def reference_value(element: dict | None) -> str | None:
    keys = ((element or {}).get("value") or {}).get("keys") or []
    return keys[-1]["value"] if keys else None


def elements(submodel: dict) -> dict[str, dict]:
    return {e["idShort"]: e for e in submodel.get("submodelElements") or []}


class Processes:
    """The Process AASs on an AAS server, by the product and line their ProcessInformation names."""

    def __init__(self, aas: AasServer):
        self.aas = aas

    def candidates(self, product: str, line: str | None) -> list[dict]:
        owner = {ref["keys"][0]["value"]: shell["id"] for shell in self.aas.listing("shells")
                 for ref in shell.get("submodels") or [] if ref.get("keys")}
        found = []
        for sm in self.aas.listing("submodels"):
            if ((sm.get("semanticId") or {}).get("keys") or [{}])[0].get("value") != PROCESS_INFORMATION:
                continue
            info = elements(sm)
            if reference_value(info.get("Product")) != product:
                continue
            if line and reference_value(info.get("Line")) != line:
                continue
            if sm["id"] in owner:
                found.append({"process": owner[sm["id"]], "line": reference_value(info.get("Line")),
                              "revision": (info.get("RecipeRevision") or {}).get("value"),
                              "status": (info.get("Status") or {}).get("value")})
        return found

    def info(self, process: str) -> dict | None:
        shell = self.aas.get(f"shells/{b64(process)}")
        if shell is None:
            return None
        for ref in shell.get("submodels") or []:
            sm = self.aas.get(f"submodels/{b64(ref['keys'][0]['value'])}")
            if sm and ((sm.get("semanticId") or {}).get("keys") or [{}])[0].get("value") == PROCESS_INFORMATION:
                info = elements(sm)
                return {"process": process, "product": reference_value(info.get("Product")),
                        "line": reference_value(info.get("Line")),
                        "revision": (info.get("RecipeRevision") or {}).get("value"),
                        "status": (info.get("Status") or {}).get("value"), "shell": shell}
        return {"process": process, "shell": shell}


def has_tree(aas: AasServer, shell: dict) -> bool:
    """Whether the Process AAS holds a behaviour tree bt-controller can run (its Policy submodel, D28)."""
    for ref in shell.get("submodels") or []:
        sm = aas.get(f"submodels/{b64(ref['keys'][0]['value'])}")
        if sm and sm.get("idShort") == "Policy" and "BehaviourTree" in elements(sm):
            return True
    return False


class BtController:
    """bt-controller as an order's backend: one order at a time, as one batch."""
    name = "bt-controller"

    def __init__(self, url: str, aas: AasServer, allow_draft: bool = False, timeout: float = 10):
        self.url, self.aas, self.allow_draft, self.timeout = url.rstrip("/"), aas, allow_draft, timeout
        self.processes = Processes(aas)

    # The controller's REST API.
    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{self.url}/{path}", data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"bt-controller {method} /{path}: HTTP {e.code} {e.read()[:300]!r}") from e
        except (OSError, ValueError) as e:
            raise RuntimeError(f"bt-controller {method} /{path}: {e}") from e

    def health(self) -> dict:
        return self._call("GET", "health")

    def check(self, order: Order) -> Checked:
        found = Checked()
        if self.aas.get(f"shells/{b64(order.product)}") is None:
            found.reasons.append(f"the AAS server has no product AAS {order.product}")
        for name in ("source", "good", "reject"):
            nest = getattr(order, name)
            if nest and self.aas.get(f"shells/{b64(nest)}") is None:
                found.reasons.append(f"{name}: the AAS server has no AAS {nest}")
        if order.sampling.kind != "All":
            # bt-controller admits units it mints itself; it cannot yet take facts per unit (plan 4.16, gap 5).
            found.reasons.append("bt-controller cannot take sampled units yet (plan 4.16, gap 5): sampling All only")
        if order.process:
            info = self.processes.info(order.process)
            if info is None:
                found.reasons.append(f"the AAS server has no Process AAS {order.process}")
                return found
            if info.get("product") not in (None, order.product):
                found.reasons.append(f"{order.process} is the process of {info['product']}, not of {order.product}")
            chosen = info
        else:
            candidates = self.processes.candidates(order.product, order.line)
            usable = [c for c in candidates if c["status"] == "Approved" or (self.allow_draft and c["status"] == "Draft")]
            if not usable:
                where = f" on {order.line}" if order.line else ""
                seen = ", ".join(f"{c['process']} ({c['status']})" for c in candidates) or "none"
                found.reasons.append(f"no {'approved or draft' if self.allow_draft else 'approved'} Process AAS for "
                                     f"{order.product}{where} (found: {seen}); the planner makes one")
                return found
            usable.sort(key=lambda c: (c["status"] == "Approved", int(c["revision"] or 0)), reverse=True)
            if len({c["process"] for c in usable}) > 1:
                found.warnings.append("several Process AASs fit; pinned " + usable[0]["process"])
            chosen = self.processes.info(usable[0]["process"]) or {}
        status = chosen.get("status")
        if status == "Withdrawn" or (status == "Draft" and not self.allow_draft):
            found.reasons.append(f"{chosen['process']} is {status}, not Approved")
        elif status == "Draft":
            found.warnings.append(f"{chosen['process']} is a Draft (allowed on this manager)")
        if chosen.get("shell") and not has_tree(self.aas, chosen["shell"]):
            found.reasons.append(f"{chosen['process']} has no behaviour tree (Policy/BehaviourTree) for bt-controller")
        found.process, found.revision = chosen.get("process"), chosen.get("revision")
        return found

    def submit(self, order: Order, units: list[dict]) -> None:
        state = self.health().get("state")
        if state in ("COMPLETE", "STOPPED"):
            self._call("POST", "operations/Reset")
            state = self.health().get("state")
        if state != "IDLE":
            raise RuntimeError(f"bt-controller is {state}, not IDLE: it runs another batch")
        self._call("POST", "operations/Start", {"Process": order.process, "Quantity": order.quantity,
                                                "Instances": order.instances, "TaskKind": "production",
                                                "Batch": order.id})

    def progress(self, order: Order) -> dict:
        health = self.health()
        batch, state = health.get("batch") or {}, health.get("state")
        # A unit that ended rejected succeeded too (its goal allows it): good and rejected apart need the store.
        finished, failed = batch.get("succeeded", 0), batch.get("failed", 0)
        return {"state": state, "admitted": batch.get("admitted", 0), "running": batch.get("running", 0),
                "finished": finished, "failed": failed,
                "done": state == "COMPLETE", "aborted": state in ("ABORTED", "STOPPED")}

    def hold(self, order: Order) -> None:
        self._call("POST", "operations/Hold")

    def unhold(self, order: Order) -> None:
        self._call("POST", "operations/Unhold")

    def abort(self, order: Order) -> None:
        self._call("POST", "operations/Abort")
