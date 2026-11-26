"""Constants for the Lorex BLE integration."""
from __future__ import annotations

from .parser import KIND_DOOR, KIND_MOTION

DOMAIN = "lorex_ble"

CONF_KIND = "kind"
CONF_MOTION_TIMEOUT = "motion_timeout"
DEFAULT_MOTION_TIMEOUT = 30  # seconds; the sensor re-triggers every ~5 s while it sees movement

SIGNAL_EVENT = f"{DOMAIN}_event"
EVENT_LOREX = f"{DOMAIN}_event"  # fired on the HA bus for every new sensor event

MODELS = {
    KIND_DOOR: "AK41TK Door/Window Sensor",
    KIND_MOTION: "AM41TK Motion Sensor",
}
KIND_LABELS = {
    KIND_DOOR: "Door / window",
    KIND_MOTION: "Motion",
}

# An advert older than this when we first see it (e.g. replayed at startup)
# must not trigger motion.
STALE_SECONDS = 10

CONF_SERIAL = "serial"

# "Identify" step of the config flow: how long to wait for the user to trigger a sensor.
IDENTIFY_TIMEOUT = 90  # seconds
