"""Unit tests for nvc_fanlight.protocol (stdlib only)."""
from __future__ import annotations

import re
from pathlib import Path
import unittest

import _support

protocol = _support.load_protocol()
ACTIONS = protocol.ACTIONS


class ProtocolChecksumTests(unittest.TestCase):
    def test_known_frames(self) -> None:
        cases = {
            (0x00, 0x17, 0x01): "8c1400170101000040",
            (0x00, 0x15, 0x00): "8c140015010000003d",
            (0x00, 0xB2, 0x00): "8c1400b201000000e4",
            (0x00, 0xB4, 0x01): "8c1400b401010000dd",
            (0x00, 0xFF, 0x00): "8c1400ff0100000017",
            (0x00, 0x01, 0x01): "8c1400010101000032",
            (0x00, 0x03, 0x00): "8c1400030100000033",
            (0x02, 0xB1, 0x00): "8c1402b101000000e3",
            (0x0A, 0xB2, 0x00): "8c140ab201000000da",
            (0x0C, 0xDF, 0x02): "8c140cdf0102000001",
            (0x21, 0xE3, 0x05): "8c1421e301050000ef",
            (0x22, 0xFB, 0x08): "8c1422fb0108000001",
        }
        for (b2, b3, b5), expected in cases.items():
            with self.subTest(b2=b2, b3=b3, b5=b5):
                fr = protocol.encode_frame(b2, b3, b5)
                self.assertEqual(fr["hex"], expected)
                self.assertEqual(fr["b8"], protocol.checksum_b8(b2, b3, b5))
                self.assertEqual(
                    fr["b8"], protocol.unified_checksum_bytes(bytes.fromhex(expected)[:8])
                )

    def test_nib_and_bit1(self) -> None:
        self.assertEqual(protocol.nib(0x00), 0)
        self.assertEqual(protocol.nib(0x0F), 0xF1)
        self.assertEqual(protocol.nib(0x8C), 0x80 - 0x0C)
        self.assertEqual(protocol.bit1(0x00), 0)
        self.assertEqual(protocol.bit1(0x02), 1)
        self.assertEqual(protocol.bit1(0x03), 1)

    def test_checksum_bad_is_invalid(self) -> None:
        bad = "8c140017010100006b"  # 故意破坏 b8
        dec = protocol.decode_payload(bad)
        self.assertFalse(dec["checksum_ok"])
        self.assertFalse(dec["valid"])
        self.assertFalse(protocol.is_valid_payload(bad))

    def test_structure_invalid(self) -> None:
        raw = bytearray.fromhex("8c1400170101000040")
        raw[0] = 0x00
        dec = protocol.decode_payload(bytes(raw))
        self.assertFalse(dec["header_ok"])
        self.assertFalse(dec["valid"])
        raw = bytearray.fromhex("8c1400170101000040")
        raw[4] = 0x02
        dec = protocol.decode_payload(bytes(raw))
        self.assertFalse(dec["structure_ok"])
        self.assertFalse(dec["valid"])

    def test_wrong_length_raises(self) -> None:
        with self.assertRaises(ValueError):
            protocol.decode_payload("8c1400")
        with self.assertRaises(ValueError):
            protocol.unified_checksum_bytes(b"\x00" * 7)

    def test_decode_known_frame(self) -> None:
        dec = protocol.decode_payload("8c1400170101000040")
        self.assertTrue(dec["valid"])
        self.assertEqual((dec["b2"], dec["b3"], dec["b5"], dec["b8"]), (0x00, 0x17, 0x01, 0x40))
        self.assertEqual(dec["param"]["light"], "on")
        self.assertEqual(dec["b2_name"], "light_toggle(灯开关)")

    def test_all_97_samples_roundtrip(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        samples_dir = repo_root / "samples"
        if not samples_dir.is_dir():
            self.skipTest("sample logs not present")
        gatt8 = (samples_dir / "gatt8.log").read_text(encoding="utf-8", errors="replace")
        hexes = []
        seen = set()
        for m in re.finditer(r"svcData=1400:([0-9a-fA-F]{18})", gatt8):
            h = m.group(1).lower()
            if h not in seen:
                seen.add(h)
                hexes.append(h)
        gatt8_set = set(hexes)
        old = []
        for name in ("gatt4.log", "gatt5.log", "gatt7.log"):
            text = (samples_dir / name).read_text(encoding="utf-8", errors="replace")
            for m in re.finditer(r"1400:([0-9a-fA-F]{18})", text):
                h = m.group(1).lower()
                if h not in seen:
                    seen.add(h)
                    old.append(h)
        all_hexes = hexes + old
        self.assertEqual(len(gatt8_set), 75)
        self.assertEqual(len(old), 22)
        self.assertEqual(len(all_hexes), 97)
        for h in all_hexes:
            with self.subTest(hex=h):
                dec = protocol.decode_payload(h)
                self.assertTrue(dec["valid"])
                raw = bytes.fromhex(h)
                fr = protocol.encode_frame(dec["b2"], dec["b3"], dec["b5"])
                self.assertEqual(fr["hex"], h)
                self.assertEqual(fr["payload"], raw)

    def test_extract_service_data(self) -> None:
        raw = bytes.fromhex("8c1400170101000040")
        self.assertEqual(
            protocol.extract_payload_from_service_data(
                {"00001400-0000-1000-8000-00805f9b34fb": raw}
            ),
            raw,
        )
        self.assertEqual(protocol.extract_payload_from_service_data({"1400": raw}), raw)
        self.assertEqual(protocol.extract_payload_from_service_data({"weird": raw}), raw)
        self.assertIsNone(protocol.extract_payload_from_service_data({}))
        self.assertIsNone(protocol.extract_payload_from_service_data(None))
        self.assertIsNone(protocol.extract_payload_from_service_data({"1400": b"\x00" * 9}))


class ProtocolActionTests(unittest.TestCase):
    def test_actions_catalog(self) -> None:
        self.assertEqual(len(ACTIONS), 13)
        self.assertIn("wifi_pair", ACTIONS)
        self.assertIn("timer", ACTIONS)

    def test_light_toggle_step_two_and_wrap(self) -> None:
        plan = protocol.encode_action("light_toggle", 0xFF, state="off")
        self.assertEqual(plan["hex_frames"], ["8c1400ff0100000017"])
        self.assertEqual(plan["next_counter"], 0x01)
        self.assertEqual(plan["last_frame_counter"], 0xFF)
        on = protocol.encode_action("light_toggle", 0x01, state="on")
        self.assertEqual(on["hex_frames"], ["8c1400010101000032"])
        self.assertEqual(on["next_counter"], 0x03)
        off = protocol.encode_action("light_toggle", 0x03, value="off")
        self.assertEqual(off["hex_frames"], ["8c1400030100000033"])
        pressed = protocol.encode_action("light_toggle", 0xFF, value="on", presses=2)
        self.assertEqual([f["b3"] for f in pressed["frames"]], [0xFF, 0x01])
        self.assertEqual(pressed["next_counter"], 0x03)

    def test_brightness_plus_short_matches_samples(self) -> None:
        plan = protocol.encode_action("brightness_plus", 0xB1, presses=3)
        self.assertEqual(
            plan["hex_frames"],
            [
                "8c1402b101000000e3",
                "8c140ab201000000da",
                "8c1402b301000000e1",
                "8c140ab401000000d8",
                "8c1402b501000000df",
                "8c140ab601000000d6",
            ],
        )
        self.assertEqual(plan["next_counter"], 0xB7)
        self.assertEqual(plan["last_frame_counter"], 0xB6)

    def test_brightness_minus_pairs(self) -> None:
        plan = protocol.encode_action("brightness_minus", 0x08)
        self.assertEqual(plan["hex_frames"], ["8c140308010000002b", "8c140a090100000033"])
        multi = protocol.encode_action("brightness_minus", 0xB7, presses=3)
        self.assertEqual(len(multi["frames"]), 6)
        self.assertEqual(multi["hex_frames"][-1], "8c140abc01000000e0")

    def test_color_temp_pairs_and_samples(self) -> None:
        plus = protocol.encode_action("color_temp_plus", 0xD7)
        self.assertEqual(plus["hex_frames"], ["8c1404d70100000003", "8c140ad80100000004"])
        minus = protocol.encode_action("color_temp_minus", 0xD9)
        self.assertEqual(minus["hex_frames"], ["8c1405d901000000f6", "8c140ada0100000002"])
        minus3 = protocol.encode_action("color_temp_minus", 0xD9, presses=3)
        self.assertEqual(
            minus3["hex_frames"],
            [
                "8c1405d901000000f6",
                "8c140ada0100000002",
                "8c1405db01000000f8",
                "8c140adc0100000000",
                "8c1405dd01000000fa",
                "8c140ade01000000fe",
            ],
        )

    def test_long_press_observed(self) -> None:
        bp = protocol.encode_action("brightness_plus", 0x0A, long=True, long_repeat=1)
        self.assertEqual(
            bp["hex_frames"],
            ["8c14020a010000002a", "8c14020b010100002a", "8c140a0c0100000030"],
        )
        self.assertEqual(bp["next_counter"], 0x0D)
        bp2 = protocol.encode_action("brightness_plus", 0x0A, long=True, long_repeat=2)
        self.assertEqual([f["b5"] for f in bp2["frames"]], [0x00, 0x01, 0x01, 0x00])
        ct = protocol.encode_action("color_temp_plus", 0x0F, long=True, long_repeat=1)
        self.assertEqual(
            ct["hex_frames"],
            ["8c14040f010000002b", "8c140410010100003d", "8c140a11010000003b"],
        )
        fs = protocol.encode_action("fan_speed_plus", 0x12, long=True, long_repeat=2)
        self.assertEqual(
            fs["hex_frames"], ["8c142112010700005e", "8c142113010700005d"]
        )
        self.assertEqual(fs["inter_frame_delay"], 2.7)
        self.assertFalse(protocol.encode_action("fan_speed_plus", 0x12)["long"])

    def test_unobserved_long_rejected(self) -> None:
        for action, kw in [
            ("light_toggle", {"value": "on"}),
            ("brightness_minus", {}),
            ("color_temp_minus", {}),
            ("mode", {"value": "cold"}),
            ("fan_toggle", {"value": "on"}),
            ("fan_speed_minus", {}),
            ("natural_wind", {}),
            ("reverse", {}),
            ("timer", {"value": "1h"}),
            ("wifi_pair", {}),
        ]:
            with self.subTest(action=action):
                with self.assertRaises(protocol.NotObservedError):
                    protocol.encode_action(action, 0x20, long=True, **kw)

    def test_mode_mapping(self) -> None:
        cases = [
            ("cold", 0x02, 0xDF, "8c140cdf0102000001"),
            ("mid", 0x00, 0xE0, "8c140ce00100000006"),
            ("warm", 0x01, 0xE1, "8c140ce10101000006"),
            ("0x02", 0x02, 0xDF, "8c140cdf0102000001"),
            (0x00, 0x00, 0xE0, "8c140ce00100000006"),
            ("冷白", 0x02, 0xDF, "8c140cdf0102000001"),
        ]
        for value, expected_b5, counter, expected_hex in cases:
            with self.subTest(value=value):
                plan = protocol.encode_action("mode", counter, value=value)
                self.assertEqual(plan["frames"][0]["b5"], expected_b5)
                self.assertEqual(plan["hex_frames"][0], expected_hex)
        self.assertEqual(
            protocol.encode_action("mode", 0xE0, value="warm")["hex_frames"][0],
            "8c140ce00101000005",
        )
        with self.assertRaises(ValueError):
            protocol.encode_action("mode", 0x20, value="0x03")

    def test_fan_actions(self) -> None:
        on = protocol.encode_action("fan_toggle", 0xE2, value="on")
        self.assertEqual(on["hex_frames"][0], "8c1421e201000000f3")
        off = protocol.encode_action("fan_toggle", 0xE3, value="off")
        self.assertEqual(off["hex_frames"][0], "8c1421e301050000ef")
        b5 = protocol.encode_action("fan_toggle", 0xE3, b5="0x05")
        self.assertEqual(b5["hex_frames"][0], "8c1421e301050000ef")
        multi = protocol.encode_action("fan_toggle", 0xE2, value="on", presses=2)
        self.assertEqual(len(multi["frames"]), 2)
        with self.assertRaises(ValueError):
            protocol.encode_action("fan_toggle", 0x20, value="0x07")
        sp = protocol.encode_action("fan_speed_plus", 0xBE, presses=5)
        self.assertEqual(
            sp["hex_frames"],
            [
                "8c1421be01070000ba",
                "8c1421bf01070000b9",
                "8c1421c00107000010",
                "8c1421c1010700000f",
                "8c1421c2010700000e",
            ],
        )
        sm = protocol.encode_action("fan_speed_minus", 0xF0, presses=3)
        self.assertEqual(
            sm["hex_frames"],
            ["8c1421f001060000ff", "8c1421f10106000000", "8c1421f201060000fd"],
        )
        nw = protocol.encode_action("natural_wind", 0xF4)
        self.assertEqual(nw["hex_frames"][0], "8c1421f40104000001")
        rev = protocol.encode_action("reverse", 0xF6)
        self.assertEqual(rev["hex_frames"][0], "8c1421f60184000083")

    def test_timer_mapping(self) -> None:
        plans = {
            "1h": 0x02,
            "2h": 0x03,
            "4h": 0x04,
            "8h": 0x08,
            "cancel": 0x00,
            "off": 0x00,
            "关闭": 0x00,
        }
        for value, expected_b5 in plans.items():
            with self.subTest(value=value):
                plan = protocol.encode_action("timer", 0x20, value=value)
                self.assertEqual(plan["frames"][0]["b5"], expected_b5)
        with self.assertRaises(ValueError):
            protocol.encode_action("timer", 0x20, value="0x05")

    def test_timer_exact_frames(self) -> None:
        self.assertEqual(
            protocol.encode_action("timer", 0xF8, value="1h")["hex_frames"],
            ["8c1422f801020000fa"],
        )
        self.assertEqual(
            protocol.encode_action("timer", 0xF9, value="2h")["hex_frames"],
            ["8c1422f901030000fa"],
        )
        self.assertEqual(
            protocol.encode_action("timer", 0xFA, value="4h")["hex_frames"],
            ["8c1422fa01040000f6"],
        )
        self.assertEqual(
            protocol.encode_action("timer", 0xFB, value="8h")["hex_frames"],
            ["8c1422fb0108000001"],
        )
        self.assertEqual(
            protocol.encode_action("timer", 0xFC, value="cancel")["hex_frames"],
            ["8c1422fc01000000f8"],
        )

    def test_wifi_pair_no_frames(self) -> None:
        plan = protocol.encode_action("wifi_pair", 0x20)
        self.assertEqual(plan["hex_frames"], [])
        self.assertEqual(plan["next_counter"], 0x20)
        self.assertIsNone(plan["last_frame_counter"])

    def test_arbitrary_counter_wrap(self) -> None:
        for action, kw in [
            ("light_toggle", {"value": "on"}),
            ("brightness_plus", {"presses": 2}),
            ("brightness_minus", {}),
            ("color_temp_plus", {"presses": 2}),
            ("color_temp_minus", {}),
            ("mode", {"value": "cold"}),
            ("fan_toggle", {"value": "on"}),
            ("fan_speed_plus", {"presses": 2}),
            ("fan_speed_minus", {}),
            ("natural_wind", {}),
            ("reverse", {}),
            ("timer", {"value": "8h"}),
        ]:
            for c in (0x00, 0x01, 0x7F, 0xFE, 0xFF):
                with self.subTest(action=action, counter=c):
                    plan = protocol.encode_action(action, c, **kw)
                    self.assertTrue(plan["hex_frames"])
                    for h in plan["hex_frames"]:
                        self.assertTrue(protocol.is_valid_payload(h))
        # 成对帧跨回绕
        plan = protocol.encode_action("brightness_plus", 0xFF)
        self.assertEqual([f["b3"] for f in plan["frames"]], [0xFF, 0x00])
        self.assertEqual(plan["next_counter"], 0x01)
        # 灯开关跨回绕
        plan = protocol.encode_action("light_toggle", 0xFE, value="off")
        self.assertEqual(plan["frames"][0]["b3"], 0xFE)
        self.assertEqual(plan["next_counter"], 0x00)

    def test_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            protocol.encode_action("nope", 0x20)
        with self.assertRaises(ValueError):
            protocol.encode_action("light_toggle", 0x20, value="maybe")
        with self.assertRaises(ValueError):
            protocol.encode_action("brightness_plus", 0x20, presses=0)
        with self.assertRaises(ValueError):
            protocol.encode_action("brightness_plus", 0x20, long=True, long_repeat=0)


if __name__ == "__main__":
    unittest.main()
