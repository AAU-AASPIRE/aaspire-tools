"""The line brought back while an order runs, or after it (plan D88): what the manager does for it.

Something failed. A person decides that the line is to be put right, and does so for the whole of it at once:

    Waiting    asked for while the order runs: no more units begin, those that run may end (or are stopped, on request).
               Then the order is Interrupted, where units are still to be made, or has ended
    Asked      nothing runs. Where is each unit that did not end? The store may be wrong after a fault, so a person says it,
               and what is to be left as it is; what they say is written into the store
    Planning   every part planned, one after the other (``recovery.Line.ahead``), or Impossible, with why
    Planned    a person approves it, all parts at once, or declines it
    Running    part by part, each planned again from the store when its turn comes. What it does has to be within what was
               approved, else it is Planned again, to be approved again
    Succeeded  the line is as an order finds it: the deviations this put right are closed, and an interrupted order goes on
    Failed     a part failed, or the store does not show the line in order: a person looks, and asks again

A deviation that no longer applies a person may still close by itself, with a reason. No limit ends an order or leaves a resource
out: a person decides that."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone

from .changeover import on_the_line
from .order import ABORTED, ACTIVE, ENDED, HELD, INTERRUPTED, MAS, RUNNING, Order, OrderError, instant, now
from .planning import line_environments, on_line, resource_states
from .recovery import OCCUPANCY, Unplanned, World, units_left

WAITING, ASKED, PLANNING, PLANNED, IMPOSSIBLE = "Waiting", "Asked", "Planning", "Planned", "Impossible"
RUNS, SUCCEEDED, FAILED, DECLINED, NOT_NEEDED = "Running", "Succeeded", "Failed", "Declined", "NotNeeded"
OPEN = (WAITING, ASKED, PLANNING, PLANNED, IMPOSSIBLE, RUNS)     # a person asked for it, and it has not ended
SETTLING = 5                    # polls: how long the store may take to show what a part that succeeded has done


def _name(iri: str) -> str:
    return iri.rsplit("/", 1)[-1]


class Recovering:
    """The part of the ``Manager`` that brings the line back. ``self.recovering`` is the number of the order for which that is being
    planned or done."""

    def asked_back(self, but: Order | None = None) -> Order | None:
        """The order for which the line is to be brought back: until that has ended, or is declined, no other begins."""
        return next((o for o in self.orders.values() if o is not but and o.recovery.get("result") in OPEN), None)

    # ── The line as it is ─────────────────────────────────────────────────

    def _line(self, order: Order):
        """The order's line, to be brought back: read from the AAS server."""
        if getattr(self.planner, "store", None) is None or not hasattr(self.planner, "recovery"):
            raise OrderError(409, ["no state store or no planner: a recovery is planned from the store's state"])
        try:
            line = self._line_of(order)
            envs = line_environments(self.aas)
            return self.planner.recovery(order, on_the_line(on_line(envs, line), line) if line else envs)
        except RuntimeError as e:
            raise OrderError(503, [f"the line is not read: {e}"]) from e

    def _world(self, line):
        """The line's state now, with the units that did not end, those that something of it holds and those of the open deviations, on
        what of the line each is (None: nothing of it); and where the store has each."""
        from .manager import instances
        try:
            store = self._store()
            states = resource_states(store, instances(line.envs))
            failed = [d for o in self.orders.values() for d in o.open_deviations() if d.get("unit")]
            holders = line.holders()
            units = units_left(store, holders, sorted({d["unit"] for d in failed}))
        except RuntimeError as e:
            raise OrderError(503, [f"the line's state is not read: {e}"]) from e
        for u in units:                                     # a recovery's task that failed serves no unit, but was about one
            u.tasks += [d["task"] for d in failed if d["unit"] == u.unit and d["task"] not in u.tasks]
        return (World(states, [replace(u, held_by=u.held_by if u.held_by in holders else None) for u in units]),
                {u.unit: u.held_by for u in units})

    def _nothing_runs(self, order: Order) -> None:
        busy = [o.id_short for o in self.orders.values() if (o.state in ACTIVE and o.state != INTERRUPTED) or o.number in self.preparing]
        if busy:
            raise OrderError(409, [f"{', '.join(busy)} still runs; the line is brought back once nothing does"])
        if self.recovering is not None:
            raise OrderError(409, [f"the line is being brought back for {self.orders[self.recovering].id_short}"])
        self._rests()

    def _rests(self) -> None:
        """Refuse while what was stopped may still move something, or change where the store has a unit."""
        if self.stopping or not self._at_rest():
            raise OrderError(409, [f"{self.backend.name} has not come to rest yet: ask again in a moment"])

    @staticmethod
    def _to_be_put_right(order: Order) -> bool:
        """Whether something of the order may have left the line as no order finds it."""
        return order.state in (INTERRUPTED, *ENDED) or (order.state not in ACTIVE and bool(order.open_deviations()))

    # ── What a person asks and says ───────────────────────────────────────

    def recover(self, number: int, stop: bool = False) -> Order:
        """Bring the line back. Of an order that runs, no more units begin; those that run may end, or are stopped too. Nothing is
        planned yet: a person says first where the units are."""
        with self.lock:
            order = self.get(number)
            if order.controller == MAS:
                raise OrderError(409, [f"{order.id_short} is the agents': the line's Reset, given under Agents (MAS), brings it back"])
            if other := self.asked_back(but=order):
                raise OrderError(409, [f"the line is to be brought back for {other.id_short} already, all of it"])
            record, begins = order.recovery, False
            if record.get("result") in (None, SUCCEEDED, FAILED):
                record, begins = {"id": f"{order.id}/recoveries/{len(order.recoveries) + 1}", "requestedAt": now(), "units": [],
                                  "leftOut": [], "inPlace": False, "parts": [], "reasons": []}, True
            if order.state in (RUNNING, HELD):
                if order.state == HELD and not stop:
                    raise OrderError(409, [f"{order.id_short} is held: let it go on first, so that the units that run can end, or stop them"])
                try:
                    if stop:
                        self.backend.stop(order)
                        self.stopping.add(number)                 # what it leaves on the line, it says once it has stopped
                    elif record.get("result") != WAITING:
                        self.backend.complete(order)
                except RuntimeError as e:
                    raise OrderError(503, [f"not stopped: {e}"]) from e
                record["result"] = WAITING
            elif self._to_be_put_right(order):
                self._nothing_runs(order)
                record |= {"result": ASKED, "reasons": []}
            else:
                raise OrderError(409, [f"{order.id_short} is {order.state}: nothing of it has run"])
            if begins:
                order.recoveries.append(record)
            if self.queue_runs:
                self.stop_queue(f"the line is to be brought back for {order.id_short}")
            self._record(order)
            return order

    def recovery_question(self, number: int) -> dict:
        """What a person is asked before the recovery is planned: each unit that did not end, with the task and where the store has it
        (``onLine``: on or in something of the line, not in a nest); where it can be; and what is not as an order finds it."""
        order = self.get(number)
        line = self._line(order)
        with self.lock:
            self._rests()
            world, held = self._world(line)
        made = {d["unit"]: d["task"] for o in self.orders.values() for d in o.open_deviations() if d.get("unit")}
        return {"units": [{"unit": u.unit, "task": made.get(u.unit) or next(iter(u.tasks), None), "heldBy": held.get(u.unit),
                           "onLine": u.held_by is not None} for u in world.units],
                "places": line.holders(),
                "wrong": [{"resource": r, "text": line.said(r, wrong)} for r, wrong in line.gone(world).items()]}

    def plan_recovery(self, number: int, units, left_out=(), in_place: bool = False) -> Order:
        """Plan it from where a person says the units are: ``units``, each {unit, heldBy (what it is on or in; none: no longer on the
        line)}, every one the question names. What they say is written into the store first, with how many each carrier then has.
        ``left_out``: resources to be left as they are; ``in_place``: the units are taken off where they stand. The plan follows
        (``recover_on``): it takes seconds."""
        if not isinstance(units, list) or not all(isinstance(u, dict) and isinstance(u.get("unit"), str) for u in units):
            raise OrderError(400, ["units: where each is, a list of {unit, heldBy}"])
        if not isinstance(left_out, (list, tuple)) or not all(isinstance(r, str) for r in left_out):
            raise OrderError(400, ["leftOut: the resources to be left as they are, a list"])
        line = self._line(self.get(number))
        with self.lock:
            order = self.get(number)
            record = order.recovery
            if not self._to_be_put_right(order) or record.get("result") not in (ASKED, PLANNED, IMPOSSIBLE):
                raise OrderError(409, ["ask first for the line to be brought back"])
            self._nothing_runs(order)
            world, held = self._world(line)
            said = {u["unit"]: u.get("heldBy") or None for u in units}
            places = line.holders()
            problems = [f"where is the unit {u.unit}?" for u in world.units if u.unit not in said]
            problems += [f"{u}: no unit that did not end" for u in said if u not in {w.unit for w in world.units}]
            problems += [f"{_name(h)} is nothing of the line a unit can be on or in" for u, h in said.items()
                         if h and h not in places and h != held.get(u)]
            if problems:
                raise OrderError(409, problems)
            try:
                store = self._store()
                for u in world.units:
                    if said[u.unit] != held.get(u.unit):
                        store.set_place(u.unit, said[u.unit], rejected=said[u.unit] is None and u.held_by is not None)
                for r, s in world.states.items():
                    count = sum(h == r for h in said.values())
                    if OCCUPANCY in (s.get("values") or {}) and float(s["values"][OCCUPANCY]) != count:
                        store.set_amount(r, OCCUPANCY, count)
            except RuntimeError as e:
                raise OrderError(503, [f"where the units are is not written down: {e}"]) from e
            record |= {"units": [{"unit": u.unit, "task": next(iter(u.tasks), None), "heldBy": said[u.unit]} for u in world.units],
                       "leftOut": sorted(set(left_out)), "inPlace": bool(in_place), "reasons": [], "result": PLANNING,
                       "parts": [p for p in record["parts"] if p["result"] != PLANNED]}      # what ran stays written down
            self.recovering = number
            self._record(order)
            return order

    def approve_recovery(self, number: int, planned_at) -> Order:
        """A person's approval of the recovery planned at ``planned_at``: its parts run, one after the other."""
        with self.lock:
            order = self.get(number)
            self._nothing_runs(order)
            record = order.recovery
            if record.get("result") != PLANNED or instant(record["plannedAt"]) != self._instant(planned_at):
                raise OrderError(409, ["this is not the recovery planned last; look at it again"])
            record |= {"approvedAt": now(), "startedAt": record.get("startedAt") or now(), "result": RUNS, "reasons": []}
            self.recovering, self.settling = number, 0
            self._mark_deviations(order, "Open", "Approved")
            self._record(order)
            return order

    def decline_recovery(self, number: int) -> Order:
        """The recovery planned is not to run; what failed stays open."""
        with self.lock:
            order = self.get(number)
            if order.recovery.get("result") not in (PLANNED, IMPOSSIBLE, ASKED):
                raise OrderError(409, ["no recovery is waiting for an answer"])
            order.recovery["result"] = DECLINED
            self._keep(order)
            return order

    def stop_recovery(self, number: int) -> Order:
        """Stop a recovery that is planned or runs, where it is."""
        with self.lock:
            order = self.get(number)
            if self.recovering != number:
                raise OrderError(409, ["the line is not being brought back"])
            if any(p["result"] == RUNS for p in order.recovery["parts"]):
                try:
                    self.backend.stop(order)
                    self.stopping.add(number)
                except RuntimeError as e:
                    raise OrderError(503, [f"not stopped: {e}"]) from e
            return self._recovery_failed(order, ["stopped on request"])

    def resume(self, number: int) -> Order:
        """Begin the units still to be made of an order that is Interrupted: once the line is brought back, or where nothing of it has to be."""
        with self.lock:
            order = self.get(number)
            if order.state != INTERRUPTED:
                raise OrderError(409, [f"{order.id_short} is {order.state}, not {INTERRUPTED}"])
            self._nothing_runs(order)
            return self._release(order)                     # refused while a recovery is asked for

    # ── Its course ────────────────────────────────────────────────────────

    def _interrupted(self, order: Order, why: str) -> None:
        """Nothing of the order runs any more, and units of it are still to be made."""
        for task in order.to_come():
            task["status"] = "Scheduled"
        if not order.progress.get("failed"):                # where the store did not say how each ended: all did well
            order.mark("Finished", only=("Released", "Running"))
        order.move(INTERRUPTED, why)
        self._line_at_rest(order)

    @staticmethod
    def _line_at_rest(order: Order) -> None:
        """The units an asked for recovery waited for have ended: a person says where the others are."""
        if order.recovery.get("result") == WAITING:
            order.recovery["result"] = ASKED

    def recover_on(self) -> Order | None:
        """Go on with the recovery: plan it, or its next part, which is then begun. Planning takes seconds, so the manager is not held up
        by it. The order that moved."""
        with self.lock:
            if self.recovering is None:
                return None
            order = self.orders[self.recovering]
            record = order.recovery
            if record["result"] == RUNS and any(p["result"] == RUNS for p in record["parts"]):
                return None                                 # ``_follow_recovery`` sees how it ends
            if not self._at_rest():
                return None
        try:
            line = self._line(order)
            with self.lock:
                world, _ = self._world(line)
            if record["result"] == PLANNING:
                return self._planned_ahead(order, record, line, world)
            part = next((p for p in record["parts"] if p["result"] == PLANNED), None)
            if part is None:
                return self._recovered(order, record, line, world)
            return self._next_part(order, record, part, line, world)
        except OrderError as e:                             # the AAS server or the store does not answer: at the next poll
            print(f"modorder: the recovery of {order.id_short} waits: {e}", flush=True)
            return None
        except Exception as e:  # noqa: BLE001 - it would go wrong at every poll, and no order could begin
            with self.lock:
                if self.recovering != order.number:
                    return None
                return self._recovery_failed(order, [f"it cannot go on: {type(e).__name__}: {e}"])

    def _planned_ahead(self, order: Order, record: dict, line, world) -> Order | None:
        ran = [p for p in record["parts"] if p["result"] in (SUCCEEDED, NOT_NEEDED)]
        try:
            parts, left_out, reasons = line.ahead(world, order.recovery_processes(), record["leftOut"], record["inPlace"])
            for part in parts if not reasons else []:
                self._publish(part)
        except Unplanned as e:
            parts, left_out, reasons = [], record["leftOut"], [str(e)]
        except RuntimeError as e:
            raise OrderError(503, [f"the AAS server did not take the recovery's Process AAS: {e}"]) from e
        with self.lock:
            if self.recovering != order.number or record["result"] != PLANNING:
                return None                                 # stopped meanwhile
            said = record.get("reasons") or []              # why it is planned again
            said = said + [f"nothing brings {_name(r)} back: it is left as it is" for r in left_out if r not in record["leftOut"]]
            record |= {"parts": ran + [{"process": p.planned.process if p.planned else None, "unit": p.unit, "steps": p.steps, "result": PLANNED}
                                       for p in parts if not reasons],
                       "leftOut": left_out, "plannedAt": datetime.now(timezone.utc).isoformat(),      # exact: it names this plan
                       "result": IMPOSSIBLE if reasons else PLANNED, "reasons": reasons or said}
            self.recovering = None
            self._record(order)
            return order

    def _publish(self, part) -> None:
        if part.planned is not None:
            self.aas.publish(part.planned.task)
            self.aas.publish(part.planned.environment)

    def _next_part(self, order: Order, record: dict, planned: dict, line, world) -> Order | None:
        """Begin the next part, planned again from how the line is now."""
        unit = next((u for u in world.units if u.unit == planned["unit"]), None)
        gone = planned["unit"] is not None and (unit is None or unit.held_by is None)
        try:
            part = None if gone else line.part(world, unit, planned["process"] or next(order.recovery_processes()),
                                               record["leftOut"], record["inPlace"])
            why = ["no plan puts the rest right from how the line is now"]
        except Unplanned as e:
            part, why = None, [str(e)]
        with self.lock:
            if self.recovering != order.number or record["result"] != RUNS:
                return None
            if gone or (part is not None and not part.steps):
                planned["result"] = NOT_NEEDED
            elif part is None:
                return self._recovery_failed(order, why)
            elif Counter(part.steps) - Counter(planned["steps"]):
                record |= {"result": PLANNING, "reasons": ["the line is not as it was expected to be by now: look at what is still to be done"]}
                record.pop("approvedAt", None)              # nothing beyond what was approved
                self._mark_deviations(order, "Approved", "Open")
            else:
                planned |= {"process": part.planned.process if part.planned else None, "steps": part.steps, "result": RUNS}
                self.settling = 0
                self._record(order)                         # before it begins: read back later, it is not begun again
                try:
                    self._publish(part)
                    process = part.planned.process if part.planned else self._any_process(order, part.frees)
                    self.backend.run_task(process, part.unit, part.frees, only_frees=part.planned is None)
                except RuntimeError as e:
                    self._halt(order)                       # it may have begun, where only the answer was lost
                    return self._recovery_failed(order, [f"not started: {e}"])
            self._record(order)
            return order

    def _halt(self, order: Order) -> None:
        """Stop what the backend may have begun, whether or not it answers; ``_nothing_runs`` waits until it is at rest."""
        self.stopping.add(order.number)
        try:
            self.backend.stop(order)
        except RuntimeError as e:
            print(f"modorder: {self.backend.name} is not stopped: {e}", flush=True)

    @staticmethod
    def _any_process(order: Order, frees: list[str]) -> str:
        """What the executor reads the line from where only something is let go: the process of the task, or of the run (D93), that does."""
        return re.split("/(?:tasks|runs)/", frees[0])[0] if re.search("/(?:tasks|runs)/", frees[0]) else order.process

    def _follow_recovery(self) -> Order | None:
        """The end of the part that runs: done once the store shows it."""
        order = self.orders[self.recovering]
        record = order.recovery
        part = next((p for p in record["parts"] if p["result"] == RUNS), None)
        if part is None:
            return None
        try:
            state = self.backend.task_state()
            if state == "running":
                return None
            open_ = self._still_open(order, record, part) if state == "done" else ["a step of it failed: its own deviation says which"]
        except (RuntimeError, OrderError):
            return None                                     # asked again at the next poll
        if state == "done" and open_:
            self.settling += 1
            if self.settling < SETTLING:                    # what the devices report reaches the store a moment later
                return None
        self.settling = 0
        part["result"] = FAILED if open_ else SUCCEEDED
        if open_:
            return self._recovery_failed(order, open_)
        self._record(order)
        return order

    def _still_open(self, order: Order, record: dict, part: dict) -> list[str]:
        """What a part was to do and the store does not show."""
        line = self._line(order)
        world, _ = self._world(line)
        unit = next((u for u in world.units if part["unit"] and u.unit == part["unit"]), None)
        if unit is not None and unit.held_by:
            return [f"the unit is still on {_name(unit.held_by)}"]
        # what it worked on, by name: "who: does what [to what]"
        about = {n for who, did in (s.split(": ", 1) for s in part["steps"]) for n in (who, *did.split(" ")[1:])}
        return [line.said(r, wrong) for r, wrong in line.gone(world).items()
                if _name(r) in about and r not in record["leftOut"] and not world.on(r) and not (part["unit"] and record["inPlace"])]

    def _recovered(self, order: Order, record: dict, line, world) -> Order | None:
        """Every part is done: the line is as an order finds it, or it is not. The deviations that are put right are closed; an interrupted
        order goes on."""
        open_ = [f"the unit {u.unit} is still on {_name(u.held_by)}" for u in world.units if u.held_by]
        open_ += [line.said(r, wrong) for r, wrong in line.gone(world).items() if r not in record["leftOut"]]
        open_ += [f"{_name(r)} is still occupied" for held in world.claims().values() for r in held if r not in record["leftOut"]]
        with self.lock:
            if self.recovering != order.number or record["result"] != RUNS:
                return None
            if open_:
                self.settling += 1
                return None if self.settling < SETTLING else self._recovery_failed(order, open_)
            record |= {"endedAt": now(), "result": SUCCEEDED, "reasons": []}
            self.recovering = None
            for other in self.orders.values():
                self._close_with(other, record, line, world)
            self._mark_deviations(order, "Approved", "Open")    # one not put right, or that the store did not take as closed
            if order.state == INTERRUPTED:
                try:
                    self._release(order)
                except OrderError as e:                     # it can be asked to go on again
                    order.reasons = e.reasons
            self._record(order)
            return order

    def _recovery_failed(self, order: Order, why: list[str]) -> Order:
        record = order.recovery
        for part in record["parts"]:
            if part["result"] == RUNS:
                part["result"] = FAILED
        record |= {"endedAt": now(), "result": FAILED, "reasons": why}
        self.recovering = None
        self.unread.add(order.number)
        self._mark_deviations(order, "Approved", "Open")
        self._record(order)
        return order

    # ── The deviations ────────────────────────────────────────────────────

    def _mark_deviations(self, order: Order, before: str, after: str) -> None:
        for d in order.deviations:
            if d["state"] == before:
                try:
                    self.backend.set_deviation(d["id"], after)
                except RuntimeError:
                    pass                                    # the store does not answer: the record has it
                d["state"] = after

    def _close_with(self, order: Order, record: dict, line, world) -> None:
        """Close what of an order's deviations the recovery ``record`` put right."""
        closed = False
        for d in order.open_deviations():
            if left := [t for t in line.unresolved(d, world) if not any(t.startswith(_name(r)) for r in record["leftOut"])]:
                print(f"modorder: {d['id']} stays open: {'; '.join(left)}", flush=True)
                continue
            try:
                self.backend.set_deviation(d["id"], "Closed")
            except RuntimeError:
                continue                                    # it stays open; a person may close it
            d |= {"state": "Closed", "closure": {"at": now(), "closedWith": record["id"]}}
            closed = True
        if closed and order.recovery is not record:
            self._record(order)

    def unresolved(self, number: int, deviation_id: str) -> list[str]:
        """What of a deviation is not in order now, in words: what a person is told before they close it."""
        order = self.get(number)
        deviation, line = order.deviation(deviation_id), self._line(order)
        with self.lock:
            return line.unresolved(deviation, self._world(line)[0])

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
            if deviation["state"] == "Approved" and self.recovering is not None:
                raise OrderError(409, ["the line is being brought back for it"])
            left = self.unresolved(number, deviation_id)
            if set(left) != set(told):
                raise OrderError(409, ["what is not in order has changed since this was shown; look at it again"])
            before = dict(deviation)
            deviation |= {"state": "Closed", "closure": {"at": now(), "reason": reason, **({"stillOpen": left} if left else {})}}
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

    @staticmethod
    def _instant(text):
        try:
            return instant(text)
        except (TypeError, ValueError) as e:
            raise OrderError(400, ["plannedAt: when the recovery approved was planned"]) from e
