"""数值实体：生活热水设定温度、采暖设定温度。

两个都走 SetTemperature，靠 CommandType 区分：
  CommandType=0 生活热水（回读 waterTEMP）
  CommandType=1 采暖    （回读 warmTemp）
上下限取设备上报的 waterTempSetMin/Max 与 warmTempSetMin/Max。
"""

from __future__ import annotations

import logging
import time

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import AilinkDeviceError, AilinkError, is_device_online
from .commands import async_invoke, schedule_refresh
from .const import DEVICE_STALE_SECONDS, DOMAIN
from .coordinator import AilinkCoordinator
from .entity import AilinkEntity

_LOGGER = logging.getLogger(__name__)


def _num(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """注册两个温度数值实体。"""
    coordinator: AilinkCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            AilinkWaterTempNumber(coordinator),
            AilinkWarmTempNumber(coordinator),
        ]
    )


class _AilinkTempNumber(AilinkEntity, NumberEntity):
    """温度设定数值实体基类。"""

    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.SLIDER
    _attr_native_step = 1
    _optimistic_seconds = 20

    def __init__(self, coordinator: AilinkCoordinator, key: str, name: str,
                 icon: str) -> None:
        super().__init__(coordinator, key, name, icon)
        self._optimistic_value: float | None = None
        self._optimistic_until = 0.0

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return is_device_online(self.coordinator.data or {}, DEVICE_STALE_SECONDS)

    def _limits(self) -> tuple[float, float]:
        """子类覆盖：返回 (最小值, 最大值)。"""
        raise NotImplementedError

    @property
    def native_min_value(self) -> float:
        return self._limits()[0]

    @property
    def native_max_value(self) -> float:
        return self._limits()[1]

    def _reported_value(self) -> float | None:
        raise NotImplementedError

    @property
    def native_value(self) -> float | None:
        if self._optimistic_value is not None and time.monotonic() < self._optimistic_until:
            return self._optimistic_value
        return self._reported_value()

    async def async_set_native_value(self, value: float) -> None:
        low, high = self._limits()
        value = int(max(low, min(high, round(value))))
        self._guard(value)
        try:
            await self._send(int(value))
        except AilinkDeviceError as err:
            raise HomeAssistantError(
                f"壁挂炉当前不可控，请确认设备已通电并联网: {err}"
            ) from err
        except AilinkError as err:
            raise HomeAssistantError(f"温度指令失败: {err}") from err

        self._optimistic_value = value
        self._optimistic_until = time.monotonic() + self._optimistic_seconds
        self.async_write_ha_state()
        schedule_refresh(self)

    def _guard(self, value: int) -> None:
        """子类覆盖：下发前的安全限制。"""

    async def _send(self, value: int) -> None:
        raise NotImplementedError

    async def _async_delayed_refresh(self, _now) -> None:
        await self.coordinator.async_request_refresh()


class AilinkWaterTempNumber(_AilinkTempNumber):
    """生活热水设定温度。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "water_temp", "生活热水设定温度",
                         "mdi:water-thermometer")

    def _limits(self) -> tuple[float, float]:
        data = self.coordinator.data or {}
        low = _num(data.get("waterTempSetMin"), 35)
        high = _num(data.get("waterTempSetMax"), 70)
        # 关闭生活热水时水温会被设成 15 ℃，低于最小设定值；
        # 把下限临时放低，否则 HA 会报“数值超出范围”。
        current = _num(data.get("waterTEMP"), 0)
        if 0 < current < low:
            low = current
        return (low, high)

    def _reported_value(self) -> float | None:
        data = self.coordinator.data or {}
        if "waterTEMP" not in data:
            return None
        return _num(data.get("waterTEMP"), 41)

    def _guard(self, value: int) -> None:
        """正在用热水且火焰在烧时，不允许把水温调到 50 ℃ 以上。"""
        data = self.coordinator.data or {}
        try:
            in_use = int(float(data.get("livingWaterMode") or 0)) == 1
            flame = int(float(data.get("hasAD_Fire") or 0)) == 1
        except (TypeError, ValueError):
            return
        if in_use and flame and value > 50:
            raise HomeAssistantError("正在使用生活热水，暂不允许把水温调到 50 ℃ 以上")

    async def _send(self, value: int) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetTemperature",
            {"CommandValue": str(value), "CommandType": "0"},
        )


class AilinkWarmTempNumber(_AilinkTempNumber):
    """采暖设定温度。"""

    def __init__(self, coordinator: AilinkCoordinator) -> None:
        super().__init__(coordinator, "warm_temp", "采暖设定温度", "mdi:radiator")

    def _limits(self) -> tuple[float, float]:
        data = self.coordinator.data or {}
        return (_num(data.get("warmTempSetMin"), 40),
                _num(data.get("warmTempSetMax"), 60))

    def _reported_value(self) -> float | None:
        data = self.coordinator.data or {}
        if "warmTemp" not in data:
            return None
        return _num(data.get("warmTemp"), 40)

    async def _send(self, value: int) -> None:
        await async_invoke(
            self.coordinator.api, self.coordinator.device_id,
            self.coordinator.device_model, "SetTemperature",
            {"CommandValue": str(value), "CommandType": "1"},
        )
