"""Unit tests for nvc_fanlight.runtime (pure logic, stdlib only)."""
from __future__ import annotations

import unittest

import _support

protocol = _support.load_protocol()
runtime = _support.load_runtime()
DEFAULT_ECHO_TTL = runtime.DEFAULT_ECHO_TTL
MODE_BY_NAME = runtime.MODE_BY_NAME
TIMER_BY_NAME = runtime.TIMER_BY_NAME
DeviceState = runtime.DeviceState
FanlightRuntime = runtime.FanlightRuntime
plan_start_counter = runtime.plan_start_counter


class CounterPlanningTests(unittest.TestCase):
    def test_start_counter_rules(self) -> None:
        self.assertEqual(plan_start_counter(0x17, "light_toggle"), 0x19)
        self.assertEqual(plan_start_counter(0xFF, "light_toggle"), 0x01)
        self.assertEqual(plan_start_counter(0x17, "brightness_plus"), 0x18)
        self.assertEqual(plan_start_counter(0xFF, "fan_speed_plus"), 0x00)
        self.assertEqual(plan_start_counter(None, "light_toggle"), 0x02)
        self.assertEqual(plan_start_counter(None, "timer"), 0x01)

    def test_plan_and_commit_light_toggle(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x17, light_on=True))
        plan = rt.plan_action("light_toggle", value="off")
        self.assertEqual(plan["frames"][0]["b3"], 0x19)
        self.assertEqual(protocol.decode_payload(plan["hex_frames"][0])["b5"], 0x00)
        rt.commit_sent(plan)
        self.assertEqual(rt.state.last_counter, 0x19)
        self.assertFalse(rt.state.light_on)
        # 下一次灯开关从 0x1b 开始（+2）
        plan2 = rt.plan_action("light_toggle", value="on")
        self.assertEqual(plan2["frames"][0]["b3"], 0x1B)
        rt.commit_sent(plan2)
        self.assertEqual(rt.state.last_counter, 0x1B)
        self.assertTrue(rt.state.light_on)

    def test_plan_and_commit_light_toggle_wrap(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0xFF))
        plan = rt.plan_action("light_toggle", value="on")
        self.assertEqual(plan["hex_frames"], ["8c1400010101000032"])
        rt.commit_sent(plan)
        self.assertEqual(rt.state.last_counter, 0x01)
        plan2 = rt.plan_action("light_toggle", value="off")
        self.assertEqual(plan2["frames"][0]["b3"], 0x03)
        rt.commit_sent(plan2)
        self.assertEqual(rt.state.last_counter, 0x03)

    def test_plan_pair_and_commit(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0xB0))
        plan = rt.plan_action("brightness_plus", presses=1)
        self.assertEqual([f["b3"] for f in plan["frames"]], [0xB1, 0xB2])
        rt.commit_sent(plan)
        self.assertEqual(rt.state.last_counter, 0xB2)
        plan2 = rt.plan_action("brightness_plus", presses=1)
        self.assertEqual([f["b3"] for f in plan2["frames"]], [0xB3, 0xB4])

    def test_optimistic_state_for_all_state_actions(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x20))
        rt.commit_sent(rt.plan_action("light_toggle", value="on"))
        self.assertTrue(rt.state.light_on)
        rt.commit_sent(rt.plan_action("fan_toggle", value="on"))
        self.assertTrue(rt.state.fan_on)
        rt.commit_sent(rt.plan_action("fan_toggle", value="off"))
        self.assertFalse(rt.state.fan_on)
        rt.commit_sent(rt.plan_action("mode", value="warm"))
        self.assertEqual(rt.state.mode, "warm")
        rt.commit_sent(rt.plan_action("timer", value="8h"))
        self.assertEqual(rt.state.timer, "8h")
        rt.commit_sent(rt.plan_action("timer", value="cancel"))
        self.assertEqual(rt.state.timer, "off")
        # 状态无关动作只推进 counter
        before = rt.state.fan_on
        rt.commit_sent(rt.plan_action("fan_speed_plus"))
        self.assertEqual(rt.state.fan_on, before)

    def test_multiple_light_toggle_presses(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x10))
        plan = rt.plan_action("light_toggle", value="on", presses=2)
        self.assertEqual([f["b3"] for f in plan["frames"]], [0x12, 0x14])
        rt.commit_sent(plan)
        self.assertEqual(rt.state.last_counter, 0x14)
        next_plan = rt.plan_action("light_toggle", value="off")
        self.assertEqual(next_plan["frames"][0]["b3"], 0x16)

    def test_wifi_pair_no_commit_change(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x33))
        plan = rt.plan_action("wifi_pair")
        self.assertEqual(plan["frames"], [])
        rt.commit_sent(plan)
        self.assertEqual(rt.state.last_counter, 0x33)
        with self.assertRaises(protocol.NotObservedError):
            rt.plan_action("wifi_pair", long=True)


class EchoFilterTests(unittest.TestCase):
    def test_register_and_expire(self) -> None:
        rt = FanlightRuntime(echo_ttl=10.0)
        plan = {"hex_frames": ["aa", "BB"]}
        rt.register_sent(plan, now=100.0)
        self.assertTrue(rt.is_echo("aa", now=100.0))
        self.assertTrue(rt.is_echo("bb", now=105.0))
        self.assertEqual(rt.pending_echo_hexes(now=105.0), ["aa", "bb"])
        self.assertFalse(rt.is_echo("aa", now=110.5))
        self.assertEqual(rt.pending_echo_hexes(now=110.5), [])

    def test_unregister(self) -> None:
        rt = FanlightRuntime(echo_ttl=10.0)
        plan = {"hex_frames": ["aa"]}
        rt.register_sent(plan, now=1.0)
        rt.unregister_sent(plan)
        self.assertFalse(rt.is_echo("aa", now=2.0))

    def test_default_ttl(self) -> None:
        self.assertGreater(DEFAULT_ECHO_TTL, 0)
        rt = FanlightRuntime()
        self.assertEqual(rt.echo_ttl, DEFAULT_ECHO_TTL)

    def test_own_sent_frame_echo_ignored(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x20, light_on=False), echo_ttl=15.0)
        plan = rt.plan_action("light_toggle", value="on")
        rt.register_sent(plan, now=100.0)
        rt.commit_sent(plan)
        self.assertTrue(rt.state.light_on)
        self.assertEqual(rt.state.last_counter, 0x22)
        # 自己发出的帧回声在 TTL 内被忽略，不影响计数/状态
        res = rt.process_received(plan["hex_frames"][0], now=101.0)
        self.assertFalse(res.accepted)
        self.assertEqual(res.reason, "echo")
        self.assertEqual(rt.state.last_counter, 0x22)
        # TTL 过期后回声帧仍因 counter 相同/更旧被忽略
        res2 = rt.process_received(plan["hex_frames"][0], now=120.0)
        self.assertFalse(res2.accepted)
        self.assertIn(res2.reason, ("duplicate_counter", "stale_counter"))


class ReceiveTests(unittest.TestCase):
    def _frame(self, b2: int, b3: int, b5: int) -> str:
        return protocol.encode_frame(b2, b3, b5)["hex"]

    def test_receive_light_on_off(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x16, light_on=False))
        on = rt.process_received("8c1400170101000040", now=1.0)
        self.assertTrue(on.accepted)
        self.assertEqual(on.reason, "accepted")
        self.assertTrue(rt.state.light_on)
        self.assertEqual(rt.state.last_counter, 0x17)
        self.assertEqual(on.changes["light_on"], True)
        self.assertTrue(on.state_changed)
        # 同一帧重复触发（同 counter）去重
        dup = rt.process_received("8c1400170101000040", now=1.1)
        self.assertFalse(dup.accepted)
        self.assertEqual(dup.reason, "duplicate_counter")
        off = rt.process_received(self._frame(0x00, 0x19, 0x00), now=1.2)
        self.assertTrue(off.accepted)
        self.assertFalse(rt.state.light_on)
        self.assertEqual(rt.state.last_counter, 0x19)

    def test_receive_fan_mode_timer(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x20))
        fan_on = rt.process_received(self._frame(0x21, 0x21, 0x00), now=1.0)
        self.assertTrue(fan_on.accepted)
        self.assertTrue(rt.state.fan_on)
        fan_off = rt.process_received(self._frame(0x21, 0x22, 0x05), now=1.1)
        self.assertTrue(fan_off.accepted)
        self.assertFalse(rt.state.fan_on)
        # 风速/自然风/反转不改变 fan_on，但推进 counter
        speed = rt.process_received(self._frame(0x21, 0x23, 0x07), now=1.2)
        self.assertTrue(speed.accepted)
        self.assertFalse(rt.state.fan_on)
        self.assertEqual(rt.state.last_counter, 0x23)
        mode = rt.process_received(self._frame(0x0C, 0x24, 0x02), now=1.3)
        self.assertTrue(mode.accepted)
        self.assertEqual(rt.state.mode, "cold")
        mode2 = rt.process_received(self._frame(0x0C, 0x25, 0x00), now=1.4)
        self.assertTrue(mode2.accepted)
        self.assertEqual(rt.state.mode, "mid")
        mode3 = rt.process_received(self._frame(0x0C, 0x26, 0x01), now=1.5)
        self.assertTrue(mode3.accepted)
        self.assertEqual(rt.state.mode, "warm")
        timer = rt.process_received(self._frame(0x22, 0x27, 0x08), now=1.6)
        self.assertTrue(timer.accepted)
        self.assertEqual(rt.state.timer, "8h")
        timer_cancel = rt.process_received(self._frame(0x22, 0x28, 0x00), now=1.7)
        self.assertTrue(timer_cancel.accepted)
        self.assertEqual(rt.state.timer, "off")

    def test_receive_paired_frames_advance_by_one(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x30))
        f1 = rt.process_received(self._frame(0x02, 0x31, 0x00), now=1.0)
        self.assertTrue(f1.accepted)
        f2 = rt.process_received(self._frame(0x0A, 0x32, 0x00), now=1.1)
        self.assertTrue(f2.accepted)
        self.assertEqual(rt.state.last_counter, 0x32)
        # 下一对从 0x33 开始
        next_plan = rt.plan_action("brightness_plus")
        self.assertEqual([f["b3"] for f in next_plan["frames"]], [0x33, 0x34])

    def test_wrap_and_stale(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0xFE, light_on=True))
        # 回绕：0xfe -> 0x00（delta=2）
        res = rt.process_received(self._frame(0x00, 0x00, 0x00), now=1.0)
        self.assertTrue(res.accepted)
        self.assertEqual(rt.state.last_counter, 0x00)
        self.assertFalse(rt.state.light_on)
        # 另一回绕：0xff -> 0x01
        rt2 = FanlightRuntime(DeviceState(last_counter=0xFF))
        res2 = rt2.process_received(self._frame(0x00, 0x01, 0x01), now=1.0)
        self.assertTrue(res2.accepted)
        self.assertEqual(rt2.state.last_counter, 0x01)
        # 更旧的计数（delta >= 128）被忽略，不覆盖状态
        stale = rt.process_received(self._frame(0x00, 0xFF, 0x01), now=1.1)
        self.assertFalse(stale.accepted)
        self.assertEqual(stale.reason, "stale_counter")
        self.assertEqual(rt.state.last_counter, 0x00)

    def test_invalid_frames_rejected(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x10, light_on=True))
        bad_checksum = "8c140017010100006b"
        r = rt.process_received(bad_checksum, now=1.0)
        self.assertFalse(r.accepted)
        self.assertEqual(r.reason, "invalid_checksum")
        self.assertTrue(rt.state.light_on)
        self.assertEqual(rt.state.last_counter, 0x10)
        bad_header = "001400170101000040"
        r2 = rt.process_received(bad_header, now=1.1)
        self.assertFalse(r2.accepted)
        self.assertEqual(r2.reason, "invalid_structure")
        r3 = rt.process_received("abcd", now=1.2)
        self.assertFalse(r3.accepted)
        self.assertEqual(r3.reason, "invalid")
        r4 = rt.process_received(b"\x00" * 9, now=1.3)
        self.assertFalse(r4.accepted)
        self.assertEqual(r4.reason, "invalid_structure")
        self.assertEqual(rt.state.last_counter, 0x10)

    def test_first_frame_accepted_when_counter_unknown(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=None))
        res = rt.process_received(self._frame(0x00, 0xFF, 0x00), now=1.0)
        self.assertTrue(res.accepted)
        self.assertEqual(rt.state.last_counter, 0xFF)
        self.assertFalse(rt.state.light_on)
        # 之后再收到更旧计数会被忽略（0xFF -> 0xFE delta=255）
        stale = rt.process_received(self._frame(0x00, 0xFE, 0x01), now=1.1)
        self.assertFalse(stale.accepted)
        self.assertEqual(stale.reason, "stale_counter")

    def test_decode_received_helper(self) -> None:
        rt = FanlightRuntime()
        dec = rt.decode_received("8c1400170101000040")
        self.assertTrue(dec["valid"])
        self.assertIsNone(rt.state.last_counter)


class SyncAndStateTests(unittest.TestCase):
    def test_apply_sync(self) -> None:
        rt = FanlightRuntime()
        rt.apply_sync(0xB4, light_on=True, fan_on=False)
        self.assertEqual(rt.state.last_counter, 0xB4)
        self.assertTrue(rt.state.light_on)
        self.assertFalse(rt.state.fan_on)
        rt.apply_sync(0xFF)
        self.assertEqual(rt.state.last_counter, 0xFF)
        self.assertTrue(rt.state.light_on)  # 未提供不改
        with self.assertRaises(ValueError):
            rt.apply_sync(256)
        with self.assertRaises(ValueError):
            rt.apply_sync(-1)

    def test_store_roundtrip(self) -> None:
        state = DeviceState(
            last_counter=0x123,  # from_dict masks & 0xff
            light_on=True,
            fan_on=False,
            mode="warm",
            timer="4h",
        )
        data = state.to_dict()
        loaded = DeviceState.from_dict(data)
        self.assertEqual(loaded.last_counter, 0x23)
        self.assertTrue(loaded.light_on)
        self.assertFalse(loaded.fan_on)
        self.assertEqual(loaded.mode, "warm")
        self.assertEqual(loaded.timer, "4h")
        rt = FanlightRuntime()
        rt.load_store_dict(data)
        self.assertEqual(rt.to_store_dict()["mode"], "warm")
        # 脏数据被清洗
        dirty = DeviceState.from_dict(
            {
                "last_counter": "x",
                "light_on": "yes",
                "fan_on": 1,
                "mode": "rainbow",
                "timer": "99h",
            }
        )
        self.assertIsNone(dirty.last_counter)
        self.assertIsNone(dirty.light_on)
        self.assertIsNone(dirty.fan_on)
        self.assertIsNone(dirty.mode)
        self.assertIsNone(dirty.timer)
        empty = DeviceState.from_dict(None)
        self.assertIsNone(empty.last_counter)

    def test_label_tables(self) -> None:
        self.assertEqual(MODE_BY_NAME, {"cold": 0x02, "mid": 0x00, "warm": 0x01})
        self.assertEqual(
            TIMER_BY_NAME,
            {"off": 0x00, "1h": 0x02, "2h": 0x03, "4h": 0x04, "8h": 0x08},
        )

    def test_plan_action_passes_long_and_repeat(self) -> None:
        rt = FanlightRuntime(DeviceState(last_counter=0x11))
        plan = rt.plan_action("brightness_plus", long=True, long_repeat=2)
        self.assertEqual([f["b5"] for f in plan["frames"]], [0x00, 0x01, 0x01, 0x00])
        self.assertEqual(
            plan["hex_frames"][0], protocol.encode_frame(0x02, 0x12, 0x00)["hex"]
        )
        with self.assertRaises(ValueError):
            rt.plan_action("brightness_minus", long=True)


if __name__ == "__main__":
    unittest.main()
