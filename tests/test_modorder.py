"""modorder, the order manager (plan D56): sampling, the order's goal and its judgement, the life of an order, its Process AAS planned from the product's Bill
of Process and the order's nests, the bt-controller adapter, the Order AAS and the HTTP API, against an AAS server and a
controller faked here."""
from __future__ import annotations

import json
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from aas_model.constants import ORDER_ASSET_TYPE
from modorder.aas import order_environment, read_order
from modorder.backends import PROCESS_INFORMATION, PROCESS_STRUCTURE, PROCESS_STRUCTURES, BtController, Checked, StoreUnits
from modorder.manager import Manager
from modorder.order import (ABORTED, CHECKED, CREATED, FINISHED, HELD, INTERRUPTED, REFUSED, RUNNING, SCHEDULED, Goal, OrderError, Sampling,
                            requested)
from modorder.planning import BESIDE, Planned, Planner, on_line
from modorder.service import serve
from modreg.service import b64

PRODUCT = "https://smartproductionlab.aau.dk/aas/Vial2mL"
LINE = "https://smartproductionlab.aau.dk/aas/AAUFillingLine"
PROCESS = "https://smartproductionlab.aau.dk/aas/Vial2mLProcess"


# Sampling (D56 (3)).
def sampled(sampling: Sampling, n: int) -> list[int]:
    return [i for i, s in enumerate(sampling.plan(n)) if s]


def test_sampling_all_every_and_rate():
    assert sampled(Sampling(), 4) == [0, 1, 2, 3]
    assert sampled(Sampling(kind="Every", every=3), 10) == [0, 3, 6, 9]
    assert sampled(Sampling(kind="Every", every=3, offset=2), 10) == [2, 5, 8]
    assert sampled(Sampling(kind="Rate", rate=0.1), 30) == [9, 19, 29]
    assert sampled(Sampling(kind="Rate", rate=1.0), 3) == [0, 1, 2]


def test_random_sampling_is_reproducible_from_its_seed():
    a, b = Sampling(kind="Rate", rate=0.2, method="Random", seed=7), Sampling(kind="Rate", rate=0.2, method="Random", seed=7)
    assert a.plan(500) == b.plan(500)
    assert 60 < sum(a.plan(500)) < 140
    assert a.plan(500) != Sampling(kind="Rate", rate=0.2, method="Random", seed=8).plan(500)


@pytest.mark.parametrize("bad", [{"kind": "Some"}, {"kind": "Every", "every": 0}, {"kind": "Every", "every": 3, "offset": 3},
                                 {"kind": "Rate", "rate": 0}, {"kind": "Rate", "rate": 0.5, "method": "Often"},
                                 {"kind": "Rate", "rate": "lots"}, {"often": 2}])
def test_a_sampling_that_cannot_be_is_refused(bad):
    with pytest.raises(OrderError) as e:
        Sampling.read(bad)
    assert e.value.status == 400


def test_a_request_that_cannot_be_an_order_says_every_reason():
    with pytest.raises(OrderError) as e:
        requested(1, "o", {"quantity": 0, "due": "tomorrow", "colour": "red", "sampling": {"kind": "Some"}})
    reasons = " | ".join(e.value.reasons)
    for part in ("unknown field colour", "product:", "quantity:", "due:", "sampling: kind"):
        assert part in reasons


# A fake AAS server: the product, the nests and Process AASs.
class FakeAas:
    url = "http://aas.test"

    def __init__(self):
        self.shells, self.submodels, self.published = {}, {}, []

    def add(self, aas_id: str, *submodels: dict):
        self.shells[aas_id] = {"id": aas_id, "submodels": [
            {"type": "ModelReference", "keys": [{"type": "Submodel", "value": sm["id"]}]} for sm in submodels]}
        for sm in submodels:
            self.submodels[sm["id"]] = sm

    def get(self, path: str, query=None):
        kind, _, key = path.partition("/")
        found = {"shells": self.shells, "submodels": self.submodels}[kind]
        return next((v for k, v in found.items() if b64(k) == key), None)

    def listing(self, kind: str, query=None):
        return list({"shells": self.shells, "submodels": self.submodels}[kind].values())

    def publish(self, env: dict):
        self.published.append(env)
        for sm in env.get("submodels", []):
            self.submodels[sm["id"]] = sm
        for shell in env.get("assetAdministrationShells", []):
            self.shells[shell["id"]] = shell
        return []


def ref(value: str) -> dict:
    return {"type": "ModelReference", "keys": [{"type": "AssetAdministrationShell", "value": value}]}


def process(aas: FakeAas, process_id: str = PROCESS, status: str = "Draft", revision: str = "0", graph: bool = True,
            product: str = PRODUCT, structures: tuple = ("Main",)):
    info = {"id": f"{process_id}/submodels/ProcessInformation", "idShort": "ProcessInformation",
            "semanticId": {"keys": [{"value": PROCESS_INFORMATION}]}, "submodelElements": [
                {"idShort": "Product", "value": ref(product)}, {"idShort": "Line", "value": ref(LINE)},
                {"idShort": "RecipeRevision", "value": revision}, {"idShort": "Status", "value": status}]}
    structure = {"id": f"{process_id}/submodels/ProcessStructures", "idShort": "ProcessStructures",
                 "semanticId": {"keys": [{"value": PROCESS_STRUCTURES}]},
                 "submodelElements": [{"idShort": name, "semanticId": {"keys": [{"value": PROCESS_STRUCTURE}]}, "value": []}
                                      for name in structures]}
    aas.add(process_id, info, *([structure] if graph else []))
    aas.shells[process_id]["assetInformation"] = {"assetType": "https://smartproductionlab.aau.dk/Process"}


@pytest.fixture
def aas():
    found = FakeAas()
    found.add(PRODUCT)
    process(found)
    return found


def order(**given):
    return requested(1, "https://smartproductionlab.aau.dk/aas/Order0001", {"product": PRODUCT, "quantity": 3, **given})


def test_the_line_is_read_without_the_orders_submodels():
    """What reading the line costs grows with the line, not with the orders ever made: a submodel is asked for by its id,
    once, and none of a Process AAS; one the server no longer has is left out."""
    from modorder.planning import line_environments
    aas = FakeAas()
    aas.add(PRODUCT, {"id": "urn:shared"}, {"id": "urn:of-the-product"})
    aas.add(LINE, {"id": "urn:shared"}, {"id": "urn:gone"})
    process(aas)
    del aas.submodels["urn:gone"]
    asked, get, listing = [], aas.get, aas.listing
    aas.get = lambda path, query=None: asked.append(path) or get(path, query)
    aas.listing = lambda kind, query=None: listing(kind, query) if kind == "shells" else pytest.fail("every submodel is read")
    assert {e["assetAdministrationShells"][0]["id"]: [sm["id"] for sm in e["submodels"]] for e in line_environments(aas)} == {
        PRODUCT: ["urn:shared", "urn:of-the-product"], LINE: ["urn:shared"]}
    assert sorted(asked) == sorted(f"submodels/{b64(k)}" for k in ("urn:shared", "urn:of-the-product", "urn:gone"))


# The order's goal and its judgement (4.16 gap 6).
def test_an_orders_goal_is_every_unit_ended_unless_it_says_otherwise():
    assert order().goal == Goal("AllUnitsEnded", None, None)
    assert order(goal={"target": "GoodUnits", "max_reject_rate": 0.25, "objective": "Tardiness"}).goal == \
        Goal("GoodUnits", 0.25, "Tardiness")
    with pytest.raises(OrderError) as refused:
        order(goal={"target": "Most", "max_reject_rate": 2, "objective": "Cost", "other": 1})
    assert len(refused.value.reasons) == 4


def ended(o, **progress):
    o.state, o.progress = FINISHED, {"admitted": 3, "running": 0, "finished": 3, "failed": 0, **progress}
    return o


def test_an_ended_order_is_judged_against_its_goal():
    o = ended(order(due="2026-12-20T12:00:00"), delivered=2, rejected=1)
    o.judge("2026-12-20T11:00:00+00:00")
    assert (o.outcome, o.late, o.reasons) == ("Fulfilled", False, [])             # rejects count (D51 (6))
    o = ended(order(goal={"max_reject_rate": 0.2}, due="2026-12-20T12:00:00+00:00"), delivered=2, rejected=1)
    o.judge("2026-12-21T00:00:00+00:00")
    assert (o.outcome, o.late) == ("NotFulfilled", True) and "1 of 3 units rejected" in o.reasons[0]
    o = ended(order(goal={"target": "GoodUnits"}), failed=1, finished=2, delivered=1, rejected=1)
    o.judge()
    assert o.outcome == "NotFulfilled" and o.late is None
    assert o.reasons == ["1 unit(s) failed: their trees did not end", "1 of 3 units delivered"]
    o = ended(order(goal={"max_reject_rate": 0.1}))                                # no store: the rate is not judged
    o.judge()
    assert o.outcome == "Fulfilled" and "the reject rate is not judged" in o.warnings[0]


# What an order is planned on: its line (its hierarchy, either side naming the link), no types, every product.
def test_an_order_is_planned_on_its_lines_resources_its_products_and_free_parts():
    B = "https://smartproductionlab.aau.dk"

    def env(name, asset_type, kind="Instance", parts=(), aas_id=None):
        aas_id = aas_id or f"{B}/aas/{name}"
        entities = [{"modelType": "Entity", "idShort": p, "globalAssetId": f"{B}/aas/{p}"} for p in parts]
        hierarchy = {"idShort": "HierarchicalStructures", "submodelElements": [
            {"modelType": "Entity", "idShort": "EntryNode", "globalAssetId": aas_id, "statements": entities}]}
        return {"assetAdministrationShells": [{"id": aas_id, "idShort": name, "assetInformation": {
            "assetKind": kind, "assetType": f"{B}/{asset_type}", "globalAssetId": aas_id}}],
            "submodels": [hierarchy] if parts else []}
    envs = [env("Line", "Resource/System/FillingLine", parts=("Module", "Table")),
            env("Module", "Resource/Module/CappingModule", parts=("Line",)),          # names its line (OneUp)
            env("Table", "Resource/System/PlanarTable", parts=("Shuttle",)),
            env("Shuttle", "Resource/Component/Shuttle"),
            env("OldTable", "Resource/Module", parts=("OldShuttle",)),            # another description, not the line's
            env("OldShuttle", "Resource/Module"),
            env("Nest", "Resource/Nest"),                                         # in no hierarchy
            env("Vial", "Product/VialProduct", kind="Type", parts=("Glass",)),    # what is ordered
            env("Glass", "Product/Part", kind="Type", parts=("Vial",)),
            env("Module", "Resource/Module", kind="Type"),                        # a resource type
            env("ProductType", "Product", kind="Type", aas_id=f"{B}/aas/types/Product")]
    kept = {e["assetAdministrationShells"][0]["idShort"] for e in on_line(envs, f"{B}/aas/Line")}
    assert kept == {"Line", "Module", "Table", "Shuttle", "Nest", "Vial", "Glass"}
    assert len(on_line(envs, f"{B}/aas/Elsewhere")) == len(envs) - 2         # no such line: only the types go


# The bt-controller adapter's check (D56 (1) Checked): a precedence graph of the order's product.
def test_bt_controller_runs_a_process_aas_that_holds_the_products_graph(aas):
    o = order(process=PROCESS)
    assert BtController("http://bt.test", aas).check(o).reasons == []


def test_bt_controller_takes_a_process_aas_with_one_structure(aas):
    process(aas, f"{PROCESS}TwoWays", structures=("OneFiller", "TwoFillers"))
    (said,) = BtController("http://bt.test", aas).check(order(process=f"{PROCESS}TwoWays")).reasons
    assert "holds 2 process structures" in said


def test_what_stops_an_order_on_bt_controller_is_said(aas):
    process(aas, f"{PROCESS}NoGraph", graph=False, product="https://example/Other")
    reasons = " | ".join(BtController("http://bt.test", aas).check(
        order(process=f"{PROCESS}NoGraph", sampling={"kind": "Every", "every": 5})).reasons)
    for part in ("is the process of https://example/Other", "holds no precedence graph", "sampling All only"):
        assert part in reasons
    found = BtController("http://bt.test", aas).check(order(process=PROCESS, goal={"target": "GoodUnits",
                                                                                   "max_reject_rate": 0.1}))
    assert "goal AllUnitsEnded only" in found.reasons[0] and "no state store" in found.warnings[0]
    assert "no Process AAS" in BtController("http://bt.test", aas).check(order(process="https://example/P")).reasons[0]
    # The graph alone is enough: bt-controller compiles each unit's tree from it (plan 4.14 step 7).
    process(aas, f"{PROCESS}GraphOnly")
    assert BtController("http://bt.test", aas).check(order(process=f"{PROCESS}GraphOnly")).reasons == []


# The adapter against a controller faked over HTTP: Start, health, Reset.
class FakeController(BaseHTTPRequestHandler):
    calls: list = []
    state = {"state": "COMPLETE", "batch": {}}

    def _send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):          # noqa: N802
        self._send({**self.state, "status": "ok"})
        if self.state["state"] == "RESETTING":          # a Reset takes a moment, as bt-controller's does
            self.state.update(state="IDLE")

    def do_POST(self):         # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.calls.append((self.path, body))
        if self.path == "/operations/Reset":
            self.state.update(state="RESETTING")
        if self.path == "/operations/Clear":
            self.state.update(state="STOPPED")
        if self.path == "/operations/Start":
            self.state.update(state="EXECUTE", batch={"quantity": body["Quantity"], "admitted": 1, "running": 1,
                                                      "succeeded": 0, "failed": 0})
        self._send({"status": "ok"})

    def log_message(self, *args):
        pass


@pytest.fixture
def controller():
    FakeController.calls, FakeController.state = [], {"state": "COMPLETE", "batch": {}}
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeController)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_a_controller_that_aborted_is_cleared_before_the_next_start(aas, controller):
    FakeController.state = {"state": "ABORTED", "batch": {}}
    BtController(controller, aas).run_task(PROCESS)
    assert [p for p, _ in FakeController.calls] == ["/operations/Clear", "/operations/Reset", "/operations/Start"]


def test_an_order_is_started_on_bt_controller_as_one_batch(aas, controller):
    backend = BtController(controller, aas)
    o = order(instances=2)
    o.process = PROCESS
    backend.submit(o, o.units())
    assert [p for p, _ in FakeController.calls] == ["/operations/Reset", "/operations/Start"]
    assert FakeController.calls[-1][1] == {"Process": PROCESS, "Quantity": 3, "Instances": 2, "TaskKind": "production",
                                           "Batch": o.id}
    assert backend.progress(o)["admitted"] == 1 and not backend.progress(o)["done"]
    FakeController.state.update(state="COMPLETE", batch={"admitted": 3, "running": 0, "succeeded": 2, "failed": 1})
    assert backend.progress(o) | {} == {"state": "COMPLETE", "admitted": 3, "running": 0, "finished": 2, "failed": 1,
                                        "done": True, "aborted": False, "why_closed": None, "quantity": None}
    unlimited = order()                       # instances 0: all at once, the whole quantity to bt-controller
    unlimited.process = PROCESS
    FakeController.state.update(state="IDLE")
    backend.submit(unlimited, unlimited.units())
    assert FakeController.calls[-1][1]["Instances"] == 3
    FakeController.state.update(state="EXECUTE")
    with pytest.raises(RuntimeError, match="not IDLE"):
        backend.submit(o, o.units())


def test_a_task_the_controller_lost_has_failed(aas, controller):
    backend = BtController(controller, aas)
    backend.run_task(PROCESS)
    assert backend.task_state() == "running"
    FakeController.state.update(state="IDLE", batch={})             # started again: it knows of no batch
    assert [backend.task_state() for _ in range(5)] == ["running"] * 4 + ["failed"]


# What each unit became, from the state store (4.16 gap 8): the journal and the state, faked here.
class FakeStore(BaseHTTPRequestHandler):
    asked: list = []
    rows: list = []

    def do_POST(self):         # noqa: N802
        from urllib.parse import parse_qs
        self.asked.append(parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())["query"][0])
        data = json.dumps({"head": {}, "results": {"bindings": [
            {k: {"type": "literal", "value": v} for k, v in row.items()} for row in self.rows]}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def store():
    FakeStore.asked, FakeStore.rows = [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_what_each_unit_became_is_read_from_the_store(aas, controller, store):
    FakeStore.rows = [{"unit": "urn:uuid:a", "task": f"{PROCESS}/tasks/1", "result": "SUCCESS", "delivered": "true"},
                      {"unit": "urn:uuid:b", "result": "SUCCESS", "delivered": "false", "rejected": "true"},
                      {"unit": "urn:uuid:c", "result": "FAILURE"}, {"unit": "urn:uuid:d"}]
    backend = BtController(controller, aas, store=StoreUnits(store))
    o = order(process=PROCESS)
    assert "units" not in backend.progress(o)                          # not scheduled yet: no units are its own
    o.move("Scheduled")
    units = backend.progress(o)["units"]
    assert [(u["unit"][-1], u["status"]) for u in units] == [("a", "Delivered"), ("b", "Rejected"), ("c", "Failed"),
                                                              ("d", "Running")]
    assert units[0]["task"] == f"{PROCESS}/tasks/1"
    query = FakeStore.asked[-1]
    assert f"<{PROCESS}>" in query and f'"{o.history[-1]["at"]}"' in query and "ORDER BY ?admitted" in query
    assert "units_error" in BtController(controller, aas, store=StoreUnits("http://127.0.0.1:9")).progress(o)


# The manager's life of an order, on a backend and a planner faked here.
class FakeBackend:
    name = "fake"

    def __init__(self):
        self.reasons, self.submitted, self.calls, self.task = [], [], [], "running"
        self.raised, self.asked = {}, []
        self.now = {"state": "EXECUTE", "admitted": 0, "running": 0, "finished": 0, "failed": 0, "done": False,
                    "aborted": False}

    def check(self, order):
        return Checked(process=order.process, reasons=list(self.reasons))

    def submit(self, order, units):
        self.submitted.append((order.id_short, units))

    def progress(self, order):
        return dict(self.now)

    def hold(self, order):
        self.calls.append("hold")

    def unhold(self, order):
        self.calls.append("unhold")

    def abort(self, order):
        self.calls.append("abort")

    def at_rest(self):
        return self.now["state"] != "EXECUTE"

    def deviations(self, batches):
        self.asked.append(batches)
        if isinstance(self.raised, Exception):
            raise self.raised
        return {b: [dict(d) for d in self.raised[b]] for b in batches if b in self.raised}

    def run_task(self, process):
        self.calls.append(("task", process))

    def task_state(self):
        return self.task


class FakePlanner:
    name = "fake planner"

    def __init__(self, aas):
        self.aas, self.reasons, self.asked = aas, [], []

    def plan(self, order, envs, process_id):
        self.asked.append((order.id_short, process_id, sorted(e["assetAdministrationShells"][0]["id"] for e in envs)))
        if self.reasons:
            return Planned(reasons=list(self.reasons))
        made = FakeAas()
        process(made, process_id)
        return Planned(process_id, {"assetAdministrationShells": list(made.shells.values()),
                                    "submodels": list(made.submodels.values())}, warnings=["a finding"])


def test_an_order_lives_from_its_request_to_its_end(aas):
    backend = FakeBackend()
    planner = FakePlanner(aas)
    m = Manager(aas, backend, planner)
    o = m.submit({"product": PRODUCT, "quantity": 3, "sampling": {"kind": "Every", "every": 2}})
    assert (o.state, o.id_short, o.process) == (CREATED, "Order0001", None)
    m.check(1)
    made = "https://smartproductionlab.aau.dk/aas/Order0001Process"
    assert (o.state, o.process, o.warnings) == (CHECKED, made, ["a finding"])
    # Planned on the line without the orders and the Process AASs; the Process AAS published beside the order.
    assert planner.asked[0][:2] == ("Order0001", made) and o.id not in planner.asked[0][2] and PROCESS not in planner.asked[0][2]
    assert made in aas.shells
    released = m.release(1)
    assert released.state == RUNNING
    assert [s["state"] for s in released.history] == ["Created", "Planning", "Checked", "Scheduled", "Released", "Running"]
    assert backend.submitted == [("Order0001", [{"index": 0, "line": 0, "sampled": True},
                                                {"index": 1, "line": 0, "sampled": False},
                                                {"index": 2, "line": 0, "sampled": True}])]
    # Its control recipe (4.16 gaps 4 and 9): a task per unit, released; what each became, only the counts tell.
    assert [(t["index"], t["sampled"], t["status"]) for t in o.units()] == [
        (0, True, "Released"), (1, False, "Released"), (2, True, "Released")]
    recipe = next(sm for sm in aas.submodels.values() if sm["id"] == f"{o.id}/submodels/ControlRecipe")
    assert recipe["submodelElements"][0]["value"]["keys"][0]["value"] == made        # the Process AAS it instantiates
    backend.now.update(admitted=2, running=1, finished=1)
    assert m.poll() == [o] and o.progress == {"admitted": 2, "running": 1, "finished": 1, "failed": 0}
    assert m.poll() == []                                # nothing changed, nothing written
    assert m.hold(1).state == HELD and m.unhold(1).state == RUNNING and backend.calls == ["hold", "unhold"]
    # What each unit became, from the store (4.16 gap 8), onto the control recipe; the order judged at its end (gap 6).
    backend.now.update(admitted=3, running=0, finished=3, done=True,
                       units=[{"unit": "urn:uuid:a", "task": "t:a", "status": "Delivered"},
                              {"unit": "urn:uuid:b", "task": "t:b", "status": "Rejected"},
                              {"unit": "urn:uuid:c", "task": "t:c", "status": "Delivered"}])
    m.poll()
    assert o.state == FINISHED and (o.outcome, o.late) == ("Fulfilled", None)
    assert [(t["unit"], t["status"]) for t in o.tasks] == [("urn:uuid:a", "Delivered"), ("urn:uuid:b", "Rejected"),
                                                            ("urn:uuid:c", "Delivered")]
    assert (o.progress["delivered"], o.progress["rejected"]) == (2, 1)
    assert o.history[-1]["note"] == "Fulfilled: 2 delivered, 1 rejected, 0 failed"
    # Kept in its AAS only, and read back from the AAS server as it was.
    again = Manager(aas, backend, planner).get(1)
    assert again == o


def test_a_failed_tasks_deviation_is_kept_with_the_order_until_it_is_closed(aas):
    """D66: read from the store while the order runs and as long as one is open, into its Deviations."""
    backend = FakeBackend()
    m = Manager(aas, backend, FakePlanner(aas))
    o = m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    m.release(1)
    m.poll()
    assert o.deviations == [] and f"{o.id}/submodels/Deviations" not in aas.submodels
    task, shuttle = f"{o.process}/tasks/1", "https://smartproductionlab.aau.dk/aas/PlanarShuttle2"
    raised = {"id": f"{task}/deviation", "state": "Open", "raisedAt": "2026-12-22T12:00:00.500000+00:00", "task": task,
              "unit": "urn:uuid:a", "concerns": [shuttle, "urn:uuid:a"], "node": "05 MoveToPosition", "resource": shuttle,
              "capability": f"{shuttle}/submodels/CapabilityDescription/AuxiliaryCapabilities/MoveToPosition",
              "callStatus": "Failed", "message": "HTTP 424", "invocation": "urn:uuid:b"}
    readiness = {"id": "https://example/t/deviation", "state": "Open", "raisedAt": "2026-12-22T11:00:00+00:00",
                 "task": "https://example/t", "concerns": []}
    backend.now.update(admitted=2, finished=1, failed=1, done=True)
    backend.raised = RuntimeError("the state store is away")
    m.poll()
    assert o.state == FINISHED and o.deviations == []
    backend.raised = {o.id: [raised], f"{o.id}ReadinessProcess": [readiness]}        # answered after the order ended
    assert m.poll() == [o] and o.deviations == [readiness, raised]
    assert m.poll() == []
    assert Manager(aas, backend, FakePlanner(aas)).get(1) == o                       # read back as it was
    backend.raised[o.id][0]["state"] = backend.raised[f"{o.id}ReadinessProcess"][0]["state"] = "Closed"
    assert m.poll() == [o] and o.open_deviations() == []
    asked = len(backend.asked)
    assert m.poll() == [] and len(backend.asked) == asked                            # nothing open, nothing asked


def test_deviations_are_read_from_the_store_by_batch(store):
    lab, d = "https://smartproductionlab.aau.dk/semantics/", "https://example/t/deviation"
    row = {"batch": "https://example/o", "id": d, "task": "https://example/t", "raisedAt": "2026-12-22T12:00:00Z",
           "state": f"{lab}DeviationOpen", "node": "07 Filling"}
    FakeStore.rows = [{**row, "concerns": "urn:a"}, {**row, "concerns": "urn:b"},
                      {**{k: v for k, v in row.items() if k != "node"}, "id": f"{d}2", "state": f"{lab}DeviationClosed"}]
    found = StoreUnits(store).deviations(["https://example/o", "https://example/oReadinessProcess"])
    assert found == {"https://example/o": [
        {"id": d, "task": "https://example/t", "raisedAt": "2026-12-22T12:00:00+00:00", "state": "Open", "node": "07 Filling",
         "concerns": ["urn:a", "urn:b"]},
        {"id": f"{d}2", "task": "https://example/t", "raisedAt": "2026-12-22T12:00:00+00:00", "state": "Closed", "concerns": []}]}
    assert "<https://example/oReadinessProcess>" in FakeStore.asked[-1]
    assert StoreUnits(store).deviations([]) == {} and len(FakeStore.asked) == 1


class ReadyPlanner(FakePlanner):
    """A planner with a store: the readiness task it plans (D64 (4)), or reasons, or none."""
    store = "http://store.invalid"

    def __init__(self, aas, ready=None):
        super().__init__(aas)
        self.ready = ready

    def readiness(self, order, envs, states):
        return self.ready


def _readiness_planned(order_id):
    made = FakeAas()
    process(made, f"{order_id}ReadinessProcess")
    env = {"assetAdministrationShells": list(made.shells.values()), "submodels": list(made.submodels.values())}
    return Planned(f"{order_id}ReadinessProcess", env, task={"assetAdministrationShells": [], "submodels": []})


def test_an_order_whose_line_is_not_up_runs_the_readiness_task_first(aas, monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    backend = FakeBackend()
    order_id = "https://smartproductionlab.aau.dk/aas/Order0001"
    m = Manager(aas, backend, ReadyPlanner(aas, _readiness_planned(order_id)))
    m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    o = m.release(1)
    task = f"{order_id}ReadinessProcess"
    assert o.state == SCHEDULED and backend.calls == [("task", task)] and backend.submitted == []
    assert m.poll() == [] and o.state == SCHEDULED                      # the task still running
    with pytest.raises(OrderError):
        m.release(1)                                                     # one at a time, the task included
    backend.task = "done"
    assert m.poll() == [o] and o.state == RUNNING and backend.submitted[0][0] == "Order0001"
    assert any("are up" in h.get("note", "") for h in o.history)


def test_an_order_aborted_while_its_resources_come_up_is_not_begun_after_that(aas, monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    backend = FakeBackend()
    m = Manager(aas, backend, ReadyPlanner(aas, _readiness_planned("https://smartproductionlab.aau.dk/aas/Order0001")))
    m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    m.release(1)
    o = m.abort(1)
    assert o.state == ABORTED and backend.calls[-1] == "abort"               # the readiness task ends too
    backend.task = "done"
    assert m.poll() == [] and o.state == ABORTED and backend.submitted == []


@pytest.mark.parametrize("ready", [True, False])
def test_an_abort_while_a_release_plans_begins_nothing(aas, monkeypatch, ready):
    import threading

    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    planning, go_on = threading.Event(), threading.Event()

    class Slow(ReadyPlanner):
        def readiness(self, order, envs, states):
            planning.set()
            assert go_on.wait(10)
            return super().readiness(order, envs, states)
    backend = FakeBackend()
    m = Manager(aas, backend, Slow(aas, _readiness_planned("https://smartproductionlab.aau.dk/aas/Order0001") if ready else None))
    m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    refused = []

    def release():
        try:
            m.release(1)
        except OrderError as e:
            refused.append((e.status, str(e)))
    releasing = threading.Thread(target=release)
    releasing.start()
    assert planning.wait(10)
    aborting = threading.Thread(target=m.abort, args=(1,))
    aborting.start()                                                         # it waits for the release to let go
    while not m.called_off:
        pass
    go_on.set()
    releasing.join(10)
    aborting.join(10)
    assert refused and refused[0][0] == 409 and "aborted while" in refused[0][1]
    assert backend.calls == [] and backend.submitted == []                   # no resource was commanded, no unit handed over
    assert m.get(1).state == ABORTED and not m.called_off and not m.preparing


def test_an_order_stopped_early_is_interrupted_and_says_which_units_are_still_to_be_made(aas):
    backend = FakeBackend()
    m = Manager(aas, backend, FakePlanner(aas))
    m.submit({"product": PRODUCT, "quantity": 4})
    m.check(1)
    m.release(1)
    backend.now = {"state": "COMPLETE", "admitted": 3, "running": 0, "finished": 3, "failed": 0, "done": True, "aborted": False}
    o = m.poll()[0]
    assert o.state == INTERRUPTED and "1 unit(s) still to be made" in o.history[-1]["note"]            # D88: it can go on
    assert [t["status"] for t in o.tasks] == ["Finished"] * 3 + ["Scheduled"]
    m.abort(1)
    assert o.state == ABORTED and o.outcome == "NotFulfilled" and o.tasks[-1]["status"] == "Aborted" and backend.calls == []


def test_a_readiness_task_that_fails_leaves_the_order_checked(aas, monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    backend = FakeBackend()
    m = Manager(aas, backend, ReadyPlanner(aas, _readiness_planned("https://smartproductionlab.aau.dk/aas/Order0001")))
    m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    m.release(1)
    backend.task = "failed"
    o = m.poll()[0]
    assert o.state == CHECKED and backend.submitted == [] and o.tasks == [] and "readiness task" in o.reasons[-1]
    m.release(1)
    assert o.reasons == []                                                     # not said of the next try


def test_a_resource_the_line_cannot_start_refuses_the_release(aas, monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    backend = FakeBackend()
    m = Manager(aas, backend, ReadyPlanner(aas, Planned(reasons=["FillingModule is Stopped: start it at the machine"])))
    m.submit({"product": PRODUCT, "quantity": 2})
    m.check(1)
    with pytest.raises(OrderError) as refused:
        m.release(1)
    assert "FillingModule is Stopped" in str(refused.value.reasons) and m.get(1).state == CHECKED
    assert backend.calls == [] and backend.submitted == []


def test_a_process_aas_that_changed_since_the_check_is_not_released(aas):
    backend = FakeBackend()
    backend.check = BtController("http://bt.invalid", aas).check
    m = Manager(aas, backend, None)
    m.submit({"product": PRODUCT, "quantity": 2, "process": PROCESS})
    assert m.check(1).state == CHECKED
    process(aas, structures=("Main", "TwoFillers"))
    with pytest.raises(OrderError) as refused:
        m.release(1)
    assert "holds 2 process structures" in str(refused.value.reasons)
    assert m.get(1).state == CHECKED and backend.submitted == []


def test_the_products_an_order_can_name_are_the_product_type_aass(aas):
    aas.shells["https://example/product"] = {"id": "https://example/product", "idShort": "Vial",
                                             "displayName": [{"language": "en", "text": "Vial 2 mL"}],
                                             "assetInformation": {"assetType": "https://smartproductionlab.aau.dk/Product/LiquidProduct"}}
    aas.shells["https://example/module"] = {"id": "https://example/module", "idShort": "Module",
                                             "assetInformation": {"assetType": "https://smartproductionlab.aau.dk/Module"}}
    found = Manager(aas, FakeBackend(), FakePlanner(aas)).products()
    assert {"id": "https://example/product", "idShort": "Vial", "name": "Vial 2 mL"} in found
    assert all(p["id"] != "https://example/module" for p in found)


def test_an_order_that_names_its_process_aas_is_not_planned(aas):
    planner = FakePlanner(aas)
    m = Manager(aas, FakeBackend(), planner)
    m.submit({"product": PRODUCT, "quantity": 1, "process": PROCESS})
    assert m.check(1).state == CHECKED and m.get(1).process == PROCESS and planner.asked == []


def test_an_aas_server_that_fails_while_an_order_is_checked_refuses_it(aas, monkeypatch):
    planner = FakePlanner(aas)
    m = Manager(aas, FakeBackend(), planner)
    m.submit({"product": PRODUCT, "quantity": 1})

    def fail(*_):
        raise RuntimeError("GET shells: HTTP 500")
    monkeypatch.setattr("modorder.manager.line_environments", fail)
    assert (m.check(1).state, m.get(1).reasons) == (REFUSED, ["GET shells: HTTP 500"])


def test_one_order_runs_at_a_time_and_a_refused_one_never_does(aas):
    backend, planner = FakeBackend(), FakePlanner(aas)
    m = Manager(aas, backend, planner)
    for _ in range(2):
        m.check(m.submit({"product": PRODUCT, "quantity": 1}).number)
    m.release(1)
    with pytest.raises(OrderError, match="Order0001 still runs") as e:
        m.release(2)
    assert e.value.status == 409
    planner.reasons = ["no policy"]
    refused = m.check(m.submit({"product": PRODUCT, "quantity": 1}).number)
    assert (refused.state, refused.reasons) == (REFUSED, ["no policy"])
    planner.reasons, backend.reasons = [], ["cannot"]
    assert m.check(m.submit({"product": PRODUCT, "quantity": 1}).number).reasons == ["cannot"]
    with pytest.raises(OrderError, match="only a Checked order"):
        m.release(3)
    with pytest.raises(OrderError, match="only a Created order"):
        m.check(1)
    aborted = m.abort(1)
    assert aborted.state == ABORTED and backend.calls == ["abort"] and aborted.outcome == "NotFulfilled"
    assert {t["status"] for t in aborted.tasks} == {"Aborted"}
    backend.reasons = []
    assert m.release(2).state == RUNNING


def test_a_backend_that_will_not_start_leaves_the_order_checked(aas):
    backend = FakeBackend()
    backend.submit = lambda order, units: (_ for _ in ()).throw(RuntimeError("bt-controller is EXECUTE, not IDLE"))
    m = Manager(aas, backend, FakePlanner(aas))
    m.check(m.submit({"product": PRODUCT, "quantity": 1}).number)
    with pytest.raises(OrderError) as e:
        m.release(1)
    assert e.value.status == 503 and m.get(1).state == CHECKED


# The Order AAS (D56 (1); 4.16 gap 1).
def _parts(env):
    return env["assetAdministrationShells"][0], env["submodels"]


def test_the_order_aas_is_aas_models_order():
    o = order(due="2026-12-20T12:00:00+00:00", priority=2,
              sampling={"kind": "Rate", "rate": 0.5})
    o.process, o.revision = PROCESS, "2"
    env = order_environment(o)
    subs = {sm["idShort"]: sm for sm in env["submodels"]}
    assert set(subs) == {"OrderInformation", "OrderStatus", "Variables"}   # Variables: where its trace goes
    assert all(sm["id"] == f"{o.id}/submodels/{name}" for name, sm in subs.items())
    shell = env["assetAdministrationShells"][0]
    assert shell["id"] == o.id and len(shell["submodels"]) == 3
    assert shell["assetInformation"]["assetType"] == ORDER_ASSET_TYPE
    info = {e["idShort"]: e for e in subs["OrderInformation"]["submodelElements"]}
    assert info["OrderNumber"]["value"] == "0001" and info["DueDate"]["value"] == "2026-12-20T12:00:00+00:00"
    (line,) = info["OrderLines"]["value"]
    fields = {e["idShort"]: e for e in line["value"]}
    assert fields["ProductType"]["value"]["keys"][0]["value"] == PRODUCT and fields["Quantity"]["value"] == "3"
    assert set(fields) == {"ProductType", "Quantity", "Process", "RecipeRevision", "Sampling"}   # no nests (D57)
    assert fields["Process"]["value"]["keys"][0]["value"] == PROCESS
    sampling = {e["idShort"]: e.get("value") for e in fields["Sampling"]["value"]}
    assert (sampling["Kind"], sampling["Rate"]) == ("Rate", "0.5")
    status = {e["idShort"]: e for e in subs["OrderStatus"]["submodelElements"]}
    assert status["State"]["value"] == "Created"
    o.move("Checked", "a note")
    o.reasons, o.warnings, o.progress = ["r"], ["w"], {"admitted": 1, "running": 1, "finished": 0, "failed": 0}
    assert read_order(*_parts(order_environment(o))) == o
    o.goal = Goal("AllUnitsEnded", 0.2, "Makespan")
    o.progress.update(delivered=1, rejected=0)
    o.outcome, o.late = "Fulfilled", True
    env = order_environment(o)
    assert read_order(env["assetAdministrationShells"][0], env["submodels"]) == o


def test_an_order_aas_not_written_by_the_manager_is_left_alone():
    from aas_model.order_instances import vial_2ml_order
    from modreg import model
    example = model.environment(vial_2ml_order())
    assert read_order(example["assetAdministrationShells"][0], example["submodels"]) is None     # Vial2mLOrder


# The HTTP API.
def call(base: str, method: str, path: str, body=None):
    request = urllib.request.Request(f"{base}{path}", json.dumps(body).encode() if body is not None else None,
                                     method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_the_http_api(aas):
    backend = FakeBackend()
    m = Manager(aas, backend, FakePlanner(aas))
    server = serve(m, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert call(base, "GET", "/health")[1]["backend"] == "fake"
        status, body = call(base, "POST", "/orders", {"product": PRODUCT, "quantity": 4,
                                                      "sampling": {"kind": "Every", "every": 2, "offset": 1}})
        assert (status, body["state"], body["sampled"]) == (202, "Created", 2)
        for _ in range(100):                                     # planned in the background
            if call(base, "GET", "/orders/1")[1]["state"] == "Checked":
                break
            threading.Event().wait(0.05)
        assert call(base, "GET", "/orders/1")[1]["state"] == "Checked"
        assert call(base, "GET", "/orders/1/units")[1][1] == {"index": 1, "line": 0, "sampled": True}
        assert call(base, "POST", "/orders", {"quantity": 0})[0] == 400
        assert call(base, "POST", "/orders/Order0001/release")[1]["state"] == "Running"
        assert call(base, "POST", "/orders/1/release")[0] == 409
        assert call(base, "GET", "/orders/1/units")[1][1]["status"] == "Released"        # its control recipe
        assert call(base, "GET", "/products")[0] == 200
        assert call(base, "GET", "/orders/9")[0] == 404
        assert [o["state"] for o in call(base, "GET", "/orders")[1]] == ["Running"]
    finally:
        server.shutdown()


# The order's Process AAS, planned with pddl-planner on the whole example line (beside aaspire-tools; ENHSP needs java).
def _enhsp() -> bool:
    import shutil
    return (BESIDE / "pddl_planner").is_dir() and shutil.which("java") is not None


@pytest.mark.skipif(not _enhsp(), reason="pddl-planner is not beside aaspire-tools, or no java for ENHSP")
def test_an_orders_process_aas_is_planned_from_the_bill_of_process_and_its_nests():
    from pathlib import Path
    from aas_model.constants import BATCH_ASSET_TYPE, PROCESS_ASSET_TYPE
    from aas_model.id_injector import inject_ids
    from aas_model.resource_instances.nests import NESTS, input_nest, reject_bin
    from aas_model.resource_instances.modules.capping_module import capping_module
    from aas_model.resource_instances.modules.inspection_module import inspection_module
    from aas_model.resource_instances.modules.loading_module import loading_module
    from aas_model.resource_instances.modules.rejecting_module import rejecting_module
    from aas_model.resource_instances.modules.stoppering_module import stoppering_module
    from aas_model.resource_instances.modules.unloading_module import unloading_module
    from aas_model.resource_instances.systems.planar_table import planar_table
    from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
    from modplan.execution import read_graph
    from modreg import model

    examples = Path(__file__).resolve().parents[2] / "aas-model" / "examples" / "aas"
    server = FakeAas()
    for env in [json.loads(p.read_text(encoding="utf-8")) for p in sorted(examples.glob("*.json"))]:
        server.publish(env)               # with the examples' batch and Process AAS, which planning leaves out
    for make in (planar_table, planar_shuttle_1, unloading_module, *NESTS, stoppering_module, capping_module,
                 inspection_module, loading_module, rejecting_module, reject_bin):       # one the inspection fails needs both
        asset = make()
        inject_ids(asset)
        server.publish(model.environment(asset))
    loaded = sys.modules.get("unified_planning")
    if loaded is not None and "third_party" not in loaded.__file__:
        pytest.skip("another test imported the installed unified_planning; the planner needs pddl-planner's (run this file alone)")
    m = Manager(server, BtController("http://bt.test", server), Planner())
    o = m.check(m.submit({"product": PRODUCT, "quantity": 2}).number)      # no nests: the modules' (D57)
    # Who can make it (D76): each step by the one module that offers it, and the shuttle role by every shuttle.
    assert {(v["step"], v["eligible"]) for v in o.eligibility["steps"]} == {(s, True) for s in ("Filling", "Stoppering", "Capping", "Inspection")}
    assert o.eligibility["roles"]["FillingModule"] == ["https://smartproductionlab.aau.dk/aas/FillingModule"]
    # Planned and published, and bt-controller can run it: it compiles each unit's tree from the graph (4.14 step 7).
    assert (o.state, o.reasons) == (CHECKED, [])
    shell = server.shells[o.process]
    held = [server.submodels[r["keys"][0]["value"]] for r in shell["submodels"]]
    graph = read_graph({"assetAdministrationShells": [shell], "submodels": held}).graphs[0]
    # What one unit takes of the modules' materials (D84), read for the roles as they are planned.
    from aas_model import part_instances
    from modorder import stock
    from modorder.planning import line_environments, merged
    from modplan.execution import read
    if hasattr(part_instances, "LOT_FACTORIES"):
        envs = line_environments(server)
        vial = next(e for e in envs if e["assetAdministrationShells"][0]["id"] == PRODUCT)
        needed = stock.needs([graph], read(merged(envs)), envs, o.eligibility["roles"], vial, m.planner._load()[2].requirement)
        assert {(n.role, n.amount, n.unit) for n in needed} == {
            ("LoadingModule", 1.0, "piece"), ("FillingModule", 2.0, "mL"), ("StopperingModule", 1.0, "piece"), ("CappingModule", 1.0, "piece"),
            ("UnloadingModule", 1.0, "place")}                                    # and a place in the nest it goes into (D92)
    refines = {p.rsplit("/", 1)[-1] for p, n in graph.processes.items() if n.refines}
    assert refines == {"Filling", "Stoppering", "Capping", "Inspection"}          # the Bill of Process's steps, kept
    assert len(graph.processes) > 20 and any(e.outcome for e in graph.edges)    # the line's processes, the branches
    # The cheapest plan (D58): one move to each module, none there and back; for each outcome that rejects the unit
    # a move and a Rejecting of its own (D77 (1)).
    moves = sorted(p.rsplit("/", 1)[-1] for p in graph.processes if p.rsplit("/", 1)[-1].startswith("MoveToPosition"))
    assert len(moves) == 6 + 2
    assert [n.join for p, n in graph.processes.items() if p.rsplit("/", 1)[-1].startswith("Rejecting")] == [None, None]
    assert not [s for s in server.shells.values()
                if (s.get("assetInformation") or {}).get("assetType") == BATCH_ASSET_TYPE and s["id"] == o.process]
    assert (shell.get("assetInformation") or {}).get("assetType") == PROCESS_ASSET_TYPE
    # Without the nest the loading module takes the vials from, nothing is planned.
    del server.shells[input_nest().id]
    bare = m.check(m.submit({"product": PRODUCT, "quantity": 1}).number)
    assert bare.state == REFUSED and "nowhere to start" in bare.reasons[0]


def test_the_line_s_durations_are_learned_once_when_an_order_ends(aas):
    """modorder --learn (D65): modlearn runs on a thread of its own when an order ends, once; its failure is not the
    order's."""
    backend, learned = FakeBackend(), threading.Event()
    calls = []

    def learn():
        calls.append(1)
        learned.set()
        raise RuntimeError("no InfluxDB here")

    m = Manager(aas, backend, FakePlanner(aas), learn=learn)
    m.submit({"product": PRODUCT, "quantity": 1})
    m.check(1)
    m.release(1)
    backend.now.update(admitted=1, running=1)
    m.poll()
    assert not calls
    backend.now.update(running=0, finished=1, done=True)
    m.poll()
    assert learned.wait(5) and m.get(1).state == FINISHED
    m.poll()
    assert calls == [1]


def test_one_order_is_planned_at_a_time():
    import threading
    import time

    from modorder import planning
    inside, most = [], []

    @planning.alone
    def plan():
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.01)
        inside.pop()
    threads = [threading.Thread(target=plan) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most == [1] * 4
    assert all(hasattr(f, "__wrapped__") for f in (planning.Planner.plan, planning.plan_task))
