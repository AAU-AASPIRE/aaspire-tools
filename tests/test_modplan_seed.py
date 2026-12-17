"""A resource's asserted Initials into the store where it has none (modplan.execution.seed): the nests' (D57)."""
from __future__ import annotations

import rdflib

from modplan.execution.model import Knowledge, Literal, Reading
from modplan.execution.seed import PROVENANCE, STATE, seed_updates

LAB = "https://smartproductionlab.aau.dk/semantics/"
NEST = "https://smartproductionlab.aau.dk/aas/InputNestAAS"


def reading(*knowledge):
    return Reading(capabilities=(), goals=(), knowledge=knowledge, findings=())


def k(prop, initial, subject=NEST, kind="asserted"):
    return Knowledge("aas", "Variables/Knowledge/x", subject, LAB + prop, None, "single", initial, kind)


def test_a_resources_asserted_initials_are_seeded_where_the_store_has_none():
    r = reading(k("NestPurpose", Literal("iri", LAB + "Supply")), k("Capacity", Literal("number", 24.0)),
                k("Ready", Literal("boolean", True)),
                k("Weighed", Literal("boolean", False), subject=None),                  # a unit's: its tree writes it
                k("OccupiedBy", Literal("iri", "urn:x"), kind="observed"),               # the DMP's
                k("Material", None))                                                     # no Initial, nothing to write
    ds = rdflib.Dataset()
    state = ds.graph(rdflib.URIRef(STATE))
    state.add((rdflib.URIRef(NEST), rdflib.URIRef(LAB + "Ready"), rdflib.Literal(False)))   # an effect wrote it since
    updates = seed_updates(r, writer="test")
    assert len(updates) == 3
    for u in updates:
        ds.update(u)
    nest, lab = rdflib.URIRef(NEST), rdflib.Namespace(LAB)
    assert state.value(nest, lab.NestPurpose) == lab.Supply and state.value(nest, lab.Capacity).toPython() == 24.0
    assert state.value(nest, lab.Ready).toPython() is False                       # kept
    provenance = ds.graph(rdflib.URIRef(PROVENANCE))
    assert len(set(provenance.subjects())) == 2
    for u in updates:                                                             # seeding twice changes nothing
        ds.update(u)
    assert len(set(provenance.subjects())) == 2 and len(list(state.objects(nest, lab.NestPurpose))) == 1
