"""The order manager: an order's life from the GUI's request to its end (plan D56 (1)).

    Created   the request read; refused (400) if it cannot be an order
    Checked   the backend can run it: the product, the nests, a Process AAS pinned (else Refused, with why)
    Scheduled the backend's schedule (none yet: bt-controller admits the units in turn)
    Released  the units handed to the backend, each with its index and whether it is sampled
    Running   progress from the backend, until every unit has ended: Finished; or Aborted
    Held      on request, from Running, and back

The manager is the only writer of the Order AAS (``modorder.aas``) and keeps each order as JSON in its folder, so
it starts again where it was. One order runs at a time (the first version, D56 (4)).
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from aas_model.constants import BASE_URL

from .aas import order_environment
from .backends import Backend
from .order import (ABORTED, ACTIVE, CHECKED, ENDED, FINISHED, HELD, REFUSED, RELEASED, RUNNING, SCHEDULED, Order,
                    OrderError, requested)


class Manager:
    def __init__(self, folder: Path | str, backend: Backend, aas=None, base: str = f"{BASE_URL}/aas"):
        self.folder, self.backend, self.aas, self.base = Path(folder), backend, aas, base.rstrip("/")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.orders: dict[int, Order] = {}
        for file in sorted(self.folder.glob("Order*.json")):
            order = Order.load(json.loads(file.read_text(encoding="utf-8")))
            self.orders[order.number] = order

    # Keeping and publishing.
    def _keep(self, order: Order) -> None:
        (self.folder / f"{order.id_short}.json").write_text(json.dumps(order.body(), indent=2), encoding="utf-8")
        if self.aas is not None:
            try:
                self.aas.publish(order_environment(order))
            except RuntimeError as e:          # the AAS server is the order's mirror; the folder keeps it
                if f"publish: {e}" not in order.warnings:
                    order.warnings.append(f"publish: {e}")

    def get(self, number: int) -> Order:
        order = self.orders.get(number)
        if order is None:
            raise OrderError(404, [f"no order {number}"])
        return order

    def listing(self) -> list[dict]:
        return [o.body() for o in sorted(self.orders.values(), key=lambda o: o.number)]

    # The life of an order.
    def submit(self, request: dict) -> Order:
        """Take an order from the GUI and check it; Refused with its reasons where the backend cannot run it."""
        with self.lock:
            number = max(self.orders, default=0) + 1
            order = requested(number, f"{self.base}/Order{number:04d}", request)
            found = self.backend.check(order)
            order.warnings += found.warnings
            if found.reasons:
                order.reasons = found.reasons
                order.move(REFUSED, f"{self.backend.name} cannot run it")
            else:
                order.process, order.revision = found.process, found.revision
                order.move(CHECKED, f"{self.backend.name}; {order.process} pinned at revision {order.revision}")
            self.orders[number] = order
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
            order.move(SCHEDULED, "no scheduler yet: the backend admits the units in turn")
            try:
                self.backend.submit(order, order.units())
            except RuntimeError as e:
                order.move(CHECKED, f"not released: {e}")
                self._keep(order)
                raise OrderError(503, [str(e)]) from e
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
                        changed.append(order)
                    continue
                progress = {k: found[k] for k in ("admitted", "running", "finished", "failed")}
                moved = progress != order.progress
                order.progress = progress
                if found.get("done"):
                    order.move(FINISHED, f"{progress['finished']} finished, {progress['failed']} failed")
                    moved = True
                elif found.get("aborted"):
                    order.reasons.append(f"{self.backend.name} is {found.get('state')}")
                    order.move(ABORTED)
                    moved = True
                if moved:
                    self._keep(order)
                    changed.append(order)
        return changed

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
            order.move(ABORTED, "on request")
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
