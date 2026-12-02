"""Binding a composite's inputs by meaning (``modplan.bind``, D40)."""
from __future__ import annotations

import pytest

from modplan.bind import Ambiguous, Source, bind


def test_the_unit_then_the_requirement_then_a_property_then_a_new_range():
    found = bind({"RimHeight": "RimHeight", "Volume": "FillVolume", "NestPosition": "NestPosition", "FlowRate": "FlowRate"},
                 unit={"RimHeight", "ContentVolume"}, requirements={"FillVolume", "FillWeight"},
                 properties={"NestPosition": ["axis"], "FillVolume": ["pump"]})
    assert found == {"RimHeight": Source("unit", "RimHeight"), "Volume": Source("requirement", "FillVolume"),
                     "NestPosition": Source("property", "NestPosition", "axis"), "FlowRate": Source("range", "FlowRate")}


def test_an_input_without_a_meaning_means_its_name():
    assert bind({"RimHeight": None}, unit={"RimHeight"}) == {"RimHeight": Source("unit", "RimHeight")}


def test_two_properties_of_a_meaning_take_the_one_of_the_step_it_is_handed_to():
    properties = {"NestPosition": ["axis", "pump"]}
    assert bind({"NestPosition": None}, properties=properties, preferred={"NestPosition": ["axis"]})["NestPosition"].handle == "axis"
    with pytest.raises(Ambiguous, match="NestPosition"):
        bind({"NestPosition": None}, properties=properties)


def test_a_broader_meaning_takes_the_one_narrower_one_and_stops_at_two():
    narrower = {"Position": ["FillPosition", "NestPosition"]}.get
    assert bind({"Depth": "Position"}, properties={"FillPosition": ["pump"]},
                narrower=lambda m: narrower(m, ()))["Depth"] == Source("property", "FillPosition", "pump")
    with pytest.raises(Ambiguous):
        bind({"Depth": "Position"}, properties={"FillPosition": ["pump"], "NestPosition": ["axis"]}, narrower=lambda m: narrower(m, ()))
