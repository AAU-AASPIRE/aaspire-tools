"""Discovery: the registration service finds the modules on the network itself, and registers each
with the AASX file it was delivered with.

A FORTE built with ``FORTE_COM_OPC_UA_MULTICAST`` (runtime/fbe/configurations) announces its OPC UA
server by mDNS, as OPC UA's multicast discovery (LDS-ME, Part 12) has it: the service
``_opcua-tcp._tcp``, the instance named after the server (``forte_<port>``) and the host, a TXT
``path``. The service browses for it, connects, and finds the modules the server offers: the objects
below Objects laid out as the module rules lay a module out (Occupation and Module side by side).

A module is delivered with its **AASX file**: its AAS and its components', with their pictures and their CAD (``modreg
package``, ``modreg.aasx``). The module serves it next to FORTE, at ``http://<host>:8088/<Module>.aasx``, named after its object
on the OPC UA server (forte-runtime's pi/compose.yaml, the service ``manifest``). The planar controller has none: its
AAS follows from what it shows (``modreg.planar.read``), so a server in its namespace is described
from that.

What was found is registered as a file sent to the service is, once per announcement; a server
that leaves the network is marked gone, and its AASs stay.

    discovery = Discovery(registry)            # modreg serve --discover
    discovery.start()
    discovery.listing()                        # GET /discovered
    discovery.stop()
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import threading
import urllib.error
import urllib.parse
import urllib.request

from . import planar
from .aasx import SUFFIX

SERVICE = "_opcua-tcp._tcp.local."
PACKAGE_PORT = 8088


@dataclass
class Found:
    """An OPC UA server that announced itself, and what came of it."""
    name: str                                   # its instance name on the network
    url: str                                    # opc.tcp://<host>:<port><path>
    modules: list[str] = field(default_factory=list)       # the modules it offers
    registered: list[str] = field(default_factory=list)    # the AASs registered from it (idShorts)
    present: bool = True                        # still announced
    error: str | None = None                    # why nothing was registered
    seen_at: str = ""


def server_url(host: str, port: int, path: str = "/") -> str:
    """The OPC UA URL of an announced server (TXT ``path``, "/" when empty)."""
    path = path or "/"
    return f"opc.tcp://{host}:{port}{path if path.startswith('/') else '/' + path}"


async def _offered(url: str, timeout: float) -> tuple[list[str], bool]:
    """The modules the server at ``url`` offers, and whether it is the planar controller."""
    from asyncua import Client
    async with Client(url=url, timeout=timeout) as client:
        if planar.NAMESPACE in await client.get_namespace_array():
            return [], True
        found = []
        for child in await client.nodes.objects.get_children():
            parts = {(await c.read_browse_name()).Name for c in await child.get_children()}
            if {"Occupation", "Module"} <= parts:
                found.append((await child.read_browse_name()).Name)
        return found, False


def offered(url: str, timeout: float = 10.0) -> tuple[list[str], bool]:
    """The modules the OPC UA server at ``url`` offers (by the module rules' layout), and whether it is
    the planar controller."""
    return asyncio.run(_offered(url, timeout))


def package(host: str, module: str, port: int = PACKAGE_PORT, timeout: float = 10.0) -> bytes:
    """The AASX file of a module, which it serves next to its FORTE."""
    url = f"http://{host}:{port}/{urllib.parse.quote(module)}{SUFFIX}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as answer:
            return answer.read()
    except urllib.error.HTTPError as e:
        raise ValueError(f"{url}: HTTP {e.code}") from e


class Discovery:
    """Browses the network for OPC UA servers and registers what they offer with ``registry``."""

    def __init__(self, registry, package_port: int = PACKAGE_PORT, timeout: float = 10.0, interfaces=None):
        self.registry, self.package_port, self.timeout = registry, package_port, timeout
        self.interfaces = interfaces                # zeroconf's: all by default
        self.found: dict[str, Found] = {}           # by instance name
        self.busy: set[str] = set()                 # being registered now (an announcement comes several times)
        self.lock = threading.Lock()
        self.zeroconf = self.browser = None

    def start(self) -> None:
        from zeroconf import InterfaceChoice, ServiceBrowser, Zeroconf
        self.zeroconf = Zeroconf(interfaces=self.interfaces or InterfaceChoice.All)
        self.browser = ServiceBrowser(self.zeroconf, SERVICE, handlers=[self._changed])

    def stop(self) -> None:
        if self.browser is not None:
            self.browser.cancel()
        if self.zeroconf is not None:
            self.zeroconf.close()
        self.browser = self.zeroconf = None

    def listing(self) -> list[dict]:
        with self.lock:
            return [asdict(f) for f in self.found.values()]

    def _changed(self, zeroconf, service_type: str, name: str, state_change) -> None:
        """zeroconf's thread: what has to wait (resolving, connecting) goes to a thread of its own."""
        from zeroconf import ServiceStateChange
        if state_change is ServiceStateChange.Removed:
            with self.lock:
                if name in self.found:
                    self.found[name].present = False
            return
        threading.Thread(target=self._resolve, args=(zeroconf, service_type, name), daemon=True).start()

    def _resolve(self, zeroconf, service_type: str, name: str) -> None:
        from zeroconf import IPVersion
        info = zeroconf.get_service_info(service_type, name, timeout=int(self.timeout * 1000))
        if info is None or not info.parsed_addresses(IPVersion.V4Only):
            return
        path = ((info.properties or {}).get(b"path") or b"/").decode()
        # A host with several networks announces an address on each (and a link-local one): each is
        # tried, the link-local ones last.
        hosts = sorted(info.parsed_addresses(IPVersion.V4Only), key=lambda a: a.startswith("169.254."))
        self.take(name, [server_url(host, info.port, path) for host in hosts])

    def take(self, name: str, urls: str | list[str]) -> Found:
        """Register what the server at the first of ``urls`` that answers offers (also called
        directly, without mDNS)."""
        urls = [urls] if isinstance(urls, str) else urls
        found = Found(name, urls[0], seen_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        with self.lock:
            known = self.found.get(name)
            if name in self.busy or (known is not None and known.present and known.registered):
                return known or found               # an announcement repeated: registered already, or now
            self.found[name] = found
            self.busy.add(name)
        try:
            from .service import mapped_last              # the AASs with mappings after those they refer to
            for url in urls:
                try:
                    found.modules, is_planar = offered(url, self.timeout)
                    found.url = url
                    break
                except (OSError, TimeoutError, asyncio.TimeoutError):
                    if url == urls[-1]:
                        raise
            if is_planar:
                profiles = planar.describe_all(planar.read(found.url, self.timeout))
                found.modules = [p["id_short"] for p in profiles]
                found.registered = [self.registry.register(profile).id_short for profile in mapped_last(profiles)]
            else:
                host = urllib.parse.urlsplit(found.url).hostname
                for module in found.modules:
                    done = self.registry.register_package(package(host, module, self.package_port, self.timeout))
                    found.registered += [registration.id_short for registration in done]
        except Exception as e:                      # noqa: BLE001 (any failure is the finding's)
            found.error = f"{type(e).__name__}: {e}"
        finally:
            with self.lock:
                self.busy.discard(name)
        print(f"discovered {name} at {found.url}: {', '.join(found.modules) or 'no module'}; "
              f"{'registered ' + ', '.join(found.registered) if found.registered else found.error or 'nothing to register'}",
              flush=True)
        return found
