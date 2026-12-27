"""Where a unit comes onto the line (plan D89), read from aas-model's line: from what its resource is loaded with, not from a nest."""
from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from aas_model.id_injector import inject_ids
from aas_model.resource_instances import RESOURCE_FACTORIES
from modorder.planning import merged
from modplan.execution import FixedSubject, Literal, read, starts, takes_in
from modreg import model

AAS, LAB = "https://smartproductionlab.aau.dk/aas/", "https://smartproductionlab.aau.dk/semantics/"


def environment(made):
    inject_ids(made)
    return model.environment(made)


@pytest.fixture(scope="module")
def reading():
    return read(merged([environment(make()) for make in RESOURCE_FACTORIES.values()]))


def test_the_vial_the_loading_module_takes_is_the_unit_and_starts_in_the_nest_mounted_there(reading):
    assert [(c.aas, c.path.rsplit("/", 1)[-1]) for c in reading.capabilities if takes_in(c) is not None] == [(f"{AAS}LoadingModule", "Loading")]
    assert starts(reading) == [f"{AAS}InputNest"]                       # not the delivery nest, nor the bin
    assert starts(reading, [f"{AAS}LoadingModule"]) == [f"{AAS}InputNest"] and starts(reading, [f"{AAS}UnloadingModule"]) == []


def test_of_two_loading_modules_each_takes_from_its_own_nest():
    envs = [environment(make()) for make in RESOURCE_FACTORIES.values()]
    import json
    twin = lambda name: json.loads(json.dumps(next(e for e in envs if e["assetAdministrationShells"][0]["idShort"] == name))      # noqa: E731
                                   .replace(f"{AAS}LoadingModule", f"{AAS}LoadingModule2").replace(f"{AAS}InputNest", f"{AAS}InputNest2"))
    found = read(merged([*copy.deepcopy(envs), twin("LoadingModule"), twin("InputNest")]))
    assert starts(found) == [f"{AAS}InputNest", f"{AAS}InputNest2"]
    assert starts(found, [f"{AAS}LoadingModule2"]) == [f"{AAS}InputNest2"]


def test_a_person_or_a_conveyor_that_hands_units_in_is_where_they_start(reading):
    """What it is loaded with stands in itself: no nest, and nothing else to say."""
    loading = next(c for c in reading.capabilities if takes_in(c) is not None)
    of = takes_in(loading)
    itself = replace(loading, subjects=tuple(FixedSubject(s.name, loading.aas) if i == of else s for i, s in enumerate(loading.subjects)))
    assert starts(replace(reading, capabilities=(itself,))) == [loading.aas]


def test_a_nest_that_is_not_there_for_supply_or_not_mounted_is_no_start(reading):
    def without(prop, value=None):
        return replace(reading, knowledge=tuple(
            replace(k, initial=Literal("iri", value) if value else None) if (k.aas, k.property) == (f"{AAS}InputNest", LAB + prop) else k
            for k in reading.knowledge))
    assert starts(without("NestPurpose", f"{LAB}Delivery")) == [] and starts(without("MountedAt")) == []
