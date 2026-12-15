"""A role's candidates (plan D53 (3); aas-model's ``docs/execution-model.md`` 17.5): the instances that may fill it, asked
of the line's AASs, never written into the Process AAS.

An instance is a candidate when its ``derivedFrom`` is the role's Type or a type below it (aas-model's type tree), it
offers every capability the role's leaves require, and the role's Only, where given, names it. Whether it is usable now
(free, not locked out) is the state store's and the executor's.

    candidates(graph, "Shuttle", envs, reading)     # AAS ids, in the order of ``envs``
"""

from __future__ import annotations

from typing import Iterable

TYPE_AAS = "https://smartproductionlab.aau.dk/aas/types/"


def conforms(derived: str, kind: str) -> bool:
    """Whether the type AAS ``derived`` is ``kind`` or a type below it."""
    if derived == kind:
        return True
    if not (derived.startswith(TYPE_AAS) and kind.startswith(TYPE_AAS)):
        return False
    from aas_model.types import TYPES
    at, wanted = derived[len(TYPE_AAS):], kind[len(TYPE_AAS):]
    seen = set()
    while at and at not in seen:
        if at == wanted:
            return True
        seen.add(at)
        at = TYPES[at].parent if at in TYPES else None
    return False


def shells(envs: Iterable[dict]) -> list[dict]:
    """Every AAS shell of the environments (one AAS each, or merged)."""
    return [shell for env in envs for shell in env.get("assetAdministrationShells", [])]


def candidates(graph, role: str, envs: Iterable[dict], reading) -> tuple[str, ...]:
    """The instances that may fill ``role`` of ``graph``."""
    wanted = graph.roles[role]
    needed = {graph.processes[p].capability for p in graph.leaves_of(role) if graph.processes[p].capability}
    offered = {(c.aas, c.meaning) for c in reading.capabilities}
    found = []
    for shell in shells(envs):
        aas = shell.get("id")
        if (shell.get("assetInformation") or {}).get("assetKind") == "Type":
            continue
        if wanted.only and aas not in wanted.only:
            continue
        derived = ((shell.get("derivedFrom") or {}).get("keys") or [{}])[0].get("value") or ""
        if wanted.type and not conforms(derived, wanted.type):
            continue
        if any((aas, meaning) not in offered for meaning in needed):
            continue
        found.append(aas)
    return tuple(dict.fromkeys(found))


__all__ = ["candidates", "conforms", "shells"]
