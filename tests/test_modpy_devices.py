"""modpy's drivers of real devices (modpy.devices): a robot module runs its robot over the C3 Bridge
as the KRL program AaspireInfeed answers (here a controller of this test's making that speaks the C3
Bridge's protocol and runs the program's job loop), and tells its gripper over TCP what an ESP32 is
sent."""
import socket
import socketserver
import struct
import threading
import time

import pytest

from modgen import SPECS, load
from modgen.library import SKILL_STATES as S, STATES as M
from modpy.c3bridge import C3Bridge, C3Error, from_krl, krl
from modpy.devices import C3Robot, Gripper, LivePoints, TcpLink
from modpy.run import Runtime

ROBOTS = SPECS / "python"


class Controller:
    """A KR C4 as its C3 Bridge server answers: the program's globals by name, and AaspireInfeed's job
    loop (AAS_START's rising edge runs AAS_JOB for ``seconds``, then AAS_DONE with AAS_JOB_DONE, or
    AAS_ERROR with AAS_ERROR_CODE for a job in ``fails``; AAS_START off clears them)."""

    def __init__(self, seconds: float = 0.1, fails: dict | None = None):
        self.vars = {"AAS_JOB": "0", "AAS_START": "FALSE", "AAS_READY": "FALSE", "AAS_BUSY": "FALSE",
                     "AAS_DONE": "FALSE", "AAS_JOB_DONE": "0", "AAS_ERROR": "FALSE", "AAS_ERROR_CODE": "0", "AAS_SLOT": "0"}
        self.seconds, self.fails = seconds, fails or {}
        self.jobs: list[int] = []
        self.slots: list[int] = []               # the nest and slot each job was given
        self.writes: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.paused = threading.Event()          # the program stopped on the smartPAD: the bridge still answers
        controller = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                while not controller.stop.is_set():
                    head = self._recv(5)
                    if head is None:
                        return
                    tag, length, kind = struct.unpack(">HHB", head)
                    payload = self._recv(length - 1)
                    n = struct.unpack(">H", payload[:2])[0]
                    name = payload[2:2 + n].decode("latin-1")
                    with controller.lock:
                        known = name in controller.vars
                        if kind == 1 and known:
                            m = struct.unpack(">H", payload[2 + n:4 + n])[0]
                            controller.vars[name] = payload[4 + n:4 + n + m].decode("latin-1")
                            controller.writes.append((name, controller.vars[name]))
                        value = controller.vars.get(name, "").encode("latin-1")
                    body = bytes([kind]) + struct.pack(">H", len(value)) + value + struct.pack(">HB", 0, 1 if known else 0)
                    self.request.sendall(struct.pack(">HH", tag, len(body)) + body)

            def _recv(self, n):
                data = b""
                while len(data) < n:
                    chunk = self.request.recv(n - len(data))
                    if not chunk:
                        return None
                    data += chunk
                return data

        socketserver.ThreadingTCPServer.allow_reuse_address = True
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self._program, daemon=True).start()

    def get(self, name):
        with self.lock:
            return self.vars[name]

    def set(self, **values):
        with self.lock:
            self.vars.update({k: krl(v) for k, v in values.items()})

    def _wait(self, name, value):
        while not self.stop.is_set() and (self.paused.is_set() or self.get(name) != value):
            time.sleep(0.005)

    def _program(self):
        while not self.stop.is_set():
            self._wait("AAS_START", "FALSE")
            self.set(AAS_READY=True)
            self._wait("AAS_START", "TRUE")
            if self.stop.is_set():
                return
            job = int(self.get("AAS_JOB"))
            self.jobs.append(job)
            self.slots.append(int(self.get("AAS_SLOT")))
            self.set(AAS_READY=False, AAS_BUSY=True, AAS_ERROR_CODE=0)
            time.sleep(self.seconds)
            if job in self.fails:
                self.set(AAS_BUSY=False, AAS_ERROR_CODE=self.fails[job], AAS_ERROR=True)
            else:
                self.set(AAS_BUSY=False, AAS_JOB_DONE=job, AAS_DONE=True)
            self._wait("AAS_START", "FALSE")
            self.set(AAS_DONE=False, AAS_JOB_DONE=0, AAS_ERROR=False)

    def close(self):
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def controller():
    c = Controller()
    yield c
    c.close()


def until(condition, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


def live_spec(name: str, port: int):
    """The robot module's spec with its robot's C3 Bridge at this test's controller."""
    spec = load(ROBOTS / f"{name}.yaml")
    robot = spec.equipment["Robot"].model_copy(update={"device": {"c3bridge": {"host": "127.0.0.1", "port": port, "poll": 0.01}}})
    return spec.model_copy(update={"equipment": {**spec.equipment, "Robot": robot}})


def test_krl_values():
    assert krl(True) == "TRUE" and krl(False) == "FALSE" and krl(3.0) == "3" and krl(1.5) == "1.5"
    assert from_krl("TRUE", "BOOL") is True and from_krl(" false", "BOOL") is False
    assert from_krl("2", "LREAL") == 2.0 and from_krl("#T1", "LREAL") == 0.0


def test_a_variable_read_and_written_and_an_unknown_one_refused(controller):
    bridge = C3Bridge("127.0.0.1", controller.port)
    try:
        assert bridge.write("AAS_JOB", "7") == "7" and bridge.read("AAS_JOB") == "7"
        with pytest.raises(C3Error):
            bridge.read("NO_SUCH_VAR")
        assert bridge.read("AAS_START") == "FALSE"              # the connection survives a refusal
    finally:
        bridge.close()


def test_the_loading_module_runs_its_robot_over_the_c3_bridge(controller):
    """The module's skills as the robot program's jobs, the contract carried by its globals: each
    job's number with AAS_START off, then AAS_START; AAS_START off once it is done."""
    spec = live_spec("loading", controller.port)
    points = LivePoints(spec, speed=20.0, only={"Robot"})            # the gripper simulated
    rt = Runtime(spec, points)
    stop = threading.Event()
    threading.Thread(target=rt.loop, args=(stop,), daemon=True).start()
    try:
        assert sorted(points.devices) == ["Robot"]
        # Until the first read the robot reads off, not Ready: a Reset then fails Home's precondition.
        assert until(lambda: points.read("Robot", "Ready") is True)
        with rt.lock:
            assert rt.module.occupation.occupy("a") == (True, 0)
            assert rt.module.command("Reset", "a") == (True, 0)
        assert until(lambda: rt.module.state == M["Idle"])
        with rt.lock:
            assert rt.module.command("Start", "a") == (True, 0)
            assert rt.offered["Loading"].start("a", {"Slot": 7.0, "Nest": 3.0}) == (True, 0)
        assert until(lambda: rt.offered["Loading"].state == S["Succeeded"])
        assert controller.jobs == [1, 2, 3, 1] and controller.slots == [0, 307, 0, 0]
        assert points.sim.grippers["Gripper"].messages_sent == ["Open", "Close", "Open"]
        assert until(lambda: controller.get("AAS_START") == "FALSE")   # sent by the driver's thread
        starts = [(n, v) for n, v in controller.writes if n in ("AAS_JOB", "AAS_START")]
        assert starts[-4:] == [("AAS_JOB", "1"), ("AAS_START", "TRUE"), ("AAS_JOB", "0"), ("AAS_START", "FALSE")]
    finally:
        stop.set()
        points.close()


def test_a_failed_job_fails_the_skill_with_the_robots_reason():
    controller = Controller(fails={2: 90})                           # the tray's points not taught
    spec = live_spec("loading", controller.port)
    points = LivePoints(spec, speed=20.0, only={"Robot"})
    rt = Runtime(spec, points)
    stop = threading.Event()
    threading.Thread(target=rt.loop, args=(stop,), daemon=True).start()
    try:
        assert until(lambda: points.read("Robot", "Ready") is True)
        with rt.lock:
            rt.module.occupation.occupy("a")
            rt.module.command("Reset", "a")
        assert until(lambda: rt.module.state == M["Idle"])
        with rt.lock:
            rt.module.command("Start", "a")
            rt.offered["Loading"].start("a", {})
        assert until(lambda: rt.offered["Loading"].state == S["Failed"])
        assert controller.jobs == [1, 2] and points.read("Robot", "ErrorCode") == 90.0
    finally:
        stop.set()
        points.close()
        controller.close()


def test_a_lost_controller_reads_off_and_is_written_again_when_back(controller):
    eq = live_spec("loading", controller.port).equipment["Robot"]
    robot = C3Robot("Robot", eq, "127.0.0.1", controller.port, poll=0.01, retry=0.05)
    try:
        robot.write("Start", False)
        robot.write("Job", 5.0)
        assert until(lambda: robot.read("Ready") is True and controller.get("AAS_JOB") == "5")
        robot.bridge.close()                                         # the connection lost ...
        controller.set(AAS_JOB=0)                                    # ... and the controller restarted
        assert until(lambda: controller.get("AAS_JOB") == "5")       # every output written again
        robot.write("Start", True)
        assert until(lambda: controller.get("AAS_START") == "TRUE")
        before = len(controller.writes)
        robot.bridge.close()
        assert until(lambda: len(controller.writes) >= before + 2)
        again = [name for name, _ in controller.writes[before:]]
        assert again[-1] == "AAS_START"                              # the job before its start
    finally:
        robot.close()
    port = controller.port
    controller.close()
    gone = C3Robot("Robot", eq, "127.0.0.1", port, poll=0.01, retry=0.05)
    try:
        time.sleep(0.2)
        assert gone.read("Ready") is False and gone.read("JobDone") == 0.0
    finally:
        gone.close()


def test_a_robot_point_without_a_krl_variable_is_refused():
    eq = load(ROBOTS / "loading.yaml").equipment["Robot"]
    job = eq.outputs["Job"].model_copy(update={"var": None})
    with pytest.raises(ValueError, match=r"without a KRL variable \(var\): \['Job'\]"):
        C3Robot("Robot", eq.model_copy(update={"outputs": {**eq.outputs, "Job": job}}), "127.0.0.1", 1)


class FakeEsp:
    """The lab's ESP32 as the students' gripper_interface.py drives it: a line ``SET <pin> <state>``
    answered with a line; ``answer=False``: it takes the lines and answers nothing."""

    def __init__(self, answer: bool = True):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.lines: list[str] = []
        self.connections = 0
        self.answer = answer
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._talk, args=(conn,), daemon=True).start()

    def _talk(self, conn):
        with conn, conn.makefile("rb") as lines:
            for line in lines:
                self.lines.append(line.decode().strip())
                if self.answer:
                    conn.sendall(b"OK\n")

    def close(self):
        self.server.close()


CLOSE_1, OPEN_1 = "SET 2 0\nSET 11 1\n", "SET 11 0\nSET 2 1\n"      # gripper_1's pins (the students')


def test_the_gripper_is_sent_its_messages_answered_and_settles():
    """An output sends its message when it turns on, once: the pin pair's lines, the one off first.
    An input is TRUE once its message was the last sent and answered and the gripper has had the time
    to move."""
    esp = FakeEsp()
    eq = load(ROBOTS / "loading.yaml").equipment["Gripper"]
    gripper = Gripper("Gripper", eq, {"Open": OPEN_1, "Close": CLOSE_1}, settle=0.5,
                      link=TcpLink("Gripper", "127.0.0.1", esp.port))
    try:
        gripper.write("Close", True)
        gripper.write("Close", True)                                 # still on: not sent again
        assert until(lambda: gripper.sent == "Close")                # both lines answered
        assert esp.lines == ["SET 2 0", "SET 11 1"] and gripper.link.answers == ["OK", "OK"]
        gripper.tick(10.0)
        assert gripper.read("Closed") is False                       # sent, not yet moved
        gripper.tick(10.6)
        assert gripper.read("Closed") is True and gripper.read("Opened") is False
        gripper.write("Close", False)
        gripper.write("Open", True)
        assert until(lambda: esp.lines[2:] == ["SET 11 0", "SET 2 1"])
        gripper.tick(10.7)
        assert gripper.read("Closed") is False
    finally:
        gripper.close()
        esp.close()


def test_the_grippers_of_one_process_share_one_connection_to_their_esp32():
    """The ESP32 serves its grippers over one connection: two modules' grippers on it share one link,
    which closes with the last of them."""
    from modpy.devices import _LINKS, device
    esp = FakeEsp()
    grippers = []
    try:
        for name, pins in (("loading.yaml", (CLOSE_1, OPEN_1)), ("unloading.yaml", ("SET 6 0\nSET 4 1\n", "SET 4 0\nSET 6 1\n"))):
            eq = load(ROBOTS / name).equipment["Gripper"]
            eq = eq.model_copy(update={"device": {"tcp": {"host": "127.0.0.1", "port": esp.port,
                                                          "messages": {"Close": pins[0], "Open": pins[1]}}}})
            grippers.append(device("Gripper", eq))
        assert grippers[0].link is grippers[1].link
        grippers[0].write("Close", True)
        grippers[1].write("Close", True)
        assert until(lambda: len(esp.lines) == 4)
        assert esp.connections == 1 and esp.lines == ["SET 2 0", "SET 11 1", "SET 6 0", "SET 4 1"]
        grippers[0].close()
        assert ("127.0.0.1", esp.port) in _LINKS                     # the other still uses it
        grippers[1].close()
        assert ("127.0.0.1", esp.port) not in _LINKS
    finally:
        esp.close()


def test_a_gripper_message_without_an_answer_never_counts():
    """An ESP32 that takes the lines and answers nothing: the message is not taken as sent, and after
    ``stale`` seconds it is dropped; the gripper never reads as moved."""
    esp = FakeEsp(answer=False)
    eq = load(ROBOTS / "loading.yaml").equipment["Gripper"]
    link = TcpLink("Gripper", "127.0.0.1", esp.port, timeout=0.2, retry=0.05, stale=0.5)
    gripper = Gripper("Gripper", eq, {"Open": OPEN_1, "Close": CLOSE_1}, link=link)
    try:
        gripper.write("Close", True)
        assert until(lambda: not link.queue, timeout=3.0)
        gripper.tick(100.0)
        assert gripper.sent is None and gripper.read("Closed") is False
        assert esp.lines[:2] == ["SET 2 0", "SET 11 1"]               # it was sent, maybe again
    finally:
        gripper.close()
        esp.close()


def test_a_gripper_message_not_sent_in_time_is_dropped():
    """With no ESP32 to take it, a message is dropped rather than sent long after: the gripper never
    reads as moved."""
    eq = load(ROBOTS / "loading.yaml").equipment["Gripper"]
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]                                    # a port nobody listens on
    link = TcpLink("Gripper", "127.0.0.1", port, timeout=0.2, retry=0.05, stale=0.3)
    gripper = Gripper("Gripper", eq, {"Open": "O", "Close": "C"}, link=link)
    try:
        gripper.write("Close", True)
        assert until(lambda: not link.queue, timeout=3.0)
        gripper.tick(100.0)
        assert gripper.read("Closed") is False
    finally:
        gripper.close()


# The modules' own service (modpy.service) ------------------------------------------------------

def get(url, method="GET", body=None):
    import json
    import urllib.error
    import urllib.request
    request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            return answer.status, json.loads(answer.read()), answer.headers.get("Access-Control-Allow-Origin")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), None


def test_each_module_has_its_service_as_a_pi_has_one(tmp_path):
    """Several modules on one server: each at /modules/<Module>/, with its health and its position."""
    from modpy.points import SimPoints
    from modpy.service import ModuleService
    runtimes = [Runtime(spec, SimPoints(spec)) for spec in (load(ROBOTS / f"{n}.yaml") for n in ("loading", "unloading"))]
    service = ModuleService(runtimes, 0, tmp_path, host="127.0.0.1").start()
    base = f"http://127.0.0.1:{service.port}"
    try:
        status, found, origin = get(f"{base}/")
        assert status == 200 and found["modules"] == ["Loading", "Unloading"] and origin == "*"
        status, found, _ = get(f"{base}/modules/Loading/health")
        assert status == 200 and found["status"] == "ok" and found["module"]["state"] == "Stopped"
        assert found["module"]["occupied"] is False and found["module"]["skills"]["Loading"] == "Idle"
        assert found["devices"] == {"Robot": {"driver": "simulated"}, "Gripper": {"driver": "simulated"}}
        assert get(f"{base}/modules/Loading/position")[0] == 404
        place = {"pose": {"x": -125.0, "y": -125.0, "yaw": 0.0}, "relative_to": ["PlanarTableAAS", "TableBase"], "set_by": "register.py"}
        assert get(f"{base}/modules/Loading/position", "PUT", place)[0] == 200
        status, found, _ = get(f"{base}/modules/Loading/position")
        assert status == 200 and found["pose"] == place["pose"] and found["at"]
        assert get(f"{base}/modules/Unloading/position")[0] == 404 and get(f"{base}/modules/Nope/health")[0] == 404
        assert get(f"{base}/health")[0] == 404                       # several modules: no Pi paths
    finally:
        service.shutdown()
    again = ModuleService(runtimes, 0, tmp_path, host="127.0.0.1").start()       # kept across restarts
    try:
        assert get(f"http://127.0.0.1:{again.port}/modules/Loading/position")[1]["pose"]["x"] == -125.0
    finally:
        again.shutdown()


def test_a_live_robot_is_judged_by_its_connection_and_its_program(controller, tmp_path):
    from modpy.service import ModuleService
    spec = live_spec("loading", controller.port)
    points = LivePoints(spec, only={"Robot"})
    service = ModuleService([Runtime(spec, points)], 0, tmp_path, host="127.0.0.1").start()
    url = f"http://127.0.0.1:{service.port}/health"                  # one module: a Pi's paths
    try:
        assert until(lambda: get(url)[1]["devices"]["Robot"]["connected"])
        found = get(url)[1]
        assert found["status"] == "degraded" and found["problems"] == ["Gripper: simulated"]   # Ready: the program waits
        controller.paused.set()                                      # the program stops: neither Ready nor Busy
        controller.set(AAS_READY=False)
        assert until(lambda: any("not Ready" in p for p in get(url)[1]["problems"]))
        controller.close()
        assert until(lambda: get(url)[1]["status"] == "down")
        assert "no answer from its C3 Bridge" in get(url)[1]["problems"][0]
    finally:
        service.shutdown()
        points.close()


def test_a_modules_aasx_file_is_served_and_not_sent_again_to_who_has_it(tmp_path):
    """At its service (/aas), as on a Pi, and at /<Module>.aasx for the discovery."""
    import urllib.error
    import urllib.request
    from modpy.__main__ import serve_packages
    from modpy.points import SimPoints
    from modpy.service import ModuleService
    spec = load(ROBOTS / "loading.yaml")
    (tmp_path / "Loading.aasx").write_bytes(b"PK the file")
    (tmp_path / "secret.txt").write_text("no")
    service = ModuleService([Runtime(spec, SimPoints(spec))], 0, tmp_path / "data", tmp_path, "127.0.0.1").start()
    files = serve_packages(tmp_path, 0)
    try:
        for url in (f"http://127.0.0.1:{service.port}/modules/Loading/aas", f"http://127.0.0.1:{service.port}/aas",
                    f"http://127.0.0.1:{files.server_port}/Loading.aasx"):
            with urllib.request.urlopen(url, timeout=5) as answer:
                assert answer.read() == b"PK the file" and "asset-administration-shell-package" in answer.headers["Content-Type"]
                tag = answer.headers["ETag"]
            with pytest.raises(urllib.error.HTTPError) as had:
                urllib.request.urlopen(urllib.request.Request(url, headers={"If-None-Match": tag}), timeout=5)
            assert had.value.code == 304
        for name in ("Filling.aasx", "secret.txt", "../secret.txt"):
            with pytest.raises(urllib.error.HTTPError) as none:
                urllib.request.urlopen(f"http://127.0.0.1:{files.server_port}/{name}", timeout=5)
            assert none.value.code == 404
    finally:
        service.shutdown()
        files.shutdown()
