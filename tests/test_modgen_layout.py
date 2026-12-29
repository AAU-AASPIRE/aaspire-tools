"""How the generated networks read in the 4diac IDE (``modgen.layout``): a sequence as it runs, columns and rows that line up,
state machines whose conditions can all be read; and a project laid out anew on request."""
from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from modgen import generate, load, read_spec, spec_file, system_file
from modgen.ecc import TEXT
from modgen.fbxml import laid_out_anew
from modgen.layout import CHAR, GATHER, group_of
from modgen.spec import ModuleSpec

FILLING = spec_file("filling")
BRANCHED = {"parameters": {"Volume": {"unit": "mL", "minimum": 0.5, "maximum": 10.0, "default": 1.0}},
            "execute": ["Tare", {"MoveAxis": {"Position": 58.0}, "as": "Deep"},
                        {"parallel": [[{"Dispensing": {"Volume": "Volume", "FlowRate": 0.7}}],
                                      [{"MoveAxis": {"Position": 40.0}, "as": "Rise"}, {"MoveAxis": {"Position": 30.0}, "as": "RiseOn"}]],
                         "as": "Rising"},
                        "Weigh", "Home"],
            "stop": ["Home"], "results": {"Weight": "Weigh.Weight"}}


@pytest.fixture(scope="module")
def branched(tmp_path_factory):
    """The filling module with a skill that fills and moves at once; (its .sys, where it was generated, its spec)."""
    data = read_spec(FILLING)
    data["composites"]["BottomUp"] = BRANCHED
    spec = ModuleSpec.model_validate(data)
    root = tmp_path_factory.mktemp("layout") / spec.project
    generate(spec, root, root.parent / "manifest.json")
    return ET.parse(root / f"{spec.project}.sys").getroot(), root, spec


def places(root, *path):
    """Where the blocks of a subapplication are."""
    net = next(iter(root.iter("Application"))).find("SubAppNetwork")
    for name in path:
        net = next(s for s in net.findall("SubApp") if s.get("Name") == name).find("SubAppNetwork")
    return net, {b.get("Name"): (float(b.get("x")), float(b.get("y"))) for b in net if b.tag in ("FB", "SubApp")}


def test_a_sequence_reads_from_left_to_right_with_its_failures_below():
    net, at = places(ET.parse(system_file(load(FILLING).project)).getroot(), "Filling", "Execute")
    steps = [n for n in at if not n.startswith("Fail")]
    begins = {c.get("Destination").split(".")[0]: c.get("Source").split(".")[0] for c in net.iterfind("EventConnections/Connection")
              if c.get("Destination").endswith(".START") and "." in c.get("Source")}
    assert len(begins) == len(steps) - 1
    assert all(at[after][0] < at[step][0] and at[after][1] == at[step][1] for step, after in begins.items())
    lowest = max(at[s][1] for s in steps)
    assert all(at[n][1] > lowest for n in at if n not in steps)
    # Each gathering block under the last step it gathers from.
    gathered = {b.get("Name") for b in net.findall("FB") if b.get("Type").endswith(GATHER)}
    for name in gathered:
        sources = [c.get("Source").split(".")[0] for c in net.iterfind("EventConnections/Connection") if c.get("Destination").startswith(f"{name}.")]
        assert at[name][0] == max(at[s][0] for s in sources if s in steps)


def test_branches_that_run_at_once_are_below_each_other(branched):
    _, at = places(branched[0], "BottomUp", "Execute")
    assert at["Dispensing"][0] == at["Rise"][0] and at["Dispensing"][1] < at["Rise"][1] == at["RiseOn"][1]
    assert at["Deep"][0] < at["Rise"][0] < at["RiseOn"][0] < at["Rising"][0] < at["Weigh"][0]
    assert at["Home"][1] > at["Tare"][1] and at["Home"][0] == at["Tare"][0]            # the seventh goes on below


def test_groups_of_a_row_line_up_and_their_blocks_stand_in_columns(branched):
    net, at = places(branched[0])
    groups = net.findall("Group")
    box = {g.get("Name"): [int(float(g.get(k))) for k in ("x", "y", "width", "height")] for g in groups}
    rows = {}
    for x, y, w, h in box.values():
        rows.setdefault(y, []).append((x, w, h))
    assert len({min(x for x, _, _ in row) for row in rows.values()}) == 1            # one left edge
    assert len({max(x + w for x, w, _ in row) for row in rows.values()}) == 1        # one right edge
    assert all(len({h for *_, h in row}) == 1 for row in rows.values())
    primitives = [at[b.get("Name")] for b in net if group_of(b) == "SkillPrimitives"]
    columns = {x for x, _ in primitives}
    assert len(primitives) == 5 and len(columns) == 3                                 # 3 and 2, not each where its labels end


def test_no_condition_of_a_state_machine_covers_another(branched):
    """By the size the IDE writes them at."""
    seen = 0
    for path in (branched[1] / "Type Library").rglob("*.fbt"):
        ecc = ET.parse(path).getroot().find("BasicFB/ECC")
        if ecc is None or "Std" in path.parts:
            continue
        seen += 1
        boxes = [(float(t.get("x")), float(t.get("y")), len(t.get("Condition")) * CHAR / 2, t.get("Condition")) for t in ecc.findall("ECTransition")]
        covered = [(a[3], b[3]) for i, a in enumerate(boxes) for b in boxes[i + 1:]
                   if abs(a[0] - b[0]) < a[2] + b[2] and abs(a[1] - b[1]) < TEXT]
        assert (path.stem, covered) == (path.stem, [])
    assert seen > 20


def test_a_project_is_laid_out_anew_only_on_request(branched, tmp_path):
    spec = load(spec_file("filler"))
    project = tmp_path / spec.project
    generate(spec, project, tmp_path / "manifest.json")
    system, block = project / f"{spec.project}.sys", project / "Type Library" / "Module" / "MOD_Occupation.fbt"
    fresh = [p.read_bytes() for p in (system, block)]
    for path in (system, block):
        doc = ET.parse(path)
        next(b for b in doc.getroot().iter("FB") if b.get("Name") in ("Module", "Logic")).set("x", "9876")
        doc.write(path, encoding="utf-8", xml_declaration=True)
    generate(spec, project, tmp_path / "manifest.json")
    assert all(b'x="9876"' in p.read_bytes() for p in (system, block))
    with laid_out_anew():
        generate(spec, project, tmp_path / "manifest.json")
    assert [p.read_bytes() for p in (system, block)] == fresh
