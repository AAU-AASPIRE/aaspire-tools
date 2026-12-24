"""The registration service: a resource sends its AAS, the service checks it and makes it known.

What it sends is an AASX file (``modreg.aasx``): its AASs, a module's and its components', with their pictures and their
CAD. A registration stops at the first step that fails, and a file with an AAS that is refused is refused whole:

1. **Read** the file: it has to hold AASs that are valid by the metamodel. Or read a profile, the short JSON form of one AAS on
   the lab's shared model (pydantic), which carries no files.
2. **Build** the AAS from a profile (shell and submodels); an AASX file holds it built.
3. **Check** the AAS against the ontology, if one is given: every restriction the ontology states
   has to hold. What the ontology does not describe is reported, and refuses the registration only
   in strict mode.
4. **Publish**: keep the AAS (and its profile) in the service's folder and, if an AAS server is
   given, create or replace the shell and its submodels there, with their files.

What is registered again unchanged is answered from what is kept, without publishing.

HTTP (JSON, but for the AASX file):

    POST   /packages            register the AASs of an AASX file; ?check=1 runs steps 1 to 3 only
    POST   /profiles            register a profile; ?check=1 the same
    GET    /profiles            the registered resources
    GET    /profiles/<idShort>  one registration; /profile the profile, /aas the AAS
    DELETE /profiles/<idShort>  forget a resource (and remove its AAS from the server)
    POST   /capabilities/<shell>  derive a module's offered capabilities anew from its skills, on the
                                  AAS server, and put them back (the skill editor, after saving)
    POST   /check/<shell>       the checker's findings on the module's skills (modplan); the body may
                                hold {"skill": <a skill element as the editor has it>}, checked in its
                                place, and a requirement {"capability": "BottomUpFilling", "values":
                                {...}}: each skill run in time with the product's geometry and checked
                                against what the capability keeps (its bounds the values give)
    POST   /plan/<shell>        plan a skill: {"capability": "Filling", "values": {"FillVolume": 2.0},
                                "results": ["FillWeight"], "name": "FillTwo", "write": true}; the steps
                                and the flow, and with write the skill described on the AAS server and
                                the module's offered capabilities derived anew. The capability may be
                                one the module does not offer, narrower than one it does
                                (BottomUpFilling): planned as the vocabulary defines it, and every plan
                                checked in time against the requirement first. A value may be text: a
                                number written as text is a number, other text the planner ignores
                                where it uses none
    POST   /match               which resources offer what a step requires (modreg.match): {"requirements":
                                [{"name", "reference"}], "parameters": [the recipe's], "aasIds": [...]};
                                a reference is a model reference to a product's required capability on
                                the AAS server, or an external one naming its meaning. Per resource
                                (default: every AAS offering a capability) match, mismatch or unknown
                                with the reasons (matches), the AASs a skill can be planned on
                                (candidates), and the capability and values a plan or a check is asked
                                with (requirement)
    GET    /vocabulary/<name>   a capability class of the lab's vocabulary: its label, whether a product
                                can require it, the classes it narrows, itself first (lineage), and the
                                results it can give (FillWeight)
    POST   /process/<product>   the product's process AAS on its line, from the bindings the planner
                                saved in its recipe, written to the AAS server with the plan check's
                                result as its Validation; the body may hold {"line": ..., "status": ...}
    GET    /discovered          the OPC UA servers found on the network and what was registered from
                                them (modreg serve --discover; modreg.discovery)
    GET    /build/<idShort>     the record of what was built on a module (a Control Configuration
    PUT    /build/<idShort>     submodel, kept here and not in the AAS: ARSO 0.10); modsync writes it
    GET    /health
"""
from __future__ import annotations

import base64
import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

from aas_model.attachments import packaged
from modsync import desired

from . import aasx, match as matching, model
from .cad import content_type, submodel_id
from .offer import at as offer_at, capabilities, children as offer_children
from .conformance import check as check_conformance
from .execution import check as check_execution
from .ontology import Blueprint, check
from .profile import OFFERED_SET


UPLOAD_S = 120.0                 # a CAD file takes longer than an AAS


class TooLarge(RuntimeError):
    """The AAS server takes no file of this size: BaSyx 1 MB, unless it is told otherwise (SPRING_SERVLET_MULTIPART_MAX_FILE_SIZE
    and _MAX_REQUEST_SIZE, as deploy's stack does)."""


class Refused(Exception):
    """A registration that did not go through, with the HTTP status that says why."""

    def __init__(self, status: int, step: str, reasons: list[str]):
        super().__init__(f"{step}: {reasons[0] if reasons else ''}")
        self.status, self.step, self.reasons = status, step, reasons


@dataclass
class Registration:
    id_short: str
    id: str
    aas_type: str
    digest: str                     # SHA-256 of what was sent of it: its profile, or its AAS and files
    registered_at: str
    submodels: list[str]
    published: list[str] = field(default_factory=list)       # what was done on the AAS server
    unknown: list[str] = field(default_factory=list)         # elements the ontology does not describe
    summary: str = ""                                         # of the ontology check
    warnings: list[str] = field(default_factory=list)        # of the execution model's check: what is not an error
    unchanged: bool = False                                   # the same profile was registered already

    def body(self) -> dict:
        return asdict(self)


def digest(profile: dict) -> str:
    """SHA-256 of what a profile says."""
    return hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def b64(identifier: str) -> str:
    """Identifier as the AAS HTTP API expects it in a path (base64url, no padding)."""
    return base64.urlsafe_b64encode(identifier.encode()).decode().rstrip("=")


def mapped_last(items: list[dict]) -> list[dict]:
    """AASs, or their profiles, in the order to publish them: those with a mapping configuration after the others, and of
    those the module's last (its AIMC refers to its components' Operations; a component's, which keeps its observed state, reads the
    module's interface). The DMP resolves a mapping when it reads the AIMC and does not come back to one whose references were
    missing."""
    def holds(item: dict) -> bool:
        return (any(sm.get("idShort") == "AssetInterfacesMappingConfiguration" for sm in item.get("submodels", []))
                or bool(item.get("asset_interfaces_mapping_configuration")))

    def module(item: dict) -> bool:                                  # only a module has an interface of its own
        return (any(sm.get("idShort") == "AssetInterfacesDescription" for sm in item.get("submodels", []))
                or bool(item.get("asset_interfaces_description")))
    return sorted(items, key=lambda item: (holds(item), module(item)))


def given(values) -> dict:
    """The values a plan is asked with, as the planner takes them: a number written as text is a
    number, a value not given (null, NaN, empty) is left out, other text stays text (the planner
    ignores what it does not use)."""
    found = {}
    for name, value in (values.items() if isinstance(values, dict) else ()):
        if isinstance(value, str):
            value = matching.typed(value)
        if value is None or (isinstance(value, float) and math.isnan(value)):
            continue
        found[name] = value
    return found


def files(elements: list[dict], prefix: str = "", listed: bool = False):
    """Every File element among ``elements`` and those they hold, with its idShortPath (``Markings[0].MarkingFile``);
    ``listed``: the elements are the items of a SubmodelElementList, addressed by index."""
    for index, element in enumerate(elements):
        path = f"{prefix}[{index}]" if listed else f"{prefix}.{element.get('idShort', '')}" if prefix else element.get("idShort", "")
        kind = element.get("modelType")
        if kind == "File":
            yield path, element
        children = (element.get("value") if kind in ("SubmodelElementCollection", "SubmodelElementList") else
                    element.get("statements") if kind == "Entity" else
                    element.get("annotations") if kind == "AnnotatedRelationshipElement" else None)
        if isinstance(children, list):
            yield from files(children, path, kind == "SubmodelElementList")


def values(submodel: dict) -> list[tuple[str, object]]:
    """What a submodel says: the value of every Property and text, by its idShortPath; not where its files are."""
    def walk(elements, prefix="", listed=False):
        for index, element in enumerate(elements):
            path = f"{prefix}[{index}]" if listed else f"{prefix}.{element.get('idShort', '')}"
            kind, value = element.get("modelType"), element.get("value")
            if kind in ("SubmodelElementCollection", "SubmodelElementList"):
                yield from walk(value or [], path, kind == "SubmodelElementList")
            elif kind == "MultiLanguageProperty":
                yield path, sorted((text["language"], text["text"]) for text in value or [])
            else:
                yield path, None if kind == "File" else value
    return sorted(walk(submodel.get("submodelElements") or []), key=lambda found: found[0])


class AasServer:
    """An AAS repository with the HTTP API of the AAS specification part 2 (BaSyx AAS environment)."""

    def __init__(self, url: str, timeout: float = 10):
        self.url, self.timeout = url.rstrip("/"), timeout

    def call(self, method: str, path: str, body: dict | bytes | None = None,
             content_type: str = "application/json", timeout: float | None = None) -> int:
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        request = urllib.request.Request(f"{self.url}/{path}", data, method=method,
                                         headers={"Content-Type": content_type})
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                return response.status
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 404
            if e.code == 413:
                raise TooLarge(f"{method} {self.url}/{path}: HTTP 413, {len(data or b'') / 1e6:.1f} MB") from e
            raise RuntimeError(f"{method} {self.url}/{path}: HTTP {e.code} {e.read()[:300]!r}") from e
        except OSError as e:
            raise RuntimeError(f"{method} {self.url}/{path}: {e}") from e

    def get(self, path: str, query: dict | None = None):
        """What the server holds at ``path`` (JSON); None if it holds nothing there."""
        url = f"{self.url}/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}),
                                        timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise RuntimeError(f"GET {url}: HTTP {e.code} {e.read()[:300]!r}") from e
        except (OSError, ValueError) as e:
            raise RuntimeError(f"GET {url}: {e}") from e

    def listing(self, kind: str, query: dict | None = None) -> list[dict]:
        """Every item of a kind (shells, submodels) the server holds, page by page."""
        found, cursor = [], None
        while True:
            page = self.get(kind, {"limit": 200, **(query or {}), **({"cursor": cursor} if cursor else {})}) or {}
            found += page.get("result") or []
            cursor = (page.get("paging_metadata") or {}).get("cursor")
            if not cursor:
                return found

    def put(self, kind: str, item: dict) -> str:
        """Replace the item, or create it if the server does not have it. A shell keeps the thumbnail and the 3D
        models (``modreg.cad``) the server has for it: replaced without them, by a computer that has no CAD at
        hand, the server would drop them."""
        if kind == "shells":
            models = submodel_id(item["id"])
            names = lambda shell: {ref["keys"][-1]["value"] for ref in shell.get("submodels") or []}  # noqa: E731
            if not (item.get("assetInformation") or {}).get("defaultThumbnail") or models not in names(item):
                held = self.get(f"{kind}/{b64(item['id'])}") or {}
                thumbnail = (held.get("assetInformation") or {}).get("defaultThumbnail")
                if thumbnail and not (item.get("assetInformation") or {}).get("defaultThumbnail"):
                    item = {**item, "assetInformation": {**(item.get("assetInformation") or {}), "defaultThumbnail": thumbnail}}
                if models in names(held) - names(item):
                    item = {**item, "submodels": [*(item.get("submodels") or []),
                                                  *(ref for ref in held["submodels"] if ref["keys"][-1]["value"] == models)]}
        if self.call("PUT", f"{kind}/{b64(item['id'])}", item) != 404:
            return f"PUT {kind} {item['id']}"
        self.call("POST", kind, item)
        return f"POST {kind} {item['id']}"

    def upload(self, path: str, name: str, content_type: str, content: bytes) -> int:
        """Put a file (a form with its name and its content), which the server keeps in its file store."""
        mark = uuid.uuid4().hex
        body = b"".join([
            f'--{mark}\r\nContent-Disposition: form-data; name="fileName"\r\n\r\n{name}\r\n'.encode(),
            f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {content_type or 'application/octet-stream'}\r\n\r\n".encode(),
            content, f"\r\n--{mark}--\r\n".encode()])
        return self.call("PUT", f"{path}?{urllib.parse.urlencode({'fileName': name})}", body,
                         f"multipart/form-data; boundary={mark}", max(self.timeout, UPLOAD_S))

    def attach(self, submodel: dict, path: str, name: str, content_type: str, content: bytes) -> str:
        """Upload ``content`` as the attachment of the File element at ``path`` (its idShortPath) in
        ``submodel``; the server sets the element's value to where it keeps it."""
        at = f"submodels/{b64(submodel['id'])}/submodel-elements/{urllib.parse.quote(path, safe='.')}/attachment"
        if self.upload(at, name, content_type, content) == 404:
            raise RuntimeError(f"{self.url} has no element {path} in {submodel['id']}")
        return f"ATTACH {submodel['id']} {path}"

    def attachments(self, submodel: dict, given: dict[str, bytes] | None = None) -> list[str]:
        """Upload the content of every File in ``submodel`` whose value names a file of ``given`` (by its path in a
        package) or one aas-model ships (the AP2030 logo of a nameplate's CompanyLogo): published as JSON, a File
        is only a name, and the server has nothing to serve for it."""
        done = []
        for path, element in files(submodel.get("submodelElements") or []):
            value = element.get("value")
            content = (given or {}).get(value)
            if (content := packaged(value) if content is None else content) is not None:
                name = value.rsplit("/", 1)[-1]
                try:
                    done.append(self.attach(submodel, path, name, element.get("contentType", ""), content))
                except TooLarge as e:                   # the AAS is worth having without it; said, and sent the next time
                    done.append(f"TOO LARGE {submodel['id']} {path}: {name}")
                    print(f"the AAS server takes no file as large as {name}: {e}", file=sys.stderr, flush=True)
        return done

    def holds(self, submodel: dict, given: dict[str, bytes]) -> bool:
        """Whether the server has this submodel already with its files from ``given``, so that they need not be sent again:
        the same values (a model's FileVersionId is made from its content), and every file stored."""
        named = {path: element["value"] for path, element in files(submodel.get("submodelElements") or []) if element.get("value") in given}
        if not named:
            return False
        held = self.get(f"submodels/{b64(submodel['id'])}")
        if held is None or values(held) != values(submodel):
            return False
        stored = {path: element.get("value") for path, element in files(held.get("submodelElements") or [])}
        return all(stored.get(path) not in (None, "", value) for path, value in named.items())

    def thumbnail(self, shell_id: str, name: str, content: bytes) -> str | None:
        """Store a picture as the shell's default thumbnail, a file the server keeps with it; None if it has that one, or a
        picture where this is only a drawing (sent by a computer that has not the CAD)."""
        path = f"shells/{b64(shell_id)}/asset-information/thumbnail"
        try:
            with urllib.request.urlopen(f"{self.url}/{path}", timeout=self.timeout) as response:
                stored = response.read()
            if stored == content or (stored and name.endswith(".svg") and b"<svg" not in stored[:1000]):
                return None
        except (OSError, ValueError):                   # it has none, or one it cannot read
            pass
        if self.upload(path, name, content_type(name), content) == 404:
            raise RuntimeError(f"{self.url} has no shell {shell_id}")
        return f"THUMBNAIL {shell_id}"

    def publish(self, env: dict, given: dict[str, bytes] | None = None) -> list[str]:
        """Put the AASs of ``env`` on the server; ``given``: the files their File elements and thumbnails name, by their
        path in a package (``modreg.cad.dress``, ``modreg.aasx.read``)."""
        # Submodels first, with the files their File elements name: a shell that is visible has its submodels.
        # The mapping configuration last: the DMP resolves its references when it reads it (see ``mapped_last``).
        given, done = given or {}, []
        for submodel in sorted(env.get("submodels", []), key=lambda sm: sm.get("idShort") == "AssetInterfacesMappingConfiguration"):
            if not self.holds(submodel, given):
                done += [self.put("submodels", submodel), *self.attachments(submodel, given)]
        for shell in env.get("assetAdministrationShells", []):
            info = shell.get("assetInformation") or {}
            path = (info.get("defaultThumbnail") or {}).get("path")
            if path in given:                               # stored by the server, which then says where
                shell = {**shell, "assetInformation": {k: v for k, v in info.items() if k != "defaultThumbnail"}}
            done.append(self.put("shells", shell))
            if path in given and (sent := self.thumbnail(shell["id"], path.rsplit("/", 1)[-1], given[path])):
                done.append(sent)
        return done

    def remove(self, env: dict) -> list[str]:
        done = []
        for kind, items in (("shells", env.get("assetAdministrationShells", [])), ("submodels", env.get("submodels", []))):
            for item in items:
                if self.call("DELETE", f"{kind}/{b64(item['id'])}") != 404:
                    done.append(f"DELETE {kind} {item['id']}")
        return done


class Registry:
    """What the service knows: one folder with, per resource, its profile, its AAS and the record
    of its registration. The folder is the state, so a restarted service knows the same."""

    def __init__(self, folder: Path | str, blueprint: Blueprint | None = None, server: AasServer | None = None,
                 strict: bool = False):
        self.folder, self.blueprint, self.server, self.strict = Path(folder), blueprint, server, strict
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def file(self, id_short: str, kind: str) -> Path:
        if not id_short.replace("_", "").isalnum():
            raise Refused(400, "read", [f"not an idShort: {id_short!r}"])
        return self.folder / f"{id_short}.{kind}.json"

    def read(self, id_short: str, kind: str) -> dict | None:
        path = self.file(id_short, kind)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def examine(self, profile: dict) -> tuple[dict, Registration]:
        """Steps 1 to 3: the AAS of a profile and its registration, or Refused."""
        if not isinstance(profile, dict):
            raise Refused(400, "read", ["a profile is a JSON object"])
        try:
            asset = model.asset(profile)
        except model.ProfileError as e:
            raise Refused(400, "read", str(e).splitlines()) from e
        try:
            env = model.environment(asset, profile.get("global_asset_id"))
        except Exception as e:                              # noqa: BLE001 (whatever the conversion trips over)
            raise Refused(400, "build", [f"{type(e).__name__}: {e}"]) from e
        return env, self.checked(env, profile.get("aas_type", "ResourceTypeAAS"), digest(profile))

    def checked(self, env: dict, aas_type: str, sent: str) -> Registration:
        """Step 3: the registration of an AAS that holds, or Refused. ``sent``: the digest of what was sent."""
        shell = env["assetAdministrationShells"][0]
        registration = Registration(shell["idShort"], shell["id"], aas_type, sent,
                                    datetime.now(timezone.utc).isoformat(timespec="seconds"), [sm["idShort"] for sm in env["submodels"]])
        if self.blueprint is not None:
            report = check(env, self.blueprint)
            registration.summary = report.summary()
            registration.unknown = [str(f) for f in report.unknown]
            broken = [str(f) for f in report.errors] + (registration.unknown if self.strict else [])
            # Conformance to its type first (D39), then the execution model's validator.
            execution = [*check_conformance(env), *check_execution(env, partial=True)]
            registration.warnings = [str(f) for f in execution if f.severity != "error"]
            broken += [str(f) for f in execution if f.severity == "error"]
            if broken:
                raise Refused(422, "check", broken)
        return registration

    def examine_package(self, data: bytes) -> tuple[aasx.Package, list[tuple[dict, Registration]]]:
        """Steps 1 and 3 for every AAS in an AASX file, in the order to publish them, or Refused."""
        try:
            package = aasx.read(data)
        except aasx.NotAPackage as e:
            raise Refused(400, "read", [str(e)]) from e
        examined = []
        for env in mapped_last(package.shells()):
            kind = (env["assetAdministrationShells"][0].get("assetInformation") or {}).get("assetType") or ""
            examined.append((env, self.checked(env, next((t for t in kind.split("/") if t in model.TYPES), kind),
                                               aasx.digest(env, package.files))))
        return package, examined

    def register_package(self, data: bytes) -> list[Registration]:
        """Register every AAS of an AASX file, with its files; nothing of it if one is refused by the check."""
        package, examined = self.examine_package(data)
        return [self.keep(env, registration, files=package.files) for env, registration in examined]

    def register(self, profile: dict) -> Registration:
        env, registration = self.examine(profile)
        return self.keep(env, registration, profile)

    def keep(self, env: dict, registration: Registration, profile: dict | None = None, files: dict[str, bytes] | None = None) -> Registration:
        """Step 4: publish the AAS and keep it, unless it was registered just so already."""
        with self.lock:
            kept = self.read(registration.id_short, "registration")
            if kept and kept["digest"] == registration.digest:
                return Registration(**{**kept, "unchanged": True})
            if self.server is not None:
                try:
                    registration.published = self.server.publish(env, files)
                except RuntimeError as e:
                    raise Refused(502, "publish", [str(e)]) from e
            for kind, content in (("profile", profile), ("aas", env), ("registration", registration.body())):
                if content is not None:
                    self.file(registration.id_short, kind).write_text(json.dumps(content, indent=1), encoding="utf-8")
                else:                                       # an AASX file has none: not the one of an earlier registration
                    self.file(registration.id_short, kind).unlink(missing_ok=True)
        return registration

    def derive(self, shell: str) -> dict:
        """The offered capabilities of a module on the AAS server derived anew from its skills and
        those of its components (``modreg.offer.capabilities``), and put back: after the skill
        editor saved the Skills submodel, or a skill was built."""
        if self.server is None:
            raise Refused(400, "derive", ["the service has no AAS server (--basyx) to read the module from"])
        try:
            module, components = desired.load(self.server.url, shell)
        except desired.NotDescribed as e:
            raise Refused(404, "derive", [str(e)]) from e
        derived = capabilities(module, components)
        stored = desired.store(self.server.url, derived, module)
        found = []
        for box in offer_children(offer_at(desired.submodel(derived, "CapabilityDescription"), OFFERED_SET)):
            capability = offer_at(box, "Capability")
            relation = next(iter(offer_children(offer_at(box, "CapabilityRelations"))), {})
            found.append({"idShort": box["idShort"],
                          "capability": capability["supplementalSemanticIds"][0]["keys"][0]["value"],
                          "skill": (relation.get("second") or {}).get("keys", [{}])[-1].get("value"),
                          **{q["type"]: q["value"] for q in capability.get("qualifiers", [])
                             if q["type"] in ("Derived", "Availability")}})
        return {"shell": derived["assetAdministrationShells"][0]["idShort"], "stored": stored, "capabilities": found}

    def match(self, request: dict) -> dict:
        """How the resources on the AAS server answer a step's required capabilities (``modreg.match``):
        per resource match, mismatch or unknown with the reasons, the capabilities it answers with and
        whether a reconfiguration builds their skills first; with one requirement the AASs a skill can
        be planned on, and the capability and values a plan or a check is asked with. ``request``:
        {"requirements": [{"name", "reference"}], "parameters": [the recipe's, as the web UI holds
        them], "aasIds": [the resources; default every AAS that offers a capability]}."""
        if self.server is None:
            raise Refused(400, "match", ["the service has no AAS server (--basyx) to read the resources from"])
        wanted, ids = request.get("requirements"), request.get("aasIds")
        if not isinstance(wanted, list) or not all(isinstance(r, dict) for r in wanted) or not isinstance(ids, (list, type(None))):
            raise Refused(400, "match", ["requirements: a list of {name, reference}; aasIds: a list of AAS ids"])
        try:
            shells = self.server.listing("shells")
            held = {s["id"]: s for s in self.server.listing("submodels", {"semanticId": b64(matching.DESCRIPTION)})}
            # A requirement in a submodel not marked a Capability Description is read by its id.
            for keys in [(r.get("reference") or {}).get("keys") or [] for r in wanted]:
                if keys and keys[0].get("type") == "Submodel" and keys[0].get("value") not in held:
                    found = self.server.get(f"submodels/{b64(str(keys[0]['value']))}")
                    if found is not None:
                        held[found["id"]] = found
        except RuntimeError as e:
            raise Refused(502, "match", [f"the AAS server was not read: {e}"]) from e
        envs = [{"assetAdministrationShells": [shell],
                 "submodels": [held[ref["keys"][0]["value"]] for ref in shell.get("submodels") or [] if ref["keys"][0]["value"] in held]}
                for shell in shells]
        owned = {s["id"] for env in envs for s in env["submodels"]}
        envs += [{"assetAdministrationShells": [{}], "submodels": [s]} for k, s in held.items() if k not in owned]
        requirements = [matching.required(r.get("reference"), envs, str(r.get("name") or "")) for r in wanted]
        parameters = [matching.Parameter.from_json(p) for p in request.get("parameters") or [] if isinstance(p, dict)]
        by_id = {env["assetAdministrationShells"][0].get("id"): env for env in envs}
        resources = [by_id[i] for i in dict.fromkeys(ids) if i in by_id] if ids is not None else envs
        matches = matching.match(requirements, resources, parameters)
        one = requirements[0] if len(requirements) == 1 and requirements[0].meanings else None
        return {"matches": [m.json() for m in matches],
                "candidates": matching.candidates(one, matches, resources) if one else [],
                "requirement": {"capability": matching.local(one.meanings[0]), "values": matching.values(one, parameters)}
                if one else None}

    def module(self, shell: str, step: str) -> tuple[dict, list[dict]]:
        """A module's AAS and its components' from the AAS server."""
        if self.server is None:
            raise Refused(400, step, ["the service has no AAS server (--basyx) to read the module from"])
        try:
            return desired.load(self.server.url, shell)
        except desired.NotDescribed as e:
            raise Refused(404, step, [str(e)]) from e

    def check_skills(self, shell: str, edited: dict | None = None, requirement: dict | None = None) -> dict:
        """What does not hold in the module level skills of a module on the AAS server, run through
        the states (``modplan.check``): per skill, each finding with the skills that would fix it.
        ``edited`` is a skill as the editor holds it, not saved yet: it is checked in place of the
        skill of its name. ``requirement`` ({"capability", "values"}): each skill is run from the
        state that requirement starts from (the product's geometry) and checked against what the
        capability keeps."""
        from modplan.check import check                    # the planning extra
        from modplan.compose import requiring
        from modplan.plan import NoPlan, start_state
        from modplan.read import read
        if edited is not None and not (isinstance(edited, dict) and edited.get("idShort")):
            raise Refused(400, "check", ["the skill to check is an element of the Skills submodel, with its idShort"])
        module, components = self.module(shell, "check")
        if edited is not None:
            module = copy.deepcopy(module)
            skills = desired.submodel(module, "Skills")
            elements = skills.setdefault("submodelElements", [])
            elements[:] = [e for e in elements if e.get("idShort") != edited.get("idShort")] + [edited]
        try:
            domain, composites = read(module, components), desired.described(module, components).composites
            against = {}
            if requirement and requirement.get("capability"):
                capability, values = requirement["capability"], requirement.get("values") or {}
                domain = requiring(domain, capability)
                against = {"start": start_state(domain, capability, values), "task": domain.capabilities[capability],
                           "values": values}
        except NoPlan as e:
            raise Refused(422, "check", [str(e)]) from e
        except (desired.NotDescribed, ValueError, KeyError) as e:
            raise Refused(422, "check", [str(e)]) from e
        names = [edited["idShort"]] if edited is not None else list(composites)
        return {"shell": shell, "skills": {name: [asdict(f) for f in check(domain, composites[name], **against)] for name in names}}

    def plan(self, shell: str, request: dict) -> dict:
        """A new module level skill planned for a capability of a module on the AAS server
        (``modplan``): its steps and its flow; with ``write`` the skill described on the server, as
        the skill editor saves one (``modsync reconfigure`` builds it), and the module's offered
        capabilities derived anew (``derived``, as ``derive`` answers)."""
        from modplan.compose import compose, planned        # the planning extra
        from modplan.lift import flow, parts
        from modplan.plan import NoPlan
        from modplan.read import read
        capability, values = request.get("capability"), given(request.get("values"))
        results = tuple(request.get("results") or ())
        if not capability:
            raise Refused(400, "plan", ["name the capability to plan"])
        module, components = self.module(shell, "plan")
        try:
            domain, steps = planned(read(module, components), capability, values, results)
            found = {"shell": shell, "capability": capability, "flow": flow(domain, steps),
                     "steps": [{"skill": domain.capabilities[p.capability].skill, "capability": p.capability,
                                "component": domain.capabilities[p.capability].component, "args": p.args,
                                **({"along": s.capability} if p is not s else {})}
                               for s in steps for p in parts(s)]}
            if request.get("write"):
                composed = compose(module, components, capability, values, results, request.get("name"))
                found.update(name=composed.name, stored=desired.store(self.server.url, composed.module, module))
        except NoPlan as e:
            raise Refused(422, "plan", [str(e)]) from e
        except (desired.NotDescribed, ValueError) as e:
            raise Refused(422, "plan", [str(e)]) from e
        if request.get("write"):
            # Whoever planned it (the skill editor, Match and plan) is told what the module offers now.
            try:
                found["derived"] = self.derive(shell)
            except Refused as e:
                found["derived"] = {"error": str(e), "reasons": e.reasons}
        return found

    @staticmethod
    def vocabulary(name: str) -> dict:
        """A capability class of the lab's vocabulary: its label, whether a product can require it,
        the classes it narrows, itself first (BottomUpFilling, Filling), and the results it can give."""
        from modplan.vocabulary import LAB, Vocabulary
        from rdflib import OWL, RDF
        voc = Vocabulary()
        if (LAB[name], RDF.type, OWL.Class) not in voc.graph:
            raise Refused(404, "vocabulary", [f"the vocabulary has no class {name}"])
        return {"name": name, "label": voc.label(name), "process": voc.process(name), "lineage": voc.lineage(name),
                "results": voc.results(name)}

    def process(self, shell: str, request: dict) -> dict:
        """The process AAS of a product on its line (``modreg.process``), from the bindings the planner
        saved in the product's recipe, written to the AAS server; its Validation is the plan check's.
        The line is the one that holds every module the recipe is bound to, or ``request["line"]``."""
        from modsync.sources import environments
        from .process import SYSTEM, NotBound, line_for, process_of
        if self.server is None:
            raise Refused(400, "process", ["the service has no AAS server (--basyx) to read the product from"])
        try:
            envs = environments(self.server.url)
        except (OSError, ValueError) as e:
            raise Refused(502, "process", [f"the AAS server was not read: {e}"]) from e
        named = lambda env, name: name in (env["assetAdministrationShells"][0]["id"], env["assetAdministrationShells"][0]["idShort"])  # noqa: E731
        product = next((env for env in envs if named(env, shell)), None)
        if product is None:
            raise Refused(404, "process", [f"the AAS server holds no {shell}"])
        resources = {env["assetAdministrationShells"][0]["idShort"]: env for env in envs if env is not product}
        lines = [env for env in envs if env["assetAdministrationShells"][0]["assetInformation"].get("assetType") == SYSTEM]
        if request.get("line"):
            lines = [env for env in lines if named(env, request["line"])]
        try:
            env = process_of(product, line_for(product, lines, resources), resources, request.get("status") or "Draft")
        except NotBound as e:
            raise Refused(422, "process", [str(e)]) from e
        try:
            published = self.server.publish(env)
        except RuntimeError as e:
            raise Refused(502, "publish", [str(e)]) from e
        held = env["assetAdministrationShells"][0]
        validation = next(sm for sm in env["submodels"] if sm["idShort"] == "Validation")
        result = next(e["value"] for e in validation["submodelElements"] if e["idShort"] == "Result")
        findings = [f["value"] for e in validation["submodelElements"] if e["idShort"] == "Findings" for f in e.get("value") or []]
        return {"product": shell, "process": held["id"], "idShort": held["idShort"], "result": result, "findings": findings,
                "published": published}

    def keep_build(self, id_short: str, record: dict) -> None:
        """Keep the record of what was built on a module (``modsync``'s record)."""
        if not isinstance(record, dict) or record.get("modelType") != "Submodel":
            raise Refused(400, "read", ["a record of what was built is a Control Configuration submodel"])
        with self.lock:
            self.file(id_short, "build").write_text(json.dumps(record, indent=1), encoding="utf-8")

    def registrations(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.folder.glob("*.registration.json"))]

    def remove(self, id_short: str) -> list[str]:
        with self.lock:
            env = self.read(id_short, "aas")
            if env is None:
                raise Refused(404, "read", [f"{id_short} is not registered"])
            try:
                done = self.server.remove(env) if self.server is not None else []
            except RuntimeError as e:
                raise Refused(502, "publish", [str(e)]) from e
            for kind in ("profile", "aas", "registration", "build"):
                self.file(id_short, kind).unlink(missing_ok=True)
        return done


class Handler(BaseHTTPRequestHandler):
    registry: Registry
    server_version = "modreg"

    def answer(self, status: int, body):
        data = json.dumps(body, indent=1).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        # The web UI (another origin) calls it from the browser: the lab network, no credentials.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length))
        except ValueError as e:
            raise Refused(400, "read", [f"not JSON: {e}"]) from e

    def route(self, method: str):
        url = urllib.parse.urlsplit(self.path)
        parts = [p for p in url.path.split("/") if p]
        query = urllib.parse.parse_qs(url.query)
        try:
            if method == "GET" and parts == ["health"]:
                r = self.registry
                return self.answer(200, {"status": "ok", "types": list(model.TYPES), "strict": r.strict,
                                         "ontology": str(r.blueprint.folder) if r.blueprint else None,
                                         "aas_server": r.server.url if r.server else None})
            if method == "GET" and parts == ["discovered"]:
                found = getattr(self, "discovery", None)
                return self.answer(200, found.listing()) if found else self.answer(404, {"error": "not discovering (serve --discover)"})
            if method == "POST" and parts[:1] == ["capabilities"] and len(parts) == 2:
                return self.answer(200, self.registry.derive(urllib.parse.unquote(parts[1])))
            if method == "POST" and parts[:1] == ["check"] and len(parts) == 2:
                given = self.body() if int(self.headers.get("Content-Length") or 0) else {}
                requirement = {k: given[k] for k in ("capability", "values") if k in given} or None
                return self.answer(200, self.registry.check_skills(urllib.parse.unquote(parts[1]), given.get("skill"), requirement))
            if method == "GET" and parts[:1] == ["vocabulary"] and len(parts) == 2:
                return self.answer(200, self.registry.vocabulary(urllib.parse.unquote(parts[1])))
            if method == "POST" and parts == ["match"]:
                return self.answer(200, self.registry.match(self.body()))
            if method == "POST" and parts[:1] == ["plan"] and len(parts) == 2:
                return self.answer(200, self.registry.plan(urllib.parse.unquote(parts[1]), self.body()))
            if method == "POST" and parts[:1] == ["process"] and len(parts) == 2:
                given = self.body() if int(self.headers.get("Content-Length") or 0) else {}
                return self.answer(200, self.registry.process(urllib.parse.unquote(parts[1]), given))
            if parts[:1] == ["build"] and len(parts) == 2:
                if method == "GET":
                    found = self.registry.read(parts[1], "build")
                    return self.answer(200, found) if found is not None else self.answer(404, {"error": f"no record of {parts[1]}"})
                if method == "PUT":
                    self.registry.keep_build(parts[1], self.body())
                    return self.answer(200, {"kept": parts[1]})
            only_check = query.get("check", ["0"])[0] not in ("0", "false", "")
            if method == "POST" and parts == ["packages"]:
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if only_check:
                    return self.answer(200, [{**r.body(), "checked_only": True} for _, r in self.registry.examine_package(data)[1]])
                done = self.registry.register_package(data)
                return self.answer(200 if all(r.unchanged for r in done) else 201, [r.body() for r in done])
            if parts[:1] != ["profiles"] or len(parts) > 3:
                return self.answer(404, {"error": f"no {url.path}"})
            if method == "POST" and len(parts) == 1:
                profile = self.body()
                if only_check:
                    return self.answer(200, {**self.registry.examine(profile)[1].body(), "checked_only": True})
                registration = self.registry.register(profile)
                return self.answer(200 if registration.unchanged else 201, registration.body())
            if method == "GET" and len(parts) == 1:
                return self.answer(200, self.registry.registrations())
            if method == "GET":
                kind = parts[2] if len(parts) == 3 else "registration"
                found = self.registry.read(parts[1], kind) if kind in ("registration", "profile", "aas") else None
                return self.answer(200, found) if found is not None else self.answer(404, {"error": f"no {url.path}"})
            if method == "DELETE" and len(parts) == 2:
                return self.answer(200, {"removed": parts[1], "published": self.registry.remove(parts[1])})
            return self.answer(405, {"error": f"{method} {url.path} is not possible"})
        except Refused as e:
            self.answer(e.status, {"error": str(e), "step": e.step, "reasons": e.reasons})

    def do_GET(self):          # noqa: N802 (http.server's naming)
        self.route("GET")

    def do_POST(self):         # noqa: N802
        self.route("POST")

    def do_PUT(self):          # noqa: N802
        self.route("PUT")

    def do_DELETE(self):       # noqa: N802
        self.route("DELETE")

    def do_OPTIONS(self):      # noqa: N802 (a browser asks before it posts JSON to another origin)
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, format, *args):       # noqa: A002
        print(f"{self.address_string()} {format % args}", flush=True)


def serve(registry: Registry, host: str = "0.0.0.0", port: int = 8090, discovery=None) -> ThreadingHTTPServer:
    """The HTTP server of a registry (and of a ``modreg.discovery.Discovery`` that registers with it);
    ``serve_forever`` runs it."""
    handler = type("RegistryHandler", (Handler,), {"registry": registry, "discovery": discovery})
    return ThreadingHTTPServer((host, port), handler)


def send(service: str, given: dict | bytes, check_only: bool = False, timeout: float = 120) -> tuple[int, dict | list]:
    """Register an AASX file (its bytes) or a profile with a service; the HTTP status and the answer, a list for a file."""
    package = isinstance(given, bytes)
    url = f"{service.rstrip('/')}/{'packages' if package else 'profiles'}" + ("?check=1" if check_only else "")
    request = urllib.request.Request(url, given if package else json.dumps(given).encode(), method="POST",
                                     headers={"Content-Type": aasx.CONTENT_TYPE if package else "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
