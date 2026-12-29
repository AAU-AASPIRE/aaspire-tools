"""A module given a skill it lacks: planned for what a product requires, described in its AAS, and created in the program that runs.

What every orchestrator of the line does with ``modplan`` and ``modsync`` in the same way, so that the central order manager
(``modorder.adapting``) and a module's own agent come to the same skill and the same AAS:

- ``components_of`` finds the AASs of the module's components among those of the line,
- ``plan_skill`` plans the skill (``modplan.compose``) and describes it in the module's AAS, whose offered capabilities are
  derived anew: it is offered after a reconfiguration, for the values of the product it was planned for,
- ``rebuild`` creates on the running module what its AAS describes and the program lacks (``modsync``, over FORTE's management
  protocol), records it in the AAS and reads the program back.

Nothing here writes to an AAS server: ``changed`` says what there is to write.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from modsync.aasjson import at, children, parts, submodel

MANAGEMENT_PORT = 61499


class NoSkill(Exception):
    """No skill can be planned for the requirement on this module; the text says why."""


def components_of(module: dict, envs: list[dict]) -> list[dict]:
    """The AASs among ``envs`` of what the module is made of (its Hierarchical Structures)."""
    held = {node.get("globalAssetId") for node in parts(submodel(module, "HierarchicalStructures"))} - {None}
    return [e for e in envs if (e["assetAdministrationShells"][0].get("assetInformation") or {}).get("globalAssetId") in held]


def management_host(module: dict) -> str | None:
    """The host FORTE is managed on: that of the module's OPC UA endpoint."""
    for interface in children(submodel(module, "AssetInterfacesDescription")):
        base = at(interface, "EndpointMetadata", "base")
        if base and base.get("value"):
            return urlsplit(base["value"]).hostname
    return None


def plan_skill(module: dict, components: list[dict], requirement) -> tuple[dict, str]:
    """The module's AAS with a skill for ``requirement`` (a ``match.Capability``) planned and described, and the skill's name.
    NoSkill where there is none, with why."""
    from modplan.compose import compose
    from modplan.plan import NoPlan
    from modsync.described import NotDescribed

    from .match import local, values
    from .offer import capabilities
    if not requirement.meanings:
        raise NoSkill("the requirement names no capability")
    capability = local(requirement.meanings[0])
    try:
        composed = compose(module, components, capability, values(requirement))
        return capabilities(composed.module, components, {(capability, composed.name): composed.made_for}), composed.name
    except (NoPlan, NotDescribed, ValueError) as e:
        raise NoSkill(str(e)) from e


def rebuild(module: dict, components: list[dict], host: str, port: int = MANAGEMENT_PORT, trigger: str = "") -> tuple[list[str], dict]:
    """Create on the running module what its AAS describes and the program lacks: what was done, and the module's AAS afterwards
    (the skill Built, with its interface, its capability offered now). A new skill touches nothing that runs, so the module may
    be running. Refused (``modsync.sync``) where it cannot be done online."""
    from iec61499_mgmt.protocol import Client
    from modsync.desired import read, reconfigure, record
    with Client(host, port) as client:
        done, after = reconfigure(client, host, port, module, components)
        recorded, _ = record(module, after, done, trigger, components)
        left = read(client, host, port, recorded, components).differences
        if not left.empty:
            raise RuntimeError("the module differs from its AAS after it was recorded: " + "; ".join(left.lines()[:10]))
    return done, recorded


def changed(module: dict, before: dict) -> dict:
    """What of ``module`` is another than ``before``, as an environment to publish: its submodels, and its shell where that is."""
    held = {s["id"]: s for s in before["submodels"]}
    shells = [s for s in module["assetAdministrationShells"] if s not in before["assetAdministrationShells"]]
    return {"assetAdministrationShells": shells, "submodels": [s for s in module["submodels"] if s != held.get(s["id"])]}
