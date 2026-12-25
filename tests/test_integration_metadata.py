"""Metadata sanity tests for the nvc_fanlight custom integration (stdlib only)."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "nvc_fanlight"


class IntegrationMetadataTests(unittest.TestCase):
    def test_manifest(self) -> None:
        manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["domain"], "nvc_fanlight")
        self.assertTrue(manifest["config_flow"])
        self.assertIn("bluetooth", manifest["dependencies"])
        self.assertIn("version", manifest)

    def test_required_files_exist(self) -> None:
        for rel in [
            "__init__.py",
            "config_flow.py",
            "const.py",
            "coordinator.py",
            "entity.py",
            "protocol.py",
            "runtime.py",
            "mgmt_adv.py",
            "light.py",
            "fan.py",
            "button.py",
            "select.py",
            "services.yaml",
            "strings.json",
            "translations/en.json",
            "translations/zh-Hans.json",
        ]:
            with self.subTest(file=rel):
                self.assertTrue((COMPONENT_DIR / rel).is_file(), rel)

    def test_strings_and_translations(self) -> None:
        for name in ("strings.json", "translations/en.json", "translations/zh-Hans.json"):
            with self.subTest(file=name):
                data = json.loads((COMPONENT_DIR / name).read_text(encoding="utf-8"))
                self.assertIn("config", data)
                self.assertIn("services", data)
                self.assertIn("press", data["services"])
                self.assertIn("sync", data["services"])
                for field in ("action", "presses", "long", "long_repeat", "value"):
                    self.assertIn(field, data["services"]["press"]["fields"])
                for field in ("counter", "light_on", "fan_on"):
                    self.assertIn(field, data["services"]["sync"]["fields"])

    def test_services_yaml_declares_services(self) -> None:
        text = (COMPONENT_DIR / "services.yaml").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("press:"))
        self.assertIn("\nsync:", text)
        for field in ("action:", "presses:", "long:", "long_repeat:", "value:", "counter:", "light_on:", "fan_on:"):
            self.assertIn(field, text)


if __name__ == "__main__":
    unittest.main()
