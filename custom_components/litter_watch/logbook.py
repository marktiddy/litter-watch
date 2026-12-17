"""Readable Activity (logbook) entries for visits and alerts."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.components.logbook import LOGBOOK_ENTRY_ENTITY_ID, LOGBOOK_ENTRY_MESSAGE, LOGBOOK_ENTRY_NAME
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, EVENT_ALERT, EVENT_VISIT, UNKNOWN_CAT

LITTER_WORDS = {
    "normal": "normal stool",
    "soft": "soft stool",
    "diarrhea": "diarrhoea",
    "hard_pellets": "hard pellets",
    "blood": "possible blood",
}


def visit_summary(data: dict[str, Any]) -> str:
    """'used the litter box for 3 min · did business · normal stool · 4.21 kg'."""
    parts = []
    duration = data.get("duration_s")
    if duration:
        parts.append(f"{duration / 60:.0f} min" if duration >= 90 else f"{duration:.0f} s")
    business = data.get("business")
    if business is True:
        parts.append("did business")
    elif business is False:
        parts.append("nothing left behind")
    stool = (data.get("stool") or {}).get("state")
    if stool in LITTER_WORDS:
        parts.append(LITTER_WORDS[stool])
    if data.get("weight_kg"):
        parts.append(f"{data['weight_kg']:.2f} kg")
    return " · ".join(parts)


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, Any]]], None],
) -> None:
    ent_reg = er.async_get(hass)

    def history_entity(entry_id: str | None) -> str | None:
        if not entry_id:
            return None
        return ent_reg.async_get_entity_id("select", DOMAIN, f"{entry_id}_visit_history")

    @callback
    def describe_visit(event: Event) -> dict[str, Any]:
        data = event.data
        cat = data.get("cat") or UNKNOWN_CAT
        who = cat if cat != UNKNOWN_CAT else "A cat"
        summary = visit_summary(data)
        message = f"{who} used the litter box" + (f": {summary}" if summary else "")
        entry: dict[str, Any] = {LOGBOOK_ENTRY_NAME: data.get("box", "Litter box"), LOGBOOK_ENTRY_MESSAGE: message}
        if entity_id := history_entity(data.get("entry_id")):
            entry[LOGBOOK_ENTRY_ENTITY_ID] = entity_id
        return entry

    @callback
    def describe_alert(event: Event) -> dict[str, Any]:
        data = event.data
        entry: dict[str, Any] = {
            LOGBOOK_ENTRY_NAME: data.get("box", "Litter box"),
            LOGBOOK_ENTRY_MESSAGE: f"alert: {data.get('message', '')}",
        }
        if entity_id := history_entity(data.get("entry_id")):
            entry[LOGBOOK_ENTRY_ENTITY_ID] = entity_id
        return entry

    async_describe_event(DOMAIN, EVENT_VISIT, describe_visit)
    async_describe_event(DOMAIN, EVENT_ALERT, describe_alert)
