"""Linux 内核 Bluetooth mgmt 扩展广播发送器（纯标准库，无 HA 依赖）。

参考 ``tools/mgmt_ext_adv.py``。HA 官方容器基于 Alpine/musl，
没有 ``libc.so.6``，因此这里使用 ``ctypes.CDLL(None)`` 解析 musl 的 libc 符号。

关键点：
- ``MGMT_OP_ADD_EXT_ADV_PARAMS (0x0054)``：flags ``1<<14`` 启用 Min/MaxInterval；
  间隔单位 0.625 ms，``0x20/0x28`` = 20–25 ms。
- ``MGMT_OP_ADD_EXT_ADV_DATA (0x0055)``：AD = ``02 01 06`` + ``0c 16 00 14`` + 9 字节 payload。
- ``MGMT_OP_REMOVE_ADVERTISING (0x003F)`` 放在 ``finally``，异常也会清理。
- 每个动作逐帧发送；默认每帧广播约 0.8 秒（常量/构造参数可配）。
"""
from __future__ import annotations

import ctypes
import os
import select as _select
import struct
import time
from typing import Any, Callable, Iterable

AF_BLUETOOTH = 31
SOCK_RAW = 3
SOCK_CLOEXEC = getattr(os, "SOCK_CLOEXEC", 0x80000)
BTPROTO_HCI = 1

HCI_CHANNEL_CONTROL = 3
HCI_DEV_NONE = 0xFFFF
CTRL_INDEX = 0

MGMT_EV_CMD_COMPLETE = 0x0001
MGMT_EV_CMD_STATUS = 0x0002
MGMT_OP_REMOVE_ADVERTISING = 0x003F
MGMT_OP_ADD_EXT_ADV_PARAMS = 0x0054
MGMT_OP_ADD_EXT_ADV_DATA = 0x0055

ADV_FLAGS_USE_INTERVAL = 1 << 14
DEFAULT_MIN_INTERVAL = 0x20  # 20 ms
DEFAULT_MAX_INTERVAL = 0x28  # 25 ms
DEFAULT_FRAME_DURATION = 0.8  # 秒/帧
DEFAULT_CMD_TIMEOUT = 5.0
DEFAULT_REMOVE_TIMEOUT = 3.0


class MgmtAdvError(RuntimeError):
    """mgmt 扩展广播失败。"""


class SockaddrHCI(ctypes.Structure):
    _fields_ = [
        ("hci_family", ctypes.c_ushort),
        ("hci_dev", ctypes.c_ushort),
        ("hci_channel", ctypes.c_ushort),
    ]


# ---------------------------------------------------------------------------
# 纯打包函数（可独立单测）
# ---------------------------------------------------------------------------
def build_advertising_data(payload: bytes | bytearray, include_flags: bool = True) -> bytes:
    """构造 AD data：Flags AD (02 01 06) + ServiceData 0x1400 + 9 字节 payload。"""
    payload = bytes(payload)
    if len(payload) != 9:
        raise ValueError(f"payload 长度应为 9，得到 {len(payload)}")
    ad = b""
    if include_flags:
        ad += bytes([0x02, 0x01, 0x06])
    ad += bytes([1 + 2 + len(payload), 0x16, 0x00, 0x14]) + payload
    if len(ad) > 31:
        raise ValueError(f"AD too long: {len(ad)} > 31")
    return ad


def build_add_ext_adv_params_data(
    instance: int = 1,
    flags: int = ADV_FLAGS_USE_INTERVAL,
    duration: int = 0,
    timeout: int = 0,
    min_interval: int = DEFAULT_MIN_INTERVAL,
    max_interval: int = DEFAULT_MAX_INTERVAL,
    tx_power: int = 0,
) -> bytes:
    """构造 MGMT_OP_ADD_EXT_ADV_PARAMS 命令数据（与 mgmt_ext_adv.py 一致）。"""
    validate_interval_range(min_interval, max_interval)
    return struct.pack(
        "<BIHHIIb",
        instance & 0xFF,
        flags & 0xFFFFFFFF,
        duration & 0xFFFF,
        timeout & 0xFFFF,
        min_interval & 0xFFFFFFFF,
        max_interval & 0xFFFFFFFF,
        int(tx_power),
    )


def build_add_ext_adv_data(instance: int, ad: bytes | bytearray) -> bytes:
    """构造 MGMT_OP_ADD_EXT_ADV_DATA 命令数据：instance/len/0 + AD。"""
    ad = bytes(ad)
    if len(ad) > 255:
        raise ValueError("AD data 过长")
    return struct.pack("<BBB", instance & 0xFF, len(ad), 0) + ad


def build_remove_advertising_data(instance: int = 1) -> bytes:
    return struct.pack("<B", instance & 0xFF)


def build_mgmt_packet(opcode: int, index: int, data: bytes = b"") -> bytes:
    """构造 mgmt 控制通道消息：<HHH opcode,index,plen> + data。"""
    return struct.pack("<HHH", opcode & 0xFFFF, index & 0xFFFF, len(data)) + data


def parse_mgmt_event(raw: bytes) -> tuple[int, int, bytes]:
    """解析 mgmt 事件帧，返回 (event, index, payload)。"""
    if len(raw) < 6:
        raise ValueError("mgmt event 太短")
    event, index, plen = struct.unpack("<HHH", raw[:6])
    payload = raw[6 : 6 + plen]
    if len(payload) < plen:
        raise ValueError("mgmt event payload 不完整")
    return event, index, payload


def parse_cmd_complete(payload: bytes) -> tuple[int, int, bytes]:
    """解析 CMD_COMPLETE payload，返回 (opcode, status, data)。"""
    if len(payload) < 3:
        raise ValueError("cmd complete payload 太短")
    opcode, status = struct.unpack("<HB", payload[:3])
    return opcode, status, payload[3:]


def validate_interval_range(min_interval: int, max_interval: int) -> None:
    if not 0x20 <= min_interval <= 0xFFFFFF or not 0x20 <= max_interval <= 0xFFFFFF:
        raise ValueError("interval 范围应为 0x20..0xFFFFFF")
    if min_interval > max_interval:
        raise ValueError("min_interval 不能大于 max_interval")


# ---------------------------------------------------------------------------
# 发送器
# ---------------------------------------------------------------------------
class MgmtAdvSender:
    """通过内核 mgmt socket 发送快速扩展广播。

    可在 HA executor 线程中调用；不注册信号处理器（非主线程安装 signal 会报错）。
    """

    def __init__(
        self,
        instance: int = 1,
        min_interval: int = DEFAULT_MIN_INTERVAL,
        max_interval: int = DEFAULT_MAX_INTERVAL,
        *,
        include_flags: bool = True,
        default_duration: float = DEFAULT_FRAME_DURATION,
        cmd_timeout: float = DEFAULT_CMD_TIMEOUT,
        remove_timeout: float = DEFAULT_REMOVE_TIMEOUT,
        libc_factory: Callable[[], Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        select_fn: Callable[..., Any] = _select.select,
        time_fn: Callable[[], float] = time.monotonic,
    ):
        if not 1 <= instance <= 255:
            raise ValueError("instance 需在 1..255")
        validate_interval_range(min_interval, max_interval)
        if default_duration < 0:
            raise ValueError("duration 不能为负")
        self.instance = instance
        self.min_interval = min_interval
        self.max_interval = max_interval
        self.include_flags = include_flags
        self.default_duration = float(default_duration)
        self.cmd_timeout = float(cmd_timeout)
        self.remove_timeout = float(remove_timeout)
        self._libc_factory = libc_factory
        self._sleep = sleep_fn
        self._select = select_fn
        self._time = time_fn

    def _get_libc(self) -> Any:
        if self._libc_factory is not None:
            return self._libc_factory()
        # 关键：musl/Alpine 没有 libc.so.6；CDLL(None) 解析当前进程 libc（glibc/musl 通用）
        return ctypes.CDLL(None, use_errno=True)

    def _open_socket(self, libc: Any) -> int:
        fd = libc.socket(AF_BLUETOOTH, SOCK_RAW | SOCK_CLOEXEC, BTPROTO_HCI)
        if fd < 0:
            raise MgmtAdvError(
                f"socket(AF_BLUETOOTH) 失败: errno={ctypes.get_errno()}"
            )
        sa = SockaddrHCI(AF_BLUETOOTH, HCI_DEV_NONE, HCI_CHANNEL_CONTROL)
        if libc.bind(fd, ctypes.byref(sa), ctypes.sizeof(sa)) != 0:
            err = ctypes.get_errno()
            try:
                libc.close(fd)
            except Exception:
                pass
            raise MgmtAdvError(f"bind(mgmt control) 失败: errno={err}")
        return fd

    def _send_cmd(self, libc: Any, fd: int, opcode: int, data: bytes) -> None:
        msg = build_mgmt_packet(opcode, CTRL_INDEX, data)
        sent = libc.send(fd, msg, len(msg), 0)
        if sent != len(msg):
            raise MgmtAdvError(
                f"mgmt send opcode 0x{opcode:04x} 失败: sent={sent}, errno={ctypes.get_errno()}"
            )

    def _wait_complete(self, libc: Any, fd: int, opcode: int, timeout: float) -> tuple[int | None, bytes]:
        deadline = self._time() + timeout
        buf = ctypes.create_string_buffer(4096)
        while True:
            remaining = deadline - self._time()
            if remaining <= 0:
                break
            try:
                ready, _, _ = self._select([fd], [], [], min(0.5, remaining))
            except (OSError, ValueError):
                break
            if not ready:
                continue
            n = libc.recv(fd, buf, 4096, 0)
            if n is None or n < 6:
                continue
            raw = bytes(buf.raw[:n])
            try:
                event, _index, payload = parse_mgmt_event(raw)
            except ValueError:
                continue
            if event == MGMT_EV_CMD_COMPLETE and len(payload) >= 3:
                op, status, data = parse_cmd_complete(payload)
                if op == opcode:
                    return status, data
            elif event == MGMT_EV_CMD_STATUS and len(payload) >= 3:
                op, status, _data = parse_cmd_complete(payload)
                if op == opcode and status != 0:
                    return status, b""
        return None, b""

    def _remove_instance(self, libc: Any, fd: int) -> None:
        try:
            self._send_cmd(libc, fd, MGMT_OP_REMOVE_ADVERTISING, build_remove_advertising_data(self.instance))
            self._wait_complete(libc, fd, MGMT_OP_REMOVE_ADVERTISING, self.remove_timeout)
        except Exception:
            pass

    def send_frame(self, payload: bytes | bytearray, duration: float | None = None) -> None:
        """逐帧发送：ADD_PARAMS → ADD_DATA → 保持 duration 秒 → finally REMOVE。"""
        payload = bytes(payload)
        ad = build_advertising_data(payload, include_flags=self.include_flags)
        dur = self.default_duration if duration is None else float(duration)
        if dur < 0:
            raise ValueError("duration 不能为负")

        libc = self._get_libc()
        fd = self._open_socket(libc)
        try:
            params_data = build_add_ext_adv_params_data(
                instance=self.instance,
                flags=ADV_FLAGS_USE_INTERVAL,
                duration=0,
                timeout=0,
                min_interval=self.min_interval,
                max_interval=self.max_interval,
                tx_power=0,
            )
            self._send_cmd(libc, fd, MGMT_OP_ADD_EXT_ADV_PARAMS, params_data)
            status, data = self._wait_complete(libc, fd, MGMT_OP_ADD_EXT_ADV_PARAMS, self.cmd_timeout)
            if status != 0:
                raise MgmtAdvError(
                    f"ADD_EXT_ADV_PARAMS 失败: status={status} data={data.hex() if data else '-'}"
                )

            advdata = build_add_ext_adv_data(self.instance, ad)
            self._send_cmd(libc, fd, MGMT_OP_ADD_EXT_ADV_DATA, advdata)
            status, data = self._wait_complete(libc, fd, MGMT_OP_ADD_EXT_ADV_DATA, self.cmd_timeout)
            if status != 0:
                raise MgmtAdvError(
                    f"ADD_EXT_ADV_DATA 失败: status={status} data={data.hex() if data else '-'}"
                )

            until = self._time() + dur
            while True:
                remaining = until - self._time()
                if remaining <= 0:
                    break
                self._sleep(min(0.5, remaining))
        finally:
            self._remove_instance(libc, fd)
            try:
                libc.close(fd)
            except Exception:
                pass

    def send_frames(
        self,
        payloads: Iterable[bytes | bytearray],
        duration: float | None = None,
        inter_frame_delay: float = 0.0,
    ) -> None:
        """逐帧发送一个动作的所有 payload；帧间可选等待（如风速+长按约 2.7s）。"""
        payload_list = [bytes(p) for p in payloads]
        dur = self.default_duration if duration is None else float(duration)
        for idx, payload in enumerate(payload_list):
            if idx > 0 and inter_frame_delay > dur:
                self._sleep(inter_frame_delay - dur)
            self.send_frame(payload, duration=dur)


def send_payloads(
    payloads: Iterable[bytes | bytearray],
    *,
    duration: float = DEFAULT_FRAME_DURATION,
    min_interval: int = DEFAULT_MIN_INTERVAL,
    max_interval: int = DEFAULT_MAX_INTERVAL,
    inter_frame_delay: float = 0.0,
) -> None:
    """便捷入口：逐帧发送若干 9 字节 payload。"""
    sender = MgmtAdvSender(
        min_interval=min_interval,
        max_interval=max_interval,
        default_duration=duration,
    )
    sender.send_frames(payloads, duration=duration, inter_frame_delay=inter_frame_delay)
