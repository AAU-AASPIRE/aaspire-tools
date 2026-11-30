"""modplan's reader of the execution model (``modplan.execution``) against the shared fixtures in aas-model
(``tests/fixtures/execution/``, section 15 of its ``docs/execution-model.md``), what the validator asks of an Expression's tree, and
aas-model's example AASs. Needs aas-model beside this repository (or $AAS_MODEL), the lab vocabulary (ontologies beside it, or
$LAB_VOCABULARY) and rdflib."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from modplan.execution import Apply, Literal, Pi, State, SubjectRef, Vocabulary, degree, piecewise, read
from modplan.execution.model import SEVERITIES
from modplan.execution.vocabulary import DEFAULT_FILE

AAS_MODEL = Path(os.environ.get("AAS_MODEL") or Path(__file__).resolve().parents[2] / "aas-model")
FIXTURES = AAS_MODEL / "tests" / "fixtures" / "execution"
EXAMPLES = AAS_MODEL / "examples" / "aas"
if not FIXTURES.is_dir():
    pytest.skip(f"no shared execution fixtures at {FIXTURES} (clone aas-model beside aaspire-tools)", allow_module_level=True)
NAMES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir() and p.name != "__pycache__")
VALID = [n for n in NAMES if n[0] in "abc"]
INVALID = [n for n in NAMES if n[0] == "d"]


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _vocabulary(name: str = "") -> Vocabulary:
    """The lab vocabulary and, where the fixture has one, its own terms."""
    pytest.importorskip("rdflib")
    lab = Path(DEFAULT_FILE)
    if not lab.is_file():
        pytest.skip(f"no lab vocabulary at {lab} (clone AAU-AASPIRE/ontologies beside aaspire-tools)")
    own = FIXTURES / name / "vocabulary.ttl"
    return Vocabulary.from_turtle(lab, *([own] if own.is_file() else []))


def _reading(name: str):
    return read(_json(FIXTURES / name / "aas.json"), _vocabulary(name))


# ── the fixtures ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", VALID)
def test_a_valid_fixture_reads_as_its_expected_json_says(name):
    assert _reading(name).to_canonical() == _json(FIXTURES / name / "expected.json")


@pytest.mark.parametrize("name", [n for n in INVALID if _json(FIXTURES / n / "expected.json")["findings"][0]["code"] in SEVERITIES])
def test_an_invalid_fixture_of_the_readers_codes_reads_with_exactly_its_finding(name):
    assert _reading(name).to_canonical()["findings"] == _json(FIXTURES / name / "expected.json")["findings"]


@pytest.mark.parametrize("name", [n for n in INVALID if _json(FIXTURES / n / "expected.json")["findings"][0]["code"] not in SEVERITIES])
def test_an_invalid_fixture_of_the_validators_codes_reads_without_a_finding_of_the_readers(name):
    reading = _reading(name)
    assert [f.code for f in reading.findings if f.code in SEVERITIES] == []


def test_a_reading_has_what_the_validator_needs_beside_the_canonical_form():
    reading = _reading("d26-translation-realized-by")
    (dosing,) = reading.capabilities
    assert dosing.translation is not None and "call" in dosing.translation.call and dosing.realized_by == ()
    specialization = _reading("c04-specialization-superset").capability("CapabilityDescription/AuxiliaryCapabilities/NeedlePositioning")
    (general,) = specialization.generalized_by
    assert general.target == ("https://smartproductionlab.aau.dk/aas/fixtures/c04-specialization-superset/component/"
                              "submodels/CapabilityDescription#AuxiliaryCapabilities/Positioning/Capability")
    assert specialization.pre[0].path.endswith("ConditionSet/Pre/Term_00")
    mappings = {k.property.rsplit("/", 1)[-1]: k.mappings for k in _reading("c02-knowledge").knowledge}
    assert mappings == {"Location": 0, "ContentVolume": 0, "AbsoluteX": 1}


def test_the_reader_does_not_raise_on_what_is_not_an_environment():
    for broken in ({}, {"submodels": [{"id": "x"}]}, {"submodels": [{"id": "x", "submodelElements": [{"modelType": "SubmodelElementCollection"}]}]}):
        assert read(broken, Vocabulary()).to_canonical()["capabilities"] == {}


# ── what the validator asks of an Expression's tree ─────────────────────────

def _tree(ast: dict):
    """The tree of the reading for the canonical AST ``ast``, whose leaves are numbers, ``{"pi": True}`` and ``{"state": name}``."""
    key, value = next(iter(ast.items()))
    if key == "number":
        return Literal("number", value, "xs:double")
    if key == "pi":
        return Pi()
    if key == "state":
        return State(SubjectRef(0), value)
    return Apply(key, tuple(_tree(a) for a in ([value] if key == "neg" else value)))


def _varying(*names):
    return lambda leaf: isinstance(leaf, State) and leaf.property in names


def _state(name: str) -> dict:
    return {"state": name}


def test_a_min_or_max_is_as_linear_as_its_arguments_and_piecewise_over_a_state_that_changes():
    v, k = _state("V"), _state("K")
    varying = _varying("V")
    assert degree(_tree({"max": [n(2), {"/": [v, n(3)]}]}), varying) == 1
    assert degree(_tree({"max": [n(2), {"*": [v, v]}]}), varying) == 2
    assert degree(_tree({"max": [n(2), {"/": [k, v]}]}), varying) == 2
    assert degree(_tree({"*": [{"min": [k, n(4)]}, n(2)]}), varying) == 0
    assert piecewise(_tree({"+": [{"max": [n(2), {"/": [v, n(3)]}]}, n(1)]}), varying) is True
    assert piecewise(_tree({"-": [n(1), {"min": [v, n(3)]}]}), varying) is True
    assert piecewise(_tree({"+": [{"max": [n(2), {"/": [k, n(3)]}]}, v]}), varying) is False
    assert piecewise(_tree({"+": [v, n(1)]}), varying) is False


def test_the_degree_is_in_the_leaves_that_vary():
    v, w, k, l = _state("V"), _state("W"), _state("K"), _state("L")
    varying = _varying("V", "W")
    assert degree(_tree({"+": [{"*": [n(2), v]}, k]}), varying) == 1
    assert degree(_tree({"/": [{"*": [k, l, n(4)]}, n(4)]}), varying) == 0
    assert degree(_tree({"*": [v, w]}), varying) == 2
    assert degree(_tree({"*": [v, n(2), w]}), varying) == 2                   # a times of several adds up
    assert degree(_tree({"/": [k, v]}), varying) == 2
    assert degree(_tree({"/": [v, k]}), varying) == 1
    assert degree(_tree({"*": [{"neg": {"+": [v, n(1)]}}, k]}), varying) == 1
    assert degree(_tree({"*": [{"pi": True}, n(3)]}), varying) == 0


def n(x: float) -> dict:
    return {"number": x}


# ── the examples ─────────────────────────────────────────────────────────────

def test_the_example_aases_read_without_findings():
    pytest.importorskip("rdflib")
    environments = {path.name: _json(path) for path in sorted(EXAMPLES.glob("*.json"))}
    merged = {key: [item for env in environments.values() for item in env.get(key, [])]
              for key in ("assetAdministrationShells", "submodels")}
    reading = read(merged, Vocabulary.default())
    assert reading.capabilities and reading.goals and reading.knowledge
    assert [f.to_canonical() for f in reading.findings] == []
    for name, environment in environments.items():
        read(environment)
