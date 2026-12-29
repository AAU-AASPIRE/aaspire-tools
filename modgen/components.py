"""Module specifications composed from components, so that what modules share is written once.

A component (``cell/modules/components/<Name>.yaml``) is a kind of equipment with everything that comes
with it: its IO points, commands, position and simulation, and the skills it has in every module. A module
takes one into its equipment and says only what is its own:

    equipment:
      LinearAxis:                     # the item's name in this module
        use: LinearAxis               # the component
        with: {Tool: Needle}          # values for the component's parameters
        names: {Home: HomeNeedle}     # other names for its skills; null leaves one out
        location: {x: 300.0}          # anything else is laid over the component's (null removes a key)
    skills:
      MoveAxis: {timeout: 40s}        # and so is a skill of the component's skills

A component is a mapping with ``description``, ``with`` (its parameters and their defaults, null where the
module must give one), ``equipment`` (the item) and ``skills``. ``$Name`` in it is a parameter's value,
``$Item`` the item's name in the module and ``$Skill_<Name>`` the name its skill got there.

A module that is another one but for a few values is ``like: <spec>`` with those values.

A combined module (``members``, modgen.members) names the specification of each physical module it commands,
and a skill of its own names the member's skill that carries it out:

    members: {Filler: {module: filling}}
    skills: {Filling: {member: Filler, skill: Filling}}

What the member's specification says is written into them: its OPC UA folder and controllers, the skill's
parameters and results, and what the member states of itself for the capabilities it now lends (the container it
takes, the point it works at, moved by the member's ``location``), unless this specification states it.

A module level skill may be a step of another; its steps are written into it (``modgen.nested``).

``read_spec`` gives the whole specification as plain data, as if it had been written out: nothing after it
(the generator, modreg, modsync, modpy) knows of components. It is fail-closed as the specification is:
an unknown component, parameter or skill is an error, not ignored.
"""
from __future__ import annotations

from pathlib import Path
import re

import yaml

FOLDER = "components"
KEYS = {"description", "with", "equipment", "skills"}
REFERENCE = re.compile(r"\$(\w+)|\$\{(\w+)\}")


def merged(base, over):
    """``over`` laid over ``base``: mappings key by key (null removes the key), anything else replaces."""
    if not (isinstance(base, dict) and isinstance(over, dict)):
        return over
    out = {k: v for k, v in base.items() if not (k in over and over[k] is None)}
    for key, value in over.items():
        if value is not None:
            out[key] = merged(out[key], value) if key in out else value
    return out


def filled(value, values: dict, where: str):
    """``value`` with every ``$Name`` replaced; a text that is only a reference takes the value as it is."""
    def of(match):
        name = match[1] or match[2]
        if name not in values:
            raise ValueError(f"{where}: ${name} is no parameter of the component (it has {', '.join(sorted(values))})")
        return values[name]

    if isinstance(value, dict):
        return {filled(k, values, where): filled(v, values, where) for k, v in value.items()}
    if isinstance(value, list):
        return [filled(v, values, where) for v in value]
    if isinstance(value, str):
        if whole := REFERENCE.fullmatch(value):
            return of(whole)
        return REFERENCE.sub(lambda m: str(of(m)), value)
    return value


def component(name: str, folder: Path) -> dict:
    """The component ``name``, from the ``components`` folder beside the specification or above it."""
    found = [f / FOLDER / f"{name}.yaml" for f in (folder, folder.parent)]
    path = next((p for p in found if p.is_file()), None)
    if path is None:
        raise ValueError(f"no component {name!r} ({' or '.join(p.as_posix() for p in found)})")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if unknown := set(data) - KEYS:
        raise ValueError(f"component {name}: unknown {', '.join(sorted(unknown))}")
    return data


def used(item: str, given: dict, folder: Path) -> tuple[dict, dict]:
    """The equipment item ``item`` that uses a component, and the skills that come with it."""
    given = dict(given)
    name = given.pop("use")
    where = f"equipment {item} (component {name})"
    kind = component(name, folder)
    parameters, values = kind.get("with") or {}, given.pop("with", None) or {}
    if unknown := set(values) - set(parameters):
        raise ValueError(f"{where}: no parameter {', '.join(sorted(unknown))} "
                         f"(it has {', '.join(parameters) or 'none'})")
    values = {**parameters, **values}
    if missing := [k for k, v in values.items() if v is None]:
        raise ValueError(f"{where}: needs a value for {', '.join(missing)}")
    names, skills = given.pop("names", None) or {}, kind.get("skills") or {}
    if unknown := set(names) - set(skills):
        raise ValueError(f"{where}: no skill {', '.join(sorted(unknown))} (it has {', '.join(skills) or 'none'})")
    names = {skill: names.get(skill, skill) for skill in skills}
    values |= {"Item": item} | {f"Skill_{skill}": name for skill, name in names.items() if name}
    own = {names[skill]: filled(what, values, where) for skill, what in skills.items() if names[skill]}
    return merged(filled(kind["equipment"], values, where), given), own


def expanded(data: dict, folder: Path) -> dict:
    """A specification with its components written out: their skills come first, in the equipment's order."""
    equipment, skills = {}, {}
    for item, given in (data.get("equipment") or {}).items():
        if isinstance(given, dict) and "use" in given:
            given, own = used(item, given, folder)
            if twice := set(own) & set(skills):
                raise ValueError(f"equipment {item}: skill {', '.join(sorted(twice))} comes with another item too; "
                                 "give it another name (names)")
            skills |= own
        equipment[item] = given
    if not skills and equipment == (data.get("equipment") or {}):
        return data
    return {**data, "equipment": equipment, "skills": merged(skills, data.get("skills") or {})}


def joined(data: dict, folder: Path, targets) -> dict:
    """A combined module's specification with what its members' specifications say written into its members and skills."""
    if not data.get("members"):
        return data
    from .spec import load                          # spec reads its files with this module

    members, of = {}, {}
    for name, given in data["members"].items():
        given = dict(given)
        file = str(given.get("module"))
        path = next((p for f in (folder, folder.parent) if (p := f / f"{file}.yaml").is_file()), None)
        if path is None:
            raise ValueError(f"members.{name}: no specification {file}.yaml in {folder.as_posix()} or above it")
        spec = of[name] = load(path)
        if spec.members:
            raise ValueError(f"members.{name}: {spec.module} is itself a combined module")
        where = {t: f"opc.tcp://{spec.targets[t].host}:4840" for t in targets if t in spec.targets}
        members[name] = merged({"opcua_root": spec.opcua_root, "endpoints": where, "description":
                                f"The physical module {spec.module} ({spec.project})"}, {**given, "module": spec.module})
    skills = dict(data.get("skills") or {})
    used = {given.get("member") for given in skills.values() if isinstance(given, dict)}
    if unknown := sorted(m for m in used if m is not None and m not in of):
        raise ValueError(f"skills: unknown member {', '.join(unknown)}")
    points, capabilities = {}, {}
    for name, spec in of.items():
        if name not in used:
            raise ValueError(f"members.{name}: no skill of this module is carried out by it")
        members[name] = merged({"aas": spec.aas.model_dump(exclude_none=True)}, members[name])
        at = members[name].get("location") or {}
        for found, own, what in ((points, spec.points, "points"), (capabilities, spec.capabilities, "capabilities")):
            stated = data.get(what) or {}
            if twice := sorted((set(found) & set(own)) - set(stated)):
                raise ValueError(f"members.{name}: {what} {', '.join(twice)} come from another member too; state them here")
            found |= {k: v.model_dump(exclude_none=True) for k, v in own.items()}
        for point in spec.points:
            place = points[point]["location"]
            points[point] = {**points[point], "location": {**place, **{a: place[a] + at.get(a, 0) for a in "xyz"}}}
    for name, given in skills.items():
        if not (isinstance(given, dict) and given.get("member") in of):
            continue                                # another primitive
        spec, called = of[given["member"]], given.get("skill")
        its = spec.skills.get(called) or spec.composites.get(called)
        if its is None or not its.offered:
            raise ValueError(f"skills.{name}: {spec.module} offers no skill {called} (it offers "
                             f"{', '.join(n for n, s in [*spec.composites.items(), *spec.skills.items()] if s.offered)})")
        base = {"description": its.description, "modes": list(its.modes), "results": {r: r for r in its.results},
                "parameters": {p: pr.model_dump(exclude_none=True) for p, pr in its.parameters.items()},
                "result_types": {r: spec.outcome(called, r) for r in its.results}}
        skills[name] = merged(base, given)
        for p, pr in skills[name]["parameters"].items():
            within(f"skills.{name}.{p}", pr, its.parameters.get(p))
    return {**data, "members": members, "skills": skills, "points": merged(points, data.get("points") or {}),
            "capabilities": merged(capabilities, data.get("capabilities") or {})}


def within(where: str, given: dict, its) -> None:
    """A parameter of a member's skill may be narrower here than at the member, never wider: the member checks it again,
    and refuses."""
    if its is None:
        raise ValueError(f"{where}: the member's skill has no such parameter")
    low, high = given.get("minimum"), given.get("maximum")
    if given.get("type", "LREAL") != its.type or (its.minimum is not None and (low is None or low < its.minimum)) or (
            its.maximum is not None and (high is None or high > its.maximum)):
        raise ValueError(f"{where}: beyond the member's own limits ({its.type}, {its.minimum} to {its.maximum})")


def written(path: Path, seen: tuple = ()) -> dict:
    """The specification at ``path`` as it is written, laid over the one it is ``like``."""
    if path in seen:
        raise ValueError(f"{path.name} is like itself")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if "like" not in data:
        return data
    data = dict(data)
    base = path.parent / f"{data.pop('like')}.yaml"
    if not base.is_file():
        raise ValueError(f"{path.name} is like {base.name}, which is not there")
    return merged(written(base, (*seen, path)), data)


def read_spec(path: Path) -> dict:
    """The specification at ``path`` (YAML) as plain data, written out in full."""
    path = Path(path).resolve()
    from .nested import flat                        # spec reads its files with this module

    data = expanded(written(path), path.parent)
    return flat(joined(data, path.parent, list(data.get("targets") or {"pc": None})))
