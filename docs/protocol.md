# Protocol specification — NVC JJ-NVC 13K-5LED fan light (BLE `0x1400`)

- Device: NVC (雷士) `JJ-NVC 13K-5LED` ceiling fan light with a 13-key battery remote (CR2032)
- Observation date: 2026-12-24
- Status: reverse-engineered from passive BLE advertisements; verified on one retail unit. Details may vary by hardware/firmware revision.

This document is the concise reference. For how the fields and checksum were found, including failed hypotheses and sampling discipline, see [reverse-engineering.md](reverse-engineering.md) (English) or [reverse-engineering.zh-CN.md](reverse-engineering.zh-CN.md) (中文).

## 1. Radio and advertising format

- The remote emits **connectionless BLE advertising** frames (`IsConnectable = 0`). No device name, manufacturer data, or connectable GATT service was observed.
- The command payload is carried in **Service Data** for 16-bit UUID `0x1400` (`00001400-0000-1000-8000-00805f9b34fb`).
- Payload length is exactly **9 bytes**. The advertising AD structures observed look like:

  ```text
  Flags AD:        02 01 06
  Service Data AD: 0c 16 00 14 <9-byte payload>
  ```

  (`0x16` = Service Data 16-bit UUID, `00 14` = UUID `0x1400` little-endian, length `0x0c` = 1 type + 2 UUID + 9 payload.)
- The end-user spec sheet for the remote mentions 2400–2483.5 MHz, GFSK, 6 dBm. In practice it behaves like a short-burst BLE advertiser repeating frames during a press at roughly 20–30 ms intervals (observed ~40–50 Hz bursts).
- No link-layer address spoofing was needed for our transmitted frames to be accepted.

## 2. Frame layout

```text
index:   0    1    2        3         4    5          6    7    8
      0x8c 0x14 | b2     | b3      | 0x01 | b5      | 0x00 0x00 | b8
       fixed   | family | counter | fixed| function|  fixed     | checksum
```

| Byte | Observed | Meaning |
|---|---|---|
| `b0..b1` | always `8c 14` | fixed header |
| `b2` | `00/02/03/04/05/0a/0c/21/22` | command family |
| `b3` | any byte | rolling counter, mod 256 |
| `b4` | always `01` | fixed |
| `b5` | varies with `b2` | function / state / parameter |
| `b6..b7` | always `00 00` | fixed (zero in all 97 captured payloads) |
| `b8` | changes with frame | checksum, see §4 |

## 3. Key table and counter behaviour

Short press:

| Key | Frames `(b2, b5)` in order | `b3` per frame |
|---|---|---|
| Light toggle (on) | `(00, 01)` single frame | +2 per press |
| Light toggle (off) | `(00, 00)` single frame | +2 per press |
| Brightness + | `(02, 00)` then `(0a, 00)` | +1 per frame (+2/press) |
| Brightness − | `(03, 00)` then `(0a, 00)` | +1 per frame |
| Colour temp + (cooler white) | `(04, 00)` then `(0a, 00)` | +1 per frame |
| Colour temp − (warmer) | `(05, 00)` then `(0a, 00)` | +1 per frame |
| Mode | `(0c, 02)` cold-white / `(0c, 00)` neutral / `(0c, 01)` warm | +1 |
| Fan on | `(21, 00)` | +1 |
| Fan off | `(21, 05)` | +1 |
| Fan speed + | `(21, 07)` single frame | +1 |
| Fan speed − | `(21, 06)` single frame | +1 |
| Natural wind | `(21, 04)` single frame | +1 |
| Reverse | `(21, 84)` single frame | +1 |
| Timer | `(22, 02)` 1 h, `(22, 03)` 2 h, `(22, 04)` 4 h, `(22, 08)` 8 h, `(22, 00)` cancel | +1 |
| Wi-Fi pair | no `0x1400` frame observed for a short press | — |

Notes:

- “Paired” keys (`b2=02/03/04/05` for brightness/colour temp) send **two frames**: the key-family frame with `b5=00`, then a common adjustment frame `(b2=0a, b5=00)`. Both increment `b3` by 1.
- Light toggle sends one frame whose counter **advances by 2** per press. The observed sequence `... ff → 01 → 03 ...` (wrapping mod 256) matched +2 steps, with `00` skipped due to capture loss.
- Fan `b5=00` = on and `0x05` = off was confirmed on hardware (fan blades stopped/started) on 2026-12-24.
- Colour temp + raises CCT / produces cooler white; colour temp − lowers CCT / warmer. Both directions were visually confirmed on 2026-12-24.
- Mode `b5` values `02 / 00 / 01` mapped to cold-white / neutral / warm from the order of presses and user description; this mapping is **medium confidence** and was not individually confirmed by measuring colour or via a photo per mode.
- Natural wind `(21, 04)` and reverse `(21, 84)` frames are observed and checksum-valid, but whether they are toggles, absolute states, or selectable levels is not yet confirmed.
- A short press of the pairing key produced no `0x1400` frames in the capture. Long press was intentionally not tested (some remotes enter pairing/breathing mode or clear pairing); do not experiment unless you understand the risk.

### Long press (only three keys observed)

| Key | Observed sequence | Notes |
|---|---|---|
| Brightness + | `(02, 00)` → one or more `(02, 01)` → `(0a, 00)` | each frame `b3 +1`; repeat count/duration not systematically measured |
| Colour temp + | `(04, 00)` → one or more `(04, 01)` → `(0a, 00)` | same structure |
| Fan speed + | repeated `(21, 07)` frames | observed ~2.7 s apart; no `b5=01` marker and no `0a` end frame in the sample |

Long-press sequences for other keys are unknown. Do not assume the brightness/colour pattern applies universally.

## 4. Checksum

For any 9-byte payload with the observed header (`b0..b1 = 8c 14`, `b4 = 01`, `b6..b7 = 00 00`):

```python
def nib(x):  return (16 * (x >> 4) - (x & 15)) & 0xFF   # mod 256
def bit1(x): return (x >> 1) & 1

X  = b2 ^ b3 ^ b5
b8 = (nib(b0) + nib(b1) + nib(b4) + nib(b6) + nib(b7)
      + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
# fixed-header simplification:
b8 = (0x7f + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
```

Important details:

- `0xb3` in the formula is the **constant 179**, not the value of field `b3`. Field `b3` enters the checksum through `X = b2 ^ b3 ^ b5`.
- `nib()` is linear in bit weights modulo 256 (high nibble × 16 minus low nibble); it is not a CRC or table lookup.
- Evidence:
  - 97/97 unique captured payloads match this formula, including the early 22 switch/adjust samples and 75 full-keyboard samples.
  - 97/97 `encode → decode` round-trips pass.
  - A 5888-frame synthetic grid (23 observed `(b2, b5)` pairs × all 256 values of `b3`) is self-consistent.
  - Hardware cross-check on 2026-12-24: valid frames with fresh counters turned the lamp off/on; intentionally corrupting `b8` (e.g. `8c140017010100006b`, where `b8 XOR 0x55` from the valid `8c1400170101000040`) caused no reaction, confirming the lamp verifies `b8`.
- Historical note: an earlier, smaller 22-sample set appeared to fit a per-family formula with `F = Σ nib(b0..b7)` and extra terms (`button_extra = 0x10` for colour temp +, etc.). That was an overfit; it fails on full-keyboard combinations. Only the unified formula above is implemented. See [reverse-engineering.md](reverse-engineering.md) for the failure analysis.

## 5. Counter and freshness rules

- `b3` is a rolling 8-bit counter (`mod 256`); any byte value `0x00..0xff` can be encoded with the unified checksum.
- Every physical remote press advances the remote's counter (`+2` for light toggle, `+2` across the two frames of paired keys, `+1` for single-frame keys).
- The lamp/controller only reacts to **fresh** frames with a newer counter than the last accepted one. If the physical remote is used again, your transmitter's stored counter becomes stale and frames are ignored until re-synced to the remote's latest `b3`.
- In the observed capture, the counter wraps naturally at 256 (e.g. light toggle `0xff → 0x01`; paired frames continue across wrap).
- Our decoder/encoder accepts any `b3` byte and computes `b8`; when reading a new physical remote capture, record the newest observed `b3` before transmitting.

## 6. Transmitting

- **BLE radio timing matters.** Sending through BlueZ's D-Bus API on the test host produced ~0.5 Hz advertisements and the lamp ignored them. Kernel `mgmt` extended advertising at 20–25 ms intervals triggered the lamp reliably. Default per-frame duration in the HA integration is 0.8 s; 0.5–1.5 s worked on the test host. See `tools/mgmt_ext_adv.py`.
- **Privileges:** sending via mgmt requires access to the HCI mgmt socket (root or `CAP_NET_ADMIN`; in the tested HA setup, the container had host networking and privileged mode).
- **No BLE address spoofing required** in our tests: a normal adapter address plus correct 9-byte payload was accepted.
- **One adapter cannot listen to its own advertisements.** Do not try to verify a receive/listener path by transmitting and listening on the same hci0: the controller does not report self-transmitted advertisements. Use the physical remote (or a second BLE transmitter) while another adapter listens.
- `tools/scan1400.swift` shows the macOS receive side. The passive listener in the HA integration filters the `0x1400` Service Data UUID and applies the same frame/checksum checks; it has unit tests, but end-to-end verification with a physical remote on a single-adapter host was not possible. If your setup has two adapters or a remote, please report whether remote presses sync the counter.

## 7. What is verified vs. unknown

| Item | Status |
|---|---|
| Frame header/field layout, 9 bytes, UUID `0x1400` | Observed in 97 unique payloads |
| Checksum formula | 97/97 + hardware accept/reject tests |
| Light on/off, brightness ±, colour temp ± definitions | Frames observed; on/off and colour directions confirmed on hardware |
| Fan on/off (`b5=00/05`) | Confirmed on hardware |
| Light toggle `b3 +2` and wrap | Observed in captures; `ff→01→03` sequence with a missed `00` |
| Fan speed ±, timer values, mode value ordering | Frames observed; semantic mapping from key sequence, mode colour mapping medium confidence |
| Natural wind / reverse special modes | Frames observed (checksum-valid); state/toggle semantics unknown |
| Wi-Fi pairing | Short press produced no `0x1400` frame; long press untested |
| Long press repeat timing/counts | Only brightness+, colour temp+, fan speed+ observed; fan speed+ ~2.7 s between repeats |
| Home Assistant listener with physical remote | Logic unit-tested; not verified end-to-end on a single-adapter host |
| Other hardware revisions/firmware | Unknown; verify your own device |

## 8. Evidence files

- `samples/gatt8.log` — 1403-line full-keyboard capture (75 unique payloads); device IDs replaced with `00000000`.
- `samples/gatt4.log`, `gatt5.log`, `gatt7.log` — 22 earlier switch/colour-temp payloads.
- `keys.json` — 14 key entries (13 physical keys plus one unattributed adjust segment) with 75 annotated frames, confidence notes, and the unified checksum rule.
- `codec.py selftest` — checksums, 97/97 round-trips, counter sequences, synthetic grid, and the hardware-verified frame assertion.
- `tests/` — 58 Home Assistant integration logic tests.
