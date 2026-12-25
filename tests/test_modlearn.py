"""modlearn (plan D65; aas-model execution-model.md 17.11): runs from the trace, fitted to the authored Duration,
written as the LearnedVariables of its Variables."""
import json
from datetime import datetime, timezone

import numpy as np
import pytest

from aas_model.submodel_templates.learned_durations import MIN_TAILS
from modlearn.fit import fit_formula, fit_value
from modlearn.formula import compile_formula
from modlearn.learn import learn, write
from modlearn.model import Aas
from modlearn.trace import Run, parse_csv, runs

MOVE = "sqrt(($2 - $0) * ($2 - $0) + ($3 - $1) * ($3 - $1)) / $4 + $4 / $5 + $6"
CD = "urn:shuttle/submodels/CapabilityDescription"
LAB = "https://smartproductionlab.aau.dk/semantics/"


def test_a_formula_is_evaluated_on_arrays_and_nothing_outside_its_grammar_is():
    f = compile_formula(MOVE)
    assert f([0.0, 0.0, 300.0, 400.0, 500.0, 2000.0, 0.5]) == pytest.approx(500 / 500 + 0.25 + 0.5)
    assert np.allclose(f([np.zeros(2), np.zeros(2), np.array([500.0, 1000.0]), np.zeros(2), 500.0, 2000.0, 0.5]),
                       [1.75, 2.75])
    assert compile_formula("max($0, 2) + min(1, $0) * pi")([3.0]) == pytest.approx(3 + np.pi)
    with pytest.raises(ValueError):
        compile_formula("__import__('os')")


def _moves(n=40, same_distance=False, seed=1):
    rng = np.random.default_rng(seed)
    x1 = np.full(n, 400.0) if same_distance else rng.uniform(100, 900, n)
    args = [np.zeros(n), np.zeros(n), x1, np.zeros(n), 500.0, 2000.0, 0.5]
    seconds = x1 / 420.0 + 420.0 / 2000.0 + 0.3 + rng.normal(0, 0.02, n)
    return args, seconds, np.arange(n, dtype=float) * 1e9


def test_a_move_s_speed_and_overhead_are_fitted_its_acceleration_kept():
    args, seconds, starts = _moves()
    fit = fit_formula(compile_formula(MOVE), args, [4, 6], seconds, starts)
    assert set(fit.parameters) == {4, 6}
    assert fit.parameters[4] == pytest.approx(420.0, rel=0.03)
    assert fit.parameters[4] / 2000.0 + fit.parameters[6] == pytest.approx(0.21 + 0.3, abs=0.03)
    assert fit.residual == "Difference" and abs(fit.quantiles["P50"]) < 0.02
    assert "P95" in fit.quantiles and fit.count == 40


def test_runs_of_one_distance_determine_only_one_parameter():
    args, seconds, starts = _moves(same_distance=True)
    fit = fit_formula(compile_formula(MOVE), args, [4, 6], seconds, starts)
    assert len(fit.parameters) == 1
    assert any("not determined" in note for note in fit.notes)


def test_a_parameter_few_noisy_runs_leave_uncertain_keeps_its_authored_value():
    for seed in range(20):
        rng = np.random.default_rng(seed)
        x = rng.uniform(120.0, 300.0, 14)
        zeros = np.zeros(14)
        args = [zeros, zeros, x, zeros, 500.0, 2000.0, 0.2]
        seconds = x / 500.0 + 0.25 + 0.8 + rng.exponential(0.6, 14)   # like distances, waits the formula does not know
        fit = fit_formula(compile_formula(MOVE), args, [4, 6], seconds, np.arange(14, dtype=float))
        assert len(fit.parameters) <= 1
        assert 50.0 < fit.parameters.get(4, 500.0) < 1000.0


def test_a_value_is_its_runs_quantiles_the_tails_only_from_enough_runs():
    few = fit_value(np.array([10.6, 10.7, 10.8, 10.9, 11.0]), np.arange(5, dtype=float))
    assert few.quantiles["P50"] == pytest.approx(10.8, abs=0.05) and set(few.quantiles) == {"P50"}
    many = fit_value(np.linspace(1, 2, MIN_TAILS), np.arange(MIN_TAILS, dtype=float))
    assert set(many.quantiles) == {"P05", "P25", "P50", "P75", "P95"}


def _csv(rows):
    header = ["", "result", "table", "_time", "_value", "_field", "_measurement", "task", "node", "phase",
              "resource", "capability"]
    lines = ["#datatype,string,long,dateTime:RFC3339,string,string,string,string,string,string,string,string",
             ",".join(header)]
    for r in rows:
        lines.append(",".join(json.dumps(str(r.get(h, ""))) if "," in str(r.get(h, "")) else str(r.get(h, ""))
                              for h in header))
    return "\n".join(lines) + "\n"


def test_a_run_s_service_time_starts_after_its_last_wait_and_only_sent_calls_count():
    t0, base = "2026-12-22T10:00:00Z", 1797933600_000_000_000
    node = {"_measurement": "exec_node", "_time": t0, "task": "urn:t", "node": "04 Occupying_FillingModule"}
    rows = [dict(node, _field="span_id", _value="s1"), dict(node, _field="status", _value="running"),
            dict(node, _field="span_id", _value="s1", capability="Occupying", resource="urn:filling"),
            dict(node, _field="status", _value="succeeded", capability="Occupying", resource="urn:filling"),
            dict(node, _field="end_ns", _value=str(base + 10_500_000_000), capability="Occupying", resource="urn:filling"),
            dict(node, _field="capability_path", _value=CD + "/ModuleControl/Occupying", capability="Occupying",
                 resource="urn:filling"),
            dict(node, _field="inputs", _value='{"Uuid":"urn:t"}', capability="Occupying", resource="urn:filling"),
            {"_measurement": "exec_step", "_time": t0, "task": "urn:t", "node": node["node"], "phase": "cond-wait",
             "_field": "parent_id", "_value": "s1"},
            {"_measurement": "exec_step", "_time": t0, "task": "urn:t", "node": node["node"], "phase": "cond-wait",
             "_field": "end_ns", "_value": str(base + 10_000_000_000)}]
    other = dict(node, node="05 Something")
    rows += [dict(other, _field="span_id", _value="s2"), dict(other, _field="status", _value="succeeded"),
             dict(other, _field="end_ns", _value=str(base + 1))]       # no call: not a run
    found = runs(parse_csv(_csv(rows)))
    assert len(found) == 1
    assert found[0].seconds == pytest.approx(0.5) and found[0].capability == "Occupying"
    assert found[0].inputs == {"Uuid": "urn:t"}


def test_a_run_that_was_ahead_of_what_it_waits_for_is_not_measured():
    t0, base = "2026-12-22T10:00:00Z", 1797933600_000_000_000
    rows = []
    for node, ahead in (("05 MoveToPosition_2", None), ("07 MoveToPosition_3", "2300")):
        point = {"_measurement": "exec_node", "_time": t0, "task": "urn:t", "node": node, "capability": "Transporting",
                 "resource": "urn:shuttle"}
        fields = {"span_id": node[:2], "status": "succeeded", "end_ns": str(base + 4_000_000_000),
                  "capability_path": CD + "/ModuleControl/MoveToPosition", "inputs": '{"Uuid":"urn:t"}'}
        if ahead:
            fields["ahead_ms"] = ahead
        rows += [dict(point, _field=k, _value=v) for k, v in fields.items()]
    assert [r.seconds for r in runs(parse_csv(_csv(rows)))] == [pytest.approx(4.0)]


class FakeServer:
    def __init__(self, items):
        self.items = items      # path -> JSON
        self.calls = []

    def get(self, path, query=None):
        return json.loads(json.dumps(self.items[path])) if path in self.items else None

    def listing(self, kind, query=None):
        return [json.loads(json.dumps({"id": "", **item})) for path, item in self.items.items() if path.startswith(kind + "/")]

    def put(self, kind, item):
        from modreg.service import b64
        self.items[f"{kind}/{b64(item['id'])}"] = item
        return f"PUT {kind} {item['id']}"

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path.endswith("/submodel-refs"):
            self.items[path.rsplit("/", 1)[0]]["submodels"].append(body)
        elif "/submodel-elements" in path:
            sm, _, short = path.partition("/submodel-elements")
            elements = self.items[sm]["submodelElements"]
            if method == "PUT":
                elements[:] = [e for e in elements if e["idShort"] != short.strip("/")]
            elements.append(body)
        return 201


def _ref(*keys):
    return {"type": "ModelReference", "keys": [{"type": t, "value": v} for t, v in keys]}


def _capability_description():
    prop = lambda name, value, learnable: {"idShort": name, "modelType": "SubmodelElementCollection", "value": [
        {"idShort": "Value", "modelType": "Property", "valueType": "xs:double", "value": value,
         "qualifiers": [{"type": "Learnable", "valueType": "xs:boolean", "value": "true"}] if learnable else []}]}
    path = [("Submodel", CD), ("SubmodelElementCollection", "AuxiliaryCapabilities"),
            ("SubmodelElementCollection", "MoveToPosition"), ("SubmodelElementCollection", "CapabilityRelations")]
    subject = lambda i: _ref(*path[:-1], ("SubmodelElementCollection", "SubjectSet"), ("SubmodelElementCollection", ("Resource", "Place")[i]))
    own = lambda name: _ref(("Submodel", CD), ("SubmodelElementCollection", "AuxiliaryCapabilities"),
                            ("SubmodelElementCollection", "MoveToPosition"), ("SubmodelElementCollection", "PropertySet"),
                            ("SubmodelElementCollection", name), ("Property", "Value"))
    arg = lambda first, second, meaning=None: {"modelType": "RelationshipElement", "first": first, "second": second,
                                               **({"supplementalSemanticIds": [{"type": "ExternalReference", "keys": [
                                                   {"type": "GlobalReference", "value": meaning}]}]} if meaning else {})}
    shell = _ref(("AssetAdministrationShell", "urn:shuttle"))
    formula = {"idShort": "Formula", "modelType": "SubmodelElementCollection", "value": [
        {"idShort": "Text", "modelType": "Property", "valueType": "xs:string", "value": MOVE},
        {"idShort": "Arguments", "modelType": "SubmodelElementList", "value": [
            arg(subject(0), subject(0), LAB + "AbsoluteX"), arg(subject(0), subject(0), LAB + "AbsoluteY"),
            arg(subject(1), subject(1), LAB + "AbsoluteX"), arg(subject(1), subject(1), LAB + "AbsoluteY"),
            arg(shell, own("Speed")), arg(shell, own("Acceleration")), arg(shell, own("CallOverhead"))]}]}
    move = {"idShort": "MoveToPosition", "modelType": "SubmodelElementCollection", "value": [
        {"idShort": "PropertySet", "modelType": "SubmodelElementCollection", "value": [
            prop("Speed", "500.0", True), prop("Acceleration", "2000.0", False), prop("CallOverhead", "0.5", True)]},
        {"idShort": "SubjectSet", "modelType": "SubmodelElementCollection", "value": [
            {"idShort": name, "modelType": "SubmodelElementCollection", "value": []} for name in ("Resource", "Place")]},
        {"idShort": "CapabilityRelations", "modelType": "SubmodelElementCollection", "value": [
            {"idShort": "Duration", "modelType": "SubmodelElementCollection", "value": [formula]}]}]}
    loading = {"idShort": "Loading", "modelType": "SubmodelElementCollection", "value": []}
    return {"id": CD, "idShort": "CapabilityDescription", "modelType": "Submodel", "submodelElements": [
        {"idShort": "AuxiliaryCapabilities", "modelType": "SubmodelElementCollection", "value": [move, loading]}]}


def test_the_learner_fits_the_authored_formula_and_writes_beside_it_keeping_what_it_did_not_learn():
    from modreg.service import b64
    server = FakeServer({f"submodels/{b64(CD)}": _capability_description(),
                         f"shells/{b64('urn:shuttle')}": {"id": "urn:shuttle", "submodels": []}})
    args, seconds, _ = _moves()
    moves = [Run("urn:shuttle", "MoveToPosition", CD + "/AuxiliaryCapabilities/MoveToPosition", i * 10**9, float(s),
                 {"X": float(x)}, [{"id": "urn:shuttle", "state": {LAB + "AbsoluteX": 0.0, LAB + "AbsoluteY": 0.0}},
                                   {"id": "urn:place", "state": {LAB + "AbsoluteX": float(x), LAB + "AbsoluteY": 0.0}}])
             for i, (s, x) in enumerate(zip(seconds, args[2]))]
    loads = [Run("urn:shuttle", "Loading", CD + "/AuxiliaryCapabilities/Loading", i * 10**9, 2.0 + 0.01 * i, {"Uuid": "u"})
             for i in range(6)]
    aas = Aas(server)
    learned = learn(aas, moves + loads, "execution: test")
    assert {item.capability for item in learned if item.element} == {"MoveToPosition", "Loading"}
    write(aas, learned)
    sid = "urn:shuttle/submodels/Variables"
    sm = server.items[f"submodels/{b64(sid)}"]
    group = next(e for e in sm["submodelElements"] if e["idShort"] == "LearnedVariables")
    by = {c["idShort"]: {e["idShort"]: e for e in c["value"]} for c in group["value"]}
    move = by["MoveToPosition"]
    assert move["Residual"]["value"] == "Difference" and move["FittedTo"]["value"].startswith(MOVE)
    replaced = {p["value"][0]["value"]["keys"][-2]["value"]: float(p["value"][1]["value"]) for p in move["Parameters"]["value"]}
    assert set(replaced) == {"Speed", "CallOverhead"} and replaced["Speed"] == pytest.approx(420, rel=0.03)
    assert move["Duration"]["value"]["keys"][-1]["value"] == "Duration"
    assert "FittedTo" not in by["Loading"] and float(by["Loading"]["Quantiles"]["value"][0]["value"]) == pytest.approx(2.025, abs=0.02)
    assert server.items[f"shells/{b64('urn:shuttle')}"]["submodels"][0]["keys"][0]["value"] == sid
    # learning the moves again keeps Loading, and the shell's reference is not added twice
    write(aas, learn(aas, moves, "execution: test"))
    sm = server.items[f"submodels/{b64(sid)}"]
    assert [e["idShort"] for e in sm["submodelElements"]] == ["LearnedVariables"]
    assert {c["idShort"] for c in sm["submodelElements"][0]["value"]} == {"MoveToPosition", "Loading"}
    assert len(server.items[f"shells/{b64('urn:shuttle')}"]["submodels"]) == 1


def test_resources_of_a_type_authored_alike_have_one_duration():
    from modreg.service import b64
    def renamed(name, speed="500.0"):
        return json.loads(json.dumps(_capability_description()).replace("urn:shuttle", name).replace('"500.0"', f'"{speed}"'))
    names = ["urn:a", "urn:b", "urn:c"]
    server = FakeServer({f"submodels/{b64(n + '/submodels/CapabilityDescription')}": renamed(n, "900.0" if n == "urn:c" else "500.0")
                         for n in names}
                        | {f"shells/{b64(n)}": {"id": n, "derivedFrom": _ref(("AssetAdministrationShell", "urn:type"))} for n in names})
    args, seconds, _ = _moves(n=60)

    def moves(name, which):
        return [Run(name, "MoveToPosition", name + "/submodels/CapabilityDescription/AuxiliaryCapabilities/MoveToPosition",
                    i * 10**9, float(seconds[i]) + (0.4 if name == "urn:b" else 0.0), {}, [
                        {"id": name, "state": {LAB + "AbsoluteX": 0.0, LAB + "AbsoluteY": 0.0}},
                        {"id": "urn:place", "state": {LAB + "AbsoluteX": float(args[2][i]), LAB + "AbsoluteY": 0.0}}])
                for i in which]
    few = {x.resource: x for x in learn(Aas(server), moves("urn:a", range(12)) + moves("urn:b", range(12, 15))
                                        + moves("urn:c", range(15, 23)), "q")}
    assert few["urn:a"].fit.count == few["urn:b"].fit.count == 15       # b's three runs alone would teach nothing
    assert few["urn:a"].fit.parameters == few["urn:b"].fit.parameters
    assert few["urn:c"].fit.count == 8                                  # authored faster: on its own
    assert few["urn:b"].element.Parameters.value[0].Replaces.value.key[0].value.startswith("urn:b/")     # its own elements
    # however many runs each has: one duration, and a clear difference reported (b is 0.4 s slower)
    both = {x.resource: x for x in learn(Aas(server), moves("urn:a", range(30)) + moves("urn:b", range(30, 60)), "q")}
    a, b = both["urn:a"].fit, both["urn:b"].fit
    assert (a.parameters, a.quantiles, a.count) == (b.parameters, b.quantiles, b.count) and a.count == 60


def test_a_resource_that_differs_clearly_from_its_type_is_reported():
    from modlearn.learn import differing
    rng = np.random.default_rng(1)
    runs = [Run(f"urn:aas/{n}", "c", "p", i * 10**9, 1.0, {}, []) for n in "abc" for i in range(25)]
    noise = rng.normal(0, 0.05, 75)
    assert differing(noise, runs) == []
    one = np.array([r.resource.endswith("c") for r in runs])
    runs, noise = runs + [r for r, c in zip(runs, one) if not c] * 2, np.concatenate([noise, noise[~one], noise[~one]])
    slower = noise + np.array([0.6 if r.resource.endswith("c") else 0.0 for r in runs])
    assert [n.split(" ")[0] for n in differing(slower, runs)] == ["c"]


def test_runs_from_before_a_resource_changed_do_not_count_and_what_they_taught_goes(monkeypatch):
    from modlearn import run
    from modreg.service import b64
    sid = "urn:shuttle/submodels/Variables"
    server = FakeServer({f"submodels/{b64(CD)}": _capability_description(),
                         f"shells/{b64('urn:shuttle')}": {"id": "urn:shuttle", "submodels": [],
                                                          "derivedFrom": _ref(("AssetAdministrationShell", "urn:type"))}})
    at = lambda i: int(1.8e18) + i * 10**9
    calls = lambda name, seconds, which: [Run("urn:shuttle", name, f"{CD}/AuxiliaryCapabilities/{name}", at(i), seconds, {}, [])
                                          for i in which]
    trace = []
    monkeypatch.setattr(run, "query", lambda *a: "")
    monkeypatch.setattr(run, "parse_csv", lambda text: [])
    monkeypatch.setattr(run, "runs", lambda rows: trace)
    monkeypatch.setattr(run, "AasServer", lambda url: server)
    learned = lambda: {e["idShort"]: e for s in server.items[f"submodels/{b64(sid)}"]["submodelElements"] for e in s["value"]}
    trace[:] = calls("Loading", 9.0, range(6))
    run.learn_from_trace("", "", "", "")
    assert set(learned()) == {"Loading"}
    changed = datetime.fromtimestamp(at(100) / 1e9, timezone.utc).isoformat()
    # nothing new yet: what the old runs taught is gone, the authored duration stands
    report = run.learn_from_trace("", "", "", "", valid={"urn:type": changed})
    assert learned() == {} and any("6 left out" in line for line in report)
    trace[:] = calls("Loading", 9.0, range(6)) + calls("Loading", 2.0, range(100, 106))
    run.learn_from_trace("", "", "", "", valid={"urn:type": changed})
    p50 = next(q for q in next(e for e in learned()["Loading"]["value"] if e["idShort"] == "Quantiles")["value"] if q["idShort"] == "P50")
    assert float(p50["value"]) == 2.0
    with pytest.raises(ValueError):
        run.valid_of("urn:type=2026-12-22T14:35:34")


def test_a_value_is_shared_by_the_resources_of_a_type():
    from modreg.service import b64
    description = lambda n: json.loads(json.dumps(_capability_description()).replace("urn:shuttle", n).replace(
        "MoveToPosition", "Claiming"))
    items = {}
    for n, design in (("urn:a", "urn:type"), ("urn:b", "urn:type"), ("urn:other", "urn:type2")):
        sm = description(n)
        capability = sm["submodelElements"][0]["value"][0]
        relations = next(e for e in capability["value"] if e["idShort"] == "CapabilityRelations")
        relations["value"] = [e for e in relations["value"] if e["idShort"] != "Duration"]
        items[f"submodels/{b64(n + '/submodels/CapabilityDescription')}"] = sm
        items[f"shells/{b64(n)}"] = {"id": n, "derivedFrom": _ref(("AssetAdministrationShell", design))}

    def claims(name, seconds, count):
        return [Run(name, "Claiming", name + "/submodels/CapabilityDescription/AuxiliaryCapabilities/Claiming",
                    i * 10**9, seconds, {}, []) for i in range(count)]
    learned = lambda *runs: {x.resource: x.fit for x in learn(Aas(FakeServer(items)), sum(runs, []), "q")}
    few = learned(claims("urn:a", 0.7, 6), claims("urn:b", 1.1, 7), claims("urn:other", 3.0, 6))
    assert few["urn:a"].quantiles == few["urn:b"].quantiles and few["urn:a"].count == 13
    assert few["urn:other"].quantiles["P50"] == 3.0 and few["urn:other"].count == 6     # another type: on its own
    alone = learned(claims("urn:a", 0.7, 6))
    assert alone["urn:b"].quantiles == alone["urn:a"].quantiles and "urn:other" not in alone    # b has not run at all
    many = learned(claims("urn:a", 0.7, 25), claims("urn:b", 1.1, 7))
    assert many["urn:a"].quantiles == many["urn:b"].quantiles and many["urn:a"].count == 32


def test_into_variables_already_there_only_the_learned_variables_are_written():
    from modreg.service import b64
    sid = "urn:shuttle/submodels/Variables"
    state = {"idShort": "State", "modelType": "SubmodelElementCollection", "value": []}
    server = FakeServer({f"submodels/{b64(CD)}": _capability_description(),
                         f"submodels/{b64(sid)}": {"id": sid, "idShort": "Variables", "submodelElements": [state]},
                         f"shells/{b64('urn:shuttle')}": {"id": "urn:shuttle", "submodels": [_ref(("Submodel", sid))]}})
    loads = [Run("urn:shuttle", "Loading", CD + "/AuxiliaryCapabilities/Loading", i * 10**9, 2.0, {}) for i in range(6)]
    aas = Aas(server)
    write(aas, learn(aas, loads, "execution: test"))
    assert [(m, p.rsplit("/", 1)[-1]) for m, p, _ in server.calls] == [("POST", "submodel-elements")]
    elements = server.items[f"submodels/{b64(sid)}"]["submodelElements"]
    assert [e["idShort"] for e in elements] == ["State", "LearnedVariables"]
    write(aas, learn(aas, loads, "execution: test"))
    assert server.calls[-1][0] == "PUT" and server.calls[-1][1].endswith("/submodel-elements/LearnedVariables")
    assert [e["idShort"] for e in server.items[f"submodels/{b64(sid)}"]["submodelElements"]] == ["State", "LearnedVariables"]
