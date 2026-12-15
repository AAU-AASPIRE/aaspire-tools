"""Where things are (docs/locations-and-layout.md): the coordinates in the Variables of a line's AASs
(aas-model's ``Measurements/Coordinates``), composed along their references.

A coordinate (Measurements/Coordinates/<name>) is a pose relative to the coordinate its RelativeTo
names, in this AAS or another: a translation X, Y, Z in mm and rotations Roll, Pitch, Yaw in degrees
about the parent's fixed X, then Y, then Z axis, so the rotation is Rz(Yaw) Ry(Pitch) Rx(Roll), as
ROS's RPY. The references make a tree rooted at the planar table's base (a coordinate without
RelativeTo): a module's base is relative to it, the module's points and mounts to the module's base,
an end effector to its mount. A coordinate that moves names the variable each moving value is
(XSource ... YawSource); its values here are the latest known.

    where(envs, "FillingModuleAAS", "Fill")                         # in the root's frame (the table's)
    relative(envs, ("PlanarTableAAS", "TableBase"), ("FillingModuleAAS", "Fill"))
    place(env, "ModuleBase", ("PlanarTableAAS", "TableBase"), Location(x=120.0, y=720.0))
    turn(env, FACING["north"], 240.0, 240.0)                       # its points for the north side
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import math

from aas_model.submodel_templates.coordinates import VAR_RELATIVE_TO as RELATIVE_TO
from modsync.aasjson import at, children, submodel

VALUES = ("X", "Y", "Z", "Roll", "Pitch", "Yaw")
UNITS = {"X": "mm", "Y": "mm", "Z": "mm", "Roll": "deg", "Pitch": "deg", "Yaw": "deg"}


@dataclass(frozen=True)
class Pose:
    """A rigid transform as a 4x4 matrix, row by row."""
    m: tuple[tuple[float, float, float, float], ...]

    @classmethod
    def of(cls, x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0) -> Pose:
        a, b, c = (math.radians(v) for v in (roll, pitch, yaw))
        ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
        # Rz(c) Ry(b) Rx(a)
        r = ((cc * cb, cc * sb * sa - sc * ca, cc * sb * ca + sc * sa),
             (sc * cb, sc * sb * sa + cc * ca, sc * sb * ca - cc * sa),
             (-sb, cb * sa, cb * ca))
        return cls(((*r[0], x), (*r[1], y), (*r[2], z), (0.0, 0.0, 0.0, 1.0)))

    def __matmul__(self, other: Pose) -> Pose:
        return Pose(tuple(tuple(sum(self.m[i][k] * other.m[k][j] for k in range(4)) for j in range(4)) for i in range(4)))

    def inverse(self) -> Pose:
        r = [[self.m[j][i] for j in range(3)] for i in range(3)]                     # the transpose
        t = [-sum(r[i][k] * self.m[k][3] for k in range(3)) for i in range(3)]
        return Pose(tuple((*r[i], t[i]) for i in range(3)) + ((0.0, 0.0, 0.0, 1.0),))

    @property
    def position(self) -> tuple[float, float, float]:
        return tuple(round(self.m[i][3], 6) for i in range(3))

    @property
    def heading(self) -> float:
        """The rotation about Z, in degrees (what a shuttle's Yaw is)."""
        return round(math.degrees(math.atan2(self.m[1][0], self.m[0][0])), 6)


IDENTITY = Pose.of()


def _env(envs: list[dict], key: str) -> dict:
    """The environment of the AAS named (idShort), identified (id) or of the asset (globalAssetId)
    ``key``, or of the AAS one of whose submodels has the id ``key``."""
    for env in envs:
        shell = env["assetAdministrationShells"][0]
        if key in (shell["idShort"], shell["id"], shell["assetInformation"].get("globalAssetId")) \
                or any(s.get("id") == key for s in env.get("submodels", [])):
            return env
    raise KeyError(f"no AAS {key}")


def coordinates(env: dict) -> dict[str, dict]:
    """The coordinates of an AAS, by name."""
    found = at(submodel(env, "Variables") or {}, "Measurements", "Coordinates")
    return {c["idShort"]: c for c in children(found)} if found else {}


def pose_of(coordinate: dict) -> Pose:
    value = lambda name: float((at(coordinate, name) or {}).get("value") or 0.0)          # noqa: E731
    return Pose.of(*(value(name) for name in VALUES))


def parent_of(coordinate: dict) -> tuple[str, str] | None:
    """What a coordinate is relative to: (the id of the submodel it is in, its name); None: a root."""
    ref = at(coordinate, "RelativeTo")
    keys = ((ref or {}).get("value") or {}).get("keys") or []
    if not keys:
        return None
    return keys[0]["value"], keys[-1]["value"]


def chain(envs: list[dict], aas: str, name: str) -> list[tuple[str, str]]:
    """The coordinate (``aas``, ``name``) and those it is relative to, up to the root."""
    env, found = _env(envs, aas), []
    while True:
        here = (env["assetAdministrationShells"][0]["idShort"], name)
        if here in found:
            raise ValueError(f"the coordinates are relative to each other in a circle: {found + [here]}")
        coordinate = coordinates(env).get(name)
        if coordinate is None:
            raise KeyError(f"{here[0]} has no coordinate {name}")
        found.append(here)
        parent = parent_of(coordinate)
        if parent is None:
            return found
        env, name = _env(envs, parent[0]), parent[1]


def where(envs: list[dict], aas: str, name: str) -> Pose:
    """The pose of the coordinate ``name`` of the AAS ``aas`` in the frame of its tree's root (the
    planar table's base)."""
    pose = IDENTITY
    for at_aas, at_name in chain(envs, aas, name):
        pose = pose_of(coordinates(_env(envs, at_aas))[at_name]) @ pose
    return pose


def relative(envs: list[dict], frame: tuple[str, str], point: tuple[str, str]) -> Pose:
    """The pose of ``point`` in the frame of ``frame``, both (AAS, coordinate): a module's point in
    the planar table's frame, say. Both must be in the same tree."""
    if chain(envs, *frame)[-1] != chain(envs, *point)[-1]:
        raise ValueError(f"{frame} and {point} are not in one tree of coordinates")
    return where(envs, *frame).inverse() @ where(envs, *point)


def place(env: dict, name: str, parent: tuple[str, str] | None, location) -> dict:
    """A copy of ``env`` with its coordinate ``name`` at ``location`` (with x, y, z, rx, ry, rz)
    relative to ``parent`` (the id of the AAS it is in and its name): how a module reports where it
    has been put."""
    env = copy.deepcopy(env)
    coordinate = coordinates(env)[name]
    for value, given in zip(VALUES, (location.x, location.y, location.z, location.rx, location.ry, location.rz)):
        at(coordinate, value)["value"] = repr(float(given))
    coordinate["value"] = [e for e in coordinate["value"] if e.get("idShort") != "RelativeTo"]
    if parent is not None:
        coordinate["value"].insert(0, {
            "idShort": "RelativeTo", "modelType": "ReferenceElement",
            "semanticId": {"type": "ExternalReference", "keys": [{"type": "GlobalReference", "value": RELATIVE_TO}]},
            "value": {"type": "ModelReference", "keys": [
                {"type": "Submodel", "value": f"{parent[0]}/submodels/Variables"},
                {"type": "SubmodelElementCollection", "value": "Measurements"},
                {"type": "SubmodelElementCollection", "value": "Coordinates"},
                {"type": "SubmodelElementCollection", "value": parent[1]}]}})
    return env


# A module's own frame and the table's axes (since 16 Dec 2026) ----------------------------------------------
#
# A module's spec gives its points and mounts in the module's own frame: the origin at its back left corner
# (seen from the module towards the table), X along its front to the right, Y towards the table, Z up. In
# the line's AASs every module's base has the table's axes (no rotation), at the corner of its footprint
# nearest the table's base (the least X and Y), and its points are translations from it: where a module
# stands only moves its coordinates. ``turn`` makes the one from the other for the side the module is on,
# so a module plugged in elsewhere gets its points from its spec again (deploy's register.py).

FACING = {"south": 0.0, "east": 90.0, "north": 180.0, "west": -90.0}
"""How far a module on each side of the table is turned from one on the south side (facing north, its own
axes the table's), in degrees counter-clockwise."""


def rpy(pose: Pose) -> tuple[float, float, float]:
    """The Roll, Pitch, Yaw (degrees) of a pose's rotation, Rz(Yaw) Ry(Pitch) Rx(Roll)."""
    m = pose.m
    pitch = math.asin(max(-1.0, min(1.0, -m[2][0])))
    if abs(m[2][0]) < 1.0 - 1e-9:
        roll, yaw = math.atan2(m[2][1], m[2][2]), math.atan2(m[1][0], m[0][0])
    else:                                                        # pitch +-90: the yaw taken as 0
        roll, yaw = math.atan2(-m[1][2], m[1][1]), 0.0
    return tuple(round(math.degrees(v), 6) + 0.0 for v in (roll, pitch, yaw))


def corner(facing: float, width: float, depth: float) -> tuple[float, float]:
    """Where the corner of a module's footprint nearest the table's base is, from the origin of its own
    frame, in the table's axes: the module ``width`` along its front and ``depth`` towards the table,
    turned by ``facing``."""
    turned = Pose.of(yaw=facing)
    points = [(turned @ Pose.of(u, v)).position for u in (0.0, width) for v in (0.0, depth)]
    return min(p[0] for p in points) + 0.0, min(p[1] for p in points) + 0.0


def to_table(location, facing: float, width: float, depth: float) -> Pose:
    """A pose in a module's own frame (with x, y, z, rx, ry, rz) as one relative to its base in the table's
    axes, the module turned by ``facing``: its place turns with the module, its rotation (a mount's Z down
    the stroke, say) is kept as it is, so every frame of a module has the table's axes unless its spec
    turns it."""
    cx, cy = corner(facing, width, depth)
    x, y, z = (Pose.of(yaw=facing) @ Pose.of(location.x, location.y, location.z)).position
    return Pose.of(x - cx, y - cy, z, location.rx, location.ry, location.rz)


def to_module(pose: Pose, facing: float, width: float, depth: float) -> Pose:
    """The inverse of ``to_table``: a pose relative to a module's base in the table's axes (a point measured
    on the table less the base, say) in the module's own frame, as its spec gives it."""
    cx, cy = corner(facing, width, depth)
    x, y, z = pose.position
    back = (Pose.of(yaw=-facing) @ Pose.of(x + cx, y + cy, z)).position
    return Pose.of(*back, *rpy(pose))


def turn(env: dict, facing: float, width: float, depth: float) -> dict:
    """A copy of a module's AAS whose coordinates relative to its ModuleBase, given in the module's own frame
    (as its spec has them), are given in the table's axes from the corner of its footprint instead, for the
    module turned by ``facing`` (``FACING``); the base itself is left as it is (``place`` it then, with no
    rotation); only their places turn, their rotations are kept. Coordinates relative to others (an end
    effector to its mount) are unchanged."""
    env = copy.deepcopy(env)
    variables = (submodel(env, "Variables") or {}).get("id")
    for coordinate in coordinates(env).values():
        parent = parent_of(coordinate)
        if parent is None or parent[1] != "ModuleBase" or parent[0] not in (variables, env["assetAdministrationShells"][0]["id"]):
            continue
        pose = pose_of(coordinate)
        x, y, z = pose.position
        roll, pitch, yaw = rpy(pose)
        turned = to_table(_Location(x, y, z, roll, pitch, yaw), facing, width, depth)
        for name, value in zip(VALUES, (*turned.position, *rpy(turned))):
            at(coordinate, name)["value"] = repr(round(value, 6) + 0.0)
    return env


@dataclass(frozen=True)
class _Location:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    rx: float = 0.0
    ry: float = 0.0
    rz: float = 0.0
