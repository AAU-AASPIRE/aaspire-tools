"""The AAS side: a capability's authored Duration as its resource AAS states it, and the LearnedDurations submodel the
learner writes beside it (execution-model.md 17.11)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from aas_pydantic import Key, ModelReference, convert_model_to_submodel
from basyx.aas.adapter.json import AASToJsonEncoder

from aas_model.submodel_templates import learned_durations as l
from modreg.service import AasServer, b64

CD = "/submodels/CapabilityDescription"


def children(element: dict) -> list[dict]:
    value = element.get("submodelElements") if "submodelElements" in element else element.get("value")
    return value if isinstance(value, list) else []


def child(element: dict, id_short: str) -> dict | None:
    return next((c for c in children(element) if c.get("idShort") == id_short), None)


@dataclass
class Argument:
    subject: int | None              # the Subjects item it reads (its meaning in the run's subjects), else a constant
    meaning: str | None
    value: float | None              # a constant's authored value
    learnable: bool
    element: dict                    # the ModelReference of the element read (`second`), as JSON


@dataclass
class Authored:
    submodel: str                    # the CapabilityDescription's id
    path: list[str]                  # the capability's idShort path in it
    value: float | None = None
    text: str | None = None
    arguments: list[Argument] = field(default_factory=list)
    signature: str | None = None

    @property
    def capability(self) -> str:
        return self.path[-1]


class Aas:
    """What the learner reads and writes on the AAS server."""

    def __init__(self, server: AasServer):
        self.server, self._submodels = server, {}

    def submodel(self, sid: str) -> dict | None:
        if sid not in self._submodels:
            self._submodels[sid] = self.server.get(f"submodels/{b64(sid)}")
        return self._submodels[sid]

    def element(self, keys: list[dict]) -> dict | None:
        found = self.submodel(keys[0]["value"])
        for key in keys[1:]:
            if found is None:
                return None
            found = (children(found)[int(key["value"])] if key["value"].isdigit() and found.get("modelType") ==
                     "SubmodelElementList" else child(found, key["value"]))
        return found

    def authored(self, capability_path: str) -> Authored | None:
        """The Duration of the capability `capability_path` names (<CapabilityDescription id>/<set>/<capability>)."""
        at = capability_path.find(CD)
        if at < 0:
            return None
        sid, path = capability_path[:at + len(CD)], capability_path[at + len(CD) + 1:].split("/")
        element = self.submodel(sid)
        for part in path:
            element = child(element, part) if element else None
        if element is None:
            return None
        found = Authored(sid, path)
        element = child(child(element, "CapabilityRelations") or {}, "Duration")
        if element is None:
            return found    # no Duration authored (a Rate says it, or nothing): learned as a Value
        if (value := child(element, "Value")) is not None:
            found.value = float(value.get("value"))
        if (formula := child(element, "Formula")) is not None:
            found.text = (child(formula, "Text") or {}).get("value")
            found.signature = l.formula_signature(formula)
            for argument in children(child(formula, "Arguments") or {}):
                first = (argument.get("first") or {}).get("keys") or []
                second = argument.get("second") or {}
                meanings = [s["keys"][0]["value"] for s in argument.get("supplementalSemanticIds") or []]
                if len(first) >= 2 and first[-2].get("value") == "Subjects":
                    found.arguments.append(Argument(int(first[-1]["value"]), meanings[0] if meanings else None,
                                                    None, False, second))
                else:
                    read = self.element(second.get("keys") or [])
                    learnable = any(q.get("type") == "Learnable" and str(q.get("value")).lower() == "true"
                                    for q in (read or {}).get("qualifiers") or [])
                    found.arguments.append(Argument(None, None, float(read["value"]) if read else None,
                                                    learnable, second))
        return found

    def write(self, aas_id: str, learned: dict[str, l.LearnedDuration]) -> str:
        """Into the AAS's LearnedDurations (created where missing, referenced by its shell): `learned` by capability,
        the capabilities not learned this time kept as they were."""
        sid = f"{aas_id}/submodels/LearnedDurations"
        sm = _json(convert_model_to_submodel(l.LearnedDurations(id=sid, LearnedDuration=learned)))
        existing = self.server.get(f"submodels/{b64(sid)}")
        if existing:
            fresh = {c["idShort"] for c in sm["submodelElements"]}
            sm["submodelElements"] += [c for c in children(existing) if c.get("idShort") not in fresh]
        done = self.server.put("submodels", sm)
        shell = self.server.get(f"shells/{b64(aas_id)}") or {}
        if not any(r["keys"][0]["value"] == sid for r in shell.get("submodels") or []):
            self.server.call("POST", f"shells/{b64(aas_id)}/submodel-refs",
                             {"type": "ModelReference", "keys": [{"type": "Submodel", "value": sid}]})
        return done


def _json(obj) -> dict:
    return json.loads(json.dumps(obj, cls=AASToJsonEncoder))


def reference(keys: list[dict]) -> ModelReference:
    return ModelReference(key=tuple(Key(type_=k["type"], value=k["value"]) for k in keys))


def duration_reference(authored: Authored) -> ModelReference:
    return ModelReference(key=(Key(type_="Submodel", value=authored.submodel),
                               *(Key(type_="SubmodelElementCollection", value=p)
                                 for p in authored.path + ["CapabilityRelations", "Duration"])))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def time_of(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat(timespec="seconds")
