"""A whole line controlled by one IEC 61499 program: the third way to run it, beside the agents (aaspire-mas) and the
central control (modorder). No planner and no agent: the process is drawn as blocks, and the blocks find each other.

The modules and the planar table keep their own programs on their own controllers; the line's program is a client of
them over OPC UA, exactly as a combined module is of its members (``modgen.members``). It offers one skill,
MakeBatch(Quantity, ...), so whoever uses it sees one module that makes a batch.

    ST_<Step>     a station: the module that stands there, its skill, and which step it does. One block per module
    LINE_Pool     a step's pool: shuttles queue for it, its free stations take them (first come, first served). A second
                  station for a step is a block more; one that failed takes no more units until somebody returns it
    a shuttle     a subapplication: LINE_Unit, then one LINE_Step after the other in the order of the process, and
                  LINE_Shuttle, which moves it. A shuttle more is a copy of it
    LINE_Batch    hands the units out to the shuttles that are free, and counts how they end

The blocks talk over local channels (loc[<Line>/...]), one for each pair and direction, and every message is a state, not
a command ("I want a station", "I am at the dock"): a channel keeps only its latest message, and a state said twice, or one
that replaces another, does no harm. A dock is asked for before the shuttle moves and kept until it is sent on, so no
two are ever sent to the same one; with fewer shuttles than docks one can always go on (``linespec`` checks it).
"""
from __future__ import annotations

from types import SimpleNamespace
import xml.etree.ElementTree as ET

from .fbxml import (STD, Basic, Composite, Project, Simple, SubNet, arrange, connections, elem, fb, hide_connections,
                    publish, save, server, subapp, subscribe, wstr)
from .layout import Sizer, networks, place_new, relayout
from .library import ERRORS, SKILL_STATES, cat, lit, make_library, q, ua
from .linespec import MOST, Cycle, LineSpec, LineStep
from .members import Dialect, make_member_block, make_member_call, make_members
from .module import described, device_name, published, start_links, start_method, tlit, ua_literal

# The planar table's shuttles offer what a module offers (planar-controller): the same names, their states and errors as
# DINT, their nodes in the namespace of that server.
MOVE = SimpleNamespace(name="MoveToPosition", parameters=("X", "Y", "Rz"))
SEATS = range(1, MOST + 1)
ABORT, RESET = 1, 2                                 # what LINE_Batch says to every block
# What a shuttle says of itself, a pool to a step, a station to its pool, a step to its pool, a unit to the batch.
OUT, STANDS, MOVES = 0, 1, 2
WAITING, GRANTED, PASSED_ON, WENT_WRONG, NOT_BEGUN = 0, 1, 2, 3, 4
FREE, WORKS = 0, 1
NOTHING, WANTS, IS_THERE = 0, 1, 2
GONE, AWAY, HOME, BUSY = 0, 1, 2, 3
NONE, GOOD, REJECTED, LOST = 0, 1, 2, 3
MAKE, GO_HOME = 1, 2

# What the pins of these types mean, for the IDE (modgen.pins).
PINS = {
    "TAKE": "Occupy the module and bring it to Execute", "GIVE": "Stop the module and let it go",
    "TAKEN": "It is taken, and takes part", "NOT_TAKEN": "It could not be taken: the line goes on without it",
    "GIVEN": "It is let go", "FAILED": "It did not work out: see ErrorID", "ALL": "Something said to every block of the line",
    "BACK": "A person has looked after it: it takes part again", "PUB": "What it says of itself has changed",
    "DONE": "Done", "Command": "Said to every block of the line: 1 abort, 2 reset",
    "Ready": "The module is held, in Execute and answers", "Connected": "The module answers",
    "Able": "It takes part: held, in Execute, nothing went wrong", "Unit": "The unit's number (counted on from batch to batch)",
    "Shuttle": "The shuttle standing there (0: none)", "Passed": "The unit passed this step",
    "Name": "Its name, and where it stands", "Pool": "The step of the process whose pool this is", "Seat": "Its place in the step's pool, 1 to 4",
    "Route": "The shuttle's number", "Endpoint": "The controller it is reached at: opc.tcp://<host>:<port>",
    "MemberRoot": "Its OPC UA folder there", "TakeTimeout": "How long taking it may take, homing included",
    "X": "Where a shuttle stands there, along the table (mm)", "Y": "Where a shuttle stands there, across the table (mm)",
    "Rz": "How the shuttle is turned there (degrees)", "Place": "The dock's name", "Session": "The session id of the caller",
    "Expected": "How many have to answer", "ONE": "One has answered", "Good": "Units that passed every step",
    "Rejected": "Units taken off at the reject", "Lost": "Units left on a shuttle that a person has to look after",
    "Started": "Units begun", "Quantity": "How many units to make", "ToDo": "What the shuttle is to do: 1 make a unit, 2 go home",
    "Outcome": "How its last unit ended: 1 good, 2 rejected, 3 lost", "Making": "The unit it makes, or made last",
    "SET": "The batch's parameters are latched", "CHECK": "Is there a station for every step?", "CHECKED": "Answer to CHECK",
    "OthersReady": "The pools asked before have a station", "AllReady": "They and this one have", "Waiting": "Shuttles that queue",
    "Stations": "Stations that take part", "GOOD": "The unit passed every step", "REJECTED": "The unit was taken off at the reject",
    "LOST": "The unit cannot go on: a person has to look after its shuttle", "MAKE": "Begin with the unit",
    "GO_HOME": "Go to a parking place", "HOME": "It stands on a parking place", "KEEP_OUT": "Take the shuttle out: a person has to look at it",
    "REFUSED": "The unit did not pass", "GO": "Where the shuttle is to go", "MOVED": "The shuttle has arrived",
    "Where": "The dock it stands at (empty: on its way, or not known)", "Phase": "What it is doing, as a number: see the type's comment",
    "OUT_CHG": "Whether it is out of the line has changed", "IsOut": "It is out of the line until somebody returns it",
    "COUNTED": "The counts have changed", "SAY": "Say Command to every block of the line", "OWNER_CHG": "Who occupies the line has changed",
    "RSP": "The answer", "TOLD": "The other side has said something", "SHUTTLE": "The shuttle has said where it stands",
    "ForUnit": "The unit's number", "ForShuttle": "The shuttle at the dock", "Answer": "0 wait, 1 a station is yours, 2 done, 3 failed, 4 not begun: ask again",
    "Why": "Why the skill failed", "Want": "0 nothing, 1 wants a station, 2 stands at the dock", "GoPlace": "The dock the shuttle is sent to",
    "GoX": "The dock, along the table (mm)", "GoY": "The dock, across the table (mm)", "GoRz": "How it is turned there (degrees)",
    "ToX": "Where to, along the table (mm)", "ToY": "Where to, across the table (mm)", "ToRz": "Turned to (degrees)",
    "Going": "The dock it was last sent to",
    "M_TAKE": "Take the module", "M_TAKEN": "The module is taken", "M_GIVE": "Give the module back", "M_GIVEN": "The module is given back",
    "M_FAILED": "The module could not be taken, or given back (MemberError)", "M_CHG": "The module was looked at (Ready, Connected)",
    "S_START": "Start its skill", "S_ABORT": "Abort its skill", "S_RESET": "Reset its skill after an abort", "S_SUCCESS": "Its skill succeeded",
    "S_FAILURE": "Its skill failed (SkillError)", "MemberError": "Why the module could not be taken", "MoveError": "Why the move failed",
    "MOVE_FAILED": "The move failed (MoveError)", "Is": "0 out, 1 idle, 2 idle at a parking place, 3 at work",
    "ORDER": "The pool has said something", "Run": "A shuttle stands at the dock: do the skill (FALSE: it is sent on)",
    "SkillPassed": "The unit passed", "SkillError": "Why the skill failed", "Made": "Units it has worked on", "JUDGE": "Did the unit pass?",
    "JUDGED": "The verdict", "WentWell": "The unit passed", "BEGIN": "Begin the batch", "ReadyToRun": "Every step has a station", "Path": "Its OPC UA folder below UaRoot",
}
PIN_PATTERNS = {
    "FROM": "What shuttle {0} says", "TELLS": "What station {0} says", "Want": "Shuttle {0}: 0 nothing, 1 wants a station, 2 stands at the dock",
    "Unit": "Number {0}: the unit", "Able": "Station {0} takes part", "Phase": "Number {0}: 0 waiting or free, 1 granted or at work, 2 done, 3 failed, 4 not begun",
    "Passed": "Number {0}: the unit passed", "Error": "Number {0}: why it failed", "Name": "Station {0}: its name",
    "X": "Station {0}: its dock, along the table (mm)", "Y": "Station {0}: its dock, across the table (mm)",
    "Rz": "Station {0}: how a shuttle is turned at its dock (degrees)", "Told": "Shuttle {0}: 0 wait, 1 a station is yours, 2 done, 3 failed, 4 not begun",
    "Place": "Shuttle {0}: the station that is its own", "ToX": "Shuttle {0}: the dock, along the table (mm)",
    "ToY": "Shuttle {0}: the dock, across the table (mm)", "ToRz": "Shuttle {0}: how it is turned there (degrees)",
    "WentWell": "Shuttle {0}: its unit passed", "Why": "Shuttle {0}: why its step failed", "Run": "Station {0}: a shuttle is there, do your skill",
    "ForUnit": "Station {0}: with this unit", "ForShuttle": "Station {0}: on this shuttle", "Is": "Shuttle {0}: 0 out, 1 idle, 2 idle at a parking place, 3 at work",
    "Outcome": "Shuttle {0}: how its last unit ended (1 good, 2 rejected, 3 lost)", "Made": "Shuttle {0}: its last unit",
    "ToDo": "Shuttle {0}: 1 make a unit, 2 go home", "Give": "Shuttle {0}: the unit to make",
}


def channel(*parts) -> str:
    """ST expression of a channel of the line: ``loc[<Module>/<parts>]``; each part an ST term."""
    terms = []
    for part in parts:
        terms += [lit("/"), part]
    return cat(lit("loc["), "Module", *terms, lit("]"))


class Blocks:
    """The types of one line program, in its own package."""

    def __init__(self, p: Project, spec: LineSpec):
        self.p, self.spec, self.pkg = p, spec, spec.package
        self.table = Dialect(package=self.pkg, module="TABLE", skill="TABLE_Skill", state="DINT", error="DINT", namespace="2:",
                             folder="Table", tells=True)
        self.modules = Dialect(folder="Stations/Base", tells=True)

    def q(self, name: str) -> str:
        return f"{self.pkg}::{name}"

    def basic(self, name, comment, ei, eo, iv, ov, internal=None, folder="Line/Base") -> Basic:
        return Basic(self.p, self.pkg, name, comment, ei, eo, iv, ov, internal, folder=folder)

    def composite(self, name, comment, ei, eo, iv, ov=None, folder="Line") -> Composite:
        return Composite(self.p, self.pkg, name, comment, ei, eo, iv, ov, folder=folder)

    def ids(self, name: str, comment: str, inputs: list[str], ids: dict[str, str], folder="Line/Base"):
        """The block that builds a composite's channel names and OPC UA addresses from its parameters."""
        Simple(self.p, self.pkg, name, comment, {"INIT": (inputs, "EInit")}, {"INITO": (list(ids), "EInit")},
               {v: "WSTRING" for v in inputs}, {i: "WSTRING" for i in ids},
               {"INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")}, folder=folder).write()

    def make(self):
        """Every type the line's program is made of."""
        make_members(self.p, self.table)
        make_member_block(self.p, self.modules, self.pkg, "LINE_Member")
        self.together()
        self.returning()
        self.station_logic()
        self.place()
        for step in self.spec.steps:
            self.station(step)
        self.pool()
        self.step()
        self.shuttle()
        self.unit()
        self.batch()

    # ---------------------------------------------------------------------------------------- small ones

    def together(self):
        """LINE_Together: DONE when as many as Expected have answered since START."""
        b = self.basic("LINE_Together", "Waits until every station and shuttle has answered: DONE after Expected times ONE. It "
                       "does not ask whether they succeeded: the line goes on without the ones that did not",
                       {"START": ["Expected"], "ONE": []}, {"DONE": []}, {"Expected": "UINT"}, {}, {"Heard": "UINT", "Open": "BOOL"})
        b.state("Wait")
        b.state("Begin", "Heard := 0;\nOpen := TRUE;")
        b.state("Count", "Heard := Heard + 1;")
        b.state("Done", "Open := FALSE;", "DONE")
        b.trans("Wait", "Begin", "START")
        b.trans("Wait", "Count", "ONE[Open]")
        b.trans("Begin", "Wait", "1")
        b.trans("Count", "Done", "Heard >= Expected")
        b.trans("Count", "Wait", "1")
        b.trans("Done", "Wait", "1")
        b.write()

    def returning(self):
        """LINE_Return: the method with which a person takes something that failed back into the line."""
        e = ERRORS
        self.ids("LINE_ReturnIds", "The address of the method Return", ["UaRoot", "Path"],
                 {"IdReturn": ua("CREATE_METHOD", "UaRoot", "Path", lit("/Return"))})
        b = self.basic("LINE_ReturnLogic", "Decides Return: only from the line's owner (5 NotPermitted), only for what is out of "
                       "the line (4 NotReady)", {"REQ": ["Session"], "OWNER_CHG": ["Owner"], "OUT_CHG": ["IsOut"]},
                       {"RSP": ["Accepted", "ErrorID"], "BACK": []},
                       {"Session": "WSTRING", "Owner": "WSTRING", "IsOut": "BOOL"}, {"Accepted": "BOOL", "ErrorID": "UINT"})
        b.state("Wait")
        b.state("Decide", f'Accepted := FALSE;\nIF (Owner = "") OR (Session <> Owner) THEN\n  ErrorID := {e["NotPermitted"]};\n'
                f"ELSIF NOT IsOut THEN\n  ErrorID := {e['NotReady']};\nELSE\n  Accepted := TRUE;\n  ErrorID := 0;\nEND_IF;", "RSP")
        b.state("Go", None, "BACK")
        b.trans("Wait", "Decide", "REQ")
        b.trans("Decide", "Go", "Accepted")
        b.trans("Decide", "Wait", "1")
        b.trans("Go", "Wait", "1")
        b.write()
        c = self.composite("LINE_Return", "The OPC UA method Return(Session) -> [Accepted, ErrorID] of a station or a shuttle that "
                           "is out of the line: a person has looked after it, it takes part again",
                           {"INIT": (["Module", "UaRoot", "UaEnable", "Path"], "EInit"), "OUT_CHG": ["IsOut"]},
                           {"INITO": ([], "EInit"), "BACK": []},
                           {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Path": "WSTRING", "IsOut": "BOOL"},
                           folder="Line/Base")
        c.fb("Ids", self.q("LINE_ReturnIds"))
        c.fb("Owner", q("MOD_OwnerView"))
        c.fb("Called", server(2, 1))
        c.fb("Logic", self.q("LINE_ReturnLogic"))
        c.chain("INIT", ["Ids", "Owner", "Called"], "INITO")
        c.da("Module", "Owner.Module")
        c.da("UaRoot", "Ids.UaRoot")
        c.da("Path", "Ids.Path")
        c.da("UaEnable", "Called.QI")
        c.da("Ids.IdReturn", "Called.ID")
        c.ev("Called.IND", "Logic.REQ")
        c.da("Called.RD_1", "Logic.Session")
        c.ev("Logic.RSP", "Called.RSP")
        c.da("Logic.Accepted", "Called.SD_1")
        c.da("Logic.ErrorID", "Called.SD_2")
        c.ev("Owner.CHG", "Logic.OWNER_CHG")
        c.da("Owner.Owner", "Logic.Owner")
        c.ev("OUT_CHG", "Logic.OUT_CHG")
        c.da("IsOut", "Logic.IsOut")
        c.ev("Logic.BACK", "BACK")
        c.say(Ids="Builds the method's address.", Owner="Knows who occupies the line: only the owner may return something.",
              Called="The OPC UA method itself.", Logic="Decides the call.")
        c.write()

    def hear_all(self, c: Composite, *to: str):
        """The channel on which LINE_Batch says abort and reset to every block of the line."""
        c.fb("All", subscribe(1), QI="TRUE")
        c.da("Ids.IdAll", "All.ID")
        for block in to:
            c.ev("All.IND", f"{block}.ALL")
            c.da("All.RD_1", f"{block}.Command")
        c.say(All="Hears abort and reset, said to every block of the line.")

    # ---------------------------------------------------------------------------------------- stations

    def station_logic(self):
        """LINE_StationLogic: a station between its pool and its module."""
        e = ERRORS
        b = self.basic(
            "LINE_StationLogic", "A station of the line: takes its module and offers it to the step's pool (Able), runs the "
            "skill when a shuttle is at the dock (Run) and says how it went (Phase: 0 free, 1 at work, 2 done, 3 failed, 4 not begun) until the "
            "shuttle is sent on. After a failure, or when the module is lost, it is out of the line until BACK",
            {"TAKE": [], "GIVE": [], "BACK": [], "M_TAKEN": [], "M_GIVEN": [], "M_FAILED": ["MemberError"],
             "M_CHG": ["Ready", "Connected"], "ORDER": ["Run", "ForUnit", "ForShuttle"], "S_SUCCESS": ["SkillPassed"],
             "S_FAILURE": ["SkillError"], "ALL": ["Command"]},
            {"M_TAKE": [], "M_GIVE": [], "S_START": ["Unit"], "S_ABORT": [], "S_RESET": [], "TAKEN": [], "NOT_TAKEN": [], "GIVEN": [],
             "PUB": ["Able", "Phase", "Passed", "ErrorID", "Unit", "Shuttle", "Made"], "OUT_CHG": ["IsOut"]},
            {"MemberError": "UINT", "Ready": "BOOL", "Connected": "BOOL", "Run": "BOOL", "ForUnit": "UDINT", "ForShuttle": "UINT",
             "SkillPassed": ("BOOL", "TRUE"), "SkillError": "UINT", "Command": "USINT"},
            {"Able": "BOOL", "Phase": "USINT", "Passed": "BOOL", "ErrorID": "UINT", "Unit": "UDINT", "Shuttle": "UINT", "Made": "UDINT",
             "IsOut": "BOOL"}, {"ForLine": "BOOL"}, folder="Stations/Base")
        out = f"Able := FALSE;\nPhase := {FREE};\nUnit := 0;\nShuttle := 0;\nIsOut := TRUE;"
        b.state("Off")
        b.state("Take", "ForLine := TRUE;", "M_TAKE")
        b.state("TakeBack", "ForLine := FALSE;", "M_TAKE")
        b.state("Taking")
        b.state("Held", f"Able := Ready;\nPhase := {FREE};\nErrorID := 0;\nIsOut := NOT Able;", "S_RESET", ["PUB", "OUT_CHG"])
        b.state("Tell", None, "TAKEN")
        b.state("NotHeld", out + "\nErrorID := MemberError;", "PUB", ["OUT_CHG"])
        b.state("TellNot", None, "NOT_TAKEN")
        b.state("Free")
        b.state("Begin", f"Phase := {WORKS};\nUnit := ForUnit;\nShuttle := ForShuttle;", "PUB", ["S_START"])
        b.state("Working")
        b.state("Good", f"Phase := {PASSED_ON};\nPassed := SkillPassed;\nMade := Made + 1;", "PUB")
        b.state("Bad", f"Phase := {WENT_WRONG};\nPassed := FALSE;\nAble := FALSE;\nErrorID := SkillError;", "PUB")
        b.state("Ended")
        b.state("Cleared", f"Phase := {FREE};\nUnit := 0;\nShuttle := 0;\nIF NOT Ready THEN\n  Able := FALSE;\n"
                f"  IF ErrorID = 0 THEN\n    ErrorID := {e['ConnectionLost']};\n  END_IF;\nEND_IF;\nIsOut := NOT Able;", "PUB", ["OUT_CHG"])
        b.state("Fails", out + f"\nErrorID := {e['ConnectionLost']};", "PUB", ["OUT_CHG"])
        b.state("Out")
        b.state("Refuse", f"Phase := {NOT_BEGUN};\nPassed := FALSE;", "PUB")
        b.state("Halt", out + f"\nErrorID := {e['Interrupted']};", "S_ABORT", ["PUB", "OUT_CHG"])
        b.state("Again", "Able := Ready;\nIsOut := NOT Able;\nIF Able THEN\n  ErrorID := 0;\nEND_IF;", "S_RESET", ["PUB", "OUT_CHG"])
        b.state("Give", out.replace("TRUE", "FALSE") + "\nErrorID := 0;", "M_GIVE", ["PUB", "OUT_CHG"])
        b.state("Giving")
        b.state("Given", None, "GIVEN")
        waits = ("Off", "Taking", "Free", "Working", "Ended", "Out")
        for w in waits:
            b.trans(w, "Halt", f"ALL[Command = {ABORT}]")
        for w in ("Off", "Free", "Out"):
            b.trans(w, "Take", "TAKE")
        for w in waits:
            b.trans(w, "Give", "GIVE")
        b.trans("Out", "Again", f"ALL[(Command = {RESET}) AND (ErrorID = {e['Interrupted']})]")
        b.trans("Out", "TakeBack", "BACK")
        b.trans("Out", "Refuse", "ORDER[Run]")
        b.trans("Take", "Taking", "1")
        b.trans("TakeBack", "Taking", "1")
        b.trans("Taking", "Held", "M_TAKEN")
        b.trans("Taking", "NotHeld", "M_FAILED")
        b.trans("Held", "Tell", "ForLine")
        b.trans("Held", "Free", "Able")
        b.trans("Held", "Out", "1")
        b.trans("Tell", "Free", "Able")
        b.trans("Tell", "Out", "1")
        b.trans("NotHeld", "TellNot", "ForLine")
        b.trans("NotHeld", "Out", "1")
        b.trans("TellNot", "Out", "1")
        b.trans("Free", "Begin", "ORDER[Run]")
        b.trans("Free", "Fails", "M_CHG[NOT Ready]")
        b.trans("Fails", "Out", "1")
        b.trans("Begin", "Working", "1")
        b.trans("Working", "Good", "S_SUCCESS")
        b.trans("Working", "Bad", "S_FAILURE")
        b.trans("Good", "Ended", "1")
        b.trans("Bad", "Ended", "1")
        b.trans("Refuse", "Ended", "1")
        b.trans("Ended", "Cleared", "ORDER[NOT Run]")
        b.trans("Cleared", "Free", "Able")
        b.trans("Cleared", "Out", "1")
        b.trans("Halt", "Out", "1")
        b.trans("Again", "Free", "Able")
        b.trans("Again", "Out", "1")
        b.trans("Give", "Giving", "Connected")
        b.trans("Give", "Given", "1")                  # nothing to wait for: it is let go when it answers again
        b.trans("Giving", "Given", "M_GIVEN")
        b.trans("Giving", "Given", "M_FAILED")
        b.trans("Given", "Off", "1")
        b.write()

    # Where a station meets its pool, and what it says of itself.
    TELLS = ("Able", "Phase", "Passed", "ErrorID")

    def at_pool(self, c: Composite):
        """A station's two channels to its step's pool."""
        c.fb("FromPool", subscribe(3), QI="TRUE")
        c.fb("ToPool", publish(8), QI="TRUE")
        c.da("Ids.IdDo", "FromPool.ID")
        c.da("Ids.IdTells", "ToPool.ID")
        c.ev("FromPool.IND", "Logic.ORDER")
        for k, v in enumerate(("Run", "ForUnit", "ForShuttle"), 1):
            c.da(f"FromPool.RD_{k}", f"Logic.{v}")
        c.ev("Logic.PUB", "ToPool.REQ")
        for k, v in enumerate(self.TELLS, 1):
            c.da(f"Logic.{v}", f"ToPool.SD_{k}")
        for k, v in enumerate(("Name", "X", "Y", "Rz"), 5):
            c.da(v, f"ToPool.SD_{k}")
        c.say(FromPool="Hears from the pool: a shuttle with this unit stands at the dock; or it is sent on.",
              ToPool="Tells the pool whether it takes part, what it is doing, and where its dock is.")

    def place(self):
        """LINE_Place: a parking place, a station that has nothing to do."""
        ids = {"IdDo": channel(lit("step"), "Pool", lit("do"), "Seat"), "IdTells": channel(lit("step"), "Pool", lit("tells"), "Seat"),
               "IdAll": channel(lit("all"))}
        self.ids("LINE_PlaceIds", "The channels of a parking place", ["Module", "Pool", "Seat"], ids, "Stations/Base")
        iv = {"Module": "WSTRING", "Name": "WSTRING", "Pool": "WSTRING", "Seat": "WSTRING", "X": "LREAL", "Y": "LREAL", "Rz": "LREAL"}
        c = self.composite("LINE_Place", "A parking place: for its pool a station like any other, but without a module; a shuttle "
                           "that stands on it is done", {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": []},
                           {"INITO": ([], "EInit"), "TAKEN": [], "GIVEN": []}, iv, folder="Stations")
        c.fb("Ids", self.q("LINE_PlaceIds"))
        c.fb("Logic", self.q("LINE_StationLogic"), Ready="TRUE", Connected="TRUE")
        self.at_pool(c)
        self.hear_all(c, "Logic")
        c.chain("INIT", ["Ids", "FromPool", "ToPool", "All"], ["Logic.M_CHG", "INITO"])
        for v in ("Module", "Pool", "Seat"):
            c.da(v, f"Ids.{v}")
        c.ev("TAKE", "Logic.TAKE")
        c.ev("GIVE", "Logic.GIVE")
        c.ev("Logic.M_TAKE", "Logic.M_TAKEN")
        c.ev("Logic.M_GIVE", "Logic.M_GIVEN")
        c.ev("Logic.S_START", "Logic.S_SUCCESS")
        c.ev("Logic.TAKEN", "TAKEN")
        c.ev("Logic.GIVEN", "GIVEN")
        c.say(Ids="Builds its channel names.", Logic="A station's logic; what a module would answer is answered at once.")
        c.write()

    def skill(self, step: LineStep):
        """The step's skill as ``make_member_call`` takes it."""
        spec = self.spec.station_spec(step)
        its = self.spec.offered(step.stations[0], step.skill)
        return SimpleNamespace(member=spec.module, skill=step.skill, description=its.description, parameters=its.parameters,
                               result_types={r: SimpleNamespace(**t) for r, t in self.spec.results(step).items()})

    def used(self, step: LineStep) -> list[str]:
        """The batch's parameters a step uses."""
        import re

        words = {v for v in step.with_.values() if isinstance(v, str)} | set(re.findall(r"\w+", step.passes or ""))
        return [b for b in self.spec.batch if b in words]

    def station(self, step: LineStep):
        """SK_<Step> and ST_<Step>: the step's skill, and a station that does it."""
        name, skill = step.step, self.skill(step)
        make_member_call(self.p, self.pkg, name, skill, described(skill.parameters))
        batch, results = self.used(step), skill.result_types
        batch_vars = {b: self.spec.batch[b].type for b in batch}
        judged = step.passes is not None
        if step.with_ or judged:
            # SV_<Step>: what the skill gets for this unit, and whether its result is good enough.
            code = []
            for param, value in step.with_.items():
                if isinstance(value, Cycle):
                    code.append(f"P_{param} := UDINT_TO_LREAL((Unit - 1) MOD {value.cycle} + 1);")
                else:
                    code.append(f"P_{param} := {value if isinstance(value, str) else skill.parameters[param].literal(value)};")
            counted = any(isinstance(v, Cycle) for v in step.with_.values())
            sets = [*(["Unit"] if counted else []), *batch]
            needed = [r for r in results if judged and r in step.passes]
            Simple(self.p, self.pkg, f"SV_{name}", f"{name}: the values its skill gets for a unit"
                   + (f"; when the unit passed: {step.passes}" if judged else ""),
                   {**({"REQ": sets} if code else {}), **({"JUDGE": [*needed, *batch]} if judged else {})},
                   {**({"CNF": [f"P_{x}" for x in step.with_]} if code else {}), **({"JUDGED": ["WentWell"]} if judged else {})},
                   {**({"Unit": "UDINT"} if counted else {}), **batch_vars, **{r: results[r].type for r in needed}},
                   {**{f"P_{x}": skill.parameters[x].type for x in step.with_}, **({"WentWell": "BOOL"} if judged else {})},
                   {**({"REQ": ("\n".join(code), "CNF")} if code else {}),
                    **({"JUDGE": (f"WentWell := {step.passes};", "JUDGED")} if judged else {})}, folder="Stations/Base").write()
        path = cat(lit("/Stations/"), "Name")
        here = cat("UaRoot", path)
        shown = ("Able", "Phase", "ErrorID", "Unit", "Shuttle", "Made")
        ids = {"IdDo": channel(lit("step"), "Pool", lit("do"), "Seat"), "IdTells": channel(lit("step"), "Pool", lit("tells"), "Seat"),
               "IdAll": channel(lit("all")), "Path": path,
               "IdPub": cat(lit("opc_ua[WRITE;"), *[t for i, v in enumerate(shown) for t in (here, lit(f"/{v}" + (";" if i < len(shown) - 1 else "]")))])}
        if name == self.spec.steps[0].step:             # the same block in every station
            self.ids("LINE_StationIds", "The channels and OPC UA folders of a station", ["Module", "UaRoot", "Name", "Pool", "Seat"], ids,
                     "Stations/Base")
        iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Name": "WSTRING", "Pool": "WSTRING", "Seat": "WSTRING",
              "Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING", "TakeTimeout": ("TIME", "T#90s"), "X": "LREAL", "Y": "LREAL", "Rz": "LREAL"}
        c = self.composite(f"ST_{name}", f"A station that does the step {name}: the module at Endpoint, held by the line, its skill "
                           f"{step.skill} run for each shuttle at the dock (X, Y, Rz). In the pool of the step until its module is "
                           "lost or its skill fails; then out of it until somebody calls Return. Shown at Stations/<Name>",
                           {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": [], **({"SET": batch} if batch else {})},
                           {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": []}, {**iv, **batch_vars}, folder="Stations")
        c.fb("Ids", self.q("LINE_StationIds"))
        c.fb("Member", self.q("LINE_Member"))
        c.fb("Logic", self.q("LINE_StationLogic"))
        if step.with_ or judged:
            c.fb("Values", self.q(f"SV_{name}"))
        c.fb("Skill", self.q(f"SK_{name}"))
        self.at_pool(c)
        self.hear_all(c, "Logic")
        c.fb("PutBack", self.q("LINE_Return"))
        c.fb("PubUa", publish(len(shown)))
        c.chain("INIT", ["Ids", "Member", "Skill", "FromPool", "ToPool", "All", "PutBack", "PubUa"], ["PubUa.REQ", "INITO"])
        for v in ("Module", "UaRoot", "Name", "Pool", "Seat"):
            c.da(v, f"Ids.{v}")
        for v in ("Module", "UaRoot", "UaEnable", "Name", "Endpoint", "MemberRoot", "TakeTimeout"):
            c.da(v, f"Member.{v}")
        for v in ("Endpoint", "MemberRoot", "SkillPath"):
            c.da(v, f"Skill.{v}")
        c.da("Module", "Member.Session", "Skill.MemberSession")
        for ev in ("TAKE", "GIVE"):
            c.ev(ev, f"Logic.{ev}")
            c.ev(f"Logic.M_{ev}", f"Member.{ev}")
        for ev in ("TAKEN", "GIVEN", "FAILED", "CHG"):
            c.ev(f"Member.{ev}", f"Logic.M_{ev}")
        c.da("Member.ErrorID", "Logic.MemberError")
        c.da("Member.Ready", "Logic.Ready")
        c.da("Member.Connected", "Logic.Connected")
        if step.with_:
            c.ev("Logic.S_START", "Values.REQ")
            c.ev("Values.CNF", "Skill.START")
            for x in step.with_:
                c.da(f"Values.P_{x}", f"Skill.{x}")
            if counted:
                c.da("Logic.Unit", "Values.Unit")
        else:
            c.ev("Logic.S_START", "Skill.START")
        for b in batch:
            c.da(b, f"Values.{b}")
        c.ev("Logic.S_ABORT", "Skill.ABORT")
        c.ev("Logic.S_RESET", "Skill.RESET")
        if judged:
            c.ev("Skill.SUCCESS", "Values.JUDGE")
            c.ev("Values.JUDGED", "Logic.S_SUCCESS")
            c.da("Values.WentWell", "Logic.SkillPassed")
            for r in needed:
                c.da(f"Skill.R_{r}", f"Values.{r}")
        else:
            c.ev("Skill.SUCCESS", "Logic.S_SUCCESS")
        c.ev("Skill.FAILURE", "Logic.S_FAILURE")
        c.da("Skill.ErrorID", "Logic.SkillError")
        for v in ("Module", "UaRoot", "UaEnable"):
            c.da(v, f"PutBack.{v}")
        c.da("Ids.Path", "PutBack.Path")
        c.ev("Logic.OUT_CHG", "PutBack.OUT_CHG")
        c.da("Logic.IsOut", "PutBack.IsOut")
        c.ev("PutBack.BACK", "Logic.BACK")
        c.da("UaEnable", "PubUa.QI")
        c.da("Ids.IdPub", "PubUa.ID")
        c.ev("Logic.PUB", "PubUa.REQ")
        for k, v in enumerate(shown, 1):
            c.da(f"Logic.{v}", f"PubUa.SD_{k}")
        for ev in ("TAKEN", "NOT_TAKEN", "GIVEN"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the station's channel names and OPC UA folders.",
              Member="The module that stands here: occupied and brought to Execute, stopped and let go.",
              Logic="Between the pool and the module: offers the station, runs the skill for the shuttle at the dock.",
              Skill=f"The module's skill {step.skill}, run over OPC UA; its state is shown at Stations/<Name>/Skill.",
              Values="What the skill gets for this unit, and whether the unit passed.",
              PutBack="The method Stations/<Name>/Return: a person has looked after the module.",
              PubUa="Writes what the station is doing to OPC UA, below Stations/<Name>.")
        c.group("Working", "The module that stands here, and its skill", ["Member", "Logic", "Values", "Skill"], dy=4600)
        c.group("InTheLine", "The station's place in the pool of its step; abort and reset", ["Ids", "FromPool", "ToPool", "All"])
        c.group("ForPeople", "What the station shows, and how it is taken back into the line", ["PutBack", "PubUa"])
        c.write()

    # ---------------------------------------------------------------------------------------- a step's pool

    def pool(self):
        """LINE_Pool: who gets which station of a step."""
        n = SEATS
        routes = {**{f"FROM_{i}": [f"Want_{i}", f"Unit_{i}"] for i in n}}
        stations = {f"TELLS_{j}": [f"{v}_{j}" for v in ("Able", "Phase", "Passed", "Error", "Name", "X", "Y", "Rz")] for j in n}
        types = {"Want": "USINT", "Unit": "UDINT", "Able": "BOOL", "Phase": "USINT", "Passed": "BOOL", "Error": "UINT", "Name": "WSTRING",
                 "X": "LREAL", "Y": "LREAL", "Rz": "LREAL", "Told": "USINT", "Place": "WSTRING", "ToX": "LREAL", "ToY": "LREAL",
                 "ToRz": "LREAL", "WentWell": "BOOL", "Why": "UINT", "Run": "BOOL", "ForUnit": "UDINT", "ForShuttle": "UINT"}
        told = ("Told", "Place", "ToX", "ToY", "ToRz", "WentWell", "Why")
        do = ("Run", "ForUnit", "ForShuttle")
        out = [f"{v}_{i}" for v in (*told, *do) for i in n]
        typed = lambda pins: {p: types[p.rpartition("_")[0]] for p in pins}  # noqa: E731
        kept = {f"{v}s": f"{types[v]}[{MOST}]" for v in ("Want", "Unit", "Able", "Phase")}
        b = self.basic(
            "LINE_PoolLogic", "Shares a step's stations among the shuttles that ask for one: the shuttle that has waited longest gets the "
            "next free station. A station is a shuttle's own from then until the shuttle is sent on to its next dock. A shuttle "
            "whose station is lost before it stands there keeps its place in the queue and gets another",
            {**routes, **stations, "CHECK": ["OthersReady"]},
            {"CHG": [*out, "Stations", "Waiting"], "CHECKED": ["AllReady"]},
            {**typed([p for pins in (*routes.values(), *stations.values()) for p in pins]), "OthersReady": ("BOOL", "TRUE")},
            {**typed(out), "Stations": "UINT", "Waiting": "UINT", "AllReady": "BOOL"},
            {**kept, "Ticket": f"UDINT[{MOST}]", "Last": "UDINT", "Has": f"UINT[{MOST}]", "Holder": f"UINT[{MOST}]",
             "Next": "UINT"})
        b.state("START")
        b.state("Share", "\n".join([
            "VAR_TEMP\n  n : UINT;\n  s : UINT;\nEND_VAR",
            "(* What the shuttles and the stations say now *)",
            *[f"{v}s[{i}] := {v}_{i};" for v in ("Want", "Unit", "Able", "Phase") for i in n],
            "(* A ticket for each shuttle that asks; one that is sent on gives its station up *)",
            f"FOR n := 1 TO {MOST} DO",
            "  Holder[n] := 0;",
            f"  IF Wants[n] = {NOTHING} THEN",
            "    Ticket[n] := 0;",
            "    Has[n] := 0;",
            "  ELSIF Ticket[n] = 0 THEN",
            "    Last := Last + 1;",
            "    Ticket[n] := Last;",
            "  END_IF;",
            "END_FOR;",
            f"FOR n := 1 TO {MOST} DO",
            "  IF Has[n] > 0 THEN",
            f"    IF (Wants[n] = {WANTS}) AND NOT Ables[Has[n]] THEN",
            "      Has[n] := 0;",
            "    ELSE",
            "      Holder[Has[n]] := n;",
            "    END_IF;",
            "  END_IF;",
            "END_FOR;",
            "(* Each free station to the shuttle with the lowest ticket *)",
            "Stations := 0;",
            f"FOR s := 1 TO {MOST} DO",
            "  IF Ables[s] THEN",
            "    Stations := Stations + 1;",
            "  END_IF;",
            f"  IF Ables[s] AND (Phases[s] = {FREE}) AND (Holder[s] = 0) THEN",
            "    Next := 0;",
            f"    FOR n := 1 TO {MOST} DO",
            "      IF (Ticket[n] > 0) AND (Has[n] = 0) THEN",
            "        IF Next = 0 THEN",
            "          Next := n;",
            "        ELSIF Ticket[n] < Ticket[Next] THEN",
            "          Next := n;",
            "        END_IF;",
            "      END_IF;",
            "    END_FOR;",
            "    IF Next > 0 THEN",
            "      Has[Next] := s;",
            "      Holder[s] := Next;",
            "    END_IF;",
            "  END_IF;",
            "END_FOR;",
            "Waiting := 0;",
            f"FOR n := 1 TO {MOST} DO",
            "  IF (Ticket[n] > 0) AND (Has[n] = 0) THEN",
            "    Waiting := Waiting + 1;",
            "  END_IF;",
            "END_FOR;"]), None)
        b.state("Tell", "\n".join([
            line for i in n for line in [
                f"(* To shuttle {i} *)",
                f"Told_{i} := {WAITING};",
                f"CASE Has[{i}] OF",
                *[text for j in n for text in (
                    f"  {j}:", f"    Told_{i} := {GRANTED};", f"    Place_{i} := Name_{j};", f"    ToX_{i} := X_{j};",
                    f"    ToY_{i} := Y_{j};", f"    ToRz_{i} := Rz_{j};",
                    f"    IF (Wants[{i}] = {IS_THERE}) AND (Phases[{j}] >= {PASSED_ON}) THEN",
                    f"      Told_{i} := Phases[{j}];", f"      WentWell_{i} := Passed_{j};", f"      Why_{i} := Error_{j};", "    END_IF;")],
                "END_CASE;"]] + [
            line for j in n for line in [
                f"(* To station {j} *)",
                f"ForShuttle_{j} := Holder[{j}];",
                f"Run_{j} := FALSE;",
                f"IF Holder[{j}] > 0 THEN",
                f"  Run_{j} := Wants[Holder[{j}]] = {IS_THERE};",
                f"  ForUnit_{j} := Units[Holder[{j}]];",
                "END_IF;"]]), "CHG")
        b.state("Check", "AllReady := OthersReady AND (Stations > 0);", "CHECKED")
        for i in n:
            b.trans("START", "Share", f"FROM_{i}")
        for j in n:
            b.trans("START", "Share", f"TELLS_{j}")
        b.trans("START", "Check", "CHECK")
        b.trans("Share", "Tell", "1")
        b.trans("Tell", "START", "1")
        b.trans("Check", "START", "1")
        b.write()

        here = cat("UaRoot", lit("/Steps/"), "Pool")
        ids = {**{f"IdFrom{i}": channel(lit("step"), "Pool", lit("from"), lit(str(i))) for i in n},
               **{f"IdTo{i}": channel(lit("step"), "Pool", lit("to"), lit(str(i))) for i in n},
               **{f"IdTells{j}": channel(lit("step"), "Pool", lit("tells"), lit(str(j))) for j in n},
               **{f"IdDo{j}": channel(lit("step"), "Pool", lit("do"), lit(str(j))) for j in n},
               "IdPub": cat(lit("opc_ua[WRITE;"), here, lit("/Stations;"), here, lit("/Waiting]"))}
        self.ids("LINE_PoolIds", "The channels of a step's pool: two for each shuttle, two for each station", ["Module", "UaRoot", "Pool"], ids)
        c = self.composite("LINE_Pool", "The pool of one step: the shuttles that ask for the step queue here, and its stations offer "
                           f"themselves here (up to {MOST} each). The longest waiting shuttle gets the next free station. Nothing is wired: "
                           "a station or a shuttle joins by naming the step and its number. Shown at Steps/<Step>",
                           {"INIT": (["Module", "UaRoot", "UaEnable", "Pool"], "EInit"), "CHECK": ["OthersReady"]},
                           {"INITO": ([], "EInit"), "CHECKED": ["AllReady"]},
                           {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Pool": "WSTRING", "OthersReady": ("BOOL", "TRUE")},
                           {"AllReady": "BOOL"})
        c.fb("Ids", self.q("LINE_PoolIds"))
        c.fb("Logic", self.q("LINE_PoolLogic"))
        for i in n:
            c.fb(f"FromShuttle{i}", subscribe(2), QI="TRUE")
            c.fb(f"ToShuttle{i}", publish(len(told)), QI="TRUE")
            c.da(f"Ids.IdFrom{i}", f"FromShuttle{i}.ID")
            c.da(f"Ids.IdTo{i}", f"ToShuttle{i}.ID")
            c.ev(f"FromShuttle{i}.IND", f"Logic.FROM_{i}")
            c.da(f"FromShuttle{i}.RD_1", f"Logic.Want_{i}")
            c.da(f"FromShuttle{i}.RD_2", f"Logic.Unit_{i}")
            c.ev("Logic.CHG", f"ToShuttle{i}.REQ")
            for k, v in enumerate(told, 1):
                c.da(f"Logic.{v}_{i}", f"ToShuttle{i}.SD_{k}")
        for j in n:
            c.fb(f"FromStation{j}", subscribe(8), QI="TRUE")
            c.fb(f"ToStation{j}", publish(3), QI="TRUE")
            c.da(f"Ids.IdTells{j}", f"FromStation{j}.ID")
            c.da(f"Ids.IdDo{j}", f"ToStation{j}.ID")
            c.ev(f"FromStation{j}.IND", f"Logic.TELLS_{j}")
            for k, v in enumerate(stations[f"TELLS_{j}"], 1):
                c.da(f"FromStation{j}.RD_{k}", f"Logic.{v}")
            c.ev("Logic.CHG", f"ToStation{j}.REQ")
            for k, v in enumerate(do, 1):
                c.da(f"Logic.{v}_{j}", f"ToStation{j}.SD_{k}")
        c.fb("PubUa", publish(2))
        comm = [f"{a}{b_}{i}" for b_ in ("Shuttle", "Station") for i in n for a in ("From", "To")]
        c.chain("INIT", ["Ids", *comm, "PubUa"], ["PubUa.REQ", "INITO"])
        for v in ("Module", "UaRoot", "Pool"):
            c.da(v, f"Ids.{v}")
        c.da("UaEnable", "PubUa.QI")
        c.da("Ids.IdPub", "PubUa.ID")
        c.ev("Logic.CHG", "PubUa.REQ")
        c.da("Logic.Stations", "PubUa.SD_1")
        c.da("Logic.Waiting", "PubUa.SD_2")
        c.ev("CHECK", "Logic.CHECK")
        c.da("OthersReady", "Logic.OthersReady")
        c.ev("Logic.CHECKED", "CHECKED")
        c.da("Logic.AllReady", "AllReady")
        c.say(Ids="Builds the channel names.", Logic="Shares the stations among the shuttles.",
              PubUa="Writes how many stations take part and how many shuttles wait to OPC UA.",
              **{f"FromShuttle{i}": f"Shuttle {i}: it wants a station, stands at it, or is sent on." for i in n},
              **{f"ToShuttle{i}": f"To shuttle {i}: which station is its own, and how the skill ended." for i in n},
              **{f"FromStation{j}": f"Station {j}: whether it takes part, what it is doing, where its dock is." for j in n},
              **{f"ToStation{j}": f"To station {j}: which shuttle is its own, and that it stands there." for j in n})
        c.group("Sharing", "Who gets which station", ["Ids", "Logic", "PubUa"])
        c.group("Shuttles", "The shuttles that ask for this step", [x for x in comm if "Shuttle" in x])
        c.group("StationsOfTheStep", "The stations that do this step", [x for x in comm if "Station" in x])
        c.write()

    # ---------------------------------------------------------------------------------------- a shuttle's route

    def step(self):
        """LINE_Step: one step on a shuttle's way."""
        b = self.basic(
            "LINE_StepLogic", "One step of a unit: ask the step's pool for a station, send the shuttle there, let the station work, and end "
            "as it ends. The station stays this shuttle's until the shuttle is sent on by the next step. A station that was out before it "
            "began is given back and another asked for. A step cut off half way (aborted, or the module lost) leaves the shuttle where it "
            "stands, LOST: nobody knows whether the module's tool is still in the unit",
            {"START": ["ForUnit"], "TOLD": ["Answer", "Place", "X", "Y", "Rz", "Passed", "Why"], "SHUTTLE": ["Where", "Phase"],
             "ALL": ["Command"]},
            {"PUB": ["Want", "Unit"], "GO": ["GoPlace", "GoX", "GoY", "GoRz"], "DONE": [], "REFUSED": [], "FAILED": ["ErrorID"],
             "LOST": []},
            {"ForUnit": "UDINT", "Answer": "USINT", "Place": "WSTRING", "X": "LREAL", "Y": "LREAL", "Rz": "LREAL", "Passed": "BOOL",
             "Why": "UINT", "Where": "WSTRING", "Phase": "USINT", "Command": "USINT"},
            {"Want": "USINT", "Unit": "UDINT", "GoPlace": "WSTRING", "GoX": "LREAL", "GoY": "LREAL", "GoRz": "LREAL", "ErrorID": "UINT"},
            {"Here": "WSTRING"})
        b.state("Idle")
        b.state("Ask", f'Want := {WANTS};\nUnit := ForUnit;\nGoPlace := "";\nErrorID := 0;', "PUB")
        b.state("Asked")
        b.state("Look")
        b.state("Send", "GoPlace := Place;\nGoX := X;\nGoY := Y;\nGoRz := Rz;", "GO")
        b.state("Arrive", f"Want := {IS_THERE};\nHere := Place;", "PUB")
        b.state("AtWork")
        b.state("Done", None, "DONE")
        b.state("Refused", None, "REFUSED")
        b.state("Failed", "ErrorID := Why;", "FAILED")
        b.state("CutOff", "ErrorID := Why;", "LOST", algorithm="Failed")
        b.state("Stay")
        b.state("Leave", f"Want := {NOTHING};", "PUB")
        b.state("Lost", f"Want := {NOTHING};", "PUB", ["LOST"], algorithm="Leave")
        for w in ("Asked", "AtWork", "Stay"):
            b.trans(w, "Leave", f"ALL[Command = {ABORT}]")
        b.trans("Idle", "Ask", "START")
        b.trans("Ask", "Asked", "1")
        b.trans("Asked", "Look", "TOLD")
        b.trans("Asked", "Look", "SHUTTLE")
        b.trans("Look", "Lost", f"Phase = {OUT}")
        b.trans("Look", "Arrive", f"(Answer = {GRANTED}) AND (Phase = {STANDS}) AND (Where = Place)")
        b.trans("Look", "Send", f"(Answer = {GRANTED}) AND (GoPlace <> Place)")
        b.trans("Look", "Asked", "1")
        b.trans("Send", "Asked", "1")
        b.trans("Arrive", "AtWork", "1")
        b.trans("AtWork", "Done", f"TOLD[(Answer = {PASSED_ON}) AND Passed]")
        b.trans("AtWork", "Refused", f"TOLD[Answer = {PASSED_ON}]")
        b.trans("AtWork", "CutOff", f"TOLD[(Answer = {WENT_WRONG}) AND ((Why = {ERRORS['Interrupted']}) OR (Why = {ERRORS['ConnectionLost']}))]")
        b.trans("AtWork", "Failed", f"TOLD[Answer = {WENT_WRONG}]")
        b.trans("AtWork", "Ask", f"TOLD[Answer = {NOT_BEGUN}]")
        for s in ("Done", "Refused", "Failed", "CutOff"):
            b.trans(s, "Stay", "1")
        b.trans("Stay", "Leave", "SHUTTLE[Where <> Here]")
        b.trans("Leave", "Idle", "1")
        b.trans("Lost", "Idle", "1")
        b.write()

        self.ids("LINE_StepIds", "The channels of a step: to and from its pool, to and from the shuttle", ["Module", "Pool", "Route"],
                 {"IdFrom": channel(lit("step"), "Pool", lit("from"), "Route"), "IdTo": channel(lit("step"), "Pool", lit("to"), "Route"),
                  "IdGo": channel(lit("shuttle"), "Route", lit("go")), "IdAt": channel(lit("shuttle"), "Route", lit("at")),
                  "IdAll": channel(lit("all"))})
        iv = {"Module": "WSTRING", "Pool": "WSTRING", "Route": "WSTRING", "Unit": "UDINT"}
        c = self.composite("LINE_Step", "One step on a shuttle's way through the line. START: it asks the pool of the step for a "
                           "station, the shuttle goes there, the station works. DONE: the unit passed, REFUSED: it did not, "
                           "FAILED: the step went wrong, LOST: it was cut off, or the shuttle is out. The steps wired one after the other are the process",
                           {"INIT": (["Module", "Pool", "Route"], "EInit"), "START": ["Unit"]},
                           {"INITO": ([], "EInit"), "DONE": [], "REFUSED": [], "FAILED": ["ErrorID"], "LOST": []}, iv, {"ErrorID": "UINT"})
        c.fb("Ids", self.q("LINE_StepIds"))
        c.fb("Logic", self.q("LINE_StepLogic"))
        c.fb("FromPool", subscribe(7), QI="TRUE")
        c.fb("ToPool", publish(2), QI="TRUE")
        c.fb("FromShuttle", subscribe(2), QI="TRUE")
        c.fb("ToShuttle", publish(4), QI="TRUE")
        self.hear_all(c, "Logic")
        c.chain("INIT", ["Ids", "FromPool", "ToPool", "FromShuttle", "ToShuttle", "All"], "INITO")
        for v in ("Module", "Pool", "Route"):
            c.da(v, f"Ids.{v}")
        c.ev("START", "Logic.START")
        c.da("Unit", "Logic.ForUnit")
        for block, ident, ev, pins in (("FromPool", "IdTo", "TOLD", ("Answer", "Place", "X", "Y", "Rz", "Passed", "Why")),
                                       ("FromShuttle", "IdAt", "SHUTTLE", ("Where", "Phase"))):
            c.da(f"Ids.{ident}", f"{block}.ID")
            c.ev(f"{block}.IND", f"Logic.{ev}")
            for k, v in enumerate(pins, 1):
                c.da(f"{block}.RD_{k}", f"Logic.{v}")
        for block, ident, ev, pins in (("ToPool", "IdFrom", "PUB", ("Want", "Unit")), ("ToShuttle", "IdGo", "GO", ("GoPlace", "GoX", "GoY", "GoRz"))):
            c.da(f"Ids.{ident}", f"{block}.ID")
            c.ev(f"Logic.{ev}", f"{block}.REQ")
            for k, v in enumerate(pins, 1):
                c.da(f"Logic.{v}", f"{block}.SD_{k}")
        for ev in ("DONE", "REFUSED", "FAILED", "LOST"):
            c.ev(f"Logic.{ev}", ev)
        c.da("Logic.ErrorID", "ErrorID")
        c.say(Ids="Builds the channel names.", Logic="Ask, go, let work, stay until sent on.",
              ToPool="Tells the pool: a station is wanted, the shuttle is there, the shuttle is sent on.",
              FromPool="Hears from the pool: which station, and how its skill ended.",
              ToShuttle="Tells the shuttle where to go.", FromShuttle="Hears where the shuttle stands, and whether it is out.")
        c.write()

    def shuttle(self):
        """LINE_Shuttle: one shuttle of the planar table."""
        e, d = ERRORS, self.table
        from .spec import Parameter

        move = SimpleNamespace(member="the planar table", skill=MOVE.name, description="Move the shuttle to a position on the table",
                               parameters={x: Parameter(default=0.0, unit="deg" if x == "Rz" else "mm") for x in MOVE.parameters},
                               result_types={})
        make_member_call(self.p, self.pkg, MOVE.name, move, "X, Y [mm], Rz [deg]", d)
        b = self.basic(
            "LINE_ShuttleLogic", "A shuttle: held by the line, moved to the dock it is told, says where it stands (Where; Phase: 0 out, 1 standing, "
            "2 on its way). After a failed move, or when its unit cannot go on (KEEP_OUT), it is out of the line until BACK, "
            "through a stop and a reset too: only a person knows whether something still stands on it",
            {"TAKE": [], "GIVE": [], "BACK": [], "KEEP_OUT": [], "M_TAKEN": [], "M_GIVEN": [], "M_FAILED": ["MemberError"],
             "M_CHG": ["Ready", "Connected"], "GO": ["Place", "X", "Y", "Rz"], "MOVED": [], "MOVE_FAILED": ["MoveError"], "ALL": ["Command"]},
            {"M_TAKE": [], "M_GIVE": [], "S_START": ["ToX", "ToY", "ToRz"], "S_ABORT": [], "S_RESET": [], "TAKEN": [], "NOT_TAKEN": [],
             "GIVEN": [], "PUB": ["Where", "Phase", "Going", "ErrorID"], "OUT_CHG": ["IsOut"]},
            {"MemberError": "UINT", "Ready": "BOOL", "Connected": "BOOL", "Place": "WSTRING", "X": "LREAL", "Y": "LREAL", "Rz": "LREAL",
             "MoveError": "UINT", "Command": "USINT"},
            {"Where": "WSTRING", "Phase": "USINT", "Going": "WSTRING", "ErrorID": "UINT", "ToX": "LREAL", "ToY": "LREAL", "ToRz": "LREAL",
             "IsOut": "BOOL"}, {"ForLine": "BOOL", "Kept": "BOOL"}, folder="Shuttles/Base")
        out = f"Phase := {OUT};\nIsOut := TRUE;"
        b.state("Off")
        b.state("Take", "ForLine := TRUE;", "M_TAKE")
        b.state("TakeBack", "ForLine := FALSE;\nKept := FALSE;", "M_TAKE")
        b.state("Taking")
        b.state("Held", f'Where := "";\nGoing := "";\nIsOut := Kept OR NOT Ready;\nIF IsOut THEN\n  Phase := {OUT};\nELSE\n  Phase := {STANDS};\n'
                "  ErrorID := 0;\nEND_IF;", "S_RESET", ["PUB", "OUT_CHG"])
        b.state("Tell", None, "TAKEN")
        b.state("NotHeld", out + "\nErrorID := MemberError;", "PUB", ["OUT_CHG"])
        b.state("TellNot", None, "NOT_TAKEN")
        b.state("Stands")
        b.state("Say", None, "PUB")
        b.state("SetOff", f'Where := "";\nGoing := Place;\nToX := X;\nToY := Y;\nToRz := Rz;\nPhase := {MOVES};', "PUB", ["S_START"])
        b.state("OnItsWay")
        b.state("Arrived", f"Where := Going;\nPhase := {STANDS};", "PUB")
        b.state("Stuck", out + "\nErrorID := MoveError;", "PUB", ["OUT_CHG"])
        b.state("Fails", out + f"\nErrorID := {e['ConnectionLost']};", "PUB", ["OUT_CHG"])
        b.state("Keep", out + f"\nKept := TRUE;\nIF ErrorID = 0 THEN\n  ErrorID := {e['Interrupted']};\nEND_IF;", "PUB", ["OUT_CHG"])
        b.state("Out")
        b.state("Halt", out + f'\nWhere := "";\nErrorID := {e["Interrupted"]};', "S_ABORT", ["PUB", "OUT_CHG"])
        b.state("Again", f"IF Ready AND NOT Kept THEN\n  Phase := {STANDS};\n  IsOut := FALSE;\n  ErrorID := 0;\nEND_IF;", "S_RESET",
                ["PUB", "OUT_CHG"])
        b.state("Give", f'Phase := {OUT};\nWhere := "";\nIsOut := Kept;\nIF NOT Kept THEN\n  ErrorID := 0;\nEND_IF;', "M_GIVE",
                ["PUB", "OUT_CHG"])
        b.state("Giving")
        b.state("Given", None, "GIVEN")
        b.state("Forgive", "Kept := FALSE;\nIsOut := FALSE;\nErrorID := 0;", "PUB", ["OUT_CHG"])
        waits = ("Off", "Taking", "Stands", "OnItsWay", "Out")
        for w in waits:
            b.trans(w, "Halt", f"ALL[Command = {ABORT}]")
        for w in ("Off", "Stands", "Out"):
            b.trans(w, "Take", "TAKE")
        for w in waits:
            b.trans(w, "Give", "GIVE")
        b.trans("Off", "Forgive", "BACK")
        b.trans("Forgive", "Off", "1")
        b.trans("Out", "Again", f"ALL[(Command = {RESET}) AND (ErrorID = {e['Interrupted']})]")
        b.trans("Out", "TakeBack", "BACK")
        b.trans("Out", "Keep", "KEEP_OUT[NOT Kept]")
        b.trans("Stands", "Keep", "KEEP_OUT")
        b.trans("Take", "Taking", "1")
        b.trans("TakeBack", "Taking", "1")
        b.trans("Taking", "Held", "M_TAKEN")
        b.trans("Taking", "NotHeld", "M_FAILED")
        b.trans("Held", "Tell", "ForLine")
        b.trans("Held", "Out", "IsOut")
        b.trans("Held", "Stands", "1")
        b.trans("Tell", "Out", "IsOut")
        b.trans("Tell", "Stands", "1")
        b.trans("NotHeld", "TellNot", "ForLine")
        b.trans("NotHeld", "Out", "1")
        b.trans("TellNot", "Out", "1")
        b.trans("Stands", "SetOff", "GO[Place <> Where]")
        b.trans("Stands", "Say", "GO")                       # it stands there already
        b.trans("Say", "Stands", "1")
        b.trans("Stands", "Fails", "M_CHG[NOT Ready]")
        b.trans("SetOff", "OnItsWay", "1")
        b.trans("OnItsWay", "Arrived", "MOVED")
        b.trans("OnItsWay", "Stuck", "MOVE_FAILED")
        b.trans("Arrived", "SetOff", "Place <> Going")         # sent elsewhere meanwhile
        b.trans("Arrived", "Stands", "1")
        for s in ("Stuck", "Fails", "Keep", "Halt"):
            b.trans(s, "Out", "1")
        b.trans("Again", "Out", "IsOut")
        b.trans("Again", "Stands", "1")
        b.trans("Give", "Giving", "Connected")
        b.trans("Give", "Given", "1")
        b.trans("Giving", "Given", "M_GIVEN")
        b.trans("Giving", "Given", "M_FAILED")
        b.trans("Given", "Off", "1")
        b.write()

        path = cat(lit("/Shuttles/"), "Route")
        here = cat("UaRoot", path)
        shown = ("Where", "Phase", "Going", "ErrorID")
        self.ids("LINE_ShuttleIds", "The channels and OPC UA folders of a shuttle", ["Module", "UaRoot", "Route"],
                 {"IdGo": channel(lit("shuttle"), "Route", lit("go")), "IdAt": channel(lit("shuttle"), "Route", lit("at")),
                  "IdAll": channel(lit("all")), "Name": cat(lit("Shuttle"), "Route"), "Path": path, "SkillPath": lit(d.path(f"/Skills/{MOVE.name}")),
                  "IdPub": cat(lit("opc_ua[WRITE;"), *[t for i, v in enumerate(shown) for t in (here, lit(f"/{v}" + (";" if i < len(shown) - 1 else "]")))])},
                 "Shuttles/Base")
        iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Route": "WSTRING", "Endpoint": "WSTRING", "MemberRoot": "WSTRING",
              "TakeTimeout": ("TIME", "T#30s")}
        c = self.composite("LINE_Shuttle", "One shuttle of the planar table: held by the line and moved with its own skill MoveToPosition to "
                           "the dock a step names. Out of the line after a failed move, or when its unit cannot go on, until "
                           "somebody calls Return. Shown at Shuttles/<Route>",
                           {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": [], "KEEP_OUT": []},
                           {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": [], "CHG": ["Phase"]}, iv,
                           {"Phase": "USINT"}, folder="Shuttles")
        c.fb("Ids", self.q("LINE_ShuttleIds"))
        c.fb("Member", d.q("TABLE_Member"))
        c.fb("Logic", self.q("LINE_ShuttleLogic"))
        c.fb("MoveTo", self.q(f"SK_{MOVE.name}"))
        c.da("Ids.SkillPath", "MoveTo.SkillPath")
        c.fb("FromStep", subscribe(4), QI="TRUE")
        c.fb("ToSteps", publish(2), QI="TRUE")
        self.hear_all(c, "Logic")
        c.fb("PutBack", self.q("LINE_Return"))
        c.fb("PubUa", publish(len(shown)))
        c.chain("INIT", ["Ids", "Member", "MoveTo", "FromStep", "ToSteps", "All", "PutBack", "PubUa"], ["PubUa.REQ", "INITO"])
        for v in ("Module", "UaRoot", "Route"):
            c.da(v, f"Ids.{v}")
        for v in ("Module", "UaRoot", "UaEnable", "Endpoint", "MemberRoot", "TakeTimeout"):
            c.da(v, f"Member.{v}")
        c.da("Ids.Name", "Member.Name")
        for v in ("Endpoint", "MemberRoot"):
            c.da(v, f"MoveTo.{v}")
        c.da("Module", "Member.Session", "MoveTo.MemberSession")
        for ev in ("TAKE", "GIVE"):
            c.ev(ev, f"Logic.{ev}")
            c.ev(f"Logic.M_{ev}", f"Member.{ev}")
        c.ev("KEEP_OUT", "Logic.KEEP_OUT")
        for ev in ("TAKEN", "GIVEN", "FAILED", "CHG"):
            c.ev(f"Member.{ev}", f"Logic.M_{ev}")
        c.da("Member.ErrorID", "Logic.MemberError")
        c.da("Member.Ready", "Logic.Ready")
        c.da("Member.Connected", "Logic.Connected")
        c.da("Ids.IdGo", "FromStep.ID")
        c.ev("FromStep.IND", "Logic.GO")
        for k, v in enumerate(("Place", "X", "Y", "Rz"), 1):
            c.da(f"FromStep.RD_{k}", f"Logic.{v}")
        c.da("Ids.IdAt", "ToSteps.ID")
        c.ev("Logic.PUB", "ToSteps.REQ", "PubUa.REQ")
        c.da("Logic.Where", "ToSteps.SD_1")
        c.da("Logic.Phase", "ToSteps.SD_2", "Phase")
        c.ev("Logic.PUB", "CHG")
        c.ev("Logic.S_START", "MoveTo.START")
        for x in MOVE.parameters:
            c.da(f"Logic.To{x}", f"MoveTo.{x}")
        c.ev("Logic.S_ABORT", "MoveTo.ABORT")
        c.ev("Logic.S_RESET", "MoveTo.RESET")
        c.ev("MoveTo.SUCCESS", "Logic.MOVED")
        c.ev("MoveTo.FAILURE", "Logic.MOVE_FAILED")
        c.da("MoveTo.ErrorID", "Logic.MoveError")
        for v in ("Module", "UaRoot", "UaEnable"):
            c.da(v, f"PutBack.{v}")
        c.da("Ids.Path", "PutBack.Path")
        c.ev("Logic.OUT_CHG", "PutBack.OUT_CHG")
        c.da("Logic.IsOut", "PutBack.IsOut")
        c.ev("PutBack.BACK", "Logic.BACK")
        c.da("UaEnable", "PubUa.QI")
        c.da("Ids.IdPub", "PubUa.ID")
        for k, v in enumerate(shown, 1):
            c.da(f"Logic.{v}", f"PubUa.SD_{k}")
        for ev in ("TAKEN", "NOT_TAKEN", "GIVEN"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the shuttle's channel names and OPC UA folders.",
              Member="The shuttle as the table offers it: occupied and brought to Execute, stopped and let go.",
              Logic="Where the shuttle is and where it is to go.", MoveTo="The table's skill MoveToPosition; the table finds the way.",
              FromStep="Hears from a step where to go.", ToSteps="Tells the steps where the shuttle stands, and whether it is out.",
              PutBack="The method Shuttles/<Route>/Return: a person has looked after the shuttle; nothing stands on it.",
              PubUa="Writes where the shuttle is to OPC UA, below Shuttles/<Route>.")
        c.group("Moving", "The shuttle at the table's controller, and its skill", ["Member", "Logic", "MoveTo"], dy=4600)
        c.group("InTheLine", "Where it is told to go, and what it tells; abort and reset", ["Ids", "FromStep", "ToSteps", "All"])
        c.group("ForPeople", "What the shuttle shows, and how it is taken back into the line", ["PutBack", "PubUa"])
        c.write()

    def unit(self):
        """LINE_Unit: the head of a shuttle's route."""
        b = self.basic(
            "LINE_UnitLogic", "Begins a unit on this shuttle when the batch gives it one, or sends it home, and tells the batch how the "
            "unit ended. Is: 0 out, 1 idle, 2 idle at a parking place, 3 at work; Outcome: 1 good, 2 rejected, 3 lost",
            {"TOLD": ["ToDo", "ForUnit"], "SHUTTLE": ["Phase"], "GOOD": [], "REJECTED": [], "LOST": [], "HOME": [], "ALL": ["Command"]},
            {"PUB": ["Is", "Outcome", "Unit"], "MAKE": ["Unit"], "GO_HOME": [], "KEEP_OUT": []},
            {"ToDo": "USINT", "ForUnit": "UDINT", "Phase": "USINT", "Command": "USINT"},
            {"Is": "USINT", "Outcome": "USINT", "Unit": "UDINT"}, {"Loaded": "BOOL"}, folder="Shuttles/Base")
        b.state("Idle")
        b.state("Make", f"Unit := ForUnit;\nOutcome := {NONE};\nIs := {BUSY};\nLoaded := TRUE;", "PUB", ["MAKE"])
        b.state("GoHome", f"Is := {BUSY};\nLoaded := FALSE;", "PUB", ["GO_HOME"])
        b.state("AtWork")
        b.state("Good", f"Outcome := {GOOD};\nIs := {AWAY};\nLoaded := FALSE;", "PUB")
        b.state("Rejected", f"Outcome := {REJECTED};\nIs := {AWAY};\nLoaded := FALSE;", "PUB")
        b.state("AtHome", f"Is := {HOME};", "PUB")
        b.state("Lost", f"Outcome := {LOST};\nIs := {GONE};\nLoaded := FALSE;", "PUB", ["KEEP_OUT"])
        b.state("NotHome", f"Is := {GONE};", "PUB", algorithm="Gone")
        b.state("Gone", f"Is := {GONE};", "PUB")
        b.state("Back", f"Is := {AWAY};", "PUB")
        for w in ("Idle", "AtWork"):
            b.trans(w, "Lost", f"ALL[(Command = {ABORT}) AND Loaded]")
            b.trans(w, "Gone", f"ALL[Command = {ABORT}]")
        b.trans("Idle", "Make", f"TOLD[(ToDo = {MAKE}) AND (ForUnit <> Unit) AND (Is <> {GONE})]")
        b.trans("Idle", "GoHome", f"TOLD[(ToDo = {GO_HOME}) AND (Is = {AWAY})]")
        b.trans("Idle", "Gone", f"SHUTTLE[(Phase = {OUT}) AND (Is <> {GONE})]")
        b.trans("Idle", "Back", f"SHUTTLE[(Phase = {STANDS}) AND (Is = {GONE})]")
        b.trans("Make", "AtWork", "1")
        b.trans("GoHome", "AtWork", "1")
        b.trans("AtWork", "Good", "GOOD")
        b.trans("AtWork", "Rejected", "REJECTED")
        b.trans("AtWork", "AtHome", "HOME")
        b.trans("AtWork", "Lost", "LOST[Loaded]")
        b.trans("AtWork", "NotHome", "LOST")
        for s in ("Good", "Rejected", "AtHome", "Lost", "NotHome", "Gone", "Back"):
            b.trans(s, "Idle", "1")
        b.write()

        self.ids("LINE_UnitIds", "The channels of a unit: to and from the batch", ["Module", "UaRoot", "Route"],
                 {"IdFrom": channel(lit("batch"), lit("from"), "Route"), "IdTo": channel(lit("batch"), lit("to"), "Route"),
                  "IdAll": channel(lit("all")),
                  "IdPub": cat(lit("opc_ua[WRITE;"), "UaRoot", lit("/Shuttles/"), "Route", lit("/Unit;"), "UaRoot", lit("/Shuttles/"), "Route",
                               lit("/Is]"))}, "Shuttles/Base")
        iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Route": "WSTRING"}
        given = {**iv, "Phase": "USINT"}
        c = self.composite("LINE_Unit", "Where a unit begins and ends: MAKE when the batch gives this shuttle a unit, then GOOD, REJECTED or LOST "
                           "from the last step it reached; GO_HOME when there is none left. A lost unit takes its shuttle out (KEEP_OUT)",
                           {"INIT": (list(iv), "EInit"), "GOOD": [], "REJECTED": [], "LOST": [], "HOME": [], "SHUTTLE": ["Phase"]},
                           {"INITO": ([], "EInit"), "MAKE": ["Unit"], "GO_HOME": [], "KEEP_OUT": []}, given, {"Unit": "UDINT"}, folder="Shuttles")
        c.fb("Ids", self.q("LINE_UnitIds"))
        c.fb("Logic", self.q("LINE_UnitLogic"))
        c.fb("FromBatch", subscribe(2), QI="TRUE")
        c.fb("ToBatch", publish(3), QI="TRUE")
        self.hear_all(c, "Logic")
        c.fb("PubUa", publish(2))
        c.chain("INIT", ["Ids", "FromBatch", "ToBatch", "All", "PubUa"], ["PubUa.REQ", "INITO"])
        for v in ("Module", "UaRoot", "Route"):
            c.da(v, f"Ids.{v}")
        c.da("Ids.IdTo", "FromBatch.ID")
        c.ev("FromBatch.IND", "Logic.TOLD")
        c.da("FromBatch.RD_1", "Logic.ToDo")
        c.da("FromBatch.RD_2", "Logic.ForUnit")
        c.ev("SHUTTLE", "Logic.SHUTTLE")
        c.da("Phase", "Logic.Phase")
        c.da("Ids.IdFrom", "ToBatch.ID")
        c.ev("Logic.PUB", "ToBatch.REQ", "PubUa.REQ")
        for k, v in enumerate(("Is", "Outcome", "Unit"), 1):
            c.da(f"Logic.{v}", f"ToBatch.SD_{k}")
        c.da("UaEnable", "PubUa.QI")
        c.da("Ids.IdPub", "PubUa.ID")
        c.da("Logic.Unit", "PubUa.SD_1", "Unit")
        c.da("Logic.Is", "PubUa.SD_2")
        for ev in ("GOOD", "REJECTED", "LOST", "HOME"):
            c.ev(ev, f"Logic.{ev}")
        for ev in ("MAKE", "GO_HOME", "KEEP_OUT"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the channel names.", Logic="Begins units, and says how they end.", FromBatch="Hears from the batch: make this unit, or go home.",
              ToBatch="Tells the batch whether this shuttle is free, and how its last unit ended.",
              PubUa="Writes the unit to OPC UA, at Shuttles/<Route>/Unit.")
        c.write()

    # ---------------------------------------------------------------------------------------- the batch

    def batch(self):
        """LINE_Batch: which shuttle makes which unit."""
        n, e = SEATS, ERRORS
        told, says = ("ToDo", "Give"), ("Is", "Outcome", "Made")
        types = {"ToDo": "USINT", "Give": "UDINT", "Is": "USINT", "Outcome": "USINT", "Made": "UDINT"}
        b = self.basic(
            "LINE_BatchLogic", "Hands the units of a batch out: first every shuttle goes home, then each that is free gets the next unit, and when "
            "none is left it goes home again. Counts how the units end. HALT: no new units, those under way are finished. The "
            "batch fails with NotReady when units are left and no shuttle is",
            {"BEGIN": ["Quantity", "ReadyToRun"], "HALT": [], "ABORT": [], "RESET": [], **{f"FROM_{i}": [f"{v}_{i}" for v in says] for i in n}},
            {"CHG": [f"{v}_{i}" for v in told for i in n], "COUNTED": ["Started", "Good", "Rejected", "Lost"], "DONE": [],
             "FAILED": ["ErrorID"], "SAY": ["Command"]},
            {"Quantity": "LREAL", "ReadyToRun": "BOOL", **{f"{v}_{i}": types[v] for v in says for i in n}},
            {**{f"{v}_{i}": types[v] for v in told for i in n}, "Started": "LREAL", "Good": "LREAL", "Rejected": "LREAL", "Lost": "LREAL",
             "ErrorID": "UINT", "Command": "USINT"},
            {"Iss": f"USINT[{MOST}]", "Outcomes": f"USINT[{MOST}]", "Mades": f"UDINT[{MOST}]", "ToDos": f"USINT[{MOST}]", "Gives": f"UDINT[{MOST}]",
             "Open": f"BOOL[{MOST}]", "ToMake": "UDINT", "Number": "UDINT", "Homing": "BOOL", "Halting": "BOOL",
             "AllHome": "BOOL", "NoneOpen": "BOOL", "NoneThere": "BOOL"})
        b.state("Idle")
        b.state("Begin", "VAR_TEMP\n  n : UINT;\nEND_VAR\nToMake := LREAL_TO_UDINT(Quantity);\nStarted := 0.0;\nGood := 0.0;\nRejected := 0.0;\nLost := 0.0;\nHalting := FALSE;\n"
                f"Homing := TRUE;\nErrorID := 0;\nFOR n := 1 TO {MOST} DO\n  Open[n] := FALSE;\nEND_FOR;", "COUNTED")
        b.state("HandOut", "\n".join([
            "VAR_TEMP\n  n : UINT;\nEND_VAR",
            *[f"{v}s[{i}] := {v}_{i};" for v in says for i in n],
            "AllHome := TRUE;",
            "NoneOpen := TRUE;",
            "NoneThere := TRUE;",
            f"FOR n := 1 TO {MOST} DO",
            "  (* How a shuttle's unit ended *)",
            f"  IF Open[n] AND (Mades[n] = Gives[n]) AND (Outcomes[n] <> {NONE}) THEN",
            "    Open[n] := FALSE;",
            f"    IF Outcomes[n] = {GOOD} THEN",
            "      Good := Good + 1.0;",
            f"    ELSIF Outcomes[n] = {REJECTED} THEN",
            "      Rejected := Rejected + 1.0;",
            "    ELSE",
            "      Lost := Lost + 1.0;",
            "    END_IF;",
            "  END_IF;",
            "  (* The next unit for a shuttle that is free, or home *)",
            f"  IF (NOT Open[n]) AND ((Iss[n] = {AWAY}) OR (Iss[n] = {HOME})) THEN",
            "    IF (NOT Homing) AND (NOT Halting) AND (ToMake > 0) THEN",
            "      ToMake := ToMake - 1;",
            "      Number := Number + 1;",
            "      Started := Started + 1.0;",
            "      Open[n] := TRUE;",
            "      Gives[n] := Number;",
            f"      ToDos[n] := {MAKE};",
            "    ELSE",
            f"      ToDos[n] := {GO_HOME};",
            "    END_IF;",
            "  END_IF;",
            f"  IF Open[n] OR (Iss[n] = {AWAY}) OR (Iss[n] = {BUSY}) THEN",
            "    AllHome := FALSE;",
            "  END_IF;",
            "  IF Open[n] THEN",
            "    NoneOpen := FALSE;",
            "  END_IF;",
            f"  IF Iss[n] <> {GONE} THEN",
            "    NoneThere := FALSE;",
            "  END_IF;",
            "END_FOR;",
            *[f"{v}_{i} := {v}s[{i}];" for v in told for i in n]]), "CHG", ["COUNTED"])
        b.state("Running")
        b.state("Homed", "Homing := FALSE;")
        b.state("Halt", "Halting := TRUE;")
        b.state("Done", "\n".join(f"ToDo_{i} := 0;" for i in n), "CHG", ["DONE"], algorithm="Still")
        b.state("NoShuttle", "\n".join(f"ToDo_{i} := 0;" for i in n) + f"\nErrorID := {e['NotReady']};", "CHG", ["FAILED"])
        b.state("NoStation", f"ErrorID := {e['NotReady']};\nStarted := 0.0;\nGood := 0.0;\nRejected := 0.0;\nLost := 0.0;", "COUNTED", ["FAILED"])
        b.state("Abort", "\n".join(f"ToDo_{i} := 0;" for i in n) + f"\nCommand := {ABORT};", "CHG", ["SAY"])
        b.state("Reset", f"Command := {RESET};", "SAY")
        for w in ("Idle", "Running"):
            b.trans(w, "Abort", "ABORT")
        b.trans("Idle", "Begin", "BEGIN[ReadyToRun]")
        b.trans("Idle", "NoStation", "BEGIN")
        b.trans("Idle", "Reset", "RESET")
        b.trans("Begin", "HandOut", "1")
        for i in n:
            b.trans("Running", "HandOut", f"FROM_{i}")
        b.trans("Running", "Halt", "HALT")
        b.trans("Halt", "HandOut", "1")
        b.trans("HandOut", "Homed", "Homing AND AllHome")
        b.trans("HandOut", "Done", "(NOT Homing) AND NoneOpen AND AllHome AND (Halting OR (ToMake = 0))")
        b.trans("HandOut", "NoShuttle", "(NOT Homing) AND NoneOpen AND NoneThere")
        b.trans("HandOut", "Running", "1")
        b.trans("Homed", "HandOut", "1")
        for s in ("Done", "NoShuttle", "NoStation", "Abort", "Reset"):
            b.trans(s, "Idle", "1")
        b.write()

        counted = ("Started", "Good", "Rejected", "Lost")
        self.ids("LINE_BatchIds", "The channels of the batch: two for each shuttle, and the one every block hears", ["Module", "UaRoot"],
                 {**{f"IdFrom{i}": channel(lit("batch"), lit("from"), lit(str(i))) for i in n},
                  **{f"IdTo{i}": channel(lit("batch"), lit("to"), lit(str(i))) for i in n}, "IdAll": channel(lit("all")),
                  "IdPub": published(cat("UaRoot"), "Batch", counted)})
        c = self.composite("LINE_Batch", "A batch: gives each shuttle that is free the next unit until Quantity are begun, counts how they end, and "
                           "sends the shuttles home. HALT lets the units under way end first; ABORT and RESET go to every block of the line. "
                           "Shown at Batch/", {"INIT": (["Module", "UaRoot", "UaEnable"], "EInit"), "BEGIN": ["Quantity", "ReadyToRun"], "HALT": [],
                                               "ABORT": [], "RESET": []},
                           {"INITO": ([], "EInit"), "DONE": ["Good", "Rejected", "Lost"], "FAILED": ["ErrorID", "Good", "Rejected", "Lost"]},
                           {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Quantity": "LREAL", "ReadyToRun": ("BOOL", "TRUE")},
                           {"ErrorID": "UINT", "Good": "LREAL", "Rejected": "LREAL", "Lost": "LREAL"})
        c.fb("Ids", self.q("LINE_BatchIds"))
        c.fb("Logic", self.q("LINE_BatchLogic"))
        for i in n:
            c.fb(f"FromShuttle{i}", subscribe(3), QI="TRUE")
            c.fb(f"ToShuttle{i}", publish(2), QI="TRUE")
            c.da(f"Ids.IdFrom{i}", f"FromShuttle{i}.ID")
            c.da(f"Ids.IdTo{i}", f"ToShuttle{i}.ID")
            c.ev(f"FromShuttle{i}.IND", f"Logic.FROM_{i}")
            for k, v in enumerate(says, 1):
                c.da(f"FromShuttle{i}.RD_{k}", f"Logic.{v}_{i}")
            c.ev("Logic.CHG", f"ToShuttle{i}.REQ")
            for k, v in enumerate(told, 1):
                c.da(f"Logic.{v}_{i}", f"ToShuttle{i}.SD_{k}")
        c.fb("ToAll", publish(1), QI="TRUE")
        c.fb("PubUa", publish(4))
        comm = [f"{a}Shuttle{i}" for i in n for a in ("From", "To")]
        c.chain("INIT", ["Ids", *comm, "ToAll", "PubUa"], ["PubUa.REQ", "INITO"])
        c.da("Module", "Ids.Module")
        c.da("UaRoot", "Ids.UaRoot")
        c.da("UaEnable", "PubUa.QI")
        c.da("Ids.IdPub", "PubUa.ID")
        c.da("Ids.IdAll", "ToAll.ID")
        c.ev("Logic.SAY", "ToAll.REQ")
        c.da("Logic.Command", "ToAll.SD_1")
        c.ev("Logic.COUNTED", "PubUa.REQ")
        for k, v in enumerate(counted, 1):
            c.da(f"Logic.{v}", f"PubUa.SD_{k}")
        for ev in ("BEGIN", "HALT", "ABORT", "RESET"):
            c.ev(ev, f"Logic.{ev}")
        for v in ("Quantity", "ReadyToRun"):
            c.da(v, f"Logic.{v}")
        for v in ("ErrorID", "Good", "Rejected", "Lost"):
            c.da(f"Logic.{v}", v)
        for ev in ("DONE", "FAILED"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the channel names.", Logic="Hands the units out and counts them.", ToAll="Says abort and reset to every block of the line.",
              PubUa="Writes the counts to OPC UA, below Batch/.",
              **{f"FromShuttle{i}": f"Shuttle {i}: whether it is free, and how its last unit ended." for i in n},
              **{f"ToShuttle{i}": f"To shuttle {i}: make this unit, or go home." for i in n})
        c.group("Batch", "The units still to make, and the counts", ["Ids", "Logic", "ToAll", "PubUa"])
        c.group("Shuttles", "Each shuttle: what it says, and what it is to do", comm)
        c.write()


# --------------------------------------------------------------------------------------------
# The application
# --------------------------------------------------------------------------------------------

PARK = "Park"                                       # the pool of the parking places
MAKE_BATCH = "MakeBatch"


def make_batch(net, spec: LineSpec, x, y):
    """The line's one skill, MakeBatch(Quantity, ...): a module level skill as every module has them, with LINE_Batch where
    others have a sequence. Before it begins it asks every step's pool for a station (CHECK -> CHECKED)."""
    pkg, root, path = spec.package, spec.opcua_root, f"/Skills/{MAKE_BATCH}"
    params = {"Quantity": spec.quantity, **spec.batch}
    results = ("Good", "Rejected", "Lost")
    # The batch's own parameters go to the stations, so they are given out under their names.
    sub, inner = subapp(net, MAKE_BATCH, x, y, "The line's skill: make a batch. A client calls Start(Session, " + ", ".join(params)
                        + f") at {root}{path} and gets the counts when the batch has ended",
                        {"INIT": ([], "EInit"), "CHECKED": []}, {"INITO": ([], "EInit"), "SET": [], "CHECK": []},
                        {"ReadyToRun": "BOOL"}, {n: pr.type for n, pr in spec.batch.items()})
    n = SubNet(inner)
    n.fb("Control", q("SKILL_Core"), Module=wstr(spec.line), UaRoot=wstr(root), UaPath=wstr(path), UaEnable="TRUE", Methods="TRUE",
         Holder=wstr(MAKE_BATCH), ReleaseAll="FALSE")
    start, go = start_method(n, params, {p: f"Par{p}" for p in params}, {"QI": "TRUE"},
                             {"QI": "TRUE", "ID": ua_literal("WRITE", [f"{root}{path}/Parameters/{p}" for p in params])}, defaults=True,
                             results=[f"Batch.{r}" for r in results])
    n.fb("Batch", f"{pkg}::LINE_Batch", Module=wstr(spec.line), UaRoot=wstr(root), UaEnable="TRUE")
    n.fb("PubResults", publish(len(results)), QI="TRUE", ID=ua_literal("WRITE", [f"{root}{path}/Results/{r}" for r in results]))
    n.chain("INIT", ["Control", *start, "Batch", "PubResults"], "INITO")
    n.ev(go, "SET", "CHECK")
    n.ev("CHECKED", "Batch.BEGIN")
    n.da("ReadyToRun", "Batch.ReadyToRun")
    n.da("ParQuantity.Value", "Batch.Quantity")
    for b in spec.batch:
        n.da(f"Par{b}.Value", b)
    for ev in ("HALT", "ABORT", "RESET"):
        n.ev(f"Control.{ev}_SEQ", f"Batch.{ev}")
    n.ev("Batch.DONE", "PubResults.REQ", "Control.EXECUTE_DONE")
    n.ev("Batch.FAILED", "PubResults.REQ", "Control.EXECUTE_FAILED")
    n.da("Batch.ErrorID", "Control.ExecuteError")
    n.ev("Control.RUN_STOPPING", "Control.STOPPING_DONE")
    for k, r in enumerate(results, 1):
        n.da(f"Batch.{r}", f"PubResults.SD_{k}")
    n.say(Control="The skill's state machine: Stop lets the units under way end, Abort stops everything at once.",
          UaStart="The method Start: answered when the batch has ended, with the counts, or at once when it is refused.",
          PubParams="Writes the batch's parameters to OPC UA.", PubResults="Writes the counts to OPC UA when the batch has ended.",
          Batch="Hands the units out to the shuttles and counts them.",
          **{f"Par{p}": f"The parameter {p}: {pr.description or p}" for p, pr in params.items()})
    n.group("Core", "The skill's state machine, as every skill has it", ["Control"])
    n.group("Start", "The Start method and the batch's parameters", start)
    n.group("Units", "The units, handed out and counted", ["Batch", "PubResults"])
    n.write()


def make_route(net, spec: LineSpec, number: int, x, y, target: str):
    """A shuttle: its unit goes through the steps of the process from left to right; what did not pass a step, or failed in one,
    goes to the reject; a unit that cannot be taken off keeps its shuttle out of the line."""
    pkg, root = spec.package, spec.opcua_root
    route, name = wstr(str(number)), f"Shuttle{number}"
    _, inner = subapp(net, name, x, y, f"Shuttle {number} and the way of its units: " + " - ".join(s.step for s in spec.process)
                      + f"; {spec.reject.step} for one that did not pass. Every shuttle has the same",
                      {"INIT": ([], "EInit"), "TAKE": [], "GIVE": []}, {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": []})
    n = SubNet(inner)
    common = {"Module": wstr(spec.line), "Route": route}
    n.fb("Unit", f"{pkg}::LINE_Unit", **common, UaRoot=wstr(root), UaEnable="TRUE")
    names = [s.step for s in spec.process]
    for step in (*names, spec.reject.step, PARK):
        n.fb(step, f"{pkg}::LINE_Step", **common, Pool=wstr(step))
        n.da("Unit.Unit", f"{step}.Unit")
    n.fb("Shuttle", f"{pkg}::LINE_Shuttle", **common, UaRoot=wstr(root), UaEnable="TRUE", Endpoint=wstr(spec.table.endpoints[target]),
         MemberRoot=wstr(f"{spec.table.root}{number}"))
    first, last, reject = names[0], names[-1], spec.reject.step
    n.ev("Unit.MAKE", f"{first}.START")
    for a, z in zip(names, names[1:]):
        n.ev(f"{a}.DONE", f"{z}.START")
    n.ev(f"{last}.DONE", "Unit.GOOD")
    n.ev(f"{reject}.DONE", "Unit.REJECTED")
    n.ev("Unit.GO_HOME", f"{PARK}.START")
    n.ev(f"{PARK}.DONE", "Unit.HOME")
    n.ev("Unit.KEEP_OUT", "Shuttle.KEEP_OUT")
    n.ev("Shuttle.CHG", "Unit.SHUTTLE")
    n.da("Shuttle.Phase", "Unit.Phase")
    for step in names:
        # What stands on the shuttle after a failed loading, or after a failed unloading, only a person can tell.
        away = "Unit.LOST" if step in (first, last) else f"{reject}.START"
        for ev in ("REFUSED", "FAILED"):
            n.ev(f"{step}.{ev}", away)
        n.ev(f"{step}.LOST", "Unit.LOST")
    for step in (reject, PARK):
        for ev in ("REFUSED", "FAILED", "LOST"):
            n.ev(f"{step}.{ev}", "Unit.LOST")
    n.chain("INIT", ["Shuttle", *names, reject, PARK, "Unit"], "INITO")
    for ev in ("TAKE", "GIVE"):
        n.ev(ev, f"Shuttle.{ev}")
    for ev in ("TAKEN", "NOT_TAKEN", "GIVEN"):
        n.ev(f"Shuttle.{ev}", ev)
    n.say(Unit="Where a unit begins (MAKE) and ends (GOOD, REJECTED, LOST); sends the shuttle home when there is none.",
          Shuttle="The shuttle itself: goes to the dock each step names.",
          **{s: f"Step {i} of the process: a station of the pool {s}, the shuttle there, its skill; then on to "
                + (names[i] if i < len(names) else "the end") + "." for i, s in enumerate(names, 1)},
          **{reject: "For a unit that did not pass a step, or whose step failed.", PARK: "To a parking place, when there is no unit to make."})
    n.group("Process", "What happens to a unit, from left to right. This drawing is the process: a step more is a block more",
            ["Unit", *names])
    n.group("Otherwise", "Off the way: rejected, or parked; and the shuttle that carries it all", [reject, PARK, "Shuttle"])
    n.write()


def application(root, spec: LineSpec, target: str):
    """The line's application on ``target``."""
    pkg, ua_root, module, t = spec.package, wstr(spec.opcua_root), wstr(spec.line), spec.targets[target]
    named = spec.line if target == next(iter(spec.targets)) else f"{spec.line}_{target}"
    app = elem(root, "Application", Name=named, Comment=f"Line {spec.line} on target {target} ({t.host}; generated by modgen): {spec.description}")
    net = elem(app, "SubAppNetwork")
    level = {"Module": module, "UaRoot": ua_root, "UaEnable": "TRUE"}
    say = {}
    blocks, chain, events, data = [], ["Occupation", "Module"], [], []
    fb(net, "Occupation", q("MOD_Occupation"), 0, 0, **level)
    fb(net, "Module", q("MOD_StateManager"), 0, 0, **level, StopTimeout=tlit(spec.stop_timeout))
    say["Occupation"] = "Who may command the line: one client at a time, as with every module."
    say["Module"] = ("The line's PackML state, as every module has it. Reset takes every station and shuttle, Stop lets the units under way "
                     "end and gives them back, Abort stops everything at once.")
    taking = []                                      # what is taken while Resetting and given back while Stopping
    for step in spec.steps:
        for seat, name in enumerate(step.stations, 1):
            station = spec.stations[name]
            fb(net, name, f"{pkg}::ST_{step.step}", 0, 0, **level, Name=wstr(name), Pool=wstr(step.step), Seat=wstr(str(seat)),
               Endpoint=wstr(station.endpoints[target]), MemberRoot=wstr(spec.modules[name].opcua_root), SkillPath=wstr(f"/Skills/{step.skill}"),
               TakeTimeout=tlit(station.take_timeout), **{k: repr(float(v)) for k, v in zip(("X", "Y", "Rz"), station.dock)})
            say[name] = (f"The module {spec.modules[name].module} at {station.endpoints[target]}: does the step {step.step} at the dock "
                         f"{station.dock[0]:g}, {station.dock[1]:g} mm.")
            taking.append(name)
    for seat, (name, dock) in enumerate(spec.table.parking.items(), 1):
        fb(net, name, f"{pkg}::LINE_Place", 0, 0, Module=module, Name=wstr(name), Pool=wstr(PARK), Seat=wstr(str(seat)),
           **{k: repr(float(v)) for k, v in zip(("X", "Y", "Rz"), dock)})
        say[name] = f"A place for a shuttle without a unit, at {dock[0]:g}, {dock[1]:g} mm."
        taking.append(name)
    stations = list(taking)
    pools = [f"Pool{s.step}" for s in spec.steps] + [f"Pool{PARK}"]
    for pool, step in zip(pools, [*[s.step for s in spec.steps], PARK]):
        fb(net, pool, f"{pkg}::LINE_Pool", 0, 0, **level, Pool=wstr(step))
        say[pool] = f"The step {step}: its stations offer themselves here, the shuttles queue here; shown at {spec.opcua_root}/Steps/{step}."
    routes = [f"Shuttle{i}" for i in range(1, spec.table.shuttles + 1)]
    fb(net, "AllTaken", f"{pkg}::LINE_Together", 0, 0, Expected=str(len(stations) + len(routes)))
    fb(net, "AllGiven", f"{pkg}::LINE_Together", 0, 0, Expected=str(len(stations) + len(routes)))
    say["AllTaken"] = "The line is Idle when every station and shuttle has answered; one that could not be taken is left out."
    say["AllGiven"] = "The line is Stopped when every station and shuttle is let go."
    for i, name in enumerate(routes, 1):
        make_route(net, spec, i, 0, 0, target)
    make_batch(net, spec, 0, 0)
    chain += [*pools, *stations, *routes, MAKE_BATCH]
    events += [("Module.RUN_RESETTING", "AllTaken.START"), ("Module.RUN_STOPPING", "AllGiven.START")]
    places = set(spec.table.parking)
    for name in (*stations, *routes):
        events += [("Module.RUN_RESETTING", f"{name}.TAKE"), ("Module.RUN_STOPPING", f"{name}.GIVE"), (f"{name}.TAKEN", "AllTaken.ONE"),
                   (f"{name}.GIVEN", "AllGiven.ONE")]
        if name not in places:
            events.append((f"{name}.NOT_TAKEN", "AllTaken.ONE"))
    events += [("AllTaken.DONE", "Module.RESETTING_DONE"), ("AllGiven.DONE", "Module.STOPPING_DONE")]
    makes = Blocks.used
    for step in spec.steps:
        if batch := makes(SimpleNamespace(spec=spec), step):
            for name in step.stations:
                events.append((f"{MAKE_BATCH}.SET", f"{name}.SET"))
                data += [(f"{MAKE_BATCH}.{b}", f"{name}.{b}") for b in batch]
    # Is there a station for every step? Asked from pool to pool, as a skill's parameters are checked.
    before = f"{MAKE_BATCH}.CHECK"
    for k, pool in enumerate(pools):
        events.append((before, f"{pool}.CHECK"))
        if k:
            data.append((f"{pools[k - 1]}.AllReady", f"{pool}.OthersReady"))
        before = f"{pool}.CHECKED"
    events.append((before, f"{MAKE_BATCH}.CHECKED"))
    data.append((f"{pools[-1]}.AllReady", f"{MAKE_BATCH}.ReadyToRun"))
    events += [(a + ".INITO", z + ".INIT") for a, z in zip(chain, chain[1:])]
    connections(net, events, data)
    for block in net.findall("FB"):
        block.set("Comment", say[block.get("Name")])
    arrange(net, [
        ("LineLevel", "The line as a module: who commands it, its PackML state, and its one skill MakeBatch",
         ["Occupation", "Module", MAKE_BATCH, "AllTaken", "AllGiven"], 5, 5000, 3000),
        ("Shuttles", "One block per shuttle: open one to see the process its units go through", routes, 4, 5000, 3000),
        ("Pools", "One block per step: shares the step's stations among the shuttles, the longest waiting first", pools, 5, 5000, 3000),
        ("Stations", "One block per module of the line, commanded over OPC UA. A second module for a step is a block more",
         [s for s in stations if s not in places], 5, 5000, 3000),
        ("Parking", "Where shuttles without a unit stand", [s for s in stations if s in places], 4, 5000, 3000)])
    return app


def make_system(p: Project, spec: LineSpec):
    """The .sys: per target the line's application, mapped to that target's FORTE."""
    root = ET.Element("System", Name=p.name, Comment=f"Line {spec.line}, generated from its specification")
    elem(root, "Identification", Standard="61499-2")
    apps = {target: application(root, spec, target) for target in spec.targets}
    for node in root.iter("FB"):
        p.use(node.get("Type"))
    size = Sizer(p.types)
    for net in networks(root):
        relayout(net, size, in_a_row=("Process",))
    for i, (target, t) in enumerate(spec.targets.items()):
        device = elem(root, "Device", Name=device_name(target), Type=STD["FORTE_PC"], x=1000 + i * 3000, y=1000)
        elem(device, "Parameter", Name="MGR_ID", Comment="Device manager socket ID", Value=wstr(f"{t.host}:{t.port}"))
        elem(device, "Attribute", Name="Profile", Type="STRING", Value="HOLOBLOC")
        elem(device, "Attribute", Name="Color", Type="STRING", Value="255,190,111")
        res = elem(device, "Resource", Name="RES", Type=STD["EMB_RES"], x=0, y=0)
        app = apps[target]
        connections(elem(res, "FBNetwork"), [(s, f"{app.get('Name')}.{d}") for s, d in start_links(app)], [])
    for target, app in apps.items():
        for child in app.find("SubAppNetwork"):
            if child.tag in ("FB", "SubApp"):
                elem(root, "Mapping", From=f"{app.get('Name')}.{child.get('Name')}", To=f"{device_name(target)}.RES")
    show_process(root)
    hide_connections(root)
    save(root, p.root / f"{p.name}.sys", lambda tree, kept: place_new(tree, kept, size))


def show_process(root):
    """The lines of the process stay visible in a shuttle's drawing: they are what it is there to show. The others are labels, as
    everywhere (``hide_connections`` leaves alone what says itself whether it is visible)."""
    for route in root.iter("SubApp"):
        for conn in route.iterfind("SubAppNetwork/EventConnections/Connection"):
            block, _, pin = conn.get("Source").rpartition(".")
            to = conn.get("Destination").rpartition(".")[2]
            if (pin, to) in (("DONE", "START"), ("MAKE", "START"), ("DONE", "GOOD")) and block:
                elem(conn, "Attribute", Name="Visible", Value="true")


def pin_comments(spec: LineSpec) -> dict[str, str]:
    """What the pins of the line's types mean, by their names."""
    from .pins import KINDS

    found = dict(PINS)
    for kind in ("MOD_Method", "MOD_Member", "SKILL_Member"):      # the table's dialect of them: TABLE_...
        found = {**KINDS[kind], **found}
    for stem, text in PIN_PATTERNS.items():
        found |= {f"{stem}_{i}": text.format(i) for i in SEATS}
    for params in ({"Quantity": spec.quantity, **spec.batch}, *[spec.parameters(s) for s in spec.steps]):
        for name, p in params.items():
            text = f"Parameter {name}{f' {p.unit}' if p.unit else ''}{': ' + p.description if p.description else ''}"
            found.setdefault(name, text)
            found.setdefault(f"P_{name}", text)
    for step in spec.steps:
        for r in spec.results(step):
            found.setdefault(r, f"Result {r} of {step.skill}")
    return found


def generate_line(spec: LineSpec, root, external: frozenset[str]) -> Project:
    """Regenerate the line's project at ``root`` from its specification."""
    p = Project(root, spec.project, spec.package, f"Line {spec.line} generated by modgen; do not edit, regenerate", external=external)
    p.clean()
    p.write_project_files()
    p.copy_std_types()
    make_library(p)
    p.domain = pin_comments(spec)
    Blocks(p, spec).make()
    make_system(p, spec)
    p.write_generic()
    p.prune()
    return p
