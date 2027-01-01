"""A whole line controlled by one IEC 61499 program: the third way to run it, beside the agents (aaspire-mas) and the
central control (modorder). No planner and no agent: the process is drawn as blocks, and the blocks find each other.

The modules and the planar table keep their own programs on their own controllers; the line's program is a client of
them over OPC UA, exactly as a combined module is of its members (``modgen.members``). It offers one skill,
MakeBatch(Quantity, ...), so whoever uses it sees one module that makes a batch.

    ST_<Skill>    a station: the module that stands there and its skill. One block per module
    LINE_Pool     the stations of one skill: shuttles queue for it, its free stations take them (first come, first served). A
                  second station is a block more; one that failed takes no more units until somebody returns it
    a shuttle     a subapplication: LINE_Unit, a LINE_Step for each step of the process, a LINE_Check where the next step
                  depends on what came out, and LINE_Shuttle, which moves it. A shuttle more is a copy of it
    LINE_Batch    hands the units out to the shuttles that are free, and counts how they end

The process is the lines between the steps, nothing else: the line's specification takes it from the product's process
graph (``modgen.lineaas``), and another graph for the same modules gives the same types, wired in another way. A step says
which skill it wants with which values, and hears what came out of it; what the values mean only the station knows.

The blocks talk over local channels (loc[<Line>/...]), one for each pair and direction, and every message is a state, not
a command ("I want a station", "I am at the dock"): a channel keeps only its latest message, and a state said twice, or one
that replaces another, does no harm. Each names its job (the unit and the step), so that a unit that comes back to a
station does not take what the station said of it the last time for an answer. A dock is asked for before the shuttle moves
and kept until it is sent on, so no two are ever sent to the same one. Where shuttles that wait could lock each other in,
they wait at their own waiting place (``LineSpec.makes_room``).
"""
from __future__ import annotations

from types import SimpleNamespace
import xml.etree.ElementTree as ET

from .fbxml import (STD, Basic, Composite, Project, Simple, SubNet, arrange, connections, elem, fb, hide_connections,
                    publish, save, server, subapp, subscribe, wstr)
from .layout import Sizer, networks, place_new, relayout
from .library import ERRORS, SKILL_STATES, cat, lit, make_library, q, ua
from .linespec import ENDS, MOST, VALUES, LineSpec, LineStep, Pool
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
AT_HOME = "Home"                                    # what a shuttle's own waiting place is called
LAND, LEVITATE = "Land", "Levitate"                  # the shuttle set down where it stands, and lifted again
HOVER = 3.0                                         # mm: how high it floats (planar-controller's HOVER_Z_M)
JOBS = 100                                          # a job: the unit's number times this, and the step's number
V = [f"V{k}" for k in range(1, VALUES + 1)]         # the values of a step's skill, in the order of its parameters
R = [f"R{k}" for k in range(1, VALUES + 1)]         # its results, in their order; TRUE is 1

# What the pins of these types mean, for the IDE (modgen.pins).
PINS = {
    "TAKE": "Occupy the module and bring it to Execute", "GIVE": "Stop the module and let it go",
    "TAKEN": "It is taken, and takes part", "NOT_TAKEN": "It could not be taken: the line goes on without it",
    "GIVEN": "It is let go", "FAILED": "It did not work out: see ErrorID", "ALL": "Something said to every block of the line",
    "BACK": "A person has looked after it: it takes part again", "PUB": "What it says of itself has changed",
    "DONE": "Done", "Command": "Said to every block of the line: 1 abort, 2 reset",
    "Ready": "The module is held, in Execute and answers", "Connected": "The module answers",
    "Able": "It takes part: held, in Execute, nothing went wrong", "Unit": "The unit's number (counted on from batch to batch)",
    "Shuttle": "The shuttle standing there (0: none)",
    "Job": "The unit and the step, as one number", "ForJob": "The unit and the step, as one number", "ToldJob": "The job the answer is about",
    "Number": "The step's number in the process", "MakeRoom": "While it has to wait, the shuttle leaves the dock it is at for its waiting place",
    "HomeX": "The shuttle's waiting place, along the table (mm)", "HomeY": "The shuttle's waiting place, across the table (mm)",
    "HomeRz": "How it is turned there (degrees)", "Process": "The process the line carries out: the Process AAS it was made from",
    "LandPath": "The skill Land below MemberRoot", "LiftPath": "The skill Levitate below MemberRoot",
    "OnTable": "The shuttle is to stand on the table there, landed, not to float", "IsDown": "It stands on the table",
    "S_LAND": "Set the shuttle down", "S_LIFT": "Lift the shuttle", "TOUCHED": "It stands on the table", "LIFTED": "It floats again",
    "LAND_FAILED": "It could not be set down (LandError)", "LandError": "Why it could not be set down",
    "LIFT_FAILED": "It could not be lifted (LiftError)", "LiftError": "Why it could not be lifted", "GoDown": "Whether it is to land there",
    "Z": "How high it floats (mm)", "Value": "A result of the step before", "Least": "The least it may be", "Most": "The most it may be", "YES": "It is from Least to Most",
    "NO": "It is not", "GOT": "Its skill has ended, with these results", "HANDED": "The results as numbers",
    **{f"V{k}": f"Value of the skill's parameter {k}" for k in range(1, VALUES + 1)},
    **{f"{p}{k}": f"Result {k} of the skill (TRUE: 1)" for p in ("R", "Got") for k in range(1, VALUES + 1)},
    "Name": "Its name, and where it stands", "Pool": "The pool: the stations of one skill", "Seat": "Its place in the pool, 1 to 4",
    "Route": "The shuttle's number", "Endpoint": "The controller it is reached at: opc.tcp://<host>:<port>",
    "MemberRoot": "Its OPC UA folder there", "TakeTimeout": "How long taking it may take, homing included",
    "X": "Where a shuttle stands there, along the table (mm)", "Y": "Where a shuttle stands there, across the table (mm)",
    "Rz": "How the shuttle is turned there (degrees)", "Place": "The dock's name", "Session": "The session id of the caller",
    "Expected": "How many have to answer", "ONE": "One has answered", "Good": "Units that ended as they should",
    "Rejected": "Units taken off at the reject", "Lost": "Units left on a shuttle that a person has to look after",
    "Started": "Units begun", "Quantity": "How many units to make", "ToDo": "What the shuttle is to do: 1 make a unit, 2 go home",
    "Outcome": "How its last unit ended: 1 good, 2 rejected, 3 lost", "Making": "The unit it makes, or made last",
    "SET": "The batch's parameters are latched", "CHECK": "Is there a station for every skill?", "CHECKED": "Answer to CHECK",
    "OthersReady": "The pools asked before have a station", "AllReady": "They and this one have", "Waiting": "Shuttles that queue",
    "Stations": "Stations that take part", "GOOD": "The unit ended as it should", "REJECTED": "The unit was taken off at the reject",
    "LOST": "The unit cannot go on: a person has to look after its shuttle", "MAKE": "Begin with the unit",
    "GO_HOME": "Go to the waiting place", "HOME": "It stands at its waiting place", "KEEP_OUT": "Take the shuttle out: a person has to look at it",
    "GO": "Where the shuttle is to go", "MOVED": "The shuttle has arrived",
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
    "MOVE_FAILED": "The move failed (MoveError)", "Is": "0 out, 1 idle, 2 idle at its waiting place, 3 at work",
    "ORDER": "The pool has said something", "Run": "A shuttle stands at the dock: do the skill (FALSE: it is sent on)",
    "SkillError": "Why the skill failed", "Made": "Units it has worked on", "BEGIN": "Begin the batch", "ReadyToRun": "Every skill has a station", "Path": "Its OPC UA folder below UaRoot",
}
PIN_PATTERNS = {
    "FROM": "What shuttle {0} says", "TELLS": "What station {0} says", "Want": "Shuttle {0}: 0 nothing, 1 wants a station, 2 stands at the dock",
    "Unit": "Number {0}: the unit", "Able": "Station {0} takes part", "Phase": "Number {0}: 0 waiting or free, 1 granted or at work, 2 done, 3 failed, 4 not begun",
    "Job": "Shuttle {0}: the unit and the step, as one number", "Done": "Station {0}: the job it is at, or did last",
    "ToldJob": "Shuttle {0}: the job the answer is about", "ForJob": "Station {0}: the unit and the step, as one number",
    **{f"V{k}": f"Shuttle {{0}}: value of the skill's parameter {k}" for k in range(1, VALUES + 1)},
    **{f"Do{k}": f"Station {{0}}: value of the skill's parameter {k}" for k in range(1, VALUES + 1)},
    **{f"R{k}": f"Station {{0}}: result {k} of the skill" for k in range(1, VALUES + 1)},
    **{f"Got{k}": f"Shuttle {{0}}: result {k} of the skill" for k in range(1, VALUES + 1)}, "Error": "Number {0}: why it failed", "Name": "Station {0}: its name",
    "X": "Station {0}: its dock, along the table (mm)", "Y": "Station {0}: its dock, across the table (mm)",
    "Rz": "Station {0}: how a shuttle is turned at its dock (degrees)", "Told": "Shuttle {0}: 0 wait, 1 a station is yours, 2 done, 3 failed, 4 not begun",
    "Place": "Shuttle {0}: the station that is its own", "ToX": "Shuttle {0}: the dock, along the table (mm)",
    "ToY": "Shuttle {0}: the dock, across the table (mm)", "ToRz": "Shuttle {0}: how it is turned there (degrees)",
    "Why": "Shuttle {0}: why its step failed", "Run": "Station {0}: a shuttle is there, do your skill",
    "ForUnit": "Station {0}: with this unit", "ForShuttle": "Station {0}: on this shuttle", "Is": "Shuttle {0}: 0 out, 1 idle, 2 idle at its waiting place, 3 at work",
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
        self.station_ids()
        for pool in {p.skill: p for p in self.spec.pools}.values():
            self.station(pool)
        self.pool()
        self.step()
        self.check()
        self.park()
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
            "LINE_StationLogic", "A station of the line: takes its module and offers it to its pool (Able), runs the "
            "skill when a shuttle is at the dock (Run) and says how it went (Phase: 0 free, 1 at work, 2 done, 3 failed, 4 not begun) until the "
            "shuttle is sent on, or is there for its next job. After a failure, or when the module is lost, it is out of the line until BACK",
            {"TAKE": [], "GIVE": [], "BACK": [], "M_TAKEN": [], "M_GIVEN": [], "M_FAILED": ["MemberError"],
             "M_CHG": ["Ready", "Connected"], "ORDER": ["Run", "ForUnit", "ForShuttle", "ForJob"], "S_SUCCESS": [],
             "S_FAILURE": ["SkillError"], "ALL": ["Command"]},
            {"M_TAKE": [], "M_GIVE": [], "S_START": ["Unit"], "S_ABORT": [], "S_RESET": [], "TAKEN": [], "NOT_TAKEN": [], "GIVEN": [],
             "PUB": ["Able", "Phase", "Job", "ErrorID", "Unit", "Shuttle", "Made"], "OUT_CHG": ["IsOut"]},
            {"MemberError": "UINT", "Ready": "BOOL", "Connected": "BOOL", "Run": "BOOL", "ForUnit": "UDINT", "ForShuttle": "UINT",
             "ForJob": "UDINT", "SkillError": "UINT", "Command": "USINT"},
            {"Able": "BOOL", "Phase": "USINT", "Job": "UDINT", "ErrorID": "UINT", "Unit": "UDINT", "Shuttle": "UINT", "Made": "UDINT",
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
        b.state("Begin", f"Phase := {WORKS};\nUnit := ForUnit;\nShuttle := ForShuttle;\nJob := ForJob;", "PUB", ["S_START"])
        b.state("Working")
        b.state("Good", f"Phase := {PASSED_ON};\nMade := Made + 1;", "PUB")
        b.state("Bad", f"Phase := {WENT_WRONG};\nAble := FALSE;\nErrorID := SkillError;", "PUB")
        b.state("Ended")
        b.state("Cleared", f"Phase := {FREE};\nUnit := 0;\nShuttle := 0;\nIF NOT Ready THEN\n  Able := FALSE;\n"
                f"  IF ErrorID = 0 THEN\n    ErrorID := {e['ConnectionLost']};\n  END_IF;\nEND_IF;\nIsOut := NOT Able;", "PUB", ["OUT_CHG"])
        b.state("Fails", out + f"\nErrorID := {e['ConnectionLost']};", "PUB", ["OUT_CHG"])
        b.state("Out")
        b.state("Refuse", f"Phase := {NOT_BEGUN};\nJob := ForJob;", "PUB")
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
        b.trans("Ended", "Cleared", "ORDER[(NOT Run) OR (ForJob <> Job)]")      # what it says then brings the next order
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

    def station_ids(self):
        """LINE_StationIds: the same block in every station."""
        path = cat(lit("/Stations/"), "Name")
        here = cat("UaRoot", path)
        ids = {"IdDo": channel(lit("pool"), "Pool", lit("do"), "Seat"), "IdTells": channel(lit("pool"), "Pool", lit("tells"), "Seat"),
               "IdAll": channel(lit("all")), "Path": path,
               "IdPub": cat(lit("opc_ua[WRITE;"), *[t for i, v in enumerate(self.SHOWN)
                                                    for t in (here, lit(f"/{v}" + (";" if i < len(self.SHOWN) - 1 else "]")))])}
        self.ids("LINE_StationIds", "The channels and OPC UA folders of a station", ["Module", "UaRoot", "Name", "Pool", "Seat"], ids,
                 "Stations/Base")

    SHOWN = ("Able", "Phase", "ErrorID", "Unit", "Shuttle", "Made")

    def values(self, pool: Pool, params: dict, results: dict, counted: list[str]):
        """SV_<Skill>: from a step's numbers to the skill's parameters, and from its results to numbers."""
        def of(type_: str, number: str) -> str:
            return {"LREAL": number, "BOOL": f"{number} <> 0.0"}.get(type_, f"LREAL_TO_{type_}({number})")
        hand, take = [], []
        for v, (name, param) in zip(V, params.items()):
            code = f"P_{name} := {of(param.type, v)};"
            if name in counted:
                number = f"UDINT_TO_LREAL((Unit - 1) MOD Count_{name} + 1)"
                code = f"IF Count_{name} > 0 THEN\n  P_{name} := {of(param.type, number)};\nELSE\n  {code}\nEND_IF;"
            hand.append(code)
        for k, r in enumerate(R):
            name = list(results)[k] if k < len(results) else None
            if name is None:
                take.append(f"{r} := 0.0;")
            elif results[name].type == "BOOL":
                take.append(f"IF {name} THEN\n  {r} := 1.0;\nELSE\n  {r} := 0.0;\nEND_IF;")
            else:
                take.append(f"{r} := {name};")
        said = [f"{v} is {name}" for v, name in [*zip(V, params), *zip(R, results)]]
        counts = {f"Count_{c}": "UDINT" for c in counted}
        takes = [*V, *(["Unit"] if counted else [])]          # all four, used or not: they are one channel with the pool's (Wiring.check_channels)
        Simple(self.p, self.pkg, f"SV_{pool.skill}", f"What {pool.skill} gets for a unit, and what came out: " + (", ".join(said) or "nothing"),
               {"REQ": [*takes, *counts], "GOT": list(results)}, {"CNF": [f"P_{x}" for x in params], "HANDED": R},
               {**{v: "UDINT" if v == "Unit" else "LREAL" for v in takes}, **counts, **{n: r.type for n, r in results.items()}},
               {**{f"P_{x}": pr.type for x, pr in params.items()}, **{r: "LREAL" for r in R}},
               {"REQ": ("\n".join(hand) or ";", "CNF"), "GOT": ("\n".join(take), "HANDED")}, folder="Stations/Base").write()

    def station(self, pool: Pool):
        """SK_<Skill>, SV_<Skill> and ST_<Skill>: a skill, the values it takes and gives, and a station that does it."""
        name, spec = pool.skill, self.spec.modules[pool.stations[0]]
        its = self.spec.offered(pool.stations[0], name)
        params, results = its.parameters, {r: SimpleNamespace(**t) for r, t in self.spec.results(pool).items()}
        counted = self.spec.counted(name)
        make_member_call(self.p, self.pkg, name, SimpleNamespace(member=spec.module, skill=name, description=its.description, parameters=params,
                                                                 result_types=results), described(params))
        self.values(pool, params, results, counted)
        counts = {f"Count_{c}": "UDINT" for c in counted}
        iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Name": "WSTRING", "Pool": "WSTRING", "Seat": "WSTRING",
              "Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING", "TakeTimeout": ("TIME", "T#90s"), "X": "LREAL", "Y": "LREAL",
              "Rz": "LREAL", **counts}
        c = self.composite(f"ST_{name}", f"A station that does {name}: the module at Endpoint, held by the line, its skill run for each shuttle "
                           "at the dock (X, Y, Rz) with the values its step names. In its pool until its module is lost or its skill fails; then "
                           "out of it until somebody calls Return. Shown at Stations/<Name>",
                           {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": []},
                           {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": []}, iv, folder="Stations")
        c.fb("Ids", self.q("LINE_StationIds"))
        c.fb("Member", self.q("LINE_Member"))
        c.fb("Logic", self.q("LINE_StationLogic"))
        c.fb("Values", self.q(f"SV_{name}"))
        c.fb("Skill", self.q(f"SK_{name}"))
        do, tells = ("Run", "ForUnit", "ForShuttle", "ForJob"), ("Able", "Phase", "Job", "ErrorID")
        c.fb("FromPool", subscribe(len(do) + VALUES), QI="TRUE")
        c.fb("ToPool", publish(len(tells) + 4 + VALUES), QI="TRUE")
        c.da("Ids.IdDo", "FromPool.ID")
        c.da("Ids.IdTells", "ToPool.ID")
        c.ev("FromPool.IND", "Logic.ORDER")
        c.ev("Logic.PUB", "ToPool.REQ")
        for k, to in enumerate([*[f"Logic.{v}" for v in do], *[f"Values.{v}" for v in V]], 1):
            c.da(f"FromPool.RD_{k}", to)
        for k, at in enumerate([*[f"Logic.{v}" for v in tells], "Name", "X", "Y", "Rz", *[f"Values.{r}" for r in R]], 1):
            c.da(at, f"ToPool.SD_{k}")
        self.hear_all(c, "Logic")
        c.fb("PutBack", self.q("LINE_Return"))
        c.fb("PubUa", publish(len(self.SHOWN)))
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
        c.ev("Logic.S_START", "Values.REQ")
        if counted:
            c.da("Logic.Unit", "Values.Unit")
        for v in counts:
            c.da(v, f"Values.{v}")
        c.ev("Values.CNF", "Skill.START")
        for x in params:
            c.da(f"Values.P_{x}", f"Skill.{x}")
        c.ev("Logic.S_ABORT", "Skill.ABORT")
        c.ev("Logic.S_RESET", "Skill.RESET")
        c.ev("Skill.SUCCESS", "Values.GOT")
        for r in results:
            c.da(f"Skill.R_{r}", f"Values.{r}")
        c.ev("Values.HANDED", "Logic.S_SUCCESS")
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
        for k, v in enumerate(self.SHOWN, 1):
            c.da(f"Logic.{v}", f"PubUa.SD_{k}")
        for ev in ("TAKEN", "NOT_TAKEN", "GIVEN"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the station's channel names and OPC UA folders.",
              Member="The module that stands here: occupied and brought to Execute, stopped and let go.",
              Logic="Between the pool and the module: offers the station, runs the skill for the shuttle at the dock.",
              Skill=f"The module's skill {name}, run over OPC UA; its state is shown at Stations/<Name>/Skill.",
              Values="The step's numbers as the skill's parameters, and the skill's results as numbers.",
              FromPool="Hears from the pool: a shuttle with this unit stands at the dock, do this; or it is sent on.",
              ToPool="Tells the pool whether it takes part, what it is doing, where its dock is, and what came out.",
              PutBack="The method Stations/<Name>/Return: a person has looked after the module.",
              PubUa="Writes what the station is doing to OPC UA, below Stations/<Name>.")
        c.group("Working", "The module that stands here, and its skill", ["Member", "Logic", "Values", "Skill"], dy=4600)
        c.group("InTheLine", "The station's place in its pool; abort and reset", ["Ids", "FromPool", "ToPool", "All"])
        c.group("ForPeople", "What the station shows, and how it is taken back into the line", ["PutBack", "PubUa"])
        c.write()

    # ---------------------------------------------------------------------------------------- a pool

    def pool(self):
        """LINE_Pool: who gets which station of a skill."""
        n = SEATS
        asked = ("Want", "Unit", "Job", *V)
        routes = {f"FROM_{i}": [f"{v}_{i}" for v in asked] for i in n}
        stations = {f"TELLS_{j}": [f"{v}_{j}" for v in ("Able", "Phase", "Done", "Error", "Name", "X", "Y", "Rz", *R)] for j in n}
        got, does = [f"Got{k}" for k in range(1, VALUES + 1)], [f"Do{k}" for k in range(1, VALUES + 1)]
        types = {"Want": "USINT", "Unit": "UDINT", "Able": "BOOL", "Phase": "USINT", "Error": "UINT", "Name": "WSTRING", "X": "LREAL", "Y": "LREAL", "Rz": "LREAL", "Told": "USINT", "Place": "WSTRING", "ToX": "LREAL", "ToY": "LREAL",
                 "ToRz": "LREAL", "Why": "UINT", "Run": "BOOL", "ForUnit": "UDINT", "ForShuttle": "UINT",
                 **{v: "UDINT" for v in ("Job", "Done", "ToldJob", "ForJob")}, **{v: "LREAL" for v in (*V, *R, *got, *does)}}
        told = ("Told", "ToldJob", "Place", "ToX", "ToY", "ToRz", "Why", *got)
        do = ("Run", "ForUnit", "ForShuttle", "ForJob", *does)
        out = [f"{v}_{i}" for v in (*told, *do) for i in n]
        typed = lambda pins: {p: types[p.rpartition("_")[0]] for p in pins}  # noqa: E731
        kept = {f"{v}s": f"{types[v]}[{MOST}]" for v in (*asked, "Able", "Phase", "Done")}
        b = self.basic(
            "LINE_PoolLogic", "Shares the stations of a skill among the shuttles that ask for one: the shuttle that has waited longest gets the "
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
            *[f"{v}s[{i}] := {v}_{i};" for v in (*asked, "Able", "Phase", "Done") for i in n],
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
                f"Told_{i} := {WAITING};", f"ToldJob_{i} := Jobs[{i}];",
                f"CASE Has[{i}] OF",
                *[text for j in n for text in (
                    f"  {j}:", f"    Told_{i} := {GRANTED};", f"    Place_{i} := Name_{j};", f"    ToX_{i} := X_{j};",
                    f"    ToY_{i} := Y_{j};", f"    ToRz_{i} := Rz_{j};",
                    f"    IF (Wants[{i}] = {IS_THERE}) AND (Phases[{j}] >= {PASSED_ON}) AND (Dones[{j}] = Jobs[{i}]) THEN",
                    f"      Told_{i} := Phases[{j}];", f"      Why_{i} := Error_{j};", *[f"      {g}_{i} := {r}_{j};" for g, r in zip(got, R)],
                    "    END_IF;")],
                "END_CASE;"]] + [
            line for j in n for line in [
                f"(* To station {j} *)",
                f"ForShuttle_{j} := Holder[{j}];",
                f"Run_{j} := FALSE;",
                f"IF Holder[{j}] > 0 THEN",
                f"  Run_{j} := Wants[Holder[{j}]] = {IS_THERE};",
                f"  ForUnit_{j} := Units[Holder[{j}]];",
                f"  ForJob_{j} := Jobs[Holder[{j}]];",
                *[f"  {d}_{j} := {v}s[Holder[{j}]];" for d, v in zip(does, V)],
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

        here = cat("UaRoot", lit("/Pools/"), "Pool")
        ids = {**{f"IdFrom{i}": channel(lit("pool"), "Pool", lit("from"), lit(str(i))) for i in n},
               **{f"IdTo{i}": channel(lit("pool"), "Pool", lit("to"), lit(str(i))) for i in n},
               **{f"IdTells{j}": channel(lit("pool"), "Pool", lit("tells"), lit(str(j))) for j in n},
               **{f"IdDo{j}": channel(lit("pool"), "Pool", lit("do"), lit(str(j))) for j in n},
               "IdPub": cat(lit("opc_ua[WRITE;"), here, lit("/Stations;"), here, lit("/Waiting]"))}
        self.ids("LINE_PoolIds", "The channels of a pool: two for each shuttle, two for each station", ["Module", "UaRoot", "Pool"], ids)
        c = self.composite("LINE_Pool", "The pool of one skill: the shuttles that ask for it queue here, and its stations offer "
                           f"themselves here (up to {MOST} each). The longest waiting shuttle gets the next free station. Nothing is wired: "
                           "a station or a shuttle joins by naming the pool and its number. Shown at Pools/<Pool>",
                           {"INIT": (["Module", "UaRoot", "UaEnable", "Pool"], "EInit"), "CHECK": ["OthersReady"]},
                           {"INITO": ([], "EInit"), "CHECKED": ["AllReady"]},
                           {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Pool": "WSTRING", "OthersReady": ("BOOL", "TRUE")},
                           {"AllReady": "BOOL"})
        c.fb("Ids", self.q("LINE_PoolIds"))
        c.fb("Logic", self.q("LINE_PoolLogic"))
        for i in n:
            c.fb(f"FromShuttle{i}", subscribe(len(asked)), QI="TRUE")
            c.fb(f"ToShuttle{i}", publish(len(told)), QI="TRUE")
            c.da(f"Ids.IdFrom{i}", f"FromShuttle{i}.ID")
            c.da(f"Ids.IdTo{i}", f"ToShuttle{i}.ID")
            c.ev(f"FromShuttle{i}.IND", f"Logic.FROM_{i}")
            for k, v in enumerate(asked, 1):
                c.da(f"FromShuttle{i}.RD_{k}", f"Logic.{v}_{i}")
            c.ev("Logic.CHG", f"ToShuttle{i}.REQ")
            for k, v in enumerate(told, 1):
                c.da(f"Logic.{v}_{i}", f"ToShuttle{i}.SD_{k}")
        for j in n:
            c.fb(f"FromStation{j}", subscribe(len(stations[f"TELLS_{j}"])), QI="TRUE")
            c.fb(f"ToStation{j}", publish(len(do)), QI="TRUE")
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
              **{f"FromShuttle{i}": f"Shuttle {i}: it wants a station with these values, stands at it, or is sent on." for i in n},
              **{f"ToShuttle{i}": f"To shuttle {i}: which station is its own, how the skill ended and what came out." for i in n},
              **{f"FromStation{j}": f"Station {j}: whether it takes part, what it is doing, where its dock is, what came out." for j in n},
              **{f"ToStation{j}": f"To station {j}: which shuttle is its own, that it stands there, and what to do." for j in n})
        c.group("Sharing", "Who gets which station", ["Ids", "Logic", "PubUa"])
        c.group("Shuttles", "The shuttles that ask for this skill", [x for x in comm if "Shuttle" in x])
        c.group("StationsOfThePool", "The stations that do it", [x for x in comm if "Station" in x])
        c.write()

    # ---------------------------------------------------------------------------------------- a shuttle's route

    def step(self):
        """LINE_Step: one step on a shuttle's way."""
        b = self.basic(
            "LINE_StepLogic", "One step of a unit: ask the pool of its skill for a station, send the shuttle there, let the station work, and end "
            "as it ends. The station stays this shuttle's until the shuttle is sent on by the next step. A station that was out before it "
            "began is given back and another asked for. A step cut off half way (aborted, or the module lost) leaves the shuttle where it "
            "stands, LOST: nobody knows whether the module's tool is still in the unit. With MakeRoom the shuttle waits at its waiting place",
            {"START": ["ForUnit", "Number", "MakeRoom", "OnTable"], "TOLD": ["Answer", "ToldJob", "Place", "X", "Y", "Rz", "Why", *[f"Got{k}" for k in range(1, VALUES + 1)]],
             "SHUTTLE": ["Where", "Phase", "IsDown"], "ALL": ["Command"]},
            {"PUB": ["Want", "Unit", "Job"], "GO": ["GoPlace", "GoX", "GoY", "GoRz", "GoDown"], "DONE": R, "FAILED": ["ErrorID"], "LOST": []},
            {"ForUnit": "UDINT", "Number": "UDINT", "MakeRoom": "BOOL", "OnTable": "BOOL", "Answer": "USINT", "ToldJob": "UDINT", "Place": "WSTRING", "X": "LREAL",
             "Y": "LREAL", "Rz": "LREAL", "Why": "UINT", **{f"Got{k}": "LREAL" for k in range(1, VALUES + 1)}, "Where": "WSTRING", "Phase": "USINT",
             "IsDown": "BOOL", "Command": "USINT"},
            {"Want": "USINT", "Unit": "UDINT", "Job": "UDINT", "GoPlace": "WSTRING", "GoX": "LREAL", "GoY": "LREAL", "GoRz": "LREAL",
             "GoDown": "BOOL", "ErrorID": "UINT", **{r: "LREAL" for r in R}},
            {"Here": "WSTRING"})
        b.state("Idle")
        b.state("Ask", f'Want := {WANTS};\nUnit := ForUnit;\nJob := ForUnit * {JOBS} + Number;\nGoPlace := "";\nErrorID := 0;', "PUB")
        b.state("Asked")
        b.state("Look")
        b.state("Send", "GoPlace := Place;\nGoX := X;\nGoY := Y;\nGoRz := Rz;\nGoDown := OnTable;", "GO")
        b.state("Aside", f'GoPlace := "{AT_HOME}";\nGoDown := FALSE;', "GO")
        b.state("Arrive", f"Want := {IS_THERE};\nHere := Place;", "PUB")
        b.state("AtWork")
        b.state("Done", "\n".join(f"{r} := Got{k};" for k, r in enumerate(R, 1)), "DONE")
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
        b.trans("Look", "Asked", "ToldJob <> Job")                    # not the answer to this step yet
        b.trans("Look", "Arrive", f"(Answer = {GRANTED}) AND (Phase = {STANDS}) AND (Where = Place) AND (IsDown = OnTable)")
        b.trans("Look", "Send", f"(Answer = {GRANTED}) AND (GoPlace <> Place)")
        b.trans("Look", "Aside", f'MakeRoom AND (Answer = {WAITING}) AND (GoPlace <> "{AT_HOME}")')
        b.trans("Look", "Asked", "1")
        b.trans("Send", "Asked", "1")
        b.trans("Aside", "Asked", "1")
        b.trans("Arrive", "AtWork", "1")
        its = "(ToldJob = Job) AND "
        b.trans("AtWork", "Done", f"TOLD[{its}(Answer = {PASSED_ON})]")
        b.trans("AtWork", "CutOff", f"TOLD[{its}(Answer = {WENT_WRONG}) AND ((Why = {ERRORS['Interrupted']}) OR (Why = {ERRORS['ConnectionLost']}))]")
        b.trans("AtWork", "Failed", f"TOLD[{its}(Answer = {WENT_WRONG})]")
        b.trans("AtWork", "Ask", f"TOLD[{its}(Answer = {NOT_BEGUN})]")
        for s in ("Done", "Failed", "CutOff"):
            b.trans(s, "Stay", "1")
        b.trans("Stay", "Leave", "SHUTTLE[Where <> Here]")
        b.trans("Stay", "Idle", "TOLD[ToldJob <> Job]")               # the next step wants the same station: it is that one's now
        b.trans("Leave", "Idle", "1")
        b.trans("Lost", "Idle", "1")
        b.write()

        self.ids("LINE_StepIds", "The channels of a step: to and from its pool, to and from the shuttle", ["Module", "Pool", "Route"],
                 {"IdFrom": channel(lit("pool"), "Pool", lit("from"), "Route"), "IdTo": channel(lit("pool"), "Pool", lit("to"), "Route"),
                  "IdGo": channel(lit("shuttle"), "Route", lit("go")), "IdAt": channel(lit("shuttle"), "Route", lit("at")),
                  "IdAll": channel(lit("all"))})
        iv = {"Module": "WSTRING", "Pool": "WSTRING", "Route": "WSTRING", "Number": "UDINT", "MakeRoom": "BOOL", "OnTable": "BOOL", **{v: "LREAL" for v in V}, "Unit": "UDINT"}
        c = self.composite("LINE_Step", "One step on a shuttle's way through the line. START: it asks the pool of its skill for a "
                           "station, the shuttle goes there, the station works with the values V1 to V4. DONE: it is done, with the results R1 to R4; "
                           "FAILED: the skill failed, LOST: it was cut off, or the shuttle is out. The steps and the lines between them are the process",
                           {"INIT": (["Module", "Pool", "Route", "Number", "MakeRoom", "OnTable", *V], "EInit"), "START": ["Unit"]},
                           {"INITO": ([], "EInit"), "DONE": R, "FAILED": ["ErrorID"], "LOST": []}, iv, {**{r: "LREAL" for r in R}, "ErrorID": "UINT"})
        told = ("Answer", "ToldJob", "Place", "X", "Y", "Rz", "Why", *[f"Got{k}" for k in range(1, VALUES + 1)])
        c.fb("Ids", self.q("LINE_StepIds"))
        c.fb("Logic", self.q("LINE_StepLogic"))
        c.fb("FromPool", subscribe(len(told)), QI="TRUE")
        c.fb("ToPool", publish(3 + VALUES), QI="TRUE")
        c.fb("FromShuttle", subscribe(3), QI="TRUE")
        c.fb("ToShuttle", publish(5), QI="TRUE")
        self.hear_all(c, "Logic")
        c.chain("INIT", ["Ids", "FromPool", "ToPool", "FromShuttle", "ToShuttle", "All"], "INITO")
        for v in ("Module", "Pool", "Route"):
            c.da(v, f"Ids.{v}")
        c.ev("START", "Logic.START")
        c.da("Unit", "Logic.ForUnit")
        c.da("Number", "Logic.Number")
        c.da("MakeRoom", "Logic.MakeRoom")
        c.da("OnTable", "Logic.OnTable")
        for block, ident, ev, pins in (("FromPool", "IdTo", "TOLD", told), ("FromShuttle", "IdAt", "SHUTTLE", ("Where", "Phase", "IsDown"))):
            c.da(f"Ids.{ident}", f"{block}.ID")
            c.ev(f"{block}.IND", f"Logic.{ev}")
            for k, v in enumerate(pins, 1):
                c.da(f"{block}.RD_{k}", f"Logic.{v}")
        for block, ident, ev, pins in (("ToPool", "IdFrom", "PUB", ("Logic.Want", "Logic.Unit", "Logic.Job", *V)),
                                       ("ToShuttle", "IdGo", "GO", ("Logic.GoPlace", "Logic.GoX", "Logic.GoY", "Logic.GoRz", "Logic.GoDown"))):
            c.da(f"Ids.{ident}", f"{block}.ID")
            c.ev(f"Logic.{ev}", f"{block}.REQ")
            for k, v in enumerate(pins, 1):
                c.da(v, f"{block}.SD_{k}")
        for ev in ("DONE", "FAILED", "LOST"):
            c.ev(f"Logic.{ev}", ev)
        for v in (*R, "ErrorID"):
            c.da(f"Logic.{v}", v)
        c.say(Ids="Builds the channel names.", Logic="Ask, go, let work, stay until sent on.",
              ToPool="Tells the pool: a station is wanted with these values, the shuttle is there, the shuttle is sent on.",
              FromPool="Hears from the pool: which station, how its skill ended and what came out.",
              ToShuttle="Tells the shuttle where to go, and whether to land there.", FromShuttle="Hears where the shuttle stands, and whether it is out.")
        c.write()

    def check(self):
        """LINE_Check: a condition on what came out of a step."""
        b = self.basic("LINE_Check", "Where the way of a unit parts: YES when a result of the step before is from Least to Most, NO otherwise",
                       {"REQ": ["Value", "Least", "Most"]}, {"YES": [], "NO": []},
                       {"Value": "LREAL", "Least": ("LREAL", "-1.0E30"), "Most": ("LREAL", "1.0E30")}, {}, folder="Line")
        b.state("Wait")
        b.state("Yes", None, "YES")
        b.state("No", None, "NO")
        b.trans("Wait", "Yes", "REQ[(Value >= Least) AND (Value <= Most)]")
        b.trans("Wait", "No", "REQ")
        b.trans("Yes", "Wait", "1")
        b.trans("No", "Wait", "1")
        b.write()

    def park(self):
        """LINE_Park: a shuttle's way home."""
        b = self.basic("LINE_ParkLogic", "Sends the shuttle to its own waiting place and says when it stands there",
                       {"START": [], "SHUTTLE": ["Where", "Phase", "IsDown"], "ALL": ["Command"]},
                       {"GO": ["GoPlace", "GoX", "GoY", "GoRz", "GoDown"], "DONE": [], "LOST": []},
                       {"Where": "WSTRING", "Phase": "USINT", "IsDown": "BOOL", "Command": "USINT"},
                       {"GoPlace": "WSTRING", "GoX": "LREAL", "GoY": "LREAL", "GoRz": "LREAL", "GoDown": "BOOL"}, folder="Shuttles/Base")
        b.state("Idle")
        b.state("Send", f'GoPlace := "{AT_HOME}";\nGoX := 0.0;\nGoY := 0.0;\nGoRz := 0.0;\nGoDown := FALSE;', "GO")
        b.state("Going")
        b.state("Done", None, "DONE")
        b.state("Lost", None, "LOST")
        b.trans("Idle", "Send", "START")
        b.trans("Send", "Lost", f"Phase = {OUT}")
        b.trans("Send", "Going", "1")
        b.trans("Going", "Idle", f"ALL[Command = {ABORT}]")
        b.trans("Going", "Lost", f"SHUTTLE[Phase = {OUT}]")
        b.trans("Going", "Done", f'SHUTTLE[(Phase = {STANDS}) AND (Where = "{AT_HOME}") AND NOT IsDown]')
        b.trans("Done", "Idle", "1")
        b.trans("Lost", "Idle", "1")
        b.write()
        self.ids("LINE_ParkIds", "The channels to and from the shuttle", ["Module", "Route"],
                 {"IdGo": channel(lit("shuttle"), "Route", lit("go")), "IdAt": channel(lit("shuttle"), "Route", lit("at")), "IdAll": channel(lit("all"))},
                 "Shuttles/Base")
        iv = {"Module": "WSTRING", "Route": "WSTRING"}
        c = self.composite("LINE_Park", "START: the shuttle goes to its own waiting place. DONE: it stands there, LOST: it is out",
                           {"INIT": (list(iv), "EInit"), "START": []}, {"INITO": ([], "EInit"), "DONE": [], "LOST": []}, iv, folder="Shuttles")
        c.fb("Ids", self.q("LINE_ParkIds"))
        c.fb("Logic", self.q("LINE_ParkLogic"))
        c.fb("FromShuttle", subscribe(3), QI="TRUE")
        c.fb("ToShuttle", publish(5), QI="TRUE")
        self.hear_all(c, "Logic")
        c.chain("INIT", ["Ids", "FromShuttle", "ToShuttle", "All"], "INITO")
        for v in iv:
            c.da(v, f"Ids.{v}")
        c.ev("START", "Logic.START")
        c.da("Ids.IdAt", "FromShuttle.ID")
        c.ev("FromShuttle.IND", "Logic.SHUTTLE")
        c.da("FromShuttle.RD_1", "Logic.Where")
        c.da("FromShuttle.RD_2", "Logic.Phase")
        c.da("FromShuttle.RD_3", "Logic.IsDown")
        c.da("Ids.IdGo", "ToShuttle.ID")
        c.ev("Logic.GO", "ToShuttle.REQ")
        for k, v in enumerate(("GoPlace", "GoX", "GoY", "GoRz", "GoDown"), 1):
            c.da(f"Logic.{v}", f"ToShuttle.SD_{k}")
        for ev in ("DONE", "LOST"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the channel names.", Logic="Go, and say when it is there.", ToShuttle="Tells the shuttle to go home; it knows where that is.",
              FromShuttle="Hears where the shuttle stands, and whether it is out.")
        c.write()

    def shuttle(self):
        """LINE_Shuttle: one shuttle of the planar table."""
        e, d = ERRORS, self.table
        from .spec import Parameter

        move = SimpleNamespace(member="the planar table", skill=MOVE.name, description="Move the shuttle to a position on the table",
                               parameters={x: Parameter(default=0.0, unit="deg" if x == "Rz" else "mm") for x in MOVE.parameters},
                               result_types={})
        make_member_call(self.p, self.pkg, MOVE.name, move, "X, Y [mm], Rz [deg]", d)
        land = SimpleNamespace(member="the planar table", skill=LAND, description="Set the shuttle down where it stands", parameters={}, result_types={})
        lift = SimpleNamespace(member="the planar table", skill=LEVITATE, description="Lift the shuttle off the table",
                               parameters={"Z": Parameter(default=HOVER, unit="mm")}, result_types={})
        make_member_call(self.p, self.pkg, LAND, land, "", d)
        make_member_call(self.p, self.pkg, LEVITATE, lift, "Z [mm]", d)
        b = self.basic(
            "LINE_ShuttleLogic", "A shuttle: held by the line, moved to the dock it is told, says where it stands (Where; Phase: 0 out, 1 standing, "
            "2 on its way). Where it is to stand on the table (OnTable) it lands before it says that it is there, and it is lifted before it "
            "goes on. After a failed move, or when its unit cannot go on (KEEP_OUT), it is out of the line until BACK, "
            "through a stop and a reset too: only a person knows whether something still stands on it",
            {"TAKE": [], "GIVE": [], "BACK": [], "KEEP_OUT": [], "M_TAKEN": [], "M_GIVEN": [], "M_FAILED": ["MemberError"],
             "M_CHG": ["Ready", "Connected"], "GO": ["Place", "X", "Y", "Rz", "HomeX", "HomeY", "HomeRz", "OnTable"], "MOVED": [],
             "MOVE_FAILED": ["MoveError"], "TOUCHED": [], "LIFTED": [], "LAND_FAILED": ["LandError"], "LIFT_FAILED": ["LiftError"], "ALL": ["Command"]},
            {"M_TAKE": [], "M_GIVE": [], "S_START": ["ToX", "ToY", "ToRz"], "S_LAND": [], "S_LIFT": [], "S_ABORT": [], "S_RESET": [], "TAKEN": [], "NOT_TAKEN": [],
             "GIVEN": [], "PUB": ["Where", "Phase", "IsDown", "Going", "ErrorID"], "OUT_CHG": ["IsOut"]},
            {"MemberError": "UINT", "Ready": "BOOL", "Connected": "BOOL", "Place": "WSTRING", "X": "LREAL", "Y": "LREAL", "Rz": "LREAL",
             "HomeX": "LREAL", "HomeY": "LREAL", "HomeRz": "LREAL", "OnTable": "BOOL", "MoveError": "UINT", "LandError": "UINT", "LiftError": "UINT",
             "Command": "USINT"},
            {"Where": "WSTRING", "Phase": "USINT", "Going": "WSTRING", "ErrorID": "UINT", "ToX": "LREAL", "ToY": "LREAL", "ToRz": "LREAL",
             "IsDown": "BOOL", "IsOut": "BOOL"}, {"ForLine": "BOOL", "Kept": "BOOL"}, folder="Shuttles/Base")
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
        b.state("SetOff", f'Where := "";\nGoing := Place;\nIF Place = "{AT_HOME}" THEN\n  ToX := HomeX;\n  ToY := HomeY;\n  ToRz := HomeRz;\n'
                f'ELSE\n  ToX := X;\n  ToY := Y;\n  ToRz := Rz;\nEND_IF;\nPhase := {MOVES};', "PUB", ["S_START"])
        b.state("OnItsWay")
        b.state("Lower", f"Phase := {MOVES};\nIsDown := TRUE;", "PUB", ["S_LAND"])
        b.state("Lowering")
        b.state("Lift", f'IF Place <> Where THEN\n  Where := "";\nEND_IF;\nPhase := {MOVES};', "PUB", ["S_LIFT"])
        b.state("Lifting")
        b.state("Up", "IsDown := FALSE;")
        b.state("NotDown", out + "\nErrorID := LandError;", "PUB", ["OUT_CHG"])
        b.state("NotUp", out + "\nErrorID := LiftError;", "PUB", ["OUT_CHG"])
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
        waits = ("Off", "Taking", "Stands", "OnItsWay", "Lowering", "Lifting", "Out")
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
        b.trans("Stands", "Lift", "GO[IsDown AND ((Place <> Where) OR NOT OnTable)]")
        b.trans("Stands", "SetOff", "GO[Place <> Where]")
        b.trans("Stands", "Lower", "GO[OnTable AND NOT IsDown]")
        b.trans("Stands", "Say", "GO")                       # it stands there already
        b.trans("Say", "Stands", "1")
        b.trans("Stands", "Fails", "M_CHG[NOT Ready]")
        b.trans("SetOff", "OnItsWay", "1")
        b.trans("OnItsWay", "Lower", "MOVED[OnTable AND (Place = Going)]")
        b.trans("OnItsWay", "Arrived", "MOVED")
        b.trans("Lower", "Lowering", "1")
        b.trans("Lowering", "Arrived", "TOUCHED")
        b.trans("Lowering", "NotDown", "LAND_FAILED")
        b.trans("Lift", "Lifting", "1")
        b.trans("Lifting", "Up", "LIFTED")
        b.trans("Lifting", "NotUp", "LIFT_FAILED")
        b.trans("Up", "SetOff", "Place <> Where")
        b.trans("Up", "Arrived", "1")
        b.trans("OnItsWay", "Stuck", "MOVE_FAILED")
        b.trans("Arrived", "Lift", "(Place <> Going) AND IsDown")       # sent elsewhere meanwhile
        b.trans("Arrived", "SetOff", "Place <> Going")
        b.trans("Arrived", "Stands", "1")
        for s in ("Stuck", "NotDown", "NotUp", "Fails", "Keep", "Halt"):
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
        shown = ("Where", "Phase", "Going", "IsDown", "ErrorID")
        self.ids("LINE_ShuttleIds", "The channels and OPC UA folders of a shuttle", ["Module", "UaRoot", "Route"],
                 {"IdGo": channel(lit("shuttle"), "Route", lit("go")), "IdAt": channel(lit("shuttle"), "Route", lit("at")),
                  "IdAll": channel(lit("all")), "Name": cat(lit("Shuttle"), "Route"), "Path": path, "SkillPath": lit(d.path(f"/Skills/{MOVE.name}")),
                  "LandPath": lit(d.path(f"/Skills/{LAND}")), "LiftPath": lit(d.path(f"/Skills/{LEVITATE}")),
                  "IdPub": cat(lit("opc_ua[WRITE;"), *[t for i, v in enumerate(shown) for t in (here, lit(f"/{v}" + (";" if i < len(shown) - 1 else "]")))])},
                 "Shuttles/Base")
        iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Route": "WSTRING", "Endpoint": "WSTRING", "MemberRoot": "WSTRING",
              "TakeTimeout": ("TIME", "T#30s"), "HomeX": "LREAL", "HomeY": "LREAL", "HomeRz": "LREAL"}
        c = self.composite("LINE_Shuttle", "One shuttle of the planar table: held by the line and moved with its own skill MoveToPosition to "
                           "the dock a step names, or to its own waiting place (HomeX, HomeY, HomeRz). Out of the line after a failed move, or when its unit cannot go on, until "
                           "somebody calls Return. Shown at Shuttles/<Route>",
                           {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": [], "KEEP_OUT": []},
                           {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": [], "CHG": ["Phase"]}, iv,
                           {"Phase": "USINT"}, folder="Shuttles")
        c.fb("Ids", self.q("LINE_ShuttleIds"))
        c.fb("Member", d.q("TABLE_Member"))
        c.fb("Logic", self.q("LINE_ShuttleLogic"))
        c.fb("MoveTo", self.q(f"SK_{MOVE.name}"))
        c.fb("SetDown", self.q(f"SK_{LAND}"))
        c.fb("LiftUp", self.q(f"SK_{LEVITATE}"))
        c.da("Ids.SkillPath", "MoveTo.SkillPath")
        c.da("Ids.LandPath", "SetDown.SkillPath")
        c.da("Ids.LiftPath", "LiftUp.SkillPath")
        c.fb("FromStep", subscribe(5), QI="TRUE")
        c.fb("ToSteps", publish(3), QI="TRUE")
        self.hear_all(c, "Logic")
        c.fb("PutBack", self.q("LINE_Return"))
        c.fb("PubUa", publish(len(shown)))
        c.chain("INIT", ["Ids", "Member", "MoveTo", "SetDown", "LiftUp", "FromStep", "ToSteps", "All", "PutBack", "PubUa"], ["PubUa.REQ", "INITO"])
        for v in ("Module", "UaRoot", "Route"):
            c.da(v, f"Ids.{v}")
        for v in ("Module", "UaRoot", "UaEnable", "Endpoint", "MemberRoot", "TakeTimeout"):
            c.da(v, f"Member.{v}")
        c.da("Ids.Name", "Member.Name")
        moves = ("MoveTo", "SetDown", "LiftUp")
        for v in ("Endpoint", "MemberRoot"):
            c.da(v, *[f"{m}.{v}" for m in moves])
        c.da("Module", "Member.Session", *[f"{m}.MemberSession" for m in moves])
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
        for k, v in enumerate(("Place", "X", "Y", "Rz", "OnTable"), 1):
            c.da(f"FromStep.RD_{k}", f"Logic.{v}")
        for v in ("HomeX", "HomeY", "HomeRz"):
            c.da(v, f"Logic.{v}")
        c.da("Ids.IdAt", "ToSteps.ID")
        c.ev("Logic.PUB", "ToSteps.REQ", "PubUa.REQ")
        c.da("Logic.Where", "ToSteps.SD_1")
        c.da("Logic.Phase", "ToSteps.SD_2", "Phase")
        c.da("Logic.IsDown", "ToSteps.SD_3")
        c.ev("Logic.PUB", "CHG")
        c.ev("Logic.S_START", "MoveTo.START")
        for x in MOVE.parameters:
            c.da(f"Logic.To{x}", f"MoveTo.{x}")
        c.ev("Logic.S_LAND", "SetDown.START")
        c.ev("Logic.S_LIFT", "LiftUp.START")
        c.ev("SetDown.SUCCESS", "Logic.TOUCHED")
        c.ev("LiftUp.SUCCESS", "Logic.LIFTED")
        c.ev("Logic.S_ABORT", *[f"{m}.ABORT" for m in moves])
        c.ev("Logic.S_RESET", *[f"{m}.RESET" for m in moves])
        c.ev("MoveTo.SUCCESS", "Logic.MOVED")
        c.ev("MoveTo.FAILURE", "Logic.MOVE_FAILED")
        c.da("MoveTo.ErrorID", "Logic.MoveError")
        c.ev("SetDown.FAILURE", "Logic.LAND_FAILED")
        c.da("SetDown.ErrorID", "Logic.LandError")
        c.ev("LiftUp.FAILURE", "Logic.LIFT_FAILED")
        c.da("LiftUp.ErrorID", "Logic.LiftError")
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
              SetDown="The table's skill Land: the shuttle stands on the table, and what it carries on the module's support.",
              LiftUp="The table's skill Levitate, before the shuttle goes on.",
              FromStep="Hears from a step where to go.", ToSteps="Tells the steps where the shuttle stands, and whether it is out.",
              PutBack="The method Shuttles/<Route>/Return: a person has looked after the shuttle; nothing stands on it.",
              PubUa="Writes where the shuttle is to OPC UA, below Shuttles/<Route>.")
        c.group("Moving", "The shuttle at the table's controller, and its skill", ["Member", "Logic", "MoveTo", "SetDown", "LiftUp"], dy=4600)
        c.group("InTheLine", "Where it is told to go, and what it tells; abort and reset", ["Ids", "FromStep", "ToSteps", "All"])
        c.group("ForPeople", "What the shuttle shows, and how it is taken back into the line", ["PutBack", "PubUa"])
        c.write()

    def unit(self):
        """LINE_Unit: the head of a shuttle's route."""
        b = self.basic(
            "LINE_UnitLogic", "Begins a unit on this shuttle when the batch gives it one, or sends it home, and tells the batch how the "
            "unit ended. Is: 0 out, 1 idle, 2 idle at its waiting place, 3 at work; Outcome: 1 good, 2 rejected, 3 lost",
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

        counted = ("Started", "Good", "Rejected", "Lost", "Process")
        self.ids("LINE_BatchIds", "The channels of the batch: two for each shuttle, and the one every block hears", ["Module", "UaRoot"],
                 {**{f"IdFrom{i}": channel(lit("batch"), lit("from"), lit(str(i))) for i in n},
                  **{f"IdTo{i}": channel(lit("batch"), lit("to"), lit(str(i))) for i in n}, "IdAll": channel(lit("all")),
                  "IdPub": published(cat("UaRoot"), "Batch", counted)})
        c = self.composite("LINE_Batch", "A batch: gives each shuttle that is free the next unit until Quantity are begun, counts how they end, and "
                           "sends the shuttles home. HALT lets the units under way end first; ABORT and RESET go to every block of the line. "
                           "Shown at Batch/", {"INIT": (["Module", "UaRoot", "UaEnable", "Process"], "EInit"), "BEGIN": ["Quantity", "ReadyToRun"], "HALT": [],
                                               "ABORT": [], "RESET": []},
                           {"INITO": ([], "EInit"), "DONE": ["Good", "Rejected", "Lost"], "FAILED": ["ErrorID", "Good", "Rejected", "Lost"]},
                           {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Process": "WSTRING", "Quantity": "LREAL", "ReadyToRun": ("BOOL", "TRUE")},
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
        c.fb("PubUa", publish(len(counted)))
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
            c.da(v if v == "Process" else f"Logic.{v}", f"PubUa.SD_{k}")
        for ev in ("BEGIN", "HALT", "ABORT", "RESET"):
            c.ev(ev, f"Logic.{ev}")
        for v in ("Quantity", "ReadyToRun"):
            c.da(v, f"Logic.{v}")
        for v in ("ErrorID", "Good", "Rejected", "Lost"):
            c.da(f"Logic.{v}", v)
        for ev in ("DONE", "FAILED"):
            c.ev(f"Logic.{ev}", ev)
        c.say(Ids="Builds the channel names.", Logic="Hands the units out and counts them.", ToAll="Says abort and reset to every block of the line.",
              PubUa="Writes the counts, and which process is carried out, to OPC UA, below Batch/.",
              **{f"FromShuttle{i}": f"Shuttle {i}: whether it is free, and how its last unit ended." for i in n},
              **{f"ToShuttle{i}": f"To shuttle {i}: make this unit, or go home." for i in n})
        c.group("Batch", "The units still to make, and the counts", ["Ids", "Logic", "ToAll", "PubUa"])
        c.group("Shuttles", "Each shuttle: what it says, and what it is to do", comm)
        c.write()


# --------------------------------------------------------------------------------------------
# The application
# --------------------------------------------------------------------------------------------

PARK = "Park"                                       # a shuttle's way home
MAKE_BATCH = "MakeBatch"


def make_batch(net, spec: LineSpec, x, y):
    """The line's one skill, MakeBatch(Quantity): a module level skill as every module has them, with LINE_Batch where others
    have a sequence. Before it begins it asks every pool for a station (CHECK -> CHECKED)."""
    pkg, root, path = spec.package, spec.opcua_root, f"/Skills/{MAKE_BATCH}"
    params, results = {"Quantity": spec.quantity}, ("Good", "Rejected", "Lost")
    sub, inner = subapp(net, MAKE_BATCH, x, y, f"The line's skill: make a batch. A client calls Start(Session, Quantity) at {root}{path} "
                        "and gets the counts when the batch has ended",
                        {"INIT": ([], "EInit"), "CHECKED": []}, {"INITO": ([], "EInit"), "CHECK": []}, {"ReadyToRun": "BOOL"}, {})
    n = SubNet(inner)
    n.fb("Control", q("SKILL_Core"), Module=wstr(spec.line), UaRoot=wstr(root), UaPath=wstr(path), UaEnable="TRUE", Methods="TRUE",
         Holder=wstr(MAKE_BATCH), ReleaseAll="FALSE")
    start, go = start_method(n, params, {p: f"Par{p}" for p in params}, {"QI": "TRUE"},
                             {"QI": "TRUE", "ID": ua_literal("WRITE", [f"{root}{path}/Parameters/{p}" for p in params])}, defaults=True,
                             results=[f"Batch.{r}" for r in results])
    n.fb("Batch", f"{pkg}::LINE_Batch", Module=wstr(spec.line), UaRoot=wstr(root), UaEnable="TRUE", Process=wstr(spec.follows))
    n.fb("PubResults", publish(len(results)), QI="TRUE", ID=ua_literal("WRITE", [f"{root}{path}/Results/{r}" for r in results]))
    n.chain("INIT", ["Control", *start, "Batch", "PubResults"], "INITO")
    n.ev(go, "CHECK")
    n.ev("CHECKED", "Batch.BEGIN")
    n.da("ReadyToRun", "Batch.ReadyToRun")
    n.da("ParQuantity.Value", "Batch.Quantity")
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
          Batch="Hands the units out to the shuttles and counts them.", ParQuantity=f"The parameter Quantity: {spec.quantity.description}")
    n.group("Core", "The skill's state machine, as every skill has it", ["Control"])
    n.group("Start", "The Start method and the batch's parameters", start)
    n.group("Units", "The units, handed out and counted", ["Batch", "PubResults"])
    n.write()


def told_as_text(spec: LineSpec, step: LineStep) -> str:
    """A step in words: the comment on its block."""
    pool = spec.pool(step)
    counted = {c: spec.stations[s].counts[c] for s in pool.stations for c in spec.stations[s].counts}
    values = [f"{n} 1 to {counted[n]}, counted by the station" if n in counted
              else f"{n} {float(step.with_.get(n, p.default)):g}{f' {p.unit}' if p.unit else ''}" for n, p in spec.parameters(pool).items()]
    return (f"{step.skill} at {' or '.join(pool.stations)}" + (f" ({', '.join(values)})" if values else "")
            + ("; the shuttle lands for it" if step.landed else "") + (f"; carries out {step.refines}" if step.refines else "")
            + ("; while it waits, the shuttle stands at its waiting place" if step.step in spec.makes_room else "") + ".")


def make_route(net, spec: LineSpec, number: int, x, y, target: str):
    """A shuttle, and the process its units go through: a block for each step, a block for each condition, and the lines
    between them, the good way from left to right. A unit that cannot be taken off keeps its shuttle out of the line."""
    pkg, root = spec.package, spec.opcua_root
    route, name, way = wstr(str(number)), f"Shuttle{number}", [s.step for s in spec.way]
    home = list(spec.table.parking.values())[number - 1]
    _, inner = subapp(net, name, x, y, f"Shuttle {number} and the way of its units: " + " - ".join(way)
                      + (f" (the process {spec.follows})" if spec.follows else "") + ". Every shuttle has the same",
                      {"INIT": ([], "EInit"), "TAKE": [], "GIVE": []}, {"INITO": ([], "EInit"), "TAKEN": [], "NOT_TAKEN": [], "GIVEN": []})
    n = SubNet(inner)
    common = {"Module": wstr(spec.line), "Route": route}
    n.fb("Unit", f"{pkg}::LINE_Unit", **common, UaRoot=wstr(root), UaEnable="TRUE")
    ends = {end: f"Unit.{pin}" for end, pin in zip(ENDS, ("GOOD", "REJECTED"))}
    checks, room, says = {}, spec.makes_room, {}
    for k, step in enumerate(spec.process, 1):
        pool, at = spec.pool(step), step.step
        values = [step.with_.get(x, p.default) for x, p in spec.parameters(pool).items()]
        n.fb(at, f"{pkg}::LINE_Step", **common, Pool=wstr(pool.name), Number=str(k), MakeRoom="TRUE" if step.step in room else "FALSE",
             OnTable="TRUE" if step.landed else "FALSE",
             **{v: repr(float(x)) for v, x in zip(V, values)})
        n.da("Unit.Unit", f"{at}.Unit")
        n.ev(f"{at}.LOST", "Unit.LOST")
        n.ev(f"{at}.FAILED", f"{step.failed}.START" if step.failed else "Unit.LOST")
        says[at] = told_as_text(spec, step)
        # What comes next: the conditions are asked one after the other, the last outcome holds when none before it does.
        before, results = f"{at}.DONE", list(spec.results(pool))
        for how, outcome in step.outcomes.items():
            to = ends.get(outcome.next, f"{outcome.next}.START")
            if not outcome.conditional:
                n.ev(before, to)
                continue
            block = f"{at}_{how}"
            limits = {"Least": outcome.least, "Most": outcome.most}
            n.fb(block, f"{pkg}::LINE_Check", **{pin: repr(float(v)) for pin, v in limits.items() if v is not None})
            n.da(f"{at}.{R[results.index(outcome.result)]}", f"{block}.Value")
            n.ev(before, f"{block}.REQ")
            n.ev(f"{block}.YES", to)
            before = f"{block}.NO"
            checks.setdefault(at, []).append(block)
            says[block] = (f"{how}: is {outcome.result}" + (f" at least {outcome.least:g}" if outcome.least is not None else "")
                           + (" and" if None not in limits.values() else "") + (f" at most {outcome.most:g}" if outcome.most is not None else "")
                           + f"? Then {outcome.next}, otherwise {list(step.outcomes.values())[list(step.outcomes).index(how) + 1].next}.")
        if not step.outcomes:
            n.ev(before, ends.get(step.next, f"{step.next}.START"))
    n.fb(PARK, f"{pkg}::LINE_Park", **common)
    n.fb("Shuttle", f"{pkg}::LINE_Shuttle", **common, UaRoot=wstr(root), UaEnable="TRUE", Endpoint=wstr(spec.table.endpoints[target]),
         MemberRoot=wstr(f"{spec.table.root}{number}"), **{f"Home{k}": repr(float(v)) for k, v in zip(("X", "Y", "Rz"), home)})
    n.ev("Unit.MAKE", f"{spec.process[0].step}.START")
    n.ev("Unit.GO_HOME", f"{PARK}.START")
    n.ev(f"{PARK}.DONE", "Unit.HOME")
    n.ev(f"{PARK}.LOST", "Unit.LOST")
    n.ev("Unit.KEEP_OUT", "Shuttle.KEEP_OUT")
    n.ev("Shuttle.CHG", "Unit.SHUTTLE")
    n.da("Shuttle.Phase", "Unit.Phase")
    n.chain("INIT", ["Shuttle", *[s.step for s in spec.process], PARK, "Unit"], "INITO")
    for ev in ("TAKE", "GIVE"):
        n.ev(ev, f"Shuttle.{ev}")
    for ev in ("TAKEN", "NOT_TAKEN", "GIVEN"):
        n.ev(f"Shuttle.{ev}", ev)
    n.say(Unit="Where a unit begins (MAKE) and ends (GOOD, REJECTED, LOST); sends the shuttle home when there is none.",
          Shuttle="The shuttle itself: goes to the dock each step names.", **says,
          **{PARK: "To the shuttle's waiting place, when there is no unit to make."})
    shown = lambda names: [b for s in names for b in (s, *checks.get(s, []))]  # noqa: E731
    n.group("Process", "What happens to a unit when all goes well, from left to right. This drawing is the process"
            + (f" {spec.follows}" if spec.follows else "") + ": a step more is a block more", ["Unit", *shown(way)])
    n.group("Otherwise", "Off the way: for another outcome or a skill that failed, or without a unit; and the shuttle that carries it all",
            [*shown([s.step for s in spec.process if s.step not in way]), PARK, "Shuttle"])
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
    stations = []                                    # taken while Resetting and given back while Stopping, as the shuttles
    for pool in spec.pools:
        for seat, name in enumerate(pool.stations, 1):
            station = spec.stations[name]
            fb(net, name, f"{pkg}::ST_{pool.skill}", 0, 0, **level, Name=wstr(name), Pool=wstr(pool.name), Seat=wstr(str(seat)),
               Endpoint=wstr(station.endpoints[target]), MemberRoot=wstr(spec.modules[name].opcua_root), SkillPath=wstr(f"/Skills/{pool.skill}"),
               TakeTimeout=tlit(station.take_timeout), **{k: repr(float(v)) for k, v in zip(("X", "Y", "Rz"), station.dock)},
               **{f"Count_{x}": str(k) for x, k in station.counts.items()})
            say[name] = (f"The module {spec.modules[name].module} at {station.endpoints[target]}: does {pool.skill} at the dock "
                         f"{station.dock[0]:g}, {station.dock[1]:g} mm.")
            stations.append(name)
    pools = [f"Pool{p.name}" for p in spec.pools]
    for block, pool in zip(pools, spec.pools):
        fb(net, block, f"{pkg}::LINE_Pool", 0, 0, **level, Pool=wstr(pool.name))
        say[block] = f"{pool.skill}: its stations offer themselves here, the shuttles queue here; shown at {spec.opcua_root}/Pools/{pool.name}."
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
    for name in (*stations, *routes):
        events += [("Module.RUN_RESETTING", f"{name}.TAKE"), ("Module.RUN_STOPPING", f"{name}.GIVE"), (f"{name}.TAKEN", "AllTaken.ONE"),
                   (f"{name}.NOT_TAKEN", "AllTaken.ONE"), (f"{name}.GIVEN", "AllGiven.ONE")]
    events += [("AllTaken.DONE", "Module.RESETTING_DONE"), ("AllGiven.DONE", "Module.STOPPING_DONE")]
    # Is there a station for every skill? Asked from pool to pool, as a skill's parameters are checked.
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
        ("Pools", "One block per skill: shares its stations among the shuttles, the longest waiting first", pools, 5, 5000, 3000),
        ("Stations", "One block per module of the line, commanded over OPC UA. A second module for a skill is a block more", stations, 5, 5000, 3000)])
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
            if pin in ("MAKE", "DONE", "YES") and to in ("START", "REQ", "GOOD") and block and block != PARK:
                elem(conn, "Attribute", Name="Visible", Value="true")


def pin_comments(spec: LineSpec) -> dict[str, str]:
    """What the pins of the line's types mean, by their names."""
    from .pins import KINDS

    found = dict(PINS)
    for kind in ("MOD_Method", "MOD_Member", "SKILL_Member"):      # the table's dialect of them: TABLE_...
        found = {**KINDS[kind], **found}
    for stem, text in PIN_PATTERNS.items():
        found |= {f"{stem}_{i}": text.format(i) for i in SEATS}
    for params in ({"Quantity": spec.quantity}, *[spec.parameters(p) for p in spec.pools]):
        for name, p in params.items():
            text = f"Parameter {name}{f' {p.unit}' if p.unit else ''}{': ' + p.description if p.description else ''}"
            found.setdefault(name, text)
            found.setdefault(f"P_{name}", text)
            found.setdefault(f"Count_{name}", f"{name} counts the units, from 1 to this and again (0: the step says it)")
    for pool in spec.pools:
        for r in spec.results(pool):
            found.setdefault(r, f"Result {r} of {pool.skill}")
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
