# Lorex BLE Sensors for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/savabg/ha-lorex-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/savabg/ha-lorex-ble/actions/workflows/validate.yml)

Local, hub-free support for **Lorex AK41TK door/window sensors** and **AM41TK motion sensors**
(for example from the AY41TR smart sensor starter kit).

These sensors broadcast every state change as a Bluetooth LE advertisement with the state in
cleartext. Home Assistant can read them through any Bluetooth adapter or
[ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html) in range.
The Lorex hub and the Lorex cloud are **not needed**.

## Features

- Automatic discovery through HA's Bluetooth integration (manufacturer ID `0x4448`).
- **"Identify it by triggering it"** setup: HA listens while you open/close or wave at a sensor,
  so you always add the one you mean.
- One `binary_sensor` per sensor: door (on = open) or motion.
- Motion clears 30 s after the last trigger (the sensors send no "clear"); adjustable per sensor.
- Door state is restored across restarts.
- Adverts from all proxies are combined and de-duplicated by sequence number.
- Attributes: `sequence`, `rssi`, `source` (which proxy heard it), `last_event`,
  `last_unidentified_state`, `last_unidentified_at`.
- A `lorex_ble_event` bus event for every sensor event (`address, seq, state, kind, rssi, source`).

## Requirements

- Home Assistant 2026.2 or newer.
- A working [Bluetooth](https://www.home-assistant.io/integrations/bluetooth/) setup: a local
  adapter or an ESPHome Bluetooth proxy near the sensors. Passive scanning is enough.

## Installation

### HACS (recommended)

1. In HACS, open the ⋮ menu → **Custom repositories**.
2. Add `https://github.com/savabg/ha-lorex-ble` with type **Integration**.
3. Search for **Lorex BLE Sensors**, download it, and **restart Home Assistant**.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=savabg&repository=ha-lorex-ble&category=integration)

### Manual

Copy `custom_components/lorex_ble/` into your HA config's `custom_components/` folder and restart.

## Setup

**Settings → Devices & services → Add integration → Lorex BLE Sensors → Identify it by triggering it**,
then open/close the door sensor or wave at the motion sensor within 90 s.
Discovered sensors also show up under *Discovered*.

Motion clear time: open the sensor's entry → **Configure**.

## Protocol

Non-connectable advertisement, manufacturer ID `0x4448` ("DH", Dahua), 23 bytes of payload:

```
05 | seq | ?? | 00 00 00 | 16-byte encrypted block | STATE
```

| STATE | Meaning |
|---|---|
| `04` | Door closed |
| `05` | Door open |
| `06` | Motion |
| other (`BC`, `E4` seen) | Unknown; recorded in `last_unidentified_state` |

Battery level is not available: it is probably inside the encrypted block.

## Development

```bash
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest -q
```

## Disclaimer

Not affiliated with or endorsed by Lorex or Dahua.
