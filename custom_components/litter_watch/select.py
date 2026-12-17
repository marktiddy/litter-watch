"""Visit history picker: choose a past visit, see its photos and details."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LitterConfigEntry
from .entity import LitterEntity
from .logbook import visit_summary


class VisitHistorySelect(LitterEntity, SelectEntity):
    _attr_icon = "mdi:history"

    def __init__(self, monitor) -> None:
        super().__init__(monitor, "visit_history", "Visit history")

    @property
    def options(self) -> list[str]:
        return list(self.monitor.history_labels().values()) or ["No visits yet"]

    @property
    def current_option(self) -> str | None:
        visit = self.monitor.selected_visit()
        if visit is None:
            return "No visits yet"
        return self.monitor.history_labels().get(visit["id"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        v = self.monitor.selected_visit()
        if not v:
            return {}
        stool = v.get("stool") or {}
        return {
            "visit_id": v["id"],
            "start": v.get("start"),
            "cat": v.get("cat"),
            "identified_by": v.get("cat_source"),
            "summary": visit_summary(v),
            "duration_s": v.get("duration_s"),
            "weight_kg": v.get("weight_kg"),
            "did_business": v.get("business"),
            "litter": stool.get("state"),
            "litter_notes": stool.get("notes"),
            "ai_said": v.get("ai_cat"),
            "litter_box_said": v.get("box_cat"),
            "following_latest": self.monitor.history_follow_latest,
        }

    async def async_select_option(self, option: str) -> None:
        for visit_id, label in self.monitor.history_labels().items():
            if label == option:
                self.monitor.select_history(visit_id)
                return


async def async_setup_entry(
    hass: HomeAssistant, entry: LitterConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([VisitHistorySelect(entry.runtime_data)])
