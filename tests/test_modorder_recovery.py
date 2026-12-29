"""The line brought back after something failed (D88): what is not as an order finds it, the parts it takes, their course and the
order that goes on after it; the deviations, and what a person closes."""
import json
import threading
import urllib.error
import urllib.request

import pytest

import modorder.manager as manager
from modorder import recovering, recovery
from modorder.backends import NoAnswer
from modorder.manager import Manager
from modorder.order import FINISHED, INTERRUPTED, RUNNING, OrderError
from modorder.planning import Planned, _typed
from modorder.recovery import Part, Unit, World
from modorder.service import serve
from test_modorder import PRODUCT, FakeBackend, FakePlanner, aas, process  # noqa: F401 (aas: a fixture)

B = "https://smartproductionlab.aau.dk/aas"
LAB = "https://smartproductionlab.aau.dk/semantics/"
SHUTTLE, OTHER, MODULE, NEST = f"{B}/PlanarShuttle2", f"{B}/PlanarShuttle1", f"{B}/FillingModule", f"{B}/GoodNest"
VIAL, SECOND = "urn:uuid:a", "urn:uuid:b"
UP = [(f"{LAB}PackMLState", f"{LAB}PackMLExecute", "xs:anyURI"), (f"{LAB}UnitMode", f"{LAB}ProductionMode", "xs:anyURI")]
EMPTY = (f"{LAB}Occupancy", "0", "xs:double")


class Backend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.set = []

    def run_task(self, process, unit=None, frees=None, only_frees=False):
        self.calls.append(("free" if only_frees else "task", process, unit))
        self.frees, self.task = frees, "running"

    def set_deviation(self, deviation, state):
        self.set.append((deviation, state))
        for d in (d for raised in self.raised.values() for d in raised if d["id"] == deviation):
            d["state"] = state

    def complete(self, order):
        self.calls.append("complete")

    def stop(self, order):
        self.calls.append("stop")


class FakeLine(recovery.Line):
    """Three resources; every part has a plan, of a step per resource and one for the unit, but of those in ``stuck``."""

    def __init__(self, envs=()):
        self.envs, self.cycle = list(envs), {f"{LAB}PackML{s}" for s in ("Idle", "Starting", "Execute", "Completing", "Complete")}
        self.commandable = self.taken_out = {SHUTTLE, OTHER}
        self.starts = {SHUTTLE: [*UP, EMPTY], OTHER: [*UP, EMPTY], MODULE: UP}
        self.stuck, self.more = set(), []

    def holders(self):
        return [MODULE, OTHER, SHUTTLE]

    def part(self, world, unit, process_id, left_out=(), in_place=False):
        frees, then, steps, restored = self.asks(world, unit, left_out, in_place)
        if unit is None and not restored:
            return Part(steps, then, frees=frees)
        if self.stuck & {*restored, *([unit.held_by] if unit else [])}:
            return None
        said = ([f"Operator1: RemoveUnit {recovery._name(unit.held_by)}"] if unit else []) + [
            f"{recovery._name(r)}: Starting" for r in restored] + self.more
        for r, starts in restored.items():
            then = then.with_(r, {p: v for p, v, _ in starts})
        then.units = [Unit(u.unit, u.tasks, None if unit and u.unit == unit.unit else u.held_by) for u in then.units]
        nothing = {"assetAdministrationShells": []}
        return Part([*steps, *said], then, unit and unit.unit, frees, Planned(process_id, nothing, task=nothing, steps=said))


class Store:
    """The state store: what the line's resources and the units are, which a test changes."""

    def __init__(self):
        self.states, self.units, self.written = {}, {}, []
        for r in (SHUTTLE, OTHER, MODULE):
            self.now(r, "Execute", **({} if r == MODULE else {"Occupancy": "0"}))

    def now(self, resource, state, mode="Production", **values):
        self.states[resource] = {"state": f"{LAB}PackML{state}", "mode": f"{LAB}{mode}Mode", "values": {
            f"{LAB}PackMLState": f"{LAB}PackML{state}", f"{LAB}UnitMode": f"{LAB}{mode}Mode", **{f"{LAB}{k}": v for k, v in values.items()}}}

    def set_place(self, unit, holder, rejected=False):
        self.written.append((unit, holder, rejected))
        self.units[unit].held_by = holder

    def set_amount(self, resource, prop, amount):
        self.written.append((resource, prop, amount))
        self.states[resource]["values"][prop] = str(amount)

    def put_right(self):
        """As every step of a recovery would leave it."""
        for r in self.states:
            self.now(r, "Execute", **({} if r == MODULE else {"Occupancy": "0"}))
        for u in self.units.values():
            u.held_by = None


class LinePlanner(FakePlanner):
    store, line = "http://store.invalid", None

    def __init__(self, aas):      # noqa: F811
        super().__init__(aas)
        self.brought_back = FakeLine()

    def readiness(self, order, envs, states):
        return None

    def recovery(self, order, envs):
        return self.brought_back


@pytest.fixture
def store(monkeypatch):
    made = Store()
    read = lambda *_: {r: {**s, "values": dict(s["values"])} for r, s in made.states.items()}        # noqa: E731
    monkeypatch.setattr(manager, "resource_states", read)
    monkeypatch.setattr(recovering, "resource_states", read)
    monkeypatch.setattr(recovering, "units_left", lambda store, states, failed: [
        Unit(u.unit, list(u.tasks), u.held_by) for u in made.units.values() if u.unit in failed or u.held_by in states])
    monkeypatch.setattr(Manager, "_store", lambda self: made)
    monkeypatch.setattr(manager, "blocking", lambda store, envs, states: [])
    return made


def running(aas, store, quantity=3):  # noqa: F811
    """An order of three, the first of which fails on a shuttle while the second still runs."""
    backend = Backend()
    m = Manager(aas, backend, LinePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": quantity})
    m.check(1)
    m.release(1)
    task = f"{o.process}/tasks/1"
    backend.raised = {o.id: [{"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00",
                              "task": task, "unit": VIAL, "concerns": [SHUTTLE, VIAL]}]}
    store.now(SHUTTLE, "Aborted", Occupancy="1", OccupiedBy=task)
    store.units[VIAL] = Unit(VIAL, [task], SHUTTLE)
    backend.now.update(quantity=quantity, admitted=1, failed=1, units=[{"unit": VIAL, "task": task, "status": "Failed"}])
    m.poll()
    return m, backend, o, f"{task}/deviation"


def ended(aas, store):  # noqa: F811
    """An order of one that failed, and has ended."""
    m, backend, o, d = running(aas, store, 1)
    backend.now.update(state="COMPLETE", done=True)
    m.poll()
    assert o.state == FINISHED
    return m, backend, o, d


def planned(m, number=1, **more):
    asked = m.recovery_question(number)
    m.plan_recovery(number, [{"unit": u["unit"], "heldBy": u["heldBy"]} for u in asked["units"]], **more)
    m.recover_on()
    return m.get(number).recovery


def kept(aas, m, number=1):  # noqa: F811
    """The order as its AAS has it."""
    return Manager(aas, m.backend, m.planner).get(number)


def test_an_order_is_interrupted_the_line_brought_back_and_the_order_goes_on(aas, store):  # noqa: F811
    m, backend, o, d = running(aas, store)
    m.recover(1)
    assert backend.calls == ["complete"] and (o.state, o.recovery["result"]) == (RUNNING, "Waiting")   # what runs may end
    with pytest.raises(OrderError):
        m.plan_recovery(1, [])
    m.recover(1)
    assert backend.calls == ["complete"] and len(o.recoveries) == 1                                    # asked for twice is asked for once
    backend.now.update(state="COMPLETE", done=True)
    m.poll()
    assert (o.state, o.recovery["result"]) == (INTERRUPTED, "Asked") and "2 unit(s) still to be made" in o.history[-1]["note"]
    assert [t["status"] for t in o.tasks] == ["Failed", "Scheduled", "Scheduled"] and o.outcome is None
    asked = m.recovery_question(1)
    assert asked["units"] == [{"unit": VIAL, "task": f"{o.process}/tasks/1", "heldBy": SHUTTLE, "onLine": True}]
    assert asked["places"] == [MODULE, OTHER, SHUTTLE] and asked["wrong"] == [{"resource": SHUTTLE, "text": "PlanarShuttle2 is Aborted, Occupancy 1"}]
    r = planned(m)
    assert r["result"] == "Planned" and [p["steps"] for p in r["parts"]] == [
        ["PlanarShuttle2: ToMaintenance", "Operator1: RemoveUnit PlanarShuttle2", "PlanarShuttle2: Starting"]]
    assert backend.calls == ["complete"] and store.written == [] and backend.set == [] and kept(aas, m) == o   # nothing moved yet
    with pytest.raises(OrderError):
        m.approve_recovery(1, "2020-01-01T00:00:00+00:00")                                             # not the plan the person saw
    m.approve_recovery(1, r["plannedAt"])
    assert Manager(aas, backend, m.planner).recovering == 1                                            # a manager restarted follows it
    m.recover_on()
    assert backend.calls[-1] == ("task", r["parts"][0]["process"], VIAL) and backend.frees == [f"{o.process}/tasks/1"]
    assert backend.set == [(d, "Approved")] and m.recover_on() is None
    backend.task = "done"
    m.poll()
    assert r["parts"][0]["result"] == "Running"                                                        # the store does not show it yet
    store.put_right()
    m.poll()
    assert r["parts"][0]["result"] == "Succeeded" and o.state == INTERRUPTED
    m.recover_on()
    assert r["result"] == "Succeeded" and backend.set[-1] == (d, "Closed") and m.recovering is None
    assert o.deviations[0]["state"] == "Closed" and o.deviations[0]["closure"]["closedWith"] == r["id"]
    # The order goes on with the units not begun, and counts on.
    assert o.state == RUNNING and [u["index"] for u in backend.submitted[-1][1]] == [1, 2]
    backend.now.update(state="STARTING", done=False)
    m.poll()
    assert o.progress["admitted"] == 1                                                                 # not this batch's counts yet
    units = [{"unit": f"urn:{n}", "status": "Delivered"} for n in (2, 3)]                              # this batch's
    backend.now.update(state="COMPLETE", quantity=2, admitted=2, finished=2, failed=0, done=True, units=units)
    m.poll()
    assert o.state == FINISHED and [o.progress[k] for k in ("admitted", "finished", "failed", "delivered")] == [3, 2, 1, 2]
    assert kept(aas, m) == o


def test_the_units_that_run_are_stopped_too_where_that_is_asked(aas, store):  # noqa: F811
    m, backend, o, _ = running(aas, store)
    m.recover(1)
    m.recover(1, stop=True)
    assert backend.calls == ["complete", "stop"] and len(o.recoveries) == 1
    backend.now.update(state="STOPPED", aborted=True)
    m.poll()
    assert (o.state, o.recovery["result"]) == (INTERRUPTED, "Asked")


def test_a_batch_that_ends_before_its_quantity_interrupts_the_order(aas, store):  # noqa: F811
    m, backend, o, _ = running(aas, store)
    backend.now.update(state="COMPLETE", done=True, why_closed="no shuttle is left")
    m.poll()
    assert o.state == INTERRUPTED and "no shuttle is left" in o.history[-1]["note"] and o.recoveries == []
    m.submit({"product": PRODUCT, "quantity": 1})
    m.check(2)
    with pytest.raises(OrderError):
        m.release(2)                                                                                   # it is still under way
    assert m.recover(1).recovery["result"] == "Asked" and backend.calls == []
    m.abort(1)
    assert o.state == "Aborted" and backend.calls == [] and [t["status"] for t in o.tasks] == ["Failed", "Aborted", "Aborted"]


def test_an_order_that_went_on_is_not_counted_from_a_backend_that_started_again(aas, store):  # noqa: F811
    m, backend, o, _ = running(aas, store)
    m.recover(1, stop=True)
    backend.now = {"state": "STOPPED", "aborted": True, "done": False, "quantity": None}               # it has no batch any more
    m.poll()
    assert o.progress["admitted"] == 1 and len(o.to_come()) == 2


def test_what_a_person_says_of_the_units_is_written_before_it_is_planned(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    store.units[SECOND] = Unit(SECOND, ["urn:t"], MODULE)
    m.recover(1)
    for units, why in [([], "where is the unit"), ([{"unit": VIAL}, {"unit": SECOND, "heldBy": NEST}], "nothing of the line"),
                       ([{"unit": VIAL}, {"unit": SECOND}, {"unit": "urn:c"}], "no unit that did not end")]:
        with pytest.raises(OrderError) as refused:
            m.plan_recovery(1, units)
        assert why in " ".join(refused.value.reasons)
    assert store.written == []
    m.plan_recovery(1, [{"unit": VIAL, "heldBy": None}, {"unit": SECOND, "heldBy": OTHER}])
    assert store.written == [(VIAL, None, True), (SECOND, OTHER, False), (SHUTTLE, f"{LAB}Occupancy", 0), (OTHER, f"{LAB}Occupancy", 1)]
    m.recover_on()
    assert [p["unit"] for p in o.recovery["parts"]] == [None, SECOND]                                  # the first is off already


def test_what_no_plan_brings_back_is_left_as_it_is_and_said(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    store.now(OTHER, "Held", Occupancy="0")
    store.now(MODULE, "Aborted")
    m.planner.brought_back.stuck = {OTHER}
    m.recover(1)
    r = planned(m)
    assert r["leftOut"] == [OTHER] and r["reasons"] == ["nothing brings PlanarShuttle1 back: it is left as it is"]
    assert r["parts"][0]["steps"] == ["FillingModule: Starting"] and r["result"] == "Planned"
    m.planner.brought_back.stuck = {SHUTTLE}                                                           # but a unit has to come off
    r = planned(m)
    assert r["result"] == "Impossible" and "off PlanarShuttle2" in r["reasons"][0] and r["parts"] == []
    m.planner.brought_back.stuck = set()
    assert planned(m, left_out=[MODULE])["parts"][0]["steps"] == ["PlanarShuttle1: Starting"]          # what a person leaves out


def test_beyond_what_was_approved_it_is_planned_and_asked_again(aas, store):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    m.recover(1)
    r = planned(m)
    first = r["plannedAt"]
    m.approve_recovery(1, first)
    store.now(OTHER, "Aborted", Occupancy="0")
    m.planner.brought_back.more = ["PlanarTable: Resetting"]
    m.recover_on()
    assert r["result"] == "Planning" and backend.calls == [] and o.deviations[0]["state"] == "Open"
    m.recover_on()
    assert r["result"] == "Planned" and len(r["parts"]) == 2 and "approvedAt" not in r and "not as it was expected" in r["reasons"][0]
    with pytest.raises(OrderError):
        m.approve_recovery(1, first)
    m.approve_recovery(1, r["plannedAt"])
    m.recover_on()
    assert len(backend.calls) == 1


@pytest.mark.parametrize("task", ["failed", "done"])
def test_a_part_that_does_not_do_it_fails_the_recovery_and_the_next_is_another(aas, store, task):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    m.recover_on()
    ran = r["parts"][0]["process"]
    backend.task = task                                                                                # done: but the store never shows it
    for _ in range(recovering.SETTLING):
        m.poll()
    assert (r["result"], r["parts"][0]["result"]) == ("Failed", "Failed") and r["reasons"] and m.recovering is None
    assert [s for _, s in backend.set] == ["Approved", "Open"] and ran in o.batches()                  # what it raised is the order's too
    m.recover(1)
    again = planned(m)
    assert again["id"] != r["id"] and again["parts"][0]["process"] > ran and kept(aas, m) == o


def test_a_unit_that_is_off_by_its_turn_needs_no_part(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    store.put_right()
    m.recover_on()
    assert r["parts"][0]["result"] == "NotNeeded" and backend.calls == []
    m.recover_on()
    assert r["result"] == "Succeeded" and o.state == FINISHED and o.open_deviations() == []


def test_a_plan_is_named_by_the_same_instant_after_it_was_read_back(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    planned(m)
    o.recovery["plannedAt"] = "2026-12-27T12:00:00.123400+00:00"
    m._record(o)
    assert kept(aas, m).recovery["plannedAt"] == o.recovery["plannedAt"]


@pytest.mark.parametrize("of", ["tasks", "runs"])                         # the unit's own, or the run's for all its units (D93)
def test_only_what_is_still_occupied_is_let_go_without_a_plan(aas, store, of):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    task = f"{o.process}/{of}/1"
    store.put_right()
    store.now(MODULE, "Execute", OccupiedBy=task)
    m.recover(1)
    r = planned(m)
    assert r["parts"] == [{"process": None, "unit": None, "steps": ["FillingModule: Releasing"], "result": "Planned"}]
    m.approve_recovery(1, r["plannedAt"])
    m.recover_on()
    assert backend.calls == [("free", o.process, None)] and backend.frees == [task] and kept(aas, m) == o


def test_it_closes_what_it_put_right_of_every_order(aas, store):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    m.submit({"product": PRODUCT, "quantity": 1})
    other, task = m.get(2), "urn:other/tasks/1"
    other.deviations = [{"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": task,
                         "unit": SECOND, "concerns": [OTHER]},
                        {"id": f"{task}/second", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": task, "concerns": [MODULE]}]
    store.now(MODULE, "Held")
    m.recover(1)
    r = planned(m, left_out=[MODULE])
    m.approve_recovery(1, r["plannedAt"])
    store.put_right()
    store.now(MODULE, "Held")
    m.recover_on()
    m.recover_on()
    assert r["result"] == "Succeeded" and [v["state"] for v in other.deviations] == ["Closed", "Closed"]


def test_an_order_that_may_not_go_on_yet_stays_interrupted_and_is_asked_again(aas, store, monkeypatch):  # noqa: F811
    m, backend, o, _ = running(aas, store)
    backend.now.update(state="COMPLETE", done=True)
    m.poll()
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    store.put_right()
    monkeypatch.setattr(manager, "blocking", lambda *a: ["PlanarShuttle1 is in the way"])
    m.recover_on()
    m.recover_on()
    assert r["result"] == "Succeeded" and o.state == INTERRUPTED and o.reasons == ["PlanarShuttle1 is in the way"]
    assert len(o.tasks) == 3 and len(backend.submitted) == 1
    monkeypatch.setattr(manager, "blocking", lambda *a: [])
    assert m.resume(1).state == RUNNING and len(backend.submitted[-1][1]) == 2 and o.reasons == []
    with pytest.raises(OrderError):
        m.resume(1)


def test_a_recovery_is_declined_or_stopped_and_nothing_else_begins_meanwhile(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    r = planned(m)
    m.decline_recovery(1)
    with pytest.raises(OrderError):
        m.approve_recovery(1, r["plannedAt"])
    assert o.deviations[0]["state"] == "Open" and backend.set == []
    with pytest.raises(OrderError):
        m.plan_recovery(1, [{"unit": VIAL, "heldBy": SHUTTLE}])                                         # asked for again first
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    m.recover_on()
    m.submit({"product": PRODUCT, "quantity": 1})
    m.check(2)
    with pytest.raises(OrderError) as refused:
        m.release(2)
    assert "to be brought back" in refused.value.reasons[0]
    m.stop_recovery(1)
    assert backend.calls[-1] == "stop" and r["result"] == "Failed" and o.deviations[0]["state"] == "Open"
    assert m.release(2).state == RUNNING
    with pytest.raises(OrderError):
        m.recover(1)                                                                                   # not beside an order


def test_what_an_abort_leaves_on_the_line_is_read_once_the_backend_has_stopped(aas):  # noqa: F811
    """The units it halts are deviations, raised after the abort is answered and before the backend is at rest."""
    backend = Backend()
    m = Manager(aas, backend, FakePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    m.release(1)
    m.poll()
    m.abort(1)
    assert m.poll() == [] and o.deviations == []                                      # its last step still runs
    backend.at_rest = lambda: (_ for _ in ()).throw(RuntimeError("bt-controller does not answer"))
    assert m.poll() == []                                                             # it starts again
    task = f"{o.process}/tasks/1"
    backend.raised = {o.id: [{"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-26T01:00:00+00:00", "task": task,
                              "unit": VIAL, "concerns": [SHUTTLE, VIAL], "callStatus": "Cancelled",
                              "message": "the run was aborted between two of its steps"}]}
    backend.at_rest = lambda: True
    assert m.poll() == [o] and [d["callStatus"] for d in o.open_deviations()] == ["Cancelled"]
    assert kept(aas, m) == o
    backend.raised[o.id][0]["state"] = "Closed"
    m.poll()
    asked = len(backend.asked)
    assert m.poll() == [] and len(backend.asked) == asked                             # and not for ever


def test_a_person_closes_what_no_longer_applies_with_a_reason_and_nothing_moves(aas, store):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    told = m.unresolved(1, d)
    assert told == ["the unit is still on PlanarShuttle2", "PlanarShuttle2 is Aborted, Occupancy 1",
                    "PlanarShuttle2 is still occupied by the task that failed"]
    for reason, shown, status in [(" ", told, 400), ("gone", None, 400), ("gone", [], 409)]:
        with pytest.raises(OrderError) as refused:
            m.close(1, d, reason, shown)
        assert refused.value.status == status
    assert backend.set == [] and o.deviations[0]["state"] == "Open"
    m.close(1, d, " the vial is out ", told)
    v = o.deviations[0]
    assert v["state"] == "Closed" and v["closure"]["reason"] == "the vial is out" and v["closure"]["stillOpen"] == told
    assert backend.set == [(d, "Closed")] and backend.calls == [] and kept(aas, m).deviations == o.deviations
    m.unread.add(1)
    m.poll()
    assert o.deviations[0]["closure"]["reason"] == "the vial is out"                  # read again, it keeps its reason
    with pytest.raises(OrderError):
        m.close(1, d, "again", told)


def test_a_module_the_run_has_kept_is_in_question_where_the_deviation_is_about_it():
    line, store = FakeLine(), Store()
    run, d = "urn:Order0001Process/runs/1", {"task": "urn:Order0001Process/tasks/1", "unit": VIAL, "concerns": [VIAL, MODULE]}
    store.now(MODULE, "Execute", OccupiedBy=run)
    store.now(OTHER, "Execute", Occupancy="0", OccupiedBy=run)
    assert line.unresolved(d, World(store.states)) == ["FillingModule is still occupied by the run it failed in"]
    assert line.unresolved({**d, "concerns": [VIAL]}, World(store.states)) == []


def test_a_deviation_the_store_does_not_take_or_that_is_being_put_right_is_not_closed(aas, store, monkeypatch):  # noqa: F811
    m, backend, o, d = ended(aas, store)

    def down(*_):
        raise RuntimeError("down")
    with monkeypatch.context() as broken:
        broken.setattr(backend, "set_deviation", down)
        with pytest.raises(OrderError) as refused:
            m.close(1, d, "gone", m.unresolved(1, d))
        assert refused.value.status == 503 and o.deviations[0]["state"] == "Open" and "closure" not in o.deviations[0]
        assert kept(aas, m).deviations == o.deviations
    m.recover(1)
    m.approve_recovery(1, planned(m)["plannedAt"])
    with pytest.raises(OrderError) as refused:
        m.close(1, d, "gone", m.unresolved(1, d))
    assert refused.value.reasons == ["the line is being brought back for it"]


def test_the_api_takes_a_person_through_it(aas, store):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    server = serve(m, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/orders/1/{path}",
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    try:
        assert call("recovery", {})[1]["recoveries"][0]["result"] == "Asked"
        units = call("recovery")[1]["units"]
        assert call("recovery/plan", {"units": units})[1]["recoveries"][0]["result"] == "Planning"
        m.recover_on()
        assert call("recovery/approve", {"plannedAt": "soon"})[0] == 400
        assert call("recovery/approve", {"plannedAt": o.recovery["plannedAt"]})[1]["recoveries"][0]["result"] == "Running"
        assert call("recovery/stop", {})[1]["recoveries"][0]["result"] == "Failed"
        assert call("recovery/decline", {})[0] == 409 and call("continue", {})[0] == 409
        told = call("deviation/unresolved", {"deviation": d})[1]["unresolved"]
        assert call("deviation/close", {"deviation": d, "reason": "seen to", "unresolved": told})[1]["deviations"][0]["state"] == "Closed"
        assert call("deviation/close", {})[0] == 400 and call("recovery/other", {})[0] == 405
    finally:
        server.shutdown()


def begun(aas, store, quantity=3):  # noqa: F811
    """An order of which two units run, none has failed."""
    backend = Backend()
    m = Manager(aas, backend, LinePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": quantity})
    m.check(1)
    m.release(1)
    units = [{"unit": f"urn:{n}", "task": f"urn:t{n}", "status": "Running"} for n in (1, 2)]
    backend.now.update(quantity=quantity, admitted=2, running=2, units=units)
    m.poll()
    return m, backend, o, units


def test_a_unit_stopped_on_the_line_is_aborted_and_one_not_on_it_yet_is_made_later(aas, store):  # noqa: F811
    m, backend, o, units = begun(aas, store)
    m.recover(1, stop=True)
    # The second had been admitted, but was still in the nest: it has no deviation.
    backend.raised = {o.id: [{"id": "urn:t1/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": "urn:t1",
                              "unit": "urn:1", "concerns": [SHUTTLE]}]}
    backend.now.update(state="STOPPED", aborted=True)
    m.poll()
    assert o.state == INTERRUPTED and [(t["index"], t["status"]) for t in o.tasks] == [(0, "Aborted"), (1, "Scheduled"), (2, "Scheduled")]
    assert [u["index"] for u in o.to_come()] == [1, 2] and "unit" not in o.tasks[1]
    assert [o.progress[k] for k in ("admitted", "running", "finished", "failed")] == [1, 0, 0, 1] and kept(aas, m) == o
    m.decline_recovery(1)
    m.resume(1)
    assert [u["index"] for u in backend.submitted[-1][1]] == [1, 2]
    backend.now.update(state="COMPLETE", aborted=False, done=True, quantity=2, admitted=2, running=0, finished=2,
                       units=[{"unit": f"urn:{n}", "status": "Delivered"} for n in (3, 4)])
    m.poll()
    assert o.state == FINISHED and [t["status"] for t in o.tasks] == ["Aborted", "Delivered", "Delivered"]
    assert [o.progress[k] for k in ("admitted", "finished", "failed", "delivered")] == [3, 2, 1, 2]


def test_a_unit_that_had_come_to_its_end_when_it_was_stopped_is_done(aas, store):  # noqa: F811
    m, backend, o, units = begun(aas, store, 2)
    m.recover(1, stop=True)
    units[0]["placed"] = "Delivered"
    backend.raised = {o.id: [{"id": "urn:t2/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": "urn:t2",
                              "unit": "urn:2", "concerns": [SHUTTLE]}]}
    backend.now.update(state="STOPPED", aborted=True)
    m.poll()
    assert o.state == FINISHED and [t["status"] for t in o.tasks] == ["Delivered", "Aborted"] and o.recovery["result"] == "Asked"


@pytest.mark.parametrize("ends", [{"state": "STOPPED", "aborted": True}, {"state": "COMPLETE", "done": True, "running": 0, "failed": 2}])
def test_a_unit_still_in_its_nest_is_made_when_the_order_goes_on(aas, store, ends):  # noqa: F811
    """The first is on a shuttle that failed; the second waits for it, claims held, or its own shuttle failed on the way to it."""
    m, backend, o, units = begun(aas, store, 2)
    m.recover(1, stop="aborted" in ends)
    for u in units:
        u["status"] = "Running" if "aborted" in ends else "Failed"
    units[1]["waiting"] = True
    backend.raised = {o.id: [{"id": f"urn:t{n}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": f"urn:t{n}",
                              "unit": f"urn:{n}", "concerns": [SHUTTLE]} for n in (1, 2)]}
    backend.now.update(ends)
    m.poll()
    assert o.state == INTERRUPTED and o.recovery["result"] == "Asked"
    assert [(t["index"], t["status"]) for t in o.tasks] == [(0, "Aborted" if "aborted" in ends else "Failed"), (1, "Scheduled")]
    assert [o.progress[k] for k in ("admitted", "finished", "failed")] == [1, 0, 1]


def test_which_units_were_begun_is_not_guessed_while_the_store_does_not_answer(aas, store):  # noqa: F811
    m, backend, o, _ = begun(aas, store)
    m.recover(1, stop=True)
    backend.now.update(state="STOPPED", aborted=True)
    backend.raised = RuntimeError("down")
    m.poll()
    assert (o.state, o.recovery["result"]) == (RUNNING, "Waiting")
    backend.raised = {}
    m.poll()
    assert o.state == INTERRUPTED and len(o.to_come()) == 3


def test_an_order_the_store_has_more_units_of_than_were_counted_makes_none_twice(aas, store):  # noqa: F811
    m, backend, o, units = begun(aas, store)
    o.progress["admitted"] = 1                                                          # it began one more, and was started again
    assert o.begun() == 2 and [u["index"] for u in o.to_come()] == [2]


def test_an_order_is_written_down_before_its_units_begin(aas, store, monkeypatch):  # noqa: F811
    backend = Backend()
    m = Manager(aas, backend, LinePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    seen, submit = [], backend.submit
    monkeypatch.setattr(backend, "submit", lambda order, units: (seen.append(kept(aas, m).state), submit(order, units)))
    publish = aas.publish

    def down(env):
        raise RuntimeError("down")
    monkeypatch.setattr(aas, "publish", down)
    with pytest.raises(OrderError):
        m.release(1)
    assert backend.submitted == [] and o.state == "Checked"                             # nothing begins that is not written down
    monkeypatch.setattr(aas, "publish", publish)
    m.release(1)
    assert seen == ["Released"] and o.state == RUNNING


@pytest.mark.parametrize("state, units, after", [("EXECUTE", [], RUNNING), ("IDLE", [], "Checked"), ("COMPLETE", ["urn:1"], RUNNING)])
def test_whether_a_backend_that_did_not_answer_has_begun_is_found_out(aas, store, monkeypatch, state, units, after):  # noqa: F811
    backend = Backend()
    m = Manager(aas, backend, LinePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)

    def lost(*_):
        raise NoAnswer("timed out")
    monkeypatch.setattr(backend, "submit", lost)
    with pytest.raises(OrderError):
        m.release(1)
    assert o.state == "Released"
    again = Manager(aas, backend, m.planner)                                            # this program may have been started again too
    backend.now.update(state=state, units=[{"unit": u, "status": "Running"} for u in units])
    again.poll()
    assert again.get(1).state == after


def test_the_queue_begins_nothing_while_the_line_is_to_be_brought_back(aas, store):  # noqa: F811
    backend = Backend()
    m = Manager(aas, backend, LinePlanner(aas))
    for n in (1, 2):
        m.submit({"product": PRODUCT, "quantity": 1})
        m.check(n)
        m.queue(n)
    m.start_queue()
    m.advance()
    o = m.get(1)
    backend.now.update(quantity=1, admitted=1, running=1, units=[{"unit": "urn:1", "status": "Running"}])
    m.poll()
    store.now(OTHER, "Aborted", Occupancy="0")
    m.recover(1)
    assert not m.queue_runs and "brought back" in m.queue_said
    backend.now.update(state="COMPLETE", done=True, running=0, finished=1, units=[{"unit": "urn:1", "status": "Delivered"}])
    m.poll()
    m.start_queue()                                                                     # a person may, but the line comes first
    for result in ("Asked", "Planned"):
        if result == "Planned":
            planned(m)
        m.advance()
        assert (o.recovery["result"], m.get(2).state, len(backend.submitted)) == (result, "Queued", 1)
    m.decline_recovery(1)
    m.advance()
    assert m.get(2).state == RUNNING


def test_nobody_is_asked_where_the_units_are_while_something_may_still_move(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    m.approve_recovery(1, planned(m)["plannedAt"])
    m.recover_on()
    backend.now["state"] = "EXECUTE"
    m.stop_recovery(1)
    for asks in (lambda: m.recover(1), lambda: m.recovery_question(1)):
        with pytest.raises(OrderError) as refused:
            asks()
        assert "come to rest" in refused.value.reasons[0]
    backend.now["state"] = "STOPPED"
    m.poll()
    assert m.recover(1).recovery["result"] == "Asked" and len(o.recoveries) == 2 and m.recovery_question(1)["units"]


def test_a_part_whose_start_is_not_answered_is_stopped(aas, store, monkeypatch):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])

    def lost(*_, **__):
        raise NoAnswer("timed out")
    monkeypatch.setattr(backend, "run_task", lost)
    m.recover_on()
    assert r["result"] == "Failed" and backend.calls == ["stop"] and m.stopping == {1} and "timed out" in r["reasons"][0]


def test_a_line_that_cannot_be_read_fails_the_recovery_and_does_not_hold_up_the_rest(aas, store, monkeypatch):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    m.recover(1)
    m.plan_recovery(1, [{"unit": VIAL, "heldBy": SHUTTLE}])

    def odd(order, envs):
        raise ValueError("an AAS that cannot be read")
    monkeypatch.setattr(m.planner, "recovery", odd)
    m.recover_on()
    assert o.recovery["result"] == "Failed" and "cannot be read" in o.recovery["reasons"][0] and m.recovering is None


def test_what_ran_stays_written_down_when_the_rest_is_planned_again(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    store.now(OTHER, "Aborted", Occupancy="0")
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    m.recover_on()
    ran = dict(r["parts"][0])
    store.now(OTHER, "Execute", Occupancy="0")
    backend.task = "done"
    m.poll()
    m.planner.brought_back.more = ["PlanarTable: Resetting"]
    m.recover_on()
    m.recover_on()
    assert r["result"] == "Planned"
    r = planned(m)                                                                      # a person changes something
    assert r["parts"][0] == {**ran, "result": "Succeeded"} and [p["result"] for p in r["parts"][1:]] == ["Planned"]
    assert len({p["process"] for p in r["parts"]}) == 2


def test_what_the_store_does_not_take_as_closed_a_person_may_close(aas, store, monkeypatch):  # noqa: F811
    m, backend, o, d = ended(aas, store)
    m.recover(1)
    r = planned(m)
    m.approve_recovery(1, r["plannedAt"])
    store.put_right()
    m.recover_on()

    def down(*_):
        raise RuntimeError("down")
    with monkeypatch.context() as broken:
        broken.setattr(backend, "set_deviation", down)
        m.recover_on()
    assert r["result"] == "Succeeded" and o.deviations[0]["state"] == "Open"
    m.close(1, d, "it was put right", m.unresolved(1, d))
    assert o.deviations[0]["state"] == "Closed"


def test_an_aborted_order_whose_recovery_waited_asks(aas, store):  # noqa: F811
    m, backend, o, _ = running(aas, store)
    m.recover(1)
    m.abort(1)
    assert (o.state, o.recovery["result"]) == ("Aborted", "Asked")
    m.decline_recovery(1)


def test_a_unit_in_something_that_reports_no_state_is_on_the_line(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    store.states[MODULE] = {"state": None, "mode": None, "values": {}}
    m.recover(1)
    m.plan_recovery(1, [{"unit": VIAL, "heldBy": MODULE}])
    m.recover_on()
    assert VIAL in [p["unit"] for p in o.recovery["parts"]]


def test_a_failed_readiness_task_can_be_put_right_from_its_order(aas, store):  # noqa: F811
    m, backend, o, _ = ended(aas, store)
    o = m.submit({"product": PRODUCT, "quantity": 1})
    m.check(2)
    with pytest.raises(OrderError):
        m.recover(2)                                                                    # nothing of it has run
    task = f"{o.id}ReadinessProcess/tasks/1"
    o.deviations = [{"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00", "task": task, "concerns": [OTHER]}]
    store.now(OTHER, "Aborted", Occupancy="0")
    m.recover(2)
    assert planned(m, 2)["result"] == "Planned"


# ── What is planned ───────────────────────────────────────────────────────────

def test_the_units_on_the_line_are_those_something_of_it_holds_and_the_failed_ones():
    class Answers:
        asked = []

        def select(self, query):
            self.asked.append(query)
            return ([{"u": VIAL, "h": SHUTTLE, "t": "urn:t1"}, {"u": VIAL, "h": SHUTTLE, "t": "urn:t2"}] if len(self.asked) == 1
                    else [{"u": VIAL, "h": SHUTTLE, "t": "urn:t1"}, {"u": SECOND}])
    store = Answers()
    found = recovery.units_left(store, [SHUTTLE], [VIAL, SECOND])
    assert found == [Unit(VIAL, ["urn:t1", "urn:t2"], SHUTTLE), Unit(SECOND, [], None)]
    assert f"<{SHUTTLE}>" in store.asked[0]


def test_what_the_failed_tasks_hold_is_let_go_first_but_what_the_unit_is_on_is_taken_out():
    line, store = FakeLine(), Store()
    store.now(SHUTTLE, "Execute", Occupancy="1", OccupiedBy="urn:t")
    store.now(MODULE, "Execute", OccupiedBy="urn:t")
    unit = Unit(VIAL, ["urn:t"], SHUTTLE)
    world = World(store.states, [unit])
    frees, then, steps, restored = line.asks(world, unit)
    assert frees == ["urn:t"] and steps == ["FillingModule: Releasing", "PlanarShuttle2: Stopping", "PlanarShuttle2: ToMaintenance"]
    assert then.claims() == {} and (then.states[SHUTTLE]["state"], then.states[SHUTTLE]["mode"]) == (f"{LAB}PackMLStopped", f"{LAB}MaintenanceMode")
    assert world.states[SHUTTLE]["state"] == f"{LAB}PackMLExecute" and list(restored) == [SHUTTLE]     # the store's view as it was
    assert line.asks(world, None)[0] == [] and line.asks(world, unit, in_place=True)[3] == {}          # in place: back only at the end
    world.units.append(Unit(SECOND, ["urn:u"], SHUTTLE))
    assert line.asks(world, unit)[3] == {}                                                             # another is still on it
    # a unit in a module: the module cannot be let go before it is out
    inside = Unit(VIAL, ["urn:t"], MODULE)
    frees, then, steps, _ = line.asks(World(store.states, [inside]), inside)
    assert "FillingModule: Releasing" not in steps and then.claims() == {"urn:t": [MODULE]}


def test_what_a_run_has_kept_is_let_go_before_the_units_but_a_module_one_is_in():
    line, store, run = FakeLine(), Store(), "urn:Order0001Process/runs/1"
    store.now(SHUTTLE, "Execute", Occupancy="1", OccupiedBy="urn:t")
    store.now(MODULE, "Execute", OccupiedBy=run)
    unit = Unit(VIAL, ["urn:t"], SHUTTLE)
    assert line.asks(World(store.states, [unit]), None)[0] == [run] and line.asks(World(store.states, [unit]), unit)[0] == ["urn:t"]
    inside = Unit(VIAL, ["urn:t"], MODULE)
    assert line.asks(World(store.states, [inside]), None)[0] == [] and set(line.asks(World(store.states, [inside]), inside)[0]) == {"urn:t", run}


def test_of_a_run_that_has_the_whole_line_each_part_lets_go_all_but_what_a_unit_is_on():
    """D94: the carriers are the run's too, so two loaded ones and an empty one are held by the same session."""
    line, store, run, other, empty = FakeLine(), Store(), "urn:Order0001Process/runs/1", OTHER, SHUTTLE.replace("2", "9")
    for shuttle, on in ((SHUTTLE, "1"), (other, "1"), (empty, "0")):
        store.now(shuttle, "Execute", Occupancy=on, OccupiedBy=run)
    store.now(MODULE, "Execute", OccupiedBy=run)
    first, second = Unit(VIAL, ["urn:t"], SHUTTLE), Unit(SECOND, ["urn:u"], other)
    world = World(store.states, [first, second])
    frees, then, steps, _ = line.asks(world, None)
    assert frees == [run] and set(then.claims()[run]) == {SHUTTLE, other}
    assert steps == ["FillingModule: Releasing", "PlanarShuttle9: Releasing"]
    frees, then, steps, _ = line.asks(then, first)
    assert frees == [run] and then.claims() == {run: [other]} and not any(OTHER.rsplit("/", 1)[-1] in s for s in steps)
    assert line.asks(then, second)[1].claims() == {}


def test_nothing_is_let_go_that_a_unit_is_on():
    line, store = FakeLine(), Store()
    store.now(SHUTTLE, "Execute", "Maintenance", Occupancy="1", OccupiedBy="urn:recovery/tasks/2")           # by a recovery that was stopped
    unit = Unit(VIAL, ["urn:t"], SHUTTLE)
    world = World(store.states, [unit])
    assert line.asks(world, None)[0] == [] and line.asks(world, unit)[0] == ["urn:recovery/tasks/2"]


def test_a_module_within_its_cycle_is_as_it_starts_a_shuttle_is_not():
    line, store = FakeLine(), Store()
    store.now(MODULE, "Complete")
    store.now(SHUTTLE, "Idle", Occupancy="0.0")
    world = World(store.states)
    assert list(line.gone(world)) == [SHUTTLE] and line.gone(world)[SHUTTLE] == [(f"{LAB}PackMLState", f"{LAB}PackMLIdle")]


class Rows:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def select(self, query):
        self.asked.append(query)
        return self.rows


def test_a_shuttle_in_maintenance_is_in_the_way_within_its_own_size_of_a_modules_point():
    sm = f"{B}/FillingModule/submodels/Variables"
    env = {"assetAdministrationShells": [{"id": f"{B}/FillingModule", "assetInformation": {
        "assetType": "https://smartproductionlab.aau.dk/Resource/Module"}}], "submodels": [{"id": sm, "submodelElements": [
            {"idShort": "Coordinates", "value": [{"idShort": "Fill", "supplementalSemanticIds": [
                {"keys": [{"value": recovery.POINT}]}]}, {"idShort": "ModuleBase"}]}]}]}
    shuttle = covering(120, 120)
    store = Rows([{"p": f"{sm}#Coordinates.Fill", "x": "60", "y": "600"}])

    def at(x, y, mode="MaintenanceMode", yaw=0):
        return recovery.blocking(store, [env, shuttle], {SHUTTLE: {"mode": LAB + mode, "values": {
            f"{LAB}AbsoluteX": str(x), f"{LAB}AbsoluteY": str(y), f"{LAB}AbsoluteYaw": str(yaw)}}})
    assert "FillingModule" in at(60, 500)[0] and "ModuleBase" not in store.asked[-1]
    assert at(60, 480) == [] and at(180, 600) == [] and at(60, 600, "ProductionMode") == []
    shuttle = covering(240, 80)                                                    # a larger one, as its own AAS says
    assert at(180, 600) and at(60, 500) == []
    assert at(60, 500, yaw=90) and at(240, 600, yaw=90) == []                      # turned: it reaches as far the other way, the one to come does not
    shuttle = covering(None, None)                                                 # one that does not say how large it is
    assert at(60, 600) == []
    there = {SHUTTLE: {"mode": LAB + "MaintenanceMode", "values": {f"{LAB}AbsoluteX": "60", f"{LAB}AbsoluteY": "600"}}}
    assert "PlanarShuttle2 is in Maintenance" in recovery.not_judged([env, shuttle], there)[0]
    assert recovery.not_judged([env, covering(120, 120)], there) == []


def covering(x, y):
    """A carrier as far as its AAS says how much of the table it covers."""
    return {"assetAdministrationShells": [{"id": SHUTTLE, "assetInformation": {"assetType": "https://smartproductionlab.aau.dk/Resource/X"}}],
            "submodels": [{"idShort": "Parameters", "id": f"{SHUTTLE}/submodels/Parameters", "submodelElements": [{"idShort": "Footprint", "value": [
                {"idShort": "X", "value": x and str(x)}, {"idShort": "Y", "value": y and str(y)}]}]}]}


def test_a_carrier_that_holds_the_unit_off_its_centre_is_in_the_way_by_where_its_centre_is():
    """The vial 30 mm off the shuttle's centre (D81): where two vials are does not say whether the shuttles overlap."""
    sm, shuttle = f"{B}/FillingModule/submodels/Variables", f"{SHUTTLE}/submodels/Variables"

    def env(aas, submodel, name, meaning, value=()):
        return {"assetAdministrationShells": [{"id": aas, "assetInformation": {
            "assetType": "https://smartproductionlab.aau.dk/Resource/X"}}], "submodels": [{"id": submodel, "submodelElements": [
                {"idShort": "Coordinates", "value": [{"idShort": name, "value": list(value), "supplementalSemanticIds": [
                    {"keys": [{"value": meaning}]}]}]}]}]}
    envs = [env(f"{B}/FillingModule", sm, "Fill", recovery.POINT),
            env(SHUTTLE, shuttle, "Mount", recovery.MOUNT, [{"idShort": "X", "value": "30.0"}, {"idShort": "Z", "value": "30.0"}])]
    envs[1]["submodels"] += covering(120, 120)["submodels"]
    store = Rows([{"p": f"{sm}#Coordinates.Fill", "x": "30", "y": "600", "yaw": "180"}])      # its shuttle's centre at 60, 600

    def in_the_way(centre, vial, yaw):
        assert recovery._centre(*vial, yaw, {"X": 30.0}) == pytest.approx(centre)
        return bool(recovery.blocking(store, envs, {SHUTTLE: {"mode": LAB + "MaintenanceMode", "values": {
            f"{LAB}AbsoluteX": str(vial[0]), f"{LAB}AbsoluteY": str(vial[1]), f"{LAB}AbsoluteYaw": str(yaw)}}}))
    assert not in_the_way((60, 480), (60, 510), 90) and not in_the_way((60, 720), (60, 690), -90)
    assert in_the_way((120, 600), (150, 600), 0) and in_the_way((60, 690), (60, 720), 90)


def test_the_stores_text_is_read_by_its_type():
    assert _typed("false", "boolean") is False and _typed("true", "xs:boolean") is True
    assert _typed("1", "xs:double") == 1.0 and _typed(f"{LAB}X", None) == f"{LAB}X"


def test_the_planner_brings_back_a_whole_line(tmp_path):
    """With pddl-planner beside this repository (and java for its engine), in a process of its own (``Planner._load``): two vials, on
    a shuttle and in a module, an empty shuttle that stands still; then a vial removed where it stands."""
    import shutil
    import subprocess
    import sys
    from modorder.planning import BESIDE
    if shutil.which("java") is None or not (BESIDE / "pddl_planner").is_dir():
        pytest.skip("pddl-planner or java is not here")
    script = tmp_path / "plan.py"
    script.write_text(PLAN)
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    whole, in_place, filling = (json.loads(line) for line in done.stdout.strip().splitlines()[-3:])
    idle, module, shuttle, rest = whole["parts"]
    assert idle == [None, ["PlanarShuttle1: Clearing", "PlanarShuttle1: Resetting", "PlanarShuttle1: Starting"]]
    assert module == ["urn:b", ["Operator1: Occupying", "Operator1: RemoveUnitFromModule StopperingModule",
                                "Operator1: StartModule StopperingModule", "Operator1: Releasing"]]
    steps = [s.split(": ")[1] for s in shuttle[1]]
    order = ["ToMaintenance", "MoveToServicePoint", "StoppingInMaintenance", "RemoveUnit PlanarShuttle2", "ToProduction"]
    assert shuttle[0] == "urn:a" and [s for s in steps if s in order] == order and steps.index("ToProduction") < steps[::-1].index("Starting") + len(steps)
    assert rest == [None, ["StopperingModule: Releasing"]]                             # only now that the vial is out of it
    assert whole["left"] == [] and whole["reasons"] == [] and whole["gone"] == {} and whole["on"] == []
    first, last = in_place["parts"]
    assert "Operator1: RemoveUnitInPlace PlanarShuttle2" in first[1] and "PlanarShuttle2: MoveToServicePoint" not in first[1]
    assert last[0] is None and "PlanarTable: Starting" in last[1] and "PlanarShuttle2: Starting" in last[1] and in_place["gone"] == {}
    assert filling["parts"] == [[None, ["Operator1: Occupying", "Operator1: StartModule FillingModule", "Operator1: Releasing"]]]    # it works on what a product has


PLAN = """
import json
from aas_model.id_injector import inject_ids
from aas_model.resource_instances import RESOURCE_FACTORIES, aau_filling_line
from aas_model.product_instances import vial_2ml
from aas_model.resource_instances.modules.filling_module import filling_module
from modorder.order import requested
from modorder.planning import LAB, Planner
from modorder.recovery import Line, Unit, World
from modreg.model import environment
B = "https://smartproductionlab.aau.dk/aas"
envs = []
for a in [f() for f in RESOURCE_FACTORIES.values()] + [aau_filling_line(), filling_module(), vial_2ml()]:
    inject_ids(a)
    envs.append(environment(a))
order = requested(1, f"{B}/Order0001", {"product": f"{B}/Vial2mL", "quantity": 1})
line = Line(Planner(), order, envs)
def world(units, **changed):
    states = {}
    for aas, starts in line.starts.items():
        values = {p: v for p, v, _ in starts} | {LAB + k: v for k, v in changed.get(aas.rsplit("/", 1)[-1], {}).items()}
        states[aas] = {"state": values.get(LAB + "PackMLState"), "mode": values.get(LAB + "UnitMode"), "values": values}
    states[f"{B}/Operator1"] = {"state": None, "mode": None, "values": {LAB + "Available": "true"}}
    return World(states, [Unit(u, [t], f"{B}/{on}") for u, t, on in units])
def show(world, **how):
    parts, left, reasons = line.ahead(world, order.recovery_processes(), **how)
    print(json.dumps({"parts": [[p.unit, p.steps] for p in parts], "left": left, "reasons": reasons, "gone": line.gone(parts[-1].after),
                      "on": [u.unit for u in parts[-1].after.units if u.held_by]}))
aborted = {"PackMLState": LAB + "PackMLAborted"}
loaded = {**aborted, "Occupancy": "1", "OccupiedBy": "urn:t/tasks/a"}
show(world([("urn:a", "urn:t/tasks/a", "PlanarShuttle2"), ("urn:b", "urn:t/tasks/b", "StopperingModule")], PlanarShuttle1=aborted,
           PlanarShuttle2=loaded, StopperingModule={**aborted, "OccupiedBy": "urn:t/tasks/b"}))
show(world([("urn:a", "urn:t/tasks/a", "PlanarShuttle2")], PlanarShuttle2=loaded, PlanarTable=aborted), in_place=True)
show(world([], FillingModule=aborted))
"""
