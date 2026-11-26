"""End-to-end tests: real HA Bluetooth manager -> lorex_ble config flow + entities."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import time

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_get_advertisement_callback,
)
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.lorex_ble.const import CONF_KIND, CONF_MOTION_TIMEOUT, DOMAIN

DOOR = "A4:C1:38:00:00:01"
MOTION = "A4:C1:38:00:00:02"
MFR = 0x4448


def event(seq: int, state: int) -> bytes:
    # shape of a real captured event, with seq/state substituted
    b = bytearray.fromhex("05 38 19 00 00 00 71 95 d5 c5 cd e1 73 ab e9 53 8b 0e 10 06 b0 f8 04")
    b[1], b[22] = seq, state
    return bytes(b)


def inject(hass: HomeAssistant, address: str, payload: bytes, *, age: float = 0.0, rssi: int = -50) -> None:
    md = {MFR: payload}
    adv = AdvertisementData(
        local_name=None, manufacturer_data=md, service_data={}, service_uuids=[],
        tx_power=None, rssi=rssi, platform_data=(),
    )
    info = BluetoothServiceInfoBleak(
        name=address, address=address, rssi=rssi, manufacturer_data=md, service_data={},
        service_uuids=[], source="aa:bb:cc:dd:ee:ff", device=BLEDevice(address, None, {}),
        advertisement=adv, connectable=False, time=time.monotonic() - age, tx_power=None,
    )
    async_get_advertisement_callback(hass)(info)


async def _setup_bt(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "bluetooth", {})
    await hass.async_block_till_done()


async def _add_entry(hass: HomeAssistant, address: str, kind: str, **options) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=address, title=f"Lorex {kind}",
                            data={CONF_KIND: kind}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _state(hass, kind):
    states = [s for s in hass.states.async_all("binary_sensor")]
    assert len(states) == 1, states
    return states[0]


async def _wait_for_flows(hass: HomeAssistant) -> list:
    # the discovery flow starts after HA imports config_flow in the executor
    for _ in range(50):
        await hass.async_block_till_done()
        if flows := hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            return flows
        await asyncio.sleep(0.02)
    return []


BEACON = bytes.fromhex("a4c138000002010402") + b"ND000000000001\x00"


async def _progress_result(hass: HomeAssistant, flow_id: str):
    """Wait for the identify task, let HA advance the flow, return the next step."""
    flow = hass.config_entries.flow._progress[flow_id]
    aborted = {}
    orig_abort = flow.async_abort

    def _abort(**kw):
        aborted.update(kw)
        return orig_abort(**kw)

    flow.async_abort = _abort
    if flow._identify_task is not None:
        await flow._identify_task
    await hass.async_block_till_done()  # HA re-runs the step when the progress task ends
    if flow_id not in hass.config_entries.flow._progress:
        return {"type": FlowResultType.ABORT, **aborted}
    return await hass.config_entries.flow.async_configure(flow_id)


async def test_discovery_creates_door_entry(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    inject(hass, DOOR, event(0x40, 0x05))
    flows = await _wait_for_flows(hass)
    assert len(flows) == 1 and flows[0]["context"]["source"] == SOURCE_BLUETOOTH
    assert flows[0]["context"]["title_placeholders"]["name"] == "Lorex Door 0001"
    fid = flows[0]["flow_id"]
    result = await hass.config_entries.flow.async_configure(fid, {"next_step_id": "confirm"})
    assert result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(fid, {"name": "Front door", "kind": "door"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Front door" and result["data"] == {CONF_KIND: "door"}
    await hass.async_block_till_done()
    assert _state(hass, "door").attributes["device_class"] == "door"
    inject(hass, DOOR, event(0x41, 0x04))
    await hass.async_block_till_done()
    assert _state(hass, "door").state == "off"


async def test_discovery_identify_only_accepts_that_sensor(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    inject(hass, DOOR, event(0x40, 0x05))
    fid = (await _wait_for_flows(hass))[0]["flow_id"]
    result = await hass.config_entries.flow.async_configure(fid, {"next_step_id": "identify"})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    inject(hass, MOTION, event(0x10, 0x06))   # a different sensor: ignored
    inject(hass, DOOR, event(0x40, 0x05))     # same advert again: not a new trigger
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_get(fid)["step_id"] == "identify"
    inject(hass, DOOR, event(0x41, 0x04))     # user closes it
    result = await _progress_result(hass, fid)
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["heard"] == "closed"
    assert result["description_placeholders"]["detected"] == "Door / window"


async def test_user_identify_picks_the_triggered_sensor(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    await _add_entry(hass, DOOR, "door")
    inject(hass, MOTION, event(0x10, 0x06))   # heard before the user started: must not count
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU and result["menu_options"] == ["identify", "pick"]
    fid = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(fid, {"next_step_id": "identify"})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_get(fid)["step_id"] == "identify"
    inject(hass, DOOR, event(0x60, 0x05))     # already added: ignored
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_get(fid)["step_id"] == "identify"
    inject(hass, MOTION, event(0x11, 0x06))   # the one the user waved at
    result = await _progress_result(hass, fid)
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["address"] == MOTION
    assert result["description_placeholders"]["detected"] == "Motion"
    result = await hass.config_entries.flow.async_configure(fid, {"name": "Hall", "kind": "motion"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"] == {CONF_KIND: "motion"}


async def test_identify_by_pairing_beacon_records_serial(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    fid = result["flow_id"]
    await hass.config_entries.flow.async_configure(fid, {"next_step_id": "identify"})
    await hass.async_block_till_done()  # listening has started
    inject(hass, MOTION, BEACON)
    result = await _progress_result(hass, fid)
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"]["serial"] == "ND000000000001"
    result = await hass.config_entries.flow.async_configure(fid, {"name": "Hall", "kind": "motion"})
    assert result["data"] == {CONF_KIND: "motion", "serial": "ND000000000001"}
    await hass.async_block_till_done()
    from homeassistant.helpers import device_registry as dr
    dev = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, MOTION)})
    assert dev.serial_number == "ND000000000001"


async def test_identify_times_out(hass: HomeAssistant, monkeypatch) -> None:
    from custom_components.lorex_ble import const
    monkeypatch.setattr(const, "IDENTIFY_TIMEOUT", 0.05)
    await _setup_bt(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    fid = result["flow_id"]
    await hass.config_entries.flow.async_configure(fid, {"next_step_id": "identify"})
    await asyncio.sleep(0.1)
    result = await _progress_result(hass, fid)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "not_heard"


async def test_serial_learned_later_from_beacon(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    entry = await _add_entry(hass, MOTION, "motion")
    inject(hass, MOTION, BEACON); await hass.async_block_till_done()
    assert entry.data["serial"] == "ND000000000001"
    from homeassistant.helpers import device_registry as dr
    assert dr.async_get(hass).async_get_device(identifiers={(DOMAIN, MOTION)}).serial_number == "ND000000000001"


async def test_user_pick_flow(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "pick"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_devices_found"
    inject(hass, MOTION, event(0x10, 0x06))
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "pick"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "pick"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"address": MOTION})
    assert result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Hall", "kind": "motion"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"] == {CONF_KIND: "motion"}


async def test_door_states(hass: HomeAssistant, caplog) -> None:
    await _setup_bt(hass)
    await _add_entry(hass, DOOR, "door")
    assert _state(hass, "door").state == "unknown"
    inject(hass, DOOR, event(0x50, 0x05)); await hass.async_block_till_done()
    assert _state(hass, "door").state == "on"
    inject(hass, DOOR, event(0x51, 0x04)); await hass.async_block_till_done()
    st = _state(hass, "door")
    assert st.state == "off" and st.attributes["sequence"] == 0x51 and st.attributes["rssi"] == -50
    # unknown event type (the 0xBC seen once in captures) must not change open/closed
    inject(hass, DOOR, event(0x52, 0xBC)); await hass.async_block_till_done()
    st = _state(hass, "door")
    assert st.state == "off"
    assert st.attributes["last_unidentified_state"] == "0xBC" and st.attributes["last_unidentified_at"]
    assert "unexpected state 0xbc" in caplog.text
    # next normal event keeps the unidentified-state record
    inject(hass, DOOR, event(0x53, 0x05)); await hass.async_block_till_done()
    st = _state(hass, "door")
    assert st.state == "on" and st.attributes["last_unidentified_state"] == "0xBC"


async def _tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_motion_on_then_clears(hass: HomeAssistant, freezer) -> None:
    await _setup_bt(hass)
    await _add_entry(hass, MOTION, "motion", **{CONF_MOTION_TIMEOUT: 30})
    assert _state(hass, "motion").state == "off"
    events = []
    hass.bus.async_listen("lorex_ble_event", lambda e: events.append(e.data))
    inject(hass, MOTION, event(0x91, 0x06)); await hass.async_block_till_done()
    assert _state(hass, "motion").state == "on"
    await _tick(hass, freezer, 20)
    assert _state(hass, "motion").state == "on"
    inject(hass, MOTION, event(0x92, 0x06)); await hass.async_block_till_done()  # re-trigger extends
    await _tick(hass, freezer, 20)   # 40s after first, 20s after second
    assert _state(hass, "motion").state == "on"
    await _tick(hass, freezer, 15)   # 35s after second
    assert _state(hass, "motion").state == "off"
    assert [e["seq"] for e in events] == [0x91, 0x92] and events[0]["kind"] == "motion"


async def test_stale_advert_does_not_trigger_motion(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    inject(hass, MOTION, event(0x20, 0x06), age=120)   # HA already knows an old advert
    await hass.async_block_till_done()
    await _add_entry(hass, MOTION, "motion")
    assert _state(hass, "motion").state == "off"
    inject(hass, MOTION, event(0x21, 0x06)); await hass.async_block_till_done()
    assert _state(hass, "motion").state == "on"


async def test_duplicate_seq_ignored(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    await _add_entry(hass, MOTION, "motion", **{CONF_MOTION_TIMEOUT: 30})
    events = []
    hass.bus.async_listen("lorex_ble_event", lambda e: events.append(e.data))
    inject(hass, MOTION, event(0x30, 0x06), rssi=-60); await hass.async_block_till_done()
    inject(hass, MOTION, event(0x30, 0x06), rssi=-40); await hass.async_block_till_done()  # same event, other channel
    assert len(events) == 1


async def test_options_flow(hass: HomeAssistant) -> None:
    await _setup_bt(hass)
    entry = await _add_entry(hass, MOTION, "motion")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_MOTION_TIMEOUT: 15})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_MOTION_TIMEOUT] == 15
    door = await _add_entry(hass, DOOR, "door")
    result = await hass.config_entries.options.async_init(door.entry_id)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_options"


async def test_rediscovery_and_reload_do_not_replay(hass: HomeAssistant) -> None:
    """Re-discovery of a configured sensor must not re-handle the last event."""
    await _setup_bt(hass)
    entry = await _add_entry(hass, MOTION, "motion")
    events = []
    hass.bus.async_listen("lorex_ble_event", lambda e: events.append(e.data))
    inject(hass, MOTION, event(0x60, 0x06)); await hass.async_block_till_done()
    for _ in range(10):  # let the (aborting) discovery flow run
        await asyncio.sleep(0.02); await hass.async_block_till_done()
    assert len(events) == 1
    # an explicit reload replays the last advert from HA's cache; still one event
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(events) == 1
