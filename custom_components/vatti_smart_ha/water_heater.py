"""热水器实体：water_heater 平台。

状态来源（均为字符串）：
- heater_temp: 设备设定温度（目标温度）
- owater_temp / iwater_temp: 出水/进水温度
- powerStat: 电源 0/1
- func_switch / func_swit1 / func_swit2: 功能位域，按位解释

控制：
- 设置温度下发 {"heater_temp": "<值>"}
- 开关机下发 {"powerStat": "0"/"1"}
- 模式三态互斥（2026-09-05 抓包标定）：
  - AI智洗 = func_swit1 bit5（App 报文 {"func_swit1":"32"} / {"func_swit1":"0"}）
  - 智慧云感温 = 云端开关 saveGh00SmartAdjTemp（isEnabled 0/1，无 RRPC）
  - 标准 = 清 AI智洗位 + 关闭云感温
- 一键预热（func_switch bit3）、瀑布浴（func_switch bit5）、节能洗
  （func_swit1 bit3）等物理功能位独立暴露为开关，不参与模式选择器
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, UnitOfTemperature

from .const import DOMAIN
from .device import HEATER_KINDS, ProductSpec
from .entity import VattiEntity
from .exceptions import VattiError
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

_LOGGER = logging.getLogger(__name__)

# 模式选择器互斥掩码：仅 AI智洗位（func_swit1 bit5）。
# "标准" = 清该位 + 关闭云感温；节能洗（func_swit1 bit3）是独立开关，
# 不归选择器管（选择器三态 = AI智洗/智慧云感温/标准，用户口径）。
_AI_WASH_MASK = 1 << 5

# 模式列表：AI智洗（位域）与智慧云感温（云端开关）互斥，标准为兜底
_MODE_AI_WASH = "AI智洗"
_MODE_SMART_TEMP = "智慧云感温"
_MODE_STANDARD = "标准"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """按设备形态生成热水器实体。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[WaterHeaterEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        if spec.kind in HEATER_KINDS:
            entities.append(VattiWaterHeater(coordinator, device, spec))
    async_add_entities(entities)


class VattiWaterHeater(VattiEntity, WaterHeaterEntity):
    """燃气/电热水器。"""

    _attr_name = None
    _attr_target_temperature_step = 1

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        # 旧格式（无 entry 前缀）注册过的实体迁移到新格式，避免重复 ID
        self._attr_unique_id = self.scoped_unique_id("water_heater")
        self._attr_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_min_temp = spec.temp_min
        self._attr_max_temp = spec.temp_max
        supported = (
            WaterHeaterEntityFeature.TARGET_TEMPERATURE
            | WaterHeaterEntityFeature.ON_OFF
        )
        if spec.bits:
            supported |= WaterHeaterEntityFeature.OPERATION_MODE
            # current_operation 只会返回列表中的值（HA 约定）
            self._attr_operation_list = [
                _MODE_AI_WASH, _MODE_SMART_TEMP, _MODE_STANDARD,
            ]
        self._attr_supported_features = supported

    @property
    def current_temperature(self) -> float | None:
        state = self.state_obj
        if state is None:
            return None
        for identifier in self.spec.current_temp_fields:
            value = state.get_float(identifier)
            if value is not None:
                return value
        return None

    @property
    def target_temperature(self) -> float | None:
        state = self.state_obj
        if state is None or self.spec.temp_field is None:
            return None
        return state.get_float(self.spec.temp_field)

    @property
    def current_operation(self) -> str | None:
        """当前模式：AI智洗位优先，其次云感温，都无则标准。

        三者互斥（App 语义）：AI智洗看 func_swit1 bit5，智慧云感温看
        云端 isEnabled，其余（含一键预热/瀑布浴等物理位）均显示标准。
        """
        state = self.state_obj
        if state is None or not self.spec.bits:
            return None
        power = state.get_int(self.spec.power_field)
        if power == 0:
            # 关机返回 off（HA 前端译为"关闭"），避免状态显示为未知
            return STATE_OFF
        swit1 = state.get_int("func_swit1")
        if swit1 is not None and (_AI_WASH_MASK & swit1):
            return _MODE_AI_WASH
        smart_temp = self.coordinator.runtime.smart_temp.get(
            self.device.device_id
        ) or {}
        if smart_temp.get("isEnabled") == 1:
            return _MODE_SMART_TEMP
        return _MODE_STANDARD

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None or self.spec.temp_field is None:
            return
        clamped = max(
            self._attr_min_temp, min(self._attr_max_temp, float(temperature))
        )
        await self.async_send({self.spec.temp_field: str(int(round(clamped)))})

    async def async_turn_on(self) -> None:
        await self.async_send({self.spec.power_field: "1"})

    async def async_turn_off(self) -> None:
        await self.async_send({self.spec.power_field: "0"})

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        """三态互斥切换：AI智洗 / 智慧云感温 / 标准。

        - AI智洗：读改写 func_swit1，清 AI智洗位后置位，整值回发；
          云感温若开着则先关（互斥）
        - 智慧云感温：调云端 saveGh00SmartAdjTemp isEnabled=1；
          AI智洗位若在则同流程清掉（互斥）
        - 标准：清 AI智洗位 + 关闭云感温
        """
        state = self.state_obj
        if state is None or not self.spec.bits:
            return
        smart_temp_on = (
            self.coordinator.runtime.smart_temp.get(self.device.device_id) or {}
        ).get("isEnabled") == 1

        if operation_mode == _MODE_SMART_TEMP:
            await self.coordinator.async_set_smart_temp(self.device.device_id, True)
            return

        if operation_mode == _MODE_AI_WASH:
            target_bit = 5
        elif operation_mode == _MODE_STANDARD:
            target_bit = None
        else:
            return

        current = state.get_int("func_swit1") or 0
        if target_bit is not None:
            if (current >> target_bit) & 1:
                return
            new_value = (current & ~_AI_WASH_MASK) | (1 << target_bit)
        else:
            new_value = current & ~_AI_WASH_MASK
        message: dict[str, Any] = {"func_swit1": str(new_value)}
        # 开机状态下切模式时保持电源位，避免顺带关机
        if state.get_int(self.spec.power_field) == 1:
            message[self.spec.power_field] = "1"
        await self.async_send(message)
        # 互斥兜底：AI智洗/标准下云感温不应保持开启
        if smart_temp_on:
            try:
                await self.coordinator.async_set_smart_temp(
                    self.device.device_id, False
                )
            except VattiError as err:
                _LOGGER.error("退出云感温失败 (%s): %s", self.device.name, err)
