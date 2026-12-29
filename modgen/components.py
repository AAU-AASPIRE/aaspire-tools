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
    return expanded(written(path), path.parent)
