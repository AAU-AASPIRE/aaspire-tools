"""How long a skill is expected to take, from its module's spec (modgen.timing): the fixture cell's modules."""
import pytest

from modgen import SPECS, load
from modgen.spec import ModuleSpec, Skill, Step
from modgen.timing import evaluate, expected, names


def spec(name: str) -> ModuleSpec:
    return load(SPECS / f"{name}.yaml")


def test_a_filling_takes_its_moves_at_the_axis_speed_and_its_dose_at_the_flow_rate():
    """Needle down 40 mm and home again at 12.5 mm/s (3.2 s each), the dose Volume / FlowRate (FlowRate bound to
    1.0 in the composite), the scale tared before it (2 s), the weighing 0.2 s: over the
    composite's own parameters, Volume and InsertPosition."""
    filling = expected(spec("filling"), "Filling")
    assert filling.complete and names(filling.expression) == {"Volume", "InsertPosition"}
    assert evaluate(filling.expression, {"Volume": 2.0, "InsertPosition": 40.0}) == pytest.approx(10.6)
    dose = expected(spec("filling"), "Dispensing")
    assert dose.expression == "Volume / FlowRate"                  # a primitive: over its own parameters
    assert evaluate(expected(spec("filling"), "MoveAxis").expression, {"Position": 25.0}) == pytest.approx(2.0)


def test_a_stoppering_and_a_capping_are_numbers_or_take_their_parameters_defaults():
    stoppering = expected(spec("stoppering"), "Stoppering")
    assert isinstance(stoppering.expression, float) and stoppering.complete
    capping = spec("capping")
    crimp = capping.skills["Crimp"]
    assert crimp.after == "Duration"
    head = 2 * 40.0 / capping.equipment["LinearAxis"].position.speed
    assert expected(capping, "Capping").expression == pytest.approx(head + float(crimp.parameters["Duration"].default))


def test_a_sensor_ended_step_the_spec_gives_no_time_for_leaves_the_estimate_partial():
    capping = spec("capping")                     # down until the switch: no distance the spec gives
    capping.skills["Wait"] = Skill(equipment="LinearAxis", command="Down", postcondition="AtHome", timeout="5s")
    capping.composites["Capping"].execute.append(Step(skill="Wait", name="Wait"))
    found = expected(capping, "Capping")
    assert not found.complete and found.unknown == ["Wait"]


def test_the_evaluator_takes_st_arithmetic_and_nothing_else():
    assert evaluate("MAX(2, ABS(3 - 10) / 2) + SQRT(4)", {}) == 5.5
    with pytest.raises(KeyError):
        evaluate("Volume / 2")
    with pytest.raises(ValueError):
        evaluate("__import__('os')")
