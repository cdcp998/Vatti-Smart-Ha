"""传感器实体：sensor 平台。

两类来源：
1. 规格内传感器：device.py 中 ProductSpec.sensors 定义，含名称/单位/类别
2. 动态发现传感器：物模型上报但规格未定义的数值属性，以"未标定"诊断
   传感器暴露，便于发现新字段（固件升级、运行状态变化、不同机型）

物模型属性值均为字符串；数值型按 SensorSpec.factor 换算显示值。
每次协调器刷新都会增量发现新出现的属性并补建实体。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory

from .const import DOMAIN
from .coordinator import EnergyStats, VattiDataCoordinator
from .device import (
    ENERGY_KINDS,
    ProductSpec,
    SensorSpec,
    is_hidden_identifier,
    raw_field_key,
    raw_field_label,
    reserved_identifiers,
)
from .entity import VattiEntity
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

# SensorSpec.device_class（字符串）到 HA 设备类别与状态类的映射
_DEVICE_CLASS_MAP = {
    "temperature": (SensorDeviceClass.TEMPERATURE, SensorStateClass.MEASUREMENT),
    "signal_strength": (
        SensorDeviceClass.SIGNAL_STRENGTH,
        SensorStateClass.MEASUREMENT,
    ),
    # 年度累计量：年内递增、跨年清零，total_increasing 兼容清零与能源面板
    "water": (SensorDeviceClass.WATER, SensorStateClass.TOTAL_INCREASING),
    "gas": (SensorDeviceClass.GAS, SensorStateClass.TOTAL_INCREASING),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """按产品能力生成传感器，并在后续刷新中增量发现新属性。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    seen: set[str] = set()

    def _build() -> list[SensorEntity]:
        entities: list[SensorEntity] = []
        for device in coordinator.runtime.devices.values():
            spec = coordinator.runtime.specs.get(device.device_id)
            if spec is None:
                continue
            candidates: list[SensorSpec] = list(spec.sensors)
            candidates.extend(_dynamic_specs(coordinator, device, spec))
            for sensor in candidates:
                key = f"{device.device_id}:{sensor.identifier}"
                if key in seen:
                    continue
                seen.add(key)
                entities.append(VattiSensor(coordinator, device, spec, sensor))
            # 热水器/壁挂炉附加能耗传感器（数据来自云端能耗统计）
            if spec.kind in ENERGY_KINDS:
                for sensor in _energy_entities(coordinator, device):
                    key = f"{device.device_id}:energy_{sensor._stats_attr}"
                    if key in seen:
                        continue
                    seen.add(key)
                    entities.append(sensor)
        return entities

    async_add_entities(_build())
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: async_add_entities(_build()))
    )


def _energy_entities(
    coordinator: VattiDataCoordinator, device: VattiDevice
) -> list[SensorEntity]:
    """生成今日/本周/年度的耗气量与耗水量传感器（各机型一份）。

    全部取自 ecm 云端统计（EnergyStats）；设备直报的 total_water/
    vol_gas 与 App 实际口径不符（滞后、恒 0），不再生成年度实体。
    """
    definitions = [
        ("gas_today", "今日耗气量", "m³", "gas_today"),
        ("water_today", "今日耗水量", "m³", "water_today"),
        ("gas_week", "本周耗气量", "m³", "gas_week"),
        ("water_week", "本周耗水量", "m³", "water_week"),
        ("gas_year", "年度累计用气", "m³", "gas_year"),
        ("water_year", "年度累计用水", "m³", "water_year"),
    ]
    entities: list[SensorEntity] = []
    for key, name, unit, attr in definitions:
        entities.append(VattiEnergySensor(coordinator, device, key, name, unit, attr))
    return entities


def _dynamic_specs(
    coordinator: VattiDataCoordinator, device: VattiDevice, spec: ProductSpec
) -> list[SensorSpec]:
    """收集设备上报但规格未定义的数值属性。

    清单内（HIDDEN_IDENTIFIERS，大小写/分隔符不敏感匹配）字段生成
    默认禁用的实体，注册表可见、排查时可手动启用；其余未标定数值
    字段保持原样显示，名称加"未标定"前缀以示区分。有标定名称的
    字段显示中文名并挂翻译键（translations 里 entity.sensor.raw_*）。
    """
    state = coordinator.runtime.states.get(device.device_id)
    if state is None:
        return []
    reserved = reserved_identifiers(spec)
    specs: list[SensorSpec] = []
    for identifier, value in state.props.items():
        if identifier in reserved:
            continue
        try:
            float(value)
        except ValueError:
            continue
        disabled = is_hidden_identifier(identifier)
        label = raw_field_label(identifier)
        name = label[0] if label is not None else f"未标定 {identifier}"
        specs.append(
            SensorSpec(
                identifier,
                name,
                diagnostic=True,
                default_disabled=disabled,
                key=raw_field_key(identifier) if label is not None else None,
            )
        )
    return specs


class VattiEnergySensor(VattiEntity, SensorEntity):
    """能耗传感器：数据来自云端能耗统计（energyStatistic），非物模型属性。"""

    def __init__(
        self,
        coordinator: VattiDataCoordinator,
        device: VattiDevice,
        unique_suffix: str,
        name: str,
        unit: str,
        stats_attr: str,
    ) -> None:
        super().__init__(
            coordinator, device, coordinator.runtime.specs[device.device_id]
        )
        self._stats_attr = stats_attr
        self._attr_name = name
        self._attr_translation_key = f"energy_{unique_suffix}"
        self._attr_unique_id = self.scoped_unique_id(
            f"{device.device_id}_energy_{unique_suffix}"
        )
        self._attr_native_unit_of_measurement = unit
        if stats_attr.startswith("gas"):
            self._attr_device_class = SensorDeviceClass.GAS
        else:
            self._attr_device_class = SensorDeviceClass.WATER
        # 今日值逐日累计后清零，用 total_increasing；本周值直接用 total
        if stats_attr.endswith("_today"):
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        else:
            self._attr_state_class = SensorStateClass.TOTAL

    def _stats(self) -> EnergyStats | None:
        return self.coordinator.runtime.energy.get(self.device.device_id)

    @property
    def native_value(self) -> float | None:
        stats = self._stats()
        if stats is None:
            return None
        return getattr(stats, self._stats_attr)

    @property
    def extra_state_attributes(self) -> dict:
        """在产品元信息之上附加逐日曲线与更新时间。"""
        attrs: dict = dict(super().extra_state_attributes or {})
        stats = self._stats()
        if stats is None:
            return attrs
        attrs["updated_at"] = stats.updated_at
        if self._stats_attr.startswith("gas"):
            attrs["week_series"] = stats.gas_week_series
        else:
            attrs["week_series"] = stats.water_week_series
        return attrs


class VattiSensor(VattiEntity, SensorEntity):
    """物模型属性传感器。"""

    def __init__(
        self,
        coordinator: VattiDataCoordinator,
        device: VattiDevice,
        spec: ProductSpec,
        sensor: SensorSpec,
    ) -> None:
        super().__init__(coordinator, device, spec)
        self._sensor = sensor
        self._attr_name = sensor.name
        if sensor.key:
            self._attr_translation_key = sensor.key
        self._attr_unique_id = self.scoped_unique_id(
            f"{device.device_id}_sensor_{sensor.identifier}"
        )
        if sensor.unit:
            self._attr_native_unit_of_measurement = sensor.unit
        mapped = _DEVICE_CLASS_MAP.get(sensor.device_class or "")
        if mapped is not None:
            self._attr_device_class = mapped[0]
            self._attr_state_class = mapped[1]
        if sensor.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        if sensor.default_disabled:
            # 未标定字段默认禁用：注册表可见，需要排查时手动启用
            self._attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> str | float | None:
        state = self.state_obj
        if state is None:
            return None
        raw = state.get(self._sensor.identifier)
        if raw is None or raw == "":
            return None
        # WiFi 信号按华帝 App 口径换算百分比：(-110dBm=0%, 0dBm=100%)，
        # 线性映射（-60dBm -> 45.45%，与 App 显示一致）
        if self._sensor.identifier == "rssi":
            dbm = state.get_float(self._sensor.identifier)
            if dbm is None:
                return raw
            return round(max(0.0, min(100.0, (dbm + 110.0) / 110.0 * 100.0)), 2)
        number = state.get_float(self._sensor.identifier)
        if self._sensor.factor is not None:
            return round(number * self._sensor.factor, 2) if number is not None else raw
        if self._sensor.unit or self._sensor.device_class:
            return number if number is not None else raw
        # 状态类/枚举类字段保持原始字符串，避免位域值被转成浮点显示
        return raw

    @property
    def extra_state_attributes(self) -> dict:
        """附带原始值与云端上报时间。

        设备按事件上报，快照里的字段可能是数天前的缓存；显示上报
        时间便于分辨陈旧数据（时间戳缺失时以快照拉取时间兜底）。
        """
        attrs = dict(super().extra_state_attributes or {})
        state = self.state_obj
        if state is not None:
            attrs["raw_value"] = state.get(self._sensor.identifier)
            attrs["reported_at"] = state.reported_at_str(self._sensor.identifier)
        return attrs
