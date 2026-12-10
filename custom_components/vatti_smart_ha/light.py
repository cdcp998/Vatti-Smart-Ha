"""油烟机照明实体：light 平台。

2026-12-10 App 抓包实测（i11S55）：
  开灯 {"devStat":"2","lightStat":"1","delayCloseMin":"0","delayCloseSec":"0"}
  关灯 {"lightStat":"0"}
状态字段：lightStat（0 关 / 1 开）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.light import ColorMode, LightEntity

from .const import DOMAIN
from .device import KIND_HOOD, KIND_INTEGRATED_STOVE, ProductSpec
from .entity import VattiEntity
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

_LOGGER = logging.getLogger(__name__)

_LIGHT_KINDS = (KIND_HOOD, KIND_INTEGRATED_STOVE)
_LIGHT_FIELD = "lightStat"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """按设备形态生成照明实体。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[LightEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        if spec.kind in _LIGHT_KINDS and spec.has_light:
            entities.append(VattiDeviceLight(coordinator, device, spec))
    async_add_entities(entities)


class VattiDeviceLight(VattiEntity, LightEntity):
    """设备照明开关。"""

    _attr_name = "照明"
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_light")

    @property
    def is_on(self) -> bool:
        state = self.state_obj
        if state is None:
            return False
        return state.get_int(_LIGHT_FIELD) == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_send(
            {
                "devStat": "2",
                _LIGHT_FIELD: "1",
                "delayCloseMin": "0",
                "delayCloseSec": "0",
            }
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_send({_LIGHT_FIELD: "0"})
