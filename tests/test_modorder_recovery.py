"""The recovery of a deviation (D66 (5)): what it leaves in question, its plan's life with the order, when it closes."""
import pytest

import modorder.manager as manager
from modorder import recovery
from modorder.manager import Manager
from modorder.order import OrderError
from modorder.planning import Planned, _typed
from test_modorder import PRODUCT, FakeBackend, FakePlanner, aas, process  # noqa: F401 (aas: a fixture)

B = "https://smartproductionlab.aau.dk/aas"
LAB = "https://smartproductionlab.aau.dk/semantics/"
SHUTTLE, UNIT = f"{B}/PlanarShuttle2", "urn:uuid:a"


class Backend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.set = []

    def run_task(self, process, unit=None, frees=None, only_frees=False):
        self.calls.append(("free" if only_frees else "task", process, unit))
        self.frees = frees

    def set_deviation(self, deviation, state):
        self.set.append(state)


class RecoveryPlanner(FakePlanner):
    """A planner whose line is what ``left`` says of it."""
    store, line = "http://store.invalid", None

    def __init__(self, aas, left):      # noqa: F811
        super().__init__(aas)
        self.left, self.asked_in_place, self.reasons_of_recovery = left, [], []

    def readiness(self, order, envs, states):
        return None

    def unresolved(self, deviation, envs, states, unit):
        return self.left

    def recovery(self, order, envs, states, unit, left, process_id, in_place=False):
        self.asked_in_place.append(in_place)
        if self.reasons_of_recovery:
            return Planned(reasons=self.reasons_of_recovery)
        return Planned(process_id, {"assetAdministrationShells": []}, task={"assetAdministrationShells": []},
                       steps=["PlanarShuttle2: Resetting", "Operator1: RemoveUnit"])


@pytest.fixture
def line(monkeypatch):
    """The store's view of the line, which a test changes."""
    states = {SHUTTLE: {"state": f"{LAB}PackMLStopped", "mode": f"{LAB}MaintenanceMode", "values": {}}}
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {k: dict(v) for k, v in states.items()})
    monkeypatch.setattr(manager, "unit_values", lambda store, unit: {f"{LAB}HeldBy": SHUTTLE})
    monkeypatch.setattr(manager, "blocking", lambda store, envs, states: [])
    return states


def ended_with_a_deviation(aas, left):  # noqa: F811
    backend = Backend()
    m = Manager(aas, backend, RecoveryPlanner(aas, left))
    o = m.submit({"product": PRODUCT, "quantity": 1})
    m.check(1)
    m.release(1)
    task = f"{o.process}/tasks/1"
    backend.raised = {o.id: [{"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00+00:00",
                              "task": task, "unit": UNIT, "concerns": [SHUTTLE, UNIT]}]}
    backend.now.update(admitted=1, failed=1, done=True)
    m.poll()
    return m, backend, o, f"{task}/deviation"


def kept(aas, m):  # noqa: F811
    """The order as its AAS has it."""
    return Manager(aas, m.backend, m.planner).get(1)


def test_a_recovery_runs_only_once_approved_and_closes_the_deviation(aas, line):  # noqa: F811
    left = recovery.Unresolved(SHUTTLE, [SHUTTLE])
    m, backend, o, d = ended_with_a_deviation(aas, left)
    m.recover(1, d)
    r = o.deviations[0]["recovery"]
    assert (r["result"], r["process"], r["steps"][-1]) == ("Planned", f"{o.id}Recovery01Process", "Operator1: RemoveUnit")
    assert backend.calls == [] and backend.set == []                                  # nothing moves yet
    assert kept(aas, m) == o
    with pytest.raises(OrderError):
        m.approve(1, d, "2020-01-01T00:00:00+00:00")                                  # not the plan the person saw
    m.approve(1, d, r["plannedAt"])
    assert backend.calls == [("task", f"{o.id}Recovery01Process", UNIT)] and backend.set == ["Approved"]
    assert o.deviations[0]["state"] == "Approved" and kept(aas, m).deviations == o.deviations
    assert Manager(aas, backend, m.planner).recovering == (1, d)                      # a manager restarted follows it
    m.submit({"product": PRODUCT, "quantity": 1})
    m.check(2)
    with pytest.raises(OrderError) as refused:
        m.release(2)
    assert "being recovered" in str(refused.value.reasons)
    backend.raised[o.id][0]["state"] = "Approved"
    m.poll()
    assert o.deviations[0]["recovery"]["result"] == "Running"
    backend.task = "done"
    m.poll()
    assert o.deviations[0]["recovery"]["result"] == "Running"                         # the store does not show it yet
    m.planner.left = recovery.Unresolved()
    backend.raised[o.id][0]["state"] = "Closed"
    m.poll()
    assert backend.set == ["Approved", "Closed"] and o.deviations[0]["state"] == "Closed"
    assert o.deviations[0]["recovery"]["result"] == "Succeeded" and m.recovering is None
    assert kept(aas, m).deviations == o.deviations
    with pytest.raises(OrderError):
        m.recover(1, d)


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
                              "unit": UNIT, "concerns": [SHUTTLE, UNIT], "callStatus": "Cancelled",
                              "message": "the run was aborted between two of its steps"}]}
    backend.at_rest = lambda: True
    assert m.poll() == [o] and [d["callStatus"] for d in o.open_deviations()] == ["Cancelled"]
    assert kept(aas, m) == o
    backend.raised[o.id][0]["state"] = "Closed"
    m.poll()
    asked = len(backend.asked)
    assert m.poll() == [] and len(backend.asked) == asked                             # and not for ever


def test_two_recoveries_planned_before_either_is_approved_are_two_processes(aas, line):  # noqa: F811
    """Order0084: the second plan replaced the first on the server, and the first one's approval ran it on the other's shuttle."""
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    task, vial = f"{o.process}/tasks/2", "urn:uuid:b"
    other = {"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:01:00+00:00", "task": task, "unit": vial,
             "concerns": [SHUTTLE, vial]}
    o.deviations.append(other)
    m.recover(1, d)
    m.recover(1, other["id"])
    first, second = (v["recovery"] for v in o.deviations)
    assert (first["process"], second["process"]) == (f"{o.id}Recovery01Process", f"{o.id}Recovery02Process")
    m.recover(1, d)                                                                   # planned again before it ran: its own
    assert o.deviations[0]["recovery"]["process"] == first["process"]
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    assert backend.calls == [("task", f"{o.id}Recovery01Process", UNIT)]


def test_a_recovery_starts_with_the_failed_tasks_letting_go_what_they_hold(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    o.deviations += [again := another(o, 1), another(o, 2, unit="urn:uuid:b"), another(o, 3, state="Closed")]
    m.recover(1, d)
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    assert backend.frees == [f"{o.process}/tasks/1", again["task"]]                   # its unit's, still open


def test_what_is_only_still_occupied_is_let_go_without_a_plan(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved())
    module, task = f"{B}/FillingModule", f"{o.process}/tasks/1"
    line[module] = {"state": f"{LAB}PackMLExecute", "mode": f"{LAB}ProductionMode", "values": {f"{LAB}OccupiedBy": task}}
    assert m.unresolved(1, d) == ["FillingModule is still occupied by the task that failed"]
    m.recover(1, d)
    r = o.deviations[0]["recovery"]
    assert r["steps"] == ["FillingModule: Releasing"] and "process" not in r and m.planner.asked_in_place == []
    m.approve(1, d, r["plannedAt"])
    assert backend.calls == [("free", o.process, UNIT)] and backend.frees == [task]
    assert o.deviations[0]["recovery"]["result"] == "Running" and kept(aas, m).deviations == o.deviations
    line[module]["values"], backend.task = {}, "done"
    backend.raised[o.id][0]["state"] = "Closed"
    m.poll()
    assert o.deviations[0]["state"] == "Closed" and o.deviations[0]["recovery"]["result"] == "Succeeded"


def test_the_plan_starts_from_what_the_failed_tasks_leave():
    module, task = f"{B}/FillingModule", "urn:task"
    def state(s, mode, **more):
        return {"state": LAB + s, "mode": LAB + mode, "values": {f"{LAB}PackMLState": LAB + s, f"{LAB}UnitMode": LAB + mode,
                                                                 f"{LAB}OccupiedBy": task, **more}}
    states = {SHUTTLE: state("PackMLExecute", "ProductionMode"), module: state("PackMLExecute", "ProductionMode")}
    left = recovery.Unresolved(SHUTTLE, claimed=recovery.claimed(states, [task]))
    assert left.claimed == [module, SHUTTLE]
    after, steps = recovery.freed(states, left)
    assert steps == ["FillingModule: Releasing", "PlanarShuttle2: Stopping", "PlanarShuttle2: ToMaintenance"]
    assert (after[SHUTTLE]["state"], after[SHUTTLE]["mode"]) == (f"{LAB}PackMLStopped", f"{LAB}MaintenanceMode")
    assert after[SHUTTLE]["values"] == {f"{LAB}PackMLState": f"{LAB}PackMLStopped", f"{LAB}UnitMode": f"{LAB}MaintenanceMode"}
    assert f"{LAB}OccupiedBy" not in after[module]["values"] and after[module]["state"] == f"{LAB}PackMLExecute"
    assert states[SHUTTLE]["state"] == f"{LAB}PackMLExecute"                          # what the store shows is left as it is
    out = {SHUTTLE: state("PackMLAborted", "MaintenanceMode")}
    assert recovery.freed(out, recovery.Unresolved(SHUTTLE, claimed=[SHUTTLE]))[1] == []


@pytest.mark.parametrize("task", ["failed", "done"])
def test_a_recovery_that_does_not_put_it_right_leaves_it_open_and_the_next_is_another(aas, line, task):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    m.recover(1, d)
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    backend.task = task                                                               # done: but the store never shows it
    for _ in range(manager.SETTLING):
        m.poll()
    assert o.deviations[0]["state"] == "Open" and o.deviations[0]["recovery"]["result"] == "Failed"
    assert backend.set == ["Approved", "Open"] and m.recovering is None
    assert f"{o.id}Recovery01Process" in o.batches()                                  # what it raised is the order's too
    m.recover(1, d)
    assert o.deviations[0]["recovery"]["process"] == f"{o.id}Recovery02Process"


def test_with_nothing_left_to_put_right_the_approval_closes_it(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved())
    m.recover(1, d)
    r = o.deviations[0]["recovery"]
    assert r["steps"] == [] and "process" not in r and m.planner.asked_in_place == []
    m.approve(1, d, r["plannedAt"])
    assert backend.calls == [] and backend.set == ["Approved", "Closed"] and o.deviations[0]["state"] == "Closed"


def test_a_line_that_changed_since_is_planned_again_before_it_runs(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    m.recover(1, d, in_place=True)
    line[SHUTTLE]["state"] = f"{LAB}PackMLAborted"
    with pytest.raises(OrderError) as refused:
        m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    assert "planned again" in str(refused.value.reasons) and backend.calls == []
    assert m.planner.asked_in_place == [True, True]                                   # as it was asked for
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    assert len(backend.calls) == 1


def test_a_declined_recovery_and_one_without_a_plan_leave_it_open(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    m.recover(1, d)
    m.decline(1, d)
    with pytest.raises(OrderError):
        m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    m.planner.reasons_of_recovery = ["no plan"]
    with pytest.raises(OrderError):
        m.recover(1, d)
    assert backend.calls == [] and backend.set == [] and o.deviations[0]["state"] == "Open"


def another(o, n, at="2026-12-22T12:30:00+00:00", **more):
    """A deviation of the recovery that failed before: about the same unit."""
    task = f"{o.id}Recovery{n:02d}Process/tasks/1"
    return {"id": f"{task}/deviation", "state": "Open", "raisedAt": at, "task": task, "unit": UNIT, "concerns": [SHUTTLE, UNIT], **more}


def test_a_recovery_that_succeeds_closes_what_the_attempts_before_it_left_open(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    earlier, unit, late = another(o, 1), another(o, 2, unit="urn:uuid:b"), another(o, 3, "2999-01-01T00:00:00+00:00")
    o.deviations += [earlier, unit, late]
    m.recover(1, d)
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    backend.task, m.planner.left = "done", recovery.Unresolved()
    backend.raised[o.id][0]["state"] = "Closed"
    m.poll()
    assert [v["state"] for v in o.deviations if v["id"] == d] == ["Closed"] and earlier["state"] == "Closed"
    assert earlier["closure"]["closedWith"] == d and "recovery" not in earlier
    assert unit["state"] == late["state"] == "Open"                                   # another unit's, and a later one
    assert backend.set == ["Approved", "Closed", "Closed"] and kept(aas, m).deviations == o.deviations


def test_what_an_earlier_attempt_still_leaves_in_question_stays_open(aas, line, monkeypatch):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved())
    o.deviations.append(earlier := another(o, 1))
    m.recover(1, d)
    monkeypatch.setattr(m.planner, "unresolved", lambda v, *_: recovery.Unresolved(None, [SHUTTLE] if v is earlier else []))
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    assert (o.deviations[0]["state"], earlier["state"]) == ("Closed", "Open")


def test_a_person_closes_what_no_longer_applies_with_a_reason_and_nothing_moves(aas, line):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(None, [SHUTTLE]))
    m.recover(1, d)
    told = m.unresolved(1, d)
    assert told == ["PlanarShuttle2 is Stopped, in Maintenance"]
    for reason, shown, status in [(" ", told, 400), ("gone", None, 400), ("gone", [], 409)]:
        with pytest.raises(OrderError) as refused:
            m.close(1, d, reason, shown)
        assert refused.value.status == status
    assert backend.set == [] and o.deviations[0]["state"] == "Open"
    m.close(1, d, " the vial is out ", told)
    v = o.deviations[0]
    assert v["state"] == "Closed" and v["recovery"]["result"] == "Declined"
    assert v["closure"]["reason"] == "the vial is out" and v["closure"]["stillOpen"] == told
    assert backend.set == ["Closed"] and backend.calls == [] and kept(aas, m).deviations == o.deviations
    backend.raised[o.id][0]["state"] = "Closed"
    m.unread.add(1)
    m.poll()
    assert o.deviations[0]["closure"]["reason"] == "the vial is out"                  # read again, it keeps its reason
    with pytest.raises(OrderError):
        m.close(1, d, "again", told)


def test_a_deviation_whose_recovery_runs_or_the_store_does_not_take_is_not_closed(aas, line, monkeypatch):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved())

    def down(*_):
        raise RuntimeError("down")
    with monkeypatch.context() as broken:
        broken.setattr(backend, "set_deviation", down)
        with pytest.raises(OrderError) as refused:
            m.close(1, d, "gone", [])
        assert refused.value.status == 503 and o.deviations[0]["state"] == "Open" and "closure" not in o.deviations[0]
        assert kept(aas, m).deviations == o.deviations
    m.planner.left = recovery.Unresolved(SHUTTLE, [SHUTTLE])
    m.recover(1, d)
    m.approve(1, d, o.deviations[0]["recovery"]["plannedAt"])
    with pytest.raises(OrderError) as refused:
        m.close(1, d, "gone", m.unresolved(1, d))
    assert refused.value.reasons == ["its recovery runs"]


def test_no_order_is_released_into_a_shuttle_in_the_way(aas, line, monkeypatch):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    monkeypatch.setattr(manager, "blocking", lambda *a: ["PlanarShuttle2 is in the way"])
    m.submit({"product": PRODUCT, "quantity": 1})
    m.check(2)
    with pytest.raises(OrderError) as refused:
        m.release(2)
    assert refused.value.reasons == ["PlanarShuttle2 is in the way"] and m.get(2).state == "Checked" and m.get(2).tasks == []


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
    store = Rows([{"p": f"{sm}#Coordinates.Fill", "x": "60", "y": "600"}])

    def at(x, y, mode="MaintenanceMode"):
        return recovery.blocking(store, [env], {SHUTTLE: {"mode": LAB + mode, "values": {
            f"{LAB}AbsoluteX": str(x), f"{LAB}AbsoluteY": str(y)}}})
    assert "FillingModule" in at(60, 500)[0] and "ModuleBase" not in store.asked[-1]
    assert at(60, 480) == [] and at(180, 600) == [] and at(60, 600, "ProductionMode") == []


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
    store = Rows([{"p": f"{sm}#Coordinates.Fill", "x": "30", "y": "600", "yaw": "180"}])      # its shuttle's centre at 60, 600

    def in_the_way(centre, vial, yaw):
        assert recovery._centre(*vial, yaw, {"X": 30.0}) == pytest.approx(centre)
        return bool(recovery.blocking(store, envs, {SHUTTLE: {"mode": LAB + "MaintenanceMode", "values": {
            f"{LAB}AbsoluteX": str(vial[0]), f"{LAB}AbsoluteY": str(vial[1]), f"{LAB}AbsoluteYaw": str(yaw)}}}))
    assert not in_the_way((60, 480), (60, 510), 90) and not in_the_way((60, 720), (60, 690), -90)
    assert in_the_way((120, 600), (150, 600), 0) and in_the_way((60, 690), (60, 720), 90)


def test_what_else_stands_still_is_brought_back_where_nobody_needs_to_look(monkeypatch):
    """D87: by the rule of an order's readiness: what the line can command, in Production, free and empty."""
    from modplan import execution
    offers = [type("C", (), {"aas": f"{B}/{n}", "meaning": f"{LAB}Resetting"}) for n in "ABCDEFGH"]
    monkeypatch.setattr(execution, "read", lambda env: type("R", (), {"capabilities": offers}))

    def at(state, mode="Production", **values):
        return {"state": f"{LAB}PackML{state}", "mode": f"{LAB}{mode}Mode", "values": {f"{LAB}{k}": v for k, v in values.items()}}
    states = {f"{B}/A": at("Aborted", Occupancy="0"), f"{B}/B": at("Execute"), f"{B}/C": at("Aborted", "Maintenance"),
              f"{B}/D": at("Aborted", Occupancy="1"), f"{B}/E": at("Stopped", OccupiedBy="urn:task"), f"{B}/F": at("Stopped"),
              f"{B}/G": at("Aborted"), f"{B}/H": at("Aborted"), f"{B}/Filling": at("Aborted")}
    left = recovery.Unresolved(f"{B}/C", [f"{B}/C", f"{B}/G"])
    assert recovery.standing([], states, left, {f"{B}/H"}) == [f"{B}/A", f"{B}/F"]
    assert not recovery.Unresolved(also=[f"{B}/A"])                                   # alone it leaves nothing in question


def test_a_recovery_leaves_alone_what_the_one_before_it_failed_on(aas, line, monkeypatch):  # noqa: F811
    m, backend, o, d = ended_with_a_deviation(aas, recovery.Unresolved(SHUTTLE, [SHUTTLE]))
    asked = []
    monkeypatch.setattr(manager, "standing", lambda envs, states, left, tried: asked.append(tried) or [])
    m.recover(1, d)
    o.deviations.append(another(o, 2, concerns=[f"{B}/PlanarShuttle1"], task=f"{o.id}Recovery01Process/tasks/1"))
    m.recover(1, d)
    assert asked == [set(), {f"{B}/PlanarShuttle1"}]


def test_the_stores_text_is_read_by_its_type():
    assert _typed("false", "boolean") is False and _typed("true", "xs:boolean") is True
    assert _typed("1", "xs:double") == 1.0 and _typed(f"{LAB}X", None) == f"{LAB}X"


def test_the_planner_plans_it_on_what_it_concerns(tmp_path):
    """With pddl-planner beside this repository (and java for its engine), in a process of its own (``Planner._load``)."""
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
    steps, running, kept, beside, alone, one = done.stdout.strip().splitlines()[-6:]
    order = ["MoveToServicePoint", "StoppingInMaintenance", "RemoveUnit", "ToProduction"]
    for found in (steps.split(", "), running.split(", ")):
        assert [s for s in found if s in order] == order and found[::-1].index("Starting") < found[::-1].index("ToProduction")
    assert running.startswith("Stopping, ToMaintenance, ")          # an aborted order's shuttle still in Execute, in Production
    assert "PlanarTable" in kept and "Operator1" in kept and "LoadingModule" not in kept and "PlanarShuttle1" not in kept
    # D87: a shuttle that the deviation does not concern stands Aborted, maybe in the way: the recovery brings it back too
    beside = beside.split(", ")
    assert [s for s in beside if s.startswith("PlanarShuttle1")] == [
        f"PlanarShuttle1: {s}" for s in ("OccupyingInMaintenance", "Clearing", "Resetting", "Starting", "Releasing")
        if f"PlanarShuttle1: {s}" in beside] and "PlanarShuttle1: Starting" in beside
    assert [s.split(": ")[1] for s in beside if s.split(": ")[1] in order] == order and len(beside) == len(alone.split(", ")) + 3
    assert "PlanarShuttle1" not in alone and "RemoveUnit" in alone  # it cannot be brought back: the rest is planned without
    assert "PlanarShuttle1" not in one and "PlanarShuttle3: Starting" in one and "RemoveUnit" in one  # but not without the others


PLAN = """
from aas_model.id_injector import inject_ids
from aas_model.resource_instances import RESOURCE_FACTORIES, aau_filling_line
from aas_model.product_instances import vial_2ml
from modorder import recovery as r
from modorder.order import requested
from modorder.planning import LAB, Planner
from modreg.model import environment
B = "https://smartproductionlab.aau.dk/aas"
made = [f() for n, f in RESOURCE_FACTORIES.items()] + [aau_filling_line(), vial_2ml()]
envs = {}
for a in made:
    inject_ids(a)
    e = environment(a)
    envs[e["assetAdministrationShells"][0]["id"]] = e
envs = list(envs.values())
S, T, O = f"{B}/PlanarShuttle2", f"{B}/PlanarTable", f"{B}/Operator1"
def state(s, m, **more):
    return {"state": LAB + s, "mode": LAB + m, "values": {LAB + k: v for k, v in more.items()}}
states = {S: state("PackMLStopped", "MaintenanceMode", Occupancy="1"), T: state("PackMLExecute", "ProductionMode"),
          O: {"state": None, "mode": None, "values": {LAB + "Available": "true"}}}
unit = {LAB + "HeldBy": S}
order = requested(1, f"{B}/Order0001", {"product": f"{B}/Vial2mL", "quantity": 1})
left = r.unresolved({"concerns": [S, "urn:u"]}, envs, states, unit)
for shuttle in (states[S], state("PackMLExecute", "ProductionMode", Occupancy="1", OccupiedBy="urn:task", Landed="false")):
    states[S] = shuttle
    left.claimed = r.claimed(states, ["urn:task"])
    found = r.plan(Planner(), order, envs, states, unit, left, f"{order.id}Recovery01Process")
    assert not found.reasons, found.reasons
    print(", ".join(s.split(": ")[1] for s in found.steps))
print(" ".join(e["assetAdministrationShells"][0]["id"] for e in r.concerned(envs, left)))
other = f"{B}/PlanarShuttle1"
states[S] = state("PackMLStopped", "MaintenanceMode", Occupancy="1")
left.claimed = []
for stands in (state("PackMLAborted", "ProductionMode", Occupancy="0"), state("PackMLHeld", "ProductionMode", Occupancy="0")):
    states[other] = stands
    left.also = r.standing(envs, states, left)
    assert left.also == [other], left.also
    found = r.plan(Planner(), order, envs, states, unit, left, f"{order.id}Recovery01Process")
    assert not found.reasons, found.reasons
    print(", ".join(found.steps))
states[f"{B}/PlanarShuttle3"] = state("PackMLAborted", "ProductionMode", Occupancy="0")
left.also = r.standing(envs, states, left)
found = r.plan(Planner(), order, envs, states, unit, left, f"{order.id}Recovery01Process")
assert not found.reasons and left.also == [other, f"{B}/PlanarShuttle3"], (found.reasons, left.also)
print(", ".join(found.steps))
"""
