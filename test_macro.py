#!/usr/bin/env python3
"""Unit tests for macro packet construction."""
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


macro = load_dartctl()


class TestDelays(unittest.TestCase):
    def test_delay_is_stored_in_2ms_units(self):
        row = macro.encode_delay(100)
        units = row[0] | (row[1] << 8)
        self.assertEqual(units, 50)

    def test_delay_low_byte_first(self):
        row = macro.encode_delay(1500)   # 750 units = 0x02EE
        self.assertEqual(row[0], 0xEE)
        self.assertEqual(row[1], 0x02)

    def test_delay_negative_rejected(self):
        with self.assertRaises(macro.MacroError):
            macro.encode_delay(-1)

    def test_delay_over_max_rejected(self):
        with self.assertRaises(macro.MacroError):
            macro.encode_delay(200000)


class TestRows(unittest.TestCase):
    def test_keyboard_row_layout(self):
        row = macro.encode_keyboard(0x04, modifiers=0x02, delay_units=0x32)
        self.assertEqual(row[0], 0x1A)
        self.assertEqual(row[1], 0x02)
        self.assertEqual(row[2], 0x04)
        self.assertEqual(row[8], 0x32)
        self.assertEqual(row[9], 0x00)
        self.assertEqual(len(row), 10)

    def test_mouse_row_layout(self):
        row = macro.encode_mouse(0x01, delay_units=0x32)
        self.assertEqual(row[0], 0x25)
        self.assertEqual(row[1], 0x01)
        self.assertEqual(row[2], 0x00)
        self.assertEqual(row[8], 0x32)
        self.assertEqual(len(row), 10)

    def test_key_must_fit_in_a_byte(self):
        with self.assertRaises(macro.MacroError):
            macro.encode_keyboard(0x1234)


class TestPacketSequence(unittest.TestCase):
    def test_single_packet_then_assign(self):
        packets = macro.build_macro_packets(
            0x02, [macro.KeyEvent(0x04, hold_ms=10)]
        )
        self.assertEqual(len(packets), 2)
        self.assertEqual(packets[0][0], macro.CMD_SET_MACRO_DATA)
        self.assertEqual(packets[0][1], 0x02)
        self.assertEqual(packets[0][2], 0x00)      # packet index
        self.assertEqual(packets[0][3], 1)         # one event, final packet
        self.assertEqual(packets[1][0], macro.CMD_SET_MACRO_ASSIGN)
        self.assertEqual(packets[1][4], 1)         # event count

    def test_all_packets_are_64_bytes(self):
        packets = macro.build_macro_packets(
            0x03, [macro.KeyEvent(0x04)] * 9
        )
        for packet in packets:
            self.assertEqual(len(packet), 64)

    def test_seven_events_split_into_two_packets(self):
        events = [macro.KeyEvent(0x04)] * 7
        packets = macro.build_macro_packets(0x03, events)
        data = [p for p in packets if p[0] == macro.CMD_SET_MACRO_DATA]
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0][3], macro.CONTINUATION)
        self.assertEqual(data[1][3], 1)   # second packet holds the remainder

    def test_assign_is_last(self):
        packets = macro.build_macro_packets(0x02, [macro.MouseEvent(0x01)])
        self.assertEqual(packets[-1][0], macro.CMD_SET_MACRO_ASSIGN)

    def test_empty_macro_rejected(self):
        with self.assertRaises(macro.MacroError):
            macro.build_macro_packets(0x02, [])

    def test_delay_before_event_becomes_its_own_row(self):
        packets = macro.build_macro_packets(
            0x02, [macro.Delay(100), macro.KeyEvent(0x04)]
        )
        self.assertEqual(packets[0][3], 2)   # delay row + key row


class TestParsers(unittest.TestCase):
    def test_round_trip_key_event(self):
        packets = macro.build_macro_packets(0x02, [macro.KeyEvent(0x04, hold_ms=100)])
        events = macro.parse_macro_data(packets[0])
        self.assertEqual(events[0]["type"], "key")
        self.assertEqual(events[0]["key"], 0x04)
        self.assertEqual(events[0]["delay_ms"], 100)

    def test_round_trip_mouse_event(self):
        packets = macro.build_macro_packets(0x02, [macro.MouseEvent(0x01, hold_ms=50)])
        events = macro.parse_macro_data(packets[0])
        self.assertEqual(events[0]["type"], "mouse")
        self.assertEqual(events[0]["button"], 0x01)
        self.assertEqual(events[0]["delay_ms"], 50)

    def test_parse_assign(self):
        packets = macro.build_macro_packets(0x03, [macro.KeyEvent(0x04)])
        info = macro.parse_macro_header(packets[-1])
        self.assertEqual(info["button"], 0x03)
        self.assertEqual(info["event_count"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
