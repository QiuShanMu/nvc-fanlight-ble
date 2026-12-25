"""Constants for the NVC 雷士风扇灯 integration."""
from __future__ import annotations

DOMAIN = "nvc_fanlight"
NAME = "NVC Fanlight"
DEVICE_NAME = "雷士风扇灯"
MANUFACTURER = "NVC 雷士"
MODEL = "JJ-NVC 13K-5LED"

STORAGE_VERSION = 1
STORAGE_KEY = "nvc_fanlight"

SERVICE_DATA_UUID = "00001400-0000-1000-8000-00805f9b34fb"

# 每帧广播持续时间（秒）与帧间长按间隔（秒，风速+长按观测约 2.7s）
FRAME_DURATION = 0.8
FAN_SPEED_LONG_INTERVAL = 2.7
# 最近自发送 hex 的回声过滤 TTL（秒）
ECHO_TTL = 15.0

# 内核 mgmt 扩展广播间隔（0.625ms 单位）：20–25 ms
MIN_INTERVAL = 0x20
MAX_INTERVAL = 0x28
