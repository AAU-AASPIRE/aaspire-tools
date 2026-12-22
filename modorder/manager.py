"""The order manager: an order's life from the GUI's request to its end (plan D56 (1)).

    Created   the request read; refused (400) if it cannot be an order
    Planning  its Process AAS generated: the product's Bill of Process and the order's nests, planned (``planning``)
              and published; or, where the order names a Process AAS, that one
    Checked   the backend can run it (else Refused, with why)
    Scheduled the backend's schedule (none yet: bt-controller admits the units in turn); first, where the line's
              resources are not all running, the readiness task that brings them up (D64 (4)), and the units once
              it has succeeded (back to Checked where it failed)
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
from .backends import StoreUnits
from .planning import CATALOG, line_environments, on_line, resource_states

RESOURCE = "https://smartproductionlab.aau.dk/Resource"


class Manager:
    def __init__(self, aas, backend: Backend, planner=None, base: str = f"{BASE_URL}/aas", learn=None):
        self.aas, self.backend, self.planner, self.base = aas, backend, planner, base.rstrip("/")
        self.learn = learn                          # called on a thread of its own when an order ends (modlearn, D65)
        self.lock = threading.RLock()
        self.orders: dict[int, Order] = {}
        self.preparing: dict[int, str] = {}         # an order's readiness task running: its Process AAS (D64 (4))
        # The orders whose deviations are to be read (D66): all at the start (raised while no manager ran), then those
        # running, and those with one not closed yet.
        self.unread: set[int] = set()
        submodels = {sm["id"]: sm for sm in aas.listing("submodels")}
        for shell in aas.listing("shells"):
            held = [submodels[k] for ref in shell.get("submodels") or []
                    if (k := (ref.get("keys") or [{}])[0].get("value")) in submodels]
            order = read_order(shell, held)
            if order is not None and order.id.startswith(f"{self.base}/Order"):
                self.orders[order.number] = order
        self.unread = set(self.orders)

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
        return f"{self.base}/{order.id_short}Process"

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
            busy = [o.id_short for o in self.orders.values() if o.state in ACTIVE or o.number in self.preparing]
            if busy:
                raise OrderError(409, [f"{', '.join(busy)} still runs; one order at a time"])
            order.schedule()                      # the control recipe: a task per unit (4.16 gaps 4 and 9)
            readiness = self._prepare(order)
            if readiness:
                self.preparing[number] = readiness
                order.move(SCHEDULED, f"the line's resources brought up first: {readiness}")
                self._keep(order)
                return order
            return self._start(order)

    def _prepare(self, order: Order) -> str | None:
        """Plan and start the readiness task ``order`` needs (D64 (4)): its Process AAS, None where none is needed (or there
        is no store to tell). OrderError where a resource cannot be brought up or the task not started."""
        store = getattr(self.planner, "store", None)
        if store is None or not hasattr(self.planner, "readiness"):
            return None
        line = order.line or getattr(self.planner, "line", None)
        envs = line_environments(self.aas)
        envs = on_line(envs, line) if line else envs
        resources = [s["id"] for e in envs for s in e["assetAdministrationShells"]
                     if (s.get("assetInformation") or {}).get("assetKind") == "Instance"
                     and ((s.get("assetInformation") or {}).get("assetType") or "").startswith(RESOURCE)]
        try:
            states = resource_states(StoreUnits(store), resources)
        except RuntimeError as e:
            order.warnings.append(f"the line's state not read, so not brought up first: {e}")
            return None
        planned = self.planner.readiness(order, envs, states)
        if planned is None:
            return None
        if planned.reasons:
            order.tasks = []
            raise OrderError(409, planned.reasons)
        try:
            self.aas.publish(planned.task)
            self.aas.publish(planned.environment)
            self.backend.run_task(planned.process)
        except RuntimeError as e:
            order.tasks = []
            raise OrderError(503, [f"the readiness task not started: {e}"]) from e
        return planned.process

    def _start(self, order: Order) -> Order:
        """Hand the order's units to the backend: Released and Running, or back to Checked where it does not take them."""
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
            for number, process in list(self.preparing.items()):
                order = self.orders[number]
                try:
                    state = self.backend.task_state()
                except RuntimeError:
                    continue
                if state == "running":
                    continue
                del self.preparing[number]
                if state == "done":
                    order.history.append({"state": order.state, "at": order.history[-1]["at"],
                                          "note": f"the line's resources are up: {process}"})
                    try:
                        self._start(order)
                    except OrderError:
                        pass                              # back to Checked, with why
                else:
                    order.tasks = []
                    order.reasons.append(f"the readiness task {process} failed: the line's resources are not all up")
                    order.move(CHECKED, "not released")
                    self._keep(order)
                changed.append(order)
            for order in [o for o in self.orders.values() if o.state in (RUNNING, HELD) and o not in changed]:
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
                ended_now = bool(found.get("done") or found.get("aborted"))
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
                if self.learn is not None and ended_now:
                    threading.Thread(target=self._learn, args=(order.number,), daemon=True).start()
            changed += [o for o in self._read_deviations(changed) if o not in changed]
        return changed

    def _read_deviations(self, changed: list[Order]) -> list[Order]:
        """Bring the orders' deviations up to date from the backend, each kept in its order's AAS (D66); those that
        changed. A store that does not answer is asked again at the next poll."""
        self.unread |= {o.number for o in changed} | {o.number for o in self.orders.values() if o.state in ACTIVE}
        asked = [o for o in self.orders.values() if o.number in self.unread or o.open_deviations()]
        if not asked:
            return []
        try:
            found = self.backend.deviations([b for o in asked for b in o.batches()])
        except RuntimeError:
            return []
        moved = []
        for order in asked:
            deviations = sorted((d for b in order.batches() for d in found.get(b, [])), key=lambda d: (d["raisedAt"], d["id"]))
            # one the store no longer has stays as the record last had it
            deviations = [d for d in order.deviations if d["id"] not in {n["id"] for n in deviations}] + deviations
            if deviations != order.deviations:
                order.deviations = deviations
                self._keep(order)
                moved.append(order)
            self.unread.discard(order.number)
        return moved

    def _learn(self, number: int) -> None:
        """What the order's runs say of the line's durations, into its resources' LearnedDurations (D65); a failure
        is logged, never the order's."""
        try:
            self.learn()
        except Exception as e:  # noqa: BLE001 - learning is a side job
            print(f"modlearn after order {number} failed: {e}", flush=True)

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
