"""Monitoring switch."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import LitterConfigEntry
from .entity import LitterEntity


class MonitoringSwitch(LitterEntity, SwitchEntity, RestoreEntity):
    _attr_icon = "mdi:eye"

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "monitoring", "Monitoring")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_OFF:
            self.monitor.set_monitoring(False)

    @property
    def is_on(self) -> bool:
        return self.monitor.monitoring

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self.monitor.paused_until
        return {"paused_until": p.isoformat() if p else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.monitor.set_monitoring(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.monitor.set_monitoring(False)


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([MonitoringSwitch(entry.runtime_data)])
