"""Decoder for Lorex (Dahua) BLE sensor advertisements.

Lorex AK41TK door/window and AM41TK motion sensors (Telink TLSR8266) broadcast
non-connectable advertisements with manufacturer ID 0x4448 ("DH", Dahua).
The payload below is what Home Assistant exposes as manufacturer_data[0x4448]
(i.e. without the 2-byte company ID).

Event frame (23 bytes), sent once per state change:
    [0]      0x05            frame type: event
    [1]      seq             +1 per event (wraps), same value repeated per adv channel
    [2]      ?               varies per event
    [3:6]    00 00 00
    [6:22]   16 bytes        encrypted (AES block for the Lorex hub; not needed)
    [22]     state           cleartext: 0x04 closed, 0x05 open (door), 0x06 motion

Pairing beacon (sent while the sensor is in pairing mode):
    [0:6]    MAC address
    [6:9]    01 xx 02        (xx looked like a device-type byte: 0x04 on the motion sensor)
    [9:..]   ASCII serial, NUL terminated (e.g. "ND000000000001")

This module has no Home Assistant imports so it can be unit tested on its own.
"""
from __future__ import annotations

from dataclasses import dataclass

LOREX_MFR_ID = 0x4448

FRAME_EVENT = 0x05

STATE_CLOSED = 0x04
STATE_OPEN = 0x05
STATE_MOTION = 0x06

KIND_DOOR = "door"
KIND_MOTION = "motion"

_STATE_KIND = {
    STATE_CLOSED: KIND_DOOR,
    STATE_OPEN: KIND_DOOR,
    STATE_MOTION: KIND_MOTION,
}


@dataclass(frozen=True)
class LorexEvent:
    """A state-change event broadcast by a paired or unpaired sensor."""

    seq: int
    state: int
    raw: bytes

    @property
    def kind(self) -> str | None:
        return _STATE_KIND.get(self.state)

    @property
    def is_open(self) -> bool | None:
        if self.state == STATE_OPEN:
            return True
        if self.state == STATE_CLOSED:
            return False
        return None

    @property
    def is_motion(self) -> bool:
        return self.state == STATE_MOTION


@dataclass(frozen=True)
class LorexPairingBeacon:
    """Advertisement sent while a sensor is in pairing mode."""

    mac: str
    type_byte: int
    serial: str


def parse_manufacturer_data(data: bytes) -> LorexEvent | LorexPairingBeacon | None:
    """Parse manufacturer_data[0x4448]. Returns None for anything unrecognised."""
    if len(data) == 23 and data[0] == FRAME_EVENT and data[3:6] == b"\x00\x00\x00":
        return LorexEvent(seq=data[1], state=data[22], raw=bytes(data))
    if len(data) >= 10 and data[6] == 0x01 and data[8] == 0x02:
        serial = data[9:].split(b"\x00", 1)[0]
        if serial and all(0x20 <= b < 0x7F for b in serial):
            mac = ":".join(f"{b:02X}" for b in data[0:6])
            return LorexPairingBeacon(mac=mac, type_byte=data[7], serial=serial.decode("ascii"))
    return None


def kind_from_manufacturer_data(data: bytes | None) -> str | None:
    """Best guess at sensor type from a single advertisement (None if unknown)."""
    if not data:
        return None
    parsed = parse_manufacturer_data(data)
    if isinstance(parsed, LorexEvent):
        return parsed.kind
    return None
