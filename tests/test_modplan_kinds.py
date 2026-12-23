"""What kind each input of a SkillInvocation is (``modplan.execution.kinds``, D40): inferred from what its operand links."""
from __future__ import annotations

from test_modplan_execution import EXAMPLES, FIXTURES, _json                                     # noqa: E402

from modplan.execution import (                                                                    # noqa: E402
    SkillInvocation, CallInput, Capability, CapabilityProperty, Element, FixedSubject, Fluent, FormulaOperand, Literal, RequirementSubject,
    RuntimeSubject, State, SubjectRef, kind, kinds, read,
)

PROPS = "S/Set/Cap/PropertySet"


def capability(*inputs) -> Capability:
    """A capability with a fixed subject (0), a unit (1), a requirement (2), a property of one value and a Range."""
    return Capability(
        "aas", "S/Set/Cap", None,
        (FixedSubject("This module", "aas"), RuntimeSubject("Unit", "LiquidProduct"), RequirementSubject("Volume", "FillVolume")),
        properties=(CapabilityProperty(f"{PROPS}/InsertDepth", "InsertDepth", "InsertDepth", Literal("number", 5.0)),
                    CapabilityProperty(f"{PROPS}/FlowRate", "FlowRate", "FlowRate", range=(0.1, 5.0))),
        call=SkillInvocation(tuple(CallInput(f"In{i}", f"Op/In{i}", operand) for i, operand in enumerate(inputs))))


STATION = Element(f"{PROPS}/InsertDepth/Value")
FREE = Element(f"{PROPS}/FlowRate/Value")
RIM = State(SubjectRef(1), "RimHeight", "Variables/Knowledge/RimHeight")


def formula(*arguments) -> FormulaOperand:
    return FormulaOperand(" + ".join(f"$" + str(i) for i in range(len(arguments))), None, arguments)


def test_each_operand_has_the_kind_of_what_it_links():
    assert kinds(capability(Literal("number", 1.0), SubjectRef(2), SubjectRef(1), Fluent("p", "ContentVolume", SubjectRef(1)),
                            RIM, STATION, FREE, Element("Other/Element"), SubjectRef(0))) == {
        "In0": "constant", "In1": "determined", "In2": "determined", "In3": "determined", "In4": "determined",
        "In5": "station", "In6": "free", "In7": "station", "In8": "station"}


def test_a_formula_takes_the_strongest_kind_of_its_arguments():
    cap = capability()
    assert kind(formula(Literal("number", 1.0)), cap) == "constant"
    assert kind(formula(Literal("number", 1.0), STATION), cap) == "station"
    assert kind(formula(STATION, RIM), cap) == "determined"
    assert kind(formula(RIM, FREE, STATION), cap) == "free"


def test_the_examples_inputs_are_determined_or_station_constants():
    """Filling sends the volume the product requires; Occupy and Release the uuid of the unit; MoveTo the shuttle's place."""
    found = {}
    for path in sorted(EXAMPLES.glob("*.json")):
        for cap in read(_json(path)).capabilities:
            found.update({(cap.path.rsplit("/", 1)[-1], name): k for name, k in kinds(cap).items()})
    assert found[("Filling", "Volume")] == "determined"
    assert set(found.values()) <= {"determined", "station", "constant"}


def test_the_fixture_of_call_range_sends_a_free_input():
    cap = read(_json(FIXTURES / "d51-call-range" / "aas.json")).capabilities[0]
    assert kinds(cap) == {"Volume": "constant", "FlowRate": "free"}
