"""The order manager: an order's life from the GUI's request to its end (plan D56 (1)).

    Created   the request read; refused (400) if it cannot be an order
    Planning  its Process AAS generated: the product's Bill of Process and the order's nests, planned (``planning``)
              and published; or, where the order names a Process AAS, that one
    Checked   the backend can run it (else Refused, with why); what the modules lack of its material is a warning
    Scheduled the backend's schedule (none yet: bt-controller admits the units in turn); first, where the line's
              resources are not all running, the readiness task that brings them up (D64 (4)), and the units once
              it has succeeded (back to Checked where it failed)
    Released  the units handed to the backend, each with its index and whether it is sampled; not while the modules
              hold too little of its material, or one it may not use (D84): it stays Checked until somebody loads them
    Running   progress from the backend, and from the store what each unit became, until every unit has ended:
              Finished; or Aborted. Then judged against its goal: Fulfilled or NotFulfilled, and late or not
    Held      on request, from Running, and back

A Checked order may also be put into the queue (D85, ``queueing``): Queued until its turn comes, then ChangingOver while the
line is made ready for it, and Scheduled as above. What a person does to the line meanwhile, a module moved, loaded or
counted, they enter through ``modules``.

A task of it that failed raised a deviation (D66), kept in the order's AAS. Its recovery is planned on request
(``modorder.recovery``), runs once a person has approved it, and closes it once the store shows it is in order again;
one at a time, and never beside an order. It closes the order's other deviations about the same unit with it, and a
person may close one that no longer applies without a recovery, with a reason. No order is released while a shuttle in Maintenance stands at a module.

The Order AAS on the AAS server is where an order is kept (``modorder.aas``): the manager is its only writer and reads
the orders back from the server when it starts. One order runs at a time (the first version, D56 (4)). The queue does not run
after a start: a person starts it.
"""
from __future__ import annotations

import threading

from aas_model.constants import BASE_URL, PRODUCT_ASSET_TYPE

from modreg.service import b64

from .aas import order_environment, read_order
from .backends import Backend
from .changeover import in_storage, on_the_line
from .modules import Modules
from .order import (ABORTED, ACTIVE, CHANGING, CHECKED, CREATED, ENDED, FINISHED, HELD, PLANNING, QUEUED, REFUSED, RELEASED,
                    RUNNING, SCHEDULED, Order, OrderError, instant, now, readiness_process, requested)
from .backends import StoreUnits
from .planning import CATALOG, line_environments, on_line, resource_states
from .queueing import Queueing
from .recovery import HELD_BY, OCCUPANCY, blocking, claimed, freed, in_words, standing, unit_values
from .stock import Stocked

RESOURCE = "https://smartproductionlab.aau.dk/Resource"


SETTLING = 5                    # polls: how long the store may take to show what a recovery that succeeded has done


def instances(envs: list[dict]) -> list[str]:
    """The resources among ``envs``: their AAS ids."""
    return [s["id"] for e in envs for s in e["assetAdministrationShells"]
            if (s.get("assetInformation") or {}).get("assetKind") == "Instance"
            and ((s.get("assetInformation") or {}).get("assetType") or "").startswith(RESOURCE)]


class Manager(Queueing, Modules):
    def __init__(self, aas, backend: Backend, planner=None, base: str = f"{BASE_URL}/aas", learn=None):
        self.aas, self.backend, self.planner, self.base = aas, backend, planner, base.rstrip("/")
        self.learn = learn                          # called on a thread of its own when an order ends (modlearn, D65)
        self.lock = threading.RLock()
        self.orders: dict[int, Order] = {}
        self.called_off: set[int] = set()          # orders being aborted: a release under way begins nothing for them
        self.preparing: dict[int, str] = {}         # an order's readiness task running: its Process AAS (D64 (4))
        # The orders whose deviations are to be read (D66): all at the start (raised while no manager ran), then those
        # running, and those with one not closed yet.
        self.unread: set[int] = set()
        self.stopping: set[int] = set()             # orders aborted here whose backend has not come to rest since
        self.unwritten: set[int] = set()            # orders the AAS server did not take after something had begun or ended for them
        submodels = {sm["id"]: sm for sm in aas.listing("submodels")}
        for shell in aas.listing("shells"):
            held = [submodels[k] for ref in shell.get("submodels") or []
                    if (k := (ref.get("keys") or [{}])[0].get("value")) in submodels]
            order = read_order(shell, held)
            if order is not None and order.id.startswith(f"{self.base}/Order"):
                self.orders[order.number] = order
        self.unread = set(self.orders)
        # The recovery running (D66 (5)): its order's number and its deviation; the store's answers since it ended.
        self.recovering: tuple[int, str] | None = next(
            ((o.number, v["id"]) for o in self.orders.values() for v in o.deviations
             if (v.get("recovery") or {}).get("result") == "Running"), None)
        self.settling = 0
        self.basis: dict[str, object] = {}          # what each recovery was planned from, by its deviation
        self.able: dict[int, dict] = {}             # who may fill an order's roles whatever they are loaded with, by its number
        # The queue (D85, ``queueing``): whether it runs, why it stopped, what a person is asked, the order whose turn it is, and
        # what was worked out: how the line is, how each order finds and leaves it, what its changeover answers, by its number.
        self.queue_runs, self.queue_said, self.waits, self.version = False, "", None, 0
        # An order that was released before the start is followed as well: how it ends decides whether the next may begin. A changeover
        # that ran is followed to its end, but its order begins only once a person starts the queue.
        self.turn: int | None = next((o.number for o in self.orders.values() if o.state in (SCHEDULED, *ACTIVE)), None)
        self.by_hand = self.turn is not None and self.orders[self.turn].state != CHANGING      # released, not by the queue
        self.goes_on = False
        self.preparing = {o.number: readiness_process(o.id) for o in self.orders.values() if o.state == SCHEDULED}
        self.settling_line, self.seen = 0, None
        self.outlook: dict[int, dict] = {}
        self.questions: dict[int, tuple] = {}
        self.planned_for: dict[int, set[str]] = {}  # the modules on the line an order's process was planned on
        self.look, self.planning = threading.Event(), threading.Lock()      # look: the forecast is to be made again
        if self.queued():
            self.look.set()

    def _store(self) -> StoreUnits | None:
        url = getattr(self.planner, "store", None)
        return StoreUnits(url) if url else None

    def _line_of(self, order: Order) -> str | None:
        return order.line or getattr(self.planner, "line", None)

    def _keep(self, order: Order) -> None:
        """Write the order to its AAS; the AAS server is where it is kept."""
        try:
            self.aas.publish(order_environment(order))
        except RuntimeError as e:
            raise OrderError(503, [f"the AAS server did not take {order.id_short}: {e}"]) from e
        self.unwritten.discard(order.number)

    def _record(self, order: Order) -> None:
        """Write down what has happened already to an order: where the AAS server does not take it, again at the next poll."""
        try:
            self._keep(order)
        except OrderError as e:
            self.unwritten.add(order.number)
            print(f"modorder: {e}; written again later", flush=True)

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

    def _process(self, process_id: str) -> dict | None:
        """The environment of a Process AAS on the server; None where it holds none (the backend then says so)."""
        shell = self.aas.get(f"shells/{b64(process_id)}")
        if shell is None:
            return None
        held = [self.aas.get(f"submodels/{b64(ref['keys'][0]['value'])}") for ref in shell.get("submodels") or []]
        return {"assetAdministrationShells": [shell], "submodels": [sm for sm in held if sm]}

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
        try:
            self._plan_or_match(order, reasons, warnings)
        except OrderError as e:                      # the configuration it asks for is none of the line's
            reasons += e.reasons
        except RuntimeError as e:                    # the AAS server did not answer: refused, not left in Planning
            reasons.append(str(e))
        if not reasons:
            found = self.backend.check(order)
            reasons += found.reasons
            warnings += found.warnings
        if not reasons:
            try:
                stocked = self._stocked(order)
                warnings += [f"not to be released yet: {r}" for r in stocked.reasons] + stocked.warnings
            except RuntimeError as e:                # asked again when it is released
                warnings.append(f"what the modules hold is not known: {e}")
        with self.lock:
            order.warnings += warnings
            if reasons:
                order.reasons = reasons
                order.move(REFUSED, "cannot be run as asked")
            else:
                order.move(CHECKED, f"{order.process} for {self.backend.name}")
            self._keep(order)
            return order

    def _plan_or_match(self, order: Order, reasons: list[str], warnings: list[str], envs: list[dict] | None = None) -> None:
        """Its Process AAS, planned and published or the one it names, and who can run it (D76), into the order. ``envs``: the line
        it is made on; none: as its configuration has it, or as it stands."""
        def line_for_it():
            line = self._line_of(order)
            whole = line_environments(self.aas)
            return self._planned_line(order, on_line(whole, line) if line else whole, line)
        if not order.process or order.process == self.process_id(order):
            if self.planner is None:
                reasons.append("no planner, and the order names no Process AAS")
            else:
                planned = self.planner.plan(order, envs or line_for_it(), self.process_id(order))
                reasons += planned.reasons
                warnings += planned.warnings
                order.eligibility = planned.eligibility
                if planned.environment is not None:
                    try:
                        self.aas.publish(planned.environment)
                        order.process, order.revision = planned.process, "0"
                    except RuntimeError as e:
                        reasons.append(f"the AAS server did not take the Process AAS: {e}")
        elif hasattr(self.planner, "match") and (process := self._process(order.process)) is not None:
            matched = self.planner.match(order, envs or line_for_it(), process)           # one it names: who can run it (D76)
            reasons += matched.reasons
            warnings += matched.warnings
            order.eligibility = matched.eligibility

    @staticmethod
    def _stored_away(roles: dict[str, list[str]], envs: list[dict], line: str | None) -> list[str]:
        """The roles of an order only modules in storage could fill: they make nothing there (D85)."""
        away = in_storage(envs, line)
        return [f"{', '.join(m.rsplit('/', 1)[-1] for m in able)} is in storage: queue the order, and the changeover is planned"
                for able in roles.values() if able and not set(able) - away]

    def _stocked(self, order: Order) -> Stocked:
        """Whether the modules hold what the order uses up now (D84); nothing to say without a store or a planner."""
        roles = self.able.setdefault(order.number, dict(order.eligibility.get("roles") or {}))
        if self.planner is None:
            return Stocked(roles=roles)
        line, envs = self._line_of(order), line_environments(self.aas)
        envs = on_line(envs, line) if line else envs
        if missing := self._stored_away(roles, envs, line):
            return Stocked(missing, roles=roles)
        away = in_storage(envs, line)
        roles = {r: [m for m in able if m not in away] for r, able in roles.items()}
        store = self._store()
        if store is None or not hasattr(self.planner, "stocked") or (process := self._process(order.process)) is None:
            return Stocked(roles=roles)
        return self.planner.stocked(order, on_the_line(envs, line), process, roles, store)

    def release(self, number: int) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state != CHECKED:
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Checked order is released"])
            if why := self._not_as_asked(order):
                raise OrderError(409, why)
        self._refit(order)
        with self.lock:
            if order.state != CHECKED:
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Checked order is released"])
            self._release(order)
            self.turn, self.by_hand = number, True
            self._look_again()
            return order

    def _release(self, order: Order) -> Order:
        """Release an order that is Checked, or whose turn in the queue has come."""
        number = order.number
        with self.lock:
            busy = [o.id_short for o in self.orders.values() if (o.state in ACTIVE and o is not order) or o.number in self.preparing]
            if busy:
                raise OrderError(409, [f"{', '.join(busy)} still runs; one order at a time"])
            if self.recovering:
                raise OrderError(409, [f"a deviation of {self.orders[self.recovering[0]].id_short} is being recovered"])
            try:                                  # since it was Checked its Process AAS may have changed, or the form read
                reasons = self.backend.check(order).reasons
                stocked = Stocked(reasons) if reasons else self._stocked(order)
            except RuntimeError as e:
                raise OrderError(503, [str(e)]) from e
            if stocked.reasons:
                raise OrderError(409, stocked.reasons)
            order.warnings += [w for w in stocked.warnings if w not in order.warnings]
            if stocked.roles != (order.eligibility.get("roles") or {}):
                order.eligibility = {**order.eligibility, "roles": stocked.roles}
                self._keep(order)                 # the backend reads there who may fill a role
            order.reasons = []                    # why an earlier release came to nothing
            order.schedule()                      # the control recipe: a task per unit (4.16 gaps 4 and 9)
            try:
                readiness = self._prepare(order)
            except RuntimeError as e:             # the AAS server did not answer: nothing has begun
                order.tasks = []
                raise OrderError(503, [str(e)]) from e
            if readiness:
                self.preparing[number] = readiness
                order.move(SCHEDULED, f"the line's resources brought up first: {readiness}")
                self._record(order)
                return order
            self._go_on(order)
            return self._start(order)

    def _prepare(self, order: Order) -> str | None:
        """Plan and start the readiness task ``order`` needs (D64 (4)): its Process AAS, None where none is needed (or there
        is no store to tell). OrderError where a resource cannot be brought up or the task not started."""
        store = getattr(self.planner, "store", None)
        if store is None or not hasattr(self.planner, "readiness"):
            return None
        line = self._line_of(order)
        envs = line_environments(self.aas)
        envs = on_the_line(on_line(envs, line), line) if line else envs
        try:
            states = resource_states(StoreUnits(store), instances(envs))
        except RuntimeError as e:
            order.warnings.append(f"the line's state not read, so not brought up first: {e}")
            return None
        try:
            blocked = blocking(StoreUnits(store), envs, states)
        except RuntimeError as e:
            blocked = [f"whether a shuttle stands in the way is not known: {e}"]
        if blocked:
            order.tasks = []
            raise OrderError(409, blocked)
        planned = self.planner.readiness(order, envs, states)
        if planned is None:
            return None
        if planned.reasons:
            order.tasks = []
            raise OrderError(409, planned.reasons)
        try:
            self.aas.publish(planned.task)
            self.aas.publish(planned.environment)
            self._go_on(order)
            self.backend.run_task(planned.process)
        except RuntimeError as e:
            order.tasks = []
            raise OrderError(503, [f"the readiness task not started: {e}"]) from e
        return planned.process

    # The recovery of a deviation (D66 (5)).
    def _question(self, order: Order, deviation: dict):
        """What the deviation leaves in question now: the line, its states, the unit's values, what is unresolved, and
        the facts a plan rests on."""
        store = getattr(self.planner, "store", None)
        if store is None or not hasattr(self.planner, "recovery"):
            raise OrderError(409, ["no state store or no planner: a recovery is planned from the store's state"])
        try:
            line = self._line_of(order)
            envs = line_environments(self.aas)
            envs = on_the_line(on_line(envs, line), line) if line else envs
            states = resource_states(StoreUnits(store), instances(envs))
            unit = unit_values(StoreUnits(store), deviation.get("unit"))
        except RuntimeError as e:
            raise OrderError(503, [f"the line's state is not read: {e}"]) from e
        basis = ({r: (s.get("state"), s.get("mode"), (s.get("values") or {}).get(OCCUPANCY)) for r, s in states.items()},
                 unit.get(HELD_BY))
        left = self.planner.unresolved(deviation, envs, states, unit)
        left.claimed = claimed(states, order.failed_tasks(deviation))
        if left.planned:
            left.also = standing(envs, states, left, order.recovery_failed_on())
        return envs, states, unit, left, basis

    def _recoverable(self, number: int, deviation_id: str) -> tuple[Order, dict]:
        order = self.get(number)
        deviation = order.deviation(deviation_id)
        if deviation["state"] == "Closed":
            raise OrderError(409, [f"{deviation_id} is closed"])
        busy = [o.id_short for o in self.orders.values() if o.state in ACTIVE or o.number in self.preparing]
        if busy:
            raise OrderError(409, [f"{', '.join(busy)} still runs; a deviation is recovered once it has ended"])
        if self.recovering:
            raise OrderError(409, ["another recovery runs; one at a time, there is one service point"])
        return order, deviation

    def recover(self, number: int, deviation_id: str, in_place: bool = False) -> Order:
        """Plan the recovery of a deviation for a person to approve; nothing moves."""
        with self.lock:
            order, deviation = self._recoverable(number, deviation_id)
            envs, states, unit, left, basis = self._question(order, deviation)
            recovery = {"inPlace": bool(in_place and left.unit_on), "steps": [], "plannedAt": now(), "result": "Planned"}
            if left.claimed and not left.planned:         # nothing to plan: what is occupied is let go
                recovery["steps"] = freed(states, left)[1]
            elif left:
                planned = self.planner.recovery(order, envs, states, unit, left, order.recovery_process(deviation), in_place)
                if planned.reasons:
                    raise OrderError(409, planned.reasons)
                try:
                    self.aas.publish(planned.task)
                    self.aas.publish(planned.environment)
                except RuntimeError as e:
                    raise OrderError(503, [f"the AAS server did not take the recovery's Process AAS: {e}"]) from e
                recovery |= {"process": planned.process, "steps": planned.steps}
            deviation["recovery"] = recovery
            self.basis[deviation_id] = basis
            self._keep(order)
            return order

    def approve(self, number: int, deviation_id: str, planned_at: str) -> Order:
        """A person's approval of the recovery planned at ``planned_at``: it runs, the tasks that failed letting go what they
        still hold first (who approves it has looked at the resources), or, where nothing is left to put right, the deviation
        is closed. Where the line has changed since, it is planned again and has to be approved again."""
        with self.lock:
            order, deviation = self._recoverable(number, deviation_id)
            recovery = deviation.get("recovery") or {}
            if recovery.get("result") != "Planned" or instant(recovery["plannedAt"]) != self._instant(planned_at):
                raise OrderError(409, ["this is not the recovery planned last; look at it again"])
            envs, states, unit, left, basis = self._question(order, deviation)
            runs = bool(recovery.get("process") or left.claimed)
            if basis != self.basis.get(deviation_id):
                self.recover(number, deviation_id, recovery["inPlace"])
                raise OrderError(409, ["the line has changed since this was planned; it is planned again: approve the new plan"])
            try:
                self.backend.set_deviation(deviation_id, "Approved")
                if runs:                              # without a plan, in the failed task's own process: only letting go
                    self.backend.run_task(recovery.get("process") or deviation["task"].split("/tasks/")[0], deviation.get("unit"),
                                          order.failed_tasks(deviation), only_frees=not recovery.get("process"))
                else:
                    self.backend.set_deviation(deviation_id, "Closed")
            except RuntimeError as e:
                self._reopen(deviation)
                self._keep(order)
                raise OrderError(503, [f"the recovery is not started: {e}"]) from e
            recovery["approvedAt"] = now()
            if runs:
                recovery |= {"startedAt": now(), "result": "Running"}
                deviation["state"], self.recovering, self.settling = "Approved", (number, deviation_id), 0
            else:
                recovery |= {"endedAt": now(), "result": "Succeeded"}
                deviation["state"] = "Closed"
                self._close_with(order, deviation, recovery["plannedAt"], envs, states, unit)
            deviation["recovery"] = recovery
            self._keep(order)
            return order

    def decline(self, number: int, deviation_id: str) -> Order:
        """The recovery planned is not to run; the deviation stays open."""
        with self.lock:
            order, deviation = self._recoverable(number, deviation_id)
            if (deviation.get("recovery") or {}).get("result") != "Planned":
                raise OrderError(409, ["no recovery is waiting for approval"])
            deviation["recovery"]["result"] = "Declined"
            self._keep(order)
            return order

    def unresolved(self, number: int, deviation_id: str) -> list[str]:
        """What of a deviation is not in order now, in words: what a person is told before they close it."""
        with self.lock:
            order = self.get(number)
            _, states, _, left, _ = self._question(order, order.deviation(deviation_id))
            return in_words(left, states)

    def close(self, number: int, deviation_id: str, reason, told) -> Order:
        """A person closes a deviation that no longer applies, without a recovery: ``reason`` why, ``told`` what they were
        told is still not in order (``unresolved``). Nothing moves, so it may be done while an order runs."""
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason:
            raise OrderError(400, ["reason: why it is closed without a recovery"])
        if not isinstance(told, list) or not all(isinstance(t, str) for t in told):
            raise OrderError(400, ["unresolved: what was shown as not in order, a list"])
        with self.lock:
            order = self.get(number)
            deviation = order.deviation(deviation_id)
            if deviation["state"] == "Closed":
                raise OrderError(409, [f"{deviation_id} is closed"])
            if self.recovering == (number, deviation_id):
                raise OrderError(409, ["its recovery runs"])
            left = self.unresolved(number, deviation_id)
            if set(left) != set(told):
                raise OrderError(409, ["what is not in order has changed since this was shown; look at it again"])
            before = dict(deviation)
            deviation |= {"state": "Closed", "closure": {"at": now(), "reason": reason, **({"stillOpen": left} if left else {})}}
            if (deviation.get("recovery") or {}).get("result") == "Planned":
                deviation["recovery"] = {**deviation["recovery"], "result": "Declined"}
            try:                                    # the record first: it alone has the reason
                self._keep(order)
                self.backend.set_deviation(deviation_id, "Closed")
            except (OrderError, RuntimeError) as e:
                deviation.clear()
                deviation |= before
                try:
                    self._keep(order)
                except OrderError:
                    pass                            # the server does not answer; the next change writes it
                if isinstance(e, OrderError):
                    raise
                raise OrderError(503, [f"the deviation is not closed: {e}"]) from e
            return order

    def _close_with(self, order: Order, deviation: dict, since: str, envs, states, unit) -> None:
        """Close what the recovery of ``deviation``, begun at ``since``, put right too: those of the attempts before it."""
        for other in order.settled_with(deviation, since):
            if self.planner.unresolved(other, envs, states, unit):
                continue
            try:
                self.backend.set_deviation(other["id"], "Closed")
            except RuntimeError:
                continue                            # it stays open; a person may close it
            other |= {"state": "Closed", "closure": {"at": now(), "closedWith": deviation["id"]}}
            if (other.get("recovery") or {}).get("result") == "Planned":
                other["recovery"] = {**other["recovery"], "result": "Declined"}

    @staticmethod
    def _instant(text: str):
        try:
            return instant(text)
        except (TypeError, ValueError) as e:
            raise OrderError(400, ["plannedAt: when the recovery approved was planned"]) from e

    def _reopen(self, deviation: dict) -> None:
        try:
            self.backend.set_deviation(deviation["id"], "Open")
        except RuntimeError:
            pass                                    # the store does not answer; the next recovery sets it again
        deviation["state"] = "Open"

    def _follow_recovery(self) -> Order | None:
        """The running recovery's end: closed where the store shows what it concerned in order, else open again."""
        number, deviation_id = self.recovering
        order = self.orders[number]
        deviation = order.deviation(deviation_id)
        try:
            state = self.backend.task_state()
            if state == "running":
                return None
            done = state == "done"
            envs, states, unit, left, _ = self._question(order, deviation) if done else (None,) * 5
            if left:
                self.settling += 1
                if self.settling < SETTLING:        # what the devices report reaches the store a moment later
                    return None
                done = False
            if done:
                self.backend.set_deviation(deviation_id, "Closed")
        except (RuntimeError, OrderError):
            return None                             # asked again at the next poll
        if done:
            deviation["state"] = "Closed"
            self._close_with(order, deviation, deviation["recovery"]["startedAt"], envs, states, unit)
        else:
            self._reopen(deviation)
        deviation["recovery"] |= {"endedAt": now(), "result": "Succeeded" if done else "Failed"}
        self.recovering = None
        self._record(order)
        return order

    def _start(self, order: Order) -> Order:
        """Hand the order's units to the backend: Released and Running, or back to Checked where it does not take them."""
        order.move(SCHEDULED, "no scheduler yet: the backend admits the units in turn")
        try:
            self.backend.submit(order, [{k: u[k] for k in ("index", "line", "sampled")} for u in order.tasks])
        except RuntimeError as e:
            order.tasks = []
            order.move(CHECKED, f"not released: {e}")
            self._record(order)
            raise OrderError(503, [str(e)]) from e
        order.mark("Released")
        order.move(RELEASED, f"{order.quantity} units to {self.backend.name}")
        order.move(RUNNING)
        self._record(order)                         # its units are on their way, whether or not it can be written down now
        return order

    def poll(self) -> list[Order]:
        """Bring the active orders up to date from the backend; those that changed."""
        changed = []
        with self.lock:
            for number in list(self.unwritten):
                self._record(self.orders[number])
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
                    self._record(order)
                changed.append(order)
            for order in [o for o in self.orders.values() if o.state in (RUNNING, HELD) and o not in changed]:
                try:
                    found = self.backend.progress(order)
                except RuntimeError as e:
                    note = f"progress: {e}"
                    if not order.warnings or order.warnings[-1] != note:
                        order.warnings.append(note)
                        self._record(order)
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
                    order.unstarted(order.progress["admitted"])
                    if not order.progress["failed"]:      # where the store did not say how each ended: all did well
                        order.mark("Finished", only=("Released", "Running"))
                    order.move(FINISHED, ". ".join(filter(None, [self._ended(order), found.get("why_closed")])))
                    moved = True
                elif found.get("aborted"):
                    order.reasons.append(f"{self.backend.name} is {found.get('state')}")
                    order.mark("Aborted", only=("Scheduled", "Released", "Running"))
                    order.move(ABORTED)
                    order.judge()
                    moved = True
                if moved:
                    self._record(order)
                    changed.append(order)
                if self.learn is not None and ended_now:
                    threading.Thread(target=self._learn, args=(order.number,), daemon=True).start()
            if self.recovering and (order := self._follow_recovery()) and order not in changed:
                changed.append(order)
            if (order := self._follow_changeover()) and order not in changed:
                changed.append(order)
            changed += [o for o in self._read_deviations(changed) if o not in changed]
        return changed

    def _read_deviations(self, changed: list[Order]) -> list[Order]:
        """Bring the orders' deviations up to date from the backend, each kept in its order's AAS (D66); those that
        changed. A store that does not answer is asked again at the next poll. The units an abort halts are deviations too,
        raised before the backend comes to rest: an aborted order's are read until after that."""
        stopped = set(self.stopping) if self.stopping and self._at_rest() else set()     # asked before the store is
        self.unread |= {o.number for o in changed} | {o.number for o in self.orders.values() if o.state in ACTIVE} | self.stopping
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
            kept = {d["id"]: {k: d[k] for k in ("recovery", "closure") if d.get(k)} for d in order.deviations}
            deviations = [{**d, **kept.get(d["id"], {})} for d in deviations]              # only the record has these
            # one the store no longer has stays as the record last had it
            deviations = [d for d in order.deviations if d["id"] not in {n["id"] for n in deviations}] + deviations
            if deviations != order.deviations:
                order.deviations = deviations
                self._record(order)
                moved.append(order)
            self.unread.discard(order.number)
        self.stopping = self.stopping - stopped
        return moved

    def _at_rest(self) -> bool:
        try:
            return self.backend.at_rest()
        except RuntimeError:                                  # it may be starting again after the abort
            return False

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
        """End the order, whatever it does. It is noted before the lock: a release may hold that for as long as it plans, and then
        begins nothing."""
        self.called_off.add(number)
        try:
            return self._abort(number)
        finally:
            self.called_off.discard(number)

    def _go_on(self, order: Order) -> None:
        """Refuse to begin anything for an order that is being aborted meanwhile."""
        if order.number in self.called_off:
            order.tasks = []
            raise OrderError(409, [f"{order.id_short} was aborted while it was being released"])

    def _abort(self, number: int) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state in ENDED:
                raise OrderError(409, [f"{order.id_short} has ended ({order.state})"])
            preparing = self.preparing.pop(number, None)      # its resources being brought up: it is not begun after that
            if order.state in ACTIVE or preparing:
                self.backend.abort(order)
                self.stopping.add(number)                     # what it leaves on the line, it says once it has stopped
            if order.changeover.get("result") == "Running":
                order.changeover |= {"endedAt": now(), "result": "Failed", "reasons": ["aborted on request"]}
            waited, order.position = order.state == QUEUED, None
            order.reasons.append("aborted on request")
            order.mark("Aborted", only=("Scheduled", "Released", "Running"))
            order.move(ABORTED, "on request")
            order.judge()
            self._keep(order)
            if waited:
                self._numbered(self.queued())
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
