"""The specification of a line program: a whole line controlled by one IEC 61499 program (``modgen.line``).

It says which modules stand at which docks of the planar table, how many shuttles run, and what every unit goes through: a
flow of steps, each with what comes after it, by its outcome where it has several. Nobody has to write it: ``modgen.lineaas``
makes it from the line's AASs, its configuration and the product's process graph. What a step's skill takes and gives is
read from the module's own specification, as for a combined module.

    line: Line
    table: {endpoints: {pc: "opc.tcp://localhost:4850"}, shuttles: 3, parking: {Waiting1: [600, 600, 0], ...}}
    stations:
      Filling: {module: filling, endpoints: {pc: "opc.tcp://localhost:4841"}, dock: [60, 360, 90]}
      Unloading: {module: unloading, ..., counts: {Slot: 25}}       # a parameter that counts the units, 1 to 25 and again
    process:                     # the first step begins a unit; without next or outcomes the one below follows
      - {step: Filling, skill: Filling, stations: [Filling], with: {Volume: 2, InsertPosition: 40}, failed: Rejecting,
         outcomes: {InTolerance: {result: FillWeight, least: 1.9, most: 2.1, next: Stoppering}, OutOfTolerance: {next: Rejecting}}}
      - {step: Stoppering, stations: [Stoppering, Stoppering2], failed: Rejecting}
      - {step: Unloading, stations: [Unloading], next: good}
      - {step: Rejecting, stations: [Rejecting], next: rejected}
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from pydantic import Field, field_validator, model_validator
import yaml

from .spec import DURATION, Model, ModuleSpec, Parameter, Target, load

NAME = r"^[A-Za-z][A-Za-z0-9]*$"
MOST = 4                                    # shuttles, and stations of one kind, that a pool has places for
VALUES = 4                                  # parameters a step hands to its skill, and results it gets back, at most
RESERVED = {"Home", "MakeBatch", "Occupation", "Module", "Unit", "Shuttle", "Park", "AllTaken", "AllGiven"}
ENDS = ("good", "rejected")                 # where a unit's way ends
Dock = tuple[float, float, float]           # where a shuttle stands there: x and y in mm, turned by, in degrees


class Endpoints(Model):
    """Something the line reaches over OPC UA, on each target."""
    endpoints: dict[str, str]

    @field_validator("endpoints")
    @classmethod
    def opc_tcp(cls, value):
        for target, endpoint in value.items():
            if not re.fullmatch(r"opc\.tcp://[^/#;\]\s]+:\d+", endpoint):
                raise ValueError(f"{target}: {endpoint} is not opc.tcp://<host>:<port>")
        return value


class Table(Endpoints):
    """The planar table: one controller serves every shuttle as a module ``<root><number>`` (planar-controller)."""
    root: str = Field(default="/Objects/2:PlanarShuttle", pattern=r"^(/([0-9]+:)?[A-Za-z][A-Za-z0-9_]*)+$")
    shuttles: int = Field(ge=1, le=MOST)
    parking: dict[str, Dock]                # where shuttles wait before the first and after the last unit


class Station(Endpoints):
    """A module of the line and where shuttles stand at it."""
    module: str                             # its specification: a name for modgen.spec_file (filling, stoppering-2)
    dock: Dock
    take_timeout: str = Field(default="90s", pattern=DURATION)
    # Parameters of its skill that count the units, from 1 to so many and again: the slot of its nest. They are the
    # module's, not the process's.
    counts: dict[str, int] = {}


class Outcome(Model):
    """What may come out of a step, and what is next then. It holds when ``result`` of the skill lies between ``least`` and
    ``most`` (a BOOL is 1 or 0); the last outcome of a step has no condition: it holds when none before it does."""
    result: str | None = None
    least: float | None = None
    most: float | None = None
    next: str

    @property
    def conditional(self) -> bool:
        return self.result is not None


class LineStep(Model):
    """One step of a unit: a skill, and the stations that can do it (the next free one does)."""
    step: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+)*$")
    skill: str = ""                         # default: the step's name
    stations: list[str] = Field(min_length=1, max_length=MOST)
    with_: dict[str, float] = Field(default={}, alias="with")          # the skill's parameters; the others keep their defaults
    next: str | None = None                 # the step after it, or how the unit ends (ENDS); default: the step below it, good after the last
    outcomes: dict[str, Outcome] = {}       # ... or by what came out of it, asked in this order
    # The step after its skill failed. None: only a person can tell what stands on the shuttle now, which keeps its place.
    failed: str | None = None
    landed: bool = False                    # the shuttle stands on the table meanwhile, so that the unit rests on the module's support
    refines: str = ""                       # the step of the product it carries out

    @model_validator(mode="before")
    @classmethod
    def named(cls, data):
        return {**data, "skill": data.get("skill") or data.get("step", "")}

    @property
    def follow(self) -> list[str]:
        """What may come after it."""
        return list(dict.fromkeys([o.next for o in self.outcomes.values()] or [self.next]))


@dataclass(frozen=True)
class Pool:
    """Stations that do the same skill, shared by every step that needs one of them."""
    name: str
    skill: str
    stations: tuple[str, ...]


class LineSpec(Model):
    """A line program."""
    line: str = Field(pattern=NAME)
    project: str
    package: str = Field(pattern=r"^[a-z][a-z0-9]*$")
    description: str = ""
    follows: str = ""                       # the process it carries out: the Process AAS it was made from
    opcua_root: str = Field(pattern=r"^(/[A-Za-z][A-Za-z0-9_]*)+$")
    # Stopping lets the units under way end first: as long as that may take.
    stop_timeout: str = Field(default="600s", pattern=DURATION)
    targets: dict[str, Target] = Field(min_length=1)
    table: Table
    stations: dict[str, Station]
    quantity: Parameter = Parameter(minimum=1, maximum=1000, default=1, description="How many units to make")
    process: list[LineStep] = Field(min_length=1)
    modules: dict[str, ModuleSpec] = Field(default={}, exclude=True)      # station -> its module's own specification

    def step(self, name: str) -> LineStep:
        return next(s for s in self.process if s.step == name)

    @property
    def way(self) -> list[LineStep]:
        """The steps of a unit when everything goes well, in order."""
        found, at = [], self.process[0].step
        while at not in ENDS:
            found.append(self.step(at))
            at = found[-1].follow[0]
        return found

    @property
    def pools(self) -> list[Pool]:
        """The stations by the skill they do, in the order of the process."""
        found: dict[tuple, Pool] = {}
        for step in self.process:
            key = (step.skill, tuple(step.stations))
            if key not in found:
                same = sum(p.skill == step.skill for p in found.values())
                found[key] = Pool(f"{step.skill}{same + 1 if same else ''}", *key)
        return list(found.values())

    def pool(self, step: LineStep) -> Pool:
        return next(p for p in self.pools if (p.skill, p.stations) == (step.skill, tuple(step.stations)))

    @property
    def makes_room(self) -> set[str]:
        """The steps for which a shuttle that has to wait leaves the dock it is at and goes to its waiting place. Shuttles that
        wait for a dock while they hold one can lock each other in if they wait in a circle, so every circle is broken at one
        step: the first (after unloading a shuttle comes back to loading), and one that leads back to an earlier station."""
        first, *others = self.in_order()
        before: dict[Pool, set[Pool]] = {}          # pool -> where a shuttle that waits for it may stand

        def leads(a: Pool, z: Pool) -> bool:
            return a == z or any(leads(a, y) for y in before.get(z, ()))
        found = {first.step}
        for step in others:
            to = self.pool(step)
            stands = {self.pool(s) for s in self.process if step.step in (*s.follow, s.failed)} - {to}
            if any(leads(to, a) for a in stands):
                found.add(step.step)
            else:
                before.setdefault(to, set()).update(stands)
        return found

    def in_order(self) -> list[LineStep]:
        """The steps, each after all that lead to it."""
        found, todo = [], list(self.process)
        while todo:
            after = {n for s in todo for n in (*s.follow, s.failed)}
            ready = next(s for s in todo if s.step not in after)
            todo.remove(ready)
            found.append(ready)
        return found

    def parameters(self, pool: Pool) -> dict[str, Parameter]:
        return self.offered(pool.stations[0], pool.skill).parameters

    def results(self, pool: Pool) -> dict[str, dict]:
        """The skill's results with their type."""
        spec = self.modules[pool.stations[0]]
        return {r: spec.outcome(pool.skill, r) for r in self.offered(pool.stations[0], pool.skill).results}

    def counted(self, skill: str) -> list[str]:
        """The parameters of a skill that some station of it counts itself."""
        its = [self.stations[s].counts for p in self.pools if p.skill == skill for s in p.stations]
        return [n for n in self.parameters(next(p for p in self.pools if p.skill == skill)) if any(n in c for c in its)]

    def offered(self, station: str, skill: str):
        spec = self.modules[station]
        found = spec.composites.get(skill) or spec.skills.get(skill)
        if found is None or not found.offered:
            raise ValueError(f"{station}: {spec.module} offers no skill {skill}")
        return found

    @model_validator(mode="after")
    def fits(self):
        """Every name leads somewhere, a unit's way ends, and the stations of a step are alike."""
        names = [s.step for s in self.process]
        if doubled := sorted({n for n in names if names.count(n) > 1} | set(names) & (RESERVED | set(ENDS)) | set(self.stations) & RESERVED):
            raise ValueError(f"process: {', '.join(doubled)} is taken or used twice")
        for step, below in zip(self.process, [*names[1:], ENDS[0]]):
            if step.next is None and not step.outcomes:
                step.next = below
        self.leads_on(set(names))
        used = {s for step in self.process for s in step.stations}
        if unknown := sorted(used - set(self.stations)):
            raise ValueError(f"process: no station {', '.join(unknown)}")
        if idle := sorted(set(self.stations) - used):
            raise ValueError(f"stations: {', '.join(idle)} has nothing to do")
        if wrong := sorted({s for s in self.stations if sum(s in p.stations for p in self.pools) > 1}):
            raise ValueError(f"stations: {', '.join(wrong)} must do one skill, for the same stations at every step")
        for target in self.targets:
            for name, there in [("table", self.table), *self.stations.items()]:
                if target not in there.endpoints:
                    raise ValueError(f"{name}: no endpoint for the target {target}")
        if len(self.table.parking) < self.table.shuttles:
            raise ValueError("table: every shuttle needs a parking place of its own")
        if clash := sorted(set(self.table.parking) & set(self.stations)):
            raise ValueError(f"table: {', '.join(clash)} is a station")
        for skill in {p.skill: p for p in self.pools}:
            self.alike(Pool(skill, skill, tuple(s for p in self.pools if p.skill == skill for s in p.stations)))
        for step in self.process:
            self.values_fit(step)
        return self

    def leads_on(self, names: set[str]):
        """Where the steps lead: to steps there are, forwards only, each reached."""
        for step in self.process:
            if step.outcomes and step.next is not None:
                raise ValueError(f"{step.step}: either next or outcomes")
            for to in (*step.follow, step.failed):
                if to is not None and to not in names | set(ENDS):
                    raise ValueError(f"{step.step}: no step {to}")
            if step.failed in ENDS:
                raise ValueError(f"{step.step}.failed: a step, or none")
            *asked, last = step.outcomes.values() or [None]
            if last is not None and (last.conditional or not all(o.conditional and (o.least, o.most) != (None, None) for o in asked)):
                raise ValueError(f"{step.step}.outcomes: each but the last says of which result, from least to most; the last holds otherwise")
        after = {s.step: [t for t in (*s.follow, s.failed) if t in names] for s in self.process}
        state: dict[str, int] = {}

        def visit(at: str):
            state[at] = 1
            for to in after[at]:
                if state.get(to) == 1:
                    raise ValueError(f"process: {at} leads back to {to}: a unit goes forwards only")
                if to not in state:
                    visit(to)
            state[at] = 2
        visit(self.process[0].step)
        if missed := [s.step for s in self.process if s.step not in state]:
            raise ValueError(f"process: nothing leads to {', '.join(missed)}")

    def alike(self, pool: Pool):
        """All stations of a skill offer the same one, and it fits into the channels."""
        of = {n: (p.type, p.minimum, p.maximum) for n, p in self.parameters(pool).items()}
        for other in pool.stations[1:]:
            its = self.offered(other, pool.skill)
            if {n: (p.type, p.minimum, p.maximum) for n, p in its.parameters.items()} != of or set(its.results) != set(self.results(pool)):
                raise ValueError(f"{pool.name}: {pool.skill} is another skill at {other} than at {pool.stations[0]}")
        if len(of) > VALUES or len(self.results(pool)) > VALUES:
            raise ValueError(f"{pool.name}: {pool.skill} has more than {VALUES} parameters or results")
        for station in pool.stations:
            if unknown := sorted(set(self.stations[station].counts) - set(of)):
                raise ValueError(f"{station}.counts: {pool.skill} has no parameter {', '.join(unknown)}")

    def values_fit(self, step: LineStep):
        pool = self.pool(step)
        its, results = self.parameters(pool), self.results(pool)
        for name, value in step.with_.items():
            if name not in its:
                raise ValueError(f"{step.step}: {step.skill} has no parameter {name}")
            low, high = its[name].minimum, its[name].maximum
            if (low is not None and value < low) or (high is not None and value > high):
                raise ValueError(f"{step.step}: {name} = {value:g} is not from {low:g} to {high:g}, as {step.skill} takes it")
        for name, outcome in step.outcomes.items():
            if not re.fullmatch(NAME, name):
                raise ValueError(f"{step.step}.outcomes: {name} is no name")
            if outcome.conditional and outcome.result not in results:
                raise ValueError(f"{step.step}.{name}: {outcome.result} is no result of {step.skill}")


def load_line(path: Path) -> LineSpec:
    """The line program's specification at ``path``, its modules' specifications read beside it."""
    return line_spec(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def line_spec(data: dict) -> LineSpec:
    """The specification ``data`` holds, its modules' specifications read."""
    from . import spec_file

    modules = {name: load(spec_file(given["module"])) for name, given in (data.get("stations") or {}).items()}
    return LineSpec.model_validate({**data, "modules": modules})
