"""Fan entity for NVC 雷士风扇灯（开关，b2=21 b5=00 开 / 05 关）。"""
from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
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
    async_add_entities([NvcFanlightFan(coordinator)])


class NvcFanlightFan(NvcFanlightEntity, FanEntity):
    """风扇开关：on 发 (21,00)，off 发 (21,05)；状态乐观更新并随遥控同步。"""

    _attr_name = "风扇"
    _attr_supported_features = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF

    def __init__(self, coordinator: NvcFanlightCoordinator) -> None:
        super().__init__(coordinator, "fan")

    @property
    def is_on(self) -> bool | None:
        return self._coordinator.runtime.state.fan_on

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        await self._coordinator.async_press("fan_toggle", value="on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._coordinator.async_press("fan_toggle", value="off")
