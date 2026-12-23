"""modsync offline: compare a running program with its module spec, push changes.

FORTE is replaced by FakeForte, which answers the management requests from a program
(instances, connections, values), the way FORTE 3.3 answers them (tests/test_modsync_live.py).
"""
from pathlib import Path

import pytest
import yaml

from iec61499_mgmt.bootfile import boot_file, deployment
from iec61499_mgmt.protocol import ManagementError, ProtocolError, Response
from iec61499_mgmt.sysfile import FlatApplication, load_application
from modgen import SPECS, library_specs, load, specs, system_file
from modgen.library import STATES
from modgen.module import app_name
from modgen.spec import ModuleSpec
from modsync import sync
from modsync.compare import Candidate, expected, expected_values, same
from modsync.device import literal, read_structure
from modsync.sync import MODULE_STATE, OCCUPIED, Refused, candidates, inspect, push, watch

FILLING = SPECS / "filling.yaml"


def response(**kw):
    return Response(request_id="1", reason=None, raw="", **{"fbs": [], "connections": [], "types": [], **kw})


class FakeForte:
    """Answers QUERY, READ and WRITE from a program as FORTE would (strings read back unquoted)."""

    def __init__(self, cand: Candidate, state="Stopped", occupied=False, lacking=()):
        app, self.spec = cand.app, cand.spec
        self.fbs = dict(app.fbs)
        self.connections = set(app.event_connections + app.data_connections)
        self.values = {p: literal(v) if v.startswith(("'", '"')) else v
                       for p, v in expected_values(cand.spec, app).items()}
        self.values[MODULE_STATE] = str(STATES[state])
        self.values[OCCUPIED] = "TRUE" if occupied else "FALSE"
        # As FORTE: booted, every instance runs and every skill's OPC UA method is open (QO).
        self.status = {n: "RUNNING" for n in self.fbs}
        self.values.update({f"{n}.QO": "TRUE" for n in self.fbs if n.endswith(".UaStart")})
        self.lacking = set(lacking)
        self.writes, self.started, self.triggered = [], [], []

    def execute(self, c):
        if c.op == "query_fbs":
            return response(fbs=[{"Name": "START", "Type": "iec61499::events::E_RESTART", "Status": "RUNNING"}]
                            + [{"Name": n, "Type": t, "Status": self.status.get(n, "RUNNING")} for n, t in self.fbs.items()])
        if c.op == "query_connections":
            return response(connections=[{"Source": s, "Destination": d} for s, d in sorted(self.connections)])
        if c.op == "query_type":
            return response(types=[] if c.type in self.lacking else [{"Name": f"{c.type}#v2:SHA3-512:{len(c.type)}"}])
        if c.op == "read":
            if c.source not in self.values:
                raise ManagementError(Response(request_id="1", reason="NO_SUCH_OBJECT", raw="", fbs=[],
                                               connections=[], types=[]))
            return response(connections=[{"Source": c.source, "Destination": self.values[c.source]}])
        if c.op == "write" and c.value == "$e":
            self.triggered.append(c.destination)
            # The INIT chain from there opens the OPC UA method of its skill, if that instance runs.
            skill = c.destination.rpartition(".")[0].rpartition(".")[0]
            for n in self.fbs:
                if n == f"{skill}.UaStart" and self.status.get(n) == "RUNNING":
                    self.values[f"{n}.QO"] = "TRUE"
        elif c.op == "write":
            self.writes.append((c.destination, c.value))
            self.values[c.destination] = literal(c.value) if c.value.startswith(("'", '"')) else c.value
        elif c.op == "create_fb":
            if c.name in self.fbs:                     # FORTE refuses a name it has
                raise ManagementError(Response(request_id="1", reason="INVALID_STATE", raw="", fbs=[],
                                               connections=[], types=[]))
            self.fbs[c.name] = c.type
            self.status[c.name] = "IDLE"               # created, not started
            # FORTE starts an instance with its type's initial values, here the skills' parameter defaults.
            self.values.update(expected_values(self.spec, FlatApplication(fbs={c.name: c.type})))
            if c.name.endswith(".UaStart"):
                self.values[f"{c.name}.QO"] = "FALSE"
        elif c.op == "connect":
            self.connections.add((c.source, c.destination))
        elif c.op == "disconnect":
            self.connections.remove((c.source, c.destination))
        elif c.op == "start":
            self.started.append(c.name)
            self.status[c.name] = "RUNNING"
        else:
            raise AssertionError(c.op)
        return response()

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class Recorder:
    """A deployer that keeps the boot files it was given."""

    def __init__(self):
        self.saved, self.restarted = [], []

    def save(self, boot):
        self.saved.append(boot)

    def restart(self, boot):
        self.restarted.append(boot)


def inside(forte: FakeForte, container: str) -> FakeForte:
    """The program as the 4diac IDE deploys it: inside its application's container (``Filling_pi.Home``)."""
    forte.fbs = {f"{container}.{n}": t for n, t in forte.fbs.items()}
    forte.connections = {(f"{container}.{s}", f"{container}.{d}") for s, d in forte.connections}
    forte.values = {f"{container}.{p}": v for p, v in forte.values.items()}
    return forte


def filling(target="pi") -> Candidate:
    return Candidate(FILLING, load(FILLING), target)


# A new module level skill composed of the filling module's primitives: two doses.
DOUBLE_DOSE = {"description": "Needle down, two doses, needle up, weigh",
               "parameters": {"Dose": {"unit": "mL", "minimum": 0.5, "maximum": 10.0, "default": 0.5}},
               "execute": [{"MoveAxis": {"Position": 40.0}, "as": "NeedleDown"}, {"Dispense": {"Volume": "Dose", "FlowRate": 1.0}},
                           {"Dispense": {"Volume": "Dose", "FlowRate": 1.0}},
                           {"MoveAxis": {"Position": 0.0}, "as": "NeedleUp"}, "Weigh"],
               "stop": ["Home"], "results": {"Weight": "Weigh.Weight"}}


def composed(target="pi", first=False) -> Candidate:
    """The filling module with DoubleDose added (``first``: before Dispensing, else after it)."""
    data = yaml.safe_load(FILLING.read_text(encoding="utf-8"))
    new = {"DoubleDose": DOUBLE_DOSE}
    data["composites"] = {**new, **data["composites"]} if first else {**data["composites"], **new}
    return Candidate(FILLING, ModuleSpec.model_validate(data), target)


def booted(cand: Candidate) -> str:
    """The boot file push deploys: the program inside its application's container."""
    return boot_file(deployment(cand.app, container=cand.container))


def status(forte, cands=None):
    return inspect(forte, "pi", 61499, cands or candidates(specs()))


@pytest.mark.parametrize("path", [*specs(), *library_specs()], ids=lambda p: p.stem)
def test_the_compared_program_is_what_the_projects_deploy(path):
    spec = load(path)
    for target in spec.targets:
        sys_app = load_application(system_file(spec.project), app_name(spec, target))
        app = expected(spec, target)
        assert (sys_app.fbs, sys_app.parameters) == (app.fbs, app.parameters)
        assert set(sys_app.event_connections + sys_app.data_connections) == set(app.event_connections + app.data_connections)


def test_values_compare_as_iec_values():
    assert same('"Filling"', "Filling") and same("'LinearAxis_Down'", "LinearAxis_Down")
    assert same("T#1s", "T#1000ms") and same("LREAL#1.0", "1") and same("TRUE", "TRUE")
    assert not same("1.0", "2.5") and not same("TRUE", "FALSE") and not same("T#1s", "T#2s")


def test_a_module_running_its_spec_is_identified_and_in_sync():
    st = status(FakeForte(filling("pi")))
    assert (st.candidate.spec.module, st.candidate.target, st.distance) == ("Filling", "pi", 0)
    assert st.identified and st.drift.empty, st.drift.lines()
    assert "START" not in st.snapshot.fbs                       # the resource's own block
    assert st.snapshot.hashes["filling::SK_Dispense"].startswith("v2:SHA3-512:")


def test_other_programs_are_not_taken_for_a_module():
    forte = FakeForte(filling())
    forte.values["Occupation.Module"] = "Labelling"            # no module of the line
    st = status(forte)
    assert not st.identified and "module Labelling, which no module spec here describes" in st.summary()
    forte.fbs = {"Led": "eclipse4diac::io::gpiochip::GPIOChip", "Toggle": "iec61499::events::E_SWITCH"}   # pi.py blink
    forte.connections, forte.values = set(), {}
    st = status(forte)
    assert not st.identified and "not a generated module (2 instances: Led, Toggle)" in st.summary()


def test_a_changed_skill_parameter_is_drift_pushed_online_and_saved():
    forte = FakeForte(filling())
    forte.values["Dispensing.Execute.Dispense.FlowRate"] = "2.5"
    st = status(forte)
    assert st.drift.values == {"Dispensing.Execute.Dispense.FlowRate": ("1.0", "2.5")}
    assert not st.drift.restart
    deployer = Recorder()
    done = push(forte, "pi", 61499, filling(), deployer)
    assert forte.writes == [("Dispensing.Execute.Dispense.FlowRate", "1.0")]
    assert deployer.saved == [booted(filling())] and not deployer.restarted
    assert "boot file saved" in done
    assert status(forte).drift.empty


def test_values_read_at_init_and_structure_need_a_restart():
    forte = FakeForte(filling())
    forte.values["MoveAxis.UaPath"] = "/Skills/Other"
    assert status(forte).drift.restart and not status(forte).drift.structural
    forte.connections.discard(("Dispensing.Execute.Dispense.SUCCESS", "Dispensing.Execute.Home.START"))
    drift = status(forte).drift
    assert drift.structural
    assert drift.missing_connections == [("Dispensing.Execute.Dispense.SUCCESS", "Dispensing.Execute.Home.START")]
    with pytest.raises(Refused, match="deployer"):
        push(forte, "pi", 61499, filling())
    assert push(forte, "pi", 61499, filling(), dry_run=True)[0].startswith("redeploy: ")
    deployer = Recorder()
    push(forte, "pi", 61499, filling(), deployer)
    assert deployer.restarted == [booted(filling())] and not forte.writes


@pytest.mark.parametrize("state, occupied", [("Execute", False), ("Idle", True)])
def test_push_leaves_a_busy_module_alone_unless_forced(state, occupied):
    forte = FakeForte(filling(), state=state, occupied=occupied)
    forte.values["Dispensing.Execute.Dispense.FlowRate"] = "2.5"
    with pytest.raises(Refused, match="stop and release"):
        push(forte, "pi", 61499, filling(), Recorder())
    assert not forte.writes
    push(forte, "pi", 61499, filling(), Recorder(), force=True)
    assert forte.writes


def test_push_needs_the_types_in_the_runtime():
    forte = FakeForte(filling(), lacking={"filling::SK_Tare"})           # a type the program uses
    for name in [n for n, t in forte.fbs.items() if t == "filling::SK_Tare"]:
        del forte.fbs[name]
    with pytest.raises(Refused, match="rebuild"):
        push(forte, "pi", 61499, filling(), Recorder())


def test_a_new_module_level_skill_is_created_online_while_the_module_runs():
    forte = FakeForte(filling(), state="Execute", occupied=True)          # an orchestrator is working
    new = composed()
    drift = inspect(forte, "pi", 61499, [new]).drift
    assert drift.additive and not drift.restart
    assert all(n.startswith("DoubleDose.") for n in drift.missing)
    deployer = Recorder()
    done = push(forte, "pi", 61499, new, deployer)
    assert forte.fbs == new.app.fbs
    assert forte.connections == set(new.app.event_connections + new.app.data_connections)
    assert set(forte.started) == set(drift.missing)
    assert forte.triggered == ["DoubleDose.Control.INIT"]         # the INIT chain enters there, once
    assert forte.values["DoubleDose.Dose.Default"] == "0.5"
    assert done[0].startswith("create DoubleDose: ") and "initialise from DoubleDose.Control.INIT" in done
    assert "verified by read-back" in done and deployer.saved == [booted(new)]
    assert inspect(forte, "pi", 61499, [new]).drift.empty


def test_a_program_inside_its_applications_container_is_read_and_changed_inside_it():
    forte = inside(FakeForte(filling()), "Filling_pi")
    forte.values["Filling_pi.Dispensing.Execute.Dispense.FlowRate"] = "2.5"
    st = inspect(forte, "pi", 61499, [filling()])
    assert st.snapshot.container == "Filling_pi" and "Dispensing.Control" in st.snapshot.fbs
    assert st.drift.values == {"Dispensing.Execute.Dispense.FlowRate": ("1.0", "2.5")} and not st.drift.restart
    push(forte, "pi", 61499, filling(), Recorder())                       # guarded: reads the state inside
    assert forte.writes == [("Filling_pi.Dispensing.Execute.Dispense.FlowRate", "1.0")]
    new = composed()
    push(forte, "pi", 61499, new, Recorder())
    assert set(forte.fbs) == {f"Filling_pi.{n}" for n in new.app.fbs}
    assert forte.triggered == ["Filling_pi.DoubleDose.Control.INIT"]
    assert inspect(forte, "pi", 61499, [new]).drift.empty


class FramedForte(FakeForte):
    """Answers a connection query as FORTE does: in one frame of ``frame`` bytes, beyond which the
    answer is cut off and cannot be read; ``by_part``: the query honours its Source (patch 0008)."""

    def __init__(self, cand: Candidate, frame: int, by_part: bool = True):
        super().__init__(cand)
        self.frame, self.by_part, self.asked = frame, by_part, []

    def execute(self, c):
        if c.op != "query_connections":
            return super().execute(c)
        self.asked.append(c.source)
        part = c.source if self.by_part else None
        found = [{"Source": s, "Destination": d} for s, d in sorted(self.connections)
                 if part is None or s == part or s.startswith(part + ".")]
        if sum(len(f'<Connection Source="{x["Source"]}" Destination="{x["Destination"]}"/>\n') for x in found) > self.frame:
            raise ProtocolError("Invalid management response XML")
        return response(connections=found)


def test_a_program_too_large_for_one_answer_is_read_part_by_part():
    """FORTE answers in one frame of 64 KiB and cuts off the rest: a large program's connections
    are read part by part, each instance and container, from a FORTE that answers by part."""
    whole = FakeForte(filling())
    each: dict[str, int] = {}
    for s, d in whole.connections:
        each[s.rpartition(".")[0]] = each.get(s.rpartition(".")[0], 0) + len(f'<Connection Source="{s}" Destination="{d}"/>\n')
    frame = sum(each.values()) // 3                                   # a third of the program fits
    assert max(each.values()) <= frame                                # each instance's do
    forte = FramedForte(filling(), frame)
    snap = read_structure(forte, "pi", 61499)
    assert snap.connections == forte.connections
    assert forte.asked[0] is None and len(forte.asked) > 3          # the whole first, then by part
    assert "Dispensing" in forte.asked and any(a and a.startswith("Dispensing.") for a in forte.asked)  # by its parts
    # A FORTE that answers a part with every connection cannot read the program: said so.
    with pytest.raises(ProtocolError, match="by part"):
        read_structure(FramedForte(filling(), frame, by_part=False), "pi", 61499)


def test_a_skill_added_before_another_moves_the_init_chain_online():
    forte = FakeForte(filling())
    new = composed(first=True)
    drift = inspect(forte, "pi", 61499, [new]).drift
    assert drift.additive and drift.unexpected_connections == [("Stopping.Home.INITO", "Dispensing.Control.INIT")]
    done = push(forte, "pi", 61499, new, Recorder())
    assert "1 INIT links moved" in done[0] and forte.triggered == ["DoubleDose.Control.INIT"]


def test_removing_a_module_level_skill_needs_a_restart():
    forte = FakeForte(composed())
    drift = inspect(forte, "pi", 61499, [filling()]).drift
    assert drift.unexpected and not drift.additive and drift.restart
    with pytest.raises(Refused, match="deployer"):
        push(forte, "pi", 61499, filling())


def test_push_deploys_a_module_to_a_forte_without_a_program():
    forte = FakeForte(filling())
    forte.fbs, forte.connections, forte.values = {}, set(), {}            # a fresh install: no resource yet
    deployer = Recorder()
    done = push(forte, "pi", 61499, filling(), deployer)
    assert deployer.restarted == [booted(filling())]
    assert done[0].startswith("deploy Filling (target pi): ") and done[1:] == ["boot file replaced, FORTE restarted"]


def test_on_the_modules_own_computer_the_boot_file_is_written_locally(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sync.subprocess, "run", lambda cmd, cwd, check: calls.append((cmd, cwd)))
    monkeypatch.setattr(sync.socket, "create_connection", lambda *a, **k: open(tmp_path / "x", "w"))
    deployer = sync.LocalDeployer(tmp_path)
    deployer.save("RES;a\n")
    assert (tmp_path / "boot" / "forte.fboot").read_bytes() == b"RES;a\n" and not calls
    deployer.restart("RES;b\n")
    assert (tmp_path / "boot" / "forte.fboot").read_bytes() == b"RES;b\n"
    assert calls == [(["docker", "compose", "restart"], tmp_path)]
    assert sync.is_local("127.0.0.1") and not sync.is_local("192.0.2.1")           # a documentation address


def test_watch_goes_on_when_an_answer_is_cut_off(monkeypatch):
    forte = FakeForte(filling())
    answers = iter([ProtocolError("no element found"), forte])

    def connect(host, port, timeout):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(sync, "Client", connect)
    seen, log = [], []
    watch({("pi", 61499): candidates([FILLING])}, seen.append, interval=0, rounds=2, log=log.append)
    assert log == ["pi:61499: offline (ProtocolError)"] and len(seen) == 1


def test_watch_reports_a_module_when_it_comes_online_and_when_it_changes(monkeypatch):
    forte = FakeForte(filling())
    online = iter([False, True, True, True])

    def connect(host, port, timeout):
        if not next(online):
            raise ConnectionRefusedError
        return forte
    monkeypatch.setattr(sync, "Client", connect)
    seen, log = [], []

    def changed(st):
        seen.append(st.drift.size())
        forte.values["Dispensing.Execute.Dispense.FlowRate"] = "3.0"   # changed online after the first report
    watch({("pi", 61499): candidates([FILLING])}, changed, interval=0, rounds=4, log=log.append)
    assert log == ["pi:61499: offline (ConnectionRefusedError)"]
    assert seen == [0, 1]                  # online in sync, then the change; the unchanged round is quiet
