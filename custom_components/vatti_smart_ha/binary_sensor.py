"""二进制传感器：在线状态与故障告警。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory

from .const import DOMAIN
from .device import ProductSpec
from .entity import VattiEntity
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """生成在线与故障二进制传感器。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        entities.append(VattiOnlineSensor(coordinator, device, spec))
        entities.append(VattiFaultSensor(coordinator, device, spec))
    async_add_entities(entities)


class VattiOnlineSensor(VattiEntity, BinarySensorEntity):
    """设备在线状态；以 device/list 的 status 为准。

    物模型 online_status 是设备低频上报的陈旧缓存（实测设备在线时
    长期为 0），不作为判定依据；device/list 每个轮询周期刷新，其
    status 字段由 IoT 平台按 MQTT 连接状态维护，权威可靠。
    """

    _attr_name = "在线"
    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_online")

    @property
    def is_on(self) -> bool:
        return self.device.online


class VattiFaultSensor(VattiEntity, BinarySensorEntity):
    """故障告警；master_err 或 err_lock 非 0 时触发。"""

    _attr_name = "故障"
    _attr_translation_key = "fault"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_fault")

    @property
    def is_on(self) -> bool | None:
        state = self.state_obj
        if state is None:
            return None
        for identifier in self.spec.fault_identifiers:
            value = state.get_int(identifier)
            if value:
                return True
        return False
