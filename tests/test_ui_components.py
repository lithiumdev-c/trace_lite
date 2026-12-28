"""UI contract tests: every `ui.*` call in app.py must exist in components.py.

These tests cover the production failure mode where a newly deployed app.py
referenced UI primitives that were absent from the imported components module.
"""

from __future__ import annotations

import ast
import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import components as ui  # noqa: E402


class TestUIComponentContract(unittest.TestCase):
    def test_all_ui_attributes_used_in_app_exist(self):
        tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
        used = {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "ui"
        }
        self.assertTrue(used, "app.py should use the ui components module")
        missing = sorted(name for name in used if not hasattr(ui, name))
        self.assertEqual(missing, [], msg=f"components.py is missing: {missing}")

    def test_app_required_ui_api_and_reload_guard(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("importlib.reload(ui)", source)
        app = importlib.import_module("app")
        for name in app._REQUIRED_UI_API:
            self.assertTrue(hasattr(ui, name), msg=f"missing required UI API: {name}")

    def test_sidebar_brand_has_optional_seasonal_signature(self):
        seasonal_html = ui.sidebar_brand(seasonal=True)
        plain_html = ui.sidebar_brand(seasonal=False)
        for html in (seasonal_html, plain_html):
            self.assertIn("side-brand", html)
            self.assertIn("TRACE", html)
            self.assertIn("lite", html)
        self.assertIn("winter-mark", seasonal_html)
        self.assertIn("Merry Christmas", seasonal_html)
        self.assertNotIn("winter-mark", plain_html)
        self.assertNotIn("Merry Christmas", plain_html)
        self.assertEqual(ui.sidebar_brand(True), seasonal_html)

    def test_snow_overlay_markup_is_noticeable_and_has_no_banner(self):
        self.assertFalse(hasattr(ui, "winter_banner_html"))
        snow = ui.snow_overlay_html()
        self.assertIn('class="ny-snow ny-snow-back"', snow)
        self.assertIn('class="ny-snow ny-snow-front"', snow)
        self.assertEqual(snow.count('class="ny-snow '), 2)
        self.assertEqual(snow.count("<span style="), 80)
        self.assertEqual(snow.count("ny-flake-svg"), snow.count("<span style="))
        for prop in ("--x:", "--delay:", "--dur:", "--size:", "--op:", "--drift:", "--sway:", "--rot:"):
            self.assertIn(prop, snow)
        # No festive emoji or large holiday copy in the snowfall layer.
        for forbidden in ("🎄", "🎅", "Merry Christmas", "Happy New Year", "ny-banner"):
            self.assertNotIn(forbidden, snow)

    def test_inject_css_loads_winter_layer_only_when_enabled(self):
        captured: list[str] = []

        def fake_markdown(body, unsafe_allow_html=False):
            captured.append(body)

        with patch.object(ui.st, "markdown", side_effect=fake_markdown):
            ui.inject_css(seasonal=True)
            ui.inject_css(seasonal=False)

        seasonal_css, base_css = captured
        self.assertIn("--bg:", base_css)
        self.assertIn(".ny-snow", seasonal_css)
        self.assertNotIn(".ny-snow", base_css)
        self.assertIn("--accent:", base_css)
        self.assertGreater(len(seasonal_css), len(base_css))

    def test_winter_stylesheet_constraints(self):
        css_path = ROOT / "assets" / "winter.css"
        self.assertTrue(css_path.is_file())
        css = css_path.read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn(".ny-snow", css)
        self.assertIn("pointer-events: none", css)
        self.assertIn("z-index: -1", css)
        self.assertIn("@keyframes ny-fall", css)
        self.assertIn("@keyframes ny-sway", css)
        self.assertIn(".winter-mark", css)
        self.assertNotIn("linear-gradient(135deg, #F6E3B5", css)  # old gold CTA removed
        self.assertFalse((ROOT / "assets" / "holiday.css").exists())


if __name__ == "__main__":
    unittest.main()
