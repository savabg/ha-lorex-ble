"""Parser tests using payloads captured from real sensors (2026-11-24)."""
import importlib.util, pathlib

spec = importlib.util.spec_from_file_location(
    "lorex_parser", pathlib.Path(__file__).parent.parent / "custom_components/lorex_ble/parser.py")
import sys
p = importlib.util.module_from_spec(spec); sys.modules["lorex_parser"] = p; spec.loader.exec_module(p)

def mfr(hexstr):  # strip the AD header "1a ff 48 44" -> HA's manufacturer_data[0x4448]
    b = bytes.fromhex(hexstr.replace(" ", ""))
    assert b[:4] == bytes.fromhex("1aff4844")
    return b[4:]

DOOR_CLOSED = mfr("1a ff 48 44 05 38 19 00 00 00 71 95 d5 c5 cd e1 73 ab e9 53 8b 0e 10 06 b0 f8 04")
DOOR_OPEN = mfr("1a ff 48 44 05 24 21 00 00 00 00 83 1a 96 16 78 b2 cd b4 c9 15 82 58 66 c9 71 05")
MOTION = mfr("1a ff 48 44 05 99 63 00 00 00 82 9f f5 72 5b a9 02 81 4a 45 fe d8 44 6d a7 76 06")
BEACON = bytes.fromhex("a4c1380000020104024e4430303030303030303030303100")

def test_door_closed():
    e = p.parse_manufacturer_data(DOOR_CLOSED)
    assert isinstance(e, p.LorexEvent) and e.seq == 0x38 and e.is_open is False and e.kind == p.KIND_DOOR

def test_door_open():
    e = p.parse_manufacturer_data(DOOR_OPEN)
    assert e.seq == 0x24 and e.is_open is True and e.kind == p.KIND_DOOR

def test_motion():
    e = p.parse_manufacturer_data(MOTION)
    assert e.seq == 0x99 and e.is_motion and e.is_open is None and e.kind == p.KIND_MOTION

def test_beacon():
    b = p.parse_manufacturer_data(BEACON)
    assert isinstance(b, p.LorexPairingBeacon)
    assert b.mac == "A4:C1:38:00:00:02" and b.serial == "ND000000000001" and b.type_byte == 4
    assert p.kind_from_manufacturer_data(BEACON) is None

def test_garbage():
    for d in (b"", b"\x05", bytes(23), bytes.fromhex("0102030405")):
        assert p.parse_manufacturer_data(d) is None
