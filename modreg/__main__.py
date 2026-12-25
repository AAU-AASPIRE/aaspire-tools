"""python -m modreg: profiles of the modules and the service that registers them.

    modreg profile filling --target pi                    # the profiles of the module and its components -> profiles/
    modreg profile filling --target pi --host 192.168.0.203   # ... with what runs on the module
    modreg build profiles/FillingModule.json           # the AAS a profile describes -> aas/
    modreg check profiles/FillingModule.json --ontology ontology/ARSO   # does the AAS follow the ontology?
    modreg serve --ontology ontology/ARSO --basyx http://<host>:8081       # the registration service
    modreg register filling --target pi --service http://<host>:8090       # send the module's AASX file to it
    modreg package filling --target pi --out .            # Filling.aasx: what the module is delivered with, its AAS and
                                                          # its components' with their pictures and CAD (modreg.aasx)
    modreg package loading --with unloading rejecting --out <folder>       # ... one file each, served by one server
    modreg register Filling.aasx --service http://<host>:8090              # a file written before
    modreg serve ... --discover                           # find the modules on the network and register each
    modreg generate --ontology ontology/ARSO              # templates of the ontology's own submodels, and all classes
    modreg graph filling --target pi --out filling.ttl    # the module's AASs as RDF, with what they describe (PPRL)
    modreg pictures --basyx http://<host>:8081 --say      # which AASs would get which picture and 3D models (without
                                                          # --say: sent); the CAD: aaspire-internal beside this repository

A profile is an AAS on the lab's shared model (aas-model) without what its type says anyway; the
service validates it, builds the AAS, checks it against the ontology and publishes it. A module
spec gives several: the module's own and one for every component of it that has skills.
A product with its plan is a profile of its own type and goes the same way:

    modreg build cell/examples/Vial2mL.json            # the AAS of a product

The planar table (planar-controller) is the source ``planar``: the table and its shuttles as the
controller at --host shows them (or as --layout, --holes and --shuttles say), registered again
whenever that changes with --every:

    modreg profile planar --host <controller>             # PlanarTable, PlanarShuttle<N>AAS, ...
    modreg register planar --host <controller> --service http://<host>:8090 --every 10
"""
import argparse
import json
from pathlib import Path
import sys
import time

from iec61499_mgmt.protocol import Client
from modgen import load
from modsync.__main__ import spec_path
from modsync.compare import Candidate
from modsync.sync import inspect, relative

try:
    from . import aasx, model, planar, profile as profiles, pymodules, templates
    from .conformance import check as check_conformance
    from .execution import check as check_execution
    from .ontology import Blueprint, check
    from .projection import project
    from .service import AasServer, Registry, send, serve
except ImportError as e:
    sys.exit(f"modreg needs the registration extra ({e}): python -m pip install -e \".[registration]\"")


def module_profiles(args) -> list[dict]:
    """The profiles of a module spec's target (the module's, then its components'); with --host, of
    what runs there."""
    path = spec_path(args.source)
    spec = load(path)
    target = args.target or next(iter(spec.targets))
    if pymodules.runs_in_python(path):          # served by modpy: nothing of FORTE's to read
        opcua = f"opc.tcp://{args.host}:{args.port or 4840}" if args.host else None
        return pymodules.describe_all(spec, target, opcua, relative(path))
    if not args.host:
        return profiles.describe_all(spec, target, spec_path=relative(path))
    port = args.port or spec.targets[target].port
    with Client(args.host, port) as client:
        status = inspect(client, args.host, port, [Candidate(path, spec, target)])
    if not status.identified:
        sys.exit(f"{args.host}:{port} does not run {spec.module}: {status.summary()}")
    return profiles.describe_all(spec, target, status.snapshot, status.drift, relative(path), f"opc.tcp://{args.host}:4840")


def planar_profiles(args) -> list[dict]:
    """The profiles of the planar table and its shuttles: as the controller at --host shows them, or
    as --layout, --holes and --shuttles say."""
    if args.host:
        table = planar.read(f"opc.tcp://{args.host}:{args.port or 4840}/")
    elif args.layout:
        columns, rows = (int(v) for v in args.layout.lower().split("x"))
        table = planar.Table(columns, rows, tuple(int(s) for s in args.shuttles.split(",") if s),
                             planar.holes(args.holes.replace(";", " ")))
    else:
        sys.exit("modreg: the planar table needs --host (its controller) or --layout")
    return planar.describe_all(table)


def given(args) -> list[dict]:
    """The profile in a JSON file, those of a module spec, or those of the planar table."""
    if args.source.endswith(".json"):
        return [json.loads(Path(args.source).read_text(encoding="utf-8"))]
    if args.source == "planar":
        return planar_profiles(args)
    return module_profiles(args)


def module_name(spec) -> str:
    """A module's name: its object's on its OPC UA server."""
    return spec.opcua_root.rstrip("/").rsplit("/", 1)[-1]


def packages(args) -> list[Path]:
    """The AASX files of a module and of those --with names, each called as its OPC UA server shows it (Filling.aasx)."""
    written, folder = [], Path(args.out)
    folder.mkdir(parents=True, exist_ok=True)
    for source in [args.source, *args.also]:
        name = module_name(load(spec_path(source)))
        out = folder / f"{name}{aasx.SUFFIX}"
        out.write_bytes(aasx.of(module_profiles(argparse.Namespace(**{**vars(args), "source": source})), name))
        written.append(out)
    return written


def write(folder: str, name: str, content: dict) -> Path:
    out = Path(folder) / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(content, indent=1), encoding="utf-8")
    return out


def report(env: dict, folder: str) -> bool:
    result = check(env, Blueprint(folder))
    print(result.summary())
    for line in result.lines():
        print(f"  {line}")
    return result.ok


def report_conformance(envs: list[dict]) -> bool:
    """Each AAS against the Type AAS it is derived from (D39); nothing is printed where there is nothing to say."""
    findings = [finding for env in envs for finding in check_conformance(env)]
    if findings:
        print("conformance to the types")
        for finding in findings:
            print(f"  {finding}")
    return not any(f.severity == "error" for f in findings)


def report_execution(envs: list[dict], partial: bool) -> bool:
    """The findings of the execution model's check over the AASs together (a module and its components), as the ontology's
    follow; nothing is printed where there are none."""
    merged = {key: [item for env in envs for item in env.get(key, [])] for key in ("assetAdministrationShells", "submodels")}
    findings = check_execution(merged, partial=partial)
    if findings:
        print("execution model")
        for finding in findings:
            print(f"  {finding}")
    return not any(f.severity == "error" for f in findings)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="modreg", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def source(p, what):
        p.add_argument("source", help=what + "; planar: the planar table")
        p.add_argument("--target", help="target of the module spec (default: its first)")
        p.add_argument("--host", help="read the module at this address: values, type hashes and sync state are the running ones "
                                      "(planar: the controller, its shuttles and layout)")
        p.add_argument("--port", type=int, help="FORTE management port (default: the target's; planar: the OPC UA port, 4840)")
        p.add_argument("--layout", help="planar without --host: columns x rows of flyways, e.g. 4x3")
        p.add_argument("--holes", default="", help="planar without --host: flyways that are not there, e.g. \"2,1 0,2\"")
        p.add_argument("--shuttles", default="1", help="planar without --host: the xbots offered, e.g. 1,2,3")

    p = sub.add_parser("profile", help="write a module's profile")
    source(p, "module spec (file or name)")
    p.add_argument("--out", default="profiles")
    p = sub.add_parser("build", help="write the AAS a profile describes")
    source(p, "profile (.json) or module spec")
    p.add_argument("--out", default="aas")
    p = sub.add_parser("check", help="check a profile's AAS against the ontology")
    source(p, "profile (.json) or module spec")
    p.add_argument("--ontology", required=True, help="folder with the ontology's Turtle files")
    p = sub.add_parser("serve", help="run the registration service")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--listen", type=int, default=8090, metavar="PORT")
    p.add_argument("--store", default="registry", help="folder the service keeps profiles and AAS in")
    p.add_argument("--ontology", help="folder with the ontology's Turtle files; without it nothing is checked")
    p.add_argument("--strict", action="store_true", help="also refuse what the ontology does not describe")
    p.add_argument("--basyx", help="AAS server to publish to, e.g. http://<host>:8081")
    p.add_argument("--discover", action="store_true",
                   help="find the OPC UA servers that announce themselves (mDNS, LDS-ME) and register the modules "
                        "they offer with the AASX file each serves")
    p.add_argument("--package-port", type=int, default=8088, help="where a module serves its AASX file (with --discover)")
    p = sub.add_parser("package", help="write a module's AASX file: the AASs it is delivered with, their pictures and CAD")
    source(p, "module spec (file or name)")
    p.add_argument("--with", dest="also", nargs="+", default=[], metavar="SPEC",
                   help="more module specs the same OPC UA server serves (modpy): one file each")
    p.add_argument("--out", default=".", help="the folder to write <Module>.aasx to")
    p = sub.add_parser("generate", help="write the templates of the ontology's own submodels into aas-model, and have it make their classes")
    p.add_argument("--ontology", required=True, help="folder with the ontology's Turtle files")
    p.add_argument("--aas-model", default=str(templates.AAS_MODEL), help="aas-model checkout (its generator makes the classes)")
    p = sub.add_parser("register", help="send an AASX file to the registration service")
    source(p, "AASX file (.aasx), profile (.json) or module spec")
    p.add_argument("--service", required=True, help="the registration service, e.g. http://<host>:8090")
    p.add_argument("--check", action="store_true", help="only validate and check, do not register")
    p.add_argument("--every", type=float, metavar="SECONDS",
                   help="keep reading the source and register again whenever it changed (the planar table's layout and shuttles)")
    p = sub.add_parser("graph", help="write the AASs of a module as RDF with the individuals and relations they describe")
    source(p, "profile (.json) or module spec")
    p.add_argument("--out", default="graph.ttl", help="Turtle file to write")
    p = sub.add_parser("pictures", help="give the AASs on a server their pictures (default thumbnails) and 3D models")
    p.add_argument("--basyx", required=True, help="the AAS server, e.g. http://<host>:8081")
    p.add_argument("--again", action="store_true", help="also those that have a thumbnail or models")
    p.add_argument("--say", action="store_true", help="only say what would be sent")
    args = parser.parse_args(argv)

    if args.command == "pictures":
        from .pictures import send_pictures
        done = send_pictures(AasServer(args.basyx), args.again, args.say)
        print("\n".join([*done, f"{len(done)} AASs {'to send' if args.say else 'sent'}"]))
        return 0
    if args.command == "generate":
        aas_model = Path(args.aas_model)
        written = templates.write_templates(args.ontology, aas_model / "templates" / "arso")
        for path in [*written, *templates.regenerate(aas_model)]:
            print(path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path)
        return 0
    if args.command == "serve":
        registry = Registry(args.store, Blueprint(args.ontology) if args.ontology else None,
                            AasServer(args.basyx) if args.basyx else None, args.strict)
        discovery = None
        if args.discover:
            from .discovery import Discovery
            discovery = Discovery(registry, args.package_port)
            discovery.start()
        server = serve(registry, args.bind, args.listen, discovery)
        print(f"registration service on {args.bind}:{args.listen}; store {args.store}; "
              f"ontology {args.ontology or 'none (no check)'}; AAS server {args.basyx or 'none'}"
              f"{'; discovering' if discovery else ''}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if discovery is not None:
                discovery.stop()
        return 0
    if args.command == "package":
        for out in packages(args):
            print(f"AASX: {out} ({out.stat().st_size / 1e6:.1f} MB)")
        return 0
    if args.command == "register" and args.source.endswith(aasx.SUFFIX):
        return register(args, Path(args.source).read_bytes())
    if args.command == "graph":
        graph = project([model.build(profile) for profile in given(args)])
        graph.serialize(args.out, format="turtle")
        print(f"{len(graph)} triples: {args.out}")
        return 0
    if args.command == "register" and args.every:
        registered = None
        while True:
            try:
                found = given(args)
            except (OSError, TimeoutError, planar.NotShown) as e:     # the controller is away, or not connected yet
                print(f"not read: {e or type(e).__name__}", flush=True)
            else:
                if found != registered:
                    try:
                        registered = found if not act(args, found) else None
                    except OSError as e:                              # the service is away: sent again next time
                        print(f"not registered: {e or type(e).__name__}", flush=True)
            time.sleep(args.every)
    try:
        found = given(args)
    except planar.NotShown as e:
        sys.exit(f"modreg: {e}")
    return act(args, found)


def register(args, data: bytes) -> int:
    """Send an AASX file to the registration service; 1 if it is refused."""
    status, answer = send(args.service, data, args.check)
    if status >= 400:
        print(f"refused at {answer.get('step')} (HTTP {status})")
        for line in answer.get("reasons", [])[:60]:
            print(f"  {line}")
        return 1
    for done in answer:
        what = "checked" if args.check else "unchanged" if done["unchanged"] else "registered"
        print(f"{what}: {done['id_short']} ({done['id']}), {len(done['submodels'])} submodels")
        for line in [done["summary"], *([] if done["unchanged"] else done["published"])]:
            if line:
                print(f"  {line}")
    return 0


def act(args, found: list[dict]) -> int:
    """Write, build or check each profile, or register them all in one AASX file; 1 if one failed."""
    try:
        if args.command == "register":
            return register(args, aasx.of(found))
        failed, built = False, []
        for profile in found:
            if args.command == "profile":
                print(f"profile: {write(args.out, profile['id_short'], profile)}")
            elif args.command == "build":
                print(f"AAS: {write(args.out, profile['id_short'], model.build(profile))}")
            else:
                print(profile["id_short"])
                built.append(model.build(profile))
                failed |= not report(built[-1], args.ontology)
        if args.command == "check":
            failed |= not report_conformance(built)
            failed |= not report_execution(built, partial=args.source.endswith(".json"))
    except model.ProfileError as e:
        print(f"not a valid profile: {e}", file=sys.stderr)
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
