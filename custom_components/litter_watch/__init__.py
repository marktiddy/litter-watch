"""LitterWatch: litter box health monitoring with a camera, optional scale and local AI."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify

from .const import DOMAIN
from .monitor import LitterMonitor

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.IMAGE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

type LitterConfigEntry = ConfigEntry[LitterMonitor]

SET_CAT_SCHEMA = vol.Schema(
    {
        vol.Required("cat"): cv.string,
        vol.Optional("visit_id"): cv.string,
        vol.Optional("box"): cv.string,
        vol.Optional("save_as_reference", default=False): cv.boolean,
    }
)
RENAME_SCHEMA = vol.Schema(
    {vol.Required("old_name"): cv.string, vol.Required("new_name"): cv.string, vol.Optional("box"): cv.string}
)
SAVE_REF_SCHEMA = vol.Schema({vol.Required("cat"): cv.string, vol.Optional("box"): cv.string})


def _monitor(hass: HomeAssistant, box: str | None) -> LitterMonitor:
    entries = [
        e for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED and (box is None or box in (e.entry_id, e.title))
    ]
    if len(entries) != 1:
        raise ServiceValidationError("Name the litter box with 'box' (its title) when you have more than one.")
    return entries[0].runtime_data


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def set_cat(call: ServiceCall) -> None:
        await _monitor(hass, call.data.get("box")).async_correct_visit(
            call.data["cat"], call.data.get("visit_id"), call.data["save_as_reference"]
        )

    async def save_reference(call: ServiceCall) -> None:
        monitor = _monitor(hass, call.data.get("box"))
        await monitor.async_save_reference(call.data["cat"])

    async def rename_cat(call: ServiceCall) -> None:
        await _monitor(hass, call.data.get("box")).async_rename_cat(call.data["old_name"], call.data["new_name"])

    hass.services.async_register(DOMAIN, "set_cat", set_cat, schema=SET_CAT_SCHEMA)
    hass.services.async_register(DOMAIN, "rename_cat", rename_cat, schema=RENAME_SCHEMA)
    hass.services.async_register(DOMAIN, "save_reference_photo", save_reference, schema=SAVE_REF_SCHEMA)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LitterConfigEntry) -> bool:
    monitor = LitterMonitor(hass, entry)
    await monitor.async_start()
    entry.runtime_data = monitor
    _remove_entities_of_removed_cats(hass, entry, monitor)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _remove_entities_of_removed_cats(hass: HomeAssistant, entry: LitterConfigEntry, monitor: LitterMonitor) -> None:
    """Entities of a cat that is no longer in the list (renamed or removed) are deleted."""
    current = {slugify(name) for name in monitor.cat_names}
    ent_reg = er.async_get(hass)
    prefix = f"{entry.entry_id}_cat_"
    for ent in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if not ent.unique_id.startswith(prefix):
            continue
        rest = ent.unique_id[len(prefix):]
        if not any(rest.startswith(f"{slug}_") for slug in current):
            ent_reg.async_remove(ent.entity_id)


async def _async_reload(hass: HomeAssistant, entry: LitterConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LitterConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded
