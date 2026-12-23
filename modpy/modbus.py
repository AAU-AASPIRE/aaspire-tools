"""A Modbus TCP server for a module's points: what FORTE reaches with ``modbus[...]`` in its IO parameters.

``serve`` answers function codes 1 to 6, 15 and 16 for a ``Registers`` (any object with ``read_bits``,
``read_regs``, ``write_bit`` and ``write_reg``). ``PointsRegisters`` is one over modpy's ``Points``: an item's
inputs and outputs at the addresses its spec gives them, so that a device modpy drives (a camera) can stand
beside a FORTE on the same Raspberry Pi. The aseptic line's equipment simulator (cell/sim/module_sim.py) is
another.
"""
from __future__ import annotations

import logging
import socketserver
import struct
import threading
import time

from modgen.spec import ModuleSpec

from .points import Points

log = logging.getLogger(__name__)


def _pack_bits(bits) -> bytes:
    data = bytearray((len(bits) + 7) // 8)
    for i, b in enumerate(bits):
        if b:
            data[i // 8] |= 1 << (i % 8)
    return bytes([len(data)]) + bytes(data)


def answer(registers, pdu: bytes) -> bytes:
    """The reply to one request (function codes 1-6, 15, 16; else exception 1, malformed: 3)."""
    fc = pdu[0]
    try:
        if fc in (1, 2):
            start, count = struct.unpack(">HH", pdu[1:5])
            return bytes([fc]) + _pack_bits(registers.read_bits("c" if fc == 1 else "d", start, count))
        if fc in (3, 4):
            start, count = struct.unpack(">HH", pdu[1:5])
            regs = registers.read_regs("h" if fc == 3 else "i", start, count)
            return bytes([fc, 2 * count]) + b"".join(struct.pack(">H", r) for r in regs)
        if fc == 5:
            address, value = struct.unpack(">HH", pdu[1:5])
            registers.write_bit(address, value == 0xFF00)
            return pdu[:5]
        if fc == 6:
            address, value = struct.unpack(">HH", pdu[1:5])
            registers.write_reg(address, value)
            return pdu[:5]
        if fc == 15:
            start, count, _ = struct.unpack(">HHB", pdu[1:6])
            for i in range(count):
                registers.write_bit(start + i, bool(pdu[6 + i // 8] >> (i % 8) & 1))
            return pdu[:5]
        if fc == 16:
            start, count, _ = struct.unpack(">HHB", pdu[1:6])
            for i in range(count):
                registers.write_reg(start + i, struct.unpack(">H", pdu[6 + 2 * i:8 + 2 * i])[0])
            return pdu[:5]
    except (IndexError, struct.error):
        return bytes([fc | 0x80, 3])
    return bytes([fc | 0x80, 1])


class Handler(socketserver.BaseRequestHandler):
    """One client's connection; the server's ``registers`` answer."""

    def handle(self):
        try:
            while True:
                header = self._recv(7)
                if not header:
                    return
                tid, pid, length, unit = struct.unpack(">HHHB", header)
                pdu = self._recv(length - 1)
                if not pdu:
                    return
                reply = answer(self.server.registers, pdu)
                self.request.sendall(struct.pack(">HHHB", tid, pid, len(reply) + 1, unit) + reply)
        except (ConnectionResetError, ConnectionAbortedError):
            pass

    def _recv(self, n: int) -> bytes | None:
        data = b""
        while len(data) < n:
            chunk = self.request.recv(n - len(data))
            if not chunk:
                return None
            data += chunk
        return data


class ModbusServer(socketserver.ThreadingTCPServer):
    """Threaded Modbus TCP server that also calls ``step`` (seconds since the last) every ``period`` s; use as a
    context manager."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, registers, step, host: str = "127.0.0.1", port: int = 1502, period: float = 0.01):
        super().__init__((host, port), Handler)
        self.registers, self._step = registers, step
        self._halt = threading.Event()
        self._workers = [threading.Thread(target=self.serve_forever, daemon=True),
                         threading.Thread(target=self._loop, args=(period,), daemon=True)]

    def _loop(self, period: float) -> None:
        last = time.monotonic()
        while not self._halt.wait(period):
            now = time.monotonic()
            try:
                self._step(now - last)
            except Exception:                            # noqa: BLE001 (the points stay served)
                log.exception("the points' step")
            last = now

    def __enter__(self):
        for t in self._workers:
            t.start()
        return self

    def __exit__(self, *args):
        self._halt.set()
        self.shutdown()
        self.server_close()


class PointsRegisters:
    """The items' points (``items``: these, else all) as registers: an input as its spec scales it
    (``value / scale``), an output from its raw word (``(raw - bias) / gain``; 0 is off)."""

    def __init__(self, spec: ModuleSpec, points: Points, items=None):
        self.points, self.lock = points, threading.Lock()
        self.at: dict[tuple[str, int], tuple[str, str, object]] = {}      # (table, address) -> (item, point, its spec)
        for item, eq in spec.equipment.items():
            if items is not None and item not in items:
                continue
            for name, io in [*eq.inputs.items(), *eq.outputs.items()]:
                if io.modbus:
                    self.at[(io.modbus[0], int(io.modbus[1:]))] = (item, name, io)
        self.written: dict[tuple[str, int], int] = {}

    def step(self, _seconds: float) -> None:
        with self.lock:
            self.points.tick(time.monotonic())

    def read_bits(self, table: str, start: int, count: int) -> list[bool]:
        with self.lock:
            return [bool(self._read(table, a)) for a in range(start, start + count)]

    def read_regs(self, table: str, start: int, count: int) -> list[int]:
        with self.lock:
            return [self._read(table, a) for a in range(start, start + count)]

    def _read(self, table: str, address: int):
        if table in "ch":                                   # an output: as it was last written
            return self.written.get((table, address), 0)
        found = self.at.get((table, address))
        if found is None:
            return 0
        item, name, io = found
        value = self.points.read(item, name)
        return value if table == "d" else max(0, min(65535, round(float(value) / io.scale)))

    def write_bit(self, address: int, value: bool) -> None:
        self._write("c", address, bool(value), lambda io: bool(value))

    def write_reg(self, address: int, value: int) -> None:
        self._write("h", address, value, lambda io: 0.0 if value == 0 else (value - io.bias) / io.gain)

    def _write(self, table: str, address: int, raw, convert) -> None:
        with self.lock:
            self.written[(table, address)] = raw
            if (found := self.at.get((table, address))) is not None:
                item, name, io = found
                self.points.write(item, name, convert(io))
