"""modsync against FORTE: a module is verified against its AAS, and brought to what the AAS
describes, without its module spec.

    python -m pytest tests/test_modsync_desired_live.py --module-forte-exe ../forte-runtime/fbe/build/modules-win/output/bin/forte.exe
"""
import re
import copy
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("aas_model")

from iec61499_mgmt.bootfile import boot_file, deployment                     # noqa: E402
from iec61499_mgmt.protocol import Command                                   # noqa: E402
from modgen.library import ERRORS, SKILL_STATES, STATES                      # noqa: E402
from modsync.desired import at, instances, read, reconfigure, record, submodel   # noqa: E402
from modsync.project import write_project                                    # noqa: E402
from modsync.sync import Refused, inspect                                    # noqa: E402
from test_modsync import composed                                            # noqa: E402
from test_modsync_desired import aas, wanting                                # noqa: E402
from test_modsync_live import module                                         # noqa: E402, F401  (the fixture)


def test_a_delivered_module_is_what_its_aas_describes(module):    # noqa: F811
    delivered, components = aas(module.cand.spec, "pc")
    reading = read(module.client, module.host, module.port, delivered, components)
    assert reading.differences.empty, reading.differences.lines()
    # Once the hashes FORTE reports are recorded, they are verified too.
    recorded, config = record(delivered, reading)
    assert all(digest.startswith("v2:SHA3-512:") for _, _, digest in instances(config))
    assert read(module.client, module.host, module.port, recorded, components, record_=config).differences.empty


def test_a_skill_described_in_the_aas_is_created_while_another_runs(module, tmp_path):   # noqa: F811
    """The changeover to two doses: the AAS describes DoubleDose, the program does not have it. It
    is created from the description while the module runs Filling; FORTE is neither rebuilt
    nor restarted, and no module spec is read."""
    ua, a, S = module.ua, "orchestrator-1", SKILL_STATES
    delivered, _ = aas(module.cand.spec, "pc")
    wanted, components = wanting(composed("pc").spec, delivered)
    assert ua.call("Occupation/Occupy", a) == [True, 0]
    assert ua.call("Module/Reset", a) == [True, 0]
    ua.expect("Module/State", STATES["Idle"], timeout=15)
    assert ua.call("Module/Start", a) == [True, 0]
    ua.expect("Module/State", STATES["Execute"])
    dispensing = ua.record("Skills/Filling/State")
    filling = ua.start("Skills/Filling/Start", a, 1.0, 40.0)                # answers when the run has ended
    ua.expect("Skills/Filling/State", S["Running"], timeout=1)

    assert read(module.client, module.host, module.port, wanted, components).differences.create == ["DoubleDose"]
    saved = []
    deployer = SimpleNamespace(load=lambda: boot_file(deployment(module.cand.app, overrides=module.overrides,
                                                                 container=module.cand.container)),
                               save=saved.append)
    started = time.perf_counter()
    done, after = reconfigure(module.client, module.host, module.port, wanted, components, deployer)
    took = time.perf_counter() - started
    assert done[0].startswith("create DoubleDose: ") and "added to the boot file" in done, done
    print(f"\n{done[0]}; {done[2]}; {took:.3f} s with reading before and after")

    # The running skill went on (it may have ended while the new one was created).
    deadline = time.monotonic() + 10
    while S["Succeeded"] not in dispensing and time.monotonic() < deadline:
        time.sleep(0.05)
    assert S["Succeeded"] in dispensing and S["Failed"] not in dispensing, dispensing
    assert filling.result(10) == [True, 0, pytest.approx(2.0)]
    # The new skill is there as described: its default, its limits, what it does.
    assert ua.value("Skills/DoubleDose/Parameters/Dose") == 0.5
    assert ua.call("Skills/DoubleDose/Start", a, 20.0)[:2] == [False, ERRORS["OutOfRange"]]
    assert ua.call("Skills/DoubleDose/Start", a, 0.6) == [True, 0, pytest.approx(2.0)]
    assert ua.value("Skills/DoubleDose/Results/Weight") == pytest.approx(2.0)

    # What was built is recorded, with the hashes of this FORTE, and holds when read again.
    recorded, config = record(wanted, after, done, "changeover to two doses")
    built = {path: digest for path, _, digest in instances(config)}
    assert built["DoubleDose.Execute.Dispense_2"].startswith("v2:SHA3-512:")
    assert read(module.client, module.host, module.port, recorded, components, record_=config).differences.empty
    # The IDE project of what runs has the new skill, and deploys exactly the program that runs.
    status = inspect(module.client, module.host, module.port, [module.cand])
    project = write_project(module.client, module.host, module.port, status, tmp_path)
    assert project.unreproduced == [], project.unreproduced
    assert any(c.startswith("DoubleDose: ") for c in project.changes) and "DoubleDose" in project.spec.composites
    assert any(c.startswith("Modbus server: 127.0.0.1:") for c in project.changes)    # the simulator's port
    # A FORTE started from the amended boot file runs what the AAS describes.
    module.client.close()
    with module.fresh(saved[0]) as (client, port):
        deadline = time.monotonic() + 10
        while not client.execute(Command(op="query_fbs", resource="RES")).fbs:
            assert time.monotonic() < deadline, "the boot file was not loaded"
            time.sleep(0.2)
        time.sleep(0.5)
        assert read(client, module.host, port, recorded, components, record_=config).differences.empty


def test_a_skill_from_the_skill_editor_is_built_recorded_and_reached_through_its_aas(module):   # noqa: F811
    """A skill the web UI's skill editor saved (DoubleDose, two doses, in tests/data/FillingSkills-edited.json.gz; the
    module's other skills there are October's) is built on FORTE; recorded, the AAS says how the new skill is called and watched, and a
    client that only follows the AAS runs it."""
    import gzip
    import json
    from pathlib import Path
    ua, a = module.ua, "agent"
    delivered, components = aas(module.cand.spec, "pc")
    edited = json.loads(re.sub(r"(Filling(?:Module|LinearAxis|Pump|Scale))AAS", r"\1",   # recorded before 21 Dec's names
                        gzip.decompress((Path(__file__).parent / "data" / "FillingSkills-edited.json.gz").read_bytes()).decode("utf-8")))
    submodel(delivered, "Skills")["submodelElements"].append(at(edited, "DoubleDose"))
    done, after = reconfigure(module.client, module.host, module.port, delivered, components)
    assert done[0].startswith("create DoubleDose: "), done
    recorded = record(delivered, after, done, "two doses, from the skill editor")[0]

    def node(reference: dict) -> str:
        """The browse path below the module's root of the interface element a reference names."""
        found = submodel(recorded, "AssetInterfacesDescription")
        for key in reference["keys"][1:]:
            found = at(found, key["value"])
        return "/".join(part.split(":", 1)[1] for part in at(found, "forms", "href")["value"].split("/")[3:])

    skill = at(submodel(recorded, "Skills"), "DoubleDose")
    start = node(at(skill, "Start", "InterfaceReference")["value"])
    assert start == "Skills/DoubleDose/Start"
    interface = at(submodel(recorded, "AssetInterfacesDescription"), "interface_opcua", "InteractionMetadata")
    state = node({"keys": [{}, *[{"value": v} for v in ("interface_opcua", "InteractionMetadata", "properties", "DoubleDose_State")]]})
    assert at(interface, "properties", "DoubleDose_Result_Weight") is not None and state == "Skills/DoubleDose/State"
    assert ua.call("Occupation/Occupy", a) == [True, 0]
    assert ua.call("Module/Reset", a) == [True, 0]
    ua.expect("Module/State", STATES["Idle"], timeout=15)
    assert ua.call("Module/Start", a) == [True, 0]
    ua.expect("Module/State", STATES["Execute"])
    assert ua.call(start, a, 6.0)[:2] == [False, ERRORS["OutOfRange"]]        # the editor set the largest volume to 5 mL
    assert ua.call(start, a, 0.6) == [True, 0, pytest.approx(2.0)]
    ua.expect(state, SKILL_STATES["Succeeded"], timeout=1)
    assert ua.value("Skills/DoubleDose/Execute/Dispense_2/State") in (SKILL_STATES["Succeeded"], SKILL_STATES["Idle"])
    assert read(module.client, module.host, module.port, recorded, components).differences.empty


def test_a_limit_and_a_constant_changed_in_the_aas_hold_at_the_next_start(module):   # noqa: F811
    """The largest volume is lowered to 8 mL and the dispensing step's flow rate doubled."""
    ua, a = module.ua, "orchestrator-1"
    wanted, components = copy.deepcopy(aas(module.cand.spec, "pc"))
    dispensing = at(submodel(wanted, "Skills"), "Filling")
    at(dispensing, "Start", "Steps", "Step_0002", "Bindings", "Binding_0001", "Value")["value"] = "2.0"
    volume = next(v["value"] for v in at(dispensing, "Start", "Start")["inputVariables"] if v["value"]["idShort"] == "Volume")
    next(q for q in volume["qualifiers"] if q["type"] == "Maximum")["value"] = "8.0"

    assert ua.call("Occupation/Occupy", a) == [True, 0]
    with pytest.raises(Refused, match="occupied"):                  # not while somebody works with the module
        reconfigure(module.client, module.host, module.port, wanted, components)
    assert ua.call("Occupation/Release", a) == [True, 0]
    done, after = reconfigure(module.client, module.host, module.port, wanted, components)
    assert done[:2] == ["write Filling.Execute.Dispense.FlowRate := 2.0 (was 1.0)",
                        "write Filling.Volume.Upper := 8.0 (was 10.0)"]
    assert after.differences.empty

    assert ua.call("Occupation/Occupy", a) == [True, 0]
    assert ua.call("Module/Reset", a) == [True, 0]
    ua.expect("Module/State", STATES["Idle"], timeout=15)
    assert ua.call("Module/Start", a) == [True, 0]
    ua.expect("Module/State", STATES["Execute"])
    assert ua.call("Skills/Filling/Start", a, 9.0, 40.0)[:2] == [False, ERRORS["OutOfRange"]]      # 9 mL was allowed
    started = time.monotonic()
    assert ua.call("Skills/Filling/Start", a, 8.0, 40.0) == [True, 0, pytest.approx(2.0)]
    # 8 mL at 2 mL/s is 4 s of dispensing, 8 s at the old rate; the axis (40 mm down and up at 12.5 mm/s)
    # and the scale take about 7 s more.
    assert time.monotonic() - started < 13.0
