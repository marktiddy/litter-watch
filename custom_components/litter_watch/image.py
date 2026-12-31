"""Last snapshots as image entities."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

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
        data = self._current()[0]
        if data is None:
            # Nothing captured since Home Assistant started: show the last saved photo.
            last = self.monitor.last_visit()
            if last:
                key = "cat_snapshot" if self._kind == "cat" else "litter_snapshot"
                data = await self.monitor.async_read_snapshot(last.get(key))
        return data


class HistoryImage(LitterEntity, ImageEntity):
    """The photo of the visit picked in 'Visit history'."""

    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, monitor, kind: str, name: str) -> None:
        LitterEntity.__init__(self, monitor, f"history_{kind}", name)
        ImageEntity.__init__(self, hass)
        self._kind = kind
        self._seen: str | None = None

    def _url(self) -> str | None:
        visit = self.monitor.selected_visit()
        return visit.get(f"{self._kind}_snapshot") if visit else None

    @callback
    def _refresh(self) -> None:
        url = self._url()
        if url != self._seen:
            self._seen = url
            self._attr_image_last_updated = dt_util.utcnow()
            self._cached_image = None
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await ImageEntity.async_added_to_hass(self)
        self._refresh()
        self.async_on_remove(self.monitor.async_add_listener(self._refresh))

    @property
    def extra_state_attributes(self):
        visit = self.monitor.selected_visit()
        return {"visit_id": visit["id"] if visit else None, "file": self._url()}

    async def async_image(self) -> bytes | None:
        return await self.monitor.async_read_snapshot(self._url())


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    async_add_entities(
        [
            SnapshotImage(hass, m, "cat", "Last cat snapshot"),
            SnapshotImage(hass, m, "litter", "Last litter snapshot"),
            HistoryImage(hass, m, "cat", "History cat photo"),
            HistoryImage(hass, m, "litter", "History litter photo"),
        ]
    )
