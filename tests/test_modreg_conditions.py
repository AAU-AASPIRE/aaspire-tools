"""A primitive's Conditions as the execution model's terms (ARSO 0.16): modreg writes the spec's ST, modsync reads it back."""
from __future__ import annotations

from pathlib import Path

import pytest

from aas_model.constants import LAB
from modgen import SPECS
from modgen.spec import load
from modreg.conditions import NotTerms, parse, skill_conditions
from modreg.profile import signal_concept

HERE = Path(__file__).parent


def conditions(spec, name: str):
    made, used = skill_conditions(spec, name, spec.skills[name], "urn:aas", LAB, signal_concept)
    return made.model_dump(mode="json") if made is not None else None, used


def shape(term: dict):
    """A term as (symbol, meaning or parts, operand)."""
    symbol = term["supplemental_semantic_ids"][0].rsplit("#", 1)[-1] if term["supplemental_semantic_ids"] else ""
    if "Term_00" not in term:
        return symbol, [shape(t) for t in term["term"].values()]
    operand = term.get("Term_01") or {}
    return symbol, term["Term_00"]["supplemental_semantic_ids"][0].rsplit("/", 1)[-1], operand.get("value") if isinstance(
        operand.get("value"), str) else operand.get("Text", {}).get("value")


def test_an_axis_with_a_position_reads_what_its_signals_mean():
    spec = load(SPECS / "stoppering.yaml")
    move, used = conditions(spec, "MoveAxis")
    assert [shape(t) for t in move["Pre"]["term"].values()] == [("eq", "Referenced", "true")]
    assert [shape(t) for t in move["Post"]["term"].values()] == [
        ("eq", "Moving", "false"), ("gt", "Position", "$0 - 0.001"), ("lt", "Position", "$0 + 0.001")]
    assert {s.variable: s.point for s in used.values()} == {
        "Referenced": "LinearAxis_Homed", "Moving": "LinearAxis_Moving", "Position": "LinearAxis_ActualPosition"}
    home, used = conditions(spec, "Home")
    assert [shape(t) for t in home["Post"]["term"].values()] == [("eq", "AtHome", "true")]     # the home switch
    assert used["AtHome"].meaning == f"{LAB}AtHome"


def test_connectives_and_a_signal_no_vocabulary_term_means():
    spec = load(HERE / "modules" / "filler.yaml")
    down, used = conditions(spec, "MoveNeedleDown")
    assert [shape(t) for t in down["Pre"]["term"].values()] == [("not", [("and", [("eq", "AtTop", "true"), ("eq", "AtBottom", "true")])])]
    assert [shape(t) for t in down["Post"]["term"].values()] == [("or", [("geq", "Position", None), ("eq", "AtBottom", "true")])]
    assert down["Post"]["term"]["Term_00"]["term"]["Term_00"]["Term_01"]["value"]["key"][-1]["value"] == "Distance"   # a parameter
    assert used["Position"].meaning == "https://smartproductionlab.aau.dk/variables/NeedleAxis/Position"   # its data point's


def test_what_terms_cannot_state_is_refused():
    with pytest.raises(NotTerms):
        parse("Done AND")
    spec = load(HERE / "modules" / "filler.yaml")
    decl = spec.skills["MoveNeedleUp"].model_copy(update={"postcondition": "Distance > 2"})
    with pytest.raises(NotTerms):
        skill_conditions(spec, "MoveNeedleUp", decl, "urn:aas", LAB, signal_concept)
