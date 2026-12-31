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
    CONF_ALERT_HOURS,
    CONF_AI_STOOL,
    CONF_AI_VERIFY,
    CONF_ANALYSIS_DELAY,
    CONF_CAMERA,
    CONF_CAMERA_MOTION,
    CONF_CROP,
    CONF_CATS,
    CONF_FREQ_COUNT,
    CONF_FREQ_WINDOW,
    CONF_ID_PRIORITY,
    CONF_CSV_LOG,
    CONF_LONG_VISIT,
    CONF_LOOK_INTERVAL,
    CONF_STUCK_MINUTES,
    LONG_VISIT_FACTOR,
    TYPICAL_DAYS,
    TYPICAL_MIN_VISITS,
    CONF_MAX_CAT_WEIGHT,
    CONF_MAX_DAILY,
    CONF_MIN_CAT_WEIGHT,
    CONF_MIN_VISIT,
    CONF_NAME,
    CONF_NO_BUSINESS_COUNT,
    CONF_NO_VISIT_HOURS,
    CONF_NOTIFY,
    CONF_NOTIFY_VISITS,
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
    CONFIRM_WAIT,
    LOOK_TIMEOUT,
    TRACK_MAX,
    TRACK_START,
    EVENT_VISIT,
    HISTORY_DAYS,
    ID_AI,
    OUTCOME_NOT_SEEN,
    OUTCOME_POO,
    OUTCOME_POO_AND_WEE,
    OUTCOME_WEE,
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
    parse_crop,
    to_grams,
)
from .ollama import (
    STOOL_COMPARE_PROMPT,
    STOOL_PROMPT,
    STOOL_SCHEMA,
    OllamaClient,
    OllamaError,
    cat_in_box,
    cat_prompt,
    shrink_jpeg,
)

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
    stuck_alerted: bool = False
    last_seen: datetime | None = None  # last time the camera AI saw a cat in the box
    ended_by: str | None = None
    raise_still_in_box: Callable[[], None] | None = None
    ai_misses: int = 0
    seen_image: bytes | None = None  # a snapshot in which the AI did see the cat
    ai_answers: int = 0  # looks the AI actually answered (a slow or offline AI proves nothing)
    squatted: bool = False
    poo_score: float = 0.0  # high = 2, medium = 1 per look that saw fresh poo
    poo_image: bytes | None = None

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
                if any(event_entity in c.entities for c in self.cats):
                    continue  # already linked by hand, under the user's own name for the cat
                cat = next((c for c in self.cats if c.name.lower() == pet_name.lower()), None)
                if cat is None:
                    self.cats.append(CatProfile(pet_name, entities=[event_entity]))
                elif event_entity not in cat.entities:
                    cat.entities.append(event_entity)
        self.cat_names = [c.name for c in self.cats]
        try:
            self.crop = parse_crop(self.cfg.get(CONF_CROP))
        except ValueError as err:
            _LOGGER.error("%s: ignoring camera crop: %s", self.name, err)
            self.crop = None
        self.presence_entity: str | None = self.cfg.get(CONF_PRESENCE) or (self.popur and self.popur.presence) or None
        self.box_cleaning = False
        # How the litter looked before the next visit: the photo after the last visit,
        # or after the last self-clean. Lets the AI see what is *new*.
        self.reference_litter: bytes | None = None
        self.reference_litter_time: datetime | None = None
        self._clean_done_timer: CALLBACK_TYPE | None = None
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
        self.last_notification: dict[str, Any] | None = None
        self.history_follow_latest = True
        self._history_id: str | None = None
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
        self._unsubs.append(async_track_time_interval(hass, self._on_csv_timer, timedelta(minutes=10)))

    async def async_stop(self) -> None:
        if self._clean_done_timer:
            self._clean_done_timer()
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
        """Unacknowledged alerts that are recent enough to still matter."""
        hours = float(self.cfg.get(CONF_ALERT_HOURS) or 0)
        cutoff = time.time() - hours * 3600 if hours > 0 else 0
        return [a for a in self.alerts if not a.get("acknowledged") and a.get("ts", 0) >= cutoff]

    @property
    def latest_alert(self) -> dict[str, Any] | None:
        active = self.active_alerts
        return active[-1] if active else None

    @property
    def ai_enabled(self) -> bool:
        return self.ollama is not None

    @property
    def current_visit_start(self) -> datetime | None:
        return self._active.start if self._active else None

    # --------------------------------------------------------------- stats
    def visits_since(self, since: datetime, cat: str | None = None) -> list[dict[str, Any]]:
        ts = since.timestamp()
        return [
            v
            for v in self.visits
            if v["start_ts"] >= ts and not v.get("pending") and (cat is None or v.get("cat") == cat)
        ]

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
            if not visit.get("pending") and (cat is None or visit.get("cat") == cat):
                return visit
        return None

    # A weight reading only counts towards a cat when LitterWatch itself knows which cat
    # it was: the camera AI, a manual correction, or there is only one cat. When the
    # litter box's own pet guess decided (it tells cats apart by weight), the reading
    # stays on the visit but is not credited to either cat.
    WEIGHT_TRUSTED_SOURCES = ("ai", "manual", "single")

    def last_weight(self, cat: str) -> float | None:
        for visit in reversed(self.visits):
            if (
                visit.get("cat") == cat
                and visit.get("weight_kg")
                and visit.get("cat_source") in self.WEIGHT_TRUSTED_SOURCES
            ):
                return visit["weight_kg"]
        return None

    def weight_references(self) -> dict[str, float]:
        """Reference weight per cat: recent measurements, else configured."""
        refs: dict[str, float] = {}
        for cat in self.cats:
            measured = [
                v["weight_kg"]
                for v in self.visits
                if v.get("cat") == cat.name and v.get("weight_kg") and v.get("cat_source") in self.WEIGHT_TRUSTED_SOURCES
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
        def still_in_box(_now: datetime) -> None:
            # Only for really long stays; normal digging is judged after the visit.
            if self._active is not av:
                return
            if self.ollama is not None:
                self._spawn(self._confirm_still_in_box(av), "confirm still in box")
            else:
                raise_still_in_box()

        @callback
        def raise_still_in_box() -> None:
            if self._active is av and not av.stuck_alerted:
                av.stuck_alerted = True
                cat = av.device_cat or av.ai_cat or (self.cat_names[0] if len(self.cats) == 1 else UNKNOWN_CAT)
                minutes = self.cfg[CONF_STUCK_MINUTES]
                self._alert(
                    ALERT_LONG_VISIT,
                    cat,
                    f"{cat if cat != UNKNOWN_CAT else 'A cat'} has been in {self.name} for over "
                    f"{minutes:g} minutes. Worth a look: straining with little or nothing coming out "
                    "can mean a urinary blockage.",
                )

        av.raise_still_in_box = raise_still_in_box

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
        if self.ollama is not None and self.presence_source == SOURCE_SENSOR:
            # Sensors like the Popur's stay on long after the cat has gone: watch with the
            # camera to find out when it actually left.
            self._schedule_track(av, TRACK_START)
        if self.cfg[CONF_STUCK_MINUTES]:
            # A Popur keeps 'cat present' on until its clean starts (clean delay after the
            # cat left), so give it that much extra before calling a visit stuck.
            stuck_after = float(self.cfg[CONF_STUCK_MINUTES]) * 60 + (self.clean_delay_s or 0)
            av.timers.append(async_call_later(self.hass, stuck_after, still_in_box))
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
            small = await self.hass.async_add_executor_job(shrink_jpeg, img, 1024, self.crop)
            prompt, schema = cat_prompt([(c.name, c.description) for c in self.cats], [n for n, _ in refs])
            result = await self.ollama.ask_json(
                prompt, [*(b for _, b in refs), small], schema, timeout=LOOK_TIMEOUT
            )
        except (OllamaError, OSError) as err:
            self.last_ai_error = str(err)
            _LOGGER.warning("%s: cat check failed: %s", self.name, err)
            return
        self.last_ai_error = None
        av.ai_answers += 1
        if cat_in_box(result):
            av.last_seen = dt_util.utcnow()
            if av.seen_image is None:
                av.seen_image = img
        self._note_activity(av, result, img)
        if verify:
            av.verified = bool(cat_in_box(result))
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
        if (
            av.verified is False
            and av.device_cat is None
            and av.last_seen is None
            and self.presence_source != SOURCE_SENSOR
        ):
            # Only camera motion and the scale can be fooled by shadows or a hand; an
            # occupancy sensor (the Popur's own) is trusted even when the AI misses a
            # dark cat in a night-vision picture.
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
            "business": None,
            "box_business": av.business,
            "ai_business": None,
            "box_duration_s": av.box_duration_s,
            "box_record_time": av.box_record_time,
            "ended_by": av.ended_by,
            "ai_cat": av.ai_cat,
            "ai_votes": [f"{n} ({c})" for n, c in av.ai_votes],
            "box_cat": av.device_cat,
            "ai_saw_cat": av.last_seen is not None,
            "ai_answers": av.ai_answers,
            "squatted": av.squatted,
            "poo_seen_during_visit": av.poo_score >= 2,
            "poo_snapshot": None,
            "outcome": OUTCOME_NOT_SEEN,
            "pending": True,
        }
        if record["box_business"] is None:
            record["box_business"] = self._take_outcome(av.start.timestamp())
        self._fuse_business(record)
        self._identify(record, av.device_cat, av.ai_cat)
        photo = av.seen_image or av.cat_image  # prefer a frame the AI actually saw the cat in
        if photo:
            record["cat_snapshot"] = await self._save_image(photo, record, "cat")
        if record["poo_seen_during_visit"] and av.poo_image is not None:
            record["poo_snapshot"] = await self._save_image(av.poo_image, record, "poo")
        self.visits.append(record)
        self._prune()
        self._save()
        self._notify()
        if av.stuck_alerted:
            record["long_alerted"] = True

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
        # Only now is everything known: litter box outcome, AI before/after check, scale.
        record["analyzed"] = True
        self._fuse_business(record)
        if (
            not self._needs_confirmation
            or self._cat_evidence(record)
            or (self.ollama is not None and av.ai_answers < 2)
        ):
            # With an AI that barely answered (slow, busy or offline) there is no evidence
            # against the sensor: keep the visit rather than lose a real one.
            if self.ollama is not None and av.ai_answers < 2 and not self._cat_evidence(record):
                record["unverified"] = True
            self._confirm_visit(record)
        else:
            # The sensor fired but nobody has seen a cat yet: a person near the Popur's radar,
            # or a dark cat the camera missed. Wait for the litter box's own pet record / clean.
            _LOGGER.debug("%s: visit %s waits for proof that a cat was there", self.name, record["id"])

            @callback
            def expire(_now: datetime) -> None:
                if record.get("pending") and record in self.visits:
                    self.visits.remove(record)
                    self._discard("no cat seen and the litter box recorded no pet (probably a person)")
                    self._save()
                    self._notify()

            self._unsubs.append(async_call_later(self.hass, CONFIRM_WAIT, expire))
            self._save()
            self._notify()

    @property
    def _needs_confirmation(self) -> bool:
        """Only a sensor-started visit can be a person; and only with something to check it."""
        return self.presence_source == SOURCE_SENSOR and (self.ollama is not None or self.popur is not None)

    def _cat_evidence(self, record: dict[str, Any]) -> bool:
        """Anything that a person walking past would not produce."""
        if (
            record.get("ai_saw_cat")
            or record.get("box_cat")
            or record.get("box_record_time")
            or record.get("weight_kg")
            or record.get("business") is True
            or record.get("cat_source") == "manual"
        ):
            return True
        # A long stay that the litter box itself calls "left without business" is the
        # straining pattern: never explain that away as a person, even if it was too dark
        # for the camera.
        long_floor = float(self.cfg[CONF_LONG_VISIT]) * 60 or 480
        return record.get("box_business") is False and (record.get("duration_s") or 0) >= long_floor

    @callback
    def _confirm_visit(self, record: dict[str, Any]) -> None:
        """A cat was really there: count it, check the alerts and tell the user."""
        if not record.pop("pending", False) and record.get("confirmed"):
            return
        record["confirmed"] = True
        self._check_frequency(record)
        if record.get("analyzed"):
            self._check_no_business(record["cat"])
            self._check_long_visit(record)
            self.hass.bus.async_fire(EVENT_VISIT, {"entry_id": self.entry.entry_id, "box": self.name, **record})
            self._notify_visit(record)
        self._save()
        self._notify()

    @callback
    def _maybe_confirm(self, record: dict[str, Any]) -> None:
        if record.get("pending") and record.get("analyzed") and self._cat_evidence(record):
            self._confirm_visit(record)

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
        before = self.reference_litter
        fresh = self.reference_litter_time and dt_util.utcnow() - self.reference_litter_time < timedelta(hours=24)
        if record is not None:
            self.reference_litter, self.reference_litter_time = img, dt_util.utcnow()
        if self.ollama is None or not self.cfg[CONF_AI_STOOL]:
            return None
        compare = before is not None and fresh
        try:
            small = await self.hass.async_add_executor_job(shrink_jpeg, img, 1280, self.crop)
            if compare:
                small_before = await self.hass.async_add_executor_job(shrink_jpeg, before, 1280, self.crop)
                result = await self.ollama.ask_json(STOOL_COMPARE_PROMPT, [small_before, small], STOOL_SCHEMA)
            else:
                result = await self.ollama.ask_json(STOOL_PROMPT, small, STOOL_SCHEMA)
        except (OllamaError, OSError) as err:
            self.last_ai_error = str(err)
            _LOGGER.warning("%s: litter analysis failed: %s", self.name, err)
            return None
        self.last_ai_error = None
        # Trust "nothing new" only with a before photo or a self-cleaning box.
        ai_business = None
        if result.get("deposit_confidence") in ("medium", "high") and (compare or self.popur):
            ai_business = bool(result.get("new_deposit"))
        if record is not None:
            record["ai_business"] = ai_business
            record["ai_compared"] = compare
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
        if box_duration is not None and not 0 < box_duration <= MAX_VISIT_SECONDS:
            _LOGGER.debug("%s: ignoring implausible litter box duration %ss", self.name, box_duration)
            box_duration = None
        if cat is None and kg is None:
            return
        if rec_dt is not None and any(v.get("box_record_time") == rec_dt.isoformat() for v in self.visits):
            return  # already counted (integration reload / reconnect)
        av = self._active
        if av is not None and (rec_dt is None or rec_dt >= av.start - timedelta(minutes=2)):
            previous = self.visits[-1] if self.visits else None
            prev_end = dt_util.parse_datetime(previous["end"]) if previous and previous.get("end") else None
            # A record is written after its cat has gone, so while a cat is in the box a
            # new record is most likely for the visit before, if that one is recent.
            belongs_to_previous = (
                previous is not None
                and not previous.get("box_record_time")
                and prev_end is not None
                and dt_util.utcnow() - prev_end < timedelta(minutes=30)
            )
            if not belongs_to_previous:
                if cat:
                    av.device_cat = cat
                if kg:
                    av.device_weight_kg = kg
                if box_duration is not None:
                    av.box_duration_s = box_duration
                if rec_dt is not None:
                    av.box_record_time = rec_dt.isoformat()
                # The box only writes a visit record once the cat has gone. If its own
                # record says the visit was clearly shorter than what we are seeing, the
                # "cat present" sensor is stuck: end the visit at the box's duration.
                elapsed = (dt_util.utcnow() - av.start).total_seconds()
                if box_duration and elapsed > box_duration + 20:
                    av.ended_by = "litter_box_record"
                    if self._end_timer:
                        self._end_timer()
                        self._end_timer = None
                    self._pending_end = av.start + timedelta(seconds=max(box_duration, 1))
                    _LOGGER.info(
                        "%s: litter box record says the visit lasted %ss; ending it (presence sensor still on)",
                        self.name, box_duration,
                    )
                    self._end_visit()
                return

        target = None
        if rec_dt is not None:
            # The box says when the visit happened: pick the visit around that time.
            # The record is written after the visit (often after the clean), so take
            # the latest visit that started before it and ended at most 30 min earlier.
            ts = rec_dt.timestamp()
            best = None
            for visit in self.visits[-50:]:
                if visit.get("box_record_time"):
                    continue
                if cat and visit.get("box_cat") and visit.get("box_cat") != cat:
                    continue
                end_ts = dt_util.parse_datetime(visit["end"]).timestamp() if visit.get("end") else visit["start_ts"]
                if visit["start_ts"] - 180 <= ts <= end_ts + 1800:
                    if best is None or visit["start_ts"] > best["start_ts"]:
                        best = visit
            target = best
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
                "confirmed": True,
                "business": None,
                "box_business": self._take_outcome(now.timestamp()),
                "ai_business": None,
                "analyzed": True,
                "box_duration_s": box_duration,
                "box_record_time": rec_dt.isoformat() if rec_dt else None,
                "box_cat": cat,
                "ai_cat": None,
            }
            if box_duration:
                target["duration_s"] = box_duration
                target["end"] = (now + timedelta(seconds=box_duration)).isoformat()
            self._fuse_business(target)
            self._identify(target, cat, None)
            self.visits.append(target)
            self.visits.sort(key=lambda v: v["start_ts"])
            self._check_frequency(target)
            self._check_no_business(target["cat"])
            self._check_long_visit(target)
            self.hass.bus.async_fire(EVENT_VISIT, {"entry_id": self.entry.entry_id, "box": self.name, **target})
            self._notify_visit(target)
        else:
            if box_duration is not None:
                target["box_duration_s"] = box_duration
                if not target.get("duration_s"):
                    target["duration_s"] = box_duration
            if rec_dt is not None:
                target["box_record_time"] = rec_dt.isoformat()
            self._maybe_confirm(target)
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
            self.box_cleaning = True
            self._on_clean_started()
            # Take any pending litter photo now, before the rake reaches it.
            self._clean_wake.set()
            self._clean_wake = asyncio.Event()
        if not cleaning and self.box_cleaning:
            if self._motion:
                self._motion.rebase()
            if self._clean_done_timer:
                self._clean_done_timer()

            @callback
            def clean_photo(_now: datetime) -> None:
                self._clean_done_timer = None
                if not self.occupied and not self.box_cleaning:
                    self._spawn(self._capture_reference(), "clean litter photo")

            self._clean_done_timer = async_call_later(self.hass, 30, clean_photo)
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
            self._active.business = business  # the litter box's verdict
            return
        # Visit already closed: update the latest one without an outcome.
        cutoff = (dt_util.utcnow() - timedelta(minutes=10)).timestamp()
        for visit in reversed(self.visits):
            if visit["start_ts"] < cutoff:
                break
            if visit.get("box_business") is None:
                visit["box_business"] = business
                self._fuse_business(visit)
                self._maybe_confirm(visit)
                self._save()
                self._notify()
                if visit.get("analyzed") and not visit.get("pending"):
                    self._check_no_business(visit["cat"])
                    self._check_long_visit(visit)
                return
        self._last_outcome = (time.time(), business)

    @property
    def clean_delay_s(self) -> float | None:
        """The Popur's clean delay: it rakes this long after the cat has left."""
        if not (self.popur and self.popur.clean_delay):
            return None
        state = self.hass.states.get(self.popur.clean_delay)
        try:
            return float(state.state) * 60 if state else None
        except ValueError:
            return None

    @callback
    def _on_clean_started(self) -> None:
        """An automatic clean only follows a visit that left something behind.

        The Popur S7 reports 'cat left' only when the cat did NOT go; after a
        productive visit its 'cat present' stays on until the rake starts. So a
        clean that starts during (or just after) a visit means: the cat went, and
        it left about one clean-delay ago.
        """
        now = dt_util.utcnow()
        delay = self.clean_delay_s
        left_at = now - timedelta(seconds=delay) if delay is not None else None
        av = self._active
        if av is not None:
            if av.business is None:
                av.business = True
            av.ended_by = "litter_box_clean"
            if self._end_timer:
                self._end_timer()
                self._end_timer = None
            end = left_at or now
            self._pending_end = max(end, av.start + timedelta(seconds=float(self.cfg[CONF_MIN_VISIT]) + 1))
            self._end_visit()
            return
        if not self.visits:
            return
        visit = self.visits[-1]
        end = dt_util.parse_datetime(visit["end"]) if visit.get("end") else None
        if end is None or now - end > timedelta(minutes=30) or visit.get("box_business") is False:
            return
        changed = False
        if visit.get("box_business") is None:
            visit["box_business"] = True
            changed = True
        if visit.get("ended_by") == "camera_saw_empty_box" and left_at is not None:
            start = dt_util.parse_datetime(visit["start"])
            if left_at > end:
                visit["end"] = left_at.isoformat()
                visit["duration_s"] = round((left_at - start).total_seconds(), 1)
                visit["ended_by"] = "litter_box_clean"
                changed = True
        if changed:
            self._fuse_business(visit)
            self._maybe_confirm(visit)
            self._save()
            self._notify()

    async def _capture_reference(self) -> None:
        img = await self._snapshot()
        if img is not None and not self.occupied:
            self.reference_litter, self.reference_litter_time = img, dt_util.utcnow()

    @callback
    def _fuse_business(self, record: dict[str, Any]) -> None:
        """Did the cat actually go? Any positive evidence wins; 'no' needs a source and no 'yes'.

        Sources: the litter box's own verdict (Popur), the AI before/after photo check,
        and the scale (grams added). A false 'no' would raise a needless alarm, so one
        'yes' from any source is enough.
        """
        ai = record.get("ai_business")
        if ai is False and self.popur is not None and record.get("box_business") is None:
            ai = None  # the Popur cleans after every deposit; the AI alone can't prove "nothing"
        votes = [record.get("box_business"), ai]
        deposit = record.get("deposit_g")
        if deposit is not None and deposit >= 10:
            votes.append(True)
        if record.get("poo_seen_during_visit"):
            votes.append(True)
        if True in votes:
            record["business"] = True
        elif False in votes:
            record["business"] = False
        else:
            record["business"] = None
        record["outcome"] = self._outcome(record)

    @staticmethod
    def _outcome(record: dict[str, Any]) -> str:
        """Only what was seen: poo / wee / both, otherwise not_seen (no guessing)."""
        stool = record.get("stool") or {}
        poo = bool(record.get("poo_seen_during_visit") or stool.get("stool_visible"))
        wee = bool(stool.get("urine_visible"))
        if poo and wee:
            return OUTCOME_POO_AND_WEE
        if poo:
            return OUTCOME_POO
        if wee:
            return OUTCOME_WEE
        return OUTCOME_NOT_SEEN

    def _take_outcome(self, visit_ts: float) -> bool | None:
        """Use an outcome that was reported before its visit was recorded."""
        if self._last_outcome and abs(self._last_outcome[0] - visit_ts) < 900:
            business = self._last_outcome[1]
            self._last_outcome = None
            return business
        return None

    @property
    def has_outcome(self) -> bool:
        """Can we tell whether a visit produced anything?"""
        return bool(
            (self.popur and self.popur.outcome)
            or (self.ollama is not None and self.cfg[CONF_AI_STOOL])
            or (self.weight_enabled and self.weight_mode == WEIGHT_MODE_SCALE)
        )

    def outcome_today(self, outcomes: tuple[str, ...], cat: str | None = None) -> int:
        return len([v for v in self.visits_since(dt_util.start_of_local_day(), cat) if v.get("outcome") in outcomes])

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
                f"{who} went into {self.name} {len(recent)} times in {window.seconds // 60} minutes and "
                "neither the litter box nor the camera found a wee or poo afterwards. If this keeps "
                "happening, check on them: repeated trips with nothing coming out can mean a urinary "
                "blockage, which is an emergency, especially in male cats.",
            )

    @callback
    def _schedule_track(self, av: ActiveVisit, delay: float) -> None:
        """Look again in `delay` seconds (timer, so it is cancelled with the visit)."""
        if (dt_util.utcnow() - av.start).total_seconds() + delay > TRACK_MAX:
            return

        @callback
        def look(_now: datetime) -> None:
            if self._active is av:
                self._spawn(self._track_look(av), "track visit")

        av.timers.append(async_call_later(self.hass, delay, look))

    @callback
    def _note_activity(self, av: ActiveVisit, result: dict[str, Any], img: bytes | None) -> None:
        """Poo is easiest to see while the cat is in the box, before it is buried."""
        if not cat_in_box(result) and not result.get("fresh_poo_visible"):
            return
        if result.get("activity") == "squatting":
            av.squatted = True
        if result.get("fresh_poo_visible"):
            weight = {"high": 2.0, "medium": 1.0}.get(str(result.get("fresh_poo_confidence")), 0.0)
            if weight:
                av.poo_score += weight
                if img is not None and (av.poo_image is None or weight == 2.0):
                    av.poo_image = img

    async def _track_look(self, av: ActiveVisit) -> None:
        """One look while a sensor says the cat is in. Once the camera has seen the cat and
        then twice sees no cat, the visit ends shortly after the last sighting. If the
        camera never sees the cat (very dark picture), the sensor / self-clean decide."""
        if self.ollama is not None and self.ollama.busy:
            # The AI is still working on an earlier picture: skip this look rather than queue.
            self._schedule_track(av, float(self.cfg.get(CONF_LOOK_INTERVAL) or 15))
            return
        prompt, schema = cat_prompt([(c.name, c.description) for c in self.cats])
        img = await self._snapshot()
        result = None
        if img is not None:
            try:
                small = await self.hass.async_add_executor_job(shrink_jpeg, img, 1024, self.crop)
                result = await self.ollama.ask_json(prompt, small, schema, timeout=LOOK_TIMEOUT)  # type: ignore[union-attr]
            except (OllamaError, OSError) as err:
                self.last_ai_error = str(err)
        if self._active is not av:
            return
        if result is not None:
            av.ai_answers += 1
            self._note_activity(av, result, img)
            if cat_in_box(result):
                av.last_seen = dt_util.utcnow()
                av.ai_misses = 0
                if av.seen_image is None and img is not None:
                    av.seen_image = img
                name = result.get("cat_name")
                if self._ai_identify_enabled and name in self.cat_names:
                    av.ai_votes.append((name, str(result.get("confidence", "medium"))))
            else:
                av.ai_misses += 1
            if av.ai_misses >= 2 and av.last_seen is not None:
                av.ended_by = "camera_cat_gone"
                if self._end_timer:
                    self._end_timer()
                    self._end_timer = None
                self._pending_end = av.last_seen + timedelta(seconds=15)
                _LOGGER.debug("%s: camera saw the cat leave; ending visit", self.name)
                self._end_visit()
                return
        self._schedule_track(av, float(self.cfg.get(CONF_LOOK_INTERVAL) or 15))

    async def _confirm_still_in_box(self, av: ActiveVisit) -> None:
        """Before a 'still in the box' alert, check with the camera that a cat is really there.

        Presence sensors can stick (e.g. a cat sitting next to the box). Two looks 20 s apart
        must both show an empty box before the alert is dropped, so a dark cat that the
        model misses once still raises the alert.
        """
        prompt, schema = cat_prompt([(c.name, c.description) for c in self.cats])
        empty_looks = 0
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(20)
            if self._active is not av:
                return
            img = await self._snapshot()
            if img is None:
                break
            try:
                small = await self.hass.async_add_executor_job(shrink_jpeg, img, 1024, self.crop)
                result = await self.ollama.ask_json(prompt, small, schema)  # type: ignore[union-attr]
            except (OllamaError, OSError) as err:
                self.last_ai_error = str(err)
                break
            if cat_in_box(result):
                av.last_seen = dt_util.utcnow()
                break
            empty_looks += 1
        if self._active is not av:
            return
        if empty_looks < 2:
            if av.raise_still_in_box:
                av.raise_still_in_box()
            return
        # The camera sees an empty box: the presence sensor is stuck. End the visit
        # shortly after the cat was last seen (or after the AI checks at the start).
        last = av.last_seen or av.start + timedelta(seconds=30)
        av.ended_by = "camera_saw_empty_box"
        if self._end_timer:
            self._end_timer()
            self._end_timer = None
        self._pending_end = min(dt_util.utcnow(), last + timedelta(seconds=30))
        _LOGGER.info("%s: presence still on but the camera sees an empty box; ending the visit", self.name)
        self._end_visit()

    # ---------------------------------------------------- long visits
    def typical_duration(self, cat: str | None, exclude: str | None = None) -> float | None:
        """Median visit length (s) over the last two weeks, once there is enough history."""
        since = dt_util.utcnow() - timedelta(days=TYPICAL_DAYS)
        durations = [
            v["duration_s"]
            for v in self.visits_since(since, None if cat in (None, UNKNOWN_CAT) else cat)
            if v.get("duration_s") and v["id"] != exclude
        ]
        if len(durations) < TYPICAL_MIN_VISITS:
            return None
        return median(durations)

    @callback
    def _check_long_visit(self, record: dict[str, Any]) -> None:
        """Alert only for visits that are long *for this cat* and didn't produce anything."""
        duration = record.get("duration_s")
        box = record.get("box_duration_s")
        if duration and box and duration > 2 * box + 120:
            duration = box  # our presence source over-ran; the box weighed the cat in and out
        floor_min = float(self.cfg[CONF_LONG_VISIT])
        if not duration or floor_min <= 0 or record.get("long_alerted"):
            return
        typical = self.typical_duration(record["cat"], exclude=record["id"])
        threshold = max(floor_min * 60, LONG_VISIT_FACTOR * typical) if typical else floor_min * 60
        if duration < threshold:
            return
        if record.get("business") is True:
            return  # a long dig that ended with something in the box is just a fussy cat
        record["long_alerted"] = True
        cat = record["cat"]
        who = cat if cat != UNKNOWN_CAT else "A cat"
        usual = f" (usually about {typical / 60:.0f} min)" if typical else ""
        outcome = " and nothing was left behind" if record.get("business") is False else ""
        self._alert(
            ALERT_LONG_VISIT,
            cat,
            f"{who} spent {duration / 60:.0f} minutes in {self.name}{usual}{outcome}. "
            "Keep an eye out for straining; repeated long, unproductive visits need a vet.",
            visit_id=record["id"],
            image=record.get("cat_snapshot"),
        )
        self._save()

    # ------------------------------------------------------------- CSV log
    CSV_FIELDS = (
        "start", "end", "duration_s", "box_duration_s", "cat", "identified_by", "ai_said",
        "litter_box_said", "weight_kg", "deposit_g", "did_business", "box_said_business", "ai_said_business",
        "litter", "litter_notes",
        "detected_by", "cat_snapshot", "litter_snapshot", "visit_id",
    )

    @property
    def csv_path(self) -> Path:
        return Path(self.hass.config.path(DOMAIN)) / f"{slugify(self.name)}_visits.csv"

    async def _export_settled_visits(self) -> None:
        """Append visits that can no longer change (20 min old) to a permanent CSV file."""
        if not self.cfg.get(CONF_CSV_LOG):
            return
        cutoff = (dt_util.utcnow() - timedelta(minutes=20)).timestamp()
        rows = []
        for v in self.visits:
            if v.get("logged") or v["start_ts"] > cutoff:
                continue
            stool = v.get("stool") or {}
            local = lambda iso: dt_util.as_local(dt_util.parse_datetime(iso)).strftime("%Y-%m-%d %H:%M:%S") if iso else ""
            rows.append([
                local(v.get("start")), local(v.get("end")), v.get("duration_s"), v.get("box_duration_s"),
                v.get("cat"), v.get("cat_source"), v.get("ai_cat"), v.get("box_cat"), v.get("weight_kg"),
                v.get("deposit_g"), v.get("business"), v.get("box_business"), v.get("ai_business"),
                stool.get("state"), stool.get("notes"),
                v.get("detected_by", "litter_watch"), v.get("cat_snapshot"), v.get("litter_snapshot"), v["id"],
            ])
            v["logged"] = True
        if not rows:
            return
        path = self.csv_path

        def write() -> None:
            import csv

            path.parent.mkdir(parents=True, exist_ok=True)
            new = not path.exists()
            with path.open("a", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                if new:
                    writer.writerow(self.CSV_FIELDS)
                writer.writerows(["" if x is None else x for x in row] for row in rows)

        try:
            await self.hass.async_add_executor_job(write)
        except OSError as err:
            _LOGGER.warning("Could not write %s: %s", path, err)
            for v in self.visits:
                if v["id"] in {r[-1] for r in rows}:
                    v.pop("logged", None)
            return
        self._save()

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

        self._spawn(self.async_notify(message, image), "notify")

    @callback
    def _notify_visit(self, record: dict[str, Any]) -> None:
        """Optional notification for every visit, e.g. 'Goliath used the litter box: 3 min · did business'."""
        if not self.cfg.get(CONF_NOTIFY_VISITS):
            return
        from .logbook import visit_sentence  # local import: logbook imports nothing from here

        photo = record.get("poo_snapshot") or record.get("cat_snapshot") or record.get("litter_snapshot")
        self._spawn(self.async_notify(visit_sentence(record), photo), "visit notification")

    async def async_notify(self, message: str, image: str | None = None) -> bool:
        """Send to the configured notify service (with the photo when there is one).

        If that fails, or none is set, a Home Assistant notification is created instead,
        so an alert is never silently lost. The outcome is kept in `last_notification`.
        """
        title = f"🐾 {self.name}"
        target = self.cfg.get(CONF_NOTIFY)
        now = dt_util.utcnow().isoformat()
        if not target:
            persistent_notification.async_create(self.hass, message, title=title)
            self.last_notification = {"time": now, "via": "persistent_notification", "ok": True}
            self._notify()
            return True
        domain, _, service = target.partition(".")
        if not service:
            domain, service = "notify", target
        data: dict[str, Any] = {"title": title, "message": message}
        if image and image.startswith("/media/"):
            data["data"] = {"image": image}
        error = None
        for attempt in (data, {"title": title, "message": message}):
            try:
                await self.hass.services.async_call(domain, service, attempt, blocking=True)
                error = None
                break
            except Exception as err:  # noqa: BLE001 - any failure must be visible, not lost in a task
                error = f"{type(err).__name__}: {err}"
                if attempt is not data or "data" not in data:
                    break  # retried without the photo already (or there was none)
        self.last_notification = {"time": now, "via": f"{domain}.{service}", "ok": error is None, "error": error}
        self._notify()
        if error:
            _LOGGER.warning("Notification via %s.%s failed: %s", domain, service, error)
            persistent_notification.async_create(
                self.hass,
                f"{message}\n\n(Could not send this to {domain}.{service}: {error})",
                title=title,
            )
        return error is None

    # --------------------------------------------------------- schedules
    @callback
    def _on_csv_timer(self, _now: datetime) -> None:
        self._spawn(self._export_settled_visits(), "csv log")

    @callback
    def _on_midnight(self, _now: datetime) -> None:
        self._notify()

    @callback
    def _on_hourly(self, _now: datetime) -> None:
        self._check_no_visits()
        self._notify()  # old alerts expire: refresh Health alert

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

    # ------------------------------------------------------- visit history
    HISTORY_SIZE = 60

    def history_labels(self) -> dict[str, str]:
        """visit id -> unique label, newest first."""
        labels: dict[str, str] = {}
        seen: set[str] = set()
        for v in reversed(self.visits[-self.HISTORY_SIZE :]):
            if v.get("pending"):
                continue
            when = dt_util.as_local(dt_util.utc_from_timestamp(v["start_ts"]))
            parts = [when.strftime("%a %d %b %H:%M"), v.get("cat") or UNKNOWN_CAT]
            if v.get("duration_s"):
                d = v["duration_s"]
                parts.append(f"{d / 60:.0f} min" if d >= 90 else f"{d:.0f} s")
            word = {OUTCOME_POO_AND_WEE: "wee + poo", OUTCOME_POO: "poo", OUTCOME_WEE: "wee"}.get(
                v.get("outcome") or ""
            )
            if word:
                parts.append(word)
            label = " · ".join(parts)
            if label in seen:
                label = f"{label} ({v['id'][:4]})"
            seen.add(label)
            labels[v["id"]] = label
        return labels

    def selected_visit(self) -> dict[str, Any] | None:
        if not self.visits:
            return None
        if not self.history_follow_latest and self._history_id:
            for v in reversed(self.visits):
                if v["id"] == self._history_id:
                    return v
        return self.last_visit()

    @callback
    def select_history(self, visit_id: str) -> None:
        self._history_id = visit_id
        self.history_follow_latest = bool(self.visits) and self.visits[-1]["id"] == visit_id
        self._notify()

    def snapshot_path(self, url: str | None) -> Path | None:
        if not url:
            return None
        if url.startswith("/media/local/"):
            local = self.hass.config.media_dirs.get("local")
            return Path(local) / url.removeprefix("/media/local/") if local else None
        return Path(url)

    async def async_read_snapshot(self, url: str | None) -> bytes | None:
        path = self.snapshot_path(url)
        if path is None:
            return None

        def read() -> bytes | None:
            try:
                return path.read_bytes()
            except OSError:
                return None  # deleted by retention

        return await self.hass.async_add_executor_job(read)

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

    async def async_rename_cat(self, old: str, new: str) -> int:
        """Rewrite history so a cat is known by one name everywhere. Returns visits changed."""
        if not old or not new or old == new:
            raise HomeAssistantError("Give two different names")
        changed = 0
        for visit in self.visits:
            hit = False
            for key in ("cat", "ai_cat", "box_cat"):
                if visit.get(key) == old:
                    visit[key] = new
                    hit = True
            if visit.get("ai_votes"):
                votes = [v.replace(f"{old} (", f"{new} (", 1) if v.startswith(f"{old} (") else v for v in visit["ai_votes"]]
                hit = hit or votes != visit["ai_votes"]
                visit["ai_votes"] = votes
            changed += hit
        for alert in self.alerts:
            if alert.get("cat") == old:
                alert["cat"] = new
                alert["message"] = alert.get("message", "").replace(old, new)
        if self.last_stool and self.last_stool.get("cat") == old:
            self.last_stool["cat"] = new
        local = self.hass.config.media_dirs.get("local") or self.hass.config.path("media")
        folder = Path(local) / DOMAIN / REFERENCE_FOLDER

        def move_reference() -> None:
            if not folder.is_dir():
                return
            for path in folder.iterdir():
                if path.stem.lower() in (old.lower(), slugify(old)):
                    target = folder / f"{slugify(new)}{path.suffix.lower()}"
                    if not target.exists():
                        path.rename(target)

        await self.hass.async_add_executor_job(move_reference)
        self._save()
        self._notify()
        return changed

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
