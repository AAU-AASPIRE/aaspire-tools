"""The planar table's AASs (H3; docs/locations-and-layout.md section 3).

The planar controller (``planar-controller/``) offers the table and every xbot over OPC UA the way
the lab's generated modules are laid out (``/Objects/<Module>``: Occupation, Module, Skills,
Equipment), in a namespace of its own. So each is described as a module, by the Describer that
describes a FORTE module, from a module spec made here:

- ``PlanarShuttle<N>AAS`` per xbot, a module of its own as in the controller (it is occupied, reset
  and started on its own). The shuttle is the xbot: the skill MoveToPosition(X, Y, Rz) in mm and
  degrees is its own, not a component's (no AAS of the xbot apart from the shuttle's); where the
  xbot is, is data (Equipment/Xbot/X, Y, Rz). It offers Transporting (its Capability Description),
  realized by MoveToPosition, to any pose on the table: its parameters mean TargetX, TargetY and
  TargetRz, so that the lab's agents bid with the shuttle as with a module. It is set down where it stands by
  its skill Land and lifted again by Levitate(Z): the capabilities Landing and Levitating, which a planner puts
  before and after a step that needs the shuttle down (a module's condition), so that nothing but the process
  graph says where a shuttle lands (plan D81). What they need and change is the type's (aas-model's
  PlanarShuttle): they need and set its state Landed, observed from the xbot's state.
- ``PlanarTable``, the table: its own commands (its Reset, Start, Stop, Abort and Clear reach the
  shuttles), whether the PMC is connected, and in its Hierarchical Structures the shuttles (each
  found by its asset id) and the flyways (co-managed, meaning Flyway). Its coordinates (ARSO 0.13)
  are the root of a line's: the table's base, and each flyway's centre relative to it (the layout a
  configurator draws); its Parameters the frame the flyways are in (Columns, Rows, FlywaySize), as
  the PMC is set up, and how the shuttles move (Speed, Acceleration, TurnSpeed, TurnAcceleration) with the
  formula a leg's expected time is quoted by (TravelTime, over the route graph's time ``Route``: the table's
  transport agent reads them and quotes with them). A shuttle's coordinate, its xbot, is relative to the table's base and follows
  the pose the controller measures (Equipment/Xbot/X, Y, Rz).

Nothing of it is FORTE's: no rule set and no record of a program. The errors are the module
rules' and the controller's own (planar/statemachines.py).

    profiles = describe_all(Table(columns=4, rows=3, holes=frozenset({(2, 1)}), shuttles=(1, 2, 3)))
    profiles = describe_all(read("opc.tcp://<controller>:4840/"))   # as the running controller shows it

``read`` takes the shuttles and the layout from the controller (its PMC's Columns, Rows, FlywaySize
and Holes, known once the PMC is connected), so the AAS follows the table when it changes.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re

from aas_model.constants import BASE_URL
from aas_pydantic.submodel_templates.nameplate import ModelNameOfProduct

from modgen.spec import Location, ModuleSpec, Parameter, Skill

from . import model, typed
from .authoring import put
from aas_model.submodel_templates.arso import parameters as settings
from aas_model.submodel_templates.arso import skills as arso
from aas_model.submodel_templates.capability_description import AUXILIARY_CAPABILITIES
from aas_model.submodel_templates.coordinates import Coordinates
from aas_model.submodel_templates.execution import SkillInvocation, TermValue, name_capability_terms
from aas_model.types import type_id
from aas_pydantic import Capability, Key, ModelReference
from .derive import Offer, Property
from .execution_form import skill_start
from .profile import (AID, CAPABILITIES, CAPABILITY, DATA, OPCUA_STATE_INTERVAL_S, SKILLS, SMC, Describer, capability_description,
                      coordinate, coordinate_ref, identity, mapping_configuration, meaning, path, prop, record_field_ref, sink,
                      source, text)

NAMESPACE = "urn:aau:smartproductionlab:planar"
TABLE = "PlanarTable"
FLYWAY = 240.0                     # mm, a flyway's side
# The controller's own reasons beside the module rules' (planar/statemachines.py, ErrorID).
ERRORS = {"Blocked": 20, "XbotFault": 21, "PmcError": 22, "MotionTimeout": 23, "ProcedureFailed": 24,
          "NotOnTable": 25, "AngleNotAllowed": 26, "PmcNotConnected": 27, "XbotNotDetected": 28,
          "XbotCrooked": 29, "MotionDeviated": 30, "LineLayoutInvalid": 31, "MastershipLost": 32, "ZoneClosed": 33,
          "ZonesInvalid": 34, "XbotLanded": 35}
# A leg's expected time: the route graph's time from dock to dock (``Route``: its moves at Speed and Acceleration,
# its turns at TurnSpeed and TurnAcceleration) with slack (the transport agent's learned factor stands for
# TravelSlack between two modules it has moved between).
TRAVEL_TIME = "Route * TravelSlack + TravelOverhead"
POSE = {"X": ("mm", 0.0, 10000.0, "Where to go along the table's X axis"),
        "Y": ("mm", 0.0, 10000.0, "Where to go along the table's Y axis"),
        "Rz": ("deg", -180.0, 180.0, "How the shuttle is to be turned about Z")}
HEIGHT = (0.5, 4.0, 1.0)           # mm: the least and the most a shuttle levitates, and where it does unless told (planar/driver.py)
# The capabilities that change how high a shuttle stands, and the skill that realizes each (D81).
HEIGHTS = {"Landing": "Land", "Levitating": "Levitate"}
SHUTTLE_TYPE = type_id("PlanarShuttle")
XBOT_STATE = "Equipment_Xbot_XbotState"


@dataclass(frozen=True)
class Table:
    """What the controller says about the table: its flyways (columns by rows, without the holes),
    the xbots it offers, and where its OPC UA server is."""
    columns: int
    rows: int
    shuttles: tuple[int, ...]
    holes: frozenset = frozenset()
    endpoint: str = "opc.tcp://localhost:4840/"
    namespace: int = 2                     # the index of NAMESPACE on that server
    flyway: float = FLYWAY                 # mm, a flyway's side
    # How the shuttles move, as the controller drives them (its defaults: 0.5 m/s, 2 m/s^2, 3 rad/s, 10 rad/s^2)
    speed: float = 500.0                   # mm/s
    accel: float = 2000.0                  # mm/s^2
    turn_speed: float = 171.9              # deg/s
    turn_accel: float = 573.0              # deg/s^2
    slack: float = 1.3                     # a leg takes the route graph's time this many times (live, 7 Dec: 1.16-1.31)
    overhead: float = 0.0                  # s more per leg
    travel_time: str = TRAVEL_TIME         # a leg's expected time (s), over Route and the parameters

    @property
    def flyways(self) -> list[tuple[int, int]]:
        return [(c, r) for r in range(self.rows) for c in range(self.columns) if (c, r) not in self.holes]


def shuttle(n: int) -> str:
    return f"PlanarShuttle{n}"


def asset(name: str) -> str:
    return f"{BASE_URL}/aas/{name}"


def spec(module: str, equipment: dict, skills: dict[str, Skill] | None = None) -> ModuleSpec:
    """A module spec of one of the controller's modules, for describing it only (nothing is
    generated from it): its AAS and its asset are both ``<module>``."""
    made = ModuleSpec.model_validate({
        "module": module, "project": module, "package": module.lower(), "opcua_root": f"/Objects/{module}",
        "targets": {"controller": {"io": "gpio"}}, "equipment": equipment,
        "aas": {"id_short": module, "global_asset_id": asset(module)}})
    # The controller names a skill's parameters like the xbot's pose (X, Y, Rz), which the
    # generator's rules forbid for a program it writes: given here past them.
    return made.model_copy(update={"skills": skills}) if skills else made


def shuttle_spec(n: int) -> ModuleSpec:
    pose = {name: {"type": "LREAL", "unit": unit} for name, (unit, *_) in POSE.items()}
    # The controller decides when a move has ended, not a condition or a time of the generator's:
    # the skill is made past the rule that it says one.
    move = Skill.model_construct(
        description="Move the shuttle to a pose on the table (in the table's frame); the controller finds the way "
                    "past the other shuttles, and the skill succeeds when the xbot has arrived",
        equipment="Xbot", command="Move",
        parameters={name: Parameter(unit=unit, minimum=low, maximum=high, default=0.0, description=about,
                                    meaning=f"Target{name}")
                    for name, (unit, low, high, about) in POSE.items()},
        results={name: name for name in POSE})
    land = Skill.model_construct(
        description="Set the shuttle down on the table where it stands, still switched on, so that what it carries rests on what "
                    "is under it; it moves again only once levitated", equipment="Xbot", command="Land")
    low, high, height = HEIGHT
    levitate = Skill.model_construct(
        description="Lift the shuttle off the table, or change its height", equipment="Xbot", command="Levitate",
        parameters={"Z": Parameter(unit="mm", minimum=low, maximum=high, default=height, description="How high it levitates")})
    return spec(shuttle(n), {"Xbot": {"kind": "PlanarXbot", "description": f"Xbot {n}: a mover of the planar table",
                                      "inputs": pose, "commands": {"Stop": {}, "Move": {}, "Land": {}, "Levitate": {}}}},
                {"MoveToPosition": move, "Land": land, "Levitate": levitate})


def table_spec() -> ModuleSpec:
    return spec(TABLE, {"PMC": {"kind": "PlanarMotorController", "description": "The Planar Motor controller of the table",
                                "inputs": {"Connected": {"type": "BOOL"}}, "commands": {"Idle": {}}}})


class PlanarDescriber(Describer):
    """The Describer, for a module of the planar controller."""

    start_answers_run = False                  # the controller answers a Start at once; the move shows in State

    def __init__(self, spec: ModuleSpec, table: Table, designation: str):
        super().__init__(spec, "controller", None, None, None, table.endpoint)
        self.table = table
        # The shuttle is its xbot, and the table its PMC: their skills are their own, not a component's.
        self.components = []
        self.namespace = table.namespace
        self.derive = False                    # no capabilities derived from a program
        self.designation = designation
        if "Land" in spec.skills:              # a shuttle: what its xbot is doing, in the PMC's words (XBOT_LANDED)
            self.property(XBOT_STATE, "/Equipment/Xbot/XbotState", "WSTRING", "The xbot's state")

    def argument(self, n: int, name: str, out: bool = False) -> str:
        """The controller names a method's arguments by what they are (Session, X, Accepted, ...)."""
        return name

    def skill(self, name: str) -> model.ModuleSkill:
        made = super().skill(name)
        made.Conditions = made.Duration = made.Timeout = None   # the controller decides when a move has ended
        # An Operation's variables need names of their own (AASd-022): the results, where the move
        # ended, are Reached<X>; they show the controller's Results/<X> all the same (their meaning).
        for operation in made.Start.SkillOperation.values():
            for variable in operation.output_variable:
                if variable.id_short in POSE:
                    variable.id_short = f"Reached{variable.id_short}"
        return made

    def capabilities(self) -> tuple[model.ModuleCapabilityDescription | None, dict]:
        """A shuttle offers Transporting, realized by MoveToPosition, to any pose on the table (no
        program to derive it from: it is the controller's); and Receiving and Releasing a container,
        one at a time, which no skill realizes: they change only what the shuttle has in its custody.
        Beside what it offers, Landing and Levitating (``height``). It has no components."""
        if "MoveToPosition" not in self.spec.skills:
            return None, {}
        reach = {"X": (0.0, self.table.columns * self.table.flyway), "Y": (0.0, self.table.rows * self.table.flyway),
                 "Rz": POSE["Rz"][1:3]}
        skills = f"{identity(self.spec)[1]}/submodels/Skills"
        offer = Offer(meaning("Transporting"), f"{skills}/MoveToPosition", True,
                      [Property(meaning(f"Target{name}"), POSE[name][0], str(low), str(high)) for name, (low, high) in reach.items()],
                      [("Submodel", skills), ("SubmodelElementCollection", "MoveToPosition")])
        custody = [Offer(meaning("Receiving"), "", True, [Property(meaning("Capacity"), value=1.0)]),
                   Offer(meaning("Releasing"), "", True)]
        from .execution_form import Execution
        self.written = Execution(frozenset(), identity(self.spec)[1])        # Holding and Occupancy are declared in the shuttle's AAS
        description = capability_description([offer, *custody], {}, execution=self.written)
        description.CapabilitySet[AUXILIARY_CAPABILITIES] = model.ModuleCapabilitySet(
            id_short=AUXILIARY_CAPABILITIES, CapabilityContainer={name: self.height(name, skill) for name, skill in HEIGHTS.items()})
        return description, {}

    def height(self, name: str, skill: str) -> model.ModuleCapabilityContainer:
        """Landing or Levitating, realized by ``skill``: what it needs and changes as the type has it, called for the task the
        shuttle serves."""
        at = lambda *steps: path(CAPABILITIES, (SMC, AUXILIARY_CAPABILITIES), (SMC, name), *steps)                 # noqa: E731
        start = lambda v: ModelReference(key=(*skill_start(skill), Key(type_="Property", value=v)))                # noqa: E731
        made = model.ModuleCapabilityContainer(
            id_short=name,
            Capability=Capability(id_short="Capability", semantic_id=CAPABILITY, supplemental_semantic_ids=[meaning(name)],
                                  display_name={"en": name}, description=f"{name}, realized by {skill}"),
            CapabilityRelations=model.ModuleCapabilityRelations(
                id_short="CapabilityRelations",
                CapabilityRealizedBy={"RealizedBy": model.RealizedBySkill(id_short="RealizedBy", first=at(("Capability", "Capability")),
                                                                          second=path(SKILLS, (SMC, skill)))}))
        typed.give(made, (name, typed.auxiliary(SHUTTLE_TYPE)[name]), None, AUXILIARY_CAPABILITIES, placed=True)
        height = [(start("Z"), TermValue(value=text(HEIGHT[2]), value_type="xs:double"))] if "Z" in self.spec.skills[skill].parameters else []
        made.CapabilityRelations.SkillInvocation = SkillInvocation.of(
            [(start("Session"), at((SMC, "SubjectSet"), (SMC, "Task"))), *height], error_code=start("ErrorID"))
        name_capability_terms(made.CapabilityRelations, made.SubjectSet)
        return made

    def mappings(self):
        """Besides a module's: whether the shuttle is set down, as the PMC reads it, kept in the state store."""
        made = super().mappings()
        if XBOT_STATE in self.properties:
            state = path(AID, (SMC, "interface_opcua"), (SMC, "InteractionMetadata"), (SMC, "properties"), (SMC, XBOT_STATE))
            made.MappingConfigurations.value.append(mapping_configuration(
                id_short="Landed", sources=[source("XbotState", state, interval=OPCUA_STATE_INTERVAL_S)],
                sinks=[sink("Landed", path(DATA, (SMC, "Knowledge"), (SMC, "Landed")))],
                transformation=("-- Whether the shuttle is set down on the table, as the PMC reads it\n"
                                "function aimc_main(sources)\n    return { Landed = sources.XbotState == \"XBOT_LANDED\" }\nend\n")))
        return made

    def errors(self, held: arso.Errors) -> None:
        super().errors(held)
        for name, code in ERRORS.items():
            put(held.SkillError, name, arso.SkillError(**prop(code, "xs:integer")))

    def build(self):
        built = super().build()
        module = built[0][0]
        module.skills.RuleSet = None
        module.nameplate.ModelNameOfProduct = ModelNameOfProduct(value={"en": self.designation})
        if XBOT_STATE in self.properties:
            module.variables.Knowledge.variable["Landed"] = typed.knowledge(SHUTTLE_TYPE)["Landed"]
        return built


def flyway(column: int, row: int) -> model.LocatedNode:
    """A flyway, a part of the table (its coordinate is in the table's Operational Data)."""
    return model.LocatedNode(id_short=f"Flyway_{column}_{row}", entity_type="CoManagedEntity", global_asset_id="",
                             supplemental_semantic_ids=[meaning("Flyway")],
                             description=f"Flyway in column {column}, row {row}")


def table_coordinates(table: Table) -> Coordinates:
    """The table's base, the root of a line's coordinates, and each flyway's centre
    relative to it."""
    base = coordinate_ref("TableBase")
    found = {"TableBase": coordinate("TableBase", "TableBase",
                                     description="The corner of the table the shuttles' positions are measured from")}
    for column, row in table.flyways:
        name = f"Flyway_{column}_{row}"
        found[name] = coordinate(name, "Flyway", Location(x=(column + 0.5) * table.flyway, y=(row + 0.5) * table.flyway),
                                 base, description=f"The centre of the flyway in column {column}, row {row}")
    return Coordinates(coordinate=found)


def table_parameters(table: Table) -> settings.Parameters:
    """The table's frame as its PMC is set up: columns by rows of flyway positions, and the flyways'
    size. Only Planar Motor's tool changes it; the AAS has it from the controller, and nothing writes
    it back. Which positions hold a flyway, the flyways' coordinates say. Then how the shuttles move and
    the formula a leg's time is quoted by (the table's transport agent reads them)."""
    def entry(name: str, value, value_type: str, unit: str, description: str) -> settings.ParameterEntry:
        return settings.ParameterEntry(id_short=name, description=description, Unit=settings.Unit(value=unit) if unit else None,
                                       Value=settings.Value(value=text(value), value_type=value_type))
    entries = [entry("Columns", table.columns, "xs:int", "", "Flyway positions along the table's X axis (a position may hold none)"),
               entry("Rows", table.rows, "xs:int", "", "Flyway positions along the table's Y axis (a position may hold none)"),
               entry("FlywaySize", table.flyway, "xs:double", "mm", "A flyway's side"),
               entry("Speed", table.speed, "xs:double", "mm/s", "A shuttle's speed along a straight move"),
               entry("Acceleration", table.accel, "xs:double", "mm/s^2", "A shuttle's acceleration and braking"),
               entry("TurnSpeed", table.turn_speed, "xs:double", "deg/s", "A shuttle's speed turning about Z"),
               entry("TurnAcceleration", table.turn_accel, "xs:double", "deg/s^2", "A shuttle's acceleration turning"),
               entry("TravelSlack", table.slack, "xs:double", "", "A leg takes the route graph's time this many times "
                     "(the transport agent learns it for each two modules from its legs)"),
               entry("TravelOverhead", table.overhead, "xs:double", "s", "Seconds more per leg"),
               entry("TravelTime", table.travel_time, "xs:string", "s", "A leg's expected time, a formula over Route "
                     "(the route graph's seconds from dock to dock, its moves and turns) and these parameters")]
    return settings.Parameters(id_short="Parameters", ParameterEntry={e.id_short: e for e in entries})


# Where a shuttle holds the container it carries, above the table's surface: the face the container stands on in its nest.
# Not measured yet: what the filling module's spec implies (its needle's origin 100 mm up, the nest 70 mm along the
# axis), as the old module constant NestPosition of 70 mm was the same placeholder.
MOUNT_Z = 30.0


def shuttle_coordinates(table_aas: str) -> Coordinates:
    """The xbot, relative to the table's base (``table_aas``: the table's AAS id): its X, Y and
    Yaw are the fields of the pose the controller measures (Measurements/Xbot); and the mount, where it
    holds what it carries, ``MOUNT_Z`` above it (D39, D40: a module's nest position follows from it)."""
    pose = {value: record_field_ref("Measurements", "Xbot", f"Xbot_{signal}")
            for value, signal in (("X", "X"), ("Y", "Y"), ("Yaw", "Rz"))}
    return Coordinates(coordinate={
        "Xbot": coordinate("Xbot", "Mover", None, coordinate_ref("TableBase", table_aas), pose,
                           description="Where the xbot is on the table"),
        "Mount": coordinate("Mount", "Mount", Location(z=MOUNT_Z), coordinate_ref("Xbot"),
                            description="Where the shuttle holds the container it carries: the face it stands on")})


def describe_all(table: Table) -> list[dict]:
    """The profiles of the table (the first), then of each shuttle and its xbot."""
    built = PlanarDescriber(table_spec(), table, "Planar table (Planar Motor), through the planar controller").build()
    module = built[0][0]
    module.variables.Measurements.value["Coordinates"] = table_coordinates(table)
    module.parameters = table_parameters(table)
    nodes = module.hierarchical_structures.EntryNode.Node
    for n in table.shuttles:
        nodes[shuttle(n)] = model.LocatedNode(id_short=shuttle(n), entity_type="SelfManagedEntity",
                                              global_asset_id=asset(shuttle(n)),
                                              description=f"Shuttle {n}: an xbot, occupied and moved on its own")
    for column, row in table.flyways:
        nodes[f"Flyway_{column}_{row}"] = flyway(column, row)
    for n in table.shuttles:
        made = PlanarDescriber(shuttle_spec(n), table, f"Shuttle {n} of the planar table (an xbot)").build()
        made[0][0].variables.Measurements.value["Coordinates"] = shuttle_coordinates(module.id)
        built += made
    return [model.profile(found, global_asset_id=asset_id) for found, asset_id in built]


def holes(text: str) -> frozenset:
    """Flyways as the controller lists them: "<column>,<row>" apart by spaces."""
    return frozenset(tuple(int(v) for v in pair.split(",")) for pair in text.split())


class NotShown(RuntimeError):
    """The controller does not show what the table's AAS needs."""


async def _read(endpoint: str, timeout: float) -> Table:
    from asyncua import Client, ua
    async with Client(url=endpoint, timeout=timeout) as client:
        ns = await client.get_namespace_index(NAMESPACE)
        names = [(await child.read_browse_name()).Name for child in await client.nodes.objects.get_children()]
        shuttles = tuple(sorted(int(n[len("PlanarShuttle"):]) for n in names if re.fullmatch(r"PlanarShuttle\d+", n)))
        found = {}
        for name in ("Columns", "Rows", "FlywaySize", "Holes"):
            try:
                node = await client.nodes.objects.get_child([f"{ns}:{TABLE}", f"{ns}:Equipment", f"{ns}:PMC", f"{ns}:{name}"])
                found[name] = await node.read_value()
            except ua.UaError:
                raise NotShown(f"{endpoint} shows no {name} of the table's layout (a planar controller from before 28 Oct)") from None
    if not found["Columns"]:
        raise NotShown(f"{endpoint} knows no layout yet: its PMC has not been connected (Reset the table)")
    return Table(found["Columns"], found["Rows"], shuttles, holes(found["Holes"]), endpoint, ns, found["FlywaySize"])


def read(endpoint: str, timeout: float = 10.0) -> Table:
    """The table as the controller at ``endpoint`` shows it: its layout and the shuttles it offers."""
    return asyncio.run(_read(endpoint, timeout))
