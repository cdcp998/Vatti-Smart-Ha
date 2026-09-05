"""按钮实体：button 平台。

提供"刷新状态"（单台即时刷新）与"重载数据"（全量重建数据缓存）
两类按钮。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.button import ButtonEntity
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
    """生成按钮实体。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[ButtonEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        entities.append(VattiRefreshButton(coordinator, device, spec))
        entities.append(VattiReloadButton(coordinator, device, spec))
    async_add_entities(entities)


class VattiRefreshButton(VattiEntity, ButtonEntity):
    """立即刷新该设备的物模型属性。"""

    _attr_name = "刷新状态"
    _attr_translation_key = "refresh_status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_refresh")

    @property
    def extra_state_attributes(self) -> dict:
        """附带该设备全部原始物模型属性与各字段上报时间。

        设备按事件上报，快照里大量字段是陈旧缓存；上报时间用于分辨
        哪些值是实时的、哪些是数天前的。
        """
        attrs = dict(super().extra_state_attributes or {})
        state = self.state_obj
        if state is not None:
            attrs["raw_props"] = state.props
            reported = {
                key: state.reported_at_str(key)
                for key in sorted(state.props)
                if state.reported_at_str(key)
            }
            if reported:
                attrs["reported_at"] = reported
        return attrs

    async def async_press(self) -> None:
        await self.coordinator.async_refresh_device(self.device.device_id)


class VattiReloadButton(VattiEntity, ButtonEntity):
    """重载云端数据：设备清单 + 全部状态 + 场景 + 能耗一次拉齐。"""

    _attr_name = "重载数据"
    _attr_translation_key = "reload_data"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_reload")

    async def async_press(self) -> None:
        await self.coordinator.async_reload_all_data()
