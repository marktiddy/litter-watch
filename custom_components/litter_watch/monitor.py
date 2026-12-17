"""The visit engine: detects visits, identifies cats, analyses litter, raises alerts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from pathlib import Path
import shutil
import time
from typing import Any
import uuid

from homeassistant.components import camera, persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util, slugify

from .const import (
    ALERT_DAILY,
    ALERT_FREQUENT,
    ALERT_LONG_VISIT,
    ALERT_NO_BUSINESS,
    ALERT_NO_VISIT,
    ALERT_STOOL,
    CONF_AI_IDENTIFY,
    CONF_AI_STOOL,
    CONF_AI_VERIFY,
    CONF_ANALYSIS_DELAY,
    CONF_CAMERA,
    CONF_CAMERA_MOTION,
    CONF_CATS,
    CONF_FREQ_COUNT,
    CONF_FREQ_WINDOW,
    CONF_ID_PRIORITY,
    CONF_LONG_VISIT,
    CONF_MAX_CAT_WEIGHT,
    CONF_MAX_DAILY,
    CONF_MIN_CAT_WEIGHT,
    CONF_MIN_VISIT,
    CONF_NAME,
    CONF_NO_BUSINESS_COUNT,
    CONF_NO_VISIT_HOURS,
    CONF_NOTIFY,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    CONF_POLL_INTERVAL,
    CONF_POPUR_DEVICE,
    CONF_PRESENCE,
    CONF_PRESENCE_OFF_DELAY,
    CONF_RETENTION,
    CONF_SENSITIVITY,
    CONF_WEIGHT_ENABLED,
    CONF_WEIGHT_ENTITY,
    CONF_WEIGHT_MODE,
    CONF_WEIGHT_TOLERANCE,
    DEFAULTS,
    DOMAIN,
    EVENT_ALERT,
    AI_SNAPSHOT_TIMES,
    EVENT_VISIT,
    HISTORY_DAYS,
    ID_AI,
    ID_LITTER_BOX,
    REFERENCE_FOLDER,
    STORAGE_VERSION,
    UNKNOWN_CAT,
    WEIGHT_MODE_CAT,
    WEIGHT_MODE_SCALE,
)
from . import popur
from .helpers import (
    CameraMotion,
    CatParseError,
    CatProfile,
    identify_by_weight,
    median,
    parse_cats,
    to_grams,
)
from .ollama import STOOL_PROMPT, STOOL_SCHEMA, OllamaClient, OllamaError, cat_prompt, shrink_jpeg

_LOGGER = logging.getLogger(__name__)

SOURCE_SENSOR = "sensor"
SOURCE_WEIGHT = "weight"
SOURCE_CAMERA = "camera"
SOURCE_NONE = "none"

CAT_SNAPSHOT_DELAY = 4  # seconds after a visit starts
MAX_VISIT_SECONDS = 30 * 60  # longer than this is a stuck sensor / scene change
ATTRIBUTION_WINDOW = timedelta(minutes=15)  # late weight / per-cat reports
WEIGHT_OFF_DELAY = 5
BAD_STATES = (None, STATE_UNKNOWN, STATE_UNAVAILABLE, "")


@dataclass
class ActiveVisit:
    """A visit in progress."""

    id: str
    start: datetime
    baseline_before_g: float | None = None
    cat_readings: list[float] = field(default_factory=list)
    cat_image: bytes | None = None
    cat_tasks: list[asyncio.Task] = field(default_factory=list)
    verified: bool | None = None
    ai_votes: list[tuple[str, str]] = field(default_factory=list)  # (name, confidence)

    @property
    def ai_cat(self) -> str | None:
        """Majority of the confident AI answers; None when unsure or split."""
        weights = {"high": 2.0, "medium": 1.0}
        score: dict[str, float] = {}
        for name, conf in self.ai_votes:
            if conf in weights:
                score[name] = score.get(name, 0.0) + weights[conf]
        if not score:
            return None
        ranked = sorted(score.items(), key=lambda kv: kv[1], reverse=True)
        if len(ranked) > 1 and ranked[1][1] >= ranked[0][1] * 0.67:
            return None  # the snapshots disagree
        return ranked[0][0]
    device_cat: str | None = None
    device_weight_kg: float | None = None
    timers: list[CALLBACK_TYPE] = field(default_factory=list)
    aborted: str | None = None
    business: bool | None = None
    box_duration_s: float | None = None
    box_record_time: str | None = None

    def cancel_timers(self) -> None:
        for cancel in self.timers:
            cancel()
        self.timers.clear()


class LitterMonitor:
    """One litter box."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.cfg: dict[str, Any] = {**DEFAULTS, **entry.data, **entry.options}
        self.name: str = self.cfg.get(CONF_NAME) or entry.title
        try:
            self.cats: list[CatProfile] = parse_cats(self.cfg.get(CONF_CATS))
        except CatParseError as err:
            _LOGGER.error("Invalid cat list for %s: %s", self.name, err)
            self.cats = []

        # Optional link to a Popur S7 (popur_s7 integration)
        self.popur: popur.PopurLink | None = None
        popur_device = self.cfg.get(CONF_POPUR_DEVICE) or popur.device_for_entity(hass, self.cfg.get(CONF_PRESENCE))
        if popur_device:
            self.popur = popur.resolve(hass, popur_device)
            if self.popur is None:
                _LOGGER.warning("%s: linked Popur device %s not found", self.name, popur_device)
        if self.popur:
            for pet_name, event_entity in self.popur.pets.items():
                cat = next((c for c in self.cats if c.name.lower() == pet_name.lower()), None)
                if cat is None:
                    self.cats.append(CatProfile(pet_name, entities=[event_entity]))
                elif event_entity not in cat.entities:
                    cat.entities.append(event_entity)
        self.cat_names = [c.name for c in self.cats]
        self.presence_entity: str | None = self.cfg.get(CONF_PRESENCE) or (self.popur and self.popur.presence) or None
        self.box_cleaning = False
        self._clean_wake = asyncio.Event()
        self._last_outcome: tuple[float, bool] | None = None

        self._store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.visits: list[dict[str, Any]] = []
        self.alerts: list[dict[str, Any]] = []
        self.last_stool: dict[str, Any] | None = None

        self.monitoring = True
        self.paused_until: datetime | None = None
        self._active: ActiveVisit | None = None
        self._pending_end: datetime | None = None
        self._end_timer: CALLBACK_TYPE | None = None
        self._pause_timer: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []

        self.last_cat_image: bytes | None = None
        self.last_cat_image_time: datetime | None = None
        self.last_litter_image: bytes | None = None
        self.last_litter_image_time: datetime | None = None
        self.discarded = 0
        self.last_discard_reason: str | None = None
        self.last_ai_error: str | None = None

        # weight
        self.weight_entity: str | None = self.cfg.get(CONF_WEIGHT_ENTITY)
        self.weight_mode: str = self.cfg.get(CONF_WEIGHT_MODE)
        if self.cfg.get(CONF_WEIGHT_ENABLED) and not self.weight_entity and self.popur and self.popur.cat_weight:
            self.weight_entity, self.weight_mode = self.popur.cat_weight, WEIGHT_MODE_CAT
        self.weight_enabled = bool(self.cfg.get(CONF_WEIGHT_ENABLED) and self.weight_entity)
        self.baseline_g: float | None = None
        self.current_weight_g: float | None = None

        # presence source, in order of reliability
        if self.presence_entity:
            self.presence_source = SOURCE_SENSOR
        elif self.weight_enabled and self.weight_mode == WEIGHT_MODE_SCALE:
            self.presence_source = SOURCE_WEIGHT
        elif self.cfg.get(CONF_CAMERA_MOTION):
            self.presence_source = SOURCE_CAMERA
        else:
            self.presence_source = SOURCE_NONE
        self._motion: CameraMotion | None = (
            CameraMotion(self.cfg[CONF_SENSITIVITY]) if self.presence_source == SOURCE_CAMERA else None
        )

        self.ollama: OllamaClient | None = None
        if self.cfg.get(CONF_OLLAMA_URL):
            self.ollama = OllamaClient(
                async_get_clientsession(hass), self.cfg[CONF_OLLAMA_URL], self.cfg[CONF_OLLAMA_MODEL]
            )

    # ------------------------------------------------------------------ setup
    async def async_start(self) -> None:
        data = await self._store.async_load() or {}
        self.visits = data.get("visits", [])
        self.alerts = data.get("alerts", [])
        self.last_stool = data.get("last_stool")
        self.baseline_g = data.get("baseline_g")
        self._prune()

        hass = self.hass
        if self.presence_entity:
            self._unsubs.append(
                async_track_state_change_event(hass, [self.presence_entity], self._on_presence_event)
            )
        if self.popur and self.popur.cleaning:
            self._unsubs.append(async_track_state_change_event(hass, [self.popur.cleaning], self._on_cleaning_event))
        if self.popur and self.popur.outcome:
            self._unsubs.append(async_track_state_change_event(hass, [self.popur.outcome], self._on_outcome_event))
        if self.weight_enabled:
            self._unsubs.append(
                async_track_state_change_event(hass, [self.weight_entity], self._on_weight_event)
            )
            if self.weight_mode == WEIGHT_MODE_SCALE:
                state = hass.states.get(self.weight_entity)
                grams = self._state_grams(state)
                if grams is not None:
                    self.current_weight_g = grams
                    if self.baseline_g is None:
                        self.baseline_g = grams
        cat_entities = [e for c in self.cats for e in c.entities]
        if cat_entities:
            self._unsubs.append(async_track_state_change_event(hass, cat_entities, self._on_cat_entity_event))
        if self._motion is not None:
            self.entry.async_create_background_task(hass, self._camera_loop(), f"{DOMAIN} camera loop")
        self._unsubs.append(async_track_time_change(hass, self._on_midnight, hour=0, minute=0, second=5))
        self._unsubs.append(async_track_time_change(hass, self._on_cleanup, hour=3, minute=17, second=0))
        self._unsubs.append(async_track_time_interval(hass, self._on_hourly, timedelta(hours=1)))

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._end_timer:
            self._end_timer()
        if self._pause_timer:
            self._pause_timer()
        if self._active:
            self._active.cancel_timers()
        await self._store.async_save(self._data())

    # ------------------------------------------------------------- listeners
    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)

        @callback
        def remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return remove

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
        return self.entry.async_create_background_task(self.hass, coro, f"{DOMAIN} {name}")

    # --------------------------------------------------------------- storage
    def _data(self) -> dict[str, Any]:
        return {
            "visits": self.visits,
            "alerts": self.alerts,
            "last_stool": self.last_stool,
            "baseline_g": self.baseline_g,
        }

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data, 5)

    def _prune(self) -> None:
        cutoff = time.time() - HISTORY_DAYS * 86400
        self.visits = [v for v in self.visits if v.get("start_ts", 0) >= cutoff]
        alert_cutoff = time.time() - 30 * 86400
        self.alerts = [a for a in self.alerts if a.get("ts", 0) >= alert_cutoff][-200:]

    # ------------------------------------------------------------ properties
    @property
    def is_monitoring(self) -> bool:
        if not self.monitoring:
            return False
        return self.paused_until is None or dt_util.utcnow() >= self.paused_until

    @property
    def occupied(self) -> bool:
        return self._active is not None

    @property
    def active_alerts(self) -> list[dict[str, Any]]:
        return [a for a in self.alerts if not a.get("acknowledged")]

    @property
    def ai_enabled(self) -> bool:
        return self.ollama is not None

    @property
    def current_visit_start(self) -> datetime | None:
        return self._active.start if self._active else None

    # --------------------------------------------------------------- stats
    def visits_since(self, since: datetime, cat: str | None = None) -> list[dict[str, Any]]:
        ts = since.timestamp()
        return [v for v in self.visits if v["start_ts"] >= ts and (cat is None or v.get("cat") == cat)]

    def visits_today(self, cat: str | None = None) -> int:
        return len(self.visits_since(dt_util.start_of_local_day(), cat))

    def minutes_today(self, cat: str | None = None) -> float:
        total = sum(v.get("duration_s") or 0 for v in self.visits_since(dt_util.start_of_local_day(), cat))
        return round(total / 60, 1)

    def avg_daily_visits(self, cat: str | None = None, days: int = 7) -> float | None:
        today = dt_util.start_of_local_day()
        start = today - timedelta(days=days)
        if not self.visits or self.visits[0]["start_ts"] > start.timestamp() + 86400:
            # Less than a full week of history: average over the days we have.
            if not self.visits:
                return None
            first = dt_util.as_local(dt_util.utc_from_timestamp(self.visits[0]["start_ts"]))
            days = max(1, (today - dt_util.start_of_local_day(first)).days)
            start = today - timedelta(days=days)
        count = len([v for v in self.visits_since(start, cat) if v["start_ts"] < today.timestamp()])
        return round(count / days, 1)

    def last_visit(self, cat: str | None = None) -> dict[str, Any] | None:
        for visit in reversed(self.visits):
            if cat is None or visit.get("cat") == cat:
                return visit
        return None

    def last_weight(self, cat: str) -> float | None:
        for visit in reversed(self.visits):
            if visit.get("cat") == cat and visit.get("weight_kg"):
                return visit["weight_kg"]
        return None

    def weight_references(self) -> dict[str, float]:
        """Reference weight per cat: recent measurements, else configured."""
        refs: dict[str, float] = {}
        for cat in self.cats:
            measured = [
                v["weight_kg"]
                for v in self.visits
                if v.get("cat") == cat.name and v.get("weight_kg") and v.get("cat_source") in ("ai", "manual", "device")
            ][-10:]
            if len(measured) >= 3:
                refs[cat.name] = median(measured)
            elif cat.weight_kg:
                refs[cat.name] = cat.weight_kg
        return refs

    # -------------------------------------------------------- presence input
    @callback
    def _on_presence_event(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if new is None or new.state in BAD_STATES:
            return
        self._raw_presence(new.state == STATE_ON, self.cfg[CONF_PRESENCE_OFF_DELAY])

    @callback
    def _raw_presence(self, present: bool, off_delay: float, at: datetime | None = None) -> None:
        if present:
            if self._end_timer:
                self._end_timer()
                self._end_timer = None
                self._pending_end = None
            if self._active is None and self.is_monitoring:
                if self.box_cleaning and self.presence_source in (SOURCE_CAMERA, SOURCE_WEIGHT):
                    return  # the rotating drum, not a cat
                self._start_visit()
            return
        if self._active is None or self._end_timer is not None:
            return
        self._pending_end = at or dt_util.utcnow()
        if off_delay <= 0:
            self._end_visit()
        else:
            self._end_timer = async_call_later(self.hass, off_delay, self._end_timer_fired)

    @callback
    def _end_timer_fired(self, _now: datetime) -> None:
        self._end_timer = None
        self._end_visit()

    @callback
    def _start_visit(self) -> None:
        av = ActiveVisit(id=uuid.uuid4().hex[:12], start=dt_util.utcnow(), baseline_before_g=self.baseline_g)
        self._active = av
        _LOGGER.debug("%s: visit %s started", self.name, av.id)

        @callback
        def snap(_now: datetime) -> None:
            if self._active is av:
                first = not av.cat_tasks
                av.cat_tasks.append(self._spawn(self._capture_cat(av, first), "cat snapshot"))

        @callback
        def long_visit(_now: datetime) -> None:
            if self._active is av:
                cat = av.device_cat or av.ai_cat or (self.cat_names[0] if len(self.cats) == 1 else UNKNOWN_CAT)
                minutes = self.cfg[CONF_LONG_VISIT]
                self._alert(
                    ALERT_LONG_VISIT,
                    cat,
                    f"{cat if cat != UNKNOWN_CAT else 'A cat'} has been in {self.name} for over "
                    f"{minutes:g} minutes. Straining can mean a urinary blockage, which is an emergency.",
                )

        @callback
        def too_long(_now: datetime) -> None:
            if self._active is av:
                av.aborted = "visit longer than 30 minutes (stuck sensor or scene change)"
                if self.weight_mode == WEIGHT_MODE_SCALE and self.current_weight_g is not None:
                    self.baseline_g = self.current_weight_g
                if self._motion:
                    self._motion.rebase()
                self._pending_end = dt_util.utcnow()
                self._end_visit()

        # Several looks at the cat: one blurry or half-in-frame shot must not decide who it is.
        for delay in AI_SNAPSHOT_TIMES if self._ai_identify_enabled else (CAT_SNAPSHOT_DELAY,):
            av.timers.append(async_call_later(self.hass, delay, snap))
        if self.cfg[CONF_LONG_VISIT]:
            av.timers.append(async_call_later(self.hass, float(self.cfg[CONF_LONG_VISIT]) * 60, long_visit))
        av.timers.append(async_call_later(self.hass, MAX_VISIT_SECONDS, too_long))
        self._notify()

    @callback
    def _end_visit(self) -> None:
        av = self._active
        if av is None:
            return
        self._active = None
        end = self._pending_end or dt_util.utcnow()
        self._pending_end = None
        av.cancel_timers()
        self._notify()
        self._spawn(self._finish_visit(av, end), "finish visit")

    @callback
    def _discard_active(self, reason: str) -> None:
        if self._active is None:
            return
        self._active.cancel_timers()
        self._active = None
        if self._end_timer:
            self._end_timer()
            self._end_timer = None
        self._pending_end = None
        self._discard(reason)
        self._notify()

    def _discard(self, reason: str) -> None:
        self.discarded += 1
        self.last_discard_reason = reason
        _LOGGER.debug("%s: visit discarded: %s", self.name, reason)

    # ------------------------------------------------------------ the visit
    async def _snapshot(self) -> bytes | None:
        try:
            image = await camera.async_get_image(self.hass, self.cfg[CONF_CAMERA], timeout=15)
        except (HomeAssistantError, TimeoutError) as err:
            _LOGGER.debug("Snapshot from %s failed: %s", self.cfg[CONF_CAMERA], err)
            return None
        return image.content

    @property
    def _ai_identify_enabled(self) -> bool:
        return self.ollama is not None and bool(self.cfg[CONF_AI_IDENTIFY]) and len(self.cats) > 1

    def _load_references(self) -> list[tuple[str, bytes]]:
        """Reference photos: <media>/litter_watch/reference/<cat>.jpg (executor)."""
        local = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        folder = Path(local) / DOMAIN / REFERENCE_FOLDER
        refs: list[tuple[str, bytes]] = []
        if not folder.is_dir():
            return refs
        files = {p.stem.lower(): p for p in folder.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")}
        for name in self.cat_names:
            path = files.get(name.lower()) or files.get(slugify(name))
            if path is not None:
                try:
                    refs.append((name, shrink_jpeg(path.read_bytes(), 512)))
                except OSError as err:
                    _LOGGER.warning("Cannot read reference photo %s: %s", path, err)
        return refs

    async def _capture_cat(self, av: ActiveVisit, first: bool = True) -> None:
        img = await self._snapshot()
        if img is None:
            return
        if first or av.cat_image is None:
            av.cat_image = img
        self.last_cat_image = img
        self.last_cat_image_time = dt_util.utcnow()
        self._notify()
        if self.ollama is None:
            return
        verify = bool(self.cfg[CONF_AI_VERIFY]) and first
        identify = self._ai_identify_enabled
        if not verify and not identify:
            return
        refs: list[tuple[str, bytes]] = []
        try:
            if identify:
                refs = await self.hass.async_add_executor_job(self._load_references)
            small = await self.hass.async_add_executor_job(shrink_jpeg, img)
            prompt, schema = cat_prompt([(c.name, c.description) for c in self.cats], [n for n, _ in refs])
            result = await self.ollama.ask_json(prompt, [*(b for _, b in refs), small], schema)
        except (OllamaError, OSError) as err:
            self.last_ai_error = str(err)
            _LOGGER.warning("%s: cat check failed: %s", self.name, err)
            return
        self.last_ai_error = None
        if verify:
            av.verified = bool(result.get("cat_present"))
        name = result.get("cat_name")
        if identify and name in self.cat_names and result.get("cat_present", True):
            av.ai_votes.append((name, str(result.get("confidence", "medium"))))

    async def _finish_visit(self, av: ActiveVisit, end: datetime) -> None:
        duration = max(0.0, (end - av.start).total_seconds())
        if av.cat_tasks:
            await asyncio.wait(set(av.cat_tasks), timeout=300)
        if av.aborted:
            self._discard(av.aborted)
            return
        if duration < self.cfg[CONF_MIN_VISIT] and av.device_cat is None:
            self._discard(f"too short ({duration:.0f}s)")
            return
        if av.verified is False and av.device_cat is None:
            self._discard("AI saw no cat")
            return

        weight_kg = av.device_weight_kg
        if weight_kg is None and av.cat_readings and av.baseline_before_g is not None:
            weight_kg = round((median(av.cat_readings) - av.baseline_before_g) / 1000, 2)
            if weight_kg > self.cfg[CONF_MAX_CAT_WEIGHT]:
                self._discard(f"too heavy for a cat ({weight_kg} kg)")
                return

        record: dict[str, Any] = {
            "id": av.id,
            "start": av.start.isoformat(),
            "start_ts": av.start.timestamp(),
            "end": end.isoformat(),
            "duration_s": round(duration, 1),
            "cat": UNKNOWN_CAT,
            "cat_source": None,
            "weight_kg": weight_kg,
            "deposit_g": None,
            "stool": None,
            "cat_snapshot": None,
            "litter_snapshot": None,
            "business": av.business,
            "box_duration_s": av.box_duration_s,
            "box_record_time": av.box_record_time,
            "ai_cat": av.ai_cat,
            "ai_votes": [f"{n} ({c})" for n, c in av.ai_votes],
            "box_cat": av.device_cat,
        }
        if record["business"] is None:
            record["business"] = self._take_outcome(av.start.timestamp())
        self._identify(record, av.device_cat, av.ai_cat)
        if av.cat_image:
            record["cat_snapshot"] = await self._save_image(av.cat_image, record, "cat")
        self.visits.append(record)
        self._prune()
        self._save()
        self._notify()
        self._check_frequency(record)
        self._check_no_business(record["cat"])

        # ---- after the cat has walked away: weight settles, litter photo.
        # A self-cleaning box that starts raking cuts the wait short so the
        # photo is taken before the evidence disappears.
        wake = self._clean_wake
        if not self.box_cleaning:
            try:
                async with asyncio.timeout(float(self.cfg[CONF_ANALYSIS_DELAY])):
                    await wake.wait()
            except TimeoutError:
                pass
        waited = 0
        while self.occupied and not self.box_cleaning and waited < 600:
            await asyncio.sleep(5)
            waited += 5

        if (
            self.weight_enabled
            and self.weight_mode == WEIGHT_MODE_SCALE
            and av.baseline_before_g is not None
            and self.current_weight_g is not None
            and not self.occupied
        ):
            record["deposit_g"] = round(self.current_weight_g - av.baseline_before_g)
            if self.current_weight_g - av.baseline_before_g < self.cfg[CONF_MIN_CAT_WEIGHT] * 1000:
                self.baseline_g = self.current_weight_g  # litter + whatever was left behind

        await self._analyze_litter(record)
        self._save()
        self._notify()
        self.hass.bus.async_fire(EVENT_VISIT, {"entry_id": self.entry.entry_id, "box": self.name, **record})

    def _identify(self, record: dict[str, Any], device_cat: str | None, ai_cat: str | None) -> None:
        """Pick the cat, trusting the sources in the order the user chose."""
        if record.get("cat_source") == "manual":
            return  # corrected by hand
        by_weight = None
        if record.get("weight_kg"):
            cat, ambiguous = identify_by_weight(
                record["weight_kg"], self.weight_references(), self.cfg[CONF_WEIGHT_TOLERANCE]
            )
            if cat and not ambiguous:
                by_weight = cat
        candidates = {"ai": ai_cat, "device": device_cat, "weight": by_weight}
        priority = self.cfg.get(CONF_ID_PRIORITY, ID_AI)
        if priority == ID_AI:
            order = ("ai", "device", "weight")
        elif priority == ID_LITTER_BOX:
            order = ("device", "weight", "ai")
        else:
            order = ("weight", "device", "ai")
        for source in order:
            if candidates[source]:
                record["cat"], record["cat_source"] = candidates[source], source
                return
        if len(self.cats) == 1:
            record["cat"], record["cat_source"] = self.cat_names[0], "single"
        else:
            record["cat"], record["cat_source"] = UNKNOWN_CAT, None

    async def _analyze_litter(self, record: dict[str, Any] | None) -> dict[str, Any] | None:
        img = await self._snapshot()
        if img is None:
            return None
        self.last_litter_image = img
        self.last_litter_image_time = dt_util.utcnow()
        url = await self._save_image(img, record, "litter")
        if record is not None:
            record["litter_snapshot"] = url
        self._notify()
        if self.ollama is None or not self.cfg[CONF_AI_STOOL]:
            return None
        try:
            small = await self.hass.async_add_executor_job(shrink_jpeg, img)
            result = await self.ollama.ask_json(STOOL_PROMPT, small, STOOL_SCHEMA)
        except (OllamaError, OSError) as err:
            self.last_ai_error = str(err)
            _LOGGER.warning("%s: litter analysis failed: %s", self.name, err)
            return None
        self.last_ai_error = None
        state = result.get("consistency") or "unknown"
        if result.get("blood_visible"):
            state = "blood"
        stool = {
            "state": state,
            "abnormal": bool(result.get("abnormal")) or state in ("diarrhea", "blood", "hard_pellets"),
            "stool_visible": bool(result.get("stool_visible")),
            "urine_visible": bool(result.get("urine_clump_visible")),
            "notes": str(result.get("notes", ""))[:300],
        }
        self.last_stool = {
            **stool,
            "time": dt_util.utcnow().isoformat(),
            "visit_id": record["id"] if record else None,
            "cat": record["cat"] if record else None,
            "image": url,
        }
        if record is not None:
            record["stool"] = stool
            if stool["abnormal"]:
                who = record["cat"] if record["cat"] != UNKNOWN_CAT else "A cat"
                self._alert(
                    ALERT_STOOL,
                    record["cat"],
                    f"{who} left something unusual in {self.name}: {stool['state'].replace('_', ' ')}. "
                    f"{stool['notes']}",
                    visit_id=record["id"],
                    image=url,
                )
        return stool

    async def _save_image(self, data: bytes, record: dict[str, Any] | None, kind: str) -> str | None:
        local = self.hass.config.media_dirs.get("local")
        base = Path(local) if local else Path(self.hass.config.path("media"))
        now = dt_util.now()
        rel = Path(DOMAIN) / slugify(self.name) / now.strftime("%Y-%m-%d")
        vid = record["id"] if record else "manual"
        fname = f"{now.strftime('%H%M%S')}_{vid}_{kind}.jpg"

        def write() -> None:
            folder = base / rel
            folder.mkdir(parents=True, exist_ok=True)
            (folder / fname).write_bytes(data)

        try:
            await self.hass.async_add_executor_job(write)
        except OSError as err:
            _LOGGER.warning("Could not save snapshot: %s", err)
            return None
        return f"/media/local/{rel.as_posix()}/{fname}" if local else str(base / rel / fname)

    # ------------------------------------------------------------- weight
    def _state_grams(self, state) -> float | None:
        if state is None or state.state in BAD_STATES:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        return to_grams(value, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))

    @callback
    def _on_weight_event(self, event: Event[EventStateChangedData]) -> None:
        old = event.data["old_state"]
        grams = self._state_grams(event.data["new_state"])
        if grams is None:
            return
        if self.weight_mode == WEIGHT_MODE_SCALE:
            self._scale_reading(grams)
        elif old is not None and old.state not in BAD_STATES:
            # Device reports the cat's weight after each visit (Popur S7 etc.).
            self._device_report(None, grams / 1000)

    @callback
    def _scale_reading(self, grams: float) -> None:
        self.current_weight_g = grams
        if self.baseline_g is None:
            self.baseline_g = grams
            self._save()
            self._notify()
            return
        above = grams - self.baseline_g >= self.cfg[CONF_MIN_CAT_WEIGHT] * 1000
        if self._active is not None and above:
            self._active.cat_readings.append(grams)
        if self.presence_source == SOURCE_WEIGHT:
            self._raw_presence(above, WEIGHT_OFF_DELAY)
        if not above and self._active is None:
            # Box is empty: follow the litter weight (scooping, top-ups, drying).
            if abs(grams - self.baseline_g) >= 1:
                self.baseline_g = grams
                self._save()
        self._notify()

    @callback
    def _on_cat_entity_event(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        entity_id = event.data["entity_id"]
        if old is None or new is None or new.state in BAD_STATES or old.state == new.state:
            return
        cat = next((c.name for c in self.cats if entity_id in c.entities), None)
        if cat is None:
            return
        if entity_id.startswith("event."):
            # Event entities start out 'unknown'; only 'unavailable' is a reconnect.
            if old.state == STATE_UNAVAILABLE:
                return
            attrs = new.attributes
            kg = None
            try:
                if attrs.get("weight_g") is not None:
                    kg = round(float(attrs["weight_g"]) / 1000, 2)
                elif attrs.get("weight_kg") is not None:
                    kg = round(float(attrs["weight_kg"]), 2)
            except (TypeError, ValueError):
                kg = None
            duration = attrs.get("duration_s")
            self._device_report(
                cat,
                kg,
                box_duration=float(duration) if isinstance(duration, (int, float)) else None,
                record_time=attrs.get("record_time"),
            )
            return
        if old.state in BAD_STATES:
            return
        kg = None
        unit = (new.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or "").lower()
        if unit in ("g", "kg", "lb", "lbs", "oz"):
            grams = self._state_grams(new)
            kg = round(grams / 1000, 2) if grams else None
        self._device_report(cat, kg)

    @callback
    def _device_report(
        self,
        cat: str | None,
        kg: float | None,
        box_duration: float | None = None,
        record_time: str | None = None,
    ) -> None:
        """The litter box itself reported a visit (cat and/or weight)."""
        if kg is not None and not (self.cfg[CONF_MIN_CAT_WEIGHT] <= kg <= self.cfg[CONF_MAX_CAT_WEIGHT]):
            kg = None
        rec_dt = dt_util.parse_datetime(record_time) if isinstance(record_time, str) else None
        if cat is None and kg is None:
            return
        if rec_dt is not None and any(v.get("box_record_time") == rec_dt.isoformat() for v in self.visits):
            return  # already counted (integration reload / reconnect)
        if self._active is not None and (rec_dt is None or rec_dt >= self._active.start - timedelta(minutes=2)):
            if cat:
                self._active.device_cat = cat
            if kg:
                self._active.device_weight_kg = kg
            if box_duration is not None:
                self._active.box_duration_s = box_duration
            if rec_dt is not None:
                self._active.box_record_time = rec_dt.isoformat()
            return

        target = None
        if rec_dt is not None:
            # The box says when the visit happened: pick the visit around that time.
            ts = rec_dt.timestamp()
            best = None
            for visit in self.visits[-50:]:
                if visit.get("box_record_time"):
                    continue
                if cat and visit.get("box_cat") and visit.get("box_cat") != cat:
                    continue
                end_ts = dt_util.parse_datetime(visit["end"]).timestamp() if visit.get("end") else visit["start_ts"]
                if visit["start_ts"] - 180 <= ts <= end_ts + 600:
                    dist = min(abs(ts - visit["start_ts"]), abs(ts - end_ts))
                    if best is None or dist < best[0]:
                        best = (dist, visit)
            target = best[1] if best else None
        # Otherwise attach to a recent visit that has not been attributed yet.
        cutoff = (dt_util.utcnow() - ATTRIBUTION_WINDOW).timestamp()
        for visit in reversed(self.visits) if target is None and rec_dt is None else ():
            if visit["start_ts"] < cutoff - 1800:
                break
            end_ts = dt_util.parse_datetime(visit["end"]).timestamp() if visit.get("end") else visit["start_ts"]
            if end_ts < cutoff:
                break
            if cat and visit.get("box_cat") and visit.get("box_cat") != cat:
                continue
            if not cat and visit.get("weight_kg"):
                continue
            target = visit
            break

        if target is None:
            if not self.is_monitoring:
                return
            now = rec_dt or dt_util.utcnow()
            target = {
                "id": uuid.uuid4().hex[:12],
                "start": now.isoformat(),
                "start_ts": now.timestamp(),
                "end": now.isoformat(),
                "duration_s": None,
                "cat": UNKNOWN_CAT,
                "cat_source": None,
                "weight_kg": kg,
                "deposit_g": None,
                "stool": None,
                "cat_snapshot": None,
                "litter_snapshot": None,
                "detected_by": "litter_box",
                "business": self._take_outcome(now.timestamp()),
                "box_duration_s": box_duration,
                "box_record_time": rec_dt.isoformat() if rec_dt else None,
                "box_cat": cat,
                "ai_cat": None,
            }
            if box_duration:
                target["duration_s"] = box_duration
                target["end"] = (now + timedelta(seconds=box_duration)).isoformat()
            self._identify(target, cat, None)
            self.visits.append(target)
            self.visits.sort(key=lambda v: v["start_ts"])
            self._check_frequency(target)
            self._check_no_business(target["cat"])
        else:
            if box_duration is not None:
                target["box_duration_s"] = box_duration
                if not target.get("duration_s"):
                    target["duration_s"] = box_duration
            if rec_dt is not None:
                target["box_record_time"] = rec_dt.isoformat()
            if kg:
                target["weight_kg"] = kg
            if cat:
                target["box_cat"] = cat
            previous = target.get("cat")
            self._identify(target, target.get("box_cat"), target.get("ai_cat"))
            if previous != target["cat"]:
                self._check_no_business(target["cat"])
        self._save()
        self._notify()

    # ------------------------------------------------------------- camera
    async def _camera_loop(self) -> None:
        assert self._motion is not None
        interval = max(1.0, float(self.cfg[CONF_POLL_INTERVAL]))
        was_monitoring = True
        while True:
            await asyncio.sleep(interval)
            if not self.is_monitoring or self.box_cleaning:
                was_monitoring = False
                continue
            if not was_monitoring:
                self._motion.rebase()
                was_monitoring = True
            img = await self._snapshot()
            if img is None:
                continue
            try:
                present = await self.hass.async_add_executor_job(self._motion.process, img)
            except (OSError, ValueError) as err:
                _LOGGER.debug("Motion analysis failed: %s", err)
                continue
            if self._motion.still_began is not None:
                ago = time.monotonic() - self._motion.still_began
                self._motion.still_began = None
                self._raw_presence(False, 0, at=dt_util.utcnow() - timedelta(seconds=ago))
                continue
            self._raw_presence(present, self.cfg[CONF_PRESENCE_OFF_DELAY])

    # ------------------------------------------------------- popur extras
    @callback
    def _on_cleaning_event(self, event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if new is None or new.state in BAD_STATES:
            return
        cleaning = new.state == STATE_ON
        if cleaning and not self.box_cleaning:
            # Take any pending litter photo now, before the rake reaches it.
            self._clean_wake.set()
            self._clean_wake = asyncio.Event()
        if not cleaning and self.box_cleaning and self._motion:
            self._motion.rebase()
        self.box_cleaning = cleaning
        self._notify()

    @callback
    def _on_outcome_event(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or new.state not in ("cat_left", "cat_done_business"):
            return
        if old is not None and old.state == new.state:
            return
        business = new.state == "cat_done_business"
        if self._active is not None:
            self._active.business = business
            return
        # Visit already closed: update the latest one without an outcome.
        cutoff = (dt_util.utcnow() - timedelta(minutes=10)).timestamp()
        for visit in reversed(self.visits):
            if visit["start_ts"] < cutoff:
                break
            if visit.get("business") is None:
                visit["business"] = business
                self._save()
                self._notify()
                self._check_no_business(visit["cat"])
                return
        self._last_outcome = (time.time(), business)

    def _take_outcome(self, visit_ts: float) -> bool | None:
        """Use an outcome that was reported before its visit was recorded."""
        if self._last_outcome and abs(self._last_outcome[0] - visit_ts) < 900:
            business = self._last_outcome[1]
            self._last_outcome = None
            return business
        return None

    @property
    def has_outcome(self) -> bool:
        return bool(self.popur and self.popur.outcome)

    def no_business_today(self, cat: str | None = None) -> int:
        return len([v for v in self.visits_since(dt_util.start_of_local_day(), cat) if v.get("business") is False])

    @callback
    def _check_no_business(self, cat: str) -> None:
        count = int(self.cfg[CONF_NO_BUSINESS_COUNT])
        if count <= 0:
            return
        window = timedelta(minutes=float(self.cfg[CONF_FREQ_WINDOW]))
        recent = [
            v
            for v in self.visits_since(dt_util.utcnow() - window, None if cat == UNKNOWN_CAT else cat)
            if v.get("business") is False
        ]
        if len(recent) >= count and not self._recent_alert(ALERT_NO_BUSINESS, cat, window):
            who = cat if cat != UNKNOWN_CAT else "A cat"
            self._alert(
                ALERT_NO_BUSINESS,
                cat,
                f"{who} went into {self.name} {len(recent)} times in {window.seconds // 60} minutes "
                "without producing anything. Repeated unproductive visits can mean a urinary "
                "blockage, which is an emergency, especially in male cats.",
            )

    # ------------------------------------------------------------- alerts
    def _recent_alert(self, kind: str, cat: str, within: timedelta) -> bool:
        cutoff = (dt_util.utcnow() - within).timestamp()
        return any(a["type"] == kind and a["cat"] == cat and a["ts"] >= cutoff for a in self.alerts)

    @callback
    def _check_frequency(self, record: dict[str, Any]) -> None:
        cat = record["cat"]
        window = timedelta(minutes=float(self.cfg[CONF_FREQ_WINDOW]))
        count = int(self.cfg[CONF_FREQ_COUNT])
        if count > 0:
            recent = self.visits_since(dt_util.utcnow() - window, None if cat == UNKNOWN_CAT else cat)
            if len(recent) >= count and not self._recent_alert(ALERT_FREQUENT, cat, window):
                who = cat if cat != UNKNOWN_CAT else "Your cats"
                self._alert(
                    ALERT_FREQUENT,
                    cat,
                    f"{who}: {len(recent)} litter box visits in the last {window.seconds // 60} minutes. "
                    "Frequent small visits can be a sign of cystitis or a blockage.",
                )
        max_daily = int(self.cfg[CONF_MAX_DAILY])
        if max_daily > 0 and cat != UNKNOWN_CAT:
            today = self.visits_today(cat)
            since_midnight = dt_util.utcnow() - dt_util.start_of_local_day()
            if today > max_daily and not self._recent_alert(ALERT_DAILY, cat, since_midnight):
                self._alert(ALERT_DAILY, cat, f"{cat} has used the litter box {today} times today.")

    @callback
    def _check_no_visits(self) -> None:
        hours = float(self.cfg[CONF_NO_VISIT_HOURS])
        if hours <= 0 or not self.is_monitoring or not self.visits:
            return
        now = dt_util.utcnow()
        for cat in self.cat_names or [UNKNOWN_CAT]:
            last = self.last_visit(None if cat == UNKNOWN_CAT and not self.cat_names else cat)
            if last is None:
                continue
            since = now - dt_util.utc_from_timestamp(last["start_ts"])
            if since > timedelta(hours=hours) and not self._recent_alert(ALERT_NO_VISIT, cat, since):
                who = cat if cat != UNKNOWN_CAT else "No cat"
                self._alert(
                    ALERT_NO_VISIT,
                    cat,
                    f"{who} has not used {self.name} for {since.total_seconds() / 3600:.0f} hours.",
                )

    @callback
    def _alert(
        self,
        kind: str,
        cat: str,
        message: str,
        visit_id: str | None = None,
        image: str | None = None,
    ) -> None:
        now = dt_util.utcnow()
        alert = {
            "id": uuid.uuid4().hex[:8],
            "time": now.isoformat(),
            "ts": now.timestamp(),
            "type": kind,
            "cat": cat,
            "message": message,
            "visit_id": visit_id,
            "image": image,
            "acknowledged": False,
        }
        self.alerts.append(alert)
        self._prune()
        self._save()
        self._notify()
        self.hass.bus.async_fire(EVENT_ALERT, {"entry_id": self.entry.entry_id, "box": self.name, **alert})
        _LOGGER.info("%s alert: %s", self.name, message)

        target = self.cfg.get(CONF_NOTIFY)
        if target:
            domain, _, service = target.partition(".")
            if not service:
                domain, service = "notify", target
            data: dict[str, Any] = {"title": f"🐾 {self.name}", "message": message}
            if image and image.startswith("/media/"):
                data["data"] = {"image": image}
            self._spawn(self._send_notification(domain, service, data), "notify")
        else:
            persistent_notification.async_create(
                self.hass, message, title=f"🐾 {self.name}", notification_id=f"{DOMAIN}_{alert['id']}"
            )

    async def _send_notification(self, domain: str, service: str, data: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("Notification via %s.%s failed: %s", domain, service, err)

    # --------------------------------------------------------- schedules
    @callback
    def _on_midnight(self, _now: datetime) -> None:
        self._notify()

    @callback
    def _on_hourly(self, _now: datetime) -> None:
        self._check_no_visits()

    @callback
    def _on_cleanup(self, _now: datetime) -> None:
        self._spawn(self._cleanup_snapshots(), "cleanup")

    async def _cleanup_snapshots(self) -> None:
        local = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        folder = Path(local) / DOMAIN / slugify(self.name)
        cutoff = (dt_util.now() - timedelta(days=int(self.cfg[CONF_RETENTION]))).strftime("%Y-%m-%d")

        def clean() -> None:
            if not folder.is_dir():
                return
            for child in folder.iterdir():
                if child.is_dir() and len(child.name) == 10 and child.name < cutoff:
                    shutil.rmtree(child, ignore_errors=True)

        await self.hass.async_add_executor_job(clean)

    # ------------------------------------------------------------ actions
    async def async_analyze_now(self) -> dict[str, Any] | None:
        return await self._analyze_litter(None)

    async def async_correct_visit(self, cat: str, visit_id: str | None = None, save_reference: bool = False) -> None:
        """Set the cat of a visit by hand (latest visit when no id)."""
        match = next((n for n in self.cat_names if n.lower() == cat.lower()), None)
        if match is None:
            raise HomeAssistantError(f"Unknown cat '{cat}'. Known cats: {', '.join(self.cat_names)}")
        visit = next((v for v in reversed(self.visits) if visit_id is None or v["id"] == visit_id), None)
        if visit is None:
            raise HomeAssistantError(f"No visit with id {visit_id}")
        visit["cat"], visit["cat_source"] = match, "manual"
        self._save()
        self._notify()
        if save_reference:
            await self.async_save_reference(match, visit.get("cat_snapshot"))

    async def async_save_reference(self, cat: str, snapshot_url: str | None = None) -> None:
        """Use a visit snapshot (or the last cat snapshot) as the cat's reference photo."""
        local = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        target = Path(local) / DOMAIN / REFERENCE_FOLDER / f"{slugify(cat)}.jpg"
        source: Path | None = None
        if snapshot_url and snapshot_url.startswith("/media/local/"):
            source = Path(local) / snapshot_url.removeprefix("/media/local/")
        data = self.last_cat_image if source is None else None

        def copy() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            if source is not None:
                shutil.copyfile(source, target)
            elif data is not None:
                target.write_bytes(data)
            else:
                raise FileNotFoundError("no snapshot to use")

        try:
            await self.hass.async_add_executor_job(copy)
        except OSError as err:
            raise HomeAssistantError(f"Could not save reference photo: {err}") from err

    @callback
    def acknowledge_alerts(self) -> None:
        for alert in self.alerts:
            alert["acknowledged"] = True
        self._save()
        self._notify()

    @callback
    def tare(self) -> None:
        if self.current_weight_g is not None:
            self.baseline_g = self.current_weight_g
            self._save()
            self._notify()

    @callback
    def set_monitoring(self, on: bool) -> None:
        self.monitoring = on
        if not on:
            self._discard_active("monitoring turned off")
        elif self._motion:
            self._motion.rebase()
        self._notify()

    @callback
    def pause(self, minutes: float = 15) -> None:
        self.paused_until = dt_util.utcnow() + timedelta(minutes=minutes)
        self._discard_active("paused for cleaning")
        if self._pause_timer:
            self._pause_timer()

        @callback
        def resume(_now: datetime) -> None:
            self._pause_timer = None
            self.paused_until = None
            if self.weight_mode == WEIGHT_MODE_SCALE and self.current_weight_g is not None:
                self.baseline_g = self.current_weight_g  # fresh litter = new baseline
            self._notify()

        self._pause_timer = async_call_later(self.hass, minutes * 60, resume)
        self._notify()
