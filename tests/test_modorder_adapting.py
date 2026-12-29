"""An order whose product needs a skill no module has (``modorder.adapting``): the skill planned, created on the module and its AAS
put back before the order is planned, on the stand-in FORTE. The same on a real FORTE: test_modplan_live.py, test_modsync_desired_live.py."""
from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("rdflib")

from aas_model.id_injector import inject_ids
from aas_model.product_instances.vial_2ml import vial_2ml
from modgen import SPECS, load
from modorder import eligibility
from modorder.adapting import Adapting
from modorder.manager import Manager
from modorder.order import CHECKED, REFUSED
from modorder.planning import Planned
from modreg import adapt, match, model
from modsync.aasjson import at, submodel
from modsync.desired import read, reconfigure, record
from modsync.sync import Refused
from test_modorder import FakeAas, FakeBackend, FakePlanner
from test_modsync import FakeForte, filling
from test_modsync_desired import aas as built

LAB = "https://smartproductionlab.aau.dk/semantics/"
SYRINGE = {"InnerDiameter": 6.35, "InnerBottomHeight": 11.0, "RimHeight": 66.0, "MinImmersion": -2.0, "MaxImmersion": 3.0}


def syringe(**given) -> dict:
    """The lab's vial made a syringe of 1 mL, that is only to be filled: from the bottom up."""
    asset = vial_2ml()
    inject_ids(asset)
    text = json.dumps(model.environment(asset))
    for was, is_ in (('"2.0"', '"1.0"'), ('"1.9"', '"0.9"'), ('"2.1"', '"1.1"')):
        text = text.replace(was, is_)
    env = json.loads(text)
    env["assetAdministrationShells"][0].setdefault("assetInformation", {})
    box = next(b for s in submodel(env, "CapabilityDescription")["submodelElements"] for b in s["value"] if b["idShort"] == "Filling")
    capability, properties = at(box, "Capability"), at(box, "PropertySet")["value"]
    capability["supplementalSemanticIds"] = [{"type": "ExternalReference", "keys": [
        {"type": "GlobalReference", "value": f"{LAB}BottomUpFilling"}]}]
    volume = json.dumps(next(p for p in properties if p["idShort"] == "FillVolume"))
    for name, value in {**SYRINGE, **given}.items():
        properties.append(json.loads(volume.replace("FillVolume", name).replace('"1.0"', f'"{value}"').replace('"mL"', '"mm"')))
    steps = at(submodel(env, "ProductionSequence"), "Steps")
    steps["value"] = [s for s in steps["value"] if (at(s, "NodeId") or {}).get("value", s["idShort"]) == "Filling"]
    return env


@pytest.fixture(scope="module")
def line():
    module, components = built(load(SPECS / "filling.yaml"), "pi")
    return [module, *components]


class Running:
    """``modreg.adapt.rebuild`` on the stand-in FORTE, which it asks for by the host."""

    def __init__(self):
        self.forte, self.hosts, self.refuses = FakeForte(filling()), [], ""

    def __call__(self, module, components, host, port, trigger):
        self.hosts.append((host, port, trigger))
        if self.refuses:
            raise Refused(self.refuses)
        done, after = reconfigure(self.forte, "pi", 61499, module, components)
        recorded, _ = record(module, after, done, trigger, components)
        assert read(self.forte, "pi", 61499, recorded, components).differences.empty
        return done, recorded


class Matching(FakePlanner):
    """A planner that refuses what the real one refuses: a step no resource can do."""

    def plan(self, order, envs, process_id):
        product = next(e for e in envs if e["assetAdministrationShells"][0]["id"] == order.product)
        self.verdicts = eligibility.verdicts(product, envs)
        reasons = eligibility.unmet(product, self.verdicts)
        return Planned(reasons=reasons) if reasons else super().plan(order, envs, process_id)


def server(*envs) -> FakeAas:
    found = FakeAas()
    for env in copy.deepcopy(list(envs)):
        found.publish(env)
    found.published.clear()
    return found


def ordered(aas, adapting):
    m = Manager(aas, FakeBackend(), Matching(aas), adapting=adapting)
    order = m.submit({"product": syringe()["assetAdministrationShells"][0]["id"], "quantity": 1})
    return m, m.check(order.number)


def offers(aas, line):
    whole = {s["id"]: s for s in aas.listing("submodels")}
    env = {**line[0], "submodels": [whole[s["id"]] for s in line[0]["submodels"]]}
    return {match.local(c.meanings[0]): c for c in match.offered(env)}


def test_a_missing_skill_is_planned_and_created_before_the_order_is_planned(line):
    aas, running = server(syringe(), *line), Running()
    m, order = ordered(aas, Adapting(reconfigure=True, rebuild=running))
    assert order.state == CHECKED, order.reasons
    assert running.hosts == [(adapt.management_host(line[0]), 61499, "modorder: Filling")]
    assert any("PlannedBottomUpFilling" in fb for fb in running.forte.fbs)
    told = next(w for w in order.warnings if "PlannedBottomUpFilling" in w)
    assert "planned for it: create PlannedBottomUpFilling" in told and "lost when the module is started again" in told
    # The module's AAS says so: built, offered now, and for which container it was planned.
    new = offers(aas, line)["BottomUpFilling"]
    assert new.availability == match.NOW
    assert {p.name: float(p.value) for p in new.properties if p.name in SYRINGE} == SYRINGE
    assert [v.eligible for v in m.planner.verdicts if v.step == "Filling"] == [True]
    # The next order finds it there: nothing is planned or created again.
    again = m.submit({"product": order.product, "quantity": 1})
    assert m.check(again.number).state == CHECKED and len(running.hosts) == 1


def test_without_leave_the_order_is_refused_and_says_what_would_do_it(line):
    aas, running = server(syringe(), *line), Running()
    _, order = ordered(aas, Adapting(rebuild=running))
    assert order.state == REFUSED and running.hosts == []
    assert order.reasons[-1] == ("Filling: FillingModule could do it with the skill PlannedBottomUpFilling, planned for it, "
                                 "once that is created on it")
    assert "BottomUpFilling" not in offers(aas, line)               # nothing written


def test_a_described_skill_is_only_built(line):
    product = syringe()
    requirement = eligibility.requirements(product)["Filling"][0]
    described, name = adapt.plan_skill(line[0], line[1:], requirement)
    aas, running = server(product, described, *line[1:]), Running()

    def no_plan(*_):
        raise AssertionError("planned again")
    _, order = ordered(aas, Adapting(reconfigure=True, rebuild=running, plan=no_plan))
    assert order.state == CHECKED, order.reasons
    assert name == "PlannedBottomUpFilling" and any("described and not built" in w for w in order.warnings)


def test_a_module_that_refuses_leaves_its_aas_as_it_is(line):
    aas, running = server(syringe(), *line), Running()
    running.refuses = "FORTE lacks the block types ['SKILL_X']"
    _, order = ordered(aas, Adapting(reconfigure=True, rebuild=running))
    assert order.state == REFUSED and "was not given the skill" in order.reasons[-1] and "FORTE lacks" in order.reasons[-1]
    assert "BottomUpFilling" not in offers(aas, line)


def test_a_module_in_storage_is_given_nothing(line):
    aas = server(syringe(), *line)
    envs = [syringe(), *line]
    found = Adapting()(envs[0], envs, aas.publish, {line[0]["assetAdministrationShells"][0]["id"]})
    assert found.reasons == [] and found.done == []


def test_a_skill_planned_for_one_container_is_not_offered_for_another(line):
    """Its AAS says what it was planned for, also after the capabilities are derived anew; a narrower container needs its own
    skill, beside the first."""
    from modreg.offer import capabilities, planned_for
    first, wider = syringe(), syringe(InnerDiameter=8.0, RimHeight=60.0)
    need = lambda product: eligibility.requirements(product)["Filling"][0]                             # noqa: E731
    module, name = adapt.plan_skill(line[0], line[1:], need(first))
    kept = capabilities(module, line[1:])
    assert planned_for(submodel(kept, "CapabilityDescription")) == {("BottomUpFilling", name): SYRINGE}
    judged = [v for v in eligibility.verdicts(wider, [kept]) if v.capability.endswith("BottomUpFilling")]
    assert judged and any(r.startswith("InnerDiameter") for r in judged[0].reasons)
    both, second = adapt.plan_skill(kept, line[1:], need(wider))
    assert (name, second) == ("PlannedBottomUpFilling", "PlannedBottomUpFilling2")
    made = planned_for(submodel(both, "CapabilityDescription"))
    assert made[("BottomUpFilling", name)]["InnerDiameter"] == 6.35 and made[("BottomUpFilling", second)]["InnerDiameter"] == 8.0
    same, again = adapt.plan_skill(kept, line[1:], need(first))
    assert again == name                                             # the same plan: the same skill
    # The same steps for another container (its rim is a little lower) are a skill of their own: each says what it was planned for.
    lower, third = adapt.plan_skill(kept, line[1:], need(syringe(RimHeight=65.0)))
    made = planned_for(submodel(lower, "CapabilityDescription"))
    assert third != name and made[("BottomUpFilling", name)]["RimHeight"] == 66.0
