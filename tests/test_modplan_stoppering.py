"""The second module: Stoppering planned from the stoppering module's AAS is the module's own skill
(a stopper loaded, the head down on it, the stopper pressed in, the head up again), and that skill passes the
check. The arm and the axis are both positioned, and the arm swings only with the head up: the planner keeps the two
apart, and loads before it lowers the head."""
from pathlib import Path

from modgen import load
from modsync.described import described

from modplan.check import check
from modplan.plan import plan
from modplan.read import read

from modreg import model, profile as profiles

from modgen import SPECS                         # the fixture cell's specs (conftest)  # noqa: E402


def test_stoppering_is_planned_as_the_module_does_it():
    envs = [model.build(p) for p in profiles.describe_all(load(SPECS / "stoppering.yaml"), "pi")]
    domain = read(envs[0], envs[1:])
    steps = plan(domain, "Stoppering", {})
    assert [(domain.capabilities[s.capability].skill, s.args) for s in steps] == [
        ("LoadStopper", {}), ("MoveAxis", {"Position": 40.0}), ("InsertStopper", {"Position": 50.0}), ("Home", {})]
    assert check(domain, described(envs[0], envs[1:]).composites["Stoppering"]) == []
