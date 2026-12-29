"""The SkillInvocation of a capability a composite skill realizes (D40, 4.13 step 3), written from what each input of the composite's
Operation means (``modplan.bind``): the unit's element of that meaning (a Fluent of the unit subject), else what the unit's
product requires (a requirement subject), else what follows from where things are (where along the axis the input is handed
to a tool's tip is InsertDepth below the unit's rim: the axis's origin less the mount of the shuttle holding the unit, less the
unit's RimHeight, plus the InsertDepth of a capability the composite is made of, ``FRAMED``; the capability gains the shuttle
as a subject and the container's being on it as a Pre), else the property of that meaning of a capability the
composite is made of (a module constant), else a new Range of the offered capability (a free input, within the input's own
limits). The caller's
``Session`` (the occupation session the module accepts commands under) is the IRI of the task it serves, the occupant
(``OccupantSubject``, D50), as the module keeps it as its owner.
"""
from __future__ import annotations

from aas_model.constants import LAB
from aas_model.submodel_templates.execution import (
    SkillInvocation, ConditionSet, EffectSet, EndTerms, ExecutionSubject, FormulaOperand, InvariantTerms, OneOfEffects, Outcome,
    OutcomeCondition, PreTerms,
    RequirementSubject, SubjectElement, SubjectSet, TermValue, TermValueReference, condition, effect, expected_outcome, fluent, individual,
    name_capability_terms, type_element, type_reference,
)
from aas_model.product_template.asset import LiquidProduct
from aas_model.resource_template.references import parameter_ref
from aas_model.resource_template.resources import liquid_measured
from aas_pydantic import Key, ModelReference

from modgen import binding
from modgen.spec import CapabilityProperty, ModuleSpec, always, walk
from modplan.bind import bind

from . import typed
from .model import StatedPropertySet, type_aas
from .execution_form import TASK_REF, UNIT_TYPE, local, skill_start
from .profile import CAPABILITIES, OFFERED_SET, SMC, capability_property, judgements, meaning, path

SESSION = "Session"
WEIGHT = "FillWeight"           # a result: the weight of what was filled in
# Meanings read through the frame chain: the formula over the axis's origin and the carrier's mount (both as absolute Z), the
# unit's rim (its RimHeight) and a module constant (InsertDepth; vocabulary 0.23).
FRAMED = {"InsertPosition": "AxisOrigin - Mount - RimHeight + InsertDepth"}
# Which place of a nest a call is about (D92), from 1. The places are taken in turn, and what is counted as the call starts says how many
# are gone: the pieces left of a full nest, or the places taken. A call's Start effects are written before its inputs are read (5.6), so
# the piece or place it takes itself is counted already.
SLOT = "Slot"
PLACE = {"MaterialAmount": "Capacity - Counted", "PlacesTaken": "Counted"}
CARRIER_TYPE = "Shuttle"


def sent_as(relations, sent: dict[str, ModelReference], asked: dict[str, ModelReference] | None = None) -> None:
    """An effect whose operand is a property of the capability itself (written before the SkillInvocation, from a constraint such as the
    vocabulary's ``ContentVolume = FillVolume``) has what the SkillInvocation sends for it: the Operation's input of the property's
    meaning (``sent``: property name -> input). The property may be a Range, which as an operand would be a free choice
    (section 9), while the SkillInvocation sends the requirement; the input is the one value both read. Likewise an effect whose
    operand is what the product requires (a type's: it knows no call), by the name of that subject (``asked``)."""
    effects = relations.EffectSet
    for held in (effects.Start, effects.End) if effects is not None else ():
        for term in held.term.values() if held is not None else ():
            keys = getattr(getattr(getattr(term, "Term_01", None), "value", None), "key", ())
            at = next((i for i, k in enumerate(keys) if k.type_ == SMC and k.value in ("PropertySet", "SubjectSet")), None)
            if at is None or at + 1 >= len(keys):
                continue
            own = keys[at].value == "PropertySet" and at + 2 < len(keys) and keys[at + 2].value == "Value"
            source = (sent if own else asked or {} if keys[at].value == "SubjectSet" else {}).get(keys[at + 1].value)
            if source is not None:
                term.Term_01 = TermValueReference(value=source)


def place_of(relations, own: ModelReference, derived_from: str | None) -> FormulaOperand | None:
    """Which place of the module's nest the call is about, where the capability takes one piece or one place as it starts (``PLACE``)
    and its type says how many there are; None where it says neither. ``own``: the capability's subject that is the module."""
    start = relations.EffectSet.Start if relations.EffectSet is not None else None
    for term in start.term.values() if start is not None else ():
        counted = next((n for n in PLACE if f"{LAB}{n}" in (getattr(term.Term_00, "supplemental_semantic_ids", None) or [])), None)
        if counted is None or getattr(term.Term_01, "value", None) not in ("1", "1.0"):
            continue
        arguments = {"Counted": SubjectElement(own, type_element("Module", "Variables", "Knowledge", counted), f"{LAB}{counted}")}
        if counted == "MaterialAmount":
            load = typed.loaded(derived_from)
            if load is None or load[0].Capacity is None:
                return None
            arguments = {"Capacity": parameter_ref(typed.LOAD, "Capacity"), **arguments}
        return FormulaOperand.of(PLACE[counted], **arguments)
    return None


def what_it_makes(relations, spec: ModuleSpec, composite_name: str, unit, subject, variable) -> None:
    """The End effects on the unit that follow from what the composite runs, beside the capability's own (the vocabulary's,
    written before the SkillInvocation):
    - a result named after what the unit knows of itself (FillWeight) assigns the Operation's output to it, unless the End
      already says what becomes of that property (ContentVolume, predicted as what the SkillInvocation sends: the planner needs it before
      the run);
    - what its steps' capabilities say of the product as a literal, in the order the steps run (Dosing: Weighed false, then
      Weighing: Weighed true), unless the End says it already;
    - the weight of what it filled in corrects how much liquid it has left, counted by the volume when the call started
      (aas-model's ``liquid_measured``, D84);
    - a property that classifies a measured one (vocabulary 0.18: FillResult of FillWeight): InTolerance where the output lies
      within what the product requires of it, as it normally does, else OutOfTolerance (D40: a OneOf whose outcomes have
      Conditions; D77 (3): the expected one);
    - what the composite judges the product to be (vocabulary 0.39, ``profile.judgements``: InspectionResult) assigns the
      Operation's output to it, and a OneOf has an outcome per value, told apart by it, the good one the expected one. Each
      outcome restates its value: the planner, which cannot know the answer, has an effect per branch (D79 (1))."""
    from .capabilities import vocabulary
    voc, composite = vocabulary(), spec.composites[composite_name]
    effects = relations.EffectSet or EffectSet()
    end = effects.End or EndTerms()

    def said(meant: str) -> bool:
        return any(meant in (getattr(getattr(t, "Term_00", None), "supplemental_semantic_ids", None) or []) for t in end.term.values())

    def judged(meant: str) -> bool:
        """Whether the End has the outcomes that tell apart what becomes of the property (a type's)."""
        return any(isinstance(t, OneOfEffects) and any(meant in (e.Term_00.supplemental_semantic_ids or [])
                                                       for o in t.outcome.values() for e in o.term.values()) for t in end.term.values())

    def put(term) -> None:
        end.term[f"Term_{len(end.term):02d}"] = term

    measured = []
    for result in composite.results:
        if result in unit_knowledge() and not said(f"{LAB}{result}"):
            put(effect(f"{LAB}{result}", unit(), "assign", variable(result), description=f"Unit's {result} measured"))
            measured.append(result)
    literal = {}
    for step in always(composite.execute):
        realized = voc.realized(step.skill)
        for s in voc.constraints(realized) if realized else ():
            if s.kind == "Post" and voc.product(s.prop) and s.expression.op == "=" and isinstance(s.expression.operand, (bool, float, int)):
                literal[s.prop] = s.expression.operand
    for prop, value in literal.items():
        if not said(f"{LAB}{prop}"):
            text = str(value).lower() if isinstance(value, bool) else str(float(value))
            put(effect(f"{LAB}{prop}", unit(), "assign", TermValue(value=text, value_type="xs:boolean" if isinstance(value, bool) else "xs:double"),
                       description=f"Unit {prop} {text}"))
    if WEIGHT in measured and not said(f"{LAB}MaterialAmount"):
        start = effects.Start.term.values() if effects.Start is not None else ()
        counted = next((t.Term_01.value for t in start if f"{LAB}MaterialAmount" in (t.Term_00.supplemental_semantic_ids or [])
                        and isinstance(t.Term_01.value, ModelReference)), None)              # by volume; a stopper is counted as one
        if counted is not None:
            density = subject("RequiredDensity", RequirementSubject.of(f"{LAB}Density", display_name={"en": "Density of the liquid"}),
                              lambda s: isinstance(s, RequirementSubject) and s.value.key[0].value == f"{LAB}Density")
            put(liquid_measured(subject("Resource", None, lambda s: False), variable(WEIGHT), density, counted))
    for result in measured:
        for classifier in voc.classifying(result):
            if said(f"{LAB}{classifier}") or judged(f"{LAB}{classifier}"):
                continue
            iri = f"{LAB}{result}"
            required = subject(f"Required{result}", RequirementSubject.of(iri, display_name={"en": f"Required {result}"}),
                               lambda s, iri=iri: isinstance(s, RequirementSubject) and s.value.key[0].value == iri)
            put(OneOfEffects(description=f"{classifier} of the {result}", outcome={
                outcome: Outcome(supplemental_semantic_ids=[f"{LAB}{outcome}"],
                                 qualifiers=[expected_outcome()] if outcome == "InTolerance" else [],
                                 Condition=OutcomeCondition(term={"Term_00": condition(iri, unit(), op, required, description=text)}),
                                 term={"Term_00": effect(f"{LAB}{classifier}", unit(), "assign", individual(f"{LAB}{outcome}"),
                                                         description=text)})
                for outcome, op, text in (("InTolerance", "in", f"{result} in tolerance"),
                                          ("OutOfTolerance", "notin", f"{result} out of tolerance"))}))
    for prop, (result, good, bad) in judgements(spec, composite_name).items():
        if said(f"{LAB}{prop}"):
            continue
        iri = f"{LAB}{prop}"
        put(effect(iri, unit(), "assign", variable(prop), description=f"Unit's {prop} from {result}"))
        if judged(iri):
            continue
        put(OneOfEffects(description=f"{prop} of the unit", outcome={
            value: Outcome(supplemental_semantic_ids=[f"{LAB}{value}"], qualifiers=[expected_outcome()] if value == good else [],
                           Condition=OutcomeCondition(term={"Term_00": condition(iri, unit(), "eq", individual(f"{LAB}{value}"),
                                                                                 description=f"{prop} {value}")}),
                           term={"Term_00": effect(iri, unit(), "assign", individual(f"{LAB}{value}"), description=f"{prop} {value}")})
            for value in (good, bad)}))
    if end.term:
        effects.End, relations.EffectSet = end, effects


def axes_by_spec(spec: ModuleSpec) -> set[str]:
    """The equipment with an origin coordinate (``<item>Origin``, as ``profile.Describer.coordinates`` writes it): an axis with
    a location."""
    return {item for item, eq in spec.equipment.items() if eq.location is not None and eq.position is not None}


def axes_by_aas(module: dict) -> set[str]:
    """The same, read from the module's coordinates: those meaning AxisOrigin, named ``<item>Origin``."""
    from modreg.frames import coordinates
    from .plancheck import semantic_ids
    return {name.removesuffix("Origin") for name, c in coordinates(module).items()
            if name.endswith("Origin") and f"{LAB}AxisOrigin" in semantic_ids(c)}


def origins(spec: ModuleSpec, composite, name: str, axes: set[str]) -> list[str]:
    """The axes (of ``axes``) the composite's input ``name`` is handed to, in a step's binding or its formula."""
    found = []
    for step in walk(composite.execute):
        decl = spec.skills.get(step.skill)
        if decl is None or decl.equipment not in axes:
            continue
        for v in step.bind.values():
            names = [v] if isinstance(v, str) and v in composite.parameters else (
                binding.parse(v).names if isinstance(v, str) and binding.kind(v, composite.parameters) == "formula" else [])
            if name in names and decl.equipment not in found:
                found.append(decl.equipment)
    return found


def unit_knowledge() -> set[str]:
    """What the unit's type declares of every unit (its Knowledge, by meaning)."""
    return set(LiquidProduct.knowledge())


def requirements(cls: str) -> set[str]:
    """What a product may require of a capability of the class: the properties that describe it, but what a unit holds."""
    from .capabilities import vocabulary
    return {p for c in vocabulary().lineage(cls) for p in vocabulary().describing(c)} - unit_knowledge()


def input_meaning(spec: ModuleSpec, composite, name: str) -> str:
    """What the composite's input ``name`` means: as declared, else what the step input it is handed to means, else its name."""
    declared = composite.parameters[name].meaning
    if declared:
        return local(declared)
    for step in walk(composite.execute):
        for p, v in step.bind.items():
            decl = spec.skills.get(step.skill)
            if v == name and decl is not None and p in decl.parameters and decl.parameters[p].meaning:
                return local(decl.parameters[p].meaning)
    return name


def held_by_spec(spec: ModuleSpec) -> dict[str, list[tuple[str, str]]]:
    """The properties with a value of each capability the module spec's primitives realize (``<item><class>``, as
    ``capabilities.composition`` names them): (name, meaning)."""
    from .capabilities import vocabulary
    found = {}
    for skill, decl in spec.skills.items():
        realized = vocabulary().realized(skill)
        if realized and decl.capability is not None:
            found.setdefault(f"{decl.equipment}{realized}", [(name, local(meaning(name, value.semantic_id)))
                                                              for name, value in decl.capability.values.items() if value.value is not None])
    return found


def held_by_aas(components: list[dict]) -> dict[str, list[tuple[str, str]]]:
    """The same, read from the components' Capability Descriptions: a PropertySet entry whose Value is a Property with a
    value, its meaning the Value's supplemental semanticId."""
    from modsync.aasjson import children
    found = {}
    for env in components:
        description = next((s for s in env.get("submodels", []) if s.get("idShort") == "CapabilityDescription"), None)
        for held in children(description):
            for box in children(held):
                props = next((c for c in children(box) if c.get("idShort") == "PropertySet"), None)
                for prop in children(props):
                    value = next((v for v in children(prop) if v.get("idShort") == "Value"), None)
                    if value and value.get("modelType") == "Property" and value.get("value") not in (None, ""):
                        meant = (value.get("supplementalSemanticIds") or [{}])[0].get("keys", [{}])[0].get("value") or prop["idShort"]
                        found.setdefault(f"{held['idShort']}{box['idShort']}", []).append((prop["idShort"], local(meant)))
    return found


def write_call(container, id_short: str, cls: str, composite_name: str, spec: ModuleSpec, parts: dict[str, ModelReference],
               held: dict[str, list[tuple[str, str]]] | None = None, axes: set[str] | None = None, of_type: bool = False,
               own: dict[str, ModelReference] | None = None) -> None:
    """Give the offered capability ``container`` (``id_short`` in the offered set, of the class ``cls``) the SkillInvocation of the composite
    ``composite_name`` that realizes it; ``parts``: what the composite is made of (``capabilities.composition``); ``held``: the
    properties with a value of each part (``held_by_aas``; by default ``held_by_spec``); ``axes``: the equipment with an origin
    coordinate (``axes_by_aas``; by default ``axes_by_spec``); ``of_type``: what it needs and changes is its type's
    (``typed.give``), which says where the shuttle stands too; ``own``: the capability's own fixed value of what a type says the product
    requires, by the name of that subject, for what the composite does not take as an input (a skill planned for 2 mL)."""
    held = held_by_spec(spec) if held is None else held
    axes = axes_by_spec(spec) if axes is None else axes
    from .capabilities import vocabulary
    composite = spec.composites[composite_name]
    relations = container.CapabilityRelations
    if container.SubjectSet is None:
        container.SubjectSet = SubjectSet.of(Resource=ExecutionSubject(
            display_name={"en": "This module"}, description="The resource owning the capability.",
            value=ModelReference(key=(Key(type_="AssetAdministrationShell", value="{aas_id}"),))))
    subjects = container.SubjectSet.SubjectContainer

    def subject(name: str, made, same) -> ModelReference:
        """The subject of that name (the lab's names are the same in every capability, D75), else the one ``same`` finds, else
        ``made`` added as ``name``."""
        found = name if name in subjects else next((n for n, s in subjects.items() if same(s.Subject)), None)
        if found is None:
            subjects.update(SubjectSet.of(**{name: made}).SubjectContainer)
            found = name
        return path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "SubjectSet"), (SMC, found))

    unit_type = type_reference(UNIT_TYPE)
    unit = lambda: subject("Unit", ExecutionSubject(display_name={"en": "Unit of the product"}, description="A unit of a product.",  # noqa: E731
                                            value=unit_type), lambda s: s.value == unit_type)
    occupant = lambda: subject("Task", ExecutionSubject(display_name={"en": "Task served"}, description="The task occupying the resource.",  # noqa: E731
                                                value=TASK_REF), lambda s: s.value == TASK_REF)

    # The properties with a value of the capabilities the composite's steps realize, and which of them each input is handed to.
    properties, preferred, seen = {}, {}, set()
    for step in walk(composite.execute):
        decl = spec.skills.get(step.skill)
        realized = vocabulary().realized(step.skill)
        key = f"{decl.equipment}{realized}" if decl is not None and realized else None
        part = parts.get(key) if key else None
        if part is None:
            continue
        handles = []
        for name, meant in held.get(key, ()):
            ref = ModelReference(key=(*part.key[:-1], Key(type_=SMC, value="PropertySet"), Key(type_=SMC, value=name),
                                      Key(type_="Property", value="Value")))
            if key not in seen:                     # two steps of one capability: its properties once
                properties.setdefault(meant, []).append(ref)
            handles.append(ref)
        seen.add(key)
        for p, v in step.bind.items():
            names = [v] if isinstance(v, str) and v in composite.parameters else (
                binding.parse(v).names if isinstance(v, str) and binding.kind(v, composite.parameters) == "formula" else [])
            for name in names:
                preferred.setdefault(name, []).extend(handles)

    meanings = {name: input_meaning(spec, composite, name) for name in composite.parameters}
    axis = {name: found[0] for name in composite.parameters if len(found := origins(spec, composite, name, axes)) == 1}
    found = bind(meanings, unit_knowledge(), requirements(cls), properties, preferred, vocabulary().narrower,
                 framed={meanings[name] for name in axis if meanings[name] in FRAMED})
    carrier_type = type_reference(CARRIER_TYPE)
    carrier = lambda: subject("Shuttle", ExecutionSubject(display_name={"en": "Shuttle holding it"}, description="A carrier.",  # noqa: E731
                                               value=carrier_type),
                              lambda s: s.value == carrier_type)
    variable = lambda name: ModelReference(key=(*skill_start(composite_name), Key(type_="Property", value=name)))  # noqa: E731
    inputs = [(variable(SESSION), occupant())]           # the task's IRI, as it is (D50)
    for name, source in found.items():
        iri = meaning(source.meaning)
        if source.meaning == SLOT and (place := place_of(relations, subject("Resource", None, lambda s: False), type_aas(spec.aas.derived_from))):
            inputs.append((variable(name), place))
        elif source.kind == "unit":
            inputs.append((variable(name), fluent(iri, unit())))
        elif source.kind == "requirement":
            inputs.append((variable(name), subject(f"Required{source.meaning}", RequirementSubject.of(iri, display_name={"en": f"Required {source.meaning}"}),
                                                   lambda s, iri=iri: isinstance(s, RequirementSubject) and s.value.key[0].value == iri)))
        elif source.kind == "frames":
            if name not in axis:                    # the meaning is framed, but this input is handed to no one axis
                raise ValueError(f"{composite_name}.{name}: {source.meaning} needs the one axis it is handed to")
            origin = path("{aas_id}/submodels/Variables", (SMC, "Measurements"), (SMC, "Coordinates"), (SMC, f"{axis[name]}Origin"))
            held_by = carrier()
            depth = properties.get("InsertDepth", [])
            if len(depth) != 1:                     # the module constant the tip goes below the rim by
                raise ValueError(f"{composite_name}.{name}: {source.meaning} needs one InsertDepth of the capabilities it is "
                                 f"made of, found {len(depth)}")
            inputs.append((variable(name), FormulaOperand.of(
                FRAMED[source.meaning],
                AxisOrigin=SubjectElement(ModelReference(key=(Key(type_="AssetAdministrationShell", value="{aas_id}"),)),  # a fresh THIS_AAS
                                          origin, f"{LAB}AbsoluteZ"),
                Mount=SubjectElement(held_by, type_element(CARRIER_TYPE, "Variables", "Measurements", "Coordinates", "Mount"),
                                     f"{LAB}AbsoluteZ"),
                RimHeight=SubjectElement(unit(), type_element(UNIT_TYPE, "Variables", "Knowledge", "RimHeight"),
                                         f"{LAB}RimHeight"),
                InsertDepth=SubjectElement(ModelReference(key=(Key(type_="AssetAdministrationShell", value="{aas_id}"),)),
                                           depth[0], f"{LAB}InsertDepth"))))                # a fresh THIS_AAS too
            on_it = condition(f"{LAB}HeldBy", unit(), "eq", held_by, description="Container on the shuttle")
            sets = relations.ConditionSet or ConditionSet()
            pre = sets.Pre or PreTerms()
            if not typed.states(relations, on_it):
                pre.term[f"Term_{len(pre.term):02d}"] = on_it
                sets.Pre, relations.ConditionSet = pre, sets
        elif source.kind == "property":
            inputs.append((variable(name), source.handle))
        else:
            p = composite.parameters[name]
            # A module that states nothing of the capability has no set of its properties yet.
            held = container.PropertySet.setdefault("PropertySet", StatedPropertySet(id_short="PropertySet", PropertyContainer={}))
            held.PropertyContainer[name] = capability_property(
                name, iri, CapabilityProperty(minimum=p.minimum, maximum=p.maximum, unit=p.unit), derived=True)
            inputs.append((variable(name), path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "PropertySet"), (SMC, name),
                                                ("Range", "Value"))))
    # The module takes the call only from its occupant, the task the Session names: it serves the task throughout (Occupying,
    # D35, D50). The call failed where it answers an error code.
    this = path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "SubjectSet"), (SMC, "Resource"))
    serves = condition(f"{LAB}OccupiedBy", this, "eq", occupant(), description="Serves the task")
    sets = relations.ConditionSet or ConditionSet()
    held = sets.Invariant or InvariantTerms()
    if not typed.states(relations, serves):
        held.term[f"Term_{len(held.term):02d}"] = serves
        sets.Invariant, relations.ConditionSet = held, sets
    relations.SkillInvocation = SkillInvocation.of(inputs, error_code=variable("ErrorID"))
    sent_as(relations, {meaning(source.meaning).rsplit("/", 1)[-1]: variable(name) for name, source in found.items()},
            {**(own or {}), **{source.key[-1].value: sent for sent, source in inputs[1:] if isinstance(source, ModelReference)
                               and source.key[-2].value == "SubjectSet"}})
    what_it_makes(relations, spec, composite_name, unit, subject, variable)
    stated = spec.capabilities.get(id_short)
    if stated is not None and stated.at is not None:
        held_by = carrier()
        place = path("{aas_id}/submodels/Variables", (SMC, "Measurements"), (SMC, "Coordinates"), (SMC, stated.at))
        # The unit at the module's point (vocabulary 0.17: a unit is where the resource holding it is): the shuttle holding it there.
        there = [] if of_type else [condition(f"{LAB}HeldBy", unit(), "eq", held_by, description="Container on the shuttle"),
                                    condition(f"{LAB}Location", held_by, "eq", place, description=f"Shuttle at {stated.at}")]
        if stated.landed:                            # of this machine, also where its type does not ask for it
            there.append(condition(f"{LAB}Landed", held_by, "eq", TermValue(value="true", value_type="xs:boolean"), description="Shuttle landed"))
        sets = relations.ConditionSet or ConditionSet()
        pre = sets.Pre or PreTerms()
        for term in there:
            if not typed.states(relations, term):
                pre.term[f"Term_{len(pre.term):02d}"] = term
        if pre.term:
            sets.Pre, relations.ConditionSet = pre, sets
    name_capability_terms(relations, container.SubjectSet)                # what was added after the build: named as the validator names terms
