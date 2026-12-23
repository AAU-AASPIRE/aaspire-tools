"""modreg.projection on a process graph: aas-model's ProcessStructures read in PPRL's terms and checked by its SHACL rules.

The AAS says what its elements stand for by their supplemental semantic ids (css:Process, pprl:directlyPrecedes,
pprl:until, ...); the projection's generic rules (05-concepts, 55-relations) state that, 60-process-graph and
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
    AAS_ID, LAB,
)
from aas_model.submodel_templates.process_structure import precedes, role   # noqa: E402
from modreg.projection import CSS, ONTOLOGY, PPRL, project, vocabulary       # noqa: E402

SH = Namespace("http://www.w3.org/ns/shacl#")
GRAPH = f"{AAS_ID}/submodels/ProcessStructures/Main"


def it(*path: str) -> URIRef:
    """The #it of an element of the structure; a bare name is a process of Processes."""
    if len(path) == 1:
        path = ("Processes", *path)
    return URIRef("/".join((GRAPH, *path)) + "#it")


def whole() -> URIRef:
    return URIRef(GRAPH + "#it")


def environment(process) -> dict:
    return json.loads(json_serialization.object_store_to_json(build_from_model(process)))


def violations(process, edit=None) -> list[str]:
    shapes = Graph().parse(ONTOLOGY / "PPRL" / "PPRL-rules.shacl.ttl")
    env = environment(process)
    if edit:
        edit(env)
    _, report, _ = pyshacl.validate(project([env], structure=False), shacl_graph=shapes,
                                    inference="rdfs", advanced=True)
    return sorted(str(m) for m in report.objects(None, SH.resultMessage))


@pytest.fixture(scope="module")
def slice_graph():
    return project([environment(filling_slice())], structure=False)


def test_the_processes_are_leaves_of_the_whole_process(slice_graph):
    leaves = set(slice_graph.subjects(RDF.type, PPRL.LeafProcess))
    assert set(slice_graph.objects(whole(), PPRL.hasSubProcess)) == leaves
    assert (whole(), RDF.type, CSS.Process) in slice_graph
    assert {it(n) for n in ("OccupyShuttle", "Filling", "ReleaseModule", "ReleaseShuttle")} <= leaves and len(leaves) == 14
    assert all(len(set(slice_graph.objects(leaf_, CSS.requiresCapability))) == 1 for leaf_ in leaves)


def test_the_order_and_its_guards_are_the_ontologys(slice_graph):
    assert (it("OccupyModule"), PPRL.directlyPrecedes, it("Filling")) in slice_graph
    assert (it("Unloading"), PPRL.directlyPrecedes, it("ReleaseShuttle")) in slice_graph
    guards = {slice_graph.value(g, PPRL.guardTo): g for g in slice_graph.subjects(RDF.type, PPRL.Guard)}
    assert set(guards) == {it("MoveToUnloading"), it("MoveToRejection")}
    to_unloading = guards[it("MoveToUnloading")]
    assert slice_graph.value(to_unloading, PPRL.guardFrom) == it("Filling")
    assert slice_graph.value(to_unloading, PPRL.whenOutcome) == URIRef(f"{LAB}InTolerance")


def role_it(name: str) -> URIRef:
    return it("Roles", name)


def test_leaves_run_on_roles_which_have_a_type_and_restrictions(slice_graph):
    for name in ("OccupyShuttle", "MoveToModule", "ReleaseShuttle"):
        assert slice_graph.value(it(name), PPRL.executedByRole) == role_it("Shuttle")
    assert slice_graph.value(it("Filling"), PPRL.executedByRole) == role_it("FillingModule")
    assert slice_graph.value(it("Filling"), PPRL.executedBy) is None          # an instance fills the role at run time
    roles = set(slice_graph.subjects(RDF.type, PPRL.ResourceRole))
    assert roles == {role_it(n) for n in ("Shuttle", "FillingModule", "UnloadingModule", "RejectionStation")}
    assert slice_graph.value(role_it("Shuttle"), PPRL.roleType) is not None
    assert set(slice_graph.objects(role_it("RejectionStation"), PPRL.restrictedTo))
    assert slice_graph.value(role_it("RejectionStation"), PPRL.roleType) is None


def test_the_filling_slice_conforms_to_the_ontologys_rules():
    assert violations(filling_slice()) == []


def _variant(change):
    process = filling_slice()
    change(process)
    return process


def _a_leaf_without_a_role(process):
    process.process_structures.ProcessStructure["Main"].Processes.Process["Filling"].Binding = None


def _a_role_distinct_from_itself(process):
    sid = process.process_structures.id
    shuttle = process.process_structures.ProcessStructure["Main"].Roles.Role["Shuttle"]
    shuttle.DistinctFrom = role("Shuttle", None, distinct_from=("Shuttle",), submodel_id=sid).DistinctFrom


def _an_order_that_closes_a_cycle(process):
    process.process_structures.ProcessStructure["Main"].Precedes.Precedes["ReleaseShuttle_OccupyShuttle"] = precedes(
        "ReleaseShuttle", "OccupyShuttle", submodel_id=process.process_structures.id)


@pytest.mark.parametrize("change, message", [
    (_a_leaf_without_a_role, "exactly one role"),
    (_a_role_distinct_from_itself, "distinct from itself"),
    (_an_order_that_closes_a_cycle, "cycle"),
])
def test_a_graph_that_breaks_a_rule_does_not_conform(change, message):
    assert any(message in m for m in violations(_variant(change)))


def test_a_role_with_neither_type_nor_only_does_not_conform():
    """The template refuses such a role, so the shapes are tried on the environment's JSON."""
    def strip(node):
        if isinstance(node, dict):
            if node.get("idShort") == "Shuttle" and node.get("modelType") == "SubmodelElementCollection":
                node["value"] = [e for e in node["value"] if e["idShort"] not in ("Type", "Only")]
            for child in node.values():
                strip(child)
        elif isinstance(node, list):
            for child in node:
                strip(child)
    assert any("Type or the instances" in m for m in violations(filling_slice(), strip))


def test_a_join_and_the_whole_process_are_projected_per_structure():
    """Fixture g06: Unload joins on All, Reject on Any; the whole process is the structure, not the submodel."""
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "aas-model" / "tests" / "fixtures" / "execution" / "g06-join" / "aas.json"
    if not path.is_file():
        pytest.skip("aas-model's fixtures are not here")
    found = project([json.loads(path.read_text(encoding="utf-8"))], structure=False)
    name = lambda node: str(node).removesuffix("#it").rsplit("/", 1)[-1]                                    # noqa: E731
    assert {(name(s), str(o)) for s, o in found.subject_objects(PPRL.joinsOn)} == {("Unload", "All"), ("Reject", "Any")}
    assert {name(s) for s in found.subjects(PPRL.hasSubProcess, None)} == {"Main"}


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
