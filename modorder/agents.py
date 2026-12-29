"""The agents (AAS-MAS, aaspire-mas) as an order's backend (plan D96), beside bt-controller (``backends``).

The order manager keeps an order the same way whoever runs it: planned, checked, released, followed, judged. An order for the agents
is given to their manager over HTTP with the Process AAS it is made by, and each unit gets a product agent, which finds its modules
itself. What differs from bt-controller, for the agents see to it themselves: the modules are brought up by their agents, their
stock is what their agents count (so the release does not look at the state store's), and after a fault the line is brought back with
its Reset. They change no line over, so such an order is not queued.

The line has one orchestrator in charge, switched in the web UI; the gateway knows which (``Gateway``). An order is released only while
its own is. The line's commands go through the gateway too: hold and unhold the order hold and unhold the line, the release starts
a line that is Idle. An order that is aborted lets in no more units, and aborts the line if some are on it."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from modreg.service import AasServer, b64

from .backends import PROCESS_INFORMATION, PROCESS_STRUCTURES, Checked, NoAnswer, elements, reference_value, submodel_of
from .order import MAS, Order

LANDING = "/Landing"                        # the capability, by the end of its IRI (plan D81)
GOES = ("Idle", "Execute")                  # the line's states an order is given to the agents in


def ask(who: str, url: str, method: str, path: str, body: dict | None = None, key: str = "", timeout: float = 10) -> tuple[int, dict]:
    """The answer's status and JSON, also where it is a refusal; ``NoAnswer`` where there is none."""
    request = urllib.request.Request(f"{url}/{path}", None if body is None else json.dumps(body).encode(), method=method, headers={
        "Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (OSError, ValueError) as e:
        raise NoAnswer(f"{who} {method} /{path}: {e}") from e


class Gateway:
    """The line's gateway: who is in charge of it, how it is, and its commands. ``key``: a person's key, where it asks for one."""

    def __init__(self, url: str, key: str = "", timeout: float = 30):
        self.url, self.key, self.timeout = url.rstrip("/"), key, timeout        # (a command is answered once the agents have followed)

    def line(self) -> dict:
        status, line = ask("the line's gateway", self.url, "GET", "line", timeout=10)
        if status != 200:
            raise RuntimeError(f"the line's gateway answers {status}")
        return line

    def command(self, command: str, order: Order) -> None:
        _, said = ask("the line's gateway", self.url, "POST", "line/command",
                      {"command": command, "by": "order manager", "why": order.id_short}, self.key, self.timeout)
        if not said.get("accepted"):
            raise RuntimeError(f"the line does not take {command}: {said.get('refused') or said.get('error') or 'no reason given'}")


class Agents:
    """The agents' manager as an order's backend: an order is one batch of theirs."""
    name = "the agents"

    def __init__(self, url: str, aas: AasServer, gateway: Gateway, timeout: float = 30):
        self.url, self.aas, self.gateway, self.timeout = url.rstrip("/"), aas, gateway, timeout

    def _ask(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        return ask("the agents", self.url, method, path, body, timeout=self.timeout)

    def _state(self, order: Order) -> dict | None:
        """How far the order is; None where the agents have no batch of it."""
        status, found = self._ask("GET", f"orders/state?{urllib.parse.urlencode({'order': order.id})}")
        if status not in (200, 404):
            raise RuntimeError(f"the agents answer {status} for {order.id_short}: {found.get('error', '')}")
        return found if status == 200 else None

    def check(self, order: Order) -> Checked:
        """Whether the agents can run the order: its Process AAS is the product's and holds a graph, and it asks for nothing they do not do."""
        found = Checked(process=order.process)
        shell = self.aas.get(f"shells/{b64(order.process)}") if order.process else None
        if shell is None:
            found.reasons.append(f"the AAS server has no Process AAS {order.process}")
            return found
        information = submodel_of(self.aas, shell, PROCESS_INFORMATION)
        product = reference_value(elements(information).get("Product")) if information else None
        if product != order.product:
            found.reasons.append(f"{order.process} is the process of {product}, not of {order.product}")
        structures = submodel_of(self.aas, shell, PROCESS_STRUCTURES)
        if structures is None:
            found.reasons.append(f"{order.process} holds no process graph")
        elif f'{LANDING}"' in json.dumps(structures):
            found.warnings.append("the agents do not land the shuttles: it hovers where the process has it land")
        if order.sampling.kind != "All":
            found.reasons.append("the agents cannot take sampled units yet: sampling All only")
        if order.goal.target == "GoodUnits":
            found.reasons.append("the agents do not start more units for the rejected ones: goal AllUnitsEnded only")
        if order.instances:
            found.warnings.append("the agents let in as many units as there are shuttles; the units at once are not theirs to take")
        return found

    def submit(self, order: Order, units: list[dict]) -> None:
        line = self.gateway.line()
        if line.get("orchestrator") != MAS:
            raise RuntimeError(f"the line's orchestrator is {line.get('orchestrator')}, not the agents")
        if line.get("state") not in GOES:
            raise RuntimeError(f"the line is {line.get('state')}: an order is given to the agents while it is {' or '.join(GOES)}")
        status, said = self._ask("POST", "orders", {"product": order.product, "quantity": len(units), "order": order.id, "process": order.process})
        if status != 201:
            raise RuntimeError(f"the agents do not take it: {said.get('error') or status}")
        if line["state"] == "Idle":                          # they have it, and begin with the line
            try:
                self.gateway.command("start", order)
            except NoAnswer:
                raise                                        # it may have started: how far the order is shows it
            except RuntimeError:
                self._end(order)
                raise

    def progress(self, order: Order) -> dict:
        found = self._state(order)
        if found is None:
            return {"state": "without this order: they were started again since", "done": False, "aborted": True}
        units, runs = found["units"], found["state"] == "Running" or found["on_line"]
        count = lambda *of: sum(u["status"] in of for u in units)                                        # noqa: E731
        return {"state": "EXECUTE" if runs else "ended before all its units" if found["state"] == "Ended" else "COMPLETE",
                "admitted": len(units), "running": count("Running"), "finished": count("Delivered", "Rejected"), "failed": count("Failed"),
                "done": not runs and found["state"] == "Done", "aborted": not runs and found["state"] == "Ended",
                "quantity": found["quantity"], "units": [{"unit": u["unit"], "status": u["status"]} for u in units]}

    def hold(self, order: Order) -> None:
        self.gateway.command("hold", order)

    def unhold(self, order: Order) -> None:
        self.gateway.command("unhold", order)

    def _end(self, order: Order) -> dict | None:
        status, found = self._ask("POST", "orders/end", {"order": order.id})
        if status not in (200, 404):
            raise RuntimeError(f"the agents do not end {order.id_short}: {found.get('error') or status}")
        return found if status == 200 else None

    def abort(self, order: Order) -> None:
        """At once: the line aborted where units of the order are on it, and no more let in, whichever of the two answers."""
        try:
            before = self._state(order)
        except RuntimeError:
            before = {"on_line": True}                       # not known: the line is aborted
        try:
            if before is not None and before["on_line"]:
                self.gateway.command("abort", order)
        finally:
            self._end(order)

    def at_rest(self) -> bool:
        return True                                          # asked only once the agents have said that they do not have the order
