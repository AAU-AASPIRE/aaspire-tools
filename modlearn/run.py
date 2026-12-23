"""One learning pass: the trace's runs since a time, fitted, written (or only reported)."""
from __future__ import annotations

from modreg.service import AasServer

from .learn import MIN_RUNS, learn, valid_from, write
from .model import Aas
from .trace import flux, parse_csv, query, runs


def valid_of(text: str) -> tuple[str, str]:
    """`<AAS id>=<RFC 3339 time>`, as --valid-from takes it."""
    from datetime import datetime
    aas, _, time = text.rpartition("=")
    if not aas or datetime.fromisoformat(time.replace("Z", "+00:00")).tzinfo is None:
        raise ValueError(f"{text}: <AAS id>=<time with its zone>")
    return aas, time


def learn_from_trace(basyx: str, influx: str, org: str, token: str, bucket: str = "execution", since: str = "30d",
                     min_runs: int = MIN_RUNS, dry_run: bool = False, valid: dict[str, str] | None = None) -> list[str]:
    """What was learned, a line each (and what was written, unless `dry_run`). `valid`: the AAS id of a resource or a
    type -> the time (RFC 3339) from which its runs count."""
    found = runs(parse_csv(query(influx, org, token, flux(bucket, since))))
    report = [f"{len(found)} runs since {since}"]
    aas = Aas(AasServer(basyx))
    starts = valid_from(aas, valid or {})
    outdated = [r for r in found if r.resource in starts and r.start_ns < starts[r.resource].timestamp() * 1e9]
    if outdated:
        found = [r for r in found if not (r.resource in starts and r.start_ns < starts[r.resource].timestamp() * 1e9)]
        report.append(f"  {len(outdated)} left out: before their resource's runs count")
    learned = learn(aas, found, f"{bucket}: exec_node, exec_step since {since}", min_runs)
    for item in learned:
        name = f"{item.resource.rsplit('/', 1)[-1]} {item.capability}"
        if item.fit is None:
            report.append(f"  {name}: skipped ({item.skipped})")
            continue
        q = item.fit.quantiles
        params = ", ".join(f"${i} = {v:.4g}" for i, v in sorted(item.fit.parameters.items()))
        report.append(f"  {name}: {item.fit.count} runs, {item.fit.residual} P50 {q['P50']:.3f}"
                      + (f", P95 {q['P95']:.3f}" if "P95" in q else "") + (f"; {params}" if params else ""))
        report += [f"      {note}" for note in item.notes]
    if not dry_run:
        report += write(aas, learned, starts)
    return report
