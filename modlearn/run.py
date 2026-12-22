"""One learning pass: the trace's runs since a time, fitted, written (or only reported)."""
from __future__ import annotations

from modreg.service import AasServer

from .learn import MIN_RUNS, learn, write
from .model import Aas
from .trace import flux, parse_csv, query, runs


def learn_from_trace(basyx: str, influx: str, org: str, token: str, bucket: str = "execution", since: str = "30d",
                     min_runs: int = MIN_RUNS, dry_run: bool = False) -> list[str]:
    """What was learned, a line each (and what was written, unless `dry_run`)."""
    found = runs(parse_csv(query(influx, org, token, flux(bucket, since))))
    report = [f"{len(found)} runs since {since}"]
    aas = Aas(AasServer(basyx))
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
        report += write(aas, learned)
    return report
