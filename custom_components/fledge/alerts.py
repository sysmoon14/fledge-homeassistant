"""A notification's picture (fledge.notify): it follows the notification,
which doesn't wait for a slow camera, and is taken once for all the Nests
showing it; again and again while it shows, if it's asked to be live."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback

if TYPE_CHECKING:
    from . import Thermostat

# How long after one picture a live notification's next is taken, in seconds:
# as often as an open camera card asks.
LIVE_EVERY = 3


class Picture:
    """The camera's picture for one notification, else the image entity's;
    with neither to be had, the Nest goes on showing its icon."""

    def __init__(self, hass: HomeAssistant, data: dict[str, Any], thermostats: list[Thermostat]) -> None:
        self.hass = hass
        # Its own name, not the tag's: under that the Nest may still hold the
        # tag's last picture, and would show it until this one came.
        self.key = f"alert:{uuid.uuid4().hex[:8]}"
        self.camera: str | None = data.get("camera")
        self.image: str | None = data.get("image")
        self.live = bool(self.camera and data.get("live"))
        self.until = time.monotonic() + data.get("timeout", 30)
        # Those still showing the notification.
        self.thermostats = list(thermostats)
        self._task: asyncio.Task | None = None

    @callback
    def async_start(self) -> None:
        if self.thermostats:
            self._task = self.hass.async_create_background_task(self._send(self.thermostats[0]), "Fledge notification picture")

    @callback
    def async_leave(self, thermostat: Thermostat) -> None:
        """No longer showing there: a picture after that would take the next
        notification's away (the Nest holds one)."""
        if thermostat in self.thermostats:
            self.thermostats.remove(thermostat)
        if not self.thermostats and self._task is not None:
            self._task.cancel()

    async def _send(self, taker: Thermostat) -> None:
        png = await taker.async_still(self.camera, warn=True) if self.camera else None
        if not png and self.image:
            png = await taker.async_picture(self.image)
        await self._show(png)
        while self.live:
            await asyncio.sleep(LIVE_EVERY)
            if time.monotonic() >= self.until:
                return
            # One that can't be had this time leaves the last.
            await self._show(await taker.async_still(self.camera))

    async def _show(self, png: bytes | None) -> None:
        if png and time.monotonic() < self.until:
            await asyncio.gather(*(t.async_send_alert_picture(self.key, png) for t in self.thermostats))
