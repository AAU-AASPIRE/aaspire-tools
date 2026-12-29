"""The order manager's HTTP API (JSON), for a GUI that creates orders from product AASs.

    POST /orders                 an order: {"product": <product type AAS id>, "quantity": n, and optionally "line",
                                 "process" (a Process AAS to run instead of one planned for the order; no nests: the
                                 modules own theirs, D57), "due" (ISO 8601), "priority", "instances",
                                 "configuration" (the line configuration it is made on, D85), "controller": "bt" (bt-controller; where
                                 omitted) or "mas" (the agents, D96), "sampling": {"kind": "All" | "Every" | "Rate", "every", "offset", "rate", "method":
                                 "Systematic" | "Random", "seed"}}; 202 Created, then planned in the background
                                 (Planning → Checked, or Refused with its reasons); 400 not an order
    GET  /orders                 every order
    GET  /orders/<n>             one order; /units its units (its control recipe's tasks once scheduled: index, line,
                                 sampled, status; before, the units it will release)
    GET  /products               the product type AASs an order can name (id, idShort, name)
    POST /orders/<n>/release     run it on the backend (only a Checked order, one order at a time)
    POST /orders/<n>/queue       put it into the queue (D85), last, or {"position": 1: the next}; also moves one that is in it
    POST /orders/<n>/unqueue     take it out again
    POST /orders/<n>/changeover/approve    {"plannedAt"}: what is to be done to the line before it may be, once its turn comes;
                                 409 where it was planned again since
    GET  /queue                  the queue: whether it runs, what it waits for or why it stopped, how the line is, and per order its
                                 changeover and how it is expected to find and leave the line
    POST /queue/start | stop     let the queued orders run one after the other, or no further one
    GET  /modules                the line's modules: where each is, what it is loaded with and what is left; the places and the lots
    POST /modules/<name>/load    {"lot", "amount": what is in it now, optionally "by", "material", "emptied": what was left was taken
                                 out before}; 409 where the lot may not be used, or another is still in it
    POST /modules/<name>/empty | place | count    {"by"} | {"place", "by"} | {"amount"}: what a person did, or counted
    GET  /configurations         the line configurations, the newest first; POST {"name", "modules": {module: place}, "note"} keeps one
    POST /orders/<n>/hold | unhold | abort
    POST /orders/<n>/recovery    bring the whole line back to where an order starts from (D88). While the order runs no more units of
                                 it begin; optionally {"stop": true}: those that run are stopped too. Once nothing runs the
                                 recovery is Asked
    GET  /orders/<n>/recovery    what is asked: {"units": [{unit, task, heldBy, onLine}], "places": [what a unit can be on or in],
                                 "wrong": [{resource, text}: not as an order finds it]}
    POST /orders/<n>/recovery/plan    {"units": [{"unit", "heldBy": what it is on or in, or null: no longer on the line}], optionally
                                 "leftOut": [resources left as they are], "inPlace": true, the units removed where they stand}:
                                 where a person says the units are; it is planned from that. Nothing moves yet
    POST /orders/<n>/recovery/approve    {"plannedAt"}: the plan the person saw runs, part by part; where the line turns out not to be
                                 as expected it is Planned again, to be approved again. An interrupted order goes on after it
    POST /orders/<n>/recovery/decline | stop    it is not to run; it ends where it is
    POST /orders/<n>/continue    begin the units still to be made of an interrupted order
    POST /orders/<n>/deviation/unresolved    {"deviation": <its IRI>}: {"unresolved": [what of it is not in order now, in words]}
    POST /orders/<n>/deviation/close    {"deviation", "reason", "unresolved": what the person was shown}: a deviation that no
                                 longer applies closed without a recovery; nothing moves; 409 where that has changed since
    GET  /health
"""
from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .manager import Manager
from .order import OrderError


def checked(manager: Manager, number: int) -> None:
    """Plan and check an order (a thread: planning takes seconds)."""
    try:
        manager.check(number)
    except Exception as e:          # noqa: BLE001 (the order says what went wrong; the server goes on)
        print(f"modorder: checking order {number} failed: {e}", flush=True)


class Handler(BaseHTTPRequestHandler):
    manager: Manager
    server_version = "modorder"

    def answer(self, status: int, body):
        data = json.dumps(body, indent=1).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")      # the web UI, another origin, on the lab network
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError as e:
            raise OrderError(400, [f"not JSON: {e}"]) from e

    def fields(self) -> dict:
        body = self.body()
        if not isinstance(body, dict):
            raise OrderError(400, ["the request is a JSON object"])
        return body

    def route(self, method: str):
        parts = [p for p in urllib.parse.urlsplit(self.path).path.split("/") if p]
        m = self.manager
        try:
            if method == "GET" and parts == ["health"]:
                return self.answer(200, {"status": "ok", "backend": m.backend.name, "controllers": ["bt", *(["mas"] if m.agents is not None else [])],
                                         "aas_server": getattr(m.aas, "url", None),
                                         "orders": len(m.orders)})
            if method == "GET" and parts == ["products"]:
                return self.answer(200, m.products())
            if parts[:1] == ["processes"]:
                return self.processes(method, parts[1:])
            if parts and parts[0] in ("queue", "modules", "configurations"):
                return self.line(method, parts)
            if parts[:1] != ["orders"] or len(parts) > 4:
                return self.answer(404, {"error": f"no {self.path}"})
            if len(parts) == 1:
                if method == "GET":
                    return self.answer(200, m.listing())
                if method == "POST":
                    order = m.submit(self.body())
                    taken = order.body()              # as taken, before the planning thread moves it on
                    threading.Thread(target=checked, args=(m, order.number), name=f"modorder-check-{order.number}",
                                     daemon=True).start()
                    return self.answer(202, taken)
                return self.answer(405, {"error": f"{method} {self.path}"})
            try:
                number = int(parts[1].removeprefix("Order"))
            except ValueError:
                return self.answer(404, {"error": f"no order {parts[1]}"})
            if len(parts) == 2 and method == "GET":
                return self.answer(200, m.get(number).body())
            if len(parts) == 3 and method == "GET" and parts[2] == "units":
                return self.answer(200, m.get(number).units())
            if parts[2:3] in (["recovery"], ["deviation"]):
                return self.recovery(method, number, parts[2:])
            if method == "POST" and parts[2:] == ["queue"]:
                position = self.fields().get("position")
                if position is not None and (not isinstance(position, int) or isinstance(position, bool) or position < 1):
                    raise OrderError(400, ["position: 1 for the next, or more"])
                return self.answer(200, m.queue(number, position).body())
            if method == "POST" and parts[2:] == ["changeover", "approve"]:
                return self.answer(200, m.approve_changeover(number, self.fields().get("plannedAt")).body())
            commands = {"unqueue": m.unqueue, "release": m.release, "hold": m.hold, "unhold": m.unhold, "abort": m.abort,
                        "continue": m.resume}
            if len(parts) == 3 and method == "POST" and parts[2] in commands:
                return self.answer(200, commands[parts[2]](number).body())
            return self.answer(405, {"error": f"{method} {self.path}"})
        except OrderError as e:
            self.answer(e.status, {"error": str(e), "reasons": e.reasons})
        except RuntimeError as e:                    # the AAS server or the store did not answer
            self.answer(503, {"error": str(e), "reasons": [str(e)]})

    def recovery(self, method: str, number: int, parts: list[str]):
        """The line brought back for an order (D88), and what of its deviations a person closes."""
        m = self.manager
        body = self.fields() if method == "POST" else {}
        match (method, *parts):
            case ("GET", "recovery"):
                return self.answer(200, m.recovery_question(number))
            case ("POST", "recovery"):
                return self.answer(200, m.recover(number, body.get("stop") is True).body())
            case ("POST", "recovery", "plan"):
                return self.answer(200, m.plan_recovery(number, body.get("units"), body.get("leftOut") or [], body.get("inPlace") is True).body())
            case ("POST", "recovery", "approve"):
                return self.answer(200, m.approve_recovery(number, body.get("plannedAt")).body())
            case ("POST", "recovery", "decline"):
                return self.answer(200, m.decline_recovery(number).body())
            case ("POST", "recovery", "stop"):
                return self.answer(200, m.stop_recovery(number).body())
            case ("POST", "deviation", "unresolved" | "close" as what):
                deviation = body.get("deviation")
                if not isinstance(deviation, str) or not deviation:
                    raise OrderError(400, ["deviation: the deviation's IRI"])
                if what == "unresolved":
                    return self.answer(200, {"unresolved": m.unresolved(number, deviation)})
                return self.answer(200, m.close(number, deviation, body.get("reason"), body.get("unresolved")).body())
        return self.answer(405, {"error": f"{method} {self.path}"})

    def processes(self, method: str, parts: list[str]):
        """The processes orders share (D95): all of them, the one an order of ?product (on ?configuration) would run, one withdrawn."""
        m = self.manager
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        match (method, *parts):
            case ("GET",):
                return self.answer(200, m.processes())
            case ("GET", "for"):
                if not asked.get("product"):
                    raise OrderError(400, ["product: the product type AAS's id"])
                return self.answer(200, m.process_for(asked["product"], asked.get("configuration")))
            case ("POST", name, "withdraw"):
                return self.answer(200, m.withdraw(name))
        return self.answer(404 if method == "GET" else 405, {"error": f"{method} {self.path}"})

    def line(self, method: str, parts: list[str]):
        """What concerns the line and not one order (D85): the queue, the modules, the configurations."""
        m = self.manager
        body = self.fields() if method == "POST" else {}
        by = body.get("by") if isinstance(body.get("by"), str) else ""
        match (method, *parts):
            case ("GET", "queue"):
                return self.answer(200, m.queue_body())
            case ("POST", "queue", "start"):
                return self.answer(200, m.start_queue())
            case ("POST", "queue", "stop"):
                return self.answer(200, m.stop_queue())
            case ("GET", "modules"):
                return self.answer(200, m.modules())
            case ("POST", "modules", name, "load"):
                return self.answer(200, m.load(name, body.get("lot"), body.get("amount"), by, body.get("material"), body.get("emptied") is True))
            case ("POST", "modules", name, "empty"):
                return self.answer(200, m.empty(name, by))
            case ("POST", "modules", name, "count"):
                return self.answer(200, m.count(name, body.get("amount")))
            case ("POST", "modules", name, "place"):
                return self.answer(200, m.place(name, body.get("place"), by))
            case ("GET", "configurations"):
                return self.answer(200, m.configurations())
            case ("POST", "configurations"):
                return self.answer(201, m.configure(body))
        return self.answer(404 if method == "GET" else 405, {"error": f"{method} {self.path}"})

    def do_GET(self):          # noqa: N802 (http.server's naming)
        self.route("GET")

    def do_POST(self):         # noqa: N802
        self.route("POST")

    def do_OPTIONS(self):      # noqa: N802 (a browser asks before it posts JSON to another origin)
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, format, *args):       # noqa: A002
        print(f"{self.address_string()} {format % args}", flush=True)


def serve(manager: Manager, host: str = "0.0.0.0", port: int = 8096) -> ThreadingHTTPServer:
    """The manager's HTTP server; ``serve_forever`` runs it."""
    return ThreadingHTTPServer((host, port), type("OrderHandler", (Handler,), {"manager": manager}))


def follow(manager: Manager, every: float = 2.0) -> threading.Event:
    """Poll the backend for the running orders every ``every`` seconds and go on with a recovery and the queue, in a thread; look ahead over the
    queue in another, for that takes as long as planning does. Set the event to stop."""
    stop = threading.Event()

    def guarded(step, name: str) -> None:
        try:
            step()
        except Exception as e:      # noqa: BLE001 (one bad pass does not end the thread)
            print(f"modorder: {name} failed: {type(e).__name__}: {e}", flush=True)

    def run():
        while not stop.wait(every):
            guarded(manager.poll, "following the orders")
            guarded(manager.recover_on, "the recovery")
            guarded(manager.advance, "the queue")

    def look():
        while not stop.is_set():
            if manager.look.wait(every) and not stop.is_set():
                guarded(manager.forecast, "looking ahead")
                stop.wait(every)            # not at once again where the AAS server does not answer
    threading.Thread(target=run, name="modorder-follow", daemon=True).start()
    threading.Thread(target=look, name="modorder-look", daemon=True).start()
    return stop
