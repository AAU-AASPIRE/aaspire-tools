"""One run of a line under the lab's own control: the line as JSON on stdin, what came of it as JSON on stdout, in the form of
the agents' runs (``aaspire_mas.baby.simulate``).

    python -m modsim.run <seed> --lab lab.json [--log] < line.json

bt-controller is started for the run and ended with it: its program (``BT_CONTROLLER``: the path), or else its image
(``BT_CONTROLLER_IMAGE``), which docker runs.
"""
from __future__ import annotations

import argparse
import http.server
import itertools
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from aaspire_mas.baby import simulate

from . import describe
from .line import SEM, Line, Store, handler, serve

BRIDGE = "172.17.0.1"                # docker's bridge: where a container finds this process
LOADING, UNLOADING, REJECTING = "LoadingModule", "UnloadingModule", "RejectingModule"
CLAIMS = ("Occupy", "Release")


def wall_for(line: dict) -> float:
    """The computing a run may take, s: the scheduler's part of it is the greater, and grows with the batch (some 13 s a vial
    with two runs at once: it plans again about twice a vial, for up to 3 s each time)."""
    return 120.0 + 25.0 * line["vials"]


def one(line: dict, seed: int, lab: dict, log: bool = False) -> dict:
    """The batch run by bt-controller; its own computing counts on the line's clock, as at the real line."""
    began = time.monotonic()
    if why := describe.problem(line):
        return simulate.failed(seed, why)
    env = describe.describe(lab, line)
    store = Store(lab["vocabulary"])
    observe(store, env)
    try:
        sim = Line({"routing": lab["routing"], **line}, env, store, seed)
    except (ValueError, RuntimeError) as e:          # (no room for so many shuttles, say)
        return simulate.failed(seed, str(e))
    for k in sim.table.shuttles:
        store.observe(f"{describe.AAS}PlanarShuttle{k}", "Occupancy", 0.0)
    broke: list = []
    try:
        with controller(env, store, sim, broke) as ask:
            health = batch(ask, env["process"], line["vials"], wall_for(line), broke)
        why = "" if health["state"] == "COMPLETE" else f"the controller stopped: {health.get('error') or health['state']}"
    except (RuntimeError, OSError) as e:
        why = str(e)
    return {**told(line, seed, why, env, sim, log), "computing": round(time.monotonic() - began, 2)}


def observe(store: Store, env: dict) -> None:
    """What the state store holds of the line before a batch, beside what the line itself observes."""
    aas = describe.AAS
    for subject, name, value in describe.places(env):
        store.observe(subject, "Absolute" + name, float(value))
    for nest, purpose, module in (("InputNest", "Supply", LOADING), ("GoodNest", "Delivery", UNLOADING),
                                  ("RejectNest", "Rejection", UNLOADING), ("RejectBin", None, REJECTING)):
        if aas + nest not in env["shells"]:          # (rejected into a nest, or since 25 Dec 2026 a bin)
            continue
        if purpose:
            store.observe(aas + nest, "NestPurpose", SEM + purpose)
        store.observe(aas + nest, "MountedAt", aas + module)
    store.observe(aas + "InputNest", "Material", "https://smartproductionlab.aau.dk/assets/Vial2R")
    store.observe(aas + "Operator1", "Available", True)


# --- the controller ----------------------------------------------------------------------------------------------------------


@contextmanager
def controller(env: dict, store: Store, sim: Line, broke: list):
    """bt-controller, started on the line; gives how to ask it. RuntimeError: why there is none."""
    program, image = os.environ.get("BT_CONTROLLER"), os.environ.get("BT_CONTROLLER_IMAGE")
    if not program and not image:
        raise RuntimeError("no bt-controller to run the line: set BT_CONTROLLER (its program) or BT_CONTROLLER_IMAGE")
    host = "127.0.0.1" if program else BRIDGE
    web = http.server.ThreadingHTTPServer((host, 0), handler(env, store))
    web.daemon_threads = True
    threading.Thread(target=web.serve_forever, daemon=True).start()
    listener = socket.create_server((host, 0))
    threading.Thread(target=serve, args=(listener, sim, broke), daemon=True).start()
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    name = f"modsim-{os.getpid()}"
    with tempfile.TemporaryDirectory(prefix="modsim-") as kept:
        settings = {"AAS_SERVER": host, "AAS_PORT": web.server_port, "AAS_REGISTRY": host, "AAS_REGISTRY_PORT": web.server_port,
                    "STATE_STORE_URL": f"http://{host}:{web.server_port}", "SIMULATED_LINE": f"{host}:{listener.getsockname()[1]}",
                    "BT_METRICS_DIR": f"{kept if program else '/tmp'}/metrics",
                    **({"BT_REST_API_PORT": port} if program else {})}
        command = [program] if program else [
            "docker", "run", "--rm", "--name", name, "--cpus", "4", "--memory", "2g", "-p", f"127.0.0.1:{port}:8090",
            *itertools.chain.from_iterable(("-e", f"{k}={v}") for k, v in settings.items()), image]
        with open(os.environ.get("BT_LOG", Path(kept) / "controller.log"), "w+b") as says:
            process = None

            def ask(method: str, path: str, body: dict | None = None):
                if process.poll() is not None:
                    says.seek(0)
                    last = (says.read().decode(errors="replace").strip().splitlines() or ["it says nothing"])[-1]
                    raise RuntimeError(f"the controller ended: {last[:300]}")
                request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                                 data=None if body is None else json.dumps(body).encode(),
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read() or b"null")
            try:
                process = subprocess.Popen(command, stdout=says, stderr=subprocess.STDOUT,
                                           **({"cwd": Path(program).parent, "env": {**os.environ, **{k: str(v) for k, v in settings.items()}}}
                                              if program else {}))
                yield ask
            finally:
                if process:
                    end(process, None if program else name)
                web.shutdown()
                web.server_close()
                listener.close()


def end(process: subprocess.Popen, container: str | None) -> None:
    """The controller ended, however far it has come up: its container may not be there yet when it is to go."""
    for _ in range(20):
        if process.poll() is not None:
            return
        if container:
            subprocess.run(["docker", "kill", container], capture_output=True)
        else:
            process.terminate()
        try:
            process.wait(1)
        except subprocess.TimeoutExpired:
            pass
    process.kill()
    process.wait()


def batch(ask, process: str, quantity: int, wall: float, broke: list) -> dict:
    """The order given as the order manager gives it, followed to its end: the controller's health then."""
    def until(states: tuple, seconds: float) -> dict:
        end, health = time.monotonic() + seconds, {}
        while time.monotonic() < end:
            if broke:
                raise RuntimeError(f"the simulated line broke: {broke[0]}")
            try:
                health = ask("GET", "/health")
                if health.get("state") in states:
                    return health
            except OSError:                           # (not up yet)
                pass
            time.sleep(0.05)
        raise RuntimeError(f"not finished after {seconds:.0f} s of computing" if "COMPLETE" in states else
                           f"the controller is {health.get('state', 'not up')}, not {' or '.join(states)}")
    until(("STOPPED",), 60)
    ask("POST", "/operations/Reset", {})
    until(("IDLE",), 30)
    ask("POST", "/operations/Start", {"Process": process, "Quantity": quantity})
    return until(("COMPLETE", "ABORTED"), wall)


# --- what came of it ---------------------------------------------------------------------------------------------------------


def told(line: dict, seed: int, why: str, env: dict, sim: Line, log: bool) -> dict:
    """The run as ``simulate.one`` tells one, from the calls the line took and the table's moves. A vial's time begins with its
    first call, the claim of a shuttle: the agents release a vial when a shuttle is free for it."""
    at = lambda t: round(t - sim.came_up, 3)                                     # noqa: E731
    page = {name: id_ for id_, name in env["modules"].items()}                   # the modules as the line names them
    kind = {name: m["kind"] for name, m in sim.steps.items()}
    now = at(sim.now)
    calls: dict[str, list] = {}
    for call in sim.log:
        calls.setdefault(call["unit"], []).append(call)
    moves: dict[int, list] = {x: [] for x in sim.driver.xbots}
    for xid, *row in sim.driver.log:
        moves[xid].append(row)

    units, whole, n_of = [], [], {}
    for n, (unit, mine) in enumerate(calls.items(), 1):
        n_of[unit] = n
        ended = [c for c in mine if c.get("ok") and c["what"] not in CLAIMS]
        span = lambda c: [at(c["t0"]), at(c["t1"])] if c else None               # noqa: E731
        first = lambda *names: next((c for c in ended if c["what"] in names), None)      # noqa: E731
        loads, unloads = first("Loading"), first("Unloading", "Rejecting")
        shuttle = next((int(c["at"][13:]) for c in mine if c["at"].startswith("PlanarShuttle")), 0)
        told_unit = {"n": n, "shuttle": shuttle, "t0": at(mine[0]["sent"]), "t1": at(unloads["t1"]) if unloads else None,
                     "steps": [{"kind": kind[c["at"]], "at": page[c["at"]], "t0": at(c["t0"]), "t1": at(c["t1"])}
                               for c in ended if c["at"] in kind],
                     "rejected": bool(unloads and unloads["what"] == "Rejecting"),
                     **({"loads": span(loads)} if loads else {}), **({"unloads": span(unloads)} if unloads else {})}
        units.append(told_unit)
        if not loads or not unloads:
            continue
        began, end = mine[0]["sent"], unloads["t1"]
        work, handling = (covered([(c["t0"], c["t1"]) for c in ended if (c["at"] in kind) == steps and
                                   (steps or c in (loads, unloads))]) for steps in (True, False))
        legs = [(c["t0"], c["t1"]) for c in ended if c["what"] == "MoveToPosition"]
        driven = [(max(t0, a), min(t1, b)) for a, b in legs for t0, t1, *_ in moves.get(shuttle, []) if t0 < b and t1 > a]
        busy = [*((c["t0"], c["t1"]) for c in ended if c["at"] in kind or c in (loads, unloads)), *driven]
        # talk: a call or its answer is on its way, and nothing else happens to the vial
        talk = [(a, min(b, end)) for c in mine if "answered" in c
                for a, b in ((c["sent"], c["t0"]), (c["t1"], c["answered"])) if a < end]
        flow, move, talked = end - began, covered(driven), covered(talk + busy) - covered(busy)
        steps = {s["kind"]: s["t1"] for s in told_unit["steps"]}
        whole.append({"t1": told_unit["t1"], "good": not told_unit["rejected"], "flow": flow, "work": work, "handling": handling,
                      "move": move, "talk": talked, "wait": flow - work - handling - move - talked,
                      "exposed": max(0.0, steps.get("stoppering", 0) - steps.get("filling", 0))})
    ok = not why and bool(whole)
    lost = line["vials"] - len(whole)
    if why:
        why = f"{why}: {len(whole)} of {line['vials']} vials done"
    elif lost:
        failed = next((c for c in sim.log if not c.get("ok", True)), None)
        why = f"{lost} of {line['vials']} vials given up" + (
            f" (vial {n_of[failed['unit']]}: {page.get(failed['at'], failed['at'])}, {failed['what']}: {failed['error']})" if failed else "")
    ends = sorted(v["t1"] for v in whole)
    span = ends[-1] if ok else max(now, 1.0)
    mean = lambda key: sum(v[key] for v in whole) / len(whole) if whole else 0.0         # noqa: E731
    first = min(line["shuttles"], len(ends) - 1)
    done = {name: [c for c in sim.log if c["at"] == name and c.get("ok") and c["what"] not in CLAIMS] for name in sim.steps}
    problems = list(sim.problems)
    if sim.driver.collisions:
        problems.append(f"{len(sim.driver.collisions)} times two shuttles touched")
    found = {
        "ok": ok, "why": why[:400], "givenUp": lost if ok else 0, "seed": seed, "span": round(span, 3),
        "rate": 3600 * sum(v["good"] for v in whole) / span if ok else 0,
        "steady": 3600 * (len(ends) - 1 - first) / (ends[-1] - ends[first]) if ok and len(ends) > first + 1 else 0,
        "flow": mean("flow"), "exposed": mean("exposed"),
        "parts": {k: mean(k) for k in ("work", "handling", "move", "wait", "talk")},
        "modules": [{"id": page[name], "kind": kind[name], "used": sum(c["t1"] - c["t0"] for c in done[name]) / span,
                      "done": len(done[name]), "down": 0} for name in sim.steps],
        "messages": sum(1 + ("answered" in c) for c in sim.log), "problems": problems}
    if log:
        found["log"] = {
            "docks": {name: [d["point"][0], d["point"][1], d["point"][2] or 0] for name, d in sim.docks.items()},
            "units": units, "messages": messages(sim.log, page, at),
            "moduleSteps": [{"id": page[name], "kind": kind[name], "steps": [
                {"unit": n_of[c["unit"]], "t0": at(c["t0"]), "t1": at(c["t1"])} for c in done[name]]} for name in sim.steps],
            "shuttles": [{"id": x, "start": [round(v, 1) for v in sim.stand[x]], "moves": [
                {"t0": at(t0), "t1": at(t1), "a": simulate._mm(a), "b": simulate._mm(b), "h": simulate._quarter(h),
                 "g": simulate._quarter(g), **({"corner": simulate._mm(corner[0]), "radius": round(1000 * corner[1], 1)} if corner else {})}
                for t0, t1, a, b, h, g, corner in rows if at(t1) > 0]} for x, rows in moves.items()],
            "motion": {**sim.motion, "settle": 0}}
    return found


def covered(spans: list[tuple[float, float]]) -> float:
    """How much time the spans cover together."""
    total, until = 0.0, float("-inf")
    for a, b in sorted(spans):
        total += max(0.0, b - max(a, until))
        until = max(until, b)
    return total


def messages(calls: list[dict], page: dict, at) -> list[dict]:
    """Every call and its answer, between the controller and the module or the table."""
    ends = {LOADING: "Loading", UNLOADING: "Unloading", REJECTING: "Unloading"}      # (as the page names the line's two)
    found = []
    for call in calls:
        to = page.get(call["at"]) or ends.get(call["at"], "Table")
        for sent, came, frm, by, what in (("sent", "t0", "Controller", to, "order"), ("t1", "answered", to, "Controller", "done")):
            if came in call:
                found.append({"t": at(call[sent]), "delay": round(call[came] - call[sent], 6), "from": frm, "to": by, "type": what,
                              "lost": False})
    return sorted(found, key=lambda m: m["t"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m modsim.run", description=__doc__.splitlines()[0])
    parser.add_argument("seed", type=int)
    parser.add_argument("--lab", required=True, help="the lab's AASs, as modsim.lab reads them (JSON)")
    parser.add_argument("--log", action="store_true", help="with everything that happened, for the player")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))        # (the controller is ended on the way out)
    logging.basicConfig(level=os.environ.get("LOG", "ERROR"), format="%(name)s %(message)s", stream=sys.stderr)
    line = json.load(sys.stdin)
    if why := simulate.problem(line):
        print(why, file=sys.stderr)
        return 2
    lab = json.loads(Path(args.lab).read_text(encoding="utf-8"))
    print(json.dumps(one(line, args.seed, lab, args.log), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
