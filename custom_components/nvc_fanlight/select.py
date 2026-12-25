"""Select entities for NVC 雷士风扇灯：定时与模式。"""
from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

try:
    from .coordinator import NvcFanlightCoordinator
    from .entity import NvcFanlightEntity
    from .runtime import (
        MODE_LABELS,
        MODE_VALUES_BY_LABEL,
        TIMER_LABELS,
        TIMER_SERVICE_VALUE,
        TIMER_VALUES_BY_LABEL,
    )
except ImportError:  # pragma: no cover
    from coordinator import NvcFanlightCoordinator
    from entity import NvcFanlightEntity
    from runtime import (
        MODE_LABELS,
        MODE_VALUES_BY_LABEL,
        TIMER_LABELS,
        TIMER_SERVICE_VALUE,
        TIMER_VALUES_BY_LABEL,
    )

TIMER_OPTIONS = ["关闭", "1小时", "2小时", "4小时", "8小时"]
MODE_OPTIONS = ["冷白", "中性", "暖黄"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: NvcFanlightCoordinator = entry.runtime_data
    async_add_entities(
        [
            NvcFanlightTimerSelect(coordinator),
            NvcFanlightModeSelect(coordinator),
        ]
    )


class NvcFanlightTimerSelect(NvcFanlightEntity, SelectEntity):
    """定时：关闭/1小时/2小时/4小时/8小时 → b2=22 b5=00/02/03/04/08。"""

    _attr_name = "定时"
    _attr_options = TIMER_OPTIONS
    _attr_icon = "mdi:timer-outline"

    def __init__(self, coordinator: NvcFanlightCoordinator) -> None:
        super().__init__(coordinator, "timer_select")

    @property
    def current_option(self) -> str | None:
        timer = self._coordinator.runtime.state.timer
        if timer is None:
            return None
        return TIMER_LABELS.get(timer)

    async def async_select_option(self, option: str) -> None:
        name = TIMER_VALUES_BY_LABEL.get(str(option))
        if name is None:
            raise ValueError(f"未知定时选项: {option}")
        await self._coordinator.async_press(
            "timer", value=TIMER_SERVICE_VALUE[name]
        )


class NvcFanlightModeSelect(NvcFanlightEntity, SelectEntity):
    """模式：冷白/中性/暖黄 → b2=0c b5=02/00/01（映射按顺序推断，置信中）。"""

    _attr_name = "模式"
    _attr_options = MODE_OPTIONS
    _attr_icon = "mdi:palette"

    def __init__(self, coordinator: NvcFanlightCoordinator) -> None:
        super().__init__(coordinator, "mode_select")

    @property
    def current_option(self) -> str | None:
        mode = self._coordinator.runtime.state.mode
        if mode is None:
            return None
        return MODE_LABELS.get(mode)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "b5_mapping": {"冷白": "0x02", "中性": "0x00", "暖黄": "0x01"},
            "confidence": "medium",
            "note": "冷/中/暖与 b5 的对应按遥控器按键顺序推断，置信中，未逐项视觉确认",
        }

    async def async_select_option(self, option: str) -> None:
        name = MODE_VALUES_BY_LABEL.get(str(option))
        if name is None:
            raise ValueError(f"未知模式选项: {option}")
        await self._coordinator.async_press("mode", value=name)
