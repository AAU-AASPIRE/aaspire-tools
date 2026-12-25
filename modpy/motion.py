"""The robots' motion over MQTT, for whoever draws it or learns from it: ``--motion mqtt://<broker>``.

On ``aaspire/<line>/robot/<Module>/motion``, retained, as planar-controller tells of the shuttles (its ``motion.py``), a batch
every ``every`` seconds while a joint moves:

    {"at": 1798200290.199, "ms": [0, 55, 109], "of": {"axes": [a1, a2, a3, a4, a5, a6, a1, ...]}}

``at``: this computer's clock at the first sample; ``ms``: each sample's time after it; the six joints' angles at each, degrees
as KRL has them. The sample before a move begins is in its first batch, the one it ends with in its last, which the broker
keeps: where the robot stands.

The angles are read on the connection that the module has to its robot (``C3Robot.on_axes``): nothing is written, and no
second connection is made to the controller. A broker that is away hinders no robot.
"""
from __future__ import annotations

import json
import logging

STILL = 0.01          # degrees: less is no motion
log = logging.getLogger(__name__)


class RobotMotion:
    """``told`` is a robot's ``on_axes``; ``client``: paho's, or any with ``publish``."""

    def __init__(self, client, topic: str, every: float = 0.1):
        self.client, self.topic, self.every = client, topic, every
        self.last: tuple[float, tuple] | None = None
        self.batch: list[tuple[float, tuple]] = []
        self.moving = False

    def told(self, at: float, angles: tuple) -> None:
        last, self.last = self.last, (at, angles)
        moves = last is None or max(abs(a - b) for a, b in zip(last[1], angles)) > STILL
        if moves and not self.moving and last is not None:
            self.batch.append(last)                      # where it begins
        if moves or self.moving:                         # the first still one too: where it ends
            self.batch.append(self.last)
        self.moving = moves and last is not None
        if self.batch and (not moves or last is None or at - self.batch[0][0] >= self.every):
            batch, self.batch = self.batch, []
            first = batch[0][0]
            told = {"at": round(first, 4), "ms": [round((t - first) * 1000.0, 1) for t, _ in batch],
                    "of": {"axes": [round(a, 2) for _, angles in batch for a in angles]}}
            self.client.publish(self.topic, json.dumps(told, separators=(",", ":")), qos=0, retain=True)


def connect(url: str, client_id: str):
    """A paho client that connects by itself, now or once the broker is there."""
    from urllib.parse import urlsplit
    import paho.mqtt.client as mqtt
    parts = urlsplit(url if "://" in url else f"mqtt://{url}")
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    client.reconnect_delay_set(1, 30)
    client.connect_async(parts.hostname or "localhost", parts.port or 1883, keepalive=30)
    client.loop_start()
    return client


def follow(runtimes, url: str, line: str = "lab", client=None) -> int:
    """Tells of every live robot of these modules; how many there are."""
    from .devices import C3Robot
    robots = [(rt.spec.module, drv) for rt in runtimes for drv in getattr(rt.points, "devices", {}).values() if isinstance(drv, C3Robot)]
    if robots and client is None:
        client = connect(url, "modpy-robots")
    for module, robot in robots:
        robot.on_axes = RobotMotion(client, f"aaspire/{line}/robot/{module}/motion").told
    log.info("the motion of %d robots goes to %s", len(robots), url)
    return len(robots)
