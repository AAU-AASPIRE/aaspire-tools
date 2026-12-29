"""The lab as it is published, read only: what a simulated line is described with."""
from __future__ import annotations

import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from modreg.service import AasServer, b64
from modsync.aasjson import HARDWARE

from .describe import AAS, KIND, LINE, child

VOCABULARY = "https://smartproductionlab.aau.dk/state/vocabulary"
NOT_NEEDED = ("AssetInterfacesDescription", "Nameplate")       # large, and the controller reads neither


def read(basyx: str, store: str, product: str | None = None) -> dict:
    """{"shells", "submodels": {id: submodel}, "vocabulary": N-Triples, "routing", "order"}: the line's AASs with the newest
    order whose process has every step, or, with ``product`` (its AAS id), the newest order of that product with a process; the state
    store's vocabulary and the table's routing. RuntimeError: why not."""
    server = AasServer(basyx, timeout=30)
    shells = {s["id"]: s for s in server.listing("shells")}
    orders = sorted((int(m[1]) for s in shells.values() if (m := re.fullmatch(r"Order(\d+)", s.get("idShort", "")))), reverse=True)
    of = lambda shell: [r["keys"][-1]["value"] for r in shell.get("submodels", [])]        # noqa: E731
    get = lambda id_: server.get(f"submodels/{b64(id_)}")                                  # noqa: E731
    for number in orders:
        order = f"Order{number:04d}"
        information = next((get(id_) for id_ in of(shells.get(f"{AAS}{order}", {})) if id_.endswith("/OrderInformation")), None)
        if product and named(information, "ProductType") != product:
            continue
        process = named(information, "Process") or f"{AAS}{order}Process"
        structures = f"{process}/submodels/ProcessStructures"
        if f"{AAS}{order}" in shells and process in shells and structures in of(shells[process]) \
                and (steps(get(structures)) if product else whole(get(structures))):
            break
    else:
        if product:
            raise RuntimeError(f"no order of {product.rsplit('/', 1)[-1]} has a process yet: place one under New order (it need not run), or "
                               "choose the quick model")
        raise RuntimeError("no order on the AAS server has a process with every step")
    mine = [s for s in shells.values() if (not re.fullmatch(r"Order\d+(Process)?|.+Process_[0-9a-f]{12}(_\d+)?", s.get("idShort", ""))
            or s["idShort"] == order or s["id"] == process)
            and not ((s.get("assetInformation") or {}).get("assetType") or "").startswith(HARDWARE)]    # (no part without skills)
    wanted = [id_ for s in mine for id_ in of(s) if id_.rsplit("/", 1)[-1] not in NOT_NEEDED]
    with ThreadPoolExecutor(8) as pool:
        submodels = {id_: found for id_, found in zip(wanted, pool.map(get, wanted)) if found}
    routing = server.get(f"submodels/{b64(f'{AAS}{LINE}/submodels/Parameters')}/submodel-elements/PlanarRouting/$value")
    return {"shells": mine, "submodels": submodels, "vocabulary": vocabulary(store), "routing": routing or {}, "order": order, "process": process}


def named(information: dict | None, what: str) -> str | None:
    """The AAS an order names in its OrderInformation: its ``ProductType``, or its ``Process`` (its own, or one it shares with others,
    D95)."""
    lines = next((e.get("value") for e in (information or {}).get("submodelElements") or [] if e.get("idShort") == "OrderLines"), None)
    found = next((e.get("value") for e in (lines or [{}])[0].get("value") or [] if e.get("idShort") == what), None)
    return found["keys"][-1]["value"] if found else None


def steps(structures: dict | None) -> set[str]:
    try:
        return {p["idShort"] for p in child(structures or {}, "Main", "Processes")["value"]}
    except (StopIteration, KeyError, TypeError):     # (no such graph, or an empty one)
        return set()


def whole(structures: dict | None) -> bool:
    return {capability for _, capability in KIND.values()} <= steps(structures)


def vocabulary(store: str) -> str:
    request = urllib.request.Request(f"{store.rstrip('/')}/query", headers={
        "Content-Type": "application/sparql-query", "Accept": "application/n-triples"},
        data=f"CONSTRUCT {{ ?s ?p ?o }} WHERE {{ GRAPH <{VOCABULARY}> {{ ?s ?p ?o }} }}".encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            found = response.read().decode()
    except OSError as e:
        raise RuntimeError(f"the state store {store}: {e}") from e
    if not found.strip():
        raise RuntimeError(f"the state store {store} has no vocabulary: it is loaded when the stack starts")
    return found
