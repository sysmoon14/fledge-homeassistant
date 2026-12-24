"""Heating today and Hot water today: how long the Nest has called for
each since midnight, in hours. Kept as long-term statistics (total
increasing, back to 0 at midnight), so they chart by day, week and month.

They follow the Nest's own Heating and Hot water binary sensors (nestlocal,
over MQTT), by whatever name, and carry on across restarts the same day. A
Nest that's away for a while (its Wi-Fi, the broker) was calling all along
if it still is once it's back.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import RestoreSensor, SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfTime
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_change, async_track_time_interval
from homeassistant.util import dt as dt_util

from . import focus
from .config_flow import thermostats
from .const import CONF_SERIAL
from .entity import FledgeEntity

# The Nest's binary sensors, by the end of their unique ids (bridge.rs), and
# what each counts.
CALLS = {"heating": "heating_today", "hot_water_active": "hot_water_today"}
# How often a running count moves on screen.
TICK = timedelta(minutes=1)


def sources(hass: HomeAssistant, serial: str) -> dict[str, str]:
    """The Nest's Heating and Hot water binary sensors it has, by key."""
    device = thermostats(hass).get(serial)
    if device is None:
        return {}
    found = {}
    for e in er.async_entries_for_device(er.async_get(hass), device.id):
        if e.domain != "binary_sensor":
            continue
        for end, key in CALLS.items():
            if (e.unique_id or "").endswith(f"_{end}"):
                found[key] = e.entity_id
    return found


async def async_setup_entry(hass: HomeAssistant, entry, add: AddEntitiesCallback) -> None:
    found = sources(hass, entry.data[CONF_SERIAL])
    add([RunTime(entry, key, source) for key, source in found.items()])
    if focus.wanted(entry):
        add([FocusState(entry), FocusEnds(entry), FocusToday(entry)])


class FocusState(focus.Following, FledgeEntity, SensorEntity):
    """The Focus card's timer: ready, focusing, on a break, paused, waiting
    for the next block, or busy."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(focus.STATES)
    _attr_icon = "mdi:timer-outline"

    def __init__(self, entry) -> None:
        super().__init__(entry, "focus")

    @property
    def native_value(self) -> str | None:
        state = self.said.get("state")
        return state if state in focus.STATES else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        said = self.said
        # Not what's left: that's said only as it changes (Focus ends counts down).
        return {key: said.get(key) for key in ("phase", "block", "blocks", "length", "focus_minutes", "status", "auto")}


class FocusEnds(focus.Following, FledgeEntity, SensorEntity):
    """When the block running ends; nothing while none runs."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:timer-sand"

    def __init__(self, entry) -> None:
        super().__init__(entry, "focus_ends")

    @property
    def native_value(self) -> datetime | None:
        ends = self.said.get("ends")
        return dt_util.utc_from_timestamp(ends) if isinstance(ends, (int, float)) else None


class FocusToday(focus.Following, FledgeEntity, SensorEntity):
    """Focus blocks finished today: long-term statistics chart them by day."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:check-circle-outline"

    def __init__(self, entry) -> None:
        super().__init__(entry, "focus_blocks_today")

    @property
    def native_value(self) -> int | None:
        today = self.said.get("today")
        return today if isinstance(today, int) else None


class RunTime(FledgeEntity, RestoreSensor):
    """Hours a call has been on since midnight."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 1

    def __init__(self, entry, key: str, source: str) -> None:
        super().__init__(entry, key)
        self.source = source
        # Seconds counted today before the current run, and when that run
        # started (None while off).
        self._done = 0.0
        self._since: datetime | None = None
        # When the sensor went away in the middle of a run: counted to there
        # until it's back and says whether the run went on.
        self._gone: datetime | None = None
        self._tick: Any = None
        self._following: Any = None

    @property
    def icon(self) -> str:
        return "mdi:radiator" if self._attr_translation_key == "heating_today" else "mdi:water-boiler"

    @property
    def native_value(self) -> float:
        running = ((self._gone or dt_util.utcnow()) - self._since).total_seconds() if self._since else 0.0
        return round((self._done + running) / 3600, 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"source": self.source}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        data = await self.async_get_last_sensor_data()
        if last is not None and data is not None and isinstance(data.native_value, (int, float)):
            if dt_util.as_local(last.last_updated).date() == dt_util.now().date():
                self._done = float(data.native_value) * 3600
        state = self.hass.states.get(self.source)
        if state is not None and state.state == STATE_ON:
            self._start(dt_util.utcnow())
        self._follow()
        self.async_on_remove(lambda: self._following())
        # Which sensor it is stays the same however it's named, and if the
        # Nest announces it afresh.
        if (sensor := er.async_get(self.hass).async_get(self.source)) is not None:
            @callback
            def registered(_event: Event) -> None:
                source = er.async_get(self.hass).async_get_entity_id(sensor.domain, sensor.platform, sensor.unique_id)
                if source is not None and source != self.source:
                    self.source = source
                    self._follow()
                    self._heard(self.hass.states.get(source))
                    self.async_write_ha_state()
            self.async_on_remove(self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, registered))
        self.async_on_remove(async_track_time_change(self.hass, self._midnight, hour=0, minute=0, second=0))
        self.async_on_remove(self._stop_tick)

    def _follow(self) -> None:
        if self._following is not None:
            self._following()
        self._following = async_track_state_change_event(self.hass, [self.source], self._changed)

    def _start(self, now: datetime) -> None:
        self._since, self._gone = now, None
        if self._tick is None:
            self._tick = async_track_time_interval(self.hass, self._moved_on, TICK)

    def _stop_tick(self) -> None:
        if self._tick is not None:
            self._tick()
            self._tick = None

    @callback
    def _changed(self, event: Event) -> None:
        if self._heard(event.data.get("new_state")):
            self.async_write_ha_state()

    def _heard(self, new: State | None) -> bool:
        """What the sensor says now; whether that changes anything."""
        now = dt_util.utcnow()
        if new is None or new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            if self._since is None or self._gone is not None:
                return False
            self._gone = now
            self._stop_tick()
        elif new.state == STATE_ON:
            if self._since is not None and self._gone is None:
                return False
            self._start(self._since or now)
        else:
            if self._since is None:
                return False
            self._done += ((self._gone or now) - self._since).total_seconds()
            self._since = self._gone = None
            self._stop_tick()
        return True

    @callback
    def _moved_on(self, _now: datetime) -> None:
        self.async_write_ha_state()

    @callback
    def _midnight(self, now: datetime) -> None:
        """A new day: back to 0, a run going on counted from now."""
        self._done = 0.0
        if self._since is not None:
            self._since = dt_util.utcnow()
            if self._gone is not None:
                self._gone = self._since
        self.async_write_ha_state()
