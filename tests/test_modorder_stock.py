"""modorder.stock (plan D84): whether the modules hold what an order uses up, on aas-model's modules, vial and lots and a
state store made here."""
from __future__ import annotations

import copy
import json
import sys
from datetime import date
from types import SimpleNamespace

import pytest

rdflib = pytest.importorskip("rdflib")

from aas_model import part_instances
from aas_model.id_injector import inject_ids
from aas_model.product_instances.vial_2ml import vial_2ml
from aas_model.resource_instances.modules.capping_module import capping_module
from aas_model.resource_instances.modules.filling_module import filling_module
from aas_model.resource_instances.modules.inspection_module import inspection_module
from aas_model.resource_instances.modules.loading_module import loading_module
from aas_model.resource_instances.modules.stoppering_module import stoppering_module
from modorder import stock
from modorder.manager import Manager
from modorder.order import CHECKED, REFUSED, RUNNING, OrderError
from modorder.planning import BESIDE, LAB, STATE_GRAPH, merged
from modplan.execution import read
from modreg import model
from test_modorder import PRODUCT, FakeAas, FakeBackend, ReadyPlanner

if not hasattr(part_instances, "LOT_FACTORIES"):
    pytest.skip("this aas-model does not say what a module is loaded with (before 25 Dec 2026)", allow_module_level=True)
if not (BESIDE / "pddl_planner").is_dir():
    pytest.skip("pddl-planner is not beside aaspire-tools", allow_module_level=True)

AAS = "https://smartproductionlab.aau.dk/aas/"
TODAY = date(2026, 12, 26)
MODULES = {"LoadingModule": ("Loading", "Vial19x65", 100.0), "FillingModule": ("Filling", "DemoLiquid", 250.0), "StopperingModule": ("Stoppering", "RubberStopper13", 100.0),
           "CappingModule": ("Capping", "CrimpCap13", 100.0)}


class Store:
    """A state store: (subject, property, value) in the state graph, asked in SPARQL."""

    def __init__(self, facts: dict[tuple[str, str], object]):
        self.facts = facts

    def select(self, query: str) -> list[dict]:
        held = rdflib.Dataset()
        graph = held.graph(rdflib.URIRef(STATE_GRAPH))
        for (subject, prop), value in self.facts.items():
            graph.add((rdflib.URIRef(subject), rdflib.URIRef(prop),
                       rdflib.URIRef(value) if str(value).startswith("http") else rdflib.Literal(value)))
        return [{str(k): str(v) for k, v in row.asdict().items()} for row in held.query(query)]


@pytest.fixture(scope="module")
def built():
    found = []
    for make in (vial_2ml, loading_module, filling_module, stoppering_module, capping_module, inspection_module, *part_instances.LOT_FACTORIES.values()):
        asset = make()
        inject_ids(asset)
        found.append(model.environment(asset))
    return found


@pytest.fixture
def line(built):
    return copy.deepcopy(built)


@pytest.fixture
def facts():
    """The modules loaded as aas-model has them, each from its lot A, released."""
    found = {}
    for module, (_, part, amount) in MODULES.items():
        lot = f"{AAS}{part}LotA"
        found |= {(AAS + module, stock.MATERIAL): AAS + part, (AAS + module, stock.LOT): lot,
                  (AAS + module, stock.AMOUNT): amount, (lot, stock.LOT_STATUS): stock.LOT_RELEASED}
    return found


ROLES = {**{m: [AAS + m] for m in MODULES}, "InspectionModule": [f"{AAS}InspectionModule"]}


def pddl_planner():
    """What it reads of the product. Not by ``Planner._load``: nothing is planned here, so it does not matter which
    unified_planning another test has imported."""
    if str(BESIDE) not in sys.path:
        sys.path.append(str(BESIDE))
    from pddl_planner.execution import goal, problem
    return goal, problem


def asked(line, facts, quantity=1, roles=ROLES, today=TODAY, **more):
    """The check of an order of ``quantity`` vials, each loaded, filled, stoppered, inspected and capped once."""
    goal, problem = pddl_planner()
    kinds = {**{m: kind for m, (kind, *_) in MODULES.items()}, "InspectionModule": "Inspection"}
    graph = SimpleNamespace(processes={role: SimpleNamespace(capability=LAB + kind, binding=SimpleNamespace(role=role))
                                       for role, kind in kinds.items()})
    needed = stock.needs([graph], read(merged(line)), line, roles, line[0], problem.requirement)
    return stock.check(quantity, needed, roles, line, goal.materials(line[0]), Store(facts), today, **more)


def twin(env: dict, old: str, new: str) -> dict:
    return json.loads(json.dumps(env).replace(f"{AAS}{old}", f"{AAS}{new}").replace(f'"idShort": "{old}"', f'"idShort": "{new}"'))


def test_what_a_unit_takes_is_what_the_capabilities_say(line):
    _, problem = pddl_planner()
    graph = SimpleNamespace(processes={r: SimpleNamespace(capability=LAB + k, binding=SimpleNamespace(role=r)) for r, k in (
        ("LoadingModule", "Loading"), ("FillingModule", "Filling"), ("StopperingModule", "Stoppering"), ("InspectionModule", "Inspection"))})
    needed = stock.needs([graph], read(merged(line)), line, ROLES, line[0], problem.requirement)
    # The empty vial the unit is made from, the volume the vial requires and how far the module's fill may be off, a stopper; the most that
    # fits into the module, where it says so, and the part the product's process uses there. An inspection takes nothing.
    assert needed == [stock.Need("LoadingModule", f"{AAS}LoadingModule", 1.0, 0.0, "piece", 25.0, f"{AAS}Vial19x65", nest=True),
                      stock.Need("FillingModule", f"{AAS}FillingModule", 2.0, 0.05, "mL", None, f"{AAS}DemoLiquid"),
                      stock.Need("StopperingModule", f"{AAS}StopperingModule", 1.0, 0.0, "piece", None, f"{AAS}RubberStopper13")]


def test_an_order_the_modules_hold_enough_for_is_not_stopped(line, facts):
    found = asked(line, facts, 25)                          # every vial of the nest: nothing is kept in reserve
    assert (found.reasons, found.warnings, found.roles, found.never) == ([], [], ROLES, [])


def test_no_order_is_larger_than_what_fits_into_a_module(line, facts):
    """The nest at the loading module has 25 places, and it is filled up between orders only: so not even full modules make 26."""
    assert asked(line, facts, 26).never == ["LoadingModule takes 25 pieces of Vial19x65 at most; the order needs 26 pieces: make it as smaller orders"]
    # A second one beside it: 50 together. Of one that does not say how much fits in, nothing is known.
    second, roles = f"{AAS}LoadingModule2", {**ROLES, "LoadingModule": [f"{AAS}LoadingModule", f"{AAS}LoadingModule2"]}
    line.append(twin(next(e for e in line if e["assetAdministrationShells"][0]["id"] == f"{AAS}LoadingModule"), "LoadingModule", "LoadingModule2"))
    facts |= {(second, p): facts[f"{AAS}LoadingModule", p] for p in (stock.MATERIAL, stock.LOT, stock.AMOUNT)}
    assert asked(line, facts, 50, roles).never == []
    assert asked(line, facts, 51, roles).never == [
        "LoadingModule, LoadingModule2 take 50 pieces of Vial19x65 at most; the order needs 51 pieces: make it as smaller orders"]
    load = next(e for e in next(s for s in line[-1]["submodels"] if s["idShort"] == "Parameters")["submodelElements"] if e["idShort"] == "MaterialLoad")
    load["value"] = [e for e in load["value"] if e["idShort"] != "Capacity"]
    assert asked(line, facts, 51, roles).never == []


def unloaded(line, facts, quantity, roles=None):
    """The check of an order of ``quantity`` vials that are taken off the line, into the unloading module's nest."""
    from aas_model.resource_instances import unloading_module
    _, problem = pddl_planner()
    asset = unloading_module()
    inject_ids(asset)
    line = [*line, model.environment(asset)]
    graph = SimpleNamespace(processes={"Off": SimpleNamespace(capability=f"{LAB}Unloading", binding=SimpleNamespace(role="Off"))})
    roles = {"Off": [f"{AAS}UnloadingModule"]}
    needed = stock.needs([graph], read(merged(line)), line, roles, line[0], problem.requirement)
    return needed, stock.check(quantity, needed, roles, line, set(), Store(facts), TODAY)


def test_what_is_made_needs_a_place_in_the_nest_it_goes_into(line, facts):
    """The other end of the line (D92): a place for every vial, and how many are taken is the store's."""
    taken = (f"{AAS}UnloadingModule", stock.TAKEN)
    needed, found = unloaded(line, {**facts, taken: 5.0}, 20)
    assert needed == [stock.Need("Off", f"{AAS}UnloadingModule", 1.0, 0.0, stock.PLACE, 25.0, nest=True)]
    assert (found.reasons, found.never) == ([], [])
    assert unloaded(line, {**facts, taken: 6.0}, 20)[1].reasons == [
        "20 places needed in the nest of UnloadingModule, 19 places free: what was delivered has to be taken out"]
    assert unloaded(line, {**facts, taken: 0.0}, 26)[1].never == [
        "the nest of UnloadingModule has 25 places; the order needs 26 places: make it as smaller orders"]
    (why,) = unloaded(line, facts, 1)[1].reasons            # nobody counted: not taken to be empty
    assert "UnloadingModule" in why


def test_an_order_they_hold_too_little_for_says_how_much(line, facts):
    assert asked(line, facts, 100).reasons == []
    assert asked(line, facts, 101).reasons == [
        "Vial19x65: 101 pieces needed (101 x 1 piece), 100 pieces left in LoadingModule",
        "RubberStopper13: 101 pieces needed (101 x 1 piece), 100 pieces left in StopperingModule",
        "CrimpCap13: 101 pieces needed (101 x 1 piece), 100 pieces left in CappingModule"]
    # Every fill may be off the same way: 100 x 2 mL would be there, 100 x 2.05 mL are not.
    facts[AAS + "FillingModule", stock.AMOUNT] = 204.9
    assert next(r for r in asked(line, facts, 100).reasons if "DemoLiquid" in r) == \
        "DemoLiquid: 205 mL needed (100 x 2 mL, each up to 0.05 mL more), 204.9 mL left in FillingModule"
    facts[AAS + "FillingModule", stock.AMOUNT] = 205.0
    assert not [r for r in asked(line, facts, 100).reasons if "DemoLiquid" in r]


@pytest.mark.parametrize("prop, value, why", [
    (stock.MATERIAL, None, "is loaded with nothing"),
    (stock.MATERIAL, AAS + "RubberStopper20", "is loaded with RubberStopper20, which the product's bill of material does not name"),
    (stock.MATERIAL, AAS + "CrimpCap13", "is loaded with CrimpCap13, not with RubberStopper13, which the product's process uses there"),
    (stock.AMOUNT, None, "does not say how much it has left"),
    (stock.LOT, None, "is loaded from a lot that is not known"),
    (stock.LOT, AAS + "RubberStopper13LotZ", "is loaded from RubberStopper13LotZ, which is not on the AAS server"),
    (stock.LOT, AAS + "CrimpCap13LotA", "is loaded from CrimpCap13LotA, which is no lot of RubberStopper13")])
def test_a_module_loaded_with_the_wrong_thing_stops_the_order(line, facts, prop, value, why):
    key = (AAS + "StopperingModule", prop)
    facts[key] = value
    if value is None:
        del facts[key]
    assert asked(line, facts).reasons == [f"StopperingModule {why}"]


def test_a_lot_has_to_be_released_and_not_expired(line, facts):
    lot = AAS + "RubberStopper13LotA"
    assert asked(line, facts, today=date(2028, 9, 30)).reasons == [         # its last day; the liquid's was in 2027
        "FillingModule is loaded from DemoLiquidLotA, which expired on 2027-06-30"]
    facts[lot, stock.LOT_STATUS] = f"{LAB}LotQuarantined"
    assert asked(line, facts).reasons == ["StopperingModule is loaded from RubberStopper13LotA, which is quarantined"]
    del facts[lot, stock.LOT_STATUS]
    assert asked(line, facts).reasons == ["StopperingModule is loaded from RubberStopper13LotA, which is not known to be released"]


def test_of_two_modules_the_one_loaded_for_the_order_makes_it(line, facts):
    """A second stoppering module, as for a changeover: with other stoppers it is left out; with the same ones the two
    count together, though the schedule does not know which runs out."""
    second = AAS + "StopperingModule2"
    line.append(twin(next(e for e in line if e["assetAdministrationShells"][0]["id"] == AAS + "StopperingModule"),
                     "StopperingModule", "StopperingModule2"))
    roles = {**ROLES, "StopperingModule": [AAS + "StopperingModule", second]}
    facts |= {(second, p): facts[AAS + "StopperingModule", p] for p in (stock.MATERIAL, stock.LOT)}
    facts[second, stock.AMOUNT] = 30.0
    facts |= {(AAS + m, stock.AMOUNT): 1000.0 for m in ("CappingModule", "LoadingModule")}
    both = asked(line, facts, 110, roles)
    assert both.reasons == [] and both.roles == roles
    assert both.warnings == [f"{m} has {n} pieces left, not enough for the whole order: the schedule does not count it, so it may run out"
                             for m, n in (("StopperingModule", 100), ("StopperingModule2", 30))]
    facts[second, stock.AMOUNT] = 0.0
    empty = asked(line, facts, 50, roles)
    assert empty.reasons == [] and empty.roles == ROLES
    assert empty.warnings == ["StopperingModule2 has 0 pieces left, not enough for one unit: left out"]
    facts |= {(second, stock.AMOUNT): 500.0, (second, stock.MATERIAL): AAS + "SyringeStopper"}
    other = asked(line, facts, 50, roles)
    assert other.reasons == [] and other.roles == ROLES
    assert other.warnings == ["StopperingModule2 is loaded with SyringeStopper, which the product's bill of material does not name: left out"]


def test_a_line_that_uses_nothing_up_is_not_asked_about(line):
    class Silent:
        def select(self, query):
            raise AssertionError("asked")
    assert stock.check(5, [], ROLES, line, set(), Silent()) == stock.Stocked(roles=ROLES)


# In an order's life.
class StockedPlanner(ReadyPlanner):
    def __init__(self, aas):
        super().__init__(aas)
        self.now, self.given = stock.Stocked(roles={"M": ["m1", "m2"]}), []

    def plan(self, order, envs, process_id):
        found = super().plan(order, envs, process_id)
        found.eligibility = {"steps": [], "roles": {"M": [f"{AAS}M1", f"{AAS}M2"]}}
        return found

    def stocked(self, order, envs, process, roles, store):
        self.given.append(roles)
        if isinstance(self.now, Exception):
            raise self.now
        return stock.Stocked(self.now.reasons, self.now.warnings, {**roles, **self.now.roles}, self.now.never)


def test_an_order_waits_checked_until_the_modules_hold_what_it_needs(monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    monkeypatch.setattr(manager, "blocking", lambda *_: [])
    aas = FakeAas()
    aas.add(PRODUCT)
    backend, planner = FakeBackend(), StockedPlanner(aas)
    m = Manager(aas, backend, planner)
    planner.now = stock.Stocked(["RubberStopper13: 5 pieces needed, 1 piece left"])
    o = m.check(m.submit({"product": PRODUCT, "quantity": 3}).number)
    assert o.state == CHECKED and o.reasons == []
    assert "not to be released yet: RubberStopper13: 5 pieces needed, 1 piece left" in o.warnings
    with pytest.raises(OrderError) as refused:
        m.release(1)
    assert refused.value.status == 409 and refused.value.reasons == ["RubberStopper13: 5 pieces needed, 1 piece left"]
    assert o.state == CHECKED and backend.submitted == []
    planner.now = RuntimeError("the state store does not answer")
    with pytest.raises(OrderError) as unknown:
        m.release(1)
    assert unknown.value.status == 503 and o.state == CHECKED
    # Loaded, but one of the two with something else: it is left out, in the order's AAS too, where the backend reads it.
    planner.now = stock.Stocked(warnings=["M2: left out"], roles={"M": [f"{AAS}M1"]})
    backend.submit = lambda order, units: (_ for _ in ()).throw(RuntimeError("not now"))
    with pytest.raises(OrderError):
        m.release(1)
    assert Manager(aas, backend, planner).get(1).eligibility["roles"] == {"M": [f"{AAS}M1"]}
    # Released again once it is loaded right: both, not only those the last try left.
    del backend.submit
    planner.now = stock.Stocked()
    assert m.release(1).state == RUNNING
    assert not [w for w in o.warnings if "RubberStopper13" in w]                # said when it was checked, and no longer so
    assert not [w for w in Manager(aas, backend, planner).get(1).warnings if "RubberStopper13" in w]
    assert planner.given[-1] == {"M": [f"{AAS}M1", f"{AAS}M2"]} == o.eligibility["roles"]


def test_an_order_too_large_for_the_modules_is_refused_when_it_is_checked(monkeypatch):
    import modorder.manager as manager
    monkeypatch.setattr(manager, "resource_states", lambda store, resources: {})
    aas = FakeAas()
    aas.add(PRODUCT)
    planner = StockedPlanner(aas)
    m = Manager(aas, FakeBackend(), planner)
    why = "LoadingModule takes 25 pieces of Vial19x65 at most; the order needs 26 pieces: make it as smaller orders"
    planner.now = stock.Stocked(["Vial19x65: 26 pieces needed, 25 pieces left"], never=[why])
    o = m.check(m.submit({"product": PRODUCT, "quantity": 26}).number)
    assert (o.state, o.reasons) == (REFUSED, [why])
    assert not [w for w in o.warnings if "not to be released yet" in w]                    # it never is
