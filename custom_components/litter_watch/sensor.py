"""Sensors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfMass, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import LitterConfigEntry
from .const import STOOL_STATES, WEIGHT_MODE_SCALE
from .entity import LitterEntity
from .monitor import LitterMonitor


def _ts(visit: dict[str, Any] | None):
    return dt_util.parse_datetime(visit["start"]) if visit else None


def _visit_attrs(visit: dict[str, Any] | None) -> dict[str, Any]:
    if not visit:
        return {}
    stool = visit.get("stool") or {}
    return {
        "visit_id": visit.get("id"),
        "cat": visit.get("cat"),
        "identified_by": visit.get("cat_source"),
        "ai_said": visit.get("ai_cat"),
        "ai_votes": visit.get("ai_votes"),
        "litter_box_said": visit.get("box_cat"),
        "duration_s": visit.get("duration_s"),
        "weight_kg": visit.get("weight_kg"),
        "deposit_g": visit.get("deposit_g"),
        "did_business": visit.get("business"),
        "outcome": visit.get("outcome"),
        "squatted": visit.get("squatted"),
        "poo_seen_during_visit": visit.get("poo_seen_during_visit"),
        "poo_snapshot": visit.get("poo_snapshot"),
        "litter_box_said_business": visit.get("box_business"),
        "ai_said_business": visit.get("ai_business"),
        "box_duration_s": visit.get("box_duration_s"),
        "detected_by": visit.get("detected_by", "litter_watch"),
        "litter": stool.get("state"),
        "litter_notes": stool.get("notes"),
        "cat_snapshot": visit.get("cat_snapshot"),
        "litter_snapshot": visit.get("litter_snapshot"),
    }


class LitterSensor(LitterEntity, SensorEntity):
    """Generic computed sensor."""

    def __init__(
        self,
        monitor: LitterMonitor,
        key: str,
        name: str,
        value: Callable[[LitterMonitor, str | None], Any],
        *,
        cat: str | None = None,
        attrs: Callable[[LitterMonitor, str | None], dict[str, Any]] | None = None,
        icon: str | None = None,
        **attr: Any,
    ) -> None:
        super().__init__(monitor, key, name, cat)
        self._value = value
        self._attrs = attrs
        if icon:
            self._attr_icon = icon
        for k, v in attr.items():
            setattr(self, f"_attr_{k}", v)

    @property
    def native_value(self) -> Any:
        return self._value(self.monitor, self.cat)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return self._attrs(self.monitor, self.cat) if self._attrs else None


def _litter_state(m: LitterMonitor, _c) -> str:
    if not m.last_stool:
        return "not_analyzed"
    state = m.last_stool.get("state", "unknown")
    return state if state in STOOL_STATES else "unknown"


def _alerts_attrs(m: LitterMonitor, _c) -> dict[str, Any]:
    active = m.active_alerts
    return {
        "alerts": [{"time": a["time"], "type": a["type"], "cat": a["cat"], "message": a["message"]} for a in active[-10:]],
        "latest_message": active[-1]["message"] if active else None,
        "last_notification": m.last_notification,
    }


def _build(monitor: LitterMonitor) -> list[SensorEntity]:
    visits_kw = {"state_class": SensorStateClass.TOTAL_INCREASING, "native_unit_of_measurement": "visits"}
    minutes_kw = {
        "device_class": SensorDeviceClass.DURATION,
        "state_class": SensorStateClass.TOTAL_INCREASING,
        "native_unit_of_measurement": UnitOfTime.MINUTES,
    }
    avg_kw = {"state_class": SensorStateClass.MEASUREMENT, "native_unit_of_measurement": "visits/day"}
    weight_kw = {
        "device_class": SensorDeviceClass.WEIGHT,
        "state_class": SensorStateClass.MEASUREMENT,
        "native_unit_of_measurement": UnitOfMass.KILOGRAMS,
        "suggested_display_precision": 2,
    }

    entities: list[SensorEntity] = [
        LitterSensor(monitor, "visits_today", "Visits today", lambda m, c: m.visits_today(), icon="mdi:cat", **visits_kw),
        LitterSensor(monitor, "minutes_today", "Time in box today", lambda m, c: m.minutes_today(), **minutes_kw),
        LitterSensor(
            monitor, "visits_avg", "Average visits per day", lambda m, c: m.avg_daily_visits(), icon="mdi:chart-line", **avg_kw
        ),
        LitterSensor(
            monitor,
            "last_visit",
            "Last visit",
            lambda m, c: _ts(m.last_visit()),
            attrs=lambda m, c: _visit_attrs(m.last_visit()),
            device_class=SensorDeviceClass.TIMESTAMP,
        ),
        LitterSensor(
            monitor,
            "last_duration",
            "Last visit duration",
            lambda m, c: (m.last_visit() or {}).get("duration_s"),
            device_class=SensorDeviceClass.DURATION,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTime.SECONDS,
        ),
        LitterSensor(
            monitor, "last_cat", "Last cat", lambda m, c: (m.last_visit() or {}).get("cat"), icon="mdi:cat"
        ),
        LitterSensor(
            monitor,
            "litter_health",
            "Litter check",
            _litter_state,
            attrs=lambda m, c: dict(m.last_stool or {}),
            icon="mdi:emoticon-poop",
            device_class=SensorDeviceClass.ENUM,
            options=STOOL_STATES,
        ),
        LitterSensor(
            monitor,
            "alerts",
            "Active alerts",
            lambda m, c: len(m.active_alerts),
            attrs=_alerts_attrs,
            icon="mdi:alert-circle-outline",
            state_class=SensorStateClass.MEASUREMENT,
        ),
        LitterSensor(
            monitor,
            "latest_alert",
            "Latest alert",
            lambda m, c: (m.latest_alert["message"][:250] if m.latest_alert else "No alerts"),
            attrs=lambda m, c: (
                {k: m.latest_alert.get(k) for k in ("time", "type", "cat", "visit_id", "image")} if m.latest_alert else {}
            ),
            icon="mdi:alert-outline",
        ),
        LitterSensor(
            monitor,
            "ignored_visits",
            "Ignored detections",
            lambda m, c: m.discarded,
            attrs=lambda m, c: {"last_reason": m.last_discard_reason, "last_ai_error": m.last_ai_error},
            icon="mdi:filter-remove-outline",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ]

    nobiz_kw = {"state_class": SensorStateClass.TOTAL_INCREASING, "native_unit_of_measurement": "visits"}
    if monitor.has_outcome:
        entities.append(
            LitterSensor(
                monitor, "no_business_today", "Visits without a wee or poo today",
                lambda m, c: m.no_business_today(), icon="mdi:cat-off", **nobiz_kw,
            )
        )

    if monitor.weight_enabled and monitor.weight_mode == WEIGHT_MODE_SCALE:
        entities += [
            LitterSensor(
                monitor,
                "litter_weight",
                "Litter weight",
                lambda m, c: round(m.baseline_g / 1000, 2) if m.baseline_g is not None else None,
                **weight_kw,
            ),
            LitterSensor(
                monitor,
                "last_deposit",
                "Last deposit",
                lambda m, c: (m.last_visit() or {}).get("deposit_g"),
                device_class=SensorDeviceClass.WEIGHT,
                state_class=SensorStateClass.MEASUREMENT,
                native_unit_of_measurement=UnitOfMass.GRAMS,
            ),
        ]

    has_weight = monitor.weight_enabled or any(c.entities for c in monitor.cats)
    for cat in monitor.cats:
        n = cat.name
        entities += [
            LitterSensor(monitor, "visits_today", "visits today", lambda m, c: m.visits_today(c), cat=n, icon="mdi:cat", **visits_kw),
            LitterSensor(monitor, "minutes_today", "time in box today", lambda m, c: m.minutes_today(c), cat=n, **minutes_kw),
            LitterSensor(
                monitor, "visits_avg", "average visits per day", lambda m, c: m.avg_daily_visits(c), cat=n, icon="mdi:chart-line", **avg_kw
            ),
            LitterSensor(
                monitor,
                "last_visit",
                "last visit",
                lambda m, c: _ts(m.last_visit(c)),
                cat=n,
                attrs=lambda m, c: _visit_attrs(m.last_visit(c)),
                device_class=SensorDeviceClass.TIMESTAMP,
            ),
        ]
        entities.append(
            LitterSensor(
                monitor, "typical_duration", "usual visit length",
                lambda m, c: round(t / 60, 1) if (t := m.typical_duration(c)) else None, cat=n,
                icon="mdi:timer-sand", device_class=SensorDeviceClass.DURATION,
                state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement=UnitOfTime.MINUTES,
            )
        )
        if monitor.has_outcome:
            entities.append(
                LitterSensor(
                    monitor, "no_business_today", "visits without a wee or poo today",
                    lambda m, c: m.no_business_today(c), cat=n, icon="mdi:cat-off", **nobiz_kw,
                )
            )
        if monitor.ai_enabled or monitor.has_outcome:
            entities += [
                LitterSensor(
                    monitor, "poos_today", "poos today",
                    lambda m, c: m.outcome_today(("poo", "poo_and_wee"), c), cat=n, icon="mdi:emoticon-poop",
                    **visits_kw,
                ),
                LitterSensor(
                    monitor, "wees_today", "wees today",
                    lambda m, c: m.outcome_today(("wee", "poo_and_wee"), c), cat=n, icon="mdi:water",
                    **visits_kw,
                ),
            ]
        if has_weight:
            entities.append(
                LitterSensor(monitor, "weight", "weight", lambda m, c: m.last_weight(c), cat=n, icon="mdi:scale", **weight_kw)
            )
    return entities


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(_build(entry.runtime_data))
