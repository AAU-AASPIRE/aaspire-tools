"""A process graph as the flow of one unit: what a line program (``modgen.line``) draws for each shuttle.

The graph (a Process AAS's ProcessStructures, read by ``modplan.execution.graph``) says what has to end before what, under
which outcome, and how edges join. A shuttle carries one unit and does one step at a time, so the unit's way through it is a
flow chart: a step, and by what came out of it the next one. ``flow`` walks the graph by the rules of the execution model
(aas-model's docs/execution-model.md, 17.2) with every outcome of every step, as the agents walk it with the one that came:

- an edge is decided when its first process ends (an unguarded one true, a guarded one by the outcome); a process is reached
  when every edge into it is decided, and runs if one of them is true, or where its Join is All, all are; else it is skipped
  and the edges out of it are false. An edge with a Relation orders nothing here: the steps of a unit never overlap;
- the moves, claims and releases (``HANDLING``) are taken as done: the program makes them true for the step that needs them
  (the shuttle goes to the station it is given, the station is the shuttle's until it is sent on). What is kept of them is
  whether the shuttle is landed for a step (a Landing before it), so that the unit rests on the module's support;
- of steps that are ready together the first in the graph's order is done first.

What is left to do is the same after different ways through the graph (two rejections planned apart, say), so equal
remainders become one block.
"""
from __future__ import annotations

from dataclasses import dataclass, field

HANDLING = {"Occupying", "Releasing", "Transporting", "MoveToPosition", "Receiving", "Landing", "Levitating"}
GOOD, REJECTED, UNFINISHED = "good", "rejected", "unfinished"        # how a unit's way through the graph ends
REJECTING, UNLOADING, LANDING = "Rejecting", "Unloading", "Landing"
# What a step may report, the outcome that lets the unit go on first; the last is what holds when none before it does.
OUTCOMES = (("Passed", "Failed"), ("InTolerance", "Underfilled", "OutOfTolerance"))
MOST_STEPS = 60


def local(iri: str | None) -> str:
    return (iri or "").rsplit("/", 1)[-1].rsplit("#", 1)[-1]


@dataclass(frozen=True)
class Step:
    """A block of the flow: a process of the graph and where the unit goes after it: ``then``, (outcome, step or end) each;
    one without an outcome: always."""
    name: str
    process: object = field(compare=False)
    then: tuple[tuple[str, str], ...] = ()
    landed: bool = False                    # the shuttle stands on the table for it, instead of floating


@dataclass(frozen=True)
class _State:
    """How far a unit is: the processes ended (True: carried out, False: skipped) and the edges decided."""
    ended: frozenset
    decided: frozenset


class Walk:
    """One unit's way through a graph, for every outcome (``flow``) or for those that come (``after``)."""

    def __init__(self, graph):
        self.graph = graph
        self.into = {p: [] for p in graph.processes}
        self.out = {p: [] for p in graph.processes}
        for i, e in enumerate(graph.edges):
            if e.condition is not None:
                raise ValueError(f"{e.path}: guarded by a condition, which neither this program nor the agents evaluate")
            self.into[e.second].append(i)
            self.out[e.first].append(i)
        self.order = self._order()

    def _order(self) -> list[str]:
        """The processes, each after those before it; the graph's own order where it leaves one."""
        left, found = {p: {self.graph.edges[i].first for i in self.into[p]} for p in self.graph.processes}, []
        while left:
            free = next((p for p, before in left.items() if not before), None)
            if free is None:
                raise ValueError(f"{self.graph.name}: a circle through {', '.join(sorted(map(self.name, left)))}")
            del left[free]
            found.append(free)
            for before in left.values():
                before.discard(free)
        return found

    @staticmethod
    def name(path: str) -> str:
        return path.rsplit("/", 1)[-1]

    def is_work(self, p: str) -> bool:
        return local(self.graph.processes[p].capability) not in HANDLING

    def landed(self, p: str) -> bool:
        """Whether the last the graph has the shuttle do before ``p`` is to land."""
        for i in self.into[p]:
            q = self.graph.edges[i].first
            does = local(self.graph.processes[q].capability)
            if does == LANDING or (does in HANDLING - {"Levitating", "MoveToPosition", "Transporting"} and self.landed(q)):
                return True
        return False

    def begin(self) -> _State:
        return self._settled({}, {})

    def after(self, state: _State, p: str, outcome: str | None = None) -> _State:
        """The state when process ``p`` has ended with ``outcome`` (its name)."""
        ended, decided = dict(state.ended), dict(state.decided)
        ended[p] = True
        for i in self.out[p]:
            guard = self.graph.edges[i].outcome
            decided[i] = guard is None or local(guard) == outcome
        return self._settled(ended, decided)

    def _settled(self, ended: dict, decided: dict) -> _State:
        """What follows by itself: handling done, processes that do not run skipped."""
        moved = True
        while moved:
            moved = False
            for p in self.order:
                runs = None if p in ended else self._runs(p, decided)
                if runs is None or (runs and self.is_work(p)):
                    continue
                ended[p], moved = runs, True
                for i in self.out[p]:
                    if runs and self.graph.edges[i].outcome is not None:
                        raise ValueError(f"{self.graph.edges[i].path}: guarded by an outcome of {self.name(p)}, which reports none")
                    decided[i] = runs
        return _State(frozenset(ended.items()), frozenset(decided.items()))

    def _runs(self, p: str, decided: dict) -> bool | None:
        if any(i not in decided for i in self.into[p]):
            return None
        return self.graph.processes[p].runs([decided[i] for i in self.into[p] if self.graph.edges[i].relation != "EndToEnd"])

    def ready(self, state: _State) -> list[str]:
        ended, decided = dict(state.ended), dict(state.decided)
        return [p for p in self.order if p not in ended and self._runs(p, decided)]

    def end(self, state: _State) -> str:
        """How the unit ended, nothing being ready: rejected if a Rejecting ran, good if every step of the product was
        carried out and it was unloaded, where the graph does that."""
        ended = dict(state.ended)
        ran = {local(self.graph.processes[p].capability) for p, done in ended.items() if done}
        if REJECTING in ran:
            return REJECTED
        whole = all(ended.get(p) for p, n in self.graph.processes.items() if n.refines is not None)
        unloads = any(local(n.capability) == UNLOADING for n in self.graph.processes.values())
        return GOOD if whole and (UNLOADING in ran or not unloads) else UNFINISHED

    def outcomes(self, p: str) -> list[str]:
        """The outcomes of ``p`` the edges out of it name, with the one that holds when none of them does; none: []."""
        named = {local(self.graph.edges[i].outcome) for i in self.out[p] if self.graph.edges[i].outcome is not None}
        if not named:
            return []
        family = next((f for f in OUTCOMES if named <= set(f)), None)
        if family is None:
            raise ValueError(f"{self.name(p)}: nothing here tells {', '.join(sorted(named))} from what its skill reports")
        return [o for o in family if o in named or o in (family[0], family[-1])]


def flow(graph, judged=lambda process: ()) -> list[Step]:
    """The flow of a unit through ``graph``, its first step first and then along the way of a good unit. ``judged``: the
    outcomes of a process no edge is guarded by though its skill reports them (the first lets the unit go on, after any
    other it is not finished: an inspection fails a vial whether the graph says so or not)."""
    walk = Walk(graph)
    made: dict[tuple, Step] = {}                # what is done from here on -> its block
    seen: dict[_State, str] = {}
    same: dict[str, set[str]] = {}              # block -> the processes it stands for

    def visit(state: _State) -> str:
        if state in seen:
            return seen[state]
        ready = walk.ready(state)
        if not ready:
            seen[state] = walk.end(state)
            return seen[state]
        p = ready[0]
        process = graph.processes[p]
        if outcomes := walk.outcomes(p):
            then = tuple((o, visit(walk.after(state, p, o))) for o in outcomes)
        else:
            on, others = visit(walk.after(state, p)), tuple(judged(process))
            then = (("", on),) if not others else ((others[0], on), *((o, UNFINISHED) for o in others[1:]))
        if len({to for _, to in then}) == 1:                    # the same whatever came out
            then = (("", then[0][1]),)
        key = (process.capability, process.binding, process.refines, then, walk.landed(p))
        if key not in made:
            if len(made) >= MOST_STEPS:
                raise ValueError(f"{graph.name}: more than {MOST_STEPS} steps, the ways apart counted")
            made[key] = Step(f"#{len(made)}", process, then, walk.landed(p))
        same.setdefault(made[key].name, set()).add(walk.name(p))
        seen[state] = made[key].name
        return seen[state]

    first = visit(walk.begin())
    if first in (GOOD, REJECTED, UNFINISHED):
        raise ValueError(f"{graph.name}: nothing in it is work a module does")
    names: dict[str, str] = {}                                  # a block is called as the first of its processes
    for block, processes in same.items():
        simplest = min(processes, key=lambda n: (len(n), n))
        name, k = simplest, 2
        while name in names.values():                           # the same process with something else left to do after it
            name, k = f"{simplest}_way{k}", k + 1
        names[block] = name
    first = names[first]
    by_name = {names[s.name]: Step(names[s.name], s.process, tuple((o, names.get(to, to)) for o, to in s.then), s.landed) for s in made.values()}
    found: list[Step] = []

    def lay(name: str):                                         # the way of a good unit first, then what turns off it
        while name in by_name and by_name[name] not in found:
            found.append(by_name[name])
            name = by_name[name].then[0][1]

    lay(first)
    for step in found:                                          # (it grows meanwhile)
        for _, to in step.then[1:]:
            lay(to)
    return found
