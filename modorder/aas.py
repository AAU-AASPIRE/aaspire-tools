"""The Order AAS the manager writes (plan D56 (1), 4.16 gap 1).

What exists in aas-model is used as it is: the Batch AAS with its BatchInformation (the product type, the quantity,
the source and the destinations; D51 (1)), without a Goal (the unit's is generated from the product's steps, D51 (3)).
What the order adds (the Process AAS it runs, its sampling, due date, priority, state and progress) is a draft
submodel, ``OrderManagement``, written here until aas-model's Order template takes it (4.16 gap 1).
"""
from __future__ import annotations

from aas_model.batch_template import Batch
from aas_model.submodel_templates.batch import (
    BatchGoodDestination, BatchInformation, BatchProductType, BatchQuantity, BatchRejectDestination, BatchSource,
)
from aas_model.id_injector import inject_ids
from aas_pydantic import Key, ModelReference

from modreg.model import environment

from .order import Order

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


def management(order: Order) -> dict:
    """The draft submodel: what the order adds to a batch, and where it stands."""
    s, p = order.sampling, order.progress
    items = [
        _prop("State", order.state),
        *([{"idShort": "Process", "modelType": "ReferenceElement", "semanticId": _semantic("Process"),
            "value": _ref(order.process)}] if order.process else []),
        *([_prop("RecipeRevision", order.revision)] if order.revision is not None else []),
        *([_prop("DueDate", order.due, "xs:dateTime")] if order.due else []),
        _prop("Priority", order.priority, "xs:int"),
        _collection("Sampling", [_prop("Kind", s.kind), _prop("Every", s.every, "xs:int"),
                                 _prop("Offset", s.offset, "xs:int"), _prop("Rate", s.rate, "xs:double"),
                                 _prop("Method", s.method), _prop("Seed", s.seed, "xs:int"),
                                 _prop("Sampled", sum(s.plan(order.quantity)), "xs:int")]),
        _collection("Progress", [_prop(name.capitalize(), p.get(name, 0), "xs:int")
                                 for name in ("admitted", "running", "finished", "failed")]),
    ]
    return {"idShort": "OrderManagement", "id": f"{order.id}/submodels/OrderManagement", "modelType": "Submodel",
            "kind": "Instance", "semanticId": _semantic("Submodel"),
            "description": [{"language": "en", "text": "Draft (plan 4.16 gap 1): what the order adds to a batch, its "
                             "Process AAS, sampling, due date, priority, state and progress; written by modorder."}],
            "submodelElements": items}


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
