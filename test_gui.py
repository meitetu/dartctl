#!/usr/bin/env python3
"""Tests for the GUI half of the single file.

GTK widgets need a display, so the widgets are replaced with stand-ins that
mimic the two methods the selectors use. The point of these tests is the wiring
that broke in practice: a DropDown emits notify::selected while it is being
realised, and a wrongly-shaped lambda swallows the signal payload.
"""

import os
import re
import sys
import types
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

HERE = os.path.dirname(os.path.abspath(__file__))
SINGLE = os.path.join(HERE, "dartctl.py")
sys.path.insert(0, HERE)



class _Any:
    """Absorbs any GTK attribute access or call."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Any()

    def __call__(self, *a, **k):
        return _Any()


class _GtkModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Any()


def load_single(with_gtk=True):
    """Import dartctl.py, optionally with a stub GTK in place."""
    if with_gtk and "gi" not in sys.modules:
        gi = types.ModuleType("gi")
        gi.require_version = lambda *a, **k: None
        repo = types.ModuleType("gi.repository")
        gtk = _GtkModule("gtk")
        gtk.ApplicationWindow = object
        gtk.Application = object
        repo.Gtk = gtk
        repo.GLib = _Any()
        repo.Gdk = _Any()
        gi.repository = repo
        sys.modules["gi"] = gi
        sys.modules["gi.repository"] = repo

    loader = SourceFileLoader("dartctl_gui", SINGLE)
    spec = spec_from_loader("dartctl_gui", loader)
    module = module_from_spec(spec)
    sys.modules["dartctl_gui"] = module
    loader.exec_module(module)
    return module


class FakeDropdown:
    """The subset of Gtk.DropDown the handlers touch."""

    def __init__(self, selected=0):
        self._selected = selected

    def get_selected(self):
        return self._selected

    def set_selected(self, value):
        self._selected = value


class TestSelectorWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_single()
        cls.LANGUAGES = cls.module.LANGUAGES
        cls.Translator = cls.module.Translator
        # The GUI classes live inside _define_gui() so the CLI never imports
        # GTK; run it once against the stub GTK.
        cls.module._define_gui()

    def make_window(self, language="en"):
        """Build just enough of DartWindow to test the language selector."""
        window = object.__new__(self.module.DartWindow)
        window.tr = self.Translator(language)
        window._syncing = False
        window.lang_dropdown = FakeDropdown(self.LANGUAGES.index(language))
        window._last_state = None
        window._build_ui = lambda: None
        return window

    def test_language_change_updates_translator(self):
        window = self.make_window("en")
        window.lang_dropdown.set_selected(self.LANGUAGES.index("ja"))
        window._on_language(window.lang_dropdown)
        self.assertEqual(window.tr.language, "ja")

    def test_signals_ignored_while_syncing(self):
        # The regression that made the UI language reset on startup:
        # DropDown emits notify::selected during realisation.
        window = self.make_window("ja")
        window._syncing = True
        window.lang_dropdown.set_selected(self.LANGUAGES.index("en"))
        window._on_language(window.lang_dropdown)
        self.assertEqual(window.tr.language, "ja")

    def test_unchanged_selection_does_not_notify(self):
        window = self.make_window("ja")
        calls = []
        window.tr.on_change(lambda: calls.append(1))
        window._on_language(window.lang_dropdown)
        self.assertEqual(calls, [])

    def test_rebuild_resyncs_dropdown(self):
        window = self.make_window("en")
        window.tr.set_language("ja")
        window._rebuild()
        self.assertEqual(window.lang_dropdown.get_selected(),
                         self.LANGUAGES.index("ja"))


class TestSignalHandlerShapes(unittest.TestCase):
    def test_notify_handlers_take_varargs(self):
        source = open(SINGLE).read()
        checked = 0
        for match in re.finditer(
            r'connect\(\s*"notify::[^"]+"\s*,\s*(lambda[^\n]*)', source
        ):
            checked += 1
            self.assertRegex(
                match.group(1), r"lambda\s+\*",
                f"notify lambda must take *args: {match.group(1).strip()}",
            )
        self.assertGreaterEqual(checked, 1, "no notify lambdas found")

    def test_colour_button_reads_widget_not_payload(self):
        source = open(SINGLE).read()
        start = source.index("def _on_colour_button")
        body = source[start:start + 700]
        self.assertIn("get_rgba()", body)
        self.assertNotIn("button.get_rgba()", body.replace("widget.get_rgba()", ""))


class TestButtonFunctionParsing(unittest.TestCase):
    """The Buttons page maps a localized prefix back to a protocol type."""

    @classmethod
    def setUpClass(cls):
        cls.module = load_single()
        cls.Translator = cls.module.Translator

    @staticmethod
    def parse(tr, label):
        kind_name, _, function = label.partition(": ")
        for key, internal in ((tr("mouse"), "mouse"),
                              (tr("media"), "media"),
                              (tr("dpi"), "dpi")):
            if kind_name == key:
                kind_name = internal
                break
        return kind_name, function

    def test_english_labels(self):
        tr = self.Translator("en")
        self.assertEqual(self.parse(tr, "mouse: forward"), ("mouse", "forward"))
        self.assertEqual(self.parse(tr, "media: next"), ("media", "next"))
        self.assertEqual(self.parse(tr, "dpi: toggle"), ("dpi", "toggle"))

    def test_japanese_labels(self):
        tr = self.Translator("ja")
        self.assertEqual(self.parse(tr, "マウス: forward"), ("mouse", "forward"))
        self.assertEqual(self.parse(tr, "メディア: next"), ("media", "next"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
