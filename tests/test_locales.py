import json
import unittest
from importlib.resources import files

LANGUAGES = frozenset("en ru uk es pt de fr it pl nl sv tr hi fil id".split())


class LocaleTests(unittest.TestCase):
    def test_ui_and_installed_guide_languages_match(self):
        browser = files("codex_pool_profiles.web")
        source = browser.joinpath("labels.js").read_text(encoding="utf-8")
        translations = json.loads(source.partition("=")[2].strip().rstrip(";"))
        self.assertEqual(set(translations), LANGUAGES)
        keys = set(translations["en"])
        self.assertIn("signed_in", keys)
        self.assertIn("open_panel", keys)
        guides = files("codex_pool_profiles.guides")
        for language in LANGUAGES:
            with self.subTest(language=language):
                self.assertEqual(set(translations[language]), keys)
                self.assertTrue(
                    all(value.strip() for value in translations[language].values())
                )
                guide = guides.joinpath(f"{language}.txt").read_text(encoding="utf-8")
                self.assertIn("codex-pool serve --open", guide)
                self.assertIn("X-Codex-Pool-Profile", guide)
