#!/usr/bin/env python3
"""Send a fast raw BLE advertising instance via the Linux kernel Bluetooth mgmt socket.

Why: BlueZ's D-Bus LEAdvertisingManager1 cannot set the advertising interval on
some hosts (e.g. BlueZ 5.64 silently ignores MinInterval/MaxInterval and broadcasts
at ~0.5 Hz), while the NVC remote transmits ~20-30 ms interval bursts (~40-50 Hz).
The lamp ignores the slow D-Bus broadcast. This script registers a kernel
extended-advertising instance with MinInterval/MaxInterval via MGMT_OP_ADD_EXT_ADV_*
(Add Extended Advertising Params/Data) and always removes it afterwards.

Must run as root on the Linux Bluetooth host stack (or inside a privileged
container with access to the HCI mgmt channel), for example:

  sudo python3 mgmt_ext_adv.py <payload_hex> 4 0x20 0x28 1

Args: payload_hex duration_s [min_interval=0x20] [max_interval=0x28] [include_flags=1]
  - payload_hex: 9-byte ServiceData value under 16-bit UUID 0x1400 (e.g. 8c1400b201000000e4)
  - intervals: units 0.625 ms; 0x20=20 ms, 0x28=25 ms (valid range 0x20..0xFFFFFF)
  - include_flags: prepend Flags AD (02 01 06) to match the remote advertisement
"""
import ctypes
import os
import select
import signal
import struct
import sys
import time

payload_hex = sys.argv[1] if len(sys.argv) > 1 else "8c1400b201000000e4"
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
min_iv = int(sys.argv[3], 0) if len(sys.argv) > 3 else 0x20
max_iv = int(sys.argv[4], 0) if len(sys.argv) > 4 else 0x28
include_flags = (sys.argv[5] if len(sys.argv) > 5 else "1") == "1"

AF_BLUETOOTH, SOCK_RAW, SOCK_CLOEXEC, BTPROTO_HCI = 31, 3, 0x80000, 1
HCI_CHANNEL_CONTROL, HCI_DEV_NONE, CTRL_INDEX = 3, 0xFFFF, 0
MGMT_EV_CMD_COMPLETE, MGMT_EV_CMD_STATUS = 0x0001, 0x0002
MGMT_OP_ADD_EXT_ADV_PARAMS, MGMT_OP_ADD_EXT_ADV_DATA = 0x0054, 0x0055
MGMT_OP_REMOVE_ADVERTISING = 0x003F

libc = ctypes.CDLL("libc.so.6", use_errno=True)
fd = libc.socket(AF_BLUETOOTH, SOCK_RAW | SOCK_CLOEXEC, BTPROTO_HCI)
if fd < 0:
    raise OSError(ctypes.get_errno(), "socket(AF_BLUETOOTH) failed")


class SockaddrHCI(ctypes.Structure):
    _fields_ = [("hci_family", ctypes.c_ushort), ("hci_dev", ctypes.c_ushort), ("hci_channel", ctypes.c_ushort)]


sa = SockaddrHCI(AF_BLUETOOTH, HCI_DEV_NONE, HCI_CHANNEL_CONTROL)
if libc.bind(fd, ctypes.byref(sa), ctypes.sizeof(sa)) != 0:
    raise OSError(ctypes.get_errno(), "bind(mgmt) failed")


def send_cmd(opcode, index, data):
    msg = struct.pack("<HHH", opcode, index, len(data)) + data
    n = libc.send(fd, msg, len(msg), 0)
    if n != len(msg):
        raise OSError(ctypes.get_errno(), f"send opcode {opcode:#x} failed")


def wait_complete(opcode, timeout=5.0):
    deadline = time.time() + timeout
    buf = ctypes.create_string_buffer(4096)
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], max(0.1, deadline - time.time()))
        if not r:
            break
        n = libc.recv(fd, buf, 4096, 0)
        if n < 6:
            continue
        ev, _index, plen = struct.unpack("<HHH", buf.raw[:6])
        payload = buf.raw[6 : 6 + plen]
        if ev == MGMT_EV_CMD_COMPLETE and len(payload) >= 3:
            op, status = struct.unpack("<HB", payload[:3])
            if op == opcode:
                return status, payload[3:]
        elif ev == MGMT_EV_CMD_STATUS and len(payload) >= 3:
            op, status = struct.unpack("<HB", payload[:3])
            if op == opcode and status != 0:
                return status, b""
    return None, b""


if not 0x20 <= min_iv <= 0xFFFFFF or not 0x20 <= max_iv <= 0xFFFFFF or min_iv > max_iv:
    print("invalid interval range", flush=True)
    sys.exit(2)

payload = bytes.fromhex(payload_hex)
ad = (bytes([0x02, 0x01, 0x06]) if include_flags else b"") + bytes([1 + 2 + len(payload), 0x16, 0x00, 0x14]) + payload
if len(ad) > 31:
    print(f"AD too long: {len(ad)} > 31", flush=True)
    sys.exit(2)
print(f"AD({len(ad)})={ad.hex()}", flush=True)

inst = 1
removed = False


def remove_instance():
    global removed
    if removed:
        return
    removed = True
    try:
        send_cmd(MGMT_OP_REMOVE_ADVERTISING, CTRL_INDEX, struct.pack("<B", inst))
        st, _data = wait_complete(MGMT_OP_REMOVE_ADVERTISING, 3.0)
        print(f"REMOVE status={st}", flush=True)
    except Exception as e:
        print(f"REMOVE_ERR {e}", flush=True)


def on_signal(signum, frame):
    remove_instance()
    os._exit(128 + signum)


signal.signal(signal.SIGTERM, on_signal)
signal.signal(signal.SIGINT, on_signal)

# flag bit 14: use MinInterval/MaxInterval; no timeout flag -> remove explicitly
flags = 1 << 14
send_cmd(MGMT_OP_ADD_EXT_ADV_PARAMS, CTRL_INDEX, struct.pack("<B I H H I I b", inst, flags, 0, 0, min_iv, max_iv, 0))
st, data = wait_complete(MGMT_OP_ADD_EXT_ADV_PARAMS, 5.0)
print(f"ADD_PARAMS status={st} data={data.hex() if data else '-'}", flush=True)
if st != 0:
    sys.exit(1)

advdata = struct.pack("<BBB", inst, len(ad), 0) + ad
send_cmd(MGMT_OP_ADD_EXT_ADV_DATA, CTRL_INDEX, advdata)
st, data = wait_complete(MGMT_OP_ADD_EXT_ADV_DATA, 5.0)
print(f"ADD_DATA status={st} data={data.hex() if data else '-'}", flush=True)
if st != 0:
    remove_instance()
    sys.exit(1)

try:
    until = time.time() + duration
    while time.time() < until:
        time.sleep(min(0.5, max(0.0, until - time.time())))
finally:
    remove_instance()
print("DONE", flush=True)
