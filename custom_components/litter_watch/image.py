"""Last snapshots as image entities."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LitterConfigEntry
from .entity import LitterEntity


class SnapshotImage(LitterEntity, ImageEntity):
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, monitor, kind: str, name: str) -> None:
        LitterEntity.__init__(self, monitor, f"{kind}_snapshot", name)
        ImageEntity.__init__(self, hass)
        self._kind = kind
        self._seen: datetime | None = None

    def _current(self) -> tuple[bytes | None, datetime | None]:
        if self._kind == "cat":
            return self.monitor.last_cat_image, self.monitor.last_cat_image_time
        return self.monitor.last_litter_image, self.monitor.last_litter_image_time

    @callback
    def _refresh(self) -> None:
        _, ts = self._current()
        if ts != self._seen:
            self._seen = ts
            self._attr_image_last_updated = ts
            self._cached_image = None
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await ImageEntity.async_added_to_hass(self)
        self.async_on_remove(self.monitor.async_add_listener(self._refresh))

    async def async_image(self) -> bytes | None:
        return self._current()[0]


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    async_add_entities(
        [SnapshotImage(hass, m, "cat", "Last cat snapshot"), SnapshotImage(hass, m, "litter", "Last litter snapshot")]
    )
