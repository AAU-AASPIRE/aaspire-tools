"""The backends an order runs on (plan D56 (2)): one contract, check, submit, progress, hold and abort.

``BtController`` runs an order on bt-controller (its REST API, ``docs/ARCHITECTURE.md`` there): the order's Process
AAS, the precedence graph planned for it (``modorder.planning``), is started as one batch of ``quantity`` units. The
scheduler (CP-SAT, plan step 8) is not between them yet, so Scheduled passes straight on; bt-controller's batch admits
the units in turn and compiles each unit's tree from the graph, once it does (plan 4.14 step 7: today it still reads a
tree from a Policy submodel). An adapter for AAS-MAS's agents (its manager's ``POST /orders``) is to come, without
changing AAS-MAS.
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


PROCESS_STRUCTURE = "https://smartproductionlab.aau.dk/ProcessStructure/2/0/Submodel"


def submodel_of(aas: AasServer, shell: dict, semantic_id: str) -> dict | None:
    for ref in shell.get("submodels") or []:
        sm = aas.get(f"submodels/{b64(ref['keys'][0]['value'])}")
        if sm and ((sm.get("semanticId") or {}).get("keys") or [{}])[0].get("value") == semantic_id:
            return sm
    return None


class BtController:
    """bt-controller as an order's backend: one order at a time, as one batch."""
    name = "bt-controller"

    def __init__(self, url: str, aas: AasServer, timeout: float = 10):
        self.url, self.aas, self.timeout = url.rstrip("/"), aas, timeout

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
        """Whether bt-controller can run the order: its Process AAS holds a precedence graph (a ProcessStructure) of the
        order's product, and the order asks for nothing the controller cannot take."""
        found = Checked(process=order.process)
        shell = self.aas.get(f"shells/{b64(order.process)}") if order.process else None
        if shell is None:
            found.reasons.append(f"the AAS server has no Process AAS {order.process}")
            return found
        info = submodel_of(self.aas, shell, PROCESS_INFORMATION)
        product = reference_value(elements(info).get("Product")) if info else None
        if product not in (None, order.product):
            found.reasons.append(f"{order.process} is the process of {product}, not of {order.product}")
        if submodel_of(self.aas, shell, PROCESS_STRUCTURE) is None:
            found.reasons.append(f"{order.process} holds no precedence graph (ProcessStructure 2.0)")
        if order.sampling.kind != "All":
            # bt-controller admits units it mints itself; it cannot yet take facts per unit (plan 4.16, gap 5).
            found.reasons.append("bt-controller cannot take sampled units yet (plan 4.16, gap 5): sampling All only")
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
