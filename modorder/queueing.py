"""The orders that wait for their turn, and the line made ready for each (plan D85).

An order that is Checked can be queued. The queue runs once a person has started it: when nothing else runs, the first order's
turn has come. Its changeover is planned from how the line is then (``changeover``): the modules the configuration it asks for
needs, each loaded with enough. Where there is something to do, a person approves it, it runs as a task, and then the order is
released; where there is not, it is released at once. The queue stops, and says why, where a person has to look first: an order
that did not fulfil its goal or left a deviation open, a changeover that failed, a release that was refused.

Before that, each changeover is planned from how the line is expected to be by then (``forecast``): what the orders before it
leave of what they were given. So a person sees the whole sequence before the first order runs, and can approve it. What was
approved holds when the turn comes as long as nothing is asked beyond it: a refill that turns out not to be needed is left out,
a new step is asked about again.

Without a configuration an order is made on the one the order before it leaves. The order's own process is planned on the modules
it will have (``_fit``), again where these are not the ones it was planned for."""
from __future__ import annotations

from . import changeover as c
from .order import ABORTED, ACTIVE, CHANGING, CHECKED, ENDED, FULFILLED, MAS, QUEUED, Order, OrderError, now
from .planning import line_environments, on_line, resource_states
from .stock import PLACE

NOT_NEEDED, PLANNED, IMPOSSIBLE, APPROVED = "NotNeeded", "Planned", "Impossible", "Approved"
RUNS, SUCCEEDED, FAILED = "Running", "Succeeded", "Failed"
SETTLING = 5                    # polls: how long the store may take to show what a changeover that succeeded has done


class Queueing:
    """The queue of the order manager; what it needs of it (its lock, orders, planner, backend) is ``manager.Manager``'s."""

    # ── What a person says ───────────────────────────────────────────────────

    def queued(self) -> list[Order]:
        """The orders that wait, the next one first."""
        return sorted((o for o in self.orders.values() if o.state == QUEUED), key=lambda o: (o.position or 0, o.number))

    def queue(self, number: int, position: int | None = None) -> Order:
        """Put an order into the queue, last or at ``position`` (1: the next); one that is in it already is moved there."""
        with self.lock:
            order = self.get(number)
            if order.state not in (CHECKED, QUEUED):
                raise OrderError(409, [f"{order.id_short} is {order.state}; only a Checked order is queued"])
            if order.controller == MAS:
                raise OrderError(409, [f"{order.id_short} is for the agents, which change no line over: release it when its turn is"])
            waiting = [o for o in self.queued() if o is not order]
            at = len(waiting) if position is None else min(max(position - 1, 0), len(waiting))
            if order.state != QUEUED:
                order.reasons = []
                order.move(QUEUED)
            waiting.insert(at, order)
            self._numbered(waiting, order)
            return order

    def unqueue(self, number: int) -> Order:
        """Take an order out of the queue: Checked again."""
        with self.lock:
            order = self.get(number)
            if order.state != QUEUED:
                raise OrderError(409, [f"{order.id_short} is {order.state}, not in the queue"])
            order.position, order.changeover = None, {} if not order.changeover.get("startedAt") else order.changeover
            order.move(CHECKED, "taken out of the queue")
            self.outlook.pop(number, None)
            self._numbered([o for o in self.queued()], order)
            return order

    def _numbered(self, waiting: list[Order], *changed: Order) -> None:
        """Number the queue anew, and look ahead again."""
        moved = [o for i, o in enumerate(waiting, 1) if o.position != i]
        for i, o in enumerate(waiting, 1):
            o.position = i
        for o in {o.number: o for o in (*moved, *changed)}.values():
            self._record(o)
        self._look_again()

    def _look_again(self) -> None:
        """What the queue is planned from has changed."""
        self.version += 1
        self.waits = None
        self.look.set()

    def start_queue(self) -> dict:
        with self.lock:
            if not self.queued() and self.turn is None:
                raise OrderError(409, ["no order is queued"])
            self.queue_runs, self.queue_said, self.waits, self.goes_on = True, "", None, True
            return self.queue_body()

    def stop_queue(self, why: str = "stopped by a person") -> dict:
        """No further order's turn comes; what runs goes on."""
        with self.lock:
            self.queue_runs, self.queue_said, self.waits = False, why, None
            return self.queue_body()

    def approve_changeover(self, number: int, planned_at: str) -> Order:
        """A person's approval of the changeover planned at ``planned_at``; it runs when the order's turn comes."""
        with self.lock:
            order = self.get(number)
            v = order.changeover
            if order.state != QUEUED or v.get("result") != PLANNED or self._instant(v["plannedAt"]) != self._instant(planned_at):
                raise OrderError(409, ["this is not the changeover planned last; look at it again"])
            v |= {"approvedAt": now(), "result": APPROVED}
            try:
                self._keep(order)
            except OrderError:                      # not approved, then: the person is told
                v["result"] = PLANNED
                del v["approvedAt"]
                raise
            self.version += 1                       # a look ahead begun before this does not write over it
            self.waits = None
            return order

    def queue_body(self) -> dict:
        """The queue for a GUI: whether it runs, what it waits for or why it stopped, how the line is, and per order how it finds the
        line and how it leaves it, as far as that has been worked out."""
        said = lambda line: {"places": line.places, "holds": line.holds} if line is not None else None     # noqa: E731
        orders = []
        for o in self.queued():
            seen = self.outlook.get(o.number) or {}
            orders.append({**{k: getattr(o, k) for k in ("number", "id", "product", "quantity", "position", "configuration", "changeover")},
                           "idShort": o.id_short, "start": said(seen.get("start")), "end": said(seen.get("end")), "layout": seen.get("layout")})
        return {"running": self.queue_runs, "said": self.queue_said, "waits": self.waits, "looking": self.look.is_set(),
                "turn": self.turn, "now": said(self.seen), "orders": orders}

    # ── How the line is, and will be ─────────────────────────────────────────

    def _seen(self, line: str | None):
        """The line's AASs and their states, and how the line is (``changeover.present``), with the states of the lots in it."""
        envs = line_environments(self.aas)
        envs = on_line(envs, line) if line else envs
        store = self._store()
        if store is None or not line:
            return envs, {}, {}, c.present(envs, {}, line) if line else c.Line()
        states = resource_states(store, sorted({*c.movable(envs), *(m for m in c.present(envs, {}, line).holds), *c.people(envs), line}))
        is_now = c.present(envs, states, line)
        return envs, states, resource_states(store, c.lots(is_now)), is_now

    def _configuration(self, configuration_id: str | None) -> dict | None:
        """The line configuration of this id; OrderError where the server has none."""
        if not configuration_id:
            return None
        env = self._process(configuration_id)
        found = c.configuration(env["assetAdministrationShells"][0], env["submodels"]) if env else None
        if found is None:
            raise OrderError(409, [f"the AAS server has no line configuration {configuration_id}"])
        return found

    def _layout(self, order: Order, envs: list[dict], line: str, is_now, before: dict | None = None) -> tuple[dict | None, dict[str, str]]:
        """The configuration ``order`` is made on, its own or that of the order ``before`` it, and where the modules are then."""
        chosen = self._configuration(order.configuration) or before
        if chosen and (why := [*c.unfit(chosen, envs, line), *c.unplaced(is_now, envs)]):
            raise OrderError(409, why)
        return chosen, c.target(chosen, is_now, c.places(envs, line))

    def _planned_line(self, order: Order, envs: list[dict], line: str | None) -> list[dict]:
        """What an order's process is planned on: the line as its configuration has it, or as it stands."""
        if not line:
            return envs
        is_now = c.present(envs, {}, line)
        _, layout = self._layout(order, envs, line, is_now)
        self.planned_for[order.number] = self._standing(layout, envs, line)
        return c.laid_out(envs, line, layout)

    def _not_as_asked(self, order: Order) -> list[str]:
        """Why an order that asks for a configuration is not released without its changeover."""
        line = self._line_of(order)
        if not order.configuration or not line:
            return []
        try:
            envs, _, _, is_now = self._seen(line)
            chosen, layout = self._layout(order, envs, line, is_now)
        except RuntimeError as e:
            raise OrderError(503, [str(e)]) from e
        return [] if layout == is_now.places else [f"the line is not set up as {chosen['name']}: queue the order, and the changeover is planned"]

    @staticmethod
    def _standing(layout: dict[str, str], envs: list[dict], line: str) -> set[str]:
        away = c.storage(c.places(envs, line))
        return {m for m, p in layout.items() if p != away}

    def _fit(self, order: Order, layout: dict[str, str], envs: list[dict], line: str) -> list[str]:
        """The order's process planned for the modules ``layout`` has on the line, again where it was planned for others (which of them
        stands where, the run finds out); why it cannot be."""
        standing = self._standing(layout, envs, line)
        if self.planned_for.get(order.number) == standing:
            return []
        reasons, warnings = [], []
        self._plan_or_match(order, reasons, warnings, c.laid_out(envs, line, layout))
        if not reasons:
            self.planned_for[order.number] = standing
            self.able.pop(order.number, None)
            order.warnings += [w for w in warnings if w not in order.warnings]
        return reasons

    def _refit(self, order: Order) -> None:
        """Before an order is released by a person: its process planned again where it was planned for modules other than those on the
        line now, as when it waited in the queue behind one that changes the line; or where nobody knows, after a restart."""
        line = self._line_of(order)
        if not line or not (order.number in self.planned_for or any(h["state"] == QUEUED for h in order.history)):
            return
        try:
            with self.planning:
                envs = on_line(line_environments(self.aas), line)
                reasons = self._stored_away(self._roles(order), envs, line) or self._fit(order, dict(c.present(envs, {}, line).places), envs, line)
        except RuntimeError as e:
            raise OrderError(503, [str(e)]) from e
        if reasons:
            raise OrderError(409, reasons)

    def _make_ready(self, order: Order, seen, is_now, before: dict | None, ahead: bool) -> dict:
        """What the line needs before ``order``, from ``is_now`` (``ahead``: as it is expected to be): the changeover's record and what is known
        of the line then: {"record", "chosen", "layout", "start", "end"}."""
        envs, states, lot_states, _ = seen
        line = self._line_of(order)
        found = {"start": is_now, "end": is_now, "layout": dict(is_now.places), "chosen": before}
        record = {"forecast": ahead, "plannedAt": now(), "result": IMPOSSIBLE, "steps": [], "holds": []}
        if not line or not hasattr(self.planner, "changeover"):
            return {**found, "record": {**record, "result": NOT_NEEDED}}
        try:
            chosen, layout = self._layout(order, envs, line, is_now, before)
        except OrderError as e:
            return {**found, "record": {**record, "reasons": e.reasons}}
        found |= {"chosen": chosen, "layout": layout}
        if chosen:
            record["configuration"] = chosen["id"]
        if reasons := self._fit(order, layout, envs, line):
            return {**found, "record": {**record, "reasons": reasons}}
        laid, process = c.laid_out(envs, line, layout), self._process(order.process)
        holds, reasons = self.planner.wanted(order, laid, process, self._roles(order), is_now) if process else ({}, [])
        barred = c.barred_lots(is_now, holds, envs, lot_states)
        # What it is to hold then: of a nest that is exchanged, all of it, which is asked for and looked for afterwards.
        record["holds"] = [{"module": m, "material": w.material, "amount": w.asked(is_now.holds.get(m), m in barred), "unit": w.unit}
                           for m, w in sorted(holds.items())]
        if reasons:
            return {**found, "record": {**record, "reasons": reasons}}
        found["end"] = c.after(is_now, layout, holds, barred)
        asked = c.question(is_now, layout, holds, barred)
        last = order.changeover
        if not ahead and (reasons := c.serving(asked, states)):
            self.questions.pop(order.number, None)
            return {**found, "record": {**record, "reasons": reasons}}
        if asked and asked == self.questions.get(order.number) and last.get("result") in (PLANNED, APPROVED):     # why there was no plan may have passed
            return {**found, "record": {**last, "forecast": ahead}}
        self.questions[order.number] = asked
        if not asked:
            return {**found, "record": {**record, "result": NOT_NEEDED}}
        planned = self.planner.changeover(order, envs, states, lot_states, is_now, layout, holds, order.changeover_process())
        if planned.reasons:
            return {**found, "record": {**record, "reasons": planned.reasons}}
        self.aas.publish(planned.task)
        self.aas.publish(planned.environment)
        record |= {"process": planned.process, "steps": planned.steps, "result": PLANNED}
        if last.get("approvedAt") and set(planned.steps) <= set(last.get("steps") or []):
            record |= {"approvedAt": last["approvedAt"], "result": APPROVED}          # nothing beyond what was approved
        return {**found, "record": record}

    def _roles(self, order: Order) -> dict[str, list[str]]:
        return self.able.get(order.number) or dict(order.eligibility.get("roles") or {})

    def forecast(self) -> None:
        """Look ahead: every queued order's changeover, from what the ones before it are expected to leave. Planning takes seconds, so the
        manager is not held up by it; what the queue has become since is looked at again."""
        with self.planning:
            self.look.clear()
            with self.lock:
                version, waiting = self.version, self.queued()
                running = next((o for o in self.orders.values() if o.state in ACTIVE or o.number in self.preparing), None)
            seen, line = None, None
            is_now, before = c.Line(), None
            for i, order in enumerate(([running] if running else []) + waiting):
                if seen is None or self._line_of(order) != line:
                    line = self._line_of(order)
                    try:
                        seen = self._seen(line)
                    except RuntimeError as e:
                        print(f"modorder: the queue is not looked at: {e}", flush=True)
                        self.look.set()                 # again a moment later
                        return
                    is_now, self.seen = seen[3], seen[3]
                if order is running:
                    is_now = self._leaves(order, seen, is_now)
                    continue
                try:
                    ready = self._make_ready(order, seen, is_now, before, ahead=i > 0)
                except (RuntimeError, OrderError) as e:
                    print(f"modorder: {order.id_short} is not looked at: {e}", flush=True)
                    self.look.set()
                    return
                with self.lock:
                    if self.version != version or order.state != QUEUED:
                        self.look.set()
                        return
                    self._note(order, ready)
                is_now, before = ready["end"], ready["chosen"]

    def _leaves(self, order: Order, seen, is_now):
        """How an order that runs is expected to leave the line."""
        line, process = self._line_of(order), self._process(order.process) if order.process else None
        if process is None or not hasattr(self.planner, "wanted"):
            return is_now
        if order.state == CHANGING and (coming := self.outlook.get(order.number)):
            return coming["end"]
        holds, _ = self.planner.wanted(order, c.on_the_line(seen[0], line), process, self._roles(order), is_now)
        come, gone = order.progress.get("admitted", 0), order.progress.get("finished", 0) + order.progress.get("failed", 0)
        for want in holds.values():                     # a unit takes its place in the nest when it leaves, the materials soon after it came
            want.per_order *= max(order.quantity - (gone if want.unit == PLACE else come), 0) / order.quantity
        return c.used(is_now, holds)

    def _note(self, order: Order, ready: dict) -> None:
        self.outlook[order.number] = {k: ready[k] for k in ("start", "end", "layout")}
        if ready["record"] != order.changeover:
            order.changeover = ready["record"]
            self._record(order)

    # ── A turn ───────────────────────────────────────────────────────────────

    def _busy(self) -> bool:
        return bool(self.asked_back() or self.preparing or any(o.state in ACTIVE for o in self.orders.values()))

    def advance(self) -> Order | None:
        """Go on with the queue where its next order's turn has come: make the line ready for it, or release it. The order that moved."""
        with self.lock:
            self._after_turn()
            if not self.queue_runs or self._busy() or self.waits:
                return None
            if not (waiting := self.queued()):
                self.stop_queue("every order of the queue has run")
                return None
            order, version = waiting[0], self.version
        if not self.planning.acquire(blocking=False):
            return None                                 # the forecast is being made; at the next poll
        try:
            seen = self._seen(self._line_of(order))
            ready = self._make_ready(order, seen, seen[3], None, ahead=False)
        except (RuntimeError, OrderError) as e:         # the AAS server or the store does not answer: asked again
            self.queue_said = f"{order.id_short} waits: {e}"
            return None
        finally:
            self.planning.release()
        with self.lock:
            if self.version != version or not self.queue_runs or self._busy() or order.state != QUEUED:
                return None                             # the queue was changed meanwhile
            self.seen, self.queue_said = seen[3], ""
            self._note(order, ready)
            result = order.changeover["result"]
            if result == IMPOSSIBLE:
                self.stop_queue(f"the line cannot be made ready for {order.id_short}: {'; '.join(order.changeover.get('reasons') or [])}")
            elif result == PLANNED:
                self.waits = f"the changeover of {order.id_short} waits to be approved"
            elif result == APPROVED:
                return self._change_over(order, ready)
            else:
                return self._its_turn(order)
        return None

    def _change_over(self, order: Order, ready: dict) -> Order:
        """Begin the changeover of ``order``: what the modules are to hold into the store, then the task."""
        v = order.changeover
        try:
            store = self._store()
            for module in ready["start"].holds:
                store.set_amount(module, c.AMOUNT_WANTED, next((h["amount"] for h in v["holds"] if h["module"] == module), 0.0))
            # A changeover that failed or was aborted, of whichever order, may still hold who did it.
            before = [d["task"] for o in self.orders.values() for d in o.of_a_changeover() if d["state"] != "Closed"]
            self.backend.run_task(v["process"], frees=before) if before else self.backend.run_task(v["process"])
        except RuntimeError as e:
            self.stop_queue(f"the changeover of {order.id_short} is not started: {e}")
            return order
        v |= {"startedAt": now(), "result": RUNS}
        self.turn, self.by_hand, self.goes_on, self.settling_line, order.position = order.number, False, True, 0, None
        order.move(CHANGING, f"the line is made ready for it: {v['process']}")
        self._numbered(self.queued(), order)
        return order

    def _follow_changeover(self) -> Order | None:
        """The running changeover's end: the order released where the line is as it needs it, else back in the queue, which stops."""
        order = next((o for o in self.orders.values() if o.state == CHANGING), None)
        if order is None:
            return None
        try:
            state = self.backend.task_state()
            if state == "running":
                return None
            open_ = self._not_ready(order) if state == "done" else ["the task failed: what was not done, or not confirmed, is still to do"]
        except OrderError as e:
            if e.status == 503:
                return None                             # asked again at the next poll
            open_ = e.reasons                           # the configuration it was made for is gone, or fits the line no more
        except RuntimeError:
            return None
        if state == "done" and open_:
            self.settling_line += 1
            if self.settling_line < SETTLING:           # what a person entered reaches the store a moment later
                return None
        v = order.changeover
        v |= {"endedAt": now(), "result": FAILED if open_ else SUCCEEDED}
        self.questions.pop(order.number, None)
        if open_:
            v["reasons"] = open_
            self._back(order, f"the changeover did not end as planned: {'; '.join(open_)}")
            return order
        for o in self.orders.values():                  # of an earlier attempt: put right by this one
            for d in [d for d in o.of_a_changeover() if d["state"] != "Closed"]:
                try:
                    self.backend.set_deviation(d["id"], "Closed")
                    d |= {"state": "Closed", "closure": {"at": now(), "reason": "the changeover was done after it"}}
                    self._record(o)
                except RuntimeError:
                    pass                                # it stays open; a person may close it
        if not self.goes_on:
            self._back(order, "the line is ready for it; the order manager was started again meanwhile: start the queue to run it")
            return order
        return self._its_turn(order)

    def _not_ready(self, order: Order) -> list[str]:
        """What of an order's changeover the store does not show as done."""
        line = self._line_of(order)
        envs, _, lot_states, is_now = self._seen(line)
        _, layout = self._layout(order, envs, line, is_now, self._configuration(order.changeover.get("configuration")))
        holds = {h["module"]: c.Wanted(h["material"], h["amount"], h["unit"]) for h in order.changeover.get("holds") or []}
        return c.not_as_wanted(c.question(is_now, layout, holds, c.barred_lots(is_now, holds, envs, lot_states)))

    def _its_turn(self, order: Order) -> Order:
        """Release the order whose turn it is; back into the queue, which stops, where it is refused."""
        self.turn, self.by_hand, order.position = order.number, False, None
        try:
            self._release(order)
        except OrderError as e:                         # nothing has begun for it
            self._back(order, "; ".join(e.reasons))
        else:
            self._numbered(self.queued(), order)
        return order

    def _back(self, order: Order, why: str) -> None:
        """An order whose turn came to nothing is the next again, once a person has looked and starts the queue."""
        self.turn = None
        self.stop_queue(f"{order.id_short}: {why}")
        order.tasks = []
        if order.state != QUEUED:
            order.move(QUEUED, why)
        order.reasons = [why]
        self._numbered([order, *(o for o in self.queued() if o is not order)], order)

    def _after_turn(self) -> None:
        """What became of the order whose turn it was: the queue goes on, or stops where a person has to look."""
        if self.turn is None:
            return
        order = self.orders[self.turn]
        if order.state == CHECKED:                      # its readiness task failed, or the backend did not take it
            why = (order.reasons or [order.history[-1].get("note") or "not released"])[-1]
            if not self.by_hand:
                self._back(order, why)
                return
            self.turn = None
            if self.queue_runs:
                self.stop_queue(f"{order.id_short}: {why}")
        elif order.state in ENDED:
            if order.number in self.unread or order.number in self.stopping:
                return                                  # its deviations are still to be read
            self.turn = None
            self._look_again()
            if (self.queue_runs or not self.by_hand) and (order.state == ABORTED or order.outcome != FULFILLED or order.open_deviations()):
                self.stop_queue(f"{order.id_short} {'was aborted' if order.state == ABORTED else 'did not fulfil its goal' if order.outcome != FULFILLED else 'left a deviation open'}: "
                                "look at the line before the next one")
