"""What a module's AAS describes, as a module spec without wiring (``described``): the components
are the equipment, a component's skills the skill primitives, a skill of the module of the kind
Composite a module level skill with its flow, the steps of the module's own Reset and Stop the
procedures. What the module could not carry out is refused while reading (``NotDescribed``), by the
rules a module spec is checked by."""
from __future__ import annotations

import re

from modgen.spec import (AllOf, AnyOf, Comparison, Composite, Decision, Equipment, Input, ModuleSpec, Parallel, Parameter,
                         Skill, Step)

from .aasjson import BASE, also, at, children, parts, qualifier, skills_in, submodel, target, variables

PRIMITIVE, COMPOSITE, CONTROL = (f"{BASE}/skill/{kind}" for kind in ("Primitive", "Composite", "ModuleControl"))
# The kinds of step a module built by the module rules can run (rule set 2: parallel blocks and decisions).
RUNS = ("step", "parallel", "decision", "conditional")
IEC = {"xs:double": "LREAL", "xs:boolean": "BOOL", "xs:short": "INT", "xs:int": "DINT", "xs:unsignedShort": "UINT"}


class NotDescribed(ValueError):
    """The AAS does not describe a module in the way the module rules need."""



# The ST of a relation's or connective's symbol (its supplemental semantic id, by its name in its content dictionary).
ST = {"eq": "=", "neq": "<>", "lt": "<", "leq": "<=", "gt": ">", "geq": ">="}


def connective(term: dict) -> str:
    """The name of a term's symbol (``and``, ``eq``, ...)."""
    return next((s["keys"][0]["value"].rsplit("#", 1)[-1] for s in term.get("supplementalSemanticIds") or []), "")


def st(term: dict) -> str:
    """A term of a primitive's Conditions (ARSO 0.16) as the ST its program checks: a relation of a Fluent (named after what
    it means) and its operand (a Value, an input of the Start Operation, a Formula over them), And, Or, Not."""
    symbol = connective(term)
    parts = [c for c in children(term) if c["idShort"].startswith("Term_")]
    if symbol in ("and", "or"):
        return f" {symbol.upper()} ".join(f"({st(p)})" if connective(p) in ("and", "or") else st(p) for p in parts)
    if symbol == "not":
        return f"NOT ({st(parts[0])})"
    fluent = (at(term, "Term_00").get("supplementalSemanticIds") or [{"keys": [{"value": "?"}]}])[0]["keys"][0]["value"]
    name = fluent.rstrip("/").rsplit("/", 1)[-1]
    operand = at(term, "Term_01") if any(c["idShort"] == "Term_01" for c in children(term)) else None
    if operand is None:
        return name
    if operand["modelType"] == "Property":
        value = operand.get("value")
        value = value.upper() if value in ("true", "false") else value
    elif operand["modelType"] == "ReferenceElement":
        value = operand["value"]["keys"][-1]["value"]
    else:                                   # a Formula: its Text with each $i the name of what its argument reads
        names = [a["second"]["keys"][-1]["value"] for a in children(at(operand, "Arguments"))]
        value = re.sub(r"\$(\d+)", lambda m: names[int(m.group(1))], at(operand, "Text")["value"])
    return f"{name} {ST.get(symbol, symbol)} {value}"


def condition_text(skill: dict, section: str) -> str | None:
    """A section (Pre, Invariant, Post) of a primitive's Conditions as one ST expression; None where it has none."""
    found = at(skill, "Conditions", section)
    terms = children(found) if found else []
    return " AND ".join(st(t) for t in terms) or None


def timeout(element) -> str | None:
    """A primitive's Timeout (ARSO 0.15: a Value in seconds) as the spec writes a duration (``<n>ms``); None where it has none or a
    Formula (a timeout over the skill's parameters the spec cannot state)."""
    value = (at(element, "Value") or {}).get("value") if element else None
    return f"{round(float(value) * 1000)}ms" if value is not None else None

def value_of(text, typ: str):
    """A value as the AAS writes it, as a Python value of the IEC type ``typ``."""
    if text is None:
        return None
    if typ == "BOOL":
        return str(text).strip().lower() == "true"
    return float(text) if typ == "LREAL" else int(float(text))


def parameter(variable: dict) -> Parameter:
    """A skill's parameter from the input variable of its Start operation."""
    typ = IEC[variable["valueType"]]
    default = qualifier(variable, "Default")
    return Parameter(type=typ, unit=qualifier(variable, "Unit"), minimum=value_of(qualifier(variable, "Minimum"), typ),
                     maximum=value_of(qualifier(variable, "Maximum"), typ),
                     default=value_of(variable.get("value") if default is None else default, typ),
                     meaning=next(iter(also(variable)), None))


def inside(inner: Parameter, outer: Parameter) -> bool:
    """Every value ``inner`` allows is one ``outer`` allows: a skill may not offer more than the
    component it hands the value to can do."""
    return ((outer.minimum is None or (inner.minimum is not None and inner.minimum >= outer.minimum))
            and (outer.maximum is None or (inner.maximum is not None and inner.maximum <= outer.maximum)))


def deployment(skill: dict) -> str | None:
    """What a skill's Deployment says: Built, Described, or None (not stated: built)."""
    return (at(skill, "Deployment") or {}).get("value")


def described(module: dict, components: list[dict], name: str = "Module", package: str = "module",
              opcua_root: str = "/Objects/Module") -> ModuleSpec:
    """The module its AAS (``module``) and the AASs of its ``components`` describe, as a module spec
    without wiring: equipment by name, skill primitives, module level skills and procedures.

    ``name``, ``package`` and ``opcua_root`` are what the program says about itself; the AAS is not
    asked for them.
    """
    structure_, skills_ = (submodel(module, n) for n in ("HierarchicalStructures", "Skills"))
    if skills_ is None:
        raise NotDescribed("the module's AAS has no Skills submodel")
    items = {node.get("globalAssetId"): node["idShort"] for node in parts(structure_)}
    equipment = {item: Equipment.model_construct(inputs={}) for item in items.values()}

    skills: dict[str, Skill] = {}
    for env in components:
        shell = env["assetAdministrationShells"][0]
        item = items.get(shell["assetInformation"].get("globalAssetId"))
        if item is None:
            raise NotDescribed(f"{shell['idShort']} is no component the module's Hierarchical Structures name")
        for skill in skills_in(submodel(env, "Skills")):
            start = at(skill, "Start", "Start")
            results = {v["idShort"]: v for v in variables(start, "outputVariables")}
            equipment[item].inputs.update({r: Input.model_construct(type=IEC[v["valueType"]], unit=qualifier(v, "Unit"))
                                           for r, v in results.items()})
            # What ends a primitive: its Conditions and its Timeout (ARSO 0.15: a Value in seconds; before, Completion's string, in
            # an older AAS still its Contract).
            term = lambda *path: (at(skill, *path) or {}).get("value")  # noqa: E731
            skills[skill["idShort"]] = Skill.model_construct(
                equipment=item, parameters={v["idShort"]: parameter(v) for v in variables(start, "inputVariables")},
                results={r: r for r in results}, offered=at(skill, "Start", "InterfaceReference") is not None,
                postcondition=condition_text(skill, "Post") or term("Conditions", "Postcondition") or term("Contract", "Ensures"),
                timeout=timeout(at(skill, "Timeout")) or term("Completion", "Timeout") or term("Contract", "Timeout") or "10s")

    def condition(element: dict, where: str):
        """A decision's condition: a comparison of a parameter of the skill (OperandType parameter:
        SourceElement) or a result of a step (output: StepId, OutputId) with a value, or a group."""
        get = lambda element_, name_: (at(element_, name_) or {}).get("value")  # noqa: E731
        kind = get(element, "ConditionType")
        if kind in ("all", "any"):
            parts = [condition(c, where) for c in sorted(children(at(element, "Conditions")), key=lambda c: int(get(c, "Order") or 0))]
            if not parts:
                raise NotDescribed(f"{where}: an empty group of conditions")
            return AllOf.model_construct(all=parts) if kind == "all" else AnyOf.model_construct(any=parts)
        if kind != "comparison":
            raise NotDescribed(f"{where}: a condition of the kind {kind} (the control compares values only)")
        operand, expected = at(element, "Operand"), at(element, "Expected")
        if get(operand, "OperandType") == "output":
            what = f"{get(operand, 'StepId')}.{get(operand, 'OutputId')}"
        else:
            what = (target(at(operand, "SourceElement")) or [""])[-1]
        raw = get(expected, "Value")
        value = str(raw).strip().lower() == "true" if get(expected, "DataType") == "boolean" else float(raw)
        return Comparison.model_construct(operand=what, op=get(element, "Operator"), value=value)

    def sequence(steps_: dict | None, operation: dict | None, results: dict[str, str] | None = None,
                 where: tuple = ("Steps",), given_: dict | None = None) -> list:
        """The steps below ``steps_`` in their Order. A step's Bindings hand each input of its skill
        a constant (Value), a parameter of the skill it is a step of (SourceElement: an input
        variable of ``operation``), an earlier step's Output (SourceElement) or a Formula over those
        (D40); its Outputs with an OutputId say which results of the command it gives. A step of
        the kind parallel holds Branches, a decision a Condition and two Branches, a conditional a
        Condition and its own Steps. ``where`` is the path of ``steps_`` in the flow, ``given_`` the
        Outputs read so far (their path -> "<step>.<result>")."""
        inputs = {v["idShort"]: parameter(v) for v in variables(operation, "inputVariables")}
        given_ = {} if given_ is None else given_

        def source(reference: dict | None):
            """What a reference hands: an input of the skill, or an earlier step's result (<step>.<result>)."""
            keys = target(reference)
            # The longest path that ends the reference: a step in a branch ends with what a step of the flow does too.
            done = max(((len(path_), r) for path_, r in given_.items() if tuple(keys[-len(path_):]) == path_), default=(0, None))[1]
            return done if done is not None else (keys or [None])[-1]
        get = lambda element, name_: (at(element, name_) or {}).get("value")  # noqa: E731
        computed = {}                       # the results of the command a step computes: OutputId -> (Formula, what it is)

        def written(formula: dict, what: str, step_: str | None = None) -> str:
            """A Formula as the spec writes it: its Text with each $i the name of what its argument reads (a parameter, or the
            result of an earlier step, or of the step ``step_`` that computes it)."""
            names = [source({"value": a.get("second")}) for a in (at(formula, "Arguments") or {}).get("value") or []]
            unknown = [n for n in names if n not in inputs and n not in given_.values()]
            if unknown:
                raise NotDescribed(f"step {step_ or '?'}: {what} reads {', '.join(map(str, unknown))}, "
                                   "neither a parameter of the skill nor an earlier step's result")
            return re.sub(r"\$(\d+)", lambda m: names[int(m.group(1))], str(get(formula, "Text") or ""))

        found = []
        for step in sorted(children(steps_), key=lambda s: int(get(s, "Order") or 0)):
            name_, kind = get(step, "NodeId") or step["idShort"], get(step, "Kind") or "step"
            if kind not in RUNS:
                raise NotDescribed(f"step {name_} is of the kind {kind}, which the control of this module cannot run")
            here_ = (*where, step["idShort"])
            branches = [sequence(at(b, "Steps"), operation, results, (*here_, "Branches", b["idShort"], "Steps"), given_)
                        for b in sorted(children(at(step, "Branches")), key=lambda b: int(get(b, "Order") or 0))]
            if kind == "parallel":
                found.append(Parallel.model_construct(name=name_, branches=branches))
                continue
            if kind in ("decision", "conditional"):
                if kind == "decision" and len(branches) != 2:
                    raise NotDescribed(f"step {name_}: a decision has two branches, not {len(branches)}")
                then, otherwise = (branches[0], branches[1]) if kind == "decision" else (sequence(at(step, "Steps"), operation, results, (*here_, "Steps"), given_), [])
                found.append(Decision.model_construct(name=name_, condition=condition(at(step, "Condition"), f"step {name_}"),
                                                      then=then, otherwise=otherwise))
                continue
            skill = (target(at(step, "Skill")) or [None])[-1]
            if skill not in skills:
                raise NotDescribed(f"step {name_} runs {skill}, which no component of the module has" + (
                    " (a skill of the module itself without steps: in a combined module one of its members carries it out, which "
                    "the AAS does not say; keep such a module in step with its specification)" if skill in own else ""))
            bind = {}
            for given in children(at(step, "Bindings")):
                key = get(given, "Name")
                if key not in skills[skill].parameters:
                    raise NotDescribed(f"step {name_}: {skill} has no parameter {key}")
                declared_ = skills[skill].parameters[key]
                formula = at(given, "Formula")
                if formula is not None:
                    bind[key] = written(formula, f"the formula of {key}", name_)
                    continue
                handed = source(at(given, "SourceElement"))
                if handed in given_.values():
                    bind[key] = handed                      # an earlier step's result
                    continue
                if handed is not None and handed not in inputs:
                    raise NotDescribed(f"step {name_}: {key} is handed {handed}, which the skill does not take")
                if handed is None and str(get(given, "Value") or "").strip() == "":
                    raise NotDescribed(f"step {name_}: {key} is handed nothing (neither a value nor a parameter of the skill)")
                constant = None if handed is not None else value_of(get(given, "Value"), declared_.type)
                if constant is not None and not isinstance(constant, bool) and (
                        (declared_.minimum is not None and constant < declared_.minimum)
                        or (declared_.maximum is not None and constant > declared_.maximum)):
                    raise NotDescribed(f"step {name_}: {key} = {constant} is outside what {skill} takes "
                                       f"({declared_.minimum} to {declared_.maximum})")
                if handed is not None and not inside(inputs[handed], declared_):
                    raise NotDescribed(f"step {name_}: {key} is handed {handed} ({inputs[handed].minimum} to "
                                       f"{inputs[handed].maximum}), more than {skill} takes ({declared_.minimum} "
                                       f"to {declared_.maximum})")
                bind[key] = handed if handed is not None else constant
            for given in children(at(step, "Outputs")):
                formula = at(given, "Formula")
                if formula is not None:     # a result of the command computed as the step has ended
                    if results is not None and get(given, "OutputId"):
                        computed[get(given, "OutputId")] = (formula, f"the formula of the result {get(given, 'OutputId')}")
                    continue
                inner = (target(at(given, "ResultReference")) or [None])[-1]
                if inner not in skills[skill].results:
                    raise NotDescribed(f"step {name_}: {skill} has no result {inner}")
                given_[(*here_, "Outputs", given["idShort"])] = f"{name_}.{inner}"
                if results is not None and get(given, "OutputId"):  # without one: only a later step is handed it
                    results[get(given, "OutputId")] = f"{name_}.{inner}"
            found.append(Step(skill=skill, name=name_, bind=bind))
            for output, (formula, what) in computed.items():   # it may read this step's own results
                results[output] = written(formula, what, name_)
            computed.clear()
        return found

    composites, procedures = {}, {}
    own = {skill["idShort"] for skill in skills_in(skills_)}
    for skill in skills_in(skills_):
        kinds, steps_ = also(skill), at(skill, "Start", "Steps")
        if CONTROL in kinds:
            # What the module runs itself while resetting or stopping; a step is called <procedure>/<step>.
            if children(steps_):
                procedures[next(a for a in also(children(steps_)[0]) if "/procedures/" in a).split("/")[-2]] = sequence(steps_, None)
            continue
        if steps_ is None and COMPOSITE not in kinds:
            continue
        start, results = at(skill, "Start", "Start"), {}
        execute = sequence(steps_, start, results)
        declared_ = [v["idShort"] for v in variables(start, "outputVariables")]
        composites[skill["idShort"]] = Composite(
            description=next((d["text"] for d in skill.get("description") or []), ""),
            parameters={v["idShort"]: parameter(v) for v in variables(start, "inputVariables")},
            execute=execute, stop=sequence(at(skill, "Stop", "Steps"), None),
            results={r: results[r] for r in declared_ if r in results},
            # A skill that is described and not built yet has no action that calls it; it gets one
            # when it is built. One that is built is offered if a command of it names its action.
            offered=at(skill, "Start", "InterfaceReference") is not None or deployment(skill) != "Built",
            capability=next((k.rsplit("/", 1)[-1] for k in kinds if k.startswith(f"{BASE}/semantics/")), None))
    spec = ModuleSpec.model_construct(module=name, package=package, opcua_root=opcua_root, equipment=equipment,
                                      skills=skills, composites=composites, procedures=procedures)
    # A flow is checked by the rules a module spec is: names, equipment of parallel branches, what a
    # condition compares.
    for skill_name, comp in composites.items():
        try:
            spec.check_flow(skill_name, comp.execute, comp.parameters)
            spec.check_flow(skill_name, comp.stop, comp.parameters)
        except ValueError as exc:
            raise NotDescribed(str(exc)) from exc
    return spec
