"""MQTT going away and coming back: what didn't reach the Nest goes again."""

import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from homeassistant.components.camera import Image as CameraImage
from homeassistant.components.mqtt.const import MQTT_CONNECTION_STATE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.fledge.const import DOMAIN

SERIAL = "09AB01AC36230301"
SET = f"nestlocal/{SERIAL}/set"


def _jpeg() -> bytes:
    out = BytesIO()
    Image.new("RGB", (640, 360), (30, 60, 90)).save(out, "JPEG")
    return out.getvalue()


async def test_what_mqtt_missed_goes_again_once_it_s_back(hass: HomeAssistant, mqtt_mock, caplog) -> None:
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
    hass.states.async_set("camera.door", "idle", {"entity_picture": "/c?token=1"})
    hass.states.async_set("media_player.speaker", "playing", {"media_title": "Song", "entity_picture": "/art/1"})
    hass.states.async_set("weather.home", "cloudy", {"temperature": 9, "temperature_unit": "°C", "humidity": 80})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL}, options={
        "entities": ["light.lamp", "camera.door", "media_player.speaker"], "wake": "chooser", "weather": "weather.home"})
    entry.add_to_hass(hass)
    seconds = 0

    async def later() -> None:
        nonlocal seconds
        seconds += 1
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    def sent() -> list[str]:
        """What's been sent since last asked, by topic."""
        topics = sorted(c.args[0].removeprefix(f"{SET}/") for c in mqtt_mock.async_publish.call_args_list)
        mqtt_mock.async_publish.reset_mock()
        return topics

    everything = ["art/camera.door", "art/media_player.speaker", "outdoor_humidity", "outdoor_temperature", "time_zone",
                  "ui", "weather"]
    with (patch("homeassistant.components.camera.async_get_image", return_value=CameraImage("image/jpeg", _jpeg())),
          patch("custom_components.fledge.Thermostat.async_picture", return_value=_jpeg())):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await later()
        assert sent() == sorted([*everything, "check_update"])

        mqtt_mock.async_publish.side_effect = HomeAssistantError("Error talking to MQTT")
        async_dispatcher_send(hass, MQTT_CONNECTION_STATE, False)
        hass.states.async_set("light.lamp", "off", {"friendly_name": "Lamp"})
        hass.states.async_set("weather.home", "cloudy", {"temperature": 8, "temperature_unit": "°C", "humidity": 80})
        await later()
        assert "ui" in sent()
        assert "Traceback" not in caplog.text and "Unexpected exception" not in caplog.text, "nothing to report: it's away"

        mqtt_mock.async_publish.side_effect = None
        async_dispatcher_send(hass, MQTT_CONNECTION_STATE, True)
        await later()
        cards = json.loads(next(c.args[1] for c in mqtt_mock.async_publish.call_args_list if c.args[0] == f"{SET}/ui"))
        assert cards["cards"][0]["lights"][0]["on"] is False
        assert "8.0" in [c.args[1] for c in mqtt_mock.async_publish.call_args_list if c.args[0] == f"{SET}/outdoor_temperature"]
        assert sent() == everything, "each once"
        await later()
        assert sent() == []


async def test_one_that_didn_t_go_goes_with_the_next_change(hass: HomeAssistant, mqtt_mock) -> None:
    hass.states.async_set("light.lamp", "on", {"friendly_name": "Lamp"})
    hass.states.async_set("sensor.garden", "9", {"unit_of_measurement": "°C"})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL}, options={
        "entities": ["light.lamp"], "wake": "chooser", "outdoor_temperature": "sensor.garden"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()

    mqtt_mock.async_publish.side_effect = HomeAssistantError("Timed out")
    hass.states.async_set("sensor.garden", "8", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    mqtt_mock.async_publish.side_effect = None
    mqtt_mock.async_publish.reset_mock()
    hass.states.async_set("sensor.garden", "8", {"unit_of_measurement": "°C", "battery": 90})
    await hass.async_block_till_done()
    assert [c.args[:2] for c in mqtt_mock.async_publish.call_args_list] == [(f"{SET}/outdoor_temperature", "8.0")]
