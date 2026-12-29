"""What stands in for the lab around bt-controller, in simulated time:

* its AAS server and state store, over HTTP, as far as the controller uses them;
* the modules, which serve one task at a time and take the line's step times: the same random numbers as the agents' runs;
* the table: planar-controller's own modules and coordinator on the simulated table that the agents' runs use;
* the DMP: a call reaches its module after half of the measured delay and its answer comes after the other half; what the DMP
  observes (where the shuttles are, who occupies what) is in the state store.
"""
from __future__ import annotations

import base64
import heapq
import http.server
import itertools
import json
import logging
import math
import random
import socket
import threading
import urllib.parse

import pyoxigraph as ox

from aaspire_mas.baby import planar_port, simulate                    # noqa: F401  (planar_port finds planar)
from planar.autolayout import lay_out, standing
from planar.layout import Layout
from planar.lines import parse
from planar.modules import PlanarController
from planar.statemachines import ModuleState, SkillState

from . import describe

SEM = "https://smartproductionlab.aau.dk/semantics/"
STATE = "https://smartproductionlab.aau.dk/state"
TICK = 0.02                          # s: the table's control period
START_NS = 1_800_000_000 * 10**9
#: A call's delay through the AAS server and the DMP, [median, 95th percentile] in s: orders 67 and 68, 24 Dec 2026
DELAY = {"module": [0.06, 0.107], "shuttle": [0.025, 0.037]}
RUN = "/runs/"                      # in the session of a run that occupies the line's resources for all its units
AT_DOCK = 30.0                       # mm: how near a module's dock the shuttle it works on stands
IRI = ox.NamedNode
log = logging.getLogger("modsim")


class Store:
    """The state store: what the controller writes, and what the DMP would have observed when it asks."""

    def __init__(self, vocabulary: str):
        self.store, self.lock, self.dirty = ox.Store(), threading.Lock(), {}
        self.graph = IRI(STATE)
        self.queries = self.updates = 0
        self.store.bulk_load(vocabulary.encode(), format=ox.RdfFormat.N_TRIPLES, to_graph=IRI(STATE + "/vocabulary"))

    def observe(self, subject: str, name: str, value) -> None:
        """None: no longer so."""
        term = None if value is None else IRI(value) if isinstance(value, str) else ox.Literal(value)
        self.dirty[(subject, name)] = term

    def _seen(self) -> None:
        dirty, self.dirty = self.dirty, {}
        for (subject, name), term in dirty.items():
            s, p = IRI(subject), IRI(SEM + name)
            for quad in list(self.store.quads_for_pattern(s, p, None, self.graph)):
                self.store.remove(quad)
            if term is not None:
                self.store.add(ox.Quad(s, p, term, self.graph))

    def query(self, text: str) -> bytes:
        with self.lock:
            self._seen()
            self.queries += 1
            return self.store.query(text).serialize(format=ox.QueryResultsFormat.JSON)

    def update(self, text: str) -> None:
        with self.lock:
            self._seen()
            self.updates += 1
            self.store.update(text)


def handler(env: dict, store: Store):
    """The AAS server's and the state store's HTTP interfaces, as far as the controller uses them."""
    shells, submodels = env["shells"], env["submodels"]
    unb64 = lambda text: base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()

    def element(submodel, path):
        for name in path.split("."):
            submodel = describe.child(submodel, name)
        return submodel

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        wbufsize = 1 << 16                            # an answer goes out whole, not its head first

        def log_message(self, *args):
            pass

        def reply(self, status, body=b"", kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parts = urllib.parse.unquote(self.path.partition("?")[0]).strip("/").split("/")
            try:
                if parts == ["shells"]:
                    return self.reply(200, {"paging_metadata": {}, "result": list(shells.values())})
                if parts[0] == "shells":
                    return self.reply(200, shells[unb64(parts[1])])
                if parts[0] == "submodels":
                    submodel = submodels[unb64(parts[1])]
                    return self.reply(200, submodel if len(parts) == 2 else element(submodel, parts[3]))
            except (KeyError, StopIteration):
                pass
            self.reply(404, {"error": self.path})

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            try:
                if self.path == "/query":
                    return self.reply(200, store.query(body), "application/sparql-results+json")
                if self.path == "/update":
                    store.update(body)
                    return self.reply(204)
            except (SyntaxError, ValueError, OSError) as e:
                log.warning("the store refuses: %s\n%s", e, body)
                return self.reply(400, {"error": str(e)})
            self.reply(404, {"error": self.path})
    return Handler


class Line:
    """The modules, the table and the calls on their way, in the line's time (s since the line came up)."""

    def __init__(self, line: dict, env: dict, store: Store, seed: int):
        self.line, self.store, self.now, self.events, self.order = line, store, 0.0, [], itertools.count()
        streams = lambda name: random.Random(f"{name} {seed}")                 # noqa: E731  (the agents' runs' own)
        self.delays, self.network = streams("calls"), line.get("calls", DELAY)
        self.answers: list[dict] = []
        self.log: list[dict] = []                     # every call: what, for whom, from when to when
        self.declared = describe.answers(env.get("submodels", {}))
        self.landing, self.reject = line.get("landing", False), line.get("reject", 0)
        motion = {**simulate.MOTION, **line.get("motion", {})}
        self.motion = motion
        self.modules = {name: {"holder": None, "waiting": []} for name in [*env["modules"].values(), *env["ends"]]}
        self.steps, self.made, self.chance = {}, {}, {}
        for m in line["modules"]:
            name, agent = env["modules"][m["id"]], simulate._agent(m["id"])
            self.steps[name], self.made[name] = m, 0
            self.chance[name] = {what: streams(f"{agent} {what}") for what in ("time", "verdict")}
        for name in self.modules:
            self.observed(name)

        laid = lay_out(Layout(simulate.COLUMNS, simulate.ROWS, frozenset()),
                       {**simulate.ENDS, **{m["id"]: tuple(m["dock"]) for m in line["modules"]}}, line["shuttles"])
        if laid.left_out:
            raise ValueError("; ".join(f"{name}: {why}" for name, why in laid.left_out.items()))
        self.docks, self.problems = laid.spec["docks"], list(laid.problems)
        poses = {k + 1: (x / 1000, y / 1000, 0.0) for k, (x, y) in enumerate(standing(laid.spec)[:line["shuttles"]])}
        self.driver = simulate._driver(Layout(simulate.COLUMNS, simulate.ROWS, frozenset()), poses, motion)
        self.table = PlanarController(self.driver, sorted(poses), clock=lambda: self.now, cascade=False,
                                      speed=motion["speed"] / 1000, accel=motion["accel"] / 1000,
                                      line_spec=parse(json.dumps(line["routing"])) if line.get("routing") else None,
                                      plan_timeout=0.3)
        self.running: list[tuple] = []                # (skill, its call's end)
        self.trips, self.trip = itertools.count(1), {}        # shuttle -> the unit it is under way for, where a run is told, not which
        self.came_up, self.stand = 0.0, {}            # when the controller says hello, and where the shuttles stand then
        self.seen: dict = {}
        self.ticks = 0
        self.next_tick = TICK
        for module in self.table.modules:
            self._command(module, "Reset", ModuleState.IDLE)
            self._command(module, "Start", ModuleState.EXECUTE)
        self.poses()

    def _command(self, module, name, state) -> None:
        ok, error = module.command(name, "")
        if not ok:
            raise RuntimeError(f"{module.name}: {name} refused: {error.name}")
        until = self.now + 20.0
        while module.state != state:
            if self.now > until:
                raise RuntimeError(f"{module.name} does not come up: {module.state.name}, {module.error.name}")
            self.tick()

    # --- what the DMP observes -------------------------------------------------------------------

    def observed(self, name: str) -> None:
        self.store.observe(describe.AAS + name, "OccupiedBy", self.modules[name]["holder"])
        self.store.observe(describe.AAS + name, "PackMLState", SEM + "PackMLIdle")
        self.store.observe(describe.AAS + name, "UnitMode", SEM + "ProductionMode")

    def poses(self) -> None:
        for xid, shuttle in self.table.shuttles.items():
            xb = self.driver.xbots[xid]
            x, y, yaw = describe.place((xb.x * 1000, xb.y * 1000, xb.rz * 180 / math.pi))
            now = {"AbsoluteX": x, "AbsoluteY": y, "AbsoluteYaw": yaw, "Landed": self.seen.get((xid, "set down"), xb.landed),
                   "KeepsPlace": self.table.keeps_place(xid), "OccupiedBy": shuttle.occupation.holder or None, "PackMLState": SEM + "PackML" + shuttle.state.name.capitalize(),
                   "UnitMode": SEM + "ProductionMode"}
            for name, value in now.items():
                if self.seen.get((xid, name), self) != value:
                    self.seen[(xid, name)] = value
                    self.store.observe(f"{describe.AAS}PlanarShuttle{xid}", name, value)

    # --- time ------------------------------------------------------------------------------------

    def at(self, when: float, do) -> None:
        heapq.heappush(self.events, (when, next(self.order), do))

    def hello(self) -> None:
        """The controller is there: a run's times are told from now on (coming up, the table has lined the shuttles up)."""
        self.came_up, self.stand = self.now, {k: (xb.x * 1000, xb.y * 1000) for k, xb in self.driver.xbots.items()}

    def tick(self) -> None:
        self.now = self.next_tick
        self.next_tick += TICK
        self.ticks += 1
        self.driver.advance(self.now)
        self.table.coordinator.tick(self.now)
        still = []
        for skill, end in self.running:
            if skill.state in (SkillState.RUNNING, SkillState.STOPPING):
                still.append((skill, end))
            else:
                end(skill.state == SkillState.SUCCEEDED or skill.state == SkillState.IDLE, skill.error)
        self.running = still
        self.poses()

    def go_on(self, until: float) -> list[dict]:
        """Until then or until a call is answered; the answers."""
        while not self.answers:
            next_event = self.events[0][0] if self.events else None
            when = self.next_tick if next_event is None else min(self.next_tick, next_event)
            if when > until:
                self.now = max(self.now, until)
                return []
            if next_event is not None and next_event <= self.next_tick:
                self.now = max(self.now, next_event)
                heapq.heappop(self.events)[2]()
            else:
                self.tick()
        answers, self.answers = self.answers, []
        return answers

    # --- calls -----------------------------------------------------------------------------------

    def call(self, call: dict) -> None:
        parts = urllib.parse.unquote(call["url"]).split("/submodels/")[1].split("/")
        submodel = base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4)).decode()
        name, skill = submodel.split("/aas/")[1].split("/")[0], parts[2].split(".")[0]
        request = json.loads(call["body"])
        given = {a["value"]["idShort"]: a["value"].get("value") for kind in ("inputArguments", "inoutputArguments") for a in request[kind]}
        session = given.get("Uuid") or given.get("Session")
        entry = {"at": name, "what": skill, "unit": None if RUN in (session or "") else session, "sent": self.now, "inputs": given}
        self.log.append(entry)
        delay = simulate.delay(self.delays, self.network["shuttle" if name.startswith("PlanarShuttle") else "module"])

        def end(ok: bool, error=None, **outputs) -> None:
            entry["t1"], entry["ok"] = self.now, ok
            if not ok:
                entry["error"] = getattr(error, "name", str(error))
                log.warning("%.2f: %s %s for %s: %s", self.now, name, skill, session, entry["error"])

            def answered():
                entry["answered"] = self.now
                self.answers.append({"id": call["id"], "status": 200, "body": json.dumps(self.result(name, skill, given, ok, outputs))})
            self.at(self.now + delay / 2, answered)

        def begin():
            entry["t0"] = self.now
            if name.startswith("PlanarShuttle"):
                if entry["unit"] is None:
                    entry["unit"] = self.under_way(int(name[13:]), skill)
                self.shuttle(int(name[13:]), skill, session, given, end)
            else:
                self.module(name, skill, session, given, end, entry)
        self.at(self.now + delay / 2, begin)

    def result(self, name, skill, given, ok, outputs) -> dict:
        """The Operation's answer, with the outputs it declares."""
        typed = lambda k, v: {"value": {"idShort": k, "modelType": "Property", "valueType":      # noqa: E731
                                        "xs:boolean" if isinstance(v, bool) else "xs:int" if isinstance(v, int) else
                                        "xs:double" if isinstance(v, float) else "xs:string",
                                        "value": str(v).lower() if isinstance(v, bool) else str(v)}}
        outputs = {"State": "SUCCESS" if ok else "FAILURE", "Accepted": ok, "ErrorID": 0 if ok else 1, **outputs}
        if declared := self.declared.get((name, skill)):
            outputs = {k: v for k, v in outputs.items() if k in declared}
        outputs["Uuid"] = given.get("Uuid")
        return {"success": True, "executionState": "Completed", "inoutputArguments": [],
                "outputArguments": [typed(k, v) for k, v in outputs.items() if v is not None]}

    def shuttle(self, xid, skill, session, given, end) -> None:
        shuttle = self.table.shuttles[xid]
        if skill in ("Occupy", "Release"):
            ok, error = getattr(shuttle.occupation, skill.lower())(session)
            self.poses()
            return end(ok, error)
        if skill == "Dismiss":
            ok, error = self.table.dismiss(xid, session)
            self.poses()
            return end(ok, error)
        if skill in ("Land", "Levitate") and not self.landing:       # (as in the agents' runs: the shuttles stay up)
            self.seen[(xid, "set down")] = skill == "Land"
            self.poses()
            return end(True)
        values = {}
        if skill == "MoveToPosition":
            x, y, rz = describe.dock(float(given["X"]), float(given["Y"]), float(given["Theta"]))
            values = {"X": x, "Y": y, "Rz": rz}
        if skill not in shuttle.skills:               # (the operator's: Stop, ToMaintenance, once a unit has failed)
            return end(False, "nobody is there to see to it")
        ok, error = shuttle.skills[skill].start(session, values)
        if not ok:
            return end(ok, error)
        extra = {"Outcome": 0, "ProductID": given.get("ProductID")} if skill == "MoveToPosition" else {}
        self.running.append((shuttle.skills[skill], lambda ok, error: end(ok, error, **extra)))

    def under_way(self, xid: int, skill: str) -> str | None:
        """The unit a shuttle's call is for, told apart as somebody watching the table would: one from the shuttle's first move until
        it is dismissed, or its unit is taken off it."""
        if skill == "MoveToPosition" and xid not in self.trip:
            self.trip[xid] = f"{next(self.trips)}"
        return self.trip.pop(xid, None) if skill == "Dismiss" else self.trip.get(xid)

    def there(self, name: str) -> tuple[int, str | None] | None:
        """The shuttle that stands at the module, and the unit it is under way for: a module is told the run, not which of its units it
        works on (D93)."""
        dock = self.steps[name]["id"] if name in self.steps else "Infeed" if name == "LoadingModule" else "Outfeed"
        x, y, *_ = self.docks[dock]["point"]
        near = min(self.driver.xbots, key=lambda k: math.dist((x, y), (self.driver.xbots[k].x * 1000, self.driver.xbots[k].y * 1000)))
        at = (self.driver.xbots[near].x * 1000, self.driver.xbots[near].y * 1000)
        return (near, self.trip.get(near)) if math.dist((x, y), at) < AT_DOCK else None

    def module(self, name, skill, session, given, end, entry) -> None:
        held = self.modules[name]
        if skill == "Occupy":
            if held["holder"] in (None, session):
                held["holder"] = session
                self.observed(name)
                return end(True)
            return held["waiting"].append((session, end))
        if held["holder"] != session:
            return end(False, "not its occupant")
        if skill == "Release":
            held["holder"] = None
            self.observed(name)
            end(True)
            if held["waiting"]:
                session, end = held["waiting"].pop(0)
                held["holder"] = session
                self.observed(name)
                end(True)
            return
        outputs, m = {}, self.steps.get(name)
        if m:                                             # as the agents' runs take a step (simulate.behave)
            chance = self.chance[name]
            made, self.made[name] = self.made[name], self.made[name] + 1
            seconds = m["times"][made % len(m["times"])] if m.get("times") else \
                max(0.3 * m["seconds"], chance["time"].gauss(m["seconds"], m.get("spread", 0)))
            if m["kind"] == "filling":
                outputs = {"FillWeight": float(given.get("Volume") or 2.0)}
            if m["kind"] == "inspection":
                passed = not self.reject or chance["verdict"].random() >= self.reject
                result = SEM + ("Passed" if passed else "Failed")
                outputs = {"Result": result, "InspectionResult": result, "Passed": passed, "ImageNo": made + 1, "Forced": False}
        else:
            seconds = self.line.get("load" if name == "LoadingModule" else "unload", 2)
            if skill == "Loading":
                outputs = {"Outcome": 1}
        entry["until"] = self.now + seconds
        if entry["unit"] is None and (there := self.there(name)):
            entry["unit"] = there[1]
        self.at(entry["until"], lambda: end(True, **outputs))


def serve(listener: socket.socket, line: Line, broke: list, each=None) -> None:
    """The controller's exchanges, one after the other, until it hangs up; ``each``: called after every one."""
    peer, _ = listener.accept()
    peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    line.hello()
    came_up = line.came_up
    ns = lambda t: START_NS + round((t - came_up) * 1e9)                       # noqa: E731
    try:
        with peer, peer.makefile("rw", encoding="utf-8", newline="\n") as stream:
            for text in stream:
                message = json.loads(text)
                answers = []
                if "hello" not in message:
                    line.now = max(line.now, (message["now"] - START_NS) / 1e9 + came_up)
                    for call in message["calls"]:
                        line.call(call)
                    answers = line.go_on((message["until"] - START_NS) / 1e9 + came_up)
                stream.write(json.dumps({"now": ns(line.now), "answers": answers}, separators=(",", ":")) + "\n")
                stream.flush()
                if each:
                    each()
    except Exception as e:                                # noqa: BLE001  (told by the run)
        log.exception("the line broke")
        broke.append(e)
