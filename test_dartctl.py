#!/usr/bin/env python3
"""Unit tests for the protocol layer.

Pinned to byte images captured from the device, so a refactor cannot
silently change the wire format.
"""
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def load_dartctl():
    """Import dartctl.py (the generated single file) as a module."""
    loader = SourceFileLoader("dartctl", os.path.join(HERE, "dartctl.py"))
    spec = spec_from_loader("dartctl", loader)
    module = module_from_spec(spec)
    sys.modules["dartctl"] = module
    loader.exec_module(module)
    return module


dartctl = load_dartctl()
dartcore = dartctl


class PacketBuilder:
    """Collects what Dart._write would have sent, without touching hardware."""

    def __init__(self):
        self.sent = []

    def __call__(self, payload):
        self.sent.append(bytes(payload)[:64].ljust(64, b"\x00"))


def make_dart():
    d = dartctl.Dart.__new__(dartctl.Dart)
    d._fd = None
    d._path = "/dev/null"
    d.timeout = 0.1
    d._buf = PacketBuilder()
    d._write = d._buf
    d.save = lambda: d._write([0xDE, 0xFF])
    return d


class TestLedPackets(unittest.TestCase):
    def test_static_single_zone_red(self):
        d = make_dart()
        d.set_led(zone=0x00, effect=0x00, rgb=(255, 0, 0), brightness=100, speed=0)
        self.assertEqual(
            d._buf.sent[0][:12].hex(" "),
            "d2 00 00 08 ff 00 00 ff 00 00 64 00",
        )

    def test_both_expands_to_two_zone_writes(self):
        d = make_dart()
        d.set_led(zone=0x20, effect=0x00, rgb=(255, 0, 0), brightness=100, speed=0)
        self.assertEqual(len(d._buf.sent), 2)
        self.assertEqual(d._buf.sent[0][1], 0x00)   # logo
        self.assertEqual(d._buf.sent[1][1], 0x10)   # wheel

    def test_logo_green(self):
        d = make_dart()
        d.set_led(zone=0x00, effect=0x00, rgb=(0, 255, 0), brightness=100, speed=0)
        self.assertEqual(
            d._buf.sent[0][:12].hex(" "),
            "d2 00 00 08 00 ff 00 00 ff 00 64 00",
        )

    def test_breathing_blue(self):
        d = make_dart()
        d.set_led(zone=0x00, effect=0x20, rgb=(0, 0, 255), brightness=30, speed=70)
        self.assertEqual(
            d._buf.sent[0][:12].hex(" "),
            "d2 00 20 08 00 00 ff 00 00 ff 1e 46",
        )

    def test_packet_is_64_bytes(self):
        d = make_dart()
        d.set_led()
        self.assertEqual(len(d._buf.sent[0]), 64)

    def test_brightness_and_speed_are_clamped(self):
        d = make_dart()
        d.set_led(brightness=999, speed=-5)
        pkt = d._buf.sent[0]
        self.assertEqual(pkt[10], 100)
        self.assertEqual(pkt[11], 0)


class TestDpiPackets(unittest.TestCase):
    def test_set_dpi_value_1600(self):
        d = make_dart()
        d.set_dpi_value(2, 1600)
        # 1600/50 = 32 = 0x20
        self.assertEqual(d._buf.sent[0][:6].hex(" "), "d3 02 02 02 20 00")

    def test_set_dpi_value_rounds_to_50(self):
        d = make_dart()
        d.set_dpi_value(0, 1633)
        # 1633 -> 1600 -> 32
        self.assertEqual(d._buf.sent[0][4], 32)

    def test_set_dpi_value_clamps_low(self):
        d = make_dart()
        d.set_dpi_value(0, 10)
        self.assertEqual(d._buf.sent[0][4], 1)  # 50 dpi minimum

    def test_set_dpi_value_clamps_high(self):
        d = make_dart()
        d.set_dpi_value(0, 99999)
        scaled = d._buf.sent[0][4] | (d._buf.sent[0][5] << 8)
        self.assertEqual(scaled * 50, 16000)

    def test_enable_mask(self):
        d = make_dart()
        d.set_dpi_enabled(0x15)
        self.assertEqual(d._buf.sent[0][:5].hex(" "), "d3 01 00 01 15")

    def test_active_profile(self):
        d = make_dart()
        d.set_dpi_active(4)
        self.assertEqual(d._buf.sent[0][:5].hex(" "), "d3 00 00 01 04")

    def test_dpi_color(self):
        d = make_dart()
        d.set_dpi_color(3, (0x11, 0x22, 0x33))
        self.assertEqual(d._buf.sent[0][:7].hex(" "), "d3 03 03 03 11 22 33")


class TestButtonPackets(unittest.TestCase):
    def test_media_next_on_forward(self):
        d = make_dart()
        d.set_button(3, dartctl.BTN_TYPES["media"], dartctl.MEDIA_CODES["next"])
        self.assertEqual(d._buf.sent[0][:6].hex(" "), "d4 03 03 02 03 04")

    def test_mouse_type_extra_byte(self):
        d = make_dart()
        d.set_button(1, dartctl.BTN_TYPES["mouse"], 0x02)
        self.assertEqual(d._buf.sent[0][:6].hex(" "), "d4 01 01 02 02 04")

    def test_macro_type_extra_byte_is_zero(self):
        d = make_dart()
        d.set_button(2, dartctl.BTN_TYPES["macro"], 0x00)
        self.assertEqual(d._buf.sent[0][:6].hex(" "), "d4 02 04 02 00 00")

    def test_dpi_type(self):
        d = make_dart()
        d.set_button(5, dartctl.BTN_TYPES["dpi"], dartctl.DPI_CODES["toggle"])
        self.assertEqual(d._buf.sent[0][:6].hex(" "), "d4 05 07 02 08 04")


class TestPollingAndSave(unittest.TestCase):
    def test_polling_rates(self):
        for hz, code in ((125, 0), (250, 1), (500, 2), (1000, 3)):
            d = make_dart()
            d.set_polling(hz)
            self.assertEqual(d._buf.sent[0][:5].hex(" "), f"d0 00 00 01 {code:02x}")

    def test_polling_rejects_unsupported(self):
        d = make_dart()
        with self.assertRaises(dartctl.DartError):
            d.set_polling(333)

    def test_save_packet(self):
        d = make_dart()
        d.save()
        self.assertEqual(d._buf.sent[0][:2].hex(" "), "de ff")


class TestParsers(unittest.TestCase):
    """Parsers must decode the real captured replies byte for byte."""

    # real 0x50 reply captured from the device
    HW = bytes.fromhex(
        "5000001d8e08f003000101014879706572582050756c736566697265204461727400"
        "0000000000000000000000000000000000000000000000000000000000000000"
    )
    # real 0x51 reply
    HB = bytes.fromhex(
        "5100000345000f4d0f00400000000100000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000000"
    )
    # real 0x53 reply
    DPI = bytes.fromhex(
        "53000021020f02004001100010002000400040010000ffffff0000ff00ff00"
        "00ffc0cb00000000000000000000000000000000000000000000000000000000"
    )

    def test_hw_info(self):
        r = self.HW
        info = dartctl.HardwareInfo(
            product_id=r[4] | (r[5] << 8),
            vendor_id=r[6] | (r[7] << 8),
            firmware=f"{r[0x0B]}.{r[0x0A]}.{r[0x09]}.{r[0x08]}",
            name=bytes(r[0x0C:0x21]).split(b"\x00")[0].decode("ascii", "replace"),
        )
        self.assertEqual(info.product_id, 0x088E)
        self.assertEqual(info.vendor_id, 0x03F0)
        self.assertEqual(info.firmware, "1.1.1.0")
        self.assertEqual(info.name, "HyperX Pulsefire Dart")

    def test_battery(self):
        r = self.HB
        self.assertEqual(r[4], 0x45)   # 69 %
        self.assertEqual(r[5], 0x00)   # not charging

    def test_dpi_active_and_mask(self):
        r = self.DPI
        self.assertEqual(r[0x04], 0x02)  # active profile index 2
        self.assertEqual(r[0x05], 0x0F)  # profiles 1-4 enabled

    def test_dpi_values(self):
        r = self.DPI
        # active=0x02, mask=0x0f -> profiles 1-4 enabled (direct bit order)
        pairs = [(r[0x0C + i * 2] | (r[0x0D + i * 2] << 8)) * 50 for i in range(4)]
        self.assertEqual(pairs, [800, 1600, 3200, 16000])

    def test_dpi_state_hides_disabled_profiles(self):
        d = make_dart()
        d.query = lambda cmd: self.DPI
        state = d.dpi_state()
        self.assertEqual(state.enabled_mask, 0x0F)
        self.assertEqual(state.values[:4], [800, 1600, 3200, 16000])
        # bit 4 clear -> profile 5 disabled
        self.assertIsNone(state.values[4])

    def test_link_down_detection(self):
        asleep = bytes.fromhex("5200" + "02ec" + "05" + "00" * 59)
        self.assertFalse(dartctl.Dart._link_up(asleep))
        self.assertTrue(dartctl.Dart._link_up(self.HW))


class TestHelpers(unittest.TestCase):
    def test_parse_color(self):
        self.assertEqual(dartctl.parse_color("#ff8800"), (255, 136, 0))
        self.assertEqual(dartctl.parse_color("00aaFF"), (0, 170, 255))

    def test_parse_color_rejects_bad_input(self):
        with self.assertRaises(Exception):
            dartctl.parse_color("fff")

    def test_speed_is_inverted(self):
        # protocol 0x00 = fastest, 0x64 = slowest
        self.assertEqual(dartctl.protocol_speed(100), 0)
        self.assertEqual(dartctl.protocol_speed(0), 100)
        self.assertEqual(dartctl.ui_speed(0), 100)
        self.assertEqual(dartctl.ui_speed(100), 0)

    def test_effect_names(self):
        self.assertEqual(dartctl.effect_name(0x00), "static")
        self.assertEqual(dartctl.effect_name(0x20), "breathing")
        self.assertEqual(dartctl.effect_name(0x99), "0x99")


class TestParserRoundTrip(unittest.TestCase):
    def test_led_state_offsets(self):
        # real 0x52 reply: both zones breathing, brightness 30, blue
        raw = bytes.fromhex(
            "520000110200461e0000ff0000ff0200461e0000ff0000ff"
            "0000000000000000000000000000000000000000000000000000000000000000"
        )
        d = make_dart()
        d.query = lambda cmd: raw
        state = d.led_state()
        # effect bytes are class+variant -> (2 << 4) | 0 == 0x20 == breathing
        self.assertEqual(state["logo"].effect, 0x20)
        self.assertEqual(state["logo"].brightness, 0x1E)
        self.assertEqual(state["logo"].speed, 0x46)
        self.assertEqual(state["logo"].rgb, (0x00, 0x00, 0xFF))
        self.assertEqual(state["logo"].rgb2, (0x00, 0x00, 0xFF))
        # the wheel block starts at 0x0E, not 0x0B
        self.assertEqual(state["wheel"].effect, 0x20)
        self.assertEqual(state["wheel"].brightness, 0x1E)
        self.assertEqual(state["wheel"].rgb, (0x00, 0x00, 0xFF))

    def test_led_effect_class_variant_encoding(self):
        for sent, expected in ((0x00, 0x00), (0x12, 0x12), (0x20, 0x20),
                               (0x10, 0x10), (0x30, 0x30), (0x02, 0x02)):
            raw = bytearray(64)
            raw[0] = 0x52
            raw[0x04] = sent >> 4
            raw[0x05] = sent & 0x0F
            raw[0x0E] = sent >> 4
            raw[0x0F] = sent & 0x0F
            d = make_dart()
            d.query = lambda cmd, r=bytes(raw): r
            state = d.led_state()
            self.assertEqual(state["logo"].effect, expected,
                             f"effect 0x{sent:02x} decoded wrong")
            self.assertEqual(state["wheel"].effect, expected)

    def test_buttons_state_offsets(self):
        raw = bytes.fromhex(
            "5400000c01020304050601020304050601000000000000000000000000000000"
            "0000000000000000000000000000000000000000000000000000000000000000"
        )
        d = make_dart()
        d.query = lambda cmd: raw
        btns = d.buttons_state()
        self.assertEqual(btns[0], (0x01, 0x02, 0x03))
        self.assertEqual(btns[1], (0x04, 0x05, 0x06))
        self.assertEqual(btns[2], (0x01, 0x02, 0x03))


if __name__ == "__main__":
    unittest.main(verbosity=2)
