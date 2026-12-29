"""The bills of materials of the line's assets: the IDTA submodel "Hierarchical Structures enabling Bills of Material"
(IDTA 02011-1-1) of each, complete, and an AAS for every part that has none yet.

A module's spec names its components, what has skills; ``parts.yaml`` names the rest: the enclosure, the electrical box with its
power supplies, driver and computer, the motor on the axis. ``complete`` puts both together, for AASs from any source (a module's
spec, aas-model's instances, the planar controller) and as the template has them:

- An asset with parts has the submodel with the archetype OneDown: its own parts, each a node, related to it by ``HasPart``. A part
  with parts of its own (the electrical box) has them in its own AAS, so every part is said once.
- A part without parts has the archetype OneUp: what it is built into, by ``IsPartOf``. The template has a submodel use one archetype
  and one of the two relationships, and ARSO has a resource hold one such submodel: an asset that is a part and made of parts states
  its parts, and what it is a part of names it (the line its modules, a module its electrical box).
- A self-managed node is ``SameAs`` the entry node of the part's own submodel, by which a reader finds it.
- What there is several of and nobody tells apart (rails, ducts) is a type asset, with ``BulkCount``. What it is a part of is a kind of
  thing as well, so a node without an asset.

    envs = complete(envs)               # the AASs, and those of their parts; what is complete already stays as it is
    problems(envs)                      # what the template would not have, as text; empty: all follow it

A part of ``parts.yaml`` has no skills. Its class is below ``HARDWARE``, its node says so too, and what plans or builds programs passes
over it (``modsync.aasjson.parts``, ``modorder.planning``).
"""
from __future__ import annotations

import functools
import re
from pathlib import Path

import yaml
from aas_pydantic import AAS
from aas_pydantic.submodel_templates.nameplate import (
    AddressInformation, CityName, CountryCode, ManufacturerName, ModelNameOfProduct, Nameplate, PostalCode, StreetName,
    UniqueProductIdentifier,
)

from modsync.aasjson import HARDWARE, also, children, meaning

from .pictures import thing_of

PARTS = Path(__file__).with_name("parts.yaml")
TEMPLATE = "https://admin-shell.io/idta/HierarchicalStructures"
SEMANTIC = f"{TEMPLATE}/1/1/Submodel"
ADMINISTRATION = {"version": "1", "revision": "1", "templateId": "https://admin-shell.io/idta/SubmodelTemplate/HierarchicalStructuresBoM/1/1"}
NAME = "HierarchicalStructures"
RELATIONS = {"HasPart": "HasPart", "IsPartOf": "PartOf"}          # the relationship -> how its idShort begins, as aas-model names them
TEXTS = {"HasPart": "{second} is a part of {first}", "IsPartOf": "{first} is a part of {second}", "SameAs": "The same asset, in its own AAS"}

TEMPLATES_OWN = "Can be a Co-managed or Self-managed entity"       # how the template's own description of a Node begins


@functools.cache
def known() -> dict:
    """``parts.yaml``."""
    return yaml.safe_load(PARTS.read_text(encoding="utf-8"))


# ---- the elements ------------------------------------------------------------------------------------------

def _means(name: str) -> dict:
    return {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": f"{TEMPLATE}/{name}/1/0"}]}


def _text(value: str) -> list[dict]:
    return [{"language": "en", "text": value}]


def _to(submodel: str, *path: str) -> dict:
    return {"type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel}, *({"type": "Entity", "value": p} for p in path)]}


def _relation(kind: str, name: str, first: dict, second: dict) -> dict:
    about = TEXTS[kind].format(first=first["keys"][-1]["value"], second=second["keys"][-1]["value"])
    return {"modelType": "RelationshipElement", "idShort": name, "description": _text(about), "semanticId": _means(kind),
            "first": first, "second": second}


def _node(name: str, asset: str | None, about: str, kind: str | None = None, count: int | None = None, title: str = "") -> dict:
    node = {"modelType": "Entity", "idShort": name, **({"displayName": _text(title)} if title else {}), **({"description": _text(about)} if about else {}), "semanticId": _means("Node"),
            "entityType": "SelfManagedEntity" if asset else "CoManagedEntity"}
    if kind:
        node["supplementalSemanticIds"] = [{"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": kind}]}]
    if asset:
        node["globalAssetId"] = asset
    if count:
        node["statements"] = [{"modelType": "Property", "idShort": "BulkCount", "description": _text("How many of them there are"),
                               "semanticId": _means("BulkCount"), "valueType": "xs:unsignedLong", "value": str(count)}]
    return node


def _submodel(shell: str, name: str, archetype: str, entry: dict) -> dict:
    return {"modelType": "Submodel", "idShort": name, "id": f"{shell}/submodels/{name}",
            "description": _text("The parts of the asset, as a bill of materials." if archetype != "OneUp" else "What the asset is a part of."),
            "administration": dict(ADMINISTRATION), "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": SEMANTIC}]},
            "submodelElements": [entry, {"modelType": "Property", "idShort": "ArcheType", "semanticId": _means("ArcheType"), "valueType": "xs:string",
                                         "description": _text("OneDown: the asset and its parts. OneUp: the asset and what it is a part of. Full: the whole tree."),
                                         "value": archetype}]}


# ---- reading what is there ---------------------------------------------------------------------------------

def structures(env: dict) -> list[dict]:
    """The Hierarchical Structures submodels of an AAS, found by what they mean."""
    return [s for s in env.get("submodels", []) if re.fullmatch(rf"{TEMPLATE}/1/\d+/Submodel", meaning(s))]


def entry_of(submodel: dict) -> dict | None:
    return next((e for e in children(submodel) if e.get("modelType") == "Entity"), None)


def archetype_of(submodel: dict) -> str | None:
    return next((e.get("value") for e in children(submodel) if meaning(e).startswith(f"{TEMPLATE}/ArcheType/")), None)


def nodes_of(entity: dict) -> list[dict]:
    return [e for e in entity.get("statements") or [] if e.get("modelType") == "Entity"]


def relations_of(entity: dict, kind: str) -> list[dict]:
    return [e for e in entity.get("statements") or [] if meaning(e).startswith(f"{TEMPLATE}/{kind}/")]


def _shell(env: dict) -> dict:
    return env["assetAdministrationShells"][0]


def _info(env: dict) -> dict:
    return _shell(env).get("assetInformation") or {}


def _kind(env: dict) -> str:
    return (_info(env).get("assetType") or "").rsplit("/", 1)[-1]


def _asset(env: dict) -> str:
    return _info(env).get("globalAssetId") or _shell(env)["id"]


def _is(env: dict, *kinds: str) -> bool:
    return bool(set((_info(env).get("assetType") or "").split("/")) & set(kinds))


def _split(env: dict) -> tuple[list[dict], list[dict]]:
    """The nodes an AAS has already: what is above it, and what is below."""
    above, below = [], []
    for submodel in structures(env):
        entry = entry_of(submodel) or {}
        up = {r["second"]["keys"][-1]["value"] for r in relations_of(entry, "IsPartOf")} if archetype_of(submodel) != "OneUp" else None
        for node in nodes_of(entry):
            (above if up is None or node["idShort"] in up else below).append(node)
    return above, below


# ---- the AASs of the parts ---------------------------------------------------------------------------------

class Hardware(AAS):
    """A part without skills: its nameplate, its bill of materials, and its CAD (``modreg.cad.dress``)."""
    nameplate: Nameplate


def _nameplate(kind: dict) -> Nameplate:
    model = ModelNameOfProduct(value={"en": kind.get("model") or kind["title"]})
    if not kind.get("maker"):
        from aas_model.resource_template.modules import lab_nameplate
        return lab_nameplate(kind["title"])
    unread = "not stated"                       # the template asks for an address; nobody has read one off the part
    return Nameplate(UniqueProductIdentifier=UniqueProductIdentifier(value="{aas_id}"), ManufacturerName=ManufacturerName(value={"en": kind["maker"]}),
                     ModelNameOfProduct=model, AddressInformation=AddressInformation(
                         StreetName=StreetName(value={"en": unread}), PostalCode=PostalCode(value=unread),
                         CityName=CityName(value={"en": unread}), CountryCode=CountryCode(value="ZZ")))


def _made(name: str, shell: str, asset: str, kind_name: str, about: str) -> dict:
    """The AAS of a part, without its bill of materials."""
    from aas_model.id_injector import inject_ids

    from . import model
    kind = known()["kinds"][kind_name]
    part = Hardware(id_short=name, id=shell, asset_type=f"{HARDWARE}/{kind_name}", description=f"{kind['title']}. {about}", nameplate=_nameplate(kind))
    inject_ids(part)
    env = model.environment(part, asset)
    _info(env)["assetKind"] = "Type" if kind.get("bulk") else "Instance"
    return env


def _parts_for(env: dict) -> dict[str, dict]:
    """The parts ``parts.yaml`` has for an asset: node name -> what it says of it."""
    said = known()
    kind = _kind(env)
    if (_info(env).get("assetType") or "").startswith(HARDWARE):
        found = said["kinds"].get(kind, {}).get("parts") or {}
    else:
        found = said["made_of"].get(thing_of(_shell(env)) or "") or {}
    return {name: {"kind": part} if isinstance(part, str) else dict(part) for name, part in found.items()}


def _prefix(env: dict) -> str:
    """What the names of an asset's parts begin with: the module's name (Filling), also for what is in one of its components."""
    name, kind = _shell(env)["idShort"], _kind(env)
    return name.removesuffix(kind) if _is(env, "Component", "Hardware") else name.removesuffix("Module")


# ---- complete ----------------------------------------------------------------------------------------------

def _resource(env: dict) -> bool:
    """Whether the asset is a piece of the line's equipment: no type, program or person, nor a nest, which is part of nothing: where
    it stands changes (``MountedAt``)."""
    return _info(env).get("assetKind") != "Type" and _is(env, "Resource") and not _is(env, "Software", "Operator", "Nest")


def _put(env: dict, submodel: dict) -> None:
    """``submodel`` in the AAS, in the place of the one of its name or as the last."""
    ids = [s["id"] for s in env["submodels"]]
    if submodel["id"] in ids:
        env["submodels"][ids.index(submodel["id"])] = submodel
        return
    env["submodels"].append(submodel)
    _shell(env).setdefault("submodels", []).append({"type": "ModelReference", "keys": [{"type": "Submodel", "value": submodel["id"]}]})


def _related(submodel: str, path: list[str], entity: dict, kind: str) -> None:
    """The entity's relationships to its nodes, and theirs to their nodes: each once, and none of the other kind."""
    entity["statements"] = [e for e in entity.get("statements") or [] if not any(meaning(e).startswith(f"{TEMPLATE}/{k}/") for k in RELATIONS)]
    for node in nodes_of(entity):
        here = [*path, node["idShort"]]
        entity["statements"].append(_relation(kind, f"{RELATIONS[kind]}_{node['idShort']}", _to(submodel, *path), _to(submodel, *here)))
        if nodes_of(node):
            _related(submodel, here, node, kind)


def _structure(env: dict, name: str, archetype: str, nodes: list[dict], entry: dict | None, has: dict[str, dict],
               about: dict[str, list]) -> dict:
    """The submodel ``name`` with ``nodes``. ``has``: the assets that are known to have the submodel -> its id and entry node;
    ``about``: what the assets' own AASs say they are."""
    shell, submodel = _shell(env), f"{_shell(env)['id']}/submodels/{name}"
    entry = {"modelType": "Entity", "idShort": "EntryNode", "description": _text(f"The asset itself: {shell['idShort']}"), "semanticId": _means("EntryNode"),
             **{k: v for k, v in (entry or {}).items() if k in ("idShort", "displayName", "description", "supplementalSemanticIds", "qualifiers")},
             "entityType": "SelfManagedEntity", "globalAssetId": _asset(env), "statements": [*nodes]}
    for node in nodes:
        if any(text["text"].startswith(TEMPLATES_OWN) for text in node.get("description") or []):
            if node.get("globalAssetId") in about:                      # the template's sentence about nodes, not about this one
                node["description"] = about[node["globalAssetId"]]
            else:
                del node["description"]
        here = _to(submodel, entry["idShort"], node["idShort"])
        for same in relations_of(node, "SameAs"):                   # the node may have been in another submodel, or under another entry
            same["first"] = here
        if node.get("entityType") == "SelfManagedEntity" and not relations_of(node, "SameAs") and node.get("globalAssetId") in has:
            node["statements"] = [*(node.get("statements") or []), _relation("SameAs", "SameAs", here, has[node["globalAssetId"]])]
        if node.get("entityType") == "CoManagedEntity":             # it has no AAS, so it names no asset (AASd-014)
            node.pop("globalAssetId", None)
            node.pop("specificAssetIds", None)
        if not node.get("statements"):                              # the metamodel has no empty lists
            node.pop("statements", None)
    _related(submodel, [entry["idShort"]], entry, "IsPartOf" if archetype == "OneUp" else "HasPart")
    return _submodel(shell["id"], name, archetype, entry)


def complete(envs: list[dict]) -> list[dict]:
    """``envs`` (an AAS each) with their bills of materials as the template has them, each followed by the AASs of its parts that
    ``parts.yaml`` has. Types keep theirs, which say what an instance fills in, and so does what is no resource, but for the
    relationships of its parts. ``envs`` are not changed."""
    import copy
    held = [copy.deepcopy(env) for env in envs]
    there = {_shell(env)["id"] for env in held}
    out, below, elsewhere = [], {}, set()
    todo = list(held)
    while todo:                                     # the assets with their parts, then those parts with theirs
        env = todo.pop(0)
        out.append(env)
        above, mine = _split(env)
        for name, title in (known()["kinds"].get(_kind(env), {}).get("bulk") or {}).items() if _is(env, "Hardware") else ():
            if name not in {n["idShort"] for n in above}:
                above.append(_node(name, None, title, f"{HARDWARE}/{name}"))
        if _resource(env):
            names = {n["idShort"] for n in mine}
            base, prefix, new = _shell(env)["id"].rsplit("/", 1)[0], _prefix(env), []
            for name, part in _parts_for(env).items():
                other = part.get("module") or part.get("asset")
                elsewhere |= {f"{base}/{other}"} if part.get("asset") else set()
                kind = known()["kinds"][part["kind"]] if part.get("kind") else None
                about = part.get("about") or (kind or {}).get("about", "")
                if any(n == name or (part.get("unless") and n.startswith(part["unless"])) for n in names):
                    if name not in names or not kind:
                        continue
                    node = next(n for n in mine if n["idShort"] == name)
                    if not any(k.startswith(HARDWARE) for k in also(node)):
                        continue                    # a component of the module's own spec
                    asset = node["globalAssetId"]
                else:
                    called = other if other else None if not kind else part["kind"] if kind.get("bulk") else prefix + part.get("name", name)
                    asset = f"{base}/{called}" if called else None
                    means = f"{HARDWARE}/{part['kind']}" if kind else None if part.get("module") else HARDWARE      # (a module's own AAS says what it is)
                    mine.append(_node(name, asset, about, means, part.get("count"), part.get("title") or (kind or {}).get("title", "")))
                if kind and asset not in there:
                    there.add(asset)
                    new.append(_made(asset.rsplit("/", 1)[-1], asset, asset, part["kind"], about))
            todo[:0] = new
        below[id(env)] = (above, mine)
    # Who has which: an asset states what it is a part of, unless it says so itself.
    owner = {n["globalAssetId"]: env for env in out if _resource(env) for n in below[id(env)][1] if n.get("globalAssetId")}
    assets = {_asset(env): env for env in out}
    up, plan = {}, {}
    for env in out:
        above, mine = below[id(env)]
        if _resource(env) and not above and (parent := owner.get(_asset(env))) is not None:
            name = _shell(parent)["idShort"]
            above = [_node(name, _asset(parent), f"What {_shell(env)['idShort']} is built into: {name}")]
        up[id(env)] = above if not mine else []
        plan[id(env)] = bool(above or mine) and (_info(env).get("assetKind") != "Type" or _is(env, "Hardware")) or bool(mine)
    has = {}
    for env in out:
        entry = next((entry_of(s) for s in structures(env)), None) or {"idShort": "EntryNode"}
        if plan[id(env)]:
            has[_asset(env)] = _to(f"{_shell(env)['id']}/submodels/{NAME}", entry["idShort"])
        # Resources of other descriptions (the modules a line names) are found by the lab's convention: an asset is named as its AAS.
        if _resource(env):
            for node in [*up[id(env)], *below[id(env)][1]]:
                asset = node.get("globalAssetId")
                if asset and asset not in assets and asset not in elsewhere and not relations_of(node, "BulkCount"):
                    has.setdefault(asset, _to(f"{asset}/submodels/{NAME}", "EntryNode"))
    about = {_asset(env): _shell(env)["description"] for env in out if _shell(env).get("description")}
    for env in out:
        above, mine = up[id(env)], below[id(env)][1]
        if not plan[id(env)]:
            continue
        first = next(iter(structures(env)), None)
        entry, was = entry_of(first) if first else None, archetype_of(first) if first else None
        nested = any(nodes_of(n) for n in mine)
        if mine:
            _put(env, _structure(env, NAME, "Full" if nested else "OneDown", mine, entry, has, about))
        if above:
            _put(env, _structure(env, NAME, "OneUp", above, entry if was == "OneUp" else None, has, about))
    return out


# ---- does it follow the template --------------------------------------------------------------------------

def problems(envs: list[dict]) -> list[str]:
    """What in the AASs' Hierarchical Structures is not as IDTA 02011-1-1 has it, one line each. References to AASs that are not
    among ``envs`` are not followed."""
    submodels = {s["id"]: s for env in envs for s in env.get("submodels", [])}
    kinds = {_asset(env): _info(env).get("assetKind") for env in envs}
    found = []

    def at(reference: dict):
        keys = reference.get("keys") or []
        element = submodels.get(keys[0]["value"]) if keys else None
        for key in keys[1:]:
            element = next((c for c in children(element) if c.get("idShort") == key["value"] and c["modelType"] == key["type"]), None)
        return element

    def check(where: str, submodel: dict, env: dict) -> None:
        bad = lambda text: found.append(f"{where}: {text}")                                          # noqa: E731
        entities = [e for e in children(submodel) if e.get("modelType") == "Entity"]
        types = [e.get("value") for e in children(submodel) if meaning(e) == f"{TEMPLATE}/ArcheType/1/0"]
        if (submodel.get("administration") or {}) != ADMINISTRATION:
            bad("its administration is not the template's version")
        if len(entities) != 1 or meaning(entities[0]) != f"{TEMPLATE}/EntryNode/1/0":
            return bad("it needs one EntryNode")
        if len(types) != 1 or types[0] not in ("Full", "OneDown", "OneUp"):
            return bad(f"its ArcheType is {types}")
        [entry] = entities
        if entry.get("entityType") != "SelfManagedEntity" or entry.get("globalAssetId") != _asset(env):
            bad("its EntryNode is not the asset of the AAS")
        if not nodes_of(entry):
            bad("its EntryNode has no Node")
        kind, other = ("IsPartOf", "HasPart") if types[0] == "OneUp" else ("HasPart", "IsPartOf")

        def walk(entity: dict, path: list[str], depth: int) -> None:
            here, nodes = "/".join(path), nodes_of(entity)
            if len({n["idShort"] for n in nodes}) != len(nodes):
                bad(f"{here}: two nodes of one name")
            if relations_of(entity, other):
                bad(f"{here}: {other} in a hierarchy of the archetype {types[0]}")
            related = []
            for relation in relations_of(entity, kind):
                first, second = relation["first"], relation["second"]
                if any(r["keys"][0]["value"] != submodel["id"] or at(r) is None for r in (first, second)):
                    bad(f"{here}/{relation['idShort']}: its ends are not entities of this submodel")
                elif at(first) is not entity:
                    bad(f"{here}/{relation['idShort']}: it does not start at {here}")
                related.append(second["keys"][-1]["value"])
            if sorted(related) != sorted(n["idShort"] for n in nodes):
                bad(f"{here}: {kind} to {sorted(related)}, its nodes are {sorted(n['idShort'] for n in nodes)}")
            if depth and nodes and types[0] != "Full":
                bad(f"{here}: a second level in the archetype {types[0]}")
            for node in nodes:
                name, asset = f"{here}/{node['idShort']}", node.get("globalAssetId")
                if meaning(node) != f"{TEMPLATE}/Node/1/0":
                    bad(f"{name}: not a Node by its semanticId")
                if (node.get("entityType") == "SelfManagedEntity") != bool(asset or node.get("specificAssetIds")):
                    bad(f"{name}: a self-managed entity names its asset, a co-managed one has none")
                for same in relations_of(node, "SameAs"):
                    ends = [same["first"], same["second"]]
                    if at(ends[0]) is not node or ends[1]["keys"][-1]["type"] != "Entity":
                        bad(f"{name}: SameAs does not relate it to an entity")
                    elif ends[1]["keys"][0]["value"] in submodels:
                        if (there := at(ends[1])) is None or there.get("globalAssetId") != asset:
                            bad(f"{name}: SameAs another asset, or nothing")
                    elif asset in kinds:
                        bad(f"{name}: SameAs a submodel its AAS does not have")
                for count in relations_of(node, "BulkCount"):
                    if count.get("valueType") != "xs:unsignedLong" or not str(count.get("value")).isdigit():
                        bad(f"{name}: BulkCount is no number")
                    if kinds.get(asset, "Type") != "Type":
                        bad(f"{name}: BulkCount of an asset that is no type")
                walk(node, [*path, node["idShort"]], depth + 1)
        walk(entry, [entry["idShort"]], 0)

    for env in envs:
        said = [archetype_of(s) for s in structures(env)]
        if len(said) > 1 or not said and _resource(env):
            found.append(f"{_shell(env)['idShort']}: a resource has one hierarchy, this one {len(said)} ({said})")
        for submodel in structures(env):
            if _info(env).get("assetKind") == "Type" and not nodes_of(entry_of(submodel) or {}):
                continue                                            # a type says that there is one, not what is in it
            check(f"{_shell(env)['idShort']}/{submodel['idShort']}", submodel, env)
    return found
