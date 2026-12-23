"""Binding a composite's inputs by meaning (D40, 4.13 step 3): what the SkillInvocation of the capability a composite skill realizes
sends each input of the composite's Operation, found from what the input means, never written by hand.

In this order, the first that has the input's meaning wins:

1. the unit type's Knowledge (``unit``): the element of the unit being processed (its rim, its content);
2. the product's requirement (``requirement``): what the unit's product requires of the capability (the fill volume);
3. what follows from where things are (``frames``): a meaning the caller can read through the frame chain (the nest's position
   along an axis: the axis's origin less the mount of the carrier holding the unit), which the planner resolves per action;
4. a property of a capability the composite is made of that has a value (``property``): a station constant; where several
   have the meaning, the one of the step the input is handed to;
5. otherwise a new Range (``range``): a free input, within the input's own limits, for the planner to choose.

Where the input's meaning is broader than what a source has (Position, where a capability has FillPosition), the narrower
meaning is taken if exactly one source of that rank has one; two leave the binding open (``Ambiguous``): generation stops
rather than guess.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Optional


class Ambiguous(ValueError):
    """Two sources of the same rank have the input's meaning."""


@dataclass(frozen=True)
class Source:
    """What an input is bound to: ``kind`` unit, requirement, property or range, the ``meaning`` (local name) it has, and for a
    property the ``handle`` the caller gave it (where it is)."""
    kind: str
    meaning: str
    handle: object = None


def bind(inputs: Mapping[str, Optional[str]], unit: Iterable[str] = (), requirements: Iterable[str] = (),
         properties: Optional[Mapping[str, Iterable[object]]] = None,
         preferred: Optional[Mapping[str, Iterable[object]]] = None,
         narrower: Callable[[str], Iterable[str]] = lambda meaning: (), framed: Iterable[str] = ()) -> dict[str, Source]:
    """Each input (name -> its meaning, a local name; None: its name) and what it is bound to. ``properties``: meaning -> the
    handles of the properties with that meaning and a value; ``preferred``: input -> the handles of the capability of the step
    it is handed to (they win a tie); ``narrower``: the meanings narrower than one (the vocabulary's subclasses); ``framed``: the
    meanings read through the frame chain."""
    unit, requirements, properties, framed = set(unit), set(requirements), dict(properties or {}), set(framed)
    found = {}
    for name, meant in inputs.items():
        meant = meant or name
        found[name] = (_one(name, meant, unit, "unit", narrower)
                       or _one(name, meant, requirements, "requirement", narrower)
                       or _one(name, meant, framed, "frames", narrower)
                       or _property(name, meant, properties, list((preferred or {}).get(name, ())), narrower)
                       or Source("range", meant))
    return found


def _candidates(meant: str, have, narrower) -> list[str]:
    """The meanings of ``have`` that are the input's: its own, else the narrower ones."""
    if meant in have:
        return [meant]
    return sorted(m for m in narrower(meant) if m in have)


def _one(name: str, meant: str, have: set, kind: str, narrower) -> Optional[Source]:
    found = _candidates(meant, have, narrower)
    if len(found) > 1:
        raise Ambiguous(f"{name} ({meant}) could be the {kind}'s {', '.join(found)}")
    return Source(kind, found[0]) if found else None


def _property(name: str, meant: str, properties: dict, preferred: list, narrower) -> Optional[Source]:
    meanings = _candidates(meant, properties, narrower)
    handles = [(m, h) for m in meanings for h in properties[m]]
    if len(handles) > 1:
        handles = [(m, h) for m, h in handles if h in preferred] or handles
    if len(handles) > 1:
        raise Ambiguous(f"{name} ({meant}) could be any of {len(handles)} properties: {', '.join(m for m, _ in handles)}")
    return Source("property", handles[0][0], handles[0][1]) if handles else None
