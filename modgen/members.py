"""One software module out of several physical ones: the blocks a combined module commands its members with.

A combined module has no IO of its own for them. Each member keeps its own program on its own controller
and is commanded over OPC UA, as any client commands it: the combined module occupies it under its own name,
brings it to Execute, starts its skills and follows them. So nothing changes in the members, each still
guards its own equipment when the connection is lost, and the combined program runs on any controller.

MOD_Member  one member: TAKE occupies it and brings it to Execute, whatever state it is in; GIVE stops it and
            lets it go; when the combined module aborts, the member is aborted too. It compares the member's
            state with where it should be every POLL and sends the next command, instead of following a script.
SK_<Skill>  a skill of a member as a skill primitive of the combined module, with the same interface as
            every other: steps, parallel blocks and results work as with skills of its own.
SKILL_Member  one run of it, the same for all: starts the member's skill, follows its State and ends with it.

The member's Start answers when its run has ended (D9), but FORTE's client gives a call up after 5 s. The
answer is therefore taken when it comes and the member's State followed meanwhile; both are read, never pushed,
so a lost connection shows itself: nothing is heard for LOST, and the run fails with ConnectionLost (10).
"""
from __future__ import annotations

from dataclasses import dataclass

from .fbxml import STD, Basic, Composite, Project, Simple, client, publish
from .library import (ALL_MODES, ERRORS, LIB, SKILL_STATES, STATES, cat, lit, q)

FOLDER = "Members"
# How often a member is asked: its module's state, and the skill it is running.
POLL, FOLLOW = "T#200ms", "T#100ms"
# Nothing heard for this long: the connection is lost. Longer than FORTE's try to connect to a controller that
# does not answer (5 s), which holds up the reading of the other members too.
LOST = "T#8s"
METHODS = ["Occupy", "Release", "Clear", "Reset", "Start", "Stop", "Abort"]


@dataclass(frozen=True)
class Dialect:
    """How the controller of a member speaks: a member is asked and answered with exactly its types, and its nodes
    are in its namespace. ``MODULES`` is every module FORTE or modpy runs; the planar table's shuttles offer the same
    occupation, states and skills with other integer types (modgen.line)."""
    package: str = LIB
    module: str = "MOD"                    # what the names of the types begin with
    skill: str = "SKILL"
    state: str = "USINT"
    error: str = "UINT"
    namespace: str = ""                    # before each name of a path ("2:"); FORTE's own, 1, without it
    folder: str = FOLDER
    tells: bool = False                    # the member block gives Ready and Connected at each look (CHG)

    def q(self, name: str) -> str:
        return f"{self.package}::{name}"

    def path(self, path: str) -> str:
        """A path below the member, each name in its namespace."""
        return path.replace("/", f"/{self.namespace}")

    def as_state(self, value: str) -> str:
        return value if self.state == "USINT" else f"{self.state}_TO_USINT({value})"

    def as_error(self, value: str) -> str:
        return value if self.error == "UINT" else f"{self.error}_TO_UINT({value})"


MODULES = Dialect()


def remote(kind: str, *paths) -> str:
    """ST expression of an OPC UA ID at another controller: ``opc_ua[<kind>;<endpoint>#;<path>;...]``; each path an ST term."""
    terms = []
    for path in paths:
        terms += [lit(";"), path]
    return cat(lit(f"opc_ua[{kind};"), "Endpoint", lit("#"), *terms, lit("]"))


def make_method_call(p: Project, d: Dialect = MODULES):
    """MOD_MethodCall: a method of another module that takes a session and answers [Accepted, ErrorID]."""
    call, latch = f"{d.module}_MethodCall", f"{d.module}_MethodLatch"
    Simple(p, d.package, latch, "The ID of a method at another controller; types what it answers",
           {"INIT": (["Endpoint", "Path"], "EInit"), "REQ": ["GotAnswer", "GotAccepted", "GotError"]},
           {"INITO": (["IdCall"], "EInit"), "CNF": ["Answered", "Accepted", "ErrorID"]},
           {"Endpoint": "WSTRING", "Path": "WSTRING", "GotAnswer": "BOOL", "GotAccepted": "BOOL", "GotError": d.error},
           {"IdCall": "WSTRING", "Answered": "BOOL", "Accepted": "BOOL", "ErrorID": "UINT"},
           {"INIT": (f"IdCall := {remote('CALL_METHOD', 'Path')};", "INITO"),
            "REQ": (f"Answered := GotAnswer;\nAccepted := GotAnswer AND GotAccepted;\nErrorID := {d.as_error('GotError')};", "CNF")},
           folder=f"{d.folder}/Base").write()
    c = Composite(p, d.package, call, "Calls a method(Session) at Path of the controller Endpoint; CNF with Answered "
                  "(FALSE: no connection, or no answer within 5 s), Accepted and ErrorID",
                  {"INIT": (["Endpoint", "Path", "Session"], "EInit"), "CALL": ["Session"]},
                  {"INITO": ([], "EInit"), "CNF": ["Answered", "Accepted", "ErrorID"]},
                  {"Endpoint": "WSTRING", "Path": "WSTRING", "Session": "WSTRING"},
                  {"Answered": "BOOL", "Accepted": "BOOL", "ErrorID": "UINT"}, folder=f"{d.folder}/Base")
    c.fb("Latch", d.q(latch))
    c.fb("Remote", client(1, 2), QI="TRUE")
    c.chain("INIT", ["Latch", "Remote"], "INITO")
    c.da("Endpoint", "Latch.Endpoint")
    c.da("Path", "Latch.Path")
    c.da("Latch.IdCall", "Remote.ID")
    c.ev("CALL", "Remote.REQ")
    c.da("Session", "Remote.SD_1")
    c.ev("Remote.CNF", "Latch.REQ")
    for source, pin in (("QO", "GotAnswer"), ("RD_1", "GotAccepted"), ("RD_2", "GotError")):
        c.da(f"Remote.{source}", f"Latch.{pin}")
    c.ev("Latch.CNF", "CNF")
    for v in ("Answered", "Accepted", "ErrorID"):
        c.da(f"Latch.{v}", v)
    c.write()


def make_member(p: Project, d: Dialect = MODULES):
    """MOD_Member and its logic."""
    member = f"{d.module}_Member"
    e, s = ERRORS, STATES
    where = {"Occupy": "/Occupation/Occupy", "Release": "/Occupation/Release"}
    ids = {f"Path{m}": cat("MemberRoot", lit(d.path(where.get(m, f"/Module/{m}")))) for m in METHODS}
    ids["IdRead"] = remote("READ", cat("MemberRoot", lit(d.path("/Module/State"))), cat("MemberRoot", lit(d.path("/Occupation/OccupiedBy"))))
    here = cat("UaRoot", lit("/Members/"), "Name")
    ids["IdPub"] = cat(lit("opc_ua[WRITE;"), here, lit("/State;"), here, lit("/Connected;"), here, lit("/Ready]"))
    Simple(p, d.package, f"{member}Ids", "Where the member's methods and state are, and where they are published here",
           {"INIT": (["Name", "UaRoot", "Endpoint", "MemberRoot"], "EInit")}, {"INITO": (list(ids), "EInit")},
           {"Name": "WSTRING", "UaRoot": "WSTRING", "Endpoint": "WSTRING", "MemberRoot": "WSTRING"},
           {k: "WSTRING" for k in ids}, {"INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")},
           folder=f"{d.folder}/Base").write()

    # Goal: 0 leave it, 1 take it, 2 give it back. Asked: the command this look at the member asks for.
    steps = {"Occupy": 1, "Clear": 2, "Reset": 3, "Start": 4, "Stop": 5, "Release": 6, "Abort": 7}
    taken, given, refused = 10, 11, 12
    aborting = f"(OwnState = {s['Aborting']}) OR (OwnState = {s['Aborted']})"
    look = (
        "Asked := 0;\nConnected := ReadOk;\n"
        f"IF ReadOk THEN\n  State := {d.as_state('MemberState')};\n  Mine := MemberOwner = Session;\n"
        # What it holds while it is itself Stopped (after an abort, or a restart of its controller) is given back.
        f"  IF (Goal = 0) AND Mine AND (OwnState = {s['Stopped']}) THEN\n    Goal := 2;\n    Quiet := TRUE;\n  END_IF;\n"
        "  IF Goal = 1 THEN\n"
        f'    IF (MemberOwner <> "") AND NOT Mine THEN\n      Asked := {refused};\n'
        f"    ELSIF NOT Mine THEN\n      Asked := {steps['Occupy']};\n"
        f"    ELSIF State = {s['Aborted']} THEN\n      Asked := {steps['Clear']};\n"
        f"    ELSIF State = {s['Stopped']} THEN\n      Asked := {steps['Reset']};\n"
        f"    ELSIF State = {s['Idle']} THEN\n      Asked := {steps['Start']};\n"
        f"    ELSIF State = {s['Execute']} THEN\n      Asked := {taken};\n    END_IF;\n"
        "  ELSIF Goal = 2 THEN\n"
        f"    IF NOT Mine THEN\n      Asked := {given};\n"
        f"    ELSIF (State = {s['Stopped']}) OR (State = {s['Aborted']}) THEN\n      Asked := {steps['Release']};\n"
        f"    ELSIF (State = {s['Idle']}) OR (State = {s['Execute']}) OR (State = {s['Resetting']}) THEN\n"
        f"      Asked := {steps['Stop']};\n    END_IF;\n"
        # The module aborted while the member could not be reached.
        f"  ELSIF Mine AND ({aborting}) AND (State <> {s['Aborting']}) AND (State <> {s['Aborted']}) THEN\n"
        f"    Asked := {steps['Abort']};\n  END_IF;\nEND_IF;\n"
        f"Ready := Connected AND Mine AND (State = {s['Execute']});")
    b = Basic(p, d.package, f"{member}Logic",
              "Compares the member with where it should be (taken: occupied and in Execute; given back: stopped and free) "
              "each time it is read, and sends the next command. Taking it clears and resets it first where it needs that",
              {"INIT": (["Session"], "EInit"), "TAKE": [], "GIVE": [], "OWN": ["OwnState"],
               "READ_CNF": ["ReadOk", "MemberState", "MemberOwner"], "NOTHING_HEARD": [], "TOO_LONG": []},
              {"INITO": ([], "EInit"), "TAKEN": [], "GIVEN": [], "FAILED": ["ErrorID"], "PUB": ["State", "Connected", "Ready"],
               **{f"CALL_{m.upper()}": [] for m in METHODS},
               "NEXT": [], "HEARD": [], "LISTEN": [], "LIMIT_START": [], "LIMIT_STOP": []},
              {"Session": "WSTRING", "OwnState": "USINT", "ReadOk": "BOOL", "MemberState": d.state, "MemberOwner": "WSTRING"},
              {"State": "USINT", "Connected": "BOOL", "Ready": "BOOL", "ErrorID": "UINT"},
              {"Goal": "USINT", "Asked": "USINT", "Mine": "BOOL", "Quiet": "BOOL"}, folder=f"{d.folder}/Base")
    b.state("START")
    b.state("Init", None, "INITO", ["NEXT", "LISTEN"])
    b.state("Wait")
    b.state("Take", "Goal := 1;\nQuiet := FALSE;\nErrorID := 0;", "LIMIT_STOP", ["LIMIT_START"])
    b.state("Give", "Goal := 2;\nQuiet := FALSE;\nErrorID := 0;", "LIMIT_STOP", ["LIMIT_START"])
    b.state("Look", look, "PUB", ["NEXT"])
    b.state("Heard", None, "HEARD", ["LISTEN"])
    b.state("Decide")
    for m in METHODS:
        b.state(f"Do{m}", None, f"CALL_{m.upper()}")
    b.state("Taken", "Goal := 0;", "LIMIT_STOP", ["TAKEN"], algorithm="Reached")
    b.state("GivenBack", "Goal := 0;", "LIMIT_STOP", ["GIVEN"], algorithm="Reached")
    b.state("GivenQuietly", "Goal := 0;", "LIMIT_STOP", algorithm="Reached")
    b.state("Refused", f"Goal := 0;\nErrorID := {e['Busy']};", "LIMIT_STOP", ["FAILED"])
    b.state("TooLong", f"Goal := 0;\nIF Connected THEN\n  ErrorID := {e['Timeout']};\nELSE\n  ErrorID := {e['ConnectionLost']};\nEND_IF;",
            "FAILED")
    b.state("Silent", "Connected := FALSE;\nReady := FALSE;", "PUB", ["NEXT", "LISTEN"])
    b.state("OwnChange")
    b.state("AbortIt", "Goal := 0;", "LIMIT_STOP", ["CALL_ABORT"], algorithm="Reached")
    b.trans("START", "Init", "INIT")
    b.trans("Init", "Wait", "1")
    b.trans("Wait", "Take", "TAKE")
    b.trans("Wait", "Give", "GIVE")
    b.trans("Wait", "OwnChange", "OWN")
    b.trans("Wait", "Look", "READ_CNF")
    b.trans("Wait", "Silent", "NOTHING_HEARD")
    b.trans("Wait", "TooLong", "TOO_LONG[Goal <> 0]")
    for state in ("Take", "Give", "Silent", "TooLong", "Taken", "GivenBack", "GivenQuietly", "Refused", "AbortIt"):
        b.trans(state, "Wait", "1")
    b.trans("OwnChange", "AbortIt", f"Mine AND ({aborting})")
    b.trans("OwnChange", "Wait", "1")
    b.trans("Look", "Heard", "ReadOk")
    b.trans("Look", "Wait", "1")
    b.trans("Heard", "Decide", "1")
    for m, step in steps.items():
        b.trans("Decide", f"Do{m}", f"Asked = {step}")
        b.trans(f"Do{m}", "Wait", "1")
    b.trans("Decide", "Taken", f"Asked = {taken}")
    b.trans("Decide", "GivenQuietly", f"(Asked = {given}) AND Quiet")
    b.trans("Decide", "GivenBack", f"Asked = {given}")
    b.trans("Decide", "Refused", f"Asked = {refused}")
    b.trans("Decide", "Wait", "1")
    b.write()
    make_member_block(p, d)


def make_member_block(p: Project, d: Dialect = MODULES, package: str | None = None, name: str | None = None):
    """MOD_Member itself, out of the types ``make_member`` wrote. ``package``, ``name``: another block of the same types."""
    member = f"{d.module}_Member"
    iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Name": "WSTRING", "Endpoint": "WSTRING",
          "MemberRoot": "WSTRING", "Session": "WSTRING", "TakeTimeout": ("TIME", "T#90s")}
    looked = {"CHG": ["Ready", "Connected"]} if d.tells else {}
    c = Composite(p, package or d.package, name or member,
                  "A physical module that this software module commands over OPC UA: TAKE occupies it and brings it to "
                  "Execute -> TAKEN, GIVE stops it and frees it -> GIVEN, else FAILED(ErrorID) after TakeTimeout; aborted "
                  "with this module; State, Connected and Ready are published",
                  {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": []},
                  {"INITO": ([], "EInit"), "TAKEN": [], "GIVEN": [], "FAILED": ["ErrorID"], **looked}, iv,
                  {"ErrorID": "UINT", **({"Ready": "BOOL", "Connected": "BOOL"} if d.tells else {})}, folder=d.folder)
    c.fb("Ids", d.q(f"{member}Ids"))
    c.fb("Own", q("MOD_StateView"))
    c.fb("Read", client(0, 2), QI="TRUE")
    c.fb("Logic", d.q(f"{member}Logic"))
    for m in METHODS:
        c.fb(m, d.q(f"{d.module}_MethodCall"))
    c.fb("PubUa", publish(3))
    c.fb("PollT", STD["E_DELAY"], DT=POLL)
    c.fb("SilenceT", STD["E_DELAY"], DT=LOST)
    c.fb("LimitT", STD["E_DELAY"])
    c.chain("INIT", ["Ids", "Own", "PubUa", "Read", *METHODS, "Logic"], "INITO")
    c.da("Module", "Own.Module")
    for v in ("Name", "UaRoot", "Endpoint", "MemberRoot"):
        c.da(v, f"Ids.{v}")
    c.da("UaEnable", "PubUa.QI")
    c.da("Session", "Logic.Session", *[f"{m}.Session" for m in METHODS])
    c.da("TakeTimeout", "LimitT.DT")
    for m in METHODS:
        c.da("Endpoint", f"{m}.Endpoint")
        c.da(f"Ids.Path{m}", f"{m}.Path")
        c.ev(f"Logic.CALL_{m.upper()}", f"{m}.CALL")
    c.da("Ids.IdRead", "Read.ID")
    c.da("Ids.IdPub", "PubUa.ID")
    c.ev("Own.CHG", "Logic.OWN")
    c.da("Own.State", "Logic.OwnState")
    for ev in ("TAKE", "GIVE"):
        c.ev(ev, f"Logic.{ev}")
    c.ev("Read.CNF", "Logic.READ_CNF")
    for source, pin in (("QO", "ReadOk"), ("RD_1", "MemberState"), ("RD_2", "MemberOwner")):
        c.da(f"Read.{source}", f"Logic.{pin}")
    c.ev("Logic.NEXT", "PollT.START")
    c.ev("PollT.EO", "Read.REQ")
    c.ev("Logic.HEARD", "SilenceT.STOP")
    c.ev("Logic.LISTEN", "SilenceT.START")
    c.ev("SilenceT.EO", "Logic.NOTHING_HEARD")
    c.ev("Logic.LIMIT_START", "LimitT.START")
    c.ev("Logic.LIMIT_STOP", "LimitT.STOP")
    c.ev("LimitT.EO", "Logic.TOO_LONG")
    c.ev("Logic.PUB", "PubUa.REQ")
    for k, v in enumerate(("State", "Connected", "Ready"), 1):
        c.da(f"Logic.{v}", f"PubUa.SD_{k}")
    for ev in ("TAKEN", "GIVEN", "FAILED"):
        c.ev(f"Logic.{ev}", ev)
    c.da("Logic.ErrorID", "ErrorID")
    if d.tells:
        c.ev("Logic.PUB", "CHG")
        for v in looked["CHG"]:
            c.da(f"Logic.{v}", v)
    c.group("Watching", "The member's state and owner, read again and again; this module's own state", ["Ids", "Own", "Read", "PollT", "SilenceT"])
    c.group("Deciding", "What the member needs next to be where it should be", ["Logic", "LimitT", "PubUa"])
    c.group("Commanding", "The member's own methods, called as any client calls them", METHODS)
    c.write()


def make_member_run(p: Project, d: Dialect = MODULES):
    """SKILL_Member and its logic: one run of a member's skill."""
    run = f"{d.skill}_Member"
    e, s = ERRORS, SKILL_STATES
    skill = cat("MemberRoot", "SkillPath")
    ids = {"IdStart": remote("CALL_METHOD", cat(skill, lit(d.path("/Start")))),
           "IdRead": remote("READ", cat(skill, lit(d.path("/State"))), cat(skill, lit(d.path("/ErrorID")))),
           **{f"Path{m}": cat(skill, lit(d.path(f"/{m}"))) for m in ("Stop", "Abort", "Reset")}}
    Simple(p, d.package, f"{run}Ids", "Where a member's skill is",
           {"INIT": (["Endpoint", "MemberRoot", "SkillPath"], "EInit")}, {"INITO": (list(ids), "EInit")},
           {"Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING"}, {k: "WSTRING" for k in ids},
           {"INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")}, folder=f"{d.folder}/Base").write()

    # Outcome: 0 still open, 1 succeeded, 2 failed. A run is over when its outcome is known and its Start was
    # answered or given up, so that an answer never arrives in the next run.
    b = Basic(p, d.package, f"{run}Logic",
              "One run of a member's skill: its Start called, its State followed until it has ended, Stop repeated "
              "while it runs on after a HALT; ends with the member's error, or ConnectionLost when nothing is heard",
              {"START": [], "HALT": [], "ABORT": [], "RESET": [], "ANSWERED": ["AnswerOk", "Accepted", "AnswerError"],
               "READ_CNF": ["ReadOk", "MemberState", "MemberError"], "GOT_RESULTS": ["ResultsOk"], "NOTHING_HEARD": []},
              {"CALL_START": [], "CALL_STOP": [], "CALL_ABORT": [], "CALL_RESET": [], "READ": [], "NEXT": [], "NEXT_STOP": [],
               "HEARD": [], "LISTEN": [], "GET_RESULTS": [], "DONE": [], "FAILED": ["ErrorID"]},
              {"AnswerOk": "BOOL", "Accepted": "BOOL", "AnswerError": d.error, "ReadOk": "BOOL", "MemberState": d.state,
               "MemberError": d.error, "ResultsOk": "BOOL"}, {"ErrorID": "UINT"},
              {"Seen": "BOOL", "HasAnswer": "BOOL", "InTime": "BOOL", "Halting": "BOOL", "Outcome": "USINT"},
              folder=f"{d.folder}/Base")
    active = f"(MemberState = {s['Running']}) OR (MemberState = {s['Stopping']})"
    b.state("Idle")
    b.state("Begin", "Seen := FALSE;\nHasAnswer := FALSE;\nInTime := FALSE;\nHalting := FALSE;\nOutcome := 0;\nErrorID := 0;",
            "CALL_START", ["READ", "HEARD", "LISTEN"])
    b.state("Running")
    b.state("Halt", "Halting := TRUE;", "CALL_STOP")
    b.state("Answer", "HasAnswer := TRUE;\nInTime := AnswerOk;\n"
            "IF AnswerOk AND Accepted AND (AnswerError = 0) THEN\n  Outcome := 1;\n"
            f"ELSIF AnswerOk THEN\n  Outcome := 2;\n  ErrorID := {d.as_error('AnswerError')};\n  IF ErrorID = 0 THEN\n    ErrorID := {e['NotReady']};\n  END_IF;\nEND_IF;")
    b.state("Follow", f"IF ReadOk AND ({active}) THEN\n  Seen := TRUE;\n"
            "ELSIF ReadOk AND (Outcome = 0) THEN\n  IF Seen THEN\n"
            f"    IF (MemberState = {s['Succeeded']}) OR ((MemberState = {s['Idle']}) AND (MemberError = 0)) THEN\n"
            f"      Outcome := 1;\n    ELSE\n      Outcome := 2;\n      ErrorID := {d.as_error('MemberError')};\n"
            f"      IF ErrorID = 0 THEN\n        ErrorID := {e['Interrupted']};\n      END_IF;\n    END_IF;\n"
            f"  ELSIF HasAnswer THEN\n    Outcome := 2;\n    ErrorID := {e['ConnectionLost']};\n  END_IF;\nEND_IF;", "NEXT")
    b.state("Heard", None, "HEARD", ["LISTEN"])
    b.state("StopAgain", None, "CALL_STOP")
    b.state("Judge")
    b.state("Fetch", None, "GET_RESULTS")
    b.state("Fetching")
    b.state("Done", None, "NEXT_STOP", ["HEARD", "DONE"])
    b.state("Fail", None, "NEXT_STOP", ["HEARD", "FAILED"])
    b.state("Lost", f"ErrorID := {e['ConnectionLost']};", "NEXT_STOP", ["FAILED"])
    b.state("Abort", None, "CALL_ABORT", ["NEXT_STOP", "HEARD"])
    b.state("Reset", None, "CALL_RESET")
    b.trans("Idle", "Begin", "START")
    b.trans("Idle", "Reset", "RESET")
    b.trans("Begin", "Running", "1")
    b.trans("Running", "Abort", "ABORT")
    b.trans("Running", "Halt", "HALT")
    b.trans("Running", "Answer", "ANSWERED")
    b.trans("Running", "Follow", "READ_CNF")
    b.trans("Running", "Lost", "NOTHING_HEARD")
    b.trans("Halt", "Running", "1")
    b.trans("Answer", "Judge", "1")
    b.trans("Follow", "Heard", "ReadOk")
    b.trans("Follow", "Running", "1")
    b.trans("Heard", "StopAgain", f"Halting AND (MemberState = {s['Running']})")
    b.trans("Heard", "Judge", "1")
    b.trans("StopAgain", "Judge", "1")
    b.trans("Judge", "Done", "(Outcome = 1) AND HasAnswer AND InTime")       # the answer brought the results
    b.trans("Judge", "Fetch", "(Outcome = 1) AND HasAnswer")
    b.trans("Judge", "Fail", "(Outcome = 2) AND HasAnswer")
    b.trans("Judge", "Running", "1")
    b.trans("Fetch", "Fetching", "1")
    b.trans("Fetching", "Done", "GOT_RESULTS[ResultsOk]")
    b.trans("Fetching", "Lost", "GOT_RESULTS")
    b.trans("Fetching", "Lost", "NOTHING_HEARD")
    b.trans("Fetching", "Abort", "ABORT")
    for state in ("Done", "Fail", "Lost", "Abort", "Reset"):
        b.trans(state, "Idle", "1")
    b.write()

    iv = {"Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING", "Session": "WSTRING",
          "AnswerOk": "BOOL", "Accepted": "BOOL", "AnswerError": d.error, "ResultsOk": ("BOOL", "TRUE")}
    c = Composite(p, d.package, run,
                  "One run of a skill of a member module: START calls its Start (CALL_START, wired outside with its "
                  "parameters, answered at ANSWERED) and follows its State until it has ended -> DONE or FAILED(ErrorID); "
                  "GET_RESULTS asks for the results when the answer did not bring them",
                  {"INIT": (["Endpoint", "MemberRoot", "SkillPath", "Session"], "EInit"), "START": [], "HALT": [], "ABORT": [], "RESET": [],
                   "ANSWERED": ["AnswerOk", "Accepted", "AnswerError"], "GOT_RESULTS": ["ResultsOk"]},
                  {"INITO": (["IdStart"], "EInit"), "CALL_START": [], "GET_RESULTS": [], "DONE": [], "FAILED": ["ErrorID"]},
                  iv, {"IdStart": "WSTRING", "ErrorID": "UINT"}, folder=d.folder)
    c.fb("Ids", d.q(f"{run}Ids"))
    c.fb("Read", client(0, 2), QI="TRUE")
    c.fb("Logic", d.q(f"{run}Logic"))
    methods = ("Stop", "Abort", "Reset")
    for m in methods:
        c.fb(f"Ua{m}", d.q(f"{d.module}_MethodCall"))
    c.fb("PollT", STD["E_DELAY"], DT=FOLLOW)
    c.fb("SilenceT", STD["E_DELAY"], DT=LOST)
    c.chain("INIT", ["Ids", "Read", *[f"Ua{m}" for m in methods]], "INITO")
    for v in ("Endpoint", "MemberRoot", "SkillPath"):
        c.da(v, f"Ids.{v}")
    for m in methods:
        c.da("Endpoint", f"Ua{m}.Endpoint")
        c.da("Session", f"Ua{m}.Session")
        c.da(f"Ids.Path{m}", f"Ua{m}.Path")
        c.ev(f"Logic.CALL_{m.upper()}", f"Ua{m}.CALL")
    c.da("Ids.IdRead", "Read.ID")
    c.da("Ids.IdStart", "IdStart")
    for ev in ("START", "HALT", "ABORT", "RESET", "ANSWERED", "GOT_RESULTS"):
        c.ev(ev, f"Logic.{ev}")
    for v in ("AnswerOk", "Accepted", "AnswerError", "ResultsOk"):
        c.da(v, f"Logic.{v}")
    c.ev("Logic.READ", "Read.REQ")
    c.ev("Read.CNF", "Logic.READ_CNF")
    for source, pin in (("QO", "ReadOk"), ("RD_1", "MemberState"), ("RD_2", "MemberError")):
        c.da(f"Read.{source}", f"Logic.{pin}")
    c.ev("Logic.NEXT", "PollT.START")
    c.ev("Logic.NEXT_STOP", "PollT.STOP")
    c.ev("PollT.EO", "Read.REQ")
    c.ev("Logic.HEARD", "SilenceT.STOP")
    c.ev("Logic.LISTEN", "SilenceT.START")
    c.ev("SilenceT.EO", "Logic.NOTHING_HEARD")
    for ev in ("CALL_START", "GET_RESULTS", "DONE", "FAILED"):
        c.ev(f"Logic.{ev}", ev)
    c.da("Logic.ErrorID", "ErrorID")
    c.group("OneRun", "The run: the member's State and ErrorID read until the skill has ended", ["Ids", "Read", "Logic", "PollT", "SilenceT"])
    c.group("Commanding", "The member skill's Stop, Abort and Reset", [f"Ua{m}" for m in methods])
    c.write()


def make_members(p: Project, d: Dialect = MODULES):
    """Every library type a combined module needs."""
    make_method_call(p, d)
    make_member(p, d)
    make_member_run(p, d)


def make_contract(p: Project, pkg: str, name: str, skill, d: Dialect, published=None) -> bool:
    """SM_<name>: where a skill's results are, here and at the member, and their types (a client's ANY output needs a typed
    input); None is made when there is nothing to say. Without ``published`` nothing is shown here."""
    params, results = skill.parameters, skill.result_types
    base = cat("UaRoot", "UaPath")
    ids = {**({"IdParams": published(base, "Parameters", params)} if params and published else {}),
           **({"IdResults": published(base, "Results", results)} if results and published else {}),
           **({"IdRead": remote("READ", *[cat("MemberRoot", "SkillPath", lit(d.path(f"/Results/{r}"))) for r in results])} if results else {})}
    if ids:
        ua_in = [*(["UaRoot", "UaPath"] if published else []), *(["Endpoint", "MemberRoot", "SkillPath"] if results else [])]
        ei, eo, algorithms = {"INIT": (ua_in, "EInit")}, {"INITO": (list(ids), "EInit")}, {
            "INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")}
        iv, ov = {v: "WSTRING" for v in ua_in}, {i: "WSTRING" for i in ids}
        if results:
            ei |= {"ANSWERED": ["AnswerOk", *[f"A_{r}" for r in results]], "RECEIVED": [f"I_{r}" for r in results]}
            eo |= {"TOLD": [f"R_{r}" for r in results], "CNF": [f"R_{r}" for r in results]}
            iv |= {"AnswerOk": "BOOL", **{f"{x}_{r}": t.type for x in "AI" for r, t in results.items()}}
            ov |= {f"R_{r}": t.type for r, t in results.items()}
            algorithms |= {"ANSWERED": ("IF AnswerOk THEN\n" + "\n".join(f"  R_{r} := A_{r};" for r in results) + "\nEND_IF;", "TOLD"),
                           "RECEIVED": ("\n".join(f"R_{r} := I_{r};" for r in results), "CNF")}
        Simple(p, pkg, f"SM_{name}", f"{name}: where the parameters and results of {skill.member}'s {skill.skill} are, and its results",
               ei, eo, iv, ov, algorithms, folder="Skills/Contract").write()
    return bool(ids)


def at_member(c: Composite, results, ids: bool):
    """Wire SKILL_Member (Member), the client that calls Start (StartIt), the one that reads the results (Results) and
    SM_<name> (Contract): the same whoever starts the skill."""
    c.da("Member.IdStart", "StartIt.ID")
    c.ev("Member.CALL_START", "StartIt.REQ")
    c.da("StartIt.QO", "Member.AnswerOk", *(["Contract.AnswerOk"] if results else []))
    c.da("StartIt.RD_1", "Member.Accepted")
    c.da("StartIt.RD_2", "Member.AnswerError")
    if results:
        c.ev("StartIt.CNF", "Contract.ANSWERED")
        c.ev("Contract.TOLD", "Member.ANSWERED")
        c.da("Contract.IdRead", "Results.ID")
        c.ev("Member.GET_RESULTS", "Results.REQ")
        c.ev("Results.CNF", "Contract.RECEIVED")
        c.ev("Contract.CNF", "Member.GOT_RESULTS")
        c.da("Results.QO", "Member.ResultsOk")


def make_member_call(p: Project, pkg: str, name: str, skill, described: str, d: Dialect = MODULES):
    """SK_<name>: a member's skill run for a program that has a skill of its own around it (``modgen.line``): the client and
    SKILL_Member only. It has no state machine and no OPC UA of its own (the member has both) and is not counted as
    activity: the counter's channel keeps only its latest message, and several of these begin at the same moment."""
    params, results = skill.parameters, skill.result_types
    ids = make_contract(p, pkg, name, skill, d)
    iv = {**{v: "WSTRING" for v in ("Endpoint", "MemberRoot", "SkillPath", "MemberSession")},
          **{n: (pr.type, pr.literal()) for n, pr in params.items()}}
    c = Composite(p, pkg, f"SK_{name}", f"The skill {skill.skill} of {skill.member}, run there: {skill.description or name} "
                  f"(parameters: {described or 'none'}). START calls it and follows it until it has ended -> SUCCESS or FAILURE(ErrorID): the "
                  "member's error, or 10 ConnectionLost; RESET after the member's skill was aborted",
                  {"INIT": (["Endpoint", "MemberRoot", "SkillPath", "MemberSession"], "EInit"), "START": list(params), "HALT": [], "ABORT": [],
                   "RESET": []}, {"INITO": ([], "EInit"), "SUCCESS": [f"R_{r}" for r in results], "FAILURE": ["ErrorID"]}, iv,
                  {"ErrorID": "UINT", **{f"R_{r}": t.type for r, t in results.items()}}, folder="Skills")
    if ids:
        c.fb("Contract", f"{pkg}::SM_{name}")
    c.fb("Member", d.q(f"{d.skill}_Member"))
    c.fb("StartIt", client(1 + len(params), 2 + len(results)), QI="TRUE")
    if results:
        c.fb("Results", client(0, len(results)), QI="TRUE")
    c.chain("INIT", [*(["Contract"] if ids else []), "Member", "StartIt", *(["Results"] if results else [])], "INITO")
    for v in ("Endpoint", "MemberRoot", "SkillPath"):
        c.da(v, f"Member.{v}", *([f"Contract.{v}"] if results else []))
    c.da("MemberSession", "Member.Session", "StartIt.SD_1")
    for k, x in enumerate(params, 2):
        c.da(x, f"StartIt.SD_{k}")
    for ev in ("START", "HALT", "ABORT", "RESET"):
        c.ev(ev, f"Member.{ev}")
    at_member(c, results, ids)
    if results:
        for k, r in enumerate(results, 1):
            c.da(f"StartIt.RD_{k + 2}", f"Contract.A_{r}")
            c.da(f"Results.RD_{k}", f"Contract.I_{r}")
            c.da(f"Contract.R_{r}", f"R_{r}")
    else:
        c.ev("StartIt.CNF", "Member.ANSWERED")
        c.ev("Member.GET_RESULTS", "Member.GOT_RESULTS")
    c.ev("Member.DONE", "SUCCESS")
    c.ev("Member.FAILED", "FAILURE")
    c.da("Member.ErrorID", "ErrorID")
    c.say(StartIt="Calls the skill's Start with this run's values; it is answered when the skill has ended, with its results.",
          Member="Follows the skill's State meanwhile, so that a lost connection is noticed.",
          **({"Contract": "Where the results are, and their types."} if ids else {}),
          **({"Results": "Reads the results when the answer to Start did not bring them."} if results else {}))
    c.write()


def make_member_skill(p: Project, pkg: str, name: str, skill, described: str, start_method, published,
                      d: Dialect = MODULES):
    """SK_<name>: a member's skill as a skill primitive: SKILL_Core and the Start method as in every primitive; instead of
    a contract and an equipment, a client that starts the member's skill with the parameters, and SKILL_Member.
    ``start_method`` and ``published`` are the module generator's."""
    params, results = skill.parameters, skill.result_types
    ids = make_contract(p, pkg, name, skill, d, published)
    iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaPath": "WSTRING", "UaEnable": "BOOL", "Methods": "BOOL",
          "Modes": ("USINT", str(ALL_MODES)), "Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING",
          "MemberSession": "WSTRING", **{n: (pr.type, pr.literal()) for n, pr in params.items()}}
    ov = {"State": "USINT", "ErrorID": "UINT", **{f"R_{r}": t.type for r, t in results.items()}}
    c = Composite(p, pkg, f"SK_{name}", f"Skill primitive {name}, carried out by the member {skill.member} ({skill.skill}): "
                  f"{skill.description or name} (parameters: {described}). OPC UA and events as every skill primitive; ErrorID "
                  "is the member's, or 10 ConnectionLost",
                  {"INIT": (list(iv), "EInit"), "START": list(params), "HALT": [], "ABORT": [], "RESET": []},
                  {"INITO": ([], "EInit"), "SUCCESS": [f"R_{r}" for r in results], "FAILURE": ["ErrorID"]}, iv, ov, folder="Skills")
    c.fb("Control", q("SKILL_Core"))
    if ids:
        c.fb("Contract", f"{pkg}::SM_{name}")
    start, go = start_method(c, params, {x: f"Par_{x}" for x in params}, {}, {}, defaults=False,
                             results=[f"Contract.R_{r}" for r in results])
    c.fb("Member", d.q(f"{d.skill}_Member"))
    c.fb("StartIt", client(1 + len(params), 2 + len(results)), QI="TRUE")
    if results:
        c.fb("Results", client(0, len(results)), QI="TRUE")
        c.fb("PubResults", publish(len(results)))
    c.chain("INIT", ["Control", *(["Contract"] if ids else []), *start, "Member", "StartIt",
                     *(["Results", "PubResults"] if results else [])], "INITO")
    for v in ("Module", "UaRoot", "UaPath", "UaEnable", "Methods", "Modes"):
        c.da(v, f"Control.{v}")
    c.da("Methods", "UaStart.QI")
    for ev in ("START", "HALT", "ABORT", "RESET"):
        c.ev(ev, f"Control.{ev}")
    c.ev("Control.SUCCESS", "SUCCESS")
    c.ev("Control.FAILURE", "FAILURE")
    c.da("Control.State", "State")
    c.da("Control.ErrorID", "ErrorID")
    for v in ("Endpoint", "MemberRoot", "SkillPath"):
        c.da(v, f"Member.{v}", *([f"Contract.{v}"] if results else []))
    c.da("MemberSession", "Member.Session", "StartIt.SD_1")
    if ids:
        c.da("UaRoot", "Contract.UaRoot")
        c.da("UaPath", "Contract.UaPath")
    if params:
        c.da("UaEnable", "PubParams.QI")
        c.da("Contract.IdParams", "PubParams.ID")
    for k, x in enumerate(params, 2):
        c.da(x, f"Par_{x}.Default")
        c.da(f"Par_{x}.Value", f"StartIt.SD_{k}")
    c.ev(go, "Member.START")
    c.ev("Control.HALT_SEQ", "Member.HALT")
    c.ev("Control.ABORT_SEQ", "Member.ABORT")
    c.ev("Control.RESET_SEQ", "Member.RESET")
    c.ev("Control.RUN_STOPPING", "Control.STOPPING_DONE")          # the member's skill has its own stop procedure
    at_member(c, results, ids)
    if results:
        c.da("UaEnable", "PubResults.QI")
        c.da("Contract.IdResults", "PubResults.ID")
        c.ev("Member.DONE", "PubResults.REQ")
        for k, r in enumerate(results, 1):
            c.da(f"StartIt.RD_{k + 2}", f"Contract.A_{r}")
            c.da(f"Results.RD_{k}", f"Contract.I_{r}")
            c.da(f"Contract.R_{r}", f"PubResults.SD_{k}", f"R_{r}")
    else:
        c.ev("StartIt.CNF", "Member.ANSWERED")
        c.ev("Member.GET_RESULTS", "Member.GOT_RESULTS")
    c.ev("Member.DONE", "Control.EXECUTE_DONE")
    c.ev("Member.FAILED", "Control.EXECUTE_FAILED")
    c.da("Member.ErrorID", "Control.ExecuteError")
    c.group("SkillControl", "State machine and OPC UA: Start(Session, parameters) with the range check, Stop, Abort, "
            "Reset; State, parameters and results published", ["Control", *start, "PubResults"], dy=4600)
    c.group("AtTheMember", "The member's skill: started with this run's values, followed until it has ended, its results fetched",
            ["Contract", "Member", "StartIt", "Results"], dx=7000, dy=4600)
    c.write()
