"""modsim: a line of the web UI's simulation under the lab's own control (plan D80).

bt-controller itself (its scheduler, behaviour trees and journal) runs a batch as at the real line, in simulated time
(``SIMULATED_LINE``). What stands in for the lab is here: its AAS server with the line described by the lab's AASs
(``describe``), its state store, its modules, its table and the DMP (``line``). The step times, the delays, the table and
what a run is told as are those of the agents' runs (``aaspire_mas.baby.simulate``), so that the two can be compared.

    python -m modsim --basyx http://localhost:8081 --store http://localhost:7878      # the service, for the web UI
    python -m modsim.run 1 --lab lab.json < line.json                                 # one run

Needs aaspire-mas and planar-controller beside aaspire-tools, pyoxigraph (the extra ``simulation``), and bt-controller: its
program (``BT_CONTROLLER``) or its image (``BT_CONTROLLER_IMAGE``).
"""
