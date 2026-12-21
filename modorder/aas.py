"""The Order AAS the manager writes (plan D56 (1), 4.16 gap 1): aas-model's ``Order``.

``OrderInformation`` what is asked: the order number, the line, the due date, the priority, how many units at once, and
its goal (4.16 gap 6) and its order lines (the first version runs one: the product type, the quantity, the Process AAS
it runs and its sampling); ``OrderStatus`` where it stands: the state, the progress (with the delivered and rejected
units once the store tells), the outcome against its goal and whether it was late, the reasons, the warnings and the
history; once scheduled its ``ControlRecipe``, a task per unit (4.16 gaps 4, 8 and 9). No nests (D57), no unit's goal
(generated from the product's steps, D51 (3)). The AAS is where an order is kept: ``read_order`` reads
it back, so the manager starts again from the AAS server.
"""
from __future__ import annotations

import re

from aas_model.constants import ORDER_ASSET_TYPE
from aas_model.id_injector import inject_ids
from aas_model.order_template import Order as OrderAas
from aas_model.submodel_templates import order as t
from aas_pydantic import Key, ModelReference, Property

from modreg.model import environment

from .order import Goal, Order, Sampling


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
        DueDate=t.OrderDueDate(value=order.due) if order.due else None,
        Priority=t.OrderPriority(value=str(order.priority)), Instances=t.OrderInstances(value=str(order.instances)),
        OrderGoal=_goal(order.goal), OrderLines=t.OrderLines(value=[line]))
    p = order.progress
    status = t.OrderStatus(
        State=t.OrderState(value=order.state),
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
                    order_information=information, order_status=status, control_recipe=recipe)


def _by_name(elements: list[dict] | None) -> dict[str, dict]:
    return {e.get("idShort"): e for e in elements or []}


def _target(element: dict | None) -> str | None:
    keys = ((element or {}).get("value") or {}).get("keys") or []
    return keys[-1]["value"] if keys else None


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
        instances=value(i.get("Instances"), int, 0),
        sampling=Sampling(kind=sampling.get("Kind") or "All", every=int(sampling.get("Every") or 1),
                          offset=int(sampling.get("Offset") or 0), rate=float(sampling.get("Rate") or 1.0),
                          method=sampling.get("Method") or "Systematic", seed=int(sampling.get("Seed") or 0)),
        goal=Goal(target=goal.get("Target") or "AllUnitsEnded",
                  max_reject_rate=float(goal["MaxRejectRate"]) if goal.get("MaxRejectRate") else None,
                  objective=goal.get("Objective") or None),
        state=value(m.get("State")), progress=progress, outcome=value(m.get("Outcome")),
        late={"true": True, "false": False}.get(value(m.get("Late"))),
        reasons=[e.get("value") for e in (m.get("Reasons") or {}).get("value") or []],
        warnings=warnings, history=history, tasks=tasks)


def order_environment(order: Order) -> dict:
    """The Order AAS as an AAS JSON environment."""
    made = order_aas(order)
    inject_ids(made)
    return environment(made)
