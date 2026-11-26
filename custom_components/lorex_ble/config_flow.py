"""Config flow for Lorex BLE sensors: one config entry per sensor.

The reliable way to add a sensor is "identify": Home Assistant listens while you
open/close or wave at the sensor (or put it in pairing mode), and adds exactly the
sensor that reacted. Its type comes from what it reported, so it can't be mixed up
with a neighbour's sensor or another one of yours.
"""
from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.core import callback

from . import const
from .const import (
    CONF_KIND,
    CONF_MOTION_TIMEOUT,
    CONF_SERIAL,
    DEFAULT_MOTION_TIMEOUT,
    DOMAIN,
    KIND_LABELS,
)
from .parser import (
    KIND_DOOR,
    KIND_MOTION,
    LOREX_MFR_ID,
    LorexEvent,
    LorexPairingBeacon,
    kind_from_manufacturer_data,
    parse_manufacturer_data,
)

_STATE_TEXT = {0x04: "closed", 0x05: "opened", 0x06: "motion"}


def _default_name(address: str, kind: str | None) -> str:
    label = {KIND_DOOR: "Door", KIND_MOTION: "Motion"}.get(kind or "", "Sensor")
    return f"Lorex {label} {address[-5:].replace(':', '')}"


def _kind_of(info: BluetoothServiceInfoBleak) -> str | None:
    return kind_from_manufacturer_data(info.manufacturer_data.get(LOREX_MFR_ID))


class LorexBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle discovery and manual setup of Lorex BLE sensors."""

    VERSION = 1

    def __init__(self) -> None:
        self._address: str | None = None
        self._kind: str | None = None
        self._serial: str | None = None
        self._heard: str | None = None  # what the sensor did during "identify"
        self._target: str | None = None  # identify: only accept this address
        self._identify_task: asyncio.Task | None = None
        self._discovered: dict[str, str | None] = {}

    # ---- entry points -------------------------------------------------------

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """A Lorex advert was seen by a local adapter or Bluetooth proxy."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = self._target = discovery_info.address
        self._kind = _kind_of(discovery_info)
        self.context["title_placeholders"] = {"name": _default_name(self._address, self._kind)}
        return await self.async_step_bluetooth_menu()

    async def async_step_bluetooth_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="bluetooth_menu",
            menu_options=["identify", "confirm"],
            description_placeholders={"address": self._address},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual add: identify by triggering (recommended) or pick from a list."""
        return self.async_show_menu(step_id="user", menu_options=["identify", "pick"])

    # ---- identify by triggering the sensor ----------------------------------

    async def async_step_identify(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._identify_task is None:
            # background task: it waits on the user, so HA must not block on it
            self._identify_task = self.hass.async_create_background_task(
                self._async_wait_for_trigger(), f"{DOMAIN} identify", eager_start=False
            )
        if not self._identify_task.done():
            return self.async_show_progress(
                step_id="identify",
                progress_action="wait_trigger" if self._target is None else "wait_trigger_one",
                progress_task=self._identify_task,
                description_placeholders={
                    "address": self._target or "",
                    "timeout": str(const.IDENTIFY_TIMEOUT),
                },
            )
        heard = self._identify_task.result()
        self._identify_task = None
        if not heard:
            return self.async_show_progress_done(next_step_id="not_heard")
        return self.async_show_progress_done(next_step_id="confirm")

    async def async_step_not_heard(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_abort(
            reason="not_heard", description_placeholders={"timeout": str(const.IDENTIFY_TIMEOUT)}
        )

    async def _async_wait_for_trigger(self) -> bool:
        """Wait for a NEW event or pairing beacon from an unconfigured sensor."""
        configured = self._async_current_ids(include_ignore=False)
        # What HA already knows; it is replayed on registration and must not count.
        baseline = {
            info.address: info.manufacturer_data.get(LOREX_MFR_ID)
            for info in async_discovered_service_info(self.hass, connectable=False)
        }
        found: asyncio.Future[bool] = self.hass.loop.create_future()

        @callback
        def _on_advert(info: BluetoothServiceInfoBleak, change: BluetoothChange) -> None:
            data = info.manufacturer_data.get(LOREX_MFR_ID)
            if found.done() or not data or data == baseline.get(info.address):
                return
            if info.address in configured or (self._target and info.address != self._target):
                return
            parsed = parse_manufacturer_data(data)
            if isinstance(parsed, LorexPairingBeacon):
                self._serial = parsed.serial
                self._heard = f"pairing mode (serial {parsed.serial})"
            elif isinstance(parsed, LorexEvent):
                self._kind = parsed.kind or self._kind
                self._heard = _STATE_TEXT.get(parsed.state, f"event 0x{parsed.state:02X}")
            else:
                return
            self._address = info.address
            found.set_result(True)

        cancel = bluetooth.async_register_callback(
            self.hass,
            _on_advert,
            BluetoothCallbackMatcher(manufacturer_id=LOREX_MFR_ID, connectable=False),
            BluetoothScanningMode.PASSIVE,
        )
        try:
            async with asyncio.timeout(const.IDENTIFY_TIMEOUT):
                return await found
        except TimeoutError:
            return False
        finally:
            cancel()

    # ---- pick from the list of sensors HA has heard --------------------------

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            self._kind = self._discovered.get(self._address)
            return await self.async_step_confirm()

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=False):
            if LOREX_MFR_ID in info.manufacturer_data and info.address not in configured:
                self._discovered[info.address] = _kind_of(info)
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        options = {
            addr: f"{addr} ({KIND_LABELS.get(kind, 'type not known yet')})"
            for addr, kind in self._discovered.items()
        }
        return self.async_show_form(
            step_id="pick",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(options)}),
        )

    # ---- confirm --------------------------------------------------------------

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the sensor and confirm its type."""
        assert self._address is not None
        await self.async_set_unique_id(self._address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            data = {CONF_KIND: user_input[CONF_KIND]}
            if self._serial:
                data[CONF_SERIAL] = self._serial
            return self.async_create_entry(title=user_input[CONF_NAME], data=data)
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=_default_name(self._address, self._kind)): str,
                vol.Required(CONF_KIND, default=self._kind or KIND_DOOR): vol.In(KIND_LABELS),
            }
        )
        return self.async_show_form(
            step_id="confirm",
            data_schema=schema,
            description_placeholders={
                "address": self._address,
                "detected": KIND_LABELS.get(self._kind or "", "not detected yet"),
                "heard": self._heard or "not checked",
                "serial": self._serial or "unknown",
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return LorexBleOptionsFlow()


class LorexBleOptionsFlow(OptionsFlow):
    """Motion sensors: how long to stay on after the last trigger."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self.config_entry.data.get(CONF_KIND) != KIND_MOTION:
            return self.async_abort(reason="no_options")
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_MOTION_TIMEOUT, DEFAULT_MOTION_TIMEOUT)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MOTION_TIMEOUT, default=current): vol.All(
                        vol.Coerce(int), vol.Range(min=5, max=3600)
                    )
                }
            ),
        )
