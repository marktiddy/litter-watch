"""Binary sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LitterConfigEntry
from .entity import LitterEntity


class OccupiedSensor(LitterEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "occupied", "Cat in box")

    @property
    def is_on(self) -> bool:
        return self.monitor.occupied

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        start = self.monitor.current_visit_start
        return {
            "detection": self.monitor.presence_source,
            "visit_started": start.isoformat() if start else None,
            "monitoring": self.monitor.is_monitoring,
            "presence_entity": self.monitor.presence_entity,
            "litter_box_cleaning": self.monitor.box_cleaning,
            "linked_litter_box": self.monitor.popur.name if self.monitor.popur else None,
        }


class AlertSensor(LitterEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "health_alert", "Health alert")

    @property
    def is_on(self) -> bool:
        return bool(self.monitor.active_alerts)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        active = self.monitor.active_alerts
        latest = active[-1] if active else None
        return {
            "reason": latest["message"] if latest else None,
            "since": latest["time"] if latest else None,
            "cat": latest["cat"] if latest else None,
            "count": len(active),
            "messages": [a["message"] for a in active[-5:]],
            "types": sorted({a["type"] for a in active}),
        }


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    async_add_entities([OccupiedSensor(m), AlertSensor(m)])
