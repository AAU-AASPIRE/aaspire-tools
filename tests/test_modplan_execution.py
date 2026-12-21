"""modplan's reader of the execution model (``modplan.execution``) against the shared fixtures in aas-model
(``tests/fixtures/execution/``, section 15 of its ``docs/execution-model.md``), the formula functions of the validator (``modplan.grammar``), and aas-model's
example AASs. Needs aas-model beside this repository (or $AAS_MODEL), the lab vocabulary (ontologies beside it, or
$LAB_VOCABULARY) and rdflib."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from modplan.execution import Vocabulary, aliases, arguments, degree, parse, piecewise, read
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
    reading = _reading("d26-call-realized-by")
    (dosing,) = reading.capabilities
    (sent,) = dosing.call.inputs                                            # D40: Volume := 1.0, to a skill that is not there
    assert (sent.variable, sent.operand.value, dosing.realized_by) == ("Volume", 1.0, ())
    specialization = _reading("c04-specialization-superset").capability("CapabilityDescription/AuxiliaryCapabilities/NeedlePositioning")
    (general,) = specialization.generalized_by
    assert general.target == ("https://smartproductionlab.aau.dk/aas/fixtures/c04-specialization-superset/component/"
                              "submodels/CapabilityDescription#AuxiliaryCapabilities.Positioning.Capability")
    assert specialization.pre[0].path.endswith("ConditionSet/Pre/Term_00")
    mappings = {k.property.rsplit("/", 1)[-1]: k.mappings for k in _reading("c02-knowledge").knowledge}
    assert mappings == {"Location": 0, "ContentVolume": 0, "AbsoluteX": 1}


def test_the_reader_does_not_raise_on_what_is_not_an_environment():
    for broken in ({}, {"submodels": [{"id": "x"}]}, {"submodels": [{"id": "x", "submodelElements": [{"modelType": "SubmodelElementCollection"}]}]}):
        assert read(broken, Vocabulary()).to_canonical()["capabilities"] == {}


# ── the formula parser ───────────────────────────────────────────────────────

def _ast(text: str) -> dict:
    return named(text).to_canonical()


def n(x: float) -> dict:
    return {"number": x}


def named(text: str):
    """The tree of an authoring text, whose formulas name their arguments (an AAS's refer to them by index)."""
    return parse(text, named=True)


def test_the_indexes_of_a_formula_are_listed_in_order_each_once():
    assert arguments(parse("$1 + $0 * $1 - max($2, 3)")) == (1, 0, 2)
    assert degree(parse("$0 * $1"), {0}) == 1 and degree(parse("$0 * $1"), {0, 1}) == 2


def test_pi_is_not_an_alias_but_a_name_that_begins_with_it_is():
    assert _ast("2 * pi") == {"*": [n(2), {"pi": True}]}
    assert _ast("pi2") == {"alias": "pi2"}
    assert aliases(named("pi * r * r + r")) == ("r",)


def test_min_and_max_are_not_aliases_but_a_name_that_begins_with_them_is():
    assert _ast("minimum + max2") == {"+": [{"alias": "minimum"}, {"alias": "max2"}]}
    assert aliases(named("max(a, min(b, a)) + c")) == ("a", "b", "c")


def test_a_min_or_max_is_as_linear_as_its_arguments_and_piecewise_over_a_state_that_changes():
    varying = {"V"}
    assert degree(named("max(2, V / 3)"), varying) == 1
    assert degree(named("max(2, V * V)"), varying) == 2
    assert degree(named("max(2, K / V)"), varying) == 2
    assert degree(named("min(K, 4) * 2"), varying) == 0
    assert piecewise(named("max(2, V / 3) + 1"), varying) is True
    assert piecewise(named("1 - min(V, 3)"), varying) is True
    assert piecewise(named("max(2, K / 3) + V"), varying) is False
    assert piecewise(named("V + 1"), varying) is False


def test_the_degree_is_in_the_aliases_that_vary():
    varying = {"V", "W"}
    assert degree(named("2 * V + K"), varying) == 1
    assert degree(named("K * L / 4"), varying) == 0
    assert degree(named("V * W"), varying) == 2
    assert degree(named("K / V"), varying) == 2
    assert degree(named("V / K"), varying) == 1
    assert degree(named("-(V + 1) * K"), varying) == 1
    assert degree(named("pi * 3"), varying) == 0


def test_the_aliases_are_listed_in_order_each_once():
    assert aliases(named("b + a * b - c")) == ("b", "a", "c")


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


def test_releasing_has_no_implied_occupancy_as_it_ends_it():
    """Every capability of an occupiable resource but Occupying and Releasing has the Invariant that its caller occupies
    it (D45, D50): Releasing ends the occupancy while it runs, so the Invariant would fail it; its Pre has the caller hold
    the resource."""
    from aas_model.resource_instances.stations.loading_station import loading_station
    from modorder.planning import merged
    from modplan.execution.read import IMPLIED
    from modreg import model
    from aas_model.id_injector import inject_ids
    station = loading_station()
    inject_ids(station)
    reading = read(merged([model.environment(station)]))
    implied = {c.path.rsplit("/", 1)[-1]: any(IMPLIED in t.path for t in c.invariant)
               for c in reading.capabilities if c.aas.endswith("/LoadingModule")}
    assert implied["Releasing"] is False and implied["Occupying"] is False
    assert any(implied.values())                         # the station's other capabilities have it


def test_the_packml_commands_have_no_implied_occupancy():
    """A shuttle's Clear, Reset, Start and mode changes are commands to the module itself, as Occupy and Release are (D64):
    a stopped shuttle cannot be claimed first, and a free device takes them from anyone."""
    from aas_model.resource_instances.transport.planar_shuttle import planar_shuttle_1
    from modorder.planning import merged
    from modplan.execution.read import IMPLIED
    from modreg import model
    from aas_model.id_injector import inject_ids
    shuttle = planar_shuttle_1()
    inject_ids(shuttle)
    reading = read(merged([model.environment(shuttle)]))
    implied = {c.path.rsplit("/", 1)[-1]: any(IMPLIED in t.path for t in c.invariant)
               for c in reading.capabilities if c.aas.endswith("/PlanarShuttle1")}
    assert not any(implied[n] for n in ("Clearing", "Resetting", "Starting", "ToMaintenance", "ToProduction"))
    assert implied["MoveToPosition"] is True
