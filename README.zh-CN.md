# nvc-fanlight-ble

NVC（雷士）`JJ-NVC 13K-5LED` 风扇灯 13 键 BLE 遥控协议的逆向工程、离线编解码器、Linux 广播发射脚本与 Home Assistant 自定义集成。

> 状态：实验性 / 社区逆向成果。已在 **1 台实机** 上验证（2026-12-24，包括真实开关灯/风扇与错误校验帧被拒）。其他批次、固件或外观相似的型号可能不同。
>
> 本协议**不是** LampSmart Pro / FanLamp Pro / ZhiJia。详见[与其他 BLE 风扇灯协议的区别](#与其他-ble-风扇灯协议的区别)。

English version: [README.md](README.md)。详细协议与逆向过程见 [docs/](docs/)。

## 仓库内容

| 路径 | 说明 |
|---|---|
| [`codec.py`](codec.py) | 纯离线编解码 CLI/库（校验、按键动作、任意计数、`selftest`） |
| [`keys.json`](keys.json) | 机器可读按键表 + 75 条全键采样标注 + 校验规则 |
| [`samples/`](samples/) | 4 份脱敏被动扫描日志（97 个去重 payload；BLE 设备 ID 已替换） |
| [`tools/scan1400.swift`](tools/scan1400.swift) | macOS CoreBluetooth 扫描器（`AllowDuplicates=true`，过滤 ServiceData UUID `0x1400`） |
| [`tools/mgmt_ext_adv.py`](tools/mgmt_ext_adv.py) | Linux 内核 `mgmt` 扩展广播发射器（20–25 ms 间隔，需要 root） |
| [`custom_components/nvc_fanlight/`](custom_components/nvc_fanlight/) | Home Assistant 本地自定义集成（13 个实体 + `press`/`sync` 服务） |
| [`docs/protocol.zh-CN.md`](docs/protocol.zh-CN.md) | 协议规范（中文） |
| [`docs/protocol.md`](docs/protocol.md) | 协议规范（英文） |
| [`docs/home-assistant.md`](docs/home-assistant.md) | Home Assistant 集成细节（实体、服务、计数/回声规则、限制） |
| [`docs/reverse-engineering.zh-CN.md`](docs/reverse-engineering.zh-CN.md) | 探测、采样、解码与校验公式发现过程（中文） |
| [`docs/reverse-engineering.md`](docs/reverse-engineering.md) | 逆向方法（英文） |
| [`docs/related-projects.md`](docs/related-projects.md) | 社区同类项目与协议对比 |
| [`tests/`](tests/) | 58 项纯标准库单元测试（HA 集成逻辑） |

## 协议速览

物理遥控器发出**不可连接 BLE 广播**（`IsConnectable=0`），无名称、无厂商数据、无 GATT。9 字节载荷放在 **16-bit Service Data UUID `0x1400`**（`00001400-0000-1000-8000-00805f9b34fb`）下：

```text
字节 0   1   2       3        4    5          6   7   8
    8c  14 |  命令族  计数    | 01 | 功能/参数 | 00  00 | 校验
```

统一校验公式（97/97 命中；并用故意错误帧实测确认灯端会校验 `b8`）：

```python
def nib(x):  return (16 * (x >> 4) - (x & 15)) & 0xFF   # mod 256
def bit1(x): return (x >> 1) & 1

X  = b2 ^ b3 ^ b5
b8 = (nib(b0) + nib(b1) + nib(b4) + nib(b6) + nib(b7)
      + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
# 固定头 8c 14 01 00 00 时化简：
# b8 = (0x7f + nib(X) + 0xb3 + 4 * bit1(X)) & 0xFF
```

注意 `0xb3` 是固定常量 `179`，不是字段 `b3`。

| 按键 | 短按帧 `(b2, b5)` | `b3` 步进 |
|---|---|---|
| 灯开关 | 开 `(00, 01)` / 关 `(00, 00)` | 每次按键 +2（mod 256 回绕；实测 `ff → 01`） |
| 亮度+ | `(02, 00)` + `(0a, 00)` | 每帧 +1（每按键共 +2） |
| 亮度- | `(03, 00)` + `(0a, 00)` | 每帧 +1 |
| 色温+（冷一点） | `(04, 00)` + `(0a, 00)` | 每帧 +1 |
| 色温-（暖一点） | `(05, 00)` + `(0a, 00)` | 每帧 +1 |
| 模式 | `(0c, 02)` 冷白 / `(0c, 00)` 中性 / `(0c, 01)` 暖 | +1 |
| 风扇开关 | 开 `(21, 00)` / 关 `(21, 05)` | +1 |
| 风速+ | `(21, 07)` | +1（长按重复 `(21, 07)`，实测间隔约 2.7 s） |
| 风速- | `(21, 06)` | +1 |
| 自然风 | `(21, 04)` | +1（观测到帧；开关/多档语义未验证） |
| 反转 | `(21, 84)` | +1（观测到帧；切换/状态语义未验证） |
| 定时 | `(22, 02/03/04/08/00)` = 1h / 2h / 4h / 8h / 取消 | +1 |
| 配网 | 短按未观测到 `0x1400` 帧；长按未测 | — |

已观测的长按仅限**亮度+**、**色温+**（首帧 `(b2,00)` → 重复 `(b2,01)` → 收尾 `(0a,00)`）与**风速+**（重复 `(21,07)`）。其他键长按未测，集成中直接拒绝。

**色温+ = 提高色温/冷白，色温- = 降低色温/暖**（2026-12-24 实机确认）。**风扇 `b5=00` 开 / `0x05` 关**（摄像头双向确认）。模式冷/中/暖映射为按键顺序推断，置信中，尚未逐项视觉确认。

## 离线编解码

只依赖 Python 3.9+ 标准库：

```bash
python3 codec.py selftest                                                  # 97 样本 + 5888 网格
python3 codec.py decode 8c1400170101000040
python3 codec.py encode --b2 0x00 --b3 0x17 --b5 0x01                     # b8 = 0x40
python3 codec.py action brightness_plus --counter 0xb1 --presses 3
python3 codec.py action fan_toggle --counter 0x17 --state on
python3 codec.py keys > keys.json
```

**计数新鲜度**：灯只接受更新的滚动计数 `b3`。每个物理遥控器按键都会推进计数；发送前应先取得遥控器最新 `b3` 并从其后开始发。

## macOS 抓包

```bash
swiftc -O tools/scan1400.swift -o /tmp/scan1400
/tmp/scan1400 30 | tee /tmp/gatt-scan.log   # 先启动扫描，再逐个按遥控器按键
```

必须使用 `CBCentralManagerScanOptionAllowDuplicatesKey: true`，否则 CoreBluetooth 会合并重复广播并漏掉突发帧。输出格式：

```text
+ 26.2s id=00000000 rssi=-46 svcData=1400:8c1402b101000000e3
```

- `samples/gatt4/5/7.log`：早期灯开关/色温样本，22 个去重 payload。
- `samples/gatt8.log`：全键采样，1403 行、75 个去重 payload。
- 合计 **97 个去重 payload**，全部通过统一校验；原始日志中 BLE 设备 ID 已脱敏为 `00000000`，保留相对时间与 RSSI。旧格式日志（`gatt4/5/7`）已规范化为仅保留风扇灯遥控器的 `0x1400` 帧——扫描时出现的其他 BLE 设备、平台相关外设标识符与时间戳字段已移除；仓库不分发原始扫描日志。

## Linux 发射（内核 mgmt 扩展广播）

测试环境：Intel AX200、BlueZ 5.64、Linux 5.15。BlueZ 默认 D-Bus 广播实测约 0.5 Hz（`MinInterval`/`MaxInterval` 被静默忽略），灯不响应；原遥控器广播间隔约 20–30 ms。

`tools/mgmt_ext_adv.py` 直接走内核 Bluetooth `mgmt` 控制通道：

- `MGMT_OP_ADD_EXT_ADV_PARAMS (0x0054)`，flags `1<<14`，间隔 `0x20/0x28`（20/25 ms）
- `MGMT_OP_ADD_EXT_ADV_DATA (0x0055)`，AD 数据 `02 01 06 0c 16 00 14 <9字节payload>`
- 始终在 `finally` 中发 `MGMT_OP_REMOVE_ADVERTISING (0x003F)`

```bash
sudo python3 tools/mgmt_ext_adv.py 8c1400170101000040 4 0x20 0x28 1
```

要点：

- 需要 root 或 `CAP_NET_ADMIN` 访问 HCI mgmt 通道；Home Assistant 容器内需要相应权限（测试环境为 host network + privileged）。
- HA 集成的默认每帧时长是 0.8 s；0.5–1.5 s 实机可用，具体因适配器/固件而异。
- 实测无需 spoof 原遥控器 BLE 地址；载荷头 + 正确校验 + 更新计数即可触发。
- **同一蓝牙网卡无法接收自己发出的广播**（这是控制器/协议栈行为，不是代码 bug）。不能用同一个 hci0 同时发射和验证监听；需物理遥控器或独立 BLE 发射器在另一网卡旁监听。
- macOS CoreBluetooth 不能自定义 ServiceData 发射；Windows 未测试。

## Home Assistant 集成

`custom_components/nvc_fanlight` 为本地自定义集成，已在 Home Assistant `2026.12.3` 测试，无需 HACS。

安装：

1. 将 `custom_components/nvc_fanlight/` 复制到 HA 配置目录 `/config/custom_components/nvc_fanlight/`。
2. 在 `configuration.yaml` 添加：

   ```yaml
   nvc_fanlight:
   ```

   或在 UI「设备与服务 → 添加集成」搜索 **NVC Fanlight**。
3. 重启 Home Assistant。会创建「雷士风扇灯」设备与 **13 个实体**：
   - 1 个 `light`（开关）
   - 1 个 `fan`（开关）
   - 9 个 `button`：亮度±、冷一点、暖一点、风速±、自然风、反转、取消定时
   - 2 个 `select`：定时（关/1h/2h/4h/8h）与模式（冷白/中性/暖黄）
4. 首次使用需对齐计数器：调用 `nvc_fanlight.sync`（或被动监听到物理遥控器按键后自动同步）：

   ```yaml
   action: nvc_fanlight.sync
   data:
     counter: 0xb4
     light_on: true
     fan_on: true
   ```

5. 通用按键服务 `nvc_fanlight.press`：

   ```yaml
   action: nvc_fanlight.press
   data:
     action: brightness_plus
     presses: 2
   ```

限制：

- **状态是乐观的**：灯/风扇无状态回读；墙开关断电、直接按灯具本体或离线期间使用遥控器都会造成 HA 状态偏差；可用 `nvc_fanlight.sync` 重新对齐。
- **物理遥控监听逻辑有单测覆盖，但未在单网卡测试环境完成端到端实测**（受同网卡不能自听限制），欢迎在各自硬件上反馈。
- 发送依赖 Linux Bluetooth `mgmt` 权限；若 HA 容器无法打开 mgmt 通道，可用 ESP32/独立 Linux 主机作为发射端。
- 配网键不暴露实体；长按仅支持已观测的 3 个键。
- 模式映射置信中、自然风/反转状态语义未验证。

测试：

```bash
python3 -m unittest discover -s tests -v   # 58 tests
python3 -m py_compile custom_components/nvc_fanlight/*.py tests/*.py
```

## 逆向方法文档

采样纪律、去重/漏抓与口述冲突处理、拆帧与步进、旧分家族公式的失败路径、残差分析、`X=b2^b3^b5` 的突破、97/97 与实机反证、以及下一个 BLE 设备的复用检查清单，见 [docs/reverse-engineering.zh-CN.md](docs/reverse-engineering.zh-CN.md)（英文：[docs/reverse-engineering.md](docs/reverse-engineering.md)）。

## 与其他 BLE 风扇灯协议的区别

本仓库针对的 `JJ-NVC 13K-5LED` 遥控器与常见生态不同：

- **LampSmart Pro**：31 字节加密帧、多个 Service UUID、XOR/CRC/AES 签名。
- **FanLamp Pro**：Manufacturer Data `0x5556` 和/或 Service Data `0x08F0`（24 字节加密体 / 31 字节旧广播，AES/CRC 等）。
- **ZhiJia / ZhiGuang / ZhiMei / ApplianceSmart** 等。

本协议仅使用 **Service Data UUID `0x1400`、9 字节载荷、nibble/XOR 校验**，没有 AES/CRC。如果你的灯是 LampSmart Pro / FanLamp Pro，请使用现有项目：

- [NicoIIT/ha-ble-adv](https://github.com/NicoIIT/ha-ble-adv)
- [NicoIIT/esphome-components](https://github.com/NicoIIT/esphome-components)
- [zt8989/esphome-lampsmart-pro](https://github.com/zt8989/esphome-lampsmart-pro)
- [rafavg77/fanlamp-ble-control](https://github.com/rafavg77/fanlamp-ble-control)
- [yacko1975/FanLampPro](https://github.com/yacko1975/FanLampPro)
- [AuroraRAS/LampSmartOpen](https://github.com/AuroraRAS/LampSmartOpen)

详见 [docs/related-projects.md](docs/related-projects.md)。

## 参与贡献

欢迎提 issue / PR，特别是其他 NVC 风扇灯型号或固件的抓包、双网卡/ESP32 环境下的 listener 实测结果，以及置信度中等的映射更正。发布日志前请**去掉 BLE 设备 ID、个人网络信息和任何凭据**。这是非官方爱好者项目，不是厂商支持渠道。

## 声明与许可

- 仅用于自己拥有设备的互操作与家庭自动化；遵守当地无线电与电气安全规定。
- 与 NVC 雷士 / 小米无关联、无官方支持；产品名称仅用于标识。
- 不提供任何担保。本协议来自对单台设备的被动广播捕获，硬件批次/固件可能不同，使用前请先自行验证。
- 仓库不含任何凭据、私网信息或账号数据；采样日志中的设备 ID 已脱敏。提交抓包或 issue 时也请脱敏。

MIT License，见 [LICENSE](LICENSE)。
