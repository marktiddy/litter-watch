"""Auto-link to a Popur S7 set up with the popur_s7 integration.

Entity unique ids used by popur_s7 (BookCatKid/popur-s7-ha 0.3.x):
  <device_id>_cat_present   binary_sensor  on while a cat is in the box
  <device_id>_cleaning      binary_sensor  on while the drum is cleaning
  <device_id>_cat_presence  sensor         no_cat / cat_exist / cat_left / cat_done_business
  <device_id>_cat_weight    sensor         weight of the last cat (g)
  pet_<pet_id>_visit        event          visit_recorded: weight_g, duration_s, record_time
Pet entities sit on a device per pet, named after the pet in the Popur app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

POPUR_DOMAIN = "popur_s7"
_PET_VISIT = re.compile(r"^pet_(\d+)_visit$")


@dataclass
class PopurLink:
    device_id: str
    name: str
    presence: str | None = None
    cleaning: str | None = None
    outcome: str | None = None
    cat_weight: str | None = None
    clean_delay: str | None = None  # number entity, minutes between the cat leaving and the rake
    pets: dict[str, str] = field(default_factory=dict)  # pet name -> event entity


def device_for_entity(hass: HomeAssistant, entity_id: str | None) -> str | None:
    """Device id if the entity belongs to popur_s7."""
    if not entity_id:
        return None
    entry = er.async_get(hass).async_get(entity_id)
    if entry and entry.platform == POPUR_DOMAIN:
        return entry.device_id
    return None


def resolve(hass: HomeAssistant, device_id: str) -> PopurLink | None:
    """Find the Popur entities that LitterWatch uses."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    device = dev_reg.async_get(device_id)
    if device is None:
        return None
    link = PopurLink(device_id=device_id, name=device.name_by_user or device.name or "Popur S7")
    for ent in er.async_entries_for_device(ent_reg, device_id, include_disabled_entities=False):
        if ent.platform != POPUR_DOMAIN:
            continue
        uid = ent.unique_id
        if uid.endswith("_cat_present") and ent.domain == "binary_sensor":
            link.presence = ent.entity_id
        elif uid.endswith("_cleaning") and ent.domain == "binary_sensor":
            link.cleaning = ent.entity_id
        elif uid.endswith("_cat_presence") and ent.domain == "sensor":
            link.outcome = ent.entity_id
        elif uid.endswith("_cat_weight") and ent.domain == "sensor":
            link.cat_weight = ent.entity_id
        elif uid.endswith("_clean_delay") and ent.domain == "number":
            link.clean_delay = ent.entity_id

    # Pets are household-wide and live on their own devices in the same entry.
    for config_entry_id in device.config_entries:
        for ent in er.async_entries_for_config_entry(ent_reg, config_entry_id):
            if ent.platform != POPUR_DOMAIN or ent.domain != "event" or ent.disabled:
                continue
            if not _PET_VISIT.match(ent.unique_id):
                continue
            pet_dev = dev_reg.async_get(ent.device_id) if ent.device_id else None
            name = None
            if pet_dev is not None:
                name = pet_dev.name_by_user or pet_dev.name
            if not name or name == "Pet":
                name = f"Pet {_PET_VISIT.match(ent.unique_id).group(1)}"
            link.pets[name] = ent.entity_id
    return link
