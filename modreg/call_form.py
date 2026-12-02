"""The Call of a capability a composite skill realizes (D40, 4.13 step 3), written from what each input of the composite's
Operation means (``modplan.bind``): the unit's element of that meaning (a Fluent of the unit subject), else what the unit's
product requires (a requirement subject), else the property of that meaning of a capability the composite is made of (a
station constant), else a new Range of the offered capability (a free input, within the input's own limits). The caller's
``Session`` (the occupation session the module accepts commands under) is the uuid of the unit it serves, as a station's
queue holds it (D35).
"""
from __future__ import annotations

from aas_model.submodel_templates.execution import Call, ExecutionSubject, RequirementSubject, Subjects, fluent, type_reference
from aas_model.product_template.asset import LiquidProduct
from aas_pydantic import Key, ModelReference

from modgen import binding
from modgen.spec import CapabilityProperty, ModuleSpec, walk
from modplan.bind import bind

from .execution_form import UNIT_TYPE, local, skill_start
from .profile import CAPABILITIES, OFFERED_SET, SMC, capability_property, meaning, path

SESSION = "Session"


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
               held: dict[str, list[tuple[str, str]]] | None = None) -> None:
    """Give the offered capability ``container`` (``id_short`` in the offered set, of the class ``cls``) the Call of the composite
    ``composite_name`` that realizes it; ``parts``: what the composite is made of (``capabilities.composition``); ``held``: the
    properties with a value of each part (``held_by_aas``; by default ``held_by_spec``)."""
    held = held_by_spec(spec) if held is None else held
    from .capabilities import vocabulary
    composite = spec.composites[composite_name]
    relations = container.CapabilityRelations
    if relations.Subjects is None:
        relations.Subjects = Subjects(value=[ExecutionSubject(display_name={"en": "This module"}, description="The resource owning the capability.",
                                                              value=ModelReference(key=(Key(type_="AssetAdministrationShell", value="{aas_id}"),)))])
    subjects = relations.Subjects.value

    def subject(made, same) -> ModelReference:
        index = next((i for i, s in enumerate(subjects) if same(s)), None)
        if index is None:
            subjects.append(made)
            index = len(subjects) - 1
        return path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "CapabilityRelations"),
                    ("SubmodelElementList", "Subjects"), ("ReferenceElement", str(index)))

    unit_type = type_reference(UNIT_TYPE)
    unit = lambda: subject(ExecutionSubject(display_name={"en": "Unit of the product"}, description="A unit of a product.",  # noqa: E731
                                            value=unit_type), lambda s: s.value == unit_type)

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

    found = bind({name: input_meaning(spec, composite, name) for name in composite.parameters},
                 unit_knowledge(), requirements(cls), properties, preferred, vocabulary().narrower)
    variable = lambda name: ModelReference(key=(*skill_start(composite_name), Key(type_="Property", value=name)))  # noqa: E731
    inputs = [(variable(SESSION), unit(), True)]
    for name, source in found.items():
        iri = meaning(source.meaning)
        if source.kind == "unit":
            inputs.append((variable(name), fluent(iri, unit())))
        elif source.kind == "requirement":
            inputs.append((variable(name), subject(RequirementSubject.of(iri, display_name={"en": f"Required {source.meaning}"}),
                                                   lambda s, iri=iri: isinstance(s, RequirementSubject) and s.value.key[0].value == iri)))
        elif source.kind == "property":
            inputs.append((variable(name), source.handle))
        else:
            p = composite.parameters[name]
            held = container.PropertySet.get("PropertySet")
            held.PropertyContainer[name] = capability_property(
                name, iri, CapabilityProperty(minimum=p.minimum, maximum=p.maximum, unit=p.unit), derived=True)
            inputs.append((variable(name), path(CAPABILITIES, (SMC, OFFERED_SET), (SMC, id_short), (SMC, "PropertySet"), (SMC, name),
                                                ("Range", "Value"))))
    relations.Call = Call.of(inputs)
