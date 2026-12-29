"""A module's AAS in the structure of the resource ontology (ARSO), from its module spec and, when
read, what runs on it.

``describe`` fills a ``Module``, and ``describe_all`` also a ``Component`` for every
part of the module that has skills; ``model.profile`` turns each into the profile it is registered
with (its AASX file, ``modreg.aasx``), ``model.environment`` into the AAS.

- **Asset Interfaces Description**: the OPC UA server; every method as an action (browse path,
  arguments in call order) and every published variable as a property.
- **Skills**: what the module offers. A skill is its commands (Start, Stop, Abort, Reset): each
  holds the action that calls it, its Operation (the session and the parameters in; whether it was
  accepted, why not and the results out) and, for a module level skill, the steps it runs. A step
  refers to the skill it runs and says what is connected to that skill's variables: a constant, or
  a variable of the command's own Operation. The primitives are in the AAS of the component they
  move; one without a component is the module's own.
- **Module**: the module's own commands in the same shape: Occupy, Release and its state machine.
  What it runs while resetting and stopping are the steps of Reset and Stop.
- **Variables** (aas-model's) with the mapping that feeds them (Asset Interfaces Mapping
  Configuration): module state, occupation, skill and step states, parameters and results,
  equipment inputs, as decimal data points. A data point means what the Operation variable it shows
  means (that id is its supplemental semantic id); nothing in Skills refers to it. In
  ``Measurements/Coordinates``: where the module, its mounts, end effectors and points are.
- **Hierarchical Structures**: the components, each with an AAS of its own, found by its asset id.
- **Skills** also say which rule set the program is built by (RuleSet) and, per module level
  skill, that the program carries it out (Deployment Built).

What was built is not part of the AAS (ARSO 0.10): ``describe_with_record`` also gives the
integrator's record, a Control Configuration submodel kept outside the AAS: spec, target and
program digest, which block of the program each skill and each step is (Instances), and from a
module that was read the synchronisation state, the differences and the type hashes.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from types import SimpleNamespace

from aas_model.constants import AID_WOT_NAME, BASE_URL, LAB
from aas_model.json_schema_aid import datapoint_from_schema
from aas_model.resource_template.references import OPCUA_STATE_INTERVAL_S, series_segment_ref
from aas_model.submodel_templates import (
    Aimc, AimcMappingConfigurations, DmpActionInput, DmpActionOutput, DmpProperty, OpcuaAction,
    DmpProperties, OpcuaActions, ReadOnly, Synchronous, UavComponentOf,
)
from aas_model.submodel_templates.aid import OpcuaForm
from aas_pydantic import Capability, Key, ModelReference, Property, Qualifier, ReferenceElement
from aas_pydantic.submodel_templates import asset_interfaces_description as wot
from aas_pydantic.submodel_templates import capability_description as cd
from aas_pydantic.submodel_templates.hierarchical_structures import ArcheType
from aas_pydantic.submodel_templates.nameplate import ModelNameOfProduct, SerialNumber

from modgen.library import q
from modgen.module import parameter_port
from modgen.spec import (AllOf, always, AnyOf, Capability as CapabilitySpec, CapabilityProperty, Decision, ModuleSpec, Parallel,
                         Parameter, Step, ms, walk)
from modgen.timing import expected as expected_duration
from modpy.images import IMAGE_NO, image_path
from modsync.compare import Drift, expected, expected_values
from modsync.device import Snapshot, literal

from modgen import binding

from . import model, typed
from .conditions import skill_conditions
from .authoring import (
    delegated, mapping_configuration, operation_log, put, record_field, response_sink, response_source, sink, source,
    time_series,
)
from .derive import Offer, local, offers as derived_offers
from .projection import project
from aas_model.submodel_templates.aid.bindings.http import DmpHttpInterface, HttpForm
from aas_model.submodel_templates.arso import control_configuration as cc, skills as arso
from aas_model.submodel_templates.control_component_instance import OptionalVariable
from aas_model.submodel_templates.coordinates import (
    CoordinateRelativeTo, CoordinateSource, Coordinates, CoordinatePitch, CoordinateRoll, CoordinateX, CoordinateY,
    CoordinateYaw, CoordinateZ, RelativeCoordinate,
)
from aas_model.submodel_templates.variables import LogGroup, MeasurementsGroup, StateGroup, Variables
from .lab import nameplate
from .model import Component, Module

AID = "{aas_id}/submodels/AssetInterfacesDescription"
SKILLS = "{aas_id}/submodels/Skills"
STRUCTURE = "{aas_id}/submodels/HierarchicalStructures"
DATA = "{aas_id}/submodels/Variables"
CAPABILITIES = "{aas_id}/submodels/CapabilityDescription"
# IDTA 02020: the Capability element and its role qualifier.
CAPABILITY = "https://admin-shell.io/idta/CapabilityDescription/Capability/1/0"
OFFERED = "https://admin-shell.io/idta/CapabilityDescription/CapabilityRoleQualifier/Offered/1/0"
OFFERED_SET = "OfferedCapabilities"
SMC = "SubmodelElementCollection"
# The value type of a state variable of a signal's IEC type (a signal the vocabulary does not type).
VALUE_TYPES = {"BOOL": "boolean", "LREAL": "number"}
XSD = {"BOOL": "xs:boolean", "LREAL": "xs:double", "INT": "xs:short", "DINT": "xs:int", "UINT": "xs:unsignedShort",
       "UDINT": "xs:unsignedInt", "USINT": "xs:unsignedByte", "WSTRING": "xs:string"}
JSON = {"BOOL": "boolean", "LREAL": "number", "WSTRING": "string"}       # everything else is an integer
RUN_TIMEOUT = "PT15M"     # the longest a skill's Start is waited for: BaSyx's limit for a delegated Operation, FORTE's own
SKILL_STATES = "0 Idle, 1 Running, 2 Stopping, 3 Succeeded, 4 Failed, 5 Aborted"
MODULE_STATES = "1 Clearing, 2 Stopped, 3 Starting, 4 Idle, 6 Execute, 7 Stopping, 8 Aborting, 9 Aborted, 15 Resetting"
ERROR_CODES = {"PreconditionViolated": 1, "InvariantViolated": 2, "Timeout": 3, "NotReady": 4, "NotPermitted": 5,
               "Busy": 6, "Interrupted": 7, "OutOfRange": 8, "WrongMode": 9}
# A combined module's skills are carried out by other modules, which can be out of reach (modgen.members).
MEMBER_ERRORS = {"ConnectionLost": 10}
# The concepts of the two values every resource of the lab has.
MODULE_STATE = "https://w3id.org/2026/apex/semantic/state/operational"
# The rules a generated module is built by (docs/module-rules.md); 2 adds parallel blocks and decisions to 1.
RULES = f"{BASE_URL}/rules/module/2"
OCCUPIED = "https://w3id.org/2026/apex/semantic/state/occupied"
# The PackML unit mode the module is in (ISA-TR88.00.02): a client's Start is refused outside a skill's modes.
UNIT_MODE = "https://w3id.org/2026/apex/semantic/state/mode"
UNIT_MODES = "1 Production, 2 Maintenance, 3 Manual"
# The module's state and unit mode are written to their series by name, in capitals, as aas-model's
# modules write theirs ("EXECUTE"): readable in the series, and the same for every resource (the BT's
# Operational is "execute"). The module itself publishes the number (PackTags' StateCurrent and
# UnitModeCurrent numbering); the mapping names it, an unknown number written as it is.
PACKML_STATE_NAMES = {0: "UNDEFINED", 1: "CLEARING", 2: "STOPPED", 3: "STARTING", 4: "IDLE", 5: "SUSPENDED",
                      6: "EXECUTE", 7: "STOPPING", 8: "ABORTING", 9: "ABORTED", 10: "HOLDING", 11: "HELD",
                      12: "UNHOLDING", 13: "SUSPENDING", 14: "UNSUSPENDING", 15: "RESETTING", 16: "COMPLETING",
                      17: "COMPLETE"}
UNIT_MODE_NAMES = {0: "INVALID", 1: "PRODUCTION", 2: "MAINTENANCE", 3: "MANUAL"}
# A series' InfluxDB measurement is its group and name (``state_<skill>``), but the module's own: its state
# and mode are strings since 17 Dec, and InfluxDB keeps a field's type per measurement, so they are written
# to a measurement of their own (as aas-model's modules write ``module_state``), not beside the numbers
# of ``state_module`` that modules registered before still write.
MEASUREMENTS = {("State", "Module"): "module_state"}
# What a skill can be told: a command means the same on every skill (ontology/Vocabulary/commands.ttl).
COMMAND = f"{BASE_URL}/skill"
# The variables of the skill protocol (the session, the answer), not parameters of the skill: the
# planner, the skill editor and the projection tell them apart by this id. aas-model gave it to every
# Operation variable until its variables became plain Properties; here it is stated where it holds.
PROTOCOL_VARIABLE = f"{BASE_URL}/ControlComponent/Skill/OperationVariable/1/0"


def text(value) -> str:
    """A value as the AAS writes it."""
    return str(value).lower() if isinstance(value, bool) else str(value)


def constant(written: str) -> float | str:
    """A value a skill sets (a constant of one of its steps, as the derivation reads it): the number it
    is, if it reads as one, so that the capability states it as a number; else its text."""
    try:
        return float(written)
    except ValueError:
        return written


def prop(value, value_type: str = "xs:string", description: str = "") -> dict:
    """A Property as the content of the field it goes into: the class aas-model's generator made for
    that field adds its semantic id (its description is the one given here)."""
    return {"value": text(value), "value_type": value_type, "description": description}


def ref(value: ModelReference) -> dict:
    """A ReferenceElement as the content of the field it goes into (see ``prop``)."""
    return {"value": value}


def path(submodel: str, *steps: tuple[str, str]) -> ModelReference:
    return ModelReference(key=(Key(type_="Submodel", value=submodel), *(Key(type_=t, value=v) for t, v in steps)))


def affordance(kind: str, key: str, *inside: str) -> ModelReference:
    """An action or a property of the OPC UA interface, or a part of it (an action's ``input``)."""
    return path(AID, (SMC, "interface_opcua"), (SMC, "InteractionMetadata"), (SMC, kind), (SMC, key),
                *((SMC, part) for part in inside))


def skill_id(name: str) -> str:
    return f"{model.SKILL}/{name}"


def meaning(name: str, given: str | None = None) -> str:
    """What a capability or capability property means: the spec's IRI, else the lab's."""
    return given or f"{BASE_URL}/semantics/{name}"


COORDINATES = ((SMC, "Measurements"), (SMC, "Coordinates"))
# The module's own state, a series of its own.
MODULE_STATE_POINTS = ("PackMLState", "PackMLMode", "OccupationState")
# How the DMP writes a group's rows (the segment's WriteMode): a measurement is sampled while the
# equipment moves, so its points are batched and a lost one does not hold up the next; a state
# change (a skill's run, the module's state) waits for InfluxDB to acknowledge it.
WRITE_MODE = {"Measurements": "Asynchronous"}
# What a series holds, by its name, else by its group.
SERIES_ABOUT = {
    "Module": "The module's PackML state, its unit mode and its occupation, as they change",
    "Procedures": "The steps of the module's procedures (resetting, stopping): their state and error, as they run",
    "State": "A run of the skill {series}: its state, error, parameters and results, and those of its steps",
    "Measurements": "The inputs of {series}, as they change",
}


def series_of(spec: ModuleSpec, name: str) -> tuple[str, str]:
    """Where the value a module publishes as ``name`` is kept: the group of its Variables and the time
    series in it. A series holds what changes together: the module's state, mode and occupation (State/Module),
    one skill's run with its steps (State/<Skill>), the procedures' (State/Procedures), and one item of
    equipment's inputs (Measurements/<Item>)."""
    if name in MODULE_STATE_POINTS:
        return "State", "Module"
    for item, eq in spec.equipment.items():
        if name.startswith(f"{item}_") and name[len(item) + 1:] in eq.inputs:
            return "Measurements", item
    if name.startswith("Procedure_"):
        return "State", "Procedures"
    return "State", name.split("_", 1)[0]


def record_field_ref(group: str, series: str, name: str, aas_id: str | None = None) -> ModelReference:
    """The field ``name`` of the series ``group/series`` of the Variables of this AAS (``aas_id`` None)
    or of the AAS ``aas_id``: where a value is found in the time series database."""
    return path(DATA if aas_id is None else f"{aas_id}/submodels/Variables", (SMC, group), (SMC, series),
                (SMC, "Metadata"), (SMC, "Record"), ("Property", name))


def field_ref(spec: ModuleSpec, name: str, aas_id: str | None = None) -> ModelReference:
    """The record field of the value the module publishes as ``name``, from this AAS (``aas_id``
    None) or from the AAS ``aas_id`` (a component's, naming the module's)."""
    return record_field_ref(*series_of(spec, name), name, aas_id)


def coordinate_ref(name: str, aas_id: str | None = None) -> ModelReference:
    """The coordinate ``name`` of this AAS (``aas_id`` None) or of the AAS ``aas_id``."""
    return path(DATA if aas_id is None else f"{aas_id}/submodels/Variables", *COORDINATES, (SMC, name))


def coordinate(name: str, meant: str | None = None, location=None, relative_to: ModelReference | None = None,
               sources: dict[str, ModelReference] | None = None, description: str = "") -> RelativeCoordinate:
    """A coordinate: ``location`` (x, y, z, rx, ry, rz; none: zero) relative to ``relative_to`` (none:
    a root, or not placed yet), in mm and degrees; ``meant`` a meaning of the vocabulary; ``sources``
    the record field each moving value is (``{"Z": <Measurements/LinearAxis/.../LinearAxis_ActualPosition>}``)."""
    given = [float(getattr(location, a, 0.0)) if location is not None else 0.0 for a in ("x", "y", "z", "rx", "ry", "rz")]
    made = RelativeCoordinate(
        id_short=name, description=description, supplemental_semantic_ids=[meaning(meant)] if meant else [],
        X=CoordinateX(value=text(given[0])), Y=CoordinateY(value=text(given[1])), Z=CoordinateZ(value=text(given[2])),
        Roll=CoordinateRoll(value=text(given[3])), Pitch=CoordinatePitch(value=text(given[4])),
        Yaw=CoordinateYaw(value=text(given[5])))
    if relative_to is not None:
        made.RelativeTo = CoordinateRelativeTo(value=relative_to)
    for value, field in (sources or {}).items():
        made.source[f"{value}Source"] = CoordinateSource(id_short=f"{value}Source", value=field)
    return made


def capability_path(name: str) -> ModelReference:
    return path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, name), ("Capability", "Capability"))


def schema(parameters: dict[str, Parameter], argument=None) -> dict:
    """The arguments of a method as a JSON Schema object, in call order (the session first), named
    as the server names them (``argument``, by default as FORTE does); what each one is, is its title."""
    argument = argument or forte_argument
    fields = {argument(1, "Session"): {"type": "string", "title": "Session", "description": "Occupation session of the caller"}}
    for i, (name, pr) in enumerate(parameters.items(), 2):
        field = {"type": "number", "title": name, "description": pr.description or f"Parameter {name}", "default": pr.default}
        field.update({k: v for k, v in (("minimum", pr.minimum), ("maximum", pr.maximum)) if v is not None})
        fields[argument(i, name)] = field
    return {"type": "object", "properties": fields}


def answer(argument=None, results: dict[str, str] | None = None) -> dict:
    """What every method answers: whether the command was accepted, and why not (or why its run
    failed); a skill's Start also its results (name -> IEC type), in that order."""
    argument = argument or forte_argument
    return {"type": "object", "properties": {
        argument(1, "Accepted", True): {"type": "boolean", "title": "Accepted"},
        argument(2, "ErrorID", True): {"type": "integer", "title": "ErrorID", "minimum": 0, "maximum": 65535},
        **{argument(i, r, True): {"type": JSON.get(t, "integer"), "title": r}
           for i, (r, t) in enumerate((results or {}).items(), 3)}}}


def forte_argument(n: int, name: str, out: bool = False) -> str:
    """The name of a method's ``n``th input (or output) argument, ``name``. FORTE's OPC UA server
    names them after the data ports of the SERVER block that serves the method: an input after the
    block's output that receives it (RD_1, RD_2, ...), an output after the block's input that sends it
    (SD_1, SD_2, ...). The DMP calls a method with its arguments by name."""
    return f"{'SD' if out else 'RD'}_{n}"


def block_type(spec: ModuleSpec, skill: str) -> str:
    """The function block type of a skill primitive, as modgen names it."""
    return f"{spec.package}::SK_{skill}"


def signal_concept(item: str | None, signal: str) -> str:
    """What the data point of an item's signal is (its concept): what a signal no vocabulary term means is meant by."""
    return f"{BASE_URL}/variables/{item}/{signal}"


FORMULA_NAME = re.compile(r"(?<![0-9A-Za-z_.$])[A-Za-z_][A-Za-z0-9_]*")


def ending(name: str, decl) -> dict:
    """How a primitive ends (ARSO 0.15): the ``Duration`` it runs where a time ends it (the spec's ``after``: a number of seconds,
    or a formula over its parameters, whose Arguments are the inputs of its Start Operation), else the ``Timeout`` its Postcondition
    has (the spec's ``timeout``, in seconds). Both in the execution model's form of a Duration."""
    from aas_model.submodel_templates.execution import ExecutionDuration, FormulaOperand, TermValue, formula_fields
    from aas_model.submodel_templates.skills import SkillTimeout

    def seconds(value: float) -> TermValue:
        return TermValue(value=repr(float(value)), value_type="xs:double")

    if decl.postcondition is None and decl.after is not None:
        after = decl.after
        try:
            return {"Duration": ExecutionDuration(Value=seconds(float(after)))}
        except (TypeError, ValueError):
            pass
        names = dict.fromkeys(n for n in FORMULA_NAME.findall(str(after)) if n not in ("pi", "min", "max", "sqrt"))
        start = (Key(type_="Submodel", value=SKILLS), Key(type_=SMC, value=name), Key(type_=SMC, value="Start"),
                 Key(type_="Operation", value="Start"))
        return {"Duration": ExecutionDuration(**formula_fields(FormulaOperand.of(str(after), **{
            n: ModelReference(key=(*start, Key(type_="Property", value=n))) for n in names}).typed(unit="s")))}
    if decl.postcondition is not None and decl.timeout:
        return {"Timeout": SkillTimeout(Value=seconds(ms(decl.timeout) / 1000))}
    return {}


MODULE_METHODS = ["Reset", "Start", "Stop", "Abort", "Clear"]


def identity(spec: ModuleSpec) -> tuple[str, str, str]:
    """(idShort, id, globalAssetId) of the module's shell. The asset is named as its AAS, as aas-model names every
    resource: so a line's node, which names an asset, finds the module however it was described (22 Dec 2026)."""
    id_short = spec.aas.id_short or f"{spec.module}Module"
    aas_id = spec.aas.id or f"{BASE_URL}/aas/{id_short}"
    return id_short, aas_id, spec.aas.global_asset_id or aas_id


def browse_path(spec: ModuleSpec, path: str, namespace: int = 1) -> str:
    """OPC UA RelativePath text of a node below the module's root (FORTE's nodes are in namespace 1)."""
    parts = [p for p in spec.opcua_root.split("/") if p][1:] + [p for p in path.split("/") if p]
    return "/0:Objects" + "".join(f"/{namespace}:{p}" for p in parts)


def current(port: str, pr: Parameter, snap: Snapshot | None):
    """The parameter's value on the module if it was read, else the spec's default."""
    read = snap.values.get(port) if snap else None
    value = pr.default if read is None else literal(read)
    return bool(value) if pr.type == "BOOL" else float(value) if pr.type == "LREAL" else int(value)


def component_identity(spec: ModuleSpec, item: str) -> tuple[str, str, str, str]:
    """(idShort, id, globalAssetId, assetType) of the AAS of a component: named after the module and
    the item, of the kind every component like it shares."""
    name = f"{spec.module}{item}"
    return (name, f"{BASE_URL}/aas/{name}", f"{BASE_URL}/aas/{name}",
            f"{model.RESOURCE}/Component/{spec.equipment[item].kind or item}")


def result_input(spec: ModuleSpec, skill: str, result: str):
    """The equipment input behind a skill's result (its type and unit); a composite's result is
    the result of one of its execute steps, or a formula: an LREAL in the unit the vocabulary gives
    the property it is named after (ContentVolume: mL)."""
    if skill in spec.composites:
        source = spec.composites[skill].results[result]
        if binding.kind(source, spec.composites[skill].parameters) == "formula":
            from .capabilities import vocabulary

            return SimpleNamespace(type="LREAL", unit=vocabulary().unit(result))
        step_name, _, inner = source.partition(".")
        step = next(s for s in walk(spec.composites[skill].execute) if s.name == step_name)
        return result_input(spec, step.skill, inner)
    return spec.result(skill, result)


def judgements(spec: ModuleSpec, composite: str) -> dict[str, tuple[str, str, str]]:
    """What a composite judges the product to be (D79 (1)): a property its steps' capabilities judge (``Vocabulary.judged``), where
    the composite has a Boolean result named after the value a good product gets: property -> (that result, the value where it is
    true, the value where it is false), e.g. InspectionResult -> (Passed, Passed, Failed). The device answers the Boolean; its
    mapping gives the property's value beside it, which the capability's outcomes are told apart by."""
    from .capabilities import vocabulary
    voc, found = vocabulary(), {}
    for step in always(spec.composites[composite].execute):
        realized = voc.realized(step.skill)
        for prop, (good, bad) in (voc.judged(realized) if realized else {}).items():
            if good in spec.composites[composite].results and result_input(spec, composite, good).type == "BOOL":
                found.setdefault(prop, (good, good, bad))
    return found


def program_digest(spec: ModuleSpec, target: str) -> str:
    """SHA-256 of the program the spec generates for the target: instances with their types,
    connections and input values."""
    app = expected(spec, target)
    program = {"instances": sorted(app.fbs.items()),
               "connections": sorted([*app.event_connections, *app.data_connections]),
               "values": sorted(expected_values(spec, app).items())}
    return hashlib.sha256(json.dumps(program, separators=(",", ":")).encode()).hexdigest()


# A module level skill has no type of its own: it is its Control block.
CONTROL_TYPE = q("SKILL_Core")


class Describer:
    """Collects the interface while the skills and data points are described, then builds the model."""

    # A skill's Start answers when its run has ended, with the run's results (an action, D9), as ModLib's
    # skills and modpy's do; a server whose Start answers at once leaves the results to the skill's Results.
    start_answers_run = True

    def __init__(self, spec: ModuleSpec, target: str, snap: Snapshot | None, drift: Drift | None,
                 spec_path: str | None, opcua: str | None):
        self.spec, self.target, self.snap, self.drift, self.spec_path = spec, target, snap, drift, spec_path
        self.error_codes = ERROR_CODES | (MEMBER_ERRORS if spec.members else {})          # what a skill's ErrorID can be
        self.error_list = "0 none, " + ", ".join(f"{code} {name}" for name, code in self.error_codes.items())
        # What a capability needs and changes is written in the execution model (``execution_form``); ``written`` holds the
        # declarations its terms make (the Knowledge of the AASs), once the capabilities are described.
        self.written = None
        self.signal_states = {}                                 # (item, variable) -> a signal a primitive's Conditions read
        self.handed = {}                                        # (flow, "<step>.<result>") -> the Output a later step is handed
        self.opcua = opcua or f"opc.tcp://{spec.targets[target].host}:4840"
        self.namespace = 1                                      # of the module's nodes on its OPC UA server
        self.actions: dict[str, OpcuaAction] = {}
        self.properties: dict[str, DmpProperty] = {}
        self.datapoints: dict[str, tuple[str, str, str]] = {}    # data point -> (interface property, concept, title)
        self.named: dict[str, dict[int, str]] = {}                # data point -> the names its numbers are written as
        # Action of the interface -> (the Operation that invokes it, its arguments in call order)
        self.operations: dict[str, tuple[ModelReference, list[str], list[str]]] = {}
        self.judged: dict[str, dict[str, tuple[str, str, str]]] = {}     # action -> what its answer judges (``judgements``)
        self.runs: set[str] = set()                 # the actions answered when a run has ended (a skill's Start)
        # Block of the program -> (its type as the module's rules name it, the skill or step it is)
        self.instances: dict[str, tuple[str, ModelReference]] = {}
        self.module_id = identity(spec)[1]
        # The components: every item of equipment that a skill moves.
        self.components = [item for item in spec.equipment if any(d.equipment == item for d in spec.skills.values())]
        # The capabilities are derived from the AASs this writes; the pass that derives them writes none.
        self.derive = True

    def means_of(self, skill: str, p: str) -> str | None:
        """What a parameter of a skill means: as the spec says, else (a module level skill's) what
        the parameter of a step it is handed to means."""
        composite = self.spec.composites.get(skill)
        said = (composite or self.spec.skills[skill]).parameters[p].meaning
        if said:
            return said if "://" in said else meaning(said)
        for step in walk(composite.execute) if composite else ():
            handed = [q for q, v in step.bind.items() if v == p]
            if found := next((m for q in handed if (m := self.means_of(step.skill, q))), None):
                return found
        return None

    # Interface -------------------------------------------------------------------------------

    def argument(self, n: int, name: str, out: bool = False) -> str:
        """The name the module's OPC UA server gives a method's ``n``th argument, ``name``: FORTE's."""
        return forte_argument(n, name, out)

    def action(self, key: str, node: str, title: str, parameters: dict[str, Parameter] | None = None,
               results: dict[str, str] | None = None) -> str:
        href = browse_path(self.spec, node, self.namespace)
        # FORTE gives its nodes new numeric ids at every start, so the owning object is named by
        # its browse path, where OPC 10101 has its NodeId.
        action = OpcuaAction(uav_componentOf=UavComponentOf(value=href.rpartition("/")[0]))
        action.title = wot.Title(value=title)
        # A synchronous call (an action, D9): a skill's Start answers when its run has ended, with
        # Accepted, ErrorID and the run's results (refused: at once); every other command at once.
        action.synchronous = Synchronous(value="true")
        action.input = datapoint_from_schema(schema(parameters or {}, self.argument), cls=DmpActionInput)
        action.output = datapoint_from_schema(answer(self.argument, results), cls=DmpActionOutput)
        if results is not None:
            self.runs.add(key)
        action.forms.href.value = href
        action.forms.uav_browsePath = wot.UavBrowsePath(value=href)
        self.actions[key] = action
        return key

    def property(self, key: str, node: str, iec: str, title: str, unit: str | None = None) -> str:
        href = browse_path(self.spec, node, self.namespace)
        p = DmpProperty(forms=OpcuaForm())
        p.key = wot.Key(value=key)
        p.title = wot.Title(value=title)
        p.type = wot.Type(value=JSON.get(iec, "integer"))
        p.observable = wot.Observable(value="true")
        if unit:
            p.unit = wot.Unit(value=unit)
        # The module publishes it; a client reads and observes it, never writes it.
        p.readOnly = ReadOnly(value="true")
        p.forms.href.value = href
        p.forms.uav_browsePath = wot.UavBrowsePath(value=href)
        self.properties[key] = p
        return key

    def observe(self, name: str, key: str, concept: str, title: str, names: dict[int, str] | None = None):
        """A data point of the AAS fed from a property of the interface; ``names``: written by name (a
        string field), the number the interface gives looked up."""
        self.datapoints[name] = (key, concept, title)
        if names:
            self.named[name] = names

    # Skills ----------------------------------------------------------------------------------

    def home(self, name: str, inside: str | None = None) -> str:
        """The Skills submodel a skill is described in, as seen from the AAS of ``inside`` (a
        component; None: the module): the component's it moves, else the module's."""
        decl = self.spec.skills.get(name)
        item = decl.equipment if decl is not None and decl.equipment in self.components else None
        if item == inside:
            return SKILLS
        return f"{component_identity(self.spec, item)[1] if item else self.module_id}/submodels/Skills"

    def skill_reference(self, name: str) -> ReferenceElement:
        return ReferenceElement(value=path(self.home(name), (SMC, name)))

    def variable(self, name: str, value_type: str, about: str, concept: str | None = None, pr: Parameter | None = None,
                 value=None, unit: str | None = None, means: str | None = None) -> Property:
        """A variable of an Operation. A parameter carries its value (the default, or what the module
        runs with), its unit and its limits; ``concept`` is what the data point showing it means too,
        ``means`` what it is in a product's terms."""
        declared = [("Unit", pr.unit if pr else unit), ("Minimum", pr.minimum if pr else None),
                    ("Maximum", pr.maximum if pr else None), ("Default", pr.default if pr else None)]
        made = Property(
            id_short=name, value_type=value_type, description=about,
            qualifiers=[Qualifier(type_=k, value=text(v), kind="ConceptQualifier") for k, v in declared if v is not None])
        if value is not None:
            made.value = text(value)
        if concept:
            made.semantic_id = concept
        if means:
            made.supplemental_semantic_ids = [means]
        return made

    def operation(self, key: str | None, at: ModelReference, about: str, meaning_id: str, inputs=(), outputs=()):
        """The Operation of a command: the session and ``inputs`` in; Accepted, ErrorID and
        ``outputs`` out. With ``key`` it invokes that action of the interface: the AAS server
        delegates the call to the DMP, which calls the method as the AIMC maps it."""
        op = arso.SkillOperation(id_short="operation", qualifiers=delegated())
        if not key:
            op.qualifiers = []                      # nothing calls it: it only declares the variables
        op.semantic_id = meaning_id
        op.description = about
        op.in_output_variable = []
        op.input_variable = [self.variable("Session", "xs:string", "Occupation session of the caller", PROTOCOL_VARIABLE), *inputs]
        # Only a run that succeeded gives results: a refused or failed one leaves them out (the DMP
        # requires every output not marked optional).
        for result in outputs:
            result.qualifiers = [*result.qualifiers, OptionalVariable()]
        op.output_variable = [self.variable("Accepted", "xs:boolean", "The command was accepted", PROTOCOL_VARIABLE),
                              self.variable("ErrorID", "xs:unsignedShort", f"Why it was refused or failed: {self.error_list}", PROTOCOL_VARIABLE),
                              *outputs]
        if key:
            self.operations[key] = (at, [v.id_short for v in op.input_variable], [v.id_short for v in outputs])
        return op

    def command(self, made, name: str, where: str, at: tuple, meaning_id: str, about: str, key: str | None = None,
                node: str = "", parameters: dict[str, Parameter] | None = None, inputs=(), outputs=(),
                says: list[str] | None = None, interface: str = AID, results: dict[str, str] | None = None):
        """One command of a skill or of the module: ``made``, named ``name``, at ``at`` in the
        submodel ``where``. With ``key`` it is callable: an action of the interface (the method
        ``node``), the Operation that invokes it, and the reference to that action."""
        made.semantic_id = meaning_id
        made.description = about
        if key:
            self.action(key, node, about.partition(";")[0], parameters, results)
            # The action says which command it carries out, beside the id every action has.
            self.actions[key].supplemental_semantic_ids = [AID_WOT_NAME, *(says or [meaning_id])]
            made.InterfaceReference = arso.InterfaceReference(value=path(
                interface, (SMC, "interface_opcua"), (SMC, "InteractionMetadata"), (SMC, "actions"), (SMC, key)))
        put(made.SkillOperation, name, self.operation(key, path(where, *at, ("Operation", name)), about, meaning_id,
                                                      inputs, outputs))
        return made

    def steps(self, owner: str, sequence, node: str, key: str, concept: str, where: str, at: tuple, command: str,
              results: dict[str, str] | None = None, inside: tuple = ()):
        """What a command runs, as a flow in the planner's elements: steps Step_0000, ... with their
        NodeId (the name of the step's instance in the program), Kind, Name and Order. A step of
        the kind ``step`` refers to the skill it runs. Its Bindings say what each input of that
        skill is handed: a constant as it runs on the module (Value), or a variable of the
        command's Operation (SourceElement). Its Outputs say which results of the command it gives
        (``results``, output -> "<step>.<its result>"). A step means what its instance in the
        program is called (``concept``/<step>, a supplemental id): its state and what it publishes
        below ``node`` are data points named from there.

        A parallel block (rule set 2) is a step of the kind ``parallel`` with its Branches, a decision
        one of the kind ``decision`` with its Condition and two Branches (``conditional`` with its own
        Steps when the second is empty); ``inside`` is where these Steps are below the command."""
        held = arso.Steps()
        own = lambda v: path(where, *at, ("Operation", command), ("Property", v))    # noqa: E731
        here = lambda id_short: path(where, *at, *inside, (SMC, "Steps"), (SMC, id_short))  # noqa: E731
        below = lambda id_short, *more: (*inside, (SMC, "Steps"), (SMC, id_short), *more)    # noqa: E731
        everything = list(walk(self.spec.composites[owner.split(".")[0]].execute)) if owner.split(".")[0] in self.spec.composites else []
        parameters = self.spec.composites[owner.split(".")[0]].parameters if owner.split(".")[0] in self.spec.composites else {}
        # The results of steps that a later step is handed (D40: <step>.<result>, or named in a formula): each is an Output of
        # the step that gives it, which the binding refers to (self.handed: (owner, "<step>.<result>") -> that Output).
        used = {name for s in walk(sequence) for v in s.bind.values()
                for name in ([v] if binding.kind(v, parameters) == "result" else
                             binding.parse(v).names if binding.kind(v, parameters) == "formula" else ())
                if name not in parameters}

        def computed(v: str, unit):
            """The execution model's Formula of the spec's formula ``v`` over the command's parameters and steps' Outputs."""
            from aas_model.submodel_templates.execution import FormulaOperand, formula_term

            formula = binding.parse(v)
            written = binding.DOTTED.sub(lambda m: binding.pin(m.group(0)), v)
            source = lambda name: own(name) if name in parameters else self.handed[(owner, name)]  # noqa: E731
            made_ = formula_term(FormulaOperand.of(written, **{binding.pin(n): source(n) for n in formula.names}).typed(unit=unit))
            for argument, name in zip(made_.Arguments.value, formula.names):
                argument.display_name = {"en": name}                       # as the spec writes it (Weigh.Weight)
            return made_

        # A result that is a formula is an Output of the last step whose result it names (of the last step if it names none),
        # computed as that step has ended.
        top = [s for s in self.spec.composites[owner.split(".")[0]].execute if isinstance(s, Step)] if everything else []
        computed_at = {}
        for output, v in (results or {}).items():
            if binding.kind(v, parameters) == "formula":
                named = [n.partition(".")[0] for n in binding.parse(v).names if n not in parameters]
                computed_at[output] = max(named, key=[s.name for s in everything].index) if named else top[-1].name

        def handed(step_, p, v, declared_):
            """The StepBinding of the input ``p`` of ``step_``, handed ``v``: a Value, a SourceElement (a parameter of the
            command, an earlier step's Output) or a Formula over those."""
            bound = arso.StepBinding(Name=arso.Name(value=p), InputReference=arso.InputReference(value=of_skill(step_.skill, p)))
            how = binding.kind(v, parameters) if isinstance(v, str) else "constant"
            source = lambda name: own(name) if name in parameters else self.handed[(owner, name)]  # noqa: E731
            if how in ("parameter", "result"):
                bound.SourceElement = arso.SourceElement(value=source(v))
            elif how == "formula":
                bound.Formula = computed(v, declared_[p].unit)
            else:
                # As the module runs it, else as bound (not the skill's default).
                bound.Value = arso.Value(
                    value=text(current(f"{owner}.{step_.name}.{p}", declared_[p].model_copy(update={"default": v}), self.snap)),
                    value_type=XSD[declared_[p].type])
            return bound

        def condition(c, order: int | None = None) -> arso.FlowCondition:
            """A comparison, or a group of them (all, any), in the planner's elements."""
            numbered = {"Order": arso.Order(value=str(order), value_type="xs:nonNegativeInteger")} if order is not None else {}
            if isinstance(c, (AllOf, AnyOf)):
                kind = "all" if isinstance(c, AllOf) else "any"
                group = arso.FlowConditions()
                for i, inner in enumerate(getattr(c, kind)):
                    put(group.Condition, f"Condition_{i:04d}", condition(inner, i))
                return arso.FlowCondition(ConditionType=arso.ConditionType(value=kind), Conditions=group, **numbered)
            step_name, _, result = c.operand.partition(".")
            if result:
                ran = next(s for s in everything if s.name == step_name)
                io = result_input(self.spec, ran.skill, result)
                operand = arso.Operand(OperandType=arso.OperandType(value="output"), StepId=arso.StepId(value=step_name),
                                       OutputId=arso.OutputId(value=result))
                typ, unit = io.type, io.unit
            else:
                declared_ = parameters[c.operand]
                operand = arso.Operand(OperandType=arso.OperandType(value="parameter"), StepId=arso.StepId(value=""),
                                       SourceElement=arso.SourceElement(value=own(c.operand)))
                typ, unit = declared_.type, declared_.unit
            expected = arso.Expected(DataType=arso.DataType(value="boolean" if typ == "BOOL" else "number"),
                                     Value=arso.Value(value=text(c.value) if isinstance(c.value, bool) else text(float(c.value)),
                                                      value_type="xs:boolean" if typ == "BOOL" else "xs:double"))
            return arso.FlowCondition(ConditionType=arso.ConditionType(value="comparison"), Operator=arso.Operator(value=c.op),
                                  Unit=arso.Unit(value=unit or ""), Expected=expected, Operand=operand, **numbered)

        def branch(order: int, id_short: str, name: str, nodes: list) -> arso.FlowBranch:
            j = f"Branch_{order:04d}"
            return arso.FlowBranch(BranchId=arso.BranchId(value=f"{name}_{order + 1}"), Name=arso.Name(value=f"{name} {order + 1}"),
                                   Order=arso.Order(value=str(order), value_type="xs:nonNegativeInteger"),
                                   Steps=self.steps(owner, nodes, node, key, concept, where, at, command, results,
                                                    below(id_short, (SMC, "Branches"), (SMC, j))))

        def of_skill(name: str, variable: str) -> ModelReference:
            return path(self.home(name), (SMC, name), (SMC, "Start"), ("Operation", "Start"),
                        ("Property", variable))

        for order, step in enumerate(sequence):
            id_short = f"Step_{order:04d}"
            common = dict(NodeId=arso.NodeId(value=step.name), Name=arso.Name(value=step.name),
                          Order=arso.Order(value=str(order), value_type="xs:nonNegativeInteger"))
            if isinstance(step, Parallel):
                made = arso.SkillStep(Kind=arso.Kind(value="parallel"), description=f"{step.name}: runs its branches at once",
                                      Branches=arso.Branches(FlowBranch={f"Branch_{j:04d}": branch(j, id_short, step.name, b)
                                                                         for j, b in enumerate(step.branches)}), **common)
                self.instances[f"{owner}.{step.name}"] = (q(f"SKILL_Join{len(step.branches)}"), here(id_short))
                put(held.SkillStep, id_short, made)
                continue
            if isinstance(step, Decision):
                made = arso.SkillStep(Condition=condition(step.condition), description=f"{step.name}: runs a branch by its condition",
                                      Kind=arso.Kind(value="decision" if step.otherwise else "conditional"), **common)
                if step.otherwise:
                    made.Branches = arso.Branches(FlowBranch={f"Branch_{j:04d}": branch(j, id_short, step.name, b)
                                                              for j, b in enumerate((step.then, step.otherwise))})
                else:
                    made.Steps = self.steps(owner, step.then, node, key, concept, where, at, command, results, below(id_short))
                self.instances[f"{owner}.{step.name}"] = (q("SKILL_Merge"), here(id_short))
                put(held.SkillStep, id_short, made)
                continue
            declared = self.spec.skills[step.skill].parameters
            made = arso.SkillStep(
                NodeId=arso.NodeId(value=step.name), Kind=arso.Kind(value="step"), Name=arso.Name(value=step.name),
                Order=arso.Order(value=str(order), value_type="xs:nonNegativeInteger"),
                Skill=arso.Skill_production_sequence(value=self.skill_reference(step.skill).value),
                description=f"{step.name}: runs {step.skill}")
            made.supplemental_semantic_ids = [f"{concept}/{step.name}"]
            bindings = arso.Bindings()
            for p, v in step.bind.items():
                put(bindings.StepBinding, f"Binding_{len(bindings.StepBinding):04d}", handed(step, p, v, declared))
            if bindings.StepBinding:
                made.Bindings = bindings
            outputs = arso.Outputs()
            # What the command gives of the step (OutputId: its output), then what only later steps are handed (no OutputId).
            given = [(output, source) for output, source in (results or {}).items()
                     if output not in computed_at and source.partition(".")[0] == step.name]
            given += [("", name) for name in sorted(used) if name.partition(".")[0] == step.name and name not in dict(given).values()]
            for output, source in given:
                inner = source.partition(".")[2]
                io = result_input(self.spec, step.skill, inner)
                oid = f"Output_{len(outputs.StepOutput):04d}"
                put(outputs.StepOutput, oid, arso.StepOutput(
                    OutputId=arso.OutputId(value=output), Name=arso.Name(value=output or source),
                    DataType=arso.DataType(value="boolean" if io.type == "BOOL" else "number"),
                    Unit=arso.Unit(value=io.unit or ""), ResultReference=arso.ResultReference(value=of_skill(step.skill, inner))))
                self.handed[(owner, source)] = path(where, *at, *inside, (SMC, "Steps"), (SMC, id_short), (SMC, "Outputs"), (SMC, oid))
            for output, source in (results or {}).items():
                if computed_at.get(output) == step.name:
                    unit = result_input(self.spec, owner.split(".")[0], output).unit
                    put(outputs.StepOutput, f"Output_{len(outputs.StepOutput):04d}", arso.StepOutput(
                        OutputId=arso.OutputId(value=output), Name=arso.Name(value=output), DataType=arso.DataType(value="number"),
                        Unit=arso.Unit(value=unit or ""), Formula=computed(source, unit)))
            if outputs.StepOutput:
                made.Outputs = outputs
            self.step_variables(step, f"{node}/{step.name}", f"{key}_{step.name}", f"{concept}/{step.name}")
            self.instances[f"{owner}.{step.name}"] = (block_type(self.spec, step.skill), here(id_short))
            put(held.SkillStep, id_short, made)
        return held if held.SkillStep else None

    def step_variables(self, step, node: str, key: str, concept: str) -> str:
        """What a step publishes, as for a skill: State and ErrorID (both data points), and the
        parameters and results of the skill it runs. Gives the key of its State."""
        decl, title = self.spec.skills[step.skill], key.replace("_", " ")
        state = self.property(f"{key}_State", f"{node}/State", "USINT", f"{title} state: {SKILL_STATES}")
        self.observe(f"{key}_State", state, f"{concept}/State", f"State of {title}: {SKILL_STATES}")
        error = self.property(f"{key}_ErrorID", f"{node}/ErrorID", "UINT", f"{title} error: {self.error_list}")
        self.observe(f"{key}_ErrorID", error, f"{concept}/ErrorID", f"Why {title} last failed: {self.error_list}")
        for p, pr in decl.parameters.items():
            found = self.property(f"{key}_Parameter_{p}", f"{node}/Parameters/{p}", pr.type,
                                  f"{title} {p} of the current or last run", pr.unit)
            self.observe(found, found, f"{concept}/Parameters/{p}", f"{title} {p} of the current or last run")
        for r in decl.results:
            source = result_input(self.spec, step.skill, r)
            found = self.property(f"{key}_Result_{r}", f"{node}/Results/{r}", source.type, f"{title} result {r}",
                                  source.unit)
            self.observe(found, found, f"{concept}/Results/{r}", f"Result {r} of {title}")
        return state

    def skill(self, name: str) -> model.ModuleSkill:
        """A skill with its commands. A module level skill (composite) runs steps on Start and on
        Stop; a primitive runs nothing and states what ends it (Conditions, Completion). A skill the module offers
        has an action per command and publishes its state, why it last failed, its parameters and
        its results as data points; one that only runs as a step has a Start that nothing calls."""
        spec = self.spec
        composite = name in spec.composites
        decl = spec.composites[name] if composite else spec.skills[name]
        item = decl.equipment if not composite and decl.equipment in self.components else None
        offered, node, here = decl.offered, f"/Skills/{name}", ((SMC, name),)
        where = self.home(name)                         # as the module sees it (the mapping is the module's)
        interface = AID if item is None else f"{self.module_id}/submodels/AssetInterfacesDescription"
        # Every skill is the same kind of element; what kind of skill it is and what it does (its
        # type) are said beside it, as supplemental semantic ids.
        skill = model.ModuleSkill(description=decl.description or f"Skill {name}")
        skill.supplemental_semantic_ids = [f"{COMMAND}/{'Composite' if composite else 'Primitive'}", skill_id(name)]
        if composite and decl.capability:
            skill.supplemental_semantic_ids.append(meaning(decl.capability))      # what it was written for
        if composite:
            # Generated from the spec, so the program carries it out.
            skill.Deployment = arso.Deployment(**prop("Built"))

        def told(command: str, about: str, **more):
            says = [f"{COMMAND}/{command}", skill_id(name)]
            return self.command(getattr(arso, command)(), command, where, (*here, (SMC, command)), f"{COMMAND}/{command}",
                                about, f"{name}_{command}" if offered else None, f"{node}/{command}", says=says,
                                interface=interface, **more)

        inputs, outputs = [], []
        for p, pr in decl.parameters.items():
            # Of an offered skill the value as deployed; of one that only runs as a step the type's default.
            value = current(parameter_port(spec, name, p), pr, self.snap) if offered else pr.default
            inputs.append(self.variable(p, XSD[pr.type], pr.description or f"Parameter {p}", f"{skill_id(name)}/Parameters/{p}",
                                        pr, value, means=self.means_of(name, p)))
            if offered:
                key = self.property(f"{name}_Parameter_{p}", f"{node}/Parameters/{p}", pr.type,
                                    f"{name} {p} of the current or last run", pr.unit)
                self.observe(key, key, f"{skill_id(name)}/Parameters/{p}", f"{name} {p} of the current or last run")
        for r in decl.results:
            source = result_input(spec, name, r)
            outputs.append(self.variable(r, XSD[source.type], f"Result {r}", f"{skill_id(name)}/Results/{r}", unit=source.unit))
            if offered:
                key = self.property(f"{name}_Result_{r}", f"{node}/Results/{r}", source.type, f"{name} result {r}", source.unit)
                self.observe(f"{name}_Result_{r}", key, f"{skill_id(name)}/Results/{r}", f"Result {r} of {name}")
        judged = judgements(spec, name) if composite and self.start_answers_run else {}
        for prop_, (result, good, bad) in judged.items():       # no result of the program: its mapping says it
            outputs.append(self.variable(prop_, "xs:string", f"What the run judged the product to be, from {result}: the IRI of "
                                         f"{good} or {bad}", f"{skill_id(name)}/Results/{prop_}", means=meaning(prop_)))
        if judged and offered:
            self.judged[f"{name}_Start"] = judged
        start = told("Start", f"Start {name}; answered when refused, or when the run has ended: whether it was accepted, "
                     "how the run ended (ErrorID) and its results." if self.start_answers_run else
                     f"Start {name}; the answer says whether it was accepted, its state how it went.",
                     parameters=decl.parameters, inputs=inputs, outputs=outputs,
                     results={r: result_input(spec, name, r).type for r in decl.results} if self.start_answers_run else None)
        skill.Start = start
        if composite:
            start.Steps = self.steps(f"{name}.Execute", decl.execute, f"{node}/Execute", f"{name}_Execute",
                                     f"{skill_id(name)}/Execute", where, (*here, (SMC, "Start")), "Start", decl.results)
            # A module level skill has no type of its own: it is its Control block, a SKILL_Core.
            self.instances[f"{name}.Control"] = (CONTROL_TYPE, path(where, *here))
        else:
            # What has to hold when it starts, while it runs and when it has succeeded (ARSO 0.16): the spec's ST as terms over
            # the signals of its equipment, each a variable of the Knowledge of the AAS whose skill it is, observed from its point.
            aas = component_identity(spec, item)[1] if item else self.module_id
            skill.Conditions, signals = skill_conditions(spec, name, decl, aas, LAB, signal_concept)
            for signal in signals.values():
                self.signal_states[(item, signal.variable)] = signal
            for field_name, value in ending(name, decl).items():
                setattr(skill, field_name, value)
            if offered:
                self.instances[name] = (block_type(spec, name), path(where, *here))
        if offered or (composite and decl.stop):
            stop = told("Stop", f"Stop {name}; the answer says whether it was accepted.")
            if composite and decl.stop:
                # Published below .../Stopping: a "Stop" object would collide with the Stop method.
                stop.Steps = self.steps(f"{name}.Stop", decl.stop, f"{node}/Stopping", f"{name}_Stopping",
                                        f"{skill_id(name)}/Stopping", where, (*here, (SMC, "Stop")), "Stop")
            skill.Stop = stop
        if offered:
            takes = expected_duration(spec, name)
            if takes.complete:                          # what ends by a sensor alone has no time the spec gives
                skill.ExpectedDuration = model.ExpectedDuration(value=str(takes.expression))
            skill.Abort = told("Abort", f"Abort {name}; the answer says whether it was accepted.")
            skill.Reset = told("Reset", f"Reset {name}; the answer says whether it was accepted.")
            state = self.property(f"{name}_State", f"{node}/State", "USINT", f"{name} state: {SKILL_STATES}")
            self.observe(f"{name}_State", state, f"{skill_id(name)}/State", f"State of {name}: {SKILL_STATES}")
            error = self.property(f"{name}_ErrorID", f"{node}/ErrorID", "UINT", f"{name} error: {self.error_list}")
            self.observe(f"{name}_ErrorID", error, f"{skill_id(name)}/ErrorID", f"Why {name} last failed: {self.error_list}")
        return skill

    def module_control(self) -> dict[str, model.ModuleSkill]:
        """The module's own commands, each a skill of the kind ModuleControl that is called by its
        Start: who may use the module (Occupy, Release) and its state machine. What the module runs
        itself while resetting and stopping are the steps of Reset and of Stop. Its state and its
        occupation are data points."""
        spec, made = self.spec, {}

        def control(name: str, meaning: str, about: str, key: str, node: str, procedure: str | None = None,
                    parameters: dict[str, Parameter] | None = None, inputs=()):
            here = ((SMC, name),)
            skill = model.ModuleSkill(description=about)
            skill.supplemental_semantic_ids = [f"{COMMAND}/ModuleControl", meaning]
            start = self.command(arso.Start(), "Start", SKILLS, (*here, (SMC, "Start")), f"{COMMAND}/Start", about, key,
                                 node, parameters=parameters, inputs=inputs, says=[meaning])
            if procedure in spec.procedures:
                start.Steps = self.steps(procedure, spec.procedures[procedure], f"/Procedures/{procedure}",
                                         f"Procedure_{procedure}", f"{BASE_URL}/procedures/{procedure}", SKILLS,
                                         (*here, (SMC, "Start")), "Start")
            skill.Start = start
            made[name] = skill

        for name in ("Occupy", "Release"):
            control(name, skill_id(name), f"{name} the module for one client (its session)", f"Occupation_{name}",
                    f"/Occupation/{name}")
        occupied = self.property("Occupation_Occupied", "/Occupation/Occupied", "BOOL", "Occupied by a session")
        self.observe("OccupationState", occupied, OCCUPIED, "Occupied by a session: 0 free, 1 occupied")
        # Who occupies it: no data point (a series field is a number), the Occupation mapping sinks it into the state store.
        self.property("Occupation_OccupiedBy", "/Occupation/OccupiedBy", "WSTRING",
                      "The session of the occupant (its task's IRI, D50), empty when free")
        procedures = {"Reset": "Resetting", "Stop": "Stopping"}
        for m in MODULE_METHODS:
            control(m, f"{MODULE_STATE}/{m}", f"{m} the module (PackML); the answer says whether it was accepted.",
                    f"Module_{m}", f"/Module/{m}", procedures.get(m))
        state = self.property("Module_State", "/Module/State", "USINT", f"PackML state: {MODULE_STATES}")
        self.observe("PackMLState", state, MODULE_STATE, "PackML state of the module, by name (STOPPED, IDLE, EXECUTE, "
                     "ABORTED, ...)", names=PACKML_STATE_NAMES)
        # The unit mode: changed by the occupant while the module is Stopped.
        wanted = Parameter(type="UINT", minimum=1, maximum=3, default=1, description=f"The unit mode: {UNIT_MODES}")
        control("SetMode", f"{UNIT_MODE}/SetMode", "Set the PackML unit mode of the module; only while it is Stopped.",
                "Module_SetMode", "/Module/SetMode", parameters={"Mode": wanted},
                inputs=[self.variable("Mode", "xs:unsignedByte", f"The unit mode: {UNIT_MODES}", UNIT_MODE, pr=wanted,
                                      value=wanted.default)])
        mode = self.property("Module_Mode", "/Module/Mode", "USINT", f"PackML unit mode: {UNIT_MODES}")
        self.observe("PackMLMode", mode, UNIT_MODE, "PackML unit mode of the module, by name (PRODUCTION, "
                     "MAINTENANCE, MANUAL)", names=UNIT_MODE_NAMES)
        return made

    # Submodels -------------------------------------------------------------------------------

    def coordinates(self) -> Coordinates:
        """Where the module and its points are: its base, not placed until it is put on a line; for an
        axis, its origin (where it is fixed, at its zero) and its end effector, which moves along the
        origin's Z axis as the axis' actual position (a record field); for other equipment with a
        location, where it is; its points of interest."""
        spec, base = self.spec, coordinate_ref("ModuleBase")
        found = {"ModuleBase": coordinate("ModuleBase", "ModuleBase", description=f"The base of the {spec.module} module")}
        for item, eq in spec.equipment.items():
            if eq.location is None:
                continue
            actual = f"{item}_ActualPosition"
            if eq.position is not None and actual in self.datapoints:
                found[f"{item}Origin"] = coordinate(f"{item}Origin", "AxisOrigin", eq.location, base,
                                                    description=f"Where {item} is fixed, at its zero; Z along its travel")
                found[item] = coordinate(item, "EndEffector", None, coordinate_ref(f"{item}Origin"), {"Z": field_ref(spec, actual)},
                                         description=f"The tool point of {item}, its actual position along the origin's Z")
            else:
                found[item] = coordinate(item, None, eq.location, base, description=eq.description or f"Equipment {item}")
        for name, point in spec.points.items():
            found[name] = coordinate(name, point.meaning, point.location, base,
                                     description=point.description or f"{point.meaning} of the {spec.module} module")
        return Coordinates(coordinate=found)

    def images(self, asset: Module) -> None:
        """Where the images of the module's cameras are read (the target's ``images``, an S3 bucket): an HTTP
        interface with a property for each camera, whose address takes the ``ImageNo`` its capture skill
        reported (a URI variable). The camera's driver sends them there (modpy.camera)."""
        store = self.spec.targets[self.target].images
        cameras = [item for item, eq in self.spec.equipment.items() if "camera" in eq.device]
        if not store or not cameras:
            return
        http = DmpHttpInterface(id_short="interface_http", title=wot.Title(value=f"Images of the {self.spec.module} module"))
        http.EndpointMetadata.base = wot.Base(value=store)
        http.EndpointMetadata.contentType = wot.ContentType(value="image/jpeg")
        http.EndpointMetadata.securityDefinitions.nosec_sc = wot.nosec_sc(scheme=wot.Scheme(value="nosec"))
        http.InteractionMetadata.properties = DmpProperties()
        for item in cameras:
            number = wot.property_name_json_schema_Bacnet(      # AID 1.2.2's name for a URI variable
                id_short="ImageNo", type=wot.Type(value="integer"), title=wot.Title(value=f"The {IMAGE_NO} of the capture"))
            p = DmpProperty(uriVariables=wot.uriVariables(property_name={"ImageNo": number}), forms=HttpForm())
            p.key, p.title = wot.Key(value=f"{item}_Image"), wot.Title(value=f"An image of {item}")
            p.type, p.readOnly = wot.Type(value="string"), ReadOnly(value="true")
            p.forms.href.value = image_path(self.spec.module, item, "{%s}" % IMAGE_NO)
            p.forms.contentType = wot.ContentType(value="image/jpeg")
            p.forms.htv_methodName = wot.HtvMethodName(value="GET")
            put(http.InteractionMetadata.properties.property_name, f"{item}_Image", p)
        asset.asset_interfaces_description.InterfaceTemplateForHTTP["interface_http"] = http

    def interface_and_data(self, asset: Module):
        """Put the actions, properties and data points described so far into ``asset``."""
        interface = asset.asset_interfaces_description.InterfaceTemplateForOPCUA["interface_opcua"]
        # aas-model leaves a container out until something is in it.
        interface.InteractionMetadata.actions = interface.InteractionMetadata.actions or OpcuaActions()
        interface.InteractionMetadata.properties = interface.InteractionMetadata.properties or DmpProperties()
        for key, action in self.actions.items():
            put(interface.InteractionMetadata.actions.property_name, key, action)
        for key, p in self.properties.items():
            put(interface.InteractionMetadata.properties.property_name, key, p)
        # No value is kept in the AAS: each is a field of a time series, whose rows are in the time
        # series database; the series says where (aas-model's Variables, IDTA 02008 as SMCs). A field
        # is a decimal (a skill's state and counts as their number, a Boolean as 0 or 1), the module's
        # PackML state and unit mode a string (by name); what it shows is its supplemental semantic id.
        made = {group: {series: time_series(
                    name=f"{series} ({group})", measurement=MEASUREMENTS.get((group, series), f"{group}_{series}".lower()),
                    description=SERIES_ABOUT.get(series, SERIES_ABOUT[group]).format(series=series),
                    fields={name: record_field("xs:string" if name in self.named else "xs:decimal", concept=concept,
                                               description=title)
                            for name, (_, concept, title) in points.items()},
                    write_mode=WRITE_MODE.get(group))
                         for series, points in found.items()}
                for group, found in self.series().items()}
        if made.get("State"):
            asset.variables.State = StateGroup(value=made["State"])
        if made.get("Measurements"):
            asset.variables.Measurements = MeasurementsGroup(value=made["Measurements"])
        # Every call of a command is logged: how it ended, how long it took, and the variables of its
        # Operation (referenced, so they follow its definition: the session, the parameters, the answer).
        if self.operations:
            asset.variables.Log = LogGroup(value={
                action: operation_log(at, name=f"{action} calls", measurement=f"log_{action}".lower())
                for action, (at, _, _) in self.operations.items()})

    def series(self) -> dict[str, dict[str, dict[str, tuple[str, str, str]]]]:
        """The values described so far by group and series (``series_of``): name -> (interface
        property, concept, title)."""
        found: dict[str, dict[str, dict[str, tuple[str, str, str]]]] = {}
        for name, point in self.datapoints.items():
            group, series = series_of(self.spec, name)
            found.setdefault(group, {}).setdefault(series, {})[name] = point
        return found

    def mappings(self) -> Aimc:
        """How the interface reaches the other submodels (AIMC): the properties of the interface give
        the rows of the time series (one mapping per series: each property a field, the row written to
        the series' segment in the database), and every action of the interface is invoked by one
        Operation (a command of a skill, in this AAS or in a component's; a command of the module)."""
        mappings = []
        for group, found in self.series().items():
            for series, points in found.items():
                # A field is a decimal: a Boolean is written as 0 or 1.
                flags = {name for name, (key, _, _) in points.items() if self.properties[key].type.value == "boolean"}
                named = {name: self.named[name] for name in points if name in self.named}
                lines = "\n".join(f"            {name} = named(\"{name}\", sources.{name})," if name in named else
                                  f"            {name} = {'number(' if name in flags else ''}sources.{name}{')' if name in flags else ''},"
                                  for name in points)
                number = "local function number(flag)\n    if flag == nil then return nil end\n    return flag and 1 or 0\nend\n\n"
                if named:
                    tables = "\n".join(f"    {name} = {{ " + ", ".join(f'[{k}] = "{v}"' for k, v in names.items()) + " },"
                                        for name, names in named.items())
                    number += ("-- A state or mode by name, in capitals (an unknown number as it is)\n"
                               f"local NAMES = {{\n{tables}\n}}\n"
                               "local function named(field, value)\n"
                               "    if type(value) == \"string\" then return value end\n"
                               "    if type(value) ~= \"number\" then return nil end      -- none, or JSON null\n"
                               "    return NAMES[field][value] or tostring(value)\nend\n\n")
                mappings.append(mapping_configuration(
                    id_short=f"{group}_{series}",
                    sources=[source(name, affordance("properties", key)) for name, (key, _, _) in points.items()],
                    sinks=[sink("Live", series_segment_ref(group, series))],
                    transformation=(f"-- A row of {group}/{series}: each property of the interface is the field of its name\n"
                                    f"{number if flags or named else ''}"
                                    f"function aimc_main(sources)\n    return {{\n        Live = {{\n{lines}\n        }},\n    }}\nend\n")))
        for action, (at, arguments, outputs) in self.operations.items():
            judged = self.judged.get(action, {})
            results = [r for r in outputs if r not in judged]
            fields = "\n".join(f"            {self.argument(i, a)} = op.{a}," for i, a in enumerate(arguments, 1))
            mappings.append(mapping_configuration(
                id_short=action, sources=[source(action, at)], sinks=[sink(action, affordance("actions", action, "input"))],
                transformation=(f"-- {action}: the invocation's inputs are the arguments of the OPC UA method, in this order\n"
                                f"function aimc_main(sources)\n    local op = sources.{action}\n    return {{\n"
                                f"        {action} = {{\n{fields}\n        }},\n    }}\nend\n"),
                # The method's answer is the Operation's: whether the command was accepted, and why not (or
                # why its run failed), and the results of a run that succeeded. The call is logged as well,
                # also one that failed (then only its log row is written).
                response_sources=[response_source("Reply", affordance("actions", action, "output"))],
                response_transformation=(
                    f"-- {action}: the method's answer is the Operation's; the call is logged\n"
                    f"function aimc_main(sources, requestSources)\n"
                    f"    local reply, call = sources.Reply or {{}}, requestSources.{action} or {{}}\n"
                    f"    local answer = {{ Accepted = reply.{self.argument(1, 'Accepted', True)}, "
                    f"ErrorID = reply.{self.argument(2, 'ErrorID', True)} }}\n"
                    + ("    if answer.Accepted and answer.ErrorID == 0 then\n"
                       + "".join(f"        answer.{r} = reply.{self.argument(i, r, True)}\n" for i, r in enumerate(results, 3))
                       + "".join(f"        if answer.{result} ~= nil then answer.{p} = answer.{result} and \"{meaning(good)}\" "
                                 f"or \"{meaning(bad)}\" end\n" for p, (result, good, bad) in judged.items())
                       + "    end\n" if results else "")
                    + "    local log = { Outcome = meta.invocation.outcome, DurationMs = meta.invocation.durationMs, Operation = {\n"
                    + "".join(f"        {a} = call.{a},\n" for a in arguments)
                    + "        Accepted = answer.Accepted, ErrorID = answer.ErrorID } }\n"
                    "    if meta.invocation.outcome ~= \"Succeeded\" then return { Log = log } end\n"
                    f"    return {{ {action} = answer, Log = log }}\nend\n"),
                response_sinks=[response_sink(action, at), response_sink("Log", series_segment_ref("Log", action))],
                # A Start is answered when its run has ended: the DMP waits as long as the AAS server lets it.
                invocation_timeout=RUN_TIMEOUT if action in self.runs else None))
        return Aimc(id_short="AssetInterfacesMappingConfiguration",
                    MappingConfigurations=AimcMappingConfigurations(value=mappings))

    def places(self):
        """Where the module's places are in the line's frame (D36), so that a query can tell whether a shuttle is at one: for each
        point a carrier can stand at (a lab:CarrierPoint: a ProcessingPoint), the variables <point>X, <point>Y and <point>Yaw of the
        Knowledge, about the point's coordinate (its AbsoluteX, AbsoluteY, AbsoluteYaw), and the mapping that composes them from the point
        and the base it is relative to (the base's pose, yaw in degrees; the base is placed on the line). None without such a
        point."""
        from aas_model.submodel_templates.knowledge import StateVariable, StateVariableCardinality, StateVariableValueType
        from .capabilities import vocabulary
        from modplan.vocabulary import LAB as VOCABULARY_LAB
        from rdflib import RDFS

        graph = vocabulary().graph
        named = [name for name, point in self.spec.points.items()
                 if (VOCABULARY_LAB[local(meaning(point.meaning))], RDFS.subClassOf, VOCABULARY_LAB.CarrierPoint) in graph]
        if not named:
            return None
        variables, sources, sinks, lines = {}, [source("ModuleBase", coordinate_ref("ModuleBase"))], [], []
        for name in named:
            sources.append(source(name, coordinate_ref(name)))
            for axis in ("X", "Y", "Yaw"):
                variables[f"{name}{axis}"] = StateVariable.about(
                    f"{LAB}Absolute{axis}", coordinate_ref(name), ValueType=StateVariableValueType(value="number"),
                    Cardinality=StateVariableCardinality(value="single"))
                sinks.append(sink(f"{name}{axis}", path(DATA, (SMC, "Knowledge"), (SMC, f"{name}{axis}"))))
            lines.append(f"    local {name} = at(sources.{name})\n")
        values = "".join(f"        {name}X = {name}.x,\n        {name}Y = {name}.y,\n        {name}Yaw = {name}.yaw,\n"
                         for name in named)
        return variables, mapping_configuration(
            id_short="Places", sources=sources, sinks=sinks,
            transformation=("-- Where the module's places are in the line's frame: each point relative to the module's base\n"
                            "function aimc_main(sources)\n"
                            "    local base = sources.ModuleBase or {}\n"
                            "    local yaw = math.rad(tonumber(base.Yaw) or 0)\n"
                            "    local function at(point)\n"
                            "        point = point or {}\n"
                            "        local x, y = tonumber(point.X) or 0, tonumber(point.Y) or 0\n"
                            "        return { x = (tonumber(base.X) or 0) + x * math.cos(yaw) - y * math.sin(yaw),\n"
                            "                 y = (tonumber(base.Y) or 0) + x * math.sin(yaw) + y * math.cos(yaw),\n"
                            "                 yaw = 180 - (180 - (tonumber(base.Yaw) or 0) - (tonumber(point.Yaw) or 0)) % 360 }\n"
                            "    end\n" + "".join(lines) + "    return {\n" + values + "    }\nend\n"))

    def occupation(self):
        """The mapping that keeps who the module serves in the state store (D35, D36): the session its occupant called Occupy
        with, the IRI of a task (D50), published as Occupation/OccupiedBy, sunk into Variables/Knowledge/OccupiedBy as it is;
        none when it is free. Beside it the module's PackML state (Module/State) and unit mode, Production while the
        module reports none (D64)."""
        from aas_model.resource_template.operational import PACKML_LUA

        def prop(key):
            return path(AID, (SMC, "interface_opcua"), (SMC, "InteractionMetadata"), (SMC, "properties"), (SMC, key))

        return mapping_configuration(
            id_short="Occupation",
            sources=[source("OccupiedBy", prop("Occupation_OccupiedBy"), interval=OPCUA_STATE_INTERVAL_S),
                     source("State", prop("Module_State"), interval=OPCUA_STATE_INTERVAL_S)],
            sinks=[sink(name, path(DATA, (SMC, "Knowledge"), (SMC, name))) for name in ("OccupiedBy", "PackMLState", "UnitMode")],
            transformation=(PACKML_LUA +
                            "-- Who the module serves: its occupant's session, the task's IRI (D50); none when it is free;\n"
                            "-- and its PackML state and unit mode (D64)\n"
                            "function aimc_main(sources)\n"
                            "    local session = sources.OccupiedBy\n"
                            "    local found = { PackMLState = packml_state(sources.State), UnitMode = unit_mode(sources.UnitMode) }\n"
                            "    if session ~= nil and session ~= \"\" then found.OccupiedBy = session end\n"
                            "    return found\n"
                            "end\n"))

    def observed(self, item: str | None):
        """The mapping of the AAS of `item` (None: the module's) that keeps its observed state in the state store (execution
        model, D36): each variable its Knowledge declares as observed is the value of a data point the module publishes, and the
        mapping reads that point's property of the interface and sinks it into the variable (a DmpSink to
        Variables/Knowledge/<variable>, the mapping's Lua returning the value under that SinkId). A component's AAS has no
        interface of its own: its mapping reads the module's, and is the one mapping of the component's AAS that sinks into
        its variables (the validator's `declaration.kind`: exactly one per variable, in the same AAS)."""
        if self.written is None or not (found := self.written.declared.observed(item)):
            return None
        interface = AID.replace("{aas_id}", self.module_id) if item is not None else AID
        sources, sinks, lines = [], [], []
        for prop, point in found.items():
            key = self.datapoints[point][0]
            sources.append(source(point, path(interface, (SMC, "interface_opcua"), (SMC, "InteractionMetadata"), (SMC, "properties"),
                                              (SMC, key)), interval=OPCUA_STATE_INTERVAL_S))
            sinks.append(sink(prop, path(DATA, (SMC, "Knowledge"), (SMC, prop))))
            lines.append(f"        {prop} = sources.{point},")
        return mapping_configuration(
            id_short="ObservedState", sources=sources, sinks=sinks,
            transformation=("-- The observed state of the AAS: each variable of its Knowledge is the value of the data point it is linked to\n"
                            "function aimc_main(sources)\n    return {\n" + "\n".join(lines) + "\n    }\nend\n"))

    def capabilities(self) -> tuple[model.ModuleCapabilityDescription | None, dict[str, model.ModuleCapabilityDescription]]:
        """The Capability Descriptions (IDTA 02020): the module's, with the capabilities it offers,
        derived from its skills (``offers``), the facts of the machine the spec states for each, and
        what each is composed of; and each component's (item -> description), with the capabilities
        its primitives realize. A capability the spec states that no skill offers is refused."""
        if not self.derive:
            return None, {}
        from .capabilities import component_descriptions, composition, realized_in, vocabulary   # they build on this module's helpers
        from .execution_form import Execution, posted
        found = offers(self.spec)
        stated = {meaning(name, cap.semantic_id): (name, cap) for name, cap in self.spec.capabilities.items()}
        if unknown := sorted(name for iri, (name, _) in stated.items() if iri not in {o.capability for o in found}):
            raise ValueError(f"{self.spec.module} states the capabilities {unknown}, which none of its skills offers")
        classes = {vocabulary().realized(name) for name in self.spec.skills} | {local(o.capability) for o in found}
        self.written = Execution(posted(self.spec, classes - {None}), identity(self.spec)[1])
        components = component_descriptions(self.spec, self.written)
        parts = composition(self.spec, realized_in(components), {item: component_identity(self.spec, item)[1] for item in components})
        return capability_description(found, stated, parts=parts, execution=self.written, spec=self.spec,
                                    type_aas=model.type_aas(self.spec.aas.derived_from)), components

    def control_configuration(self) -> model.ModuleControlConfiguration:
        snap, drift, t = self.snap, self.drift, self.spec.targets[self.target]
        if snap is None:
            sync = "NotRead"
        elif snap.empty:
            sync = "NoProgram"
        else:
            sync = "InSync" if drift is not None and drift.empty else "Drift"
        differences = {f"D{i:03d}": prop(line) for i, line in enumerate(drift.lines()[:100] if drift else [], 1)}
        types = {f"T{i:03d}": cc.CCfgType(Name=prop(typ), Hash=prop(snap.hashes.get(typ, "")))
                 for i, typ in enumerate(sorted(set(snap.fbs.values())) if snap else [], 1)}
        instances = {}
        for instance, (typ, what) in self.instances.items():
            # The type its instance has on a module that was read, else as the module's rules name it.
            typ = (snap.fbs.get(instance) if snap else None) or typ
            known = snap.hashes.get(typ) if snap else None
            instances[instance.replace(".", "_")] = cc.CCfgInstance(
                InstancePath=prop(instance), FBType=prop(typ), TypeHash=prop(known) if known else None,
                Skill=ref(what))
        return model.ModuleControlConfiguration(
            id_short="ControlConfiguration",
            Runtime=cc.Runtime(Name=prop("Eclipse 4diac FORTE"), Resource=prop(snap.resource if snap else "RES"),
                               ManagementEndpoint=prop(f"{snap.host}:{snap.port}" if snap else f"{t.host}:{t.port}")),
            Rules=prop(RULES, description="The rule set the program is built by: its shell, the interface of a "
                       "skill primitive and the pattern of a module level skill."),
            ModuleSpec=prop(self.spec_path or ""), Target=prop(self.target), Generator=prop("modgen"),
            ProgramDigest=prop(program_digest(self.spec, self.target),
                               description="SHA-256 of the program the module spec generates for the target."),
            SyncState=prop(sync, description="InSync: the running program is the one the module spec generates; Drift: "
                           "it differs (see Differences); NoProgram: the runtime has none; NotRead: from the spec only."),
            ReadAt=prop(snap.read_at if snap else ""), Differences=cc.Differences(CCfgDifference=differences),
            Types=cc.Types(CCfgType=types), Instances=cc.Instances(CCfgInstance=instances))

    def errors(self, held: arso.Errors) -> None:
        for name, code in self.error_codes.items():
            put(held.SkillError, name, arso.SkillError(**prop(code, "xs:integer")))

    def build(self) -> list[tuple[Module | Component, str]]:
        """The module and its components, each with the id of its asset."""
        spec = self.spec
        id_short, aas_id, asset_id = identity(spec)
        derived_from = model.type_aas(spec.aas.derived_from)          # its type's class, unless the spec names one below it
        asset = Module(id_short=id_short, id=aas_id, derived_from=derived_from,
                              asset_type=spec.aas.asset_type or model.type_kind(derived_from) or f"{model.RESOURCE}/Module")
        asset.specific_asset_ids = {k: v for k, v in (("serialNumber", spec.aas.serial_number),
                                                      ("location", spec.aas.location)) if v}
        plate = nameplate()
        plate.ModelNameOfProduct = ModelNameOfProduct(
            value={"en": f"{spec.module} module (IEC 61499, Eclipse 4diac FORTE)"})
        if spec.aas.serial_number:
            plate.SerialNumber = SerialNumber(value=spec.aas.serial_number)
        asset.nameplate = plate

        # Module level first, so the interface lists it first.
        control = self.module_control()
        parts = {item: Component(
            id_short=found[0], id=found[1], asset_type=found[3],
            description=f"{spec.equipment[item].description or item}: a component of the {spec.module} module, which carries out its skills")
            for item in self.components for found in [component_identity(spec, item)]}
        for name in [*spec.composites, *spec.skills]:
            decl = spec.skills.get(name)
            item = decl.equipment if decl is not None and decl.equipment in parts else None
            if name in control:
                raise ValueError(f"{name} is a command of the module itself: a skill cannot be called that")
            put((parts[item] if item else asset).skills.Skill, name, self.skill(name))
        for name, made in control.items():
            put(asset.skills.Skill, name, made)
        for held in (asset, *parts.values()):
            self.errors(held.skills.Errors)
        asset.skills.RuleSet = arso.RuleSet(**prop(RULES))
        nodes = {}
        for item, eq in spec.equipment.items():
            # A component is found by its asset id; an item no skill moves is only a part.
            nodes[item] = model.LocatedNode(entity_type="SelfManagedEntity" if item in parts else "CoManagedEntity",
                                            global_asset_id=component_identity(spec, item)[2] if item in parts else "",
                                            description=eq.description or f"Equipment {item}")
            for s, io in eq.inputs.items():
                key = self.property(f"Equipment_{item}_{s}", f"/Equipment/{item}/{s}", io.type, f"{item} {s}", io.unit)
                self.observe(f"{item}_{s}", key, f"{BASE_URL}/variables/{item}/{s}",
                             f"{item} {s}" + (f" ({io.unit})" if io.unit else ""))
        for name, member in spec.members.items():       # a module of its own, with its own AAS
            nodes[name] = model.LocatedNode(entity_type="SelfManagedEntity", global_asset_id=identity(member)[2],
                                            description=member.description or f"The module {member.module}")
            for s, typ, about in (("State", "USINT", "PackML state"), ("Connected", "BOOL", "whether it answers"),
                                  ("Ready", "BOOL", "whether this module holds it and it is in Execute")):
                key = self.property(f"Member_{name}_{s}", f"/Members/{name}/{s}", typ, f"{name}: {about}")
                self.observe(f"{name}_{s}", key, f"{BASE_URL}/variables/{name}/{s}", f"{name}: {about}")
        asset.hierarchical_structures = model.LocatedStructures(
            id_short="HierarchicalStructures", ArcheType=ArcheType(value="OneDown"),
            EntryNode=model.LocatedEntryNode(global_asset_id=asset_id, description=f"The {spec.module} module", Node=nodes))

        interface = asset.asset_interfaces_description.InterfaceTemplateForOPCUA["interface_opcua"]
        interface.title.value = f"{spec.module} module"
        interface.EndpointMetadata.base.value = self.opcua
        interface.EndpointMetadata.contentType.value = "application/octet-stream"
        interface.EndpointMetadata.securityDefinitions.nosec_sc = wot.nosec_sc(scheme=wot.Scheme(value="nosec"))
        self.interface_and_data(asset)
        self.images(asset)
        # Beside the measurement series, where the module and its points are.
        asset.variables.Measurements = asset.variables.Measurements or MeasurementsGroup()
        asset.variables.Measurements.value["Coordinates"] = self.coordinates()
        asset.capability_description, described = self.capabilities()
        if asset.capability_description is not None:
            # What the line plans before and after what it offers: serving a unit (Occupying) and letting it go (Releasing).
            from .capabilities import module_control
            control = module_control(derived_from, sorted({c.at for c in (spec.capabilities or {}).values() if c.at}))
            asset.capability_description.CapabilitySet[control.id_short] = control
        for item, part in parts.items():
            part.capability_description = described.get(item)
        if self.signal_states and self.written is None:
            from .execution_form import Execution
            self.written = Execution(module=self.module_id)
        for (item, variable), signal in self.signal_states.items():
            self.written.declared.add(item, variable)
            self.written.declared.points.setdefault((item, variable), signal.point)
            if signal.meaning != meaning(variable):
                self.written.declared.given[(item, variable)] = (signal.meaning, VALUE_TYPES.get(signal.type))
        if self.written is not None:                  # the states the terms are about, declared in the AAS of their subject
            for item, part in parts.items():
                if (knowledge := self.written.declared.knowledge(item)) is not None:
                    part.variables = Variables(id_short="Variables", Knowledge=knowledge)
            asset.variables.Knowledge = self.written.declared.knowledge(None)
        # Who the module serves, observed from its occupation (Occupying and Releasing are about it).
        from aas_model.resource_template.resources import occupied_by, readiness
        from aas_model.submodel_templates.knowledge import Knowledge
        asset.variables.Knowledge = asset.variables.Knowledge or Knowledge(variable={})
        asset.variables.Knowledge.variable["OccupiedBy"] = occupied_by()
        asset.variables.Knowledge.variable.update(readiness())          # its PackML state and unit mode (D64)
        for name, variable in typed.knowledge(derived_from).items():    # what else its type knows of it: what it is loaded with (D84)
            asset.variables.Knowledge.variable.setdefault(name, variable)
        asset.asset_interfaces_mapping_configuration = self.mappings()
        asset.asset_interfaces_mapping_configuration.MappingConfigurations.value.append(self.occupation())
        if (load := typed.loaded(derived_from)) is not None:            # with nothing yet: a person says what was put in
            from aas_model.submodel_templates.parameters import ResourceParameters
            asset.parameters = ResourceParameters(id_short="Parameters", parameter={typed.LOAD: load[0]})
            asset.asset_interfaces_mapping_configuration.MappingConfigurations.value.append(load[1])
        elif (nest := typed.nest(derived_from)) is not None:            # how many places are taken is state
            from aas_model.submodel_templates.parameters import ResourceParameters
            asset.parameters = ResourceParameters(id_short="Parameters", parameter={typed.NEST: nest})
        if (state := self.observed(None)) is not None:
            asset.asset_interfaces_mapping_configuration.MappingConfigurations.value.append(state)
        if (found := self.places()) is not None:
            from aas_model.submodel_templates.knowledge import Knowledge
            variables, mapping = found
            if asset.variables.Knowledge is None:
                asset.variables.Knowledge = Knowledge(variable={})
            asset.variables.Knowledge.variable.update(variables)
            asset.asset_interfaces_mapping_configuration.MappingConfigurations.value.append(mapping)
        for item, part in parts.items():
            if (state := self.observed(item)) is not None:
                part.asset_interfaces_mapping_configuration = Aimc(
                    id_short="AssetInterfacesMappingConfiguration", MappingConfigurations=AimcMappingConfigurations(value=[state]))
        return [(Module.model_validate(asset.model_dump()), asset_id),
                *[(Component.model_validate(part.model_dump()), component_identity(spec, item)[2])
                  for item, part in parts.items()]]


PLANNED_FOR = "PlannedFor"                          # marks a value of the product a planned skill rests on: true of that skill alone


def capability_property(name: str, iri: str, value: CapabilityProperty, derived: bool, planned: bool = False):
    """A property of a capability: a value, the values it takes (IDTA 02020's list) or a range, in a
    unit; ``derived``: a skill sets it; ``planned``: what the skill was planned for."""
    marks = [Qualifier(type_="Unit", value=value.unit, kind="ConceptQualifier")] if value.unit else []
    if derived:
        marks.append(Qualifier(type_="Derived", value="true", kind="ConceptQualifier"))
    if planned:
        marks.append(Qualifier(type_=PLANNED_FOR, value="true", kind="ConceptQualifier"))
    about = dict(id_short="Value", supplemental_semantic_ids=[iri], display_name={"en": name},
                 description=value.description, qualifiers=marks)
    if value.values:
        kind = "xs:string" if all(isinstance(v, str) for v in value.values) else "xs:double"
        return model.StatedProperty(PropertySubmodelList={"Value": cd.PropertySubmodelList(
            type_value_list_element="Property", value_type_list_element=kind,
            value=[Property(value=text(v), value_type=kind) for v in value.values], **about)})
    if value.value is None:
        return model.StatedProperty(PropertyRange={"Value": cd.PropertyRange(
            min=text(value.minimum), max=text(value.maximum), value_type="xs:double", **about)})
    kind = "xs:boolean" if isinstance(value.value, bool) else "xs:string" if isinstance(value.value, str) else "xs:double"
    return model.StatedProperty(PropertyProperty={"Value": cd.PropertyProperty(value=text(value.value), value_type=kind, **about)})


def capability_description(found: list[Offer], stated: dict[str, tuple[str, CapabilitySpec]],
                           named: dict[tuple[str, str], str] | None = None,
                           parts: dict[str, dict[str, ModelReference]] | None = None,
                           *, execution, spec: ModuleSpec | None = None,
                           held: dict[str, list[tuple[str, str]]] | None = None,
                           axes: set[str] | None = None, type_aas: str | None = None) -> model.ModuleCapabilityDescription | None:
    """The capabilities ``found`` (derived from the skills), each with its meaning (marked Derived),
    the properties its skill sets (marked Derived), the facts ``stated`` for its class (meaning ->
    (name, what is stated)), and the skill realizing it (CapabilityRealizedBy, a reference into the
    Skills submodel; the skill does not refer back). A skill that is described but not built offers
    it only after a reconfiguration (Availability). Two skills offering one capability: each gets a
    container of its own, named after the capability and the skill, unless ``named`` (capability,
    skill element) -> idShort keeps the name it has. ``parts``: what the skill of each is composed
    of (``capabilities.composition``); a capability only a plan would realize says it itself
    (``Offer.composed_of``). Every capability it uses is named, also a single one, where IDTA 02020 has
    a composition of two at least. ``execution`` (``execution_form.Execution``): what writing what each needs and changes in the
    execution model needs, and where the declarations its terms make are collected. ``type_aas``: the id of the module's Type AAS, whose
    capability of that class says what it needs and changes (``typed``); where it has none, the vocabulary does."""
    from .capabilities import constrain_offer, vocabulary            # it builds on this module's helpers
    containers, count, named = {}, Counter(o.capability for o in found), named or {}
    # A name stays taken while the skill it names still offers its capability.
    taken = {n for (iri, skill), n in named.items() if any(o.capability == iri and o.skill == skill for o in found)}
    for offer in found:
        name, cap = stated.get(offer.capability, (offer.name, None))
        if cap is None:            # a narrower capability (BottomUpFilling): the machine's facts of the broader one
            broader = (f"{offer.capability.rsplit('/', 1)[0]}/{c}" for c in vocabulary().lineage(offer.name)[1:])
            cap = next((stated[iri][1].model_copy(update={"description": ""}) for iri in broader if iri in stated), None)
        id_short = named.get((offer.capability, offer.skill))
        if id_short is None:
            id_short = name if count[offer.capability] == 1 and name not in taken else f"{name}_{offer.skill_name or 'Planned'}"
            taken.add(id_short)
        # The booleans are xs:boolean in the AAS (model.typed_qualifiers): aas-model cannot convert them.
        marks = [Qualifier(type_="CapabilityRoleQualifier/Offered", value="true", semantic_id=OFFERED, kind="ConceptQualifier"),
                 Qualifier(type_="Derived", value="true", kind="ConceptQualifier")]
        if not offer.built:
            marks.append(Qualifier(type_="Availability", value="AfterReconfiguration", kind="ConceptQualifier"))
        how = (f"realized by {offer.skill_name}" if offer.keys else
               "kept by the resource itself: it changes only what the resource has in its custody" if offer.built else
               "a skill for it can be planned from its components' capabilities")
        capability = Capability(
            id_short="Capability", semantic_id=CAPABILITY, supplemental_semantic_ids=[offer.capability],
            display_name={"en": name}, description=(cap.description if cap else "") or f"{name}, {how}",
            qualifiers=marks)
        properties = {}
        for prop, value in (cap.properties.items() if cap else ()):
            put(properties, prop, capability_property(prop, meaning(prop, value.semantic_id), value, derived=False))
        for found_prop in offer.properties:
            prop = local(found_prop.meaning)
            value = (CapabilityProperty(value=constant(found_prop.value), unit=found_prop.unit) if found_prop.value is not None else
                     CapabilityProperty(minimum=float(found_prop.minimum), maximum=float(found_prop.maximum), unit=found_prop.unit))
            put(properties, prop, capability_property(prop, found_prop.meaning, value, derived=not found_prop.planned, planned=found_prop.planned))
        # A capability only a plan would realize has no skill yet (``offer.planned_offers``).
        realized = {"RealizedBy": model.RealizedBySkill(id_short="RealizedBy", first=capability_path(id_short),
                                                        second=path(offer.keys[0][1], *offer.keys[1:]))} if offer.keys else {}
        used = (parts or {}).get(offer.skill_name, {}) if offer.keys else {}
        if offer.composed_of:
            used = {f"{held}{name}": path(f"{aas}/submodels/CapabilityDescription", (SMC, held), (SMC, name), ("Capability", "Capability"))
                    for aas, held, name in offer.composed_of}
        how_made = offer.skill_name or "Plan"
        composed = cd.ComposedOfSet(id_short="ComposedOfSet", ComposedOfContainer={how_made: cd.ComposedOfContainer(
            id_short=how_made, CapabilityComposedOf={n: cd.CapabilityComposedOf(id_short=n, first=capability_path(id_short), second=r)
                                                     for n, r in used.items()})}) if used else None
        containers[id_short] = model.ModuleCapabilityContainer(
            id_short=id_short, Capability=capability,
            PropertySet={"PropertySet": model.StatedPropertySet(id_short="PropertySet", PropertyContainer=properties)} if properties else {},
            CapabilityRelations=model.ModuleCapabilityRelations(id_short="CapabilityRelations", CapabilityRealizedBy=realized,
                                                                ComposedOfSet=composed))
        source = typed.offered(type_aas, offer.capability)
        if source is not None:
            typed.give(containers[id_short], source, cap.at if cap else None)
        else:
            constrain_offer(containers[id_short], OFFERED_SET, local(offer.capability), execution)
        from .call_form import sent_as, write_call
        # What a type says the product requires is, where no call sends it, the value of the capability's own.
        ranged = {prop for prop, value in properties.items() if next(iter(value.PropertyRange or {}), None)}
        own = {f"Required{prop}": path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "PropertySet"), (SMC, prop),
                                       ("Range" if prop in ranged else "Property", "Value")) for prop in properties}
        if spec is not None and offer.keys and offer.skill_name in spec.composites:
            # D40: what the composite is sent, bound by meaning (``call_form``); a constant of the skill is sent nothing
            write_call(containers[id_short], id_short, local(offer.capability), offer.skill_name, spec, used, held, axes,
                       of_type=source is not None, own={k: v for k, v in own.items() if k.removeprefix("Required") not in ranged})
        elif source is not None:                     # no call yet
            sent_as(containers[id_short].CapabilityRelations, {}, own)
    if not containers:
        return None
    return model.ModuleCapabilityDescription(id_short="CapabilityDescription", CapabilitySet={
        OFFERED_SET: model.ModuleCapabilitySet(id_short=OFFERED_SET, CapabilityContainer=containers)})


_OFFERS: dict[str, tuple[Offer, ...]] = {}         # spec (as JSON) -> what its skills offer


def lean(spec: ModuleSpec) -> list[dict]:
    """The AASs of the module and its components with only what the derivation reads, the Skills:
    the other submodels (the interface above all) take seconds."""
    describer = Describer(spec, next(iter(spec.targets)), None, None, None, None)
    describer.derive = False
    envs = []
    for asset, asset_id in describer.build():
        kept = asset.model_copy(update={f: None for f in type(asset).model_fields
                                        if f != "skills" and hasattr(getattr(asset, f), "id_short")})
        model.inject_ids(kept)
        envs.append(model.environment(kept, asset_id))
    return envs


def offers(spec: ModuleSpec) -> list[Offer]:
    """The capabilities the module's skills offer (modreg.derive); once per spec."""
    key = spec.model_dump_json()
    if key not in _OFFERS:
        _OFFERS[key] = tuple(derived_offers(project(lean(spec), structure=False)))
    return list(_OFFERS[key])


def describe_with_record(spec: ModuleSpec, target: str, snap: Snapshot | None = None, drift: Drift | None = None,
                         spec_path: str | None = None, opcua: str | None = None) -> tuple[list[dict], dict]:
    """The profiles of the module (the first) and of its components, and the integrator's record of
    what was built (``record``); with a snapshot, values, hashes and the sync state are the running ones."""
    describer = Describer(spec, target, snap, drift, spec_path, opcua)
    built = describer.build()
    return [model.profile(asset, global_asset_id=asset_id) for asset, asset_id in built], record(describer, built[0][0])


def record(describer: Describer, module: Module) -> dict:
    """The record of what was built, as a Control Configuration submodel (ARSO's module), kept outside
    the module's AAS: the AAS of ``module`` with only that submodel, and that submodel taken out."""
    holder = module.model_copy(update={f: None for f in type(module).model_fields if hasattr(getattr(module, f), "id_short")})
    holder.control_configuration = describer.control_configuration()
    model.inject_ids(holder)
    env = model.environment(holder)
    return next(sm for sm in env["submodels"] if sm["idShort"] == "ControlConfiguration")


def describe_all(spec: ModuleSpec, target: str, snap: Snapshot | None = None, drift: Drift | None = None,
                 spec_path: str | None = None, opcua: str | None = None) -> list[dict]:
    """The profiles of the module (the first) and of its components; with a snapshot, values, hashes
    and the sync state are the running ones. What a capability needs and changes is written in the execution model
    (docs/execution-model.md), the capability's ConstraintSet keeping only what is for matching."""
    return [model.profile(asset, global_asset_id=asset_id)
            for asset, asset_id in Describer(spec, target, snap, drift, spec_path, opcua).build()]


def describe(spec: ModuleSpec, target: str, snap: Snapshot | None = None, drift: Drift | None = None,
             spec_path: str | None = None, opcua: str | None = None) -> dict:
    """The module's own profile (its components have theirs: ``describe_all``)."""
    return describe_all(spec, target, snap, drift, spec_path, opcua)[0]
