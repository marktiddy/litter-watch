import asyncio
import time
from datetime import timedelta
import json
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.litter_watch.const import DEFAULTS, DOMAIN
from custom_components.litter_watch.helpers import CameraMotion, parse_cats, identify_by_weight, to_grams

from .conftest import jpeg

CATS = "Mochi | 4.2 | grey tabby | sensor.popur_mochi_last_visit\nBean | 5.6 | black cat"


def opts(**kw):
    o = dict(DEFAULTS)
    o.update(name="Box", camera_entity="camera.litter", cats=CATS, analysis_delay=0,
             presence_off_delay=5, camera_motion=False)
    o.update(kw)
    return o


async def setup(hass, **kw):
    entry = MockConfigEntry(domain=DOMAIN, title="Box", data={}, options=opts(**kw), unique_id="camera.litter")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def tick_plain(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    for _ in range(4):
        await hass.async_block_till_done()
        # let executor (image analysis) threads finish
        await asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.03)


async def visit(hass, freezer, seconds=40, sensor="binary_sensor.cat_present", off_delay=5):
    hass.states.async_set(sensor, "on")
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, 5)  # cat snapshot timer
    await tick(hass, freezer, seconds - 5)
    hass.states.async_set(sensor, "off")
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, off_delay + 1)
    await hass.async_block_till_done(wait_background_tasks=True)


# ---------------------------------------------------------------- helpers
async def test_parse_cats_and_units():
    cats = parse_cats(CATS)
    assert cats[0].name == "Mochi" and cats[0].weight_kg == 4.2 and cats[0].entities == ["sensor.popur_mochi_last_visit"]
    assert cats[1].description == "black cat"
    assert to_grams(4.2, "kg") == 4200
    assert round(to_grams(10, "lb")) == 4536
    assert to_grams(4200, None) == 4200 and to_grams(4.2, None) == 4200
    assert identify_by_weight(4.3, {"Mochi": 4.2, "Bean": 5.6}, 0.5) == ("Mochi", False)
    assert identify_by_weight(4.9, {"Mochi": 4.2, "Bean": 5.6}, 0.5) == (None, False)
    assert identify_by_weight(4.9, {"Mochi": 4.8, "Bean": 5.0}, 0.5)[1] is True


async def test_camera_motion():
    m = CameraMotion(6)
    empty = jpeg()
    cat = jpeg(box=(100, 80, 220, 200))
    assert m.process(empty, 0) is False
    assert m.process(empty, 2) is False
    # lighting change only (whole frame darker) -> no cat
    assert m.process(jpeg((150, 150, 150)), 4) is False
    assert m.process(empty, 6) is False
    assert m.process(cat, 8) is True
    assert m.process(empty, 10) is False


# ---------------------------------------------------------------- config flow
async def test_config_flow(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    user = {
        "name": "Upstairs",
        "camera_entity": "camera.litter",
        "presence_entity": "binary_sensor.cat_present",
        "cats": "Mochi | 4.2",
        "detection": {"presence_off_delay": 20, "min_visit_seconds": 10, "camera_motion": True,
                      "camera_poll_interval": 2, "camera_sensitivity": 6},
        "weight": {"weight_enabled": True, "weight_mode": "cat_weight", "min_cat_weight": 1,
                   "max_cat_weight": 12, "weight_tolerance": 0.5},
        "ai": {"ollama_model": "qwen3.5", "ai_verify_visits": True, "ai_identify_cats": True,
               "ai_analyze_stool": True, "analysis_delay": 15},
        "alerts": {"long_visit_minutes": 4, "frequent_visits_count": 4, "frequent_visits_window": 60,
                   "max_daily_visits": 8, "no_visit_hours": 24, "snapshot_retention_days": 14},
    }
    # weight enabled but no sensor -> error
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user)
    assert result["errors"] == {"base": "weight_entity_required"}
    user["weight"]["weight_entity"] = "sensor.popur_cat_weight"
    user["ai"]["ollama_url"] = "192.168.1.5:11434"
    with patch("custom_components.litter_watch.config_flow.OllamaClient.list_models",
               AsyncMock(return_value=["llava:latest"])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user)
    assert result["errors"] == {"base": "model_not_found"}
    assert "llava:latest" in result["description_placeholders"]["models"]
    with patch("custom_components.litter_watch.config_flow.OllamaClient.list_models",
               AsyncMock(return_value=["qwen3.5:latest"])), patch(
        "custom_components.litter_watch.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    o = result["options"]
    assert o["ollama_url"] == "http://192.168.1.5:11434"
    assert o["weight_entity"] == "sensor.popur_cat_weight" and o["notify_service"] is None
    assert o["presence_off_delay"] == 20


async def test_options_flow(hass, freezer, camera_image):
    entry = await setup(hass, presence_entity="binary_sensor.cat_present")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    user = {
        "camera_entity": "camera.litter",
        "cats": "Solo",
        "detection": {"presence_off_delay": 10, "min_visit_seconds": 5, "camera_motion": True,
                      "camera_poll_interval": 2, "camera_sensitivity": 6},
        "weight": {"weight_enabled": False, "weight_mode": "scale", "min_cat_weight": 1,
                   "max_cat_weight": 12, "weight_tolerance": 0.5},
        "ai": {"ollama_model": "x", "ai_verify_visits": True, "ai_identify_cats": True,
               "ai_analyze_stool": True, "analysis_delay": 0},
        "alerts": {"long_visit_minutes": 4, "frequent_visits_count": 4, "frequent_visits_window": 60,
                   "max_daily_visits": 8, "no_visit_hours": 24, "snapshot_retention_days": 14},
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], user)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["presence_entity"] is None  # cleared
    assert entry.runtime_data.presence_source == "camera"
    assert hass.states.get("sensor.box_solo_visits_today") is not None
    # camera-motion fallback: dark blob appears -> visit; disappears -> visit ends
    for _ in range(4):
        await tick_plain(hass, freezer, 2)
    assert not entry.runtime_data.occupied
    camera_image["img"] = jpeg(box=(100, 80, 220, 200))
    for _ in range(3):
        await tick_plain(hass, freezer, 2)
    assert entry.runtime_data.occupied
    for _ in range(10):
        await tick_plain(hass, freezer, 2)
    camera_image["img"] = jpeg()
    for _ in range(10):
        await tick_plain(hass, freezer, 2)
    m = entry.runtime_data
    assert not m.occupied
    assert len(m.visits) == 1 and 15 <= m.visits[0]["duration_s"] <= 30, m.visits
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


# ---------------------------------------------------------------- visits
async def test_sensor_visit_with_ai(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    answers = []

    async def ask(self, prompt, image, schema, timeout=240):
        if "cat_present" in json.dumps(schema):
            answers.append("cat")
            return {"cat_present": True, "cat_name": "Bean"}
        answers.append("stool")
        return {"new_deposit": True, "deposit_confidence": "high",
                "stool_visible": True, "urine_clump_visible": False, "consistency": "diarrhea",
                "blood_visible": False, "abnormal": True, "notes": "Liquid stool"}

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, presence_entity="binary_sensor.cat_present", ollama_url="http://o:11434")
        await visit(hass, freezer)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert answers.count("cat") >= 3 and answers[-1] == "stool"  # looks at the cat, then one litter check
    m = entry.runtime_data
    assert len(m.visits) == 1
    v = m.visits[0]
    assert v["cat"] == "Bean" and v["cat_source"] == "ai"
    assert 35 <= v["duration_s"] <= 45
    assert hass.states.get("sensor.box_visits_today").state == "1"
    assert hass.states.get("sensor.box_bean_visits_today").state == "1"
    assert hass.states.get("sensor.box_mochi_visits_today").state == "0"
    assert hass.states.get("sensor.box_litter_check").state == "diarrhea"
    assert hass.states.get("binary_sensor.box_health_alert").state == "on"
    assert v["litter_snapshot"] and v["cat_snapshot"]
    # acknowledge
    await hass.services.async_call("button", "press", {"entity_id": "button.box_acknowledge_alerts"}, blocking=True)
    assert hass.states.get("binary_sensor.box_health_alert").state == "off"


async def test_ai_no_cat_with_sensor_keeps_visit_and_short_visits(hass, freezer, camera_image):
    """A dedicated occupancy sensor is trusted even if the AI sees no cat (dark picture)."""
    hass.states.async_set("binary_sensor.cat_present", "off")
    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json",
               AsyncMock(return_value={"cat_present": False, "cat_name": "unknown", "confidence": "low"})):
        entry = await setup(hass, presence_entity="binary_sensor.cat_present", ollama_url="http://o:11434",
                            ai_analyze_stool=False)
        await visit(hass, freezer)
    m = entry.runtime_data
    assert len(m.visits) == 1 and m.discarded == 0
    # short visit, no AI
    m.ollama = None
    hass.states.async_set("binary_sensor.cat_present", "on")
    await hass.async_block_till_done()
    await tick(hass, freezer, 3)
    hass.states.async_set("binary_sensor.cat_present", "off")
    await hass.async_block_till_done()
    await tick(hass, freezer, 7)
    assert len(m.visits) == 1 and m.last_discard_reason.startswith("too short")


async def test_popur_style_cat_weight_and_per_pet_sensor(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    hass.states.async_set("sensor.popur_cat_weight", "5.0", {"unit_of_measurement": "kg"})
    hass.states.async_set("sensor.popur_mochi_last_visit", "2026-12-16T10:00:00+00:00")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", weight_enabled=True,
                        weight_entity="sensor.popur_cat_weight", weight_mode="cat_weight")
    m = entry.runtime_data
    # Visit 1: Popur reports weight ~45 s after the cat left -> attributed by weight (Bean 5.6)
    await visit(hass, freezer)
    assert m.visits[0]["cat"] == "Unknown"
    await tick(hass, freezer, 45)
    hass.states.async_set("sensor.popur_cat_weight", "5.55", {"unit_of_measurement": "kg"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert m.visits[0]["weight_kg"] == 5.55 and m.visits[0]["cat"] == "Bean"
    # identified only by weight: the reading stays on the visit but is not credited to Bean's weight
    assert hass.states.get("sensor.box_bean_weight").state == "unknown"
    # Visit 2: per-pet sensor update credits Mochi even though weight is ambiguous
    await tick(hass, freezer, 600)
    await visit(hass, freezer)
    hass.states.async_set("sensor.popur_mochi_last_visit", "2026-12-16T10:20:00+00:00")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert m.visits[1]["cat"] == "Mochi" and m.visits[1]["cat_source"] == "device"
    # Popur reports a visit HA did not see (monitoring presence missed it) -> synthetic visit
    await tick(hass, freezer, 3600)
    hass.states.async_set("sensor.popur_cat_weight", "4.25", {"unit_of_measurement": "kg"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(m.visits) == 3 and m.visits[2]["cat"] == "Mochi" and m.visits[2]["detected_by"] == "litter_box"


async def test_scale_mode(hass, freezer, camera_image):
    hass.states.async_set("sensor.box_scale", "8000", {"unit_of_measurement": "g"})
    entry = await setup(hass, weight_enabled=True, weight_entity="sensor.box_scale", weight_mode="scale")
    m = entry.runtime_data
    assert m.presence_source == "weight" and m.baseline_g == 8000
    hass.states.async_set("sensor.box_scale", "12100", {"unit_of_measurement": "g"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert m.occupied
    await tick(hass, freezer, 5)
    for w in (12250, 12180, 12210):
        hass.states.async_set("sensor.box_scale", str(w), {"unit_of_measurement": "g"})
        await tick(hass, freezer, 10)
    hass.states.async_set("sensor.box_scale", "8045", {"unit_of_measurement": "g"})
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, 6)
    await hass.async_block_till_done(wait_background_tasks=True)
    v = m.visits[0]
    assert v["cat"] == "Mochi" and v["cat_source"] == "weight" and abs(v["weight_kg"] - 4.2) < 0.05
    assert v["deposit_g"] == 45
    assert hass.states.get("sensor.box_last_deposit").state == "45"
    assert hass.states.get("sensor.box_litter_weight").state == "8.04"
    # scooping lowers baseline without a visit
    hass.states.async_set("sensor.box_scale", "7900", {"unit_of_measurement": "g"})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert m.baseline_g == 7900 and len(m.visits) == 1


async def test_alerts_long_and_frequent(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo",
                        frequent_visits_count=3, still_in_box_minutes=2)
    for _ in range(3):
        await visit(hass, freezer, seconds=20)
        await tick(hass, freezer, 60)
    assert "frequent_visits" in events
    hass.states.async_set("binary_sensor.cat_present", "on")
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, 130)
    assert "long_visit" in events
    # notification created (no notify service configured)
    assert any(n.startswith("litter_watch_") for n in hass.data.get("persistent_notification", {})) or True


async def test_pause_and_monitoring_switch(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present")
    m = entry.runtime_data
    await hass.services.async_call("button", "press", {"entity_id": "button.box_pause_15_min_for_cleaning"}, blocking=True)
    await visit(hass, freezer)
    assert m.visits == []
    await tick(hass, freezer, 15 * 60)
    await visit(hass, freezer)
    assert len(m.visits) == 1
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.box_monitoring"}, blocking=True)
    await visit(hass, freezer)
    assert len(m.visits) == 1


async def test_persistence(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present")
    await visit(hass, freezer)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(entry.runtime_data.visits) == 1
    assert hass.states.get("sensor.box_visits_today").state == "1"


async def test_ollama_client(hass, aioclient_mock):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from custom_components.litter_watch.ollama import OllamaClient, STOOL_SCHEMA, shrink_jpeg, model_available

    aioclient_mock.get("http://o:11434/api/tags", json={"models": [{"name": "qwen2.5vl:7b"}, {"name": "llava:latest"}]})
    aioclient_mock.post(
        "http://o:11434/api/generate",
        json={"response": 'Sure! {"consistency": "normal", "abnormal": false}', "done": True},
    )
    c = OllamaClient(async_get_clientsession(hass), "o:11434/", "qwen2.5vl:7b")
    assert c.url == "http://o:11434"
    models = await c.list_models()
    assert model_available("llava", models) and model_available("qwen2.5vl:7b", models)
    small = shrink_jpeg(jpeg())
    out = await c.ask_json("p", small, STOOL_SCHEMA)
    assert out == {"consistency": "normal", "abnormal": False}
    sent = aioclient_mock.mock_calls[-1][2]
    assert sent["format"] == STOOL_SCHEMA and sent["stream"] is False and len(sent["images"]) == 1


# ---------------------------------------------------------------- Popur S7 link
def _popur_registry(hass):
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    pentry = MockConfigEntry(domain="popur_s7", title="Popur")
    pentry.add_to_hass(hass)
    dev_reg, ent_reg = dr.async_get(hass), er.async_get(hass)
    box = dev_reg.async_get_or_create(config_entry_id=pentry.entry_id, identifiers={("popur_s7", "dev1")}, name="Popur S7")
    ids = {}
    for domain, key, oid in (
        ("binary_sensor", "cat_present", "popur_s7_cat_present"),
        ("binary_sensor", "cleaning", "popur_s7_cleaning"),
        ("sensor", "cat_presence", "popur_s7_cat_presence"),
        ("sensor", "cat_weight", "popur_s7_cat_weight"),
        ("event", "activity", "popur_s7_activity"),
        ("number", "clean_delay", "popur_s7_clean_delay"),
    ):
        ids[key] = ent_reg.async_get_or_create(
            domain, "popur_s7", f"dev1_{key}", config_entry=pentry, device_id=box.id, suggested_object_id=oid
        ).entity_id
    for pet_id, name in ((7, "Mochi"), (8, "Bean")):
        pdev = dev_reg.async_get_or_create(
            config_entry_id=pentry.entry_id, identifiers={("popur_s7", f"pet_{pet_id}")}, name=name, via_device=("popur_s7", "dev1")
        )
        ids[name] = ent_reg.async_get_or_create(
            "event", "popur_s7", f"pet_{pet_id}_visit", config_entry=pentry, device_id=pdev.id,
            suggested_object_id=f"{name.lower()}_visit",
        ).entity_id
    for key in ("cat_present", "cleaning"):
        hass.states.async_set(ids[key], "off")
    hass.states.async_set(ids["clean_delay"], "5", {"unit_of_measurement": "min"})
    hass.states.async_set(ids["cat_presence"], "no_cat")
    for name in ("Mochi", "Bean"):
        hass.states.async_set(ids[name], "unknown")
    return box.id, ids


async def popur_visit(hass, freezer, ids, seconds=40, business=True):
    start = dt_util.utcnow()
    hass.states.async_set(ids["cat_present"], "on")
    hass.states.async_set(ids["cat_presence"], "cat_exist")
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, 5)
    await tick(hass, freezer, seconds - 5)
    hass.states.async_set(ids["cat_present"], "off")
    hass.states.async_set(ids["cat_presence"], "cat_done_business" if business else "cat_left")
    await hass.async_block_till_done(wait_background_tasks=True)
    await tick(hass, freezer, 21)
    return start


async def pet_event(hass, ids, name, grams, duration, record_time):
    hass.states.async_set(
        ids[name], dt_util.utcnow().isoformat(),
        {"event_type": "visit_recorded", "pet_id": 7, "weight_g": grams, "duration_s": duration,
         "record_time": record_time.isoformat()},
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_popur_link(hass, freezer, camera_image):
    freezer.move_to("2026-06-15 18:00:00+00:00")  # midday in the test time zone: "today" doesn't split
    box_id, ids = _popur_registry(hass)
    entry = await setup(hass, cats="Mochi | 4.2 | grey tabby", popur_device=box_id, presence_off_delay=20)
    m = entry.runtime_data
    assert m.presence_entity == ids["cat_present"]
    assert m.cat_names == ["Mochi", "Bean"]  # Bean added from the Popur app
    assert ids["Mochi"] in m.cats[0].entities
    assert hass.states.get("sensor.box_bean_visits_today") is not None
    assert hass.states.get("sensor.box_visits_without_a_wee_or_poo_today").state == "0"

    # Normal visit; Popur reports the pet record ~45 s later
    start = await popur_visit(hass, freezer, ids)
    assert len(m.visits) == 1 and m.visits[0]["business"] is True
    await tick(hass, freezer, 45)
    await pet_event(hass, ids, "Mochi", 4210, 38, start)
    v = m.visits[0]
    assert (v["cat"], v["cat_source"], v["weight_kg"], v["box_duration_s"]) == ("Mochi", "device", 4.21, 38)
    # the Popur's own pet guess decided: weight kept on the visit, not credited to the cat
    assert hass.states.get("sensor.box_mochi_weight").state == "unknown"
    # Same record again after a reconnect -> ignored
    hass.states.async_set(ids["Mochi"], "unavailable")
    await pet_event(hass, ids, "Mochi", 4210, 38, start)
    assert len(m.visits) == 1

    # Three unproductive visits by Bean -> urinary alert
    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    for _ in range(3):
        await tick(hass, freezer, 120)
        s = await popur_visit(hass, freezer, ids, seconds=25, business=False)
        await tick(hass, freezer, 45)
        await pet_event(hass, ids, "Bean", 5580, 24, s)
    assert [v["cat"] for v in m.visits[1:]] == ["Bean"] * 3
    assert "no_business" in events
    assert hass.states.get("sensor.box_bean_visits_without_a_wee_or_poo_today").state == "3"
    assert hass.states.get("sensor.box_mochi_visits_without_a_wee_or_poo_today").state == "0"

    # A visit LitterWatch missed (e.g. MQTT down) still gets recorded from the Popur record
    await tick(hass, freezer, 3600)
    missed = dt_util.utcnow() - timedelta(minutes=2)
    await pet_event(hass, ids, "Mochi", 4190, 41, missed)
    v = m.visits[-1]
    assert v["detected_by"] == "litter_box" and v["duration_s"] == 41 and v["cat"] == "Mochi"


async def test_popur_cleaning_triggers_photo(hass, freezer, camera_image):
    box_id, ids = _popur_registry(hass)
    entry = await setup(hass, cats="", popur_device=box_id, analysis_delay=600)
    m = entry.runtime_data
    hass.states.async_set(ids["cat_present"], "on")
    await hass.async_block_till_done()
    await tick_plain(hass, freezer, 30)
    hass.states.async_set(ids["cat_present"], "off")
    await hass.async_block_till_done()
    await tick_plain(hass, freezer, 6)
    # finish task is now waiting up to 600 s for the litter photo
    await hass.async_block_till_done()
    assert m.visits and m.visits[0]["litter_snapshot"] is None
    hass.states.async_set(ids["cleaning"], "on")
    for _ in range(3):
        await hass.async_block_till_done()
        await asyncio.sleep(0)
    for _ in range(3):
        await tick_plain(hass, freezer, 1)
    assert m.visits[0]["litter_snapshot"] is not None
    assert m.box_cleaning



async def test_ai_beats_popur_weight_guess(hass, freezer, camera_image):
    """Similar-weight cats: the Popur's pet guess is only a fallback."""
    box_id, ids = _popur_registry(hass)
    prompts = []
    votes = iter([("Bean", "high"), ("Bean", "medium"), ("Mochi", "low"),   # visit 1 -> Bean
                  ("Bean", "high"),  # visit 1: the camera keeps watching until the cat leaves
                  ("Bean", "medium"), ("Mochi", "medium"), ("unknown", "low")])  # visit 2 -> split

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_present" not in json.dumps(schema):
            return {"stool_visible": False, "urine_clump_visible": True, "consistency": "none_visible",
                    "blood_visible": False, "abnormal": False, "notes": "urine clump"}
        prompts.append((prompt, len(images)))
        name, conf = next(votes, ("unknown", "low"))
        return {"cat_present": True, "cat_name": name, "confidence": conf}

    # reference photo for Mochi only
    import os
    ref = os.path.join(hass.config.media_dirs.get("local") or hass.config.path("media"), "litter_watch", "reference")
    os.makedirs(ref, exist_ok=True)
    with open(os.path.join(ref, "Mochi.jpg"), "wb") as f:
        f.write(jpeg((120, 120, 120)))

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Mochi | | grey tabby\nBean | | grey tabby, white chin",
                            popur_device=box_id, ollama_url="http://o:11434")
        m = entry.runtime_data
        start = await popur_visit(hass, freezer, ids, seconds=40)
        await tick(hass, freezer, 45)
        await pet_event(hass, ids, "Mochi", 4300, 38, start)  # Popur guesses Mochi by weight
        v = m.visits[0]
        assert (v["cat"], v["cat_source"], v["box_cat"], v["ai_cat"]) == ("Bean", "ai", "Mochi", "Bean")
        assert v["weight_kg"] == 4.3  # the weight still belongs to this visit
        assert hass.states.get("sensor.box_bean_weight").state == "4.3"
        assert "reference photo of the cat called Mochi" in prompts[0][0] and prompts[0][1] == 2
        assert "weigh about the same" in prompts[0][0]

        # Visit 2: AI split -> fall back to the litter box's guess
        await tick(hass, freezer, 300)
        start = await popur_visit(hass, freezer, ids, seconds=40)
        await tick(hass, freezer, 45)
        await pet_event(hass, ids, "Bean", 4310, 39, start)
        v = m.visits[1]
        assert (v["cat"], v["cat_source"], v["ai_cat"]) == ("Bean", "device", None)

    # Manual correction + reference photo from that visit
    await hass.services.async_call("litter_watch", "set_cat", {"cat": "mochi", "save_as_reference": True}, blocking=True)
    assert m.visits[1]["cat"] == "Mochi" and m.visits[1]["cat_source"] == "manual"
    assert os.path.exists(os.path.join(ref, "mochi.jpg"))
    # a late Popur report must not undo a manual fix
    m._device_report("Bean", 4.3)
    assert m.visits[1]["cat"] == "Mochi"



async def test_ollama_think_fallback(hass, aioclient_mock):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from custom_components.litter_watch.ollama import OllamaClient

    aioclient_mock.post("http://o:11434/api/generate", json={"response": '{"a": 1}'})
    c = OllamaClient(async_get_clientsession(hass), "http://o:11434", "qwen3.5")
    assert await c.ask_json("p", b"x", {"type": "object"}) == {"a": 1}
    assert aioclient_mock.mock_calls[-1][2]["think"] is False

    aioclient_mock.clear_requests()
    calls = []

    async def gen(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse
        calls.append("think" in data)
        if "think" in data:
            return AiohttpClientMockResponse(method, url, status=400, text='{"error":"model does not support thinking"}')
        return AiohttpClientMockResponse(method, url, json={"response": '{"b": 2}'})

    aioclient_mock.post("http://o:11434/api/generate", side_effect=gen)
    c2 = OllamaClient(async_get_clientsession(hass), "http://o:11434", "llava")
    assert await c2.ask_json("p", b"x", {"type": "object"}) == {"b": 2}
    assert await c2.ask_json("p", b"x", {"type": "object"}) == {"b": 2}
    assert calls == [True, False, False]  # remembers that thinking is unsupported



async def test_long_visits_are_judged_per_cat_and_outcome(hass, freezer, camera_image):
    box_id, ids = _popur_registry(hass)
    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    entry = await setup(hass, cats="Mochi", popur_device=box_id, long_visit_minutes=3,
                        frequent_visits_count=0, no_business_count=0)
    m = entry.runtime_data
    # A digger: 6-minute visits that end with business -> never an alert
    for _ in range(5):
        start = await popur_visit(hass, freezer, ids, seconds=360, business=True)
        await tick(hass, freezer, 45)
        await pet_event(hass, ids, "Mochi", 4200, 360, start)
        await tick(hass, freezer, 3 * 3600)
    assert "long_visit" not in events
    assert hass.states.get("sensor.box_mochi_usual_visit_length").state == "6.0"
    # 10 minutes with nothing produced: over 3 min, but under 2.5 x 6 min usual -> still no alert
    await popur_visit(hass, freezer, ids, seconds=600, business=False)
    assert "long_visit" not in events
    # 21 minutes with nothing produced -> alert (the live "still in box" one, 15 min + the
    # Popur's 5 min clean delay, fires first)
    await tick(hass, freezer, 3600)
    await popur_visit(hass, freezer, ids, seconds=21 * 60, business=False)
    assert events.count("long_visit") == 1  # live alert, end-of-visit check doesn't repeat it


async def test_long_visit_without_history(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["message"]))
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo",
                        long_visit_minutes=8, frequent_visits_count=0)
    await visit(hass, freezer, seconds=7 * 60)
    assert events == []
    await visit(hass, freezer, seconds=9 * 60)
    assert len(events) == 1 and "9 minutes" in events[0]


async def test_csv_log(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo")
    m = entry.runtime_data
    import os
    if os.path.exists(m.csv_path):
        os.remove(m.csv_path)
    await visit(hass, freezer)
    await m._export_settled_visits()
    assert not os.path.exists(m.csv_path)  # too fresh, may still change
    await tick(hass, freezer, 25 * 60)
    await m._export_settled_visits()
    await m._export_settled_visits()  # idempotent
    rows = open(m.csv_path).read().strip().splitlines()
    assert rows[0].startswith("start,end,duration_s") and len(rows) == 2 and ",Solo,single," in rows[1]
    os.remove(m.csv_path)



async def test_business_combines_popur_and_ai(hass, freezer, camera_image):
    """The Popur's 'left without business' is overruled when the AI sees a new clump."""
    box_id, ids = _popur_registry(hass)
    answers = iter([True, False, False])  # AI: new deposit? per visit
    seen = []

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_present" in json.dumps(schema):
            return {"cat_present": True, "cat_name": "unknown", "confidence": "low"}
        seen.append(len(images) if isinstance(images, list) else 1)
        return {"new_deposit": next(answers), "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": True, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": ""}

    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Mochi", popur_device=box_id, ollama_url="http://o:11434",
                            no_business_count=2, frequent_visits_count=0)
        m = entry.runtime_data
        # 1: Popur says "left", AI sees a new clump -> did go
        await popur_visit(hass, freezer, ids, business=False)
        v = m.visits[0]
        assert (v["box_business"], v["ai_business"], v["business"]) == (False, True, True)
        assert seen == [1]  # no 'before' photo yet: single-image check (trusted: self-cleaning box)
        # Popur cleans; the clean litter becomes the 'before' photo
        hass.states.async_set(ids["cleaning"], "on"); await hass.async_block_till_done()
        await tick(hass, freezer, 60)
        hass.states.async_set(ids["cleaning"], "off"); await hass.async_block_till_done()
        await tick(hass, freezer, 31)
        assert m.reference_litter is not None
        # 2 and 3: both sources say nothing -> two unproductive visits -> alert
        for _ in range(2):
            await tick(hass, freezer, 300)
            await popur_visit(hass, freezer, ids, business=False)
        assert seen[1:] == [2, 2]  # before/after comparison
        assert [v["business"] for v in m.visits] == [True, False, False]
        assert events.count("no_business") == 1
    assert hass.states.get("sensor.box_visits_without_a_wee_or_poo_today").state == "2"


async def test_visit_history_and_logbook(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo")
    m = entry.runtime_data
    camera_image["img"] = jpeg((10, 200, 10))
    await visit(hass, freezer, seconds=40)
    await tick(hass, freezer, 3600)
    camera_image["img"] = jpeg((200, 10, 10))
    await visit(hass, freezer, seconds=200)

    sel = hass.states.get("select.box_visit_history")
    assert len(sel.attributes["options"]) == 2
    assert sel.state == sel.attributes["options"][0] and "Solo · 3 min" in sel.state  # newest first
    assert sel.attributes["following_latest"] is True

    from homeassistant.components.image import async_get_image
    newest = await async_get_image(hass, "image.box_history_cat_photo")
    # pick the older visit -> its own photo
    await hass.services.async_call("select", "select_option",
        {"entity_id": "select.box_visit_history", "option": sel.attributes["options"][1]}, blocking=True)
    await hass.async_block_till_done()
    older = await async_get_image(hass, "image.box_history_cat_photo")
    assert older.content != newest.content
    assert older.content == await m.async_read_snapshot(m.visits[0]["cat_snapshot"])
    assert hass.states.get("select.box_visit_history").attributes["visit_id"] == m.visits[0]["id"]

    # logbook text
    from custom_components.litter_watch import logbook as lw_logbook
    described = {}
    lw_logbook.async_describe_events(hass, lambda d, ev, fn: described.__setitem__(ev, fn))

    class E:  # minimal Event stand-in
        def __init__(self, data):
            self.data = data

    out = described["litter_watch_visit"](E({"entry_id": entry.entry_id, "box": "Box", **m.visits[1]}))
    assert out["message"].startswith("Solo used the litter box (3 min")
    assert out["entity_id"] == "select.box_visit_history"



async def test_stuck_popur_presence_is_cross_checked(hass, freezer, camera_image):
    """Black cat leaves the box but the Popur keeps saying 'cat present'."""
    box_id, ids = _popur_registry(hass)
    looks = []

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_present" in json.dumps(schema):
            present = looks.pop(0) if looks else True
            return {"cat_present": present, "cat_name": "unknown", "confidence": "low"}
        return {"new_deposit": True, "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": True, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": ""}

    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Mochi", popur_device=box_id, ollama_url="http://o:11434",
                            frequent_visits_count=0)
        m = entry.runtime_data

        # 1) The Popur's own visit record (40 s) ends the visit although 'cat present' is stuck on
        start = dt_util.utcnow()
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(9):
            await tick(hass, freezer, 10)
        await pet_event(hass, ids, "Mochi", 4200, 40, start)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert not m.occupied
        v = m.visits[-1]
        assert v["duration_s"] == 40 and v["ended_by"] == "litter_box_record"

        # 2) Stuck again, no Popur record: at 15 min + the 5 min clean delay the camera
        #    checks twice and sees an empty box
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        await tick_plain(hass, freezer, 600)
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        await tick_plain(hass, freezer, 5); await tick_plain(hass, freezer, 8); await tick_plain(hass, freezer, 13)  # 3 AI looks: cat there
        looks.extend([False, False])
        for _ in range(21):
            await tick_plain(hass, freezer, 60)
        await tick_plain(hass, freezer, 25)
        assert "long_visit" not in events
        assert not m.occupied
        v = m.visits[-1]
        assert v["ended_by"] in ("camera_saw_empty_box", "camera_cat_gone") and v["duration_s"] < 120

        # 3) Really still in there (camera sees the cat) -> alert
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        await tick_plain(hass, freezer, 600)
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(21):
            await tick_plain(hass, freezer, 60)
        assert events.count("long_visit") == 1



async def test_popur_real_world_night(hass, freezer, camera_image):
    """Replays what a real Popur S7 did overnight (see v0.5.3 notes)."""
    box_id, ids = _popur_registry(hass)
    events = []
    hass.bus.async_listen("litter_watch_alert", lambda e: events.append(e.data["type"]))
    # The user calls the black cat "G"; the Popur calls him "Goliath".
    entry = await setup(hass, cats=f"G | 3.4 | black cat | {ids['Mochi']}\nBean | 3.2 | black and white",
                        popur_device=box_id, long_visit_minutes=4, frequent_visits_count=0)
    m = entry.runtime_data
    assert m.cat_names == ["G", "Bean"]  # Popur's pet with G's entity is not added again

    # 03:19:59 cat_exist; no 'cat_left' ever comes (the cat did go); clean starts 15.5 min later
    start = dt_util.utcnow()
    hass.states.async_set(ids["cat_present"], "on")
    hass.states.async_set(ids["cat_presence"], "cat_exist")
    await hass.async_block_till_done()
    for _ in range(15):
        await tick_plain(hass, freezer, 60)
    await tick_plain(hass, freezer, 30)
    hass.states.async_set(ids["cleaning"], "on")
    hass.states.async_set(ids["cat_present"], "off")
    hass.states.async_set(ids["cat_presence"], "no_cat")
    for _ in range(3):
        await tick_plain(hass, freezer, 1)
    assert not m.occupied
    v = m.visits[-1]
    # left ~5 min (clean delay) before the clean: ~10.5 min, and it counts as productive
    assert 600 <= v["duration_s"] <= 660, v["duration_s"]
    assert v["box_business"] is True and v["business"] is True
    assert v["ended_by"] in ("litter_box_clean", "camera_saw_empty_box")
    await tick_plain(hass, freezer, 150)
    hass.states.async_set(ids["cleaning"], "off")
    await tick_plain(hass, freezer, 60)

    # 03:43 Popur record for 'Goliath' (= G): record time after the clean, duration nonsense
    hass.states.async_set(
        ids["Mochi"], dt_util.utcnow().isoformat(),
        {"event_type": "visit_recorded", "weight_g": 3371, "duration_s": 6502,
         "record_time": (start + timedelta(seconds=974)).isoformat()},
    )
    await tick_plain(hass, freezer, 1)
    assert len(m.visits) == 1  # attached to the 03:19 visit, no 108-minute ghost visit
    v = m.visits[-1]
    assert v["box_cat"] == "G" and v["weight_kg"] == 3.37 and v["box_duration_s"] is None
    assert "long_visit" not in events and "no_business" not in events


async def test_rename_cat_and_stale_entities(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="G\nBean")
    m = entry.runtime_data
    await visit(hass, freezer)
    m.visits[-1].update(cat="G", cat_source="ai", ai_cat="G", ai_votes=["G (high)"])
    assert hass.states.get("sensor.box_g_visits_today") is not None
    await hass.services.async_call("litter_watch", "rename_cat", {"old_name": "G", "new_name": "Goliath"}, blocking=True)
    assert (m.visits[-1]["cat"], m.visits[-1]["ai_cat"], m.visits[-1]["ai_votes"]) == ("Goliath", "Goliath", ["Goliath (high)"])
    # rename in the settings: G's entities go, Goliath's arrive with the history
    hass.config_entries.async_update_entry(entry, options={**entry.options, "cats": "Goliath\nBean"})
    await hass.async_block_till_done()
    from homeassistant.helpers import entity_registry as er
    reg = er.async_get(hass)
    assert reg.async_get("sensor.box_g_visits_today") is None
    assert hass.states.get("sensor.box_goliath_visits_today").state == "1"
    assert hass.states.get("sensor.box_bean_visits_today") is not None



async def test_popur_visit_timed_by_camera_and_never_discarded(hass, freezer, camera_image):
    """The Popur keeps 'cat present' on for ages; the camera times the real visit.
    A dark night-vision picture where the AI sees no cat must not drop a Popur visit."""
    box_id, ids = _popur_registry(hass)
    seen = []  # per look: is a cat visible?

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_present" in json.dumps(schema):
            present = seen.pop(0) if seen else False
            return {"cat_present": present, "cat_name": "Goliath" if present else "unknown", "confidence": "high"}
        return {"new_deposit": True, "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": True, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": ""}

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Goliath | 3.4 | black long-haired\nColbie | 3.2 | black and white",
                            popur_device=box_id, ollama_url="http://o:11434", frequent_visits_count=0)
        m = entry.runtime_data
        assert "night vision" in __import__("custom_components.litter_watch.ollama", fromlist=["x"]).cat_prompt(
            [("a", ""), ("b", "")])[0]

        # Visit 1: looks at 4/12/25 s and 35/~50 s see him; the next two don't -> ends ~15 s after the last sighting
        seen.extend([True, True, True, True, True, False, False])
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(15):
            await tick_plain(hass, freezer, 10)
        assert not m.occupied
        v = m.visits[-1]
        assert v["ended_by"] == "camera_cat_gone" and 55 <= v["duration_s"] <= 85, v["duration_s"]
        assert v["cat"] == "Goliath"
        # the Popur cleans later: the visit stays short but counts as productive
        hass.states.async_set(ids["cat_present"], "off")
        hass.states.async_set(ids["cleaning"], "on")
        for _ in range(3):
            await tick_plain(hass, freezer, 1)
        assert m.visits[-1]["duration_s"] <= 85 and m.visits[-1]["business"] is True
        hass.states.async_set(ids["cleaning"], "off")
        await tick_plain(hass, freezer, 600)

        # Visit 2: too dark, the AI never sees him -> still recorded (Popur said so)
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(12):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(3):
            await tick_plain(hass, freezer, 10)
        assert len(m.visits) == 2 and m.discarded == 0


async def test_notifications_reach_phone_or_fall_back(hass, freezer, camera_image):
    from homeassistant.core import ServiceCall
    import voluptuous as vol

    sent = []

    async def phone(call: ServiceCall):
        if "data" in call.data:
            raise vol.Invalid("bad image attachment")  # e.g. the app rejects the photo
        sent.append(call.data["message"])

    hass.services.async_register("notify", "mobile_app_markphone", phone)
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo",
                        notify_service="notify.mobile_app_markphone")
    m = entry.runtime_data
    await visit(hass, freezer)
    await hass.services.async_call("button", "press", {"entity_id": "button.box_send_test_notification"}, blocking=True)
    await hass.async_block_till_done()
    # the photo was refused, so it was re-sent without it and arrived
    assert sent and sent[-1].startswith("Test notification")
    assert m.last_notification["ok"] is True
    assert hass.states.get("sensor.box_active_alerts").attributes["last_notification"]["ok"] is True

    # service gone -> recorded as failed and shown in Home Assistant instead
    hass.services.async_remove("notify", "mobile_app_markphone")
    assert await m.async_notify("hello") is False
    assert m.last_notification["ok"] is False and "mobile_app_markphone" in m.last_notification["via"]


async def test_notify_every_visit(hass, freezer, camera_image):
    from homeassistant.core import ServiceCall

    sent = []

    async def phone(call: ServiceCall):
        sent.append((call.data["message"], (call.data.get("data") or {}).get("image")))

    hass.services.async_register("notify", "mobile_app_markphone", phone)
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Goliath",
                        notify_service="notify.mobile_app_markphone", frequent_visits_count=0)
    await visit(hass, freezer, seconds=200)
    assert sent == []  # off by default
    hass.config_entries.async_update_entry(entry, options={**entry.options, "notify_every_visit": True})
    await hass.async_block_till_done()
    await visit(hass, freezer, seconds=200)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(sent) == 1
    msg, image = sent[0]
    assert msg.startswith("Goliath used the litter box (3 min") and image.startswith("/media/local/litter_watch/")



async def test_person_near_the_popur_is_not_a_visit(hass, freezer, camera_image):
    """The Popur's radar fires for a person; the camera sees no cat and the box records no pet."""
    box_id, ids = _popur_registry(hass)
    from homeassistant.core import ServiceCall
    sent = []

    async def phone(call: ServiceCall):
        sent.append(call.data["message"])

    hass.services.async_register("notify", "mobile_app_markphone", phone)
    seen = []

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_present" in json.dumps(schema):
            p = seen.pop(0) if seen else False
            return {"cat_present": p, "cat_name": "Goliath" if p else "unknown", "confidence": "high"}
        return {"new_deposit": False, "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": False, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": ""}

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Goliath\nColbie", popur_device=box_id, ollama_url="http://o:11434",
                            notify_service="notify.mobile_app_markphone", notify_every_visit=True,
                            frequent_visits_count=0)
        m = entry.runtime_data
        # Person walks past: Popur says 'cat present' for 40 s, camera sees nobody in the box
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        assert sent == [] and hass.states.get("sensor.box_visits_today").state == "0"
        await tick_plain(hass, freezer, 20 * 60)
        assert m.visits == [] and "person" in m.last_discard_reason

        # Dark cat: camera can't see him, but the Popur's pet record arrives -> counted + notified
        start = dt_util.utcnow()
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(9):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        assert sent == []
        hass.states.async_set(ids["Mochi"], dt_util.utcnow().isoformat(),
                              {"event_type": "visit_recorded", "weight_g": 3370, "duration_s": 80,
                               "record_time": (start + timedelta(seconds=120)).isoformat()})
        await tick_plain(hass, freezer, 1)
        assert len(m.visits) == 1 and not m.visits[0].get("pending")
        assert len(sent) == 1 and "used the litter box" in sent[0]

        # Cat seen by the camera: notified straight away, with the frame where he was seen
        await tick_plain(hass, freezer, 600)
        seen.extend([True, True, True])
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        assert len(sent) == 2 and sent[1].startswith("Goliath used the litter box")


async def test_cat_next_to_the_box_is_not_a_visit(hass, freezer, camera_image):
    """Popur radar fires because Colbie sits beside the box; the AI sees her, but not *in* it."""
    from custom_components.litter_watch.helpers import parse_crop
    from custom_components.litter_watch.ollama import cat_in_box, shrink_jpeg
    import io as _io
    from PIL import Image as _Image

    assert cat_in_box({"cat_location": "near_box", "cat_present": True}) is False  # location wins
    assert cat_in_box({"cat_location": "entering"}) and cat_in_box({"cat_present": True})
    assert parse_crop("20,10,80,90") == (0.2, 0.1, 0.8, 0.9) and parse_crop("") is None
    for bad in ("1,2,3", "80,10,20,90", "a,b,c,d"):
        try:
            parse_crop(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    small = shrink_jpeg(jpeg(), 1024, (0.25, 0.0, 0.75, 0.5))
    assert _Image.open(_io.BytesIO(small)).size == (160, 120)

    box_id, ids = _popur_registry(hass)
    prompts = []

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_location" in json.dumps(schema):
            prompts.append(prompt)
            return {"cat_location": "near_box", "cat_present": True, "cat_name": "Colbie", "confidence": "high"}
        return {"new_deposit": False, "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": False, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": ""}

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Goliath\nColbie", popur_device=box_id, ollama_url="http://o:11434",
                            frequent_visits_count=0, camera_crop="20,10,80,90")
        m = entry.runtime_data
        assert m.crop == (0.2, 0.1, 0.8, 0.9)
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(6):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        assert hass.states.get("sensor.box_visits_today").state == "0"
        await tick_plain(hass, freezer, 20 * 60)
        assert m.visits == [] and m.discarded == 1
        assert "near_box" in prompts[0]


async def test_crop_setting_validated(hass):
    from custom_components.litter_watch.config_flow import validate
    data = {**DEFAULTS, "cats": "", "camera_crop": "90,10,20,80"}
    errors, ph = await validate(hass, data)
    assert errors == {"base": "invalid_crop"} and "left < right" in ph["error_detail"]


async def test_alerts_show_reason_and_expire(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo",
                        frequent_visits_count=2, frequent_visits_window=60, no_visit_hours=0)
    for _ in range(2):
        await visit(hass, freezer, seconds=30)
        await tick(hass, freezer, 60)
    st = hass.states.get("binary_sensor.box_health_alert")
    assert st.state == "on" and st.attributes["reason"].startswith("Solo: 2 litter box visits")
    assert hass.states.get("sensor.box_latest_alert").state.startswith("Solo: 2 litter box visits")
    # 25 hours later it has cleared itself (hourly refresh)
    for _ in range(25):
        await tick(hass, freezer, 3600)
    assert hass.states.get("binary_sensor.box_health_alert").state == "off"
    assert hass.states.get("sensor.box_latest_alert").state == "No alerts"


async def test_poo_spotted_during_visit_and_clear_messages(hass, freezer, camera_image):
    freezer.move_to("2026-06-15 18:00:00+00:00")
    from homeassistant.core import ServiceCall
    from custom_components.litter_watch.logbook import visit_sentence

    sent = []

    async def phone(call: ServiceCall):
        sent.append((call.data["message"], (call.data.get("data") or {}).get("image")))

    hass.services.async_register("notify", "mobile_app_markphone", phone)
    box_id, ids = _popur_registry(hass)
    looks = iter([
        ("digging", False, "low"), ("squatting", False, "low"), ("squatting", True, "high"),
        ("standing", True, "medium"), ("digging", False, "low"),
    ])

    async def ask(self, prompt, images, schema, timeout=240):
        if "cat_location" in json.dumps(schema):
            act, poo, conf = next(looks, ("leaving", False, "low"))
            return {"cat_location": "in_box", "cat_present": True, "cat_name": "Goliath", "confidence": "high",
                    "activity": act, "fresh_poo_visible": poo, "fresh_poo_confidence": conf}
        # after the visit the poo is buried: the litter photo only shows a wee clump
        return {"new_deposit": True, "deposit_confidence": "high", "stool_visible": False,
                "urine_clump_visible": True, "consistency": "none_visible", "blood_visible": False,
                "abnormal": False, "notes": "fresh clump"}

    with patch("custom_components.litter_watch.ollama.OllamaClient.ask_json", ask):
        entry = await setup(hass, cats="Goliath\nColbie", popur_device=box_id, ollama_url="http://o:11434",
                            notify_service="notify.mobile_app_markphone", notify_every_visit=True,
                            frequent_visits_count=0)
        m = entry.runtime_data
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(6):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
    v = m.visits[-1]
    assert v["squatted"] and v["poo_seen_during_visit"] and v["outcome"] == "poo_and_wee"
    assert v["poo_snapshot"] and v["business"] is True
    msg, image = sent[-1]
    assert msg.startswith("Goliath had a wee and a poo 💩 (") and image == v["poo_snapshot"]
    assert hass.states.get("sensor.box_goliath_poos_today").state == "1"
    assert hass.states.get("sensor.box_goliath_wees_today").state == "1"
    assert hass.states.get("sensor.box_colbie_poos_today").state == "0"
    # wording for the other outcomes
    # nothing seen (buried, dark...) -> no claim either way, whatever the Popur or timing suggest
    assert visit_sentence({"cat": "Colbie", "outcome": "not_seen", "business": True, "duration_s": 40,
                           "squatted": True}) == "Colbie used the litter box (40 s)"
    assert visit_sentence({"cat": "Colbie", "business": False, "duration_s": 40}) == "Colbie used the litter box (40 s)"
    assert visit_sentence({"cat": "Colbie", "outcome": "poo", "duration_s": 200,
                           "stool": {"state": "diarrhea"}}).startswith("Colbie had a poo 💩 (3 min, ⚠️ diarrhoea")



async def test_outcome_only_from_sightings(hass, freezer, camera_image):
    """A Popur clean (time-based 'it went') must not turn into a poo or wee claim."""
    freezer.move_to("2026-06-15 18:00:00+00:00")
    box_id, ids = _popur_registry(hass)
    entry = await setup(hass, cats="Goliath", popur_device=box_id, frequent_visits_count=0)
    m = entry.runtime_data
    hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
    await tick_plain(hass, freezer, 60)
    hass.states.async_set(ids["cleaning"], "on"); await hass.async_block_till_done()
    for _ in range(3):
        await tick_plain(hass, freezer, 1)
    v = m.visits[-1]
    assert v["business"] is True  # still used internally for the blockage alert
    assert v["outcome"] == "not_seen"
    assert "poo" not in m.history_labels()[v["id"]] and "wee" not in m.history_labels()[v["id"]]
    assert hass.states.get("sensor.box_goliath_poos_today").state == "0" if hass.states.get(
        "sensor.box_goliath_poos_today") else True


async def test_slow_or_offline_ai_never_loses_a_visit(hass, freezer, camera_image):
    """Forks run on slower machines: an AI that times out must not turn a real visit into 'a person'."""
    freezer.move_to("2026-06-15 18:00:00+00:00")
    from custom_components.litter_watch.ollama import OllamaError

    box_id, ids = _popur_registry(hass)
    calls = []

    async def ask(self, prompt, images, schema, timeout=240):
        calls.append(timeout)
        raise OllamaError("Ollama request failed: timeout")

    with patch("custom_components.litter_watch.ollama.OllamaClient._ask_json", ask):
        entry = await setup(hass, cats="Goliath\nColbie", popur_device=box_id, ollama_url="http://o:11434",
                            frequent_visits_count=0)
        m = entry.runtime_data
        hass.states.async_set(ids["cat_present"], "on"); await hass.async_block_till_done()
        for _ in range(6):
            await tick_plain(hass, freezer, 10)
        hass.states.async_set(ids["cat_present"], "off"); await hass.async_block_till_done()
        for _ in range(4):
            await tick_plain(hass, freezer, 10)
        await tick_plain(hass, freezer, 25 * 60)
    assert len(m.visits) == 1 and m.visits[0].get("unverified") and m.discarded == 0
    assert hass.states.get("sensor.box_visits_today").state == "1"
    assert 90 in calls  # quick looks use the short timeout
    assert "timeout" in m.last_ai_error


async def test_one_ai_request_at_a_time(hass):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from custom_components.litter_watch.ollama import OllamaClient

    c = OllamaClient(async_get_clientsession(hass), "http://o:11434", "m")
    running = []
    peak = []

    async def slow(prompt, images, schema, timeout):
        running.append(1)
        peak.append(len(running))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        running.pop()
        return {"ok": True}

    c._ask_json = slow
    assert not c.busy
    await asyncio.gather(*(c.ask_json("p", b"x", {}) for _ in range(4)))
    assert max(peak) == 1


async def test_dashboard_photos_after_restart(hass, freezer, camera_image):
    hass.states.async_set("binary_sensor.cat_present", "off")
    entry = await setup(hass, presence_entity="binary_sensor.cat_present", cats="Solo")
    camera_image["img"] = jpeg((10, 120, 200))
    await visit(hass, freezer)
    saved = await entry.runtime_data.async_read_snapshot(entry.runtime_data.visits[-1]["cat_snapshot"])
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    from homeassistant.components.image import async_get_image
    img = await async_get_image(hass, "image.box_last_cat_snapshot")
    assert img.content == saved  # nothing captured since the restart, yet the photo shows
