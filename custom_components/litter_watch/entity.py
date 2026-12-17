"""Base entity."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

from .const import DOMAIN
from .monitor import LitterMonitor


class LitterEntity(Entity):
    """Entity that refreshes whenever the monitor changes."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, monitor: LitterMonitor, key: str, name: str, cat: str | None = None) -> None:
        self.monitor = monitor
        self.cat = cat
        entry_id = monitor.entry.entry_id
        if cat:
            self._attr_unique_id = f"{entry_id}_cat_{slugify(cat)}_{key}"
            self._attr_name = f"{cat} {name}"
        else:
            self._attr_unique_id = f"{entry_id}_{key}"
            self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=monitor.name,
            manufacturer="LitterWatch",
            model=f"Litter monitor ({monitor.presence_source} detection)",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.monitor.async_add_listener(self.async_write_ha_state))
