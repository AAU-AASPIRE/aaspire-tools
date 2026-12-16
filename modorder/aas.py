"""The Order AAS the manager writes (plan D56 (1), 4.16 gap 1).

What exists in aas-model is used as it is: the Batch AAS with its BatchInformation (the product type, the quantity,
the source and the destinations; D51 (1)), without a Goal (the unit's is generated from the product's steps, D51 (3)).
What the order adds (the line, the Process AAS it runs, its sampling, due date, priority, state, progress and history)
is a draft submodel, ``OrderManagement``, written here until aas-model's Order template takes it (4.16 gap 1). The AAS
is where an order is kept: ``read_order`` reads it back, so the manager starts again from the AAS server.
"""
from __future__ import annotations

from aas_model.batch_template import Batch
from aas_model.submodel_templates.batch import (
    BatchGoodDestination, BatchInformation, BatchProductType, BatchQuantity, BatchRejectDestination, BatchSource,
)
from aas_model.id_injector import inject_ids
from aas_pydantic import Key, ModelReference

from modreg.model import environment

from .order import Order, Sampling

DRAFT = "https://smartproductionlab.aau.dk/OrderManagement"     # draft semantic ids, until aas-model has them


def _shell(aas_id: str) -> ModelReference:
    return ModelReference(key=(Key(type_="AssetAdministrationShell", value=aas_id),))


def _ref(aas_id: str) -> dict:
    return {"type": "ModelReference", "keys": [{"type": "AssetAdministrationShell", "value": aas_id}]}


def _semantic(name: str) -> dict:
    return {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": f"{DRAFT}/{name}/1/0"}]}


def _prop(name: str, value, kind: str = "xs:string") -> dict:
    return {"idShort": name, "modelType": "Property", "semanticId": _semantic(name), "valueType": kind,
            **({"value": str(value).lower() if isinstance(value, bool) else str(value)} if value is not None else {})}


def _collection(name: str, items: list[dict]) -> dict:
    return {"idShort": name, "modelType": "SubmodelElementCollection", "semanticId": _semantic(name), "value": items}


def _list(name: str, items: list[dict], kind: str = "Property") -> dict:
    return {"idShort": name, "modelType": "SubmodelElementList", "semanticId": _semantic(name),
            "typeValueListElement": kind, **({"valueTypeListElement": "xs:string"} if kind == "Property" else {}),
            "orderRelevant": True, "value": items}


def _text(value: str) -> dict:
    return {"modelType": "Property", "valueType": "xs:string", "value": value}


def management(order: Order) -> dict:
    """The draft submodel: what the order adds to a batch, and where it stands."""
    s, p = order.sampling, order.progress
    items = [
        _prop("State", order.state),
        *([{"idShort": "Line", "modelType": "ReferenceElement", "semanticId": _semantic("Line"),
            "value": _ref(order.line)}] if order.line else []),
        *([{"idShort": "Process", "modelType": "ReferenceElement", "semanticId": _semantic("Process"),
            "value": _ref(order.process)}] if order.process else []),
        *([_prop("RecipeRevision", order.revision)] if order.revision is not None else []),
        *([_prop("DueDate", order.due, "xs:dateTime")] if order.due else []),
        _prop("Priority", order.priority, "xs:int"),
        _prop("Instances", order.instances, "xs:int"),
        _collection("Sampling", [_prop("Kind", s.kind), _prop("Every", s.every, "xs:int"),
                                 _prop("Offset", s.offset, "xs:int"), _prop("Rate", s.rate, "xs:double"),
                                 _prop("Method", s.method), _prop("Seed", s.seed, "xs:int"),
                                 _prop("Sampled", sum(s.plan(order.quantity)), "xs:int")]),
        _collection("Progress", [_prop(name.capitalize(), p.get(name, 0), "xs:int")
                                 for name in ("admitted", "running", "finished", "failed")]),
        _list("Reasons", [_text(r) for r in order.reasons]),
        _list("Warnings", [_text(w) for w in order.warnings]),
        _list("History", [{"modelType": "SubmodelElementCollection", "value": [
            _prop("State", h["state"]), _prop("At", h["at"], "xs:dateTime"), *([_prop("Note", h["note"])] if h.get("note") else [])]}
            for h in order.history], "SubmodelElementCollection"),
    ]
    return {"idShort": "OrderManagement", "id": f"{order.id}/submodels/OrderManagement", "modelType": "Submodel",
            "kind": "Instance", "semanticId": _semantic("Submodel"),
            "description": [{"language": "en", "text": "Draft (plan 4.16 gap 1): what the order adds to a batch, its "
                             "line, Process AAS, sampling, due date, priority, state, progress and history; written by "
                             "modorder."}],
            "submodelElements": items}


def _by_name(elements: list[dict] | None) -> dict[str, dict]:
    return {e.get("idShort"): e for e in elements or []}


def _target(element: dict | None) -> str | None:
    keys = ((element or {}).get("value") or {}).get("keys") or []
    return keys[-1]["value"] if keys else None


def read_order(shell: dict, submodels: list[dict]) -> Order | None:
    """The order an Order AAS holds (None if the shell is no order modorder wrote)."""
    by_name = {sm.get("idShort"): sm for sm in submodels}
    info, kept = by_name.get("BatchInformation"), by_name.get("OrderManagement")
    if info is None or kept is None or not shell.get("idShort", "").startswith("Order"):
        return None
    i, m = _by_name(info.get("submodelElements")), _by_name(kept.get("submodelElements"))

    def value(element, cast=str, default=None):
        found = (element or {}).get("value")
        return default if found in (None, "") else cast(found)
    sampling = {e["idShort"]: e.get("value") for e in (m.get("Sampling") or {}).get("value") or []}
    progress = {e["idShort"].lower(): int(e.get("value") or 0) for e in (m.get("Progress") or {}).get("value") or []}
    history = []
    for item in (m.get("History") or {}).get("value") or []:
        h = {e["idShort"]: e.get("value") for e in item.get("value") or []}
        history.append({"state": h.get("State"), "at": h.get("At"), **({"note": h["Note"]} if h.get("Note") else {})})
    return Order(
        number=int(shell["idShort"].removeprefix("Order")), id=shell["id"], product=_target(i.get("ProductType")),
        quantity=value(i.get("Quantity"), int, 0), line=_target(m.get("Line")), process=_target(m.get("Process")),
        revision=value(m.get("RecipeRevision")), source=_target(i.get("Source")), good=_target(i.get("GoodDestination")),
        reject=_target(i.get("RejectDestination")), due=value(m.get("DueDate")), priority=value(m.get("Priority"), int, 0),
        instances=value(m.get("Instances"), int, 0),
        sampling=Sampling(kind=sampling.get("Kind") or "All", every=int(sampling.get("Every") or 1),
                          offset=int(sampling.get("Offset") or 0), rate=float(sampling.get("Rate") or 1.0),
                          method=sampling.get("Method") or "Systematic", seed=int(sampling.get("Seed") or 0)),
        state=value(m.get("State")), progress=progress,
        reasons=[e.get("value") for e in (m.get("Reasons") or {}).get("value") or []],
        warnings=[e.get("value") for e in (m.get("Warnings") or {}).get("value") or []], history=history)


def order_environment(order: Order) -> dict:
    """The Order AAS as an AAS JSON environment: the Batch AAS, and the draft OrderManagement submodel."""
    information = BatchInformation(
        ProductType=BatchProductType(value=_shell(order.product)), Quantity=BatchQuantity(value=str(order.quantity)),
        **({"Source": BatchSource(value=_shell(order.source))} if order.source else {}),
        **({"GoodDestination": BatchGoodDestination(value=_shell(order.good))} if order.good else {}),
        **({"RejectDestination": BatchRejectDestination(value=_shell(order.reject))} if order.reject else {}))
    batch = Batch(id_short=order.id_short, id=order.id, display_name={"en": f"Order {order.number:04d}"},
                  batch_information=information)
    inject_ids(batch)
    env = environment(batch)
    sm = management(order)
    env["submodels"].append(sm)
    env["assetAdministrationShells"][0].setdefault("submodels", []).append(
        {"type": "ModelReference", "keys": [{"type": "Submodel", "value": sm["id"]}]})
    return env
