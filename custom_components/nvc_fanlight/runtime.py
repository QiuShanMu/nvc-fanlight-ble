"""纯 Python 运行时状态机（无 Home Assistant 依赖，可独立单测）。

负责：
- 设备持久化状态（last_counter / light_on / fan_on / mode / timer）
- 计数规划（light_toggle 起始 last+2；其余 last+1；逐帧 +1 由 protocol 完成）
- 最近自发送帧 hex + 短 TTL 的回声过滤
- 接收物理遥控广播：校验、模 256 去重/过期判断、状态映射
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any

try:  # 包内相对导入（HA 运行时）
    from .protocol import MODE_ALIASES, decode_payload, encode_action
except ImportError:  # 直接作为顶层模块导入（单元测试）
    from protocol import MODE_ALIASES, decode_payload, encode_action

DEFAULT_ECHO_TTL = 15.0

# 模式：冷白=0x02 / 中性=0x00 / 暖黄=0x01（按按键顺序推断，置信中）
MODE_BY_NAME = {"cold": 0x02, "mid": 0x00, "warm": 0x01}
MODE_BY_B5 = {v: k for k, v in MODE_BY_NAME.items()}
MODE_LABELS = {"cold": "冷白", "mid": "中性", "warm": "暖黄"}
MODE_VALUES_BY_LABEL = {label: name for name, label in MODE_LABELS.items()}

# 定时：关闭=0x00 / 1h=0x02 / 2h=0x03 / 4h=0x04 / 8h=0x08
TIMER_BY_NAME = {"off": 0x00, "1h": 0x02, "2h": 0x03, "4h": 0x04, "8h": 0x08}
TIMER_BY_B5 = {v: k for k, v in TIMER_BY_NAME.items()}
TIMER_LABELS = {"off": "关闭", "1h": "1小时", "2h": "2小时", "4h": "4小时", "8h": "8小时"}
TIMER_VALUES_BY_LABEL = {label: name for name, label in TIMER_LABELS.items()}
TIMER_SERVICE_VALUE = {"off": "cancel", "1h": "1h", "2h": "2h", "4h": "4h", "8h": "8h"}

FAN_ON_B5 = 0x00
FAN_OFF_B5 = 0x05


@dataclass
class DeviceState:
    """持久化到 .storage/nvc_fanlight 的设备状态。"""

    last_counter: int | None = None
    light_on: bool | None = None
    fan_on: bool | None = None
    mode: str | None = None
    timer: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_counter": self.last_counter,
            "light_on": self.light_on,
            "fan_on": self.fan_on,
            "mode": self.mode,
            "timer": self.timer,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> DeviceState:
        if not isinstance(data, dict):
            return cls()
        counter = data.get("last_counter")
        if isinstance(counter, bool) or not isinstance(counter, int):
            counter = None
        else:
            counter = counter & 0xFF
        light_on = data.get("light_on")
        if not isinstance(light_on, bool):
            light_on = None
        fan_on = data.get("fan_on")
        if not isinstance(fan_on, bool):
            fan_on = None
        mode = data.get("mode")
        if mode not in MODE_BY_NAME:
            mode = None
        timer = data.get("timer")
        if timer not in TIMER_BY_NAME:
            timer = None
        return cls(
            last_counter=counter,
            light_on=light_on,
            fan_on=fan_on,
            mode=mode,
            timer=timer,
        )


@dataclass
class ReceiveResult:
    accepted: bool
    reason: str
    hex: str | None = None
    b2: int | None = None
    b3: int | None = None
    b5: int | None = None
    changes: dict[str, Any] = field(default_factory=dict)
    state_changed: bool = False
    error: str | None = None


def plan_start_counter(last_counter: int | None, action: str) -> int:
    """计算动作第一帧的 b3。

    - light_toggle：每个按键 b3 步进 +2，起始 = last + 2
    - 其余动作：起始 = last + 1（成对帧/多按由 encode_action 逐帧 +1）
    - last 未知（None）按 0 处理。
    """
    last = 0 if last_counter is None else int(last_counter) & 0xFF
    step = 2 if str(action).strip().lower() == "light_toggle" else 1
    return (last + step) & 0xFF


class FanlightRuntime:
    """风扇灯状态与计数运行时（纯逻辑，时间可注入便于测试）。"""

    def __init__(self, state: DeviceState | None = None, echo_ttl: float = DEFAULT_ECHO_TTL):
        self.state = state or DeviceState()
        self.echo_ttl = float(echo_ttl)
        self._recent_sent: dict[str, float] = {}

    # --- Store 序列化 -------------------------------------------------
    def to_store_dict(self) -> dict[str, Any]:
        return self.state.to_dict()

    def load_store_dict(self, data: dict[str, Any] | None) -> DeviceState:
        self.state = DeviceState.from_dict(data)
        return self.state

    # --- 计数规划与发送登记 -------------------------------------------
    def plan_action(
        self,
        action: str,
        *,
        presses: int = 1,
        long: bool = False,
        long_repeat: int | None = None,
        value: Any = None,
        state: Any = None,
        b5: Any = None,
    ) -> dict[str, Any]:
        action_key = str(action).strip().lower()
        start = plan_start_counter(self.state.last_counter, action_key)
        kw: dict[str, Any] = {"presses": int(presses)}
        if long:
            kw["long"] = True
        if long_repeat is not None:
            kw["long_repeat"] = int(long_repeat)
        if value is not None:
            kw["value"] = value
        if state is not None:
            kw["state"] = state
        if b5 is not None:
            kw["b5"] = b5
        return encode_action(action_key, start, **kw)

    def _purge_echo(self, now: float) -> None:
        expired = [h for h, until in self._recent_sent.items() if until <= now]
        for h in expired:
            del self._recent_sent[h]

    def register_sent(self, plan: dict[str, Any], now: float | None = None) -> None:
        """发送前登记本动作所有帧 hex，短 TTL 内忽略其回声广播。"""
        now = time.monotonic() if now is None else float(now)
        self._purge_echo(now)
        until = now + self.echo_ttl
        for h in plan.get("hex_frames", []):
            self._recent_sent[str(h).lower()] = until

    def unregister_sent(self, plan: dict[str, Any]) -> None:
        """发送失败时撤销登记。"""
        for h in plan.get("hex_frames", []):
            self._recent_sent.pop(str(h).lower(), None)

    def is_echo(self, hexstr: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else float(now)
        self._purge_echo(now)
        return str(hexstr).lower() in self._recent_sent

    def pending_echo_hexes(self, now: float | None = None) -> list[str]:
        now = time.monotonic() if now is None else float(now)
        self._purge_echo(now)
        return sorted(self._recent_sent)

    def commit_sent(self, plan: dict[str, Any]) -> DeviceState:
        """发送成功后推进 last_counter 并做乐观状态更新。"""
        last = plan.get("last_frame_counter")
        if last is not None:
            self.state.last_counter = int(last) & 0xFF
        frames = plan.get("frames") or []
        if not frames:
            return self.state
        action = plan.get("action")
        b5 = int(frames[0]["b5"])
        if action == "light_toggle" and b5 in (0x00, 0x01):
            self.state.light_on = b5 == 0x01
        elif action == "fan_toggle":
            if b5 == FAN_ON_B5:
                self.state.fan_on = True
            elif b5 == FAN_OFF_B5:
                self.state.fan_on = False
        elif action == "mode" and b5 in MODE_BY_B5:
            self.state.mode = MODE_BY_B5[b5]
        elif action == "timer" and b5 in TIMER_BY_B5:
            self.state.timer = TIMER_BY_B5[b5]
        return self.state

    # --- 接收物理遥控广播 ---------------------------------------------
    def process_received(
        self,
        payload: str | bytes | bytearray,
        now: float | None = None,
        *,
        ignore_echo: bool = True,
    ) -> ReceiveResult:
        """处理一条 0x1400 广播 payload。

        规则：
        1. 必须为合法 8c14 9 字节且通过统一校验；
        2. 命中最近自发送 hex + TTL 的回声直接忽略；
        3. 同 counter（delta=0）去重；模 256 判断更旧（delta>=128）视为过期忽略；
        4. 接受后更新 last_counter，并按 b2/b5 更新 light/fan/mode/timer。
        """
        now = time.monotonic() if now is None else float(now)
        self._purge_echo(now)
        try:
            dec = decode_payload(payload)
        except Exception as err:  # 非法 hex / 非 9 字节
            return ReceiveResult(False, "invalid", error=str(err))
        h = dec["hex"]
        b2, b3, b5 = dec["b2"], dec["b3"], dec["b5"]
        if not dec["structure_ok"]:
            return ReceiveResult(False, "invalid_structure", hex=h, b2=b2, b3=b3, b5=b5)
        if not dec["checksum_ok"]:
            return ReceiveResult(False, "invalid_checksum", hex=h, b2=b2, b3=b3, b5=b5)
        if ignore_echo and h in self._recent_sent:
            return ReceiveResult(False, "echo", hex=h, b2=b2, b3=b3, b5=b5)

        last = self.state.last_counter
        if last is not None:
            delta = (b3 - last) & 0xFF
            if delta == 0:
                return ReceiveResult(False, "duplicate_counter", hex=h, b2=b2, b3=b3, b5=b5)
            if delta >= 128:
                return ReceiveResult(False, "stale_counter", hex=h, b2=b2, b3=b3, b5=b5)

        changes: dict[str, Any] = {"last_counter": b3}
        self.state.last_counter = b3

        if b2 == 0x00 and b5 in (0x00, 0x01):
            new_light = b5 == 0x01
            if self.state.light_on != new_light:
                self.state.light_on = new_light
                changes["light_on"] = new_light
        elif b2 == 0x21 and b5 in (FAN_ON_B5, FAN_OFF_B5):
            new_fan = b5 == FAN_ON_B5
            if self.state.fan_on != new_fan:
                self.state.fan_on = new_fan
                changes["fan_on"] = new_fan
        elif b2 == 0x0C and b5 in MODE_BY_B5:
            new_mode = MODE_BY_B5[b5]
            if self.state.mode != new_mode:
                self.state.mode = new_mode
                changes["mode"] = new_mode
        elif b2 == 0x22 and b5 in TIMER_BY_B5:
            new_timer = TIMER_BY_B5[b5]
            if self.state.timer != new_timer:
                self.state.timer = new_timer
                changes["timer"] = new_timer

        state_changed = any(k != "last_counter" for k in changes)
        return ReceiveResult(
            True,
            "accepted",
            hex=h,
            b2=b2,
            b3=b3,
            b5=b5,
            changes=changes,
            state_changed=state_changed,
        )

    # --- 手动 sync -----------------------------------------------------
    def apply_sync(
        self,
        counter: int,
        light_on: bool | None = None,
        fan_on: bool | None = None,
    ) -> DeviceState:
        c = int(counter)
        if c < 0 or c > 0xFF:
            raise ValueError(f"counter 需在 0..255，收到 {counter!r}")
        self.state.last_counter = c
        if light_on is not None:
            self.state.light_on = bool(light_on)
        if fan_on is not None:
            self.state.fan_on = bool(fan_on)
        return self.state

    # --- 展示辅助 -----------------------------------------------------
    def decode_received(self, payload: str | bytes) -> dict[str, Any]:
        """仅解码（不更新状态），调试/测试用。"""
        return decode_payload(payload)

    @staticmethod
    def mode_from_b5(b5: int) -> str | None:
        return MODE_ALIASES.get(b5 & 0xFF)
