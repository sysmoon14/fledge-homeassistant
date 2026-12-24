"""A camera card's still: taken as it's wanted, one at a time, light enough
for the Nest, and gone with its card."""

import asyncio
import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from homeassistant.components.camera import Image as CameraImage
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message, async_fire_time_changed

from custom_components.fledge import art
from custom_components.fledge.const import DOMAIN

SERIAL = "09AB01AC36230301"
BASE = f"nestlocal/{SERIAL}"
STILLS = f"{BASE}/set/art/camera.door"


def _sent(mqtt_mock, topic: str = STILLS) -> list:
    return [c.args[1] for c in mqtt_mock.async_publish.call_args_list if c.args[0] == topic]


def _jpeg(size=(640, 360), colour=(30, 60, 90)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


def _door(hass: HomeAssistant, token: int, state: str = "idle") -> None:
    hass.states.async_set("camera.door", state, {} if state == "unavailable" else {"entity_picture": f"/c?token={token}"})


async def _set_up(hass: HomeAssistant, entities=("camera.door",)) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL},
                            options={"entities": list(entities), "wake": "chooser"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_a_camera_s_still_is_taken_as_it_s_wanted_not_as_its_token_turns_over(hass: HomeAssistant, mqtt_mock,
                                                                                    freezer) -> None:
    async def passes(seconds: float) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    async def says(topic: str, payload: str = "ON") -> None:
        async_fire_mqtt_message(hass, f"{BASE}/{topic}", payload)
        await hass.async_block_till_done()

    with patch("homeassistant.components.camera.async_get_image", return_value=CameraImage("image/jpeg", _jpeg())):
        _door(hass, 1)
        await _set_up(hass)
        assert len(_sent(mqtt_mock)) == 1, "one to begin with"
        for token in range(2, 6):
            _door(hass, token)
            await passes(300)
        assert len(_sent(mqtt_mock)) == 1, "nobody there: the Nest, and the camera, left asleep"

        await says("near")
        assert len(_sent(mqtt_mock)) == 2, "somebody came: not an old one"
        await says("motion")
        await passes(200)
        await says("motion")
        assert len(_sent(mqtt_mock)) == 2, "still new enough"
        await passes(150)
        await says("motion")
        assert len(_sent(mqtt_mock)) == 3

        await says("ui/command", json.dumps({"id": "camera.door", "action": "snapshot"}))
        assert len(_sent(mqtt_mock)) == 4, "the Nest asked"
        _door(hass, 6, "unavailable")
        await passes(400)
        await says("near")
        assert len(_sent(mqtt_mock)) == 4, "not there to ask"
        _door(hass, 7)
        await passes(1)
        assert len(_sent(mqtt_mock)) == 5, "back again"


async def test_a_slow_camera_is_asked_once_at_a_time(hass: HomeAssistant, mqtt_mock) -> None:
    asked: list[asyncio.Future] = []

    async def slow(*_args, **_kwargs):
        asked.append(hass.loop.create_future())
        return CameraImage("image/jpeg", await asked[-1])

    async def settle() -> None:
        for _ in range(20):
            await asyncio.sleep(0.005)

    with patch("homeassistant.components.camera.async_get_image", side_effect=slow):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=SERIAL, data={"serial": SERIAL},
                                options={"entities": ["camera.door"], "wake": "chooser"})
        entry.add_to_hass(hass)
        _door(hass, 1)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await settle()
        for _ in range(3):
            async_fire_mqtt_message(hass, f"{BASE}/ui/command", json.dumps({"id": "camera.door", "action": "snapshot"}))
        await settle()
        assert len(asked) == 1, "one at a time"
        first, second = _jpeg(), _jpeg(colour=(90, 60, 30))
        asked[0].set_result(first)
        await settle()
        assert len(asked) == 2 and _sent(mqtt_mock) == [first], "however many asked meanwhile, once more"
        asked[1].set_result(second)
        await settle()
        assert len(asked) == 2 and _sent(mqtt_mock) == [first, second], "and the last is the newest"

        async_fire_mqtt_message(hass, f"{BASE}/ui/command", json.dumps({"id": "camera.door", "action": "snapshot"}))
        await settle()
        assert await hass.config_entries.async_unload(entry.entry_id)
        asked[2].set_result(first)
        await hass.async_block_till_done()
        assert len(_sent(mqtt_mock)) == 2, "unloaded: none after"


def test_a_heavy_still_is_made_light_enough_for_the_nest():
    out = BytesIO()
    Image.effect_noise((800, 800), 90).convert("RGB").save(out, "JPEG", quality=95)
    heavy = out.getvalue()
    assert len(heavy) > 256 * 1024, "past what the Nest takes"
    sent = art.screen(heavy)
    assert len(sent) <= art.HEAVY and Image.open(BytesIO(sent)).size == (art.SCREEN, art.SCREEN)
    light = _jpeg((800, 450))
    assert art.screen(light) == light, "a light one as the camera made it"


async def test_a_card_taken_away_takes_its_picture_with_it(hass: HomeAssistant, mqtt_mock) -> None:
    _door(hass, 1)
    hass.states.async_set("media_player.speaker", "off")
    hass.states.async_set("light.lamp", "off")
    with patch("homeassistant.components.camera.async_get_image", return_value=CameraImage("image/jpeg", _jpeg())):
        entry = await _set_up(hass, ("camera.door", "media_player.speaker", "light.lamp"))
        hass.config_entries.async_update_entry(entry, options={**entry.options, "entities": ["light.lamp"]})
        await hass.async_block_till_done()
    speaker = f"{BASE}/set/art/media_player.speaker"
    assert _sent(mqtt_mock)[-1] == "" and _sent(mqtt_mock, speaker)[-1] == "", "kept by the broker no longer"
    assert not [c for c in mqtt_mock.async_publish.call_args_list if c.args[0].endswith("light.lamp")]
