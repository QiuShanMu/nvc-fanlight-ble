# Related projects and protocol comparison

Checked on 2026-12-25 via public GitHub/GitHub API. There are several mature projects for Chinese BLE ceiling fan lights, but as of that check none appeared to cover the **NVC `JJ-NVC 13K-5LED` 9-byte `0x1400` protocol** documented here. (The main branches of `NicoIIT/ha-ble-adv` and `NicoIIT/esphome-components` were downloaded and searched for `0x1400`/`00001400`/NVC/雷士 and contained no matches. That does not prove no other revision exists, only that it was not found in the checked snapshots.)

## Community projects

| Project | Focus / protocol | Hardware / integration | Notes |
|---|---|---|---|
| [NicoIIT/ha-ble-adv](https://github.com/NicoIIT/ha-ble-adv) | Home Assistant integration for LampSmart Pro (v1/v2/v3), FanLamp Pro (v1/v2/v3), ZhiJia, ZhiGuang, ZhiMei, ApplianceSmart and remote variants | HA custom integration / BLE proxy | MIT; ~284 stars at check; most complete codec collection for those ecosystems |
| [NicoIIT/esphome-components](https://github.com/NicoIIT/esphome-components) | ESPHome components for BLE ADV lights/fans (same protocol family) | ESP32 (ESPHome) | MIT; ~25 stars |
| [zt8989/esphome-lampsmart-pro](https://github.com/zt8989/esphome-lampsmart-pro) | LampSmart Pro | ESP32 (ESPHome) | MIT; ~18 stars |
| [rafavg77/fanlamp-ble-control](https://github.com/rafavg77/fanlamp-ble-control) | FanLamp Pro V2 `0x08F0` 24-byte payload + `0x5556` manufacturer data; Linux BLE sniffer, AES-128-ECB/CRC16 codec, `btmgmt` transmitter, ESPHome proxy example | Linux + ESP32 | MIT; structurally similar project (sniffer + codec + raw transmitter) but a different protocol (encrypted 24-byte FanLamp V2, not our 9-byte `0x1400`) |
| [yacko1975/FanLampPro](https://github.com/yacko1975/FanLampPro) | FanLamp Pro reverse engineering | Notes / tools | Checked snapshot had no declared license |
| [AuroraRAS/LampSmartOpen](https://github.com/AuroraRAS/LampSmartOpen) | Open implementation of LampSmart Pro | App / code | Different protocol |
| [katriyda/lampsmart-pro-remote](https://github.com/katriyda/lampsmart-pro-remote) | Flutter remote app for LampSmart Pro | App | Different protocol |
| [Nasuhii/flipper-lampsmart-pro](https://github.com/Nasuhii/flipper-lampsmart-pro) | Connectionless BLE V3 (AES-128-ECB + XBOXES) for Flipper Zero | Flipper Zero | Different protocol |
| [mbronk/ble_adv_controller](https://github.com/mbronk/ble_adv_controller) | ESPHome custom components (older fork/lineage) | ESP32 | MIT; superseded/overlapped by NicoIIT's work |
| **This project (`nvc-fanlight-ble`)** | NVC `JJ-NVC 13K-5LED` BLE Service Data `0x1400`, **9-byte payload**, nibble/XOR checksum, no AES/CRC | macOS scanner, Linux kernel mgmt transmitter, offline codec, HA custom integration | MIT; verified against one retail unit (2026-12-24) |

## Why the protocols are not interchangeable

| | NVC `0x1400` (this repo) | FanLamp Pro V2/V3 | LampSmart Pro V1/V3 |
|---|---|---|---|
| Advertising transport | Service Data, 16-bit UUID `0x1400` | Service Data `0x08F0` (24-byte body) and/or Manufacturer Data `0x5556` | Multiple 16-bit service UUIDs |
| Frame size / structure | 9 bytes: `8c 14 / b2 / b3 / 01 / b5 / 00 00 / b8` | 24-byte encrypted body (plus 4-byte AD framing = 31-byte legacy adv), whitened + CRC16 + AES signature | 31-byte frames with XOR/CRC/AES signature |
| Counter | Plain `b3` rolling counter; light toggle steps +2 | `tx_count` inside plaintext before encryption | Inside encrypted frame |
| Integrity | Custom nibble/XOR formula; no crypto | CRC16-CCITT + AES-128-ECB signature | CRC + AES-128 |
| Pairing / device ID | None observed; link address irrelevant in tests | Paired 32-bit device ID / forced ID | Varies |
| BLE address spoofing | Not required in tests | Not required for app-style broadcast; remote variants vary | Varies |
| HA path | Local custom integration in this repo | `ha-ble-adv` or ESPHome | `ha-ble-adv` or ESPHome |

If your remote advertises `0x08F0`/`0x5556` or 31-byte frames, this repo will not decode it; use the LampSmart/FanLamp projects above. If your remote advertises 9 bytes under `0x1400` starting with `8c 14` and no name/GATT, this repo is likely the right match.

## Where this project adds value

- A documented **distinct protocol** with a minimal checksum formula derived from residuals, including failed hypotheses, so other hobbyists can reproduce the method.
- A **complete worked stack**: passive capture → offline codec/selftest → fast Linux `mgmt` extended-advertising transmitter → Home Assistant integration with unit tests (13 entities, 2 services).
- **Honest boundaries**: state is optimistic (no readback), listener is only unit-tested on a single-adapter host, and the mode/natural-wind/reverse semantics that remain unverified are called out explicitly.
- Sanitized samples (97 payloads) and a 5888-frame synthetic grid for regression testing.

Contributions of captures from other remotes/firmware revisions (with device IDs removed) are welcome.
