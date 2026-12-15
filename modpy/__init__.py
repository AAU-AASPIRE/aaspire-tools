"""modpy: a module of the line run in Python instead of IEC 61499, for modules whose skills are a
device's own programs (a KUKA robot's jobs): from its module spec, with the module rules' occupation,
PackML module state and skill state machines, served over OPC UA node for node as a generated
module on FORTE serves them. So the agents, the DMP, modlink and the HMI drive it as they drive any
module, and modreg describes it from the same spec.

Each equipment item's device is simulated (points.SimPoints) until it is driven live (``--live``, devices.LivePoints)
by the ``device`` its spec gives: ``c3bridge`` (a KUKA's KRL globals over the C3 Bridge, c3bridge.py) or ``tcp``
(a message per command, the grippers). With ``--service-port`` it serves the modules' service, as a Pi's module
service does (service.py): ``/health`` and ``/position``, and ``/modules/<Module>/...`` when it runs several.

    python -m modpy serve cell/modules/python/loading.yaml [more specs] [--port 4840] [--live [ITEMS]] [--service-port 8000]
"""
