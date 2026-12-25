"""Shared entity base for NVC 雷士风扇灯."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

try:
    from .const import DEVICE_NAME, DOMAIN, MANUFACTURER, MODEL
    from .coordinator import NvcFanlightCoordinator
except ImportError:  # pragma: no cover
    from const import DEVICE_NAME, DOMAIN, MANUFACTURER, MODEL
    from coordinator import NvcFanlightCoordinator


class NvcFanlightEntity(Entity):
    """设备信息 + 协调器监听基类。"""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: NvcFanlightCoordinator,
        unique_id_suffix: str,
        name: str | None = None,
    ) -> None:
        self._coordinator = coordinator
        self._attr_unique_id = f"{coordinator.entry_id}_{unique_id_suffix}"
        if name is not None:
            self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=DEVICE_NAME,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            self._coordinator.add_listener(self.async_write_ha_state)
        )
