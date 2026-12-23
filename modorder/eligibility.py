"""Who can make an order (plan D76): which resources can carry out each step of its product, decided before planning.

``verdicts`` compares what each step requires with what every resource of the line offers (``modreg.match``, the one matcher):
eligible, or not and why. A required property a resource does not state makes it not eligible: that it could is not known.
``planned_on`` is the line the planner sees: of each class one eligible instance, and no capability that cannot meet the
product. A **class** is what the instances of one type that behave alike form: the same conditions, effects and skill inputs
of every capability. What they state of themselves (property values) and how long they take do not split a class: the first is
matched here, the second is the scheduler's. So any eligible instance of a class can carry out a plan made for the class.
``roles`` then gives, for each role of the planned graph, the instances that may fill it: those of the class it was planned on,
what the scheduler chooses among.
Both are kept in the order's AAS (its Eligibility), where bt-controller reads the roles.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from aas_model.constants import LAB
from aas_model.submodel_templates.capability_description import OFFERED_CAPABILITIES
from modreg import match
from modsync.aasjson import at, children


TRANSPORTING = f"{LAB}Transporting"


def _shell(env: dict) -> dict:
    return env["assetAdministrationShells"][0]


def _name(aas: str) -> str:
    return aas.rsplit("/", 1)[-1]


@dataclass
class Verdict:
    """Whether a resource's capability meets what a step requires, and why not (or what is left unchecked)."""
    step: str
    required: str                        # the capability the step requires, its meaning
    resource: str
    capability: str                      # its idShort path in the Capability Description
    eligible: bool
    reasons: list[str] = field(default_factory=list)


def requirements(product: dict) -> dict[str, list[match.Capability]]:
    """What each step of the product's Production Sequence requires: its NodeId -> the capabilities."""
    found = {}
    for sm in product.get("submodels", []):
        if sm.get("idShort") == "ProductionSequence":
            for step in children(at(sm, "Steps")):
                parts = {e.get("idShort"): e for e in children(step)}
                node = (parts.get("NodeId") or {}).get("value") or step["idShort"]
                found[node] = [match.required(ref.get("value"), [product], ref.get("idShort") or node)
                               for ref in children(parts.get("RequiredCapabilities"))]
    return found


def verdicts(product: dict, envs: list[dict]) -> list[Verdict]:
    """Every capability of the line's resources that is of a kind a step requires (or narrower), against that step."""
    found = []
    offers = [(aas, match.offered(env)) for env in envs if (aas := _shell(env)["id"]) != _shell(product)["id"]]
    for step, required in requirements(product).items():
        for requirement in required:
            for aas, offered in offers:
                for c in match.evaluate(requirement, offered, narrower=True):
                    path = "/".join(k["value"] for k in c.capability.reference["keys"][1:-1])
                    reasons = [check.reason for check in c.checks if check.status != "match"]
                    built = c.capability.availability != match.AFTER
                    if not built:
                        reasons.append("offered after a reconfiguration only")
                    if c.constrained:
                        reasons.append("its constraints are not checked before planning")
                    found.append(Verdict(step, requirement.meanings[0], aas, path, c.fits and built, reasons))
    return found


def unmet(product: dict, judged: list[Verdict]) -> list[str]:
    """The steps no resource can carry out, each with what every resource that offers its capability lacks."""
    found = []
    for step, required in requirements(product).items():
        if any(not r.meanings for r in required):
            found.append(f"{step}: what it requires is not described in the product's AAS")
            continue
        for meaning in dict.fromkeys(r.meanings[0] for r in required):
            mine = [v for v in judged if v.step == step and v.required == meaning]
            if not any(v.eligible for v in mine):
                found.append(f"{step}: no resource can do it: " + "; ".join(
                    f"{_name(v.resource)}: {', '.join(v.reasons)}" for v in mine) if mine
                    else f"{step}: no resource on the line offers {match.local(meaning)}")
    return found


def notes(judged: list[Verdict]) -> list[str]:
    """What the order's warnings say: a resource left out of a step, or one whose constraints are not checked."""
    return [f"{v.step}: {_name(v.resource)}{'' if v.eligible else ' left out'}: {', '.join(v.reasons)}"
            for v in judged if v.reasons]


def barred(judged: list[Verdict]) -> set[tuple[str, str]]:
    """The capabilities (resource, path) not to be used for this product: those that do not meet a step requiring them.
    One that meets one step and not another of the same kind is out for both: a plan does not tell the two apart."""
    return {(v.resource, v.capability) for v in judged if not v.eligible}


def _path(capability) -> str:
    return capability.path.split("/", 1)[-1]


def allowed(reading, out: set[tuple[str, str]]):
    """The reading without the capabilities in ``out``."""
    return replace(reading, capabilities=tuple(c for c in reading.capabilities if (c.aas, _path(c)) not in out))


def behaviours(reading) -> dict[str, str]:
    """Each AAS that has capabilities -> what they need, change and are called with, its own id aside: equal for two
    instances exactly where a plan for the one holds for the other."""
    found: dict[str, list[str]] = {}
    for c in reading.capabilities:
        bare = replace(c, aas="", duration=None, cost=None, features=(), realized_by=(), generalized_by=(), properties=())
        found.setdefault(c.aas, []).append(re.sub(re.escape(c.aas) + r"(?![\w-])", "<self>", repr(bare)))
    return {aas: "\n".join(sorted(said)) for aas, said in found.items()}


def _type(env: dict) -> str | None:
    shell = _shell(env)
    if (shell.get("assetInformation") or {}).get("assetKind") != "Instance":
        return None
    return next((k["value"] for k in (shell.get("derivedFrom") or {}).get("keys", [])), None)


def planned_on(envs: list[dict], reading, out: set[tuple[str, str]] = frozenset()) -> list[dict]:
    """The line on classes (D58, D76): of the instances of one type that behave alike and may do the same for this product,
    the first by id; a resource left with nothing it may do for it, none. The rest stays as it is: nests share a type but
    offer nothing and play different parts."""
    does = behaviours(reading)
    seen, kept = set(), []
    for env in sorted(envs, key=lambda e: _shell(e)["id"]):
        aas, kind = _shell(env)["id"], _type(env)
        mine = {path for a, path in out if a == aas}
        if mine and not any(c.aas == aas and _path(c) not in mine and (
                _path(c).split("/")[0] == OFFERED_CAPABILITIES or c.meaning == TRANSPORTING) for c in reading.capabilities):
            continue
        if kind and aas in does:
            key = (kind, does[aas], frozenset(mine))
            if key in seen:
                continue
            seen.add(key)
        kept.append(env)
    return kept


def _role_name(env: dict) -> str:
    """What pddl-planner's exporter names the role of an instance after: its idShort without AAS and its number."""
    base = re.sub(r"[^A-Za-z0-9_]", "_", re.sub(r"\d+$", "", _shell(env).get("idShort", "").removesuffix("AAS")) or "Resource")
    return base[:1].upper() + base[1:]


def roles(graph, envs: list[dict], reading, out: set[tuple[str, str]] = frozenset(),
          planned: dict[str, str] | None = None) -> tuple[dict[str, list[str]], list[str]]:
    """The instances that may fill each role of a planned graph, and why a role has none. They are of its type (or its Only),
    offer what its processes need, may do it for this product, and are of the class of the instance it was planned on
    (``planned``: role -> that instance); one that offers nothing (a nest) is itself only. A graph that was not planned
    just now does not say on which: then those its name can be from have to be of one class."""
    does = behaviours(reading)
    offers: dict[str, set[str]] = {}
    for c in reading.capabilities:
        if (c.aas, _path(c)) not in out:
            offers.setdefault(c.aas, set()).add(c.meaning)
    of_class = lambda aas: does.get(aas, aas)                                                           # noqa: E731
    line = sorted(envs, key=lambda e: _shell(e)["id"])
    found, reasons = {}, []
    for name, role in graph.roles.items():
        needs = {p.capability for p in graph.processes.values() if p.binding is not None and p.binding.role == name}
        able = [env for env in line
                if (_shell(env)["id"] in role.only if role.only else role.type is not None and _type(env) == role.type)
                and needs <= offers.get(_shell(env)["id"], set())]
        if planned is not None:
            classes = {of_class(planned[name])} if name in planned else set()
        else:
            named = [e for e in able if _role_name(e) in (name, re.sub(r"_\d+$", "", name))]
            classes = {of_class(_shell(e)["id"]) for e in named or able}
        if len(classes) > 1:
            among = ", ".join(_name(_shell(e)["id"]) for e in named or able)
            reasons.append(f"the Process AAS does not tell which of {among} its role {name} was planned on, and they behave "
                           f"differently: order without naming it, to have it planned")
            able = []
        else:
            able = [e for e in able if of_class(_shell(e)["id"]) in classes]
            if not able:
                reasons.append(f"no resource can fill the role {name}")
        found[name] = [_shell(e)["id"] for e in able]
    return found, reasons
