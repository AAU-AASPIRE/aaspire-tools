"""Learning: the trace's runs grouped by resource and capability, each fitted to its authored Duration, the result as
LearnedDuration elements per resource AAS."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from aas_model.submodel_templates import learned_durations as l
from aas_model.submodel_templates.learned_durations import MIN_TAILS

from .fit import Fit, correlations, fit_formula, fit_value, weighted_quantile, weights
from .formula import compile_formula
from .model import Aas, Authored, duration_reference, now, reference, time_of
from .trace import Run

MIN_RUNS = 5   # fewer runs of a capability on a resource: nothing is written for it
OWN_RUNS = MIN_TAILS   # from this many runs on, a resource that differs from its type is reported


@dataclass
class Learned:
    resource: str
    capability: str
    fit: Fit | None
    element: l.LearnedDuration | None = None
    skipped: str = ""
    notes: list = field(default_factory=list)


def _numbers(inputs: dict, prefix: str = "input.") -> dict[str, float]:
    found = {}
    for key, value in (inputs or {}).items():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            found[prefix + key] = float(value)
        elif isinstance(value, dict):
            found.update(_numbers(value, f"{prefix}{key}."))
    return found


def differing(residuals: np.ndarray, runs: list[Run]) -> list[str]:
    """The resources whose own runs lie apart from all of them: their median further off than the middle half is wide.
    For a person to look at (a worn one); what is planned with stays the type's."""
    w = weights(np.array([r.start_ns for r in runs], dtype=float))
    low, middle, high = (weighted_quantile(residuals, w, q) for q in (0.25, 0.5, 0.75))
    found = []
    for resource in sorted({r.resource for r in runs}):
        mine = np.array([r.resource == resource for r in runs])
        if mine.all() or mine.sum() < OWN_RUNS:
            continue
        apart = weighted_quantile(residuals[mine], w[mine], 0.5) - middle
        if abs(apart) > max(high - low, 1e-3):
            found.append(f"{resource.rsplit('/', 1)[-1]} differs from its type: {apart:+.2f} s over {int(mine.sum())} runs")
    return found


def learn_one(authored: Authored, runs: list[Run]) -> tuple[Fit | None, list[str], str]:
    seconds = np.array([r.seconds for r in runs])
    starts = np.array([r.start_ns for r in runs], dtype=float)
    if authored.text is None:
        fit = fit_value(seconds, starts)
        residuals = seconds - fit.quantiles["P50"]
    else:
        evaluate = compile_formula(authored.text)
        columns, keep = [], np.ones(len(runs), dtype=bool)
        for argument in authored.arguments:
            if argument.subject is None:
                columns.append(np.full(len(runs), np.nan if argument.value is None else argument.value))
                continue
            column = []
            for i, run in enumerate(runs):
                try:
                    column.append(float(run.subjects[argument.subject]["state"][argument.meaning]))
                except (IndexError, KeyError, TypeError, ValueError):
                    column.append(np.nan)
            columns.append(np.array(column))
        for column in columns:
            keep &= ~np.isnan(column)
        if keep.sum() < MIN_RUNS:
            return None, [], f"{int(keep.sum())} runs with every Argument read"
        columns = [c[keep] for c in columns]
        learnable = [i for i, a in enumerate(authored.arguments) if a.learnable]
        fit = fit_formula(evaluate, columns, learnable, seconds[keep], starts[keep])
        runs = [r for r, k in zip(runs, keep) if k]
        args = list(columns)
        for i, v in fit.parameters.items():
            args[i] = v
        residuals = seconds[keep] - np.broadcast_to(evaluate(args), seconds[keep].shape)
    features = defaultdict(list)
    for run in runs:
        for name, value in _numbers(run.inputs).items():
            features[name].append(value)
    usable = {k: np.array(v) for k, v in features.items() if len(v) == len(runs)}
    usable["start time"] = np.array([r.start_ns for r in runs], dtype=float)
    return fit, fit.notes + correlations(residuals, usable) + differing(residuals, runs), ""


def element(authored: Authored, fit: Fit, runs: list[Run], query: str) -> l.LearnedDuration:
    q = fit.quantiles
    parameters = None
    if authored.text is not None:
        parameters = l.LearnedParameters(value=[
            l.LearnedParameter(Replaces=l.ParameterReplaces(value=reference(authored.arguments[i].element["keys"])),
                               Value=l.ParameterValue(value=repr(v))) for i, v in sorted(fit.parameters.items())])
    return l.LearnedDuration(
        Duration=l.LearnedFor(value=duration_reference(authored)),
        Residual=l.LearnedResidual(value=fit.residual),
        FittedTo=l.LearnedFittedTo(value=authored.signature) if authored.signature else None,
        Parameters=parameters,
        Quantiles=l.LearnedQuantiles(**{name: getattr(l, f"Learned{name}")(value=repr(round(v, 6))) for name, v in q.items()}),
        Mean=l.LearnedMean(value=repr(round(fit.mean, 6))), StdDev=l.LearnedStdDev(value=repr(round(fit.std, 6))),
        Count=l.LearnedCount(value=str(fit.count)),
        WindowStart=l.LearnedWindowStart(value=time_of(runs[0].start_ns)),
        WindowEnd=l.LearnedWindowEnd(value=time_of(runs[-1].start_ns)),
        FittedAt=l.LearnedFittedAt(value=now()), Query=l.LearnedQuery(value=query))


def _alike(design: str, authored: Authored) -> tuple:
    """What two resources share where one's runs tell of the other's: the type they derive from, and the Duration as
    authored, a constant with its value (three carriers of one type; not one authored faster)."""
    return (design, authored.capability, authored.value, authored.text,
            tuple((a.subject, a.meaning, a.value, a.learnable) for a in authored.arguments))


def learn(aas: Aas, runs: list[Run], query: str, min_runs: int = MIN_RUNS) -> list[Learned]:
    groups: dict[tuple, list[Run]] = defaultdict(list)
    for run in runs:
        groups[(run.resource, run.capability_path)].append(run)
    # Its type's others too, run or not: a duration only some have would again tell apart what is the same.
    for resource, path in list(groups):
        if path.startswith(resource + "/"):
            for other, design in aas.designs().items():
                if design == aas.design(resource) and aas.authored(other + path[len(resource):]) is not None:
                    groups.setdefault((other, other + path[len(resource):]), [])
    # Resources of one type authored alike are one design doing the same in the same surroundings: they have one duration.
    # A difference learned between them is mostly chance, and a scheduler prefers whichever it favours (D69).
    together: dict[tuple, list[Run]] = defaultdict(list)
    durations = {path: aas.authored(path) for _, path in groups}
    alike = {(resource, path): _alike(aas.design(resource), durations[path])
             for resource, path in groups if durations[path] is not None}
    for at, key in alike.items():
        together[key] += groups[at]
    found = []
    for (resource, path), group in sorted(groups.items()):
        name, authored = path.rsplit("/", 1)[-1], durations[path]
        if authored is not None:
            group = together[alike[resource, path]]
        group = sorted(group, key=lambda r: r.start_ns)
        if len(group) < min_runs:
            found.append(Learned(resource, name, None, skipped=f"{len(group)} runs"))
            continue
        if authored is None:
            found.append(Learned(resource, name, None, skipped="the capability is not in its AAS"))
            continue
        fit, notes, skipped = learn_one(authored, group)
        if fit is None:
            found.append(Learned(resource, name, None, skipped=skipped))
            continue
        shared, said = len({r.resource for r in group}), query
        if shared > 1:
            said = f"{query}; {shared} resources of the type together"
            notes = notes + [f"{shared} resources of the type together"]
        found.append(Learned(resource, authored.capability, fit, element(authored, fit, group, said), notes=notes))
    return found


def valid_from(aas: Aas, since: dict[str, str]) -> dict[str, datetime]:
    """From when on each resource's runs count, by its own AAS id or its type's in `since`: what ran before a change of
    the resource or its controller says nothing of it now."""
    found = {}
    for resource in {*since, *aas.designs()} if since else ():
        time = since.get(resource) or since.get(aas.design(resource))
        if time:
            found[resource] = datetime.fromisoformat(time.replace("Z", "+00:00"))
    return found


def write(aas: Aas, learned: list[Learned], since: dict[str, datetime] | None = None) -> list[str]:
    """What was learned, per resource; of a resource in `since`, what was learned from earlier runs is removed."""
    by_resource: dict[str, dict] = defaultdict(dict, {resource: {} for resource in since or {}})
    for item in learned:
        if item.element is not None:
            by_resource[item.resource][item.capability] = item.element
    done = [aas.write(resource, elements, (since or {}).get(resource)) for resource, elements in sorted(by_resource.items())]
    return [d for d in done if d]
