"""Where a camera's images go: an object store with the S3 interface (the lab's SeaweedFS), over HTTP.

An image is kept on this computer's disk first and sent by a thread of its own, the oldest first, again until
the store has it: neither the verdict nor the line waits for the store, and an image taken while it was away
arrives later. Everything about one image has its number (``ImageNo``) in its name, below
``<bucket>/<Module>/<Item>/``:

    <ImageNo>.png     the image as it was taken, lossless
    <ImageNo>.jpg     a small one to look at (the one an AAS links to)
    <ImageNo>.json    when, the verdict (OK, NOK), what judged it, forced or not, the PNG's SHA-256

With ``keep_passed_days`` the two images of a vial that passed are deleted so many days after the store got
them, by the store's clock (a Raspberry Pi has none of its own that keeps time without power). Its JSON stays, and
everything of a vial that did not pass; so does an image whose JSON does not say it passed.

A number is never given twice (``Numbers``), so no image replaces another. The requests are signed as S3 asks
for (AWS Signature Version 4) with the standard library alone.
"""
from __future__ import annotations

import datetime
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree

log = logging.getLogger(__name__)

TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".json": "application/json"}
LAST = 65535                    # the greatest number a register holds (ImageNo reaches FORTE over Modbus)
IMAGE_NO = "ImageNo"           # the result of a capture that names its image
SWEEP = 3600.0                  # s between two looks for images kept long enough
ROOM = 500_000_000              # bytes left free on the disk: with less, new images are not kept


def image_path(module: str, item: str, number) -> str:
    """Where a camera's image to look at is, below the bucket (``number`` may be a URI variable)."""
    return f"/{module}/{item}/{number}.jpg"


def write(path: Path, data: bytes) -> None:
    """``path`` with ``data``, whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


class Numbers:
    """The images' running number, 1 to 65535, kept in a file (None: only while this runs)."""

    def __init__(self, path: Path | None = None):
        self.path, self.known = path, path is None or path.is_file()
        self.last = int(path.read_text()) if path is not None and path.is_file() else 0

    def start_after(self, last: int) -> None:
        """What the store holds: with this computer's file gone, the count goes on after it."""
        self.last, self.known = max(self.last, last), True

    @property
    def used_up(self) -> bool:
        return self.last >= LAST

    def next(self) -> int:
        if self.used_up:
            raise RuntimeError(f"the image numbers are used up ({LAST}): give the images another folder in the store")
        self.last += 1
        if self.path is not None:
            write(self.path, str(self.last).encode())
        return self.last


class S3:
    """A bucket of an S3 store, by its URL (``http://<host>:8333/<bucket>``)."""

    def __init__(self, url: str, key: str = "", secret: str = "", region: str = "us-east-1", timeout: float = 10.0):
        self.url = url.rstrip("/")
        self.key, self.secret, self.region, self.timeout = key, secret, region, timeout

    def put(self, name: str, data: bytes) -> None:
        kind = TYPES.get(Path(name).suffix, "application/octet-stream")
        self._request("PUT", f"/{urllib.parse.quote(name)}", {}, data, {"Content-Type": kind})

    def make(self) -> None:
        """The bucket, if it is not there."""
        try:
            self._request("PUT", "", {})
        except urllib.error.HTTPError as e:
            if e.code != 409:                             # it is there
                raise

    def get(self, name: str) -> bytes:
        return self._request("GET", f"/{urllib.parse.quote(name)}", {})[0]

    def delete(self, name: str) -> None:
        self._request("DELETE", f"/{urllib.parse.quote(name)}", {})

    def listing(self, prefix: str) -> tuple[datetime.datetime, dict[str, datetime.datetime]]:
        """The store's time now, and every object's name with the time the store got it."""
        found, more = {}, {}
        while True:
            body, headers = self._request("GET", "", {"list-type": "2", "prefix": prefix, **more})
            answer = ElementTree.fromstring(body)
            space = answer.tag.partition("}")[0] + "}" if answer.tag.startswith("{") else ""
            for item in answer.iter(f"{space}Contents"):
                at = item.findtext(f"{space}LastModified") or ""
                found[item.findtext(f"{space}Key") or ""] = datetime.datetime.fromisoformat(at.replace("Z", "+00:00"))
            token = answer.findtext(f"{space}NextContinuationToken")
            if answer.findtext(f"{space}IsTruncated") != "true" or not token:
                return parsedate_to_datetime(headers["Date"]), found
            more = {"continuation-token": token}

    def _request(self, method: str, path: str, query: dict, data: bytes = b"", headers: dict | None = None):
        """The answer's body and headers."""
        parts = urllib.parse.urlsplit(self.url + path)
        asked = "&".join(f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}" for k, v in sorted(query.items()))
        sent = {**(headers or {}), **(self._signature(method, parts, asked, data) if self.key else {})}
        request = urllib.request.Request(f"{self.url}{path}{'?' + asked if asked else ''}", method=method, headers=sent,
                                         data=data if method == "PUT" else None)
        with urllib.request.urlopen(request, timeout=self.timeout) as reply:
            return reply.read(), reply.headers

    def _signature(self, method: str, parts, query: str, data: bytes) -> dict:
        now = datetime.datetime.now(datetime.timezone.utc)
        stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
        digest = hashlib.sha256(data).hexdigest()
        signed = {"host": parts.netloc, "x-amz-content-sha256": digest, "x-amz-date": stamp}
        names = ";".join(sorted(signed))
        canonical = "\n".join([method, parts.path or "/", query, *(f"{k}:{signed[k]}" for k in sorted(signed)), "", names, digest])
        scope = f"{day}/{self.region}/s3/aws4_request"
        text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        key = f"AWS4{self.secret}".encode()
        for part in (day, self.region, "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
        return {"x-amz-content-sha256": digest, "x-amz-date": stamp,
                "Authorization": f"AWS4-HMAC-SHA256 Credential={self.key}/{scope}, SignedHeaders={names}, Signature={signature}"}


class Images:
    """One camera's images: kept in ``folder``, sent to ``store`` below ``prefix`` (``Inspection/SideCamera``)."""

    def __init__(self, folder: Path, store: S3, prefix: str, numbers: Numbers, retry: float = 5.0,
                 keep_passed_days: float | None = None):
        self.folder, self.store, self.prefix, self.numbers, self.retry = folder, store, prefix.strip("/"), numbers, retry
        self.keep_passed_days = keep_passed_days   # None: for ever
        self._kept: set[int] = set()               # old images looked at that stay
        self.trouble = ""                          # why the store has not taken the last image, if so
        folder.mkdir(parents=True, exist_ok=True)
        for part in folder.glob("*.part"):         # cut off while it was written
            part.unlink()
        self.wake, self.stop = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"images:{prefix}", daemon=True)
        self.thread.start()

    def waiting(self) -> list[Path]:
        """The files not sent yet, the oldest number first, an image's JSON last (it says the image is there)."""
        return sorted((p for p in self.folder.iterdir() if p.suffix in TYPES),
                      key=lambda p: (int(p.stem) if p.stem.isdigit() else 0, p.suffix == ".json", p.name))

    def keep(self, number: int, files: dict[str, bytes]) -> None:
        """``files``: by suffix (``.png``). With too little room on the disk nothing is kept (it is logged)."""
        if shutil.disk_usage(self.folder).free < ROOM:
            self.trouble = f"image {number} not kept: the disk is full"
            log.error("%s: %s", self.prefix, self.trouble)
            return
        for suffix, data in files.items():
            write(self.folder / f"{number}{suffix}", data)
        self.wake.set()

    def close(self) -> None:
        self.stop.set()
        self.wake.set()
        self.thread.join(timeout=self.store.timeout + 1.0)

    def sweep(self) -> list[int]:
        """The images of vials that passed deleted once they are old enough; their numbers."""
        now, there = self.store.listing(f"{self.prefix}/")
        before = now - datetime.timedelta(days=self.keep_passed_days)
        old = {int(m[1]) for name, at in there.items() if at < before and (m := re.search(r"/(\d+)\.(?:png|jpg)$", name))}
        gone = []
        for number in sorted(old - self._kept):
            if self.stop.is_set():
                break
            name = f"{self.prefix}/{number}"
            if f"{name}.json" not in there:                  # not sent yet: looked at again
                continue
            try:
                good = json.loads(self.store.get(f"{name}.json"))["passed"] is True
            except (ValueError, KeyError, TypeError):
                good = False
            if not good:
                self._kept.add(number)
                continue
            for suffix in (".png", ".jpg"):
                if name + suffix in there:
                    self.store.delete(name + suffix)
            gone.append(number)
        if gone:
            log.info("%s: %d images of vials that passed deleted after %g days", self.prefix, len(gone), self.keep_passed_days)
        return gone

    def _run(self) -> None:
        made, swept = False, None
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if not made:
                    self.store.make()
                    made = True
                if not self.numbers.known:
                    numbers = [int(m[1]) for name in self.store.listing(f"{self.prefix}/")[1] if (m := re.search(r"/(\d+)\.\w+$", name))]
                    self.numbers.start_after(max(numbers, default=0))
                for path in self.waiting():
                    if self.stop.is_set():
                        return
                    self.store.put(f"{self.prefix}/{path.name}", path.read_bytes())
                    path.unlink()
                if self.keep_passed_days is not None and (swept is None or time.monotonic() - swept >= SWEEP):
                    self.sweep()
                    swept = time.monotonic()
                self.trouble = ""
                self.wake.wait(None if swept is None else max(0.0, swept + SWEEP - time.monotonic()))
            except (OSError, ValueError, ElementTree.ParseError) as e:   # URLError and HTTPError are OSErrors
                if str(e) != self.trouble:                    # each new trouble once, not every try
                    log.warning("%s: the image store %s: %s", self.prefix, self.store.url, e)
                self.trouble = str(e) or type(e).__name__
                self.stop.wait(self.retry)
