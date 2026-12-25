"""Light entity for NVC 雷士风扇灯（仅开关，b2=00）。"""
from __future__ import annotations

from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

try:
    from .coordinator import NvcFanlightCoordinator
    from .entity import NvcFanlightEntity
except ImportError:  # pragma: no cover
    from coordinator import NvcFanlightCoordinator
    from entity import NvcFanlightEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NvcFanlightCoordinator = entry.runtime_data
    async_add_entities([NvcFanlightLight(coordinator)])


class NvcFanlightLight(NvcFanlightEntity, LightEntity):
    """灯光：turn_on/off 发 light_toggle（b3 步进 +2），状态乐观更新并随遥控同步。"""

    _attr_name = "灯光"
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def __init__(self, coordinator: NvcFanlightCoordinator) -> None:
        super().__init__(coordinator, "light")

    @property
    def is_on(self) -> bool | None:
        return self._coordinator.runtime.state.light_on

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._coordinator.async_press("light_toggle", value="on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_press("light_toggle", value="off")
