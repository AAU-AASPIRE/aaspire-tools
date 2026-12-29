"""Orders for the agents (plan D96): the agents and the line's gateway stood in for by an HTTP server that answers as theirs do."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from modorder.agents import Agents, Gateway
from modorder.manager import Manager
from modorder.order import ABORTED, CHECKED, FINISHED, HELD, REFUSED, RUNNING, OrderError
from test_modorder import PROCESS, PRODUCT, FakeAas, FakeBackend, FakePlanner, process


class Line:
    """The agents' manager and the gateway: one order's batch, the line's state."""

    def __init__(self):
        self.asked, self.state, self.orchestrator, self.batch, self.refuses = [], "Idle", "mas", None, ""

    def post(self, path, body):
        self.asked.append((path, body))
        if path == "/line/command":
            if self.refuses:
                return 409, {"accepted": False, "refused": self.refuses}
            self.state = {"start": "Execute", "hold": "Held", "unhold": "Execute", "abort": "Aborted"}[body["command"]]
            return 200, {"accepted": True}
        if path == "/orders":
            self.batch = {"order": body["order"], "state": "Running", "quantity": body["quantity"], "on_line": False, "units": []}
            return 201, {"agents": []}
        self.batch |= {"state": "Ended"}
        return 200, self.batch

    def get(self, path, query):
        if path == "/line":
            return 200, {"state": self.state, "orchestrator": self.orchestrator}
        known = self.batch is not None and self.batch["order"] == query["order"][0]
        return (200, self.batch) if known else (404, {"error": "the agents know no order"})

    def units(self, *status, state="Running", on_line=True):
        self.batch |= {"state": state, "on_line": on_line, "units": [{"unit": f"urn:uuid:{i}", "agent": f"vial-{i}", "status": s}
                                                                      for i, s in enumerate(status, 1)]}


@pytest.fixture
def line():
    line = Line()

    class Handler(BaseHTTPRequestHandler):
        def said(self, status, body):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            self.said(*line.get(urlsplit(self.path).path, parse_qs(urlsplit(self.path).query)))

        def do_POST(self):
            line.key = self.headers.get("Authorization")
            self.said(*line.post(self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    line.url = f"http://127.0.0.1:{server.server_port}"
    yield line
    server.shutdown()


@pytest.fixture
def aas():
    found = FakeAas()
    found.add(PRODUCT)
    process(found)
    return found


@pytest.fixture
def manager(aas, line):
    gateway = Gateway(line.url, key="k")
    return Manager(aas, FakeBackend(), FakePlanner(aas), agents=Agents(line.url, aas, gateway), gateway=gateway)


def ordered(m, **more):
    o = m.submit({"product": PRODUCT, "quantity": 2, "process": PROCESS, "controller": "mas", **more})
    return m.check(o.number)


def released(m, **more):
    return m.release(ordered(m, **more).number)


def test_an_order_for_the_agents_from_its_request_to_its_end(manager, line, aas):
    o = ordered(manager)
    assert (o.state, o.history[-1]["note"]) == (CHECKED, f"{PROCESS} for the agents")
    manager.release(o.number)
    assert o.state == RUNNING and line.asked == [
        ("/orders", {"product": PRODUCT, "quantity": 2, "order": o.id, "process": PROCESS}),
        ("/line/command", {"command": "start", "by": "order manager", "why": "Order0001"})]
    assert line.key == "Bearer k" and manager.backend.submitted == []
    line.units("Delivered", "Running")
    manager.poll()
    assert [t["status"] for t in o.tasks] == ["Delivered", "Running"] and o.progress["delivered"] == 1
    assert Manager(aas, FakeBackend(), agents=manager.agents).get(1).controller == "mas"          # kept in its AAS
    line.units("Delivered", "Rejected", state="Done", on_line=False)
    manager.poll()
    assert (o.state, o.outcome, o.progress["delivered"], o.progress["rejected"]) == (FINISHED, "Fulfilled", 1, 1)


def test_a_unit_that_failed_is_said_and_the_order_not_fulfilled(manager, line):
    o = released(manager)
    line.units("Delivered", "Failed", state="Done", on_line=False)
    manager.poll()
    assert (o.state, o.outcome, o.progress["failed"]) == (FINISHED, "NotFulfilled", 1)


@pytest.mark.parametrize("change, why", [({"orchestrator": "bt"}, "the line is under bt-controller, and Order0001 is for the agents"),
                                         ({"state": "Aborted"}, "the line is Aborted"), ({"refuses": "a module is away"}, "a module is away")])
def test_an_order_is_not_released_to_a_line_that_does_not_take_it(manager, line, change, why):
    o = ordered(manager)
    vars(line).update(change)
    with pytest.raises(OrderError, match=why):
        manager.release(o.number)
    assert o.state == CHECKED and (line.batch is None or line.batch["state"] == "Ended")            # nothing of it is left with them


def test_an_order_for_bt_controller_waits_while_the_agents_are_in_charge(manager, line):
    o = ordered(manager, controller="bt")
    with pytest.raises(OrderError, match="the line is under the agents"):
        manager.release(o.number)
    line.orchestrator = "bt"
    assert manager.release(o.number).state == RUNNING and line.asked == []


def test_it_is_held_let_go_on_and_aborted_through_the_gateway(manager, line):
    o = released(manager)
    assert manager.hold(o.number).state == HELD and line.state == "Held"
    assert manager.unhold(o.number).state == RUNNING and line.state == "Execute"
    line.units("Running")
    assert manager.abort(o.number).state == ABORTED and line.state == "Aborted" and line.batch["state"] == "Ended"
    assert manager.backend.calls == [] and not manager.stopping


def test_an_order_with_nothing_on_the_line_is_aborted_without_the_line(manager, line):
    o = released(manager)
    manager.abort(o.number)
    assert line.state == "Execute" and line.batch["state"] == "Ended" and o.state == ABORTED


def test_agents_started_again_no_longer_have_the_order(manager, line):
    o = released(manager)
    line.units("Delivered", "Running")
    manager.poll()
    line.batch = None
    manager.poll()
    assert (o.state, [t["status"] for t in o.tasks]) == (ABORTED, ["Delivered", "Aborted"])
    assert any("started again since" in r for r in o.reasons)


def test_what_the_agents_do_not_do_is_refused_or_said(manager, line, aas):
    assert ordered(manager).warnings == []
    structures = next(s for s in aas.submodels.values() if s["idShort"] == "ProcessStructures")
    structures["description"] = [{"language": "en", "text": "https://smartproductionlab.aau.dk/Capability/Landing"}]
    assert "do not land" in ordered(manager).warnings[0]
    assert "sampling All only" in ordered(manager, sampling={"kind": "Every", "every": 2}).reasons[0]
    assert "AllUnitsEnded only" in ordered(manager, goal={"target": "GoodUnits"}).reasons[0]
    o = ordered(manager)
    with pytest.raises(OrderError, match="change no line over"):
        manager.queue(o.number)
    manager.release(o.number)
    with pytest.raises(OrderError, match="Reset"):
        manager.recover(o.number)
    with pytest.raises(OrderError, match="controller"):
        manager.submit({"product": PRODUCT, "quantity": 1, "controller": "plc"})
    without = Manager(aas, FakeBackend(), FakePlanner(aas))
    refused = without.check(without.submit({"product": PRODUCT, "quantity": 1, "controller": "mas"}).number)
    assert refused.state == REFUSED and "without the agents" in refused.reasons[-1]
