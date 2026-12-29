"""modsync offline: the AAS as the desired state of a module. What the AASs of a module and its
components describe is read without the module spec, compared with the running program, and the
program is brought to it online (a constant, a limit, a module level skill that is described but
not built).

The AASs are the ones modreg builds; the program is a FORTE stand-in that answers like one.
"""
import copy
import json
from pathlib import Path

import pytest

pytest.importorskip("aas_model")

from modgen import SPECS, combined_specs, library_specs, load, read_spec, specs             # noqa: E402
from modgen.spec import ModuleSpec                                           # noqa: E402
from modreg import model, profile as profiles                                # noqa: E402
from modsync import desired                                                  # noqa: E402
from modsync.compare import Candidate                                        # noqa: E402
from modsync.desired import at, described, instances, read, reconfigure, record, submodel   # noqa: E402
from modsync.structure import stated                                         # noqa: E402
from modsync.sync import Refused                                             # noqa: E402
from iec61499_mgmt.bootfile import boot_file, deployment                     # noqa: E402
from iec61499_mgmt.protocol import Command                                   # noqa: E402
from skill_editor import edited_skills                                       # noqa: E402
from test_modsync import FakeForte, Recorder, composed, filling              # noqa: E402

FILLING = SPECS / "filling.yaml"


def aas(spec: ModuleSpec, target: str = "pi") -> tuple[dict, list[dict]]:
    """The AAS of a module and those of its components, as modreg builds them."""
    module, *components = [model.build(profile) for profile in profiles.describe_all(spec, target)]
    return module, components


def wanting(spec: ModuleSpec, built: dict) -> tuple[dict, list[dict]]:
    """The AASs that describe ``spec`` on a module that was delivered as ``built``: a skill ``built``
    does not have is described, not built (Deployment Described). What an engineer's change to the
    AAS of a delivered module looks like."""
    module, components = aas(spec)
    have = {s["idShort"] for s in desired.skills_in(submodel(built, "Skills"))}
    for skill in desired.skills_in(submodel(module, "Skills")):
        if skill["idShort"] not in have:
            at(skill, "Deployment")["value"] = "Described"
    return module, components


@pytest.fixture(scope="module")
def delivered():
    return aas(load(FILLING))


@pytest.fixture(scope="module")
def delivered_record():
    """What the integrator's record says was built on the delivered module."""
    return profiles.describe_with_record(load(FILLING), "pi")[1]


@pytest.fixture(scope="module")
def with_double_dose(delivered):
    return wanting(composed().spec, delivered[0])


@pytest.mark.parametrize("path", [*specs(), *library_specs()], ids=lambda p: p.stem)
def test_the_aas_describes_what_the_module_spec_states(path):
    """Equipment, skill primitives, module level skills with their steps, and procedures: read from
    the AASs alone they are what the module spec states."""
    spec = load(path)
    found = described(*aas(spec, next(iter(spec.targets))), spec.module, spec.package, spec.opcua_root)
    assert stated(found) == stated(spec)


def test_a_combined_modules_aas_does_not_say_which_member_carries_a_skill_out():
    """So its program is kept in step with its specification, not with its AAS, and that is said."""
    spec = load(combined_specs()[0])
    with pytest.raises(desired.NotDescribed, match="one of its members carries it out"):
        described(*aas(spec), spec.module, spec.package, spec.opcua_root)


def test_a_step_handed_a_formula_or_an_earlier_result_is_read_back_as_written():
    """D40: a step's Binding is a Value, a SourceElement (a parameter, or an earlier step's Output) or a Formula over those;
    read from the AAS alone, each is what the module spec writes."""
    data = read_spec(FILLING)
    data["composites"]["Filling"]["execute"] = [
        {"MoveAxis": {"Position": "max(0.0, InsertPosition - 1.0)"}, "as": "NeedleDown"},
        {"Dispensing": {"Volume": "Volume", "FlowRate": "min(5.0, Volume / 2)"}},
        "Home", "Weigh", {"MoveAxis": {"Position": "min(60.0, max(0.0, Weigh.Weight))"}, "as": "Back"}]
    spec = ModuleSpec.model_validate(data)
    found = described(*aas(spec), spec.module, spec.package, spec.opcua_root)
    steps = {s.name: s.bind for s in found.composites["Filling"].execute}
    assert steps["Dispensing"] == {"Volume": "Volume", "FlowRate": "min(5.0, Volume / 2)"}
    assert steps["Back"] == {"Position": "min(60.0, max(0.0, Weigh.Weight))"}
    assert found.composites["Filling"].results == {"FillWeight": "Weigh.Weight"}
    assert stated(found) == stated(spec)


def test_a_delivered_module_is_what_its_aas_describes(delivered, delivered_record):
    reading = read(FakeForte(filling()), "pi", 61499, *delivered, record_=delivered_record)
    assert reading.differences.empty, reading.differences.lines()
    assert (reading.spec.module, reading.spec.package, reading.spec.opcua_root) == ("Filling", "filling", "/Objects/Filling")
    # The record of what was built names instances the program has, with their block types.
    assert ("Filling.Execute.Dispensing", "filling::SK_Dispensing", None) in instances(delivered_record)
    # Without a record the AAS and the program are enough.
    assert read(FakeForte(filling()), "pi", 61499, *delivered).differences.empty


def test_a_program_that_was_changed_differs_from_its_aas(delivered, delivered_record):
    forte = FakeForte(filling())
    forte.values["Filling.Execute.Dispensing.FlowRate"] = "2.5"
    found = read(forte, "pi", 61499, *delivered).differences
    assert found.online and found.values == {"Filling.Execute.Dispensing.FlowRate": ("1.0", "2.5")}
    assert found.lines() == ["Filling.Execute.Dispensing.FlowRate = 2.5, the AAS describes 1.0"]
    # Another block where a step is described is nothing an online change repairs.
    forte.fbs["Filling.Execute.Home"] = "filling::SK_Tare"
    found = read(forte, "pi", 61499, *delivered, record_=delivered_record).differences
    assert not found.online
    assert any("Filling.Execute" in line and "the program runs" in line for line in found.restart)
    assert found.built == ["Filling.Execute.Home is filling::SK_Tare, recorded as filling::SK_Home"]
    with pytest.raises(Refused, match="not possible online"):
        reconfigure(forte, "pi", 61499, *delivered)


def test_a_constant_and_a_limit_changed_in_the_aas_are_written_online(delivered):
    """The engineer raises the flow rate of the dispensing step and lowers the largest volume."""
    module, components = copy.deepcopy(delivered)
    dispensing = at(submodel(module, "Skills"), "Filling")
    at(dispensing, "Start", "Steps", "Step_0002", "Bindings", "Binding_0001", "Value")["value"] = "2.0"
    volume = next(v["value"] for v in at(dispensing, "Start", "Start")["inputVariables"] if v["value"]["idShort"] == "Volume")
    next(q for q in volume["qualifiers"] if q["type"] == "Maximum")["value"] = "8.0"
    forte = FakeForte(filling())
    found = read(forte, "pi", 61499, module, components).differences
    assert found.online and found.values == {"Filling.Execute.Dispensing.FlowRate": ("2.0", "1.0"),
                                             "Filling.Volume.Upper": ("8.0", "10.0")}
    deployer = Recorder()
    deployer.load = lambda: boot_file(deployment(filling().app))
    done, after = reconfigure(forte, "pi", 61499, module, components, deployer)
    assert forte.writes == [("Filling.Execute.Dispensing.FlowRate", "2.0"), ("Filling.Volume.Upper", "8.0")]
    assert after.differences.empty and done[-2].startswith("verified")
    # The boot file writes the new values where it wrote the old ones, and nothing besides.
    old, saved = deployer.load().splitlines(), deployer.saved[0].splitlines()
    assert len(saved) == len(old)
    new = {'Destination="Filling.Execute.Dispensing.FlowRate"': ('Source="1.0"', 'Source="2.0"'),
           'Destination="Filling.Volume.Upper"': ('Source="10.0"', 'Source="8.0"')}
    assert [(a, b) for a, b in zip(old, saved) if a != b] == [
        (a, a.replace(*was)) for a in old for where, was in new.items() if where in a and 'Action="WRITE"' in a]
    # Values are written only while nobody works with the module.
    busy = FakeForte(filling(), state="Execute", occupied=True)
    with pytest.raises(Refused, match="occupied"):
        reconfigure(busy, "pi", 61499, module, components)


def test_a_skill_that_is_described_and_not_built_is_created_online(delivered, with_double_dose):
    """DoubleDose is in the Skills submodel, described and not built."""
    module, components = with_double_dose
    assert "DoubleDose" in described(module, components).composites
    assert desired.deployment(at(submodel(module, "Skills"), "DoubleDose")) == "Described"
    forte = FakeForte(filling(), state="Execute", occupied=True)          # an orchestrator is working
    found = read(forte, "pi", 61499, module, components).differences
    assert found.create == ["DoubleDose"] and found.online and not found.values
    assert reconfigure(forte, "pi", 61499, module, components, dry_run=True)[0][0].startswith("create DoubleDose: ")
    assert "DoubleDose.Control" not in forte.fbs

    deployer = Recorder()
    deployer.load = lambda: boot_file(deployment(filling().app))
    done, after = reconfigure(forte, "pi", 61499, module, components, deployer)
    # The program is the one the generator makes from a module spec with that skill.
    new = composed().app
    assert forte.fbs == new.fbs
    assert forte.connections == set(new.event_connections + new.data_connections)
    assert forte.triggered == ["DoubleDose.Control.INIT"]         # the INIT chain enters there, once
    assert forte.values["DoubleDose.Dose.Default"] == "0.5"
    assert done[0].startswith("create DoubleDose: ") and after.differences.empty
    assert reconfigure(forte, "pi", 61499, module, components)[0] == ["the program is what the AAS describes, nothing to do"]
    # The boot file got the same instances, values and connections, before the resource starts.
    old, saved = boot_file(deployment(filling().app)).splitlines(), deployer.saved[0].splitlines()
    assert saved[:len(old) - 1] == old[:-1] and done[-1] == "added to the boot file"
    assert sum('Action="CREATE"><FB Name="DoubleDose.' in line for line in saved) == len(new.fbs) - len(filling().app.fbs)
    assert saved[-1].startswith(';<Request ID="') and 'Action="START"><FB Name="RES"' in saved[-1]
    assert not any("$e" in line for line in saved)


def test_a_change_cut_after_any_of_its_commands_is_completed_by_the_next(with_double_dose):
    """A reconfiguration cut after its i-th command (a crash, a lost connection) leaves part of the
    skill in the program; the next one completes it, from every i: the program is then the
    generator's with the skill, every instance running, its OPC UA method open."""
    module, components = with_double_dose
    whole = FakeForte(filling())
    sent = []
    execute = whole.execute
    whole.execute = lambda c: (sent.append(c), execute(c))[1]
    reconfigure(whole, "pi", 61499, module, components)
    change = [c for c in sent if c.op not in ("query_fbs", "query_connections", "query_type", "read")]
    new = composed().app
    for i in range(1, len(change)):
        forte = FakeForte(filling())
        for c in change[:i]:
            forte.execute(c)
        found = read(forte, "pi", 61499, module, components).differences
        assert found.create == ["DoubleDose"] and found.online and "part of it" in found.partial["DoubleDose"], (i, found.lines())
        done, after = reconfigure(forte, "pi", 61499, module, components)
        assert after.differences.empty and done[0].startswith("complete DoubleDose: "), (i, done)
        assert forte.fbs == new.fbs and forte.connections == set(new.event_connections + new.data_connections), i
        assert set(forte.status.values()) == {"RUNNING"} and forte.values["DoubleDose.UaStart.QO"] == "TRUE", i
        assert forte.triggered[-1] == "DoubleDose.Control.INIT", i


def test_drift_outside_the_skills_is_found_block_by_block(delivered):
    """A stray instance, wiring outside a skill's flow, a value outside the skills: the skills as read
    do not hold them, the program compared block by block with the generator's does."""
    module, components = delivered
    run = lambda forte, **kw: forte.execute(Command(resource="RES", **kw))           # noqa: E731
    # A stray instance in a skill, and a connection of the abort wiring deleted: restarts, both named.
    forte = FakeForte(filling())
    run(forte, op="create_fb", name="Filling.Stray", type="filling::SK_Home")
    run(forte, op="start", name="Filling.Stray")
    abort = next(c for c in sorted(forte.connections) if c[0].endswith(".ABORT_SEQ"))
    run(forte, op="disconnect", source=abort[0], destination=abort[1])
    found = read(forte, "pi", 61499, module, components).differences
    assert not found.create and not found.values
    assert any("Filling.Stray (filling::SK_Home) is not described" in line for line in found.restart)
    assert any(f"{abort[0]} -> {abort[1]} is missing" in line for line in found.restart)
    with pytest.raises(Refused):
        reconfigure(forte, "pi", 61499, module, components)
    # A stray linked into the INIT chain beside a skill: the skills are still read, nothing is created
    # or initialised again, the link is named.
    forte = FakeForte(filling())
    entry = next(s for s, d in forte.connections if d == "Filling.Control.INIT")
    run(forte, op="create_fb", name="Filling.Stray", type="filling::SK_Home")
    run(forte, op="start", name="Filling.Stray")
    run(forte, op="connect", source=entry, destination="Filling.Stray.INIT")
    found = read(forte, "pi", 61499, module, components).differences
    assert not found.create and any(f"{entry} -> Filling.Stray.INIT is not described" in line for line in found.restart)
    with pytest.raises(Refused):
        reconfigure(forte, "pi", 61499, module, components)
    assert forte.triggered == []
    # A value outside the skills (where the skill's OPC UA nodes are): the audit finds it, writes it back.
    forte = FakeForte(filling())
    run(forte, op="write", destination="Filling.Control.UaRoot", value="'/Objects/Other'")
    assert read(forte, "pi", 61499, module, components).differences.empty
    found = read(forte, "pi", 61499, module, components, audit=True).differences
    assert list(found.values) == ["Filling.Control.UaRoot"]
    done, after = reconfigure(forte, "pi", 61499, module, components, audit=True)
    assert after.differences.empty and forte.values["Filling.Control.UaRoot"] == "/Objects/Filling"
    # An IO address, the target's wiring, which the AAS does not describe: compared with the deployed
    # boot file when there is one.
    forte = FakeForte(filling())
    run(forte, op="write", destination="Scale.Weight_Address", value="'other'")
    assert read(forte, "pi", 61499, module, components, audit=True).differences.empty
    boot = boot_file(deployment(filling().app))
    found = read(forte, "pi", 61499, module, components, audit=True, boot=boot).differences
    assert list(found.values) == ["Scale.Weight_Address"]
    # One the program built from the AAS has no value for at all (the axis's pins): found all the same.
    forte = FakeForte(filling())
    run(forte, op="write", destination="LinearAxis.Down_Address", value="'other'")
    found = read(forte, "pi", 61499, module, components, audit=True, boot=boot).differences
    assert list(found.values) == ["LinearAxis.Down_Address"]
    # The module's OPC UA root, which the reading identifies the module by: the boot file's is the one
    # to hold, so the change is written back, and no other block takes it over.
    forte = FakeForte(filling())
    run(forte, op="write", destination="Occupation.UaRoot", value="'/Objects/Other'")
    found = read(forte, "pi", 61499, module, components, audit=True, boot=boot).differences
    assert list(found.values) == ["Occupation.UaRoot"]
    deployer = Recorder()
    deployer.load = lambda: boot
    before = dict(forte.values)
    done, after = reconfigure(forte, "pi", 61499, module, components, deployer, audit=True)
    assert after.differences.empty and forte.values["Occupation.UaRoot"] == "/Objects/Filling"
    assert {p for p in forte.values if forte.values[p] != before[p]} == {"Occupation.UaRoot"}


def test_what_was_built_is_recorded(with_double_dose, delivered_record):
    """The AAS says the skill is built now (Deployment); the record outside it says which blocks it is."""
    module, components = with_double_dose
    forte = FakeForte(filling())
    done, after = reconfigure(forte, "pi", 61499, module, components, record_=delivered_record)
    recorded, config = record(module, after, done, "changeover to two doses", record_=delivered_record)
    assert desired.deployment(at(submodel(recorded, "Skills"), "DoubleDose")) == "Built"
    assert desired.deployment(at(submodel(module, "Skills"), "DoubleDose")) == "Described"         # a copy
    assert config is not delivered_record and not any(p.startswith("DoubleDose") for p, _, _ in instances(delivered_record))
    assert submodel(recorded, "ControlConfiguration") is None
    built = {path: (typ, digest) for path, typ, digest in instances(config)}
    assert built["DoubleDose.Control"] == ("modlib::SKILL_Core", f"v2:SHA3-512:{len('modlib::SKILL_Core')}")
    assert built["DoubleDose.Execute.NeedleDown"][0] == "filling::SK_MoveAxis"
    assert built["Filling.Execute.Dispensing"][1].startswith("v2:SHA3-512:")      # the delivered ones get their hash too
    step = at(config, "Instances", "DoubleDose_Execute_NeedleDown", "Skill")["value"]["keys"]
    assert [k["value"] for k in step[1:]] == ["DoubleDose", "Start", "Steps", "Step_0000"]
    assert at(config, "SyncState")["value"] == "InSync"
    change = at(config, "ChangeLog")["value"][-1]
    assert at(change, "Trigger")["value"] == "changeover to two doses"
    assert at(change, "Result")["value"].startswith("create DoubleDose: ")
    # With the record, the hashes are part of what is verified.
    assert at(config, "Runtime", "ManagementEndpoint")["value"] == "pi:61499"
    forte.fbs["DoubleDose.Execute.NeedleDown"] = "filling::SK_Home"
    assert any("recorded as filling::SK_MoveAxis" in line
               for line in read(forte, "pi", 61499, recorded, components, record_=config).differences.built)


def test_from_the_command_line_with_the_aas_in_a_folder(with_double_dose, delivered_record, tmp_path, monkeypatch, capsys):
    """verify, then reconfigure: the AASs are files, the module is where the record of what was built
    says it is."""
    import json

    import modsync.__main__ as cli
    module, components = with_double_dose
    folder, records = tmp_path / "aas", tmp_path / "records"
    folder.mkdir()
    for env in (module, *components):
        (folder / f"{env['assetAdministrationShells'][0]['idShort']}.json").write_text(json.dumps(env), encoding="utf-8")
    desired.store_record(str(records), module, delivered_record)
    assert desired.endpoint(desired.load_record(str(records), module)) == ("172.20.100.181", 61499)
    forte, asked = FakeForte(filling()), []
    monkeypatch.setattr(cli, "Client", lambda host, port, timeout: asked.append((host, port)) or forte)
    monkeypatch.setattr(cli, "is_local", lambda host: False)

    def run(*argv) -> tuple[int, str]:
        monkeypatch.setattr("sys.argv", ["modsync", *argv, "--records", str(records)])
        with pytest.raises(SystemExit) as exit_:
            cli.main()
        return exit_.value.code, capsys.readouterr().out

    code, out = run("verify", str(folder))
    assert code == 1 and "1 differences from its AAS (FillingModule)" in out
    assert "described, not in the program: DoubleDose" in out and asked == [("172.20.100.181", 61499)]
    code, out = run("reconfigure", str(folder), "--dry-run")
    assert code == 0 and "create DoubleDose: " in out and "DoubleDose.Control" not in forte.fbs
    code, out = run("reconfigure", str(folder), "--trigger", "two doses")
    assert code == 0 and "as its AAS describes it" in out and "record of what was built: " in out
    # The AAS says the skill is built, the record which blocks it is; the module verifies against both.
    written = desired.load(str(folder))[0]
    assert desired.deployment(at(submodel(written, "Skills"), "DoubleDose")) == "Built"
    kept = desired.load_record(str(records), written)
    assert any(path == "DoubleDose.Control" and digest for path, _, digest in instances(kept))
    assert at(at(kept, "ChangeLog")["value"][-1], "Trigger")["value"] == "two doses"
    assert run("verify", str(folder))[0] == 0


def test_a_skill_written_for_a_narrower_capability_offers_that_one(delivered):
    """BottomUpFilling (the syringe's filling: the needle rises while the pump doses, cell/eval) is
    written for the capability of the same name, a Filling (the vocabulary's 0.6). Described, it is
    offered as BottomUpFilling after a reconfiguration, beside Filling by Filling, with what the
    module states of Filling (the containers it takes); built and recorded, it offers now."""
    from modgen.spec import Composite
    from modreg.offer import capabilities, described_skill
    from modsync.aasjson import children
    skill = Composite(**{
        "capability": "BottomUpFilling",
        "parameters": {"Volume": {"unit": "mL", "minimum": 0.5, "maximum": 10.0, "default": 1.0}},
        "execute": [{"MoveAxis": {"Position": 58.0}, "as": "NeedleDeep"},
                    {"parallel": [[{"Dispensing": {"Volume": "Volume", "FlowRate": 0.7}}],
                                  [{"MoveAxis": {"Position": 40.0}, "as": "NeedleRise"}]], "as": "Rising"},
                    "Home", "Weigh"],
        "stop": ["Home"], "results": {"Weight": "Weigh.Weight"}})
    module, components = copy.deepcopy(delivered)
    module = described_skill(module, components, "BottomUpFilling", skill)
    assert described(module, components).composites["BottomUpFilling"].capability == "BottomUpFilling"
    offered = at(submodel(capabilities(module, components), "CapabilityDescription"), "OfferedCapabilities")
    assert [box["idShort"] for box in children(offered)] == ["BottomUpFilling", "Filling"]
    bottom = at(offered, "BottomUpFilling")
    capability = at(bottom, "Capability")
    assert capability["supplementalSemanticIds"][0]["keys"][0]["value"].endswith("/semantics/BottomUpFilling")
    assert {q["type"]: q["value"] for q in capability["qualifiers"]}["Availability"] == "AfterReconfiguration"
    assert at(bottom, "CapabilityRelations", "RealizedBy")["second"]["keys"][-1]["value"] == "BottomUpFilling"
    assert [v["value"] for v in at(bottom, "PropertySet", "ContainerType", "Value")["value"]] == ["vial", "syringe", "cartridge"]
    forte = FakeForte(filling())
    done, after = reconfigure(forte, "pi", 61499, module, components)
    assert done[0].startswith("create BottomUpFilling: ") and after.differences.empty
    recorded = record(module, after, done, "syringes", components)[0]
    bottom = at(submodel(recorded, "CapabilityDescription"), "OfferedCapabilities", "BottomUpFilling")
    assert "Availability" not in {q["type"] for q in at(bottom, "Capability")["qualifiers"]}


def test_a_skill_written_in_the_skill_editor_is_built(delivered):
    """The web UI's skill editor (basyx-aas-web-ui fork, ProcessSequence/skills) saves the Skills
    submodel. tests/data/FillingSkills-edited.json.gz is what it wrote in its own test: a new skill
    DoubleDose made from Filling, with a second dispensing step and other limits, described and
    not built (Deployment Described). It has no action of the interface yet; built, it is callable
    like the others."""
    edited = edited_skills()
    module, components = copy.deepcopy(delivered)
    # Its DoubleDose, beside the delivered module's own skills (the file's Filling is the one before D40's needle depth).
    submodel(module, "Skills")["submodelElements"].append(at(edited, "DoubleDose"))
    made = described(module, components).composites["DoubleDose"]
    assert at(edited, "DoubleDose", "Start", "InterfaceReference") is None and made.offered
    assert [(s.name, s.skill) for s in made.execute] == [("NeedleDown", "MoveAxis"), ("Dispensing", "Dispensing"),
                                                         ("Dispensing_2", "Dispensing"), ("Home", "Home"), ("Weigh", "Weigh")]
    assert made.execute[2].bind == {"Volume": "Volume", "FlowRate": 1.0} and made.results == {"Weight": "Weigh.Weight"}
    assert (made.parameters["Volume"].default, made.parameters["Volume"].maximum) == (0.5, 5.0)
    # Described, not built: it offers Filling after a reconfiguration, for what its two doses of its
    # Volume (0.5 to 5.0 mL) fill (modplan runs it through the states).
    from modreg.offer import capabilities
    double = at(submodel(capabilities(module, components), "CapabilityDescription"), "OfferedCapabilities", "Filling_DoubleDose")
    assert {q["type"]: q["value"] for q in at(double, "Capability")["qualifiers"]}["Availability"] == "AfterReconfiguration"
    assert (at(double, "PropertySet", "FillVolume", "Value")["min"], at(double, "PropertySet", "FillVolume", "Value")["max"]) \
        == ("1.0", "10.0")
    forte = FakeForte(filling())
    done, after = reconfigure(forte, "pi", 61499, module, components)
    assert done[0].startswith("create DoubleDose: ") and after.differences.empty
    # The program is the one the generator makes from the same skill in a module spec.
    data = read_spec(FILLING)
    data["composites"]["DoubleDose"] = {
        "parameters": {"Volume": {"unit": "mL", "minimum": 0.5, "maximum": 5.0, "default": 0.5}},
        "execute": [{"MoveAxis": {"Position": 40.0}, "as": "NeedleDown"}, {"Dispensing": {"Volume": "Volume", "FlowRate": 1.0}},
                    {"Dispensing": {"Volume": "Volume", "FlowRate": 1.0}}, "Home", "Weigh"],
        "stop": ["Home"], "results": {"Weight": "Weigh.Weight"}}
    wanted = Candidate(None, ModuleSpec.model_validate(data), "pi").app
    assert forte.fbs == wanted.fbs and forte.connections == set(wanted.event_connections + wanted.data_connections)
    assert forte.values["DoubleDose.Control.Methods"] == "TRUE" and forte.values["DoubleDose.Volume.Upper"] == "5.0"
    # Recorded, the skill is reachable: its commands name their actions, and the interface, the data
    # points and the mappings are those of a module that was delivered with this skill.
    recorded = record(module, after, done, "two doses")[0]
    # Recorded with its components' AASs, the capabilities are derived anew: built, it offers now.
    double = at(submodel(record(module, after, done, "two doses", components)[0], "CapabilityDescription"),
                "OfferedCapabilities", "Filling_DoubleDose")
    assert "Availability" not in {q["type"] for q in at(double, "Capability")["qualifiers"]}
    whole = model.build(profiles.describe(ModuleSpec.model_validate(data), "pi"))
    def bare(element):
        """Without the ids aas-model draws anew for every build."""
        if isinstance(element, dict):
            return {k: bare(v) for k, v in element.items() if k != "embeddedDataSpecifications"}
        return [bare(v) for v in element] if isinstance(element, list) else element

    own = lambda elements: {e["idShort"]: bare(e) for e in elements if "DoubleDose" in e["idShort"]}      # noqa: E731
    for kind in ("actions", "properties"):
        there = ("AssetInterfacesDescription", "interface_opcua", "InteractionMetadata", kind)
        got = own(at(submodel(recorded, there[0]), *there[1:])["value"])
        assert got == own(at(submodel(whole, there[0]), *there[1:])["value"]) and len(got) > 3
    # Its values are a series of their own, State/DoubleDose, as in a module built with it.
    state = lambda env: at(submodel(env, "Variables"), "State")["value"]      # noqa: E731
    assert own(state(recorded)) == own(state(whole)) and set(own(state(recorded))) == {"DoubleDose"}
    start = at(submodel(recorded, "Skills"), "DoubleDose", "Start")
    assert at(start, "InterfaceReference")["value"]["keys"][-1]["value"] == "DoubleDose_Start"
    assert {q["type"] for q in at(start, "Start")["qualifiers"]} == {"invocationDelegation", "Synchronous"}
    assert [c["idShort"] for c in at(submodel(recorded, "Skills"), "DoubleDose")["value"]
            if c["modelType"] == "SubmodelElementCollection"] == ["Start", "Stop", "Abort", "Reset"]
    mappings = lambda env: at(submodel(env, "AssetInterfacesMappingConfiguration"), "MappingConfigurations")["value"]   # noqa: E731
    # Four actions to invoke, and the rows of its series to write.
    assert len(mappings(recorded)) == len(mappings(whole)) == len(mappings(module)) + 5
    from modreg.offer import lua, series_of_mapping
    rows = lambda env: next(c for c in mappings(env) if series_of_mapping(c) == ("State", "DoubleDose"))   # noqa: E731
    assert lua(rows(recorded)) == lua(rows(whole))
    # It is what the ontology describes, and the module still is what the recorded AAS describes.
    from modreg.ontology import Blueprint, check
    arso = Blueprint(Path(__file__).resolve().parents[2] / "ontologies" / "ARSO")
    # How long it takes is said by a spec alone (the AAS has no speed of the axis): not of a skill built later.
    lasts = "Skills/DoubleDose/ExpectedDuration"
    unknown = lambda env: len([f for f in check(env, arso).unknown if not f.path.startswith(lasts)])      # noqa: E731
    assert check(recorded, arso).ok and unknown(recorded) == unknown(whole)
    assert at(submodel(whole, "Skills"), "DoubleDose", "ExpectedDuration") is not None
    assert read(forte, "pi", 61499, recorded, components).differences.empty
    assert record(recorded, after)[0] == record(record(recorded, after)[0], after)[0]   # nothing is added twice
    # Stored on an AAS server, every submodel the record changed is put back, and no other.
    import http.server
    import threading
    put = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_PUT(self):                                   # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            put.append(body["idShort"])
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        where = desired.store(f"http://127.0.0.1:{server.server_address[1]}", recorded, module)
    finally:
        server.shutdown()
        server.server_close()
    assert sorted(put) == ["AssetInterfacesDescription", "AssetInterfacesMappingConfiguration",
                           "Skills", "Variables"] and "Skills" in where
    # A binding that hands nothing is refused.
    at(edited, "DoubleDose", "Start", "Steps", "Step_0000", "Bindings", "Binding_0000", "Value")["value"] = ""
    with pytest.raises(desired.NotDescribed, match="is handed nothing"):
        described(module, components)


def step_of(module: dict, step: str) -> dict:
    return at(submodel(module, "Skills"), "Filling", "Start", "Steps", step)


def test_a_description_the_module_cannot_carry_out_is_refused(delivered):
    module, components = copy.deepcopy(delivered)
    step = at(submodel(module, "Skills"), "Filling", "Start", "Steps", "Step_0000")
    at(step, "Skill")["value"]["keys"][-1]["value"] = "Polish"
    with pytest.raises(desired.NotDescribed, match="Polish, which no component of the module has"):
        described(module, components)
    module, components = copy.deepcopy(delivered)
    at(step_of(module, "Step_0002"), "Bindings", "Binding_0001", "Value")["value"] = "7.5"
    data = read_spec(FILLING)
    assert data["skills"]["Dispensing"]["parameters"]["FlowRate"]["maximum"] == 5.0
    with pytest.raises(desired.NotDescribed, match="outside"):
        described(module, components)
    # A skill may not offer more than the component it hands the value to can do (the pump: 10 mL).
    module, components = copy.deepcopy(delivered)
    start = at(submodel(module, "Skills"), "Filling", "Start", "Start")
    volume = next(v["value"] for v in start["inputVariables"] if v["value"]["idShort"] == "Volume")
    next(q for q in volume["qualifiers"] if q["type"] == "Maximum")["value"] = "12.0"
    with pytest.raises(desired.NotDescribed, match="more than Dispensing takes"):
        described(module, components)
    # ARSO describes more kinds of step than this module's control runs (a call of another flow).
    module, components = copy.deepcopy(delivered)
    at(step_of(module, "Step_0000"), "Kind")["value"] = "call"
    with pytest.raises(desired.NotDescribed, match="of the kind call"):
        described(module, components)
    # The order of the steps is their Order, not their place in the collection.
    module, components = copy.deepcopy(delivered)
    steps = at(submodel(module, "Skills"), "Filling", "Start", "Steps")
    steps["value"].reverse()
    assert [s.name for s in described(module, components).composites["Filling"].execute] == \
        ["Tare", "NeedleDown", "Dispensing", "Home", "Weigh"]
