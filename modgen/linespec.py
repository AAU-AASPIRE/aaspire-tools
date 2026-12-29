"""The specification of a line program: a whole line controlled by one IEC 61499 program (``modgen.line``).

It says which modules stand at which docks of the planar table, how many shuttles run, and the steps every unit goes
through. What a step's skill takes and gives is read from the module's own specification, as for a combined module.

    line: Line
    table: {endpoints: {pc: "opc.tcp://localhost:4850"}, shuttles: 3, parking: {ParkA: [600, 600, 0], ...}}
    stations:
      Filling: {module: filling, endpoints: {pc: "opc.tcp://localhost:4841"}, dock: [60, 360, 90]}
    batch:                       # parameters of the skill MakeBatch besides Quantity
      Volume: {unit: mL, minimum: 0.5, maximum: 10.0, default: 1.0}
    process:                     # in the order a unit goes through them
      - {step: Filling, stations: [Filling], with: {Volume: Volume, InsertPosition: 40}}
      - {step: Stoppering, stations: [Stoppering, Stoppering2]}
      - {step: Inspection, stations: [Inspection], passes: Passed}
    reject: {step: Rejecting, stations: [Rejecting]}
"""
from __future__ import annotations

from pathlib import Path
import re

from pydantic import Field, field_validator, model_validator
import yaml

from .spec import DURATION, Model, ModuleSpec, Parameter, Target, load

NAME = r"^[A-Za-z][A-Za-z0-9]*$"
MOST = 4                                    # shuttles, and stations of one step, that a pool has places for
RESERVED = {"MakeBatch", "Occupation", "Module", "Unit", "Shuttle", "Parking", "AllTaken", "AllGiven"}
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


class Cycle(Model):
    """A value that counts the units from 1 to ``cycle`` and begins again: the slot of a nest."""
    cycle: int = Field(ge=1)


class LineStep(Model):
    """One step of every unit: a skill, and the stations that can do it (the next free one does)."""
    step: str = Field(pattern=NAME)
    skill: str = ""                         # default: the step's name
    stations: list[str] = Field(min_length=1, max_length=MOST)
    # The skill's parameters: a number, a parameter of the batch by its name, or a count of the units. The others keep
    # their defaults.
    with_: dict[str, float | str | Cycle] = Field(default={}, alias="with")
    # When a unit passed: a condition in ST over the skill's results and the batch's parameters. Default: always.
    passes: str | None = None

    @model_validator(mode="before")
    @classmethod
    def named(cls, data):
        return {**data, "skill": data.get("skill") or data.get("step", "")}


class LineSpec(Model):
    """A line program."""
    line: str = Field(pattern=NAME)
    project: str
    package: str = Field(pattern=r"^[a-z][a-z0-9]*$")
    description: str = ""
    opcua_root: str = Field(pattern=r"^(/[A-Za-z][A-Za-z0-9_]*)+$")
    # Stopping lets the units under way end first: as long as that may take.
    stop_timeout: str = Field(default="600s", pattern=DURATION)
    targets: dict[str, Target] = Field(min_length=1)
    table: Table
    stations: dict[str, Station]
    quantity: Parameter = Parameter(minimum=1, maximum=1000, default=1, description="How many units to make")
    batch: dict[str, Parameter] = {}
    process: list[LineStep] = Field(min_length=2)
    reject: LineStep
    modules: dict[str, ModuleSpec] = Field(default={}, exclude=True)      # station -> its module's own specification

    @property
    def steps(self) -> list[LineStep]:
        """Every step a station does, the reject last."""
        return [*self.process, self.reject]

    def station_spec(self, step: LineStep) -> ModuleSpec:
        """The module specification the step's skill is read from (its stations offer the same)."""
        return self.modules[step.stations[0]]

    def parameters(self, step: LineStep) -> dict[str, Parameter]:
        return self.offered(step.stations[0], step.skill).parameters

    def results(self, step: LineStep) -> dict[str, dict]:
        """The skill's results with their type."""
        spec = self.station_spec(step)
        return {r: spec.outcome(step.skill, r) for r in self.offered(step.stations[0], step.skill).results}

    def offered(self, station: str, skill: str):
        spec = self.modules[station]
        found = spec.composites.get(skill) or spec.skills.get(skill)
        if found is None or not found.offered:
            raise ValueError(f"{station}: {spec.module} offers no skill {skill}")
        return found

    @model_validator(mode="after")
    def fits(self):
        """Every name leads somewhere, a step's stations are alike, and the shuttles cannot lock each other in."""
        names = [s.step for s in self.steps]
        if doubled := sorted({n for n in names if names.count(n) > 1} | set(names) & RESERVED | set(self.stations) & RESERVED):
            raise ValueError(f"process: {', '.join(doubled)} is taken or used twice")
        used = [s for step in self.steps for s in step.stations]
        if unknown := sorted(set(used) - set(self.stations)):
            raise ValueError(f"process: no station {', '.join(unknown)}")
        if wrong := sorted({s for s in self.stations if used.count(s) != 1}):
            raise ValueError(f"stations: {', '.join(wrong)} must do one step, not none or several")
        for target in self.targets:
            for name, there in [("table", self.table), *self.stations.items()]:
                if target not in there.endpoints:
                    raise ValueError(f"{name}: no endpoint for the target {target}")
        if len(self.table.parking) < self.table.shuttles:
            raise ValueError("table: every shuttle needs a parking place of its own")
        if len(self.table.parking) > MOST:
            raise ValueError(f"table: at most {MOST} parking places")
        if clash := sorted(set(self.table.parking) & set(self.stations)):
            raise ValueError(f"table: {', '.join(clash)} is a station")
        # A shuttle keeps its dock until the next step has one for it. With a dock to spare one can always go on.
        docks = len({s for step in self.process for s in step.stations})
        if self.table.shuttles >= docks:
            raise ValueError(f"table: {self.table.shuttles} shuttles for {docks} docks can lock each other in")
        for step in self.steps:
            of = {n: (p.type, p.minimum, p.maximum) for n, p in self.parameters(step).items()}
            for other in step.stations[1:]:
                its = self.offered(other, step.skill)
                if {n: (p.type, p.minimum, p.maximum) for n, p in its.parameters.items()} != of or set(its.results) != set(self.results(step)):
                    raise ValueError(f"{step.step}: {step.skill} is another skill at {other} than at {step.stations[0]}")
            for name, value in step.with_.items():
                if name not in of:
                    raise ValueError(f"{step.step}: {step.skill} has no parameter {name}")
                if isinstance(value, str) and value not in self.batch:
                    raise ValueError(f"{step.step}.{name}: the batch has no parameter {value}")
            known = set(self.results(step)) | set(self.batch) | {"AND", "OR", "NOT", "ABS", "TRUE", "FALSE"}
            words = set(re.findall(r"[A-Za-z_]\w*", step.passes or ""))
            if words - known:
                raise ValueError(f"{step.step}.passes: {', '.join(sorted(words - known))} is no result of {step.skill} "
                                 "and no parameter of the batch")
        return self


def load_line(path: Path) -> LineSpec:
    """The line program's specification at ``path``, its modules' specifications read beside it."""
    from . import spec_file

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    modules = {name: load(spec_file(given["module"])) for name, given in (data.get("stations") or {}).items()}
    return LineSpec.model_validate({**data, "modules": modules})
