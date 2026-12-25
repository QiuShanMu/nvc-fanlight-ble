# Reverse-engineering notes — how the NVC `0x1400` protocol was recovered

This is the methodology and audit trail behind [protocol.md](protocol.md), not just the result. It may be useful if you are reverse-engineering another BLE remote or checking whether our conclusions are justified.

## 1. Starting point: prove it is BLE advertising, not RF or GATT

- The fan light is an NVC `JJ-NVC 13K-5LED` with a 13-key remote (CR2032). The product spec page mentions 2.4 GHz/GFSK, which only tells you it is a 2.4 GHz radio, not which protocol.
- Passive scanning with macOS CoreBluetooth while pressing remote keys produced unnamed, non-connectable advertisements. `IsConnectable=0`, no device name, no manufacturer data, no connectable GATT service.
- Each key press was visible in `CBAdvertisementDataServiceDataKey`: 9-byte payloads under the 16-bit UUID `0x1400`. Nothing else changed in the advertisement.
- Earlier Linux BlueZ exploration with a normal adapter was useful conceptually but not for capture: BlueZ's cache/deduplication loses burst continuity and scan timing. macOS CoreBluetooth with `AllowDuplicates=true` became the primary capture tool.

## 2. Capture setup and sampling discipline

### 2.1 Scanner parameters

- macOS `CBCentralManager.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])`.
- **`AllowDuplicates=true` is mandatory.** With default `false`, CoreBluetooth coalesces repeated advertisements and misses consecutive burst frames (observed directly: a scan window elapsed with no report until the option was changed).
- Start the scanner ~1 s **before** pressing any key. Fixed line format:
  `+<relative seconds>s id=<prefix> rssi=<dBm> svcData=1400:<18 hex>`
- Filter/parse exactly the UUID `1400` or `00001400-0000-1000-8000-00805f9b34fb`.
- Scanner source is in `tools/scan1400.swift`. Device identifiers are stripped/replaced in the published logs.

### 2.2 Sampling rules learned the hard way

1. Press one key at a time, 2–3 short presses per key, pause 1–2 s between keys, and record the order + timestamps (or spoken annotations aligned with the timeline).
2. Do not test dangerous/ambiguous long presses casually (pairing/clear-code risk), and avoid rapid triple-presses of the light switch. Pairing was left untested.
3. Deduplicate by **first occurrence** while preserving chronological order. Keep the full raw log because repeated frames reveal counter increments.
4. Identify **missed frames** before inventing protocol rules:
   - `b3` jumps of 2 suggest one missed frame in a +1 stream;
   - only the `(0a,00)` second frame of a paired key suggests the first frame was missed;
   - light-toggle sequences ending `ff → 01` are consistent with `+2 mod 256` and a missed `00`.
5. When the spoken key label conflicts with the captured timeline, **trust the bytes/time order** and downgrade the attribution confidence. Two examples from our capture:
   - An early label called `(b2=21, b5=07)` a "colour temperature" key. Later it matched the fan-speed+ sequence exactly, so it was reclassified.
   - Some spoken annotations claimed `b2=04` frames where the log clearly had `b2=0a` second frames followed by `b2=04` first frames; the byte order won.
6. Unknown segments (for example three `(0a,00)` frames around 244–247 s) were kept in `keys.json` as `unknown_adjust` with low attribution confidence rather than forced onto a key.

### 2.3 Sample set

- Early samples: `samples/gatt4.log`, `gatt5.log`, `gatt7.log` → **22** unique payloads (light toggle + colour-temp/adjust frames).
- Full-keyboard capture: `samples/gatt8.log` → 1403 lines, **75** unique payloads.
- Combined and non-overlapping: **97 unique payloads**; each carries a 9-byte Service Data value.

## 3. Decoding the frame structure

Aligning the 97 payloads immediately exposed invariants:

| Byte | Observation |
|---|---|
| `b0..b1` | always `8c 14` |
| `b2` | one of 9 values: `00/02/03/04/05/0a/0c/21/22` — a command family |
| `b3` | varies like a rolling counter mod 256 |
| `b4` | always `01` |
| `b5` | state/function; values depend on `b2` |
| `b6..b7` | always `00 00` |
| `b8` | varies, not obviously linear — the checksum |

Grouping by `(b2, b5)` revealed:

- **Paired frames** for brightness ± and colour temperature ±: `(02/03/04/05, 00)` followed by `(0a, 00)`, each incrementing `b3` by 1. Missing first frames produce only the `0a` frame (b3 gap 2 when the next press comes).
- **Single-frame keys** for fan commands, mode, timer, etc., incrementing `b3` by 1 per press.
- **Light toggle**: `b2=00`, `b5=01` on / `00` off, stepping `b3` by **2** per press and wrapping `ff → 01`.
- **Long press** on brightness + and colour temp +: first frame `(b2,00)`, repeated `(b2,01)` frames each `b3+1`, end frame `(0a,00)`. Fan speed + long press simply repeats `(21,07)` about 2.7 s apart.

## 4. Checksum discovery (and dead ends)

This was the hard part and is documented so others do not repeat the loops.

### 4.1 Stage 1 — 22 samples, a tempting overfit

With only 22 early samples (light toggle + colour temp frames), a formula looked plausible:

```text
F = nib(b0) + nib(b1) + ... + nib(b7)
b8 = F + 0xb3 + 4*bit1(b2 | b3) + button_extra
colour temp +: extra 0x10
```

where `nib(x) = 16*(x>>4) - (x&15)`. It fit the small sample set approximately because `b2` only covered a few values and `b5` was nearly always 0/1. There was not enough variation to expose interactions — it was a low-dimensional overfit.

### 4.2 Stage 2 — full 75-sample set breaks it

After adding full-keyboard samples (`b2=0c/21/22`, `b5=04/06/07/84`, etc.):

- The old formula only explained part of the data.
- A per-`b2`-family fit + template fallback reached only **51/75** with 24 template exceptions. High in-sample hit rate was not a formula.
- We computed residual `D = b8 - oldF - 0xb3 - 4*bit1(b2|b3) mod 256`. `D` was always even, hinting at bit-level interactions; patterns like `2*(b2 & b3 & ~0x02)` and a form `g(b)=16*(b>>3)-b` appeared for specific families.

Dead ends we tried (kept as evidence, not used in the code):

- linear bit-feature models (treating each bit independently);
- CRC8 hypotheses (various polynomials/initials/reflections — no fit);
- nibble lookup tables without byte interactions;
- brute-force quadratic/shift bit-operation features;
- per-`b2` family overfits and template replay.

Lesson: **in-sample hit rate is not evidence**. A valid formula must unify all families, explain counter wrap, and predict new counters.

### 4.3 Breakthrough — fold fields with XOR first

The key change was to stop adding the per-field contributions arithmetically and instead combine the three variable bytes first:

```text
X = b2 ^ b3 ^ b5
nib(x) = 16*(x>>4) - (x&15)        (mod 256)
bit1(x) = (x>>1) & 1
b8 = nib(b0)+nib(b1)+nib(b4)+nib(b6)+nib(b7) + nib(X) + 0xb3 + 4*bit1(X)  (mod 256)
```

With the fixed header this simplifies to:

```text
b8 = (0x7f + nib(X) + 0xb3 + 4*bit1(X)) mod 256
```

- `0xb3` is a constant (179), not field `b3`.
- The old “colour temp + adds 0x10” term was an artifact of fitting; no per-key constants are needed.
- Why the old formula failed: it effectively used `nib(b2)+nib(b3)+nib(b5)` and `bit1(b2|b3)` instead of a single `nib(X)` / `bit1(X)`. Since `nib` and `bit1` are not linear over integer addition, agreement on a few combinations is coincidence.

Regression checks:

- 97/97 unique payloads match;
- 97/97 `encode → decode` round-trips pass;
- 5888/5888 synthetic frames (23 observed `(b2,b5)` pairs × 256 counters) pass;
- counterexample: `b2=00, b3=0x17, b5=01` (`X=0x16`) — old formula gives `b8=0x3e` (wrong), unified gives `0x40`.

### 4.4 Hardware validation

On 2026-12-24, using a fresh counter observed from the remote:

- Unified-formula frame with `b3=0x15, b5=00` switched the lamp off, verified by camera brightness.
- Valid on-frame `8c1400170101000040` switched it back on.
- Corrupting `b8` to `6b` (XOR `0x55`) produced no reaction, proving the lamp checks `b8` rather than ignoring it.

This distinction matters: passing offline samples is necessary but not sufficient; the device accepting valid frames and rejecting corrupted ones is the independent confirmation.

## 5. Building a transmitter

### 5.1 What did not work

- **macOS CoreBluetooth peripheral mode** cannot advertise custom Service Data (`CBAdvertisementDataServiceDataKey` is not supported for advertising on macOS); Mac is only a scanner here.
- **BlueZ D-Bus `LEAdvertisingManager1`** accepted `MinInterval`/`MaxInterval` but silently ignored them (BlueZ 5.64 on the test host); effective rate was ~0.5–1 Hz. Ten concurrent instances still only gave a handful of advertisements within 4 s; the lamp did not react when the physical remote bursts at ~20–30 ms intervals.

### 5.2 What worked: Linux kernel mgmt extended advertising

`tools/mgmt_ext_adv.py` talks to the kernel mgmt socket directly:

- `MGMT_OP_ADD_EXT_ADV_PARAMS (0x0054)`, flags `1<<14` to honor intervals, `min=0x20, max=0x28` (units 0.625 ms → 20–25 ms).
- `MGMT_OP_ADD_EXT_ADV_DATA (0x0055)`: AD data `02 01 06 0c 16 00 14 <payload>`.
- `MGMT_OP_REMOVE_ADVERTISING (0x003F)` always runs in `finally`; `SIGINT`/`SIGTERM` also clean up.
- Run as root / with HCI mgmt access. The Home Assistant container version uses `ctypes.CDLL(None)` because the HA Alpine/musl image has no `libc.so.6`.
- Per-frame broadcast duration in the HA integration defaults to 0.8 s; 0.5–1.5 s worked in tests, while the standalone script can hold a frame for several seconds.

### 5.3 Clock/counter reality

- The remote and any transmitter share the lamp's acceptance rule: only newer counters work. HA stores `last_counter`; after using the physical remote or another transmitter, the stored counter is stale and frames are ignored until re-synced.
- Testing `sync` showed that a later counter (e.g. 0x72 / 114) resumed control after an earlier failure with stale counters — a useful diagnostic: if your lamp ignores a correctly encoded frame, check counter freshness first.
- **Same-adapter self-listen limitation:** a controller does not report advertisements it transmitted itself. We could not verify the passive listener by broadcasting from the same hci0. The listener code is unit-tested and is useful for a physical remote / independent transmitter on a second radio; end-to-end RF verification requires that setup.
- The integration filters echoes using recently-sent payload hex + a TTL, but real self-echo behavior could not be exercised on a single adapter.

## 6. What remains open / risky

- No absolute state readback from the lamp: HA state is optimistic plus any observed physical-remote frame. Wall-switch power cuts, the lamp's own buttons, or remote use while HA is offline cause divergence.
- Mode `b5=02/00/01` → cold/neutral/warm mapping is inferred from press order (medium confidence).
- Natural wind `(21,04)` and reverse `(21,84)` absolute/toggle semantics are unknown.
- Long-press timing/counts beyond the three observed keys are unknown; pairing long-press is untested.
- The 244–247 s three-frame `(0a,00)` segment in the capture could not be attributed to a specific key.
- Other hardware revisions or even same-model batches could use different firmware. Verify before relying on this for anything important.
- Only one retail unit was tested; no vendor documentation or app was decompiled. This is black-box passive observation.

## 7. Reusable checklist for the next BLE device

1. **Scan first; do not assume protocol.** Confirm connectionless vs connectable, AD structure, UUIDs, names/manufacturer data, and whether GATT exists.
2. **Use the right scan flags.** macOS requires `AllowDuplicates=true`; start scanning before pressing keys; keep raw logs with consistent timestamps.
3. **Discipline beats volume.** One key at a time, a few presses, pauses, recorded ordering/annotations aligned with timestamps.
4. **Deduplicate by first occurrence; keep chronology.** Use counter gaps, missing paired frames, and time spacing to separate missed frames from real protocol quirks.
5. **Separate observed bytes from spoken labels.** Conflicts go to the log; unknown segments get low confidence.
6. **Find invariants, then groups, then steps.** Fixed header/zeros, command families, per-key frame sequences, counter wrap rules.
7. **Treat per-family fitted checksums as guilty until proven unified.** Examine residuals, even/odd patterns, bit interactions; record dead ends (linear, CRC, lookup, brute-force) so the next person does not repeat them.
8. **Test the formula on device.** Valid frame works, corrupted checksum is rejected, arbitrary counters behave; record exact hex.
9. **Check transmitter radio behavior early.** D-Bus vs kernel mgmt; interval matters. Plan for root/mgmt permissions.
10. **Don't fight the single-radio self-listen limit.** Use a physical remote or independent transmitter for listener verification.
11. **Write down what is unverified.** Natural wind/reverse, mode colour mapping, long-press timing, pairing, wall-switch state, firmware variants. An honest boundary makes the work reproducible.
