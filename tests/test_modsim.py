"""modsim: a line of the web UI's simulation under bt-controller. The controller itself is stood in for by a script of its
calls; the test with the real one runs where ``BT_CONTROLLER`` or ``BT_CONTROLLER_IMAGE`` is set."""
from __future__ import annotations

import base64
import io
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("pyoxigraph")
pytest.importorskip("aaspire_mas")
from modsim import describe, lab, run                                  # noqa: E402
from modsim.line import Line, Store                                    # noqa: E402

PLACES = {"stoppering": [60, 360, 90], "capping": [120, 840, 0], "filling": [360, 900, 0], "inspection": [600, 360, -90]}
UNIT = "https://smartproductionlab.aau.dk/aas/Order0001Process/tasks/1"
RUN = "https://smartproductionlab.aau.dk/aas/Order0001Process/runs/1"


def line(**more) -> dict:
    return {"modules": [{"id": kind.capitalize(), "kind": kind, "dock": dock, "seconds": 5.0, "spread": 0.0} for kind, dock in PLACES.items()],
            "recipe": ["filling", "stoppering", "capping", "inspection"], "shuttles": 1, "vials": 1, "load": 2, "unload": 2, **more}


def property_(name, value):
    return {"modelType": "Property", "idShort": name, "valueType": "xs:double", "value": str(value)}


def collection(name, *value):
    return {"modelType": "SubmodelElementCollection", "idShort": name, "value": list(value)}


def controlled(line_: dict, seed: int = 1, rejects: str = "RejectingModule", kept: bool = False) -> tuple[Line, dict]:
    """The line with one module per kind, and a batch of one vial as bt-controller sends its calls; ``rejects``: the module
    that takes a rejected one; ``kept``: the run occupies all of it, from before the vial to after it (D93, D94), not the vial."""
    names = {m["id"]: describe.KIND[m["kind"]][0] for m in line_["modules"]}
    env = {"modules": names, "ends": list(dict.fromkeys(("LoadingModule", "UnloadingModule", rejects)))}
    sim = Line(line_, env, Store(""), seed)
    sim.hello()
    docks = {names[m["id"]]: m["dock"] for m in line_["modules"]} | {"LoadingModule": (120, 120, 0), "UnloadingModule": (600, 120, 0), "RejectingModule": (600, 120, 0)}
    ids = iter(range(1000))

    def call(at: str, skill: str, **given) -> dict:
        submodel = base64.urlsafe_b64encode(f"{describe.AAS}{at}/submodels/Skills".encode()).decode().rstrip("=")
        body = {"inoutputArguments": [], "inputArguments": [{"value": {"idShort": k, "value": str(v)}} for k, v in {"Uuid": RUN if kept else UNIT, **given}.items()]}
        sim.call({"id": next(ids), "url": f"http://x/submodels/{submodel}/submodel-elements/{skill}.Start/invoke", "body": json.dumps(body)})
        answer = sim.go_on(sim.now + 60)
        assert answer, f"{at} {skill} is not answered"
        found = {a["value"]["idShort"]: a["value"]["value"] for a in json.loads(answer[0]["body"])["outputArguments"]}
        assert found.get("State", "SUCCESS") == "SUCCESS" and found.get("Accepted", "true") == "true", (at, skill, found)
        return found

    said = {}
    for at in env["ends"] + list(names.values()) if kept else ():
        call(at, "Occupy")
    call("PlanarShuttle1", "Occupy")
    for at, skill in (("LoadingModule", "Loading"), ("FillingModule", "Filling"), ("StopperingModule", "Stoppering"),
                      ("CappingModule", "Capping"), ("InspectionModule", "Inspection"), ("UnloadingModule", "Unloading")):
        if skill == "Unloading" and said["Inspection"].get("Result", "").endswith("Failed"):
            at, skill = rejects, "Rejecting"
        if not kept:
            call(at, "Occupy")
        x, y, theta = describe.place(docks[at])
        call("PlanarShuttle1", "MoveToPosition", X=x, Y=y, Theta=theta)
        said[skill] = call(at, skill)
        if not kept:
            call(at, "Release")
    if kept:
        assert sim.seen[(1, "KeepsPlace")] is True
        call("PlanarShuttle1", "Dismiss")
        assert sim.seen[(1, "KeepsPlace")] is False
    call("PlanarShuttle1", "Release")
    for at in env["ends"] + list(names.values()) if kept else ():
        call(at, "Release")
    return sim, env


def test_a_run_is_told_as_the_agents_runs_are():
    given = line()
    sim, env = controlled(given)
    told = run.told(given, 1, "", env, sim, True)
    assert told["ok"] and told["givenUp"] == 0 and told["span"] == told["log"]["units"][0]["t1"]
    assert told["rate"] == pytest.approx(3600 / told["span"], rel=1e-3)
    assert told["parts"]["work"] == pytest.approx(20.0) and told["parts"]["handling"] == pytest.approx(4.0)
    assert sum(told["parts"].values()) == pytest.approx(told["flow"]) and min(told["parts"].values()) >= -1e-9
    assert told["parts"]["move"] > 3 and 0 < told["parts"]["talk"] < 3
    assert [s["done"] for s in told["modules"]] == [1, 1, 1, 1] and {s["id"] for s in told["modules"]} == {m["id"] for m in given["modules"]}
    log = told["log"]
    assert [s["at"] for s in log["units"][0]["steps"]] == ["Filling", "Stoppering", "Capping", "Inspection"]
    moves = log["shuttles"][0]["moves"]
    assert log["shuttles"][0]["start"] == moves[0]["a"] and [600, 120] in [m["b"] for m in moves]
    assert all(a["b"] == b["a"] and a["t1"] <= b["t0"] + 1e-6 for a, b in zip(moves, moves[1:]))
    assert set(log["docks"]) == {"Infeed", "Outfeed", *(m["id"] for m in given["modules"])}
    ends = {m["from"] for m in log["messages"]} | {m["to"] for m in log["messages"]}
    assert ends == {"Controller", "Table", "Loading", "Unloading", *(m["id"] for m in given["modules"])}
    assert told["messages"] == len(log["messages"]) and "log" not in run.told(given, 1, "", env, sim, False)


def test_what_the_run_keeps_is_told_with_the_vial_it_is_under_way_for():
    told = run.told(line(), 1, "", *reversed(controlled(line(), kept=True)), True)
    assert told["ok"] and [u["n"] for u in told["log"]["units"]] == [1], "the run's own calls are of no vial"
    assert [s["at"] for s in told["log"]["units"][0]["steps"]] == ["Filling", "Stoppering", "Capping", "Inspection"]
    assert told["parts"]["work"] == pytest.approx(20.0) and told["parts"]["handling"] == pytest.approx(4.0)
    assert [s["unit"] for m in told["log"]["moduleSteps"] for s in m["steps"]] == [1] * 4


def test_a_run_is_told_as_far_as_it_is_while_it_is_computed():
    given = line()
    sim, env = controlled(given)
    step = next(c for c in sim.log if c["what"] == "Stoppering")
    sim.log = [c for c in sim.log if c["sent"] <= step["sent"]]
    for ended in ("t1", "ok", "answered"):
        del step[ended]
    sim.now = step["t0"] + 1.5
    told = run.told(given, 1, "", env, sim, True, partial=True)
    unit, now = told["log"]["units"][0], round(sim.now - sim.came_up, 3)
    assert told["span"] == now and not told["ok"] and not told["why"] and unit["t1"] is None
    assert [s["at"] for s in unit["steps"]] == ["Filling", "Stoppering"] and "open" not in unit["steps"][0]
    assert unit["steps"][1]["open"] and unit["steps"][1]["t1"] - unit["steps"][1]["t0"] == pytest.approx(5.0, abs=2e-3)
    assert unit["steps"][1]["t1"] > now and "until" not in json.dumps(told)
    assert next(s for s in told["log"]["moduleSteps"] if s["id"] == "Stoppering")["steps"][0]["open"]
    assert "ok" not in step                                # the run itself is left as it is


def test_a_run_is_told_twice_a_second_and_not_after_its_end():
    now, said = [100.0], []
    following = run.Following(lambda: said.append(now[0]), wall=lambda: now[0])
    for _ in range(8):
        following()
        now[0] += 0.25
    assert said == [100.0, 100.5, 101.0, 101.5]
    following.end()
    now[0] += 5
    following()
    assert len(said) == 4


@pytest.mark.parametrize("follow", [True, False])
def test_the_service_passes_on_how_far_a_run_is(monkeypatch, follow):
    import asyncio
    from modsim.__main__ import Runs, answered

    class Two(Runs):
        async def one(self, line, seed, log):
            tell = line["tell"]
            assert (tell is not None) == follow and Path(line["lab"]).exists()
            if log and tell:
                tell({"seed": seed, "partial": True})
                await asyncio.sleep(0.05)
            return {"seed": seed}

    async def main():
        monkeypatch.setattr(lab, "read", lambda *_: {})
        told = [row async for row in Two(2, "", "").all({}, [1, 2], [1], follow)]
        assert told == ([{"seed": 1, "partial": True}] if follow else []) + [r for r in told if "partial" not in r]
        assert sorted(r["seed"] for r in told if "partial" not in r) == [1, 2]

        code = "import sys; seed = sys.stdin.read(); print('{\"partial\": true}'); print('{\"seed\": ' + seed + '}'); print('oh', file=sys.stderr)"
        process = await asyncio.create_subprocess_exec(sys.executable, "-c", code, **{k: asyncio.subprocess.PIPE for k in ("stdin", "stdout", "stderr")})
        said: list = []
        assert await answered(process, b"7", said.append) == ({"seed": 7}, b"oh\n") and said == [{"partial": True}]
    asyncio.run(main())


@pytest.mark.parametrize("module", ["RejectingModule", "UnloadingModule"])
def test_a_rejected_vial_is_not_a_good_one(module):
    given = line(reject=1)
    sim, env = controlled(given, rejects=module)
    told = run.told(given, 1, "", env, sim, True)
    assert told["ok"] and told["rate"] == 0 and told["log"]["units"][0]["rejected"]
    assert {m["to"] for m in told["log"]["messages"]} == {"Controller", "Table", "Loading", "Unloading", *(m["id"] for m in given["modules"])}


def test_what_came_of_a_batch_that_did_not_end():
    given = line(vials=2)
    sim, env = controlled(given)
    assert run.told(given, 1, "", env, sim, False) | {"modules": []} | {"ok": True, "givenUp": 1, "why": "1 of 2 vials given up"} == \
        run.told(given, 1, "", env, sim, False) | {"modules": []}
    stopped = run.told(given, 1, "the controller stopped", env, sim, False)
    assert not stopped["ok"] and stopped["why"] == "the controller stopped: 1 of 2 vials done" and stopped["rate"] == 0


def test_steps_take_the_times_of_the_agents_runs():
    given = line()
    for module in given["modules"]:
        module["spread"] = 0.5
    from aaspire_mas.baby import simulate
    import random
    sim, _ = controlled(given, seed=7)
    done = next(c for c in sim.log if c["what"] == "Filling")
    assert done["t1"] - done["t0"] == pytest.approx(random.Random(f"{simulate._agent('Filling')} time 7").gauss(5.0, 0.5))


def test_a_call_that_is_not_simulated_fails_and_the_line_goes_on():
    sim, _ = controlled(line())
    submodel = base64.urlsafe_b64encode(f"{describe.AAS}PlanarShuttle1/submodels/Skills".encode()).decode()
    sim.call({"id": 1, "url": f"http://x/submodels/{submodel}/submodel-elements/Stop.Start/invoke",
              "body": json.dumps({"inputArguments": [{"value": {"idShort": "Uuid", "value": UNIT}}], "inoutputArguments": []})})
    answer = json.loads(sim.go_on(sim.now + 5)[0]["body"])
    assert answer["outputArguments"][0]["value"]["value"] == "FAILURE"


def test_what_this_control_does_not_run():
    assert describe.problem(line()) == ""
    assert "leaves out capping" in describe.problem(line(recipe=["filling", "stoppering", "inspection"]))
    assert describe.problem(line(recipe=["filling", "stoppering", "filling", "stoppering", "inspection"], product="urn:two-fills")) == ""
    faulty = line()
    faulty["modules"][0]["faultEvery"] = 5
    assert "operator" in describe.problem(faulty)
    told = run.one(faulty, 3, {})
    assert not told["ok"] and told["seed"] == 3 and "operator" in told["why"]


def test_the_runs_own_process_takes_a_step_twice(monkeypatch, tmp_path, capsys):
    """The service lets a product with two fills through, and the process it starts for the run looks at the line again."""
    given = line(recipe=["filling", "stoppering", "filling", "stoppering", "inspection"], product="https://smartproductionlab.aau.dk/aas/Vial2mLTwoFills")
    (tmp_path / "lab.json").write_text("{}")
    monkeypatch.setattr(run, "one", lambda line_, seed, *_: {"seed": seed, "made": line_["recipe"]})
    monkeypatch.setattr(run.signal, "signal", lambda *_: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(given)))
    assert run.main(["1", "--lab", str(tmp_path / "lab.json")]) == 0
    assert json.loads(capsys.readouterr().out)["made"] == given["recipe"]


def test_a_place_is_where_the_vial_is():
    assert describe.place((60, 360, 90)) == pytest.approx((30, 360, 180)) or describe.place((60, 360, 90)) == pytest.approx((30, 360, -180))
    for at in PLACES.values():
        x, y, rz = describe.dock(*describe.place(at))
        assert (x, y) == pytest.approx(at[:2]) and (rz - at[2]) % 360 == pytest.approx(0)


def test_an_answer_has_the_outputs_its_operation_declares():
    operation = lambda *names: {"modelType": "Operation", "idShort": "Start",                                 # noqa: E731
                                "outputVariables": [{"value": {"idShort": n}} for n in names]}
    skills = {"idShort": "Skills", "submodelElements": [collection("Inspection", collection("Start", operation("Accepted", "ErrorID", "InspectionResult"))),
                                                        collection("Speed", property_("Value", 1))]}
    env = {"modules": {}, "ends": [], "submodels": {f"{describe.AAS}InspectionModule/submodels/Skills": skills}}
    sim = Line(line(modules=[], recipe=[]), env, Store(""), 1)
    names = lambda *of: [a["value"]["idShort"] for a in sim.result(*of)["outputArguments"]]                    # noqa: E731
    said = {"Result": "failed", "InspectionResult": "failed", "Forced": False}
    assert names("InspectionModule", "Inspection", {"Session": UNIT}, True, said) == ["Accepted", "ErrorID", "InspectionResult"]


def test_time_covered():
    assert run.covered([]) == 0 and run.covered([(0, 2), (1, 3), (5, 6), (5.5, 5.7)]) == pytest.approx(4)


def test_the_newest_order_with_the_whole_process(monkeypatch):
    aas = describe.AAS
    shell = lambda name, *submodels: {"id": aas + name, "idShort": name, "submodels": [                       # noqa: E731
        {"keys": [{"value": f"{aas}{name}/submodels/{s}"}]} for s in submodels]}
    graph = lambda *steps: {"modelType": "Submodel", "submodelElements": [                                   # noqa: E731
        collection("Main", collection("Processes", *(collection(s) for s in steps)))]}
    whole = [name for _, name in describe.KIND.values()]
    shells = [shell("Order0003"), shell("Order0003Process", "ProcessStructures"), shell("Order0002", "Order"),
              shell("Order0002Process", "ProcessStructures"), shell("Order0001"), shell("Order0001Process", "ProcessStructures"),
              shell("Vial2mL", "Nameplate", "Parameters")]
    submodels = {f"{aas}Order0003Process/submodels/ProcessStructures": graph("Filling"),
                 f"{aas}Order0002Process/submodels/ProcessStructures": graph(*whole), f"{aas}Order0002/submodels/Order": {"id": "o"},
                 f"{aas}Order0001Process/submodels/ProcessStructures": graph(*whole), f"{aas}Vial2mL/submodels/Parameters": {"id": "p"}}

    def get(self, path, query=None):
        kind, id_, *rest = path.split("/")
        return {"Lanes": {}} if rest else submodels.get(base64.urlsafe_b64decode(id_ + "=" * (-len(id_) % 4)).decode())
    monkeypatch.setattr(lab.AasServer, "listing", lambda self, kind, query=None: shells)
    monkeypatch.setattr(lab.AasServer, "get", get)
    monkeypatch.setattr(lab, "vocabulary", lambda store: "")
    found = lab.read("http://x", "http://y")
    assert found["order"] == "Order0002" and found["routing"] == {"Lanes": {}}
    assert {s["idShort"] for s in found["shells"]} == {"Order0002", "Order0002Process", "Vial2mL"}
    assert set(found["submodels"]) == {k for k in submodels if "Order0002" in k or "Vial2mL" in k}
    # An order made on a process it shares with others names it (D95); the other shared ones stay out.
    shells += [shell("Order0004", "OrderInformation"), shell("VialProcess_0123456789ab", "ProcessStructures"), shell("VialProcess_ba9876543210")]
    submodels[f"{aas}Order0004/submodels/OrderInformation"] = {"submodelElements": [{"idShort": "OrderLines", "value": [
        {"value": [{"idShort": "Process", "value": {"keys": [{"value": f"{aas}VialProcess_0123456789ab"}]}}]}]}]}
    submodels[f"{aas}VialProcess_0123456789ab/submodels/ProcessStructures"] = graph(*whole)
    found = lab.read("http://x", "http://y")
    assert (found["order"], found["process"]) == ("Order0004", f"{aas}VialProcess_0123456789ab")
    assert {s["idShort"] for s in found["shells"]} == {"Order0004", "VialProcess_0123456789ab", "Vial2mL"}
    # A product's own: the newest order of it, whatever steps its process has.
    of = lambda name: {"idShort": "ProductType", "value": {"keys": [{"value": aas + name}]}}                  # noqa: E731
    submodels[f"{aas}Order0003/submodels/OrderInformation"] = {"submodelElements": [{"idShort": "OrderLines", "value": [{"value": [of("TwoFills")]}]}]}
    shells[0] = shell("Order0003", "OrderInformation")
    assert lab.read("http://x", "http://y", f"{aas}TwoFills")["order"] == "Order0003" and lab.read("http://x", "http://y")["order"] == "Order0004"
    with pytest.raises(RuntimeError, match="no order of Syringe has a process yet"):
        lab.read("http://x", "http://y", f"{aas}Syringe")
    shells[0] = shell("Order0003")
    del shells[-3:]
    submodels[f"{aas}Order0002Process/submodels/ProcessStructures"] = submodels[f"{aas}Order0001Process/submodels/ProcessStructures"] = None
    with pytest.raises(RuntimeError, match="every step"):
        lab.read("http://x", "http://y")


def test_what_a_module_uses_up_never_runs_out(monkeypatch):
    """A capability that takes a stopper or an empty vial waits until the store says there is one (D84, D89); an inspection uses nothing up."""
    monkeypatch.setattr(describe, "places", lambda env: [])
    known = {"StopperingModule": ["OccupiedBy", "MaterialAmount"], "InspectionModule": ["OccupiedBy"], "LoadingModule": ["OccupiedBy", "MaterialAmount"]}
    env = {"shells": {}, "modules": {"S": "StopperingModule", "I": "InspectionModule"}, "ends": ["LoadingModule"],
           "submodels": {f"{describe.AAS}{name}/submodels/Variables": {"submodelElements": [collection("Knowledge", *(collection(v) for v in names))]}
                         for name, names in known.items()}}
    store = Store("")
    run.observe(store, env)
    assert {s: v for (s, name), v in store.dirty.items() if name == "MaterialAmount"}.keys() == {f"{describe.AAS}{m}Module" for m in ("Stoppering", "Loading")}


@pytest.mark.skipif(not (os.environ.get("BT_CONTROLLER") or os.environ.get("BT_CONTROLLER_IMAGE")) or not os.environ.get("MODSIM_LAB"),
                    reason="BT_CONTROLLER or BT_CONTROLLER_IMAGE, and MODSIM_LAB (the lab's AASs as modsim.lab reads them)")
def test_the_controller_runs_a_batch():
    told = run.one(line(vials=2), 1, json.loads(Path(os.environ["MODSIM_LAB"]).read_text(encoding="utf-8")), True)
    assert told["ok"], told["why"]
    assert told["span"] > 60 and len(told["log"]["units"]) == 2 and not told["problems"]
