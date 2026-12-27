"""The plans of the line's modules, as the execution model gives them: modreg writes what a capability needs and changes in the
execution model, modplan reads it (`modplan.read`), and the planner finds the plans it always found.

The regression is EXPECTED: the plans (steps, arguments, what runs along, or why there is none) of the cases below, the steps that
reach the rest state, what is discovered and what the check says of each module's skills, recorded on 30 Nov 2026 from the code that
read the ConstraintSet (the old form, then the default), which the execution model reproduced step for step on filling, capping,
stoppering and filling-2 (the round trip that proved it was this file's before the old form was removed). They are not to change
unless the planner is meant to.

**Where the execution model differs by design.** One rule, the specification's 5.7: an explicit Duration wins over the time the End
effects' Rates imply (the old form took the longer of the two). `Capability.stated` marks a Duration read from the execution model. On
the four modules of the line they do not differ: where both exist (Dispensing: `after: Volume / FlowRate`, the rate FlowRate of
ContentVolume) they give the same time, so every plan and timing is as recorded.

**What changed since.** Filling no longer needs an empty container (27 Dec 2026, plan D91): from 1 mL it is planned to the 2 mL asked for,
where it was refused before.
"""
from __future__ import annotations

import functools
from pathlib import Path
import sys

import pytest

from modgen import load
from modsync.described import described

from modplan.check import check
from modplan.discover import discover, task
from modplan.domain import PRODUCT, Domain, Var
from modplan.plan import NoPlan, plan, reach
from modplan.read import read
from modplan.vocabulary import Vocabulary

from modreg import model, profile as profiles
from modreg.profile import component_identity

sys.path.insert(0, str(Path(__file__).parent))
from test_modreg_execution_form import NAMES, SPECS, built as aases                                     # noqa: E402

SYRINGE = {"InnerDiameter": 6.35, "InnerBottomHeight": 11.0, "RimHeight": 66.0, "MinImmersion": -2.0, "MaxImmersion": 3.0}
CONTENT = Var(PRODUCT, "ContentVolume")
# What the tests of modplan and the evaluation of the planners (cell/eval/planners.py) ask: (capability, values, results).
CASES = {
    "filling": [("Filling", {"FillVolume": 2.0}, ("FillWeight",)), ("Filling", {"FillVolume": 15.0}, ("FillWeight",)),
                ("Filling", {"FillVolume": 0.5}, ()), ("Filling", {"FillVolume": 1.0}, ("FillWeight",)),
                ("Filling", {"FillVolume": 2.0}, ("Weight",)),
                ("BottomUpFilling", {"FillVolume": 1.0, **SYRINGE}, ("FillWeight",)),
                ("BottomUpFilling", {"FillVolume": 1.0, **SYRINGE}, ()),
                ("BottomUpFilling", {"FillVolume": 0.25, **SYRINGE}, ()),
                ("BottomUpFilling", {"FillVolume": 0.5, **SYRINGE, "MinImmersion": -1.5, "MaxImmersion": 1.0}, ()),
                ("BottomUpFilling", {"FillVolume": 0.5, **SYRINGE, "MinImmersion": 0.0, "MaxImmersion": 1.0}, ())],
    "stoppering": [("Stoppering", {}, ())],
    "capping": [("Capping", {}, ())],
}
CASES["filling-2"] = CASES["filling"]

EXPECTED = {'filling': {'plans': [('plan',
                        [('Positioning', {'Position': 40.0}, []),
                         ('Dosing', {'FlowRate': 1.0, 'Volume': 2.0}, []),
                         ('Referencing', {}, []),
                         ('Weighing', {}, [])]),
                       ('plan',
                        [('Positioning', {'Position': 40.0}, []),
                         ('Dosing', {'FlowRate': 1.0, 'Volume': 7.5}, []),
                         ('Dosing', {'FlowRate': 1.0, 'Volume': 7.5}, []),
                         ('Referencing', {}, []),
                         ('Weighing', {}, [])]),
                       ('plan',
                        [('Positioning', {'Position': 40.0}, []),
                         ('Dosing', {'FlowRate': 1.0, 'Volume': 0.5}, []),
                         ('Referencing', {}, []),
                         ('Weighing', {}, [])]),
                       ('plan',
                        [('Positioning', {'Position': 40.0}, []),
                         ('Dosing', {'FlowRate': 1.0, 'Volume': 1.0}, []),
                         ('Referencing', {}, []),
                         ('Weighing', {}, [])]),
                       ('no plan', 'Filling has no result Weight'),
                       ('plan',
                        [('Positioning', {'Position': 57.5}, []),
                         ('Dosing', {'FlowRate': 0.396, 'Volume': 1.0}, [('Positioning', {'Position': 25.934}, [])]),
                         ('Referencing', {}, []),
                         ('Weighing', {}, [])]),
                       ('plan',
                        [('Positioning', {'Position': 57.5}, []),
                         ('Dosing', {'FlowRate': 0.396, 'Volume': 1.0}, [('Positioning', {'Position': 25.934}, [])]),
                         ('Referencing', {}, [])]),
                       ('no plan',
                        "FillingModule has no way to BottomUpFilling with {'FillVolume': 0.25, 'InnerDiameter': 6.35, "
                        "'InnerBottomHeight': 11.0, 'RimHeight': 66.0, 'MinImmersion': -2.0, 'MaxImmersion': 3.0}"),
                       ('plan',
                        [('Positioning', {'Position': 57.75}, []),
                         ('Dosing', {'FlowRate': 0.396, 'Volume': 0.5}, [('Positioning', {'Position': 41.967}, [])]),
                         ('Referencing', {}, [])]),
                       ('no plan',
                        "FillingModule has no way to BottomUpFilling with {'FillVolume': 0.5, 'InnerDiameter': 6.35, "
                        "'InnerBottomHeight': 11.0, 'RimHeight': 66.0, 'MinImmersion': 0.0, 'MaxImmersion': 1.0}")],
             'reach': ([('Referencing', {}), ('Taring', {})],
                      ('plan', [('Positioning', {'Position': 40.0}, []), ('Dosing', {'FlowRate': 1.0, 'Volume': 1.0}, []), ('Referencing', {}, []), ('Weighing', {}, [])])),
             'discover': "[Discovered(capability='Filling', ranges={'FillVolume': (0.5, 10.0)}, steps=[Planned(capability='Positioning', "
                         "args={'Position': 40.0}, along=()), Planned(capability='Dosing', args={'FlowRate': 1.0, 'Volume': 0.5}, "
                         "along=()), Planned(capability='Referencing', args={}, along=())])]",
             'checks': {'Filling': []}},
 'capping': {'plans': [('plan', [('Positioning', {'Position': 40.0}, []), ('Crimping', {'Duration': 1.5}, []), ('Referencing', {}, [])])],
             'reach': ([('Referencing', {})], None),
             'discover': "[Discovered(capability='Capping', ranges={}, steps=[Planned(capability='Positioning', args={'Position': 40.0}, "
                         "along=()), Planned(capability='Crimping', args={'Duration': 1.5}, along=()), Planned(capability='Referencing', "
                         'args={}, along=())])]',
             'checks': {'Capping': []}},
 'stoppering': {'plans': [('plan', [('Positioning', {'Position': 40.0}, []), ('Pressing', {}, []), ('Referencing', {}, [])])],
                'reach': ([('Referencing', {})], None),
                'discover': "[Discovered(capability='Stoppering', ranges={}, steps=[Planned(capability='Positioning', args={'Position': "
                            "40.0}, along=()), Planned(capability='Pressing', args={}, along=()), Planned(capability='Referencing', "
                            'args={}, along=())])]',
                'checks': {'Stoppering': []}},
 'filling-2': {'plans': [('plan',
                          [('Positioning', {'Position': 40.0}, []),
                           ('Dosing', {'FlowRate': 1.0, 'Volume': 2.0}, []),
                           ('Referencing', {}, []),
                           ('Weighing', {}, [])]),
                         ('plan',
                          [('Positioning', {'Position': 40.0}, []),
                           ('Dosing', {'FlowRate': 1.0, 'Volume': 7.5}, []),
                           ('Dosing', {'FlowRate': 1.0, 'Volume': 7.5}, []),
                           ('Referencing', {}, []),
                           ('Weighing', {}, [])]),
                         ('plan',
                          [('Positioning', {'Position': 40.0}, []),
                           ('Dosing', {'FlowRate': 1.0, 'Volume': 0.5}, []),
                           ('Referencing', {}, []),
                           ('Weighing', {}, [])]),
                         ('plan',
                          [('Positioning', {'Position': 40.0}, []),
                           ('Dosing', {'FlowRate': 1.0, 'Volume': 1.0}, []),
                           ('Referencing', {}, []),
                           ('Weighing', {}, [])]),
                         ('no plan', 'Filling has no result Weight'),
                         ('plan',
                          [('Positioning', {'Position': 57.5}, []),
                           ('Dosing', {'FlowRate': 0.396, 'Volume': 1.0}, [('Positioning', {'Position': 25.934}, [])]),
                           ('Referencing', {}, []),
                           ('Weighing', {}, [])]),
                         ('plan',
                          [('Positioning', {'Position': 57.5}, []),
                           ('Dosing', {'FlowRate': 0.396, 'Volume': 1.0}, [('Positioning', {'Position': 25.934}, [])]),
                           ('Referencing', {}, [])]),
                         ('no plan',
                          "Filling2Module has no way to BottomUpFilling with {'FillVolume': 0.25, 'InnerDiameter': 6.35, "
                          "'InnerBottomHeight': 11.0, 'RimHeight': 66.0, 'MinImmersion': -2.0, 'MaxImmersion': 3.0}"),
                         ('plan',
                          [('Positioning', {'Position': 57.75}, []),
                           ('Dosing', {'FlowRate': 0.396, 'Volume': 0.5}, [('Positioning', {'Position': 41.967}, [])]),
                           ('Referencing', {}, [])]),
                         ('no plan',
                          "Filling2Module has no way to BottomUpFilling with {'FillVolume': 0.5, 'InnerDiameter': 6.35, "
                          "'InnerBottomHeight': 11.0, 'RimHeight': 66.0, 'MinImmersion': 0.0, 'MaxImmersion': 1.0}")],
               'reach': ([('Referencing', {}), ('Taring', {})],
                      ('plan', [('Positioning', {'Position': 40.0}, []), ('Dosing', {'FlowRate': 1.0, 'Volume': 1.0}, []), ('Referencing', {}, []), ('Weighing', {}, [])])),
               'discover': "[Discovered(capability='Filling', ranges={'FillVolume': (0.5, 10.0)}, steps=[Planned(capability='Positioning', "
                           "args={'Position': 40.0}, along=()), Planned(capability='Dosing', args={'FlowRate': 1.0, 'Volume': 0.5}, "
                           "along=()), Planned(capability='Referencing', args={}, along=())])]",
               'checks': {'Filling': []}}}


@functools.cache
def built(name: str):
    """The spec, the AASs of its module and components (the module's first), and the Domain read from them."""
    spec, envs = aases(name)
    return spec, envs, read(envs[0], envs[1:])


def variables(domain: Domain) -> set[Var]:
    """Every variable of a domain the planner could meet."""
    found = set(domain.rest) | domain.changed()
    for cap in domain.capabilities.values():
        found |= {c.var for c in (*cap.pre, *cap.post, *cap.invariant)} | set(cap.rates) | set(cap.variables.values())
    return found


def outcome(domain: Domain, capability: str, values: dict, results: tuple, start: dict | None = None):
    """The steps (capability, arguments and what runs along) or why there are none."""
    if capability not in domain.capabilities:
        domain = Domain(domain.module, {**domain.capabilities, capability: task(Vocabulary(), capability)}, domain.rest)
    try:
        steps = plan(domain, capability, values, results, start=start)
    except NoPlan as e:
        return "no plan", str(e)
    along = lambda s: [(a.capability, a.args, along(a)) for a in s.along]                # noqa: E731
    return "plan", [(s.capability, s.args, along(s)) for s in steps]


def planned(name: str) -> dict:
    """What EXPECTED records, found for a module."""
    _, envs, domain = built(name)
    found = [(s.capability, s.args) for s in reach(domain, list(domain.rest.items()))]
    wrong = outcome(domain, "Filling", {"FillVolume": 2.0}, (), start={**domain.rest, CONTENT: 1.0}) if "Filling" in domain.capabilities else None
    return {"plans": [outcome(domain, *case) for case in CASES[name]], "reach": (found, wrong),
            "discover": repr(discover(domain, Vocabulary())),
            "checks": {n: [f.step for f in check(domain, composite)] for n, composite in described(envs[0], envs[1:]).composites.items()}}


# ── the domains ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", NAMES)
def test_the_variables_are_keyed_by_the_aas_of_the_subject_and_the_meaning(name):
    spec, _, domain = built(name)
    components = {component_identity(spec, item)[0] for item in spec.equipment}
    assert {v.subject for v in variables(domain)} <= components | {PRODUCT}
    assert variables(domain) & set(domain.rest) == set(domain.rest)


# ── the plans ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", NAMES)
def test_the_plans_are_the_ones_recorded_from_the_constraints(name):
    assert planned(name) == EXPECTED[name]


@pytest.mark.parametrize("name", NAMES)
def test_a_case_of_every_module_has_a_plan(name):
    assert any(kind == "plan" for kind, _ in EXPECTED[name]["plans"])


def test_the_cases_plan_what_the_tests_of_modplan_expect():
    """Beside the record: the plans are plans (the NoPlans are the cases the tests of modplan state as impossible)."""
    _, _, domain = built("filling")
    kind = {(c, v.get("FillVolume"), r): outcome(domain, c, v, r)[0] for c, v, r in CASES["filling"]}
    assert kind[("Filling", 2.0, ("FillWeight",))] == kind[("Filling", 15.0, ("FillWeight",))] == "plan"
    assert kind[("BottomUpFilling", 1.0, ("FillWeight",))] == "plan"
    assert kind[("BottomUpFilling", 0.25, ())] == "no plan"
    steps = outcome(domain, "Filling", {"FillVolume": 2.0}, ("FillWeight",))[1]
    assert [(c, a) for c, a, _ in steps] == [("Positioning", {"Position": 40.0}), ("Dosing", {"FlowRate": 1.0, "Volume": 2.0}),
                                               ("Referencing", {}), ("Weighing", {})]


# ── the one rule the specification makes: an explicit Duration wins over the Rates' time (5.7) ──────

def dosing_duration(domain: Domain, volume: float = 2.0, flow: float = 1.0) -> float | None:
    return domain.capabilities["Dosing"].duration({}, {"Volume": volume, "FlowRate": flow})


def with_after(after: str) -> Domain:
    """The filling module read with Dispensing's Completion After changed."""
    spec = load(SPECS / "filling.yaml")
    spec = spec.model_copy(update={"skills": {**spec.skills, "Dispensing": spec.skills["Dispensing"].model_copy(update={"after": after})}})
    envs = [model.build(p) for p in profiles.describe_all(spec, next(iter(spec.targets)))]
    return read(envs[0], envs[1:])


def test_where_the_duration_and_the_rate_agree_the_time_is_the_same():
    domain = built("filling")[2]
    assert domain.capabilities["Dosing"].stated
    assert dosing_duration(domain) == 2.0 and dosing_duration(domain, 4.0, 2.0) == 2.0


def test_an_explicit_duration_wins_over_the_time_the_rates_imply():
    """2 mL at 1 mL/s is 2 s by the rate; the skill says 1 s: the Duration (1 s) is the time."""
    domain = with_after("Volume / (2 * FlowRate)")
    assert domain.capabilities["Dosing"].stated
    assert dosing_duration(domain) == 1.0


def test_a_duration_longer_than_the_rates_time_is_the_time():
    assert dosing_duration(with_after("2 * Volume / FlowRate")) == 4.0


def test_a_rate_gives_the_time_where_there_is_no_duration():
    """A closed-loop move (no After) takes its way at its speed: no Duration, so the rate's time."""
    domain = built("filling")[2]
    cap = domain.capabilities["Positioning"]
    assert cap.after is None and not cap.stated
    var = next(iter(cap.rates))
    assert cap.duration({var: 0.0, **domain.rest}, {"Position": 25.0}) == 2.0          # 25 mm at 12.5 mm/s
