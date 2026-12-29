"""modorder on a product with two steps of one capability (plan D91), a dual-chamber container: two compounds and two stoppers, each step
with the part its bill of material names. A module is loaded with one part, so different parts of a kind need a module each."""
from __future__ import annotations

import copy

import pytest

pytest.importorskip("rdflib")

from aas_model.part_instances import COMPOUND_A, COMPOUND_B, END_STOPPER, MIDDLE_STOPPER
from aas_model.product_instances import dual_chamber
from modorder import eligibility as e, stock
from modorder.changeover import Line, wanted
from modorder.planning import merged
from modorder.stock import Need
from modplan.execution import read

from test_modorder_eligibility import AAS, FILLING, base, built, prop, twin                             # noqa: F401 - base is a fixture

FILLS, STOPS = ("FrontFilling", "RearFilling"), ("MiddleStoppering", "EndStoppering")


@pytest.fixture
def line(base):                                                                                         # noqa: F811
    return copy.deepcopy({k: v for k, v in base.items() if k not in ("vial", "capping")})


@pytest.fixture(scope="module")
def two():
    """In a vial, which is what aas-model's stoppering module takes."""
    return built(lambda: dual_chamber("TwoChambers", "Two chambers", AAS + "Barrel", (COMPOUND_A, COMPOUND_B), (MIDDLE_STOPPER, END_STOPPER),
                                      container_type="vial", grasp="18.75", stopper="13.0"))


def given(product, *envs):
    judged = e.verdicts(product, list(envs))
    reading = read(merged([product, *envs]))
    return (*e.apart(product, judged, reading, e.barred(judged)), judged, reading)


def offered(reading, module: str, name: str):
    return next(c for c in reading.capabilities if c.aas == AAS + module and c.path.endswith(f"/OfferedCapabilities/{name}"))


def test_each_step_says_which_part_it_puts_in(two):
    assert [stock.part_of(two, step) for step in (*FILLS, *STOPS)] == [COMPOUND_A, COMPOUND_B, MIDDLE_STOPPER, END_STOPPER]
    assert stock.part_of(two, "Inspection") is None
    assert stock.required_at(two, "RearFilling").endswith("RequiredCapabilities/RearFilling")


def test_two_parts_of_a_kind_need_a_module_each_and_which_is_said(two, line):
    _, reasons, judged, _ = given(two, *line.values())
    assert e.unmet(two, judged) == []                                     # each step alone could be done
    assert len(reasons) == 2
    assert all(step in reasons[0] for step in FILLS) and "CompoundA and CompoundB" in reasons[0] and reasons[0].endswith("the line has FillingModule")
    assert "MiddleStopper and EndStopper" in reasons[1]


def test_with_a_module_each_every_step_has_one_of_its_own(two, line):
    more = [twin(line["filling"], "FillingModule", "FillingModule2"), twin(line["stoppering"], "StopperingModule", "StopperingModule2")]
    out, reasons, _, reading = given(two, *line.values(), *more)
    assert reasons == []
    for kind, steps in (("Filling", FILLS), ("Stoppering", STOPS)):
        can = [{s for s in steps if out.fits(offered(reading, module, kind), s)} for module in (f"{kind}Module", f"{kind}Module2")]
        assert sorted(map(len, can)) == [1, 1] and set.union(*can) == set(steps)


def test_the_same_part_twice_is_one_modules(line):
    product = built(lambda: dual_chamber("SameTwice", "The same twice", AAS + "Barrel", (COMPOUND_A,) * 2, (END_STOPPER,) * 2))
    out, reasons, _, reading = given(product, *line.values())
    assert reasons == [] and all(out.fits(offered(reading, "FillingModule", "Filling"), s) for s in FILLS)


def test_a_module_that_meets_one_step_is_kept_for_that_one(two, line):
    small = twin(line["filling"], "FillingModule", "SmallFiller")
    prop(small, FILLING, "FillVolume")["max"] = "0.7"                          # 0.5 mL in front, 1.0 mL in the rear
    out, reasons, _, reading = given(two, *line.values(), small)
    assert not any("Filling" in r for r in reasons)                            # (the stoppers still need two)
    filler = offered(reading, "SmallFiller", "Filling")
    assert out.fits(filler, "FrontFilling") and not out.fits(filler, "RearFilling")
    assert filler in e.allowed(reading, out).capabilities
    assert not out.fits(offered(reading, "FillingModule", "Filling"), "FrontFilling")                   # it is the only one for the rear


def test_a_changeover_gives_each_module_its_part_one_that_holds_it_first():
    one, two = AAS + "FillingModule", AAS + "FillingModule2"
    needed = [Need(role, module, 0.5, unit="mL", capacity=100.0, material=part)
              for role, part in (("Filling", COMPOUND_A), ("Filling2", COMPOUND_B)) for module in (one, two)]
    for holds, expected in (({}, {one: COMPOUND_A, two: COMPOUND_B}), ({two: {"material": COMPOUND_A}}, {one: COMPOUND_B, two: COMPOUND_A})):
        found, reasons = wanted(10, needed, Line(holds=holds))
        assert reasons == [] and {m: w.material for m, w in found.items()} == expected
    _, reasons = wanted(10, [n for n in needed if n.module == one], Line())
    assert "not enough" in reasons[0]
