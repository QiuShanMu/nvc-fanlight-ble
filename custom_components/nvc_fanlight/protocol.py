"""NVC 雷士 JJ-NVC 13K-5LED 风扇灯 BLE 0x1400 遥控协议（纯 Python，无 HA 依赖）。

协议来源：仓库根目录 ``codec.py`` 的统一校验公式与全键编码器。
9 字节 ServiceData payload（16-bit UUID 0x1400）::

    b0 b1 | b2 命令族 | b3 滚动计数 | b4=01 | b5 功能/状态 | b6 b7=00 00 | b8 统一校验
    8c 14 | ...       | mod 256     | 01    | ...          | 00 00       | ...

统一校验公式（97/97 样本命中）::

    nib(x)  = 16 * (x >> 4) - (x & 15)   (mod 256)
    bit1(x) = (x >> 1) & 1
    X       = b2 ^ b3 ^ b5
    b8      = (0x7f + nib(X) + 0xb3 + 4 * bit1(X)) mod 256
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

HEADER = bytes([0x8C, 0x14])
CONST_B4 = 0x01
CONST_B6 = 0x00
CONST_B7 = 0x00

SERVICE_DATA_UUID = "00001400-0000-1000-8000-00805f9b34fb"

# 动作名（全键）
ACTIONS = (
    "light_toggle",
    "brightness_plus",
    "brightness_minus",
    "color_temp_plus",
    "color_temp_minus",
    "mode",
    "fan_toggle",
    "fan_speed_plus",
    "fan_speed_minus",
    "natural_wind",
    "reverse",
    "timer",
    "wifi_pair",
)

# 可暴露给实体/服务 UI 的动作（配网键不提供实体；协议层仍识别但拒绝长按）
PRESS_ACTIONS = ACTIONS

B2_NAMES = {
    0x00: "light_toggle(灯开关)",
    0x02: "brightness_plus(亮度+)",
    0x03: "brightness_minus(亮度-)",
    0x04: "color_temp_plus(色温+)",
    0x05: "color_temp_minus(色温-)",
    0x0A: "adjust_secondary(调节次帧/收尾)",
    0x0C: "mode(模式)",
    0x21: "fan(风扇/风速/自然风/反转)",
    0x22: "timer(定时)",
}

MODE_ALIASES = {
    0x02: "cold",
    0x00: "mid",
    0x01: "warm",
}
MODE_ALIASES_REV = {"cold": 0x02, "mid": 0x00, "warm": 0x01}

TIMER_ALIASES = {
    "1h": 0x02,
    "2h": 0x03,
    "4h": 0x04,
    "8h": 0x08,
    "cancel": 0x00,
    "off": 0x00,
}


class NotObservedError(ValueError):
    """该动作的长按/状态未采样，拒绝凭空实现。"""


# ---------------------------------------------------------------------------
# 统一校验公式
# ---------------------------------------------------------------------------
def nib(x: int) -> int:
    """nib(x) = 16*(x>>4) - (x&15) (mod 256)。"""
    return (16 * ((x >> 4) & 0x0F) - (x & 0x0F)) & 0xFF


def bit1(x: int) -> int:
    return (x >> 1) & 1


def unified_checksum_bytes(data8: bytes | bytearray | list[int]) -> int:
    """输入 b0..b7，按统一公式返回 b8。"""
    if len(data8) != 8:
        raise ValueError("需要前 8 字节")
    b0, b1, b2, b3, b4, b5, b6, b7 = data8
    x = (b2 & 0xFF) ^ (b3 & 0xFF) ^ (b5 & 0xFF)
    return (
        nib(b0)
        + nib(b1)
        + nib(b4)
        + nib(b6)
        + nib(b7)
        + nib(x)
        + 0xB3
        + 4 * bit1(x)
    ) & 0xFF


def checksum_b8(
    b2: int,
    b3: int,
    b5: int,
    b0: int = 0x8C,
    b1: int = 0x14,
    b4: int = CONST_B4,
    b6: int = CONST_B6,
    b7: int = CONST_B7,
) -> int:
    """统一校验（固定头化简式）: b8 = 0x7f + nib(X) + 0xb3 + 4*bit1(X) mod 256。"""
    b2 &= 0xFF
    b3 &= 0xFF
    b5 &= 0xFF
    x = b2 ^ b3 ^ b5
    if (b0, b1, b4, b6, b7) == (0x8C, 0x14, 0x01, 0x00, 0x00):
        return (0x7F + nib(x) + 0xB3 + 4 * bit1(x)) & 0xFF
    return unified_checksum_bytes(bytes([b0, b1, b2, b3, b4, b5, b6, b7]))


# ---------------------------------------------------------------------------
# 帧编解码
# ---------------------------------------------------------------------------
def encode_payload(b2: int, b3: int, b5: int) -> bytes:
    """按 (b2,b3,b5) 构造 9 字节 payload。"""
    b2 &= 0xFF
    b3 &= 0xFF
    b5 &= 0xFF
    b8 = checksum_b8(b2, b3, b5)
    return bytes([0x8C, 0x14, b2, b3, CONST_B4, b5, CONST_B6, CONST_B7, b8])


def encode_frame(b2: int, b3: int, b5: int) -> dict[str, Any]:
    """按 (b2,b3,b5) 构造一帧，返回结构化 dict。"""
    raw = encode_payload(b2, b3, b5)
    return {
        "hex": raw.hex(),
        "payload": raw,
        "b2": raw[2],
        "b3": raw[3],
        "b4": raw[4],
        "b5": raw[5],
        "b8": raw[8],
        "rule": "unified:X=b2^b3^b5",
        "source": "unified",
    }


def decode_payload(payload: str | bytes | bytearray) -> dict[str, Any]:
    """解码 9 字节 payload（hex 字符串或 bytes），返回结构化字段与校验结果。"""
    if isinstance(payload, str):
        raw = bytes.fromhex(payload.strip())
    else:
        raw = bytes(payload)
    if len(raw) != 9:
        raise ValueError(f"payload 长度应为 9，得到 {len(raw)}")
    b0, b1, b2, b3, b4, b5, b6, b7, b8 = raw
    hexstr = raw.hex()
    b8_calc = unified_checksum_bytes(raw[:8])
    header_ok = (b0, b1) == (0x8C, 0x14)
    structure_ok = header_ok and b4 == CONST_B4 and b6 == CONST_B6 and b7 == CONST_B7
    checksum_ok = b8_calc == b8
    valid = structure_ok and checksum_ok

    param: dict[str, Any] = {}
    if b2 == 0x21:
        param["fan_function"] = {
            0x00: "fan_toggle_b5=00",
            0x05: "fan_toggle_b5=05",
            0x04: "natural_wind",
            0x06: "fan_speed_minus",
            0x07: "fan_speed_plus",
            0x84: "reverse",
        }.get(b5, f"unknown_b5_0x{b5:02x}")
    elif b2 == 0x22:
        param["timer"] = {
            0x02: "1h",
            0x03: "2h",
            0x04: "4h",
            0x08: "8h",
            0x00: "cancel",
        }.get(b5, f"unknown_b5_0x{b5:02x}")
    elif b2 == 0x0C:
        param["mode"] = MODE_ALIASES.get(b5, f"unknown_b5_0x{b5:02x}")
    elif b2 in (0x02, 0x04):
        param["press_phase"] = "short_first" if b5 == 0x00 else (
            "long_repeat" if b5 == 0x01 else f"unknown_b5_0x{b5:02x}"
        )
    elif b2 == 0x00:
        param["light"] = "on" if b5 == 0x01 else ("off" if b5 == 0x00 else f"unknown_b5_0x{b5:02x}")
    elif b2 in (0x03, 0x05, 0x0A):
        param["role"] = "fixed_short_or_adjust"

    return {
        "hex": hexstr,
        "payload": raw,
        "bytes": [b0, b1, b2, b3, b4, b5, b6, b7, b8],
        "b0": b0,
        "b1": b1,
        "b2": b2,
        "b3": b3,
        "b4": b4,
        "b5": b5,
        "b6": b6,
        "b7": b7,
        "b8": b8,
        "b8_calc": b8_calc,
        "header_ok": header_ok,
        "structure_ok": structure_ok,
        "checksum_ok": checksum_ok,
        "valid": valid,
        "b2_name": B2_NAMES.get(b2, f"unknown(0x{b2:02x})"),
        "param": param,
        "checksum_rule": "unified: X=b2^b3^b5, b8=0x7f+nib(X)+0xb3+4*bit1(X) mod 256",
    }


def is_valid_payload(payload: str | bytes | bytearray) -> bool:
    try:
        return bool(decode_payload(payload)["valid"])
    except Exception:
        return False


def extract_payload_from_service_data(service_data: Mapping[Any, Any] | None) -> bytes | None:
    """从 HA bluetooth 回调的 service_data 映射中提取 0x1400 的 9 字节 payload。"""
    if not service_data:
        return None
    norm_full = SERVICE_DATA_UUID.replace("-", "")
    for key, value in service_data.items():
        k = str(key).lower().replace("-", "").replace("0x", "")
        if k == "1400" or k == norm_full or k.startswith("00001400"):
            try:
                raw = bytes(value)
            except Exception:
                continue
            if len(raw) == 9 and raw[:2] == HEADER:
                return raw
    # 兜底：某些后端 key 形式不同，但值仍为 8c14 开头 9 字节
    for value in service_data.values():
        try:
            raw = bytes(value)
        except Exception:
            continue
        if len(raw) == 9 and raw[:2] == HEADER:
            return raw
    return None


# ---------------------------------------------------------------------------
# 参数解析辅助
# ---------------------------------------------------------------------------
def _parse_int_or_hex(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value & 0xFF
    if isinstance(value, str):
        s = value.strip().lower()
        try:
            return int(s, 0) & 0xFF
        except ValueError:
            try:
                return int(s, 16) & 0xFF
            except ValueError as err:
                raise ValueError(f"无法解析数值: {value!r}") from err
    raise ValueError(f"无法解析数值: {value!r}")


def _parse_mode_value(value: Any) -> int:
    if isinstance(value, str):
        s = value.strip().lower()
        aliases = dict(MODE_ALIASES_REV)
        aliases.update({"冷白": 0x02, "中性": 0x00, "暖黄": 0x01, "neutral": 0x00})
        if s in aliases:
            return aliases[s]
        b5 = _parse_int_or_hex(s)
    elif value is None:
        b5 = 0x02
    else:
        b5 = _parse_int_or_hex(value)
    if b5 not in (0x00, 0x01, 0x02):
        raise ValueError("mode b5 观测仅 0x00/0x01/0x02")
    return b5


def _parse_timer_value(value: Any) -> int:
    if isinstance(value, str):
        s = value.strip().lower()
        aliases = dict(TIMER_ALIASES)
        aliases.update({"关闭": 0x00, "取消": 0x00, "1小时": 0x02, "2小时": 0x03, "4小时": 0x04, "8小时": 0x08})
        if s in aliases:
            return aliases[s]
        b5 = _parse_int_or_hex(s)
    elif value is None:
        b5 = 0x02
    else:
        b5 = _parse_int_or_hex(value)
    if b5 not in (0x00, 0x02, 0x03, 0x04, 0x08):
        raise ValueError("timer b5 观测仅 0x00/0x02/0x03/0x04/0x08")
    return b5


def _parse_light_b5(kw: dict[str, Any]) -> int:
    b5 = kw.get("b5")
    if b5 is None:
        v = kw.get("state", kw.get("value"))
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("on", "开", "true", "1", "0x01"):
                b5 = 0x01
            elif s in ("off", "关", "false", "0", "0x00"):
                b5 = 0x00
            else:
                b5 = _parse_int_or_hex(s)
        elif v is None:
            raise ValueError("light_toggle 需 state='on'/'off' 或 b5=0/1")
        else:
            b5 = _parse_int_or_hex(v)
    else:
        b5 = _parse_int_or_hex(b5)
    if b5 not in (0x00, 0x01):
        raise ValueError("light_toggle b5 仅 0x00/0x01")
    return b5


def _parse_fan_b5(kw: dict[str, Any]) -> int:
    b5 = kw.get("b5")
    if b5 is None:
        v = kw.get("state", kw.get("value"))
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("on", "开", "true", "1"):
                b5 = 0x00
            elif s in ("off", "关", "false", "0"):
                b5 = 0x05
            else:
                b5 = _parse_int_or_hex(s)
        elif v is None:
            raise ValueError("fan_toggle 需 state='on'/'off' 或 b5=0x00/0x05")
        else:
            b5 = _parse_int_or_hex(v)
    else:
        b5 = _parse_int_or_hex(b5)
    if b5 not in (0x00, 0x05):
        raise ValueError("fan_toggle b5 观测仅 0x00/0x05")
    return b5


def _encode_frames(specs: list[tuple[int, int]], start_counter: int) -> tuple[list[dict[str, Any]], int]:
    """按顺序编码 (b2,b5) 列表，b3 每帧 +1 mod 256。返回 (frames, next_counter)。"""
    frames: list[dict[str, Any]] = []
    c = start_counter & 0xFF
    for b2, b5 in specs:
        fr = encode_frame(b2, c, b5)
        fr["note"] = ""
        frames.append(fr)
        c = (c + 1) & 0xFF
    return frames, c


def _result(
    action: str,
    frames: list[dict[str, Any]],
    next_counter: int,
    notes: list[str],
    *,
    long: bool = False,
    inter_frame_delay: float = 0.0,
) -> dict[str, Any]:
    return {
        "action": action,
        "frames": frames,
        "hex_frames": [f["hex"] for f in frames],
        "next_counter": next_counter & 0xFF,
        "last_frame_counter": frames[-1]["b3"] if frames else None,
        "long": bool(long),
        "inter_frame_delay": float(inter_frame_delay),
        "notes": notes,
    }


def encode_action(action: str, counter: int, **kw: Any) -> dict[str, Any]:
    """编码一次按键动作；counter 为第一帧使用的 b3（0..255）。

    动作与参数与仓库根目录 ``codec.py`` 保持一致，并额外
    接受服务层传入的 ``value`` 别名（on/off、cold/mid/warm、1h/.../cancel 等）。
    返回 dict：action, frames, hex_frames, next_counter, last_frame_counter,
    long, inter_frame_delay, notes。
    """
    action = str(action).strip().lower()
    c = int(counter) & 0xFF
    notes: list[str] = []
    frames: list[dict[str, Any]] = []

    if action in ("brightness_plus", "color_temp_plus"):
        b2 = 0x02 if action == "brightness_plus" else 0x04
        if kw.get("long"):
            r = kw.get("long_repeat")
            r = 1 if r is None else int(r)
            if r < 1:
                raise ValueError("long_repeat 需 >=1")
            frames, c = _encode_frames([(b2, 0x00)] + [(b2, 0x01)] * r + [(0x0A, 0x00)], c)
            notes.append(
                f"长按序列按观测样本结构：首帧b5=00 + {r}个b5=01重复帧 + 收尾0a帧；"
                "实际重复帧数与时长未系统采样"
            )
            return _result(action, frames, c, notes, long=True)
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        specs: list[tuple[int, int]] = []
        for _ in range(n):
            specs += [(b2, 0x00), (0x0A, 0x00)]
        frames, c = _encode_frames(specs, c)
        return _result(action, frames, c, notes)

    if action in ("brightness_minus", "color_temp_minus"):
        if kw.get("long"):
            raise NotObservedError(f"{action} 长按未采样，不能推断帧序列")
        b2 = 0x03 if action == "brightness_minus" else 0x05
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        specs = []
        for _ in range(n):
            specs += [(b2, 0x00), (0x0A, 0x00)]
        frames, c = _encode_frames(specs, c)
        notes.append("b2=03/05 + 0a 帧统一校验公式支持任意 counter（97/97）")
        return _result(action, frames, c, notes)

    if action == "mode":
        if kw.get("long"):
            raise NotObservedError("mode 长按未采样，不能推断帧序列")
        v = kw.get("value", kw.get("state"))
        b5 = _parse_mode_value(v)
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        frames, c = _encode_frames([(0x0C, b5)] * n, c)
        notes.append("模式 b5=02/00/01 与 冷白/中性/暖黄 的对应按按键顺序标注，置信中")
        return _result(action, frames, c, notes)

    if action == "fan_toggle":
        if kw.get("long"):
            raise NotObservedError("fan_toggle 长按未采样，不能推断帧序列")
        b5 = _parse_fan_b5(kw)
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        frames, c = _encode_frames([(0x21, b5)] * n, c)
        notes.append("风扇键 b5=00=开 / 05=关（2026-12-24 实机确认；采样阶段 802.8s 记录为旧口述误差/切换键推测）")
        return _result(action, frames, c, notes)

    if action in ("fan_speed_plus", "fan_speed_minus", "natural_wind", "reverse"):
        if kw.get("long") and action != "fan_speed_plus":
            raise NotObservedError(f"{action} 长按未采样，不能推断帧序列")
        b5 = {
            "fan_speed_plus": 0x07,
            "fan_speed_minus": 0x06,
            "natural_wind": 0x04,
            "reverse": 0x84,
        }[action]
        presses = int(kw.get("presses", 1))
        if action == "fan_speed_plus":
            if kw.get("long"):
                r = kw.get("long_repeat")
                presses = int(r) if r is not None else int(kw.get("presses", 1))
            elif kw.get("long_repeat") is not None:
                presses = int(kw.get("long_repeat"))
        if presses < 1:
            raise ValueError("presses 需 >=1")
        frames, c = _encode_frames([(0x21, b5)] * presses, c)
        notes.append("统一校验公式支持任意 counter")
        delay = 0.0
        if action == "fan_speed_plus":
            notes.append("长按表现为重复 b5=07 帧（观测间隔约 2.7s），无 b5=01/0a 收尾帧")
            if kw.get("long"):
                delay = 2.7
        if action == "natural_wind":
            notes.append("自然风是否开关/多档未测；仅观测 b5=04 单帧")
        if action == "reverse":
            notes.append("反转 b5=84 仅观测两帧；是否切换语义未测")
        return _result(action, frames, c, notes, long=bool(kw.get("long")), inter_frame_delay=delay)

    if action == "timer":
        if kw.get("long"):
            raise NotObservedError("timer 长按未采样，不能推断帧序列")
        v = kw.get("value", kw.get("state"))
        b5 = _parse_timer_value(v)
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        frames, c = _encode_frames([(0x22, b5)] * n, c)
        notes.append("b2=22 定时映射 02/03/04/08/00 = 1H/2H/4H/8H/取消（用户报告）")
        return _result(action, frames, c, notes)

    if action == "light_toggle":
        if kw.get("long"):
            raise NotObservedError("light_toggle 长按未采样，不能推断帧序列")
        b5 = _parse_light_b5(kw)
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        # 灯开关族每按键 b3 步进 +2（ff→01→03）
        for _ in range(n):
            fr = encode_frame(0x00, c, b5)
            fr["note"] = ""
            frames.append(fr)
            c = (c + 2) & 0xFF
        notes.append("b2=00 灯开关每按键 b3 +2（mod 256）；b5=01 开 / 00 关")
        return _result(action, frames, c, notes)

    if action == "wifi_pair":
        if kw.get("long"):
            raise NotObservedError("配网键长按未测（会进入配网状态，约定不测）")
        notes.append("配网键短按 2 下：日志无任何新 payload；不产生广播帧，b3 是否内部递增未知")
        return _result(action, [], c, notes)

    raise ValueError(f"未知动作: {action}")
