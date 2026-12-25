"""modsync against FORTE: read a deployed module back, push a parameter, respect occupation, create a module
level skill online, pull from the CLI.

    python -m pytest tests/test_modsync_live.py --module-forte-exe ../forte-runtime/fbe/build/modules-win/output/bin/forte.exe

On a Raspberry Pi instead (FORTE in its container, deploy/pi.py install): the filling module's PC
application runs there, its Modbus IO pointed at the simulator on this machine.

    python -m pytest tests/test_modsync_live.py --pi-host 192.168.0.203 --sim-host <this machine>
"""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import json

import pytest

from conftest import free_port, launch_forte
from iec61499_mgmt.bootfile import boot_file, deployment
from iec61499_mgmt.protocol import Client, Command
from modgen import SPECS, load, specs
from modgen.library import ERRORS, SKILL_STATES, STATES
from modsync.compare import Candidate
from modsync.sync import PiDeployer, Refused, candidates, inspect, push

ROOT = Path(__file__).resolve().parents[2]
from conftest import SIM  # noqa: E402
if not SIM.is_dir():
    pytest.skip("needs a line's module simulator (AASPIRE_LINE, or aseptic-line beside this repository)", allow_module_level=True)
sys.path.insert(0, str(SIM))
from module_sim import separate  # noqa: E402
from module_ua import ModuleUa  # noqa: E402
from test_modsync import Recorder, composed  # noqa: E402

FILLING = SPECS / "filling.yaml"


def children(element: dict) -> list[dict]:
    kids = element.get("submodelElements") or element.get("value") or []
    return [k for k in kids if isinstance(k, dict)] if isinstance(kids, list) else []


def submodel(env: dict, id_short: str) -> dict:
    return next(s for s in env["submodels"] if s["idShort"] == id_short)


def at(element: dict, *path: str) -> dict:
    for step in path:
        element = next(c for c in children(element) if c.get("idShort") == step)
    return element
DWELL = "Filling.Execute.Dispensing.FlowRate"


@pytest.fixture
def module(request, tmp_path):
    """The filling module (pc target) on FORTE with the simulator; the Modbus endpoint is overridden.

    ``fresh(boot)`` starts a FORTE from a boot file and yields (client, port): here a second FORTE,
    on the Pi the Pi's FORTE restarted with it."""
    cand = Candidate(FILLING, load(FILLING), "pc")
    pi, exe = request.config.getoption("--pi-host"), request.config.getoption("--module-forte-exe")
    if not (pi or exe):
        pytest.skip("Pass --module-forte-exe (or --pi-host and --sim-host) to run modsync against FORTE")
    sim_host = request.config.getoption("--sim-host") if pi else "127.0.0.1"
    if pi and not sim_host:
        pytest.skip("Pass --sim-host (this machine's address as the Pi sees it) with --pi-host")
    modbus = free_port()
    endpoint = f"{cand.spec.modbus.host}:{cand.spec.modbus.port}:"
    overrides = {k: v.replace(endpoint, f"{sim_host}:{modbus}:") for k, v in cand.app.parameters.items()
                 if v.startswith("'modbus[")}
    boot = boot_file(deployment(cand.app, overrides=overrides, container=cand.container))
    deployer = PiDeployer(pi, request.config.getoption("--pi-user") or cand.spec.targets["pi"].user) if pi else None

    @contextmanager
    def forte(text, folder):
        """FORTE running the boot file ``text``: yields (management port, OPC UA port)."""
        if pi:
            deployer.restart(text)
            yield 61499, 4840
        else:
            folder.mkdir(exist_ok=True)
            ua_port = free_port()
            with launch_forte(Path(exe).resolve(strict=True), folder, None,
                              ["-f", str(write(folder, text)), "-op", str(ua_port)]) as port:
                yield port, ua_port

    @contextmanager
    def fresh(text):
        with forte(text, tmp_path / "fresh") as (port, _), Client(host, port) as client:
            yield client, port

    host = pi or "127.0.0.1"
    with ExitStack() as stack:
        # In a process of its own: a test that builds an AAS meanwhile would hold up a simulator in this one.
        stack.enter_context(separate(FILLING, host="0.0.0.0" if pi else "127.0.0.1", port=modbus))
        port, ua_port = stack.enter_context(forte(boot, tmp_path))
        client = stack.enter_context(Client(host, port))
        ua = ModuleUa(ua_port, cand.spec.module, host)
        stack.callback(ua.close)
        ua.expect("Module/State", STATES["Stopped"], timeout=10)
        yield SimpleNamespace(client=client, host=host, port=port, overrides=overrides, ua=ua, cand=cand, fresh=fresh)


def write(folder: Path, boot: str) -> Path:
    path = folder / "forte.fboot"
    path.write_text(boot, encoding="utf-8", newline="\n")
    return path


def loaded(client, host, port, cand, overrides, timeout=10):
    """The module as read once FORTE has loaded its boot file."""
    deadline = time.monotonic() + timeout
    while not (st := inspect(client, host, port, [cand], overrides=overrides)).snapshot.fbs:
        assert time.monotonic() < deadline, "the boot file was not loaded"
        time.sleep(0.2)
    return st


def check(m, cands=None):
    return inspect(m.client, m.host, m.port, cands or [m.cand], overrides=m.overrides)


def test_a_deployed_module_is_read_back_and_identified(module):
    st = check(module, candidates(specs()))
    assert (st.candidate.spec.module, st.candidate.target, st.distance) == ("Filling", "pc", 0)
    assert st.drift.empty, st.drift.lines()
    assert st.snapshot.fbs == module.cand.app.fbs
    # Exported types carry a hash; FORTE's own standard types (E_RESTART) report none.
    assert all(h.startswith("v2:SHA3-512:") for t, h in st.snapshot.hashes.items() if not t.startswith("iec61499::"))


def test_a_parameter_changed_online_is_reported_described_and_pushed_back(module, tmp_path):
    module.client.execute(Command(op="write", resource="RES", destination=DWELL, value="2.5")
                          .inside(module.cand.container))
    st = check(module)
    assert st.drift.values == {DWELL: ("1.0", "2.5")} and not st.drift.restart
    profiles = pytest.importorskip("modreg.profile")           # the registration extra
    from modreg import model
    env = model.build(profiles.describe(st.candidate.spec, "pc", st.snapshot, st.drift))
    dispense = at(submodel(env, "Skills"), "Filling", "Start", "Steps", "Step_0002")
    assert at(dispense, "NodeId")["value"] == "Dispensing"
    assert float(at(dispense, "Bindings", "Binding_0001", "Value")["value"]) == 2.5
    done = push(module.client, module.host, module.port, module.cand, overrides=module.overrides)
    assert done[0] == f"write {DWELL} := 1.0 (was 2.5)"
    assert check(module).drift.empty


def test_push_leaves_an_occupied_module_alone(module):
    assert module.ua.call("Occupation/Occupy", "orchestrator-1") == [True, 0]
    module.client.execute(Command(op="write", resource="RES", destination=DWELL, value="2.5")
                          .inside(module.cand.container))
    with pytest.raises(Refused, match="occupied"):
        push(module.client, module.host, module.port, module.cand, overrides=module.overrides)
    assert module.ua.call("Occupation/Release", "orchestrator-1") == [True, 0]
    push(module.client, module.host, module.port, module.cand, overrides=module.overrides)
    assert check(module).drift.empty


def test_the_unit_mode_is_set_while_stopped_and_gates_a_clients_start(module):
    """PackML unit modes on FORTE: SetMode (the mode a Byte) by the occupant only while Stopped,
    shown at Module/Mode; a client's Start outside a skill's Modes is refused WrongMode."""
    ua, a = module.ua, "orchestrator-1"
    T = ua.ua.VariantType

    def set_mode(session, mode):
        return list(ua.node("Module").call_method("1:SetMode", ua.ua.Variant(session, T.String), ua.ua.Variant(mode, T.Byte)))

    assert ua.value("Module/Mode") == 1                                     # Production at start
    assert set_mode(a, 3) == [False, ERRORS["NotPermitted"]]
    assert ua.call("Occupation/Occupy", a) == [True, 0]
    try:
        assert set_mode(a, 4) == [False, ERRORS["OutOfRange"]]
        assert set_mode(a, 3) == [True, 0]
        ua.expect("Module/Mode", 3)
        assert ua.call("Module/Reset", a) == [True, 0]
        assert set_mode(a, 1) == [False, ERRORS["NotReady"]]                # not Stopped
        ua.expect("Module/State", STATES["Idle"], timeout=30)
        assert ua.call("Module/Start", a) == [True, 0]
        ua.expect("Module/State", STATES["Execute"], timeout=10)
        # Tare in Production only: what its spec's modes: [Production] makes it (its gate reads Modes).
        module.client.execute(Command(op="write", resource="RES", destination="Tare.Control.Modes", value="1")
                              .inside(module.cand.container))
        assert ua.call("Skills/Tare/Start", a) == [False, ERRORS["WrongMode"]]
        assert ua.call("Skills/Weigh/Start", a) == [True, 0, pytest.approx(2.0)]    # every mode; the simulated scale
        ua.expect("Skills/Weigh/State", SKILL_STATES["Succeeded"], timeout=10)
        assert ua.call("Module/Stop", a) == [True, 0]
        ua.expect("Module/State", STATES["Stopped"], timeout=30)
        assert set_mode(a, 1) == [True, 0]
        ua.expect("Module/Mode", 1)
    finally:
        ua.call("Occupation/Release", a)


def test_a_new_module_level_skill_is_created_online_while_another_runs(module, tmp_path):
    """The composition change (S1): a module level skill composed of the module's primitives is
    created by management commands while the module runs another skill; FORTE is neither rebuilt
    nor restarted, and the boot file saved afterwards brings up the same program."""
    ua, a, S = module.ua, "orchestrator-1", SKILL_STATES
    DONE = (S["Succeeded"], S["Idle"])          # looked at afterwards, a skill that succeeded may be back in Idle
    assert ua.call("Occupation/Occupy", a) == [True, 0]
    assert ua.call("Module/Reset", a) == [True, 0]
    ua.expect("Module/State", STATES["Idle"], timeout=15)
    assert ua.call("Module/Start", a) == [True, 0]
    ua.expect("Module/State", STATES["Execute"])
    dispensing = ua.record("Skills/Filling/State")
    filling = ua.start("Skills/Filling/Start", a, 1.0, 40.0)                # answers when the run has ended
    ua.expect("Skills/Filling/State", S["Running"], timeout=1)
    new, deployer = composed("pc"), Recorder()
    done = push(module.client, module.host, module.port, new, deployer, overrides=module.overrides)
    assert done[0].startswith("create DoubleDose: ") and "verified by read-back" in done, done
    # The running skill went on (it may have ended while the new one was created).
    deadline = time.monotonic() + 10
    while S["Succeeded"] not in dispensing and time.monotonic() < deadline:
        time.sleep(0.05)
    assert S["Succeeded"] in dispensing and S["Failed"] not in dispensing, dispensing
    assert filling.result(10) == [True, 0, pytest.approx(2.0)]
    assert ua.value("Skills/DoubleDose/Parameters/Dose") == 0.5
    assert ua.call("Skills/DoubleDose/Start", a, 20.0)[:2] == [False, ERRORS["OutOfRange"]]
    assert ua.call("Skills/DoubleDose/Start", a, 0.6) == [True, 0, pytest.approx(2.0)]
    assert ua.value("Skills/DoubleDose/Results/Weight") == pytest.approx(2.0)
    assert ua.value("Skills/DoubleDose/Parameters/Dose") == 0.6
    assert ua.value("Skills/DoubleDose/Execute/Dispensing_2/State") in DONE
    # A FORTE started from the saved boot file runs the same program.
    module.client.close()
    with module.fresh(deployer.saved[0]) as (client, port):
        st = loaded(client, module.host, port, new, module.overrides)
        assert st.drift.empty, st.drift.lines()


def test_cli_pull_writes_the_aas(module, tmp_path):
    module.client.close()                # the CLI opens its own management connection
    run = subprocess.run([sys.executable, "-m", "modsync", "pull", "--spec", str(FILLING), "--target", "pc",
                          "--host", module.host, "--port", str(module.port), "--out", str(tmp_path),
                          "--records", str(tmp_path / "records")],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    # The test's Modbus endpoint differs from the spec's: reported as drift, needing a restart.
    assert re.search(rf"Filling \({len(module.cand.app.fbs)} instances\), {len(module.overrides)} differences from "
                     r"\S*cell[\\/]modules[\\/]filling\.yaml target pc", run.stdout), run.stdout
    # What was built is the record's, outside the AAS.
    written = json.loads((tmp_path / "FillingModule.json").read_text(encoding="utf-8"))
    assert "ControlConfiguration" not in [sm["idShort"] for sm in written["submodels"]]
    config = json.loads((tmp_path / "records" / "FillingModule.json").read_text(encoding="utf-8"))
    assert at(config, "SyncState")["value"] == "Drift"
    assert at(config, "Runtime", "ManagementEndpoint")["value"] == f"{module.host}:{module.port}"
    assert (tmp_path / "FillingPump.json").exists()          # the components' AASs are written with it
