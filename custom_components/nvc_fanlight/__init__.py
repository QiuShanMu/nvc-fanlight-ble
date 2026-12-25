"""NVC 雷士 JJ-NVC 13K-5LED 风扇灯本地 Home Assistant 集成。

- 发送：内核 mgmt 扩展广播（20–25ms，每帧默认约 0.8s），在 executor 执行
- 接收：bluetooth 被动扫描 ServiceData UUID 0x1400，同步物理遥控计数与状态
- 持久化：Store(.storage/nvc_fanlight)
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

try:
    from .const import (
        DOMAIN,
        ECHO_TTL,
        FRAME_DURATION,
        MAX_INTERVAL,
        MIN_INTERVAL,
        STORAGE_KEY,
        STORAGE_VERSION,
    )
    from .coordinator import NvcFanlightCoordinator
    from .mgmt_adv import MgmtAdvSender
    from .protocol import PRESS_ACTIONS
    from .runtime import FanlightRuntime
except ImportError:  # pragma: no cover
    from const import (
        DOMAIN,
        ECHO_TTL,
        FRAME_DURATION,
        MAX_INTERVAL,
        MIN_INTERVAL,
        STORAGE_KEY,
        STORAGE_VERSION,
    )
    from coordinator import NvcFanlightCoordinator
    from mgmt_adv import MgmtAdvSender
    from protocol import PRESS_ACTIONS
    from runtime import FanlightRuntime

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.LIGHT,
    Platform.FAN,
    Platform.BUTTON,
    Platform.SELECT,
]

# 允许 configuration.yaml 写 `nvc_fanlight:`（经 async_step_import 自动创建 entry）
CONFIG_SCHEMA = vol.Schema(
    {vol.Optional(DOMAIN): vol.Any(None, {})},
    extra=vol.ALLOW_EXTRA,
)

SERVICE_PRESS = "press"
SERVICE_SYNC = "sync"


def _parse_counter(value: Any) -> int:
    """解析 counter（0..255，支持整数或 '0xb4' 十六进制字符串）。"""
    if isinstance(value, bool):
        raise vol.Invalid("counter 需为 0..255")
    if isinstance(value, int):
        counter = value
    elif isinstance(value, float) and value.is_integer():
        counter = int(value)
    elif isinstance(value, str):
        s = value.strip().lower()
        try:
            counter = int(s, 0)
        except ValueError:
            try:
                counter = int(s, 16)
            except ValueError as err:
                raise vol.Invalid(f"无法解析 counter: {value!r}") from err
    else:
        raise vol.Invalid(f"counter 需为 0..255，收到 {value!r}")
    if not 0 <= counter <= 0xFF:
        raise vol.Invalid(f"counter 需在 0..255，收到 {counter}")
    return counter


PRESS_SCHEMA = vol.Schema(
    {
        vol.Required("action"): vol.All(str, vol.Lower, vol.In(list(PRESS_ACTIONS))),
        vol.Optional("presses", default=1): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=20)
        ),
        vol.Optional("long", default=False): cv.boolean,
        vol.Optional("long_repeat"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=20)
        ),
        vol.Optional("value"): vol.Any(str, int),
    }
)

SYNC_SCHEMA = vol.Schema(
    {
        vol.Required("counter"): _parse_counter,
        vol.Optional("light_on"): cv.boolean,
        vol.Optional("fan_on"): cv.boolean,
    }
)


def _get_coordinator(hass: HomeAssistant) -> NvcFanlightCoordinator:
    coordinator = hass.data.get(DOMAIN, {}).get("coordinator")
    if coordinator is None:
        raise HomeAssistantError("nvc_fanlight 集成尚未加载完成")
    return coordinator


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """处理 configuration.yaml 中的 `nvc_fanlight:`，创建单实例 config entry。"""
    hass.data.setdefault(DOMAIN, {})
    if DOMAIN in config and not hass.config_entries.async_entries(DOMAIN):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": "import"},
                data={},
            )
        )
    return True


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_PRESS):
        return

    async def handle_press(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass)
        data = dict(call.data)
        action = str(data["action"]).strip().lower()
        value = data.get("value")
        long_repeat = data.get("long_repeat")
        try:
            await coordinator.async_press(
                action,
                presses=int(data.get("presses", 1)),
                long=bool(data.get("long", False)),
                long_repeat=int(long_repeat) if long_repeat is not None else None,
                value=value,
            )
        except HomeAssistantError:
            raise
        except ValueError as err:
            raise HomeAssistantError(f"不支持的按键参数: {err}") from err

    async def handle_sync(call: ServiceCall) -> None:
        coordinator = _get_coordinator(hass)
        data = dict(call.data)
        light_on = data.get("light_on")
        fan_on = data.get("fan_on")
        try:
            await coordinator.async_sync(
                int(data["counter"]),
                light_on=light_on,
                fan_on=fan_on,
            )
        except HomeAssistantError:
            raise
        except ValueError as err:
            raise HomeAssistantError(f"同步失败: {err}") from err

    hass.services.async_register(
        DOMAIN, SERVICE_PRESS, handle_press, schema=PRESS_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SYNC, handle_sync, schema=SYNC_SCHEMA
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    runtime = FanlightRuntime(echo_ttl=ECHO_TTL)
    store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
    sender = MgmtAdvSender(
        instance=1,
        min_interval=MIN_INTERVAL,
        max_interval=MAX_INTERVAL,
        include_flags=True,
        default_duration=FRAME_DURATION,
    )
    coordinator = NvcFanlightCoordinator(
        hass,
        entry.entry_id,
        runtime,
        store,
        sender,
        frame_duration=FRAME_DURATION,
        echo_ttl=ECHO_TTL,
    )
    await coordinator.async_load()

    entry.runtime_data = coordinator
    hass.data[DOMAIN]["coordinator"] = coordinator
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if coordinator is None:
            coordinator = getattr(entry, "runtime_data", None)
        if coordinator is not None:
            coordinator.async_unload()
        for service in (SERVICE_PRESS, SERVICE_SYNC):
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)
        domain_data = hass.data.get(DOMAIN, {})
        if domain_data.get("coordinator") is coordinator:
            domain_data.pop("coordinator", None)
    return unload_ok
