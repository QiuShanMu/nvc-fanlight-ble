"""Home Assistant coordinator/glue for NVC 雷士风扇灯.

负责：
- 加载/保存 Store(.storage/nvc_fanlight)
- 注册 bluetooth 被动广播回调（ServiceData 0x1400）
- 串行化发送动作（asyncio.Lock），发送放在 executor，不阻塞事件循环
- 发送前登记回声过滤，发送成功后推计数与乐观状态、持久化、通知实体
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothCallbackReplay,
    BluetoothScanningMode,
    async_register_callback,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

try:
    from .const import (
        ECHO_TTL,
        FRAME_DURATION,
        SERVICE_DATA_UUID,
    )
    from .mgmt_adv import MgmtAdvSender
    from .protocol import extract_payload_from_service_data
    from .runtime import FanlightRuntime, ReceiveResult
except ImportError:  # pragma: no cover
    from const import ECHO_TTL, FRAME_DURATION, SERVICE_DATA_UUID
    from mgmt_adv import MgmtAdvSender
    from protocol import extract_payload_from_service_data
    from runtime import FanlightRuntime, ReceiveResult

_LOGGER = logging.getLogger(__name__)


class NvcFanlightCoordinator:
    """单实例运行时协调器。"""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        runtime: FanlightRuntime,
        store: Store,
        sender: MgmtAdvSender,
        *,
        frame_duration: float = FRAME_DURATION,
        echo_ttl: float = ECHO_TTL,
    ) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self._runtime = runtime
        self._store = store
        self._sender = sender
        self._frame_duration = float(frame_duration)
        self._runtime.echo_ttl = float(echo_ttl)
        self._lock = asyncio.Lock()
        self._save_lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._unsub_bluetooth: Callable[[], None] | None = None
        self._save_tasks: set[asyncio.Task] = set()
        self._unloading = False

    @property
    def runtime(self) -> FanlightRuntime:
        return self._runtime

    # --- 生命周期 -----------------------------------------------------
    async def async_load(self) -> None:
        data = await self._store.async_load()
        if isinstance(data, dict):
            self._runtime.load_store_dict(data)
        matcher = BluetoothCallbackMatcher(service_data_uuid=SERVICE_DATA_UUID)
        try:
            self._unsub_bluetooth = async_register_callback(
                self.hass,
                self._handle_bluetooth,
                matcher,
                BluetoothScanningMode.PASSIVE,
                replay=BluetoothCallbackReplay.DISABLED,
            )
        except TypeError:  # 旧版 HA 无 replay 参数
            self._unsub_bluetooth = async_register_callback(
                self.hass,
                self._handle_bluetooth,
                matcher,
                BluetoothScanningMode.PASSIVE,
            )

    def async_unload(self) -> None:
        self._unloading = True
        if self._unsub_bluetooth is not None:
            try:
                self._unsub_bluetooth()
            finally:
                self._unsub_bluetooth = None
        self._listeners.clear()

    # --- 实体监听 -----------------------------------------------------
    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # pragma: no cover
                _LOGGER.exception("通知实体刷新状态失败")

    # --- 持久化 -------------------------------------------------------
    async def async_save(self) -> None:
        async with self._save_lock:
            await self._store.async_save(self._runtime.to_store_dict())

    def _schedule_save(self) -> None:
        if self._unloading:
            return
        try:
            task = self.hass.async_create_task(self.async_save())
        except Exception:  # pragma: no cover
            _LOGGER.exception("调度状态保存失败")
            return
        if task is not None:
            self._save_tasks.add(task)
            task.add_done_callback(self._save_tasks.discard)

    # --- 蓝牙接收 -----------------------------------------------------
    @callback
    def _handle_bluetooth(self, service_info: Any, change: Any = None) -> None:
        service_data = getattr(service_info, "service_data", None)
        if not service_data:
            inner = getattr(service_info, "service_info", None)
            service_data = getattr(inner, "service_data", None)
        if not service_data:
            return
        payload = extract_payload_from_service_data(service_data)
        if payload is None:
            return
        self.handle_payload(payload)

    @callback
    def handle_payload(self, payload: bytes | str, now: float | None = None) -> ReceiveResult:
        result = self._runtime.process_received(payload, now=now)
        if result.accepted:
            _LOGGER.debug(
                "收到遥控广播 %s b2=0x%02x b3=0x%02x b5=0x%02x changes=%s",
                result.hex,
                result.b2 or 0,
                result.b3 or 0,
                result.b5 or 0,
                result.changes,
            )
            self._notify()
            self._schedule_save()
        else:
            _LOGGER.debug("忽略遥控广播 %s: %s", result.hex, result.reason)
        return result

    # --- 发送 ---------------------------------------------------------
    def _send_frames_sync(self, plan: dict[str, Any]) -> None:
        payloads = [bytes.fromhex(h) for h in plan["hex_frames"]]
        self._sender.send_frames(
            payloads,
            duration=self._frame_duration,
            inter_frame_delay=float(plan.get("inter_frame_delay", 0.0) or 0.0),
        )

    async def async_press(
        self,
        action: str,
        *,
        presses: int = 1,
        long: bool = False,
        long_repeat: int | None = None,
        value: Any = None,
        state: Any = None,
        b5: Any = None,
    ) -> dict[str, Any]:
        async with self._lock:
            try:
                plan = self._runtime.plan_action(
                    action,
                    presses=presses,
                    long=long,
                    long_repeat=long_repeat,
                    value=value,
                    state=state,
                    b5=b5,
                )
            except ValueError as err:
                raise HomeAssistantError(f"不支持的按键参数: {err}") from err

            if not plan["frames"]:
                _LOGGER.info("动作 %s 不产生广播帧（未发送）: %s", action, plan["notes"])
                return plan

            self._runtime.register_sent(plan, time.monotonic())
            try:
                await self.hass.async_add_executor_job(self._send_frames_sync, plan)
            except Exception as err:
                self._runtime.unregister_sent(plan)
                raise HomeAssistantError(f"发送 BLE 广播失败: {err}") from err

            self._runtime.commit_sent(plan)
            await self.async_save()
            self._notify()
            return plan

    async def async_sync(
        self,
        counter: int,
        light_on: bool | None = None,
        fan_on: bool | None = None,
    ) -> None:
        async with self._lock:
            try:
                self._runtime.apply_sync(counter, light_on=light_on, fan_on=fan_on)
            except ValueError as err:
                raise HomeAssistantError(f"同步失败: {err}") from err
            await self.async_save()
            self._notify()
