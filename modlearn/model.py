"""The AAS side: a capability's authored Duration as its resource AAS states it, and the LearnedVariables of its
Variables the learner writes (execution-model.md 17.11)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

from aas_pydantic import Key, ModelReference, convert_model_to_submodel
from basyx.aas.adapter.json import AASToJsonEncoder

from aas_model.submodel_templates import learned_durations as l
from aas_model.submodel_templates.variables import LearnedVariablesGroup, Variables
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
        self.server, self._submodels, self._designs = server, {}, None

    def submodel(self, sid: str) -> dict | None:
        if sid not in self._submodels:
            self._submodels[sid] = self.server.get(f"submodels/{b64(sid)}")
        return self._submodels[sid]

    def design(self, aas_id: str) -> str:
        """The type AAS a resource derives from; one that names none is a design of its own."""
        return self.designs().get(aas_id, aas_id)

    def designs(self) -> dict[str, str]:
        """Every instance on the server that derives from a type -> that type."""
        if self._designs is None:
            self._designs = {s["id"]: s["derivedFrom"]["keys"][-1]["value"] for s in self.server.listing("shells")
                             if (s.get("derivedFrom") or {}).get("keys")
                             and (s.get("assetInformation") or {}).get("assetKind") != "Type"}
        return self._designs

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
        subjects = [e.get("idShort") for e in children(child(element, "SubjectSet") or {})]       # by name (D75)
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
                if len(first) >= 2 and first[-2].get("value") in ("Subjects", "SubjectSet"):
                    name = first[-1]["value"]
                    found.arguments.append(Argument(int(name) if name.isdigit() else subjects.index(name), meanings[0] if meanings else None,
                                                    None, False, second))
                else:
                    read = self.element(second.get("keys") or [])
                    learnable = any(q.get("type") == "Learnable" and str(q.get("value")).lower() == "true"
                                    for q in (read or {}).get("qualifiers") or [])
                    found.arguments.append(Argument(None, None, float(read["value"]) if read else None,
                                                    learnable, second))
        return found

    def write(self, aas_id: str, learned: dict[str, l.LearnedDuration], since: datetime | None = None) -> str:
        """Into the LearnedVariables of the AAS's Variables: `learned` by capability, the capabilities not learned this
        time kept as they were. Only that element is written, the rest of the Variables left to whoever keeps it; an AAS
        without Variables gets one holding only its LearnedVariables, referenced by its shell. `since`: what was learned
        from runs before it is not kept. "" where there was nothing to write."""
        shell = self.server.get(f"shells/{b64(aas_id)}") or {}
        refs = [r["keys"][0]["value"] for r in shell.get("submodels") or []]
        sid = next((r for r in refs if r.endswith("/submodels/Variables")), f"{aas_id}/submodels/Variables")
        existing = self.server.get(f"submodels/{b64(sid)}")
        before = child(existing, "LearnedVariables") if existing else None
        kept = [c for c in children(before or {}) if c.get("idShort") not in learned]
        current = [c for c in kept if since is None or _learned_from(c) >= since]
        if not learned:
            if len(current) == len(kept):
                return ""
            self.server.call("PUT", f"submodels/{b64(sid)}/submodel-elements/LearnedVariables", {**before, "value": current})
            return f"PUT {sid}#LearnedVariables, {len(kept) - len(current)} outdated removed"
        sm = _json(convert_model_to_submodel(Variables(id=sid, id_short="Variables",
                                                       LearnedVariables=LearnedVariablesGroup(value=learned))))
        if existing is None:
            done = self.server.put("submodels", sm)
            if sid not in refs:
                self.server.call("POST", f"shells/{b64(aas_id)}/submodel-refs",
                                 {"type": "ModelReference", "keys": [{"type": "Submodel", "value": sid}]})
            return done
        group = child(sm, "LearnedVariables")
        if before is not None:
            group["value"] += current
            self.server.call("PUT", f"submodels/{b64(sid)}/submodel-elements/LearnedVariables", group)
            return f"PUT {sid}#LearnedVariables"
        self.server.call("POST", f"submodels/{b64(sid)}/submodel-elements", group)
        return f"POST {sid}#LearnedVariables"


def _learned_from(element: dict) -> datetime:
    return datetime.fromisoformat((child(element, "WindowStart") or {})["value"].replace("Z", "+00:00"))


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
