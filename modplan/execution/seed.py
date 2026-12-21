"""A resource's asserted state where the store has none yet: its declared Initials (plan section 7, D36, D57).

Observed state the DMP writes, a unit's initial values its tree writes when it admits the unit (D35); what nobody
writes is a resource's asserted variable before any effect has changed it: where a nest is mounted, what it is for and
what it holds (D51 (2), D57). ``seed_updates`` makes one SPARQL update per such variable (asserted, with a subject and
an Initial), each inserting the value and its provenance record only where the store has no value: a value an effect
wrote since (a nest moved) is kept.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .model import Literal, Reading

STATE = "https://smartproductionlab.aau.dk/state"
PROVENANCE = f"{STATE}/provenance"
RECORD = "https://smartproductionlab.aau.dk/dmp/state#"      # the DMP's and the tree's provenance record
XSD = "http://www.w3.org/2001/XMLSchema#"


def term(value: Literal) -> str:
    """A declared Initial as a SPARQL term."""
    if value.type == "iri":
        return f"<{value.value}>"
    if value.type == "boolean":
        return "true" if value.value else "false"
    if value.type == "number":
        return f'"{float(value.value)!r}"^^<{XSD}double>'
    return json.dumps(str(value.value))


def seed_updates(reading: Reading, writer: str = "seed", time: str | None = None, skip=frozenset()) -> list[str]:
    """One update per resource variable to seed: asserted, with a subject (a unit's have none) and an Initial; none about
    a subject in ``skip`` (the Type AASs: a type's Initial is what its instances start with, not a fact about it)."""
    time = time or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    updates = []
    for k in sorted(reading.knowledge, key=lambda k: (k.subject or "", k.property or "")):
        if k.kind != "asserted" or k.initial is None or not k.subject or not k.property or k.subject in skip:
            continue
        s, p = f"<{k.subject}>", f"<{k.property}>"
        updates.append(
            f"INSERT {{ GRAPH <{STATE}> {{ {s} {p} {term(k.initial)} }} GRAPH <{PROVENANCE}> {{ ?record "
            f"<{RECORD}subject> {s} ; <{RECORD}property> {p} ; <{RECORD}writer> {json.dumps(writer)} ; "
            f'<{RECORD}time> "{time}"^^<{XSD}dateTime> }} }} '
            f"WHERE {{ FILTER NOT EXISTS {{ GRAPH <{STATE}> {{ {s} {p} ?value }} }} "
            f'BIND(IRI(CONCAT("urn:dmp:state:", SHA256(CONCAT(STR({s}), "\\n", STR({p}))))) AS ?record) }}')
    return updates
