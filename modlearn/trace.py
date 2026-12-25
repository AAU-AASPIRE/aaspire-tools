"""The runs the trace holds (execution-model.md 17.10): each succeeded node's service time and its call's features.

A node's span is written at its start and at its end (the end's point carries end_ns, status and the call's fields);
its service time runs from the end of its last wait (a `cond-wait`: a Pre awaited; a `ready-wait`: its turn) or else its
start, to its end. A node that ran ahead of another it could not end before (an EndToEnd edge, `ahead_ms`: a move to a place
that still served another unit) is left out: how long it waited there is not what it takes (17.11).
"""
from __future__ import annotations

import csv
import io
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

WAITS = ("cond-wait", "ready-wait")


@dataclass
class Run:
    resource: str
    capability: str           # its short name (the node's tag)
    capability_path: str      # the capability in its resource's AAS: <CapabilityDescription id>/<set>/<capability>
    start_ns: int             # when the node began
    seconds: float            # its service time
    inputs: dict = field(default_factory=dict)
    subjects: list = field(default_factory=list)
    task: str = ""


def parse_csv(text: str) -> list[dict]:
    """The rows of InfluxDB's annotated CSV, every table; each a dict of its columns."""
    rows, header = [], None
    for line in csv.reader(io.StringIO(text)):
        if not line or all(not c for c in line):
            header = None
            continue
        if line[0].startswith("#"):
            continue
        if header is None:
            header = line
            continue
        rows.append(dict(zip(header, line)))
    return rows


def flux(bucket: str, since: str, until: str = "now()") -> str:
    """The trace's nodes and their waits since `since` (a duration such as 30d, or an RFC 3339 time)."""
    start = f"-{since}" if since[:1].isdigit() else since
    return (f'from(bucket: "{bucket}") |> range(start: {start}, stop: {until}) '
            '|> filter(fn: (r) => r._measurement == "exec_node" or '
            '(r._measurement == "exec_step" and (r.phase == "cond-wait" or r.phase == "ready-wait"))) '
            '|> filter(fn: (r) => r._field != "evidence" and r._field != "message")')


def query(url: str, org: str, token: str, text: str, timeout: float = 60) -> str:
    request = urllib.request.Request(f"{url.rstrip('/')}/api/v2/query?org={urllib.parse.quote(org)}",
                                     data=json.dumps({"query": text, "type": "flux"}).encode(), method="POST",
                                     headers={"Authorization": f"Token {token}", "Content-Type": "application/json",
                                              "Accept": "application/csv"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode()


def _ns(time: str) -> int:
    from datetime import datetime
    head, _, frac = time.rstrip("Z").partition(".")
    seconds = int(datetime.fromisoformat(head + "+00:00").timestamp())
    return seconds * 1_000_000_000 + int((frac + "000000000")[:9])


def runs(rows: list[dict]) -> list[Run]:
    """The succeeded calls among the rows (one row per field, as InfluxDB answers): one Run per node span."""
    spans: dict[tuple, dict] = {}
    for row in rows:
        key_field = row.get("_field")
        span_key = (row.get("_measurement"), row.get("_time"), row.get("task"), row.get("node"), row.get("phase", ""))
        span = spans.setdefault(span_key, {"tags": {}, "fields": {}})
        span["tags"].update({k: v for k, v in row.items() if not k.startswith("_") and k not in ("result", "table", "")})
        if not (key_field == "status" and row.get("_value") == "running" and span["fields"].get("status")):
            span["fields"][key_field] = row.get("_value")    # the start's `running` never over the end's status
        span["time"], span["measurement"] = row.get("_time"), row.get("_measurement")
    nodes: dict[str, dict] = {}
    waits: dict[str, int] = {}
    for span in spans.values():
        f = span["fields"]
        if span["measurement"] == "exec_step":
            if f.get("end_ns") and f.get("parent_id"):
                waits[f["parent_id"]] = max(waits.get(f["parent_id"], 0), int(float(f["end_ns"])))
            continue
        sid = f.get("span_id")
        if not sid:
            continue
        node = nodes.setdefault(sid, {"tags": {}, "fields": {}, "start": _ns(span["time"])})
        node["tags"].update(span["tags"])
        if f.get("end_ns"):
            node["fields"].update(f)
        else:
            node["fields"] = {**f, **node["fields"]}
        node["start"] = min(node["start"], _ns(span["time"]))
    found = []
    for sid, node in nodes.items():
        f, tags = node["fields"], node["tags"]
        if f.get("status") != "succeeded" or not f.get("end_ns") or not f.get("capability_path") or not f.get("inputs"):
            continue    # not a call, not sent, or not ended well
        if float(f.get("ahead_ms") or 0) > 0:
            continue
        end = int(float(f["end_ns"]))
        begin = max(node["start"], waits.get(sid, 0))
        found.append(Run(resource=tags.get("resource", ""), capability=tags.get("capability", ""),
                         capability_path=f["capability_path"], start_ns=node["start"], seconds=(end - begin) / 1e9,
                         inputs=json.loads(f.get("inputs") or "{}"), subjects=json.loads(f.get("subjects") or "[]"),
                         task=tags.get("task", "")))
    return sorted(found, key=lambda r: r.start_ns)
