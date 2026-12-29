"""Specifications composed from components (``use``) and from one another (``like``)."""
from pathlib import Path

import pytest
import yaml

from modgen import load, read_spec
from modgen.components import merged

AXIS = """
description: An axis
with: {Tool: Head, Travel: 60.0, Pin: null}
equipment:
  kind: LinearAxis
  description: Lift of the $Tool
  inputs: {AtHome: {modbus: d0, gpio: {line: $Pin}}}
  outputs: {Enable: {modbus: c0}, Down: {modbus: c1}}
  commands: {Stop: {}, Up: [Enable], Down: {Enable: true, Down: true}}
  position: {unit: mm, speed: 10.0, increase: Down, decrease: Up, home: AtHome, minimum: 0.0, maximum: $Travel}
skills:
  Home: {description: "$Tool up", equipment: $Item, command: Up, postcondition: AtHome, timeout: 60s}
  MoveAxis:
    description: $Tool to Position after ${Skill_Home}
    equipment: $Item
    move_to: Position
    parameters: {Position: {unit: mm, minimum: 0.0, maximum: $Travel, default: 0.0, description: Where to}}
    timeout: 30s
"""
MODULE = """
module: Demo
project: DemoModule
package: demo
opcua_root: /Objects/Demo
modbus: {host: 127.0.0.1, port: 1599}
targets: {pc: {host: localhost, io: modbus}}
equipment:
  Lift: {use: Axis, with: {Tool: Needle, Pin: 23}}
skills:
  MoveAxis: {timeout: 40s}
composites:
  Demo: {description: Down and up, execute: [{MoveAxis: {Position: 10.0}}, Home]}
procedures: {Resetting: [Home], Stopping: [Home]}
"""


@pytest.fixture
def cell(tmp_path):
    """A folder of specifications with one component; ``write`` puts a specification in it."""
    (tmp_path / "components").mkdir()
    (tmp_path / "components" / "Axis.yaml").write_text(AXIS, encoding="utf-8")

    def write(data: dict, name: str = "demo") -> Path:
        path = tmp_path / f"{name}.yaml"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return path
    return write


def module(**equipment) -> dict:
    """The demo module, its equipment changed."""
    return merged(yaml.safe_load(MODULE), {"equipment": equipment} if equipment else {})


def test_a_component_brings_its_equipment_and_skills(cell):
    spec = load(cell(module()))
    lift = spec.equipment["Lift"]
    assert (lift.description, lift.position.maximum, lift.inputs["AtHome"].gpio.line) == ("Lift of the Needle", 60.0, 23)
    assert list(spec.skills) == ["Home", "MoveAxis"] and spec.skills["Home"].equipment == "Lift"
    # The module's own words are laid over the component's skill.
    move = spec.skills["MoveAxis"]
    assert (move.timeout, move.description) == ("40s", "Needle to Position after Home")


def test_two_of_a_kind_have_skills_of_their_own(cell):
    two = module(Turn={"use": "Axis", "with": {"Pin": 24, "Travel": 90.0},
                       "names": {"Home": "HomeTurn", "MoveAxis": "MoveTurn"}})
    spec = load(cell(two))
    assert list(spec.skills) == ["Home", "MoveAxis", "HomeTurn", "MoveTurn"]
    assert spec.skills["MoveTurn"].equipment == "Turn"
    assert spec.skills["MoveTurn"].parameters["Position"].maximum == 90.0
    assert spec.skills["MoveTurn"].description == "Head to Position after HomeTurn"


def test_a_module_like_another_says_only_what_differs(cell):
    cell(module())
    other = cell({"like": "demo", "module": "Demo2", "modbus": {"port": 1598},
                  "equipment": {"Lift": {"with": {"Pin": 5}, "outputs": {"Enable": None, "On": {"modbus": "c0"}},
                                         "commands": {"Up": ["On"], "Down": {"Enable": None, "On": True}}}}}, "demo-2")
    first, second = read_spec(other.with_name("demo.yaml")), load(other)
    assert (second.module, second.project, second.modbus.port, second.modbus.host) == ("Demo2", "DemoModule", 1598, "127.0.0.1")
    assert list(second.equipment["Lift"].outputs) == ["Down", "On"]
    assert second.equipment["Lift"].inputs["AtHome"].gpio.line == 5
    assert first["equipment"]["Lift"]["inputs"]["AtHome"]["gpio"]["line"] == 23


@pytest.mark.parametrize("given, message", [
    (module(Lift={"use": "Axes"}), "no component 'Axes'"),
    (module(Lift={"with": {"Colour": "red"}}), "no parameter Colour"),
    (module(Lift={"with": {"Pin": None}}), "needs a value for Pin"),
    (module(Lift={"names": {"Hom": "HomeLift"}}), "no skill Hom"),
    (module(Turn={"use": "Axis", "with": {"Pin": 24}}), "comes with another item too"),
    ({"like": "nothing"}, "not there"),
    ({"like": "demo"}, "like itself"),
])
def test_what_does_not_fit_is_an_error(cell, given, message):
    with pytest.raises(ValueError, match=message):
        read_spec(cell(given))


def test_a_reference_to_no_parameter_is_an_error(cell, tmp_path):
    (tmp_path / "components" / "Axis.yaml").write_text(AXIS.replace("Lift of the $Tool", "Lift of the $Tol"), encoding="utf-8")
    with pytest.raises(ValueError, match=r"\$Tol is no parameter"):
        read_spec(cell(module()))
