"""The order manager: an order's life from the GUI's request to its end (plan D56 (1)).

    Created   the request read; refused (400) if it cannot be an order
    Planning  its Process AAS generated: the product's Bill of Process and the order's nests, planned (``planning``)
              and published; or, where the order names a Process AAS, that one
    Checked   the backend can run it (else Refused, with why)
    Scheduled the backend's schedule (none yet: bt-controller admits the units in turn)
    Released  the units handed to the backend, each with its index and whether it is sampled
    Running   progress from the backend, and from the store what each unit became, until every unit has ended:
              Finished; or Aborted. Then judged against its goal: Fulfilled or NotFulfilled, and late or not
    Held      on request, from Running, and back

The Order AAS on the AAS server is where an order is kept (``modorder.aas``): the manager is its only writer and reads
the orders back from the server when it starts. One order runs at a time (the first version, D56 (4)).
"""
from __future__ import annotations

import threading

from aas_model.constants import BASE_URL, PRODUCT_ASSET_TYPE

from .aas import order_environment, read_order
from .backends import Backend
from .order import (ABORTED, ACTIVE, CHECKED, CREATED, ENDED, FINISHED, HELD, PLANNING, REFUSED, RELEASED, RUNNING,
                    SCHEDULED, Order, OrderError, requested)
from .planning import CATALOG, line_environments, on_line


class Manager:
    def __init__(self, aas, backend: Backend, planner=None, base: str = f"{BASE_URL}/aas"):
        self.aas, self.backend, self.planner, self.base = aas, backend, planner, base.rstrip("/")
        self.lock = threading.RLock()
        self.orders: dict[int, Order] = {}
        submodels = {sm["id"]: sm for sm in aas.listing("submodels")}
        for shell in aas.listing("shells"):
            held = [submodels[k] for ref in shell.get("submodels") or []
                    if (k := (ref.get("keys") or [{}])[0].get("value")) in submodels]
            order = read_order(shell, held)
            if order is not None and order.id.startswith(f"{self.base}/Order"):
                self.orders[order.number] = order

    def _keep(self, order: Order) -> None:
        """Write the order to its AAS; the AAS server is where it is kept."""
        try:
            self.aas.publish(order_environment(order))
        except RuntimeError as e:
            raise OrderError(503, [f"the AAS server did not take {order.id_short}: {e}"]) from e

    def get(self, number: int) -> Order:
        order = self.orders.get(number)
        if order is None:
            raise OrderError(404, [f"no order {number}"])
        return order

    def listing(self) -> list[dict]:
        return [o.body() for o in sorted(self.orders.values(), key=lambda o: o.number)]

    def products(self) -> list[dict]:
        """The product type AASs on the AAS server an order can name: their id, idShort and display name."""
        found = []
        for shell in self.aas.listing("shells"):
            info = shell.get("assetInformation") or {}
            if (info.get("assetType") or "").startswith(PRODUCT_ASSET_TYPE) and CATALOG not in shell["id"]:
                names = {n.get("language"): n.get("text") for n in shell.get("displayName") or []}
                found.append({"id": shell["id"], "idShort": shell.get("idShort"),
                              "name": names.get("en") or next(iter(names.values()), None) or shell.get("idShort")})
        return sorted(found, key=lambda p: p["name"] or "")

    def process_id(self, order: Order) -> str:
        return f"{self.base}/{order.id_short}ProcessAAS"

    # The life of an order.
    def submit(self, request: dict) -> Order:
        """Take an order from the GUI: Created, kept in its AAS; ``check`` plans it."""
        with self.lock:
            number = max(self.orders, default=0) + 1
            order = requested(number, f"{self.base}/Order{number:04d}", request)
            self._keep(order)
            self.orders[number] = order
            return order

    def check(self, number: int) -> Order:
        """Plan the order's Process AAS (or take the one it names) and ask the backend: Checked, or Refused with why."""
        with self.lock:
            order = self.get(number)
            if order.state != CREATED:
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Created order is checked"])
            order.move(PLANNING, "the order's own Process AAS" if order.process else (self.planner.name if self.planner else ""))
            self._keep(order)
        reasons, warnings = [], []
        if not order.process:
            if self.planner is None:
                reasons.append("no planner, and the order names no Process AAS")
            else:
                line = order.line or getattr(self.planner, "line", None)
                envs = line_environments(self.aas)
                planned = self.planner.plan(order, on_line(envs, line) if line else envs, self.process_id(order))
                reasons += planned.reasons
                warnings += planned.warnings
                if planned.environment is not None:
                    try:
                        self.aas.publish(planned.environment)
                        order.process, order.revision = planned.process, "0"
                    except RuntimeError as e:
                        reasons.append(f"the AAS server did not take the Process AAS: {e}")
        if not reasons:
            found = self.backend.check(order)
            reasons += found.reasons
            warnings += found.warnings
        with self.lock:
            order.warnings += warnings
            if reasons:
                order.reasons = reasons
                order.move(REFUSED, "cannot be run as asked")
            else:
                order.move(CHECKED, f"{order.process} for {self.backend.name}")
            self._keep(order)
            return order

    def release(self, number: int) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state != CHECKED:
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Checked order is released"])
            busy = [o.id_short for o in self.orders.values() if o.state in ACTIVE]
            if busy:
                raise OrderError(409, [f"{', '.join(busy)} still runs; one order at a time"])
            order.schedule()                      # the control recipe: a task per unit (4.16 gaps 4 and 9)
            order.move(SCHEDULED, "no scheduler yet: the backend admits the units in turn")
            try:
                self.backend.submit(order, [{k: u[k] for k in ("index", "line", "sampled")} for u in order.tasks])
            except RuntimeError as e:
                order.tasks = []
                order.move(CHECKED, f"not released: {e}")
                self._keep(order)
                raise OrderError(503, [str(e)]) from e
            order.mark("Released")
            order.move(RELEASED, f"{order.quantity} units to {self.backend.name}")
            order.move(RUNNING)
            self._keep(order)
            return order

    def poll(self) -> list[Order]:
        """Bring the active orders up to date from the backend; those that changed."""
        changed = []
        with self.lock:
            for order in [o for o in self.orders.values() if o.state in (RUNNING, HELD)]:
                try:
                    found = self.backend.progress(order)
                except RuntimeError as e:
                    note = f"progress: {e}"
                    if not order.warnings or order.warnings[-1] != note:
                        order.warnings.append(note)
                        self._keep(order)
                        changed.append(order)
                    continue
                before = (dict(order.progress), [dict(t) for t in order.tasks])
                order.progress = {k: found[k] for k in ("admitted", "running", "finished", "failed")}
                if found.get("units") is not None:
                    order.follow(found["units"])          # what each unit became (4.16 gap 8)
                elif found.get("units_error") and found["units_error"] not in order.warnings:
                    order.warnings.append(found["units_error"])
                moved = before != (order.progress, order.tasks)
                if found.get("done"):
                    if not order.progress["failed"]:      # where the store did not say how each ended: all did well
                        order.mark("Finished", only=("Released", "Running"))
                    order.move(FINISHED, self._ended(order))
                    moved = True
                elif found.get("aborted"):
                    order.reasons.append(f"{self.backend.name} is {found.get('state')}")
                    order.mark("Aborted", only=("Scheduled", "Released", "Running"))
                    order.move(ABORTED)
                    order.judge()
                    moved = True
                if moved:
                    self._keep(order)
                    changed.append(order)
        return changed

    @staticmethod
    def _ended(order: Order) -> str:
        """Judge the order now ended (4.16 gap 6); the note its last state carries."""
        order.judge()
        p = order.progress
        counts = (f"{p['delivered']} delivered, {p['rejected']} rejected" if "delivered" in p
                  else f"{p['finished']} finished")
        return f"{order.outcome}: {counts}, {p['failed']} failed" + (", late" if order.late else "")

    def hold(self, number: int) -> Order:
        return self._command(number, RUNNING, HELD, self.backend.hold)

    def unhold(self, number: int) -> Order:
        return self._command(number, HELD, RUNNING, self.backend.unhold)

    def abort(self, number: int) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state in ENDED:
                raise OrderError(409, [f"{order.id_short} has ended ({order.state})"])
            if order.state in ACTIVE:
                self.backend.abort(order)
            order.reasons.append("aborted on request")
            order.mark("Aborted", only=("Scheduled", "Released", "Running"))
            order.move(ABORTED, "on request")
            order.judge()
            self._keep(order)
            return order

    def _command(self, number: int, before: str, after: str, call) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state != before:
                raise OrderError(409, [f"{order.id_short} is {order.state}, not {before}"])
            call(order)
            order.move(after, "on request")
            self._keep(order)
            return order
