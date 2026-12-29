"""Orders in a queue, and the line made ready for each (plan D85): on aas-model's line, its modules, vial and lots, with an AAS
server, a state store and an executor made here."""
from __future__ import annotations

import copy
import json
import threading
import urllib.error
import urllib.request

import pytest

rdflib = pytest.importorskip("rdflib")

from aas_model import constants, part_instances
from aas_model.id_injector import inject_ids
from aas_model.product_instances.vial_2ml import vial_2ml
from modorder import changeover, stock
from modorder.manager import Manager
from modorder.modules import AMOUNT
from modorder.order import ABORTED, CHANGING, CHECKED, FINISHED, QUEUED, REFUSED, RUNNING, OrderError
from modorder.planning import BESIDE, LAB, Planned, Planner
from modorder.service import serve
from modreg import model
from modreg.service import b64
from test_modorder import FakeAas, FakeBackend
from test_modorder_stock import Store as Facts

if not hasattr(constants, "LINE_CONFIGURATION_TYPE"):
    pytest.skip("this aas-model does not say where a module can stand (before 26 Dec 2026)", allow_module_level=True)
if not (BESIDE / "pddl_planner").is_dir():
    pytest.skip("pddl-planner is not beside aaspire-tools", allow_module_level=True)

AAS = "https://smartproductionlab.aau.dk/aas/"
LINE, VIAL = f"{AAS}AAUFillingLine", f"{AAS}Vial2mL"
FILLING, STOPPERING, CAPPING, INSPECTION, LOADING, UNLOADING = (
    f"{AAS}{m}Module" for m in ("Filling", "Stoppering", "Capping", "Inspection", "Loading", "Unloading"))
PARTS = {LOADING: "Vial19x65", FILLING: "DemoLiquid", STOPPERING: "RubberStopper13", CAPPING: "CrimpCap13"}


class Store(Facts):
    def set_amount(self, resource, prop, amount):
        self.facts[resource, prop] = float(amount)


class Server(FakeAas):
    """The AAS server, with the mappings of the DMP behind it: what a module is loaded with and where it is, into the store."""

    def __init__(self, store):
        super().__init__()
        self.store = store

    def call(self, method, path, body=None):
        _, key, _, at = path.split("/")
        sm = next((s for k, s in self.submodels.items() if b64(k) == key), None)
        parent, names = sm, at.split(".")
        for name in names[:-1]:
            parent = next(e for e in parent.get("submodelElements") or parent["value"] if e["idShort"] == name)
        held = parent.get("submodelElements") or parent["value"]
        held[next(i for i, e in enumerate(held) if e["idShort"] == names[-1])] = copy.deepcopy(body)
        module, values = sm["id"].split("/submodels/")[0], {e["idShort"]: e.get("value") for e in body["value"]}
        for name, prop in {"Material": stock.MATERIAL, "Lot": stock.LOT, "Place": changeover.INSTALLED_AT}.items():
            if name in values:
                self.store.facts.pop((module, prop), None)
                if values[name]:
                    self.store.facts[module, prop] = values[name]
        return 204

    def get(self, path, query=None):
        return copy.deepcopy(super().get(path, query))

    def listing(self, kind, query=None):
        return copy.deepcopy(super().listing(kind, query))


class Executor(FakeBackend):
    """The executor; a changeover's task ends as the test says."""

    def __init__(self):
        super().__init__()
        self.closed = []

    def run_task(self, process, unit=None, frees=None, only_frees=False):
        self.task = "running"
        self.calls.append(("task", process.rsplit("/", 1)[-1], *([frees] if frees else [])))

    def set_deviation(self, deviation, state):
        self.closed.append((deviation, state))

    def ends(self, **counts):
        self.now = {"state": "COMPLETE", "admitted": 0, "running": 0, "finished": 0, "failed": 0, "done": True, "aborted": False, **counts}

    def begins(self):
        self.now = {**self.now, "state": "EXECUTE", "done": False, "aborted": False, "finished": 0, "admitted": 0, "failed": 0}


STEPS = {"LoadingModule": "Loading", "FillingModule": "Filling", "StopperingModule": "Stoppering", "CappingModule": "Capping", "InspectionModule": "Inspection",
         "UnloadingModule": "Unloading"}


def vials_process(process_id: str, modules: list[str]) -> dict:
    """A vial's process as the planner makes it, as far as stock and queue read it: a step per module."""
    from aas_model.process_template import Process as ProcessAas
    from aas_model.submodel_templates.process import process_information as pi, validation as v
    from aas_pydantic import Key, ModelReference
    from modplan.execution.graph import Binding, Graph, Process, Role
    from modplan.execution.write import write_graph
    shell = lambda i: ModelReference(key=(Key(type_="AssetAdministrationShell", value=i),))              # noqa: E731
    made = ProcessAas(id_short=process_id.rsplit("/", 1)[-1], id=process_id, process_information=pi.ProcessInformation(
        id_short="ProcessInformation", Product=pi.Product(value=shell(VIAL)), Line=pi.Line(value=shell(LINE)), Recipe=pi.Recipe(),
        RecipeRevision=pi.RecipeRevision(value="0"), Status=pi.Status(value="Draft")),
        validation=v.Validation(id_short="Validation", Result=v.Result(value=""), CheckedBy=v.CheckedBy(value="")))
    inject_ids(made)
    main = "ProcessStructures/Main"
    return write_graph(Graph(process_id, f"{process_id}/submodels/ProcessStructures", main, {
        f"{main}/Processes/{STEPS[m]}": Process(f"{main}/Processes/{STEPS[m]}", f"{LAB}{STEPS[m]}", Binding(m, (), ()), None)
        for m in modules}, (), roles={m: Role(m, f"{AAS}types/{m}") for m in modules}), model.environment(made))


class LinePlanner(Planner):
    """The real planner for the changeovers; a vial's process is made here, for planning one is tested elsewhere."""

    def __init__(self, real=False):
        super().__init__(store="http://store.invalid", line=LINE)
        self.real, self.vials, self.changeovers = real, [], 0

    def _load(self):
        if self.real:
            return super()._load()
        from test_modorder_stock import pddl_planner
        return None, *pddl_planner()

    def plan(self, order, envs, process_id):
        there = [m for m in STEPS if any(e["assetAdministrationShells"][0]["id"] == AAS + m for e in envs)]
        self.vials.append((order.number, there))
        if missing := {"FillingModule", "StopperingModule", "CappingModule"} - set(there):
            return Planned(reasons=[f"no {m}" for m in sorted(missing)])
        return Planned(process_id, vials_process(process_id, there), eligibility={"steps": [], "roles": {m: [AAS + m] for m in there}})

    def readiness(self, order, envs, states):
        return None

    def changeover(self, order, envs, states, lot_states, now, layout, holds, process_id):
        self.changeovers += 1
        if self.real:
            return super().changeover(order, envs, states, lot_states, now, layout, holds, process_id)
        moved, short = changeover.question(now, layout, holds, changeover.barred_lots(now, holds, envs, lot_states))
        short_ = lambda i: i.rsplit("/", 1)[-1]                                                            # noqa: E731
        return Planned(process_id, {"assetAdministrationShells": []}, {"assetAdministrationShells": []}, steps=[
            *(f"{short_(m)} to {p}" for m, _, p in moved), *(f"{short_(m)}: {amount:g} {short_(material or 'places')}" for m, material, amount, *_ in short)])


@pytest.fixture(scope="module")
def built():
    from aas_model.resource_instances import (aau_filling_line, capping_module, inspection_module, loading_module, operator_1,
                                              planar_shuttle_1, planar_table, stoppering_module, unloading_module)
    from aas_model.resource_instances.modules.filling_module import filling_module
    found = []
    for make in (vial_2ml, filling_module, stoppering_module, capping_module, inspection_module, loading_module, unloading_module, planar_table,
                 planar_shuttle_1, aau_filling_line, operator_1, *part_instances.LOT_FACTORIES.values(), *part_instances.PART_FACTORIES.values()):
        asset = make()
        inject_ids(asset)
        found.append(model.environment(asset))
    _capacity(found, UNLOADING, "1000.0", "NestPlaces")
    _capacity(found, LOADING, "1000.0")          # the numbers here are larger than a nest of 25; the most an order can be has its own test
    return found


def _capacity(envs: list[dict], module: str, most: str, of: str = "MaterialLoad") -> None:
    parameters = next(s for e in envs if e["assetAdministrationShells"][0]["id"] == module for s in e["submodels"] if s["idShort"] == "Parameters")
    load = next(e for e in parameters["submodelElements"] if e["idShort"] == of)
    next(e for e in load["value"] if e["idShort"] == "Capacity")["value"] = most


@pytest.fixture
def store():
    facts = {(UNLOADING, stock.TAKEN): 0.0}
    for module, amount in ((LOADING, 1000.0), (FILLING, 250.0), (STOPPERING, 100.0), (CAPPING, 100.0)):
        lot = f"{AAS}{PARTS[module]}LotA"
        facts |= {(module, stock.MATERIAL): AAS + PARTS[module], (module, stock.LOT): lot, (module, stock.AMOUNT): amount,
                  (lot, stock.LOT_STATUS): stock.LOT_RELEASED}
    return Store(facts)


@pytest.fixture
def server(built, store):
    found = Server(store)
    for env in copy.deepcopy(built):
        found.publish(env)
    return found


@pytest.fixture
def manager(server, store, monkeypatch):
    import modorder.manager as module
    monkeypatch.setattr(module, "StoreUnits", lambda url: store)
    monkeypatch.setattr(module, "blocking", lambda *_: [])
    return Manager(server, Executor(), LinePlanner())


def ordered(m: Manager, quantity: int, **more):
    order = m.check(m.submit({"product": VIAL, "quantity": quantity, **more}).number)
    assert order.state == CHECKED, order.reasons
    return order


def finish(m: Manager, order, store, took: int | None = None):
    """The order's units made, the store's amounts down by what they took."""
    took = order.quantity if took is None else took
    for module, each in ((LOADING, 1.0), (FILLING, 2.0), (STOPPERING, 1.0), (CAPPING, 1.0)):
        store.facts[module, AMOUNT] -= took * each
    store.facts[UNLOADING, stock.TAKEN] += took
    m.backend.ends(admitted=took, finished=took)
    m.poll()
    m.backend.begins()


# ── What the line is, and what an order wants of it ──────────────────────────

def test_the_line_is_as_the_store_says_and_as_its_aass_say_where_it_does_not(built):
    states = {STOPPERING: {"values": {changeover.INSTALLED_AT: f"{LINE}/submodels/Variables#Measurements.Coordinates.Storage",
                                      stock.MATERIAL: AAS + "RubberStopper13", stock.AMOUNT: "40"}}}
    now = changeover.present(built, states, LINE)
    assert now.places == {FILLING: "Place_W3", STOPPERING: "Storage", CAPPING: "Place_N2", INSPECTION: "Place_E2"}
    assert now.holds[STOPPERING] == {"material": None, "lot": None, "amount": 40.0}       # of which lot: not known, so it has to come out
    assert set(changeover.places(built, LINE)) == {"Place_W2", "Place_W3", "Place_N1", "Place_N2", "Place_E2", "Place_E3", "Storage"}


def test_the_products_process_says_what_a_module_uses(built):
    assert {k: stock.material_of(built[0], LAB + k) for k in STEPS.values()} == {
        "Loading": None, "Filling": AAS + "DemoLiquid", "Stoppering": AAS + "RubberStopper13", "Capping": AAS + "CrimpCap13", "Inspection": None, "Unloading": None}
    assert stock.material_of(built[0], None, stock.WORKPIECE) == AAS + "Vial19x65"       # no step brings it: they work on it


def test_a_line_laid_out_otherwise_is_a_copy_without_what_is_in_storage(built):
    before = json.dumps(built)
    laid = changeover.laid_out(built, LINE, {STOPPERING: "Place_E3", INSPECTION: "Storage"})
    ids = [e["assetAdministrationShells"][0]["id"] for e in laid]
    assert INSPECTION not in ids and len(ids) == len(built) - 1 and json.dumps(built) == before
    assert changeover.movable(laid)[STOPPERING].endswith("Coordinates.Place_E3")
    where = changeover.places(built, LINE)["Place_E3"]["pose"]
    base = next(c for c in changeover.at(changeover.submodel(laid[ids.index(STOPPERING)], "Variables"), "Measurements", "Coordinates")["value"]
                if c["idShort"] == "ModuleBase")
    assert {e["idShort"]: e["value"] for e in base["value"] if e["idShort"] in where} == where


def test_what_an_order_leaves_is_what_it_was_given_less_what_it_takes():
    now = changeover.Line({"m": "Place_N1", "n": "Place_N2"}, {"m": {"material": "s", "lot": "s1", "amount": 10.0}, "n": {"material": "c", "lot": "c1", "amount": 90.0}})
    wants = {"m": changeover.Wanted("s", 52, "piece", 50), "n": changeover.Wanted("c", 52, "piece", 50)}
    left = changeover.after(now, {"m": "Place_N2", "n": "Storage"}, wants)
    assert left.places == {"m": "Place_N2", "n": "Storage"}
    assert left.holds == {"m": {"material": "s", "lot": None, "amount": 2}, "n": {"material": "c", "lot": "c1", "amount": 40.0}}
    assert changeover.used(now, wants).holds["m"]["amount"] == 0.0          # nothing was filled in: it runs on what there is


def test_a_nest_is_exchanged_whole_and_a_magazine_topped_up(built):
    states = {UNLOADING: {"values": {stock.TAKEN: "10"}}}
    now = changeover.present(built, states, LINE)
    assert now.holds[UNLOADING] == {"material": None, "lot": None, "amount": 990.0, "places": 1000.0}
    assert changeover.present(built, {}, LINE).holds[UNLOADING]["amount"] == 0.0            # not counted: not taken to be free
    now.holds[UNLOADING] |= {"amount": 15.0, "places": 25.0}
    needed = [stock.Need("Off", UNLOADING, 1.0, 0.0, stock.PLACE, 25.0, nest=True), stock.Need("On", LOADING, 1.0, 0.0, "piece", 25.0, "v", nest=True),
              stock.Need("S", STOPPERING, 1.0, 0.0, "piece", 200.0, "s")]
    now.holds |= {LOADING: {"material": "v", "lot": "v1", "amount": 15.0}, STOPPERING: {"material": "s", "lot": "s1", "amount": 15.0}}
    fits, reasons = changeover.wanted(15, needed)
    assert reasons == [] and changeover.question(now, {}, fits, {}) == ()
    assert {m: h["amount"] for m, h in changeover.after(now, {}, fits).holds.items() if m in fits} == {UNLOADING: 0.0, LOADING: 0.0, STOPPERING: 0.0}
    larger, _ = changeover.wanted(20, needed)
    _, short = asked = changeover.question(now, {}, larger, {})
    assert {m: amount for m, _, amount, *_ in short} == {UNLOADING: 25.0, LOADING: 25.0, STOPPERING: 20.0}
    assert "the nest of UnloadingModule is not known to be empty" in changeover.not_as_wanted(asked)
    assert {m: h["amount"] for m, h in changeover.after(now, {}, larger).holds.items() if m in larger} == {UNLOADING: 5.0, LOADING: 5.0, STOPPERING: 0.0}


# ── The queue ────────────────────────────────────────────────────────────────

def test_queued_orders_run_one_after_the_other_once_a_person_starts_the_queue(manager, store):
    one, two = ordered(manager, 10), ordered(manager, 20)
    for o in (one, two):
        manager.queue(o.number)
    assert [(o.number, o.position, o.state) for o in manager.queued()] == [(1, 1, QUEUED), (2, 2, QUEUED)]
    manager.advance()
    assert one.state == QUEUED                              # nobody has started it
    manager.start_queue()
    manager.advance()
    assert one.state == RUNNING and one.position is None and two.position == 1
    assert one.changeover["result"] == "NotNeeded" and manager.backend.calls == []
    manager.advance()
    assert two.state == QUEUED                              # one at a time
    finish(manager, one, store)
    assert one.state == FINISHED and manager.advance() is two and two.state == RUNNING
    finish(manager, two, store)
    manager.advance()
    assert not manager.queue_body()["running"] and manager.queue_body()["said"] == "every order of the queue has run"


def test_the_queue_is_kept_in_the_orders_and_does_not_run_after_a_restart(manager, server):
    for quantity in (10, 20, 30):
        manager.queue(ordered(manager, quantity).number)
    manager.queue(3, 1)
    manager.unqueue(1)
    again = Manager(server, Executor(), LinePlanner())
    assert [(o.number, o.position) for o in again.queued()] == [(3, 1), (2, 2)]
    assert again.get(1).state == CHECKED and again.get(1).position is None
    assert not again.queue_runs and again.look.is_set()
    with pytest.raises(OrderError) as refused:
        again.release(3)
    assert refused.value.reasons == ["Order0003 is Queued; only a Checked order is released"]


def test_what_the_orders_before_leave_is_what_a_changeover_starts_from(manager, store):
    """100 stoppers: the first 60 vials leave 40, so the second 60 need a refill; nothing was run or moved to know it."""
    for quantity in (60, 60):
        manager.queue(ordered(manager, quantity).number)
    manager.forecast()
    first, second = manager.queue_body()["orders"]
    assert first["changeover"]["result"] == "NotNeeded" and not first["changeover"]["forecast"]
    assert first["end"]["holds"][STOPPERING]["amount"] == 40.0 and first["end"]["holds"][FILLING]["amount"] == 127.0       # each up to 2.05 mL
    assert second["start"] == first["end"]
    assert second["changeover"]["result"] == "Planned" and second["changeover"]["forecast"]
    assert second["changeover"]["steps"] == ["CappingModule: 60 CrimpCap13", "StopperingModule: 60 RubberStopper13"]
    assert second["end"]["holds"][STOPPERING] == {"material": AAS + "RubberStopper13", "lot": None, "amount": 0.0}
    assert {h["module"]: (h["amount"], h["unit"]) for h in second["changeover"]["holds"]} == {
        LOADING: (60.0, "piece"), FILLING: (123.0, "mL"), STOPPERING: (60.0, "piece"), CAPPING: (60.0, "piece"), UNLOADING: (60.0, "place")}
    planned = manager.planner.changeovers
    manager.forecast()
    assert manager.planner.changeovers == planned           # the same question has the same plan


def test_the_empty_vials_are_brought_as_every_other_material(manager, store):
    """What the units are made from is what the loading module is loaded with (D89): the order says how many, its product which."""
    store.facts[LOADING, stock.AMOUNT] = 4.0
    manager.queue(ordered(manager, 10).number)
    manager.forecast()
    first, = manager.queue_body()["orders"]
    assert first["changeover"]["steps"] == ["LoadingModule: 1000 Vial19x65"]       # a full nest: which vial is next is counted from that
    assert first["end"]["holds"][LOADING]["amount"] == 990.0


def test_a_nest_is_put_in_full_and_the_other_emptied_before_the_order_runs(manager, store):
    """What is asked for, what the operator is told and what is looked for afterwards are the whole nest: which place is next is counted
    from it. What the changeover is to leave survives a restart, the nest without a material too."""
    store.facts |= {(LOADING, stock.AMOUNT): 5.0, (UNLOADING, stock.TAKEN): 990.0}
    order = ordered(manager, 20)
    manager.queue(order.number)
    manager.forecast()
    assert sorted(order.changeover["steps"]) == ["LoadingModule: 1000 Vial19x65", "UnloadingModule: 1000 places"]
    holds = {h["module"]: (h["material"], h["amount"]) for h in order.changeover["holds"]}
    assert (holds[LOADING], holds[UNLOADING], holds[STOPPERING][1]) == ((AAS + "Vial19x65", 1000.0), (None, 1000.0), 20.0)
    again = Manager(manager.aas, manager.backend, manager.planner).orders[order.number]
    assert {h["module"]: (h["material"], h["amount"]) for h in again.changeover["holds"]} == holds
    manager.approve_changeover(order.number, order.changeover["plannedAt"])
    manager.start_queue()
    assert manager.advance() is order and order.state == CHANGING
    assert store.facts[LOADING, changeover.AMOUNT_WANTED] == 1000.0
    with pytest.raises(OrderError) as refused:
        manager.load("LoadingModule", AAS + "Vial19x65LotA", 20)
    assert refused.value.reasons == ["LoadingModule counts the places of its nest from a full one: put in a full nest, 1000 pieces"]
    store.facts[LOADING, stock.AMOUNT] = 20.0
    assert len(manager._not_ready(order)) == 2              # 20 would do for the order, and the slots would be wrong
    manager.load("LoadingModule", AAS + "Vial19x65LotA", 1000)
    assert manager._not_ready(order) == ["the nest of UnloadingModule is not known to be empty"]
    manager.empty("UnloadingModule")
    assert manager._not_ready(order) == []
    manager.backend.task = "done"
    manager.poll()
    assert order.state == RUNNING


def test_a_nest_of_a_lot_that_may_not_stay_is_exchanged_for_a_full_one():
    now = changeover.Line({}, {"m": {"material": "v", "lot": "v1", "amount": 15.0}})
    left = changeover.after(now, {}, {"m": changeover.Wanted("v", 10, "piece", 10, 25.0)}, {"m": "v1"})
    assert left.holds["m"] == {"material": "v", "lot": None, "amount": 15.0}


def test_a_units_place_is_free_until_it_is_delivered(manager, store):
    """Behind an order that runs: all its units are in, four are out, so six places are still to be taken."""
    order = ordered(manager, 10)
    manager.release(order.number)
    order.progress = {**order.progress, "admitted": 10, "finished": 4}
    store.facts[UNLOADING, stock.TAKEN] = 4.0
    seen = manager._seen(LINE)
    left = manager._leaves(order, seen, seen[3])
    assert left.holds[UNLOADING]["amount"] == 990.0 and left.holds[STOPPERING]["amount"] == store.facts[STOPPERING, stock.AMOUNT]


def test_an_order_larger_than_the_nest_is_refused_at_once(manager, server):
    _capacity([{"assetAdministrationShells": [{"id": LOADING}], "submodels": [server.submodels[f"{LOADING}/submodels/Parameters"]]}], LOADING, "25.0")
    assert ordered(manager, 25).state == CHECKED
    order = manager.check(manager.submit({"product": VIAL, "quantity": 26}).number)
    assert order.state == REFUSED and order.reasons == [
        "LoadingModule takes 25 pieces of Vial19x65 at most; the order needs 26 pieces: make it as smaller orders"]


def test_a_changeover_is_approved_runs_and_then_the_order_is_released(manager, store):
    one, two = ordered(manager, 60), ordered(manager, 60)
    for o in (one, two):
        manager.queue(o.number)
    manager.forecast()
    with pytest.raises(OrderError):
        manager.approve_changeover(2, "2026-01-01T00:00:00+00:00")                     # not the plan that is there
    manager.approve_changeover(2, two.changeover["plannedAt"])
    manager.start_queue()
    manager.advance()
    finish(manager, one, store)
    assert manager.advance() is two and two.state == CHANGING and two.changeover["result"] == "Running"
    assert manager.backend.calls == [("task", "Order0002Changeover01Process")]
    assert store.facts[STOPPERING, changeover.AMOUNT_WANTED] == 60.0
    manager.poll()
    assert two.state == CHANGING
    # The person's part, as the operator's page enters it.
    lot = AAS + "RubberStopper13LotA"
    assert manager.load("StopperingModule", lot, 150, "Operator1", AAS + "RubberStopper13")["left"] == 150.0
    manager.load("CappingModule", AAS + "CrimpCap13LotA", 140, "Operator1")
    manager.backend.task = "done"
    manager.poll()
    assert two.state == RUNNING and two.changeover["result"] == "Succeeded" and two.changeover["endedAt"]
    kept = Manager(manager.aas, Executor(), LinePlanner()).get(2)
    assert kept.changeover == two.changeover and kept.batches()[-1] == f"{AAS}Order0002Changeover01Process"


def test_what_was_not_approved_is_asked_about(manager, store):
    order = ordered(manager, 120)
    manager.queue(1)
    manager.start_queue()
    assert manager.advance() is None and order.state == QUEUED
    assert manager.queue_body()["waits"] == "the changeover of Order0001 waits to be approved"
    manager.approve_changeover(1, order.changeover["plannedAt"])
    # Meanwhile somebody filled up the caps: less to do than approved, so nothing is asked again.
    manager.load("CappingModule", AAS + "CrimpCap13LotA", 500)
    assert manager.advance() is order and order.state == CHANGING
    assert order.changeover["steps"] == ["StopperingModule: 120 RubberStopper13"]


def test_a_new_step_is_asked_about_again(manager, store):
    order = ordered(manager, 120)
    manager.queue(1)
    manager.start_queue()
    manager.forecast()
    manager.approve_changeover(1, order.changeover["plannedAt"])
    manager.count("FillingModule", 10)                                                 # less in it than was thought
    assert manager.advance() is None and order.changeover["result"] == "Planned" and "approvedAt" not in order.changeover
    assert "FillingModule: 246 DemoLiquid" in order.changeover["steps"]


def test_a_changeover_that_fails_stops_the_queue_and_goes_on_with_what_is_left(manager, store):
    order = ordered(manager, 120)
    manager.queue(1)
    manager.start_queue()
    manager.advance()
    manager.approve_changeover(1, order.changeover["plannedAt"])
    manager.advance()
    manager.load("CappingModule", AAS + "CrimpCap13LotA", 500)                          # one of two steps done
    task = f"{AAS}Order0001Changeover01Process/tasks/a"
    manager.backend.raised = {f"{AAS}Order0001Changeover01Process": [
        {"id": "urn:d", "state": "Open", "raisedAt": "2026-12-26T00:00:00+00:00", "task": task, "concerns": []}]}
    manager.backend.task = "failed"
    manager.poll()
    assert order.state == QUEUED and order.position == 1 and order.changeover["result"] == "Failed" and not manager.queue_runs
    assert manager.queue_said.startswith("Order0001: the changeover did not end as planned")
    manager.start_queue()
    assert manager.advance() is order and order.state == CHANGING            # within what was approved
    assert manager.backend.calls[-1] == ("task", "Order0001Changeover02Process", [task])       # the failed task lets go first
    manager.load("StopperingModule", AAS + "RubberStopper13LotA", 200)
    manager.backend.task = "done"
    manager.poll()
    assert order.state == RUNNING and manager.backend.closed == [("urn:d", "Closed")]


def test_a_changeover_the_store_does_not_show_is_not_taken_for_done(manager):
    order = ordered(manager, 120)
    manager.queue(1)
    manager.start_queue()
    manager.advance()
    manager.approve_changeover(1, order.changeover["plannedAt"])
    manager.advance()
    manager.backend.task = "done"
    for _ in range(5):
        assert order.state == CHANGING
        manager.poll()
    assert order.state == QUEUED and order.changeover["reasons"][0].startswith("CappingModule is not known to hold 120 of CrimpCap13")


def test_the_queue_stops_where_a_person_has_to_look(manager, store):
    one = ordered(manager, 10)
    ordered(manager, 10)
    manager.queue(1), manager.queue(2)
    manager.start_queue()
    manager.advance()
    manager.abort(1)
    manager.backend.ends()
    manager.poll()
    manager.advance()
    assert one.state == ABORTED and manager.get(2).state == QUEUED
    assert manager.queue_said == "Order0001 was aborted: look at the line before the next one"


# ── What goes wrong ──────────────────────────────────────────────────────────

class Failing:
    """The AAS server takes nothing while ``on``."""

    def __init__(self, server):
        self.on, publish = False, server.publish

        def publishes(env):
            if self.on:
                raise RuntimeError("PUT timed out")
            return publish(env)
        server.publish = publishes


def changing(manager, quantity: int = 120):
    """An order whose approved changeover runs."""
    order = ordered(manager, quantity)
    manager.queue(order.number)
    manager.start_queue()
    manager.advance()
    manager.approve_changeover(order.number, order.changeover["plannedAt"])
    assert manager.advance() is order and order.state == CHANGING
    return order


def refilled(manager):
    manager.load("StopperingModule", AAS + "RubberStopper13LotA", 200)
    manager.load("CappingModule", AAS + "CrimpCap13LotA", 200)
    manager.backend.task = "done"


def test_an_order_begun_is_not_begun_again_because_it_could_not_be_written_down(manager, server):
    order = ordered(manager, 10)
    manager.queue(1)
    manager.start_queue()
    fails, submit = Failing(server), manager.backend.submit
    manager.backend.submit = lambda *a: (submit(*a), setattr(fails, "on", True))
    assert manager.advance() is order and order.state == RUNNING and manager.queue_runs
    assert Manager(server, Executor(), LinePlanner()).get(1).state == "Released"           # what the server still says: handed over
    fails.on = False
    manager.poll()
    assert Manager(server, Executor(), LinePlanner()).get(1).state == RUNNING and len(manager.backend.submitted) == 1


def test_a_changeover_that_failed_does_not_begin_again_by_itself(manager, server):
    order, fails = changing(manager), Failing(server)
    manager.backend.task, fails.on = "failed", True
    manager.poll()
    assert order.state == QUEUED and not manager.queue_runs and manager.advance() is None
    fails.on = False
    manager.poll()
    assert Manager(server, Executor(), LinePlanner()).get(1).changeover["result"] == "Failed"


def test_an_order_released_by_a_person_or_before_a_restart_is_looked_at_as_well(manager, server, store):
    one, two = ordered(manager, 10), ordered(manager, 10)
    manager.release(1)
    manager.queue(2)
    again = Manager(server, Executor(), LinePlanner())
    for m in (manager, again):
        m.start_queue()
        m.advance()
        m.backend.ends(admitted=10, finished=7, failed=3)
        m.poll()
        m.backend.begins()
        assert m.advance() is None and m.get(2).state == QUEUED and not m.queue_runs
        assert m.queue_said == "Order0001 did not fulfil its goal: look at the line before the next one"


def test_after_a_restart_an_order_begins_only_once_a_person_starts_the_queue(manager, server):
    changing(manager)
    again = Manager(server, Executor(), LinePlanner())
    refilled(again)
    again.poll()
    assert again.get(1).state == QUEUED and "start the queue" in again.queue_said
    again.start_queue()
    assert again.advance() is again.get(1) and again.get(1).state == RUNNING


def test_an_order_taken_out_of_the_queue_is_planned_for_the_line_as_it_is(manager):
    made = manager.configure({"name": "Without inspection", "modules": {FILLING: "W3", STOPPERING: "N2", CAPPING: "E3"}})
    ordered(manager, 10, configuration=made["id"])
    two = ordered(manager, 10)
    manager.queue(1), manager.queue(2)
    manager.forecast()
    assert "InspectionModule" not in two.eligibility["roles"]
    manager.unqueue(2)
    assert manager.release(2).state == RUNNING and "InspectionModule" in two.eligibility["roles"]


def test_a_changeover_ends_also_where_its_configuration_is_gone(manager, server):
    made = manager.configure({"name": "Without inspection", "modules": {FILLING: "W3", STOPPERING: "N2", CAPPING: "E3"}})
    order = ordered(manager, 10, configuration=made["id"])
    manager.queue(1)
    manager.start_queue()
    manager.advance()
    manager.approve_changeover(1, order.changeover["plannedAt"])
    manager.advance()
    del server.shells[made["id"]]
    manager.backend.task = "done"
    for _ in range(5):
        manager.poll()
    assert order.state == QUEUED and "has no line configuration" in manager.queue_said


def test_an_order_whose_resources_are_brought_up_counts_for_those_behind(manager):
    ordered(manager, 60)
    two = ordered(manager, 60)
    manager.queue(1), manager.queue(2)
    manager._prepare = lambda order: "readiness"
    manager.start_queue()
    manager.advance()
    manager.forecast()
    assert manager.get(1).state == "Scheduled" and two.changeover["result"] == "Planned"


def test_who_did_an_aborted_changeover_is_let_go_by_the_next_orders(manager):
    one = changing(manager)
    task = f"{AAS}Order0001Changeover01Process/tasks/a"
    manager.backend.raised = {f"{AAS}Order0001Changeover01Process": [
        {"id": "urn:d", "state": "Open", "raisedAt": "2026-12-26T00:00:00+00:00", "task": task, "concerns": []}]}
    manager.abort(1)
    manager.backend.ends()
    manager.poll()
    two = ordered(manager, 120)
    manager.advance()
    assert one.state == ABORTED and not manager.queue_runs
    manager.queue(2)
    manager.start_queue()
    manager.advance()
    manager.approve_changeover(2, two.changeover["plannedAt"])
    manager.advance()
    assert manager.backend.calls[-1] == ("task", "Order0002Changeover01Process", [task])


def test_no_plan_is_not_the_last_word(manager, server):
    order, real = ordered(manager, 120), manager.planner.changeover
    manager.planner.changeover = lambda *a, **k: Planned(reasons=["the planner did not answer"])
    manager.queue(1)
    manager.start_queue()
    manager.advance()
    assert order.changeover["result"] == "Impossible" and not manager.queue_runs
    manager.planner.changeover = real
    manager.start_queue()
    manager.advance()
    assert order.changeover["result"] == "Planned"
    fails = Failing(server)
    fails.on = True
    with pytest.raises(OrderError):
        manager.approve_changeover(1, order.changeover["plannedAt"])
    assert order.changeover["result"] == "Planned" and "approvedAt" not in order.changeover       # nobody was told it is approved


def test_a_module_that_still_serves_a_task_is_not_worked_on(manager, store):
    order = ordered(manager, 120)
    manager.queue(1)
    store.facts[STOPPERING, changeover.OCCUPIED_BY] = "urn:uuid:1"
    manager.start_queue()
    manager.advance()
    assert not manager.queue_runs and "StopperingModule still serves urn:uuid:1" in manager.queue_said
    del store.facts[STOPPERING, changeover.OCCUPIED_BY]
    manager.start_queue()
    manager.advance()
    assert order.changeover["result"] == "Planned"


def test_nothing_is_set_up_while_a_module_is_nobody_knows_where(manager, server, store):
    made = manager.configure({"name": "Without inspection", "modules": {FILLING: "W3", STOPPERING: "N2", CAPPING: "E3"}})
    order = ordered(manager, 10, configuration=made["id"])
    changeover._set(changeover.at(server.submodels[f"{STOPPERING}/submodels/Parameters"], "Installation"), "Place", "")
    store.facts.pop((STOPPERING, changeover.INSTALLED_AT), None)
    with pytest.raises(OrderError) as refused:
        manager.release(1)
    assert refused.value.reasons == ["nobody has said where StopperingModule is: enter its place, or the storage, on the operator's page"]
    manager.queue(1)
    manager.start_queue()
    manager.advance()
    assert order.state == QUEUED and "nobody has said where StopperingModule is" in manager.queue_said


# ── The configurations ───────────────────────────────────────────────────────

def test_an_order_is_planned_on_the_configuration_it_asks_for(manager):
    made = manager.configure({"name": "Without inspection", "modules": {FILLING: "W3", "StopperingModule": "N2", CAPPING: "Place_E3"}})
    assert made["id"] == f"{AAS}LineConfiguration01" and made["modules"] == {FILLING: "Place_W3", STOPPERING: "Place_N2", CAPPING: "Place_E3"}
    assert manager.configurations() == [made]
    ordered(manager, 10, configuration=made["id"]), ordered(manager, 10)
    assert manager.planner.vials == [(1, ["LoadingModule", "FillingModule", "StopperingModule", "CappingModule", "UnloadingModule"]), (2, list(STEPS))]
    with pytest.raises(OrderError) as refused:
        manager.release(1)
    assert refused.value.reasons == ["the line is not set up as Without inspection: queue the order, and the changeover is planned"]
    assert manager.release(2).state == RUNNING              # it asks for none: the line as it stands
    refused = manager.check(manager.submit({"product": VIAL, "quantity": 1, "configuration": f"{AAS}LineConfiguration09"}).number)
    assert refused.reasons == [f"the AAS server has no line configuration {AAS}LineConfiguration09"]


def test_the_configuration_goes_on_to_the_orders_behind(manager, store):
    made = manager.configure({"name": "Without inspection", "modules": {FILLING: "W3", STOPPERING: "N2", CAPPING: "E3"}})
    one, two, three = ordered(manager, 10), ordered(manager, 10, configuration=made["id"]), ordered(manager, 10)
    for o in (one, two, three):
        manager.queue(o.number)
    manager.forecast()
    assert two.changeover["configuration"] == made["id"] and two.changeover["steps"] == [
        "CappingModule to Place_E3", "InspectionModule to Storage", "StopperingModule to Place_N2"]
    # The third is made on it as well, so its own process is planned again, without the inspection.
    assert three.changeover["result"] == "NotNeeded" and three.changeover["configuration"] == made["id"]
    assert manager.planner.vials[-1] == (3, ["LoadingModule", "FillingModule", "StopperingModule", "CappingModule", "UnloadingModule"])
    manager.approve_changeover(2, two.changeover["plannedAt"])
    manager.start_queue()
    manager.advance()
    finish(manager, one, store)
    assert manager.advance() is two
    for module, place in (("InspectionModule", "Storage"), ("CappingModule", "Place_E3"), ("StopperingModule", "Place_N2")):
        manager.place(module, place, "Operator1")
    manager.backend.task = "done"
    manager.poll()
    assert two.state == RUNNING
    finish(manager, two, store)
    assert manager.advance() is three and three.state == RUNNING
    with pytest.raises(OrderError) as busy:
        manager.place("CappingModule", "Place_W2")
    assert "between orders" in busy.value.reasons[0]


def test_a_module_in_storage_makes_no_order(manager):
    order = ordered(manager, 10)
    manager.place("CappingModule", "Storage")
    with pytest.raises(OrderError) as refused:
        manager.release(1)
    assert refused.value.reasons == ["CappingModule is in storage: queue the order, and the changeover is planned"]
    assert order.state == CHECKED
    assert manager.check(manager.submit({"product": VIAL, "quantity": 1}).number).reasons == ["no CappingModule"]


@pytest.mark.parametrize("request_, why", [
    ({"name": "x", "modules": {STOPPERING: "N1", CAPPING: "N1"}}, "x has more than one module at N1"),
    ({"name": "x", "modules": {STOPPERING: "N9"}}, "x has StopperingModule at N9, which is no place of the line"),
    ({"name": "x", "modules": {f"{AAS}LoadingModule": "N1"}}, "x has LoadingModule, which is no module of the line that can be moved"),
    ({"name": "", "modules": {STOPPERING: "N1"}}, "name, and modules: a place for each module on the line")])
def test_a_configuration_the_line_cannot_have_is_not_kept(manager, request_, why):
    with pytest.raises(OrderError) as refused:
        manager.configure(request_)
    assert refused.value.reasons == [why] and manager.configurations() == []


# ── What a person enters ─────────────────────────────────────────────────────

def test_the_modules_say_where_they_are_and_what_is_left(manager, store):
    found = manager.modules()
    by_name = {m["idShort"]: m for m in found["modules"]}
    assert set(by_name) == set(STEPS) and by_name["InspectionModule"]["place"] == "Place_E2" and "left" not in by_name["InspectionModule"]
    stoppering = by_name["StopperingModule"]
    assert (stoppering["material"], stoppering["left"], stoppering["unit"], stoppering["place"]) == (AAS + "RubberStopper13", 100.0, "piece", "Place_N1")
    assert [(x["idShort"], x["unfit"]) for x in found["lots"]] == [(f"{p}LotA", None) for p in ("CrimpCap13", "DemoLiquid", "RubberStopper13", "Vial19x65")]
    store.facts[AAS + "CrimpCap13LotA", stock.LOT_STATUS] = f"{LAB}LotRejected"
    assert manager.modules()["lots"][0]["unfit"] == "CrimpCap13LotA, which is rejected"


def test_a_lot_that_may_not_be_used_is_not_taken(manager, store, server):
    before = store.facts[STOPPERING, stock.AMOUNT]
    for lot, more, why in (
            (AAS + "RubberStopper13LotZ", {}, "the AAS server has no lot"),
            (AAS + "CrimpCap13LotA", {"material": AAS + "RubberStopper13"}, "which is no lot of RubberStopper13"),
            (AAS + "CrimpCap13LotA", {}, "still holds 100 pieces of RubberStopper13LotA: one lot at a time, empty it first")):
        with pytest.raises(OrderError) as refused:
            manager.load("StopperingModule", lot, 50, **more)
        assert why in refused.value.reasons[0]
    with pytest.raises(OrderError):
        manager.load("StopperingModule", AAS + "RubberStopper13LotA", "many")
    store.facts[AAS + "RubberStopper13LotA", stock.LOT_STATUS] = f"{LAB}LotQuarantined"
    with pytest.raises(OrderError) as refused:
        manager.load("StopperingModule", AAS + "RubberStopper13LotA", 50)
    assert refused.value.reasons == ["not to be used: RubberStopper13LotA, which is quarantined"]
    assert store.facts[STOPPERING, stock.AMOUNT] == before


def test_a_module_is_emptied_loaded_and_counted(manager, store, server):
    assert manager.empty("StopperingModule", "Operator1")["left"] == 0.0
    assert (STOPPERING, stock.LOT) not in store.facts and store.facts[STOPPERING, stock.AMOUNT] == 0.0
    with pytest.raises(OrderError):
        manager.count("StopperingModule", 5)                # of what?
    manager.load("StopperingModule", "RubberStopper13LotA", 80, "Operator1")
    load = {e["idShort"]: e.get("value") for e in changeover.at(server.submodels[f"{STOPPERING}/submodels/Parameters"], "MaterialLoad")["value"]}
    assert (load["Lot"], load["Amount"], load["LoadedBy"]) == (AAS + "RubberStopper13LotA", "80.0", "Operator1") and load["LoadedAt"]
    assert manager.count("StopperingModule", 77)["left"] == 77.0 == store.facts[STOPPERING, stock.AMOUNT]


def test_the_nest_of_what_is_made_is_counted_and_emptied(manager, store):
    listed = lambda: next(m for m in manager.modules()["modules"] if m["id"] == UNLOADING)            # noqa: E731
    assert (listed()["places"], listed()["taken"]) == (1000.0, 0.0)
    del store.facts[UNLOADING, stock.TAKEN]
    assert listed()["taken"] is None                        # nobody has looked
    assert manager.count("UnloadingModule", 7) == {"module": UNLOADING, "places": 1000.0, "taken": 7.0}
    assert listed()["taken"] == 7.0 == store.facts[UNLOADING, stock.TAKEN]
    for wrong in (1001, 2.5):
        with pytest.raises(OrderError) as refused:
            manager.count("UnloadingModule", wrong)
        assert refused.value.reasons == ["the nest of UnloadingModule has 1000 places"]
    assert manager.empty("UnloadingModule", "Operator1")["taken"] == 0.0 == store.facts[UNLOADING, stock.TAKEN]


def test_one_lot_at_a_time_and_none_nobody_knows(manager, store):
    lot = AAS + "RubberStopper13LotA"
    del store.facts[STOPPERING, stock.LOT]
    with pytest.raises(OrderError) as refused:
        manager.load("StopperingModule", lot, 150)
    assert refused.value.reasons == ["StopperingModule still holds 100 pieces of a lot nobody knows: one lot at a time, empty it first"]
    assert manager.load("StopperingModule", lot, 150, emptied=True)["left"] == 150.0 and store.facts[STOPPERING, stock.LOT] == lot


def test_a_module_is_not_put_where_another_stands(manager):
    with pytest.raises(OrderError) as refused:
        manager.place("StopperingModule", "Place_N2")
    assert refused.value.reasons == ["CappingModule is at N2: take it off first"]
    manager.place("CappingModule", "Storage")
    assert manager.place("StopperingModule", "Place_N2", "Operator1") == {"module": STOPPERING, "place": "Place_N2"}
    assert manager.place("StopperingModule", "N2") == {"module": STOPPERING, "place": "Place_N2"}         # as people say it
    with pytest.raises(OrderError):
        manager.place("LoadingModule", "Place_N1")


# ── The whole of it, planned ─────────────────────────────────────────────────

def test_a_changeover_is_planned_with_what_does_not_wait_side_by_side(built, store):
    """Two modules change places, one leaves, one is refilled: planned by pddl-planner. What a person can do in any order is not in one."""
    from modplan.execution import read_graph
    from modorder.order import requested
    now = changeover.present(built, {}, LINE)
    now.holds = {m: {"material": AAS + p, "lot": f"{AAS}{p}LotA", "amount": a} for (m, p), a in zip(PARTS.items(), (1000.0, 200.0, 10.0, 100.0))}
    lots = {f"{AAS}{p}LotA": {"values": {stock.LOT_STATUS: stock.LOT_RELEASED}} for p in PARTS.values()}
    wants = {STOPPERING: changeover.Wanted(AAS + "RubberStopper13", 52, "piece", 50), CAPPING: changeover.Wanted(AAS + "CrimpCap13", 52, "piece", 50)}
    layout = {FILLING: "Place_W3", STOPPERING: "Place_N2", CAPPING: "Place_N1", INSPECTION: "Storage"}
    try:
        found = Planner().changeover(requested(1, f"{AAS}Order0001", {"product": VIAL, "quantity": 50}), copy.deepcopy(built), {}, lots, now, layout,
                                     wants, f"{AAS}Order0001Changeover01Process")
    except RuntimeError as e:
        pytest.skip(str(e))
    if any("unified_planning is already imported" in r for r in found.reasons):
        pytest.skip(found.reasons[0])
    assert found.reasons == []
    assert sorted(found.steps) == [
        "Load StopperingModule with RubberStopper13: at least 52 pieces in it", "Put CappingModule at N1 and start it", "Put StopperingModule at N2 and start it",
        "Stop CappingModule and take it from N2 to the storage", "Stop InspectionModule and take it from E2 to the storage",
        "Stop StopperingModule and take it from N1 to the storage"]
    graph, = read_graph(found.environment).graphs
    last = lambda path: path.rsplit("/", 1)[-1]                                                       # noqa: E731
    waits = {last(p): {last(e.first) for e in graph.edges if e.second == p} for p in graph.processes}
    alone = [n for n, before in waits.items() if before == {"Occupying_Operator1"}]
    assert sum(n.startswith("DismountModule") for n in alone) == 3 and sum(n.startswith("Replenish") for n in alone) == 1


def test_what_is_of_a_lot_nobody_knows_is_taken_out_first(built):
    from modorder.order import requested
    now = changeover.present(built, {STOPPERING: {"values": {stock.MATERIAL: AAS + "RubberStopper13", stock.AMOUNT: "40"}}}, LINE)
    try:
        found = Planner().changeover(requested(1, f"{AAS}Order0001", {"product": VIAL, "quantity": 50}), copy.deepcopy(built), {}, {}, now, dict(now.places),
                                     {STOPPERING: changeover.Wanted(AAS + "RubberStopper13", 52, "piece", 50)}, f"{AAS}Order0001Changeover01Process")
    except RuntimeError as e:
        pytest.skip(str(e))
    if any("unified_planning is already imported" in r for r in found.reasons):
        pytest.skip(found.reasons[0])
    assert (found.reasons, found.steps) == ([], ["Take what is left of it out of StopperingModule",
                                                 "Load StopperingModule with RubberStopper13: at least 52 pieces in it"])


def test_a_full_nest_is_emptied_before_the_order(built):
    from modorder.order import requested
    now = changeover.present(built, {UNLOADING: {"values": {stock.TAKEN: "10"}}}, LINE)
    now.holds[LOADING] = {"material": AAS + "Vial19x65", "lot": f"{AAS}Vial19x65LotA", "amount": 5.0}
    lots = {f"{AAS}Vial19x65LotA": {"values": {stock.LOT_STATUS: stock.LOT_RELEASED}}}
    wants = {UNLOADING: changeover.Wanted(None, 20, stock.PLACE, 20, 25.0), LOADING: changeover.Wanted(AAS + "Vial19x65", 20, "piece", 20, 25.0)}
    try:
        found = Planner().changeover(requested(1, f"{AAS}Order0001", {"product": VIAL, "quantity": 20}), copy.deepcopy(built), {}, lots, now, dict(now.places),
                                     wants, f"{AAS}Order0001Changeover01Process")
    except RuntimeError as e:
        pytest.skip(str(e))
    if any("unified_planning is already imported" in r for r in found.reasons):
        pytest.skip(found.reasons[0])
    assert (found.reasons, sorted(found.steps)) == ([], ["Empty the nest of UnloadingModule, or put an empty one in",
                                                         "Load LoadingModule with Vial19x65: a full nest, 25 pieces"])


# ── The HTTP API ─────────────────────────────────────────────────────────────

def test_the_http_api_of_the_queue(manager):
    server = serve(manager, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(method, path, body=None):
        request = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        order = ordered(manager, 120)
        assert call("POST", "/orders/1/queue", {"position": 0})[0] == 400 == call("POST", "/orders/1/queue", [1])[0]
        assert call("POST", "/orders/1/queue", {})[1]["state"] == QUEUED
        manager.forecast()
        assert call("GET", "/queue")[1]["orders"][0]["changeover"]["result"] == "Planned"
        assert call("POST", "/orders/1/changeover/approve", {"plannedAt": order.changeover["plannedAt"]})[1]["changeover"]["result"] == "Approved"
        assert call("POST", "/queue/start", {})[1]["running"] is True and call("POST", "/queue/stop", {})[1]["running"] is False
        assert call("GET", "/modules")[1]["line"] == LINE
        assert call("POST", "/modules/StopperingModule/count", {"amount": 90})[1]["left"] == 90.0
        assert call("POST", "/modules/StopperingModule/load", {"lot": "RubberStopper13LotA", "amount": 200, "by": "Operator1"})[0] == 200
        assert call("POST", "/modules/Nothing/empty", {}) == (404, {"error": "the line has no module Nothing", "reasons": ["the line has no module Nothing"]})
        assert call("POST", "/configurations", {"name": "As it is", "modules": {"FillingModule": "W3"}})[0] == 201
        assert [f["name"] for f in call("GET", "/configurations")[1]] == ["As it is"]
        assert call("POST", "/orders/1/unqueue")[1]["state"] == CHECKED and call("GET", "/queue")[1]["orders"] == []
        assert call("POST", "/modules/StopperingModule/paint", {})[0] == 405 and call("GET", "/queue/other")[0] == 404
    finally:
        server.shutdown()
