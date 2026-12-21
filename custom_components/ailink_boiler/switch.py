"""开关实体：整机电源、采暖、生活热水、热水循环。"""

from __future__ import annotations

import logging
import time

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import AilinkDeviceError, AilinkError, is_cruise_running, is_device_online
from .commands import async_invoke, schedule_refresh
from .const import DEVICE_STALE_SECONDS, DOMAIN
from .coordinator import AilinkCoordinator
from .entity import AilinkEntity

_LOGGER = logging.getLogger(__name__)

# 官方 H5（wallHung 页面）里生活热水开关没有独立指令：
# 关 = SetTemperature CommandValue "15"，开 = 恢复上次设定温度（默认 42）。
WATER_OFF_TEMP = 15
WATER_ON_DEFAULT = 42


def _flag(value) -> bool:
    """把云端返回的 0/1/"0"/"1" 统一成布尔。"""
    try:
        return int(float(value)) == 1
    except (TypeError, ValueError):
        return False


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """注册所有开关实体。"""
    coordinator: AilinkCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            AilinkPowerSwitch(coordinator),
            AilinkHeatingSwitch(coordinator),
            AilinkWaterSwitch(coordinator),
            AilinkWarmTimingSwitch(coordinator),
            AilinkCruiseSwitch(coordinator),
        ]
    )


class _AilinkOptimisticSwitch(AilinkEntity, SwitchEntity):
    """带乐观状态的下发开关基类。"""

    _optimistic_seconds = 20

    def __init__(self, coordinator: AilinkCoordinator, key: str, name: str,
                 icon: str) -> None:
        super().__init__(coordinator, key, name, icon)
        self._optimistic_value: bool | None = None
        self._optimistic_until = 0.0

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return is_device_online(self.coordinator.data or {}, DEVICE_STALE_SECONDS)

    def _reported_state(self) -> bool:
        """子类覆盖：从设备上报里读当前状态。"""
        raise NotImplementedError

    @property
    def is_on(self) -> bool:
        if self._optimistic_value is not None and time.monotonic() < self._optimistic_until:
            return self._optimistic_value
        return self._reported_state()

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)

    async def _send(self, enabled: bool) -> None:
        """子类覆盖：实际下发指令。"""
        raise NotImplementedError

    async def _async_set(self, enabled: bool) -> None:
        try:
            await self._send(enabled)
        except AilinkDeviceError as err:
            raise HomeAssistantError(
                f"壁挂炉当前不可控，请确认设备已通电并联网: {err}"
            ) from err
        except AilinkError as err:
            raise HomeAssistantError(f"指令失败: {err}") from err

        self._optimistic_value = enabled
        self._optimistic_until = time.monotonic() + self._optimistic_seconds
        self.async_write_ha_state()
        schedule_refresh(self)

    async def _async_delayed_refresh(self, _now) -> None:
        await self.coordinator.async_request_refresh()


class AilinkPowerSwitch(_AilinkOptimisticSwitch):
    """整机开机 / 待机。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "power", "整机电源", "mdi:power")

    def _reported_state(self) -> bool:
        return _flag((self.coordinator.data or {}).get("powerStatus"))

    async def _send(self, enabled: bool) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetDeviceOnOff",
            {"CommandValue": "1" if enabled else "0"},
        )


class AilinkHeatingSwitch(_AilinkOptimisticSwitch):
    """采暖开关。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "heating", "采暖", "mdi:radiator")

    def _reported_state(self) -> bool:
        return _flag((self.coordinator.data or {}).get("warmStatus"))

    async def _send(self, enabled: bool) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetHeatingOnOff",
            {"CommandValue": "1" if enabled else "0"},
        )


class AilinkWaterSwitch(_AilinkOptimisticSwitch):
    """生活热水开关。

    官方 App 没有独立指令：关闭时把水温设成 15 ℃（低于最小设定值），
    开启时恢复上一次的设定温度。状态由 waterTEMP 是否等于 15 推导。
    """

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "water", "生活热水", "mdi:water")

    def _reported_state(self) -> bool:
        data = self.coordinator.data or {}
        if "waterStatus" in data:
            return _flag(data.get("waterStatus"))
        try:
            return float(data.get("waterTEMP") or 0) > WATER_OFF_TEMP
        except (TypeError, ValueError):
            return False

    async def _send(self, enabled: bool) -> None:
        data = self.coordinator.data or {}
        if enabled:
            try:
                last = float(data.get("waterTEMP") or 0)
            except (TypeError, ValueError):
                last = 0
            target = int(last) if last > WATER_OFF_TEMP else WATER_ON_DEFAULT
        else:
            target = WATER_OFF_TEMP
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetTemperature",
            {"CommandValue": str(target), "CommandType": "0"},
        )


class AilinkWarmTimingSwitch(_AilinkOptimisticSwitch):
    """采暖定时使能开关（官方页面 SetWaterTemperatureTimer）。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "warm_timing", "采暖定时", "mdi:timer-outline")

    def _reported_state(self) -> bool:
        return _flag((self.coordinator.data or {}).get("warmTimerStatus"))

    async def _send(self, enabled: bool) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetWaterTemperatureTimer",
            {"CommandValue": "1" if enabled else "0"},
        )


class AilinkCruiseSwitch(_AilinkOptimisticSwitch):
    """热水循环开关。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "cruise", "热水循环", "mdi:water-sync")

    def _reported_state(self) -> bool:
        return is_cruise_running(self.coordinator.data or {})

    async def _send(self, enabled: bool) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetCruiseOnOff",
            {"CommandValue": "1" if enabled else "0"},
        )
