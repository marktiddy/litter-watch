"""Config and options flow."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector as sel
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_AI_IDENTIFY,
    CONF_ALERT_HOURS,
    CONF_AI_STOOL,
    CONF_AI_VERIFY,
    CONF_ANALYSIS_DELAY,
    CONF_CAMERA,
    CONF_CAMERA_MOTION,
    CONF_CROP,
    CONF_CATS,
    CONF_FREQ_COUNT,
    CONF_FREQ_WINDOW,
    CONF_ID_PRIORITY,
    CONF_CSV_LOG,
    CONF_LONG_VISIT,
    CONF_LOOK_INTERVAL,
    CONF_STUCK_MINUTES,
    CONF_MAX_CAT_WEIGHT,
    CONF_MAX_DAILY,
    CONF_MIN_CAT_WEIGHT,
    CONF_MIN_VISIT,
    CONF_NAME,
    CONF_NO_VISIT_HOURS,
    CONF_NOTIFY,
    CONF_NOTIFY_VISITS,
    CONF_OLLAMA_MODEL,
    CONF_OLLAMA_URL,
    CONF_NO_BUSINESS_COUNT,
    CONF_POLL_INTERVAL,
    CONF_POPUR_DEVICE,
    CONF_PRESENCE,
    CONF_PRESENCE_OFF_DELAY,
    CONF_RETENTION,
    CONF_SENSITIVITY,
    CONF_WEIGHT_ENABLED,
    CONF_WEIGHT_ENTITY,
    CONF_WEIGHT_MODE,
    CONF_WEIGHT_TOLERANCE,
    DEFAULTS,
    DOMAIN,
    ID_AI,
    ID_LITTER_BOX,
    ID_WEIGHT,
    OPTIONAL_KEYS,
    SECTION_AI,
    SECTION_ALERTS,
    SECTION_DETECTION,
    SECTION_WEIGHT,
    SECTIONS,
    WEIGHT_MODE_CAT,
    WEIGHT_MODE_SCALE,
)
from .helpers import CatParseError, parse_cats, parse_crop
from .ollama import OllamaClient, OllamaError, model_available


def _num(min_: float, max_: float, step: float, unit: str | None = None) -> sel.NumberSelector:
    cfg: dict[str, Any] = {"min": min_, "max": max_, "step": step, "mode": sel.NumberSelectorMode.BOX}
    if unit:
        cfg["unit_of_measurement"] = unit
    return sel.NumberSelector(sel.NumberSelectorConfig(**cfg))


def _opt(key: str, cur: dict[str, Any]) -> vol.Optional:
    """Optional field pre-filled with the current value but clearable."""
    value = cur.get(key)
    return vol.Optional(key, description={"suggested_value": value} if value else None)


def build_schema(cur: dict[str, Any], include_name: bool) -> vol.Schema:
    c = {**DEFAULTS, **cur}
    fields: dict[Any, Any] = {}
    if include_name:
        fields[vol.Required(CONF_NAME, default=c[CONF_NAME])] = sel.TextSelector()
    fields[vol.Required(CONF_CAMERA, default=c[CONF_CAMERA]) if c[CONF_CAMERA] else vol.Required(CONF_CAMERA)] = (
        sel.EntitySelector(sel.EntitySelectorConfig(domain="camera"))
    )
    fields[_opt(CONF_POPUR_DEVICE, c)] = sel.DeviceSelector(
        sel.DeviceSelectorConfig(integration="popur_s7")
    )
    fields[_opt(CONF_PRESENCE, c)] = sel.EntitySelector(
        sel.EntitySelectorConfig(domain=["binary_sensor", "input_boolean"])
    )
    fields[vol.Optional(CONF_CATS, default=c[CONF_CATS])] = sel.TextSelector(
        sel.TextSelectorConfig(multiline=True)
    )

    detection = vol.Schema(
        {
            vol.Required(CONF_PRESENCE_OFF_DELAY, default=c[CONF_PRESENCE_OFF_DELAY]): _num(0, 300, 1, "s"),
            vol.Required(CONF_MIN_VISIT, default=c[CONF_MIN_VISIT]): _num(0, 120, 1, "s"),
            vol.Required(CONF_CAMERA_MOTION, default=c[CONF_CAMERA_MOTION]): sel.BooleanSelector(),
            vol.Required(CONF_POLL_INTERVAL, default=c[CONF_POLL_INTERVAL]): _num(1, 30, 1, "s"),
            vol.Required(CONF_SENSITIVITY, default=c[CONF_SENSITIVITY]): _num(1, 50, 0.5, "%"),
            _opt(CONF_CROP, c): sel.TextSelector(),
        }
    )
    weight = vol.Schema(
        {
            vol.Required(CONF_WEIGHT_ENABLED, default=c[CONF_WEIGHT_ENABLED]): sel.BooleanSelector(),
            _opt(CONF_WEIGHT_ENTITY, c): sel.EntitySelector(
                sel.EntitySelectorConfig(domain=["sensor", "number", "input_number"])
            ),
            vol.Required(CONF_WEIGHT_MODE, default=c[CONF_WEIGHT_MODE]): sel.SelectSelector(
                sel.SelectSelectorConfig(
                    options=[WEIGHT_MODE_CAT, WEIGHT_MODE_SCALE],
                    translation_key="weight_mode",
                    mode=sel.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_MIN_CAT_WEIGHT, default=c[CONF_MIN_CAT_WEIGHT]): _num(0.2, 5, 0.1, "kg"),
            vol.Required(CONF_MAX_CAT_WEIGHT, default=c[CONF_MAX_CAT_WEIGHT]): _num(2, 25, 0.5, "kg"),
            vol.Required(CONF_WEIGHT_TOLERANCE, default=c[CONF_WEIGHT_TOLERANCE]): _num(0.05, 3, 0.05, "kg"),
        }
    )
    ai = vol.Schema(
        {
            _opt(CONF_OLLAMA_URL, c): sel.TextSelector(sel.TextSelectorConfig(type=sel.TextSelectorType.URL)),
            vol.Required(CONF_OLLAMA_MODEL, default=c[CONF_OLLAMA_MODEL]): sel.TextSelector(),
            vol.Required(CONF_AI_VERIFY, default=c[CONF_AI_VERIFY]): sel.BooleanSelector(),
            vol.Required(CONF_AI_IDENTIFY, default=c[CONF_AI_IDENTIFY]): sel.BooleanSelector(),
            vol.Required(CONF_ID_PRIORITY, default=c[CONF_ID_PRIORITY]): sel.SelectSelector(
                sel.SelectSelectorConfig(
                    options=[ID_AI, ID_LITTER_BOX, ID_WEIGHT],
                    translation_key="identify_priority",
                    mode=sel.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_AI_STOOL, default=c[CONF_AI_STOOL]): sel.BooleanSelector(),
            vol.Required(CONF_ANALYSIS_DELAY, default=c[CONF_ANALYSIS_DELAY]): _num(0, 600, 1, "s"),
            vol.Required(CONF_LOOK_INTERVAL, default=c[CONF_LOOK_INTERVAL]): _num(5, 120, 1, "s"),
        }
    )
    alerts = vol.Schema(
        {
            _opt(CONF_NOTIFY, c): sel.TextSelector(),
            vol.Required(CONF_NOTIFY_VISITS, default=c[CONF_NOTIFY_VISITS]): sel.BooleanSelector(),
            vol.Required(CONF_LONG_VISIT, default=c[CONF_LONG_VISIT]): _num(0, 60, 0.5, "min"),
            vol.Required(CONF_STUCK_MINUTES, default=c[CONF_STUCK_MINUTES]): _num(0, 120, 1, "min"),
            vol.Required(CONF_FREQ_COUNT, default=c[CONF_FREQ_COUNT]): _num(0, 20, 1),
            vol.Required(CONF_FREQ_WINDOW, default=c[CONF_FREQ_WINDOW]): _num(10, 360, 5, "min"),
            vol.Required(CONF_NO_BUSINESS_COUNT, default=c[CONF_NO_BUSINESS_COUNT]): _num(0, 20, 1),
            vol.Required(CONF_MAX_DAILY, default=c[CONF_MAX_DAILY]): _num(0, 50, 1),
            vol.Required(CONF_NO_VISIT_HOURS, default=c[CONF_NO_VISIT_HOURS]): _num(0, 96, 1, "h"),
            vol.Required(CONF_ALERT_HOURS, default=c[CONF_ALERT_HOURS]): _num(0, 168, 1, "h"),
            vol.Required(CONF_RETENTION, default=c[CONF_RETENTION]): _num(1, 365, 1, "days"),
            vol.Required(CONF_CSV_LOG, default=c[CONF_CSV_LOG]): sel.BooleanSelector(),
        }
    )
    fields[vol.Required(SECTION_DETECTION)] = section(detection, {"collapsed": True})
    fields[vol.Required(SECTION_WEIGHT)] = section(weight, {"collapsed": not c[CONF_WEIGHT_ENABLED]})
    fields[vol.Required(SECTION_AI)] = section(ai, {"collapsed": False})
    fields[vol.Required(SECTION_ALERTS)] = section(alerts, {"collapsed": True})
    return vol.Schema(fields)


def flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """Sections -> flat options dict; cleared optional fields become None."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in SECTIONS and isinstance(value, dict):
            flat.update(value)
        else:
            flat[key] = value
    for key in OPTIONAL_KEYS:
        value = flat.get(key)
        flat[key] = value.strip() if isinstance(value, str) and value.strip() else None
    return flat


async def validate(hass: HomeAssistant, data: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Return (errors, description placeholders)."""
    errors: dict[str, str] = {}
    placeholders = {"error_detail": "", "models": ""}
    try:
        parse_cats(data.get(CONF_CATS))
    except CatParseError as err:
        errors[CONF_CATS] = "invalid_cats"
        placeholders["error_detail"] = str(err)
    try:
        parse_crop(data.get(CONF_CROP))
    except ValueError as err:
        errors["base"] = "invalid_crop"
        placeholders["error_detail"] = str(err)
    if data.get(CONF_WEIGHT_ENABLED) and not data.get(CONF_WEIGHT_ENTITY) and not data.get(CONF_POPUR_DEVICE):
        errors["base"] = "weight_entity_required"
    if data[CONF_MIN_CAT_WEIGHT] >= data[CONF_MAX_CAT_WEIGHT]:
        errors["base"] = "weight_range"
    if url := data.get(CONF_OLLAMA_URL):
        client = OllamaClient(async_get_clientsession(hass), url, data[CONF_OLLAMA_MODEL])
        try:
            models = await client.list_models()
        except OllamaError as err:
            errors["base"] = "cannot_connect"
            placeholders["error_detail"] = str(err)
        else:
            if not model_available(data[CONF_OLLAMA_MODEL], models):
                errors["base"] = "model_not_found"
                placeholders["models"] = ", ".join(sorted(models)) or "none installed"
            data[CONF_OLLAMA_URL] = client.url
    notify = data.get(CONF_NOTIFY)
    if notify:
        domain, _, service = notify.partition(".")
        if not service:
            domain, service = "notify", notify
        if not hass.services.has_service(domain, service):
            errors["base"] = "notify_not_found"
    return errors, placeholders


class LitterWatchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a litter box."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error_detail": "", "models": ""}
        current: dict[str, Any] = {}
        if user_input is not None:
            data = flatten(user_input)
            current = data
            await self.async_set_unique_id(data[CONF_CAMERA])
            self._abort_if_unique_id_configured()
            errors, placeholders = await validate(self.hass, data)
            if not errors:
                return self.async_create_entry(title=data[CONF_NAME], data={}, options=data)
        return self.async_show_form(
            step_id="user",
            data_schema=build_schema(current, include_name=True),
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return LitterWatchOptionsFlow()


class LitterWatchOptionsFlow(OptionsFlow):
    """Change settings later."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error_detail": "", "models": ""}
        current = {**self.config_entry.options}
        if user_input is not None:
            data = {CONF_NAME: current.get(CONF_NAME, self.config_entry.title), **flatten(user_input)}
            current = data
            errors, placeholders = await validate(self.hass, data)
            if not errors:
                return self.async_create_entry(data=data)
        return self.async_show_form(
            step_id="init",
            data_schema=build_schema(current, include_name=False),
            errors=errors,
            description_placeholders=placeholders,
        )
