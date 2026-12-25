# nvc-fanlight-ble

Reverse-engineered BLE advertising protocol, offline codec, Linux transmitter, and Home Assistant integration for the **NVC (雷士) `JJ-NVC 13K-5LED`** ceiling fan light and its 13-key BLE remote.

> Status: experimental / community reverse-engineering. Verified against **one retail unit** on 2026-12-24 (including real lamp reactions). Other revisions or similar-looking models may differ.
>
> This is **not** LampSmart Pro / FanLamp Pro / ZhiJia. See [Relationship to other BLE fan-light protocols](#relationship-to-other-ble-fan-light-protocols).

中文说明见 [README.zh-CN.md](README.zh-CN.md)。详细协议与逆向过程见 [docs/](docs/)。

## What is in this repository

| Path | Purpose |
|---|---|
| [`codec.py`](codec.py) | Pure-offline decoder/encoder CLI and library (checksum, actions, arbitrary counter, selftest) |
| [`keys.json`](keys.json) | Machine-readable key map + 75 annotated capture samples + checksum rules |
| [`samples/`](samples/) | 4 sanitized passive-scan logs (97 unique payloads; device IDs removed) |
| [`tools/scan1400.swift`](tools/scan1400.swift) | macOS CoreBluetooth scanner (`AllowDuplicates=true`) filtering ServiceData UUID `0x1400` |
| [`tools/mgmt_ext_adv.py`](tools/mgmt_ext_adv.py) | Linux kernel `mgmt` extended-advertising transmitter (~20–25 ms interval; needs root) |
| [`custom_components/nvc_fanlight/`](custom_components/nvc_fanlight/) | Home Assistant local custom integration (13 entities + `press`/`sync` services) |
| [`docs/protocol.md`](docs/protocol.md) | Protocol specification (English) |
| [`docs/protocol.zh-CN.md`](docs/protocol.zh-CN.md) | Protocol specification (中文) |
| [`docs/home-assistant.md`](docs/home-assistant.md) | Home Assistant integration details (entities, services, counter/echo rules, limits) |
| [`docs/reverse-engineering.md`](docs/reverse-engineering.md) | How the frame structure and checksum were recovered (English) |
| [`docs/reverse-engineering.zh-CN.md`](docs/reverse-engineering.zh-CN.md) | 探测、采样、解码与公式发现过程（中文） |
| [`docs/related-projects.md`](docs/related-projects.md) | Community projects and protocol comparison |
| [`tests/`](tests/) | 58 stdlib unit tests for the Home Assistant integration logic |

## Protocol in one minute

The physical remote sends **connectionless BLE advertisements** (`IsConnectable=0`) with no name and no GATT service. The 9-byte payload is carried as **Service Data under 16-bit UUID `0x1400`** (`00001400-0000-1000-8000-00805f9b34fb`).

```text
byte  0   1   2       3        4    5          6   7   8
    8c  14 |  family  counter | 01 | function | 00  00 | checksum
```

Checksum (matches **97/97** captured payloads, and confirmed on hardware by rejecting a corrupted frame):

```python
def nib(x):  return (16 * (x >> 4) - (x & 15)) & 0xFF   # mod 256
def bit1(x): return (x >> 1) & 1

X  = b2 ^ b3 ^ b5
b8 = (nib(b0) + nib(b1) + nib(b4) + nib(b6) + nib(b7)
      + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
# with the fixed header (8c 14 01 00 00) this simplifies to:
# b8 = (0x7f + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
```

`0xb3` here is the constant `179`, **not** field `b3`.

| Key | Short press frames `(b2, b5)` | Counter `b3` step |
|---|---|---|
| Light on / off (toggle) | `(00, 01)` on / `(00, 00)` off | +2 per press (wraps mod 256; `ff → 01` observed) |
| Brightness + | `(02, 00)` + `(0a, 00)` | +1 per frame (+2 per press) |
| Brightness − | `(03, 00)` + `(0a, 00)` | +1 per frame |
| Colour temp + (cooler) | `(04, 00)` + `(0a, 00)` | +1 per frame |
| Colour temp − (warmer) | `(05, 00)` + `(0a, 00)` | +1 per frame |
| Mode | `(0c, 02)` cold-white / `(0c, 00)` neutral / `(0c, 01)` warm | +1 |
| Fan on / off | `(21, 00)` on / `(21, 05)` off | +1 |
| Fan speed + | `(21, 07)` | +1 (long press repeats `(21, 07)`, ~2.7 s apart observed) |
| Fan speed − | `(21, 06)` | +1 |
| Natural wind | `(21, 04)` | +1 (frame observed; toggle vs. level semantics unverified) |
| Reverse | `(21, 84)` | +1 (frame observed; toggle vs. state semantics unverified) |
| Timer | `(22, 02/03/04/08/00)` = 1 h / 2 h / 4 h / 8 h / cancel | +1 |
| Wi-Fi pairing | no `0x1400` frame observed for a short press; long press not tested | — |

Long press was observed only for **brightness +**, **colour temp +** (`(b2,00)` first frame → repeated `(b2,01)` → `(0a,00)` end frame), and **fan speed +** (repeated `(21,07)`). Long-press behaviour of other keys is untested.

The frontend labels “cold/warm” map to colour temperature: **colour temp +** = higher CCT / cooler white, **colour temp −** = lower CCT / warmer. Fan `b5=00` = on, `0x05` = off. Mode `cold/neutral/warm` mapping is medium confidence (inferred from press order, not individually verified visually).

See [docs/protocol.md](docs/protocol.md) for full details and evidence boundaries.

## Offline codec

Requires only Python 3.9+ (standard library).

```bash
# Verify all 97 samples, checksum rules, round-trips and synthetic counter grid
python3 codec.py selftest

# Decode a payload
python3 codec.py decode 8c1400170101000040

# Encode a single frame
python3 codec.py encode --b2 0x00 --b3 0x17 --b5 0x01   # b8 = 0x40

# Encode a key action starting from a counter value
python3 codec.py action brightness_plus --counter 0xb1 --presses 3
python3 codec.py action color_temp_minus --counter 0xd9 --presses 2
python3 codec.py action fan_toggle --counter 0x17 --state on

# Regenerate keys.json
python3 codec.py keys > keys.json
```

Expected selftest summary: 97/97 samples and encode→decode round-trips, 19/19 counter-sequence assertions, 5888/5888 synthetic grid frames, `PASS`.

### Counter freshness matters

The lamp appears to accept only **fresh** rolling counters; frames with an older `b3` are ignored. Every physical remote press advances the remote's counter. Before sending, observe the remote's latest `b3` (see below) and start above it. With the tested setup, the lamp accepted our frames at `b3=0x15/0x17` etc. after syncing to the physical remote's counter.

## Capturing the remote with macOS

`tools/scan1400.swift` is a small CoreBluetooth scanner. `CBCentralManagerScanOptionAllowDuplicatesKey: true` is important: without it CoreBluetooth coalesces repeated advertisements and misses burst frames. Start the scan before pressing a key on the physical remote.

```bash
swiftc -O tools/scan1400.swift -o /tmp/scan1400
/tmp/scan1400 30 | tee /tmp/gatt-scan.log
# then press remote keys one by one
```

Output lines look like:

```text
+ 26.2s id=00000000 rssi=-46 svcData=1400:8c1402b101000000e3
```

This scanner only reads BLE advertisements; it does not connect or transmit. On Linux, `tools/probe`-style passive scanning with BlueZ works too, but the raw capture logs in this repo came from macOS.

### Sample archive

- `samples/gatt4.log`, `gatt5.log`, `gatt7.log`: early light-switch/color-temp samples — 22 unique payloads.
- `samples/gatt8.log`: 13-key capture — 1403 lines, 75 unique payloads.
- Total: **97 unique payloads**, all checksum-verified. BLE device IDs in the logs were replaced with `00000000`; timestamps are relative to scan start and RSSI is preserved. The old-format logs (`gatt4/5/7`) were normalized to keep only `0x1400` frames from the fan-light remote — unrelated BLE devices seen during scanning and platform-specific peripheral identifiers/timestamps were removed. No raw scan logs are distributed.

## Transmitting from Linux (raw kernel mgmt extended advertising)

On our test host (Intel AX200, BlueZ 5.64, Linux 5.15), **BlueZ's normal D-Bus advertising was too slow**: `MinInterval`/`MaxInterval` on `LEAdvertisingManager1` were silently ignored, yielding roughly 0.5 Hz, and the lamp did not respond. The remote emits bursts at roughly 20–30 ms interval.

`tools/mgmt_ext_adv.py` uses the kernel Bluetooth `mgmt` control channel directly:

- `MGMT_OP_ADD_EXT_ADV_PARAMS (0x0054)` with flags `1 << 14` and interval `0x20/0x28` (= 20/25 ms in 0.625 ms units)
- `MGMT_OP_ADD_EXT_ADV_DATA (0x0055)` with AD data `02 01 06 0c 16 00 14 <9-byte payload>`
- always sends `MGMT_OP_REMOVE_ADVERTISING (0x003F)` in `finally`

```bash
# Requires root / CAP_NET_ADMIN on the Bluetooth host
sudo python3 tools/mgmt_ext_adv.py 8c1400170101000040 4 0x20 0x28 1
# args: payload_hex duration_s min_interval max_interval include_flags
```

Tips and caveats:

- The tested Home Assistant container ran the sender inside its HA-associated environment using `ctypes.CDLL(None)`; the standalone script uses `ctypes.CDLL("libc.so.6")`. On musl/Alpine use `CDLL(None)` (as the HA integration does).
- Default per-frame broadcast duration in the HA integration is 0.8 s; 0.5–1.5 s worked in tests, but timing can vary by adapter/firmware. Use a longer duration if a command seems unreliable.
- No spoofing of the original remote's BLE address is required in our tests; payload header + valid checksum + fresh counter were sufficient.
- **One adapter cannot receive its own advertisements.** This is a controller/stack limitation, not a code bug. Therefore you cannot verify a listener by transmitting from the same hci0. Use the physical remote (or a separate BLE transmitter) while another adapter listens.
- Only tested on Linux with the mgmt interface above; macOS CoreBluetooth cannot transmit custom ServiceData advertisements, Windows is untested.

## Home Assistant integration

`custom_components/nvc_fanlight` is a local custom integration tested with Home Assistant `2026.12.3`. It does not require HACS.

Install (manual):

1. Copy [`custom_components/nvc_fanlight/`](custom_components/nvc_fanlight/) into your HA config directory (`/config/custom_components/nvc_fanlight/`).
2. Add the following to `configuration.yaml` (or add **NVC Fanlight** via Settings → Devices & Services):

   ```yaml
   nvc_fanlight:
   ```

3. Restart Home Assistant. The integration creates a device “雷士风扇灯” with **13 entities**:
   - 1 `light` (on/off toggle)
   - 1 `fan` (on/off)
   - 9 `button`s: brightness ±, cooler, warmer, fan speed ±, natural wind, reverse, cancel timer
   - 2 `select`s: timer (off / 1 h / 2 h / 4 h / 8 h) and mode (cold / neutral / warm)
4. The first command needs the lamp's current counter. Either sync from a physical remote press (the integration listens passively for `0x1400` broadcasts) or call the `nvc_fanlight.sync` service with the last observed counter:

   ```yaml
   action: nvc_fanlight.sync
   data:
     counter: 0xb4        # last observed/consumed b3 value
     light_on: true       # optional
     fan_on: true         # optional
   ```

5. The integration also exposes `nvc_fanlight.press` for all key actions (including long press for the three supported keys):

   ```yaml
   action: nvc_fanlight.press
   data:
     action: brightness_plus
     presses: 2
   ```

   ```yaml
   action: nvc_fanlight.press
   data:
     action: fan_speed_plus
     long: true
     long_repeat: 2
   ```

Important requirements and limits:

- **Sending requires access to the Linux Bluetooth `mgmt` control channel.** On our test setup the HA container had host networking and privileged access. Depending on your installation, you may need `privileged: true` / `CAP_NET_ADMIN`, or run HA on the host network. If you cannot open the mgmt channel, use an ESP32/independent Linux host as the transmitter instead.
- **State is optimistic.** The lamp and fan have no state readback. The integration tracks what it sent and accepts incoming `0x1400` broadcasts from a physical remote, but wall-switch power cuts, the lamp's own buttons, or remote actions during HA downtime can make HA state diverge. Use `nvc_fanlight.sync` to re-align.
- **Physical-remote listener is unit-tested but was not verified end-to-end on our single-adapter HA host** (same-adapter self-listen limitation above). Please report results on your hardware.
- Pairing (`wifi_pair`) is not exposed as an entity; do not trigger pairing unintentionally.
- Long press is only implemented for the observed keys (brightness +, colour temp +, fan speed +). Other long-press actions are rejected.
- Mode cold/neutral/warm mapping and natural wind/reverse state semantics remain unverified as noted above.

Run the integration's tests locally (pure stdlib, no HA install needed):

```bash
python3 -m unittest discover -s tests -v   # 58 tests
python3 -m py_compile custom_components/nvc_fanlight/*.py tests/*.py
```

## Reverse-engineering notes

The methodology, failed hypotheses (per-family fitted checksum formulas, CRC/linear/lookup-table attempts), the residual analysis that led to `X = b2 ^ b3 ^ b5`, the capture discipline, and a reusable checklist for the next BLE device are written up in [docs/reverse-engineering.md](docs/reverse-engineering.md) (English) and [docs/reverse-engineering.zh-CN.md](docs/reverse-engineering.zh-CN.md) (中文). The historical per-family formula is intentionally documented as a dead end, not used by `codec.py`.

## Relationship to other BLE fan-light protocols

This project is for a **different protocol** from the well-known Chinese BLE fan-light ecosystems:

- **LampSmart Pro** (V1/V3): 31-byte encrypted/advertised frames, multiple service UUIDs, XOR/CRC/AES signature.
- **FanLamp Pro** (V1/V2/V3): Manufacturer Data `0x5556` and/or Service Data `0x08F0` (24-byte encrypted body, 31-byte legacy advertising, AES/CRC).
- **ZhiJia / ZhiGuang / ZhiMei / ApplianceSmart** and related remote variants.

Our NVC `JJ-NVC 13K-5LED` remote advertises **only a 9-byte payload under Service Data UUID `0x1400`**, with a simple nibble/XOR checksum and no AES or CRC. If your fan-light remote is paired with LampSmart Pro or FanLamp Pro, use one of the existing projects instead:

- [NicoIIT/ha-ble-adv](https://github.com/NicoIIT/ha-ble-adv) — Home Assistant BLE ADV integration for LampSmart Pro / FanLamp Pro / ZhiJia and many variants
- [NicoIIT/esphome-components](https://github.com/NicoIIT/esphome-components) — ESPHome BLE ADV controllers
- [zt8989/esphome-lampsmart-pro](https://github.com/zt8989/esphome-lampsmart-pro)
- [rafavg77/fanlamp-ble-control](https://github.com/rafavg77/fanlamp-ble-control) — Linux sniffer + btmgmt + ESPHome example for FanLamp Pro V2
- [yacko1975/FanLampPro](https://github.com/yacko1975/FanLampPro)
- [AuroraRAS/LampSmartOpen](https://github.com/AuroraRAS/LampSmartOpen)

See [docs/related-projects.md](docs/related-projects.md) for a comparison table and why this repository is kept separate.

## Contributing

Issues and pull requests are welcome — especially captures from other NVC fan-light models or firmware revisions, listener results from a two-adapter/ESP32 setup, and corrections to the medium-confidence mappings. Please **remove BLE device IDs, personal network details, and any credentials** before posting logs. This is an unofficial hobby project, not vendor support.

## Legal, safety, and disclosure

- For personal interoperability on devices you own. Follow local radio regulations for BLE advertising and electrical safety rules if you modify hardware.
- Not affiliated with, endorsed by, or supported by NVC 雷士 or Xiaomi. Product names are used for identification only.
- No warranty; use at your own risk. The protocol was inferred from passive over-the-air captures of a single unit and may vary across hardware revisions/firmware. Verify with your own device before relying on it.
- No credentials, private network details, or personal data are included. Sample logs have device IDs removed. Please do the same when contributing captures.

## License

MIT — see [LICENSE](LICENSE).
