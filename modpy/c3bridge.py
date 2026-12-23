"""A client of the C3 Bridge Interface server on a KUKA controller (KR C4, TCP 7000 or 7001): variables
read and written by name, their values as KRL writes them (TRUE, 3, 1.5, #T1).

A message is a tag (UINT16), the length of what follows (UINT16), its type (BYTE) and its payload; the
answer carries the same tag and type, the value and three bytes more, the last of which is 1 when the
controller did it. Type 0 reads a variable (its name with its length before it), type 1 writes one
(its name, then the value, each with its length before it) and answers with the value written.
"""
from __future__ import annotations

import socket
import struct
import threading

READ, WRITE = 0, 1


class C3Error(Exception):
    """The controller refused: no such variable, or a value it does not take."""


class C3Bridge:
    """One connection to a controller's C3 Bridge server; calls from several threads take turns."""

    def __init__(self, host: str, port: int = 7000, timeout: float = 2.0):
        self.host, self.port, self.timeout = host, port, timeout
        self._sock: socket.socket | None = None
        self._tag = 0
        self._lock = threading.Lock()

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def read(self, name: str) -> str:
        return self._call(READ, _text(name))

    def write(self, name: str, value: str) -> str:
        return self._call(WRITE, _text(name) + _text(value))

    def _call(self, kind: int, payload: bytes) -> str:
        with self._lock:
            if self._sock is None:
                self.connect()
            self._tag = (self._tag + 1) & 0xFFFF
            try:
                self._sock.sendall(struct.pack(">HHB", self._tag, len(payload) + 1, kind) + payload)
                tag, length = struct.unpack(">HH", self._recv(4))
                body = self._recv(length)
            except (OSError, ConnectionError):
                self.close()
                raise
        if tag != self._tag or len(body) < 6:
            self.close()
            raise ConnectionError(f"C3 Bridge {self.host}: answer out of step")
        data, ok = body[1:-3], body[-1]
        value = data[2:2 + struct.unpack(">H", data[:2])[0]].decode("latin-1") if len(data) >= 2 else ""
        if ok != 1:
            raise C3Error(f"C3 Bridge {self.host}: refused ({payload[2:].decode('latin-1', 'replace')})")
        return value

    def _recv(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self._sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError(f"C3 Bridge {self.host}: connection closed")
            data += chunk
        return data


def _text(value: str) -> bytes:
    raw = value.encode("latin-1")
    return struct.pack(">H", len(raw)) + raw


def krl(value) -> str:
    """A value as KRL writes it: TRUE or FALSE, a whole number without a point."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    number = float(value)
    return str(int(number)) if number.is_integer() else repr(number)


def from_krl(text: str, kind: str):
    """A KRL value as the spec's type: BOOL from TRUE or FALSE, LREAL from a number (0 if none)."""
    text = text.strip()
    if kind == "BOOL":
        return text.upper() == "TRUE"
    try:
        return float(text)
    except ValueError:
        return 0.0
