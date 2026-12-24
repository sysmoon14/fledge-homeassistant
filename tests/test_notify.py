"""A notification's picture (#31): a camera that has none, or gives a black
frame, leaves the Nest its icon; an image entity can give one instead."""

import asyncio
import json
import logging
import time
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from PIL import Image
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_mqtt_message

from custom_components.fledge import art
from custom_components.fledge.const import DOMAIN

SERIAL = "09AB01AC36230301"
ALERTS = f"nestlocal/{SERIAL}/set/alert"


def _sent(mqtt_mock, topic: str) -> list:
    return [c.args[1] for c in mqtt_mock.async_publish.call_args_list if c.args[0] == topic]


def _jpeg(colour) -> bytes:
    out = BytesIO()
    Image.new("RGB", (640, 360), colour).save(out, "JPEG")
    return out.getvalue()


def _pictures(mqtt_mock, serial: str = SERIAL) -> list[tuple[str, bytes]]:
    """The notifications' pictures sent: which, and what."""
    art_topic = f"nestlocal/{serial}/set/art/"
    return [(c.args[0].removeprefix(art_topic), c.args[1]) for c in mqtt_mock.async_publish.call_args_list
            if c.args[0].startswith(f"{art_topic}alert:")]


async def _set_up(hass: HomeAssistant, *serials: str) -> MockConfigEntry:
    for serial in serials or (SERIAL,):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=serial, data={"serial": serial},
                                options={"entities": [], "wake": "chooser"})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_a_black_picture_is_told_apart():
    assert art.blank(_jpeg((0, 0, 0))) and art.blank(_jpeg((8, 8, 8)))
    assert not art.blank(_jpeg((30, 60, 90))) and not art.blank(b"not a picture")


async def test_a_doorbell_with_no_picture_leaves_the_icon(hass: HomeAssistant, mqtt_mock, caplog) -> None:
    from homeassistant.components.camera import Image as CameraImage
    from homeassistant.components.image import Image as PictureImage
    hass.states.async_set("camera.doorbell", "idle", {"friendly_name": "Doorbell"})
    hass.states.async_set("image.doorbell_last_event", "2026-12-01T10:00:00", {"friendly_name": "Last event"})
    await _set_up(hass)

    async def notify(**data) -> None:
        await hass.services.async_call(DOMAIN, "notify", {"message": "Ring", "camera": "camera.doorbell", **data}, blocking=True)
        await hass.async_block_till_done(wait_background_tasks=True)

    caplog.set_level(logging.WARNING)
    with patch("homeassistant.components.camera.async_get_image", side_effect=HomeAssistantError("Unable to get image")):
        await notify(tag="webrtc")
    assert json.loads(_sent(mqtt_mock, ALERTS)[-1])["id"] == "webrtc" and not _pictures(mqtt_mock), \
        "no still: the icon, title and message"
    assert "camera.doorbell" in caplog.text and "Unable to get image" in caplog.text

    caplog.clear()
    with patch("homeassistant.components.camera.async_get_image", return_value=CameraImage("image/jpeg", _jpeg((0, 0, 0)))):
        await notify(tag="black")
    assert json.loads(_sent(mqtt_mock, ALERTS)[-1])["id"] == "black" and not _pictures(mqtt_mock), "a black frame: not sent"
    assert "is black" in caplog.text

    event = _jpeg((120, 90, 60))
    with patch("homeassistant.components.camera.async_get_image", side_effect=HomeAssistantError("Unable to get image")), \
            patch("homeassistant.components.image.async_get_image", return_value=PictureImage("image/jpeg", event)):
        await notify(image="image.doorbell_last_event", tag="event")
    assert _pictures(mqtt_mock) == [(json.loads(_sent(mqtt_mock, ALERTS)[-1])["picture"], event)], "the event's picture instead"


class _Camera:
    """A camera that gives its picture when told to."""

    def __init__(self, hass: HomeAssistant) -> None:
        from homeassistant.components.camera import Image as CameraImage
        self.hass = hass
        self.asked: list[asyncio.Future] = []

        async def get(*_args, **_kwargs):
            self.asked.append(hass.loop.create_future())
            return CameraImage("image/jpeg", await self.asked[-1])
        self.patched = patch("homeassistant.components.camera.async_get_image", side_effect=get)

    async def gives(self, picture: bytes, which: int = -1) -> None:
        if not self.asked[which].done():  # given up on, or given
            self.asked[which].set_result(picture)
        await self.settles()

    async def settles(self) -> None:
        for _ in range(5):  # on a thread: asyncio's own clock may be stopped (freezer)
            await self.hass.async_add_executor_job(time.sleep, 0.005)


async def test_the_notification_comes_first_and_its_picture_after_for_every_nest(hass: HomeAssistant, mqtt_mock) -> None:
    other = "02AA01AB12340001"
    await _set_up(hass, SERIAL, other)
    camera = _Camera(hass)
    door = _jpeg((120, 90, 60))
    ring = {"message": "Ring", "camera": "camera.doorbell", "tag": "doorbell"}
    with camera.patched:
        await hass.services.async_call(DOMAIN, "notify", ring, blocking=True)
        shown = [json.loads(_sent(mqtt_mock, f"nestlocal/{serial}/set/alert")[-1]) for serial in (SERIAL, other)]
        assert shown[0]["title"] == "" and shown[0]["message"] == "Ring" and not _pictures(mqtt_mock), "not waiting for the camera"
        await camera.gives(door)
        assert len(camera.asked) == 1, "asked once for both"
        assert _pictures(mqtt_mock) == [(shown[0]["picture"], door)] and _pictures(mqtt_mock, other) == [(shown[1]["picture"], door)]

        await hass.services.async_call(DOMAIN, "notify", ring, blocking=True)
        again = json.loads(_sent(mqtt_mock, ALERTS)[-1])
        assert again["id"] == "doorbell" and again["picture"] != shown[0]["picture"], "not the last ring's until this one's comes"
        await camera.gives(door)
        assert _pictures(mqtt_mock)[-1] == (again["picture"], door)


async def test_a_picture_that_comes_too_late_isn_t_sent(hass: HomeAssistant, mqtt_mock, freezer) -> None:
    entry = await _set_up(hass)
    camera = _Camera(hass)
    ring = {"message": "Ring", "camera": "camera.doorbell", "tag": "doorbell", "timeout": 30}

    async def notify(**data) -> None:
        await hass.services.async_call(DOMAIN, "notify", {**ring, **data}, blocking=True)
        await camera.settles()

    async def answer(action: str) -> None:
        async_fire_mqtt_message(hass, f"nestlocal/{SERIAL}/ui/command", json.dumps({"id": "doorbell", "action": action}))
        await camera.settles()
    door = _jpeg((120, 90, 60))
    with camera.patched:
        for action in ("alert_pressed", "alert_dismissed"):
            await notify()
            await answer(action)
            await camera.gives(door)
        await notify()
        await hass.services.async_call(DOMAIN, "dismiss", {"tag": "doorbell"}, blocking=True)
        await camera.gives(door)
        await notify()
        freezer.tick(timedelta(seconds=31))
        await camera.gives(door)
        assert _pictures(mqtt_mock) == [], "answered, taken back, or run out"

        await notify()
        await notify(tag="parcel")
        await camera.gives(door, -2)
        assert _pictures(mqtt_mock) == [], "it would take the newer one's away"
        await camera.gives(door)
        assert [key for key, _ in _pictures(mqtt_mock)] == [json.loads(_sent(mqtt_mock, ALERTS)[-1])["picture"]]

        await notify()
        await hass.services.async_call(DOMAIN, "dismiss", {"tag": "parcel"}, blocking=True)
        await camera.gives(door)
        assert len(_pictures(mqtt_mock)) == 2, "another's dismissal is nothing to it"
        await notify()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await camera.gives(door)
        assert len(_pictures(mqtt_mock)) == 2


async def test_a_live_picture_is_taken_again_while_the_notification_shows(hass: HomeAssistant, mqtt_mock, freezer) -> None:
    entry = await _set_up(hass)
    camera = _Camera(hass)

    async def notify(**data) -> None:
        await hass.services.async_call(DOMAIN, "notify", {"message": "Ring", "camera": "camera.doorbell", "tag": "doorbell",
                                                          "timeout": 60, **data}, blocking=True)
        await camera.settles()

    async def later(seconds: float) -> int:
        """`seconds` go by: how often the camera's been asked by then."""
        freezer.tick(timedelta(seconds=seconds))
        await camera.settles()
        return len(camera.asked)

    async def stopped() -> bool:
        """Whether the camera is let be from here on."""
        asked = len(camera.asked)
        await camera.gives(_jpeg((9, 90, 90)))
        return [await later(4) for _ in range(3)] == [asked] * 3
    first, second = _jpeg((120, 90, 60)), _jpeg((60, 90, 120))
    with camera.patched:
        await notify()
        await camera.gives(first)
        assert await later(4) == 1, "not unless asked"

        await notify(live=True)
        key = json.loads(_sent(mqtt_mock, ALERTS)[-1])["picture"]
        await camera.gives(first)
        assert await later(2) == 2 and await later(1.5) == 3
        assert await later(9) == 3, "a slow camera: one at a time"
        await camera.gives(second)
        assert [p for p in _pictures(mqtt_mock) if p[0] == key] == [(key, first), (key, second)], "in the same notification"
        assert len(_sent(mqtt_mock, ALERTS)) == 2, "which doesn't chime again"
        assert await later(4) == 4
        camera.asked[-1].set_exception(HomeAssistantError("Unable to get image"))
        await camera.settles()
        assert await later(4) == 5, "one that failed leaves the last, and isn't the end"
        await camera.gives(first)

        async_fire_mqtt_message(hass, f"nestlocal/{SERIAL}/ui/command", json.dumps({"id": "doorbell", "action": "alert_pressed"}))
        assert await stopped(), "answered"
        await notify(live=True)
        await hass.services.async_call(DOMAIN, "dismiss", {"tag": "doorbell"}, blocking=True)
        assert await stopped(), "taken back"
        await notify(live=True)
        await camera.gives(first)
        await later(61)
        assert await stopped(), "run out"
        await notify(live=True)
        await notify(tag="parcel", camera="camera.garage")
        assert await stopped(), "a newer one shows"
        await notify(live=True)
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert await stopped(), "unloaded"
