"""The planning domain read from the execution model (`modplan.read.read_execution`): what it reads of a capability, and what it refuses.
(That it is the domain the constraints give is test_modplan_roundtrip.)"""
import copy
from pathlib import Path
import sys

import pytest

from aas_model.constants import EXECUTION_CONDITION, EXECUTION_CONDITION_OPERATOR, EXECUTION_POST
from modplan.domain import PRODUCT, Var
from modplan.read import Unsupported, read_execution

sys.path.insert(0, str(Path(__file__).parent))
from test_modreg_execution_form import built                                                      # noqa: E402


@pytest.fixture(scope="module")
def filling():
    _, _, envs = built("filling")
    return envs


def test_a_capability_is_read_from_its_terms(filling):
    domain = read_execution(filling[0], filling[1:])
    axis, dosing = Var("FillingLinearAxisAAS", "Position"), domain.capabilities["Dosing"]
    assert sorted(domain.capabilities) == ["Dosing", "Filling", "Positioning", "Referencing", "Taring", "Weighing"]
    assert (dosing.skill, dosing.component) == ("Dispense", "Pump")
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
    assert domain.rest == {axis: 0.0, Var("FillingLinearAxisAAS", "Referenced"): True, Var("FillingScaleAAS", "Tared"): True}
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
        read_execution(changed[0], changed[1:])
    return str(e.value)


def test_an_operator_the_domain_cannot_hold_is_refused_by_name(filling):
    """modplan supports conjunctions and the comparisons, assignments and increases of its Domain (section 12 of the specification);
    another operator is refused, naming the capability and the operator."""
    done = []

    def contains(x):
        if x.get("idShort") == "Operator" and x.get("value") == "equal" and not done:
            x["value"] = "contains"
            done.append(x)
    found = refuse(filling, contains)
    assert "does not plan with the operator contains" in found and found.startswith(("Referencing", "Positioning", "Dosing", "Taring", "Weighing", "Filling"))


def as_post_condition(envs, capability: str, keep_effect: bool, operator: str = "equal"):
    """A copy of the AASs where the End effect of `capability` that is an `assign` is also (or instead: not `keep_effect`) a Post
    condition `equal` of the same state and value."""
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
                    term = next(t for t in end["value"] if next(o for o in t["value"] if o["idShort"] == "Operator")["value"] == "assign")
                    check = copy.deepcopy(term)
                    check["semanticId"]["keys"][0]["value"] = EXECUTION_CONDITION
                    operator = next(o for o in check["value"] if o["idShort"] == "Operator")
                    kind = operator_name
                    operator["value"], operator["semanticId"]["keys"][0]["value"] = kind, EXECUTION_CONDITION_OPERATOR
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
    domain = read_execution(filling[0], filling[1:])
    moved = read_execution(*(lambda e: (e[0], e[1:]))(as_post_condition(filling, "Filling", keep_effect=False)))
    assert [(c.var, str(c.expression)) for c in moved.capabilities["Filling"].post] == [(Var(PRODUCT, "ContentVolume"), "= FillVolume")]
    assert moved.capabilities["Filling"].post == domain.capabilities["Filling"].post
    assert goals(moved, "Filling", {"FillVolume": 2.0}) == goals(domain, "Filling", {"FillVolume": 2.0}) == [(Var(PRODUCT, "ContentVolume"), 2.0)]


def test_a_post_condition_that_an_end_effect_establishes_adds_nothing(filling):
    """The check of an effect (same state, same value) is the effect: one constraint, so one goal."""
    domain = read_execution(filling[0], filling[1:])
    both = read_execution(*(lambda e: (e[0], e[1:]))(as_post_condition(filling, "Filling", keep_effect=True)))
    assert both.capabilities["Filling"].post == domain.capabilities["Filling"].post


def test_a_post_condition_that_is_no_equality_is_refused(filling):
    """modplan has goals that are equalities (`plan.goals`); another Post condition has none: refused by name."""
    changed = as_post_condition(filling, "Filling", keep_effect=True, operator="less")
    with pytest.raises(Unsupported, match="Filling: modplan does not plan with the Post condition less"):
        read_execution(changed[0], changed[1:])
