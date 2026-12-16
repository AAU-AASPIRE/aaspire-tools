"""An order, its sampling and its life (plan D56)."""
from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

# The life of an order (D56 (1)); Refused and Aborted end it early.
CREATED, PLANNING, CHECKED = "Created", "Planning", "Checked"
SCHEDULED, RELEASED, RUNNING = "Scheduled", "Released", "Running"
FINISHED, REFUSED, ABORTED, HELD = "Finished", "Refused", "Aborted", "Held"
ENDED = (FINISHED, REFUSED, ABORTED)
ACTIVE = (RELEASED, RUNNING, HELD)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class OrderError(Exception):
    """A request the manager does not take: an HTTP status, and why."""

    def __init__(self, status: int, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.status, self.reasons = status, reasons


@dataclass
class Sampling:
    """Which units of the order are sampled (D56 (3)): All (the default), Every ``every`` units from ``offset``,
    or a rate, spread evenly (Systematic) or drawn (Random, reproducible from ``seed``)."""
    kind: str = "All"
    every: int = 1
    offset: int = 0
    rate: float = 1.0
    method: str = "Systematic"
    seed: int = 0

    @classmethod
    def read(cls, data: dict | None) -> "Sampling":
        data = data or {}
        unknown = set(data) - {"kind", "every", "offset", "rate", "method", "seed"}
        if unknown:
            raise OrderError(400, [f"sampling: unknown field(s) {', '.join(sorted(unknown))}"])
        try:
            sampling = cls(kind=str(data.get("kind", "All")), every=int(data.get("every", 1)),
                           offset=int(data.get("offset", 0)), rate=float(data.get("rate", 1.0)),
                           method=str(data.get("method", "Systematic")), seed=int(data.get("seed", 0)))
        except (TypeError, ValueError) as e:
            raise OrderError(400, [f"sampling: {e}"]) from e
        problems = sampling.problems()
        if problems:
            raise OrderError(400, problems)
        return sampling

    def problems(self) -> list[str]:
        if self.kind not in ("All", "Every", "Rate"):
            return [f"sampling: kind is All, Every or Rate, not {self.kind}"]
        if self.kind == "Every" and (self.every < 1 or not 0 <= self.offset < self.every):
            return ["sampling: every is at least 1, and 0 <= offset < every"]
        if self.kind == "Rate" and (not 0 < self.rate <= 1 or self.method not in ("Systematic", "Random")):
            return ["sampling: rate is in (0, 1], method Systematic or Random"]
        return []

    def plan(self, quantity: int) -> list[bool]:
        """Whether each unit, by its index in the order (0, 1, ...), is sampled."""
        if self.kind == "All":
            return [True] * quantity
        if self.kind == "Every":
            return [i % self.every == self.offset for i in range(quantity)]
        if self.method == "Random":
            draw = random.Random(self.seed)
            return [draw.random() < self.rate for _ in range(quantity)]
        # Systematic: a unit each time the running share crosses a whole number (rate 0.1: the 10th, 20th, ...).
        return [math.floor((i + 1) * self.rate + 1e-9) > math.floor(i * self.rate + 1e-9) for i in range(quantity)]


@dataclass
class Order:
    """What the GUI asked for, what the manager found, and where the order stands."""
    number: int
    id: str
    product: str                          # the product type AAS's id
    quantity: int
    line: str | None = None               # the line's AAS id; any line where omitted
    process: str | None = None            # the Process AAS it runs: planned for it when checked, or one asked for
    revision: str | None = None           # the Process AAS's RecipeRevision when it was pinned
    source: str | None = None             # nest AASs (D51 (1))
    good: str | None = None
    reject: str | None = None
    due: str | None = None                # ISO 8601
    priority: int = 0
    instances: int = 0                    # units at once (bt-controller's horizon; 0: all, each in its turn)
    sampling: Sampling = field(default_factory=Sampling)
    state: str = CREATED
    reasons: list[str] = field(default_factory=list)      # why it was refused or aborted
    warnings: list[str] = field(default_factory=list)
    progress: dict = field(default_factory=dict)          # admitted, running, finished, failed
    history: list[dict] = field(default_factory=list)     # every change of state, with its time

    @property
    def id_short(self) -> str:
        return f"Order{self.number:04d}"

    def move(self, state: str, note: str = "") -> None:
        self.state = state
        self.history.append({"state": state, "at": now(), **({"note": note} if note else {})})

    def units(self) -> list[dict]:
        """The units the order will release: their index and whether they are sampled (D56 (3))."""
        return [{"index": i, "sampled": s} for i, s in enumerate(self.sampling.plan(self.quantity))]

    def body(self) -> dict:
        data = asdict(self)
        data["idShort"] = self.id_short
        data["sampled"] = sum(self.sampling.plan(self.quantity))
        return data

    @classmethod
    def load(cls, data: dict) -> "Order":
        data = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        data["sampling"] = Sampling(**data.get("sampling", {}))
        return cls(**data)


REQUEST = {"product", "quantity", "line", "process", "source", "good", "reject", "due", "priority", "instances",
           "sampling"}


def requested(number: int, order_id: str, request: dict) -> Order:
    """An order from what the GUI sends; a request it cannot be is refused (400) with every reason found."""
    if not isinstance(request, dict):
        raise OrderError(400, ["the request is a JSON object"])
    problems = [f"unknown field {k}" for k in sorted(set(request) - REQUEST)]
    product = request.get("product")
    if not isinstance(product, str) or not product:
        problems.append("product: the product type AAS's id")
    quantity = request.get("quantity")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        problems.append("quantity: a whole number, at least 1")
    for name in ("line", "process", "source", "good", "reject", "due"):
        if request.get(name) is not None and not isinstance(request[name], str):
            problems.append(f"{name}: a string")
    for name in ("priority", "instances"):
        if not isinstance(request.get(name, 0), int) or request.get(name, 0) < 0:
            problems.append(f"{name}: a whole number, at least 0")
    if request.get("due"):
        try:
            datetime.fromisoformat(request["due"])
        except ValueError:
            problems.append("due: an ISO 8601 date and time")
    try:
        sampling = Sampling.read(request.get("sampling"))
    except OrderError as e:
        problems += e.reasons
        sampling = Sampling()
    if problems:
        raise OrderError(400, problems)
    order = Order(number=number, id=order_id, product=product, quantity=quantity, sampling=sampling,
                  **{k: request.get(k) for k in ("line", "process", "source", "good", "reject", "due")},
                  priority=request.get("priority", 0), instances=request.get("instances", 0))
    order.move(CREATED)
    return order
