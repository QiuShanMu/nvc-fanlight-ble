"""Unit tests for nvc_fanlight.mgmt_adv packing and sender control flow (stdlib only)."""
from __future__ import annotations

import struct
import unittest

import _support

mgmt_adv = _support.load_mgmt_adv()


PAYLOAD_HEX = "8c1400b201000000e4"
PAYLOAD = bytes.fromhex(PAYLOAD_HEX)


class PackingTests(unittest.TestCase):
    def test_advertising_data(self) -> None:
        ad = mgmt_adv.build_advertising_data(PAYLOAD)
        self.assertEqual(
            ad.hex(),
            "0201060c160014" + PAYLOAD_HEX,
        )
        self.assertEqual(len(ad), 16)
        ad_no_flags = mgmt_adv.build_advertising_data(PAYLOAD, include_flags=False)
        self.assertEqual(ad_no_flags.hex(), "0c160014" + PAYLOAD_HEX)
        with self.assertRaises(ValueError):
            mgmt_adv.build_advertising_data(b"\x00" * 8)
        with self.assertRaises(ValueError):
            mgmt_adv.build_advertising_data(b"\x00" * 10)

    def test_add_ext_adv_params_data(self) -> None:
        data = mgmt_adv.build_add_ext_adv_params_data()
        self.assertEqual(len(data), 18)
        self.assertEqual(
            data,
            struct.pack("<BIHHIIb", 1, 1 << 14, 0, 0, 0x20, 0x28, 0),
        )
        instance, flags, duration, timeout, min_iv, max_iv, tx = struct.unpack(
            "<BIHHIIb", data
        )
        self.assertEqual(instance, 1)
        self.assertEqual(flags, 0x4000)
        self.assertEqual((duration, timeout), (0, 0))
        self.assertEqual((min_iv, max_iv), (0x20, 0x28))
        self.assertEqual(tx, 0)
        # 自定义
        custom = mgmt_adv.build_add_ext_adv_params_data(
            instance=2, min_interval=0x30, max_interval=0x40
        )
        self.assertEqual(
            struct.unpack("<BIHHIIb", custom)[4:6], (0x30, 0x40)
        )
        with self.assertRaises(ValueError):
            mgmt_adv.build_add_ext_adv_params_data(min_interval=0x10, max_interval=0x28)
        with self.assertRaises(ValueError):
            mgmt_adv.build_add_ext_adv_params_data(min_interval=0x30, max_interval=0x28)

    def test_add_ext_adv_data_and_packets(self) -> None:
        ad = mgmt_adv.build_advertising_data(PAYLOAD)
        data = mgmt_adv.build_add_ext_adv_data(1, ad)
        self.assertEqual(data[:3], bytes([1, len(ad), 0]))
        self.assertEqual(data[3:], ad)
        self.assertEqual(len(data), 3 + 16)

        pkt = mgmt_adv.build_mgmt_packet(
            mgmt_adv.MGMT_OP_ADD_EXT_ADV_DATA, 0, data
        )
        opcode, index, plen = struct.unpack("<HHH", pkt[:6])
        self.assertEqual(opcode, 0x0055)
        self.assertEqual(index, 0)
        self.assertEqual(plen, len(data))
        self.assertEqual(pkt[6:], data)

        params_data = mgmt_adv.build_add_ext_adv_params_data()
        pkt_params = mgmt_adv.build_mgmt_packet(
            mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS, 0, params_data
        )
        opcode, _index, plen = struct.unpack("<HHH", pkt_params[:6])
        self.assertEqual(opcode, 0x0054)
        self.assertEqual(plen, 18)
        self.assertEqual(pkt_params[6:], params_data)

        remove_data = mgmt_adv.build_remove_advertising_data(1)
        self.assertEqual(remove_data, b"\x01")
        pkt_remove = mgmt_adv.build_mgmt_packet(
            mgmt_adv.MGMT_OP_REMOVE_ADVERTISING, 0, remove_data
        )
        self.assertEqual(struct.unpack("<HHH", pkt_remove[:6]), (0x003F, 0, 1))
        self.assertEqual(pkt_remove[6:], b"\x01")

    def test_parse_mgmt_event(self) -> None:
        payload = struct.pack("<HB", 0x0054, 0) + b"\xaa\xbb"
        raw = struct.pack("<HHH", mgmt_adv.MGMT_EV_CMD_COMPLETE, 0, len(payload)) + payload
        event, index, parsed = mgmt_adv.parse_mgmt_event(raw)
        self.assertEqual(event, mgmt_adv.MGMT_EV_CMD_COMPLETE)
        self.assertEqual(index, 0)
        self.assertEqual(parsed, payload)
        opcode, status, data = mgmt_adv.parse_cmd_complete(parsed)
        self.assertEqual((opcode, status, data), (0x0054, 0, b"\xaa\xbb"))
        with self.assertRaises(ValueError):
            mgmt_adv.parse_mgmt_event(b"\x00\x00")
        with self.assertRaises(ValueError):
            mgmt_adv.parse_cmd_complete(b"\x00\x00")


class FakeLibc:
    """模拟 libc socket/bind/send/recv/close，用于验证 sender 流程与 finally REMOVE。"""

    def __init__(self, statuses: dict[int, int] | None = None) -> None:
        self.statuses = statuses or {}
        self.sent_packets: list[tuple[int, int, bytes]] = []
        self.queue: list[bytes] = []
        self.closed = False
        self.fd_used = None
        self._fake_fd = 9

    def socket(self, domain: int, type_: int, proto: int) -> int:
        return self._fake_fd

    def bind(self, fd: int, addr: object, length: int) -> int:
        self.fd_used = fd
        return 0

    def close(self, fd: int) -> int:
        self.closed = True
        self.fd_used = fd
        return 0

    def send(self, fd: int, msg: bytes, length: int, flags: int) -> int:
        raw = bytes(msg)
        opcode, index, plen = struct.unpack("<HHH", raw[:6])
        data = raw[6 : 6 + plen]
        self.sent_packets.append((opcode, index, data))
        status = self.statuses.get(opcode, 0)
        payload = struct.pack("<HB", opcode, status)
        event = mgmt_adv.MGMT_EV_CMD_COMPLETE
        self.queue.append(struct.pack("<HHH", event, index, len(payload)) + payload)
        return len(raw)

    def recv(self, fd: int, buf: object, size: int, flags: int) -> int:
        if not self.queue:
            return 0
        frame = self.queue.pop(0)
        mgmt_adv.ctypes.memmove(buf, frame, len(frame))
        return len(frame)


class SenderTests(unittest.TestCase):
    def _make_sender(self, libc: FakeLibc, **kwargs):
        clock = [0.0]

        def time_fn() -> float:
            clock[0] += 1.0
            return clock[0]

        def select_fn(fds, w, x, timeout):
            if libc.queue:
                return list(fds), [], []
            return [], [], []

        sender = mgmt_adv.MgmtAdvSender(
            libc_factory=lambda: libc,
            sleep_fn=lambda _s: None,
            select_fn=select_fn,
            time_fn=time_fn,
            default_duration=0.0,
            **kwargs,
        )
        return sender

    def test_send_frame_success_order_and_remove(self) -> None:
        libc = FakeLibc()
        sender = self._make_sender(libc, cmd_timeout=5.0, remove_timeout=3.0)
        sender.send_frame(PAYLOAD, duration=0.0)
        opcodes = [p[0] for p in libc.sent_packets]
        self.assertEqual(
            opcodes,
            [
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS,
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_DATA,
                mgmt_adv.MGMT_OP_REMOVE_ADVERTISING,
            ],
        )
        params_data = libc.sent_packets[0][2]
        self.assertEqual(params_data, mgmt_adv.build_add_ext_adv_params_data())
        ad = mgmt_adv.build_advertising_data(PAYLOAD)
        self.assertEqual(
            libc.sent_packets[1][2], mgmt_adv.build_add_ext_adv_data(1, ad)
        )
        self.assertEqual(libc.sent_packets[2][2], b"\x01")
        self.assertEqual(libc.sent_packets[1][1], 0)
        self.assertTrue(libc.closed)

    def test_send_frame_remove_in_finally_on_add_data_error(self) -> None:
        libc = FakeLibc(
            {
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS: 0,
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_DATA: 1,
                mgmt_adv.MGMT_OP_REMOVE_ADVERTISING: 0,
            }
        )
        sender = self._make_sender(libc, cmd_timeout=5.0, remove_timeout=3.0)
        with self.assertRaises(mgmt_adv.MgmtAdvError):
            sender.send_frame(PAYLOAD, duration=0.0)
        opcodes = [p[0] for p in libc.sent_packets]
        self.assertEqual(
            opcodes,
            [
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS,
                mgmt_adv.MGMT_OP_ADD_EXT_ADV_DATA,
                mgmt_adv.MGMT_OP_REMOVE_ADVERTISING,
            ],
        )
        self.assertTrue(libc.closed)

    def test_send_frame_error_on_params_still_removes(self) -> None:
        libc = FakeLibc(
            {mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS: 13, mgmt_adv.MGMT_OP_REMOVE_ADVERTISING: 0}
        )
        sender = self._make_sender(libc, cmd_timeout=5.0, remove_timeout=3.0)
        with self.assertRaises(mgmt_adv.MgmtAdvError):
            sender.send_frame(PAYLOAD, duration=0.0)
        opcodes = [p[0] for p in libc.sent_packets]
        self.assertEqual(opcodes[0], mgmt_adv.MGMT_OP_ADD_EXT_ADV_PARAMS)
        self.assertEqual(opcodes[-1], mgmt_adv.MGMT_OP_REMOVE_ADVERTISING)
        self.assertTrue(libc.closed)

    def test_send_frames_inter_frame_delay(self) -> None:
        sleeps: list[float] = []
        sender = mgmt_adv.MgmtAdvSender(
            sleep_fn=sleeps.append,
            default_duration=0.8,
        )
        sent: list[bytes] = []
        sender.send_frame = lambda payload, duration=None: sent.append(bytes(payload))  # type: ignore[method-assign]
        p1 = bytes.fromhex("8c1400170101000040")
        p2 = bytes.fromhex("8c1400190100000038")
        sender.send_frames([p1, p2], duration=0.8, inter_frame_delay=2.7)
        self.assertEqual(sent, [p1, p2])
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 1.9)
        # 延迟不大于帧时长则不休眠
        sleeps.clear()
        sent.clear()
        sender.send_frames([p1, p2], duration=0.8, inter_frame_delay=0.2)
        self.assertEqual(sleeps, [])

    def test_sender_validation(self) -> None:
        with self.assertRaises(ValueError):
            mgmt_adv.MgmtAdvSender(instance=0)
        with self.assertRaises(ValueError):
            mgmt_adv.MgmtAdvSender(min_interval=0x10, max_interval=0x28)
        with self.assertRaises(ValueError):
            mgmt_adv.MgmtAdvSender(default_duration=-1)

    def test_send_payloads_helper_passes_options(self) -> None:
        recorded: dict[str, object] = {}
        orig = mgmt_adv.MgmtAdvSender

        class DummySender:
            def __init__(self, **kwargs):
                recorded["init"] = kwargs

            def send_frames(self, payloads, duration=None, inter_frame_delay=0.0):
                recorded["frames"] = [bytes(p) for p in payloads]
                recorded["duration"] = duration
                recorded["delay"] = inter_frame_delay

        try:
            mgmt_adv.MgmtAdvSender = DummySender  # type: ignore[assignment]
            mgmt_adv.send_payloads(
                [PAYLOAD],
                duration=1.5,
                min_interval=0x21,
                max_interval=0x29,
                inter_frame_delay=2.7,
            )
        finally:
            mgmt_adv.MgmtAdvSender = orig
        self.assertEqual(recorded["frames"], [PAYLOAD])
        self.assertEqual(recorded["duration"], 1.5)
        self.assertEqual(recorded["delay"], 2.7)
        self.assertEqual(recorded["init"]["min_interval"], 0x21)
        self.assertEqual(recorded["init"]["max_interval"], 0x29)


if __name__ == "__main__":
    unittest.main()
