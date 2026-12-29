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

from .fbxml import STD, Basic, Composite, Project, Simple, client, publish
from .library import (ALL_MODES, ERRORS, LIB, SKILL_STATES, STATES, cat, lit, q)

FOLDER = "Members"
# How often a member is asked: its module's state, and the skill it is running.
POLL, FOLLOW = "T#200ms", "T#100ms"
# Nothing heard for this long: the connection is lost. Longer than FORTE's try to connect to a controller that
# does not answer (5 s), which holds up the reading of the other members too.
LOST = "T#8s"
METHODS = ["Occupy", "Release", "Clear", "Reset", "Start", "Stop", "Abort"]


def remote(kind: str, *paths) -> str:
    """ST expression of an OPC UA ID at another controller: ``opc_ua[<kind>;<endpoint>#;<path>;...]``; each path an ST term."""
    terms = []
    for path in paths:
        terms += [lit(";"), path]
    return cat(lit(f"opc_ua[{kind};"), "Endpoint", lit("#"), *terms, lit("]"))


def make_method_call(p: Project):
    """MOD_MethodCall: a method of another module that takes a session and answers [Accepted, ErrorID]."""
    Simple(p, LIB, "MOD_MethodLatch", "The ID of a method at another controller; types what it answers",
           {"INIT": (["Endpoint", "Path"], "EInit"), "REQ": ["GotAnswer", "GotAccepted", "GotError"]},
           {"INITO": (["IdCall"], "EInit"), "CNF": ["Answered", "Accepted", "ErrorID"]},
           {"Endpoint": "WSTRING", "Path": "WSTRING", "GotAnswer": "BOOL", "GotAccepted": "BOOL", "GotError": "UINT"},
           {"IdCall": "WSTRING", "Answered": "BOOL", "Accepted": "BOOL", "ErrorID": "UINT"},
           {"INIT": (f"IdCall := {remote('CALL_METHOD', 'Path')};", "INITO"),
            "REQ": ("Answered := GotAnswer;\nAccepted := GotAnswer AND GotAccepted;\nErrorID := GotError;", "CNF")},
           folder=f"{FOLDER}/Base").write()
    c = Composite(p, LIB, "MOD_MethodCall", "Calls a method(Session) at Path of the controller Endpoint; CNF with Answered "
                  "(FALSE: no connection, or no answer within 5 s), Accepted and ErrorID",
                  {"INIT": (["Endpoint", "Path", "Session"], "EInit"), "CALL": ["Session"]},
                  {"INITO": ([], "EInit"), "CNF": ["Answered", "Accepted", "ErrorID"]},
                  {"Endpoint": "WSTRING", "Path": "WSTRING", "Session": "WSTRING"},
                  {"Answered": "BOOL", "Accepted": "BOOL", "ErrorID": "UINT"}, folder=f"{FOLDER}/Base")
    c.fb("Latch", q("MOD_MethodLatch"))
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


def make_member(p: Project):
    """MOD_Member and its logic."""
    e, s = ERRORS, STATES
    where = {"Occupy": "/Occupation/Occupy", "Release": "/Occupation/Release"}
    ids = {f"Path{m}": cat("MemberRoot", lit(where.get(m, f"/Module/{m}"))) for m in METHODS}
    ids["IdRead"] = remote("READ", cat("MemberRoot", lit("/Module/State")), cat("MemberRoot", lit("/Occupation/OccupiedBy")))
    here = cat("UaRoot", lit("/Members/"), "Name")
    ids["IdPub"] = cat(lit("opc_ua[WRITE;"), here, lit("/State;"), here, lit("/Connected;"), here, lit("/Ready]"))
    Simple(p, LIB, "MOD_MemberIds", "Where the member's methods and state are, and where they are published here",
           {"INIT": (["Name", "UaRoot", "Endpoint", "MemberRoot"], "EInit")}, {"INITO": (list(ids), "EInit")},
           {"Name": "WSTRING", "UaRoot": "WSTRING", "Endpoint": "WSTRING", "MemberRoot": "WSTRING"},
           {k: "WSTRING" for k in ids}, {"INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")},
           folder=f"{FOLDER}/Base").write()

    # Goal: 0 leave it, 1 take it, 2 give it back. Asked: the command this look at the member asks for.
    steps = {"Occupy": 1, "Clear": 2, "Reset": 3, "Start": 4, "Stop": 5, "Release": 6, "Abort": 7}
    taken, given, refused = 10, 11, 12
    aborting = f"(OwnState = {s['Aborting']}) OR (OwnState = {s['Aborted']})"
    look = (
        "Asked := 0;\nConnected := ReadOk;\n"
        "IF ReadOk THEN\n  State := MemberState;\n  Mine := MemberOwner = Session;\n"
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
    b = Basic(p, LIB, "MOD_MemberLogic",
              "Compares the member with where it should be (taken: occupied and in Execute; given back: stopped and free) "
              "each time it is read, and sends the next command. Taking it clears and resets it first where it needs that",
              {"INIT": (["Session"], "EInit"), "TAKE": [], "GIVE": [], "OWN": ["OwnState"],
               "READ_CNF": ["ReadOk", "MemberState", "MemberOwner"], "NOTHING_HEARD": [], "TOO_LONG": []},
              {"INITO": ([], "EInit"), "TAKEN": [], "GIVEN": [], "FAILED": ["ErrorID"], "PUB": ["State", "Connected", "Ready"],
               **{f"CALL_{m.upper()}": [] for m in METHODS},
               "NEXT": [], "HEARD": [], "LISTEN": [], "LIMIT_START": [], "LIMIT_STOP": []},
              {"Session": "WSTRING", "OwnState": "USINT", "ReadOk": "BOOL", "MemberState": "USINT", "MemberOwner": "WSTRING"},
              {"State": "USINT", "Connected": "BOOL", "Ready": "BOOL", "ErrorID": "UINT"},
              {"Goal": "USINT", "Asked": "USINT", "Mine": "BOOL", "Quiet": "BOOL"}, folder=f"{FOLDER}/Base")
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

    iv = {"Module": "WSTRING", "UaRoot": "WSTRING", "UaEnable": "BOOL", "Name": "WSTRING", "Endpoint": "WSTRING",
          "MemberRoot": "WSTRING", "Session": "WSTRING", "TakeTimeout": ("TIME", "T#90s")}
    c = Composite(p, LIB, "MOD_Member",
                  "A physical module that this software module commands over OPC UA: TAKE occupies it and brings it to "
                  "Execute -> TAKEN, GIVE stops it and frees it -> GIVEN, else FAILED(ErrorID) after TakeTimeout; aborted "
                  "with this module; State, Connected and Ready are published",
                  {"INIT": (list(iv), "EInit"), "TAKE": [], "GIVE": []},
                  {"INITO": ([], "EInit"), "TAKEN": [], "GIVEN": [], "FAILED": ["ErrorID"]}, iv, {"ErrorID": "UINT"},
                  folder=FOLDER)
    c.fb("Ids", q("MOD_MemberIds"))
    c.fb("Own", q("MOD_StateView"))
    c.fb("Read", client(0, 2), QI="TRUE")
    c.fb("Logic", q("MOD_MemberLogic"))
    for m in METHODS:
        c.fb(m, q("MOD_MethodCall"))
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
    c.group("Watching", "The member's state and owner, read again and again; this module's own state", ["Ids", "Own", "Read", "PollT", "SilenceT"])
    c.group("Deciding", "What the member needs next to be where it should be", ["Logic", "LimitT", "PubUa"])
    c.group("Commanding", "The member's own methods, called as any client calls them", METHODS)
    c.write()


def make_member_run(p: Project):
    """SKILL_Member and its logic: one run of a member's skill."""
    e, s = ERRORS, SKILL_STATES
    skill = cat("MemberRoot", "SkillPath")
    ids = {"IdStart": remote("CALL_METHOD", cat(skill, lit("/Start"))),
           "IdRead": remote("READ", cat(skill, lit("/State")), cat(skill, lit("/ErrorID"))),
           **{f"Path{m}": cat(skill, lit(f"/{m}")) for m in ("Stop", "Abort", "Reset")}}
    Simple(p, LIB, "SKILL_MemberIds", "Where a member's skill is",
           {"INIT": (["Endpoint", "MemberRoot", "SkillPath"], "EInit")}, {"INITO": (list(ids), "EInit")},
           {"Endpoint": "WSTRING", "MemberRoot": "WSTRING", "SkillPath": "WSTRING"}, {k: "WSTRING" for k in ids},
           {"INIT": ("\n".join(f"{k} := {v};" for k, v in ids.items()), "INITO")}, folder=f"{FOLDER}/Base").write()

    # Outcome: 0 still open, 1 succeeded, 2 failed. A run is over when its outcome is known and its Start was
    # answered or given up, so that an answer never arrives in the next run.
    b = Basic(p, LIB, "SKILL_MemberLogic",
              "One run of a member's skill: its Start called, its State followed until it has ended, Stop repeated "
              "while it runs on after a HALT; ends with the member's error, or ConnectionLost when nothing is heard",
              {"START": [], "HALT": [], "ABORT": [], "RESET": [], "ANSWERED": ["AnswerOk", "Accepted", "AnswerError"],
               "READ_CNF": ["ReadOk", "MemberState", "MemberError"], "GOT_RESULTS": ["ResultsOk"], "NOTHING_HEARD": []},
              {"CALL_START": [], "CALL_STOP": [], "CALL_ABORT": [], "CALL_RESET": [], "READ": [], "NEXT": [], "NEXT_STOP": [],
               "HEARD": [], "LISTEN": [], "GET_RESULTS": [], "DONE": [], "FAILED": ["ErrorID"]},
              {"AnswerOk": "BOOL", "Accepted": "BOOL", "AnswerError": "UINT", "ReadOk": "BOOL", "MemberState": "USINT",
               "MemberError": "UINT", "ResultsOk": "BOOL"}, {"ErrorID": "UINT"},
              {"Seen": "BOOL", "HasAnswer": "BOOL", "InTime": "BOOL", "Halting": "BOOL", "Outcome": "USINT"},
              folder=f"{FOLDER}/Base")
    active = f"(MemberState = {s['Running']}) OR (MemberState = {s['Stopping']})"
    b.state("Idle")
    b.state("Begin", "Seen := FALSE;\nHasAnswer := FALSE;\nInTime := FALSE;\nHalting := FALSE;\nOutcome := 0;\nErrorID := 0;",
            "CALL_START", ["READ", "HEARD", "LISTEN"])
    b.state("Running")
    b.state("Halt", "Halting := TRUE;", "CALL_STOP")
    b.state("Answer", "HasAnswer := TRUE;\nInTime := AnswerOk;\n"
            "IF AnswerOk AND Accepted AND (AnswerError = 0) THEN\n  Outcome := 1;\n"
            f"ELSIF AnswerOk THEN\n  Outcome := 2;\n  ErrorID := AnswerError;\n  IF ErrorID = 0 THEN\n    ErrorID := {e['NotReady']};\n  END_IF;\nEND_IF;")
    b.state("Follow", f"IF ReadOk AND ({active}) THEN\n  Seen := TRUE;\n"
            "ELSIF ReadOk AND (Outcome = 0) THEN\n  IF Seen THEN\n"
            f"    IF (MemberState = {s['Succeeded']}) OR ((MemberState = {s['Idle']}) AND (MemberError = 0)) THEN\n"
            f"      Outcome := 1;\n    ELSE\n      Outcome := 2;\n      ErrorID := MemberError;\n"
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
          "AnswerOk": "BOOL", "Accepted": "BOOL", "AnswerError": "UINT", "ResultsOk": ("BOOL", "TRUE")}
    c = Composite(p, LIB, "SKILL_Member",
                  "One run of a skill of a member module: START calls its Start (CALL_START, wired outside with its "
                  "parameters, answered at ANSWERED) and follows its State until it has ended -> DONE or FAILED(ErrorID); "
                  "GET_RESULTS asks for the results when the answer did not bring them",
                  {"INIT": (["Endpoint", "MemberRoot", "SkillPath", "Session"], "EInit"), "START": [], "HALT": [], "ABORT": [], "RESET": [],
                   "ANSWERED": ["AnswerOk", "Accepted", "AnswerError"], "GOT_RESULTS": ["ResultsOk"]},
                  {"INITO": (["IdStart"], "EInit"), "CALL_START": [], "GET_RESULTS": [], "DONE": [], "FAILED": ["ErrorID"]},
                  iv, {"IdStart": "WSTRING", "ErrorID": "UINT"}, folder=FOLDER)
    c.fb("Ids", q("SKILL_MemberIds"))
    c.fb("Read", client(0, 2), QI="TRUE")
    c.fb("Logic", q("SKILL_MemberLogic"))
    methods = ("Stop", "Abort", "Reset")
    for m in methods:
        c.fb(f"Ua{m}", q("MOD_MethodCall"))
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


def make_members(p: Project):
    """Every library type a combined module needs."""
    make_method_call(p)
    make_member(p)
    make_member_run(p)


def make_member_skill(p: Project, pkg: str, name: str, skill, described: str, start_method, published):
    """SK_<name>: a member's skill as a skill primitive: SKILL_Core and the Start method as in every primitive; instead of
    a contract and an equipment, a client that starts the member's skill with the parameters, and SKILL_Member.
    ``start_method`` and ``published`` are the module generator's."""
    params, results = skill.parameters, skill.result_types
    # SM_<name>: where its results are, here and at the member, and their types (a client's ANY output needs a typed input).
    base = cat("UaRoot", "UaPath")
    ids = {**({"IdParams": published(base, "Parameters", params)} if params else {}),
           **({"IdResults": published(base, "Results", results),
               "IdRead": remote("READ", *[cat("MemberRoot", "SkillPath", lit(f"/Results/{r}")) for r in results])} if results else {})}
    if ids:
        ua_in = ["UaRoot", "UaPath", *(["Endpoint", "MemberRoot", "SkillPath"] if results else [])]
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
    c.fb("Member", q("SKILL_Member"))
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
