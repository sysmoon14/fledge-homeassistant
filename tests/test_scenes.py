"""Scenes cards: several scenes on one card."""

from __future__ import annotations

from datetime import timedelta
import json

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (MockConfigEntry, async_fire_mqtt_message, async_fire_time_changed,
                                                                    async_mock_service)

from custom_components.fledge import scenes
from custom_components.fledge.config_flow import with_faces
from custom_components.fledge.const import DOMAIN, needs

from test_faces import COMMANDS, SERIAL, _published, _thermostat

CARD = "fledge_scenes.a1b2c3"


def _get(**named: tuple[str, str]):
    states = {f"scene.{k}": State(f"scene.{k}", when, {"friendly_name": name}) for k, (name, when) in named.items()}
    return states.get


def test_the_scene_run_last_shows_and_one_never_run_does_not():
    get = _get(evening=("Evening", "2026-12-20T18:00:00+00:00"), sleep=("Sleep", "2026-12-23T21:41:33+00:00"), day=("Day", "unknown"))
    chosen = scenes.settings({"scenes": ["scene.day", "scene.evening", "scene.sleep", "scene.gone", "scene.day"]})
    card = scenes.card(CARD, chosen, get)
    assert card["options"] == ["Day", "Evening", "Sleep"], "in order, once each, less one Home Assistant doesn't know"
    assert (card["kind"], card["id"], card["name"], card["current"]) == ("options", CARD, "Scenes", "Sleep")
    assert scenes.card(CARD, scenes.settings({"scenes": ["scene.day"]}), get)["current"] is None
    assert scenes.card(CARD, scenes.settings({}), get, given="Bedroom")["options"] == []


def test_a_room_s_name_is_left_off_its_scenes_unless_two_would_be_the_same():
    get = _get(a=("Bedroom - Evening", "unknown"), b=("Bedroom", "unknown"), c=("Bedrooms off", "unknown"),
               d=("Snug Relax", "unknown"), e=("Kitchen Relax", "unknown"), f=("Night", "unknown"), g=("Night", "unknown"))
    rooms = {"scene.a": ["Bedroom"], "scene.b": ["Bedroom"], "scene.c": ["Bedroom"], "scene.d": ["Snug"], "scene.e": ["Kitchen"]}
    chosen = scenes.settings({"scenes": [f"scene.{k}" for k in "abcdefg"]})
    named = scenes.labels(chosen, get, lambda e: rooms.get(e, []))
    assert list(named) == ["Evening", "Bedroom", "Bedrooms off", "Snug Relax", "Kitchen Relax", "Night", "Night 2"]
    assert named["Night 2"] == "scene.g"


def test_only_a_card_s_own_scenes_are_run():
    get = _get(evening=("Evening", "unknown"), movie=("Movie", "unknown"))
    cards = scenes.kept({CARD: {"scenes": ["scene.evening"]}, "fledge_scenes.old": {"scenes": ["scene.movie"]}}, [CARD])
    def run(**payload):
        return scenes.command({"id": CARD, "action": "select", "option": "Evening", **payload}, cards, get)
    call = run()
    assert (call.domain, call.service, call.target, call.data) == ("scene", "turn_on", "scene.evening", {})
    assert run(option="Movie") is None and run(option=None) is None and run(option=["Evening"]) is None
    assert run(action="run") is None and run(id="fledge_scenes.old") is None and run(id=["x"]) is None


def test_the_options_flow_keeps_a_scenes_card_and_any_build_shows_it():
    assert with_faces(["light.lamp"], [CARD, "light.lamp"]) == [CARD, "light.lamp"]
    assert needs([CARD]) == needs(["light.lamp"])


async def test_a_scene_picked_on_the_nest_runs_and_shows(hass: HomeAssistant, mqtt_mock, hass_ws_client) -> None:
    _thermostat(hass)
    area = ar.async_get(hass).async_create("Bedroom")
    registry = er.async_get(hass)
    for key, name in (("evening", "Bedroom - Evening"), ("sleep", "Sleep Time")):
        entity = registry.async_get_or_create("scene", "homeassistant", key, suggested_object_id=key).entity_id
        registry.async_update_entity(entity, area_id=area.id)
        hass.states.async_set(entity, "unknown", {"friendly_name": name})
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp", "supported_color_modes": ["onoff"]})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL},
                            options={"entities": ["light.lamp"], "wake": "chooser"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)

    chosen = {CARD: {"scenes": ["scene.evening", "scene.sleep"]}}
    await client.send_json_auto_id({"type": "fledge/preview", "entry_id": entry.entry_id, "entities": [CARD], "scenes": chosen})
    assert (await client.receive_json())["result"]["cards"][CARD]["options"] == ["Evening", "Sleep Time"]
    await client.send_json_auto_id({"type": "fledge/save", "entry_id": entry.entry_id, "entities": ["light.lamp", CARD],
                                    "wake": "chooser", "wake_device": CARD, "names": {CARD: "Bedroom"},
                                    "scenes": {**chosen, "fledge_scenes.gone": {"scenes": []}}})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert entry.options["scenes"] == chosen, "only those among the cards"
    sent = _published(mqtt_mock)
    assert sent["wake"] == 1 and sent["cards"][1] == {"kind": "options", "id": CARD, "name": "Bedroom", "icon": "mdi:palette",
                                                       "options": ["Evening", "Sleep Time"], "current": None}
    select = er.async_get(hass).async_get_entity_id("select", DOMAIN, f"{SERIAL}_wake_to")
    assert hass.states.get(select).state == "Bedroom"

    ran = async_mock_service(hass, "scene", "turn_on")
    async_fire_mqtt_message(hass, COMMANDS, json.dumps({"id": CARD, "action": "select", "option": "Evening"}))
    async_fire_mqtt_message(hass, COMMANDS, json.dumps({"id": CARD, "action": "select", "option": "Movie"}))
    await hass.async_block_till_done()
    assert [c.data for c in ran] == [{"entity_id": "scene.evening"}]
    hass.states.async_set("scene.evening", "2026-12-24T18:00:00+00:00", {"friendly_name": "Bedroom - Evening"})
    await hass.async_block_till_done()
    assert _published(mqtt_mock)["cards"][1]["current"] == "Evening", "run from anywhere, it shows"

    # A scene added to the card is followed from then on, and the card,
    # which has no entity of its own, isn't one Home Assistant lacks.
    hass.states.async_set("scene.film", "unknown", {"friendly_name": "Film"})
    more = {CARD: {"scenes": ["scene.evening", "scene.film"]}}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "scenes": more})
    await hass.async_block_till_done()
    hass.states.async_set("scene.film", "2026-12-24T20:00:00+00:00", {"friendly_name": "Film"})
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))  # past the publisher's cooldown
    await hass.async_block_till_done()
    assert _published(mqtt_mock)["cards"][1]["current"] == "Film"
    assert entry.runtime_data._missing() == {}
    hass.config_entries.async_update_entry(entry, options={**entry.options, "scenes": chosen})
    await hass.async_block_till_done()

    await client.send_json_auto_id({"type": "fledge/thermostats"})
    assert (await client.receive_json())["result"]["thermostats"][0]["scenes"] == chosen
    await client.send_json_auto_id({"type": "fledge/save", "entry_id": entry.entry_id, "entities": [CARD], "wake": "chooser",
                                    "scenes": {CARD: {"scenes": ["light.lamp"]}}})
    assert not (await client.receive_json())["success"], "only scenes"
    # The options flow can't show it: it keeps it, and its scenes.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {"entities": ["light.lamp"], "wake": "chooser"})
    await hass.async_block_till_done()
    assert entry.options["entities"] == ["light.lamp", CARD] and entry.options["scenes"] == chosen
