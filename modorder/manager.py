"""The order manager: an order's life from the GUI's request to its end (plan D56 (1)).

    Created   the request read; refused (400) if it cannot be an order
    Planning  a skill a step needs and no module has made for it (``adapting``); its Process AAS: the one kept for the product on the
              modules the line has (``processes``, D95), else generated: the product's Bill of Process planned (``planning``) and
              published, for the next order too; or, where the order names a Process AAS, that one
    Checked   the backend can run it (else Refused, with why); what the modules lack of its material is a warning
    Scheduled the backend's schedule (none yet: bt-controller admits the units in turn); first, where the line's
              resources are not all running, the readiness task that brings them up (D64 (4)), and the units once
              it has succeeded (back to Checked where it failed)
    Released  the units handed to the backend, each with its index and whether it is sampled; not while the modules
              hold too little of its material, or one it may not use (D84): it stays Checked until somebody loads them
    Running   progress from the backend, and from the store what each unit became, until every unit has ended:
              Finished; or Aborted. Then judged against its goal: Fulfilled or NotFulfilled, and late or not
    Held      on request, from Running, and back
    Interrupted   nothing of it runs and units are still to be made (D88): the backend began no more of them, by itself or
              because a person asked for the line to be brought back. Once it is, the order goes on with these, Running again

A Checked order may also be put into the queue (D85, ``queueing``): Queued until its turn comes, then ChangingOver while the
line is made ready for it, and Scheduled as above. What a person does to the line meanwhile, a module moved, loaded or
counted, they enter through ``modules``.

The order says who runs it (D96): bt-controller, or the agents (``agents``), which bring up, count and recover by themselves.

A task of it that failed raised a deviation (D66), kept in the order's AAS. The line is brought back on request, the whole of it at
once (``recovering``, D88): planned, run once a person has approved it, and never beside an order. That closes the deviations it
puts right. No order is released while a shuttle in Maintenance stands at a module.

The Order AAS on the AAS server is where an order is kept (``modorder.aas``): the manager is its only writer and reads
the orders back from the server when it starts. One order runs at a time (the first version, D56 (4)). The queue does not run
after a start: a person starts it.
"""
from __future__ import annotations

import threading
from dataclasses import replace

from aas_model.constants import BASE_URL, PRODUCT_ASSET_TYPE

from modreg.service import b64

from .aas import order_environment, read_order
from .backends import Backend, NoAnswer, StoreUnits
from .changeover import in_storage, on_the_line
from .modules import Modules
from .order import (ABORTED, ACTIVE, BT, CHANGING, CHECKED, CREATED, ENDED, FINISHED, HELD, INTERRUPTED, MAS, PLANNING, QUEUED, REFUSED, RELEASED,
                    RUNNING, SCHEDULED, Order, OrderError, now, readiness_process, requested)
from .planning import CATALOG, line_environments, on_line, resource_states
from .processes import NAMED, Processes
from .queueing import Queueing
from .recovering import PLANNING as RECOVERY_PLANNED
from .recovering import RUNS, WAITING, Recovering
from .recovery import blocking, not_judged
from .stock import Stocked

RESOURCE = "https://smartproductionlab.aau.dk/Resource"


# What a check says of the modules' load is true until they are loaded: the release asks again and takes it back.
NOT_YET, NOT_KNOWN = "not to be released yet: ", "what the modules hold is not known: "
NOT_SAID = ("RESETTING", "IDLE", "STARTING")       # the backend's states in which its counts are not this batch's yet


def instances(envs: list[dict]) -> list[str]:
    """The resources among ``envs``: their AAS ids."""
    return [s["id"] for e in envs for s in e["assetAdministrationShells"]
            if (s.get("assetInformation") or {}).get("assetKind") == "Instance"
            and ((s.get("assetInformation") or {}).get("assetType") or "").startswith(RESOURCE)]


class Manager(Queueing, Modules, Recovering, Processes):
    def __init__(self, aas, backend: Backend, planner=None, base: str = f"{BASE_URL}/aas", learn=None, adapting=None,
                 agents=None, gateway=None):
        self.aas, self.backend, self.planner, self.base = aas, backend, planner, base.rstrip("/")
        self.agents, self.gateway = agents, gateway  # the agents as a backend, and who says which of the two is in charge (D96)
        self.adapting = adapting                    # gives a module a skill a product needs (``adapting``); None: never
        self.learn = learn                          # called on a thread of its own when an order ends (modlearn, D65)
        self.lock = threading.RLock()
        self.sharing = threading.Lock()             # held while a shared process is looked for and planned (D95)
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
        # The order for which the line is being brought back (D88, ``recovering``); the store's answers since its last part ended.
        self.recovering: int | None = next((o.number for o in self.orders.values()
                                            if o.recovery.get("result") in (RECOVERY_PLANNED, RUNS)), None)
        self.settling = 0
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

    def _by(self, order: Order) -> Backend:
        """Who runs the order (D96)."""
        if order.controller == MAS and self.agents is None:
            raise RuntimeError("the order manager was started without the agents (--agents, --gateway)")
        return self.agents if order.controller == MAS else self.backend

    def _in_charge(self, order: Order) -> list[str]:
        """Why the order is not released: the line's other orchestrator is in charge. Nothing where the gateway does not say."""
        try:
            now_ = self.gateway.line().get("orchestrator") if self.gateway is not None else None
        except RuntimeError:
            return []
        names = {BT: "bt-controller", MAS: "the agents"}
        return [f"the line is under {names[now_]}, and {order.id_short} is for {names[order.controller]}: switch the line's orchestrator first"] \
            if now_ in names and now_ != order.controller else []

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
        """Find or plan the order's Process AAS (or take the one it names) and ask the backend: Checked, or Refused with why."""
        with self.lock:
            order = self.get(number)
            if order.state != CREATED:
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Created order is checked"])
            order.move(PLANNING, NAMED if order.process else (self.planner.name if self.planner else ""))
            self._keep(order)
        reasons, warnings, kept = [], [], False
        try:
            kept = self._plan_or_match(order, reasons, warnings)
        except OrderError as e:                      # the configuration it asks for is none of the line's
            reasons += e.reasons
        except RuntimeError as e:                    # the AAS server did not answer: refused, not left in Planning
            reasons.append(str(e))
        if not reasons:
            try:
                found = self._by(order).check(order)
                reasons += found.reasons
                warnings += found.warnings
            except RuntimeError as e:
                reasons.append(str(e))
        if not reasons:
            try:
                stocked = self._stocked(order)
                reasons += stocked.never
                warnings += [] if reasons else [f"{NOT_YET}{r}" for r in stocked.reasons] + stocked.warnings
            except RuntimeError as e:                # asked again when it is released
                warnings.append(f"{NOT_KNOWN}{e}")
        with self.lock:
            order.warnings += warnings
            if reasons:
                order.reasons = reasons
                order.move(REFUSED, "cannot be run as asked")
            else:
                order.move(CHECKED, f"{order.process}{', planned before,' if kept else ''} for {self._by(order).name}")
            self._keep(order)
            return order

    def _plan_or_match(self, order: Order, reasons: list[str], warnings: list[str], envs: list[dict] | None = None) -> bool:
        """Its Process AAS, the one kept for it, a new one or the one it names, and who can run it (D76), into the order. ``envs``: the line
        it is made on; none: as its configuration has it, or as it stands. True where the process is one kept (``processes``)."""
        could: list[str] = []                       # what a module could be given for it (``adapting``): said where it is refused
        kept = False

        def line_for_it():
            line = self._line_of(order)
            whole = self._adapted(order, line_environments(self.aas), line, could, warnings)
            return self._planned_line(order, on_line(whole, line) if line else whole, line)
        if not self._asked_for(order):
            if self.planner is None:
                reasons.append("no planner, and the order names no Process AAS")
            else:
                kept = self._find_or_plan(order, envs or line_for_it(), reasons, warnings)
        elif hasattr(self.planner, "match") and (process := self._process(order.process)) is not None:
            matched = self.planner.match(order, envs or line_for_it(), process)           # one it names: who can run it (D76)
            reasons += matched.reasons
            warnings += matched.warnings
            order.eligibility = matched.eligibility
        reasons += could if reasons else []
        return kept

    def _adapted(self, order: Order, whole: list[dict], line: str | None, could: list[str], warnings: list[str]) -> list[dict]:
        """The line with the skills its product lacks made for it (``adapting``), told in the order's warnings; into ``could`` what
        did not succeed or is not allowed. A module in storage is switched off: it is given none."""
        product = next((e for e in whole if e["assetAdministrationShells"][0]["id"] == order.product), None)
        if self.adapting is None or product is None:
            return whole
        found = self.adapting(product, on_line(whole, line) if line else whole, self.aas.publish, in_storage(whole, line))
        could += found.reasons
        warnings += found.done
        now = {e["assetAdministrationShells"][0]["id"]: e for e in found.line}
        return [now.get(e["assetAdministrationShells"][0]["id"], e) for e in whole]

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
        if order.controller == MAS:                 # what a module holds its agent counts, and has refilled
            return Stocked(roles=roles)
        away, asked = in_storage(envs, line), roles
        roles = {r: [m for m in able if m not in away] for r, able in roles.items()}
        store = self._store()
        if store is None or not hasattr(self.planner, "stocked") or (process := self._process(order.process)) is None:
            return Stocked(roles=roles)
        found = self.planner.stocked(order, on_the_line(envs, line), process, roles, store)
        return found if roles == asked else replace(found, never=[])            # what is in storage may take in the rest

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
        """Release an order that is Checked, whose turn in the queue has come, or that goes on after it was Interrupted (D88)."""
        number = order.number
        with self.lock:
            busy = [o.id_short for o in self.orders.values() if (o.state in ACTIVE and o is not order) or o.number in self.preparing]
            if busy:
                raise OrderError(409, [f"{', '.join(busy)} still runs; one order at a time"])
            if asked := self.asked_back():
                raise OrderError(409, [f"the line is to be brought back for {asked.id_short}: have that done, or decline it"])
            try:                                  # since it was Checked its Process AAS may have changed, or the form read
                reasons = self._in_charge(order) or self._by(order).check(order).reasons
                stocked = Stocked(reasons) if reasons else self._stocked(replace(order, quantity=order.quantity - order.begun()))
            except RuntimeError as e:
                raise OrderError(503, [str(e)]) from e
            if stocked.reasons:
                raise OrderError(409, stocked.reasons)
            said = [w for w in order.warnings if not w.startswith((NOT_YET, NOT_KNOWN))]       # when it was checked; now it is loaded
            order.warnings = said + [w for w in stocked.warnings if w not in said]
            if stocked.roles != (order.eligibility.get("roles") or {}):
                order.eligibility = {**order.eligibility, "roles": stocked.roles}
                self._keep(order)                 # the backend reads there who may fill a role
            order.reasons = []                    # why an earlier release came to nothing
            order.schedule()                      # the control recipe: a task per unit (4.16 gaps 4 and 9)
            try:
                readiness = self._prepare(order)
            except RuntimeError as e:             # the AAS server did not answer: nothing has begun
                self._not_begun(order)
                raise OrderError(503, [str(e)]) from e
            if readiness:
                self.preparing[number] = readiness
                order.move(SCHEDULED, f"the line's resources brought up first: {readiness}")
                self._record(order)
                return order
            self._go_on(order)
            return self._start(order)

    @staticmethod
    def _not_begun(order: Order, why: str = "") -> None:
        """The order's release came to nothing: as it was before, Checked or, with units begun already, Interrupted."""
        before = INTERRUPTED if order.begun() else CHECKED
        for task in order.to_come():
            task["status"] = "Scheduled"
        if not order.begun():
            order.tasks = []
        if why:
            order.move(before, why)

    def _prepare(self, order: Order) -> str | None:
        """Plan and start the readiness task ``order`` needs (D64 (4)): its Process AAS, None where none is needed (or there
        is no store to tell). OrderError where a resource cannot be brought up or the task not started."""
        store = getattr(self.planner, "store", None)
        if store is None or not hasattr(self.planner, "readiness") or order.controller == MAS:      # (its agent brings a module up)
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
            self._not_begun(order)
            raise OrderError(409, blocked)
        order.warnings += [w for w in not_judged(envs, states) if w not in order.warnings]
        # what its last recovery left as it is, on request or because nothing brings it back, stays so
        states = {r: s for r, s in states.items() if r not in (order.recovery.get("leftOut") or [])}
        planned = self.planner.readiness(order, envs, states)
        if planned is None:
            return None
        if planned.reasons:
            self._not_begun(order)
            raise OrderError(409, planned.reasons)
        try:
            self.aas.publish(planned.task)
            self.aas.publish(planned.environment)
            self._go_on(order)
            self.backend.run_task(planned.process)
        except RuntimeError as e:
            self._not_begun(order)
            raise OrderError(503, [f"the readiness task not started: {e}"]) from e
        return planned.process

    def _start(self, order: Order) -> Order:
        """Hand the order's units, those not begun yet, to the backend: Released and Running, or back to where it was (``_not_begun``)
        where it does not take them."""
        order.move(SCHEDULED, "no scheduler yet: the backend admits the units in turn")
        units = [{k: u[k] for k in ("index", "line", "sampled")} for u in order.to_come()]
        order.mark("Released")
        order.move(RELEASED, f"{len(units)} units to {self._by(order).name}")
        try:
            self._keep(order)                       # before they begin: read back later, it is not taken for one that did not
            self._by(order).submit(order, units)
        except NoAnswer as e:                       # it may have begun: ``_whether_begun`` finds out
            raise OrderError(503, [f"{e}; whether it took {order.id_short} shows in a moment"]) from e
        except (OrderError, RuntimeError) as e:
            self._not_begun(order, f"not released: {e}")
            self._record(order)
            raise OrderError(503, [str(e)]) from e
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
                    order.reasons.append(f"the readiness task {process} failed: the line's resources are not all up")
                    self._not_begun(order, "not released")
                    self._record(order)
                changed.append(order)
            changed += [o for o in self.orders.values() if o.state == RELEASED and self._whether_begun(o)]
            for order in [o for o in self.orders.values() if o.state in (RUNNING, HELD) and o not in changed]:
                try:
                    found = self._by(order).progress(order)
                except RuntimeError as e:
                    note = f"progress: {e}"
                    if not order.warnings or order.warnings[-1] != note:
                        order.warnings.append(note)
                        self._record(order)
                        changed.append(order)
                    continue
                if found.get("state") in NOT_SAID and not found.get("done"):
                    continue
                before, first = (dict(order.progress), [dict(t) for t in order.tasks]), order.batch(found)
                if "admitted" in found:
                    order.progress = order.counted(found, first)
                if found.get("units") is not None:
                    order.follow(found["units"], first)   # what each unit became (4.16 gap 8)
                elif found.get("units_error") and found["units_error"] not in order.warnings:
                    order.warnings.append(found["units_error"])
                moved = before != (order.progress, order.tasks)
                recovered = order.recovery.get("result") == WAITING        # it was stopped for the line to be brought back
                ended_now = bool(found.get("done") or found.get("aborted"))
                early = found.get("done") and found.get("units") and (recovered or order.to_come())
                if (found.get("aborted") and recovered) or early:
                    try:                                  # each unit it halted on the line has its deviation by now
                        left = self.backend.deviations(order.batches())
                    except RuntimeError:
                        continue                          # which were begun is not known: at the next poll
                    order.sorted_out(found.get("units") or [], {d["task"] for ds in left.values() for d in ds}, first)
                if (found.get("done") or (found.get("aborted") and recovered)) and order.to_come():
                    ended_now, moved = False, True
                    self._interrupted(order, ". ".join(filter(None, [
                        "the line is to be brought back" if recovered else "it began no more units",
                        found.get("why_closed"), f"{len(order.to_come())} unit(s) still to be made"])))
                elif found.get("done") or (found.get("aborted") and recovered):
                    self._line_at_rest(order)
                    if not order.progress["failed"]:      # where the store did not say how each ended: all did well
                        order.mark("Finished", only=("Released", "Running"))
                    order.move(FINISHED, self._ended(order))
                    moved = True
                elif found.get("aborted"):
                    order.reasons.append(f"{self._by(order).name}: {found.get('state')}")
                    order.mark("Aborted", only=("Scheduled", "Released", "Running"))
                    order.move(ABORTED)
                    order.judge()
                    moved = True
                if moved:
                    self._record(order)
                    changed.append(order)
                if self.learn is not None and ended_now:
                    threading.Thread(target=self._learn, args=(order.number,), daemon=True).start()
            if self.recovering is not None and (order := self._follow_recovery()) and order not in changed:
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

    def _whether_begun(self, order: Order) -> bool:
        """An order handed to a backend that did not answer, or by a manager that ended there: it runs where the backend has
        begun with its units, else it is as before."""
        try:
            found = self._by(order).progress(order)
        except RuntimeError:
            return False
        if found.get("units") or found.get("state") in ("EXECUTE", "HELD", "SUSPENDED", "COMPLETING"):
            order.move(RUNNING)
        elif found.get("units_error") or not (order.controller == MAS or self._at_rest()):
            return False
        else:
            order.reasons.append(f"{self._by(order).name} did not begin with it")
            self._not_begun(order, "not released")
        self._record(order)
        return True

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
        return self._command(number, RUNNING, HELD, lambda order: self._by(order).hold(order))

    def unhold(self, number: int) -> Order:
        return self._command(number, HELD, RUNNING, lambda order: self._by(order).unhold(order))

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
            self._not_begun(order)
            raise OrderError(409, [f"{order.id_short} was aborted while it was being released"])

    def _abort(self, number: int) -> Order:
        with self.lock:
            order = self.get(number)
            if order.state in ENDED:
                raise OrderError(409, [f"{order.id_short} has ended ({order.state})"])
            preparing = self.preparing.pop(number, None)      # its resources being brought up: it is not begun after that
            self._line_at_rest(order)                         # the line is still to be brought back, where that was asked for
            if self.recovering == number:
                self.stop_recovery(number)
            elif (order.state in ACTIVE and order.state != INTERRUPTED) or preparing:
                self._by(order).abort(order)
                if order.controller != MAS:
                    self.stopping.add(number)                 # what it leaves on the line, it says once it has stopped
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
