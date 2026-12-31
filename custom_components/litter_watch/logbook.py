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


OUTCOME_VERBS = {
    "poo_and_wee": "had a wee and a poo 💩",
    "poo": "had a poo 💩",
    "wee": "had a wee",
}
SEEN_WORDS = {"poo_and_wee": "wee + poo", "poo": "poo", "wee": "wee"}


def _duration(seconds: float | None) -> str | None:
    if not seconds:
        return None
    return f"{seconds / 60:.0f} min" if seconds >= 90 else f"{seconds:.0f} s"


def visit_summary(data: dict[str, Any]) -> str:
    """Short details for lists: '3 min · poo · soft stool · 4.21 kg'. Only what was seen."""
    parts = []
    if d := _duration(data.get("duration_s")):
        parts.append(d)
    if word := SEEN_WORDS.get(data.get("outcome") or ""):
        parts.append(word)
    stool = (data.get("stool") or {}).get("state")
    if stool in LITTER_WORDS and stool != "normal" and data.get("outcome") in ("poo", "poo_and_wee"):
        parts.append(LITTER_WORDS[stool])
    if data.get("weight_kg"):
        parts.append(f"{data['weight_kg']:.2f} kg")
    return " · ".join(parts)


def visit_sentence(data: dict[str, Any]) -> str:
    """'Goliath had a poo 💩 (3 min, 4.21 kg)'. Without a sighting: 'Colbie used the litter box (40 s)'."""
    cat = data.get("cat") or UNKNOWN_CAT
    who = cat if cat != UNKNOWN_CAT else "A cat"
    sentence = f"{who} {OUTCOME_VERBS.get(data.get('outcome') or '', 'used the litter box')}"
    extras = [x for x in (_duration(data.get("duration_s")),) if x]
    stool = (data.get("stool") or {}).get("state")
    if stool in LITTER_WORDS and stool != "normal" and data.get("outcome") in ("poo", "poo_and_wee"):
        extras.append(f"⚠️ {LITTER_WORDS[stool]}")
    if data.get("weight_kg"):
        extras.append(f"{data['weight_kg']:.2f} kg")
    return sentence + (f" ({', '.join(extras)})" if extras else "")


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
        entry: dict[str, Any] = {
            LOGBOOK_ENTRY_NAME: data.get("box", "Litter box"),
            LOGBOOK_ENTRY_MESSAGE: visit_sentence(data),
        }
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
