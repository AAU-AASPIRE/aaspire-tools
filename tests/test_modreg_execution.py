"""modreg's validator of the execution model (``modreg.execution``) against the shared fixtures in aas-model
(``tests/fixtures/execution/``, sections 11 and 15 of its ``docs/execution-model.md``), aas-model's example AASs, and the edge
cases of its rules that the fixtures do not reach. Needs aas-model beside this repository (or $AAS_MODEL), the lab vocabulary
and rdflib."""
from __future__ import annotations

import copy
import json
import re

import pytest

from test_modplan_execution import EXAMPLES, FIXTURES, INVALID, VALID, _json, _vocabulary          # noqa: E402

from modplan.execution.model import SEVERITIES                                                     # noqa: E402
from modplan.execution import (                                                                    # noqa: E402
    Capability, Condition, Effect, FixedSubject, Fluent, Literal, OneOf, Outcome, Reading, RuntimeSubject, SubjectRef, Vocabulary, read,
)
from modreg import execution                                                                       # noqa: E402
from modreg.__main__ import report_execution                                                       # noqa: E402
from modreg.environment import Environment                                                         # noqa: E402
from modreg.execution import validate                                                              # noqa: E402
from modreg.execution_levels import _correspondence, _inside, _interval, _within                    # noqa: E402
from modreg.ontology import Blueprint                                                              # noqa: E402
from modreg.service import Refused, Registry                                                       # noqa: E402
from test_modreg_ontology import TINY                                                              # noqa: E402

DOSING = "CapabilityDescription/AuxiliaryCapabilities/Dosing/CapabilityRelations"


def _findings(name: str) -> list[dict]:
    return [f.to_canonical() for f in validate(_json(FIXTURES / name / "aas.json"), _vocabulary(name))]


# ── the fixtures ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", VALID)
def test_a_valid_fixture_has_no_findings(name):
    assert _findings(name) == []


# What the shared fixtures test that is not modreg's: none since D40 (the Call is declarative, so modreg checks its coverage).
NOT_MODREGS: set[str] = set()


STALE: dict[str, str] = {}


@pytest.mark.parametrize("name", [pytest.param(n, marks=pytest.mark.xfail(reason=STALE[n], strict=True)) if n in STALE else n
                                  for n in INVALID if n not in NOT_MODREGS])
def test_an_invalid_fixture_has_exactly_its_finding(name):
    assert _findings(name) == _json(FIXTURES / name / "expected.json")["findings"]


def _codes_of_section_11() -> set[str]:
    """The codes of the table of section 11 of the specification."""
    text = (FIXTURES.parents[2] / "docs" / "execution-model.md").read_text(encoding="utf-8")
    table = text[text.index("## 11."):text.index("## 12.")]
    return set(re.findall(r"^\| `([a-z]+\.[a-z-]+)` \| (?:error|warning)", table, re.MULTILINE))


def test_every_code_of_section_11_but_level_derived_has_a_fixture_and_modreg_checks_them():
    found = [_json(FIXTURES / n / "expected.json")["findings"][0]["code"] for n in INVALID]
    codes = set(found)
    # draft 10: reference.type-element, reference.meaning, declaration.type (d48 to d50)
    assert codes == _codes_of_section_11() - {"level.derived"} and len(codes) == 42
    assert sorted(code for code in codes if found.count(code) > 1) == ["formula.linear", "operand.type", "structure.kind", "structure.operand"]   # d39, d45, d42, d44
    assert len(INVALID) == 47
    assert codes <= set(execution.RULES)
    assert {code for code in execution.SEVERITIES} | set(SEVERITIES) >= codes


# ── the examples ─────────────────────────────────────────────────────────────

def _examples() -> dict:
    environments = [_json(path) for path in sorted(EXAMPLES.glob("*.json"))]
    return {key: [item for env in environments for item in env.get(key, [])] for key in ("assetAdministrationShells", "submodels")}


def test_the_example_aases_have_the_findings_they_are_known_to_have():
    """The module's Dosing, Weighing and Positioning do not carry the End effects of the pump's, the scale's and the axis's
    capabilities they generalize (section 10: no superset until Phase 13's generator writes them), and nothing else is wrong:
    the declarations resolve, the formulas are linear. A change of this list shows here."""
    base = "CapabilityDescription/AuxiliaryCapabilities"
    assert [(f.code, f.severity, f.path) for f in validate(_examples(), _vocabulary())] == [
        ("level.incomplete", "warning", f"{base}/Dosing/CapabilityRelations/EffectSet/End"),
        ("level.incomplete", "warning", f"{base}/Positioning/CapabilityRelations/EffectSet/End"),
        ("level.incomplete", "warning", f"{base}/Weighing/CapabilityRelations/EffectSet/End"),
    ]


OPEN_TIME = ("Vial2mLOpenTimeAAS", "StopperingPressAAS", "OpenTimeBatch0001AAS")


def _open_time() -> dict:
    environments = [_json(EXAMPLES / f"{name}.json") for name in OPEN_TIME]
    return {key: [item for env in environments for item in env.get(key, [])] for key in ("assetAdministrationShells", "submodels")}


def test_the_open_time_example_read_as_one_environment_has_no_findings():
    """The product type with its Process and Event, the press with its Cost and the derived Free, and the batch with its constraint,
    preference and metric (aas-model's examples/aas, draft 2): every element of the draft in one product, press and batch."""
    environment = _open_time()
    assert validate(environment, _vocabulary()) == []
    reading = read(environment, _vocabulary())
    assert sorted(d.kind for d in reading.dynamics) == ["event", "process"]
    assert [c.features for c in reading.capabilities] == [("action-costs", "durative")]
    (derived,) = [k for k in reading.knowledge if k.derivation is not None]
    assert derived.derivation.features == ("derived", "existential-conditions", "negative-conditions")
    assert reading.goal.features == ("metric", "preferences", "trajectory-constraints")


# ── draft 2: what a Process, an Event, a Derivation and a Goal say, beyond the fixtures ──────────────────────

def _changed(name: str, change) -> list[tuple[str, str]]:
    environment = copy.deepcopy(_json(FIXTURES / name / "aas.json"))

    def walk(x):
        if isinstance(x, dict):
            change(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(environment)
    return [(f.code, f.path) for f in validate(environment, _vocabulary(name))]


def test_a_min_or_max_over_a_changing_state_is_allowed_where_the_value_is_read_at_one_instant():
    """d39 is a max over a changing state in an Invariant, which is watched over time; the same formula in a Pre is read at one
    instant, and allowed (5.5)."""
    in_pre = _json(FIXTURES / "d39-formula-linear-min-max" / "aas.json")
    text = json.dumps(in_pre).replace("ConditionSet/Invariant/1/0", "ConditionSet/Pre/1/0")
    found = validate(json.loads(text), _vocabulary("d39-formula-linear-min-max"))
    assert [f.code for f in found if f.code == "formula.linear"] == []


def test_a_goal_with_a_missing_time_or_an_unknown_metric_reference_is_found_where_the_element_is_or_would_be():
    assert _findings("c11-derivation") == [] and _findings("c05-goal-constraints") == []
    # A Within with no Time is a goal.time finding at the constraint; a metric of one reference that is none of the values is
    # metric.unknown at that reference (a preference has no weight since draft 9).
    def drop_time(x):
        if isinstance(x.get("value"), list):
            x["value"] = [e for e in x["value"] if e.get("idShort") != "Time"]
    assert {c for c, _ in _changed("c05-goal-constraints", drop_time)} == {"goal.time"}
    def unknown(x):
        if x.get("idShort") == "ValueReference" and x.get("value", {}).get("type") == "ExternalReference":
            x["value"]["keys"][0]["value"] += "Bogus"
    assert _changed("c12-goal-metric-reference", unknown) == [("metric.unknown", "Goal/Metric/Minimize/ValueReference")]


# ── operators, operands ──────────────────────────────────────────────────────

@pytest.mark.parametrize("op, cardinality, value_type, suits", [
    ("eq", "single", "string", True), ("neq", "single", "boolean", True), ("assign", "single", "reference", True),
    ("unchanged", "single", "number", True), ("measured", "single", "string", True), ("clear", "single", "reference", True),
    ("lt", "single", "number", True), ("increase", "single", "number", True), ("decrease", "single", "number", True),
    ("lt", "single", "string", False), ("geq", "single", "boolean", False), ("increase", "single", "string", False),
    ("in", "single", "number", False), ("add", "single", "reference", False), ("remove", "single", "string", False),
    ("in", "set", "reference", True), ("notin", "set", "string", True), ("add", "set", "reference", True),
    ("remove", "set", "number", True),
    ("eq", "set", "reference", False), ("assign", "set", "reference", False), ("increase", "set", "number", False),
    ("unchanged", "set", "reference", False), ("clear", "set", "reference", False),
])
def test_an_operator_suits_the_cardinality_and_value_type_of_the_table_of_5_4(op, cardinality, value_type, suits):
    assert execution._suits(op, cardinality, value_type) is suits


# ── levels: tighter and wider, subjects by identity ──────────────────────────

def _condition(op: str, x: float) -> Condition:
    return Condition("p", Fluent("p/Term_00", "lab:Position", SubjectRef(0)), op, Literal("number", x))


@pytest.mark.parametrize("general, specific, within", [
    (("geq", 3), ("geq", 5), True),        # a tighter bound
    (("geq", 3), ("geq", 3), True),        # an equal one
    (("geq", 5), ("geq", 3), False),       # a wider one
    (("geq", 3), ("gt", 3), True),
    (("gt", 3), ("geq", 3), False),              # 3 itself is admitted now
    (("gt", 3), ("geq", 3.5), True),
    (("leq", 10), ("lt", 10), True),
    (("lt", 10), ("leq", 10), False),
    (("leq", 10), ("leq", 12), False),
    (("geq", 3), ("eq", 4), True),                 # a value inside the bound
    (("geq", 3), ("eq", 2), False),                # a value outside it contradicts it
    (("eq", 1), ("eq", 1), True), (("eq", 1), ("eq", 2), False),
    (("geq", 3), ("leq", 5), False),          # an upper bound does not tighten a lower one
    (("neq", 1), ("eq", 2), True), (("neq", 1), ("eq", 1), False), (("neq", 1), ("neq", 1), True),
])
def test_a_specific_bound_is_equal_or_tighter_where_it_admits_nothing_the_general_one_does_not(general, specific, within):
    assert _within(_condition(*general), _condition(*specific)) is within


def test_an_eq_true_in_a_specialization_is_met_by_eq_true_and_contradicted_by_a_specific_eq_false():
    from modreg.execution_levels import _counterpart
    fluent = Condition("p", Fluent("p/Term_00", "lab:Weighed", SubjectRef(0)), "eq", Literal("boolean", True))
    false = Condition("q", Fluent("q/Term_00", "lab:Weighed", SubjectRef(0)), "eq", Literal("boolean", False))
    true = Condition("q", Fluent("q/Term_00", "lab:Weighed", SubjectRef(0)), "eq", Literal("boolean", True))
    assert _counterpart(fluent, [false], {0: 0}) is false
    assert _counterpart(fluent, [true], {0: 0}) is True
    assert _counterpart(fluent, [fluent], {0: 0}) is True


def test_an_interval_is_inside_another_at_its_open_and_closed_ends():
    assert _inside(_interval(_condition("eq", 3)), _interval(_condition("geq", 3)))
    assert not _inside(_interval(_condition("geq", 3)), _interval(_condition("eq", 3)))
    assert _inside(_interval(_condition("lt", 3)), _interval(_condition("leq", 3)))


def test_subjects_correspond_by_identity_not_position():
    def capability(*subjects):
        return Capability("aas", "p", None, tuple(subjects))

    axis, pump = FixedSubject("This axis", "urn:axis"), FixedSubject("This pump", "urn:pump")
    unit, other = RuntimeSubject("Unit", "urn:unit"), RuntimeSubject("Shuttle", "urn:shuttle")
    general = capability(axis, unit, RuntimeSubject("Another unit", "urn:unit"))
    specific = capability(pump, other, RuntimeSubject("A unit", "urn:unit"), unit, axis)
    assert _correspondence(general, specific) == {0: 4, 1: 2, 2: 3}       # the n-th of a kind to the n-th
    assert _correspondence(capability(pump), capability(axis)) == {}


# ── effects ──────────────────────────────────────────────────────────────────

def _assign(path: str, value: bool, prop: str = "lab:Weighed") -> Effect:
    return Effect(path, Fluent(f"{path}/Term_00", prop, SubjectRef(0)), "assign", Literal("boolean", value))


def _conflicts(*end, subjects=(FixedSubject("This", "urn:a"),)) -> list[str]:
    capability = Capability("aas", "C", None, subjects, end=tuple(end))
    model = execution._Model(Environment({}), Reading((capability,), (), (), ()), Vocabulary())
    return [f.path for f in execution.effect_conflicts(model)]


def test_two_assigns_of_one_variable_with_different_operands_conflict_at_the_later():
    assert _conflicts(_assign("a", True), _assign("b", False)) == ["b"]
    assert _conflicts(_assign("a", True), _assign("b", False), _assign("c", False)) == ["b", "c"]


def test_the_same_assign_twice_and_assigns_of_different_variables_do_not_conflict():
    assert _conflicts(_assign("a", True), _assign("b", True)) == []
    assert _conflicts(_assign("a", True), _assign("b", False, "lab:Capped")) == []
    volume = Fluent("a/Term_00", "lab:ContentVolume", SubjectRef(0))
    assert _conflicts(Effect("a", volume, "assign", Literal("number", 1.0)),
                      Effect("b", volume, "increase", Literal("number", 2.0))) == []


def test_the_outcomes_of_a_one_of_are_apart_but_each_is_applied_with_the_effects_that_always_happen():
    one = OneOf("lab:FillResult", (Outcome("In", None, (_assign("i", True),)), Outcome("Out", None, (_assign("o", False),))), "one")
    assert _conflicts(one) == []
    assert _conflicts(_assign("a", True), one) == ["o"]


def test_an_outcome_that_restates_its_condition_does_not_conflict_with_the_end_effect_that_wrote_it():
    """The End writes the verdict the Operation answers; each Outcome, selected by it, restates it for the planner."""
    verdict = Fluent("v/Term_00", "lab:InspectionResult", SubjectRef(0))
    passed, failed = Literal("reference", "lab:Passed"), Literal("reference", "lab:Failed")
    def outcome(name, value, selected_by):
        return Outcome(name, None, (Effect(f"{name}/e", verdict, "assign", value),), f"{name}",
                       (Condition(f"{name}/c", verdict, "eq", selected_by),))
    written = Effect("w", verdict, "assign", Literal("reference", "urn:output"))
    assert _conflicts(written, OneOf("lab:InspectionResult", (outcome("P", passed, passed), outcome("F", failed, failed)))) == []
    assert _conflicts(written, OneOf("lab:InspectionResult", (outcome("P", passed, failed),))) == ["P/e"]


# ── the command line and the service ─────────────────────────────────────────

def test_the_command_line_reports_the_findings_of_an_environment_and_fails_on_an_error(capsys):
    assert report_execution([_json(FIXTURES / "d21-effect-target" / "aas.json")], partial=False) is False
    out = capsys.readouterr().out
    assert out.startswith("execution model\n  error: ") and "effect.target: " in out
    assert report_execution([_json(FIXTURES / "d15-operator-equal-measured" / "aas.json")], partial=False) is True
    assert "warning: " in capsys.readouterr().out
    assert report_execution([_json(FIXTURES / "a01-literal-number" / "aas.json")], partial=False) is True
    assert capsys.readouterr().out == ""


def test_a_partial_environment_leaves_out_the_references_that_lead_out_of_it():
    environment = _json(FIXTURES / "d08-reference-unresolved" / "aas.json")
    assert [l.message.split(":")[0] for l in execution.check(environment, _vocabulary())] == ["reference.unresolved"]
    assert execution.check(environment, _vocabulary(), partial=True) == []


@pytest.fixture
def registry(tmp_path):
    (tmp_path / "ontology").mkdir()
    (tmp_path / "ontology" / "tiny.ttl").write_text(TINY, encoding="utf-8")
    return Registry(tmp_path / "registry", Blueprint(tmp_path / "ontology"))


PROFILE = {"aas_type": "ModuleTypeAAS", "id_short": "EmptyModuleAAS"}


def test_the_service_refuses_an_aas_with_an_error_of_the_execution_model(registry, monkeypatch):
    monkeypatch.setattr("modreg.service.check_execution", lambda env, partial: execution.check(
        _json(FIXTURES / "d21-effect-target" / "aas.json"), partial=partial))
    with pytest.raises(Refused) as refused:
        registry.register(PROFILE)
    assert refused.value.status == 422 and refused.value.step == "check"
    assert "effect.target" in refused.value.reasons[-1]


def test_the_service_registers_an_aas_with_a_warning_and_says_so(registry, monkeypatch):
    # The execution model's findings alone: the empty module conforms to no type (test_modreg_conformance.py).
    monkeypatch.setattr("modreg.service.check_conformance", lambda env: [])
    monkeypatch.setattr("modreg.service.check_execution", lambda env, partial: execution.check(
        _json(FIXTURES / "d15-operator-equal-measured" / "aas.json"), partial=partial))
    registration = registry.register(PROFILE)
    assert len(registration.warnings) == 1 and registration.warnings[0].startswith("warning: ")
    assert registry.register(PROFILE).unchanged


def test_a_profile_of_a_module_alone_registers_without_findings_of_the_execution_model(registry, monkeypatch):
    monkeypatch.setattr("modreg.service.check_conformance", lambda env: [])
    assert registry.register(PROFILE).warnings == []
