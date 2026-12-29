"""The simulation service of the lab's own control, for the web UI's page: asked and answering as the agents' service
(``aaspire_mas.simulation``: GET /simulate, POST /simulate/runs), whose HTTP side this is. With "follow": true the runs of
``log`` are told while they are computed too, some two lines a second: the run so far, with "partial": true.

    python -m modsim --basyx http://localhost:8081 --store http://localhost:7878 [--http 8099] [--workers 2]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from aaspire_mas import simulation
from aaspire_mas.baby import simulate

from . import lab
from .run import wall_for


class Runs(simulation.Runs):
    """The runs under bt-controller, each a process of its own, on the lab's AASs as they are when the runs are asked for. A line may
    name the ``product`` it makes (its AAS id): its process is that of the product's newest order, with any step more than once."""
    repeats = True

    def __init__(self, workers: int, basyx: str, store: str):
        super().__init__(workers)
        self.basyx, self.store = basyx, store

    async def all(self, line, seeds, log, follow=False):
        with tempfile.TemporaryDirectory(prefix="modsim-") as kept:
            line = {**line, "lab": f"{kept}/lab.json"}
            try:
                found = await asyncio.to_thread(lab.read, self.basyx, self.store, line.get("product"))
            except Exception as e:                    # noqa: BLE001  (the answer has begun: each run says why it is none)
                for seed in seeds:
                    yield simulate.failed(seed, f"the lab's AASs could not be read: {e}"[:300])
                return
            Path(line["lab"]).write_text(json.dumps(found), encoding="utf-8")
            rows: asyncio.Queue = asyncio.Queue()     # the runs that ended, and how far one is that is followed
            runs = super().all({**line, "tell": rows.put_nowait if follow else None}, seeds, log)

            async def end() -> None:
                try:
                    async for found in runs:
                        rows.put_nowait(found)
                finally:
                    rows.put_nowait(None)
            ending = asyncio.ensure_future(end())
            try:
                while (row := await rows.get()) is not None:
                    yield row
                await ending                          # (what broke it is the caller's to know)
            finally:
                ending.cancel()
                await asyncio.gather(ending, return_exceptions=True)
                await runs.aclose()

    async def one(self, line, seed, log):
        line = dict(line)
        kept, tell, limit = line.pop("lab"), line.pop("tell", None), wall_for(line) + 120
        async with self.free:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "modsim.run", str(seed), "--lab", kept, *(["--log"] if log else []),
                *(["--follow"] if log and tell else []), limit=1 << 26,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True)               # (ended with its controller)
            try:
                found, err = await asyncio.wait_for(answered(process, json.dumps(line).encode(), tell), limit)
            except asyncio.TimeoutError:
                return simulate.failed(seed, f"not finished after {limit:.0f} s of computing")
            finally:
                if process.returncode is None:
                    await ended(process)
        if process.returncode or found is None:
            return simulate.failed(seed, (err.decode(errors="replace").strip().splitlines() or ["the run broke off"])[-1][:300])
        return found


async def answered(process: asyncio.subprocess.Process, line: bytes, tell) -> tuple[dict | None, bytes]:
    """What the run says of itself at its end, and its errors; ``tell``: takes how far it is before that."""
    async def rows() -> dict | None:
        found = None
        async for row in process.stdout:
            found = json.loads(row)
            if found.get("partial"):
                tell(found)
                found = None
        return found

    async def give() -> None:
        try:
            process.stdin.write(line)
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                                      # (it has ended: its errors say why)
        process.stdin.close()
    _, found, err = await asyncio.gather(give(), rows(), process.stderr.read())
    await process.wait()
    return found, err


async def ended(process: asyncio.subprocess.Process) -> None:
    """The run ended with its controller; by force when it does not end by itself."""
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 15)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        os.killpg(process.pid, signal.SIGKILL)
        await process.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m modsim", description=__doc__.splitlines()[0])
    parser.add_argument("--basyx", required=True, help="the lab's AAS server, read only")
    parser.add_argument("--store", required=True, help="the state store: its vocabulary")
    parser.add_argument("--http", type=int, default=8099)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--workers", type=int, default=2, help="runs at a time (default: 2): the scheduler's computing counts "
                                                               "as time on the line, so they must not take it from each other")
    args = parser.parse_args(argv)

    async def serve() -> None:
        runner = await simulation.serve(Runs(args.workers, args.basyx, args.store), args.http, args.host)
        print(f"the scheduler's simulation service on http://{args.host}:{args.http}/simulate, {args.workers} runs at a time", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
