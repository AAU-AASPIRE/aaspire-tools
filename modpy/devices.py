"""The real devices of a module, each item reached as its spec's ``device`` says: the robot modules'
robots over the C3 Bridge, their grippers over TCP to an ESP32. ``LivePoints`` drives the items
that have a device and simulates the others (``SimPoints``).

The module's loop (every 10 ms, under its lock) never waits on the network: each device has a
thread of its own that sends what the module wrote and reads what it reads, and the module sees
the last values read. While a device cannot be reached its inputs read off (FALSE, 0): a robot is
then neither ready nor busy, so no skill starts on it and one running ends by its timeout.

**Robot** (``device: {c3bridge: {host, port, poll}}``): every input and output with ``var`` is that KRL
global of the robot program (AaspireVars.dat). Outputs are written in the order the module wrote
them, each change once; after a reconnection every output is written again, as the controller may
have been restarted. Inputs are read every ``poll`` seconds (default 0.05). With ``on_axes`` set (modpy.motion) the angles of
the robot's joints are read along with them on the same connection, each time while it runs a job or moves, else once a second.

**Gripper** (``device: {tcp: {host, port, messages: {<var>: <text>}, settle}}``): an output with
``var: <message>`` sends that message's text when it turns on. An input with ``var: <message>`` is
TRUE once that message was the last one sent and ``settle`` seconds (default 0.5) have passed: the
ESP32 answers each line of a message with a line, which says it switched its pins, not that the
gripper has moved, so the time stands for that. The lab's ESP32 (172.20.100.167:9001) takes
``SET <pin> <0|1>`` lines and switches each gripper's valve with a pair of pins, the one off before the
other on; it serves all the grippers over one connection, so the grippers of one process share one
link per ESP32 (``link_for``). Nothing is sent when a link connects: a container held stays held.
Simulated, a gripper answers the same way without a connection (``sim: {gripper: {seconds}}``).

**Camera** (``device: {camera: {source, width, height, rotate, keep_passed_days}}``): a USB camera, its verdict and
its images (modpy.camera).
"""
from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import re
import socket
import threading
import time

from modgen.spec import Equipment, ModuleSpec

from .c3bridge import C3Bridge, C3Error, from_krl, krl
from .points import Points, SimPoints

log = logging.getLogger(__name__)


class Device:
    """One item's device: what ``Points`` asks of it, for that item only."""

    def read(self, name: str):
        raise NotImplementedError

    def write(self, name: str, value) -> None:
        raise NotImplementedError

    def tick(self, now: float) -> None:
        pass

    def close(self) -> None:
        pass


def off(eq: Equipment) -> dict:
    return {name: False if inp.type == "BOOL" else 0.0 for name, inp in eq.inputs.items()}


class C3Robot(Device):
    """A KUKA robot's program over the C3 Bridge: the item's points as KRL globals."""

    def __init__(self, name: str, eq: Equipment, host: str, port: int = 7000, poll: float = 0.05,
                 timeout: float = 2.0, retry: float = 2.0):
        self.name, self.eq = name, eq
        if missing := [n for n, p in [*eq.inputs.items(), *eq.outputs.items()] if not p.var]:
            raise ValueError(f"{name}: points without a KRL variable (var): {missing}")
        self.bridge = C3Bridge(host, int(port), timeout)
        self.poll, self.retry = float(poll), float(retry)
        self.values = off(eq)
        self.outputs: dict[str, object] = {}
        self.pending: deque[tuple[str, object]] = deque()
        self.connected = False                   # the last exchange with the controller went through
        self.trouble = ""                        # why not, if not
        self.on_axes = None                      # told of the joints' angles: (time, six degrees)
        self._axes: tuple[float, tuple] | None = None
        self._moving = False
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"c3:{name}", daemon=True)
        self.thread.start()

    def read(self, name: str):
        with self.lock:
            return self.values[name]

    def write(self, name: str, value) -> None:
        with self.lock:
            if self.outputs.get(name) != value:
                self.outputs[name] = value
                self.pending.append((name, value))

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=self.bridge.timeout + 1.0)
        self.bridge.close()

    def _run(self) -> None:
        up, said = False, ""
        while not self.stop.is_set():
            try:
                if not self.bridge.connected:
                    self.bridge.connect()
                    with self.lock:                      # the controller may have restarted: all again, what is on last
                        self.pending = deque(sorted(self.outputs.items(), key=lambda item: item[1] is True))
                self._exchange()
                if not up:
                    log.info("%s: C3 Bridge %s:%d connected", self.name, self.bridge.host, self.bridge.port)
                    up, said = True, ""
                self.connected, self.trouble = True, ""
                self.stop.wait(self.poll)
            except (OSError, ConnectionError, C3Error) as e:
                if up or str(e) != said:                 # each new trouble once, not every retry
                    log.warning("%s: C3 Bridge %s:%d: %s", self.name, self.bridge.host, self.bridge.port, e)
                up, said = False, str(e)
                self.connected, self.trouble = False, str(e) or type(e).__name__
                self.bridge.close()
                with self.lock:
                    self.values = off(self.eq)
                self.stop.wait(self.retry)

    def _exchange(self) -> None:
        while True:
            with self.lock:
                if not self.pending:
                    break
                name, value = self.pending[0]
            self.bridge.write(self.eq.outputs[name].var, krl(value))
            with self.lock:
                self.pending.popleft()
        read = {name: from_krl(self.bridge.read(inp.var), inp.type) for name, inp in self.eq.inputs.items()}
        with self.lock:
            self.values = read
        if self.on_axes is not None:
            self._read_axes()

    def _read_axes(self) -> None:
        """The joints' angles, their time the middle of the call. A robot that does not tell them is served as before."""
        asked, last = time.time(), self._axes
        if last is not None and not self._moving and not self.values.get("Busy") and 0 <= asked - last[0] < 1.0:
            return
        try:
            angles = axes_of(self.bridge.read("$AXIS_ACT"))
        except (C3Error, ValueError) as e:
            log.warning("%s: its joints' angles are not read: %s", self.name, e)
            self.on_axes = None
            return
        at = (asked + time.time()) / 2
        self._moving = last is not None and max(abs(a - b) for a, b in zip(last[1], angles)) > 0.01
        self._axes = (at, angles)
        try:
            self.on_axes(at, angles)
        except Exception:                                # whoever listens never stops the robot
            log.exception("%s: its joints' angles are not told", self.name)
            self.on_axes = None


def axes_of(text: str) -> tuple[float, ...]:
    """The six angles, degrees, of ``$AXIS_ACT``: ``{E6AXIS: A1 0.0, A2 -90.0, ..., E1 0.0, ...}``."""
    found = dict(re.findall(r"\b(A[1-6])\s+([-+]?[\d.]+(?:[eE][-+]?\d+)?)", text))
    if len(found) != 6:
        raise ValueError(f"$AXIS_ACT is {text[:80]!r}")
    return tuple(float(found[f"A{i}"]) for i in range(1, 7))


class TcpLink:
    """A TCP connection to an ESP32 that sends text and takes its answer, a line for each line sent,
    connecting again when it is lost. A text sent counts once every answer has come (within
    ``timeout``); one not sent and answered within ``stale`` seconds is dropped: a gripper should not
    close long after it was told to. Sending a text again after a lost answer repeats it, which is
    safe for the ESP32's SET lines (each sets a pin to a value)."""

    def __init__(self, name: str, host: str, port: int, timeout: float = 2.0, retry: float = 2.0,
                 stale: float = 1.0):
        self.name, self.host, self.port = name, host, int(port)
        self.timeout, self.retry, self.stale = timeout, retry, stale
        self.users = 1                        # the grippers sharing it (link_for)
        self.answers: list[str] = []          # the last text's answer, a line for each line sent
        self.reader = None
        self.queue: deque[tuple[str, bytes, float, object]] = deque()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.sock: socket.socket | None = None
        self.thread = threading.Thread(target=self._run, name=f"tcp:{name}", daemon=True)
        self.thread.start()

    def send(self, key: str, data: bytes, sent) -> None:
        """Send ``data``; ``sent(key)`` is called once it is out and answered."""
        self.queue.append((key, data, time.monotonic(), sent))
        self.wake.set()

    def close(self) -> None:
        """One user fewer; the connection closes with the last."""
        with _LINKS_LOCK:
            self.users -= 1
            if self.users > 0:
                return
            if _LINKS.get((self.host, self.port)) is self:
                del _LINKS[(self.host, self.port)]
        self.stop.set()
        self.wake.set()
        self.thread.join(timeout=self.timeout + 1.0)
        self._drop()

    def _drop(self) -> None:
        if self.reader is not None:
            self.reader.close()
        if self.sock is not None:
            self.sock.close()
        self.sock, self.reader = None, None

    def _exchange(self, data: bytes) -> list[str]:
        """Send ``data``, then read its answer: a line for each line sent."""
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.reader = self.sock.makefile("rb")
            log.info("%s: %s:%d connected", self.name, self.host, self.port)
        self.sock.sendall(data)
        answers = []
        for _ in range(data.count(b"\n")):
            line = self.reader.readline()
            if not line.endswith(b"\n"):
                raise ConnectionError("the connection closed before the answer")
            answers.append(line.decode("latin-1").strip())
        return answers

    def _run(self) -> None:
        while not self.stop.is_set():
            self.wake.wait(0.5)
            self.wake.clear()
            while self.queue and not self.stop.is_set():
                key, data, at, sent = self.queue[0]
                if time.monotonic() - at > self.stale:
                    log.warning("%s: %s not sent within %.1f s: dropped", self.name, key, self.stale)
                    self.queue.popleft()
                    continue
                try:
                    self.answers = self._exchange(data)
                    log.debug("%s: %s answered %s", self.name, key, self.answers)
                    self.queue.popleft()
                    sent(key)
                except OSError as e:          # also a timeout waiting for the answer
                    log.warning("%s: %s:%d: %s", self.name, self.host, self.port, e)
                    self._drop()
                    self.stop.wait(min(self.retry, self.stale))


_LINKS: dict[tuple[str, int], TcpLink] = {}
_LINKS_LOCK = threading.Lock()


def link_for(name: str, host: str, port: int, **options) -> TcpLink:
    """The link to the ESP32 at ``host:port``, shared by every gripper of the process that it serves
    (it serves one connection); made by the first, closed with the last (``close``)."""
    with _LINKS_LOCK:
        link = _LINKS.get((host, int(port)))
        if link is not None:
            link.users += 1
            return link
        link = _LINKS[(host, int(port))] = TcpLink(f"esp {host}:{port}", host, port, **options)
        return link


class Gripper(Device):
    """A gripper told to open or close by a message, its inputs worked out from the last one sent.
    Without a link (simulated) a message counts as sent at once."""

    def __init__(self, name: str, eq: Equipment, messages: dict, settle: float = 0.5, link: TcpLink | None = None):
        self.name, self.eq, self.link = name, eq, link
        self.keys = {out: o.var for out, o in eq.outputs.items()}           # output -> its message
        self.watch = {inp: i.var for inp, i in eq.inputs.items()}            # input -> the message it waits for
        if missing := sorted(out for out, key in self.keys.items() if key not in messages):
            raise ValueError(f"{name}: outputs without a message: {missing}")
        if unknown := sorted({str(v) for v in self.watch.values() if v not in self.keys.values()}):
            raise ValueError(f"{name}: inputs waiting for a message no output sends: {unknown}")
        self.messages = {k: v.encode("latin-1") for k, v in messages.items()}
        self.settle = float(settle)
        self.outputs: dict[str, bool] = {}
        self.last: str | None = None          # the message last sent
        self.since: float | None = None       # when (the module's clock), stamped at the next tick
        self.sent: str | None = None          # sent by the link, not yet stamped
        self.now = 0.0
        self.lock = threading.Lock()
        self.messages_sent: list[str] = []

    def read(self, name: str) -> bool:
        return (self.last is not None and self.last == self.watch[name] and self.since is not None
                and self.now - self.since >= self.settle)

    def write(self, name: str, value) -> None:
        was, self.outputs[name] = self.outputs.get(name, False), bool(value)
        if value and not was:
            key, self.last, self.since = self.keys[name], None, None
            if self.link is None:
                self._sent(key)
            else:
                self.link.send(key, self.messages[key], self._sent)

    def tick(self, now: float) -> None:
        self.now = now
        with self.lock:
            sent, self.sent = self.sent, None
        if sent is not None:
            self.last, self.since = sent, now
            self.messages_sent.append(sent)

    def close(self) -> None:
        if self.link is not None:
            self.link.close()

    def _sent(self, key: str) -> None:
        with self.lock:
            self.sent = key


def device(name: str, eq: Equipment, module: str = "", images: str = "", data: Path = Path("data")) -> Device | None:
    """The driver of an item's device, or None for an item without one. ``images``, ``data``: where a camera's images
    go, and where it keeps its count and those not sent yet."""
    if (c3 := eq.device.get("c3bridge")) is not None:
        return C3Robot(name, eq, **c3)
    if (tcp := eq.device.get("tcp")) is not None:
        tcp = dict(tcp)
        messages, settle = tcp.pop("messages"), tcp.pop("settle", 0.5)
        return Gripper(name, eq, messages, settle, link_for(name, **tcp))
    if "camera" in eq.device:
        from .camera import live
        return live(name, eq, module, images, data)
    if eq.device:
        raise ValueError(f"{name}: a device modpy has no driver for: {sorted(eq.device)}")
    return None


class LivePoints(Points):
    """The items with a device driven, the others simulated (``only``: drive just these items; ``images``, ``data``: a
    camera's, see ``device``)."""

    def __init__(self, spec: ModuleSpec, speed: float = 1.0, only: set[str] | None = None, images: str = "",
                 data: Path = Path("data")):
        self.sim = SimPoints(spec, speed)
        self.devices: dict[str, Device] = {}
        try:
            for name, eq in spec.equipment.items():
                if (only is None or name in only) and (drv := device(name, eq, spec.module, images, data)) is not None:
                    self.devices[name] = drv
        except Exception:
            self.close()
            raise

    def read(self, item: str, name: str):
        drv = self.devices.get(item)
        return drv.read(name) if drv is not None else self.sim.read(item, name)

    def write(self, item: str, name: str, value) -> None:
        drv = self.devices.get(item)
        if drv is not None:
            drv.write(name, value)
        else:
            self.sim.write(item, name, value)

    def tick(self, now: float) -> None:
        self.sim.tick(now)
        for drv in self.devices.values():
            drv.tick(now)

    def close(self) -> None:
        for drv in self.devices.values():
            drv.close()
