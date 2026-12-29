"""Module-specific types and system, generated from a module specification.

Equipment IO CFB ``EQ_<Name>`` (logic ``EL_<Name>``): owns its IO points (FORTE binds one FB per
IO point), runs commands from its local ``cmd`` channel as timed phases with break before make,
grants the equipment to one holder at a time, switches off when the module aborts, and publishes
its inputs and holder on its ``state`` channel and its inputs over OPC UA.

Skill primitive ``SK_<Name>``: the shared ``SKILL_Core`` (state machine, Stop/Abort/Reset, State),
the Start method with one ``SKILL_Param_<type>`` latch per parameter (range check, latching), the
skill's contract ``SC_<Name>`` (command, argument, closing command, time; precondition,
postcondition, invariant, results), the run every primitive shares (``SKILL_Run``: one equipment
command until the postcondition or the time, with the timeout and the lock) and the equipment's
port ``EP_<Item>`` (its state in, the command out, the same in every skill of that equipment), with
OPC UA methods Start(Session, parameters...), Stop, Abort, Reset and variables State, ErrorID,
Parameters/*, Results/*.

Module level skill (composite): a subapp of the same library blocks, wired the same way, with the
OPC UA publishers and the equipment release, and the ``Execute``/``Stop`` subapps holding private
skill primitive instances in sequence, or in a flow of parallel blocks and decisions made of the
library's SKILL_Join<n>, SKILL_Condition_<type> and SKILL_Merge (rule set 2). It needs no type of
its own, so FORTE can create a new one online.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import count
import xml.etree.ElementTree as ET

from .fbxml import (STD, Basic, Composite, Project, Simple, SubNet, Wiring, arrange, connections, elem, fb,
                    hide_connections, publish, save, server, subapp, subscribe, wstr)
from . import binding
from .library import ALL_MODES, cat, lit, q, ua
from .members import make_member_skill
from .layout import Sizer, networks, place_new, relayout
from .explain import comment_application
from .pins import domain
from .spec import (ACTUAL, HOMED, MOVE, MOVING, AllOf, Comparison, Equipment, ModuleSpec, Parallel, Parameter, Skill, Step,
                   ms, names, walk, mode_mask)

IO_TYPE = {("in", "BOOL"): "DI", ("in", "LREAL"): "AI", ("out", "BOOL"): "DO", ("out", "LREAL"): "AO"}
# GPIOChip BiasMode. FORTE 3.3.0 indexes {as is, disable, pull-up, pull-down} with an enum
# {None, PullUp, PullDown}, so the documented PullUp (1) only disables the bias.


def tlit(duration: str) -> str:
    """IEC TIME literal of ``200ms`` or ``2s``."""
    return f"T#{ms(duration)}ms"


def num(value) -> str:
    """LREAL literal."""
    return repr(float(value))


def value_lit(value, typ: str) -> str:
    """IEC literal of a constant for a parameter of type ``typ``."""
    return Parameter(type=typ, default=value).literal() if typ != "BOOL" else ("TRUE" if value else "FALSE")


# --------------------------------------------------------------------------------------------
# Equipment IO (generic) and the equipment's commands (used inside the skills)
# --------------------------------------------------------------------------------------------

def message(eq: Equipment, prefix: str, enable: str, move: bool = True) -> list[str]:
    """Variables of the equipment's command message after (Holder, Release): one value per output,
    then one enable per analog output (off is no signal at all, not the value 0); for an item with a
    position (``move``) also whether it is to move, and where to."""
    values = [f"{prefix}{o}" for o in eq.outputs] + [f"{enable}{o}" for o, x in eq.outputs.items() if x.type == "LREAL"]
    return values + ([f"{prefix}Move", f"{prefix}Goal"] if move and eq.position else [])


def message_types(eq: Equipment, move: bool = True) -> list[str]:
    """Types of the variables ``message`` names."""
    types = [x.type for x in eq.outputs.values()] + ["BOOL"] * sum(x.type == "LREAL" for x in eq.outputs.values())
    return types + (["BOOL", "LREAL"] if move and eq.position else [])


def output_values(eq: Equipment, command: str | None, pad: str = "") -> list[str]:
    """ST setting the wanted output values N_*/NE_* to those of a command of one phase (None: all off)."""
    values = eq.commands[command][0].values() if command else {}
    lines = []
    for o, x in eq.outputs.items():
        if x.type == "BOOL":
            lines.append(f"{pad}N_{o} := {'TRUE' if values.get(o) else 'FALSE'};")
        else:
            lines += [f"{pad}N_{o} := {num(values.get(o, 0.0))};", f"{pad}NE_{o} := {'TRUE' if o in values else 'FALSE'};"]
    return lines


def targets_code(eq: Equipment) -> str:
    """ST computing the output values N_*/NE_* and the phase timing of (Command, Phase)."""
    outs = eq.outputs
    lines = [f"N_{o} := FALSE;" if x.type == "BOOL" else f"N_{o} := 0.0;\nNE_{o} := FALSE;" for o, x in outs.items()]
    if eq.position:
        lines.append("N_Move := FALSE;\nN_Goal := 0.0;")
    lines.append("Timed := FALSE;\nPhaseDT := T#0ms;")

    def phase_code(phase, indent):
        pad = " " * indent
        body = []
        for o, v in phase.values().items():
            if outs[o].type == "BOOL":
                body.append(f"{pad}N_{o} := {'TRUE' if v else 'FALSE'};")
            else:
                body.append(f"{pad}N_{o} := {'Arg' if v == 'Arg' else num(v)};")
                body.append(f"{pad}NE_{o} := TRUE;")
        if phase.duration:
            body += [f"{pad}PhaseDT := {tlit(phase.duration)};", f"{pad}Timed := TRUE;"]
        return body

    first = True
    # Command 0 is all off, like any command whose phases set nothing and take no time.
    active = [(c, st) for c, st in list(eq.commands.items())[1:]
              if any(ph.values() or ph.duration for ph in st) or eq.position and c == MOVE]
    for cmd, steps in active:
        lines.append(f"{'IF' if first else 'ELSIF'} Command = {eq.code(cmd)} THEN")
        first = False
        if eq.position and cmd == MOVE:
            # The equipment knows where it is: it chooses the outputs and the time itself.
            lines += ["  N_Move := TRUE;", "  N_Goal := Arg;"]
        elif len(steps) == 1:
            lines += phase_code(steps[0], 2)
        else:
            for i, phase in enumerate(steps):
                head = "IF" if i == 0 else ("ELSE" if i == len(steps) - 1 else "ELSIF")
                lines.append(f"  {head} Phase = {i} THEN" if head != "ELSE" else "  ELSE")
                lines += phase_code(phase, 4)
            lines.append("  END_IF;")
    if not first:
        lines.append("END_IF;")
    return "\n".join(line for line in lines if line.strip())


def takes_arg(eq: Equipment) -> bool:
    """A command of the equipment passes its argument to an output (``Angle: Arg``), or it is where to move to."""
    return eq.position is not None or any(
        v == "Arg" for steps in eq.commands.values() for phase in steps for v in phase.values().values())


def make_equipment_commands(p: Project, pkg: str, name: str, eq: Equipment):
    """EC_<name>: what the equipment's commands mean, for the skills that drive it.

    PLAY(Holder, Command, Arg, Release) sends the command's output values to the equipment, phase
    by phase (a start boost, a brake pulse); the release goes with the last phase, and PLAYED
    follows it. A new PLAY replaces the command being played.
    """
    values = message(eq, "N_", "NE_")
    arg = ["Arg"] if takes_arg(eq) else []
    types = dict(zip(values, message_types(eq)))
    b = Basic(p, pkg, f"EC_{name}", f"Commands of {name} as output values, in timed phases: "
              + ", ".join(f"{k}={eq.code(k)}" for k in eq.commands),
              {"PLAY": ["Holder", "Command", *arg, "Release"], "PHASE_T": []},
              {"OUT": ["O_Holder", "O_Release", *values], "PHASE_START": ["PhaseDT"], "PHASE_STOP": [], "PLAYED": []},
              {"Holder": "WSTRING", "Command": "USINT", **{a: "LREAL" for a in arg}, "Release": "BOOL"},
              {"O_Holder": "WSTRING", "O_Release": "BOOL", **types, "PhaseDT": "TIME"},
              {"Phase": "USINT", "Timed": "BOOL"}, folder="Equipment/Commands")
    b.state("START")
    b.state("Play", "Phase := 0;", "PHASE_STOP")
    b.state("Next", "Phase := Phase + 1;")
    b.state("Send", targets_code(eq) + "\nO_Holder := Holder;\nO_Release := Release AND NOT Timed;", "OUT")
    b.state("Hold", None, "PHASE_START")
    b.state("Played", None, "PLAYED")
    b.trans("START", "Play", "PLAY")
    b.trans("START", "Next", "PHASE_T")
    b.trans("Play", "Send", "1")
    b.trans("Next", "Send", "1")
    b.trans("Send", "Hold", "Timed")
    b.trans("Send", "Played", "1")
    b.trans("Hold", "START", "1")
    b.trans("Played", "START", "1")
    b.write()


def counted_position(eq: Equipment, on: str) -> tuple[list[str], list[str], list[str], list[str]]:
    """ST of a counted position (``steps_per_unit``): where the item is by the steps counted, a move
    stopped, a move commanded and a sample (see make_equipment)."""
    pos = eq.position
    spu, steps = num(pos.steps_per_unit), pos.steps
    # The steps since the move began, modulo 65536 (the channel's count), at most the move's.
    where = [f"Counted := {steps} - MoveFromSteps;", "IF Counted < 0.0 THEN", "  Counted := Counted + 65536.0;",
             "END_IF;", "IF Counted > MoveSteps THEN", "  Counted := MoveSteps;", "END_IF;",
             "StepAt := MoveFromAt + MoveDir * Counted;", f"{ACTUAL} := {num(pos.home_at)} + StepAt / {spu};"]
    running = f"{MOVING} AND NOT MoveStart AND NOT MovePending"
    stop_move = [f"IF {running} THEN", *["  " + line for line in where], "  Settle := 3;", "END_IF;",
                 f"{MOVING} := FALSE;", "MoveStart := FALSE;", "MovePending := FALSE;", "Arrived := FALSE;"]
    # Commanded: it begins at the next sample (MoveBegin); meanwhile the item holds.
    move = ["IF N_Move THEN",
            f"  IF {HOMED} AND (ABS(N_Goal - {ACTUAL}) * {spu} >= 0.5) THEN",
            "    MoveGoal := N_Goal;", f"    {MOVING} := TRUE;", "    MovePending := TRUE;",
            "  END_IF;", *output_values(eq, pos.hold, "  "), "  Uncounted := FALSE;",
            "ELSE", f"  Uncounted := {on};", "  IF Uncounted THEN", "    Settle := 0;", "  END_IF;", "END_IF;"]
    sample_position = [f"IF {running} THEN", *["  " + line for line in where], "  Arrived := Counted >= MoveSteps;",
                       f"ELSIF {pos.home} THEN", f"  {ACTUAL} := {num(pos.home_at)};", "  StepAt := 0.0;",
                       f"  {HOMED} := TRUE;", "  Settle := 0;",
                       "ELSIF Settle > 0 THEN", *["  " + line for line in where], "  Settle := Settle - 1;",
                       "ELSIF Uncounted THEN", f"  {HOMED} := FALSE;", "END_IF;"]
    return where, stop_move, move, sample_position


def counted_begin(eq: Equipment) -> list[str]:
    """ST of MoveBegin: the move's steps from the goal's step and the count it starts from, the
    outputs that drive it with the budget, and the time it may take (MoveT)."""
    pos = eq.position
    spu, budget = num(pos.steps_per_unit), pos.budget
    return ["MovePending := FALSE;", "Settle := 0;", "MoveFromAt := StepAt;", f"MoveFromSteps := {pos.steps};",
            f"MoveSteps := DINT_TO_LREAL(LREAL_TO_DINT((MoveGoal - {num(pos.home_at)}) * {spu})) - StepAt;",
            "IF MoveSteps > 0.0 THEN", "  MoveDir := 1.0;", *output_values(eq, pos.increase, "  "),
            "ELSE", "  MoveDir := -1.0;", "  MoveSteps := -MoveSteps;", *output_values(eq, pos.decrease, "  "), "END_IF;",
            f"N_{budget} := MoveSteps;", f"NE_{budget} := TRUE;",
            # Bounded by the time the steps take at the channel's rate, and half a second more.
            f"MoveDT := MUL_TIME(T#1s, MoveSteps / {num(eq.step_rate())} + 0.5);",
            "IF MoveSteps >= 1.0 THEN", "  MoveStart := TRUE;", "ELSE",
            f"  {MOVING} := FALSE;", *output_values(eq, pos.hold, "  "), "END_IF;"]


def make_equipment(p: Project, pkg: str, name: str, eq: Equipment):
    """EQ_<name> and its logic EL_<name>: the equipment's IO points and nothing about what they mean.

    It writes the output values its holder sends (break before make), reads the inputs every cycle
    and reports them when they change, lets one holder at a time write, and switches everything
    off when the holder gives up or the module aborts.

    An item with a position also keeps that position: told to move to a goal, it drives towards it
    for the time the distance takes (timer MoveT) and is there; at its home switch the position is
    known; a command that drives it otherwise leaves it unknown until it is home again.

    A counted position (``steps_per_unit``) is kept in steps from home (StepAt) instead: a move
    begins at the first sample after its command (so the step count it starts from is read after
    whatever ran before has stopped), gives the PWM channel its steps (the budget output) and ends
    when the channel has counted them (the steps input); the channel stops by itself after them, and
    MoveT only bounds the move. A move cut short ends where the count says, read for a few samples
    more (Settle); one that runs out of time without its steps leaves the position unknown.
    """
    ins, outs, pos = eq.inputs, eq.outputs, eq.position
    counted = pos is not None and pos.steps_per_unit is not None
    wired = {s: i for s, i in ins.items() if not i.computed}        # inputs with an IO point
    bools = [o for o, x in outs.items() if x.type == "BOOL"]
    received, wanted = message(eq, "C_", "CE_"), message(eq, "N_", "NE_")
    drive = message(eq, "O_", "E_", move=False)
    types, drive_types = message_types(eq), message_types(eq, move=False)
    pub = []
    for i, s in enumerate(ins):
        pub += ["UaRoot", lit("/Equipment/"), "Name", lit(f"/{s}" + (";" if i < len(ins) - 1 else ""))]
    b = Basic(p, pkg, f"EL_{name}",
              f"{name}: output values from its holder -> outputs (break before make); one holder at a time; "
              "all off on release or when the module aborts; inputs -> state channel when they change",
              {"INIT": (["Module", "Name", *(["UaRoot"] if ins else [])], "EInit"),
               "CMD": ["C_Holder", "C_Release", *received], "RELEASE": ["R_Holder"],
               "SAMPLE": [f"I_{s}" for s in wired], "REFRESH": [], "DRIVEN": [], "MOD_CHG": ["ModuleState"],
               **({"MOVE_T": []} if pos else {})},
              {"INITO": (["IdCmd", "IdRelease", "IdState", "IdPub"], "EInit"), "DRIVE": drive,
               "STATE": [*ins, "Holder"], **({"MOVE_START": ["MoveDT"], "MOVE_STOP": []} if pos else {})},
              {"Module": "WSTRING", "Name": "WSTRING", **({"UaRoot": "WSTRING"} if ins else {}),
               "C_Holder": "WSTRING", "C_Release": "BOOL", **dict(zip(received, types)), "R_Holder": "WSTRING",
               **{f"I_{s}": i.type for s, i in wired.items()}, "ModuleState": "USINT"},
              {"IdCmd": "WSTRING", "IdRelease": "WSTRING", "IdState": "WSTRING", "IdPub": "WSTRING",
               **dict(zip(drive, drive_types)), **{s: i.type for s, i in ins.items()}, "Holder": "WSTRING",
               **({"MoveDT": "TIME"} if pos else {})},
              {"Publish": "BOOL", "Beat": "USINT", "LastHolder": "WSTRING", "Pending": "BOOL", "OffPending": "BOOL",
               **{f"L_{s}": i.type for s, i in ins.items() if s != ACTUAL}, **dict(zip(wanted, types)),
               **({"MoveGoal": "LREAL", "MoveFrom": "LREAL", "MoveDir": "LREAL", "MoveSince": "TIME",
                   "MoveStart": "BOOL", "Uncounted": "BOOL"} if pos else {}),
               **({"StepAt": "LREAL", "MoveFromAt": "LREAL", "MoveFromSteps": "LREAL", "MoveSteps": "LREAL",
                   "Counted": "LREAL", "MovePending": "BOOL", "Arrived": "BOOL", "Settle": "USINT"} if counted else {})},
              folder="Equipment/Base")
    # Position (an item that has one). A move runs from MoveFrom towards MoveGoal since MoveSince;
    # MoveStart: it has been told to, and begins once the outputs are written.
    where, stop_move, move, sample_position = [], [], [], []
    if pos:
        where = [f"{ACTUAL} := MoveFrom + MoveDir * {num(pos.speed)} * TIME_IN_MS_TO_LREAL(NOW_MONOTONIC() - MoveSince) / 1000.0;",
                 f"IF MoveDir * ({ACTUAL} - MoveGoal) > 0.0 THEN", f"  {ACTUAL} := MoveGoal;", "END_IF;"]
        # A command or a release while moving: the item is where the elapsed time puts it.
        stop_move = [f"IF {MOVING} AND NOT MoveStart THEN", *["  " + line for line in where], "END_IF;",
                     f"{MOVING} := FALSE;", "MoveStart := FALSE;"]
        on = " OR ".join([f"N_{o}" for o in bools] + [f"NE_{o}" for o, x in outs.items() if x.type == "LREAL"]) or "FALSE"
        if pos.hold:
            held = eq.commands[pos.hold][0].values()
            same = " AND ".join([f"(N_{o} = {'TRUE' if held.get(o) else 'FALSE'})" for o in bools]
                                + [f"(NE_{o} = {'TRUE' if o in held else 'FALSE'})" for o, x in outs.items() if x.type == "LREAL"])
            on = f"({on}) AND NOT ({same})"
        move = [
            "IF N_Move THEN",
            f"  IF {HOMED} AND (ABS(N_Goal - {ACTUAL}) >= 0.0005) THEN",
            f"    MoveGoal := N_Goal;\n    MoveFrom := {ACTUAL};",
            f"    MoveDT := MUL_TIME(T#1s, ABS(N_Goal - {ACTUAL}) / {num(pos.speed)});",
            f"    IF N_Goal > {ACTUAL} THEN", "      MoveDir := 1.0;", *output_values(eq, pos.increase, "      "),
            "    ELSE", "      MoveDir := -1.0;", *output_values(eq, pos.decrease, "      "), "    END_IF;",
            f"    {MOVING} := TRUE;\n    MoveStart := TRUE;",
            "  ELSE", *output_values(eq, pos.hold, "    "), "  END_IF;",       # there already, or not knowing where it is
            "  Uncounted := FALSE;", "ELSE", f"  Uncounted := {on};", "END_IF;"]
        # While it is driven by another command it is home only at the switch.
        sample_position = [f"IF {MOVING} AND NOT MoveStart THEN", *["  " + line for line in where],
                           f"ELSIF {pos.home} THEN", f"  {ACTUAL} := {num(pos.home_at)};", f"  {HOMED} := TRUE;",
                           "ELSIF Uncounted THEN", f"  {HOMED} := FALSE;", "END_IF;"]
        if counted:
            where, stop_move, move, sample_position = counted_position(eq, on)
    channel = lambda part: cat(lit("loc["), "Module", lit("/"), "Name", lit(f"/{part}]"))  # noqa: E731
    free = '(Holder = "") OR (C_Holder = Holder)'
    off = "(ModuleState = 8) OR (ModuleState = 9)"                                  # the module Aborting or Aborted
    b.state("START")
    b.state("Init", f"IdCmd := {channel('cmd')};\nIdRelease := {cat(lit('loc['), 'Module', lit('/release]'))};\nIdState := {channel('state')};\n"
                    + (f"IdPub := {ua('WRITE', *pub)};" if ins else 'IdPub := "";'), "INITO")
    # The state is published only when an input or the holder changed, and every 20 samples as a
    # heartbeat (for skills added online): every Modbus poll delivers a sample, and publishing each
    # to every skill overran FORTE's external event queue.
    # The position changes with every sample of a move: it is published five times a second then.
    # A counted position's step count changes with every sample of a move too: it is not a change.
    changed = " OR ".join([*[f"({s} <> L_{s})" for s in ins if s not in (ACTUAL, counted and pos.steps)],
                           "(Holder <> LastHolder)", "(Beat >= 20)",
                           *([f"({MOVING} AND (Beat >= 4))"] if pos else [])])
    b.state("Sample", "\n".join([*[f"{s} := I_{s};" for s in wired], *sample_position, f"Publish := {changed};",
                                 "Beat := Beat + 1;"]))
    b.state("Publish", "\n".join([*[f"L_{s} := {s};" for s in ins if s != ACTUAL], "LastHolder := Holder;", "Beat := 0;"]),
            "STATE")
    # Like a PLC scan, the output image is rewritten every cycle: FORTE's Modbus client drops a
    # write sent while it is not connected, and a cyclic write heals that and reconnects.
    b.state("Refresh", None, "DRIVE")
    b.state("Cmd", "\n".join(["Holder := C_Holder;", *[f"{n} := {c};" for n, c in zip(wanted, received)],
                              *stop_move, *move, 'IF C_Release THEN\n  Holder := "";\nEND_IF;']),
            "MOVE_STOP" if pos else None)
    b.state("Off", "\n".join([*[f"{n} := {'FALSE' if t == 'BOOL' else '0.0'};" for n, t in zip(wanted, types)],
                              *stop_move, *(["Uncounted := FALSE;"] if pos else []), 'Holder := "";', "OffPending := FALSE;"]),
            "MOVE_STOP" if pos else None)
    # Outputs that stay on are kept, all others switched off first; then the new set is switched on.
    b.state("Break", "\n".join(f"O_{o} := O_{o} AND N_{o};" for o in bools) or None, "DRIVE")
    b.state("Make", "\n".join(f"{o} := {n};" for o, n in zip(drive, wanted)) or None, "DRIVE")
    b.state("BreakW")
    b.state("MakeW")
    # A message arriving while the outputs are written would be dropped (no transition for it
    # there); it is marked and handled once the outputs are settled. A command's data (C_*) is the
    # latest message, which is the one that counts.
    for w in ["B", "M"]:
        b.state(f"Queue{w}", "Pending := TRUE;")
        b.state(f"Off{w}", "OffPending := TRUE;")
    b.state("CmdPend", "Pending := FALSE;")
    b.state("Settled")
    if pos:
        # The time of a move runs from when its outputs are on; when it is over the item is at the goal.
        b.state("MoveGo", "MoveStart := FALSE;\nMoveSince := NOW_MONOTONIC();", "MOVE_START")
        if counted:
            # Arrived: the channel counted the move's steps; StepAt is the goal's step, and the goal is
            # published (within half a step of it). Out of time without them: the position is unknown.
            b.state("MoveEnd", "\n".join([*where, "IF Counted >= MoveSteps THEN", f"  {ACTUAL} := MoveGoal;", "ELSE",
                                          f"  {HOMED} := FALSE;", "END_IF;", f"{MOVING} := FALSE;", "Arrived := FALSE;",
                                          *output_values(eq, pos.hold)]), "MOVE_STOP")   # its timer, when it arrived first
            b.state("MoveBegin", "\n".join(counted_begin(eq)))
        else:
            b.state("MoveEnd", "\n".join([f"{ACTUAL} := MoveGoal;", f"{MOVING} := FALSE;", *output_values(eq, pos.hold)]))
    b.state("Report", "LastHolder := Holder;\nBeat := 0;", "STATE")
    b.trans("START", "Init", "INIT")
    b.trans("START", "Sample", "SAMPLE")
    b.trans("START", "Refresh", "REFRESH")
    b.trans("START", "Cmd", f"CMD[{free}]")
    b.trans("START", "Off", 'RELEASE[(R_Holder = Holder) AND (Holder <> "")]')
    b.trans("START", "Off", f"MOD_CHG[{off}]")
    if pos:
        b.trans("START", "MoveEnd", f"MOVE_T[{MOVING} AND NOT MoveStart{' AND NOT MovePending' if counted else ''}]")
        b.trans("MoveEnd", "Break", "1")
    b.trans("Init", "START", "1")
    if counted:
        b.trans("Sample", "MoveBegin", "MovePending")
        b.trans("Sample", "MoveEnd", "Arrived")
        b.trans("MoveBegin", "Break", "1")
    b.trans("Sample", "Publish", "Publish")
    b.trans("Sample", "START", "1")
    b.trans("Publish", "START", "1")
    b.trans("Refresh", "START", "1")
    b.trans("Cmd", "Break", "1")
    b.trans("Off", "Break", "1")
    b.trans("Break", "BreakW", "1")
    b.trans("BreakW", "Make", "DRIVEN")
    b.trans("Make", "MakeW", "1")
    b.trans("MakeW", "Settled", "DRIVEN")
    for w, wait in [("B", "BreakW"), ("M", "MakeW")]:
        b.trans(wait, f"Queue{w}", "CMD")
        b.trans(wait, f"Off{w}", 'RELEASE[(R_Holder = Holder) AND (Holder <> "")]')
        b.trans(wait, f"Off{w}", f"MOD_CHG[{off}]")
        b.trans(f"Queue{w}", wait, "1")
        b.trans(f"Off{w}", wait, "1")
    b.trans("Settled", "Off", "OffPending")
    b.trans("Settled", "CmdPend", "Pending")
    b.trans("CmdPend", "Cmd", free)
    if pos:
        b.trans("CmdPend", "MoveGo", "MoveStart")
        b.trans("Settled", "MoveGo", "MoveStart")
        b.trans("MoveGo", "Report", "1")
    b.trans("CmdPend", "Report", "1")
    b.trans("Settled", "Report", "1")
    b.trans("Report", "START", "1")
    b.write()

    iv = {"Module": "WSTRING", "Name": ("WSTRING", wstr(name)), "UaRoot": "WSTRING", "UaEnable": "BOOL",
          "CycleTime": ("TIME", "T#50ms")}
    # Per IO point: its address (IO_DI and the others: 'sim', 'modbus[...]' or an IO handle name);
    # <point>_Address, as a point's name alone may be a keyword (STEP).
    for s, i in wired.items():
        iv[f"{s}_Address"] = "STRING"
        iv[f"{s}_Sim"] = (i.type, ("TRUE" if i.sim else "FALSE") if i.type == "BOOL" else num(i.sim))
        if i.type == "LREAL":
            iv[f"{s}_Scale"] = ("LREAL", num(i.scale))
    for o, x in outs.items():
        iv[f"{o}_Address"] = "STRING"
        if x.type == "LREAL":
            iv[f"{o}_Gain"], iv[f"{o}_Bias"] = ("LREAL", num(x.gain)), ("LREAL", num(x.bias))
    c = Composite(p, pkg, f"EQ_{name}", (eq.description or name) + "; equipment IO: owns its IO points, writes the "
                  "output values its holder sends, reads its inputs every cycle and reports changes",
                  {"INIT": (list(iv), "EInit")}, {"INITO": ([], "EInit")}, iv, {}, folder="Equipment")
    # A counted position's budget is written before its step output: a run then begins with its budget.
    reads, writes = [f"In_{s}" for s in wired], [f"Out_{o}" for o in sorted(outs, key=lambda o: o != (pos and pos.budget))]
    c.fb("Logic", f"{pkg}::EL_{name}")
    c.fb("Cycle", STD["E_CYCLE"])
    if pos:
        c.fb("MoveT", STD["E_DELAY"])                     # how long a move to a position takes
        c.ev("Logic.MOVE_START", "MoveT.START")
        c.da("Logic.MoveDT", "MoveT.DT")
        c.ev("Logic.MOVE_STOP", "MoveT.STOP")
        c.ev("MoveT.EO", "Logic.MOVE_T")
    c.fb("Mode", q("MOD_StateView"))
    c.fb("SubCmd", subscribe(2 + len(received)), QI="TRUE")
    c.fb("SubRelease", subscribe(1), QI="TRUE")
    c.fb("PubState", publish(len(ins) + 1), QI="TRUE")
    if ins:
        c.fb("PubUa", publish(len(ins)))
    for s, i in wired.items():
        c.fb(f"In_{s}", q("IO_" + IO_TYPE[("in", i.type)]))
    for o, x in outs.items():
        c.fb(f"Out_{o}", q("IO_" + IO_TYPE[("out", x.type)]))
    c.group("Core", "One holder at a time, break before make, all off on release or abort; scanned every CycleTime",
            ["Logic", "Cycle", *(["MoveT"] if pos else [])], dx=7500,
            dy=1800 + 260 * max(len(received) + len(ins) + 8, len(drive) + len(ins) + 6))
    c.group("Channels", "Local channels to and from the skills (cmd, release, state), the module's state, and the "
            "inputs over OPC UA", ["SubCmd", "SubRelease", "PubState", "PubUa", "Mode"],
            dy=1800 + 260 * (len(received) + 6))
    c.group("Inputs", "The equipment's sensors: read every cycle, one block per IO point", reads, dy=3800)
    c.group("Outputs", "The equipment's actuators: written on a change and every cycle, one block per IO point",
            writes, dy=3800)
    c.chain("INIT", ["Logic", "Mode", "SubCmd", "SubRelease", "PubState", *(["PubUa"] if ins else []), *reads, *writes],
            ["Cycle.START", "INITO"])
    for v in ["Module", "Name", *(["UaRoot"] if ins else [])]:
        c.da(v, "Logic." + v)
    c.da("Module", "Mode.Module")
    c.da("Logic.IdCmd", "SubCmd.ID")
    c.da("Logic.IdRelease", "SubRelease.ID")
    c.da("Logic.IdState", "PubState.ID")
    if ins:
        c.da("Logic.IdPub", "PubUa.ID")
        c.da("UaEnable", "PubUa.QI")
    c.da("CycleTime", "Cycle.DT")
    c.ev("SubCmd.IND", "Logic.CMD")
    for k, v in enumerate(["C_Holder", "C_Release", *received], 1):
        c.da(f"SubCmd.RD_{k}", f"Logic.{v}")
    c.ev("SubRelease.IND", "Logic.RELEASE")
    c.da("SubRelease.RD_1", "Logic.R_Holder")
    c.ev("Mode.CHG", "Logic.MOD_CHG")
    c.da("Mode.State", "Logic.ModuleState")
    c.ev("Cycle.EO", "Logic.REFRESH")
    if reads:
        c.ev("Cycle.EO", reads[0] + ".REQ")
        for a, z in zip(reads, reads[1:]):
            c.ev(a + ".CNF", z + ".REQ")
        c.ev(reads[-1] + ".CNF", "Logic.SAMPLE")
    else:
        c.ev("Cycle.EO", "Logic.SAMPLE")
    for k, (s, i) in enumerate(ins.items(), 1):
        if not i.computed:
            c.da(f"{s}_Address", f"In_{s}.Address")
            c.da(f"{s}_Sim", f"In_{s}.SimValue")
        if i.type == "LREAL" and not i.computed:
            c.da(f"{s}_Scale", f"In_{s}.Scale")
        if not i.computed:
            c.da(f"In_{s}.IN", f"Logic.I_{s}")
        c.da(f"Logic.{s}", f"PubState.SD_{k}", f"PubUa.SD_{k}")
    c.da("Logic.Holder", f"PubState.SD_{len(ins) + 1}")
    c.ev("Logic.STATE", "PubState.REQ", *(["PubUa.REQ"] if ins else []))
    if writes:
        c.ev("Logic.DRIVE", writes[0] + ".REQ")
        for a, z in zip(writes, writes[1:]):
            c.ev(a + ".CNF", z + ".REQ")
        c.ev(writes[-1] + ".CNF", "Logic.DRIVEN")
    else:
        c.ev("Logic.DRIVE", "Logic.DRIVEN")
    for o, x in outs.items():
        c.da(f"{o}_Address", f"Out_{o}.Address")
        c.da(f"Logic.O_{o}", f"Out_{o}.OUT")
        if x.type == "LREAL":
            c.da(f"Logic.E_{o}", f"Out_{o}.EN")
            c.da(f"{o}_Gain", f"Out_{o}.Gain")
            c.da(f"{o}_Bias", f"Out_{o}.Bias")
    c.write()


# --------------------------------------------------------------------------------------------
# Skill primitives and module level skills
# --------------------------------------------------------------------------------------------

def described(params: dict[str, Parameter]) -> str:
    """Parameters for a type comment: name [unit] range, default."""
    return "; ".join(f"{n} [{pr.unit or '-'}] {pr.minimum}..{pr.maximum}, default {pr.default}"
                     for n, pr in params.items()) or "none"


def published(base: str, folder: str, names) -> str:
    """ST expression of the OPC UA ID that publishes ``names`` below ``<base>/<folder>/``."""
    names, terms = list(names), []
    for i, n in enumerate(names):
        terms += [base, lit(f"/{folder}/{n}" + (";" if i < len(names) - 1 else ""))]
    return ua("WRITE", *terms)


def ua_literal(kind: str, paths) -> str:
    """The same as a WSTRING literal, for the ID of an instance in the application."""
    return wstr(f"opc_ua[{kind};{';'.join(paths)}]")


def used_inputs(skill: Skill, eq: Equipment | None) -> list[str]:
    """Equipment inputs a skill primitive reads (contract, end condition, argument, results)."""
    if eq is None:
        return []
    words = set()
    for expr in [skill.precondition, skill.postcondition, skill.invariant, skill.arg]:
        if isinstance(expr, str):
            words |= names(expr)
    words |= set(skill.results.values())
    return [s for s in eq.inputs if s in words]


def start_method(n: Wiring, params: dict[str, Parameter], latches: dict[str, str], start: dict,
                 publish_params: dict, defaults: bool, results: list[str] = ()) -> tuple[list[str], str]:
    """The Start method of a skill whose core is the instance ``Control`` (SKILL_Core) in ``n``.

    UaStart (Start(Session, parameters...) -> [Accepted, ErrorID, results...]): answered when it is refused, or when
    the run it started ends, with the run's results (the outputs ``results`` names, in order). Each parameter latch checks
    its argument and passes
    the result on, the last one to Control.START_REQ. Control.RUN latches the arguments (or the
    defaults, for a start from a parent) one after the other and PubParams publishes them.
    ``latches``: parameter -> latch instance; ``start``, ``publish_params``: parameter values of
    UaStart and PubParams; ``defaults``: the latches get the default as a value (else the caller
    wires it). Returns the INIT chain after Control and the event that fires once the values are
    latched.
    """
    n.fb("UaStart", server(2 + len(results), 1 + len(params)), **start)
    n.da("Control.StartMethodId", "UaStart.ID")
    n.da("UaStart.RD_1", "Control.Session")
    n.ev("Control.START_RSP", "UaStart.RSP")
    n.da("Control.Accepted", "UaStart.SD_1")
    n.da("Control.StartError", "UaStart.SD_2")
    for k, source in enumerate(results, 3):
        n.da(source, f"UaStart.SD_{k}")
    if not params:
        n.ev("UaStart.IND", "Control.START_REQ")
        return ["UaStart"], "Control.RUN"
    chain = [latches[x] for x in params]
    for k, (x, pr) in enumerate(params.items()):
        bounds = {v: pr.literal(b) for v, b in (("Lower", pr.minimum), ("Upper", pr.maximum)) if b is not None}
        n.fb(chain[k], q(f"SKILL_Param_{pr.type}"), **({"Default": pr.literal()} if defaults else {}), **bounds)
        n.da(f"UaStart.RD_{k + 2}", f"{chain[k]}.Requested")
        n.da("Control.CalledByClient", f"{chain[k]}.CalledByClient")
        n.da(f"{chain[k]}.Value", f"PubParams.SD_{k + 1}")
    n.fb("PubParams", publish(len(params)), **publish_params)
    n.ev("UaStart.IND", chain[0] + ".CHECK")
    n.ev("Control.RUN", chain[0] + ".LATCH")
    for a, z in zip(chain, chain[1:]):
        n.ev(a + ".CHECKED", z + ".CHECK")
        n.da(a + ".AllInRange", z + ".PreviousInRange")
        n.ev(a + ".LATCHED", z + ".LATCH")
    n.ev(chain[-1] + ".CHECKED", "Control.START_REQ")
    n.da(chain[-1] + ".AllInRange", "Control.ParamsInRange")
    n.ev(chain[-1] + ".LATCHED", "PubParams.REQ")
    n.ev("PubParams.INITO", "PubParams.REQ")           # publishes the defaults once
    return ["UaStart", *chain, "PubParams"], chain[-1] + ".LATCHED"


def make_equipment_view(p: Project, pkg: str, name: str, eq: Equipment):
    """EV_<name>: at INIT names the equipment's two channels (from the module's name; the item's is
    this type's); then types its state channel for the skills (a subscriber's ANY outputs must end on
    typed pins)."""
    ins = eq.inputs
    channel = lambda which: cat(lit("loc["), "Module", lit(f"/{name}/{which}]"))  # noqa: E731
    Simple(p, pkg, f"EV_{name}", f"Names {name}'s channels; typed view of its state channel (inputs and holder)",
           {"INIT": (["Module"], "EInit"), "REQ": [*[f"I_{s}" for s in ins], "I_Holder"]},
           {"INITO": (["IdState", "IdCmd"], "EInit"), "CNF": [*ins, "Holder"]},
           {"Module": "WSTRING", **{f"I_{s}": i.type for s, i in ins.items()},
            "I_Holder": "WSTRING"},
           {**{s: i.type for s, i in ins.items()}, "Holder": "WSTRING", "IdState": "WSTRING", "IdCmd": "WSTRING"},
           {"INIT": (f"IdState := {channel('state')};\nIdCmd := {channel('cmd')};", "INITO"),
            "REQ": ("\n".join([*[f"{s} := I_{s};" for s in ins], "Holder := I_Holder;"]), "CNF")},
           folder="Equipment/Base").write()


def make_equipment_port(p: Project, pkg: str, name: str, eq: Equipment):
    """EP_<name>: the equipment as a skill sees it, the same in every skill that uses it. On its socket
    Skill (AEquipment, from the run's plug) SEND plays a command (its output values, phase by phase, from
    the command table EC_<name>) on the item's command channel and PLAYED answers; STATE gives the
    item's newest state (its inputs and who holds it)."""
    ins, sent, arg = eq.inputs, message(eq, "N_", "NE_"), takes_arg(eq)
    send = ["Holder", "Command", *(["Arg"] if arg else []), "Release"]
    iv = {"Module": "WSTRING"}
    ov = {**{s: i.type for s, i in ins.items()}, "EqHolder": "WSTRING"}
    c = Composite(p, pkg, f"EP_{name}", f"{name} as its skills see it: a command on the socket Skill (AEquipment: "
                  "SEND, PLAYED when all phases are out) goes out on its command channel; STATE gives its inputs and "
                  "holder", {"INIT": (["Module"], "EInit")},
                  {"INITO": ([], "EInit"), "STATE": [*ins, "EqHolder"]}, iv, ov, folder="Equipment/Ports")
    c.adapters(sockets={"Skill": q("AEquipment")})
    c.fb("EqView", f"{pkg}::EV_{name}")
    c.fb("EqState", subscribe(len(ins) + 1), QI="TRUE")
    c.fb("Driver", f"{pkg}::EC_{name}")           # what the skills' commands mean for this equipment
    c.fb("PhaseT", STD["E_DELAY"])
    c.fb("EqCmd", publish(2 + len(sent)), QI="TRUE")
    c.chain("INIT", ["EqView", "EqState", "EqCmd"], "INITO")
    c.da("Module", "EqView.Module")
    c.da("EqView.IdState", "EqState.ID")
    c.da("EqView.IdCmd", "EqCmd.ID")
    c.ev("EqState.IND", "EqView.REQ")
    for k, s in enumerate([*ins, "Holder"], 1):
        c.da(f"EqState.RD_{k}", f"EqView.I_{s}")
    c.ev("EqView.CNF", "STATE")
    for s in ins:
        c.da(f"EqView.{s}", s)
    c.da("EqView.Holder", "EqHolder")
    c.ev("Skill.SEND", "Driver.PLAY")
    for v in send:
        c.da(f"Skill.{v}", f"Driver.{v}")
    c.ev("Driver.OUT", "EqCmd.REQ")
    for k, v in enumerate(["O_Holder", "O_Release", *sent], 1):
        c.da(f"Driver.{v}", f"EqCmd.SD_{k}")
    c.ev("Driver.PHASE_START", "PhaseT.START")
    c.da("Driver.PhaseDT", "PhaseT.DT")
    c.ev("Driver.PHASE_STOP", "PhaseT.STOP")
    c.ev("PhaseT.EO", "Driver.PHASE_T")
    c.ev("Driver.PLAYED", "Skill.PLAYED")
    c.group("StateIn", "The equipment's state in: its inputs and who holds it, from its state channel",
            ["EqState", "EqView"], dx=5200, dy=1800 + 260 * (len(ins) + 4))
    c.group("CommandOut", "A command out: its output values, phase by phase (the command table), on the command channel",
            ["Driver", "PhaseT", "EqCmd"], dx=5200, dy=1800 + 260 * (len(sent) + 6))
    c.write()


def make_skill_contract(p: Project, pkg: str, name: str, skill: Skill, eq: Equipment | None):
    """SC_<name>: what the skill primitive is, told to SKILL_Run through the plug Run (AContract). At
    START (with the parameters) the command, its argument, the closing command and how long it may run
    (Timed: it ends after RunTime; else RunTime is its timeout); at START and at every new state of the
    equipment (SAMPLE) the precondition, postcondition and invariant (Pre, Post, Inv), and the results.
    At INIT it names the OPC UA variables of its parameters and results. The only type a new primitive
    needs."""
    params, results = skill.parameters, skill.results
    ins = eq.inputs if eq else {}
    used = used_inputs(skill, eq)
    timed = skill.after is not None
    after = skill.after if isinstance(skill.after, str) else num(skill.after or 0)
    arg = (skill.arg if isinstance(skill.arg, str) else num(skill.arg)) if skill.arg is not None else "0.0"
    ids = [*(["IdParams"] if params else []), *(["IdResults"] if results else [])]
    ua_in = ["UaRoot", "UaPath"] if ids else []
    out_results = [f"R_{r}" for r in results]
    holder = eq is not None
    iv = {**{v: "WSTRING" for v in ua_in}, **{n: pr.type for n, pr in params.items()},
          **({} if timed else {"Timeout": "TIME"}), **{s: ins[s].type for s in used},
          **({"EqHolder": "WSTRING"} if holder else {})}
    ov = {**{f"R_{r}": ins[src].type for r, src in results.items()}, **{i: "WSTRING" for i in ids}}
    what = (f"{skill.equipment}.{skill.command} until {skill.postcondition or f'{after} s'}" if eq
            else f"waits {after} s")
    b = Basic(p, pkg, f"SC_{name}", f"{name}: Precondition {skill.precondition}; {what}; Invariant {skill.invariant}",
              {"INIT": (ua_in, "EInit"), "START": [*params, *([] if timed else ["Timeout"])],
               "SAMPLE": [*used, *(["EqHolder"] if holder else [])]},
              {"INITO": (ids, "EInit"), **({"RESULTS": out_results} if results else {})},
              iv, ov, folder="Skills/Contract")
    b.adapters(plugs={"Run": q("AContract")})
    base = cat("UaRoot", "UaPath")
    init = [*([f"IdParams := {published(base, 'Parameters', params)};"] if params else []),
            *([f"IdResults := {published(base, 'Results', results)};"] if results else [])]
    start = [f"Run.Timed := {'TRUE' if timed else 'FALSE'};",
             f"Run.RunTime := MUL_TIME(T#1s, {after});" if timed else "Run.RunTime := Timeout;",
             f"Run.Command := {eq.code(skill.command) if eq else 0};", f"Run.Arg := {arg};",
             f"Run.StopCommand := {eq.code(skill.stop) if eq and skill.stop else 0};"]
    evaluate = [f"Run.Pre := {skill.precondition};", f"Run.Post := {skill.postcondition or 'FALSE'};",
                f"Run.Inv := {skill.invariant};", *[f"R_{r} := {src};" for r, src in results.items()]]
    told = ["RESULTS"] if results else []
    b.state("Wait")
    b.state("Init", "\n".join(init) or None, "INITO")
    b.state("Start", "\n".join(start))
    b.state("Started", "\n".join(evaluate), "Run.START", told, algorithm="Evaluate")
    if holder:
        b.state("Sample", "Run.EqHolder := EqHolder;")       # who holds the equipment now, for the run
        b.state("Judge", "\n".join(evaluate), "Run.SAMPLE", told, algorithm="Evaluate")
    else:
        b.state("Sample", "\n".join(evaluate), "Run.SAMPLE", told, algorithm="Evaluate")
    b.trans("Wait", "Init", "INIT")
    b.trans("Init", "Wait", "1")
    b.trans("Wait", "Start", "START")
    b.trans("Start", "Started", "1")
    b.trans("Started", "Wait", "1")
    b.trans("Wait", "Sample", "SAMPLE")
    if holder:
        b.trans("Sample", "Judge", "1")
        b.trans("Judge", "Wait", "1")
    else:
        b.trans("Sample", "Wait", "1")
    b.write()


def make_skill(p: Project, pkg: str, name: str, skill: Skill, eq: Equipment | None):
    """SK_<name>: skill primitive CFB: SKILL_Core, the Start method with the parameter latches, the
    skill's contract SC_<name>, the run every primitive shares (SKILL_Run) and the equipment's port."""
    params, results = skill.parameters, list(skill.results)
    make_skill_contract(p, pkg, name, skill, eq)
    sensor = skill.postcondition is not None
    iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaPath": "WSTRING", "UaEnable": "BOOL", "Methods": "BOOL",
          "Holder": "WSTRING", "ReleaseAfter": ("BOOL", "TRUE"), "Modes": ("USINT", str(ALL_MODES)),
          **({"Timeout": ("TIME", tlit(skill.timeout))} if sensor else {}),
          **{n: (pr.type, pr.literal()) for n, pr in params.items()}}
    ins = eq.inputs if eq else {}
    ov = {"State": "USINT", "ErrorID": "UINT", **{f"R_{r}": ins[s].type for r, s in skill.results.items()}}
    c = Composite(p, pkg, f"SK_{name}", f"Skill primitive {name}: {skill.description or name} (parameters: "
                  f"{described(params)}). OPC UA Start(Session, parameters...) -> [Accepted, ErrorID, "
                  "results...] when refused or when the run ends; Stop/Abort/Reset(Session) -> [Accepted, ErrorID]; START/HALT/ABORT/RESET from a parent -> SUCCESS or FAILURE(ErrorID)",
                  {"INIT": (list(iv), "EInit"), "START": list(params), "HALT": [], "ABORT": [], "RESET": []},
                  {"INITO": ([], "EInit"), "SUCCESS": [f"R_{r}" for r in results], "FAILURE": ["ErrorID"]},
                  iv, ov, folder="Skills")
    c.fb("Control", q("SKILL_Core"))
    c.fb("Contract", f"{pkg}::SC_{name}")
    start, go = start_method(c, params, {x: f"Par_{x}" for x in params}, {}, {}, defaults=False,
                             results=[f"Contract.R_{r}" for r in results])
    if results:
        c.fb("PubResults", publish(len(results)))
    c.fb("Run", q("SKILL_Run"))
    # Which equipment: its port's type (EP_<Item>); without equipment a stand-in plays every command at once.
    c.fb("Port", f"{pkg}::EP_{skill.equipment}" if eq else q("SKILL_NoEquipment"))
    # The contract names the OPC UA variables before PubParams and PubResults initialise.
    c.chain("INIT", ["Control", "Contract", *start, *(["PubResults"] if results else []), "Run",
                     *(["Port"] if eq else [])], "INITO")
    for v in ["Module", "UaRoot", "UaPath", "UaEnable", "Methods", "Modes"]:
        c.da(v, f"Control.{v}")
    c.da("Methods", "UaStart.QI")
    for ev in ["START", "HALT", "ABORT", "RESET"]:
        c.ev(ev, f"Control.{ev}")
    c.ev("Control.SUCCESS", "SUCCESS")
    c.ev("Control.FAILURE", "FAILURE")
    c.da("Control.State", "State")
    c.da("Control.ErrorID", "ErrorID")
    # The contract: what the skill is, at its start and at each new state of the equipment.
    if params or results:
        c.da("UaRoot", "Contract.UaRoot")
        c.da("UaPath", "Contract.UaPath")
    if sensor:
        c.da("Timeout", "Contract.Timeout")
    if params:
        c.da("UaEnable", "PubParams.QI")
        c.da("Contract.IdParams", "PubParams.ID")
        for x in params:
            c.da(x, f"Par_{x}.Default")
            c.da(f"Par_{x}.Value", f"Contract.{x}")
    c.ev(go, "Contract.START")
    if results:
        c.da("UaEnable", "PubResults.QI")
        c.da("Contract.IdResults", "PubResults.ID")
        c.ev("Run.DONE", "PubResults.REQ")
        for k, r in enumerate(results, 1):
            c.da(f"Contract.R_{r}", f"PubResults.SD_{k}", f"R_{r}")
    # The run, the same in every primitive: the contract plugs into it, it plugs into the equipment.
    c.ad("Contract.Run", "Run.Contract")
    c.ad("Run.Equipment", "Port.Skill")
    c.da("Holder", "Run.Holder")
    c.da("ReleaseAfter", "Run.ReleaseAfter")
    c.ev("Control.HALT_SEQ", "Run.HALT")
    c.ev("Control.ABORT_SEQ", "Run.ABORT")
    c.ev("Control.RUN_STOPPING", "Control.STOPPING_DONE")          # a primitive has no stop procedure
    c.ev("Run.DONE", "Control.EXECUTE_DONE")
    c.ev("Run.FAILED", "Control.EXECUTE_FAILED")
    c.ev("Run.HALTED", "Control.EXECUTE_FAILED")
    c.da("Run.ErrorID", "Control.ExecuteError")
    if eq:
        # The equipment's state, through its port, to the contract (which judges it for the run).
        c.da("Module", "Port.Module")
        c.ev("Port.STATE", "Contract.SAMPLE")
        for s in used_inputs(skill, eq):
            c.da(f"Port.{s}", f"Contract.{s}")
        c.da("Port.EqHolder", "Contract.EqHolder")
        c.da("Run.EquipmentFree", "Control.EquipmentFree")
    c.group("SkillControl", "State machine and OPC UA: Start(Session, parameters) with the range check, Stop, Abort, "
            "Reset; State, parameters and results published", ["Control", *start, "PubResults"], dy=4600)
    c.group("Execution", "What the skill is (its contract) and one run of it, the same for every primitive",
            ["Contract", "Run"], dx=7000, dy=1800 + 260 * (len(used_inputs(skill, eq)) + len(params) + 12))
    c.group("Equipment", "The equipment as the skill sees it: its state in, the command out",
            ["Port"], dx=5200, dy=1800 + 260 * (len(ins) + 6))
    c.write()


def result_type(spec: ModuleSpec, steps: list[Step], source: str) -> str:
    """Type of a sequence result ``<step>.<result>``: the equipment input behind the step's result; a formula's is LREAL."""
    if not binding.RESULT.match(source):
        return "LREAL"
    step_name, _, res = source.partition(".")
    return spec.result(next(s for s in steps if s.name == step_name).skill, res).type


# --------------------------------------------------------------------------------------------
# Application and system
# --------------------------------------------------------------------------------------------

def result_pin(source: str) -> str:
    """The output of a step's block that holds its result ``<step>.<result>``."""
    step, _, result = source.partition(".")
    return f"{step}.R_{result}"


def formula_type(owner: str, flow_name: str, step: str, param: str) -> str:
    """The block type that computes what a step of a module level skill's flow is handed by a formula."""
    return f"BF_{owner}_{flow_name}_{step}_{param}"


def result_formula_type(owner: str, flow_name: str, result: str) -> str:
    """The block type that computes a result of a module level skill that is a formula."""
    return formula_type(owner, flow_name, "Result", result)


def make_formulas(p: Project, spec: ModuleSpec):
    """BF_<skill>_<flow>_<step>_<input>: for each input of a step a formula is bound to (modgen.binding), a block that
    computes it at REQ from its pins (the parameters and results it names) and gives it at CNF (OUT); the flow starts the
    step on CNF."""
    for owner, comp in spec.composites.items():
        for flow_name, nodes in (("Execute", comp.execute), ("Stop", comp.stop)):
            for step in walk(nodes):
                for param, value in step.bind.items():
                    if binding.kind(value, comp.parameters) != "formula":
                        continue
                    formula = binding.parse(value)
                    pins = [binding.pin(n) for n in formula.names]
                    Simple(p, spec.package, formula_type(owner, flow_name, step.name, param),
                           f"{owner}: what {step.name}.{param} is handed, {value}",
                           {"REQ": pins}, {"CNF": ["OUT"]}, {pin_: "LREAL" for pin_ in pins}, {"OUT": "LREAL"},
                           {"REQ": (f"OUT := {binding.st(formula)};", "CNF")}, folder="Skills/Bindings").write()
        for result, value in comp.results.items():
            if binding.kind(value, comp.parameters) != "formula":
                continue
            formula = binding.parse(value)
            pins = [binding.pin(n) for n in formula.names]
            Simple(p, spec.package, result_formula_type(owner, "Execute", result), f"{owner}: its result {result}, {value}",
                   {"REQ": pins}, {"CNF": ["OUT"]}, {pin_: "LREAL" for pin_ in pins}, {"OUT": "LREAL"},
                   {"REQ": (f"OUT := {binding.st(formula)};", "CNF")}, folder="Skills/Bindings").write()


def target_of(spec: ModuleSpec) -> str:
    """The target an application is written for: ``application`` hands on a specification with that one only."""
    return next(iter(spec.targets))


def skill_instance(net, spec: ModuleSpec, step: Step, x, y, ua_path: str, token: str, top: bool, methods: bool,
                   ua_root: str):
    """An SK_ instance for a step, with its constant parameter bindings; ``top``: it releases its
    equipment with its final command (ReleaseAfter)."""
    skill = spec.skills[step.skill]
    params = {"Module": wstr(spec.module), "UaRoot": ua_root, "UaPath": wstr(ua_path), "UaEnable": "TRUE",
              "Methods": "TRUE" if methods else "FALSE"}
    if skill.member:
        member = spec.members[skill.member]
        params |= {"Endpoint": wstr(member.endpoints[target_of(spec)]), "MemberRoot": wstr(member.opcua_root),
                   "SkillPath": wstr(f"/Skills/{skill.skill}"), "MemberSession": wstr(spec.module)}
    else:
        params |= {"Holder": wstr(token), "ReleaseAfter": "TRUE" if top else "FALSE"}
    if methods and mode_mask(skill.modes) != ALL_MODES:      # a step is started by its parent: no mode asked
        params["Modes"] = str(mode_mask(skill.modes))
    for n, v in step.bind.items():
        if not isinstance(v, str):
            params[n] = value_lit(v, skill.parameters[n].type)
    return fb(net, step.name, f"{spec.package}::SK_{step.skill}", x, y, **params)


def sequence(net, spec: ModuleSpec, name: str, steps: list, x, y, ua_prefix: str, token: str | None,
             comment: str, params: dict[str, Parameter] | None = None, results: dict[str, str] | None = None,
             parent_events: bool = True):
    """Subapp running ``steps``: START -> DONE, any FAILURE -> FAILED(ErrorID). Steps one after the
    other are a flow without blocks; one pattern builds both (``flow``).

    ``token``: the lock token of a module level skill (its steps keep its equipment); None for a
    procedure (each step takes and releases its equipment itself).
    """
    return flow(net, spec, name, steps, x, y, ua_prefix, token, comment, params, results, parent_events)


@dataclass
class Block:
    """A part of a flow, as its connections see it: the event inputs that start it, the event outputs
    that say it is done, and its failures (event output, ErrorID output) not handled inside it."""
    starts: list[str]
    done: list[str]
    failures: list[tuple[str, str]] = field(default_factory=list)


def flow(net, spec: ModuleSpec, name: str, nodes: list, x, y, ua_prefix: str, token: str | None, comment: str,
         params: dict[str, Parameter] | None = None, results: dict[str, str] | None = None, parent_events: bool = True):
    """Subapp running a flow (module rules, rule set 2): steps one after the other; a parallel block
    starts its branches at once and its SKILL_Join<n> (named like the block) says when all are done,
    or halts the others when one fails; a decision's conditions (SKILL_Condition_<type>, named
    ``<decision>_C<k>``) choose a branch, which ends in its SKILL_Merge (named like the decision).

    Every step of a module level skill holds the skill's equipment under the skill's name and gives up
    nothing itself: which step uses an item last depends on the path, and the skill's Control releases
    everything when a run ends. A procedure's steps take and give up their own. Results come from steps
    that run on every path."""
    params, results = params or {}, results or {}
    ei = {"INIT": ([], "EInit"), "START": list(params)}
    if parent_events:
        ei.update({"HALT": [], "ABORT": [], "RESET": []})
    every = list(walk(nodes))
    rtypes = {r: result_type(spec, every, src) for r, src in results.items()}
    eo = {"INITO": ([], "EInit"), "DONE": list(results), "FAILED": ["ErrorID"]}
    _, inner = subapp(net, name, x, y, comment, ei, eo, {n: pr.type for n, pr in params.items()},
                      {"ErrorID": "UINT", **rtypes})
    ua_root = wstr(spec.opcua_root)
    ev: list[tuple[str, str]] = []
    da: list[tuple[str, str]] = []
    column = count()
    holder = token or ua_prefix.strip("/")

    def at() -> int:
        return 1000 + next(column) * 5000

    def merged(failures: list[tuple[str, str]], prefix: str, row: int) -> tuple[str, str]:
        """One failure of several (SKILL_FailMerge pairwise: a data input takes one connection)."""
        event, error = failures[0]
        for i, (e, err) in enumerate(failures[1:], 1):
            m = f"{prefix}{i}"
            fb(inner, m, q("SKILL_FailMerge"), at(), row + 3000)
            ev.extend([(event, f"{m}.FAIL_1"), (e, f"{m}.FAIL_2")])
            da.extend([(error, f"{m}.Error1"), (err, f"{m}.Error2")])
            event, error = f"{m}.FAIL", f"{m}.Error"
        return event, error

    def condition(c, owner: str, ids: count, row: int) -> tuple[str, list[str], list[str]]:
        """(the event input that evaluates it, its YES outputs, its NO outputs)."""
        if isinstance(c, Comparison):
            inst = f"{owner}_C{next(ids)}"
            typ = params[c.operand].type if c.operand in params else result_type(spec, every, c.operand)
            value = ("TRUE" if c.value else "FALSE") if typ == "BOOL" else value_lit(c.value, typ)
            fb(inner, inst, q(f"SKILL_Condition_{typ}"), at(), row, Expected=value, Operator=f"'{c.op}'")
            step_, _, res = c.operand.partition(".")
            da.append((c.operand if not res else f"{step_}.R_{res}", f"{inst}.Operand"))
            return f"{inst}.EVAL", [f"{inst}.YES"], [f"{inst}.NO"]
        parts = [condition(inner_, owner, ids, row) for inner_ in (c.all if isinstance(c, AllOf) else c.any)]
        for a, b in zip(parts, parts[1:]):
            ev.extend((out, b[0]) for out in (a[1] if isinstance(c, AllOf) else a[2]))
        if isinstance(c, AllOf):
            return parts[0][0], parts[-1][1], [o for part in parts for o in part[2]]
        return parts[0][0], [o for part in parts for o in part[1]], parts[-1][2]

    def node_block(node, row: int) -> Block:
        if isinstance(node, Step):
            skill_instance(inner, spec, node, at(), row, f"{ua_prefix}/{node.name}", holder, token is None, False, ua_root)
            computed = []
            for p_, v in node.bind.items():
                how = binding.kind(v, params)
                if how == "parameter":
                    da.append((v, f"{node.name}.{p_}"))
                elif how == "result":
                    da.append((result_pin(v), f"{node.name}.{p_}"))
                elif how == "formula":
                    # Computed by a block of its own as the step starts (formula_type), from the parameters and results.
                    calc = f"{node.name}_{p_}"
                    fb(inner, calc, f"{spec.package}::{formula_type(token or '', name, node.name, p_)}", at(), row + 2500)
                    da.extend((n_ if n_ in params else result_pin(n_), f"{calc}.{binding.pin(n_)}")
                              for n_ in binding.parse(v).names)
                    da.append((f"{calc}.OUT", f"{node.name}.{p_}"))
                    computed.append(calc)
            ev.extend((f"{a}.CNF", f"{b}.REQ") for a, b in zip(computed, computed[1:]))
            if computed:
                ev.append((f"{computed[-1]}.CNF", f"{node.name}.START"))
            return Block([f"{computed[0]}.REQ" if computed else f"{node.name}.START"], [f"{node.name}.SUCCESS"],
                         [(f"{node.name}.FAILURE", f"{node.name}.ErrorID")])
        if isinstance(node, Parallel):
            join, n = node.name, len(node.branches)
            fb(inner, join, q(f"SKILL_Join{n}"), at(), row)
            branches = [build(branch, row + (i + 1) * 6000) for i, branch in enumerate(node.branches)]
            for i, b in enumerate(branches, 1):
                ev.extend((d, f"{join}.DONE_{i}") for d in b.done)
                event, error = merged(b.failures, f"{join}_Fail{i}_", row)
                ev.append((event, f"{join}.FAILED_{i}"))
                da.append((error, f"{join}.Error{i}"))
            ev.extend((f"{join}.HALT", f"{s.name}.HALT") for branch in node.branches for s in walk(branch))
            # The join first: it forgets the last run before a branch can report.
            return Block([f"{join}.START", *[s for b in branches for s in b.starts]], [f"{join}.DONE"],
                         [(f"{join}.FAILED", f"{join}.Error")])
        meet = node.name
        entry, yes, no = condition(node.condition, meet, count(1), row)
        fb(inner, meet, q("SKILL_Merge"), at(), row)
        then = build(node.then, row + 6000)
        ev.extend((y_, s_) for y_ in yes for s_ in then.starts)
        ev.extend((d, f"{meet}.EI1") for d in then.done)
        failures = list(then.failures)
        if node.otherwise:
            other = build(node.otherwise, row + 12000)
            ev.extend((n_, s_) for n_ in no for s_ in other.starts)
            ev.extend((d, f"{meet}.EI2") for d in other.done)
            failures += other.failures
        else:
            ev.extend((n_, f"{meet}.EI2") for n_ in no)
        return Block([entry], [f"{meet}.EO"], failures)

    def build(seq: list, row: int) -> Block:
        whole: Block | None = None
        for node in seq:
            part = node_block(node, row)
            if whole is None:
                whole = part
                continue
            ev.extend((d, s_) for d in whole.done for s_ in part.starts)
            whole = Block(whole.starts, part.done, whole.failures + part.failures)
        return whole

    top = build(nodes, y)
    ev.extend(("START", s_) for s_ in top.starts)
    # A result that is a formula is computed by a block of its own once the flow is done, before DONE (result_formula_type).
    computed = []
    for r, src in results.items():
        if binding.kind(src, params) != "formula":
            continue
        calc = f"Result_{r}"
        fb(inner, calc, f"{spec.package}::{result_formula_type(token or '', name, r)}", at(), y + 2500)
        da.extend((n_ if n_ in params else result_pin(n_), f"{calc}.{binding.pin(n_)}") for n_ in binding.parse(src).names)
        da.append((f"{calc}.OUT", r))
        computed.append(calc)
    if computed:
        ev.extend((d, f"{computed[0]}.REQ") for d in top.done)
        ev.extend((f"{a}.CNF", f"{b}.REQ") for a, b in zip(computed, computed[1:]))
        ev.append((f"{computed[-1]}.CNF", "DONE"))
    else:
        ev.extend((d, "DONE") for d in top.done)
    event, error = merged(top.failures, "Fail", y)
    ev.append((event, "FAILED"))
    da.append((error, "ErrorID"))
    names_ = [s_.name for s_ in every]
    ev += [("INIT", names_[0] + ".INIT"), (names_[-1] + ".INITO", "INITO")]
    ev += [(a + ".INITO", b + ".INIT") for a, b in zip(names_, names_[1:])]
    if parent_events:
        for e in ["HALT", "ABORT", "RESET"]:
            ev += [(e, f"{n_}.{e}") for n_ in names_]
    for r, src in results.items():
        if binding.kind(src, params) == "formula":
            continue
        st, _, res = src.partition(".")
        da.append((f"{st}.R_{res}", r))
    connections(inner, ev, da)
    return name


def module_skill(net, spec: ModuleSpec, name: str, x, y):
    """Subapp of a module level skill, of library instances only: Control (SKILL_Core), the Start
    method with one latch per parameter (named like the parameter) and the OPC UA publishers; then
    the Execute sequence and the optional Stop sequence. Control gives up all the skill holds at
    every end of a run (ReleaseAll, on the module's release channel). Its OPC UA IDs are
    written as values, since no type of its own computes them."""
    comp = spec.composites[name]
    _, inner = subapp(net, name, x, y, f"Module level skill {name}: {comp.description}".rstrip(": "),
                      {"INIT": ([], "EInit")}, {"INITO": ([], "EInit")})
    n = SubNet(inner)
    root, path = spec.opcua_root, f"/Skills/{name}"
    methods = "TRUE" if comp.offered else "FALSE"
    n.fb("Control", q("SKILL_Core"), Module=wstr(spec.module), UaRoot=wstr(root), UaPath=wstr(path),
         UaEnable="TRUE", Methods=methods, Holder=wstr(name), ReleaseAll="TRUE" if spec.uses(name) else "FALSE",
         **({"Modes": str(mode_mask(comp.modes))} if mode_mask(comp.modes) != ALL_MODES else {}))
    params_id = ua_literal("WRITE", [f"{root}{path}/Parameters/{p}" for p in comp.parameters])
    start, go = start_method(n, comp.parameters, {p: p for p in comp.parameters}, {"QI": methods},
                             {"QI": "TRUE", "ID": params_id}, defaults=True, results=[f"Execute.{r}" for r in comp.results])
    chain = ["Control", *start]
    if comp.results:
        n.fb("PubResults", publish(len(comp.results)), QI="TRUE",
             ID=ua_literal("WRITE", [f"{root}{path}/Results/{r}" for r in comp.results]))
        n.ev("Execute.DONE", "PubResults.REQ")
        for k, r in enumerate(comp.results, 1):
            n.da(f"Execute.{r}", f"PubResults.SD_{k}")
        chain.append("PubResults")
    sequence(inner, spec, "Execute", comp.execute, 1000, 5000, f"{path}/Execute", name,
             f"{name}: execute sequence", comp.parameters, comp.results)
    chain.append("Execute")
    n.ev(go, "Execute.START")
    for p in comp.parameters:
        n.da(f"{p}.Value", f"Execute.{p}")
    for ev in ["HALT", "ABORT", "RESET"]:
        n.ev(f"Control.{ev}_SEQ", f"Execute.{ev}")
    n.ev("Execute.DONE", "Control.EXECUTE_DONE")
    n.ev("Execute.FAILED", "Control.EXECUTE_FAILED")
    n.da("Execute.ErrorID", "Control.ExecuteError")
    if comp.stop:
        # Published below .../Stopping: a "Stop" object would collide with the skill's Stop method.
        sequence(inner, spec, "Stop", comp.stop, 9000, 5000, f"{path}/Stopping", name, f"{name}: stop sequence")
        chain.append("Stop")
        n.ev("Control.RUN_STOPPING", "Stop.START")
        n.ev("Control.ABORT_SEQ", "Stop.ABORT")
        n.ev("Control.RESET_SEQ", "Stop.RESET")
        n.ev("Stop.DONE", "Control.STOPPING_DONE")
        n.ev("Stop.FAILED", "Control.STOPPING_DONE")
    else:
        n.ev("Control.RUN_STOPPING", "Control.STOPPING_DONE")
    n.chain("INIT", chain, "INITO")
    n.group("Core", "The skill's state machine: Stop, Abort, Reset, State and ErrorID over OPC UA; gives up "
            "everything the skill holds when a run ends", ["Control"])
    n.group("Start", "The Start method: one block per parameter (range check, value for this run), the values "
            "published", start)
    n.group("Sequences", "What the skill does: Execute, and Stop when it is interrupted; private skill primitives "
            "in order", ["Execute", "Stop"])
    n.group("Results", "The results published when Execute is done", ["PubResults"])
    n.write()
    return name


def parameter_port(spec: ModuleSpec, skill: str, parameter: str) -> str:
    """Where the application holds a skill's parameter default: an input of the skill primitive's
    instance, or the Default of the module level skill's parameter latch."""
    return f"{skill}.{parameter}.Default" if skill in spec.composites else f"{skill}.{parameter}"


def app_name(spec: ModuleSpec, target: str) -> str:
    """Application of ``target``: the module's name for the first target, ``<Module>_<target>`` else."""
    return spec.module if target == next(iter(spec.targets)) else f"{spec.module}_{target}"


def device_name(target: str) -> str:
    """FORTE device of ``target`` in the system."""
    return f"FORTE_{target.upper()}"


def application(root, spec: ModuleSpec, target: str):
    """The module's application on ``target``, in rows: module level, equipment IO, skill primitives,
    module level skills, procedures."""
    pkg, ua_root = spec.package, wstr(spec.opcua_root)
    module = wstr(spec.module)
    t, named = spec.targets[target], app_name(spec, target)
    spec = spec.model_copy(update={"targets": {target: t}})
    app = elem(root, "Application", Name=named,
               Comment=f"Module {spec.module} on target {target} ({t.host}, IO {t.io}; generated by modgen)")
    net = elem(app, "SubAppNetwork")
    # Wide spacing: the IDE checks for overlapping blocks, including the resource's own START
    # block at the origin, and a mapped block keeps its application coordinates.
    fb(net, "Occupation", q("MOD_Occupation"), 5000, 200, Module=module, UaRoot=ua_root, UaEnable="TRUE")
    fb(net, "Module", q("MOD_StateManager"), 9000, 200, Module=module, UaRoot=ua_root, UaEnable="TRUE",
       StopTimeout=tlit(spec.stop_timeout))
    chain = ["Occupation", "Module"]        # an IO point sets up its own line (its address): no line blocks
    for i, (name, member) in enumerate(spec.members.items()):
        fb(net, name, q("MOD_Member"), 13000 + i * 5000, 200, Module=module, UaRoot=ua_root, UaEnable="TRUE", Name=wstr(name),
           Endpoint=wstr(member.endpoints[target]), MemberRoot=wstr(member.opcua_root), Session=module,
           TakeTimeout=tlit(member.take_timeout))
        chain.append(name)
    for i, (name, eq) in enumerate(spec.equipment.items()):
        io = {}
        for s, point in [*eq.inputs.items(), *eq.outputs.items()]:
            if getattr(point, "computed", False):
                continue
            io[f"{s}_Address"] = f"'{spec.address(target, point)}'"
        fb(net, name, f"{pkg}::EQ_{name}", 2000 + i * 5000, 3000, Module=module, UaRoot=ua_root, UaEnable="TRUE", **io)
        chain.append(name)
    for i, (name, skill) in enumerate((n, s) for n, s in spec.skills.items() if s.offered):
        skill_instance(net, spec, Step(skill=name, name=name), 2000 + i * 5000, 6000, f"/Skills/{name}", name, True,
                       True, ua_root)
        chain.append(name)
    events, data = [], []                 # the resource's START starts the INIT chain (start_links)
    for i, proc in enumerate(["Resetting", "Stopping"]):
        upper = proc.upper()
        # What runs in the state, one after the other: (its start, its end, its failure). The members are taken
        # before the module's own procedure and given back after it.
        runs = [([f"{proc}.START"], f"{proc}.DONE", [f"{proc}.FAILED"])] if proc in spec.procedures else []
        if proc in spec.procedures:
            sequence(net, spec, proc, spec.procedures[proc], 2000 + i * 5000, 12000, f"/Procedures/{proc}", None,
                     f"Procedure the module runs while {proc}", parent_events=False)
            chain.append(proc)
        if spec.members:
            all_members = members_together(net, spec, proc, events, data)
            runs = [all_members, *runs] if proc == "Resetting" else [*runs, all_members]
        onward = [starts for starts, _, _ in runs] + [[f"Module.{upper}_DONE"]]
        events += [(f"Module.RUN_{upper}", start) for start in onward[0]]
        for (_, done, failures), following in zip(runs, onward[1:]):
            events += [(done, start) for start in following] + [(failure, f"Module.{upper}_FAILED") for failure in failures]
    # Module level skills come last: one added online extends the INIT chain at its end.
    for i, name in enumerate(spec.composites):
        module_skill(net, spec, name, 2000 + i * 5000, 9000)
        chain.append(name)
    events += [(a + ".INITO", z + ".INIT") for a, z in zip(chain, chain[1:])]
    connections(net, events, data)
    return app


def members_together(net, spec: ModuleSpec, proc: str, events: list, data: list) -> tuple[list[str], str, list[str]]:
    """Every member taken (Resetting) or given back (Stopping), all at the same time: (the events that start it, the one
    that ends it, the ones that say it failed). Several members end in a join, as a parallel block's branches do."""
    ask, told = ("TAKE", "TAKEN") if proc == "Resetting" else ("GIVE", "GIVEN")
    names_ = list(spec.members)
    if len(names_) == 1:
        return [f"{names_[0]}.{ask}"], f"{names_[0]}.{told}", [f"{names_[0]}.FAILED"]
    join = "AllTaken" if proc == "Resetting" else "AllGiven"
    fb(net, join, q(f"SKILL_Join{len(names_)}"), 13000, 3000)
    for k, name in enumerate(names_, 1):
        events += [(f"{name}.{told}", f"{join}.DONE_{k}"), (f"{name}.FAILED", f"{join}.FAILED_{k}")]
        data.append((f"{name}.ErrorID", f"{join}.Error{k}"))
    return [f"{join}.START", *[f"{name}.{ask}" for name in names_]], f"{join}.DONE", [f"{join}.FAILED"]


def start_links(app) -> list[tuple[str, str]]:
    """The resource's own START block (COLD, WARM) to the head of the application's INIT chain: the
    one block whose INIT nothing in the application drives (module rules 1.5)."""
    pairs = [(c.get("Source"), c.get("Destination")) for c in app.iterfind("SubAppNetwork/EventConnections/Connection")]
    driven = {d for _, d in pairs if d.endswith(".INIT")}
    heads = [s[:-len("O")] for s, d in pairs if s.endswith(".INITO") and d.endswith(".INIT") and s[:-len("O")] not in driven]
    head = next(iter(dict.fromkeys(heads)))
    return [("START.COLD", head), ("START.WARM", head)]


def group_layout(net, spec: ModuleSpec):
    """Arrange the application's blocks in one group each, stacked from top to bottom: module level,
    module level skills, procedures, a catalogue of skill primitives, equipment IO."""
    arrange(net, [
        ("ModuleLevel", "Module level: occupation, PackML state manager, start-up and the target's IO lines",
         ["Occupation", "Module"], 5, 5000, 3000),
        ("Members", "The physical modules this one commands over OPC UA: taken while Resetting, given back while Stopping",
         [*spec.members, "AllTaken", "AllGiven"], 4, 5500, 3800),
        ("ModuleLevelSkills", "Module level skills: Control, Sequences (Execute, Stop) of skill primitives and "
         "Release; OPC UA /Skills/<name>", list(spec.composites), 4, 5000, 2200),
        ("Procedures", "Procedures the module state manager runs while Resetting and Stopping",
         ["Resetting", "Stopping"], 4, 5000, 2200),
        ("SkillPrimitives", "Skill primitives: one equipment command until a sensor or a time; OPC UA /Skills/<name>",
         [n for n, s in spec.skills.items() if s.offered], 4, 5500, 3800),
        ("EquipmentIO", "Equipment IO: the only owners of the IO points; skills send them output values over "
         "local channels", list(spec.equipment), 4, 6500, 5000)])


def make_system(p: Project, spec: ModuleSpec):
    """Write the .sys: per target, the module application mapped to resource RES of the target's device."""
    root = ET.Element("System", Name=p.name, Comment=f"Module {spec.module}, generated from its module specification")
    elem(root, "Identification", Standard="61499-2")
    apps = {target: application(root, spec, target) for target in spec.targets}
    for app in apps.values():                  # plain words on every block, for the IDE
        comment_application(app.find("SubAppNetwork"), spec)
    for node in root.iter("FB"):
        p.use(node.get("Type"))               # the module level skills use generic comm FBs directly
    for app in apps.values():
        group_layout(app.find("SubAppNetwork"), spec)
    size = Sizer(p.types)
    for net in networks(root):
        relayout(net, size)
    for i, (target, t) in enumerate(spec.targets.items()):
        device = elem(root, "Device", Name=device_name(target), Type=STD["FORTE_PC"], x=1000 + i * 3000, y=1000)
        elem(device, "Parameter", Name="MGR_ID", Comment="Device manager socket ID", Value=wstr(f"{t.host}:{t.port}"))
        elem(device, "Attribute", Name="Profile", Type="STRING", Value="HOLOBLOC")
        elem(device, "Attribute", Name="Color", Type="STRING", Value="255,190,111")  # required by the IDE
        res = elem(device, "Resource", Name="RES", Type=STD["EMB_RES"], x=0, y=0)
        # As the IDE writes it: the resource network holds only resource-local FBs, and each mapped
        # element is a Mapping to the resource; the IDE rebuilds the mapped copies itself. Copies
        # in the resource network make the IDE's system editor fail ("Could not load system").
        # Its connections from the resource's START name the mapped blocks with their application.
        app = apps[target]
        connections(elem(res, "FBNetwork"), [(s, f"{app.get('Name')}.{d}") for s, d in start_links(app)], [])
    for target, app in apps.items():
        for child in app.find("SubAppNetwork"):
            if child.tag in ("FB", "SubApp"):
                elem(root, "Mapping", From=f"{app.get('Name')}.{child.get('Name')}", To=f"{device_name(target)}.RES")
    hide_connections(root)                    # every connection, the resources' START links too
    save(root, p.root / f"{p.name}.sys", lambda tree, kept: place_new(tree, kept, size))


def make_module(p: Project, spec: ModuleSpec):
    """Write the module's equipment, skill and control types and its system."""
    p.domain = domain(spec)                    # what the module's own names mean, for the pins' comments
    for name, eq in spec.equipment.items():
        make_equipment(p, spec.package, name, eq)
        make_equipment_commands(p, spec.package, name, eq)
        make_equipment_view(p, spec.package, name, eq)
        make_equipment_port(p, spec.package, name, eq)
    for name, skill in spec.skills.items():
        if skill.member:
            make_member_skill(p, spec.package, name, skill, described(skill.parameters), start_method, published)
            continue
        make_skill(p, spec.package, name, skill, spec.equipment[skill.equipment] if skill.equipment else None)
    make_formulas(p, spec)
    make_system(p, spec)
