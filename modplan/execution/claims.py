"""The claim pass (section 17.4 of aas-model's `docs/execution-model.md`, D43, D45): where a process's claim scopes are.

    result = place_claims(graph, reading, holder=...)   # graph: read_graph's; reading: read() of the resources' AASs
    result.graph, result.placed, result.findings

A unit needs a resource from its first leaf bound to it to its last, and while the resource holds the unit: from the
event whose End sets `HeldBy(unit)` to the resource to the event that moves it elsewhere. Events are the leaves (their
bound capability's End) and the claim scopes themselves: entering one runs the resource's Occupying, leaving it its
Releasing, and a station's Occupying takes custody. The pass computes each resource's range over the graph and wraps
it in a Claim node at the lowest node that contains it (on each branch of an Alternatives node apart), the children
from the first in the range to the last with every child on a path between them. Ranges and custody depend on each
other (a scope's entry moves custody), so the pass repeats until the scopes no longer change.

A resource that already has a Claim in the graph is checked instead: its range must lie inside one of its Claims
[`graph.claim-narrow`]. Two scopes of the unit must be disjoint or nested [`graph.claim-cross`]; a scope that would cross
another is not placed. Leaves bound to the same candidates are taken to need the same resource (the one that holds
the unit, 17.5). Repeat is not unrolled: custody is followed through one pass of a repeated body.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass, replace
from typing import Callable, Optional, Union

from aas_model import constants as c

from modplan.execution.graph import GRAPH_SEVERITIES, Binding, Claim, Graph, Node
from modplan.execution.model import And, Capability, Effect, Finding, FixedSubject, Reading, RuntimeSubject, SubjectRef
from modplan.execution.read import OCCUPYING, _product_types

HELD_BY = f"{c.LAB}HeldBy"
RELEASING = f"{c.LAB}Releasing"

Key = tuple                       # (resource AAS id or None, sorted candidate AAS ids): what a scope claims
_SAME = object()                  # an event that does not move custody


@dataclass(frozen=True)
class ClaimPass:
    graph: Graph                                      # with the scopes the pass placed
    placed: tuple[str, ...] = ()                      # the paths of the Claim nodes it added
    findings: tuple[Finding, ...] = ()
    origin: dict = field(default_factory=dict)        # each node's path to its path in the graph read (None: placed)


def place_claims(graph: Graph, reading: Reading, holder: Optional[Union[str, tuple]] = None) -> ClaimPass:
    """The graph with its claim scopes placed. `holder` is who holds the unit when the process starts (an AAS id, or
    the candidates it is one of), or None."""
    start = None if holder is None else ((holder, ()) if isinstance(holder, str) else (None, tuple(sorted(holder))))
    capabilities: dict[tuple[str, str], Capability] = {}
    for capability in reading.capabilities:
        capabilities.setdefault((capability.aas, capability.meaning), capability)
    written: dict[Key, list[str]] = {}
    for path, node in sorted(graph.nodes.items()):
        if node.claim is not None:
            written.setdefault(_key(node.claim), []).append(path)
    leaves_of = _Leaves(graph)
    findings: list[Finding] = []

    # Scopes move custody and custody widens scopes: repeat until they stand. Ranges only grow from round to round, and a
    # resource whose scope crosses another is refused for good, so this ends.
    targets: dict[Key, list[frozenset]] = {}
    refused: set = set()
    while True:
        built, origin, placed = _build(graph, targets)
        needs, movers = _needs(built, capabilities, start)
        current = {}
        for key, points in needs.items():
            if key in written or key in refused:
                continue
            found = [_leafset(graph, r) for r in _ranges(graph, _original(built, points, origin, movers))]
            current[key] = _merged([*targets.get(key, ()), *(f for f in found if f)])
        for key, path in _crossing(graph, current, written, leaves_of):
            refused.add(key)
            findings.append(Finding("graph.claim-cross", path, GRAPH_SEVERITIES["graph.claim-cross"]))
        current = {key: sets for key, sets in current.items() if key not in refused and sets}
        if current == targets:
            break
        targets = current

    # A Claim written in the graph must cover its range.
    needs, _ = _needs(built, capabilities, start)
    where = {original: path for path, original in origin.items() if original is not None}
    for key, paths in written.items():
        claims = [where[p] for p in paths]
        if any(not any(_inside(n, claim) for claim in claims) for _, n in needs.get(key, ())):
            findings.append(Finding("graph.claim-narrow", paths[0], GRAPH_SEVERITIES["graph.claim-narrow"]))
    return ClaimPass(built, tuple(placed), tuple(sorted(set(findings), key=lambda f: (f.path, f.code))), origin)


def _merged(sets: list) -> list:
    """The leaf sets with those that overlap joined."""
    found: list[frozenset] = []
    for s in sets:
        for other in [f for f in found if f & s]:
            found.remove(other)
            s = s | other
        found.append(s)
    return sorted(found, key=sorted)


def _crossing(graph: Graph, targets: dict, written: dict, leaves_of) -> list[tuple[Key, str]]:
    """The resources to refuse because a scope of theirs crosses another [`graph.claim-cross`], and where: of two that
    cross, the placed one, or of two placed the later in the order of their resources."""
    scopes = [(key, leaves, None) for key, sets in sorted(targets.items(), key=lambda kv: str(kv[0])) for leaves in sets]
    scopes += [(key, leaves_of(path), path) for key, paths in written.items() for path in paths]
    refused: dict[Key, str] = {}
    for i, (key_a, a, path_a) in enumerate(scopes):
        for key_b, b, path_b in scopes[i + 1:]:
            if key_a == key_b or key_a in refused or key_b in refused:
                continue
            if a & b and not (a <= b or b <= a):
                refused[key_b if path_b is None else key_a] = _lca(graph, a | b)
    return list(refused.items())


# ── What a scope claims ───────────────────────────────────────────────────────

def _key(x: Union[Claim, Binding]) -> Key:
    return (x.resource, ()) if x.resource is not None else (None, tuple(sorted(x.candidates)))


def _leaf_key(graph: Graph, node: Node) -> Optional[Key]:
    binding = node.binding
    if binding is None:
        return None
    if binding.claim is not None:
        claim = graph.nodes.get(binding.claim)
        return _key(claim.claim) if claim is not None and claim.claim is not None else None
    if binding.resource is None and not binding.candidates:
        return None
    return _key(binding)


def _capability(capabilities: dict, key: Key, meaning: Optional[str]) -> Optional[Capability]:
    for aas in ([key[0]] if key[0] is not None else key[1]):
        if (aas, meaning) in capabilities:
            return capabilities[(aas, meaning)]
    return None


def _custody(capability: Optional[Capability]):
    """What the capability's End does to the unit's custody: _SAME (nothing), None (clears it), True (its resource takes it).
    An assignment to another subject (a shuttle chosen at run time) is not followed."""
    if capability is None:
        return _SAME

    def flat(terms):
        for term in terms:
            if isinstance(term, And):
                yield from flat(term.terms)
            else:
                yield term

    def subject(ref):
        if isinstance(ref, SubjectRef) and 0 <= ref.index < len(capability.subjects):
            return capability.subjects[ref.index]
        return None

    for term in flat(capability.end):
        if not isinstance(term, Effect) or term.fluent is None or term.fluent.property != HELD_BY:
            continue
        unit = subject(term.fluent.subject)
        if not (isinstance(unit, RuntimeSubject) and unit.stands_for in _product_types()):
            continue
        if term.op == "clear":
            return None
        to = subject(term.operand)
        if term.op == "assign" and isinstance(to, FixedSubject) and to.target == capability.aas:
            return True
    return _SAME


# ── Order over the graph ──────────────────────────────────────────────────────

def _inside(path: str, node: str) -> bool:
    """Whether `path` is `node` or lies below it."""
    return path == node or path.startswith(node + "/")


class _Order:
    """Which children of a node come after which (through its Precedes), and which may be skipped."""

    def __init__(self, graph: Graph):
        self.graph = graph
        self.parent = {child: path for path, node in graph.nodes.items() for child in node.children}
        self.reach: dict[str, set] = {}
        self.conditional: dict[str, bool] = {}
        for path, node in graph.nodes.items():
            after = {child: set() for child in node.children}
            for edge in node.edges:
                if edge.first in after and edge.second in after:
                    after[edge.first].add(edge.second)
            for child in node.children:
                seen, stack = set(), [child]
                while stack:
                    for n in after[stack.pop()]:
                        if n not in seen:
                            seen.add(n)
                            stack.append(n)
                self.reach[child] = seen
            for child in node.children:
                self.conditional[child] = (node.alternatives or graph.nodes[child].only_if is not None
                                           or any(e.second == child and e.guarded for e in node.edges))
            for child in node.children:              # after a node that may be skipped, so may its successors
                if any(self.conditional[a] for a in node.children if child in self.reach[a]):
                    self.conditional[child] = True

    def lca(self, a: str, b: str) -> str:
        while not _inside(b, a):
            a = self.parent[a]
        return a

    def child_towards(self, ancestor: str, path: str) -> str:
        while self.parent.get(path) != ancestor:
            path = self.parent[path]
        return path

    def before(self, p: tuple, q: tuple) -> bool:
        """Whether point `p` runs before point `q`: a point is a leaf, or the entry or exit of a claim scope."""
        (kp, np), (kq, nq) = p, q
        if p == q:
            return False
        if np == nq:
            return kp == "enter" and kq == "exit"
        if _inside(nq, np):
            return kp == "enter"
        if _inside(np, nq):
            return kq == "exit"
        common = self.lca(np, nq)
        if self.graph.nodes[common].alternatives:
            return False
        return self.child_towards(common, nq) in self.reach[self.child_towards(common, np)]

    def unconditional(self, p: tuple, q: tuple) -> bool:
        """Whether point `p` runs whenever `q` does (no node between it and their common ancestor may be skipped): a later
        change of custody then overrides an earlier one."""
        common, at = self.lca(p[1], q[1]), p[1]
        while at != common:
            if self.conditional.get(at, False):
                return False
            at = self.parent[at]
        return True


def _points(graph: Graph) -> list[tuple]:
    found = []
    for path, node in sorted(graph.nodes.items()):
        if node.leaf:
            found.append(("leaf", path))
        elif node.claim is not None:
            found += [("enter", path), ("exit", path)]
    return found


def _needs(graph: Graph, capabilities: dict, start: Optional[Key]) -> tuple[dict[Key, set], set]:
    """The points each resource is needed at (its leaves, and every event while it holds the unit), and the points that
    move custody."""
    order = _Order(graph)
    needs: dict[Key, set] = {}
    changes: list[tuple[tuple, Optional[Key]]] = []                 # the points that move custody, and to whom
    for point in _points(graph):
        kind, path = point
        node = graph.nodes[path]
        if kind == "leaf":
            key = _leaf_key(graph, node)
            if key is None:
                continue
            needs.setdefault(key, set()).add(point)
            moved = _custody(_capability(capabilities, key, node.capability))
        else:
            key = _key(node.claim)
            moved = _custody(_capability(capabilities, key, OCCUPYING if kind == "enter" else RELEASING))
        if moved is not _SAME:
            changes.append((point, key if moved else None))
    for point in _points(graph):
        earlier = [(p, v) for p, v in changes if order.before(p, point)]
        holders = {v for p, v in earlier
                   if not any(order.before(p, p2) and order.before(p2, point)
                              and (order.unconditional(p2, p) or order.unconditional(p2, point)) for p2, _ in earlier)}
        if start is not None and not any(order.unconditional(p2, point) for p2, _ in earlier):
            holders.add(start)
        own = next((v for p, v in changes if p == point), _SAME)
        for key in (holders | ({own} if own is not _SAME else set())) - {None}:
            needs.setdefault(key, set()).add(point)
    return needs, {p for p, _ in changes}


def _ranges(graph: Graph, nodes: set) -> list[tuple[str, frozenset]]:
    """Where to wrap `nodes`: (the parent, the children to wrap), one for each branch of an Alternatives node."""
    order = _Order(graph)
    nodes = set(nodes)
    if not nodes or graph.nodes[graph.root].leaf:
        return []
    common = next(iter(nodes))
    for n in nodes:
        common = order.lca(common, n)
    if common in nodes or graph.nodes[common].leaf:
        if common == graph.root:
            parent, members = common, set(graph.nodes[common].children)
        else:
            parent, members = order.parent[common], {common}
    else:
        parent = common
        members = {order.child_towards(common, n) for n in nodes}
    if graph.nodes[parent].alternatives and len(members) > 1:
        return [r for m in sorted(members) for r in _ranges(graph, {n for n in nodes if _inside(n, m)})]
    node = graph.nodes[parent]
    while True:
        members |= {child for child in node.children
                    if any(child in order.reach[a] and b in order.reach[child] for a in members for b in members)}
        # The scope is entered when one edge into it holds (17.2), so its children must be entered alike: where a guarded
        # edge enters some and not all of them, its first node joins the scope and the guard stays inside.
        entering = [e for e in node.edges if e.second in members and e.first not in members]
        if not any(e.guarded for e in entering):
            break
        entries = {m: frozenset((e.first, e.outcome, e.leaf, e.condition) for e in entering if e.second == m)
                   for m in members if not any(e.second == m and e.first in members for e in node.edges)}
        if len(set(entries.values())) == 1:
            break
        members |= {e.first for e in entering if e.guarded}
    return [(parent, frozenset(members))]


def _original(built: Graph, points: set, origin: dict, movers: set) -> set:
    """`points` of the graph with the scopes placed so far, as nodes of the graph the pass was given (ranges are taken there).
    A leaf is itself. The entry of a scope whose Occupying takes custody (a station) is the whole scope, so the scope of the
    one that held the unit takes it in; any other entry is the scope's first leaves and an exit its last, so a hand-over by
    a leaf inside another's scope (a robot's move) shows as two ranges that overlap, not as one scope widened around the
    other."""
    order = _Order(built)
    found = set()
    for point in points:
        kind, path = point
        if kind == "leaf":
            found.add(origin[path])
            continue
        leaves = [("leaf", p) for p, x in built.nodes.items() if x.leaf and _inside(p, path)]
        if point in movers:
            ends = leaves
        elif kind == "enter":
            ends = [l for l in leaves if not any(order.before(o, l) for o in leaves)]
        else:
            ends = [l for l in leaves if not any(order.before(l, o) for o in leaves)]
        found |= {origin[p] for _, p in ends}
    return found


def _leafset(graph: Graph, members: tuple) -> frozenset:
    parent, children = members
    return frozenset(path for path, node in graph.nodes.items() if node.leaf and any(_inside(path, m) for m in children))


class _Leaves:
    def __init__(self, graph: Graph):
        self.graph = graph

    def __call__(self, node: str) -> frozenset:
        return frozenset(p for p, n in self.graph.nodes.items() if n.leaf and _inside(p, node))


def _lca(graph: Graph, leaves: frozenset) -> str:
    order = _Order(graph)
    common = next(iter(leaves))
    for leaf in leaves:
        common = order.lca(common, leaf)
    return order.parent.get(common, common) if graph.nodes[common].leaf else common


# ── Wrapping ──────────────────────────────────────────────────────────────────

def _build(graph: Graph, targets: dict[Key, list[frozenset]]) -> tuple[Graph, dict, list[str]]:
    """The graph with a Claim around each target (outer ones first); the original path of each node (None for a placed
    Claim), and the placed Claims' paths."""
    origin: dict[str, Optional[str]] = {path: path for path in graph.nodes}
    placed: list[str] = []
    scopes = sorted(((key, leaves) for key, sets in targets.items() for leaves in sets),
                    key=lambda s: (-len(s[1]), str(s[0]), sorted(s[1])))
    for key, leaves in scopes:
        where = {o: p for p, o in origin.items() if o is not None}
        for parent, members in _ranges(graph, {where[leaf] for leaf in leaves}):
            claim = Claim(resource=key[0]) if key[0] is not None else Claim(candidates=key[1])
            name = _name(key, graph.nodes[parent])
            graph, rename = _wrap(graph, parent, members, claim, name, key)
            origin = {rename(p): o for p, o in origin.items()}
            origin[f"{parent}/{name}"] = None
            placed = [rename(p) for p in placed] + [f"{parent}/{name}"]
    return graph, origin, placed


def _name(key: Key, parent: Node) -> str:
    """`Claim<resource>`: the AAS's last segment without `AAS`, or what the candidates' names share."""
    names = [i.rstrip("/").rsplit("/", 1)[-1] for i in ([key[0]] if key[0] is not None else key[1])]
    stem = names[0]
    for n in names[1:]:
        while not n.startswith(stem):
            stem = stem[:-1]
    stem = stem.removesuffix("AAS").rstrip("0123456789") or "Resource"
    base = "Claim" + stem[:1].upper() + stem[1:]
    taken = {child.rsplit("/", 1)[-1] for child in parent.children}
    name, i = base, 2
    while name in taken:
        name, i = f"{base}_{i}", i + 1
    return name


def _renamed(value, rename: Callable[[str], str]):
    if isinstance(value, str):
        return rename(value)
    if isinstance(value, tuple):
        return tuple(_renamed(v, rename) for v in value)
    if is_dataclass(value) and not isinstance(value, type):
        return replace(value, **{f.name: _renamed(getattr(value, f.name), rename) for f in fields(value) if f.init})
    return value


def _moved_keys(keys: tuple, submodel: str, name: str, rename: Callable[[str], str]) -> tuple:
    """A reference's keys into the ProcessStructure (``submodel``, idShort ``name``) moved with the node it names."""
    if not keys or keys[0][1] != submodel:
        return keys
    entities = []
    for kind, value in keys[1:]:
        if kind != "Entity":
            break
        entities.append(value)
    path = "/".join([name, *entities])
    new = rename(path)
    if new == path:
        return keys
    return (keys[0], *(("Entity", x) for x in new.split("/")[1:]), *keys[1 + len(entities):])


def _wrap(graph: Graph, parent: str, members: frozenset, claim: Claim, name: str, key: Key):
    scope = f"{parent}/{name}"

    def rename(s: str) -> str:
        return scope + s[len(parent):] if any(_inside(s, m) for m in members) else s

    node = graph.nodes[parent]
    inner = [e for e in node.edges if e.first in members and e.second in members]
    moved_guards = {e.condition for e in inner if e.condition}
    outer, seen = [], set()
    for edge in node.edges:
        if edge in inner:
            continue
        edge = replace(edge, first=scope if edge.first in members else edge.first,
                       second=scope if edge.second in members else edge.second,
                       leaf=rename(edge.leaf) if edge.leaf else edge.leaf)
        signature = (edge.first, edge.second, edge.outcome, edge.leaf, edge.condition)
        if signature not in seen:
            seen.add(signature)
            outer.append(edge)
    kept_guards = {e.condition for e in outer if e.condition}

    def into_scope(s: str) -> str:
        for g in moved_guards:
            if _inside(s, g):
                return scope + s[len(parent):]
        return rename(s)

    nodes: dict[str, Node] = {}
    for path, n in graph.nodes.items():
        if path == parent:
            continue
        n = _renamed(n, rename)
        if n.binding is not None and n.binding.subjects:
            n = replace(n, binding=replace(n.binding, subjects=tuple(
                (i, _moved_keys(keys, graph.submodel, graph.root.split("/")[0], rename)) for i, keys in n.binding.subjects)))
        if (n.leaf and n.binding is not None and n.binding.resource is None and n.binding.claim is None
                and _key(n.binding) == key and _inside(n.path, scope)):
            n = replace(n, binding=replace(n.binding, claim=scope, candidates=()))
        nodes[n.path] = n
    nodes[scope] = Node(
        scope, tuple(sorted(rename(m) for m in members)),
        edges=tuple(_renamed(replace(e, path=scope + e.path[len(parent):]), into_scope) for e in inner),
        guards=tuple((g, _renamed(t, into_scope)) for g, t in node.guards if f"{parent}/{g}" in moved_guards),
        claim=claim)
    nodes[parent] = replace(
        node, children=tuple(sorted({*(ch for ch in node.children if ch not in members), scope})),
        edges=tuple(sorted(outer, key=lambda e: e.path)),
        guards=tuple((g, t) for g, t in node.guards
                     if f"{parent}/{g}" not in moved_guards or f"{parent}/{g}" in kept_guards))
    return Graph(graph.aas, graph.submodel, graph.root, nodes, graph.findings), rename
