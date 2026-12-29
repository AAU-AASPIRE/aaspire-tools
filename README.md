<img src=".github/icon.png" alt="" width="96" align="right">

# aaspire-tools

The tools of [AASPIRE](https://github.com/AAU-AASPIRE/aaspire): the IEC 61499 library a module is built
from, and the Python packages that generate its program, describe it in an AAS, plan new skills for it,
reconfigure it online and run its skills. They are used together, so they live together: one install,
one test suite, one version.

| | Package | Pillar | What it does |
| --- | --- | --- | --- |
| <img src=".github/icons/modlib.png" alt="" width="40"> | `ModLib/` | Reconfiguration | The 4diac project of the module-independent IEC 61499 types (package `modlib`): the module's PackML state manager, unit mode and occupation, the skill core and run, flow blocks, parameters, IO routing, adapters. `stdtypes/` holds the standard types every generated project declares |
| <img src=".github/icons/modgen.png" alt="" width="40"> | `modgen` | Reconfiguration | Generates a module's 4diac project (equipment IO, skill primitives, module level skills, system) from its spec; what modules share is a component they use. From a spec in `cell/lines` it generates a program that controls the whole line, its flow and stations made from the process graph and the AASs (`modgen.lineaas`) |
| <img src=".github/icons/modreg.png" alt="" width="40"> | `modreg` | Integration | Builds, checks, derives and publishes the AASs of modules, products and processes; the registration and skill service that matches required against offered capabilities |
| <img src=".github/icons/modplan.png" alt="" width="40"> | `modplan` | Planning | Plans new skills for a module from its Capability Description: HTN planning with goal regression, parallel steps and a checker; PDDL and HDDL exported |
| <img src=".github/icons/modsync.png" alt="" width="40"> | `modsync` | Reconfiguration | Keeps a running IEC 61499 program in step with its AAS: reads it back over the management protocol, verifies, changes it online and records what was built |
| <img src=".github/icons/modlink.png" alt="" width="40"> | `modlink` | Integration | Runs a module's skills over its OPC UA server, as an orchestrator does, with the interface read from the module's AAS |
| <img src=".github/icons/modpy.png" alt="" width="40"> | `modpy` | Execution | Runs a module in Python instead of IEC 61499, with the same OPC UA interface and state machines, for devices FORTE does not reach: the KUKA robots over the C3 Bridge, their grippers over TCP, the inspection module's USB camera, each simulated until driven live. Serves the modules' service (health, position) as a Pi's does. Images go to an S3 store |
| | `modorder` | Execution | The order manager (plan D56): takes orders for product AASs, plans a product's Process AAS (the precedence graph) from its Bill of Process with pddl-planner, once for the modules the line has, shared by all orders of it (D95), releases it to the controller it names, bt-controller or the agents of aaspire-mas (D96, `--agents`, `--gateway`), and follows it to its end; the order is kept in its Order AAS; sampling per order. It releases no order the modules hold too little material for, or a wrong one (D84). Orders queue: between two of them it plans how an operator changes the line over, modules moved and refilled, from what the one before leaves (D85) |
| | `modlearn` | Execution | How long the line's actions take, learned from the execution trace per resource and capability and written into the resource AAS's LearnedVariables, where the scheduler reads it (plan D65) |
| | `modsim` | Execution | The web UI's simulated lines under the lab's own control (plan D80): bt-controller itself runs the batch in simulated time, on the lab's AASs with the line changed as the page says (and, for a product, the process of its newest order), against simulated modules and the planar controller's simulated table. Same step times, table and answers as aaspire-mas's simulation service, so agents and scheduler can be compared. Needs aaspire-mas and planar-controller beside this repository, `pyoxigraph` (`.[simulation]`) and bt-controller's program or image |

## Install and test

The tools expect the other repositories beside this one (`AAU-AASPIRE/`, cloned by
[aaspire's workspace script](https://github.com/AAU-AASPIRE/aaspire#working-on-all-of-them)): the
vocabulary in `ontologies` (or `$AASPIRE_ONTOLOGIES`), the line's module specs in `aseptic-line/cell`
(or `./cell`, or `$MODGEN_CELL`), FORTE in `forte-runtime`.

```powershell
python -m pip install -e ".[test]"       # editable: modgen reads ModLib from this folder
python -m pytest                         # modlink's tests also want the HMI (iec61499-opcua-hmi) beside this repository
```

## Use

Run from a line's repository (the module specs in `cell/modules`, e.g. the aseptic line):

```powershell
python -m modgen                                                        # every cell/modules/*.yaml -> cell/control/<project>
python -m modreg profile filling --target pi                            # the profiles of a module and its components -> profiles/
python -m modreg build profiles/FillingModule.json                   # the AAS a profile describes -> aas/
python -m modreg check profiles/FillingModule.json --ontology ../ontologies/ARSO
python -m modreg serve --ontology ../ontologies/ARSO --basyx http://localhost:8081 --discover   # the registration and skill service, :8090
python -m modplan plan aas/ --capability Filling --value FillVolume=2.0 --name PlannedFilling --write
python -m modplan export aas/ --capability Filling --value FillVolume=2.0 --as hddl --out planning/   # for ENHSP, Aries ([planners])
python -m modsync pull --host 192.168.0.203                             # which module is this, and how does it drift from its spec?
python -m modsync reconfigure http://localhost:8081 --shell FillingModule --dry-run   # bring the module to its AAS
python -m modpy serve cell/modules/python/loading.yaml cell/modules/python/unloading.yaml --port 4840   # simulated
python -m modpy serve cell/modules/python/*.yaml --port 4840 --live Robot --service-port 8000          # the robots live, the grippers simulated; --motion mqtt://<broker> tells of their joints while they move
python -m modpy serve cell/modules/python/inspection.yaml --live --target pi --service-port 8000       # the inspection module with its USB camera, its images to the target's store
python -m modreg package loading --with unloading rejecting --host 172.20.100.172 --out packages        # their AASX files: the AASs of the modules and all their parts (modreg/parts.yaml), with pictures and CAD
BT_CONTROLLER_IMAGE=bt-controller:main python -m modsim --basyx http://localhost:8081 --store http://localhost:7878     # the scheduler's simulated lines, :8099
python -m modorder serve --basyx http://localhost:8081 --controller http://localhost:8000 --store http://localhost:7878   # the order manager, :8096 (8095 is the agents' orders); --reconfigure: creates a skill an order lacks
```

```python
from modlink import Module                # occupy, set parameters, start, follow the states, release
```

The generated projects are built into a FORTE by [forte-runtime](https://github.com/AAU-AASPIRE/forte-runtime);
modsync talks to FORTE with [iec61499-mgmt-py](https://github.com/AAU-AASPIRE/iec61499-mgmt-py); the
AASs are built with the lab's model ([aas-model](https://github.com/AAU-AASPIRE/aas-model)) and checked
against ARSO ([ontologies](https://github.com/AAU-AASPIRE/ontologies)); the agents
([aaspire-mas](https://github.com/AAU-AASPIRE/aaspire-mas)) run their steps with modlink.

Until 25 November 2026 the packages were repositories of their own (modreg, modsync, modplan, modlink,
module-py, iec61499-skill-lib); their histories are this one's.

## Licence

MIT.
