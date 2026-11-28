#!/usr/bin/env python3
"""Exercise the dartctl CLI argument handling without touching hardware."""
import os
import unittest
import sys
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


class Recorder:
    def __init__(self):
        self.sent = []

    def _write(self, payload):
        self.sent.append(bytes(payload)[:64].ljust(64, b"\x00"))


def fake_dev():
    d = dartctl.Dart.__new__(dartctl.Dart)
    d._fd = None
    d._path = "/dev/null"
    d.timeout = 0.1
    rec = Recorder()
    d._write = rec._write
    d.save = lambda: rec._write([0xDE, 0xFF])
    d._rec = rec
    return d


def run(argv):
    """Parse argv and dispatch, returning the captured writer."""
    args = dartctl.build_parser().parse_args(argv)
    dev = fake_dev()
    args.func(args, dev)
    return dev._rec.sent


class TestLedCli(unittest.TestCase):
    def test_basic(self):
        sent = run(["led", "--color", "ff0000"])
        # "both" is expanded into logo (0x00) then wheel (0x10) writes,
        # because the firmware ignores the 0x20 selector.
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0][:12].hex(" "),
                         "d2 00 00 08 ff 00 00 ff 00 00 64 32")
        self.assertEqual(sent[1][:2].hex(" "), "d2 10")

    def test_zone_and_effect(self):
        sent = run(["led", "--zone", "logo", "--effect", "breathing",
                    "--color", "00ff00", "--brightness", "25", "--speed", "0"])
        pkt = sent[0]
        self.assertEqual(pkt[1], 0x00)          # logo
        self.assertEqual(pkt[2], 0x20)          # breathing
        self.assertEqual(pkt[10], 25)           # brightness
        self.assertEqual(pkt[11], 100)          # speed 0 -> slowest

    def test_speed_is_converted(self):
        sent = run(["led", "--speed", "100"])
        self.assertEqual(sent[0][11], 0)        # fastest

    def test_save_appends_packet(self):
        sent = run(["led", "--color", "ffffff", "--save"])
        self.assertEqual(sent[-1][:2].hex(" "), "de ff")
        self.assertEqual(len(sent), 3)   # logo + wheel + save

    def test_led_off(self):
        sent = run(["led-off"])
        self.assertEqual(len(sent), 2)
        for packet in sent:
            self.assertIn(packet[1], (0x00, 0x10))
            self.assertEqual(packet[10], 0)


class TestDpiCli(unittest.TestCase):
    def test_active(self):
        sent = run(["dpi", "active", "3"])
        self.assertEqual(sent[0][:5].hex(" "), "d3 00 00 01 02")

    def test_enable(self):
        sent = run(["dpi", "enable", "--mask", "0x1f"])
        self.assertEqual(sent[0][:5].hex(" "), "d3 01 00 01 1f")

    def test_color(self):
        sent = run(["dpi", "color", "2", "--color", "ff8800"])
        self.assertEqual(sent[0][:7].hex(" "), "d3 03 01 03 ff 88 00")


class TestButtonCli(unittest.TestCase):
    def test_media_next(self):
        sent = run(["buttons", "set", "forward", "next"])
        self.assertEqual(sent[0][:6].hex(" "), "d4 03 03 02 03 04")

    def test_mouse_function(self):
        sent = run(["buttons", "set", "back", "middle"])
        self.assertEqual(sent[0][:6].hex(" "), "d4 04 01 02 03 04")

    def test_dpi_toggle(self):
        sent = run(["buttons", "set", "dpi", "toggle"])
        self.assertEqual(sent[0][:6].hex(" "), "d4 05 07 02 08 04")

    def test_numeric_keyboard_usage(self):
        sent = run(["buttons", "set", "right", "0x04"])
        self.assertEqual(sent[0][:6].hex(" "), "d4 01 02 02 04 04")

    def test_unknown_function_rejected(self):
        with self.assertRaises(dartctl.DartError):
            run(["buttons", "set", "right", "banana"])


class TestPollingCli(unittest.TestCase):
    def test_1000hz(self):
        sent = run(["polling", "1000"])
        self.assertEqual(sent[0][:5].hex(" "), "d0 00 00 01 03")


class TestMacroCli(unittest.TestCase):
    def test_macro_produces_data_then_assign(self):
        sent = run(["macro", "middle", "key:0x04", "delay:100", "key:0x05"])
        self.assertEqual(sent[0][0], 0xD6)      # macro data
        self.assertEqual(sent[-1][0], 0xD5)     # assignment last
        self.assertEqual(sent[-1][1], 0x02)     # middle button

    def test_macro_modifiers(self):
        sent = run(["macro", "back", "key:0x04", "--modifiers", "lctrl"])
        row = sent[0][4:14]
        self.assertEqual(row[0], 0x1A)
        self.assertEqual(row[1], 0x01)   # left ctrl

    def test_macro_mouse_step(self):
        sent = run(["macro", "forward", "mouse:left"])
        row = sent[0][4:14]
        self.assertEqual(row[0], 0x25)
        self.assertEqual(row[1], 0x01)

    def test_bad_modifier_rejected(self):
        with self.assertRaises(dartctl.DartError):
            run(["macro", "back", "key:0x04", "--modifiers", "hyper"])


class TestRawCli(unittest.TestCase):
    def test_raw_sends_bytes(self):
        sent = run(["raw", "d2 20 00 08 01 02 03", "--read", "0"])
        self.assertEqual(sent[0][:7].hex(" "), "d2 20 00 08 01 02 03")

    def test_raw_rejects_oversize(self):
        with self.assertRaises(dartctl.DartError):
            run(["raw", " ".join(["ff"] * 70), "--read", "0"])

    def test_raw_rejects_garbage(self):
        with self.assertRaises(dartctl.DartError):
            run(["raw", "zz", "--read", "0"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
