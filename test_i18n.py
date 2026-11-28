#!/usr/bin/env python3
"""Tests for the i18n layer."""

import json
import os
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

HERE = os.path.dirname(os.path.abspath(__file__))


def load_dartctl():
    """Import dartctl.py (the whole project) as a module."""
    loader = SourceFileLoader("dartctl", os.path.join(HERE, "dartctl.py"))
    spec = spec_from_loader("dartctl", loader)
    module = module_from_spec(spec)
    sys.modules["dartctl"] = module
    loader.exec_module(module)
    return module


import sys

dartctl = load_dartctl()
darti18n = dartctl
LANGUAGES = dartctl.LANGUAGES
TRANSLATIONS = dartctl.TRANSLATIONS
Translator = dartctl.Translator


class TestCoverage(unittest.TestCase):
    def test_every_language_has_every_key(self):
        base = set(TRANSLATIONS["en"]["plain"])
        for lang in LANGUAGES:
            self.assertIn(lang, TRANSLATIONS)
            keys = set(TRANSLATIONS[lang]["plain"])
            self.assertEqual(keys - base, set(), f"{lang} has extra keys")
            self.assertEqual(base - keys, set(), f"{lang} is missing keys")

    def test_no_empty_strings(self):
        for lang, table in TRANSLATIONS.items():
            for key, value in table["plain"].items():
                self.assertTrue(value.strip(), f"{lang}/{key} is empty")

    def test_every_key_exists_in_every_language(self):
        # A missing key silently falls back to the key name, which showed up as
        # literal "button_left" labels in the GUI.
        for lang in LANGUAGES:
            self.assertEqual(
                set(TRANSLATIONS[lang]["plain"]), set(TRANSLATIONS["en"]["plain"]),
                f"{lang} key set differs from en",
            )

    def test_no_language_falls_back_to_the_key_name(self):
        # A key missing from a table resolves to its own name, which showed up
        # as literal "button_left" labels in the GUI. The English table is
        # allowed to be identical to its keys ("wireless" is the real label);
        # the other languages must actually be translated.
        english = TRANSLATIONS["en"]["plain"]
        for lang in LANGUAGES:
            if lang == "en":
                continue
            table = TRANSLATIONS[lang]["plain"]
            untranslated = [
                key for key, value in table.items()
                if value == key and value != english.get(key)
            ]
            self.assertEqual(untranslated, [],
                             f"{lang} falls back to key names: {untranslated}")

    def test_only_plain_tables(self):
        # The cheerful "pompom" voice was removed before publication.
        for lang, table in TRANSLATIONS.items():
            self.assertEqual(set(table), {"plain"}, f"{lang} has unexpected tables")


class TestLookup(unittest.TestCase):
    def test_english(self):
        t = Translator("en")
        self.assertEqual(t("save_button"), "Write to on-board memory")

    def test_japanese(self):
        t = Translator("ja")
        self.assertEqual(t("save_button"), "マウスに書き込む")
        self.assertIn("スリープ", t("asleep"))

    def test_languages_differ(self):
        self.assertNotEqual(Translator("en")("title"), Translator("ja")("title"))

    def test_formatting(self):
        t = Translator("ja")
        self.assertIn("3", t("profile", n=3))
        self.assertIn("1000", t("polling_set", hz=1000))

    def test_unknown_key_returns_key(self):
        self.assertEqual(Translator("en")("no_such_key"), "no_such_key")

    def test_unknown_language_falls_back_to_english(self):
        t = Translator("fr")
        self.assertEqual(t.language, "en")
        self.assertEqual(t("save_button"), "Write to on-board memory")


class TestChangeNotification(unittest.TestCase):
    def test_listener_fires_on_language_change(self):
        t = Translator("en")
        calls = []
        t.on_change(lambda: calls.append(1))
        t.set_language("ja")
        self.assertEqual(len(calls), 1)

    def test_no_notification_when_unchanged(self):
        t = Translator("en")
        calls = []
        t.on_change(lambda: calls.append(1))
        t.set_language("en")
        self.assertEqual(calls, [])

    def test_invalid_language_is_ignored(self):
        t = Translator("en")
        t.set_language("klingon")
        self.assertEqual(t.language, "en")


class TestPersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.orig = darti18n.SETTINGS_PATH
        darti18n.SETTINGS_PATH = os.path.join(self.tmp, "settings.json")

    def tearDown(self):
        darti18n.SETTINGS_PATH = self.orig

    def test_round_trip(self):
        Translator("ja").save()
        loaded = Translator()
        loaded.load()
        self.assertEqual(loaded.language, "ja")

    def test_load_missing_file_is_silent(self):
        t = Translator()
        t.load()
        self.assertEqual(t.language, "en")

    def test_load_corrupt_file_is_silent(self):
        with open(darti18n.SETTINGS_PATH, "w") as fh:
            fh.write("{not json")
        t = Translator()
        t.load()
        self.assertEqual(t.language, "en")

    def test_load_ignores_unknown_language(self):
        with open(darti18n.SETTINGS_PATH, "w") as fh:
            json.dump({"language": "xx"}, fh)
        t = Translator()
        t.load()
        self.assertEqual(t.language, "en")


if __name__ == "__main__":
    unittest.main(verbosity=2)
