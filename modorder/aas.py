"""The Order AAS the manager writes (plan D56 (1), 4.16 gap 1): aas-model's ``Order``.

``OrderInformation`` what is asked: the order number, the line, the due date, the priority, how many units at once, and
its goal (4.16 gap 6) and its order lines (the first version runs one: the product type, the quantity, the Process AAS
it runs and its sampling); ``OrderStatus`` where it stands: the state, the progress (with the delivered and rejected
units once the store tells), the outcome against its goal and whether it was late, the reasons, the warnings and the
history; once checked its ``Eligibility``, who can make it (D76); once scheduled its ``ControlRecipe``, a task per unit (4.16 gaps 4, 8 and 9); once a task of it failed its
``Deviations`` (D66), once the line was brought back for it its ``Recoveries`` (D88). No nests (D57), no unit's goal
(generated from the product's steps, D51 (3)). The AAS is where an order is kept: ``read_order`` reads
it back, so the manager starts again from the AAS server.
"""
from __future__ import annotations

import re

from aas_model.constants import ORDER_ASSET_TYPE
from aas_model.id_injector import inject_ids
from aas_model.order_template import Order as OrderAas
from aas_model.submodel_templates import changeover as c
from aas_model.submodel_templates import deviations as d
from aas_model.submodel_templates import order as t
from aas_model.submodel_templates import recoveries as rec
from aas_pydantic import Key, ModelReference, Property

from modreg.model import environment

from .order import Goal, Order, Sampling, instant


def _shell(aas_id: str) -> ModelReference:
    return ModelReference(key=(Key(type_="AssetAdministrationShell", value=aas_id),))


def _sampling(s: Sampling) -> t.Sampling:
    return t.Sampling(Kind=t.SamplingKind(value=s.kind), Every=t.SamplingEvery(value=str(s.every)),
                      Offset=t.SamplingOffset(value=str(s.offset)), Rate=t.SamplingRate(value=str(s.rate)),
                      Method=t.SamplingMethod(value=s.method), Seed=t.SamplingSeed(value=str(s.seed)))


def _goal(g: Goal) -> t.OrderGoal:
    return t.OrderGoal(Target=t.GoalTarget(value=g.target),
                       MaxRejectRate=t.GoalMaxRejectRate(value=str(g.max_reject_rate))
                       if g.max_reject_rate is not None else None,
                       Objective=t.GoalObjective(value=g.objective) if g.objective else None)


CAUSE = {"node": d.CauseNode, "capability": d.CauseCapability, "check": d.CauseCheck, "callStatus": d.CauseCallStatus,
         "error": d.CauseError, "message": d.CauseMessage, "invocation": d.CauseInvocation}


def _capital(name: str) -> str:
    return name[0].upper() + name[1:]


def _deviation(v: dict) -> d.Deviation:
    cause = {_capital(k): made(value=v[k]) for k, made in CAUSE.items() if v.get(k)}
    if v.get("resource"):
        cause["Resource"] = d.CauseResource(value=_shell(v["resource"]))
    return d.Deviation(
        DeviationId=d.DeviationId(value=v["id"]), State=d.DeviationState(value=v["state"]),
        RaisedAt=d.DeviationRaisedAt(value=v["raisedAt"]), Task=d.DeviationTask(value=v["task"]),
        Unit=d.DeviationUnit(value=v["unit"]) if v.get("unit") else None,
        Concerns=d.DeviationConcerns(value=[Property(value=c) for c in v["concerns"]]),
        Recovery=_recovery(v["recovery"]) if v.get("recovery") else None,
        Closure=_closure(v["closure"]) if v.get("closure") else None,
        Cause=d.DeviationCause(**cause) if cause else None)


INSTANTS = {"plannedAt": d.RecoveryPlannedAt, "approvedAt": d.RecoveryApprovedAt, "startedAt": d.RecoveryStartedAt,
            "endedAt": d.RecoveryEndedAt}


def _recovery(r: dict) -> d.DeviationRecovery:
    return d.DeviationRecovery(
        Process=d.RecoveryProcess(value=_shell(r["process"])) if r.get("process") else None,
        InPlace=d.RecoveryInPlace(value=str(bool(r.get("inPlace"))).lower()),
        Steps=d.RecoverySteps(value=[Property(value=s) for s in r.get("steps") or []]),
        Result=d.RecoveryResult(value=r["result"]),
        **{_capital(k): made(value=r[k]) for k, made in INSTANTS.items() if r.get(k)})


def _read_recovery(item: dict | None) -> dict | None:
    if item is None:
        return None
    fields = _by_name(item.get("value"))
    text = lambda name: (fields.get(name) or {}).get("value")                                         # noqa: E731
    return {"inPlace": text("InPlace") == "true", "steps": [e.get("value") for e in text("Steps") or []],
            "result": text("Result") or "Planned",
            **{k: v for k, v in {"process": _target(fields.get("Process")), **{k: text(_capital(k)) for k in INSTANTS}}.items() if v}}


def _closure(c: dict) -> d.DeviationClosure:
    return d.DeviationClosure(
        At=d.ClosureAt(value=c["at"]), Reason=d.ClosureReason(value=c["reason"]) if c.get("reason") else None,
        StillOpen=d.ClosureStillOpen(value=[Property(value=s) for s in c["stillOpen"]]) if c.get("stillOpen") else None,
        ClosedWith=d.ClosedWith(value=c["closedWith"]) if c.get("closedWith") else None)


def _read_closure(item: dict | None) -> dict | None:
    if item is None:
        return None
    fields = _by_name(item.get("value"))
    text = lambda name: (fields.get(name) or {}).get("value")                                         # noqa: E731
    found = {"at": text("At"), "reason": text("Reason"), "closedWith": text("ClosedWith"),
             "stillOpen": [e.get("value") for e in text("StillOpen") or []]}
    return {k: v for k, v in found.items() if v}


def _read_deviation(item: dict) -> dict:
    fields = _by_name(item.get("value"))
    cause = _by_name((fields.get("Cause") or {}).get("value"))
    text = lambda element: (element or {}).get("value")                                               # noqa: E731
    found = {"id": text(fields.get("DeviationId")), "state": text(fields.get("State")) or "Open",
             "raisedAt": text(fields.get("RaisedAt")), "task": text(fields.get("Task")),
             "unit": text(fields.get("Unit")), "resource": _target(cause.get("Resource")),
             "recovery": _read_recovery(fields.get("Recovery")), "closure": _read_closure(fields.get("Closure")),
             **{k: text(cause.get(_capital(k))) for k in CAUSE}}
    return {**{k: v for k, v in found.items() if v}, "concerns": [e.get("value") for e in text(fields.get("Concerns")) or []]}


RECOVERED = {"requestedAt": rec.RecoveryRequestedAt, "plannedAt": rec.LineRecoveryPlannedAt, "approvedAt": rec.LineRecoveryApprovedAt,
             "startedAt": rec.LineRecoveryStartedAt, "endedAt": rec.LineRecoveryEndedAt}


def _line_recovery(r: dict) -> rec.Recovery:
    texts = lambda made, values: made(value=[Property(value=v) for v in values]) if values else None  # noqa: E731
    return rec.Recovery(
        RecoveryId=rec.RecoveryId(value=r["id"]),
        Units=rec.RecoveryUnits(value=[rec.RecoveredUnit(
            Unit=rec.RecoveredUnitIri(value=u["unit"]), Task=rec.RecoveredUnitTask(value=u["task"]) if u.get("task") else None,
            HeldBy=rec.RecoveredUnitHeldBy(value=_shell(u["heldBy"])) if u.get("heldBy") else None) for u in r.get("units") or []]),
        LeftOut=texts(rec.RecoveryLeftOut, r.get("leftOut")), InPlace=rec.LineRecoveryInPlace(value=str(bool(r.get("inPlace"))).lower()),
        Parts=rec.RecoveryParts(value=[rec.RecoveryPart(
            Process=rec.PartProcess(value=_shell(p["process"])) if p.get("process") else None,
            Unit=rec.PartUnit(value=p["unit"]) if p.get("unit") else None,
            Steps=rec.PartSteps(value=[Property(value=s) for s in p["steps"]]), Result=rec.PartResult(value=p["result"]))
            for p in r.get("parts") or []]),
        Result=rec.LineRecoveryResult(value=r["result"]), Reasons=texts(rec.LineRecoveryReasons, r.get("reasons")),
        **{_capital(k): made(value=r[k]) for k, made in RECOVERED.items() if r.get(k)})


def _read_line_recovery(item: dict) -> dict:
    fields = _by_name(item.get("value"))
    text = lambda of, name: (of.get(name) or {}).get("value")                                         # noqa: E731
    many = lambda of, name: [e.get("value") for e in text(of, name) or []]                            # noqa: E731
    rows = lambda name: [_by_name(i.get("value")) for i in text(fields, name) or []]                  # noqa: E731
    return {"id": text(fields, "RecoveryId"), "inPlace": text(fields, "InPlace") == "true", "result": text(fields, "Result") or "Asked",
            "units": [{"unit": text(u, "Unit"), "task": text(u, "Task"), "heldBy": _target(u.get("HeldBy"))} for u in rows("Units")],
            "leftOut": many(fields, "LeftOut"), "reasons": many(fields, "Reasons"),
            "parts": [{"process": _target(p.get("Process")), "unit": text(p, "Unit"), "steps": many(p, "Steps"),
                       "result": text(p, "Result") or "Planned"} for p in rows("Parts")],
            **{k: instant(v).isoformat() for k in RECOVERED if (v := text(fields, _capital(k)))}}    # its fraction may be cut of zeros


def _eligibility(e: dict) -> t.Eligibility:
    return t.Eligibility(
        Steps=t.EligibilitySteps(value=[t.StepEligibility(
            Step=t.EligibilityStep(value=v["step"]), Required=t.EligibilityRequired(value=v["required"]), Resource=t.EligibilityResource(value=_shell(v["resource"])),
            Capability=t.EligibilityCapability(value=v["capability"]), Eligible=t.Eligible(value=str(v["eligible"]).lower()),
            Reasons=t.EligibilityReasons(value=[Property(value=r) for r in v["reasons"]]) if v["reasons"] else None)
            for v in e.get("steps", [])]),
        Roles=t.EligibilityRoles(value=[t.RoleEligibility(
            Role=t.EligibilityRole(value=role),
            Instances=t.EligibilityInstances(value=[t.EligibilityInstance(value=_shell(i)) for i in able]))
            for role, able in e.get("roles", {}).items()]))


def _read_eligibility(submodel: dict | None) -> dict:
    if submodel is None:
        return {}
    lists = _by_name(submodel.get("submodelElements"))
    items = lambda name: [_by_name(i.get("value")) for i in (lists.get(name) or {}).get("value") or []]           # noqa: E731
    return {"steps": [{"step": f["Step"].get("value"), "required": f["Required"].get("value"), "resource": _target(f["Resource"]), "capability": f["Capability"].get("value"),
                       "eligible": f["Eligible"].get("value") == "true",
                       "reasons": [r.get("value") for r in (f.get("Reasons") or {}).get("value") or []]} for f in items("Steps")],
            "roles": {f["Role"].get("value"): [_target(i) for i in f["Instances"].get("value") or []] for f in items("Roles")}}


CHANGED = {"plannedAt": c.ChangeoverPlannedAt, "approvedAt": c.ChangeoverApprovedAt, "startedAt": c.ChangeoverStartedAt,
           "endedAt": c.ChangeoverEndedAt}


def _changeover(v: dict) -> c.Changeover:
    return c.Changeover(
        Configuration=c.ChangeoverConfiguration(value=_shell(v["configuration"])) if v.get("configuration") else None,
        Process=c.ChangeoverProcess(value=_shell(v["process"])) if v.get("process") else None,
        Steps=c.ChangeoverSteps(value=[Property(value=s) for s in v["steps"]]) if v.get("steps") else None,
        Holds=c.ChangeoverHolds(value=[c.ModuleHolds(
            Module=c.HoldsModule(value=_shell(h["module"])), Material=c.HoldsMaterial(value=h["material"] or ""),
            Amount=c.HoldsAmount(value=str(h["amount"])), Unit=c.HoldsUnit(value=h.get("unit") or "")) for h in v.get("holds") or []]),
        Forecast=c.ChangeoverForecast(value=str(bool(v.get("forecast"))).lower()), Result=c.ChangeoverResult(value=v["result"]),
        Reasons=c.ChangeoverReasons(value=[Property(value=r) for r in v["reasons"]]) if v.get("reasons") else None,
        **{_capital(k): made(value=v[k]) for k, made in CHANGED.items() if v.get(k)})


def _read_changeover(submodel: dict | None) -> dict:
    if submodel is None:
        return {}
    fields = _by_name(submodel.get("submodelElements"))
    text = lambda name: (fields.get(name) or {}).get("value")                                         # noqa: E731
    said = lambda name: [e.get("value") for e in text(name) or []]                                    # noqa: E731
    holds = [_by_name(i.get("value")) for i in text("Holds") or []]
    found = {"configuration": _target(fields.get("Configuration")), "process": _target(fields.get("Process")),
             "steps": said("Steps"), "reasons": said("Reasons"), **{k: text(_capital(k)) for k in CHANGED},
             "holds": [{"module": _target(h.get("Module")), "material": h["Material"].get("value") or None, "amount": float(h["Amount"].get("value") or 0),
                        "unit": (h.get("Unit") or {}).get("value") or ""} for h in holds]}
    return {**{k: v for k, v in found.items() if v}, "forecast": text("Forecast") == "true", "result": text("Result") or "Planned"}


PROGRESS = ("admitted", "running", "finished", "failed", "delivered", "rejected")


def order_aas(order: Order) -> OrderAas:
    """The order as aas-model's Order AAS."""
    line = t.OrderLine(ProductType=t.OrderLineProductType(value=_shell(order.product)),
                       Quantity=t.OrderLineQuantity(value=str(order.quantity)),
                       Process=t.OrderLineProcess(value=_shell(order.process)) if order.process else None,
                       RecipeRevision=t.OrderLineRecipeRevision(value=order.revision) if order.revision else None,
                       Sampling=_sampling(order.sampling))
    information = t.OrderInformation(
        OrderNumber=t.OrderNumber(value=f"{order.number:04d}"),
        Line=t.OrderProductionLine(value=_shell(order.line)) if order.line else None,
        Configuration=t.OrderConfiguration(value=_shell(order.configuration)) if order.configuration else None,
        Controller=t.OrderController(value=order.controller),
        DueDate=t.OrderDueDate(value=order.due) if order.due else None,
        Priority=t.OrderPriority(value=str(order.priority)), Instances=t.OrderInstances(value=str(order.instances)),
        OrderGoal=_goal(order.goal), OrderLines=t.OrderLines(value=[line]))
    p = order.progress
    status = t.OrderStatus(
        State=t.OrderState(value=order.state),
        Position=t.OrderPosition(value=str(order.position)) if order.position is not None else None,
        Progress=t.OrderProgress(**{name.capitalize(): getattr(t, f"Progress{name.capitalize()}")(value=str(p.get(name, 0)))
                                    for name in PROGRESS if name in p or name not in ("delivered", "rejected")}),
        Outcome=t.OrderOutcome(value=order.outcome) if order.outcome else None,
        Late=t.OrderLate(value="true" if order.late else "false") if order.late is not None else None,
        Reasons=t.OrderReasons(value=[Property(value=r) for r in order.reasons]) if order.reasons else None,
        Warnings=t.OrderWarnings(value=[Property(value=w) for w in order.warnings]) if order.warnings else None,
        History=t.OrderHistory(value=[t.HistoryEntry(State=t.HistoryState(value=h["state"]), At=t.HistoryAt(value=h["at"]),
                                                     Note=t.HistoryNote(value=h["note"]) if h.get("note") else None)
                                      for h in order.history]) if order.history else None)
    recipe = None
    if order.tasks:
        def task(u: dict) -> t.RecipeTask:
            return t.RecipeTask(Index=t.TaskIndex(value=str(u["index"])), OrderLine=t.TaskOrderLine(value=str(u.get("line", 0))),
                                Sampled=t.TaskSampled(value="true" if u.get("sampled") else "false"),
                                Status=t.TaskStatus(value=u.get("status", "Scheduled")),
                                Task=t.TaskIri(value=u["task"]) if u.get("task") else None,
                                Unit=t.TaskUnit(value=u["unit"]) if u.get("unit") else None)
        recipe = t.ControlRecipe(Process=t.RecipeProcess(value=_shell(order.process)) if order.process else None,
                                 RecipeRevision=t.ControlRecipeRevision(value=order.revision) if order.revision else None,
                                 Tasks=t.RecipeTasks(value=[task(u) for u in order.tasks]))
    return OrderAas(id_short=order.id_short, id=order.id, display_name={"en": f"Order {order.number:04d}"},
                    order_information=information, order_status=status, control_recipe=recipe,
                    eligibility=_eligibility(order.eligibility) if order.eligibility else None,
                    changeover=_changeover(order.changeover) if order.changeover else None,
                    deviations=d.Deviations(Records=d.DeviationRecords(value=[_deviation(v) for v in order.deviations]))
                    if order.deviations else None,
                    recoveries=rec.Recoveries(Records=rec.RecoveryRecords(value=[_line_recovery(r) for r in order.recoveries]))
                    if order.recoveries else None)


def _by_name(elements: list[dict] | None) -> dict[str, dict]:
    return {e.get("idShort"): e for e in elements or []}


def _target(element: dict | None) -> str | None:
    keys = ((element or {}).get("value") or {}).get("keys") or []
    return keys[-1]["value"] if keys else None


def _records(submodel: dict | None) -> list[dict]:
    return (_by_name((submodel or {}).get("submodelElements")).get("Records") or {}).get("value") or []


def read_order(shell: dict, submodels: list[dict]) -> Order | None:
    """The order an Order AAS holds (None if the shell is no order modorder wrote). The first version runs one order line;
    an order with more is read with its first and a warning."""
    by_name = {sm.get("idShort"): sm for sm in submodels}
    info, kept = by_name.get("OrderInformation"), by_name.get("OrderStatus")
    named = re.fullmatch(r"Order(\d+)", shell.get("idShort", ""))      # modorder's own (Order0001), not an example's (Vial2mLOrder)
    if (info is None or kept is None or named is None
            or (shell.get("assetInformation") or {}).get("assetType", ORDER_ASSET_TYPE) != ORDER_ASSET_TYPE):
        return None
    i, m = _by_name(info.get("submodelElements")), _by_name(kept.get("submodelElements"))
    lines = (i.get("OrderLines") or {}).get("value") or []
    first = _by_name((lines[0] if lines else {}).get("value"))

    def value(element, cast=str, default=None):
        found = (element or {}).get("value")
        return default if found in (None, "") else cast(found)
    sampling = {e["idShort"]: e.get("value") for e in (first.get("Sampling") or {}).get("value") or []}
    goal = {e["idShort"]: e.get("value") for e in (i.get("OrderGoal") or {}).get("value") or []}
    progress = {e["idShort"].lower(): int(e.get("value") or 0) for e in (m.get("Progress") or {}).get("value") or []}
    history = []
    for item in (m.get("History") or {}).get("value") or []:
        h = {e["idShort"]: e.get("value") for e in item.get("value") or []}
        history.append({"state": h.get("State"), "at": h.get("At"), **({"note": h["Note"]} if h.get("Note") else {})})
    warnings = [e.get("value") for e in (m.get("Warnings") or {}).get("value") or []]
    tasks = []
    for item in (_by_name((by_name.get("ControlRecipe") or {}).get("submodelElements")).get("Tasks") or {}).get("value") or []:
        f = {e["idShort"]: e.get("value") for e in item.get("value") or []}
        tasks.append({"index": int(f.get("Index") or 0), "line": int(f.get("OrderLine") or 0),
                      "sampled": f.get("Sampled") == "true", "status": f.get("Status") or "Scheduled",
                      **{k.lower(): f[k] for k in ("Task", "Unit") if f.get(k)}})
    if len(lines) > 1:
        warnings.append(f"{len(lines)} order lines: only the first is run (plan D56 (4))")
    return Order(
        number=int(named.group(1)), id=shell["id"], product=_target(first.get("ProductType")),
        quantity=value(first.get("Quantity"), int, 0), line=_target(i.get("Line")), process=_target(first.get("Process")),
        revision=value(first.get("RecipeRevision")), due=value(i.get("DueDate")), priority=value(i.get("Priority"), int, 0),
        instances=value(i.get("Instances"), int, 0), configuration=_target(i.get("Configuration")), controller=value(i.get("Controller")) or "bt", position=value(m.get("Position"), int),
        changeover=_read_changeover(by_name.get("Changeover")),
        sampling=Sampling(kind=sampling.get("Kind") or "All", every=int(sampling.get("Every") or 1),
                          offset=int(sampling.get("Offset") or 0), rate=float(sampling.get("Rate") or 1.0),
                          method=sampling.get("Method") or "Systematic", seed=int(sampling.get("Seed") or 0)),
        goal=Goal(target=goal.get("Target") or "AllUnitsEnded",
                  max_reject_rate=float(goal["MaxRejectRate"]) if goal.get("MaxRejectRate") else None,
                  objective=goal.get("Objective") or None),
        state=value(m.get("State")), progress=progress, outcome=value(m.get("Outcome")),
        late={"true": True, "false": False}.get(value(m.get("Late"))),
        reasons=[e.get("value") for e in (m.get("Reasons") or {}).get("value") or []],
        warnings=warnings, history=history, tasks=tasks, eligibility=_read_eligibility(by_name.get("Eligibility")),
        deviations=[_read_deviation(item) for item in _records(by_name.get("Deviations"))],
        recoveries=[_read_line_recovery(item) for item in _records(by_name.get("Recoveries"))])


def order_environment(order: Order) -> dict:
    """The Order AAS as an AAS JSON environment."""
    made = order_aas(order)
    inject_ids(made)
    return environment(made)
