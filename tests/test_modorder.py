"""modorder, the order manager (plan D56): sampling, the life of an order, the bt-controller adapter, the Order AAS
and the HTTP API, against an AAS server and a controller faked here."""
from __future__ import annotations

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from modorder.aas import order_environment
from modorder.backends import PROCESS_INFORMATION, BtController, Checked
from modorder.manager import Manager
from modorder.order import CHECKED, FINISHED, HELD, REFUSED, RUNNING, OrderError, Sampling, requested
from modorder.service import serve
from modreg.service import b64

PRODUCT = "https://smartproductionlab.aau.dk/aas/Vial2mLAAS"
LINE = "https://smartproductionlab.aau.dk/aas/aauFillingLineAAS"
PROCESS = "https://smartproductionlab.aau.dk/aas/Vial2mLProcessAAS"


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
        return []


def ref(value: str) -> dict:
    return {"type": "ModelReference", "keys": [{"type": "AssetAdministrationShell", "value": value}]}


def process(aas: FakeAas, process_id: str = PROCESS, status: str = "Approved", revision: str = "2", tree: bool = True,
            product: str = PRODUCT):
    info = {"id": f"{process_id}/submodels/ProcessInformation", "idShort": "ProcessInformation",
            "semanticId": {"keys": [{"value": PROCESS_INFORMATION}]}, "submodelElements": [
                {"idShort": "Product", "value": ref(product)}, {"idShort": "Line", "value": ref(LINE)},
                {"idShort": "RecipeRevision", "value": revision}, {"idShort": "Status", "value": status}]}
    policy = {"id": f"{process_id}/submodels/Policy", "idShort": "Policy",
              "submodelElements": [{"idShort": "BehaviourTree"}] if tree else []}
    aas.add(process_id, info, policy)


@pytest.fixture
def aas():
    found = FakeAas()
    found.add(PRODUCT)
    process(found)
    return found


def order(**given):
    return requested(1, "https://smartproductionlab.aau.dk/aas/Order0001", {"product": PRODUCT, "quantity": 3, **given})


# The bt-controller adapter's check (D56 (1) Checked).
def test_the_approved_process_of_the_product_is_found_and_pinned(aas):
    process(aas, f"{PROCESS}Old", revision="1")
    found = BtController("http://bt.test", aas).check(order())
    assert (found.process, found.revision, found.reasons) == (PROCESS, "2", [])
    assert "several Process AASs fit" in found.warnings[0]


def test_a_draft_process_runs_only_where_drafts_are_allowed(aas):
    aas.shells.clear(), aas.submodels.clear()
    aas.add(PRODUCT)
    process(aas, status="Draft")
    assert "no approved Process AAS" in BtController("http://bt.test", aas).check(order()).reasons[0]
    allowed = BtController("http://bt.test", aas, allow_draft=True).check(order())
    assert allowed.process == PROCESS and not allowed.reasons and "Draft" in allowed.warnings[0]


def test_what_stops_an_order_is_said(aas):
    process(aas, f"{PROCESS}NoTree", tree=False, product="https://example/Other")
    found = BtController("http://bt.test", aas).check(order(process=f"{PROCESS}NoTree", source="https://example/Nest",
                                                            sampling={"kind": "Every", "every": 5}))
    reasons = " | ".join(found.reasons)
    for part in ("source: the AAS server has no AAS", "sampling All only", "is the process of https://example/Other",
                 "has no behaviour tree"):
        assert part in reasons
    assert "no product AAS" in BtController("http://bt.test", aas).check(order(product="https://example/P")).reasons[0]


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

    def do_POST(self):         # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.calls.append((self.path, body))
        if self.path == "/operations/Reset":
            self.state.update(state="IDLE")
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
                                        "done": True, "aborted": False}
    FakeController.state.update(state="EXECUTE")
    with pytest.raises(RuntimeError, match="not IDLE"):
        backend.submit(o, o.units())


# The manager's life of an order, on a backend faked here.
class FakeBackend:
    name = "fake"

    def __init__(self):
        self.found, self.submitted, self.calls = Checked(process=PROCESS, revision="2"), [], []
        self.now = {"state": "EXECUTE", "admitted": 0, "running": 0, "finished": 0, "failed": 0, "done": False,
                    "aborted": False}

    def check(self, order):
        return self.found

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


def test_an_order_lives_from_its_request_to_its_end(tmp_path, aas):
    backend = FakeBackend()
    m = Manager(tmp_path, backend, aas)
    o = m.submit({"product": PRODUCT, "quantity": 3, "sampling": {"kind": "Every", "every": 2}})
    assert (o.state, o.process, o.revision, o.id_short) == (CHECKED, PROCESS, "2", "Order0001")
    released = m.release(1)
    assert released.state == RUNNING
    assert [s["state"] for s in released.history] == ["Created", "Checked", "Scheduled", "Released", "Running"]
    assert backend.submitted == [("Order0001", [{"index": 0, "sampled": True}, {"index": 1, "sampled": False},
                                                {"index": 2, "sampled": True}])]
    backend.now.update(admitted=2, running=1, finished=1)
    assert m.poll() == [o] and o.progress == {"admitted": 2, "running": 1, "finished": 1, "failed": 0}
    assert m.poll() == []                                # nothing changed, nothing written
    assert m.hold(1).state == HELD and m.unhold(1).state == RUNNING and backend.calls == ["hold", "unhold"]
    backend.now.update(admitted=3, running=0, finished=3, done=True)
    m.poll()
    assert o.state == FINISHED
    # Kept in the folder, published as an AAS, and read back where it was.
    assert json.loads((tmp_path / "Order0001.json").read_text())["state"] == FINISHED
    assert aas.published[-1]["assetAdministrationShells"][0]["id"] == o.id
    again = Manager(tmp_path, backend).get(1)
    assert (again.state, again.sampling.every, again.progress["finished"]) == (FINISHED, 2, 3)


def test_one_order_runs_at_a_time_and_a_refused_one_never_does(tmp_path, aas):
    backend = FakeBackend()
    m = Manager(tmp_path, backend)
    m.submit({"product": PRODUCT, "quantity": 1})
    m.submit({"product": PRODUCT, "quantity": 1})
    m.release(1)
    with pytest.raises(OrderError, match="Order0001 still runs") as e:
        m.release(2)
    assert e.value.status == 409
    backend.found = Checked(reasons=["no approved Process AAS"])
    refused = m.submit({"product": PRODUCT, "quantity": 1})
    assert (refused.state, refused.reasons) == (REFUSED, ["no approved Process AAS"])
    with pytest.raises(OrderError, match="only a Checked order"):
        m.release(3)
    assert m.abort(1).state == "Aborted" and backend.calls == ["abort"]
    assert m.release(2).state == RUNNING


def test_a_backend_that_will_not_start_leaves_the_order_checked(tmp_path):
    backend = FakeBackend()
    backend.submit = lambda order, units: (_ for _ in ()).throw(RuntimeError("bt-controller is EXECUTE, not IDLE"))
    m = Manager(tmp_path, backend)
    m.submit({"product": PRODUCT, "quantity": 1})
    with pytest.raises(OrderError) as e:
        m.release(1)
    assert e.value.status == 503 and m.get(1).state == CHECKED


# The Order AAS (D56 (1); 4.16 gap 1).
def test_the_order_aas_is_a_batch_with_its_management():
    o = order(source="https://example/In", due="2026-12-20T12:00:00+00:00", priority=2,
              sampling={"kind": "Rate", "rate": 0.5})
    o.process, o.revision = PROCESS, "2"
    env = order_environment(o)
    subs = {sm["idShort"]: sm for sm in env["submodels"]}
    assert set(subs) == {"BatchInformation", "OrderManagement"}
    assert all(sm["id"] == f"{o.id}/submodels/{name}" for name, sm in subs.items())
    shell = env["assetAdministrationShells"][0]
    assert shell["id"] == o.id and len(shell["submodels"]) == 2
    info = {e["idShort"]: e for e in subs["BatchInformation"]["submodelElements"]}
    assert info["ProductType"]["value"]["keys"][0]["value"] == PRODUCT and info["Quantity"]["value"] == "3"
    assert info["Source"]["value"]["keys"][0]["value"] == "https://example/In"
    management = {e["idShort"]: e for e in subs["OrderManagement"]["submodelElements"]}
    assert management["State"]["value"] == "Created" and management["Process"]["value"]["keys"][0]["value"] == PROCESS
    sampling = {e["idShort"]: e.get("value") for e in management["Sampling"]["value"]}
    assert (sampling["Kind"], sampling["Rate"], sampling["Sampled"]) == ("Rate", "0.5", "1")


# The HTTP API.
def call(base: str, method: str, path: str, body=None):
    request = urllib.request.Request(f"{base}{path}", json.dumps(body).encode() if body is not None else None,
                                     method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_the_http_api(tmp_path):
    backend = FakeBackend()
    server = serve(Manager(tmp_path, backend), "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert call(base, "GET", "/health")[1]["backend"] == "fake"
        status, body = call(base, "POST", "/orders", {"product": PRODUCT, "quantity": 4,
                                                      "sampling": {"kind": "Every", "every": 2, "offset": 1}})
        assert (status, body["state"], body["sampled"]) == (201, "Checked", 2)
        assert call(base, "GET", "/orders/1/units")[1][1] == {"index": 1, "sampled": True}
        assert call(base, "POST", "/orders", {"quantity": 0})[0] == 400
        assert call(base, "POST", "/orders/Order0001/release")[1]["state"] == "Running"
        assert call(base, "POST", "/orders/1/release")[0] == 409
        assert call(base, "GET", "/orders/9")[0] == 404
        backend.found = Checked(reasons=["nothing runs it"])
        assert call(base, "POST", "/orders", {"product": PRODUCT, "quantity": 1})[0] == 422
        assert [o["state"] for o in call(base, "GET", "/orders")[1]] == ["Running", "Refused"]
    finally:
        server.shutdown()
