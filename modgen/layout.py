"""Compact layout of a system's networks: blocks in a table inside their groups, groups in rows whose edges line up, a sequence
from left to right as it runs.

The 4diac IDE draws a block about 100 units high per pin row (the larger of the event and of the
data pins, in or out) plus 300, and about as wide as its longest pin names or its type and
instance name; its system check reports blocks that overlap with these sizes, which is how they
were measured. Left of a block the IDE writes the values of its parameters, and since every
connection is hidden, at each connected pin a label naming the other end (or how many there are):
a block gets room for the longest of them on each side. A block in a group is placed relative to
the group's content, which begins below the group's title and its wrapped comment.

``relayout`` lays out one network from scratch; ``place_new`` gives the blocks that a layout
arranged in the IDE does not have yet (a skill added since) a free place in their group, and
``make_room`` spreads such a layout where its blocks, labels or groups overlap.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

PIN_ROW, BLOCK, CHAR, NAME_CHAR = 100, 300, 45, 60     # IDE units
GAP, TOP, PAD, GROUP_GAP = 200, 150, 200, 300
ROW_WIDTHS = (12000, 15000, 18000, 22000)                # how wide a row of groups may be
STEPS = 6                                                # of a sequence beside each other
GATHER = "SKILL_FailMerge"                              # gathers the failures of two blocks
COMMANDS = ("INIT", "HALT", "ABORT", "RESET")            # events that go to every step: they say nothing of the order
VALUE_ROOM = (100, 1500)                                 # room for parameter values, least and most
LABEL_CHAR, LABEL_PAD, LABEL_MOST = 40, 150, 40          # a hidden connection's label: per character, arrow
OUTER = 8                    # characters the IDE writes for the enclosing instance at an interface pin
HEADER, COMMENT_LINE, COMMENT_CHAR = 220, 110, 36        # a group's title, and per line of its comment
CONNECTIONS = ("EventConnections", "DataConnections", "AdapterConnections")
GENERIC = re.compile(r"(PUBLISH|SUBSCRIBE|SERVER|CLIENT)_(\d+)(?:_(\d+))?")


class Sizer:
    """The size of a block as the IDE draws it, from its interface: (room for values, width, height)."""

    def __init__(self, types: Path):
        self.files = {p.stem: p for p in Path(types).rglob("*.fbt")}
        self.pins: dict[str, tuple[list[str], list[str], int]] = {}

    def interface(self, typ: str) -> tuple[list[str], list[str], int]:
        """Input and output pin names of a block type, and how many rows its pins take."""
        name = typ.rpartition("::")[2]
        if name not in self.pins:
            if name in self.files:
                iface = ET.parse(self.files[name]).getroot().find("InterfaceList")
                self.pins[name] = pins(iface, "EventInputs", "EventOutputs")
            elif m := GENERIC.fullmatch(name):          # generic comm FBs are declared after the system
                kind, a, b = m[1], int(m[2]), int(m[3] or 0)
                sd, rd = {"PUBLISH": (a, 0), "SUBSCRIBE": (0, a), "SERVER": (b, a), "CLIENT": (a, b)}[kind]
                ins, outs = ["INIT", "REQ", "QI", "ID"] + [f"SD_{i}" for i in range(sd)], \
                    ["INITO", "CNF", "QO", "STATUS"] + [f"RD_{i}" for i in range(rd)]
                self.pins[name] = (ins, outs, 2 + max(2 + sd, 2 + rd))
            else:
                self.pins[name] = (["INPUT_PIN"] * 4, ["OUTPUT"] * 4, 8)
        return self.pins[name]

    def __call__(self, el) -> tuple[float, float, float]:
        if el.tag == "SubApp":
            ins, outs, rows = pins(el.find("SubAppInterfaceList"), "SubAppEventInputs", "SubAppEventOutputs")
            label = el.get("Name")
        else:
            ins, outs, rows = self.interface(el.get("Type"))
            label = max(el.get("Name"), el.get("Type").rpartition("::")[2], key=len)
        width = max(CHAR * (longest(ins) + longest(outs)) + 100, NAME_CHAR * len(label) + 150)
        values = [p.get("Value") or "" for p in el.findall("Parameter")]
        room = min(VALUE_ROOM[1], max(VALUE_ROOM[0], CHAR * longest(values) + 100)) if values else VALUE_ROOM[0]
        return room, width, PIN_ROW * rows + BLOCK


def pins(iface, events_in: str, events_out: str) -> tuple[list[str], list[str], int]:
    if iface is None:
        return [], [], 1
    names = lambda path: [e.get("Name") for e in iface.findall(path)]  # noqa: E731
    ei, eo = names(f"{events_in}/*"), names(f"{events_out}/*")
    di, do = names("InputVars/VarDeclaration"), names("OutputVars/VarDeclaration")
    si, po = names("Sockets/AdapterDeclaration"), names("Plugs/AdapterDeclaration")   # below the data pins
    return (ei + di + si, eo + do + po,
            max(1, max(len(ei), len(eo)) + max(len(di), len(do)) + max(len(si), len(po))))


def longest(texts) -> int:
    return max((len(t) for t in texts), default=0)


def num(value: float) -> str:
    return str(int(round(value)))


def group_of(el) -> str | None:
    attr = el.find("Attribute[@Name='GroupName']")
    return attr.get("Value") if attr is not None else None


def header(group) -> float:
    """The height of a group's title and its comment, wrapped at the group's width: the group's
    blocks are placed relative to below it."""
    fits = max(1, int((float(group.get("width")) - 2 * PAD) // COMMENT_CHAR))
    lines, line = 0, 0
    for word in (group.get("Comment") or "").split():
        if line and line + 1 + len(word) > fits:
            lines, line = lines + 1, len(word)
        else:
            line += len(word) + (1 if line else 0)
    return HEADER + COMMENT_LINE * (lines + (1 if line else 0))


def labels(net) -> dict[str, list[float]]:
    """The room the labels of hidden connections take left (inputs) and right (outputs) of each
    block of a network. A pin with one connection is labelled with its other end, one with more
    with their number."""
    ends: dict[tuple[str, int, str], list[str]] = {}
    for group in net:
        if group.tag in CONNECTIONS:
            for conn in group:
                src, dst = conn.get("Source"), conn.get("Destination")
                for here, there, side in ((dst, src, 0), (src, dst, 1)):
                    block, _, pin = here.rpartition(".")
                    if block:
                        ends.setdefault((block, side, pin), []).append(there)
    room: dict[str, list[float]] = {}
    for (block, side, _), others in ends.items():
        text = others[0] if len(others) == 1 else str(len(others))
        if len(others) == 1 and "." not in text:
            text = "x" * OUTER + "." + text                   # a pin of the network's own interface
        r = room.setdefault(block, [0.0, 0.0])
        r[side] = max(r[side], LABEL_CHAR * min(len(text), LABEL_MOST) + LABEL_PAD)
    return room


def measure(net, size):
    """The box of a block in ``net``: (room left, width, height, room right), the room for its
    parameter values and connection labels."""
    room = labels(net)

    def box(el) -> tuple[float, float, float, float]:
        values, width, height = size(el)
        left, right = room.get(el.get("Name"), (0.0, 0.0))
        return max(values, left), width, height, right
    return box


def columns(n: int) -> int:
    """How many blocks of a group go beside each other: a few in one row, more in two rows, many in about a square."""
    return n if n <= 4 else math.ceil(n / 2) if n <= 10 else math.ceil(math.sqrt(n)) + 1


def tracks(cells, left: float, top: float) -> tuple[float, float]:
    """Place blocks in columns and rows as a table does: ``cells`` (block, its box, column, row). A column is as wide as its widest
    labels, blocks and labels again, a row as high as its highest block, so that the blocks of a column stand exactly below each
    other. Returns the width and height the table takes."""
    before, after, high = {}, {}, {}
    for _, (room, width, height, right), c, r in cells:
        before[c], after[c] = max(before.get(c, 0), room), max(after.get(c, 0), width + right)
        high[r] = max(high.get(r, 0), height)
    x, y, xs, ys = left, top, {}, {}
    for c in sorted(before):
        xs[c] = x + before[c]
        x = xs[c] + after[c] + GAP
    for r in sorted(high):
        ys[r] = y
        y += high[r] + GAP
    for block, _, c, r in cells:
        block.set("x", num(xs[c]))
        block.set("y", num(ys[r]))
    return x - GAP - left, y - GAP - top


def grid(blocks, box, left: float, top: float, cols: int) -> tuple[float, float]:
    """Place ``blocks`` in rows of ``cols`` from (left, top); return the width and height they take."""
    return tracks([(b, box(b), i % cols, i // cols) for i, b in enumerate(blocks)], left, top)


def flow(blocks, net, box, left: float, top: float) -> tuple[float, float]:
    """Place a sequence as it runs: each step right of those that start it, branches that run beside each other below each other,
    and the blocks that gather the failures (SKILL_FailMerge) in a row below, each under the last step it gathers from. After
    ``STEPS`` steps the sequence goes on below, as a text does."""
    gathers = {b.get("Name") for b in blocks if (b.get("Type") or "").rpartition("::")[2] == GATHER}
    steps = [b.get("Name") for b in blocks if b.get("Name") not in gathers]
    out: dict[str, list[str]] = {n: [] for n in steps}
    failing: dict[str, list[str]] = {}
    for conn in net.iterfind("EventConnections/Connection"):
        (src, _, pin), (dst, _, to) = conn.get("Source").rpartition("."), conn.get("Destination").rpartition(".")
        if dst in gathers and src in out:
            failing.setdefault(dst, []).append(src)
        elif src in out and dst in out and src != dst and pin != "INITO" and to not in COMMANDS and dst not in out[src]:
            out[src].append(dst)
    depth: dict[str, int] = {}

    def reach(name, at, path):                          # the longest way there; a way back (a step done again) is not followed
        if name in path or depth.get(name, -1) >= at:
            return
        depth[name] = at
        for then in out[name]:
            reach(then, at + 1, path | {name})
    begun = {d for ends in out.values() for d in ends}
    for name in steps:
        if name not in begun:
            reach(name, 0, frozenset())
    for name in steps:                                  # in a ring of its own: after the others
        if name not in depth:
            reach(name, max(depth.values(), default=-1) + 1, frozenset())
    lane, taken = {}, set()
    for name in sorted(steps, key=lambda n: (depth[n], steps.index(n))):
        sources = [s for s in steps if name in out[s] and s in lane]
        row = min((lane[s] for s in sources), default=0)
        while (depth[name], row) in taken:
            row += 1
        lane[name] = row
        taken.add((depth[name], row))
    lanes = max(lane.values(), default=0) + 1
    by_name, cells, under = {b.get("Name"): b for b in blocks}, [], set()
    band = lanes + len(gathers) + 1                     # rows a band may take: its lanes, and the gathering blocks below them
    for name in steps:
        cells.append((by_name[name], box(by_name[name]), depth[name] % STEPS, depth[name] // STEPS * band + lane[name]))
    for name in (b.get("Name") for b in blocks if b.get("Name") in gathers):
        at = max((depth[s] for s in failing.get(name, [])), default=0)
        row = at // STEPS * band + lanes
        while (at % STEPS, row) in under:
            row += 1
        under.add((at % STEPS, row))
        cells.append((by_name[name], box(by_name[name]), at % STEPS, row))
    return tracks(cells, left, top)


def rows_of(sizes: list[tuple[float, float]], most: float) -> list[list[int]]:
    """Groups in their order, in rows of at most ``most`` wide."""
    rows, x = [], 0.0
    for i, (w, _) in enumerate(sizes):
        if rows and x + GROUP_GAP + w <= most:
            rows[-1].append(i)
            x += GROUP_GAP + w
        else:
            rows.append([i])
            x = w
    return rows


def packed(sizes: list[tuple[float, float]]) -> list[list[int]]:
    """The rows that leave the least empty, of those at most ``ROW_WIDTHS`` wide."""
    def cost(rows):
        width = max(sum(sizes[i][0] for i in row) + GROUP_GAP * (len(row) - 1) for row in rows)
        height = sum(max(sizes[i][1] for i in row) for row in rows) + GROUP_GAP * (len(rows) - 1)
        return max(width, 1.6 * height) * height        # a screen is wider than it is high
    return min((rows_of(sizes, most) for most in ROW_WIDTHS), key=cost)


def relayout(net, size, x0: float = 1000, y0: float = 1000, in_a_row: tuple[str, ...] = ()):
    """Lay out a network: each group's blocks in a table inside it, the groups in rows whose edges line up (the groups of a row as
    high as its highest, the last one as wide as the rest of the row), blocks in no group below them; the steps of a sequence (a
    subapplication without groups) as they run (``flow``). ``in_a_row``: groups whose blocks stand in one row, however many."""
    blocks = [el for el in net if el.tag in ("FB", "SubApp")]
    if not blocks:
        return
    box = measure(net, size)
    groups = [g for g in net if g.tag == "Group"]
    sizes = []
    for g in groups:
        members = [b for b in blocks if group_of(b) == g.get("Name")]
        w, h = grid(members, box, PAD, TOP, len(members) if g.get("Name") in in_a_row else columns(len(members))) if members else (1000, 0)
        g.set("width", num(w + 2 * PAD))
        sizes.append((w + 2 * PAD, header(g) + TOP + h + PAD))
    y = y0
    rows = packed(sizes) if groups else []
    widest = max((sum(sizes[i][0] for i in row) + GROUP_GAP * (len(row) - 1) for row in rows), default=0)
    for row in rows:
        x, high = x0, max(sizes[i][1] for i in row)
        for i in row:
            g, w = groups[i], sizes[i][0] if i != row[-1] else x0 + widest - x
            for attr, value in (("x", x), ("y", y), ("width", w), ("height", high)):
                g.set(attr, num(value))
            x += w + GROUP_GAP
        y += high + GROUP_GAP
    loose = [b for b in blocks if group_of(b) not in {g.get("Name") for g in groups}]
    if loose and not groups and net.tag == "SubAppNetwork":
        flow(loose, net, box, x0, y0)
    elif loose:
        grid(loose, box, x0, y, columns(len(loose)))


def make_room(root, size):
    """Spread a layout arranged in the IDE where it is too tight, keeping its arrangement: a block
    that overlaps one left of it (with their labels) moves right; a group grows to hold its blocks
    below its comment; a group or block that then overlaps another moves right, or down if it was
    below it. Nothing moves that has room."""
    for net in networks(root):
        box = measure(net, size)
        blocks = [el for el in net if el.tag in ("FB", "SubApp")]
        groups = {g.get("Name"): g for g in net if g.tag == "Group"}
        items = [[g, None] for g in groups.values()] + [[b, box(b)] for b in blocks if group_of(b) not in groups]
        before = {id(it[0]): extent(it) for it in items}         # where things were relative to each other
        for name, g in groups.items():
            members = [b for b in blocks if group_of(b) == name]
            if not members:
                continue
            spread([[b, box(b)] for b in members])
            left = min(float(b.get("x")) - box(b)[0] for b in members)
            for b in members if left < PAD else ():
                b.set("x", num(float(b.get("x")) + PAD - left))       # labels left of the group's edge
            right = max(float(b.get("x")) + box(b)[1] + box(b)[3] for b in members) + PAD
            bottom = max(float(b.get("y")) + box(b)[2] for b in members) + PAD
            if right > float(g.get("width")):
                g.set("width", num(right))
            if header(g) + bottom > float(g.get("height")):
                g.set("height", num(header(g) + bottom))
        settle(items, before)


def extent(item) -> tuple[float, float, float, float]:
    """(left, top, right, bottom) of a group, or of a block with its labels: ``[element, box]``."""
    el, b = item
    x, y = float(el.get("x")), float(el.get("y"))
    if b is None:
        return x, y, x + float(el.get("width")), y + float(el.get("height"))
    return x - b[0], y, x + b[1] + b[3], y + b[2]


def spread(items):
    """Blocks of one group (or of a network's level): each one, from the left, moves right of any
    block left of it whose box with labels it overlaps."""
    items = sorted(items, key=lambda it: extent(it)[0])
    for i, it in enumerate(items):
        for other in items[:i]:
            a, b = extent(other), extent(it)
            if a[1] < b[3] and b[1] < a[3] and b[0] < a[2] + GAP:
                it[0].set("x", num(float(it[0].get("x")) + a[2] + GAP - b[0]))


def settle(items, before):
    """Groups and loose blocks of a network level: one that overlaps another moves down if it was
    below it ``before`` (their extents), else right, until none overlap."""
    for _ in range(100):
        moved = False
        for i, one in enumerate(items):
            for two in items[i + 1:]:
                a, b = extent(one), extent(two)
                if not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                oa, ob = before[id(one[0])], before[id(two[0])]
                if ob[1] >= oa[3] or (oa[1] < ob[3] and ob[0] >= oa[0]):
                    second, (fa, sb), below = two, (a, b), ob[1] >= oa[3]
                else:
                    second, (fa, sb), below = one, (b, a), oa[1] >= ob[3]
                el = second[0]
                if below:
                    el.set("y", num(float(el.get("y")) + fa[3] + GROUP_GAP - sb[1]))
                else:
                    el.set("x", num(float(el.get("x")) + fa[2] + GROUP_GAP - sb[0]))
                moved = True
        if not moved:
            return


def networks(root):
    """Every block network: of a system, the applications' and those of the subapplications in them;
    of a composite type, its network."""
    return [n for n in root.iter() if n.tag in ("SubAppNetwork", "FBNetwork")]


def place_new(root, kept: set[int], size):
    """After a layout arranged in the IDE was kept: blocks it did not have yet go below the other
    blocks of their group (which grows to hold them), new groups below the other groups, a new block
    in no group to the right of the others; then room is made where the layout is too tight."""
    for net in networks(root):
        elements = [el for el in net if el.tag in ("FB", "SubApp", "Group")]
        if not any(id(el) in kept for el in elements):
            continue                                       # a network new as a whole keeps its fresh layout
        groups = {g.get("Name"): g for g in net if g.tag == "Group"}
        bottom = max((float(g.get("y")) + float(g.get("height")) for g in groups.values() if id(g) in kept), default=1000)
        for g in groups.values():
            if id(g) not in kept:
                g.set("x", "1000")
                g.set("y", num(bottom + GROUP_GAP))
                bottom += GROUP_GAP + float(g.get("height"))
        blocks = [el for el in net if el.tag in ("FB", "SubApp")]
        box = measure(net, size)
        for b in blocks:
            if id(b) in kept or group_of(b) in groups:
                continue
            others = [o for o in blocks if id(o) in kept and group_of(o) not in groups]
            room, _, _, _ = box(b)
            right = max((float(o.get("x")) + box(o)[1] + box(o)[3] for o in others), default=1000)
            b.set("x", num(right + GAP + room))
            b.set("y", num(min((float(o.get("y")) for o in others), default=1000)))
            kept.add(id(b))
        for b in blocks:
            if id(b) in kept or group_of(b) not in groups or id(groups[group_of(b)]) not in kept:
                continue
            g = groups[group_of(b)]
            others = [o for o in blocks if group_of(o) == g.get("Name") and id(o) in kept]
            room, _, h, _ = box(b)
            top = max((float(o.get("y")) + box(o)[2] for o in others), default=TOP - GAP) + GAP
            b.set("x", num(PAD + room))
            b.set("y", num(top))
            kept.add(id(b))
            g.set("height", num(max(float(g.get("height")), header(g) + top + h + PAD)))
    make_room(root, size)
