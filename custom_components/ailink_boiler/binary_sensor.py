"""设备运行状态（二进制传感器）。

powerStatus / warmStatus 是云端上报的开关量（1=运行，0=待机），
与 switch.py 里的可写开关不同：这两个实体是只读回读，反映设备真实状态。
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import is_device_online
from .const import DEVICE_STALE_SECONDS, DOMAIN
from .coordinator import AilinkCoordinator
from .entity import AilinkEntity

BINARY_SENSORS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="powerStatus",
        name="整机电源状态",
        icon="mdi:power",
        device_class=BinarySensorDeviceClass.POWER,
    ),
    BinarySensorEntityDescription(
        key="warmStatus",
        name="采暖运行状态",
        icon="mdi:radiator",
        device_class=BinarySensorDeviceClass.HEAT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """注册两个只读状态实体。"""
    coordinator: AilinkCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        AilinkStatusBinarySensor(coordinator, description)
        for description in BINARY_SENSORS
    )


class AilinkStatusBinarySensor(AilinkEntity, BinarySensorEntity):
    """把云端开关量映射成 HA 的二进制传感器。"""

    def __init__(
        self,
        coordinator: AilinkCoordinator,
        description: BinarySensorEntityDescription,
    ) -> None:
        super().__init__(
            coordinator,
            description.key,
            description.name or description.key,
            description.icon,
        )
        self.entity_description = description
        self._attr_device_class = description.device_class

    @property
    def available(self) -> bool:
        """设备离线时不可用，避免展示过期状态。"""
        if not super().available:
            return False
        return is_device_online(self.coordinator.data or {}, DEVICE_STALE_SECONDS)

    @property
    def is_on(self) -> bool | None:
        """1 及以上视为运行中；字段缺失或无法解析时返回 None。"""
        raw = (self.coordinator.data or {}).get(self.entity_description.key)
        try:
            return int(float(raw)) > 0
        except (TypeError, ValueError):
            return None
#（注：内容由AI生成）
