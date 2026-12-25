#!/usr/bin/env python3
"""NVC (雷士) JJ-NVC 13K-5LED fan-light remote — offline BLE advertising codec.

Protocol: connectionless BLE advertisements carrying a 9-byte Service Data
payload under 16-bit UUID 0x1400 (00001400-0000-1000-8000-00805f9b34fb).

Captured samples (Mac CoreBluetooth passive scans):
  samples/gatt4.log + gatt5.log + gatt7.log (22 early samples)
  samples/gatt8.log (75 full-keyboard samples)
  97 unique payloads in total.

This is a pure offline tool: it does not touch Bluetooth, the network or a lamp.

9-byte payload (b0..b8):
  b0..b1 = 8c 14      fixed header
  b2     = command family
  b3     = rolling counter (usually +1 per frame; light toggle b2=00 is +2/press)
  b4     = 01          fixed
  b5     = function/state/parameter (meaning depends on b2)
  b6..b7 = 00 00       observed constant zero
  b8     = checksum (see below; matches 97/97 captured payloads)

Unified checksum (97/97):
  nib(x)  = 16*(x>>4) - (x&15)  (mod 256)
  bit1(x) = (x>>1) & 1
  X       = b2 ^ b3 ^ b5
  b8 = nib(b0) + nib(b1) + nib(b4) + nib(b6) + nib(b7)
       + nib(X) + 0xb3 + 4*bit1(X)          (mod 256)
  With the fixed header (b0=8c,b1=14,b4=01,b6=b7=00) this reduces to:
  b8 = 0x7f + nib(X) + 0xb3 + 4*bit1(X)    (mod 256)

  Note: 0xb3 here is the constant 179, not field b3; field b3 participates
  via X = b2 ^ b3 ^ b5. Earlier per-family fitted formulas were superseded.

Usage:
  python3 codec.py selftest
  python3 codec.py decode 8c1402b101000000e3
  python3 codec.py encode --b2 0x00 --b3 0x17 --b5 0x01   # -> b8=0x40 (device-verified frame)
  python3 codec.py action brightness_plus --counter 0xb1 --presses 3
  python3 codec.py action color_temp_minus --counter 0xd9 --presses 3
  python3 codec.py keys > keys.json     # regenerate keys.json via export_keys()
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE
WORK_DIR = HERE / "samples"
GATT8_LOG = WORK_DIR / "gatt8.log"
KEYS_JSON = HERE / "keys.json"
OLD_LOG_FILES = [
    WORK_DIR / "gatt4.log",
    WORK_DIR / "gatt5.log",
    WORK_DIR / "gatt7.log",
]


def _repo_rel(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)

HEADER = b"\x8c\x14"
CONST_B4 = 0x01

# 旧 22 个样本（gatt4/5/7 去重，按日志出现顺序；selftest 会与磁盘日志交叉核对）
OLD_SAMPLES_22 = [
    "8c140a8401000000a8",
    "8c140a8601000000a6",
    "8c14008801000000aa",
    "8c14008a01010000ab",
    "8c140a8c01000000b0",
    "8c14009001010000c1",
    "8c14009201000000c4",
    "8c14009401010000bd",
    "8c14009601000000c0",
    "8c14009801010000b9",
    "8c14009a01000000bc",
    "8c14009c01010000b5",
    "8c14009e01000000b8",
    "8c1400a001010000d1",
    "8c140aa201000000ca",
    "8c140aa401000000c8",
    "8c1400a601000000d0",
    "8c1400a801010000c9",
    "8c1400aa01000000cc",
    "8c1400ac01010000c5",
    "8c1400ae01000000c8",
    "8c1400b001010000e1",
]


# ---------------------------------------------------------------------------
# 基础函数 + 统一校验公式（97/97）
# ---------------------------------------------------------------------------
def nib(x: int) -> int:
    """nib(x) = 16*(x>>4) - (x&15) (mod 256)。"""
    return (16 * ((x >> 4) & 0x0F) - (x & 0x0F)) & 0xFF


def bit1(x: int) -> int:
    return (x >> 1) & 1


def g8(b: int) -> int:
    """已作废的上轮分家族拟合辅助：g(b) = 16*(b>>3) - b。"""
    return (16 * (b >> 3) - b) & 0xFF


def old_f(b: int) -> int:
    """已作废的旧 scripts/codec.py 每字节 nibble 权重。"""
    return (16 * (b >> 4) - (b & 0x0F)) & 0xFF


def unified_checksum_bytes(data8) -> int:
    """统一校验：输入 b0..b7，返回 b8。

    X = b2 ^ b3 ^ b5
    b8 = nib(b0)+nib(b1)+nib(b4)+nib(b6)+nib(b7)+nib(X)+0xb3+4*bit1(X) mod 256
    """
    if len(data8) != 8:
        raise ValueError("需要前 8 字节")
    b0, b1, b2, b3, b4, b5, b6, b7 = data8
    X = b2 ^ b3 ^ b5
    return (nib(b0) + nib(b1) + nib(b4) + nib(b6) + nib(b7)
            + nib(X) + 0xB3 + 4 * bit1(X)) & 0xFF


def checksum_b8(b2: int, b3: int, b5: int,
                b0: int = 0x8C, b1: int = 0x14, b4: int = 0x01,
                b6: int = 0x00, b7: int = 0x00) -> int:
    """统一校验（固定头化简式）：b8 = 0x7f + nib(X) + 0xb3 + 4*bit1(X) mod 256。"""
    X = (b2 & 0xFF) ^ (b3 & 0xFF) ^ (b5 & 0xFF)
    if (b0, b1, b4, b6, b7) == (0x8C, 0x14, 0x01, 0x00, 0x00):
        return (0x7F + nib(X) + 0xB3 + 4 * bit1(X)) & 0xFF
    return unified_checksum_bytes(bytes([b0, b1, b2 & 0xFF, b3 & 0xFF, b4, b5 & 0xFF, b6, b7]))


def checksum_formula(b2: int, b3: int, b5: int):
    """兼容接口：任意 (b2,b3,b5) 都返回 (b8, "unified")。"""
    return checksum_b8(b2, b3, b5), "unified"


# ---------------------------------------------------------------------------
# 75 个样本的标注表（按首次出现时间排序，所有时间来自 gatt8.log 真实首现）
# (hex, first_t, action, role, confidence, note)
# ---------------------------------------------------------------------------
ANNOTATIONS = [
    ("8c1402b101000000e3", 26.2, "brightness_plus", "short_f1", "high", "亮度+短按第1下首帧"),
    ("8c140ab201000000da", 26.7, "brightness_plus", "short_f2", "high", "亮度+短按第1下次帧"),
    ("8c1402b301000000e1", 27.6, "brightness_plus", "short_f1", "high", "亮度+短按第2下首帧"),
    ("8c140ab401000000d8", 28.0, "brightness_plus", "short_f2", "high", "亮度+短按第2下次帧"),
    ("8c1402b501000000df", 29.8, "brightness_plus", "short_f1", "high", "亮度+短按第3下首帧"),
    ("8c140ab601000000d6", 30.3, "brightness_plus", "short_f2", "high", "亮度+短按第3下次帧"),
    ("8c140ab801000000e4", 74.8, "brightness_minus", "short_f2", "high", "亮度-短按第1下次帧；首帧b2=03 b3=b7漏抓"),
    ("8c140aba01000000e2", 76.6, "brightness_minus", "short_f2", "high", "亮度-短按第2下次帧；首帧b3=b9漏抓"),
    ("8c140abc01000000e0", 78.0, "brightness_minus", "short_f2", "high", "亮度-短按第3下次帧；首帧b3=bb漏抓"),
    ("8c1421be01070000ba", 123.6, "fan_speed_plus", "press", "high", "风量档位/风速+（用户误当色温）第1下"),
    ("8c1421bf01070000b9", 125.4, "fan_speed_plus", "press", "high", "风量档位/风速+第2下"),
    ("8c1421c00107000010", 179.5, "fan_speed_plus", "press", "high", "风量档位/风速+第3下"),
    ("8c1421c1010700000f", 182.8, "fan_speed_plus", "press", "high", "风量档位/风速+第4下"),
    ("8c1421c2010700000e", 184.0, "fan_speed_plus", "press", "high", "风量档位/风速+第5下"),
    ("8c1421c40106000013", 216.2, "fan_speed_minus", "press", "medium", "风量/风速键 b5=06；b3 c2→c4 中间缺c3；与f0/f1/f2 b5=06一致，判定风速-"),
    ("8c140ac601000000e6", 244.8, "unknown_adjust", "unknown", "low", "b2=0a b5=00 单帧；用户按键顺序未说明244-247s该键"),
    ("8c140ac801000000f4", 246.6, "unknown_adjust", "unknown", "low", "b2=0a b5=00 单帧；用户按键顺序未说明244-247s该键"),
    ("8c140aca01000000f2", 247.5, "unknown_adjust", "unknown", "low", "b2=0a b5=00 单帧；用户按键顺序未说明244-247s该键"),
    ("8c1404cb01000000e7", 331.9, "color_temp_plus", "short_f1", "high", "色温+短按第1下首帧"),
    ("8c140acc01000000f0", 332.2, "color_temp_plus", "short_f2", "high", "色温+短按第1下次帧"),
    ("8c140ace01000000ee", 333.6, "color_temp_plus", "short_f2", "high", "色温+短按第2下次帧；首帧cd(04)漏抓（用户描述ce为04与日志矛盾）"),
    ("8c1404cf01000000eb", 334.5, "color_temp_plus", "short_f1", "high", "色温+短按第3下首帧；次帧d0(0a)漏抓"),
    ("8c140ad201000000fa", 373.5, "color_temp_plus", "short_f2", "medium", "331-384s色温+重采样段次帧；首帧d1(04)漏抓"),
    ("8c140ad401000000f8", 374.8, "color_temp_plus", "short_f2", "medium", "331-384s色温+重采样段次帧；首帧d3(04)漏抓"),
    ("8c140ad601000000f6", 376.2, "color_temp_plus", "short_f2", "medium", "331-384s色温+重采样段次帧；首帧d5(04)漏抓"),
    ("8c1404d70100000003", 384.3, "color_temp_plus", "short_f1", "high", "色温+短按首帧（成对验证d7+d8）"),
    ("8c140ad80100000004", 384.7, "color_temp_plus", "short_f2", "high", "色温+短按次帧（成对验证d7+d8）"),
    ("8c1405d901000000f6", 442.8, "color_temp_minus", "short_f1", "high", "色温-短按第1下首帧"),
    ("8c140ada0100000002", 443.0, "color_temp_minus", "short_f2", "high", "色温-短按第1下次帧"),
    ("8c1405db01000000f8", 444.8, "color_temp_minus", "short_f1", "high", "色温-短按第2下首帧"),
    ("8c140adc0100000000", 444.8, "color_temp_minus", "short_f2", "high", "色温-短按第2下次帧"),
    ("8c1405dd01000000fa", 447.3, "color_temp_minus", "short_f1", "high", "色温-短按第3下首帧"),
    ("8c140ade01000000fe", 447.4, "color_temp_minus", "short_f2", "high", "色温-短按第3下次帧"),
    ("8c140cdf0102000001", 494.8, "mode", "press", "high", "模式键第1下 b5=02"),
    ("8c140ce00100000006", 496.6, "mode", "press", "high", "模式键第2下 b5=00"),
    ("8c140ce10101000006", 498.2, "mode", "press", "high", "模式键第3下 b5=01"),
    ("8c1421e201000000f3", 531.0, "fan_toggle", "press", "high", "风扇键第1下 b5=00"),
    ("8c1421e301050000ef", 532.6, "fan_toggle", "press", "high", "风扇键第2下 b5=05"),
    ("8c1421e401000000ed", 534.3, "fan_toggle", "press", "high", "风扇键第3下 b5=00"),
    ("8c1421e501050000f1", 542.4, "fan_toggle", "press", "high", "风扇键第4下 b5=05；用户称此下关掉风扇"),
    ("8c1421e701070000f1", 602.3, "fan_speed_plus", "press", "high", "风速+（e6漏抓）"),
    ("8c1421e901070000e7", 605.0, "fan_speed_plus", "press", "medium", "风速+（用户称中间漏e6/e8；e7→e9差2）"),
    ("8c1421ea01050000e8", 614.9, "fan_toggle", "press", "medium", "b5=05风扇键；用户顺序未明确此下，推断为第602-614段关风扇"),
    ("8c1421eb01000000ec", 668.3, "fan_toggle", "press", "high", "668-678s序列第1下：开风扇 b5=00"),
    ("8c1421ec01070000ec", 671.2, "fan_speed_plus", "press", "high", "668-678s序列：风速+第1下"),
    ("8c1421ed01070000eb", 674.5, "fan_speed_plus", "press", "high", "668-678s序列：风速+第2下"),
    ("8c1421ee01070000ea", 676.1, "fan_speed_plus", "press", "high", "668-678s序列：风速+第3下"),
    ("8c1421ef01050000eb", 678.1, "fan_toggle", "press", "high", "668-678s序列第5下：关风扇 b5=05"),
    ("8c1421f001060000ff", 705.4, "fan_speed_minus", "press", "high", "风速-第1下 b5=06"),
    ("8c1421f10106000000", 707.2, "fan_speed_minus", "press", "high", "风速-第2下"),
    ("8c1421f201060000fd", 708.5, "fan_speed_minus", "press", "high", "风速-第3下"),
    ("8c1421f40104000001", 727.2, "natural_wind", "press", "medium", "自然风；f3漏抓（用户称3下）"),
    ("8c1421f50104000002", 729.0, "natural_wind", "press", "medium", "自然风"),
    ("8c1421f60184000083", 752.5, "reverse", "press", "medium", "反转 b5=84 第1帧"),
    ("8c1421f70184000084", 755.2, "reverse", "press", "medium", "反转 b5=84 第2帧"),
    ("8c1422f801020000fa", 770.6, "timer", "1h", "high", "定时5下#1 b5=02 → 1H（用户报告）"),
    ("8c1422f901030000fa", 773.0, "timer", "2h", "high", "定时5下#2 b5=03 → 2H（用户报告）"),
    ("8c1422fa01040000f6", 775.1, "timer", "4h", "high", "定时5下#3 b5=04 → 4H（用户报告）"),
    ("8c1422fb0108000001", 778.2, "timer", "8h", "high", "定时5下#4 b5=08 → 8H（用户报告）"),
    ("8c1422fc01000000f8", 785.2, "timer", "cancel", "high", "定时5下#5 b5=00 → 取消（用户报告）"),
    ("8c1421fd01000000f6", 802.8, "fan_toggle", "press", "medium", "用户称先按风扇关得到 b5=00；采样阶段记为与b5=05=关冲突，2026-12-24实机确认00=开/05=关后归为旧口述误差/切换键推测"),
    ("8c1400ff0100000017", 812.6, "light_toggle", "off", "high", "灯开关第1帧 b5=00 b3=ff"),
    ("8c1400010101000032", 814.5, "light_toggle", "on", "high", "灯开关第2帧 b5=01 b3=01（ff→01 +2 回绕）"),
    ("8c1400030100000033", 816.3, "light_toggle", "off", "high", "灯开关第3帧 b5=00 b3=03"),
    ("8c140308010000002b", 878.7, "brightness_minus", "short_f1", "high", "亮度-补测首帧 b2=03"),
    ("8c140a090100000033", 879.2, "brightness_minus", "short_f2", "high", "亮度-补测次帧"),
    ("8c14020a010000002a", 901.2, "brightness_plus", "long_f1", "high", "亮度+长按首帧 b5=00"),
    ("8c14020b010100002a", 901.9, "brightness_plus", "long_repeat", "high", "亮度+长按重复帧 b5=01"),
    ("8c140a0c0100000030", 905.5, "brightness_plus", "long_end", "high", "亮度+长按收尾帧 b2=0a b5=00"),
    ("8c14210d010700004b", 928.8, "fan_speed_plus", "press", "high", "风速+误按短按"),
    ("8c14040f010000002b", 956.8, "color_temp_plus", "long_f1", "high", "色温+长按首帧 b5=00"),
    ("8c140410010100003d", 957.0, "color_temp_plus", "long_repeat", "high", "色温+长按重复帧 b5=01"),
    ("8c140a11010000003b", 960.4, "color_temp_plus", "long_end", "high", "色温+长按收尾帧 b2=0a b5=00"),
    ("8c142112010700005e", 986.1, "fan_speed_plus", "long_repeat", "high", "风速+长按重复帧1 b5=07（约2.7s间隔）"),
    ("8c142113010700005d", 988.8, "fan_speed_plus", "long_repeat", "high", "风速+长按重复帧2 b5=07"),
]

_BY_HEX = {row[0]: row for row in ANNOTATIONS}
_BY_KEY = {}
for _row in ANNOTATIONS:
    _b = bytes.fromhex(_row[0])
    _k = (_b[2], _b[3], _b[5])
    if _k in _BY_KEY:
        raise RuntimeError(f"模板键重复: {_k}")
    _BY_KEY[_k] = _row[0]

B2_NAMES = {
    0x00: "light_toggle(灯开关)",
    0x02: "brightness_plus(亮度+)",
    0x03: "brightness_minus(亮度-)",
    0x04: "color_temp_plus(色温+)",
    0x05: "color_temp_minus(色温-)",
    0x0A: "adjust_secondary(调节次帧：亮度/色温的收尾帧)",
    0x0C: "mode(模式)",
    0x21: "fan(风扇/风速/自然风/反转)",
    0x22: "timer(定时)",
}

B5_MEANINGS = {
    0x00: "随b2：b2=00→灯关；b2=0c→模式值00；b2=22→定时取消；b2=21→风扇b5=00(开?见疑点)；b2=02/03/04/05/0a→固定00",
    0x01: "b2=00→灯开；b2=02/04→长按重复帧；b2=0c→模式值01；其余仅b2=02/04长按样本",
    0x02: "b2=0c→模式值02；b2=22→定时1H",
    0x03: "b2=22→定时2H",
    0x04: "b2=22→定时4H；b2=21→自然风",
    0x05: "b2=21→风扇b5=05(关?见疑点)",
    0x06: "b2=21→风速-",
    0x07: "b2=21→风速+/风量+",
    0x08: "b2=22→定时8H",
    0x84: "b2=21→反转",
}


class UnsupportedChecksum(ValueError):
    """保留兼容；统一公式下不再抛出（任何 b2/b3/b5 都能算 b8）。"""


def decode_payload(payload):
    """解码 9 字节 payload（hex 字符串或 bytes），返回结构化字段。"""
    if isinstance(payload, str):
        raw = bytes.fromhex(payload.strip())
    else:
        raw = bytes(payload)
    if len(raw) != 9:
        raise ValueError(f"payload 长度应为 9，得到 {len(raw)}")
    b0, b1, b2, b3, b4, b5, b6, b7, b8 = raw
    hexstr = raw.hex()
    b8_calc = unified_checksum_bytes(raw[:8])
    rule = "unified: nib(b0)+nib(b1)+nib(b4)+nib(b6)+nib(b7)+nib(X)+0xb3+4*bit1(X), X=b2^b3^b5"
    checksum_source = "unified"
    checksum_ok = (b8_calc == b8)
    ann = _BY_HEX.get(hexstr)

    # 家族/参数解码
    param = {}
    if b2 == 0x21:
        param["fan_function"] = {
            0x00: "fan_toggle_b5=00", 0x05: "fan_toggle_b5=05",
            0x04: "natural_wind", 0x06: "fan_speed_minus", 0x07: "fan_speed_plus",
            0x84: "reverse",
        }.get(b5, f"unknown_b5_0x{b5:02x}")
    elif b2 == 0x22:
        param["timer"] = {0x02: "1h", 0x03: "2h", 0x04: "4h", 0x08: "8h", 0x00: "cancel"}.get(
            b5, f"unknown_b5_0x{b5:02x}")
    elif b2 == 0x0C:
        param["mode_b5"] = b5
    elif b2 in (0x02, 0x04):
        param["press_phase"] = "short_first" if b5 == 0x00 else (
            "long_repeat" if b5 == 0x01 else f"unknown_b5_0x{b5:02x}")
    elif b2 == 0x00:
        param["light"] = "on" if b5 == 0x01 else ("off" if b5 == 0x00 else f"unknown_b5_0x{b5:02x}")
    elif b2 in (0x03, 0x05, 0x0A):
        param["role"] = "fixed_short_or_adjust"

    return {
        "hex": hexstr,
        "bytes": [b0, b1, b2, b3, b4, b5, b6, b7, b8],
        "b0_b1_header": f"{b0:02x}{b1:02x}",
        "b2": f"0x{b2:02x}",
        "b2_name": B2_NAMES.get(b2, f"unknown(0x{b2:02x})"),
        "b3": f"0x{b3:02x}",
        "b3_dec": b3,
        "b4": f"0x{b4:02x}",
        "b5": f"0x{b5:02x}",
        "b5_meaning_hint": B5_MEANINGS.get(b5, "unknown"),
        "b6_b7": f"{b6:02x}{b7:02x}",
        "b8": f"0x{b8:02x}",
        "b8_calc": (f"0x{b8_calc:02x}" if b8_calc is not None else None),
        "checksum_rule": rule,
        "checksum_source": checksum_source,
        "checksum_ok": checksum_ok,
        "param": param,
        "annotation": None if ann is None else {
            "first_t": ann[1], "action": ann[2], "role": ann[3],
            "confidence": ann[4], "note": ann[5],
        },
    }


def encode_frame(b2: int, b3: int, b5: int, allow_observed: bool = True):
    """按 b2/b3/b5 构造 9 字节帧（统一校验公式，任意 counter 可用）。

    allow_observed 仅为向后兼容保留，不再影响结果。
    """
    b2 &= 0xFF
    b3 &= 0xFF
    b5 &= 0xFF
    b8 = checksum_b8(b2, b3, b5)
    raw = bytes([0x8C, 0x14, b2, b3, CONST_B4, b5, 0x00, 0x00, b8])
    return {
        "hex": raw.hex(),
        "b2": b2, "b3": b3, "b5": b5, "b8": b8,
        "rule": "unified:X=b2^b3^b5",
        "source": "unified",
    }


# ---------------------------------------------------------------------------
# 动作级编码器：把“一次按键 / 连按 / 长按”翻译成帧序列 + counter 推进
# ---------------------------------------------------------------------------
MODE_ALIASES = {0x02: "cold", 0x00: "mid", 0x01: "warm"}  # 用户称冷/中/暖；顺序置信中
TIMER_ALIASES = {"1h": 0x02, "2h": 0x03, "4h": 0x04, "8h": 0x08, "cancel": 0x00}


class NotObservedError(ValueError):
    """该动作长按/状态未采样，拒绝凭空实现。"""


def _encode_list(specs, counter, notes=None):
    """specs: list of (b2,b5,note) / actual frames; counter sequential +1. Returns frames."""
    frames = []
    c = counter & 0xFF
    for b2, b5 in specs:
        fr = encode_frame(b2, c, b5)
        fr["note"] = ""
        frames.append(fr)
        c = (c + 1) & 0xFF
    return frames, c


def encode_action(action: str, counter: int, **kw):
    """编码一次按键动作。

    counter: 第一帧使用的 b3 值（0..255）。
    返回 dict: action, frames(list), next_counter, notes(list).

    动作名与参数：
      brightness_plus:  presses=1, long=False 或 long_repeat=1
      brightness_minus: presses=1 (long 未测，传 long=True 抛 NotObservedError)
      color_temp_plus:  presses=1, long=False 或 long_repeat=1
      color_temp_minus: presses=1 (long 未测)
      mode:             value in {0x02,0x00,0x01,"cold","mid","warm"} 或 presses 列表
      fan_toggle:       b5 in {0x00,0x05} 或 state in {"on","off"}
      fan_speed_plus:   presses=1 (long_repeat=n 表示长按重复帧数)
      fan_speed_minus:  presses=1
      natural_wind:     presses=1
      reverse:          presses=1
      timer:            value in {1h,2h,4h,8h,cancel}
      light_toggle:     state in {"on","off"}, presses=1（b3 步进 +2）
      wifi_pair:        no_broadcast=True（短按观测无帧）
    """
    action = action.strip().lower()
    c = counter & 0xFF
    notes = []
    frames = []

    def add_frames(pairs):
        nonlocal c
        out = _encode_list(pairs, c)
        frames.extend(out[0])
        c = out[1]

    if action in ("brightness_plus", "color_temp_plus"):
        b2 = 0x02 if action == "brightness_plus" else 0x04
        if kw.get("long"):
            r = int(kw.get("long_repeat", 1))
            if r < 1:
                raise ValueError("long_repeat 需 >=1")
            add_frames([(b2, 0x00)] + [(b2, 0x01)] * r + [(0x0A, 0x00)])
            notes.append(f"长按序列按观测样本结构（统一校验公式支持任意 counter）：首帧b5=00 + {r}个b5=01重复帧 + 收尾0a帧；实际重复帧数与时长未系统采样")
        else:
            n = int(kw.get("presses", 1))
            if n < 1:
                raise ValueError("presses 需 >=1")
            pairs = []
            for _ in range(n):
                pairs += [(b2, 0x00), (0x0A, 0x00)]
            add_frames(pairs)
        if action == "color_temp_plus":
            notes.append("色温+ = 提高色温/冷白（2026-12-24 实机确认；自然语言“冷一点/冷白”对应此动作）")
        return _result(action, frames, c, notes)

    if action in ("brightness_minus", "color_temp_minus"):
        if kw.get("long"):
            raise NotObservedError(f"{action} 长按未采样，不能推断帧序列")
        b2 = 0x03 if action == "brightness_minus" else 0x05
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        pairs = []
        for _ in range(n):
            pairs += [(b2, 0x00), (0x0A, 0x00)]
        add_frames(pairs)
        notes.append("b2=03/0a 帧统一校验公式支持任意 counter（97/97）")
        if action == "color_temp_minus":
            notes.append("色温- = 降低色温/暖（2026-12-24 实机确认；自然语言“暖一点/调暖”对应此动作）")
        return _result(action, frames, c, notes)

    if action == "mode":
        v = kw.get("value")
        if isinstance(v, str):
            rev = {v2: k for k, v2 in MODE_ALIASES.items()}
            if v not in rev:
                raise ValueError("mode value 应为 0x00/0x01/0x02 或 cold/mid/warm")
            v = rev[v]
        if v is None:
            v = 0x02
        b5 = int(v) & 0xFF
        if b5 not in (0x00, 0x01, 0x02):
            raise ValueError("mode b5 观测仅 0x00/0x01/0x02")
        add_frames([(0x0C, b5)])
        notes.append("模式 b5=02/00/01 与 冷/中/暖 的对应按按键顺序标注，置信中；统一校验公式支持任意 counter")
        return _result(action, frames, c, notes)

    if action == "fan_toggle":
        if "b5" in kw and kw["b5"] is not None:
            b5 = int(kw["b5"]) & 0xFF
        else:
            state = str(kw.get("state", "")).lower()
            if state == "on":
                b5 = 0x00
            elif state == "off":
                b5 = 0x05
            else:
                raise ValueError("fan_toggle 需指定 b5=0x00/0x05 或 state='on'/'off'")
        n = int(kw.get("presses", 1))
        add_frames([(0x21, b5)] * n)
        if b5 == 0x00:
            notes.append("风扇 b5=00 = 开（2026-12-24 实机确认：语音式演练开风扇 + HA fan.turn_on 摄像头）")
        elif b5 == 0x05:
            notes.append("风扇 b5=05 = 关（2026-12-24 实机确认：HA fan.turn_off 摄像头）")
        notes.append("采样阶段 802.8s 口述“关却为 b5=00”已归为旧记录误差/切换键推测，不再作为阻塞；编码器仍要求显式 b5 或 state（on→00，off→05）")
        notes.append("统一校验公式支持任意 counter")
        return _result(action, frames, c, notes)

    if action in ("fan_speed_plus", "fan_speed_minus", "natural_wind", "reverse"):
        b5 = {"fan_speed_plus": 0x07, "fan_speed_minus": 0x06,
              "natural_wind": 0x04, "reverse": 0x84}[action]
        n = int(kw.get("long_repeat", 0) or 0)
        presses = int(kw.get("presses", n if n else 1))
        if presses < 1:
            raise ValueError("presses 需 >=1")
        add_frames([(0x21, b5)] * presses)
        notes.append("统一校验公式支持任意 counter")
        if action == "fan_speed_plus":
            notes.append("长按表现为重复 b5=07 帧（观测间隔约2.7s），无 b5=01/0a 收尾帧")
        if action == "natural_wind":
            notes.append("自然风是否开关/多档未测；仅观测 b5=04 单帧 f4/f5（f3漏抓）")
        if action == "reverse":
            notes.append("反转 b5=84 仅观测 f6/f7 两帧；是否切换未测")
        return _result(action, frames, c, notes)

    if action == "timer":
        v = kw.get("value", "1h")
        if isinstance(v, str):
            key = v.lower()
            if key not in TIMER_ALIASES:
                raise ValueError("timer value 应为 1h/2h/4h/8h/cancel")
            b5 = TIMER_ALIASES[key]
        else:
            b5 = int(v) & 0xFF
        if b5 not in (0x00, 0x02, 0x03, 0x04, 0x08):
            raise ValueError("timer b5 观测仅 0x02/0x03/0x04/0x08/0x00")
        add_frames([(0x22, b5)])
        notes.append("b2=22 定时映射 02/03/04/08/00 = 1H/2H/4H/8H/取消（用户报告）；统一校验公式支持任意 counter")
        return _result(action, frames, c, notes)

    if action == "light_toggle":
        state = str(kw.get("state", "")).lower()
        if "b5" in kw and kw["b5"] is not None:
            b5 = int(kw["b5"]) & 0xFF
        elif state == "on":
            b5 = 0x01
        elif state == "off":
            b5 = 0x00
        else:
            raise ValueError("light_toggle 需 state='on'/'off' 或 b5=0/1")
        n = int(kw.get("presses", 1))
        if n < 1:
            raise ValueError("presses 需 >=1")
        # 灯开关族每按键 b3 步进 +2（ff→01→03，跳过偶数帧属漏抓；旧样本也为偶数序列）
        for _ in range(n):
            fr = encode_frame(0x00, c, b5)
            frames.append(fr)
            c = (c + 2) & 0xFF
        notes.append("b2=00 灯开关每按键 b3 +2（mod 256）；b5=01 开 / 00 关；统一校验公式对 gatt8 与旧 gatt4/5/7 全部 97 样本命中（含旧 b3 偶数序列）")
        return _result(action, frames, c, notes)

    if action == "wifi_pair":
        if kw.get("long"):
            raise NotObservedError("配网键长按未测（会进入配网状态，约定不测）")
        notes.append("配网键短按 2 下：日志无任何新 payload（b3 停在 0x03）；不产生广播帧，b3 是否内部递增未知")
        return _result(action, [], c, notes)

    raise ValueError(f"未知动作: {action}")


def _result(action, frames, next_counter, notes):
    return {
        "action": action,
        "frames": frames,
        "hex_frames": [f["hex"] for f in frames],
        "next_counter": f"0x{next_counter:02x}",
        "next_counter_dec": next_counter,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 日志解析 / selftest
# ---------------------------------------------------------------------------
LINE_RE = re.compile(r"^\+\s*([\d.]+)s\s+id=([0-9A-Fa-f]+)\s+rssi=(-?\d+)\s+svcData=1400:([0-9a-fA-F]+)\s*$")


def parse_log(path=GATT8_LOG):
    """返回 (line_count, unique list of (hex, first_t, count)) 按首次出现时间顺序。"""
    seen = {}
    order = []
    n = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            n += 1
            m = LINE_RE.match(line)
            if not m:
                raise ValueError(f"无法解析第 {n} 行: {line[:100]}")
            t = float(m.group(1))
            h = m.group(4).lower()
            if h not in seen:
                seen[h] = [t, 0]
                order.append(h)
            seen[h][1] += 1
    return n, [(h, seen[h][0], seen[h][1]) for h in order]


def parse_old_log(path):
    """解析 gatt4/5/7 旧格式日志，提取 ServiceData 1400 的 18 hex payload（去重，按首现顺序）。"""
    seen = set()
    order = []
    lines = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            lines += 1
            for m in re.finditer(r"1400:([0-9a-fA-F]+)", line):
                h = m.group(1).lower()
                if len(h) == 18 and h not in seen:
                    seen.add(h)
                    order.append(h)
    return lines, order


def _check_sequences():
    """检查 b3 连续/回绕结构。返回 (passed, total, failures)。"""
    # (name, list of frame hex in time order, expected b3 step between consecutive frames)
    seqs = [
        ("brightness_plus_short_3presses(+1/帧)", [
            "8c1402b101000000e3", "8c140ab201000000da", "8c1402b301000000e1",
            "8c140ab401000000d8", "8c1402b501000000df", "8c140ab601000000d6"], 1),
        ("brightness_minus_3presses_second_frames(+2)", [
            "8c140ab801000000e4", "8c140aba01000000e2", "8c140abc01000000e0"], 2),
        ("brightness_minus_retest(08→09,+1)", [
            "8c140308010000002b", "8c140a090100000033"], 1),
        ("fan_level_5presses(+1)", [
            "8c1421be01070000ba", "8c1421bf01070000b9", "8c1421c00107000010",
            "8c1421c1010700000f", "8c1421c2010700000e"], 1),
        ("color_temp_plus_pairs(+1)", [
            "8c1404cb01000000e7", "8c140acc01000000f0"], 1),
        ("color_temp_plus_second_press_tail(+1)", [
            "8c140ace01000000ee", "8c1404cf01000000eb"], 1),
        ("color_temp_plus_pair_d7_d8(+1)", [
            "8c1404d70100000003", "8c140ad80100000004"], 1),
        ("color_temp_minus_3presses(+1)", [
            "8c1405d901000000f6", "8c140ada0100000002", "8c1405db01000000f8",
            "8c140adc0100000000", "8c1405dd01000000fa", "8c140ade01000000fe"], 1),
        ("mode_3presses(+1)", [
            "8c140cdf0102000001", "8c140ce00100000006", "8c140ce10101000006"], 1),
        ("fan_toggle_4presses(+1)", [
            "8c1421e201000000f3", "8c1421e301050000ef", "8c1421e401000000ed",
            "8c1421e501050000f1"], 1),
        ("fan_sequence_open_3speed_close(+1)", [
            "8c1421eb01000000ec", "8c1421ec01070000ec", "8c1421ed01070000eb",
            "8c1421ee01070000ea", "8c1421ef01050000eb"], 1),
        ("fan_speed_minus_3presses(+1)", [
            "8c1421f001060000ff", "8c1421f10106000000", "8c1421f201060000fd"], 1),
        ("natural_wind(+1)", ["8c1421f40104000001", "8c1421f50104000002"], 1),
        ("reverse(+1)", ["8c1421f60184000083", "8c1421f70184000084"], 1),
        ("timer_5presses_1h_2h_4h_8h_cancel(+1)", [
            "8c1422f801020000fa", "8c1422f901030000fa", "8c1422fa01040000f6",
            "8c1422fb0108000001", "8c1422fc01000000f8"], 1),
        ("light_toggle_wrap_ff→01→03(+2)", [
            "8c1400ff0100000017", "8c1400010101000032", "8c1400030100000033"], 2),
        ("brightness_plus_long(+1)", [
            "8c14020a010000002a", "8c14020b010100002a", "8c140a0c0100000030"], 1),
        ("color_temp_plus_long(+1)", [
            "8c14040f010000002b", "8c140410010100003d", "8c140a11010000003b"], 1),
        ("fan_speed_plus_long(+1)", [
            "8c142112010700005e", "8c142113010700005d"], 1),
    ]
    passed = 0
    failures = []
    for name, hexes, step in seqs:
        b3s = [bytes.fromhex(h)[3] for h in hexes]
        ok = all(((b3s[i + 1] - b3s[i]) & 0xFF) == step for i in range(len(b3s) - 1))
        if ok:
            passed += 1
        else:
            failures.append((name, [f"0x{x:02x}" for x in b3s], step))
    return passed, len(seqs), failures


def selftest(verbose: bool = True):
    line_count, uniq = parse_log()
    hexes = [h for h, t, n in uniq]
    errors = []

    if len(uniq) != 75:
        errors.append(f"gatt8 去重后 payload 数 {len(uniq)} != 75")

    # 0) 旧样本：优先从磁盘 gatt4/5/7 读取并与内置 22 条交叉核对
    old_source = "builtin"
    old_hexes = []
    if all(p.exists() for p in OLD_LOG_FILES):
        old_source = "disk(gatt4/5/7)"
        for p in OLD_LOG_FILES:
            _ln, hs = parse_old_log(p)
            for h in hs:
                if h not in old_hexes:
                    old_hexes.append(h)
        if set(old_hexes) != set(OLD_SAMPLES_22):
            errors.append(f"旧日志去重集合与内置 OLD_SAMPLES_22 不一致: disk={len(old_hexes)} builtin={len(OLD_SAMPLES_22)}")
        else:
            old_hexes = list(OLD_SAMPLES_22)  # 统一顺序
    else:
        old_hexes = list(OLD_SAMPLES_22)
    if len(old_hexes) != 22:
        errors.append(f"旧样本去重数 {len(old_hexes)} != 22")
    overlap = [h for h in old_hexes if h in set(hexes)]
    if overlap:
        errors.append(f"旧样本与 gatt8 重叠: {overlap}")
    all_hexes = hexes + [h for h in old_hexes if h not in set(hexes)]
    if len(all_hexes) != 97:
        errors.append(f"去重合计 payload 数 {len(all_hexes)} != 97")

    # 1) 标注表与 gatt8 日志一致性
    missing = [h for h in hexes if h not in _BY_HEX]
    extra = [h for h in _BY_HEX if h not in set(hexes)]
    if missing:
        errors.append(f"日志样本未标注: {missing}")
    if extra:
        errors.append(f"标注表多出样本: {extra}")
    time_mismatch = []
    for h, t, _n in uniq:
        if h in _BY_HEX and abs(_BY_HEX[h][1] - t) > 0.051:
            time_mismatch.append((h, t, _BY_HEX[h][1]))
    if time_mismatch:
        errors.append(f"首现时间与标注不一致: {time_mismatch}")

    # 2) 结构 + 统一校验（全部 97）
    struct_ok = 0
    unified_ok = 0
    simplified_ok = 0
    per_family = {}
    checksum_bad = []
    g8_set = set(hexes)
    for h in all_hexes:
        b = bytes.fromhex(h)
        if len(b) != 9 or b[0:2] != HEADER or b[4] != CONST_B4 or b[6:8] != b"\x00\x00":
            errors.append(f"结构异常: {h}")
            continue
        struct_ok += 1
        fam = f"b2=0x{b[2]:02x}"
        per_family.setdefault(fam, {"n": 0, "unified": 0, "old": 0, "g8": 0})
        per_family[fam]["n"] += 1
        per_family[fam]["old" if h not in g8_set else "g8"] += 1
        calc = unified_checksum_bytes(b[:8])
        simp = checksum_b8(b[2], b[3], b[5])
        if calc == b[8]:
            unified_ok += 1
            per_family[fam]["unified"] += 1
        else:
            checksum_bad.append((h, "unified", f"0x{calc:02x}", f"0x{b[8]:02x}"))
        if simp == b[8]:
            simplified_ok += 1
        else:
            checksum_bad.append((h, "simplified", f"0x{simp:02x}", f"0x{b[8]:02x}"))
    if checksum_bad:
        errors.append(f"统一校验不通过: {checksum_bad}")

    # 3) 全部 97 编码往返：用 encode_frame(b2,b3,b5) 重新生成，必须等于原样本
    roundtrip_ok = 0
    for h in all_hexes:
        b = bytes.fromhex(h)
        fr = encode_frame(b[2], b[3], b[5])
        if fr["hex"] == h:
            roundtrip_ok += 1
        else:
            errors.append(f"编码往返不一致: {h} -> {fr['hex']}")

    # 4) decode 全量：97 条全部 checksum_ok；gatt8 75 条需带标注
    decode_ok = 0
    decode_ann_ok = 0
    for h in all_hexes:
        d = decode_payload(h)
        if d["checksum_ok"] and d["checksum_source"] == "unified":
            decode_ok += 1
        else:
            errors.append(f"decode 校验异常: {h}")
        if h in g8_set:
            if d["annotation"] is not None:
                decode_ann_ok += 1
            else:
                errors.append(f"gatt8 decode 缺标注: {h}")

    # 5) b3 序列结构
    seq_passed, seq_total, seq_fail = _check_sequences()
    if seq_fail:
        errors.append(f"b3 序列断言失败: {seq_fail}")

    # 6) 动作编码器样例断言（对照日志真实样本）
    action_checks = []
    def check_action(name, got, expected_hex_frames):
        ok = got["hex_frames"] == expected_hex_frames
        action_checks.append((name, ok))
        if not ok:
            errors.append(f"action 样例失败 {name}: {got['hex_frames']} != {expected_hex_frames}")

    check_action("brightness_plus short x3 @0xb1",
                 encode_action("brightness_plus", 0xB1, presses=3),
                 ["8c1402b101000000e3", "8c140ab201000000da", "8c1402b301000000e1",
                  "8c140ab401000000d8", "8c1402b501000000df", "8c140ab601000000d6"])
    check_action("brightness_minus short x1 @0x08",
                 encode_action("brightness_minus", 0x08, presses=1),
                 ["8c140308010000002b", "8c140a090100000033"])
    check_action("color_temp_minus short x3 @0xd9",
                 encode_action("color_temp_minus", 0xD9, presses=3),
                 ["8c1405d901000000f6", "8c140ada0100000002", "8c1405db01000000f8",
                  "8c140adc0100000000", "8c1405dd01000000fa", "8c140ade01000000fe"])
    check_action("brightness_plus long @0x0a",
                 encode_action("brightness_plus", 0x0A, long=True),
                 ["8c14020a010000002a", "8c14020b010100002a", "8c140a0c0100000030"])
    check_action("color_temp_plus long @0x0f",
                 encode_action("color_temp_plus", 0x0F, long=True),
                 ["8c14040f010000002b", "8c140410010100003d", "8c140a11010000003b"])
    check_action("fan_speed_plus x5 @0xbe",
                 encode_action("fan_speed_plus", 0xBE, presses=5),
                 ["8c1421be01070000ba", "8c1421bf01070000b9", "8c1421c00107000010",
                  "8c1421c1010700000f", "8c1421c2010700000e"])
    fan_seq_hex = (encode_action("fan_toggle", 0xEB, b5=0x00)["hex_frames"]
                   + encode_action("fan_speed_plus", 0xEC, presses=3)["hex_frames"]
                   + encode_action("fan_toggle", 0xEF, b5=0x05)["hex_frames"])
    check_action("fan_sequence 668-678 @0xeb", {"hex_frames": fan_seq_hex},
                 ["8c1421eb01000000ec", "8c1421ec01070000ec", "8c1421ed01070000eb",
                  "8c1421ee01070000ea", "8c1421ef01050000eb"])
    check_action("fan_speed_minus x3 @0xf0",
                 encode_action("fan_speed_minus", 0xF0, presses=3),
                 ["8c1421f001060000ff", "8c1421f10106000000", "8c1421f201060000fd"])
    lt2 = encode_action("light_toggle", 0xFF, b5=0x00, presses=2)
    if lt2["next_counter"] != "0x03":
        errors.append(f"light_toggle 步进+2失败: {lt2['next_counter']}")
    timer_frames = []
    cc = 0xF8
    for v in ("1h", "2h", "4h", "8h", "cancel"):
        r = encode_action("timer", cc, value=v)
        timer_frames.extend(r["hex_frames"])
        cc = (cc + 1) & 0xFF
    check_action("timer 5 steps @0xf8", {"hex_frames": timer_frames},
                 ["8c1422f801020000fa", "8c1422f901030000fa", "8c1422fa01040000f6",
                  "8c1422fb0108000001", "8c1422fc01000000f8"])
    wp = encode_action("wifi_pair", 0x03)
    if wp["hex_frames"] != []:
        errors.append("wifi_pair 应无帧")

    # 6b) 实机验证帧断言：b3=0x17,b5=0x01 -> b8=0x40
    verified = encode_frame(0x00, 0x17, 0x01)
    if verified["hex"] != "8c1400170101000040":
        errors.append(f"实机验证帧不一致: {verified['hex']} != 8c1400170101000040")

    # 6c) 任意 counter：所有动作在非采样 counter 上生成帧并可被 decode 校验
    arbitrary_ok = 0
    arbitrary_total = 0
    def check_any(name, result):
        nonlocal arbitrary_ok, arbitrary_total
        for fr in result["frames"]:
            arbitrary_total += 1
            d = decode_payload(fr["hex"])
            if d["checksum_ok"] and d["checksum_source"] == "unified":
                arbitrary_ok += 1
            else:
                errors.append(f"任意counter动作帧校验失败 {name}: {fr['hex']}")
    for c in (0x00, 0x55, 0x7F, 0xFE):
        check_any("brightness_plus", encode_action("brightness_plus", c, presses=2))
        check_any("brightness_plus_long", encode_action("brightness_plus", c, long=True, long_repeat=2))
        check_any("brightness_minus", encode_action("brightness_minus", c, presses=2))
        check_any("color_temp_plus", encode_action("color_temp_plus", c, presses=2))
        check_any("color_temp_plus_long", encode_action("color_temp_plus", c, long=True, long_repeat=2))
        check_any("color_temp_minus", encode_action("color_temp_minus", c, presses=2))
        for v in (0x00, 0x01, 0x02):
            check_any("mode", encode_action("mode", c, value=v))
        for b5 in (0x00, 0x05):
            check_any("fan_toggle", encode_action("fan_toggle", c, b5=b5))
        check_any("fan_speed_plus", encode_action("fan_speed_plus", c, presses=2))
        check_any("fan_speed_minus", encode_action("fan_speed_minus", c, presses=2))
        check_any("natural_wind", encode_action("natural_wind", c, presses=2))
        check_any("reverse", encode_action("reverse", c, presses=2))
        for v in ("1h", "2h", "4h", "8h", "cancel"):
            check_any("timer", encode_action("timer", c, value=v))
        for st in ("on", "off"):
            check_any("light_toggle", encode_action("light_toggle", c, state=st, presses=2))
        if encode_action("wifi_pair", c)["hex_frames"]:
            errors.append("wifi_pair 任意counter应无帧")
    # 未测长按必须拒绝
    try:
        encode_action("brightness_minus", 0x08, long=True)
        errors.append("未测长按 brightness_minus 竟未抛错")
    except NotObservedError:
        pass

    # 6d) 任意 counter 合成网格：全部观测过的 (b2,b5) 组合 × b3=0..255
    pairs = sorted(set((bytes.fromhex(h)[2], bytes.fromhex(h)[5]) for h in all_hexes))
    grid_ok = 0
    grid_total = 0
    for b2, b5 in pairs:
        for b3 in range(256):
            grid_total += 1
            fr = encode_frame(b2, b3, b5)
            d = decode_payload(fr["hex"])
            if d["checksum_ok"] and d["b3_dec"] == b3:
                grid_ok += 1
            else:
                errors.append(f"合成网格校验失败 b2=0x{b2:02x} b3=0x{b3:02x} b5=0x{b5:02x}")
                break

    # 7) keys.json 可读自检（若已生成）
    keys_json_ok = "missing"
    if KEYS_JSON.exists():
        try:
            with open(KEYS_JSON, encoding="utf-8") as f:
                kj = json.load(f)
            nkeys = len(kj.get("keys", {}))
            nsamples = sum(len(v.get("samples", [])) for v in kj.get("keys", {}).values())
            txt = json.dumps(kj, ensure_ascii=False)
            stale = [w for w in ("仅支持已采样 counter 模板", "无封闭校验公式", "仅模板", "模板回放") if w in txt]
            rules_txt = json.dumps(kj.get("checksum_rules", {}), ensure_ascii=False)
            if nkeys == 14 and nsamples == 75 and "unified" in rules_txt.lower() and not stale:
                keys_json_ok = f"ok(keys={nkeys}, samples={nsamples}, unified规则已同步)"
            else:
                keys_json_ok = f"check-failed(keys={nkeys}, samples={nsamples}, stale={stale})"
                errors.append(f"keys.json 内容检查失败: keys={nkeys} samples={nsamples} stale={stale} unified={'unified' in rules_txt.lower()}")
        except Exception as e:  # noqa: BLE001
            keys_json_ok = f"bad({e})"
            errors.append(f"keys.json 不可读: {e}")

    status = "PASS" if not errors else "FAIL"
    if verbose:
        print("== remote_codec.py selftest ==")
        print(f"日志: {GATT8_LOG.name}  行数={line_count}  去重payload={len(uniq)} (期望75)")
        print(f"旧样本(gatt4/5/7): 来源={old_source}  去重={len(old_hexes)} (期望22)  合计去重={len(all_hexes)} (期望97)")
        print(f"标注覆盖(gatt8): {len(uniq)-len(missing)}/{len(uniq)}  extra={len(extra)}  time_mismatch={len(time_mismatch)}")
        print(f"结构检查(9字节/8c14头/b4=01/b6b7=00): {struct_ok}/{len(all_hexes)}")
        print(f"统一校验公式命中: {unified_ok}/{len(all_hexes)}  (固定头化简式: {simplified_ok}/{len(all_hexes)})")
        print("按家族(全部97):")
        for fam in sorted(per_family):
            v = per_family[fam]
            print(f"  {fam}: n={v['n']} unified={v['unified']} (gatt8={v['g8']}, 旧={v['old']})")
        print(f"公式样本 encode→decode 往返: {roundtrip_ok}/{len(all_hexes)}")
        print(f"decode 校验: {decode_ok}/{len(all_hexes)}  (gatt8带标注: {decode_ann_ok}/{len(uniq)})")
        print(f"b3 连续/回绕序列断言: {seq_passed}/{seq_total}")
        print(f"动作编码样例断言: {sum(1 for _,ok in action_checks if ok)}/{len(action_checks)}")
        print(f"实机验证帧断言(8c1400170101000040): {'通过' if verified['hex']=='8c1400170101000040' else '失败'}")
        print(f"任意counter动作帧校验: {arbitrary_ok}/{arbitrary_total}")
        print(f"合成任意counter网格校验({len(pairs)}个(b2,b5)×256): {grid_ok}/{grid_total}")
        print(f"keys.json 可读性/内容: {keys_json_ok}")
        if errors:
            print("异常:")
            for e in errors:
                print("  -", e)
        print(f"结果: {status}  异常数={len(errors)}")
    return 0 if not errors else 1


def export_keys():
    """生成机器可读按键表（keys.json 的内容）。"""
    by_action = {}
    for h, t, action, role, conf, note in ANNOTATIONS:
        b = bytes.fromhex(h)
        by_action.setdefault(action, []).append({
            "hex": h, "first_t": t, "b2": f"0x{b[2]:02x}", "b3": f"0x{b[3]:02x}",
            "b5": f"0x{b[5]:02x}", "b8": f"0x{b[8]:02x}", "role": role,
            "confidence": conf, "note": note, "checksum": "unified",
        })

    def examples(action, role=None, limit=3):
        rows = [r for r in by_action.get(action, []) if role is None or r["role"] == role]
        return [r["hex"] for r in rows[:limit]]

    keys = {
        "brightness_plus": {
            "name_zh": "亮度+",
            "short_press_frames": [
                {"b2": "0x02", "b3_step": 1, "b5": "0x00", "role": "首帧", "checksum": "unified"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "次帧/收尾", "checksum": "unified"},
            ],
            "long_press_frames": [
                {"b2": "0x02", "b3_step": 1, "b5": "0x00", "role": "长按首帧"},
                {"b2": "0x02", "b3_step": 1, "b5": "0x01", "role": "长按重复帧（次数可变）"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "长按收尾帧"},
            ],
            "b3_rule": "短按每下 2 帧、每帧 +1（每按键共 +2）；长按每帧 +1",
            "b5_semantics": "b2=02: 00=短按/长按首帧, 01=长按重复；b2=0a: 00=收尾",
            "examples": {"short": examples("brightness_plus", "short_f1", 1) + examples("brightness_plus", "short_f2", 1),
                         "long": examples("brightness_plus", "long_f1", 1) + examples("brightness_plus", "long_repeat", 1) + examples("brightness_plus", "long_end", 1)},
            "evidence_confidence": "high",
            "notes": "短按3下完整样本(b1..b6)；长按样本 b3=0a→0b→0c 一次；长按重复帧数与持续时长未系统采样",
        },
        "brightness_minus": {
            "name_zh": "亮度-",
            "short_press_frames": [
                {"b2": "0x03", "b3_step": 1, "b5": "0x00", "role": "首帧", "checksum": "unified"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "次帧/收尾", "checksum": "unified"},
            ],
            "long_press_frames": [],
            "b3_rule": "每按键 2 帧、每帧 +1；74-78s 只抓到次帧(差2)推断首帧漏抓；878-879s 补测确认 08(03)+09(0a)",
            "b5_semantics": "b2=03: 00；b2=0a: 00",
            "examples": {"short": ["8c140308010000002b", "8c140a090100000033"],
                         "short_only_second_frames": ["8c140ab801000000e4", "8c140aba01000000e2", "8c140abc01000000e0"]},
            "evidence_confidence": "high（帧序与归属；统一校验97/97）",
            "notes": "长按未测；统一校验公式支持任意 counter",
        },
        "color_temp_plus": {
            "name_zh": "色温+",
            "short_press_frames": [
                {"b2": "0x04", "b3_step": 1, "b5": "0x00", "role": "首帧", "checksum": "unified"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "次帧/收尾", "checksum": "unified"},
            ],
            "long_press_frames": [
                {"b2": "0x04", "b3_step": 1, "b5": "0x00", "role": "长按首帧"},
                {"b2": "0x04", "b3_step": 1, "b5": "0x01", "role": "长按重复帧"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "长按收尾帧"},
            ],
            "b3_rule": "短按每下 2 帧、每帧 +1（部分首/次帧漏抓，b3 差 2 可识别）；长按每帧 +1",
            "b5_semantics": "b2=04: 00=短按/首帧, 01=长按重复；b2=0a: 00=收尾；方向：提高色温/冷白（2026-12-24 实机确认，自然语言“冷一点/冷白”）",
            "examples": {"short": ["8c1404d70100000003", "8c140ad80100000004"],
                         "short_331": ["8c1404cb01000000e7", "8c140acc01000000f0"],
                         "long": ["8c14040f010000002b", "8c140410010100003d", "8c140a11010000003b"]},
            "evidence_confidence": "high（帧序与归属；统一校验97/97）",
            "notes": "色温+ = 提高色温/冷白（2026-12-24 实机确认；自然语言“冷一点”）；统一校验公式命中97/97，支持任意 counter；旧'色温+需额外+0x10'属旧分家族拟合偏差（实际 X=b2^b3^b5）；331-334s 用户描述 ce(04)/cf(04) 有误，日志 ce 为 0a、cf 为 04",
        },
        "color_temp_minus": {
            "name_zh": "色温-",
            "short_press_frames": [
                {"b2": "0x05", "b3_step": 1, "b5": "0x00", "role": "首帧", "checksum": "unified"},
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "次帧/收尾", "checksum": "unified"},
            ],
            "long_press_frames": [],
            "b3_rule": "短按每下 2 帧、每帧 +1；3 对完整样本 d9..de",
            "b5_semantics": "b2=05: 00；b2=0a: 00；方向：降低色温/暖（2026-12-24 实机确认，自然语言“暖一点/调暖”）",
            "examples": {"short": ["8c1405d901000000f6", "8c140ada0100000002"]},
            "evidence_confidence": "high（帧序与归属；统一校验97/97）",
            "notes": "色温- = 降低色温/暖（2026-12-24 实机确认；自然语言“暖一点”）；长按未测；统一校验公式支持任意 counter",
        },
        "mode": {
            "name_zh": "模式",
            "short_press_frames": [
                {"b2": "0x0c", "b3_step": 1, "b5": "0x02 | 0x00 | 0x01", "role": "单帧（模式值）"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1（df→e0→e1）",
            "b5_semantics": "b5=02/00/01 对应模式档位（用户称冷/中/暖三色；按按键顺序标注，映射置信中）",
            "examples": {"three_presses": ["8c140cdf0102000001", "8c140ce00100000006", "8c140ce10101000006"]},
            "evidence_confidence": "high（帧/计数）/ medium（冷中暖对应）",
            "notes": "统一校验公式支持任意 counter；b5 与冷/中/暖对应按按键顺序标注（置信中）",
        },
        "fan_toggle": {
            "name_zh": "风扇开关",
            "short_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x00 开 | 0x05 关", "role": "单帧（状态）"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1",
            "b5_semantics": "b5=00 开 / b5=05 关（2026-12-24 实机确认：语音式演练开风扇 b5=00 + HA fan.turn_on/off 摄像头双向确认）；采样阶段 802.8s 记录为旧口述误差/切换键推测，已解决；编码器仍要求显式 b5 或 state",
            "examples": {"seq_531s": ["8c1421e201000000f3", "8c1421e301050000ef", "8c1421e401000000ed", "8c1421e501050000f1"],
                         "seq_668s": ["8c1421eb01000000ec", "8c1421ef01050000eb"],
                         "verified_20261224": ["8c1421180100000059"],
                         "conflict_802s": ["8c1421fd01000000f6"]},
            "evidence_confidence": "high（帧字段）/ high（开关语义，2026-12-24 实机确认）",
            "notes": "统一校验公式支持任意 counter；风扇 b5=00=开、05=关；802.8s 历史冲突保留为旧口述误差",
        },
        "fan_speed_plus": {
            "name_zh": "风速+/风量档位+",
            "short_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x07", "role": "单帧/每下"},
            ],
            "long_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x07", "role": "长按：重复 b5=07 帧（观测间隔约2.7s，无 b5=01/0a 收尾）"},
            ],
            "b3_rule": "每次按键单帧、b3 +1；长按重复帧也 +1",
            "b5_semantics": "b5=07 = 风速+/风量+（用户此前误把该键当色温）",
            "examples": {"short_5presses": ["8c1421be01070000ba", "8c1421bf01070000b9", "8c1421c00107000010", "8c1421c1010700000f", "8c1421c2010700000e"],
                         "long": ["8c142112010700005e", "8c142113010700005d"]},
            "evidence_confidence": "high（帧序与归属；统一校验97/97）",
            "notes": "统一校验公式 b8=0x7f+nib(X)+0xb3+4*bit1(X), X=b2^b3^b5，支持任意 counter；602/605s e7→e9 差2 推断漏 e8",
        },
        "fan_speed_minus": {
            "name_zh": "风速-/风量档位-",
            "short_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x06", "role": "单帧/每下"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1（f0→f1→f2）",
            "b5_semantics": "b5=06 = 风速-/风量-",
            "examples": {"short_3presses": ["8c1421f001060000ff", "8c1421f10106000000", "8c1421f201060000fd"]},
            "evidence_confidence": "high（帧序与归属；统一校验97/97）/ medium（与216s b5=06 语义关联）",
            "notes": "统一校验公式支持任意 counter；216s c4(b5=06) 与 f0..f2 同 b5，推断同键",
        },
        "natural_wind": {
            "name_zh": "自然风",
            "short_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x04", "role": "单帧（f3漏抓）"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1（f4→f5）",
            "b5_semantics": "b5=04 = 自然风；是否切换/多档未测",
            "examples": {"presses": ["8c1421f40104000001", "8c1421f50104000002"]},
            "evidence_confidence": "medium（帧序确认；开关/多档语义未测）",
            "notes": "仅观测 2 帧；统一校验公式支持任意 counter；自然风是否切换/多档未测",
        },
        "reverse": {
            "name_zh": "反转",
            "short_press_frames": [
                {"b2": "0x21", "b3_step": 1, "b5": "0x84", "role": "单帧"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1（f6→f7）",
            "b5_semantics": "b5=84（bit7 置位）= 反转",
            "examples": {"presses": ["8c1421f60184000083", "8c1421f70184000084"]},
            "evidence_confidence": "medium（帧序确认；切换语义未测）",
            "notes": "仅观测 2 帧；统一校验公式支持任意 counter；反转是否切换未测",
        },
        "timer": {
            "name_zh": "定时",
            "short_press_frames": [
                {"b2": "0x22", "b3_step": 1, "b5": "0x02=1H, 0x03=2H, 0x04=4H, 0x08=8H, 0x00=取消", "role": "单帧"},
            ],
            "long_press_frames": [],
            "b3_rule": "每次按键单帧、b3 +1（f8..fc 连续5档）",
            "b5_semantics": "02=1H, 03=2H, 04=4H, 08=8H, 00=取消（用户报告）",
            "examples": {"five_presses": ["8c1422f801020000fa", "8c1422f901030000fa", "8c1422fa01040000f6", "8c1422fb0108000001", "8c1422fc01000000f8"]},
            "evidence_confidence": "high（映射来自用户报告；帧序完整；统一校验97/97）",
            "notes": "统一校验公式支持任意 counter；b5 映射 02/03/04/08/00 = 1H/2H/4H/8H/取消",
        },
        "light_toggle": {
            "name_zh": "灯开关",
            "short_press_frames": [
                {"b2": "0x00", "b3_step": 2, "b5": "0x01=开 / 0x00=关", "role": "单帧/每次按键"},
            ],
            "long_press_frames": [],
            "b3_rule": "每按键 b3 +2（mod 256）：ff→01→03，跳过00为漏抓；旧样本 b3 88..b0 均为偶数步进 +2",
            "b5_semantics": "b5=01=开，b5=00=关（与旧样本开/关交替一致）",
            "examples": {"three_frames": ["8c1400ff0100000017", "8c1400010101000032", "8c1400030100000033"]},
            "evidence_confidence": "high（帧/步进+2；统一校验含旧样本 b2=00 共20条全命中）",
            "notes": "统一校验公式对 gatt8 与 gatt4/5/7 旧样本（b3 偶数序列）全部命中；每按键 b3 +2（mod256）",
        },
        "wifi_pair": {
            "name_zh": "配网键",
            "short_press_frames": [],
            "long_press_frames": [],
            "b3_rule": "短按2下无任何广播帧（b3 停在 0x03）；b3 是否内部递增未知",
            "b5_semantics": "N/A",
            "examples": {"short_press_2x": []},
            "evidence_confidence": "medium（短按无帧来自用户观察）/ 长按未测",
            "notes": "短按无帧、不做 b8 编码；长按会进入配网状态，约定不测",
        },
        "unknown_adjust": {
            "name_zh": "未知调节（244-247s）",
            "short_press_frames": [
                {"b2": "0x0a", "b3_step": 1, "b5": "0x00", "role": "仅抓到 b2=0a 单帧"},
            ],
            "long_press_frames": [],
            "b3_rule": "b3 c6→c8→ca 步进 +2",
            "b5_semantics": "b2=0a b5=00（调节收尾帧）；对应按什么键用户未说明，可能为亮度+/色温+首帧漏抓或单发 0a 的动作",
            "examples": {"frames": ["8c140ac601000000e6", "8c140ac801000000f4", "8c140aca01000000f2"]},
            "evidence_confidence": "low（帧可由统一公式校验；按键归属未说明）",
            "notes": "未标注按键顺序的一段；帧字段 b2=0a b5=00 可由统一校验公式校验，但对应按键动作置信低",
        },
    }

    # 把 gatt8.log 中归属该键的全部已观测样本附到机器可读表里（合计 75 条）
    for key, spec in keys.items():
        spec["checksum_rule"] = "unified"
        spec["samples"] = [
            {
                "hex": r["hex"], "first_t": r["first_t"], "b2": r["b2"], "b3": r["b3"],
                "b5": r["b5"], "b8": r["b8"], "role": r["role"],
                "confidence": r["confidence"], "note": r["note"],
                "checksum": "unified", "checksum_ok": True,
            }
            for r in by_action.get(key, [])
        ]

    en_names = {
        "brightness_plus": "Brightness +",
        "brightness_minus": "Brightness -",
        "color_temp_plus": "Colour temperature + (cooler / colder white)",
        "color_temp_minus": "Colour temperature - (warmer)",
        "mode": "Mode (cold / neutral / warm)",
        "fan_toggle": "Fan on / off",
        "fan_speed_plus": "Fan speed +",
        "fan_speed_minus": "Fan speed -",
        "natural_wind": "Natural wind",
        "reverse": "Reverse",
        "timer": "Timer",
        "light_toggle": "Light on / off",
        "wifi_pair": "Wi-Fi pairing (no 0x1400 frame observed)",
        "unknown_adjust": "Unknown adjust (244-247s)",
    }
    for key, value in keys.items():
        value["name_en"] = en_names.get(key, key)

    return {
        "meta": {
            "device": "NVC JJ-NVC 13K-5LED remote (13-key BLE fan light)",
            "service_data_uuid": "0x1400",
            "payload_bytes": 9,
            "log": _repo_rel(GATT8_LOG),
            "old_logs": [_repo_rel(p) for p in OLD_LOG_FILES],
            "log_lines": 1403,
            "gatt8_unique_payloads": 75,
            "old_unique_payloads": 22,
            "unique_payloads_verified": 97,
            "sample_date": "2026-12-24",
            "offline_only": True,
            "docs": [
                "docs/protocol.md",
                "docs/protocol.zh-CN.md",
                "docs/reverse-engineering.md",
                "docs/reverse-engineering.zh-CN.md",
            ],
            "note": "Observations and inferences are marked separately; all samples verify against the unified formula (97/97); confidence reflects key/frame attribution and semantics (not the checksum itself); colour-temperature direction and fan b5=00/05 semantics were confirmed on hardware on 2026-12-24",
        },
        "frame_format": {
            "b0_b1": "0x8c 0x14 固定头",
            "b2": "命令族 (00/02/03/04/05/0a/0c/21/22)",
            "b3": "滚动计数 counter (mod 256)",
            "b4": "0x01 固定",
            "b5": "功能/状态/参数",
            "b6_b7": "0x00 0x00 固定",
            "b8": "统一校验字节：X=b2^b3^b5, b8=0x7f+nib(X)+0xb3+4*bit1(X)（97/97）",
        },
        "checksum_rules": {
            "unified": "X = b2 ^ b3 ^ b5; nib(x)=16*(x>>4)-(x&15) (mod256); bit1(x)=(x>>1)&1; b8 = (nib(b0)+nib(b1)+nib(b4)+nib(b6)+nib(b7)+nib(X)+0xb3+4*bit1(X)) mod 256",
            "fixed_header_simplified": "b0=8c,b1=14,b4=01,b6=b7=00 时：b8 = (0x7f + nib(X) + 0xb3 + 4*bit1(X)) mod 256",
            "verified": "gatt4/5/7/8 去重后全部 97/97 payload 命中（旧22 + gatt8 75）；固定头化简式同样 97/97；可对任意 b3 counter 计算 b8",
            "deprecated": "此前 b2 分家族拟合公式（g/oldF 组合）已作废，仅作历史说明；所有 (b2,b3,b5) 统一由 unified 公式计算",
            "real_device_check": "实机验证（Mac 摄像头 YAVG）：8c1400170101000040(b3=0x17,b5=01,b8=0x40) 开灯成功；b8 XOR 0x55 后灯不动，确认灯端校验 b8；b3=0x15,b5=00 关灯成功",
        },
        "keys": keys,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("selftest", help="验证 gatt8 75 + 旧22 = 97 个payload与统一校验/编码往返")
    p_st.add_argument("--quiet", action="store_true")

    p_dec = sub.add_parser("decode", help="解码9字节hex")
    p_dec.add_argument("hex")

    p_enc = sub.add_parser("encode", help="按b2/b3/b5编码一帧")
    p_enc.add_argument("--b2", type=lambda x: int(x, 0), required=True)
    p_enc.add_argument("--b3", type=lambda x: int(x, 0), required=True)
    p_enc.add_argument("--b5", type=lambda x: int(x, 0), required=True)

    p_act = sub.add_parser("action", help="编码一次按键动作")
    p_act.add_argument("action")
    p_act.add_argument("--counter", type=lambda x: int(x, 0), required=True)
    p_act.add_argument("--presses", type=int, default=1)
    p_act.add_argument("--long", action="store_true")
    p_act.add_argument("--long-repeat", type=int, default=1)
    p_act.add_argument("--value", default=None)
    p_act.add_argument("--state", default=None)
    p_act.add_argument("--b5", type=lambda x: int(x, 0), default=None)

    p_keys = sub.add_parser("keys", help="输出 keys.json 内容（stdout）")

    args = ap.parse_args(argv)
    if args.cmd == "selftest":
        return selftest(not args.quiet)
    if args.cmd == "decode":
        print(json.dumps(decode_payload(args.hex), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "encode":
        print(json.dumps(encode_frame(args.b2, args.b3, args.b5), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "action":
        kw = {"presses": args.presses}
        if args.long:
            kw["long"] = True
        if args.long_repeat != 1:
            kw["long_repeat"] = args.long_repeat
        if args.value is not None:
            kw["value"] = args.value
        if args.state is not None:
            kw["state"] = args.state
        if args.b5 is not None:
            kw["b5"] = args.b5
        print(json.dumps(encode_action(args.action, args.counter, **kw), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "keys":
        print(json.dumps(export_keys(), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
