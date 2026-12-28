"""Album art filling a speaker's card, and the cards dimmed at night
(protocol 20); and which MQTT devices are Nests."""

from __future__ import annotations

from datetime import timedelta
from io import BytesIO
import json

from PIL import Image
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (MockConfigEntry, async_fire_mqtt_message,
                                                          async_fire_time_changed)

from custom_components.fledge import art, cards
from custom_components.fledge.config_flow import options_from, thermostats
from custom_components.fledge.const import DOMAIN, PROTOCOL_NIGHT, needs, wants_night

SERIAL = "02AA01AC01160001"
CARDS = f"nestlocal/{SERIAL}/set/ui"
SPEAKER = "media_player.speaker"
ART = f"nestlocal/{SERIAL}/set/art/{SPEAKER}"
FULL = {SPEAKER: {"full_art": True}}


def _sent(mqtt_mock, topic: str) -> list:
    return [c.args[1] for c in mqtt_mock.async_publish.call_args_list if c.args[0] == topic]


async def _set_up(hass: HomeAssistant, **options) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL},
                            options={"entities": [], "wake": "chooser", **options})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _later(hass: HomeAssistant, seconds: float = 1) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


def _picture(size=(900, 900), mode="RGB", kind="JPEG") -> bytes:
    out = BytesIO()
    Image.new(mode, size, (10, 200, 30, 0)[:len(mode)]).save(out, kind)
    return out.getvalue()


def _playing(hass: HomeAssistant, data: bytes) -> None:
    from homeassistant.components.media_player import DATA_COMPONENT

    class Player:
        async def async_get_media_image(self):
            return data, "image/jpeg"

    class Players:
        def get_entity(self, entity_id):
            return Player() if entity_id == SPEAKER else None

    hass.data[DATA_COMPONENT] = Players()
    hass.states.async_set(SPEAKER, "playing", {"friendly_name": "Speaker", "entity_picture": "/art?1"})


def test_what_needs_protocol_20():
    night = lambda **n: {"glance_settings": {"night": n}}
    for options in ({}, {"speakers": {SPEAKER: {}}}, night(mode="sun"), night(mode="off", cards=True), {"glance_settings": None}):
        assert not wants_night(options), options
    assert wants_night({"speakers": FULL}) and wants_night(night(mode="sun", cards=True))
    assert needs([SPEAKER], night=True) == PROTOCOL_NIGHT == 20
    assert needs([SPEAKER]) == 6


def test_only_a_speaker_s_own_choice_is_kept():
    kept = options_from({"entities": [SPEAKER, "light.a"], "speakers": {**FULL, "media_player.gone": {"full_art": True},
                                                                       "light.a": {"full_art": True}}})
    assert kept["speakers"] == FULL
    assert "speakers" not in options_from({"entities": [SPEAKER], "speakers": {SPEAKER: {"full_art": False}}})


def test_art_made_for_print_is_made_again():
    small = _picture((400, 400))
    assert art.screen(small) is small, "small enough already: as it is"
    made = art.screen(_picture((400, 400), "CMYK"))
    with Image.open(BytesIO(made)) as image:
        assert image.mode == "RGB" and image.size == (480, 480), "four colours: as a screen takes it"


async def test_full_screen_art_is_sent_the_display_s_size(hass: HomeAssistant, mqtt_mock) -> None:
    _playing(hass, _picture())
    entry = await _set_up(hass, entities=[SPEAKER], speakers=FULL)
    assert json.loads(_sent(mqtt_mock, CARDS)[-1])["cards"][0]["full_art"] is True
    size = lambda data: Image.open(BytesIO(data)).size
    assert size(_sent(mqtt_mock, ART)[-1]) == (480, 480) and len(_sent(mqtt_mock, ART)[-1]) <= art.HEAVY

    issue = lambda: ir.async_get(hass).async_get_issue(DOMAIN, f"outdated_{SERIAL}")
    async_fire_mqtt_message(hass, f"nestlocal/{SERIAL}/ui/protocol", "19")
    await hass.async_block_till_done()
    await _later(hass)
    assert size(_sent(mqtt_mock, ART)[-1]) == (168, 168), "a build that can't fill it: its card's size"
    assert issue() is not None, "and a repair"
    async_fire_mqtt_message(hass, f"nestlocal/{SERIAL}/ui/protocol", "20")
    await hass.async_block_till_done()
    await _later(hass)
    assert size(_sent(mqtt_mock, ART)[-1]) == (480, 480), "updated: the display's again"
    assert issue() is None

    sent = len(_sent(mqtt_mock, ART))
    hass.states.async_set(SPEAKER, "paused", {"friendly_name": "Speaker", "entity_picture": "/art?1"})
    await _later(hass)
    assert len(_sent(mqtt_mock, ART)) == sent, "the same track: not sent again"
    hass.config_entries.async_update_entry(entry, options={"entities": [SPEAKER], "wake": "chooser"})
    await hass.async_block_till_done()
    await _later(hass)
    assert size(_sent(mqtt_mock, ART)[-1]) == (168, 168), "turned off: its card's size"
    assert "full_art" not in json.loads(_sent(mqtt_mock, CARDS)[-1])["cards"][0]


async def test_the_cards_dim_at_night_though_nothing_shows_the_glance(hass: HomeAssistant, mqtt_mock) -> None:
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
    hass.states.async_set("input_boolean.bedtime", "off")
    night = {"mode": "sensor", "entity": "input_boolean.bedtime", "cards": True, "level": 40}
    await _set_up(hass, entities=["light.lamp"], far="wake", near="wake", glance_settings={"night": night})
    shown = lambda: json.loads(_sent(mqtt_mock, CARDS)[-1])
    assert "night_dim" not in shown() and "glance" not in shown()
    hass.states.async_set("input_boolean.bedtime", "on")
    await hass.async_block_till_done()
    await _later(hass)
    assert shown()["night_dim"] == 0.4
    hass.states.async_set("input_boolean.bedtime", "off")
    await hass.async_block_till_done()
    await _later(hass)
    assert "night_dim" not in shown()


async def test_by_the_clock_the_night_comes_with_the_minute(hass: HomeAssistant, mqtt_mock, freezer) -> None:
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
    freezer.move_to(dt_util.start_of_local_day() + timedelta(hours=21, minutes=58))
    night = {"mode": "hours", "from": "22:00", "until": "07:00", "cards": True}
    await _set_up(hass, entities=["light.lamp"], far="wake", near="wake", glance_settings={"night": night})
    shown = lambda: json.loads(_sent(mqtt_mock, CARDS)[-1])
    assert "night_dim" not in shown()
    for _ in range(4):
        freezer.tick(timedelta(seconds=61))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert shown()["night_dim"] == 0.6, "nothing changed but the time"


async def test_the_night_s_glance_alone_leaves_the_cards(hass: HomeAssistant, mqtt_mock) -> None:
    hass.states.async_set("input_boolean.bedtime", "on")
    night = {"mode": "sensor", "entity": "input_boolean.bedtime"}
    await _set_up(hass, far="glance", near="wake", glance_settings={"night": night})
    shown = json.loads(_sent(mqtt_mock, CARDS)[-1])
    assert shown["glance"]["night"] is True and "night_dim" not in shown, "as before"


async def test_the_panel_and_the_options_keep_full_screen_art(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    hass.states.async_set(SPEAKER, "idle", {"friendly_name": "Speaker"})
    entry = await _set_up(hass, entities=[SPEAKER])
    client = await hass_ws_client(hass)
    save = {"type": "fledge/save", "entry_id": entry.entry_id, "wake": "chooser", "entities": [SPEAKER]}
    await client.send_json({"id": 1, **save, "speakers": FULL})
    assert (await client.receive_json())["success"] and entry.options["speakers"] == FULL
    await client.send_json({"id": 2, **save})
    assert (await client.receive_json())["success"] and entry.options["speakers"] == FULL, "an older panel: kept"
    await client.send_json({"id": 3, "type": "fledge/preview", "entities": [SPEAKER], "speakers": FULL})
    assert (await client.receive_json())["result"]["cards"][SPEAKER]["full_art"] is True
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entities": [SPEAKER], "wake": "chooser", "far": "wake", "near": "wake", "card_idle": 20})
    assert result["type"] is FlowResultType.CREATE_ENTRY and entry.options["speakers"] == FULL
    await client.send_json({"id": 4, **save, "speakers": {}})
    assert (await client.receive_json())["success"] and "speakers" not in entry.options


async def test_a_nest_s_boiler_isn_t_a_nest(hass: HomeAssistant) -> None:
    mqtt = MockConfigEntry(domain="mqtt")
    mqtt.add_to_hass(hass)
    devices = dr.async_get(hass)
    nest = devices.async_get_or_create(config_entry_id=mqtt.entry_id, identifiers={("mqtt", f"nestlocal_{SERIAL}")},
                                       serial_number=SERIAL)
    # As Fledge announces it, and as unfr0zen did, whose device may still be there.
    for boiler in (f"boiler_nestlocal_{SERIAL}", f"nestlocal_{SERIAL}_boiler"):
        devices.async_get_or_create(config_entry_id=mqtt.entry_id, identifiers={("mqtt", boiler)})
    assert thermostats(hass) == {SERIAL: nest}
