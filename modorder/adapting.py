"""A step no resource of the line can do yet, done by a skill made for it: planned, and created on the module that can carry it out.

Before an order is planned its product is matched with the line (``eligibility``). A step left without a resource is looked at
once more here: a skill for it may be described in a module's AAS and not built, or one can be planned from what the module's
components can do (``modreg.adapt``: ``modplan``, the planner the modules' agents use too). The first such module is taken, one
that has the skill described before one it has to be planned for, and only where the skill then meets every property the step
requires.

With ``reconfigure`` the skill is created on the running module (``modsync``) and the module's AAS put back, so that the order is
planned on a line that can make it; that touches nothing that runs, and leaves the module's other skills as they are. Without it
the order is refused as before, and says which module could be given which skill: changing a program is for a person to allow
(``modorder serve --reconfigure``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Collection

from modreg import adapt, match

from .eligibility import requirements, verdicts


@dataclass
class Skill:
    """A skill that would let a module do a step."""
    step: str
    module: dict                         # the module's AAS with the skill described in it
    before: dict                         # as it was
    components: list[dict]
    name: str
    planned: bool                        # planned now; else it was described already

    @property
    def resource(self) -> str:
        return self.module["assetAdministrationShells"][0]["idShort"]


@dataclass
class Adapted:
    line: list[dict]                     # the line afterwards
    done: list[str] = field(default_factory=list)        # what was changed, for the order's warnings
    reasons: list[str] = field(default_factory=list)     # what could be, or did not succeed


class Adapting:
    """``reconfigure``: create the skills (None: only say which could be). ``rebuild`` and ``plan`` as ``modreg.adapt`` has them."""

    def __init__(self, reconfigure: bool = False, plan: Callable = adapt.plan_skill, rebuild: Callable = adapt.rebuild,
                 port: int = adapt.MANAGEMENT_PORT):
        self.reconfigure, self.plan, self.rebuild, self.port = reconfigure, plan, rebuild, port

    def lacking(self, product: dict, line: list[dict]) -> list[tuple[str, match.Capability]]:
        """The steps no resource can do now, with what they require (a step whose requirement is not described: not ours)."""
        able = {(v.step, v.required) for v in verdicts(product, line) if v.eligible}
        return [(step, r) for step, required in requirements(product).items() for r in required
                if r.meanings and (step, r.meanings[0]) not in able]

    def skill_for(self, step: str, requirement: match.Capability, line: list[dict], away: Collection[str] = ()) -> tuple[Skill | None, list[str]]:
        """The skill that would let a module do ``step``, and why the modules that offer something of its kind cannot be given one;
        none of ``away`` (their ids) is asked."""
        modules = [e for e in line if e["assetAdministrationShells"][0]["id"] not in away and adapt.management_host(e) and match.offered(e)]
        able = match.candidates(requirement, match.match([requirement], modules, narrower=True), modules)
        why, planned_on = [], []
        for env in sorted((e for e in modules if e["assetAdministrationShells"][0]["id"] in able),
                          key=lambda e: e["assetAdministrationShells"][0]["id"]):
            parts = adapt.components_of(env, line)
            described = next((c for c in fitting(requirement, env) if c.realized_by), None)
            if described is not None:                    # described already, by the planner or in the skill editor: only to be built
                return Skill(step, env, env, parts, described.realized_by[0]["keys"][-1]["value"], False), []
            planned_on.append((env, parts))
        for env, parts in planned_on:
            resource = env["assetAdministrationShells"][0]["idShort"]
            try:
                module, name = self.plan(env, parts, requirement)
            except adapt.NoSkill as e:
                why.append(f"{resource}: {e}")
                continue
            if any(c.realized_by and c.realized_by[0]["keys"][-1]["value"] == name for c in fitting(requirement, module)):
                return Skill(step, module, env, parts, name, True), []
            why.append(f"{resource}: a skill can be planned, but not one that meets what the step requires")
        return None, why

    def __call__(self, product: dict, line: list[dict], publish: Callable[[dict], object], away: Collection[str] = ()) -> Adapted:
        """The ``line`` with a skill for every step of ``product`` it can be given one for; ``publish`` puts a module's changed
        submodels on the AAS server; ``away``: modules that are switched off."""
        found = Adapted(list(line))
        for step, requirement in self.lacking(product, line):
            skill, why = self.skill_for(step, requirement, found.line, away)
            if skill is None:
                found.reasons += [f"{step}: no skill can be made for it: {w}" for w in why]
                continue
            what = f"{skill.name}{', planned for it' if skill.planned else ', described and not built'}"
            if not self.reconfigure:
                found.reasons.append(f"{step}: {skill.resource} could do it with the skill {what}, once that is created on it")
                continue
            host = adapt.management_host(skill.module)
            try:
                done, module = self.rebuild(skill.module, skill.components, host, self.port, f"modorder: {step}")
                publish(adapt.changed(module, skill.before))
            except Exception as e:                       # noqa: BLE001 (FORTE's refusal, no connection, the AAS server's: why)
                found.reasons.append(f"{step}: {skill.resource} was not given the skill {what}: {type(e).__name__}: {e}")
                continue
            found.line = [module if e is skill.before else e for e in found.line]
            found.done.append(f"{step}: {skill.resource} was given the skill {what}: {done[0]}"
                              + ("; lost when the module is started again" if any("not in the boot file" in d for d in done) else ""))
        return found


def fitting(requirement: match.Capability, env: dict) -> list[match.Capability]:
    """What ``env`` offers after a reconfiguration that meets the requirement, constraints not looked at (as ``eligibility``)."""
    return [c.capability for c in match.evaluate(requirement, match.offered(env), narrower=True)
            if c.fits and c.capability.availability == match.AFTER]
