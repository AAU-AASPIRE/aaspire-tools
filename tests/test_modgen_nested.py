"""A module level skill as a step of another (modgen.nested): written out in primitives before anything else sees it."""
import pytest

from modgen import SPECS, read_spec
from modgen.nested import flat
from modgen.spec import ModuleSpec, Parallel, linear
from modsync.compare import expected

VOLUME = {"unit": "mL", "minimum": 0.5, "maximum": 5.0, "default": 1.0}
FILL = {"Volume": "Volume"}


def filling(skills: dict, **more) -> ModuleSpec:
    """The filling module with more module level skills."""
    data = read_spec(SPECS / "filling.yaml")
    return ModuleSpec.model_validate(flat({**data, "composites": {**data["composites"], **skills}, **more}))


def twice(**changes) -> dict:
    return {"FillTwice": {"parameters": {"Volume": VOLUME}, "execute": [{"Filling": FILL, "as": "First"}, {"Filling": FILL, "as": "Second"}],
                          "results": {"FillWeight": "Second.FillWeight"}} | changes}


def test_its_steps_are_written_into_the_one_that_uses_it():
    spec = filling(twice())
    once, both = spec.composites["Filling"], spec.composites["FillTwice"]
    assert [s.name for s in both.execute] == [f"{n}_{s.name}" for n in ("First", "Second") for s in once.execute]
    assert [s.skill for s in both.execute] == 2 * [s.skill for s in once.execute]
    doses = [s for s in both.execute if s.skill == "Dispensing"]
    assert [s.bind for s in doses] == 2 * [{"Volume": "Volume", "FlowRate": 1.0}]
    # What it does not hand on takes the used skill's default.
    assert [s.bind for s in both.execute if s.skill == "MoveAxis"] == 2 * [{"Position": 40.0}]
    assert both.results == {"FillWeight": "Second_Weigh.Weight"}
    assert [(s.skill, s.name) for s in both.stop] == [("Home", "First_Home")]          # the used skill's, once
    # The program is made of primitives, as every other: no FORTE has to be built.
    assert {t for n, t in expected(spec, "pi").fbs.items() if n.startswith("FillTwice.Execute.") and "::SK_" in t} == \
        {f"filling::SK_{s.skill}" for s in once.execute}


def test_a_skill_that_uses_none_is_left_as_it_is():
    data = read_spec(SPECS / "filling.yaml")
    assert flat(data) is data


def test_what_is_handed_on_may_be_computed():
    """A formula, a result of the skill before and a constant go where the used skill reads its parameter, in its formulas too."""
    spec = filling({
        "Topped": {"offered": False, "parameters": {"Volume": VOLUME, "Extra": {"unit": "mL", "minimum": 0.0, "maximum": 1.0, "default": 0.5}},
                   "execute": [{"Dispensing": {"Volume": "min(10.0, Volume + Extra)"}}, "Weigh"], "results": {"Weight": "Weigh.Weight"}},
        "Tops": {"parameters": {"Volume": VOLUME}, "execute": [
            {"Topped": {"Volume": "Volume", "Extra": 0.25}, "as": "A"},
            {"Topped": {"Volume": "max(0.5, min(5.0, 5.0 - A.Weight))"}, "as": "B"}],
            "results": {"Total": "A.Weight + B.Weight"}}})
    tops = spec.composites["Tops"]
    assert [s.bind["Volume"] for s in tops.execute if s.skill == "Dispensing"] == [
        "min(10.0, Volume + 0.25)", "min(10.0, (max(0.5, min(5.0, 5.0 - A_Weigh.Weight))) + 0.5)"]
    assert tops.results == {"Total": "A_Weigh.Weight + B_Weigh.Weight"}
    assert not spec.composites["Topped"].offered


def test_blocks_and_skills_that_use_skills_that_use_skills():
    spec = filling({
        "Rise": {"offered": False, "parameters": {"Volume": VOLUME}, "execute": [
            {"parallel": [[{"Dispensing": {"Volume": "Volume"}}], [{"MoveAxis": {"Position": 40.0}}]], "as": "Both"},
            "Weigh", {"if": {"operand": "Weigh.Weight", "op": "lt", "value": 0.5}, "then": [{"Dispensing": {"Volume": 0.5}}], "as": "Low"}]},
        "Fill": {"offered": False, "parameters": {"Volume": VOLUME}, "execute": [{"Rise": FILL}, "Home"]},
        "Whole": {"parameters": {"Volume": VOLUME}, "execute": [{"Fill": FILL, "as": "One"}, {"Fill": {"Volume": 2.0}, "as": "Two"}]}})
    whole = spec.composites["Whole"].execute
    assert not linear(whole) and isinstance(whole[0], Parallel)
    assert [n.name for n in whole] == [f"{f}_{n}" for f in ("One", "Two") for n in ("Rise_Both", "Rise_Weigh", "Rise_Low", "Home")]
    assert whole[2].condition.operand == "One_Rise_Weigh.Weight" and whole[4].branches[0][0].bind["Volume"] == 2.0


def test_a_procedure_may_use_a_skill():
    data = read_spec(SPECS / "filling.yaml")
    spec = filling({"Ready": {"offered": False, "execute": ["Home", "Tare"]}},
                   procedures={**data["procedures"], "Resetting": ["Ready"]})
    assert [(s.skill, s.name) for s in spec.procedures["Resetting"]] == [("Home", "Ready_Home"), ("Tare", "Ready_Tare")]


@pytest.mark.parametrize("skills, message", [
    (twice(execute=[{"Filling": {"Colour": 1.0}}], results={}), "Filling has no parameter Colour"),
    (twice(execute=[{"Filling": {"Volume": 20.0}}], results={}), "beyond the limits of the skill used"),
    (twice(parameters={"Volume": {**VOLUME, "maximum": 12.0}}), "beyond the limits of the skill used"),
    (twice(execute=[{"Filling": {"Volume": "2 * Volume + 1"}}], results={}), "beyond the limits of the skill used"),
    (twice(execute=[{"Filling": FILL}, {"Filling": {"Volume": "Filling.FillWeight"}}], results={}), "beyond the limits of the skill used"),
    (twice(results={"FillWeight": "Third.FillWeight"}), "Third"),
    (twice(execute=["FillTwice"]), "a skill cannot use itself"),
    ({"A": {"execute": ["B"]}, "B": {"execute": ["A"]}}, "A uses B uses A"),
    (twice(execute=[{"parallel": [["Filling"], ["Filling"]]}], results={}), "two branches use"),
    ({"Asks": {"parameters": {"Volume": VOLUME}, "execute": [
        {"if": {"operand": "Volume", "op": "gt", "value": 1.0}, "then": ["Tare"]}]}, "Told": {"execute": [{"Asks": {"Volume": 2.0}}]}},
     "a condition compares a parameter or a step's result"),
])
def test_what_does_not_fit_is_an_error(skills, message):
    with pytest.raises(ValueError, match=message):
        filling(skills)
