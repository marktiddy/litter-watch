"""Pure helpers: cat list parsing, unit conversion, camera motion detection."""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import time

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .const import UNKNOWN_CAT


@dataclass
class CatProfile:
    """A cat as configured by the user."""

    name: str
    weight_kg: float | None = None
    description: str = ""
    entities: list[str] = field(default_factory=list)


def parse_crop(text: str | None) -> tuple[float, float, float, float] | None:
    """'20,10,80,90' (percent: left, top, right, bottom) -> fractions; None when empty."""
    if not text or not str(text).strip():
        return None
    parts = [p.strip().rstrip("%") for p in str(text).replace(";", ",").split(",")]
    if len(parts) != 4:
        raise ValueError("give four numbers: left, top, right, bottom (in %)")
    try:
        left, top, right, bottom = (float(p) / 100 for p in parts)
    except ValueError as err:
        raise ValueError("the four values must be numbers") from err
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("each value must be 0-100, with left < right and top < bottom")
    if (right - left) < 0.1 or (bottom - top) < 0.1:
        raise ValueError("the area is too small")
    return left, top, right, bottom


class CatParseError(ValueError):
    """Raised for an invalid cat list."""


def parse_cats(text: str | None) -> list[CatProfile]:
    """Parse 'Name | weight kg | description | entity, entity' lines."""
    cats: list[CatProfile] = []
    seen: set[str] = set()
    for lineno, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        name = parts[0]
        if not name:
            raise CatParseError(f"Line {lineno}: missing cat name")
        if name.lower() in seen or name == UNKNOWN_CAT:
            raise CatParseError(f"Line {lineno}: duplicate or reserved name '{name}'")
        seen.add(name.lower())
        weight = None
        if len(parts) > 1 and parts[1]:
            try:
                weight = float(parts[1].lower().replace("kg", "").replace(",", ".").strip())
            except ValueError as err:
                raise CatParseError(f"Line {lineno}: weight '{parts[1]}' is not a number (kg)") from err
            if not 0.3 <= weight <= 20:
                raise CatParseError(f"Line {lineno}: weight {weight} kg looks wrong")
        desc = parts[2] if len(parts) > 2 else ""
        entities: list[str] = []
        if len(parts) > 3 and parts[3]:
            entities = [e.strip() for e in parts[3].split(",") if e.strip()]
            for ent in entities:
                if "." not in ent:
                    raise CatParseError(f"Line {lineno}: '{ent}' is not an entity id")
        cats.append(CatProfile(name, weight, desc, entities))
    return cats


_TO_GRAMS = {"g": 1.0, "kg": 1000.0, "lb": 453.592, "lbs": 453.592, "oz": 28.3495, "mg": 0.001}


def to_grams(value: float, unit: str | None) -> float:
    """Convert a weight to grams. Without a unit, guess (cats are > 100 g)."""
    if unit:
        factor = _TO_GRAMS.get(unit.strip().lower())
        if factor is not None:
            return value * factor
    return value if value > 100 else value * 1000.0


def identify_by_weight(
    weight_kg: float, references: dict[str, float], tolerance_kg: float
) -> tuple[str | None, bool]:
    """Return (cat, ambiguous). cat is None when nothing is within tolerance."""
    if not references:
        return None, False
    ranked = sorted(references.items(), key=lambda kv: abs(kv[1] - weight_kg))
    best, best_ref = ranked[0]
    if abs(best_ref - weight_kg) > tolerance_kg:
        return None, False
    if len(ranked) > 1:
        second, second_ref = ranked[1]
        if (
            abs(second_ref - weight_kg) <= tolerance_kg
            and abs(abs(second_ref - weight_kg) - abs(best_ref - weight_kg)) < 0.15
        ):
            return best, True
    return best, False


def median(values: list[float]) -> float:
    vals = sorted(values)
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2


class CameraMotion:
    """Background-subtraction presence detector working on JPEG snapshots.

    It is deliberately simple: an occupancy sensor (Frigate, mmWave, the litter
    box's own sensor) is more reliable, so this is only the fallback.
    """

    SIZE = (80, 60)
    PIXEL_DELTA = 30  # grey levels
    STILL_FRACTION = 0.004
    STILL_SECONDS = 120  # unchanged scene for this long => scene change, not a cat

    def __init__(self, sensitivity_pct: float) -> None:
        self.threshold = max(0.5, float(sensitivity_pct)) / 100.0
        self._bg: Image.Image | None = None
        self._prev: Image.Image | None = None
        self._present = False
        self._still_since: float | None = None
        self.still_began: float | None = None
        self.last_fraction = 0.0

    @classmethod
    def _prepare(cls, data: bytes) -> Image.Image:
        with Image.open(io.BytesIO(data)) as img:
            small = img.convert("L").resize(cls.SIZE)
        small = small.filter(ImageFilter.GaussianBlur(1))
        # Remove global brightness so lights/IR switching are ignored.
        mean = ImageStat.Stat(small).mean[0]
        shift = 128 - mean
        return small.point(lambda p: max(0, min(255, int(p + shift))))

    @classmethod
    def _fraction(cls, a: Image.Image, b: Image.Image) -> float:
        hist = ImageChops.difference(a, b).histogram()
        total = cls.SIZE[0] * cls.SIZE[1]
        return sum(hist[cls.PIXEL_DELTA :]) / total

    def rebase(self) -> None:
        """Forget the background; the next frame becomes the new empty box."""
        self._bg = None
        self._present = False
        self._still_since = None

    def process(self, data: bytes, now: float | None = None) -> bool:
        """Feed one snapshot, return True while something is in the box."""
        now = time.monotonic() if now is None else now
        frame = self._prepare(data)
        if self._bg is None:
            self._bg = frame
            self._prev = frame
            self._present = False
            self.last_fraction = 0.0
            return False

        frac = self._fraction(frame, self._bg)
        moved = self._fraction(frame, self._prev) if self._prev is not None else 1.0
        self._prev = frame
        self.last_fraction = frac
        present = frac >= self.threshold

        if present:
            if moved < self.STILL_FRACTION:
                if self._still_since is None:
                    self._still_since = now
                elif now - self._still_since > self.STILL_SECONDS:
                    # Nothing alive keeps the scene perfectly still for this long:
                    # the cat left but the litter looks different, the box was
                    # moved, litter topped up, etc. Report when stillness began
                    # so the visit end can be back-dated.
                    self.still_began = self._still_since
                    self._bg = frame
                    self._still_since = None
                    present = False
            else:
                self._still_since = None
        else:
            self._still_since = None
            # Slowly follow gradual light changes while the box is empty.
            self._bg = Image.blend(self._bg, frame, 0.1)

        if self._present and not present:
            # Cat just left: absorb the disturbed litter into the background.
            self._bg = frame
        self._present = present
        return present
