"""Binary sensors for Lorex BLE door/window and motion sensors."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from . import LorexConfigEntry
from .const import (
    CONF_KIND,
    CONF_MOTION_TIMEOUT,
    CONF_SERIAL,
    DEFAULT_MOTION_TIMEOUT,
    DOMAIN,
    MODELS,
    SIGNAL_EVENT,
)
from .parser import KIND_DOOR, KIND_MOTION, LorexEvent

_LOGGER = logging.getLogger(__name__)

ATTR_SEQ = "sequence"
ATTR_RSSI = "rssi"
ATTR_SOURCE = "source"
ATTR_LAST_EVENT = "last_event"
ATTR_UNKNOWN_STATE = "last_unidentified_state"  # e.g. 0xBC seen when a door sensor was moved
ATTR_UNKNOWN_AT = "last_unidentified_at"
_RESTORED_ATTRS = (ATTR_SEQ, ATTR_RSSI, ATTR_SOURCE, ATTR_LAST_EVENT, ATTR_UNKNOWN_STATE, ATTR_UNKNOWN_AT)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LorexConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the binary sensor for this Lorex device."""
    async_add_entities([LorexBinarySensor(entry)])


class LorexBinarySensor(RestoreEntity, BinarySensorEntity):
    """Door (on = open) or motion (on = motion seen recently)."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False

    def __init__(self, entry: LorexConfigEntry) -> None:
        self._address: str = entry.unique_id  # type: ignore[assignment]
        self._kind: str = entry.data[CONF_KIND]
        self._timeout: int = entry.options.get(CONF_MOTION_TIMEOUT, DEFAULT_MOTION_TIMEOUT)
        self._cancel_off: Callable[[], None] | None = None

        self._attr_unique_id = f"{self._address}_{self._kind}"
        self._attr_device_class = (
            BinarySensorDeviceClass.DOOR
            if self._kind == KIND_DOOR
            else BinarySensorDeviceClass.MOTION
        )
        self._attr_is_on = None if self._kind == KIND_DOOR else False
        self._attr_extra_state_attributes: dict[str, Any] = {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._address)},
            connections={(dr.CONNECTION_BLUETOOTH, self._address)},
            manufacturer="Lorex",
            model=MODELS.get(self._kind),
            name=entry.title,
            serial_number=entry.data.get(CONF_SERIAL),
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None:
            if self._kind == KIND_DOOR and last.state in ("on", "off"):
                self._attr_is_on = last.state == STATE_ON
            self._attr_extra_state_attributes = {
                k: v for k, v in last.attributes.items() if k in _RESTORED_ATTRS
            }
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{SIGNAL_EVENT}_{self._address}", self._async_handle_event
            )
        )
        self.async_on_remove(self._cancel_timer)

    @callback
    def _cancel_timer(self) -> None:
        if self._cancel_off is not None:
            self._cancel_off()
            self._cancel_off = None

    @callback
    def _async_handle_event(
        self, event: LorexEvent, rssi: int | None, source: str, stale: bool
    ) -> None:
        prev = self._attr_extra_state_attributes
        now = dt_util.utcnow().isoformat()
        self._attr_extra_state_attributes = {
            ATTR_SEQ: event.seq,
            ATTR_RSSI: rssi,
            ATTR_SOURCE: source,
            ATTR_LAST_EVENT: now if not stale else prev.get(ATTR_LAST_EVENT),
            ATTR_UNKNOWN_STATE: prev.get(ATTR_UNKNOWN_STATE),
            ATTR_UNKNOWN_AT: prev.get(ATTR_UNKNOWN_AT),
        }
        if event.kind is None:  # not open/closed/motion
            self._attr_extra_state_attributes[ATTR_UNKNOWN_STATE] = f"0x{event.state:02X}"
            self._attr_extra_state_attributes[ATTR_UNKNOWN_AT] = now

        if self._kind == KIND_DOOR:
            if event.is_open is None:
                _LOGGER.warning(
                    "%s: unexpected state 0x%02x for a door sensor (seq 0x%02x, raw %s)",
                    self._address, event.state, event.seq, event.raw.hex(" "),
                )
            else:
                self._attr_is_on = event.is_open
        elif self._kind == KIND_MOTION:
            if not event.is_motion:
                _LOGGER.warning(
                    "%s: unexpected state 0x%02x for a motion sensor (seq 0x%02x, raw %s)",
                    self._address, event.state, event.seq, event.raw.hex(" "),
                )
            elif not stale:
                self._attr_is_on = True
                self._cancel_timer()
                self._cancel_off = async_call_later(self.hass, self._timeout, self._async_motion_clear)

        self.async_write_ha_state()

    @callback
    def _async_motion_clear(self, _now: datetime) -> None:
        self._cancel_off = None
        self._attr_is_on = False
        self.async_write_ha_state()
