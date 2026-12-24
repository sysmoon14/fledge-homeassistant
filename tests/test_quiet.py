"""What only drifts (a room's temperature, a light's colour) waits until
somebody is at the Nest, so a sleeping one isn't woken for it."""

import json
from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry, async_fire_mqtt_message, async_fire_time_changed, async_mock_service)

from custom_components.fledge import cards
from custom_components.fledge.const import DOMAIN

SERIAL = "09AB01AC36230301"
BASE = f"nestlocal/{SERIAL}"


@pytest.fixture
def nest(hass: HomeAssistant, mqtt_mock, freezer):
    """A Nest with an office's climate, a lamp and a speaker for cards."""

    class Nest:
        def climate(self, current: float, target: float = 20) -> None:
            hass.states.async_set("climate.office", "heat", {"temperature": target, "current_temperature": current})

        def lamp(self, kelvin: int = 2700, brightness: int = 128, state: str = "on") -> None:
            hass.states.async_set("light.lamp", state, {
                "supported_color_modes": ["color_temp"], "color_temp_kelvin": kelvin, "brightness": brightness,
                "min_color_temp_kelvin": 2000, "max_color_temp_kelvin": 6500, "rgb_color": (255, 170, kelvin // 40)})

        def speaker(self, position: float, state: str = "playing", title: str = "Song") -> None:
            hass.states.async_set("media_player.speaker", state, {
                "media_title": title, "media_duration": 300, "media_position": position,
                "media_position_updated_at": dt_util.utcnow()})

        async def set_up(self, **options) -> MockConfigEntry:
            self.climate(19.0)
            self.lamp()
            self.speaker(10)
            entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL}, options={
                "entities": ["climate.office", "light.lamp", "media_player.speaker"], "wake": "chooser", **options})
            entry.add_to_hass(hass)
            assert await hass.config_entries.async_setup(entry.entry_id)
            await self.passes(1)
            return entry

        async def passes(self, seconds: float) -> None:
            await hass.async_block_till_done()
            freezer.tick(timedelta(seconds=seconds))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

        async def says(self, topic: str, payload: str, **how) -> None:
            async_fire_mqtt_message(hass, f"{BASE}/{topic}", payload, **how)
            await self.passes(1)

        @property
        def sent(self) -> list[dict]:
            return [json.loads(c.args[1]) for c in mqtt_mock.async_publish.call_args_list if c.args[0] == f"{BASE}/set/ui"]

        def current(self) -> float:
            return next(c for c in self.sent[-1]["cards"] if c["id"] == "climate.office")["current"]

    return Nest()


async def test_a_temperature_drifting_waits_until_somebody_comes(hass: HomeAssistant, nest) -> None:
    turned_on = async_mock_service(hass, "light", "turn_on")
    await nest.set_up()
    before = len(nest.sent)
    for current in (19.1, 19.2, 19.3):
        nest.climate(current)
        await nest.passes(20)
    nest.lamp(kelvin=2750)
    await nest.passes(1)
    assert len(nest.sent) == before, "nobody there: the Nest left asleep"
    await nest.says("near", "ON", retain=True)
    assert len(nest.sent) == before, "a retained one is an old one"
    await nest.says("near", "ON")
    assert len(nest.sent) == before + 1 and nest.current() == 19.3, "somebody came close: it all goes"

    nest.climate(19.4)
    await nest.passes(1)
    assert nest.current() == 19.4, "while they're there, straight away"
    await nest.passes(130)
    nest.climate(19.5)
    await nest.passes(1)
    assert nest.current() == 19.4, "they left"
    await nest.says("motion", "ON")
    assert nest.current() == 19.5
    await nest.passes(130)
    nest.climate(19.6)
    await nest.passes(1)
    await nest.says("ui/command", json.dumps({"id": "light.lamp", "action": "on"}))
    assert len(turned_on) == 1
    assert nest.current() == 19.6, "a turn or a press is somebody too"


async def test_a_drift_goes_after_five_minutes_and_with_any_other_change(nest) -> None:
    await nest.set_up()
    before = len(nest.sent)
    nest.climate(19.1)
    await nest.passes(250)
    nest.climate(19.2)
    await nest.passes(40)
    assert len(nest.sent) == before
    await nest.passes(10)
    assert len(nest.sent) == before + 1 and nest.current() == 19.2, "five minutes from the last sent, once"
    await nest.passes(600)
    assert len(nest.sent) == before + 1
    nest.climate(19.3)
    await nest.passes(1)
    assert nest.current() == 19.3, "none sent for five minutes: straight away"

    nest.climate(19.4)
    await nest.passes(1)
    assert nest.current() == 19.3
    nest.lamp(brightness=200)
    await nest.passes(1)
    assert nest.current() == 19.4, "a brightness goes at once, and the temperature with it"
    count = len(nest.sent)
    await nest.passes(400)
    assert len(nest.sent) == count, "nothing left waiting"

    nest.climate(19.5)
    await nest.passes(1)
    count += 1
    for change in (lambda: nest.climate(19.5, target=21), lambda: nest.lamp(state="off")):
        change()
        await nest.passes(1)
        count += 1
        assert len(nest.sent) == count, "a target, and a light switched, at once"


async def test_a_drift_that_goes_back_sends_nothing(nest) -> None:
    await nest.set_up()
    before = len(nest.sent)
    nest.climate(19.1)
    await nest.passes(1)
    nest.climate(19.0)
    await nest.passes(400)
    assert len(nest.sent) == before


async def test_nothing_waits_while_the_screen_is_kept_on_or_a_focus_block_runs(hass: HomeAssistant, nest) -> None:
    await nest.set_up()
    switch = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{SERIAL}_keep_screen_on")
    nest.climate(19.1)
    await nest.passes(1)
    assert nest.current() == 19.0
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await nest.passes(1)
    assert nest.current() == 19.1
    await nest.passes(200)
    nest.climate(19.2)
    await nest.passes(1)
    assert nest.current() == 19.2
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    nest.climate(19.3)
    await nest.passes(1)
    assert nest.current() == 19.2

    await nest.says("focus", json.dumps({"state": "ready"}))
    assert nest.current() == 19.2
    await nest.says("focus", json.dumps({"state": "focus"}))
    assert nest.current() == 19.3
    nest.climate(19.4)
    await nest.passes(1)
    assert nest.current() == 19.4


async def test_unloaded_while_a_drift_waits_nothing_more_is_sent(hass: HomeAssistant, nest) -> None:
    entry = await nest.set_up()
    nest.climate(19.1)
    await nest.passes(1)
    count = len(nest.sent)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await nest.passes(400)
    await nest.says("near", "ON")
    assert len(nest.sent) == count


async def test_a_track_playing_on_is_told_only_as_it_moves(nest) -> None:
    await nest.set_up()
    before = len(nest.sent)
    speaker = lambda: next(c for c in nest.sent[-1]["cards"] if c["kind"] == "media")
    await nest.says("near", "ON")
    for played, late in ((12, 1), (22, -1), (32, 0), (42, 2), (52, 0)):
        nest.speaker(played + late)
        await nest.passes(10)
    assert len(nest.sent) == before, "the Nest has counted on to the same place"
    nest.speaker(200)
    await nest.passes(1)
    assert len(nest.sent) == before + 1 and speaker()["position"] == 200, "moved on"
    nest.speaker(201, state="paused")
    await nest.passes(1)
    assert speaker()["state"] == "paused" and speaker()["position"] == 201
    nest.speaker(0, state="paused", title="Next")
    await nest.passes(1)
    assert (speaker()["title"], speaker()["position"]) == ("Next", 0)


def test_only_what_drifts_by_itself_is_left_out_of_what_lasts():
    shown = {"wake": "chooser", "thermostat_rooms": [{"name": "Hall", "current": 18.0, "colour": "blue"}], "cards": [
        {"kind": "climate", "id": "climate.a", "current": 19, "target": 20, "rooms": [{"name": "Bed", "current": 17}]},
        {"kind": "lights", "lights": [{"id": "light.a", "on": True, "brightness": 40, "rgb": [1, 2, 3], "kelvin": 2700, "hue": None}],
         "members": [{"id": "light.b", "on": False, "rgb": None}]},
        {"kind": "cover", "id": "cover.a", "position": 10, "current": "x"}]}
    assert cards.lasting(shown) == {"wake": "chooser", "thermostat_rooms": [{"name": "Hall", "colour": "blue"}], "cards": [
        {"kind": "climate", "id": "climate.a", "target": 20, "rooms": [{"name": "Bed"}]},
        {"kind": "lights", "lights": [{"id": "light.a", "on": True, "brightness": 40}], "members": [{"id": "light.b", "on": False}]},
        {"kind": "cover", "id": "cover.a", "position": 10, "current": "x"}]}
