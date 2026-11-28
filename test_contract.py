#!/usr/bin/env python3
"""Contract tests between dartgui / dartctl and the dartcore protocol layer.

A rename in dartcore (``target`` -> ``zone``) once slipped through because the
GUI calls were never executed in a test. These tests inspect the call sites
statically, so a mismatched keyword is caught without a display or a device.
"""
import ast
import inspect
import sys
import unittest
from pathlib import Path

import os
import sys

import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def load_dartctl():
    """Import dartctl.py (the generated single file) as a module."""
    path = os.path.join(HERE, "dartctl.py")
    loader = SourceFileLoader("dartctl", path)
    spec = spec_from_loader("dartctl", loader)
    module = module_from_spec(spec)
    sys.modules["dartctl"] = module
    loader.exec_module(module)
    return module

dartcore = load_dartctl()

# The GUI and the CLI live in the same file now, so the "call sites" are
# checked against the one source.
HERE = Path(os.path.dirname(os.path.abspath(__file__)))
GUI = HERE / "dartctl.py"
CLI = HERE / "dartctl.py"


def getattr_chain(node):
    """Return 'a.b.c' for an Attribute node, or None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


class DartMethodCalls(ast.NodeVisitor):
    """Collect every call of the form <something>.method(...) with keywords."""

    def __init__(self, module_methods):
        self.module_methods = module_methods
        self.bad = []
        self.checked = 0

    def visit_Call(self, node):
        name = getattr_chain(node.func)
        if name is not None and "." in name:
            method = name.rsplit(".", 1)[1]
            if method in self.module_methods:
                sig = self.module_methods[method]
                params = sig.parameters
                accepts_kwargs = any(
                    p.kind is inspect.Parameter.VAR_KEYWORD
                    for p in params.values()
                )
                self.checked += 1
                if not accepts_kwargs:
                    for kw in node.keywords:
                        if kw.arg is None:
                            continue      # **mapping, cannot check
                        if kw.arg not in params:
                            self.bad.append(
                                (node.lineno, name, kw.arg,
                                 sorted(params))
                            )
        self.generic_visit(node)


def dart_methods():
    return {
        name: inspect.signature(fn)
        for name, fn in vars(dartcore.Dart).items()
        if callable(fn) and not name.startswith("_")
    }


class TestGuiMatchesDartCore(unittest.TestCase):
    def test_no_unknown_keywords(self):
        tree = ast.parse(GUI.read_text())
        visitor = DartMethodCalls(dart_methods())
        visitor.visit(tree)
        self.assertGreater(visitor.checked, 0, "no dart calls found in the GUI")
        if visitor.bad:
            detail = "\n".join(
                f"  line {ln}: {call}(...{kw}=...) not in {sorted(params)}"
                for ln, call, kw, params in visitor.bad
            )
            self.fail(f"dartgui passes keywords Dart does not accept:\n{detail}")


class TestCliMatchesDartCore(unittest.TestCase):
    def test_no_unknown_keywords(self):
        tree = ast.parse(CLI.read_text())
        visitor = DartMethodCalls(dart_methods())
        visitor.visit(tree)
        self.assertGreater(visitor.checked, 0, "no dart calls found in the CLI")
        if visitor.bad:
            detail = "\n".join(
                f"  line {ln}: {call}(...{kw}=...) not in {sorted(params)}"
                for ln, call, kw, params in visitor.bad
            )
            self.fail(f"dartctl passes keywords Dart does not accept:\n{detail}")


class TestZoneConstants(unittest.TestCase):
    def test_zone_values_match_the_protocol(self):
        # Verified on hardware: 0x00 logo, 0x10 scroll wheel, 0x20 both.
        self.assertEqual(dartcore.LED_LOGO, 0x00)
        self.assertEqual(dartcore.LED_SCROLL, 0x10)
        self.assertEqual(dartcore.LED_BOTH, 0x20)

    def test_zones_mapping_uses_the_constants(self):
        self.assertEqual(dartcore.ZONES["logo"], dartcore.LED_LOGO)
        self.assertEqual(dartcore.ZONES["wheel"], dartcore.LED_SCROLL)
        self.assertEqual(dartcore.ZONES["both"], dartcore.LED_BOTH)


class TestSetLedPacket(unittest.TestCase):
    """End-to-end check that set_led accepts the GUI's keyword names."""

    def test_gui_keywords_are_accepted(self):
        sent = []
        dev = dartcore.Dart.__new__(dartcore.Dart)
        dev._write = lambda payload: sent.append(bytes(payload)[:12])
        dev.set_led(zone=dartcore.LED_LOGO, effect=dartcore.EFFECTS["breathing"],
                    rgb=(0, 0, 255), brightness=30, speed=70)
        self.assertEqual(sent[0].hex(" "), "d2 00 20 08 00 00 ff 00 00 ff 1e 46")

    def test_both_zone_is_split_into_two_writes(self):
        # The firmware ignores the 0x20 "both" selector, so set_led expands it.
        sent = []
        dev = dartcore.Dart.__new__(dartcore.Dart)
        dev._write = lambda payload: sent.append(bytes(payload)[:12])
        dev.set_led(zone=dartcore.LED_BOTH, effect=dartcore.EFFECTS["static"],
                    rgb=(255, 0, 0), brightness=100, speed=0)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0].hex(" "), "d2 00 00 08 ff 00 00 ff 00 00 64 00")
        self.assertEqual(sent[1].hex(" "), "d2 10 00 08 ff 00 00 ff 00 00 64 00")

    def test_both_never_emits_the_unsupported_selector(self):
        sent = []
        dev = dartcore.Dart.__new__(dartcore.Dart)
        dev._write = lambda payload: sent.append(bytes(payload)[:12])
        dev.set_led(zone=dartcore.LED_BOTH, rgb=(1, 2, 3))
        for packet in sent:
            self.assertNotEqual(packet[1], 0x20,
                                "0x20 is ignored by the firmware")

    def test_invalid_zone_rejected(self):
        dev = dartcore.Dart.__new__(dartcore.Dart)
        dev._write = lambda payload: None
        with self.assertRaises(dartcore.DartError):
            dev.set_led_zone(0x20, rgb=(1, 2, 3))


if __name__ == "__main__":
    unittest.main(verbosity=2)
