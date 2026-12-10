"""油烟机实体：fan 平台。

烟机字段以 App 插件（i11S55 系列）为准：档位 wGear（1/2/3 低中高，
254 爆炒，255 智感恒吸，10 换气）；开机 powerStat=1 且 devStat=2，
关机 powerStat=0、devStat=0、wGear=0，均带 delayCloseMin=0。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.fan import FanEntity, FanEntityFeature

from .const import DOMAIN
from .device import KIND_HOOD, KIND_INTEGRATED_STOVE, ProductSpec
from .entity import VattiEntity
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

_LOGGER = logging.getLogger(__name__)

_HOOD_KINDS = (KIND_HOOD, KIND_INTEGRATED_STOVE)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """按设备形态生成油烟机实体。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[FanEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        if spec.kind in _HOOD_KINDS:
            entities.append(VattiHoodFan(coordinator, device, spec))
    async_add_entities(entities)


class VattiHoodFan(VattiEntity, FanEntity):
    """油烟机风量控制。"""

    _attr_name = None

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_fan")
        self._attr_supported_features = (
            FanEntityFeature.PRESET_MODE
            | FanEntityFeature.TURN_ON
            | FanEntityFeature.TURN_OFF
        )
        self._attr_preset_modes = [label for _v, label in spec.wind_presets] or None

    def _wind_value(self) -> str | None:
        state = self.state_obj
        if state is None or self.spec.wind_field is None:
            return None
        return state.get(self.spec.wind_field)

    @property
    def is_on(self) -> bool:
        state = self.state_obj
        if state is None:
            return False
        # App 实测：关风量只把 wGear 归 0（devStat 回到 1 待机），
        # powerStat 仍为 1。所以是否出风以档位为准。
        wind = self._wind_value()
        return wind not in (None, "", "0")

    @property
    def preset_mode(self) -> str | None:
        wind = self._wind_value()
        if wind is None:
            return None
        for value, label in self.spec.wind_presets:
            if value == wind:
                return label
        return None

    @property
    def percentage(self) -> int | None:
        wind = self._wind_value()
        if not wind:
            return 0
        presets = self.spec.wind_presets
        for index, (value, _label) in enumerate(presets):
            if value == wind:
                return int((index + 1) * 100 / len(presets))
        return None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        for value, label in self.spec.wind_presets:
            if label == preset_mode:
                # 整机在待机/关机时，光发档位帧设备不会启动，
                # 需要先按一次电源帧（devStat=1）再选档。
                if not self.is_on:
                    await self.async_send(
                        {self.spec.power_field: "1", "devStat": "1"}
                    )
                await self.async_send(
                    {
                        self.spec.wind_field: value,
                        "devStat": "2",
                        "delayCloseMin": "0",
                    }
                )
                return
        _LOGGER.warning("未知风档: %s", preset_mode)

    async def async_set_percentage(self, percentage: int) -> None:
        presets = self.spec.wind_presets
        if not presets or percentage == 0:
            await self.async_turn_off()
            return
        index = max(
            0, min(len(presets) - 1, round(percentage / 100 * len(presets)) - 1)
        )
        value, _label = presets[index]
        await self.async_send(
            {self.spec.wind_field: value, "devStat": "2", "delayCloseMin": "0"}
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        if preset_mode:
            await self.async_set_preset_mode(preset_mode)
            return
        if percentage is not None:
            await self.async_set_percentage(percentage)
            return
        # App 实测：电源键发 {powerStat:1, devStat:1}（待机开机），
        # 档位键发 {wGear:N, delayCloseMin:0, devStat:2}（运行）。
        await self.async_send({self.spec.power_field: "1", "devStat": "1"})
        gear = self._wind_value()
        if gear in (None, "", "0"):
            presets = self.spec.wind_presets
            gear = presets[1][0] if len(presets) > 1 else (
                presets[0][0] if presets else None
            )
        if gear:
            await self.async_send(
                {
                    self.spec.wind_field: gear,
                    "devStat": "2",
                    "delayCloseMin": "0",
                }
            )

    async def async_turn_off(self, **kwargs: Any) -> None:
        # App 的「关」就是下发 wGear=0（device 自行回到 devStat=1 待机）
        await self.async_send(
            {
                self.spec.wind_field: "0",
                "devStat": "2",
                "delayCloseMin": "0",
            }
        )
