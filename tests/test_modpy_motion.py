"""The robots' joints told over MQTT (modpy.motion), read on the connection the module has to its robot, here the test controller of
test_modpy_devices: whole moves in batches, and a robot served as before when its joints cannot be read."""
import json
import time

import pytest

from modpy.devices import LivePoints, axes_of
from modpy.motion import RobotMotion, follow
from test_modpy_devices import controller, live_spec, until                       # noqa: F401

HOME = "{E6AXIS: A1 0.0, A2 -90.0000, A3 90.0, A4 0.0, A5 9.0E+01, A6 -1.5e-3, E1 0.0, E2 0.0, E3 0.0, E4 0.0, E5 0.0, E6 0.0}"


class Client:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, json.loads(payload), retain))


class Runtime:
    def __init__(self, spec, points):
        self.spec, self.points = spec, points


def test_the_angles_of_axis_act():
    assert axes_of(HOME) == (0.0, -90.0, 90.0, 0.0, 90.0, -0.0015)
    with pytest.raises(ValueError):
        axes_of("{E6AXIS: A1 0.0}")


def test_a_move_is_told_whole_and_nothing_while_the_robot_stands():
    client = Client()
    motion = RobotMotion(client, "t")
    for i, a1 in enumerate([0.0] * 5 + [2.0 * n for n in range(1, 11)] + [20.0] * 10):
        motion.told(100 + 0.05 * i, (a1, -90.0, 90.0, 0.0, 90.0, 0.0))
    (_, first, retained), *moves = client.sent
    assert first == {"at": 100.0, "ms": [0], "of": {"axes": [0.0, -90.0, 90.0, 0.0, 90.0, 0.0]}} and retained     # where it stands
    samples = [(round(m["at"] + ms / 1000, 2), a1) for _, m, _ in moves for ms, a1 in zip(m["ms"], m["of"]["axes"][::6])]
    assert samples == [(100.2, 0.0)] + [(round(100.2 + 0.05 * n, 2), 2.0 * n) for n in range(1, 11)] + [(100.75, 20.0)]


def test_the_joints_are_read_on_the_module_s_own_connection(controller):          # noqa: F811
    controller.vars["$AXIS_ACT"] = HOME
    client, spec = Client(), live_spec("loading", controller.port)
    points = LivePoints(spec, only={"Robot"})
    try:
        assert follow([Runtime(spec, points)], "mqtt://nowhere", client=client) == 1
        assert until(lambda: client.sent)
        assert client.sent[0][0] == "aaspire/lab/robot/Loading/motion"
        assert abs(client.sent[0][1]["at"] - time.time()) < 5
        controller.set(AAS_BUSY=True)                                            # a job runs: read every time
        controller.vars["$AXIS_ACT"] = HOME.replace("A1 0.0", "A1 12.5")
        assert until(lambda: client.sent[-1][1]["of"]["axes"][-6] == 12.5)
        assert not [name for name, _ in controller.writes if name.startswith("$")]
    finally:
        points.close()


def test_a_robot_whose_joints_are_refused_is_served_as_before(controller):        # noqa: F811
    client, spec = Client(), live_spec("loading", controller.port)
    points = LivePoints(spec, only={"Robot"})
    robot = points.devices["Robot"]
    try:
        follow([Runtime(spec, points)], "mqtt://nowhere", client=client)
        assert until(lambda: robot.on_axes is None) and robot.connected and until(lambda: robot.read("Ready") is True)
        assert client.sent == []
    finally:
        points.close()
