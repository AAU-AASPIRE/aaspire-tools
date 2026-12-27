"""A camera with its image evaluation, as an item of a module (``device: {camera: ...}``, simulated with
``sim: {camera: ...}``): its points are those of the inspection module's spec (aseptic-line,
cell/modules/python/inspection.yaml).

``Camera`` holds the points' logic, the same for the real camera and the simulated one. On Trigger's
rising edge the image is taken and judged; then Passed, Forced and ImageNo are set, and Done with them. Done
goes off with Trigger. Trigger off before the verdict: the image is not counted.

Made to fail (to show or test how the line handles a reject): FailNext's rising edge arms the next vial
(Armed), SetEvery's takes Every over (FailingEvery: every nth vial counted from then, 0 for none) and drops
an armed one. Such a vial is not Passed and is Forced. A restart forgets both, so that a line does not go on rejecting good vials unseen.

The verdict is simulated: nothing in an image is judged. A vial passes unless it was made to fail; its image is
real (``UsbEye``: the newest frame of a USB camera, through OpenCV) or drawn (``SimEye``, whose ``bad`` list names
vials that do not pass either) and is kept with the verdict.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import threading
import time

from modgen.spec import Equipment

from .images import S3, Images, Numbers

log = logging.getLogger(__name__)

INPUTS = {"Ready", "Done", "Passed", "Forced", "Armed", "ImageNo", "FailingEvery"}
OUTPUTS = {"Trigger", "FailNext", "SetEvery", "Every"}
EVALUATION = "simulated"        # what an image's record says judged it


@dataclass
class Look:
    """What came of one vial: the verdict and its image."""
    passed: bool
    image: object = None        # a PIL image, or None: nothing to keep


class Camera:
    """The points of one camera (see the module's description). ``eye.start(now)`` begins to look at a vial and gives
    a function of the time that returns the ``Look`` once it is there, None until then."""

    def __init__(self, name: str, eq: Equipment, eye, module: str = "", numbers: Numbers | None = None,
                 images: Images | None = None):
        if missing := sorted(INPUTS - set(eq.inputs) | OUTPUTS - set(eq.outputs)):
            raise ValueError(f"{name}: a camera without {missing}")
        self.name, self.module, self.eye, self.images = name, module, eye, images
        self.numbers = numbers or (images.numbers if images else Numbers())
        self.outputs: dict[str, object] = {name: False for name in OUTPUTS} | {"Every": 0.0}
        self.armed, self.every, self.counted = False, 0, 0
        self.passed, self.forced, self.number, self.done = False, False, 0, False
        self._asked, self._look = False, None

    # The points -----------------------------------------------------------------------------------------

    @property
    def trouble(self) -> str:
        """Why it cannot take an image, or nothing."""
        if self.eye.trouble:
            return self.eye.trouble
        if not self.numbers.known:
            return "the number of the last image is not known: this computer has none and the image store does not answer"
        return "the image numbers are used up" if self.numbers.used_up else ""

    def read(self, name: str):
        return {"Ready": not self.trouble, "Done": self.done, "Passed": self.passed, "Forced": self.forced,
                "Armed": self.armed, "ImageNo": float(self.number), "FailingEvery": float(self.every)}[name]

    def write(self, name: str, value) -> None:
        rises = bool(value) and not self.outputs[name]
        self.outputs[name] = value
        if name == "Trigger":
            if rises:
                self._asked = not self.trouble
            elif not value:
                self._asked, self._look, self.done = False, None, False
        elif name == "FailNext" and rises:
            self.armed = True
        elif name == "SetEvery" and rises:
            self.every, self.counted, self.armed = max(0, round(float(self.outputs["Every"]))), 0, False

    def tick(self, now: float) -> None:
        if self._asked:
            self._asked, self._look = False, self.eye.start(now)
        if self._look is not None and (look := self._look(now)) is not None:
            self._look = None
            self._judged(look)
            self.done = True

    def jpeg(self) -> bytes | None:
        """What it sees now, for the person at the module; None without an image."""
        image = self.eye.newest()
        if image is None:
            return None
        data = io.BytesIO()
        image.convert("RGB").save(data, "JPEG", quality=80)
        return data.getvalue()

    def close(self) -> None:
        self.eye.close()
        if self.images is not None:
            self.images.close()

    # A verdict ------------------------------------------------------------------------------------------

    def _judged(self, look: Look) -> None:
        self.counted += 1
        self.forced = self.armed or (self.every > 0 and self.counted % self.every == 0)
        self.armed = False
        self.passed = look.passed and not self.forced
        self.number = self.numbers.next()
        if self.images is not None and look.image is not None:
            try:
                self.images.keep(self.number, self._files(look))
            except OSError as e:                         # the disk: the verdict stands without its image
                log.error("%s: image %d not kept: %s", self.name, self.number, e)

    def _files(self, look: Look) -> dict[str, bytes]:
        whole, small = io.BytesIO(), io.BytesIO()
        look.image.save(whole, "PNG", compress_level=1)
        shown = look.image.convert("RGB")
        shown.thumbnail((800, 800))
        shown.save(small, "JPEG", quality=85)
        said = {"module": self.module, "camera": self.name, "imageNo": self.number,
                "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "verdict": "OK" if self.passed else "NOK", "passed": self.passed, "forced": self.forced,
                "evaluation": EVALUATION,
                "sha256": hashlib.sha256(whole.getvalue()).hexdigest()}
        return {".png": whole.getvalue(), ".jpg": small.getvalue(), ".json": json.dumps(said, indent=1).encode()}


def live(name: str, eq: Equipment, module: str, store: str, data: Path) -> Camera:
    """The camera of an item with a ``device: {camera: ...}``. Its images go to ``store`` (an S3 bucket's URL) with the key
    in IMAGE_STORE_KEY and IMAGE_STORE_SECRET; without a store they are not kept. ``data``: its count and what is not sent yet."""
    cfg, folder = eq.device["camera"], data / name
    numbers = Numbers(folder / "last")
    if not store:
        numbers.known = True                              # nothing kept anywhere: nothing to replace
    images = Images(folder / "waiting", S3(store, os.environ.get("IMAGE_STORE_KEY", ""), os.environ.get("IMAGE_STORE_SECRET", "")),
                    f"{module}/{name}", numbers, keep_passed_days=cfg.get("keep_passed_days")) if store else None
    return Camera(name, eq, UsbEye(cfg), module, numbers, images)


# The eyes -----------------------------------------------------------------------------------------------------

class SimEye:
    """``sim: {camera: {seconds: 0.4, bad: [3, 7]}}``: the verdict after ``seconds``; the nth vial it looks at is bad
    if n is in ``bad``. ``draw``: with an image of each (Pillow)."""
    trouble = ""

    def __init__(self, cfg: dict, speed: float = 1.0, draw: bool = False):
        self.seconds, self.bad = float(cfg.get("seconds", 0.4)) / speed, {int(n) for n in cfg.get("bad") or []}
        self.draw, self.looked = draw, 0

    def start(self, now: float):
        ends = now + self.seconds

        def look(now: float) -> Look | None:
            if now < ends:
                return None
            self.looked += 1
            good = self.looked not in self.bad
            return Look(good, vial(cap=good, seed=self.looked) if self.draw else None)
        return look

    def newest(self):
        """A good vial, as the camera would show it."""
        return vial(seed=self.looked)

    def close(self) -> None:
        pass


def vial(cap: bool = True, stopper: bool = True, fill: float = 0.6, seed: int = 0, size=(960, 720)):
    """A drawn 2 mL vial seen from the side, lit from behind (Pillow): with or without its cap and stopper, filled
    to ``fill`` of its body; ``seed`` moves it a little, as a shuttle that never stops quite the same."""
    import random
    from PIL import Image, ImageDraw, ImageFilter
    chance = random.Random(seed)
    w, h = size
    image = Image.new("RGB", size, (226, 230, 233))
    draw = ImageDraw.Draw(image)
    x, unit = w / 2 + chance.uniform(-8, 8), h / 100

    def box(half, top, bottom, colour, radius=0.0):
        draw.rounded_rectangle([x - half * unit, top * unit, x + half * unit, bottom * unit], radius * unit, colour)

    box(60, 88, 100, (70, 74, 80))                          # the shuttle's carrier
    box(17, 38, 88, (178, 196, 204), 4)                     # the glass: body, shoulder, neck, lip
    box(15, 40, 86, (212, 222, 227), 3)
    if fill > 0:
        box(15, 86 - 44 * fill, 86, (150, 186, 206), 3)
    box(9, 30, 40, (186, 202, 209))
    box(11, 26, 31, (170, 188, 197), 1)
    if stopper:
        box(8, 23, 33, (92, 96, 104), 1)
    if cap:
        box(12.5, 20, 31, (128, 134, 142), 1)
        box(11.5, 16, 21, (48, 96, 168), 1)
    light = 1.0 + chance.uniform(-0.03, 0.03)
    return image.filter(ImageFilter.GaussianBlur(1.2)).point(lambda v: min(255, int(v * light)))


class UsbEye:
    """``device: {camera: {source: 0, width: 1280, height: 720, wait: 0.2, exposure: <value>}}``: a USB camera (UVC, as
    the FPV one is) through OpenCV. A thread keeps the newest frame, since a UVC camera hands out queued ones; a
    vial's image is the first frame taken ``wait`` seconds after Trigger, when the shuttle has come to rest.
    ``exposure``: locked to this value if the camera's driver allows it. ``rotate``: 90, 180 or 270 degrees clockwise, for
    a camera that is mounted on its side. ``source``: its number or its device
    (/dev/video0). Every vial it has an image of passes; one it has none of does not."""
    STALE = 2.0                 # s without a frame: the camera is gone

    def __init__(self, cfg: dict, retry: float = 2.0):
        self.cfg, self.retry = cfg, retry
        self.wait = float(cfg.get("wait", 0.2))
        self.turns, odd = divmod(int(cfg.get("rotate", 0)), 90)
        if odd:
            raise ValueError(f"rotate: {cfg['rotate']} is not a quarter turn (0, 90, 180, 270)")
        self.frame, self.taken, self.said = None, 0.0, "the camera has not delivered an image yet"
        self.fresh, self.stop = threading.Condition(), threading.Event()
        self.thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self.thread.start()

    @property
    def trouble(self) -> str:
        if time.monotonic() - self.taken > self.STALE:
            return self.said or "the camera delivers no images"
        return ""

    def newest(self):
        """The newest frame as an image, or None."""
        from PIL import Image
        with self.fresh:
            frame, taken = self.frame, self.taken
        if frame is None or time.monotonic() - taken > self.STALE:
            return None
        turned = [None, Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_90][self.turns % 4]      # Pillow's turn the other way
        image = Image.fromarray(frame[:, :, ::-1])           # OpenCV has blue first
        return image if turned is None else image.transpose(turned)

    def start(self, now: float):
        found: list[Look] = []
        threading.Thread(target=lambda: found.append(self._see()), name="look", daemon=True).start()
        return lambda now: found[0] if found else None

    def _see(self) -> Look:
        after = time.monotonic() + self.wait
        with self.fresh:
            there = self.fresh.wait_for(lambda: self.taken >= after or self.stop.is_set(), timeout=self.wait + self.STALE)
        image = self.newest() if there else None
        if image is None:
            log.error("no image of the vial: %s", self.trouble or "none came in time")
        return Look(image is not None, image)

    def close(self) -> None:
        self.stop.set()
        with self.fresh:
            self.fresh.notify_all()
        self.thread.join(timeout=3.0)

    def _open(self):
        import cv2
        camera = cv2.VideoCapture(self.cfg.get("source", 0))
        # First, since a size counts for the format that is set: uncompressed, most USB cameras end at 640 x 480.
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc(*"MJPG"))
        for prop, name in ((cv2.CAP_PROP_FRAME_WIDTH, "width"), (cv2.CAP_PROP_FRAME_HEIGHT, "height")):
            if name in self.cfg:
                camera.set(prop, self.cfg[name])
        if "exposure" in self.cfg:
            camera.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)        # V4L2: 1 is manual
            camera.set(cv2.CAP_PROP_EXPOSURE, self.cfg["exposure"])
        return camera

    def _run(self) -> None:
        camera = None
        while not self.stop.is_set():
            try:
                camera = camera or self._open()
                ok, frame = camera.read() if camera.isOpened() else (False, None)
            except Exception as e:                       # noqa: BLE001 (OpenCV's errors: the camera is tried again)
                ok, self.said = False, f"{type(e).__name__}: {e}"
            if ok:
                with self.fresh:
                    self.frame, self.taken, self.said = frame, time.monotonic(), ""
                    self.fresh.notify_all()
                continue
            self.said = self.said or f"no image from the camera {self.cfg.get('source', 0)}"
            if camera is not None:
                camera.release()
                camera = None
            self.stop.wait(self.retry)
        if camera is not None:
            camera.release()
