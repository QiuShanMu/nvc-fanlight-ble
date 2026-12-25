"""Config flow and YAML import for NVC 雷士风扇灯 (single instance)."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

try:
    from .const import DEVICE_NAME, DOMAIN
except ImportError:  # pragma: no cover
    from const import DEVICE_NAME, DOMAIN


class NvcFanlightConfigFlow(ConfigFlow, domain=DOMAIN):
    """单实例配置流程；支持 UI 添加与 configuration.yaml `nvc_fanlight:` 自动导入。"""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title=DEVICE_NAME, data={})
        return self.async_show_form(step_id="user")

    async def async_step_import(
        self, import_data: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return self.async_create_entry(title=DEVICE_NAME, data={})
