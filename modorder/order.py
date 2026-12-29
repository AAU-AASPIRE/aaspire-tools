"""An order, its sampling, its goal and its life (plan D56, 4.16 gaps 6 and 8)."""
from __future__ import annotations

import math
import random
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from itertools import count

# The life of an order (D56 (1)); Refused and Aborted end it early. Queued and ChangingOver only where it waits for its turn
# (D85): then the line is made ready for it, and it is released without being asked for again. Interrupted: nothing of it runs and
# units are still to be made (D88): the line is brought back, and it goes on, Running again.
CREATED, PLANNING, CHECKED = "Created", "Planning", "Checked"
QUEUED, CHANGING = "Queued", "ChangingOver"
SCHEDULED, RELEASED, RUNNING = "Scheduled", "Released", "Running"
FINISHED, REFUSED, ABORTED, HELD, INTERRUPTED = "Finished", "Refused", "Aborted", "Held", "Interrupted"
ENDED = (FINISHED, REFUSED, ABORTED)
ACTIVE = (CHANGING, RELEASED, RUNNING, HELD, INTERRUPTED)
BT, MAS = "bt", "mas"                              # who runs an order (D96): bt-controller or the agents, as the line's gateway names them
FULFILLED, NOT_FULFILLED = "Fulfilled", "NotFulfilled"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def instant(text: str) -> datetime:
    """An ISO 8601 time; one without a zone is UTC."""
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def readiness_process(order_id: str) -> str:
    """The Process AAS of an order's readiness task (D64 (4))."""
    return f"{order_id}ReadinessProcess"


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
class Goal:
    """When the order is done and when it is fulfilled (4.16 gap 6), above each unit's goal (the product's steps, then
    delivered; or rejected: D57). AllUnitsEnded (the default, D51 (6)): every unit it started ended, rejects count;
    GoodUnits: as many delivered as the quantity, more started for the rejects. ``max_reject_rate``: the share of
    rejected units above which it is not fulfilled. ``objective``: what the scheduler minimizes (Makespan, Tardiness)."""
    target: str = "AllUnitsEnded"
    max_reject_rate: float | None = None
    objective: str | None = None

    @classmethod
    def read(cls, data: dict | None) -> "Goal":
        data = data or {}
        if not isinstance(data, dict):
            raise OrderError(400, ["goal: a JSON object"])
        problems = [f"goal: unknown field {k}" for k in sorted(set(data) - {"target", "max_reject_rate", "objective"})]
        goal = cls(target=data.get("target") or "AllUnitsEnded", objective=data.get("objective") or None)
        if goal.target not in ("AllUnitsEnded", "GoodUnits"):
            problems.append(f"goal: target is AllUnitsEnded or GoodUnits, not {goal.target}")
        if goal.objective not in (None, "Makespan", "Tardiness"):
            problems.append(f"goal: objective is Makespan or Tardiness, not {goal.objective}")
        rate = data.get("max_reject_rate")
        if rate is not None:
            if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not 0 <= rate <= 1:
                problems.append("goal: max_reject_rate is a share, from 0 to 1")
            else:
                goal.max_reject_rate = float(rate)
        if problems:
            raise OrderError(400, problems)
        return goal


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
    due: str | None = None                # ISO 8601
    priority: int = 0
    instances: int = 0                    # units at once (bt-controller's horizon; 0: all, each in its turn)
    sampling: Sampling = field(default_factory=Sampling)
    goal: Goal = field(default_factory=Goal)
    state: str = CREATED
    reasons: list[str] = field(default_factory=list)      # why it was refused or aborted
    warnings: list[str] = field(default_factory=list)
    progress: dict = field(default_factory=dict)          # admitted, running, finished, failed; delivered, rejected
    history: list[dict] = field(default_factory=list)     # every change of state, with its time
    # The control recipe (4.16 gaps 4 and 9): a task per unit, from Scheduled on: index, line, sampled, status, and
    # once a backend reports them task, unit.
    tasks: list[dict] = field(default_factory=list)
    # Who can make it (D76), found when it is checked: {"steps": a verdict per step and resource (step, required, resource,
    # capability, eligible, reasons), "roles": each role of its Process AAS -> the instances that may fill it}.
    eligibility: dict = field(default_factory=dict)
    outcome: str | None = None            # once ended: Fulfilled or NotFulfilled against its goal (4.16 gap 6)
    late: bool | None = None              # once ended: whether after its due date
    # Its deviations (D66), oldest first: one per task of it that failed, the readiness task's among them: id, state (Open,
    # Approved, Closed), raisedAt, task, concerns; where known unit, node, capability, resource, check, callStatus, error,
    # message, invocation; once closed its closure: at, and closedWith (what put it right: the id of a recovery) or reason and
    # stillOpen (a person closed it); in an order from before D88 its own recovery.
    deviations: list[dict] = field(default_factory=list)
    # How the line was brought back for it (D88, ``recovering``), oldest first: id, requestedAt, units (unit, task, heldBy: where a
    # person confirmed each to be), leftOut, inPlace, parts (process, unit, steps, result), result (Waiting, Asked, Planning,
    # Planned, Impossible, Running, Succeeded, Failed, Declined), reasons and, as it goes, plannedAt, approvedAt, startedAt, endedAt.
    recoveries: list[dict] = field(default_factory=list)
    # The line it is made on (D85): the line configuration it asks for (its AAS id; none: the line as it stands), its place in
    # the queue, and what makes the line ready for it (``queueing``): configuration, process, steps, holds (module, material,
    # amount, unit), forecast (planned with orders still to run before it), plannedAt, result (NotNeeded, Planned, Impossible,
    # Approved, Running, Succeeded, Failed), reasons and, as it goes, approvedAt, startedAt, endedAt.
    configuration: str | None = None
    controller: str = BT                  # who runs it (D96)
    position: int | None = None
    changeover: dict = field(default_factory=dict)

    @property
    def id_short(self) -> str:
        return f"Order{self.number:04d}"

    def move(self, state: str, note: str = "") -> None:
        self.state = state
        self.history.append({"state": state, "at": now(), **({"note": note} if note else {})})

    def batches(self) -> list[str]:
        """What its tasks run under on the backend: the order itself, its readiness task's Process AAS (D64 (4)) and those of
        its recoveries' parts (D88), the ones a part that failed raised a deviation under among them."""
        recoveries = [(d.get("recovery") or {}).get("process") for d in self.deviations]
        recoveries += [p.get("process") for r in self.recoveries for p in r.get("parts") or []]
        recoveries += [p for d in self.deviations if (p := d["task"].split("/tasks/")[0]).startswith(f"{self.id}Recovery")]
        changeovers = [self.changeover.get("process"), *(d["task"].split("/tasks/")[0] for d in self.of_a_changeover())]
        return list(dict.fromkeys([self.id, readiness_process(self.id), *filter(None, recoveries), *filter(None, changeovers)]))

    def of_a_changeover(self) -> list[dict]:
        """Its deviations raised while the line was made ready for it (D85)."""
        return [d for d in self.deviations if d["task"].startswith(f"{self.id}Changeover")]

    def changeover_process(self) -> str:
        """The Process AAS of the next changeover planned for it: the last one's again where that has not run."""
        last = self.changeover
        if last.get("process") and not last.get("startedAt"):
            return last["process"]
        taken = [int(m[1]) for p in (last.get("process"), *(d["task"].split("/tasks/")[0] for d in self.of_a_changeover()))
                 if p and (m := re.fullmatch(re.escape(self.id) + r"Changeover(\d+)Process", p))]
        return f"{self.id}Changeover{max(taken, default=0) + 1:02d}Process"

    def recovery_processes(self):
        """The Process AASs of the parts of the next recovery planned: numbers after those that ran; of what was planned and did not
        run, nothing is kept."""
        ran = [p.get("process") for r in self.recoveries for p in r.get("parts") or [] if p["result"] != "Planned"]
        ran += [(d.get("recovery") or {}).get("process") for d in self.deviations] + [d["task"].split("/tasks/")[0] for d in self.deviations]
        taken = [int(m[1]) for p in ran if p and (m := re.fullmatch(re.escape(self.id) + r"Recovery(\d+)Process", p))]
        return (f"{self.id}Recovery{n:02d}Process" for n in count(max(taken, default=0) + 1))

    @property
    def recovery(self) -> dict:
        """The last recovery of the line for it; empty where there was none."""
        return self.recoveries[-1] if self.recoveries else {}

    def deviation(self, deviation_id: str) -> dict:
        found = next((d for d in self.deviations if d["id"] == deviation_id), None)
        if found is None:
            raise OrderError(404, [f"{self.id_short} has no deviation {deviation_id}"])
        return found

    def open_deviations(self) -> list[dict]:
        return [d for d in self.deviations if d["state"] != "Closed"]

    def units(self) -> list[dict]:
        """The order's units: its control recipe's tasks once scheduled, before that the units it will release, their
        index and whether they are sampled (D56 (3))."""
        if self.tasks:
            return sorted(self.tasks, key=lambda t: t["index"])
        return [{"index": i, "line": 0, "sampled": s} for i, s in enumerate(self.sampling.plan(self.quantity))]

    def schedule(self) -> None:
        """Write the control recipe: a task per unit, Scheduled (4.16 gaps 4 and 9). An order that goes on (D88) keeps what it has."""
        if not self.begun():
            self.tasks = [{**unit, "status": "Scheduled"} for unit in self.units()]

    def begun(self) -> int:
        """How many of its units were begun: the first of its tasks, in that order. What the backend counted, or the store has, where
        that is more: the backend may have been started again since."""
        return max(self.progress.get("admitted", 0), sum(bool(t.get("unit")) for t in self.tasks)) if self.tasks else 0

    def to_come(self) -> list[dict]:
        """The tasks of the units not begun yet."""
        return self.tasks[self.begun():]

    def batch(self, found: dict) -> int:
        """Which of its tasks is the first of the backend's batch ``found``: those before it are of the batches before (D88)."""
        if not any(h["state"] == INTERRUPTED for h in self.history):
            return 0
        if found.get("quantity"):
            return len(self.tasks) - found["quantity"]
        first = ((found.get("units") or [{}])[0]).get("unit")              # started again since, the backend has no batch
        return next((i for i, t in enumerate(self.tasks) if first and t.get("unit") == first), self.begun())

    def counted(self, found: dict, first: int) -> dict:
        """The counts of the backend's batch ``found`` with those of the batches before it, the tasks before ``first``."""
        before = [t["status"] for t in self.tasks[:first]]
        return {"admitted": len(before) + found["admitted"], "running": found["running"],
                "finished": sum(s in ("Finished", "Delivered", "Rejected") for s in before) + found["finished"],
                "failed": sum(s in ("Failed", "Aborted") for s in before) + found["failed"]}

    def mark(self, status: str, only: tuple[str, ...] = ("Scheduled",)) -> None:
        """Move the tasks still in one of ``only`` to ``status``: as far as the backend's counts tell, no further."""
        for task in self.tasks:
            if task["status"] in only:
                task["status"] = status

    def follow(self, units: list[dict], first: int = 0) -> None:
        """What each unit became, from the store (4.16 gap 8): the units of the backend's batch in the order it admitted them, each
        with its unit and task IRIs and its status (Running, or how it ended), onto the control recipe's tasks from ``first`` on in
        turn; and of the ended ones, how many were delivered and how many rejected."""
        for task, unit in zip(self.tasks[first:], units):
            task.update({k: unit[k] for k in ("unit", "task") if unit.get(k)}, status=unit["status"])
        ended = [t["status"] for t in self.tasks]
        self.progress = {**self.progress, "delivered": ended.count("Delivered"), "rejected": ended.count("Rejected")}

    def sorted_out(self, units: list[dict], about: set[str], first: int) -> None:
        """The backend's batch, from task ``first`` on, was stopped or ended early (D88): what became of each unit that did not end. One
        that had come to its end, but for its release, is done. One that still waits where units come from was not begun, nor was one
        that was stopped and left nothing in question (its task is none of ``about``): such a unit is made when the order goes on, after the
        others. Any other that was under way is not finished: Aborted."""
        now_, begun, to_come = {u["unit"]: u for u in units}, self.tasks[:first], []
        for i, task in enumerate(self.tasks[first:], first):
            unit, under_way = now_.get(task.get("unit")) or {}, task["status"] in ("Released", "Running")
            stopped = task["status"] == "Running" and bool(task.get("task"))
            if under_way and unit.get("placed"):
                task["status"] = unit["placed"]
            elif i >= self.begun() or unit.get("waiting") or (stopped and task["task"] not in about):
                to_come.append({k: v for k, v in task.items() if k not in ("unit", "task")} | {"status": "Scheduled"})
                continue
            elif under_way:
                task["status"] = "Aborted"
            begun.append(task)
        self.tasks = [*begun, *to_come]
        failed = sum(t["status"] in ("Failed", "Aborted") for t in begun)
        self.progress |= {"admitted": len(begun), "running": 0, "failed": failed, "finished": len(begun) - failed}
        if "delivered" in self.progress:
            self.progress |= {k.lower(): sum(t["status"] == k for t in begun) for k in ("Delivered", "Rejected")}

    def judge(self, at: str | None = None) -> None:
        """Whether the order, now ended, fulfilled its goal (4.16 gap 6), why not (into its reasons), and whether it was
        late. The delivered and rejected counts come from the store; without them the reject rate is not judged."""
        p, at = self.progress, at or now()
        why = []                          # an aborted order says why where it was aborted
        if p.get("failed"):
            why.append(f"{p['failed']} unit(s) failed: their trees did not end")
        if self.state != ABORTED and (ended := p.get("finished", 0) + p.get("failed", 0)) < self.quantity:
            why.append(f"stopped after {ended} of {self.quantity} units")
        known = "delivered" in p
        if self.goal.target == "GoodUnits":
            if not known:
                why.append("how many units were delivered is not known (no state store)")
            elif p["delivered"] < self.quantity:
                why.append(f"{p['delivered']} of {self.quantity} units delivered")
        if self.goal.max_reject_rate is not None:
            if not known:
                self.warnings.append("the reject rate is not judged: the rejects are not known (no state store)")
            elif p.get("finished") and p["rejected"] / p["finished"] > self.goal.max_reject_rate:
                why.append(f"{p['rejected']} of {p['finished']} units rejected, above the {self.goal.max_reject_rate:g} "
                           "the goal allows")
        self.outcome = NOT_FULFILLED if why or self.state == ABORTED else FULFILLED
        self.reasons += why
        self.late = instant(at) > instant(self.due) if self.due else None

    def body(self) -> dict:
        data = asdict(self)
        data["idShort"] = self.id_short
        data["sampled"] = sum(self.sampling.plan(self.quantity))
        return data

    @classmethod
    def load(cls, data: dict) -> "Order":
        data = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        data["sampling"] = Sampling(**data.get("sampling", {}))
        data["goal"] = Goal(**data.get("goal", {}))
        return cls(**data)


REQUEST = {"product", "quantity", "line", "process", "due", "priority", "instances", "sampling", "goal", "configuration", "controller"}   # no nests (D57)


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
    for name in ("line", "process", "due", "configuration"):
        if request.get(name) is not None and not isinstance(request[name], str):
            problems.append(f"{name}: a string")
    if request.get("controller") not in (None, BT, MAS):
        problems.append(f"controller: {BT} (bt-controller) or {MAS} (the agents)")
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
    try:
        goal = Goal.read(request.get("goal"))
    except OrderError as e:
        problems += e.reasons
        goal = Goal()
    if problems:
        raise OrderError(400, problems)
    order = Order(number=number, id=order_id, product=product, quantity=quantity, sampling=sampling, goal=goal,
                  **{k: request.get(k) or None for k in ("line", "process", "due", "configuration")},
                  priority=request.get("priority", 0), instances=request.get("instances", 0), controller=request.get("controller") or BT)
    order.move(CREATED)
    return order
