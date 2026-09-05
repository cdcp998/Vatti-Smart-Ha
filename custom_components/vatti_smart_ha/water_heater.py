"""热水器实体：water_heater 平台。

状态来源（均为字符串）：
- heater_temp: 设定温度（目标温度）
- owater_temp / iwater_temp: 出水/进水温度
- powerStat: 电源 0/1
- func_switch: 功能位域，按位解释为模式

控制：
- 设置温度下发 {"heater_temp": "<值>"}
- 开关机下发 {"powerStat": "0"/"1"}
- 模式切换按位读改写 func_switch：清除其它模式位后置目标位，整值回发
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
)
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF, UnitOfTemperature

from .const import DOMAIN
from .device import HEATER_KINDS, OPERATION_BITS, ProductSpec
from .entity import VattiEntity
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

# 模式位读改写时需要清除的掩码（选中一个模式即退出其它模式）
_MODE_MASK = sum(1 << bit for bit in OPERATION_BITS)

# AI智洗走 func_switch bit5（语义文件 bit5 模板为"智洗/请选择沐浴模式"，
# App 实测该位与瀑布浴物理按键无关），智慧云感温走 bit0（实测 0->1）。
# 二者与标准模式组成模式选择器；位开关仍暴露各自的物理位。
HEATER_OPERATION_BITS: dict[int, str] = {
    0: "智慧云感温",
    5: "AI智洗",
}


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
                name for _bit, name in sorted(HEATER_OPERATION_BITS.items())
            ] + ["标准"]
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
        state = self.state_obj
        if state is None or not self.spec.bits:
            return None
        power = state.get_int(self.spec.power_field)
        if power == 0:
            # 关机返回 off（HA 前端译为"关闭"），避免状态显示为未知
            return STATE_OFF
        func = state.get_int("func_switch")
        if func is None:
            return None
        # 高位优先：bit5 (AI智洗) 优先于 bit0 (智慧云感温)
        for bit, name in sorted(HEATER_OPERATION_BITS.items(), reverse=True):
            if (func >> bit) & 1:
                return name
        return "标准"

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
        """按位读改写 func_switch：清除其它模式位后置目标位，整值回发。

        选"标准"时清除全部模式位（AI智洗/智慧云感温均退出）。
        """
        state = self.state_obj
        if state is None or not self.spec.bits:
            return
        current = state.get_int("func_switch") or 0
        target_bit = next(
            (
                bit
                for bit, name in HEATER_OPERATION_BITS.items()
                if name == operation_mode
            ),
            None,
        )
        if target_bit is not None:
            if (current >> target_bit) & 1:
                return
            new_value = (current & ~_MODE_MASK) | (1 << target_bit)
        elif operation_mode == "标准":
            new_value = current & ~_MODE_MASK
        else:
            return
        message: dict[str, Any] = {"func_switch": str(new_value)}
        # 开机状态下切模式时保持电源位，避免顺带关机
        if state.get_int(self.spec.power_field) == 1:
            message[self.spec.power_field] = "1"
        await self.async_send(message)
