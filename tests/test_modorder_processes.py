"""The Process AASs orders share (plan D95): what their key covers and what it leaves out, and an order that runs the one kept."""
from __future__ import annotations

import copy
import json
import threading
import urllib.error
import urllib.request

import pytest

from modorder.manager import Manager
from modorder.order import CHECKED, REFUSED, OrderError
from modorder.planning import Planned
from modorder.processes import SHARED, key
from modorder.service import serve
from test_modorder import PROCESS, PRODUCT, FakeAas, FakeBackend, FakePlanner, process

AAS = "https://smartproductionlab.aau.dk/aas/"
RESOURCE = "https://smartproductionlab.aau.dk/Resource/Module/StopperingModule"


def prop(name, value):
    return {"modelType": "Property", "idShort": name, "value": value}


def group(name, *held):
    return {"modelType": "SubmodelElementCollection", "idShort": name, "value": list(held)}


def env(name, asset_type, kind="Instance", parts=(), **submodels):
    aas = AAS + name
    made = [{"id": f"{aas}/submodels/{n}", "idShort": n, "submodelElements": list(held)} for n, held in submodels.items()]
    if parts:
        made.append({"id": f"{aas}/submodels/HierarchicalStructures", "idShort": "HierarchicalStructures", "submodelElements": [
            {"modelType": "Entity", "idShort": "EntryNode", "globalAssetId": aas, "statements": [
                {"modelType": "Entity", "idShort": p, "globalAssetId": AAS + p} for p in parts]}]})
    return {"assetAdministrationShells": [{"id": aas, "idShort": name, "assetInformation": {
        "assetKind": kind, "assetType": asset_type, "globalAssetId": aas}}], "submodels": made}


def line():
    return [
        env("Vial", "https://smartproductionlab.aau.dk/Product/VialProduct", "Type", parts=("Stopper",), ProductionSequence=[prop("Volume", "2")]),
        env("Stopper", "https://smartproductionlab.aau.dk/Part/Closure/Stopper", "Type", Nameplate=[prop("Length", "13")]),
        env("Module", RESOURCE, CapabilityDescription=[prop("Duration", "10")], Nameplate=[prop("Maker", "AAU")],
            Parameters=[group("Installation", prop("Place", "N1")), group("MaterialLoad", prop("Amount", "40"))],
            Variables=[group("LearnedVariables", prop("Stoppering", "13")), group("Measurements", group("Coordinates", group(
                "ModuleBase", prop("X", "0"), prop("Y", "1200"), prop("Z", "0"), prop("Yaw", "-90")), group("Press", prop("Z", "85"))))])]


def made_of(envs, planner="p", of_line="L"):
    return key(AAS + "Vial", envs, of_line, planner)


def at(envs, name, submodel, *path):
    found = next(sm for e in envs if e["assetAdministrationShells"][0]["idShort"] == name for sm in e["submodels"] if sm["idShort"] == submodel)
    held = found["submodelElements"]
    for step in path:
        element = next(e for e in held if e["idShort"] == step)
        held = element["value"]
    return element


@pytest.mark.parametrize("path", [
    ("Module", "Parameters", "Installation", "Place"), ("Module", "Parameters", "MaterialLoad", "Amount"), ("Module", "Nameplate", "Maker"),
    ("Module", "Variables", "LearnedVariables", "Stoppering"), ("Module", "Variables", "Measurements", "Coordinates", "ModuleBase", "X"),
    ("Module", "Variables", "Measurements", "Coordinates", "ModuleBase", "Yaw")])
def test_where_a_module_stands_and_what_it_holds_is_no_other_process(path):
    changed = line()
    at(changed, *path)["value"] = "other"
    assert made_of(changed) == made_of(line())


@pytest.mark.parametrize("path", [
    ("Vial", "ProductionSequence", "Volume"), ("Stopper", "Nameplate", "Length"), ("Module", "CapabilityDescription", "Duration"),
    ("Module", "Variables", "Measurements", "Coordinates", "Press", "Z"),             # a calibration: inputs in the graph are worked out from it
    ("Module", "Variables", "Measurements", "Coordinates", "ModuleBase", "Z")])
def test_a_changed_recipe_part_capability_or_calibration_is_another_process(path):
    changed = line()
    at(changed, *path)["value"] = "other"
    assert made_of(changed) != made_of(line())


def test_the_key_is_the_products_on_the_modules_there():
    mixed = copy.deepcopy(line())[::-1]
    for e in mixed:
        e["submodels"].reverse()
    assert made_of(mixed) == made_of(line())                                        # the server's listing has no order
    other = [env("Rail", "https://smartproductionlab.aau.dk/Resource/Hardware/Rail"), env("OtherVial", "https://smartproductionlab.aau.dk/Product/VialProduct", "Type"), env("StopperLot", "https://smartproductionlab.aau.dk/Part/Closure/Stopper")]
    assert made_of([*line(), *other]) == made_of(line())                            # another product, a new lot
    assert made_of([*line(), env("Second", RESOURCE)]) != made_of(line()) != made_of(line()[:2])
    assert len({made_of(line()), made_of(line(), planner="q"), made_of(line(), of_line="M")}) == 3
    assert key(AAS + "None", line(), "L", "p") is None


# The manager with a planner that says what a plan depends on.
class Sharing(FakePlanner):
    line = None

    def __init__(self, aas):
        super().__init__(aas)
        self.made_of, self.unmatched, self.matched = "0123456789ab", [], []

    def key(self, product, envs, line):
        return self.made_of

    def match(self, order, envs, env):
        self.matched.append(order.id_short)
        return Planned(reasons=list(self.unmatched), eligibility={"steps": [], "roles": {"Filler": [AAS + "FillingModule"]}})


SHARES = AAS + "Vial2mLProcess_0123456789ab"


@pytest.fixture
def aas():
    found = FakeAas()
    found.add(PRODUCT)
    process(found)
    return found


@pytest.fixture
def manager(aas):
    return Manager(aas, FakeBackend(), Sharing(aas))


def ordered(m, **more):
    o = m.submit({"product": PRODUCT, "quantity": 2, **more})
    return m.check(o.number)


def test_the_second_order_runs_the_process_the_first_was_planned(manager):
    first, second = ordered(manager), ordered(manager, quantity=5, sampling={"kind": "Every", "every": 2})
    assert SHARED.fullmatch(SHARES) and (first.process, second.process) == (SHARES, SHARES)
    assert [a[0] for a in manager.planner.asked] == ["Order0001"] and manager.planner.matched == ["Order0002"]
    assert (second.state, second.eligibility["roles"]) == (CHECKED, {"Filler": [AAS + "FillingModule"]})    # who can make it is asked anew
    assert [("planned before" in o.history[-1]["note"]) for o in (first, second)] == [False, True]
    manager.planner.made_of = "ba9876543210"                                         # a module was calibrated, say
    assert ordered(manager).process == AAS + "Vial2mLProcess_ba9876543210" and len(manager.planner.asked) == 2


def test_two_orders_at_once_are_planned_once(manager):
    numbers = [manager.submit({"product": PRODUCT, "quantity": 1}).number for _ in range(4)]
    threads = [threading.Thread(target=manager.check, args=(n,)) for n in numbers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(manager.planner.asked) == 1 and {manager.get(n).process for n in numbers} == {SHARES}


def test_an_order_that_cannot_be_matched_to_the_one_kept_gets_its_own(manager):
    ordered(manager)
    manager.planner.unmatched = ["the Process AAS does not tell which"]
    o = ordered(manager)
    assert (o.state, o.process) == (CHECKED, AAS + "Order0002Process")
    manager.planner.reasons = ["no resource meets it"]
    refused = ordered(manager)
    assert (refused.state, refused.reasons) == (REFUSED, ["no resource meets it"])


def test_a_process_left_half_published_is_planned_again(manager, aas):
    ordered(manager)
    del aas.submodels[f"{SHARES}/submodels/ProcessStructures"]
    assert ordered(manager).process == SHARES and len(manager.planner.asked) == 2


def test_a_process_an_order_names_is_run_as_named_also_after_a_restart(manager, aas):
    ordered(manager)
    assert ordered(manager, process=PROCESS).process == PROCESS
    named, found = ordered(manager, process=SHARES), ordered(manager)
    again = Manager(aas, FakeBackend(), manager.planner)
    assert [again._asked_for(again.get(o.number)) for o in (named, found)] == [True, False]


def test_a_withdrawn_process_is_planned_anew_and_kept_for_the_orders_that_ran_it(manager, aas):
    first = ordered(manager)
    name = SHARES.removeprefix(AAS)
    with pytest.raises(OrderError, match="Order0001 would still run it"):
        manager.withdraw(name)
    manager.abort(first.number)
    assert manager.withdraw(name) == {"id": SHARES, "status": "Withdrawn"}
    assert ordered(manager).process == ordered(manager).process == f"{SHARES}_2" and SHARES in aas.shells
    assert [(p["id"], p["current"], p["status"], p["orders"]) for p in manager.processes()] == [
        (f"{SHARES}_2", True, "Draft", [2, 3]), (SHARES, False, "Withdrawn", [1])]
    with pytest.raises(OrderError, match="no shared process"):
        manager.withdraw("Order0001Process")


def test_the_processes_over_http(manager):
    server = serve(manager, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(path, method="GET"):
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/{path}", b"{}" if method == "POST" else None, method=method)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        assert ask(f"processes/for?product={PRODUCT}") == (200, {"process": None})
        first = ordered(manager)
        assert ask(f"processes/for?product={PRODUCT}") == (200, {"process": SHARES})
        assert ask("processes/for")[0] == 400 and ask(f"processes/for?product={AAS}None")[0] == 404
        assert [p["idShort"] for p in ask("processes")[1]] == [None] and ask("processes/x", "POST")[0] == 405
        manager.abort(first.number)
        assert ask(f"processes/{SHARES.removeprefix(AAS)}/withdraw", "POST") == (200, {"id": SHARES, "status": "Withdrawn"})
    finally:
        server.shutdown()
