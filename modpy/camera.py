"""A camera with its image evaluation, as an item of a module (``device: {camera: ...}``, simulated with
``sim: {camera: ...}``): its points are those of the inspection module's spec (aseptic-line,
cell/modules/inspection.yaml).

``Camera`` holds the points' logic, the same for the real camera and the simulated one. On Trigger's
rising edge the image is taken and judged; then Passed, Forced and ImageNo are set and, ``SETTLE`` seconds
later, Done, so that a FORTE that reads each point on its own over Modbus never sees Done with the last
vial's verdict. Done goes off with Trigger. Trigger off before the verdict: the image is not counted.

Made to fail (to show or test how the line handles a reject): FailNext's rising edge arms the next vial
(Armed), SetEvery's takes Every over (FailingEvery: every nth vial counted from then, 0 for none) and drops
an armed one. Such a vial is not Passed and is Forced; what its image showed is still judged and kept with
the image. A restart forgets both, so that a line does not go on rejecting good vials unseen.

What looks (the ``eye``): ``SimEye`` passes every vial but those of its ``bad`` list and, if there is somewhere
to keep them, draws an image of each; ``UsbEye`` keeps the newest frame of a USB camera (OpenCV) and has it
judged by ``Judge``: compared with the image of a good vial taught at the station.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
from pathlib import Path
import threading
import time

from modgen.spec import Equipment

from .images import Images, Numbers, write

log = logging.getLogger(__name__)

INPUTS = {"Ready", "Done", "Passed", "Forced", "Armed", "ImageNo", "FailingEvery"}
OUTPUTS = {"Trigger", "FailNext", "SetEvery", "Every"}
SETTLE = 0.1                    # s between the verdict's points and Done (a Modbus point is read every 10 ms)


@dataclass
class Look:
    """What came of one vial: the verdict on its image, what was measured, by which evaluation, the image."""
    passed: bool
    evaluation: str
    measured: dict = field(default_factory=dict)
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
        self._asked, self._look, self._done_at = False, None, None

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
                self._asked, self._look, self._done_at, self.done = False, None, None, False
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
            self._done_at = now + SETTLE
        if self._done_at is not None and now >= self._done_at:
            self._done_at, self.done = None, True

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
                "passed": self.passed, "forced": self.forced,
                "image": {"passed": look.passed, "evaluation": look.evaluation, "measured": look.measured},
                "sha256": hashlib.sha256(whole.getvalue()).hexdigest()}
        return {".png": whole.getvalue(), ".jpg": small.getvalue(), ".json": json.dumps(said, indent=1).encode()}


# The evaluation -----------------------------------------------------------------------------------------------

class Judge:
    """Compares a vial's image with that of a good one, taught at the station. Both are made grey and small; the
    image is shifted to where it fits best (a shuttle never stops quite the same), its brightness matched, and
    the largest mean difference in a tile (0 to 255) is what a missing stopper or cap shows as. Passed when no
    tile differs by more than ``limit``. ``region`` (left, top, right, bottom, as fractions) is where the vial is."""
    NAME = "reference/1"
    WIDTH, TILES, SHIFT = 160, 8, 6

    def __init__(self, reference, limit: float = 25.0, region=(0.0, 0.0, 1.0, 1.0)):
        self.region, self.limit = tuple(map(float, region)), float(limit)
        self.reference = self._grey(reference)

    def _grey(self, image):
        import numpy as np
        left, top, right, bottom = self.region
        w, h = image.size
        cut = image.convert("L").crop((round(left * w), round(top * h), round(right * w), round(bottom * h)))
        return np.asarray(cut.resize((self.WIDTH, max(self.TILES, round(self.WIDTH * cut.height / cut.width)))), dtype=float)

    def __call__(self, image) -> Look:
        import numpy as np
        seen, s = self._grey(image), self.SHIFT
        if seen.shape != self.reference.shape:
            return Look(False, self.NAME, {"error": "not the reference image's shape"}, image)
        good = self.reference[s:-s, s:-s]

        def shifted(dy, dx):
            return seen[s + dy:seen.shape[0] - s + dy, s + dx:seen.shape[1] - s + dx]

        def fit(part):
            a, b = part - part.mean(), good - good.mean()
            size = float(np.sqrt((a * a).sum() * (b * b).sum()))
            return float((a * b).sum()) / size if size else 0.0

        dy, dx = max(((y, x) for y in range(-s, s + 1) for x in range(-s, s + 1)), key=lambda at: fit(shifted(*at)))
        best = shifted(dy, dx)
        difference = np.abs(best + np.median(good) - np.median(best) - good)
        rows = np.array_split(difference, self.TILES, axis=0)
        worst = max(float(tile.mean()) for row in rows for tile in np.array_split(row, self.TILES, axis=1))
        return Look(worst <= self.limit, self.NAME, {"difference": round(worst, 1), "limit": self.limit,
                                                      "fit": round(fit(best), 3), "shift": [dx, dy]}, image)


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
            return Look(good, "simulated", {}, vial(cap=good, seed=self.looked) if self.draw else None)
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
    vial is judged on the first frame taken ``wait`` seconds after Trigger, when the shuttle has come to rest.
    ``exposure``: locked to this value if the camera's driver allows it. ``source``: its number or its device
    (/dev/video0). Nothing is judged until a good vial's image has been taught (``teach``; kept in ``folder``)."""
    STALE = 2.0                 # s without a frame: the camera is gone

    def __init__(self, cfg: dict, folder: Path, retry: float = 2.0):
        self.cfg, self.folder, self.retry = cfg, folder, retry
        self.wait = float(cfg.get("wait", 0.2))
        self.frame, self.taken, self.said = None, 0.0, "the camera has not delivered an image yet"
        self.fresh, self.stop = threading.Condition(), threading.Event()
        self.judge: Judge | None = None
        self._load()
        self.thread = threading.Thread(target=self._run, name="camera", daemon=True)
        self.thread.start()

    @property
    def trouble(self) -> str:
        if time.monotonic() - self.taken > self.STALE:
            return self.said or "the camera delivers no images"
        return "" if self.judge else "no image of a good vial has been taught"

    def newest(self):
        """The newest frame as an image, or None."""
        from PIL import Image
        with self.fresh:
            frame, taken = self.frame, self.taken
        if frame is None or time.monotonic() - taken > self.STALE:
            return None
        return Image.fromarray(frame[:, :, ::-1])            # OpenCV has blue first

    def start(self, now: float):
        found: list[Look] = []
        threading.Thread(target=lambda: found.append(self._see()), name="look", daemon=True).start()
        return lambda now: found[0] if found else None

    def _see(self) -> Look:
        after = time.monotonic() + self.wait
        with self.fresh:
            there = self.fresh.wait_for(lambda: self.taken >= after or self.stop.is_set(), timeout=self.wait + self.STALE)
        image = self.newest() if there else None
        if image is None or self.judge is None:
            return Look(False, "none", {"error": self.trouble or "no image"})
        try:
            return self.judge(image)
        except Exception as e:                           # noqa: BLE001 (not judged is not passed)
            log.exception("the evaluation")
            return Look(False, self.judge.NAME, {"error": f"{type(e).__name__}: {e}"}, image)

    def teach(self, limit: float | None = None, region=None) -> dict:
        """The vial in front of the camera is a good one: later ones are compared with it."""
        if (image := self.newest()) is None:
            raise RuntimeError(self.trouble or "no image")
        had = self.judge
        judge = Judge(image, limit if limit is not None else had.limit if had else 25.0,
                      region or (had.region if had else (0.0, 0.0, 1.0, 1.0)))
        whole = io.BytesIO()
        image.save(whole, "PNG")
        write(self.folder / "reference.png", whole.getvalue())
        write(self.folder / "reference.json", json.dumps({"limit": judge.limit, "region": judge.region}).encode())
        self.judge = judge
        return {"limit": judge.limit, "region": judge.region}

    def _load(self) -> None:
        from PIL import Image
        if (self.folder / "reference.png").is_file():
            said = json.loads((self.folder / "reference.json").read_text())
            with Image.open(self.folder / "reference.png") as image:
                self.judge = Judge(image, said["limit"], said["region"])

    def close(self) -> None:
        self.stop.set()
        with self.fresh:
            self.fresh.notify_all()
        self.thread.join(timeout=3.0)

    def _open(self):
        import cv2
        camera = cv2.VideoCapture(self.cfg.get("source", 0))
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
