"""Button entities for NVC 雷士风扇灯各按键（模式由 Select 提供，不重复按钮）。"""
from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

try:
    from .coordinator import NvcFanlightCoordinator
    from .entity import NvcFanlightEntity
except ImportError:  # pragma: no cover
    from coordinator import NvcFanlightCoordinator
    from entity import NvcFanlightEntity

# (unique suffix, 显示名, 动作, value)
BUTTONS: tuple[tuple[str, str, str, Any], ...] = (
    ("brightness_plus", "亮度+", "brightness_plus", None),
    ("brightness_minus", "亮度-", "brightness_minus", None),
    ("color_temp_plus", "冷一点", "color_temp_plus", None),
    ("color_temp_minus", "暖一点", "color_temp_minus", None),
    ("fan_speed_plus", "风速+", "fan_speed_plus", None),
    ("fan_speed_minus", "风速-", "fan_speed_minus", None),
    ("natural_wind", "自然风", "natural_wind", None),
    ("reverse", "反转", "reverse", None),
    ("timer_cancel", "取消定时", "timer", "cancel"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NvcFanlightCoordinator = entry.runtime_data
    async_add_entities(
        [
            NvcFanlightButton(coordinator, unique, name, action, value)
            for unique, name, action, value in BUTTONS
        ]
    )


class NvcFanlightButton(NvcFanlightEntity, ButtonEntity):
    """按一下发送对应协议帧（成对帧由 protocol 生成并逐帧发送）。"""

    def __init__(
        self,
        coordinator: NvcFanlightCoordinator,
        unique_suffix: str,
        name: str,
        action: str,
        value: Any = None,
    ) -> None:
        super().__init__(coordinator, f"button_{unique_suffix}", name)
        self._action = action
        self._value = value

    async def async_press(self) -> None:
        if self._value is not None:
            await self._coordinator.async_press(self._action, value=self._value)
        else:
            await self._coordinator.async_press(self._action)
