"""modreg.projection on a process graph: aas-model's ProcessStructure read in PPRL's terms and checked by its SHACL rules.

The AAS says what its elements stand for by their supplemental semantic ids (css:Process, pprl:directlyPrecedes,
pprl:claims, ...); the projection's generic rules (05-concepts, 55-relations) state that, 60-process-graph and
65-bindings the rest. The ontology's rules (PPRL-rules.shacl.ttl) then check what aas-model builds, not a hand-written
example: the filling slice conforms, and a graph that breaks a rule of the execution model's section 17.8 does not.

Needs the ``registration`` extra (aas-model, rdflib) and pyshacl; skipped without them.
"""
import json

import pytest

pytest.importorskip("aas_model")
pytest.importorskip("rdflib")
pyshacl = pytest.importorskip("pyshacl")

from basyx.aas.adapter.json import json_serialization                       # noqa: E402
from rdflib import Graph, Namespace, RDF, URIRef                             # noqa: E402

from aas_model import build_from_model                                       # noqa: E402
from aas_model.process_instances import filling_slice                        # noqa: E402
from aas_model.process_instances.filling_slice import (                      # noqa: E402
    AAS_ID, FILLING_MODULE, LAB, SHUTTLE_SCOPE, claim, leaf,
)
from aas_model.submodel_templates.process_structure import Composition, precedes   # noqa: E402
from modreg.projection import CSS, ONTOLOGY, PPRL, project, vocabulary       # noqa: E402

SH = Namespace("http://www.w3.org/ns/shacl#")
GRAPH = f"{AAS_ID}/submodels/ProcessStructure/EntryNode"


def it(*path: str) -> URIRef:
    return URIRef("/".join((GRAPH, *path)) + "#it")


def environment(process) -> dict:
    return json.loads(json_serialization.object_store_to_json(build_from_model(process)))


def violations(process) -> list[str]:
    shapes = Graph().parse(ONTOLOGY / "PPRL" / "PPRL-rules.shacl.ttl")
    _, report, _ = pyshacl.validate(project([environment(process)], structure=False), shacl_graph=shapes,
                                    inference="rdfs", advanced=True)
    return sorted(str(m) for m in report.objects(None, SH.resultMessage))


@pytest.fixture(scope="module")
def slice_graph():
    return project([environment(filling_slice())], structure=False)


def test_the_nodes_are_processes_nested_as_the_tree_nests_them(slice_graph):
    shuttle = it("ClaimShuttle")
    assert (it(), PPRL.hasSubProcess, shuttle) in slice_graph
    assert set(slice_graph.objects(shuttle, PPRL.hasSubProcess)) == {
        it("ClaimShuttle", n) for n in ("MoveToModule", "ClaimModule", "MoveToUnloading", "ClaimUnloading",
                                        "MoveToRejection", "ClaimRejection")}
    leaves = set(slice_graph.subjects(RDF.type, PPRL.LeafProcess))
    assert it("ClaimShuttle", "ClaimModule", "Filling") in leaves and shuttle not in leaves
    assert all(len(set(slice_graph.objects(leaf_, CSS.requiresCapability))) == 1 for leaf_ in leaves)


def test_the_order_and_its_guards_are_the_ontologys(slice_graph):
    s = ("ClaimShuttle",)
    assert (it(*s, "MoveToModule"), PPRL.directlyPrecedes, it(*s, "ClaimModule")) in slice_graph
    guards = {slice_graph.value(g, PPRL.guardTo): g for g in slice_graph.subjects(RDF.type, PPRL.Guard)}
    assert set(guards) == {it(*s, "MoveToUnloading"), it(*s, "MoveToRejection")}
    to_unloading = guards[it(*s, "MoveToUnloading")]
    assert slice_graph.value(to_unloading, PPRL.guardFrom) == it(*s, "ClaimModule")
    assert slice_graph.value(to_unloading, PPRL.whenOutcome) == URIRef(f"{LAB}InTolerance")
    assert slice_graph.value(to_unloading, PPRL.outcomeOf) == it(*s, "ClaimModule", "Filling")


def test_claims_and_bindings_name_resources_or_the_enclosing_scope(slice_graph):
    s = ("ClaimShuttle",)
    assert len(set(slice_graph.objects(it(*s), PPRL.claimCandidate))) == 3
    assert slice_graph.value(it(*s, "ClaimModule"), PPRL.claims) == URIRef(f"{FILLING_MODULE}#it")
    assert slice_graph.value(it(*s, "MoveToModule"), PPRL.executedByClaim) == it(*s)
    assert slice_graph.value(it(*s, "ClaimModule", "Filling"), PPRL.executedBy) == URIRef(f"{FILLING_MODULE}#it")


def test_the_filling_slice_conforms_to_the_ontologys_rules():
    assert violations(filling_slice()) == []


def _variant(change):
    process = filling_slice()
    change(process.process_structure.EntryNode.Node["ClaimShuttle"])
    return process


def _claim_twice(scope):
    module = scope.Node["ClaimModule"]
    module.Node = {"Filling": claim(FILLING_MODULE, {"Again": leaf(f"{LAB}Filling")})}


def _guard_names_a_leaf_outside_its_first(scope):
    scope.Precedes["ClaimModule_MoveToUnloading"] = precedes(
        SHUTTLE_SCOPE, "ClaimModule", "MoveToUnloading", when=f"{LAB}InTolerance", leaf=(*SHUTTLE_SCOPE, "MoveToModule"))


def _ordered_alternatives(scope):
    scope.Composition = Composition(value="Alternatives")


@pytest.mark.parametrize("change, message", [
    (_claim_twice, "which already holds"),
    (_guard_names_a_leaf_outside_its_first, "is neither its first process"),
    (_ordered_alternatives, "alternatives have no order"),
])
def test_a_graph_that_breaks_a_rule_does_not_conform(change, message):
    assert any(message in m for m in violations(_variant(change)))


def test_every_concept_the_process_aas_names_is_a_term_of_the_ontology():
    terms = set(vocabulary().subjects())
    named = set()

    def walk(value):
        if isinstance(value, dict):
            for reference in value.get("supplementalSemanticIds") or []:
                named.add(reference["keys"][0]["value"])
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(environment(filling_slice()))
    concepts = {n for n in named if n.startswith((str(PPRL), str(CSS)))}
    assert concepts and {URIRef(c) for c in concepts} <= terms, sorted(concepts - {str(t) for t in terms})
