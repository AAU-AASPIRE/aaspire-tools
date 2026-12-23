"""An element's identity as the state store and the DMP name it: `<submodel id>#<idShortPath>`, the idShortPath of the AAS
API (IDTA-01002 `IdShortPath`, `PathItem`): idShorts joined by `.`, a list item as `[n]`."""
import re

import pytest

from modplan.execution import element_identity, id_short_path, path_parts, split_identity

# The PathItem pattern of IDTA-01002 (aas-specs-api, Part2-API-Schemas/openapi.yaml), with idShorts of one letter allowed.
PATH_ITEM = re.compile(r"^(([A-Za-z][A-Za-z0-9_]*)|(\[[0-9]+\]))((\.[A-Za-z][A-Za-z0-9_]*)|(\[[0-9]+\]))*$")


@pytest.mark.parametrize("parts, path", [
    (["Measurements", "Coordinates", "TransferPoint"], "Measurements.Coordinates.TransferPoint"),
    (["Steps", "0", "Value"], "Steps[0].Value"),
    (["Matrix", "1", "2"], "Matrix[1][2]"),
    (["Nameplate"], "Nameplate"),
])
def test_paths_follow_the_aas_api_and_read_back(parts, path):
    assert id_short_path(parts) == path and PATH_ITEM.match(path)
    assert path_parts(path) == parts
    assert split_identity(element_identity("urn:sm", parts)) == ("urn:sm", parts)


def test_a_submodel_alone_is_its_id():
    assert element_identity("urn:sm", []) == "urn:sm" and split_identity("urn:sm") == ("urn:sm", [])


@pytest.mark.parametrize("bad", ["a/b", ".a", "a..b", "a[x]"])
def test_what_is_no_id_short_path_is_refused(bad):
    with pytest.raises(ValueError):
        path_parts(bad)
