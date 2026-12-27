"""The backends an order runs on (plan D56 (2)): one contract, check, submit, progress, hold and abort.

``BtController`` runs an order on bt-controller (its REST API, ``docs/ARCHITECTURE.md`` there): the order's Process
AAS, the precedence graph planned for it (``modorder.planning``), is started as one batch of ``quantity`` units. The
scheduler (CP-SAT, plan step 8) is not between them yet, so Scheduled passes straight on; bt-controller's batch admits
the units in turn and compiles each unit's tree from the graph (plan 4.14 step 7). An adapter for AAS-MAS's agents (its manager's ``POST /orders``) is to come, without
changing AAS-MAS.

What each unit became (4.16 gap 8) bt-controller does not report: its counts do not tell delivered from rejected, nor
which unit ended how. The state store does (``StoreUnits``): bt-controller's journal holds each unit it admitted, its
process, when, and how its tree ended; the state, the task that served it (lab:Serves) and whether it was delivered or
rejected (D57). Its deviations, the tasks that failed and where (D66), are read there too. bt-controller runs one batch at a time, so the units of the order's Process AAS admitted since the order
was scheduled are the order's, in the order they were admitted.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from modreg.service import AasServer, b64

from .order import Order, instant

PROCESS_INFORMATION = "https://smartproductionlab.aau.dk/ProcessInformation/1/0/Submodel"
JOURNAL = "https://smartproductionlab.aau.dk/state/journal"
J = "https://smartproductionlab.aau.dk/execution/journal#"
STATE = "https://smartproductionlab.aau.dk/state"
LAB = "https://smartproductionlab.aau.dk/semantics/"
RECORD = "https://smartproductionlab.aau.dk/dmp/state#"          # the provenance of a fact, as the DMP writes it


@dataclass
class Checked:
    """What a backend found: the Process AAS it will run (pinned with its revision), and what stops the order."""
    process: str | None = None
    revision: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Backend(Protocol):
    name: str

    def check(self, order: Order) -> Checked: ...
    def submit(self, order: Order, units: list[dict]) -> None: ...
    def run_task(self, process: str, unit: str | None = None, frees: list[str] | None = None,
                 only_frees: bool = False) -> None: ...  # a task that makes no unit (D64 (4)); unit: the one it is about
    #                                                      (D66 (5)); frees: failed tasks that let go what they hold first
    def task_state(self) -> str: ...                             # the task's: running, done or failed
    def deviations(self, batches: list[str]) -> dict[str, list[dict]]: ...   # of each batch that has any (D66)
    def set_deviation(self, deviation: str, state: str) -> None: ...         # Open, Approved or Closed (D66 (5))
    def progress(self, order: Order) -> dict: ...        # admitted, running, finished, failed, done, state; units
    def complete(self, order: Order) -> None: ...         # begin no more units; those that run may end (D88)
    def stop(self, order: Order) -> None: ...             # halt the units that run; the batch can still be asked for (D88)
    def hold(self, order: Order) -> None: ...
    def unhold(self, order: Order) -> None: ...
    def abort(self, order: Order) -> None: ...
    def at_rest(self) -> bool: ...                          # it runs nothing: an abort has taken effect


def reference_value(element: dict | None) -> str | None:
    keys = ((element or {}).get("value") or {}).get("keys") or []
    return keys[-1]["value"] if keys else None


def elements(submodel: dict) -> dict[str, dict]:
    return {e["idShort"]: e for e in submodel.get("submodelElements") or []}


PROCESS_STRUCTURES = "https://smartproductionlab.aau.dk/ProcessStructures/1/0/Submodel"
PROCESS_STRUCTURE = "https://smartproductionlab.aau.dk/ProcessStructure/3/0"            # one of them, a collection in it
# Until bt-controller compiles each unit's tree from the graph (plan 4.14 step 7) it reads the tree from this submodel
# (its AASClient::fetchBehaviourTree); a Process AAS holds the graph only (D41), so a planned order waits for step 7.


def semantic_id(element: dict) -> str | None:
    return ((element.get("semanticId") or {}).get("keys") or [{}])[0].get("value")


def submodel_of(aas: AasServer, shell: dict, wanted: str) -> dict | None:
    for ref in shell.get("submodels") or []:
        sm = aas.get(f"submodels/{b64(ref['keys'][0]['value'])}")
        if sm and semantic_id(sm) == wanted:
            return sm
    return None


def _unit_status(row: dict) -> str:
    result = row.get("result")
    if result is None:
        return "Running"
    if result != "SUCCESS":
        return "Failed"
    if row.get("delivered") == "true":
        return "Delivered"
    return "Rejected" if row.get("rejected") == "true" else "Finished"


class NoAnswer(RuntimeError):
    """The backend did not answer: whether it did what it was asked is not known."""


class StoreUnits:
    """The units a process's run admitted and how each ended, from the state store (SPARQL 1.1, Oxigraph's ``/query``)."""

    def __init__(self, url: str, timeout: float = 10):
        self.endpoint, self.timeout = f"{url.rstrip('/')}/query", timeout
        self.updates = f"{url.rstrip('/')}/update"

    def select(self, query: str) -> list[dict]:
        request = urllib.request.Request(self.endpoint, data=urllib.parse.urlencode({"query": query}).encode(),
                                         headers={"Accept": "application/sparql-results+json",
                                                  "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                rows = json.loads(response.read())["results"]["bindings"]
        except (OSError, ValueError, KeyError) as e:
            raise RuntimeError(f"the state store {self.endpoint}: {e}") from e
        return [{k: v["value"] for k, v in row.items()} for row in rows]

    def update(self, update: str) -> None:
        request = urllib.request.Request(self.updates, data=urllib.parse.urlencode({"update": update}).encode(),
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout):
                pass
        except OSError as e:
            raise RuntimeError(f"the state store {self.updates}: {e}") from e

    def set_deviation(self, deviation: str, state: str) -> None:
        """Write where a deviation stands (Open, Approved, Closed) and that the order manager says so (spec 13.4)."""
        prop = f"{LAB}DeviationState"
        record = f"urn:dmp:state:{hashlib.sha256(f'{deviation}{chr(10)}{prop}'.encode()).hexdigest()}"
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.update(f"""DELETE {{ GRAPH <{STATE}> {{ <{deviation}> <{prop}> ?o }} }}
INSERT {{ GRAPH <{STATE}> {{ <{deviation}> <{prop}> <{LAB}Deviation{state}> }} }}
WHERE {{ GRAPH <{STATE}> {{ <{deviation}> a <{LAB}Deviation> . OPTIONAL {{ <{deviation}> <{prop}> ?o }} }} }} ;
DELETE WHERE {{ GRAPH <{STATE}/provenance> {{ <{record}> ?p ?v }} }} ;
INSERT DATA {{ GRAPH <{STATE}/provenance> {{ <{record}> <{RECORD}subject> <{deviation}> ; <{RECORD}property> <{prop}> ;
  <{RECORD}writer> "modorder" ; <{RECORD}time> "{at}"^^<http://www.w3.org/2001/XMLSchema#dateTime> }} }}""")

    def set_amount(self, resource: str, prop: str, amount: float) -> None:
        """Write a number the order manager states of a resource (D84, D85): how much of its material it has left, as a person
        counted it, or how much the next order wants in it."""
        record = f"urn:dmp:state:{hashlib.sha256(f'{resource}{chr(10)}{prop}'.encode()).hexdigest()}"
        at, double = datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "http://www.w3.org/2001/XMLSchema#double"
        self.update(f"""DELETE WHERE {{ GRAPH <{STATE}> {{ <{resource}> <{prop}> ?o }} }} ;
INSERT DATA {{ GRAPH <{STATE}> {{ <{resource}> <{prop}> "{float(amount)}"^^<{double}> }} }} ;
DELETE WHERE {{ GRAPH <{STATE}/provenance> {{ <{record}> ?p ?v }} }} ;
INSERT DATA {{ GRAPH <{STATE}/provenance> {{ <{record}> <{RECORD}subject> <{resource}> ; <{RECORD}property> <{prop}> ;
  <{RECORD}writer> "modorder" ; <{RECORD}time> "{at}"^^<http://www.w3.org/2001/XMLSchema#dateTime> }} }}""")

    def set_place(self, unit: str, holder: str | None, rejected: bool = False) -> None:
        """Write where a person says a unit is (D88): on or in ``holder``, or (None) no longer on the line, and then whether it left
        it ``rejected``."""
        said = {f"{LAB}HeldBy": f"<{holder}>" if holder else None, **({f"{LAB}Rejected": "true"} if rejected else {})}
        at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        for prop, value in said.items():
            record = f"urn:dmp:state:{hashlib.sha256(f'{unit}{chr(10)}{prop}'.encode()).hexdigest()}"
            self.update(f"""DELETE WHERE {{ GRAPH <{STATE}> {{ <{unit}> <{prop}> ?o }} }} ;
{f"INSERT DATA {{ GRAPH <{STATE}> {{ <{unit}> <{prop}> {value} }} }} ;" if value else ""}
DELETE WHERE {{ GRAPH <{STATE}/provenance> {{ <{record}> ?p ?v }} }} ;
INSERT DATA {{ GRAPH <{STATE}/provenance> {{ <{record}> <{RECORD}subject> <{unit}> ; <{RECORD}property> <{prop}> ;
  <{RECORD}writer> "modorder" ; <{RECORD}time> "{at}"^^<http://www.w3.org/2001/XMLSchema#dateTime> }} }}""")

    def units(self, process: str, since: str) -> list[dict]:
        """The units of ``process`` admitted from ``since`` (ISO 8601) on, in the order admitted: unit, task, status; placed:
        Delivered or Rejected where it has come to its end, also while its tree still runs; and waiting: it is still in what it
        comes from (nothing of the line that runs: a nest)."""
        rows = self.select(f"""SELECT ?unit ?admitted ?result ?task ?delivered ?rejected ?holder ?runs WHERE {{
  GRAPH <{JOURNAL}> {{ ?unit <{J}process> <{process}> ; <{J}admittedAt> ?admitted .
    OPTIONAL {{ ?unit <{J}result> ?result }} }}
  FILTER(?admitted >= "{since}"^^<http://www.w3.org/2001/XMLSchema#dateTime>)
  OPTIONAL {{ GRAPH <{STATE}> {{ ?task <{LAB}Serves> ?unit }} }}
  OPTIONAL {{ GRAPH <{STATE}> {{ ?unit <{LAB}Delivered> ?delivered }} }}
  OPTIONAL {{ GRAPH <{STATE}> {{ ?unit <{LAB}Rejected> ?rejected }} }}
  OPTIONAL {{ GRAPH <{STATE}> {{ ?unit <{LAB}HeldBy> ?holder }} OPTIONAL {{ GRAPH <{STATE}> {{ ?holder <{LAB}PackMLState> ?runs }} }} }}
}} ORDER BY ?admitted ?unit""")
        units, seen = [], set()
        for row in rows:
            if row["unit"] not in seen:
                seen.add(row["unit"])
                placed = next((k for k in ("Delivered", "Rejected") if row.get(k.lower()) == "true"), None)
                units.append({"unit": row["unit"], "task": row.get("task"), "status": _unit_status(row), "placed": placed,
                              "waiting": placed is None and "holder" in row and "runs" not in row})
        return units

    def deviations(self, batches: list[str]) -> dict[str, list[dict]]:
        """The deviations raised in ``batches`` (what bt-controller was started with as Batch), oldest first (D66): each
        as an ``Order`` keeps it (``order.DEVIATION``)."""
        if not batches:
            return {}
        cause = " ".join(f"OPTIONAL {{ ?id <{J}{term}> ?{term} }}" for term in
                         ("unit", "node", "capability", "resource", "check", "callStatus", "error", "message", "invocation"))
        rows = self.select(f"""SELECT * WHERE {{
  VALUES ?batch {{ {" ".join(f"<{b}>" for b in batches)} }}
  GRAPH <{JOURNAL}> {{ ?id <{J}batch> ?batch ; <{J}task> ?task ; <{J}raisedAt> ?raisedAt . {cause} }}
  GRAPH <{STATE}> {{ ?id <{LAB}DeviationState> ?state . OPTIONAL {{ ?id <{LAB}Concerns> ?concerns }} }}
}} ORDER BY ?raisedAt ?id ?concerns""")
        found: dict[str, dict[str, dict]] = {}
        for row in rows:
            batch, concerns = row.pop("batch"), row.pop("concerns", None)
            row["raisedAt"] = instant(row["raisedAt"]).isoformat()       # as an AAS's xs:dateTime reads back
            row["state"] = row["state"].removeprefix(f"{LAB}Deviation")
            deviation = found.setdefault(batch, {}).setdefault(row["id"], {**row, "concerns": []})
            if concerns:
                deviation["concerns"].append(concerns)
        return {batch: list(by_id.values()) for batch, by_id in found.items()}


RESET_POLLS = 50                    # 10 s for bt-controller to reset after a batch
IDLE_POLLS = 5                      # a task begun, and bt-controller idle at so many polls in a row: it was started again and has lost it


class BtController:
    """bt-controller as an order's backend: one order at a time, as one batch."""
    name = "bt-controller"

    def __init__(self, url: str, aas: AasServer, timeout: float = 10, store: StoreUnits | None = None):
        self.url, self.aas, self.timeout, self.store = url.rstrip("/"), aas, timeout, store
        self.idle = 0                                # polls of a task that found the controller idle, in a row

    # The controller's REST API.
    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"{self.url}/{path}", data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"bt-controller {method} /{path}: HTTP {e.code} {e.read()[:300]!r}") from e
        except (OSError, ValueError) as e:
            raise NoAnswer(f"bt-controller {method} /{path}: {e}") from e

    def health(self) -> dict:
        return self._call("GET", "health")

    def check(self, order: Order) -> Checked:
        """Whether bt-controller can run the order: its Process AAS holds one precedence graph (in ProcessStructures) of the
        order's product, and the order asks for nothing the controller cannot take."""
        found = Checked(process=order.process)
        shell = self.aas.get(f"shells/{b64(order.process)}") if order.process else None
        if shell is None:
            found.reasons.append(f"the AAS server has no Process AAS {order.process}")
            return found
        info = submodel_of(self.aas, shell, PROCESS_INFORMATION)
        product = reference_value(elements(info).get("Product")) if info else None
        if product not in (None, order.product):
            found.reasons.append(f"{order.process} is the process of {product}, not of {order.product}")
        structures = submodel_of(self.aas, shell, PROCESS_STRUCTURES)
        if structures is None:
            found.reasons.append(f"{order.process} holds no precedence graph (ProcessStructures 1.0): one planned before "
                                 f"D77 is planned anew by an order that names no Process AAS")
        elif len(ways := [e for e in structures.get("submodelElements") or [] if semantic_id(e) == PROCESS_STRUCTURE]) != 1:
            found.reasons.append(f"{order.process} holds {len(ways)} process structures; bt-controller takes one, choosing "
                                 f"between several is not built yet (D77)")
        if order.sampling.kind != "All":
            # bt-controller admits units it mints itself; it cannot yet take facts per unit (plan 4.16, gap 5).
            found.reasons.append("bt-controller cannot take sampled units yet (plan 4.16, gap 5): sampling All only")
        if order.goal.target == "GoodUnits":
            # its batch replaces failed units, not rejected ones (a loop at the order's level, D51 (6))
            found.reasons.append("bt-controller cannot start more units for the rejected ones yet: goal AllUnitsEnded only")
        if self.store is None and order.goal.max_reject_rate is not None:
            found.warnings.append("no state store: the rejects are not counted, so the reject rate is not judged")
        return found

    def submit(self, order: Order, units: list[dict]) -> None:
        self._start(order.process, len(units), order.instances or len(units), "production", order.id)

    def run_task(self, process: str, unit: str | None = None, frees: list[str] | None = None, only_frees: bool = False) -> None:
        """Run the task of ``process`` once (its graph makes no unit: the readiness task, D64 (4)), as maintenance;
        ``unit``: the one it is about, where there is one (a recovery's, D66 (5)); ``frees``: the tasks that failed on it
        before, which let go what they still hold first, with ``only_frees`` nothing more."""
        self._start(process, 0 if only_frees else 1, 1, "maintenance", process, unit, frees)

    def task_state(self) -> str:
        """Where the task ``run_task`` started stands: running, done (it succeeded) or failed, also where the controller lost it."""
        health = self.health()
        state, batch = health.get("state"), health.get("batch") or {}
        self.idle = self.idle + 1 if state == "IDLE" else 0
        if state in ("ABORTED", "STOPPED") or batch.get("failed", 0) or self.idle >= IDLE_POLLS:
            return "failed"
        return "done" if state == "COMPLETE" else "running"

    def _start(self, process: str, quantity: int, instances: int, kind: str, batch: str,
               unit: str | None = None, frees: list[str] | None = None) -> None:
        try:
            state, self.idle = self.health().get("state"), 0
            for before, command, after in ((("ABORTED",), "Clear", "STOPPED"), (("COMPLETE", "STOPPED"), "Reset", "IDLE")):
                if state in before:
                    self._call("POST", f"operations/{command}")
                    for _ in range(RESET_POLLS):         # it takes a moment
                        state = self.health().get("state")
                        if state == after:
                            break
                        time.sleep(0.2)
        except NoAnswer as e:
            raise RuntimeError(str(e)) from e            # nothing was started
        if state != "IDLE":
            raise RuntimeError(f"bt-controller is {state}, not IDLE: it runs another batch")
        self._call("POST", "operations/Start", {"Process": process, "Quantity": quantity,
                                                "Instances": instances,     # 0: all at once
                                                "TaskKind": kind, "Batch": batch,
                                                **({"Unit": unit} if unit else {}),
                                                **({"Frees": frees} if frees else {})})

    def deviations(self, batches: list[str]) -> dict[str, list[dict]]:
        return self.store.deviations(batches) if self.store is not None else {}

    def set_deviation(self, deviation: str, state: str) -> None:
        if self.store is None:
            raise RuntimeError("no state store: a deviation's state is kept there")
        self.store.set_deviation(deviation, state)

    def progress(self, order: Order) -> dict:
        health = self.health()
        batch, state = health.get("batch") or {}, health.get("state")
        # A unit that ended rejected succeeded too (its goal allows it): good and rejected apart need the store. Started again
        # since, bt-controller has no batch to count.
        found = {"state": state, **({"admitted": batch.get("admitted", 0), "running": batch.get("running", 0),
                                     "finished": batch.get("succeeded", 0), "failed": batch.get("failed", 0)} if batch else {}),
                 "done": state == "COMPLETE", "aborted": state in ("ABORTED", "STOPPED"),
                 "why_closed": batch.get("why_closed"),             # it makes no more units: what it saw (D87)
                 "quantity": batch.get("quantity")}                 # this batch's: an order that went on has had others (D88)
        since = next((h["at"] for h in reversed(order.history) if h["state"] == "Scheduled"), None)       # this batch's: D88
        if self.store is not None and order.process and since:
            try:
                found["units"] = self.store.units(order.process, since)
            except RuntimeError as e:
                found["units_error"] = str(e)
        return found

    def complete(self, order: Order) -> None:
        self._call("POST", "operations/Complete")

    def stop(self, order: Order) -> None:
        self._call("POST", "operations/Stop")

    def hold(self, order: Order) -> None:
        self._call("POST", "operations/Hold")

    def unhold(self, order: Order) -> None:
        self._call("POST", "operations/Unhold")

    def abort(self, order: Order) -> None:
        self._call("POST", "operations/Abort")

    def at_rest(self) -> bool:
        return self.health().get("state") in ("ABORTED", "STOPPED", "IDLE", "COMPLETE")
