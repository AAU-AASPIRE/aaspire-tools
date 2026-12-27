"""The planning domain read from the execution model (`modplan.read`): what it reads of a capability, and what it refuses.
(The plans it gives are test_modplan_plans.)"""
import copy
import json
from pathlib import Path
import sys

import pytest

from aas_model.constants import (
    EXECUTION_COST, EXECUTION_FLUENT, EXECUTION_NOT, EXECUTION_POST, EXECUTION_RELATION, EXECUTION_TERM_VALUE, EXEC_ASSIGN, OM_EQ, OM_IN, OM_LT, OM_NOT,
    STATE_DERIVATION,
)
from modplan.domain import PRODUCT, Var
from modplan.read import Unsupported, read

sys.path.insert(0, str(Path(__file__).parent))
from test_modreg_execution_form import built                                                      # noqa: E402


@pytest.fixture(scope="module")
def filling():
    _, envs = built("filling")
    return envs


def test_a_capability_is_read_from_its_terms(filling):
    domain = read(filling[0], filling[1:])
    axis, dosing = Var("FillingLinearAxis", "Position"), domain.capabilities["Dosing"]
    assert sorted(domain.capabilities) == ["Dosing", "Filling", "Positioning", "Referencing", "Taring", "Weighing"]
    assert (dosing.skill, dosing.component) == ("Dispensing", "Pump")
    assert [(c.var, str(c.expression)) for c in dosing.pre] == [(axis, ">= FillPosition")]
    assert [(c.var, str(c.expression)) for c in dosing.post] == [(Var(PRODUCT, "ContentVolume"), "+= Volume"),
                                                                 (Var(PRODUCT, "Weighed"), "= false")]
    # A During effect is a definition that holds while it runs: an Invariant "=" the formula.
    assert [str(c.expression) for c in dosing.invariant if c.var.meaning == "OutletImmersion"][0].startswith("= LinearAxisPosition - NestPosition")
    # The Rate of the End effect, and the Duration.
    assert dosing.rates == {Var(PRODUCT, "ContentVolume"): "FlowRate"} and str(dosing.after) == "= Volume / FlowRate"
    assert dosing.variables["LinearAxisPosition"] == axis and dosing.variables["RimHeight"] == Var(PRODUCT, "RimHeight")
    # What the Post gives the skill is what it is given.
    assert [(c.prop, str(c.expression)) for c in domain.capabilities["Positioning"].post] == [("Position", "given")]
    # The rest state is what Resetting leaves; the results are the vocabulary's.
    assert domain.rest == {axis: 0.0, Var("FillingLinearAxis", "Referenced"): True, Var("FillingScale", "Tared"): True}
    assert list(domain.capabilities["Filling"].results) == ["FillWeight"]


def refuse(envs, change) -> str:
    changed = copy.deepcopy(envs)

    def walk(x):
        if isinstance(x, dict):
            change(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(changed)
    with pytest.raises(Unsupported) as e:
        read(changed[0], changed[1:])
    return str(e.value)


def test_an_operator_the_domain_cannot_hold_is_refused_by_name(filling):
    """modplan supports conjunctions and the comparisons, assignments and increases of its Domain (section 12 of the specification);
    another operator is refused, naming the capability and the operator."""
    done = []

    def contains(x):
        if _symbol(x) == OM_EQ and x.get("semanticId", {}).get("keys", [{}])[0].get("value") == EXECUTION_RELATION and not done \
                and "semantics/Tared" in str(x):                        # the module's own to plan: what is the line's it does not read
            x["supplementalSemanticIds"] = [_reference(OM_IN)]          # the operator is the relation's supplemental semanticId
            done.append(x)
    found = refuse(filling, contains)
    assert "does not plan with the operator in" in found and found.startswith(("Referencing", "Positioning", "Dosing", "Taring", "Weighing", "Filling"))


def _reference(iri: str) -> dict:
    return {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": iri}]}


def _symbol(term: dict):
    """The operator symbol a relation or effect carries as its supplemental semanticId."""
    ids = term.get("supplementalSemanticIds") or []
    return ids[0]["keys"][0]["value"] if len(ids) == 1 else None


def as_post_condition(envs, capability: str, keep_effect: bool, operator: str = OM_EQ):
    """A copy of the AASs where the End effect of `capability` that is an `assign` is also (or instead: not `keep_effect`) a Post
    condition `eq` of the same state and value."""
    changed, operator_name = copy.deepcopy(envs), operator
    for env in changed:
        for submodel in env["submodels"]:
            if submodel["idShort"] != "CapabilityDescription":
                continue
            for held in submodel["submodelElements"]:
                for box in held["value"]:
                    if box["idShort"] != capability:
                        continue
                    relations = next(e for e in box["value"] if e["idShort"] == "CapabilityRelations")
                    effects = next(e for e in relations["value"] if e["idShort"] == "EffectSet")
                    end = next(e for e in effects["value"] if e["idShort"] == "End")
                    term = next(t for t in end["value"] if _symbol(t) == EXEC_ASSIGN and "ContentVolume" in json.dumps(t))
                    check = copy.deepcopy(term)
                    check["semanticId"]["keys"][0]["value"] = EXECUTION_RELATION
                    check["supplementalSemanticIds"] = [_reference(operator_name)]
                    conditions = next(e for e in relations["value"] if e["idShort"] == "ConditionSet")
                    conditions["value"].append({"idShort": "Post", "modelType": "SubmodelElementCollection", "value": [check],
                                                "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": EXECUTION_POST}]}})
                    if not keep_effect:
                        end["value"].remove(term)
                        if not end["value"]:
                            effects["value"].remove(end)
                        if not effects["value"]:
                            relations["value"].remove(effects)
                    return changed
    raise AssertionError(capability)


def test_a_post_condition_is_a_goal_as_the_post_of_the_old_form_was(filling):
    """The old form's Post was both what a capability does and what it has to reach; the planner's goals are its `=` Posts
    (plan.goals). A Post condition `= v` is read as such a goal: Filling's `ContentVolume = FillVolume` as a Post condition instead of
    an End effect is the same constraint, and the same goals."""
    from modplan.plan import goals
    domain = read(filling[0], filling[1:])
    moved = read(*(lambda e: (e[0], e[1:]))(as_post_condition(filling, "Filling", keep_effect=False)))
    assert (Var(PRODUCT, "ContentVolume"), "= FillVolume") in [(c.var, str(c.expression)) for c in moved.capabilities["Filling"].post]
    assert sorted(moved.capabilities["Filling"].post, key=str) == sorted(domain.capabilities["Filling"].post, key=str)
    assert sorted(goals(moved, "Filling", {"FillVolume": 2.0}), key=str) == sorted(goals(domain, "Filling", {"FillVolume": 2.0}), key=str) \
        == [(Var(PRODUCT, "ContentVolume"), 2.0), (Var(PRODUCT, "Weighed"), True)]


def test_a_post_condition_that_an_end_effect_establishes_adds_nothing(filling):
    """The check of an effect (same state, same value) is the effect: one constraint, so one goal."""
    domain = read(filling[0], filling[1:])
    both = read(*(lambda e: (e[0], e[1:]))(as_post_condition(filling, "Filling", keep_effect=True)))
    assert sorted(both.capabilities["Filling"].post, key=str) == sorted(domain.capabilities["Filling"].post, key=str)


def test_a_post_condition_that_is_no_equality_is_refused(filling):
    """modplan has goals that are equalities (`plan.goals`); another Post condition has none: refused by name."""
    changed = as_post_condition(filling, "Filling", keep_effect=True, operator=OM_LT)
    with pytest.raises(Unsupported, match="Filling: modplan does not plan with the Post condition lt"):
        read(changed[0], changed[1:])


# ── draft 2: min/max, a Cost, and what modplan refuses ───────────────────────

FIXTURES = Path(__file__).resolve().parents[2] / "aas-model" / "tests" / "fixtures" / "execution"


def _elements(envs, submodel: str, wanted):
    """The elements (of the AAS environments' submodel) where `wanted` holds, with the collection holding each."""
    found = []
    for env in envs:
        for sm in env["submodels"]:
            if sm["idShort"] == submodel:
                def walk(parent):
                    for child in parent:
                        if wanted(child):
                            found.append((child, parent))
                        if isinstance(child.get("value"), list):
                            walk(child["value"])
                walk(sm["submodelElements"])
    return found


def _fixture(name: str, submodel: str, idshort: str) -> dict:
    import json
    environment = json.loads((FIXTURES / name / "aas.json").read_text(encoding="utf-8"))
    return next(e for e, _ in _elements([environment], submodel, lambda e: e.get("idShort") == idshort))


def _dosing_relations(envs) -> dict:
    # The first whose Duration is a formula (Occupying's and Releasing's are a nominal value).
    return next(e for e, _ in _elements(envs, "CapabilityDescription", lambda e: e.get("idShort") == "CapabilityRelations"
                                        and any(c.get("idShort") == "Duration" and any(d.get("idShort") == "Formula" for d in c["value"])
                                                for c in e["value"])))


def test_a_duration_with_a_max_is_read_and_evaluates(filling):
    changed = copy.deepcopy(filling)
    duration = next(c for c in _dosing_relations(changed)["value"] if c["idShort"] == "Duration")
    formula = next(c for c in duration["value"] if c["idShort"] == "Formula")
    text = next(c for c in formula["value"] if c["idShort"] == "Text")      # draft 10: the Formula's Text
    text["value"] = "max(2, $0 / $1)"           # Arguments: Volume, FlowRate (draft 7: by index)
    dosing = read(changed[0], changed[1:]).capabilities["Dosing"]
    assert dosing.stated and str(dosing.after) == "= max(2, Volume / FlowRate)"
    assert dosing.duration({}, {"Volume": 1.0, "FlowRate": 0.1}) == pytest.approx(10.0)
    assert dosing.duration({}, {"Volume": 0.1, "FlowRate": 1.0}) == 2.0


def test_a_cost_is_kept_on_the_capability_and_not_planned_with(filling):
    changed = copy.deepcopy(filling)
    relations = _dosing_relations(changed)
    relations["value"].append({"idShort": "Cost", "modelType": "SubmodelElementCollection",
                               "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": EXECUTION_COST}]},
                               "value": [{"idShort": "Value", "modelType": "Property", "valueType": "xs:double", "value": "2.5",
                                          "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": EXECUTION_TERM_VALUE}]}}]})
    domain, plain = read(changed[0], changed[1:]), read(filling[0], filling[1:])
    assert str(domain.capabilities["Dosing"].cost) == "= 2.5" and plain.capabilities["Dosing"].cost is None
    assert domain.capabilities["Dosing"].post == plain.capabilities["Dosing"].post                  # nothing else changes


def _with(envs, aas: int, submodel: str, collection: str, element: dict):
    changed = copy.deepcopy(envs)
    next(e for e, _ in _elements([changed[aas]], submodel, lambda e: e.get("idShort") == collection))["value"].append(copy.deepcopy(element))
    return changed


@pytest.mark.parametrize("fixture, element, feature", [
    ("c09-process", "Processes", "processes (Variables/Knowledge/Processes/OpenClock)"),
    ("c10-event", "Events", "events (Variables/Knowledge/Events/Spoil)"),
])
def test_a_process_or_an_event_of_the_modules_knowledge_is_refused_by_name(filling, fixture, element, feature):
    changed = _with(filling, 1, "Variables", "Knowledge", _fixture(fixture, "Variables", element))
    with pytest.raises(Unsupported, match="FillingLinearAxis: modplan does not plan with " + feature.replace("(", r"\(").replace(")", r"\)")):
        read(changed[0], changed[1:])


def test_a_variable_with_a_derivation_that_a_term_reads_is_refused_by_name(filling):
    """modplan has no derived variables: it does not expand a Derivation (the quantifiers of the usual ones are refused too)."""
    changed = copy.deepcopy(filling)
    referenced = next(e for e, _ in _elements([changed[1]], "Variables", lambda e: e.get("idShort") == "Referenced"))
    referenced["value"].append(_fixture("c11-derivation", "Variables", "Derivation"))
    assert referenced["value"][-1]["semanticId"]["keys"][0]["value"] == STATE_DERIVATION
    with pytest.raises(Unsupported, match="does not plan with the derived variable Referenced"):
        read(changed[0], changed[1:])


@pytest.mark.parametrize("fixture, feature", [
    ("c05-goal-constraints", "trajectory constraints"), ("c06-goal-preferences", "preferences"), ("c07-goal-metric", "preferences"),
    ("c08-goal-metric-state", "a metric"),
])
def test_a_goal_with_constraints_preferences_or_a_metric_is_refused_by_name(filling, fixture, feature):
    import json
    environment = json.loads((FIXTURES / fixture / "aas.json").read_text(encoding="utf-8"))
    goal = next(s for s in environment["submodels"] if s["idShort"] == "Goal")
    changed = copy.deepcopy(filling)
    changed[0]["submodels"].append(goal)
    changed[0]["assetAdministrationShells"][0].setdefault("submodels", []).append(
        {"type": "ModelReference", "keys": [{"type": "Submodel", "value": goal["id"]}]})
    with pytest.raises(Unsupported, match="FillingModule: modplan does not plan with " + feature):
        read(changed[0], changed[1:])


# ── draft 6: a bare Fluent, Not of one, and a Fluent as the operand ──────────

def _terms_of(envs, capability: str, phase: str) -> dict:
    """The phase collection (Pre, Invariant) of the capability's relations, in whichever AAS holds the capability."""
    boxes = [box for box, _ in _elements(envs, "CapabilityDescription", lambda e: e.get("idShort") == capability
                                         and any(c.get("idShort") == "CapabilityRelations" for c in e.get("value") or ()))]
    relations = next(c for c in boxes[0]["value"] if c.get("idShort") == "CapabilityRelations")
    conditions = next(c for c in relations["value"] if c.get("idShort") == "ConditionSet")
    return next(c for c in conditions["value"] if c.get("idShort") == phase)


def test_a_boolean_is_an_eq_true_and_its_negation_a_comparison_the_domain_only_checks(filling):
    positioning = read(filling[0], filling[1:]).capabilities["Positioning"]
    assert [(c.var, str(c.expression)) for c in positioning.pre] == [(Var("FillingLinearAxis", "Referenced"), "= true")]
    changed = copy.deepcopy(filling)
    pre = _terms_of(changed, "Positioning", "Pre")
    (relation,) = pre["value"]
    pre["value"] = [{"idShort": "Term_00", "modelType": "SubmodelElementCollection", "value": [{**relation, "idShort": "Term_00"}],
                     "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": EXECUTION_NOT}]},
                     "supplementalSemanticIds": [{"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": OM_NOT}]}]}]
    negated = read(changed[0], changed[1:]).capabilities["Positioning"]
    assert [(c.var, str(c.expression)) for c in negated.pre] == [(Var("FillingLinearAxis", "Referenced"), "!= true")]


def test_the_negation_of_anything_but_a_boolean_eq_is_refused_by_name(filling):
    changed = copy.deepcopy(filling)
    pre = _terms_of(changed, "Dosing", "Pre")
    relation = pre["value"][0]
    pre["value"] = [{"idShort": "Term_00", "modelType": "SubmodelElementCollection", "value": [{**relation, "idShort": "Term_00"}],
                     "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": EXECUTION_NOT}]},
                     "supplementalSemanticIds": [{"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": OM_NOT}]}]}]
    with pytest.raises(Unsupported, match="Dosing: modplan does not plan with a negation"):
        read(changed[0], changed[1:])


def test_a_fluent_as_the_operand_is_the_state_of_another_property_or_subject(filling):
    """Position(axis) >= Position(unit): the operand names the other state, as a formula's Argument does, and reads it where the term is
    evaluated."""
    changed = copy.deepcopy(filling)
    pre = _terms_of(changed, "Dosing", "Pre")
    relation = pre["value"][0]
    first = next(c for c in relation["value"] if c["idShort"] == "Term_00")
    other = copy.deepcopy(first)
    other["idShort"] = "Term_01"
    subject = next(c for c in other["value"] if c["idShort"] == "Subject")
    subject["value"]["keys"][-1]["value"] = "Unit"                              # the unit of the product
    relation["value"] = [first, other]
    dosing = read(changed[0], changed[1:]).capabilities["Dosing"]
    constraint = dosing.pre[0]
    assert constraint.var == Var("FillingLinearAxis", "Position") and str(constraint.expression) == ">= Position"
    assert dosing.variables["Position"] == Var(PRODUCT, "Position") and dosing.variables[constraint.prop] == constraint.var   # two names
    assert dosing.operand(constraint.expression, {}, {Var(PRODUCT, "Position"): 7.0}) == 7.0
