"""modplan's claim pass (`modplan.execution.claims`, section 17.4 of aas-model's `docs/execution-model.md`): the scopes it places
on the filling slice, the scopes it checks, and the hand-over it refuses."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from modplan.execution import read, read_graph
from modplan.execution.claims import _renamed, place_claims
from modplan.execution.graph import Binding, Claim, Edge, Graph, Node
from modplan.execution.model import Capability, Effect, FixedSubject, Fluent, Reading, RuntimeSubject, SubjectRef

AAS_MODEL = Path(__file__).resolve().parents[2] / "aas-model"
EXAMPLES = AAS_MODEL / "examples" / "aas"
if not EXAMPLES.is_dir():
    pytest.skip(f"no aas-model examples at {EXAMPLES} (clone aas-model beside aaspire-tools)", allow_module_level=True)

LAB = "https://smartproductionlab.aau.dk/semantics/"
AAS = "https://smartproductionlab.aau.dk/aas/"


@pytest.fixture(scope="module")
def line():
    """The slice's Process AAS with the resources it runs on (aas-model's examples, a shuttle, the unloading station)."""
    from aas_model.id_injector import inject_ids
    from aas_model.process_instances.filling_slice import SHUTTLES
    from aas_model.resource_instances.stations.unloading_station import unloading_station
    from aas_model.resource_instances.systems.planar_table import planar_table
    from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
    from modreg import model

    def built(asset):
        inject_ids(asset)
        return model.environment(asset)
    envs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(EXAMPLES.glob("*.json"))]
    envs += [built(planar_table()), built(planar_shuttle_1()), built(unloading_station())]
    environment = {k: [x for e in envs for x in e.get(k, [])] for k in ("assetAdministrationShells", "submodels", "conceptDescriptions")}
    return read_graph(environment).graph, read(environment), tuple(SHUTTLES), environment


def unwrap(graph: Graph, path: str) -> Graph:
    """`graph` without the Claim at `path`: its children move up into its parent, its leaves bound as the claim was."""
    parent, node = graph.parent(path), graph.nodes[path]

    def up(s: str) -> str:
        return parent + s[len(path):] if s.startswith(path + "/") else s
    nodes = {}
    for p, n in graph.nodes.items():
        if p in (path, parent):
            continue
        n = _renamed(n, up)
        if n.binding is not None and n.binding.claim == path:
            n = replace(n, binding=Binding(resource=node.claim.resource, candidates=node.claim.candidates))
        nodes[n.path] = n
    assert len(node.children) == 1 or not graph.nodes[parent].edges, "only a claim of one child, or the only child, unwraps"
    inner = up(node.children[0])
    edges = [replace(e, first=inner if e.first == path else e.first, second=inner if e.second == path else e.second,
                     leaf=up(e.leaf) if e.leaf else e.leaf) for e in graph.nodes[parent].edges]
    edges += [_renamed(replace(e, path=parent + e.path[len(path):]), up) for e in node.edges]
    nodes[parent] = replace(graph.nodes[parent], children=tuple(sorted([c for c in graph.nodes[parent].children if c != path]
                                                                       + [up(c) for c in node.children])),
                            edges=tuple(edges), guards=graph.nodes[parent].guards + node.guards)
    return Graph(graph.aas, graph.submodel, graph.root, nodes, graph.findings)


def stripped(graph: Graph) -> Graph:
    for path in sorted((p for p, n in graph.nodes.items() if n.claim is not None), key=len, reverse=True):
        graph = unwrap(graph, path)
    return graph


def scopes(graph: Graph) -> dict[str, list]:
    """Each leaf's name and the claims around it, outermost first."""
    found = {}
    for path, node in graph.nodes.items():
        if node.leaf:
            claims = [graph.nodes[a].claim for a in reversed(graph.ancestors(path)) if graph.nodes[a].claim is not None]
            found[path.rsplit("/", 1)[-1]] = [c.resource or tuple(sorted(c.candidates)) for c in claims]
    return found


def test_the_slice_as_written_claims_what_its_leaves_and_custody_need(line):
    graph, reading, shuttles, _ = line
    result = place_claims(graph, reading, holder=shuttles)
    assert result.findings == () and result.placed == ()
    assert result.graph.to_canonical() == graph.to_canonical()


def test_the_pass_places_the_slices_scopes_where_its_author_did(line):
    """The module only around Filling, each station around its own leaf, the shuttle from the start to the end: it holds
    the vial until the unloading station's Occupying takes it, so the station's scope nests in the shuttle's."""
    graph, reading, shuttles, _ = line
    bare = stripped(graph)
    assert all(n.claim is None for n in bare.nodes.values())
    result = place_claims(bare, reading, holder=shuttles)
    assert result.findings == ()
    assert scopes(result.graph) == scopes(graph)
    module = next(p for p in result.placed if p.endswith("ClaimFillingModule"))
    assert [c.rsplit("/", 1)[-1] for c in result.graph.nodes[module].children] == ["Filling"]
    shuttle = next(p for p in result.placed if p.endswith("ClaimPlanarTableShuttle"))
    assert result.graph.parent(shuttle) == graph.root
    moves = [n for p, n in result.graph.nodes.items() if n.capability == LAB + "Transporting"]
    assert moves and all(n.binding == Binding(claim=shuttle) for n in moves)     # bound to the scope that claims the shuttle
    # An edge into a wrapped child now enters its scope, and its guard still names the leaf.
    edges = {(e.first.rsplit("/", 1)[-1], e.second.rsplit("/", 1)[-1]): e for e in result.graph.nodes[shuttle].edges}
    assert edges[("ClaimFillingModule", "MoveToUnloading")].leaf == f"{module}/Filling"
    assert ("MoveToUnloading", "ClaimUnloadingStation") in edges
    assert place_claims(result.graph, reading, holder=shuttles).placed == ()                    # placed once


def test_a_written_claim_narrower_than_its_range_is_refused(line):
    graph, reading, shuttles, _ = line
    move = next(p for p in graph.nodes if p.endswith("/MoveToUnloading"))
    module = next(p for p, n in graph.nodes.items() if n.claim and n.claim.resource == AAS + "FillingModuleAAS")
    nodes = {**graph.nodes, move: replace(graph.nodes[move], binding=Binding(resource=AAS + "FillingModuleAAS"))}
    result = place_claims(replace(graph, nodes=nodes), reading, holder=shuttles)
    assert [(f.code, f.path) for f in result.findings] == [("graph.claim-narrow", module)]


def test_alternatives_that_need_one_resource_claim_it_on_each_branch():
    """Only the chosen alternative runs, so each branch claims what it needs itself; the claim is not held across the choice."""
    root = "ProcessStructure/EntryNode"
    x, y, z = (f"{root}/{n}" for n in ("ByHand", "ByRobot", "Skip"))
    cell = AAS + "CellAAS"
    graph = Graph("urn:process", "urn:structure", root, {
        root: Node(root, (x, y, z), alternatives=True),
        x: Node(x, capability=LAB + "Filling", binding=Binding(resource=cell)),
        y: Node(y, capability=LAB + "Filling", binding=Binding(resource=cell)),
        z: Node(z, capability=LAB + "Weighing", binding=Binding(resource=AAS + "ScaleAAS")),
    })
    result = place_claims(graph, Reading((), (), (), ()))
    assert result.findings == ()
    placed = {p: result.graph.nodes[p] for p in result.placed}
    assert sorted((n.claim.resource.rsplit("/", 1)[-1], [c.rsplit("/", 1)[-1] for c in n.children]) for n in placed.values()) == [
        ("CellAAS", ["ByHand"]), ("CellAAS", ["ByRobot"]), ("ScaleAAS", ["Skip"])]
    assert result.graph.nodes[root].alternatives and len(result.graph.nodes[root].children) == 3


def takes(aas: str, meaning: str) -> Capability:
    """A capability whose End gives its resource custody of the unit (a station's Occupying, a robot's move)."""
    from aas_model.types import type_id
    at = f"CapabilityDescription/{meaning}"
    fluent = Fluent(f"{at}/Term_00", LAB + "HeldBy", SubjectRef(1))
    return Capability(aas, at, LAB + meaning, (FixedSubject("This", aas), RuntimeSubject("Unit", type_id("Product"))),
                      end=(Effect(at, fluent, "assign", SubjectRef(0)),))


def test_children_entered_under_different_guards_are_claimed_with_the_node_that_decides():
    """The scope runs when one edge into it holds, so a guard that enters one child and not another stays inside it:
    its first node joins the scope, and only the branch of the outcome runs."""
    root = "ProcessStructure/EntryNode"
    o, a, b = (f"{root}/{n}" for n in ("Weigh", "Refill", "Reject"))
    cell, scale = AAS + "CellAAS", AAS + "ScaleAAS"
    graph = Graph("urn:process", "urn:structure", root, {
        root: Node(root, (a, b, o), edges=(Edge(f"{root}/Ok", o, a, outcome=LAB + "InTolerance", leaf=o),
                                           Edge(f"{root}/Bad", o, b, outcome=LAB + "OutOfTolerance", leaf=o))),
        o: Node(o, capability=LAB + "Weighing", binding=Binding(resource=scale)),
        a: Node(a, capability=LAB + "Filling", binding=Binding(resource=cell)),
        b: Node(b, capability=LAB + "Rejecting", binding=Binding(resource=cell)),
    })
    result = place_claims(graph, Reading((), (), (), ()))
    assert result.findings == ()
    claim = next(p for p in result.placed if p.endswith("ClaimCell"))
    node = result.graph.nodes[claim]
    assert sorted(c.rsplit("/", 1)[-1] for c in node.children) == ["ClaimScale", "Refill", "Reject"]
    assert sorted((e.outcome.rsplit("/", 1)[-1], e.leaf.rsplit("/", 1)[-1]) for e in node.edges) == [
        ("InTolerance", "Weigh"), ("OutOfTolerance", "Weigh")]
    assert all(e.first.endswith("/ClaimScale") for e in node.edges)


def test_a_station_that_takes_the_unit_nests_in_the_scope_of_the_shuttle_that_brought_it():
    """The shuttle holds the unit until the station's Occupying takes it, at the entry of the station's scope: the shuttle's
    scope takes in the station's whole, however many leaves it has."""
    root = "ProcessStructure/EntryNode"
    move, load, unload = (f"{root}/{n}" for n in ("Move", "Load", "Unload"))
    shuttle, station = AAS + "ShuttleAAS", AAS + "StationAAS"
    graph = Graph("urn:process", "urn:structure", root, {
        root: Node(root, (load, move, unload), edges=(Edge(f"{root}/E1", move, load), Edge(f"{root}/E2", load, unload))),
        move: Node(move, capability=LAB + "Transporting", binding=Binding(resource=shuttle)),
        load: Node(load, capability=LAB + "Loading", binding=Binding(resource=station)),
        unload: Node(unload, capability=LAB + "Unloading", binding=Binding(resource=station)),
    })
    result = place_claims(graph, Reading((takes(station, "Occupying"),), (), (), ()), holder=shuttle)
    assert result.findings == ()
    assert scopes(result.graph) == {"Move": [shuttle], "Load": [shuttle, station], "Unload": [shuttle, station]}


def test_a_graph_of_one_leaf_is_left_as_it_is():
    root = "ProcessStructure/EntryNode"
    graph = Graph("urn:process", "urn:structure", root, {
        root: Node(root, capability=LAB + "Filling", binding=Binding(resource=AAS + "CellAAS"))})
    assert place_claims(graph, Reading((), (), (), ())).placed == ()


def test_a_hand_over_that_crosses_two_scopes_is_refused():
    """A robot takes the unit from one station to the next: the first station holds it until the robot's move, the robot
    until the second station's Occupying, so the two scopes overlap at the move and neither contains the other."""
    root = "ProcessStructure/EntryNode"
    a, m, b = (f"{root}/{n}" for n in ("AtFirst", "Hand", "AtSecond"))
    first, robot, second = AAS + "FirstStationAAS", AAS + "RobotAAS", AAS + "SecondStationAAS"
    reading = Reading((takes(first, "Occupying"), takes(robot, "Transporting"), takes(second, "Occupying")), (), (), ())
    graph = Graph("urn:process", "urn:structure", root, {
        root: Node(root, (b, a, m), edges=(Edge(f"{root}/E1", a, m), Edge(f"{root}/E2", m, b))),
        a: Node(a, capability=LAB + "Filling", binding=Binding(resource=first)),
        m: Node(m, capability=LAB + "Transporting", binding=Binding(resource=robot)),
        b: Node(b, capability=LAB + "Stoppering", binding=Binding(resource=second)),
    })
    result = place_claims(graph, reading)
    assert [(f.code, f.path) for f in result.findings] == [("graph.claim-cross", root)]
    claims = [n.claim.resource for n in result.graph.nodes.values() if n.claim]
    assert len(claims) == 2 and second in claims                         # one of the two that cross is not placed
