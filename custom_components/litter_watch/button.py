"""Buttons."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LitterConfigEntry
from .const import WEIGHT_MODE_SCALE
from .entity import LitterEntity


class AnalyzeButton(LitterEntity, ButtonEntity):
    _attr_icon = "mdi:camera-iris"

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "analyze_now", "Check litter now")

    async def async_press(self) -> None:
        await self.monitor.async_analyze_now()


class AckButton(LitterEntity, ButtonEntity):
    _attr_icon = "mdi:check-all"

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "acknowledge", "Acknowledge alerts")

    async def async_press(self) -> None:
        self.monitor.acknowledge_alerts()


class PauseButton(LitterEntity, ButtonEntity):
    _attr_icon = "mdi:broom"

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "pause_cleaning", "Pause 15 min for cleaning")

    async def async_press(self) -> None:
        self.monitor.pause(15)


class TestNotifyButton(LitterEntity, ButtonEntity):
    _attr_icon = "mdi:bell-ring-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "test_notification", "Send test notification")

    async def async_press(self) -> None:
        image = None
        last = self.monitor.last_visit()
        if last:
            image = last.get("cat_snapshot")
        await self.monitor.async_notify("Test notification from LitterWatch. Alerts will arrive like this.", image)


class TareButton(LitterEntity, ButtonEntity):
    _attr_icon = "mdi:scale-balance"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "tare", "Tare scale")

    async def async_press(self) -> None:
        self.monitor.tare()


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    entities = [AnalyzeButton(m), AckButton(m), PauseButton(m), TestNotifyButton(m)]
    if m.weight_enabled and m.weight_mode == WEIGHT_MODE_SCALE:
        entities.append(TareButton(m))
    async_add_entities(entities)
