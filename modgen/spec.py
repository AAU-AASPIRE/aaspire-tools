"""Module specification: the single source from which a module's 4diac types and system are generated.

A module has
- equipment IO: the only owners of IO points, each with a command table (commands may run in
  timed phases, e.g. a start boost or a brake pulse, and may take an argument such as an angle);
- skill primitives: one equipment command until a sensor condition (``postcondition``) or a time
  (``after``) says done, with parameters, contract and timeout;
- module level skills (composites): a flow of skill instances with its own parameters, and an
  optional stop flow. A flow runs its steps one after the other; a parallel block runs branches at
  once, a decision one of two branches by a condition on a parameter or an earlier step's result
  (rule set 2 of the module rules);
- procedures the module state manager runs while Resetting and Stopping;
- the capabilities it offers (for its AAS), each realized by an offered skill.

Validation is fail-closed: every name an expression uses must be a signal of the skill's
equipment or one of its parameters, and every step must name a known skill.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Iterator, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import binding
from .components import read_spec

IDENT = r"^[A-Za-z][A-Za-z0-9_]*$"
Ident = Field(pattern=IDENT)
# ST words allowed in contract expressions besides signals and parameters.
ST_WORDS = {"AND", "OR", "XOR", "NOT", "TRUE", "FALSE", "MOD", "ABS"}
NUMERIC = {"LREAL", "REAL", "INT", "DINT", "UINT", "UDINT", "USINT"}
DURATION = r"^\d+(ms|s)$"
# PackML unit modes a client may start a skill in (``modes``): every one unless the spec says fewer, e.g. a
# cleaning or calibration skill only in Maintenance, a jog only in Manual (modgen.library.UNIT_MODES).
MODE = Literal["Production", "Maintenance", "Manual"]
MODES = ("Production", "Maintenance", "Manual")


def mode_mask(modes) -> int:
    """A skill's ``modes`` as the mask SKILL_Gate checks: Production 1, Maintenance 2, Manual 4."""
    return sum(1 << MODES.index(m) for m in set(modes))


def modes_of(mask: int) -> list[str]:
    """The modes a mask (``mode_mask``) names, in the order of ``MODES``."""
    return [m for i, m in enumerate(MODES) if int(mask) >> i & 1]


# Procedures the module state manager runs (the acting states of PackML it uses).
PROCEDURES = Literal["Resetting", "Stopping"]
# Blocks and pins of a module level skill's subapp (IEC names are case-insensitive).
RESERVED = {"CONTROL", "UASTART", "PUBPARAMS", "PUBRESULTS", "RELEASE", "EXECUTE", "STOP", "INIT", "INITO"}
# The names of a skill primitive's contract (SC_<Skill>) and its block's own inputs: no parameter may take one.
CONTRACT = {"PRE", "POST", "INV", "TIMED", "RUNTIME", "COMMAND", "ARG", "STOPCOMMAND", "TIMEOUT", "UAROOT", "UAPATH",
            "IDPARAMS", "IDRESULTS", "MODULE", "UAENABLE", "METHODS", "HOLDER", "RELEASEAFTER", "STATE", "ERRORID",
            "MODES"}
# The further inputs of a member's skill's block.
MEMBER_PINS = {"ENDPOINT", "MEMBERROOT", "SKILLPATH", "MEMBERSESSION"}
# What an equipment item with a position adds itself: where it is, whether that is known (it has
# been at its home switch) and whether a move is under way; and the command that moves it to its argument.
ACTUAL, HOMED, MOVING, MOVE = "ActualPosition", "Homed", "Moving", "MoveTo"


class Model(BaseModel):
    """Strict base model: unknown keys are errors."""
    model_config = ConfigDict(extra="forbid", frozen=True)


def names(expr: str) -> set[str]:
    """Identifiers used in an ST expression."""
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr))


def ms(duration: str) -> int:
    """Milliseconds of ``200ms`` or ``2s``."""
    value = int(re.match(r"\d+", duration).group())
    return value if duration.endswith("ms") else value * 1000


class Gpio(Model):
    """One line of a Linux GPIO chip (/dev/gpiochip<chip>); on a Raspberry Pi 4 chip 0, BCM numbering."""
    line: int = Field(ge=0)
    chip: int = Field(default=0, ge=0)
    bias: Literal["none", "pull_up", "pull_down"] = "none"
    active_low: bool = False      # e.g. a switch to GND with pull-up: closed reads TRUE


class Pwm(Model):
    """One Linux PWM channel (/sys/class/pwm/pwmchip<chip>/pwm<channel>)."""
    channel: int = Field(ge=0)
    chip: int = Field(default=0, ge=0)
    period_ns: int = Field(default=1_000_000, gt=0)   # 1 kHz for motor drivers; 20 ms for servos


def line_only(value):
    """``gpio: 17`` is short for ``gpio: {line: 17}``."""
    return {"line": value} if isinstance(value, int) else value


class Input(Model):
    """Sensor of an equipment item: a digital (BOOL) or analog (LREAL) input."""
    type: Literal["BOOL", "LREAL"] = "BOOL"
    modbus: str | None = Field(default=None, pattern=r"^[di]\d+$")   # d<n> discrete input, i<n> input register
    gpio: Gpio | None = None                                          # digital inputs only
    # A variable of the device by name, for modpy's drivers (a KRL global over the C3 Bridge; a
    # gripper's message name: True once it was the last sent and has settled).
    var: str | None = None
    scale: float = 1.0                                                # analog: engineering value per raw count
    sim: float | bool = 0                                             # value when simulated (backend sim)
    unit: str | None = None
    computed: bool = False            # worked out by the equipment itself (its position): no IO point
    meaning: str | None = None        # what the signal means: a lab term's local name or an IRI (a primitive's Conditions read it)

    short_gpio = field_validator("gpio", mode="before")(line_only)

    @model_validator(mode="after")
    def kinds(self):
        """Digital inputs read discrete inputs, analog inputs read registers; GPIO lines are digital."""
        if self.computed and (self.modbus or self.gpio):
            raise ValueError("A computed signal has no IO point")
        if self.modbus and (self.type == "BOOL") != self.modbus.startswith("d"):
            raise ValueError("BOOL inputs use d<n>, LREAL inputs i<n>")
        if self.gpio and self.type != "BOOL":
            raise ValueError("A GPIO line is digital: only BOOL inputs can use one")
        return self


class Output(Model):
    """Actuator output: digital (coil or GPIO line) or analog (holding register or PWM channel).

    Analog outputs are written as a raw word: ``raw = bias + value * gain``, clamped to 0..65535
    (PWM: the fraction of the period; e.g. duty 0..255 with gain 257).
    """
    type: Literal["BOOL", "LREAL"] = "BOOL"
    modbus: str | None = Field(default=None, pattern=r"^[ch]\d+$")  # c<n> coil, h<n> holding register
    gpio: Gpio | None = None
    pwm: Pwm | None = None
    var: str | None = None             # a variable of the device by name (modpy's drivers; see Input)
    gain: float = 1.0
    bias: float = 0.0
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None

    short_gpio = field_validator("gpio", mode="before")(line_only)

    @model_validator(mode="after")
    def kinds(self):
        """Digital outputs use coils and GPIO lines, analog ones holding registers and PWM channels."""
        if self.modbus and (self.type == "BOOL") != self.modbus.startswith("c"):
            raise ValueError("BOOL outputs use c<n>, LREAL outputs h<n>")
        if self.gpio and self.type != "BOOL":
            raise ValueError("A GPIO line is digital: only BOOL outputs can use one")
        if self.pwm and self.type != "LREAL":
            raise ValueError("A PWM channel is analog: only LREAL outputs can use one")
        return self


class Phase(Model):
    """Output values of one command phase; outputs not listed are off (0). ``for``: phase duration."""
    model_config = ConfigDict(extra="allow", frozen=True, populate_by_name=True)
    duration: str | None = Field(default=None, alias="for", pattern=DURATION)

    def values(self) -> dict[str, bool | float | str]:
        """Output name -> value (bool, number or ``Arg``, the command's argument)."""
        return dict(self.model_extra or {})


def phases(value):
    """A command is a phase, a list of phases, or (short) a list of the BOOL outputs switched on."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return [{v: True for v in value}]
    return value


class Position(Model):
    """An axis whose position the controller keeps itself, as a 3D printer does: a stepper motor
    moves at a known speed while a command is on, and a limit switch says where home is.

    The item then has the signals ``ActualPosition``, ``Homed`` (the position is known: it has been
    at the switch) and ``Moving``, and the command ``MoveTo``, which takes a position as its
    argument: the item drives towards it (``increase`` or ``decrease``, by where it is), stops after
    the time the distance takes, and is there. A move that is cut short leaves the position the
    elapsed time gives.

    Counted (``steps_per_unit``): the step pulses come from a PWM channel (one output of the item has a
    ``pwm``), one per period, and the channel counts them (forte-patches 0010). A move then gives the
    channel its number of steps (the LREAL output ``budget``), the channel stops by itself after them,
    and the position is the steps counted (the LREAL input ``steps``, modulo 65536) over
    ``steps_per_unit``, also of a move cut short. ``speed`` follows from the step rate and need not be
    given; the time of a move only bounds it.
    """
    unit: str = "mm"
    speed: float | None = Field(default=None, gt=0)   # units per second while ``increase`` or ``decrease`` is on
    steps_per_unit: float | None = Field(default=None, gt=0)   # step pulses per unit: the position counted
    steps: str | None = None              # counted: LREAL input, the steps the channel made (mod 65536)
    budget: str | None = None             # counted: LREAL output, the steps of a move
    increase: str                         # command that moves away from home
    decrease: str                         # command that moves towards home
    home: str                             # BOOL input: the limit switch
    home_at: float = 0.0                  # the position at the switch
    minimum: float = 0.0
    maximum: float
    hold: str | None = None               # command when a move has ended (default: the safe command)


class Location(Model):
    """Where a part or a point is in its parent's frame (ARSO 0.12, AutomationML's Frame attribute):
    a translation in mm and rotations in degrees about the parent's axes."""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    rz: float = 0.0


class Point(Model):
    """A point of interest of the module: where a shuttle stands to be served, where a robot picks;
    its meaning in the lab's vocabulary (TransferPoint, ProcessingPoint, PickPoint, PlacePoint) and
    where it is in the module's frame."""
    meaning: str = Ident
    location: Location = Location()
    description: str = ""


class Equipment(Model):
    """Physical equipment item: sole owner of its IO points and of the command table."""
    description: str = ""
    # What kind of component it is (LinearAxis): items of one kind offer the same skills, in any module.
    kind: str | None = Field(default=None, pattern=IDENT)
    inputs: dict[str, Input] = Field(default_factory=dict)
    outputs: dict[str, Output] = Field(default_factory=dict)
    # Command name -> phases; the first command is the safe state (all off).
    commands: dict[str, list[Phase]]
    position: Position | None = None
    location: Location | None = None           # where the item is in the module (its AAS; not the generator's)
    sim: dict = Field(default_factory=dict)   # kinematics for cell/sim/module_sim.py (not used by the generator)
    # How modpy reaches the device when it runs live: {c3bridge: {host, port}} for a KUKA controller,
    # {tcp: {host, port, messages: {<output>: <text>}, settle}} for a gripper's ESP32 (modpy.devices),
    # {camera: {source, width, height}} for a USB camera (modpy.camera).
    device: dict = Field(default_factory=dict)

    short_commands = field_validator("commands", mode="before")(
        classmethod(lambda cls, v: {k: phases(c) for k, c in v.items()}))

    @model_validator(mode="before")
    @classmethod
    def positioned(cls, data):
        """An item with a position gets its position signals and the move command."""
        if not isinstance(data, dict) or not data.get("position"):
            return data
        unit = data["position"].get("unit", "mm") if isinstance(data["position"], dict) else data["position"].unit
        inputs, commands = dict(data.get("inputs") or {}), dict(data.get("commands") or {})
        if taken := {ACTUAL, HOMED, MOVING} & set(inputs) | {MOVE} & set(commands):
            raise ValueError(f"An item with a position has these itself: {sorted(taken)}")
        inputs.update({ACTUAL: {"type": "LREAL", "unit": unit, "computed": True},
                       HOMED: {"computed": True}, MOVING: {"computed": True}})
        commands[MOVE] = {}
        position = data["position"]
        if isinstance(position, dict) and position.get("steps_per_unit") and position.get("speed") is None:
            # Counted: the speed is the step rate over the steps per unit.
            periods = [o["pwm"].get("period_ns", 1_000_000) for o in (data.get("outputs") or {}).values()
                       if isinstance(o, dict) and isinstance(o.get("pwm"), dict)]
            if len(periods) == 1:
                position = {**position, "speed": 1e9 / periods[0] / position["steps_per_unit"]}
        return {**data, "inputs": inputs, "commands": commands, "position": position}

    def step_output(self) -> str | None:
        """The output whose PWM channel gives the step pulses of a counted position."""
        if self.position is None or self.position.steps_per_unit is None:
            return None
        return next(o for o, x in self.outputs.items() if x.pwm is not None)

    def step_rate(self) -> float:
        """Step pulses per second of a counted position: its PWM channel's frequency."""
        return 1e9 / self.outputs[self.step_output()].pwm.period_ns

    @model_validator(mode="after")
    def check(self):
        """Names are identifiers; commands only set declared outputs with fitting values; the first is all-off."""
        for name in [*self.inputs, *self.outputs, *self.commands]:
            if not re.match(IDENT, name):
                raise ValueError(f"Not an identifier: {name}")
        if any(i.computed for i in self.inputs.values()) != (self.position is not None):
            raise ValueError("Only an item with a position has computed signals")
        if (pos := self.position) is not None:
            for command in filter(None, [pos.increase, pos.decrease, pos.hold]):
                held = self.commands.get(command)
                if command == MOVE or held is None or len(held) != 1:
                    raise ValueError(f"position: {command} is not a command of one phase")
            if not self.commands[pos.increase][0].values() or not self.commands[pos.decrease][0].values():
                raise ValueError("position: increase and decrease have to drive the item")
            switch = self.inputs.get(pos.home)
            if switch is None or switch.type != "BOOL" or switch.computed:
                raise ValueError(f"position: {pos.home} is not a digital input")
            if not pos.minimum <= pos.home_at <= pos.maximum or pos.minimum >= pos.maximum:
                raise ValueError("position: minimum <= home_at <= maximum, and a range to move in")
            if taken := {"Move", "Goal"} & set(self.outputs):
                raise ValueError(f"position: output names taken by the move command {sorted(taken)}")
            if pos.speed is None:
                raise ValueError("position: a speed, or steps_per_unit with one PWM output (the step pulses)")
            if pos.steps_per_unit is not None:
                pwms = [o for o, x in self.outputs.items() if x.pwm is not None]
                if len(pwms) != 1:
                    raise ValueError(f"position: steps_per_unit needs one PWM output for the step pulses, not {pwms}")
                steps, budget = self.inputs.get(pos.steps or ""), self.outputs.get(pos.budget or "")
                if steps is None or steps.type != "LREAL" or steps.computed or steps.gpio:
                    raise ValueError(f"position: steps ({pos.steps}) is not an LREAL input")
                if budget is None or budget.type != "LREAL" or budget.pwm or budget.gpio:
                    raise ValueError(f"position: budget ({pos.budget}) is not an LREAL output without a channel")
                for command in (pos.increase, pos.decrease):
                    if pwms[0] not in self.commands[command][0].values():
                        raise ValueError(f"position: {command} does not drive the step output {pwms[0]}")
                rate = self.step_rate() / pos.steps_per_unit
                if abs(pos.speed - rate) > 1e-6 * rate:
                    raise ValueError(f"position: the speed follows from the step rate: {rate:g}, not {pos.speed:g}")
            elif pos.steps or pos.budget:
                raise ValueError("position: steps and budget are for a counted position (steps_per_unit)")
        if set(self.inputs) & set(self.outputs):
            raise ValueError("Input and output names overlap")
        if not self.commands:
            raise ValueError("An equipment item needs at least its safe command")
        first = next(iter(self.commands.values()))
        if len(first) != 1 or any(first[0].values().values()) or first[0].duration:
            raise ValueError("The first command must be the safe state with no outputs on")
        if len(self.commands) > 200:
            raise ValueError("Too many commands")
        for command, steps in self.commands.items():
            if not steps:
                raise ValueError(f"Command {command} has no phase")
            if steps[-1].duration:
                raise ValueError(f"Command {command}: the last phase holds and has no duration")
            for phase in steps:
                for output, value in phase.values().items():
                    if output not in self.outputs:
                        raise ValueError(f"Command {command} sets unknown output {output}")
                    kind = self.outputs[output].type
                    if kind == "BOOL" and not isinstance(value, bool):
                        raise ValueError(f"Command {command}: {output} is BOOL")
                    if kind == "LREAL" and not (isinstance(value, (int, float)) and not isinstance(value, bool)
                                                or value == "Arg"):
                        raise ValueError(f"Command {command}: {output} takes a number or Arg")
        return self

    def code(self, command: str) -> int:
        """USINT code of a command (its position in the table)."""
        return list(self.commands).index(command)


class Parameter(Model):
    """Skill parameter: type, unit, range and the default an instance starts with."""
    type: Literal["LREAL", "INT", "DINT", "UINT", "BOOL"] = "LREAL"
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    default: float | int | bool
    description: str = ""
    # What the parameter means: a property of the lab's vocabulary by name (FillVolume) or an IRI. A
    # module level skill's parameter means what the parameter of a step it is handed to means.
    meaning: str | None = None

    @model_validator(mode="after")
    def bounds(self):
        """Range only on numbers, consistent, and containing the default."""
        if self.type not in NUMERIC and (self.minimum is not None or self.maximum is not None):
            raise ValueError("Only numeric parameters have a range")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum exceeds maximum")
        if self.type in NUMERIC and not (
                (self.minimum is None or self.default >= self.minimum)
                and (self.maximum is None or self.default <= self.maximum)):
            raise ValueError("default outside the range")
        return self

    def literal(self, value=None) -> str:
        """IEC literal of ``value`` (default: the default)."""
        value = self.default if value is None else value
        if self.type == "BOOL":
            return "TRUE" if value else "FALSE"
        return repr(float(value)) if self.type == "LREAL" else str(int(value))


class Result(Model):
    """What a member's skill gives as a result: its type and unit, read from the member's specification."""
    type: Literal["BOOL", "LREAL"] = "LREAL"
    unit: str | None = None


class Member(Model):
    """A physical module that this one commands over OPC UA (a combined module's; ``modgen.members``): a module
    of its own, with its own program on its own controller. In a specification ``module`` names the member's
    specification; ``modgen.components`` reads from it its OPC UA folder, where it is on each target (its own
    target of that name, port 4840) and what its skills take and give."""
    module: str
    opcua_root: str = Field(pattern=r"^(/[A-Za-z][A-Za-z0-9_]*)+$")
    endpoints: dict[str, str]                  # target -> opc.tcp://<host>:<port>, the member's controller
    take_timeout: str = Field(default="90s", pattern=DURATION)   # homing included; and giving it back
    description: str = ""
    # Where the member's base is in this module's frame, turned as this one: its points are moved by it.
    location: Location = Location()
    aas: "Aas" = Field(default_factory=lambda: Aas())            # the member's own identity, to name it by

    @field_validator("location")
    @classmethod
    def not_turned(cls, value):
        if value.rx or value.ry or value.rz:
            raise ValueError("a member stands as the module stands: x, y and z only")
        return value

    @field_validator("endpoints")
    @classmethod
    def opc_tcp(cls, value):
        for target, endpoint in value.items():
            if not re.fullmatch(r"opc\.tcp://[^/#;\]\s]+:\d+", endpoint):
                raise ValueError(f"{target}: {endpoint} is not opc.tcp://<host>:<port>")
        return value


class Skill(Model):
    """Skill primitive: one equipment command until ``postcondition`` holds or ``after`` has passed.

    Without equipment it only waits (``after``). ``stop`` is the command sent at the end (default:
    the safe command); an abort always sends the safe command.

    ``move_to: <parameter>`` on an item with a position is short for: the command ``MoveTo`` with
    that parameter as its argument, requiring that the position is known, until the item is there.

    ``member: <Member>`` with ``skill: <its skill>``: the member carries it out. Its parameters are the member's
    skill's (with this specification's changes laid over them), its results too.
    """
    description: str = ""
    equipment: str | None = None
    member: str | None = None
    skill: str | None = None                   # the member's skill
    result_types: dict[str, Result] = Field(default_factory=dict)
    move_to: str | None = None                 # parameter holding the position to move to
    command: str | None = None
    arg: str | float | None = None             # ST expression over parameters -> the command's argument
    stop: str | None = None
    parameters: dict[str, Parameter] = Field(default_factory=dict)
    precondition: str = "TRUE"
    postcondition: str | None = None           # sensor condition (ST over equipment inputs and parameters)
    # Open loop: a number of seconds, or an ST expression over LREAL parameters giving them
    # (``Duration``, ``Volume / FlowRate``).
    after: str | float | None = None
    invariant: str = "TRUE"
    timeout: str = Field(default="10s", pattern=DURATION)
    results: dict[str, str] = Field(default_factory=dict)   # result name -> equipment input
    offered: bool = True                       # OPC UA methods for the orchestrator
    modes: list[MODE] = Field(default_factory=lambda: list(MODES), min_length=1)   # the unit modes a client may start it in
    # What holds on this module of the capability the primitive realizes (the planner reads it).
    capability: CapabilityUse | None = None

    @model_validator(mode="before")
    @classmethod
    def move(cls, data):
        """Write a move out as the command, argument and conditions it stands for."""
        if not isinstance(data, dict) or not data.get("move_to"):
            return data
        goal = data["move_to"]
        if given := [k for k in ("command", "arg", "postcondition", "after") if data.get(k) is not None]:
            raise ValueError(f"move_to sets these itself: {given}")
        known = f"{HOMED} AND ({data['precondition']})" if data.get("precondition") else HOMED
        return {**data, "command": MOVE, "arg": goal, "precondition": known,
                "postcondition": f"NOT {MOVING} AND ABS({ACTUAL} - {goal}) < 0.001"}

    @model_validator(mode="after")
    def ends(self):
        """Exactly one end condition; no equipment means no command. A member's skill ends as the member says."""
        if (self.member is None) != (self.skill is None):
            raise ValueError("A member's skill names both: member and skill")
        if self.member is not None:
            if given := [k for k in ("equipment", "command", "arg", "stop", "postcondition", "after") if getattr(self, k) is not None]:
                raise ValueError(f"A member's skill is carried out by the member: not {given}")
            if self.precondition != "TRUE" or self.invariant != "TRUE" or set(self.results) != set(self.result_types):
                raise ValueError("A member's skill has the member's conditions and results")
            if taken := sorted(p for p in self.parameters if p.upper() in CONTRACT | MEMBER_PINS):
                raise ValueError(f"parameter names taken by the skill's block {taken}")
            return self
        if (self.postcondition is None) == (self.after is None):
            raise ValueError("A skill ends either by postcondition (a sensor) or by after (a time)")
        if self.equipment is None and (self.command or self.postcondition or self.results):
            raise ValueError("A skill without equipment only waits (after)")
        if self.equipment is not None and self.command is None:
            raise ValueError("A skill with equipment needs a command")
        if taken := sorted(p for p in self.parameters if p.upper() in CONTRACT):
            raise ValueError(f"parameter names taken by the skill's contract (SC_) {taken}")
        return self


class Step(Model):
    """One skill instance in a sequence: its skill, instance name and parameter bindings."""
    skill: str
    name: str
    # What each input is handed (modgen.binding): a constant, a parameter of the parent, <step>.<result> or a formula over them
    bind: dict[str, float | bool | str] = Field(default_factory=dict)


OPERATORS = Literal["eq", "ne", "gt", "gte", "lt", "lte"]


class Comparison(Model):
    """``operand`` (a parameter of the skill, or ``<step>.<result>`` of a step that ran before) compared
    with ``value`` by ``op``."""
    operand: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)?$")
    op: OPERATORS
    value: float | bool


class AllOf(Model):
    all: list["Condition"] = Field(min_length=1)


class AnyOf(Model):
    any: list["Condition"] = Field(min_length=1)


Condition = Union[Comparison, AllOf, AnyOf]


class Parallel(Model):
    """Branches that run at once; done when all are done. ``name`` is the block that joins them."""
    name: str = Ident
    branches: list[list["Node"]] = Field(min_length=2, max_length=4)


class Decision(Model):
    """One of two branches, chosen by ``condition`` when the steps before it are done; ``otherwise``
    may be empty (a conditional step). ``name`` is the block where the branches meet."""
    name: str = Ident
    condition: Condition
    then: list["Node"] = Field(min_length=1)
    otherwise: list["Node"] = Field(default_factory=list)


Node = Union[Step, Parallel, Decision]


def walk(nodes: list) -> Iterator[Step]:
    """Every step of a flow, in the order it is written (a branch's steps before the next branch's)."""
    for node in nodes:
        if isinstance(node, Step):
            yield node
        elif isinstance(node, Parallel):
            for branch in node.branches:
                yield from walk(branch)
        else:
            yield from walk(node.then)
            yield from walk(node.otherwise)


def always(nodes: list) -> Iterator[Step]:
    """The steps of a flow that run whenever it succeeds: not those in a branch of a decision."""
    for node in nodes:
        if isinstance(node, Step):
            yield node
        elif isinstance(node, Parallel):
            for branch in node.branches:
                yield from always(branch)


def blocks(nodes: list) -> Iterator[Parallel | Decision]:
    """Every parallel block and decision of a flow."""
    for node in nodes:
        if isinstance(node, Parallel):
            yield node
            for branch in node.branches:
                yield from blocks(branch)
        elif isinstance(node, Decision):
            yield node
            yield from blocks(node.then)
            yield from blocks(node.otherwise)


def linear(nodes: list) -> bool:
    """Steps one after the other only: a flow every rule set runs."""
    return all(isinstance(node, Step) for node in nodes)


def steps(value, seen: dict | None = None):
    """``[Skill, {Skill: {Param: value}}, {Skill: {...}, as: Name}]`` -> Step dicts with unique names;
    ``{parallel: [[...], [...]], as: Name}`` a parallel block, ``{if: condition, then: [...], else: [...],
    as: Name}`` a decision. Names are unique across the whole flow (``seen``)."""
    out, seen = [], {} if seen is None else seen

    def named(kind: str, given: str | None) -> str:
        seen[kind] = seen.get(kind, 0) + 1
        return given or (kind if seen[kind] == 1 else f"{kind}_{seen[kind]}")

    for item in value or []:
        if isinstance(item, str):
            out.append({"skill": item, "name": named(item, None), "bind": {}})
            continue
        if not isinstance(item, dict):
            return value
        item = dict(item)
        name = item.pop("as", None)
        if "parallel" in item:
            out.append({"name": named("Parallel", name), "branches": [steps(branch, seen) for branch in item.pop("parallel")],
                        **item})
        elif "if" in item:
            out.append({"name": named("Decision", name), "condition": item.pop("if"), "then": steps(item.pop("then", []), seen),
                        "otherwise": steps(item.pop("else", []), seen), **item})
        elif "skill" in item or "branches" in item or "condition" in item:
            out.append({**item, **({"name": name} if name else {})})       # already in the long form
        else:
            if len(item) != 1:
                raise ValueError(f"A step names one skill: {item}")
            skill, bind = next(iter(item.items()))
            out.append({"skill": skill, "name": named(skill, name), "bind": bind or {}})
    return out


class Composite(Model):
    """Module level skill: a flow of private skill instances, optionally a stop flow."""
    description: str = ""
    parameters: dict[str, Parameter] = Field(default_factory=dict)
    execute: list[Node]
    stop: list[Node] = Field(default_factory=list)
    results: dict[str, str] = Field(default_factory=dict)   # result name -> <step>.<result>, or a formula over those and parameters
    offered: bool = True
    modes: list[MODE] = Field(default_factory=lambda: list(MODES), min_length=1)   # the unit modes a client may start it in
    # The capability class (the lab's vocabulary) it is written for, when narrower than what its
    # steps contribute: BottomUpFilling, where its Dispensing step alone contributes Filling.
    capability: str | None = Field(default=None, pattern=IDENT)

    @field_validator("execute", "stop", mode="before")
    @classmethod
    def short_steps(cls, v):
        return steps(v)


class Modbus(Model):
    """Modbus TCP endpoint of the module's IO."""
    host: str = "127.0.0.1"
    port: int = 1502
    unit: int = 1
    # FORTE's Modbus client reads in a background poll at this period and delivers cached
    # values, so it bounds how old a sample can be when a skill decides (stop position error).
    poll_ms: int = Field(default=10, ge=1)


class Target(Model):
    """A FORTE device the module can run on, and how its IO points are reached there.

    ``io: modbus``: every point over Modbus. ``io: gpio``: points with a GPIO line or PWM channel
    use it; the others use the target's ``modbus`` server if it names one, else they are
    simulated (a constant: the Raspberry Pi has no analog inputs).
    """
    host: str = "localhost"
    port: int = 61499                    # FORTE management port
    user: str | None = None              # SSH login (deploy/pi.py)
    io: Literal["modbus", "gpio"] = "modbus"
    modbus: Modbus | None = None         # default: the module's Modbus server
    # Where FORTE finds the PWM channels; FORTE in Docker (deploy/pi/compose.yaml) sees the
    # host's /sys/class/pwm at /hostsys/class/pwm.
    pwm_root: str = "/sys/class/pwm"
    # A module names its PWM outputs as a Raspberry Pi 4 numbers them: channel 0 is GPIO18, 1 is
    # GPIO19. A Raspberry Pi 5 numbers the same pins 2 and 3.
    board: Literal["pi4", "pi5"] = "pi4"
    # Where the images of the module's cameras are kept: a bucket of an S3 store, by its URL
    # (http://<host>:8333/<bucket>; modpy.images). modpy sends them there, and the module's AAS says it.
    images: str | None = Field(default=None, pattern=r"^https?://[^/]+/[a-z0-9][a-z0-9.-]+$")

    def pwm_channel(self, channel: int) -> int:
        """The number of a module's PWM channel on this target's board."""
        return channel + (2 if self.board == "pi5" else 0)


class Aas(Model):
    """Identity of the module's asset administration shell (modsync), in the lab's conventions
    (AP2030-UNS AASDescriptions): ids below https://smartproductionlab.aau.dk. To keep the identity
    of an asset described before (e.g. the ESP32 module's syntegonStopperingSystemAAS), give its
    ``id_short``, ``id`` and ``global_asset_id``."""
    id_short: str | None = Field(default=None, pattern=IDENT)   # default <Module>Module
    id: str | None = None                                       # default <base>/aas/<id_short>
    global_asset_id: str | None = None                          # default the AAS's id
    asset_type: str | None = None
    # The Type AAS (aas-model's, D39) the module's AAS is derived from, by name (FillingModule) or id; default
    # Module. Its asset type is then the type's class or one below it (ontologies Vocabulary/types.ttl).
    derived_from: str | None = None
    serial_number: str | None = None
    location: str | None = None


class CapabilityProperty(Model):
    """One property of an offered capability: a value, the values it takes (the container types:
    vial, syringe, cartridge) or a range (the grasp diameters it holds), in a unit."""
    value: float | bool | str | None = None
    values: list[float | bool | str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    semantic_id: str | None = None       # default <base>/semantics/<property name>
    description: str = ""

    @model_validator(mode="after")
    def value_or_range(self):
        ranged = self.minimum is not None or self.maximum is not None
        if [self.value is not None, bool(self.values), ranged].count(True) != 1:
            raise ValueError("a capability property has a value, values or a range (minimum and maximum), one of them")
        if ranged and (self.minimum is None or self.maximum is None or self.minimum > self.maximum):
            raise ValueError("a capability property range needs minimum <= maximum")
        return self


class Capability(Model):
    """What the module states of a capability it offers (IDTA 02020, role Offered) beyond its
    skills: the facts of the machine (the container it takes). Which skill realizes it and the
    properties a skill's parameters set are derived from the skills (modreg.derive)."""
    description: str = ""
    semantic_id: str | None = None       # default <base>/semantics/<capability name>
    properties: dict[str, CapabilityProperty] = Field(default_factory=dict)
    # The point of the module (``points``) the unit has to be at for it: a Pre on where the shuttle holding it is.
    at: str | None = None
    # The shuttle holding the unit is set down there (lab:Landed): the unit rests on a scale, or a support takes a force.
    landed: bool = False


class CapabilityUse(Model):
    """What holds on this module of the capability a primitive realizes, beside what holds of it
    wherever it is used (the lab's vocabulary; docs/skill-planning.md): named values, and conditions
    on the state of another item (``<Item>.<meaning>``: the needle in the vial) or on a property of
    the capability, each the expression of a constraint (``= FillPosition``, ``unchanged``)."""
    values: dict[str, CapabilityProperty] = Field(default_factory=dict)
    precondition: dict[str, str] = Field(default_factory=dict)
    postcondition: dict[str, str] = Field(default_factory=dict)
    invariant: dict[str, str] = Field(default_factory=dict)

    def conditions(self) -> Iterator[tuple[str, str, str]]:
        """(kind, about, expression) of every condition: Pre, Post and Invariant."""
        for kind, said in (("Pre", self.precondition), ("Post", self.postcondition), ("Invariant", self.invariant)):
            for about, expression in said.items():
                yield kind, about, expression


class ModuleSpec(Model):
    """One module: equipment, skill primitives, module level skills, procedures and the
    capabilities they realize."""
    module: str = Ident
    project: str = Ident                 # 4diac project folder under cell/control/
    package: str = Ident                 # 4diac package of the module's own types
    opcua_root: str = Field(pattern=r"^(/[A-Za-z][A-Za-z0-9_]*)+$")
    modbus: Modbus = Modbus()
    # The first target is the default one (run_module.py, the live tests).
    targets: dict[str, Target] = Field(default_factory=lambda: {"pc": Target()})
    equipment: dict[str, Equipment] = Field(default_factory=dict)
    members: dict[str, Member] = Field(default_factory=dict, max_length=4)   # of a combined module (SKILL_Join4)
    skills: dict[str, Skill] = Field(default_factory=dict)
    composites: dict[str, Composite] = Field(default_factory=dict)
    procedures: dict[PROCEDURES, list[Step]] = Field(default_factory=dict)
    stop_timeout: str = Field(default="10s", pattern=DURATION)   # Stopping waits this long for running skills
    capabilities: dict[str, Capability] = Field(default_factory=dict)
    points: dict[str, Point] = Field(default_factory=dict)   # points of interest, in the module's frame
    aas: Aas = Aas()

    short_steps = field_validator("procedures", mode="before")(
        classmethod(lambda cls, v: {k: steps(s) for k, s in (v or {}).items()}))

    @model_validator(mode="after")
    def check(self):
        """References resolve, names are unique and expressions use only known names."""
        for name in [*self.equipment, *self.members, *self.skills, *self.composites]:
            if not re.match(IDENT, name):
                raise ValueError(f"Not an identifier: {name}")
        kinds = [set(self.equipment), set(self.members), set(self.skills), set(self.composites)]
        if clash := {n for i, a in enumerate(kinds) for b in kinds[i + 1:] for n in a & b}:
            raise ValueError(f"Names used twice: {sorted(clash)}")
        for name, member in self.members.items():
            if missing := set(self.targets) - set(member.endpoints):
                raise ValueError(f"members.{name}: no endpoint on target {sorted(missing)}")
        for name, skill in self.skills.items():
            self.check_skill(name, skill)
        for name, comp in self.composites.items():
            if not comp.execute:
                raise ValueError(f"{name}: empty execute sequence")
            # A module level skill's parameter latches are named like its parameters, next to these.
            if taken := {p for p in comp.parameters if p.upper() in RESERVED or p.upper().startswith("REL_")}:
                raise ValueError(f"{name}: parameter names taken by the skill's own blocks {sorted(taken)}")
            self.check_flow(name, comp.execute, comp.parameters)
            self.check_flow(name, comp.stop, comp.parameters)
            for result, source in comp.results.items():
                if binding.kind(source, comp.parameters) == "formula":
                    self.check_result_formula(name, comp, result, source)
                    continue
                step, _, res = source.partition(".")
                found = next((s for s in always(comp.execute) if s.name == step), None)
                if found is None or res not in self.skills[found.skill].results:
                    raise ValueError(f"{name}.results.{result}: {source} is not a result of an execute step that runs "
                                     "on every path (not in a branch of a decision)")
        for proc, seq in self.procedures.items():
            if not seq:
                raise ValueError(f"{proc}: empty procedure")
            self.check_steps(proc, seq, {})
        for name, cap in self.capabilities.items():
            self.check_capability(name, cap)
            if cap.at is not None and cap.at not in self.points:
                raise ValueError(f"capabilities.{name}.at: {cap.at} is not a point of the module")
            if cap.landed and cap.at is None:
                raise ValueError(f"capabilities.{name}.landed: says nothing without the point the shuttle stands at (at)")
        for name in self.points:
            if not re.match(IDENT, name) or name in self.equipment:
                raise ValueError(f"Point {name}: an identifier, and not the name of an item of equipment")
        if not self.targets:
            raise ValueError("At least one target is needed")
        for name, target in self.targets.items():
            if not re.match(IDENT, name):
                raise ValueError(f"Not an identifier: target {name}")
            lines = {}
            for point, io in self.io_points():
                backend = self.backend(name, io)
                if backend == "modbus" and io.modbus is None and io.var is None:     # var: modpy's driver
                    raise ValueError(f"Target {name}: {point} has no Modbus address")
                if backend in ("gpio", "pwm") and not self.step_handle(io):     # a channel's steps or budget
                    key = (backend, io.gpio.chip, io.gpio.line) if backend == "gpio" else (backend, io.pwm.chip, io.pwm.channel)
                    if key in lines:
                        raise ValueError(f"Target {name}: {point} and {lines[key]} share {backend} {key[1]}/{key[2]}")
                    lines[key] = point
        return self

    def check_skill(self, name, skill: Skill):
        """A primitive's equipment, commands and expressions."""
        known = set(skill.parameters) | ST_WORDS
        if skill.member is not None and skill.member not in self.members:
            raise ValueError(f"{name}: unknown member {skill.member}")
        if skill.equipment is not None:
            eq = self.equipment.get(skill.equipment)
            if eq is None:
                raise ValueError(f"{name}: unknown equipment {skill.equipment}")
            if skill.move_to is not None and eq.position is None:
                raise ValueError(f"{name}.move_to: {skill.equipment} has no position")
            if skill.command not in eq.commands or eq.code(skill.command) == 0:
                raise ValueError(f"{name}: {skill.command} is not a driving command of {skill.equipment}")
            if skill.stop is not None and skill.stop not in eq.commands:
                raise ValueError(f"{name}: unknown stop command {skill.stop}")
            if clash := set(skill.parameters) & set(eq.inputs):
                raise ValueError(f"{name}: parameters shadow equipment signals {sorted(clash)}")
            if unknown := set(skill.results.values()) - set(eq.inputs):
                raise ValueError(f"{name}: results from unknown inputs {sorted(unknown)}")
            known |= set(eq.inputs)
            if eq.position is not None and (skill.command == MOVE) != (skill.move_to is not None):
                raise ValueError(f"{name}: {MOVE} is commanded by move_to")
            if skill.move_to is not None:
                goal = skill.parameters.get(skill.move_to)
                if goal is None or goal.type != "LREAL":
                    raise ValueError(f"{name}.move_to: {skill.move_to} is not an LREAL parameter")
                # The item goes where it is told: only the parameter's range keeps it within its travel.
                if (goal.minimum is None or goal.maximum is None or goal.minimum < eq.position.minimum
                        or goal.maximum > eq.position.maximum):
                    raise ValueError(f"{name}.{skill.move_to}: its range has to lie within the travel of "
                                     f"{skill.equipment} ({eq.position.minimum} to {eq.position.maximum})")
        for field in ("precondition", "postcondition", "invariant", "arg"):
            value = getattr(skill, field)
            if isinstance(value, str) and (unknown := names(value) - known):
                raise ValueError(f"{name}.{field}: unknown names {sorted(unknown)}")
        if skill.capability is not None:
            for ident in skill.capability.values:
                if not re.match(IDENT, ident):
                    raise ValueError(f"{name}.capability: not an identifier: {ident}")
            for kind, about, _ in skill.capability.conditions():
                item, _, meant = about.rpartition(".")
                if not re.match(IDENT, meant) or (item and item not in self.equipment):
                    raise ValueError(f"{name}.capability: {kind} on {about}: not <Item>.<meaning> of an item of the module, nor a property")
        if isinstance(skill.after, str):
            used = names(skill.after)
            if not used or any(n not in skill.parameters or skill.parameters[n].type != "LREAL" for n in used):
                raise ValueError(f"{name}.after: {skill.after} is not an expression over LREAL parameters (seconds)")
            # A divisor that may be zero would give an endless or negative time.
            for divisor in re.findall(r"/\s*([A-Za-z_][A-Za-z0-9_]*)", skill.after):
                if (skill.parameters[divisor].minimum or 0) <= 0:
                    raise ValueError(f"{name}.after: {divisor} divides, so its minimum has to be above 0")

    def check_capability(self, name, cap: Capability):
        """A capability and its properties are named by identifiers (that a skill offers it is
        checked where it is derived)."""
        for ident in [name, *cap.properties]:
            if not re.match(IDENT, ident):
                raise ValueError(f"Not an identifier: capability {name}, {ident}")

    def check_flow(self, owner, nodes: list, parent_params: dict[str, Parameter]):
        """A flow: its steps (``check_steps``), names unique across steps and blocks, parallel branches on
        different equipment (each step holds its equipment under the skill's name, so two branches would
        command one item at once), and conditions on what is known when they are evaluated."""
        self.check_steps(owner, list(walk(nodes)), parent_params, flow=True)
        taken = [s.name for s in walk(nodes)] + [b.name for b in blocks(nodes)]
        if clash := sorted({n for n in taken if taken.count(n) > 1}):
            raise ValueError(f"{owner}: names used twice in its flow {clash}")
        if reserved := sorted(n for n in taken if n.upper() in RESERVED or re.fullmatch(r"(?i)fail\d+", n)):
            raise ValueError(f"{owner}: names taken by the flow's own blocks {reserved}")

        def check(seq: list, known: dict[str, str]) -> dict[str, str]:
            """``known``: what a condition may compare (operand -> IEC type); returns what is known after ``seq``."""
            known = dict(known)
            for node in seq:
                if isinstance(node, Step):
                    self.check_handed(f"{owner}.{node.name}", node, parent_params, known)
                    known.update({f"{node.name}.{r}": self.result(node.skill, r).type for r in self.skills[node.skill].results})
                elif isinstance(node, Parallel):
                    items = [{e for s in walk(branch) for e in self.uses(s.skill)} for branch in node.branches]
                    for i, a in enumerate(items):
                        for b in items[i + 1:]:
                            if shared := a & b:
                                raise ValueError(f"{owner}.{node.name}: two branches use {sorted(shared)}")
                    # A branch knows what ran before the block, not what a branch beside it gives; after it, all of them.
                    known.update({k: v for branch in node.branches for k, v in check(branch, known).items()})
                else:
                    self.check_condition(f"{owner}.{node.name}", node.condition, known)
                    check(node.then, known)
                    check(node.otherwise, known)
            return known

        check(nodes, {p: pr.type for p, pr in parent_params.items()})

    def check_result_formula(self, owner: str, comp: "Composite", result: str, source: str):
        """A result of a module level skill that is a formula (``Weigh.Weight / Density``): over the skill's parameters and the
        results of execute steps that run on every path, all numbers; it is an LREAL."""
        known = {p: pr.type for p, pr in comp.parameters.items()}
        for step in always(comp.execute):
            known.update({f"{step.name}.{r}": self.result(step.skill, r).type for r in self.skills[step.skill].results})
        for name in binding.parse(source).names:
            if name not in known:
                raise ValueError(f"{owner}.results.{result}: {name} in {source!r} is neither a parameter of {owner} nor a result "
                                 "of an execute step that runs on every path")
            if known[name] not in NUMERIC:
                raise ValueError(f"{owner}.results.{result}: {name} in {source!r} is {known[name]}, not a number")

    def check_handed(self, where: str, step: Step, parameters: dict[str, Parameter], known: dict[str, str]):
        """What a step is handed besides constants and parameters: an earlier step's result (``known``, of the same type as
        the input) or a formula over parameters and such results (numbers, into an LREAL input). Where the input has limits,
        the value has to stay within them for every value its parameters may take (the formula's ``bounds``; a result has
        none, so a formula over one clamps it with ``min`` and ``max``)."""
        takes = self.skills[step.skill].parameters
        for param, value in step.bind.items():
            how = binding.kind(value, parameters)
            if how == "result":
                if value not in known:
                    raise ValueError(f"{where}.{param}: {value} is no result of a step that has run before it")
                if known[value] != takes[param].type:
                    raise ValueError(f"{where}.{param}: {value} is {known[value]}, the parameter {takes[param].type}")
                if takes[param].minimum is not None or takes[param].maximum is not None:
                    raise ValueError(f"{where}.{param}: {value} has no limits, {step.skill}.{param} has; bound it through "
                                     f"a formula that keeps it within them (min, max)")
            elif how == "formula":
                if re.match(IDENT, value):
                    raise ValueError(f"{where}.{param}: {value} is not a parameter of {where.rsplit('.', 1)[0]}")
                formula = binding.parse(value)
                if takes[param].type != "LREAL":
                    raise ValueError(f"{where}.{param}: a formula gives an LREAL, the parameter is {takes[param].type}")
                for name in formula.names:
                    if name not in known:
                        raise ValueError(f"{where}.{param}: {name} in {value!r} is neither a parameter of the skill nor a "
                                         "result of a step that has run before it")
                    if known[name] not in NUMERIC:
                        raise ValueError(f"{where}.{param}: {name} in {value!r} is {known[name]}, not a number")
                low, high = takes[param].minimum, takes[param].maximum
                if low is not None or high is not None:
                    found = binding.bounds(formula, {p: (pr.minimum, pr.maximum) for p, pr in parameters.items()})
                    if found is None or (low is not None and found[0] < low) or (high is not None and found[1] > high):
                        raise ValueError(f"{where}.{param}: {value!r} may give {found or 'any value'}, beyond the limits of "
                                         f"{step.skill}.{param} ({low} to {high})")

    def check_condition(self, where: str, condition, known: dict[str, str]):
        if isinstance(condition, (AllOf, AnyOf)):
            for inner in (condition.all if isinstance(condition, AllOf) else condition.any):
                self.check_condition(where, inner, known)
            return
        typ = known.get(condition.operand)
        if typ is None:
            raise ValueError(f"{where}: {condition.operand} is neither a parameter of the skill nor a result of a step "
                             "that has run when the condition is evaluated")
        if typ not in ("LREAL", "BOOL"):
            raise ValueError(f"{where}: {condition.operand} is {typ}; a condition compares LREAL or BOOL")
        if (typ == "BOOL") != isinstance(condition.value, bool):
            raise ValueError(f"{where}: {condition.operand} is {typ}, compared with {condition.value!r}")
        if typ == "BOOL" and condition.op not in ("eq", "ne"):
            raise ValueError(f"{where}: a BOOL is compared by eq or ne, not {condition.op}")

    def check_steps(self, owner, seq: list[Step], parent_params: dict[str, Parameter], flow: bool = False):
        """Steps name skill primitives (a module level skill used as a step has been written out: ``modgen.nested``), bind
        known parameters, are unique.
        What is bound to a step's parameter stays within its limits: a skill started by a parent does not
        check its values itself (only a Start over OPC UA is range checked). In a module level skill's flow
        (``flow``) a step may also be handed an earlier step's result or a formula (``modgen.binding``), which
        ``check_flow`` checks where it knows what has run; a procedure's steps take constants and nothing else."""
        seen = set()
        for step in seq:
            target = self.skills.get(step.skill)
            if target is None:
                raise ValueError(f"{owner}: {step.skill} is not a skill primitive")
            if step.name in seen:
                raise ValueError(f"{owner}: step name {step.name} used twice")
            seen.add(step.name)
            for param, value in step.bind.items():
                if param not in target.parameters:
                    raise ValueError(f"{owner}.{step.name}: {step.skill} has no parameter {param}")
                if flow and binding.kind(value, parent_params) in ("result", "formula"):
                    continue                                    # checked by check_flow, which knows what has run
                if isinstance(value, str) and value not in parent_params:
                    raise ValueError(f"{owner}.{step.name}.{param}: {value} is not a parameter of {owner}")
                takes = target.parameters[param]
                if isinstance(value, str):
                    given = parent_params[value]
                    if given.type != takes.type:
                        raise ValueError(f"{owner}.{step.name}.{param}: {value} is {given.type}, the parameter {takes.type}")
                    low, high = given.minimum, given.maximum
                else:
                    low = high = value
                if takes.type in NUMERIC and (
                        (takes.minimum is not None and (low is None or low < takes.minimum))
                        or (takes.maximum is not None and (high is None or high > takes.maximum))):
                    raise ValueError(f"{owner}.{step.name}.{param}: {value} goes beyond the limits of "
                                     f"{step.skill}.{param} ({takes.minimum} to {takes.maximum})")

    def io_points(self):
        """(``<Equipment>.<Signal>``, Input or Output) for every IO point (a computed signal is none)."""
        for eq_name, eq in self.equipment.items():
            for s, io in [*eq.inputs.items(), *eq.outputs.items()]:
                if not getattr(io, "computed", False):
                    yield f"{eq_name}.{s}", io

    def backend(self, target: str, io: Input | Output) -> str:
        """``sim``, ``gpio``, ``pwm`` or ``modbus``: how ``io`` is reached on ``target``."""
        t = self.targets[target]
        if t.io == "modbus":
            return "modbus"
        if io.gpio is not None:
            return "gpio"
        if isinstance(io, Output) and io.pwm is not None or self.step_handle(io):
            return "pwm"
        return "modbus" if t.modbus is not None and io.modbus is not None else "sim"

    def address(self, target: str, io: Input | Output) -> str:
        """Where the IO point is on ``target``, as its IO block takes it (modgen.library's
        ADDRESSING): ``gpio[<chip>:<line>...]`` or ``pwm[<chip>:<channel>:<period ns>]``, which the
        block sets up itself, a Modbus CLIENT ID, or ``sim``."""
        backend, t = self.backend(target, io), self.targets[target]
        if backend == "modbus":
            return self.modbus_id(io.modbus, isinstance(io, Output), target)
        if backend == "gpio":
            g = io.gpio
            flags = (f":{g.bias}" if g.bias != "none" else "") + (":active_low" if g.active_low else "")
            return f"gpio[{g.chip}:{g.line}{flags}]"
        if backend == "pwm":
            pwm, handle = self.step_handle(io) or (io.pwm, "")
            root = "" if t.pwm_root == "/sys/class/pwm" else f":{t.pwm_root}"
            return f"pwm[{pwm.chip}:{t.pwm_channel(pwm.channel)}:{pwm.period_ns}{root}]" + (f"/{handle}" if handle else "")
        return "sim"

    def step_handle(self, io: Input | Output) -> tuple[Pwm, str] | None:
        """(The PWM channel, ``steps`` or ``budget``) when ``io`` is a counted position's step count or step
        budget: FORTE's handles <channel>/steps and <channel>/budget beside the channel's own."""
        for eq in self.equipment.values():
            if (step := eq.step_output()) is not None:
                if eq.inputs.get(eq.position.steps) is io:
                    return eq.outputs[step].pwm, "steps"
                if eq.outputs.get(eq.position.budget) is io:
                    return eq.outputs[step].pwm, "budget"
        return None

    def modbus_id(self, address: str, write: bool, target: str | None = None) -> str:
        """FORTE Modbus CLIENT ID polling (read) or writing one address, on ``target``'s server."""
        m = (self.targets[target].modbus if target else None) or self.modbus
        endpoint = f"{m.host}:{m.port}:{m.unit}"
        return f"modbus[{endpoint}:0::{address}]" if write else f"modbus[{endpoint}:{m.poll_ms}:{address}:]"

    def result(self, skill: str, result: str) -> "Input | Result":
        """What a primitive's result is (its ``type`` and ``unit``): the equipment input it is read from, or as the member says."""
        decl = self.skills[skill]
        return decl.result_types[result] if decl.member else self.equipment[decl.equipment].inputs[decl.results[result]]

    def outcome(self, skill: str, result: str) -> dict:
        """Type and unit of a result of any skill, a module level skill's too: one of a step's, or a formula (an LREAL)."""
        if skill in self.composites:
            step, _, inner = self.composites[skill].results[result].partition(".")
            found = next((s for s in walk(self.composites[skill].execute) if s.name == step), None)
            if found is None or binding.RESULT.match(self.composites[skill].results[result]) is None:
                return {"type": "LREAL"}
            return self.outcome(found.skill, inner)
        found = self.result(skill, result)
        return {"type": found.type, **({"unit": found.unit} if found.unit else {})}

    def uses(self, skill: str) -> list[str]:
        """Equipment and members a skill (primitive or composite) commands, in order of first use."""
        if skill in self.skills:
            used = self.skills[skill].equipment or self.skills[skill].member
            return [used] if used else []
        comp = self.composites[skill]
        return list(dict.fromkeys(e for s in [*walk(comp.execute), *walk(comp.stop)] for e in self.uses(s.skill)))


def load(path: Path) -> ModuleSpec:
    """Read and validate a module specification (YAML), its components written out."""
    return ModuleSpec.model_validate(read_spec(path))


AllOf.model_rebuild()
AnyOf.model_rebuild()
Parallel.model_rebuild()
Decision.model_rebuild()
Composite.model_rebuild()
Skill.model_rebuild()
ModuleSpec.model_rebuild()
