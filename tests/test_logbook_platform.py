import pytest

from homeassistant.setup import async_setup_component

from .test_litter_watch import setup


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Recorder must start before hass for the logbook."""
    yield


async def test_logbook_platform_registers(hass, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo")
    hass.config.components.add("frontend")  # the real frontend package is not installed in CI
    assert await async_setup_component(hass, "logbook", {})
    await hass.async_block_till_done()
    from homeassistant.components.logbook.const import DOMAIN as LB
    cfg = hass.data[LB]
    assert "litter_watch_visit" in cfg.external_events and "litter_watch_alert" in cfg.external_events
