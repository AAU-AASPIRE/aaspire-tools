"""Conformance of an AAS to the Type AAS it is derived from (D39), before the execution model's validator.

    findings = check(environment)          # environment: the dict of an AAS JSON file with one shell

The rule is aas-model's (``aas_model.conformance``): the AAS holds every element its type marks mandatory, at the same
idShortPath, of the same model type, with the same semanticId. The Type AASs are aas-model's (``aas_model.types``), or
those a caller passes (a registry's), by id. An AAS derived from nothing has nothing to conform to; one derived from an
AAS that is no known type is reported as a warning, not refused (a module written before the types, derived from the
old ``…/aas/templates/resource``). modreg's writer derives a module from the type its spec names (``aas.derived_from``),
else from Module.
"""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Optional

from aas_model.conformance import conformance, derived_from, shell
from aas_model.types import TYPES, build_type, type_id
from basyx.aas.adapter.json import json_serialization

from .ontology import Finding

BY_ID = {type_id(name): name for name in TYPES}


@lru_cache(maxsize=None)
def _type_text(identifier: str) -> Optional[str]:
    name = BY_ID.get(identifier)
    return json_serialization.object_store_to_json(build_type(name)) if name else None


def type_environment(identifier: str) -> Optional[dict]:
    """The Type AAS of that id as AAS JSON, if it is one of aas-model's."""
    text = _type_text(identifier)
    return json.loads(text) if text else None


def check(environment: dict, types: Optional[dict] = None) -> list[Finding]:
    """What keeps the AAS from conforming to its type: an error per mandatory element it lacks or holds otherwise, a
    warning if it is derived from an AAS that is no known type. ``types``: Type AASs by id, besides aas-model's."""
    parent = derived_from(environment)
    if parent is None:
        return []
    found = (types or {}).get(parent) or type_environment(parent)
    name = shell(environment).get("idShort", "")
    if found is None:
        return [Finding("warning", name, f"conformance.type: derived from {parent}, which is no known Type AAS")]
    return [Finding("error", f"{name}/{path}", f"conformance: {message}")
            for path, _, message in (line.partition(": ") for line in conformance(environment, found))]


COORDINATE = "https://smartproductionlab.aau.dk/variables/Coordinate/1/0"


@lru_cache(maxsize=None)
def type_elements(identifier: str) -> Optional[dict]:
    """The elements of the Type AAS of that id (aas-model's), by idShortPath: (mandatory, their meanings, a coordinate); None for an id
    that is no known type. What a term may read of a subject of that type (draft 10)."""
    environment = type_environment(identifier)
    if environment is None:
        return None
    found = {}

    def walk(element: dict, path: str, required: bool) -> None:
        required = required and any(q.get("type") == "SMT/Cardinality" and q.get("value") in ("One", "OneToMany")
                                    for q in element.get("qualifiers", ()))
        meanings = tuple(r["keys"][0]["value"] for r in element.get("supplementalSemanticIds") or () if r.get("keys"))
        semantic = (element.get("semanticId") or {}).get("keys") or [{}]
        found[path] = (required, meanings, semantic[0].get("value") == COORDINATE)
        children = element.get("submodelElements") if element.get("modelType") == "Submodel" else \
            element.get("value") if element.get("modelType") == "SubmodelElementCollection" else None
        for child in children or ():
            walk(child, f"{path}/{child['idShort']}", required)

    for submodel in environment.get("submodels", ()):
        walk(submodel, submodel["idShort"], True)
    return found
