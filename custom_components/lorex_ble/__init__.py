"""Lorex BLE sensors (AK41TK door/window, AM41TK motion) without the Lorex hub.

The sensors broadcast every state change as a non-connectable BLE advertisement
with a cleartext state byte. Home Assistant's Bluetooth stack (local adapter or
ESPHome Bluetooth proxies) delivers those adverts here; no connection is made.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import time

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from homeassistant.helpers import device_registry as dr

from .const import CONF_SERIAL, DOMAIN, EVENT_LOREX, SIGNAL_EVENT, STALE_SECONDS
from .parser import LOREX_MFR_ID, LorexEvent, LorexPairingBeacon, parse_manufacturer_data

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR]


@dataclass
class LorexRuntimeData:
    """Per-sensor runtime state (kept across reloads, so replays aren't re-handled)."""

    last_seq: int | None = None
    options: dict | None = None


type LorexConfigEntry = ConfigEntry[LorexRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: LorexConfigEntry) -> bool:
    """Set up one Lorex sensor from a config entry."""
    address: str = entry.unique_id  # type: ignore[assignment]
    # Keep last_seq in hass.data: HA re-delivers the latest known advert whenever
    # the Bluetooth callback is (re)registered, e.g. after a reload.
    runtime: LorexRuntimeData = hass.data.setdefault(DOMAIN, {}).setdefault(
        address, LorexRuntimeData()
    )
    runtime.options = dict(entry.options)
    entry.runtime_data = runtime

    # Entities subscribe to the dispatcher signal while being added, so set up
    # the platform first; the Bluetooth callback below may fire immediately with
    # the last advert HA already knows about.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _async_handle_advert(
        service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        data = service_info.manufacturer_data.get(LOREX_MFR_ID)
        if not data:
            return
        parsed = parse_manufacturer_data(data)
        if isinstance(parsed, LorexPairingBeacon):
            _async_learn_serial(hass, entry, parsed.serial)
            return
        if not isinstance(parsed, LorexEvent):
            return
        if parsed.seq == runtime.last_seq:
            return  # same event, repeated on another advertising channel/proxy
        runtime.last_seq = parsed.seq

        age = time.monotonic() - service_info.time
        stale = age > STALE_SECONDS
        _LOGGER.debug(
            "%s: seq=0x%02x state=0x%02x rssi=%s source=%s age=%.1fs",
            address, parsed.seq, parsed.state, service_info.rssi, service_info.source, age,
        )
        async_dispatcher_send(
            hass, f"{SIGNAL_EVENT}_{address}", parsed, service_info.rssi, service_info.source, stale
        )
        if not stale:
            hass.bus.async_fire(
                EVENT_LOREX,
                {
                    "address": address,
                    "seq": parsed.seq,
                    "state": parsed.state,
                    "kind": parsed.kind,
                    "rssi": service_info.rssi,
                    "source": service_info.source,
                },
            )

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _async_handle_advert,
            BluetoothCallbackMatcher(address=address, connectable=False),
            BluetoothScanningMode.PASSIVE,
        )
    )
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_update))
    return True


@callback
def _async_learn_serial(hass: HomeAssistant, entry: LorexConfigEntry, serial: str) -> None:
    """Record the serial number from a pairing beacon (it matches the sensor's label)."""
    if entry.data.get(CONF_SERIAL) == serial:
        return
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SERIAL: serial})
    registry = dr.async_get(hass)
    if device := registry.async_get_device(identifiers={(DOMAIN, entry.unique_id)}):
        registry.async_update_device(device.id, serial_number=serial)


async def _async_reload_on_update(hass: HomeAssistant, entry: LorexConfigEntry) -> None:
    # Only reload for option changes. HA also updates the entry when a sensor is
    # re-discovered (discovery keys); reloading then would be pointless.
    if dict(entry.options) != entry.runtime_data.options:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LorexConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: LorexConfigEntry) -> None:
    """Forget per-sensor state when the sensor is deleted."""
    hass.data.get(DOMAIN, {}).pop(entry.unique_id, None)
