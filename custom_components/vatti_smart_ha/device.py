"""产品能力注册表：按 productId 前缀与品类名推断设备形态。

热水器（GH 前缀）字段经过实测；灶具、油烟机、壁挂炉、电热水器的字段
取值域尚未实测，如与真机行为不符，直接调整本文件中对应的 ProductSpec。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from homeassistant.const import UnitOfTemperature

from .models import VattiDevice

KIND_GAS_HEATER = "gas_water_heater"
KIND_ELECTRIC_HEATER = "electric_water_heater"
KIND_WALL_BOILER = "wall_boiler"
KIND_GAS_STOVE = "gas_stove"
KIND_HOOD = "range_hood"
KIND_INTEGRATED_STOVE = "integrated_stove"
KIND_GENERIC = "generic"

HEATER_KINDS = (KIND_GAS_HEATER, KIND_ELECTRIC_HEATER)

# 支持云端能耗统计的品类（实测：壁挂炉产品 energyTypeList 含 0/2）
ENERGY_KINDS = (KIND_GAS_HEATER, KIND_ELECTRIC_HEATER, KIND_WALL_BOILER)


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """传感器定义。"""

    identifier: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    diagnostic: bool = False
    # 原始值到显示值的系数；None 表示不换算（用于 0.1 度定点值等）
    factor: float | None = None
    # 实体默认禁用（注册表中可见、可手动启用），用于语义未标定字段
    default_disabled: bool = False
    # 实体翻译键（translations 里 entity.sensor.<key>.name）
    key: str | None = None


@dataclass(frozen=True, slots=True)
class BitSpec:
    """func_switch 功能位定义。"""

    field: str
    bit: int
    name: str
    # 实体翻译键（translations 里 entity.switch.bit_<key>.name）
    key: str | None = None


@dataclass(frozen=True, slots=True)
class ProductSpec:
    """一类产品的控制字段与状态字段描述。"""

    kind: str
    kind_name: str
    power_field: str = "powerStat"
    temp_field: str | None = None
    temp_min: int = 35
    temp_max: int = 60
    current_temp_fields: tuple[str, ...] = ()
    bits: tuple[BitSpec, ...] = ()
    wind_field: str | None = None
    wind_presets: tuple[tuple[str, str], ...] = ()
    has_light: bool = False
    has_fire: bool = False
    has_gear: bool = False
    sensors: tuple[SensorSpec, ...] = ()
    fault_identifiers: tuple[str, ...] = ("master_err", "err_lock")


# 热水器温度类传感器（单位按 identifier 语义标注）
_HEATER_C = UnitOfTemperature.CELSIUS
HEATER_SENSORS = (
    SensorSpec(
        "iwater_temp", "进水温度", unit=_HEATER_C, device_class="temperature",
        key="inlet_temp",
    ),
    SensorSpec(
        "owater_temp", "出水温度", unit=_HEATER_C, device_class="temperature",
        key="outlet_temp",
    ),
    SensorSpec("water_flow", "水流量", unit="L/min", key="water_flow"),
    SensorSpec(
        "rssi", "WiFi 信号", unit="%", diagnostic=True, key="wifi_signal"
    ),
)

# 用户要求诊断实体只保留：WiFi 信号、刷新按钮、累计用水/燃气量/能耗；
# 其余物模型字段不生成实体（语义已在各分组注释中留档，需要时移回
# HEATER_SENSORS 或按同格式追加 SensorSpec 即可恢复）。
# 语义未标定/口径存疑的字段清单：这些字段会生成"默认禁用"的动态
# 实体（注册表可见，排查时可手动启用），不再完全不生成。
HIDDEN_IDENTIFIERS: frozenset[str] = frozenset(
    {
        # 运行状态与位域
        "run_state",
        "dev_state",
        "dev_state2",
        "dev_config",
        "ygwFlag",
        # 风机转速：真机上长期不更新恒为 0（设备不按事件上报），死字段
        "fan_speed",
        "tempMode",
        "warn_state",
        # 恒温/保温参数
        "temp_hyster",
        "keep_time",
        # 各洗浴模式目标温度
        "norTemp",
        "babyTemp",
        "womenTemp",
        "manTemp",
        "softTemp",
        "oldManTemp",
        # 硬件与版本
        "hw_ver",
        "hw_state",
        "sysTick",
        "fw_ver",
        "snCode",
        "ctrl_num",
        # 预约
        "order_switch",
        "order1",
        "order2",
        "order3",
        "order4",
        "order5",
        "1order_w",
        "2order_w",
        "3order_w",
        "4order_w",
        "5order_w",
        # 沐浴
        "bath_switch",
        "bath_water_1",
        "bath_water_2",
        "bathMode",
        "remain_water",
        # 燃烧与负载
        "fire_gear",
        "c_load",
        "gas_source",
        "fan_current",
        "voltage",
        "boost_v",
        "wpv",
        # 循环与计时
        "cycleSwitch",
        "countdown",
        "cclHTim1",
        "cclHTim2",
        "cclHTim3",
        # 安全探测
        "ch4",
        "co",
        # 设备直报累计：与 App 实际口径不符（total_water 滞后、vol_gas
        # 恒 0、fEnergy 语义未明），年度数据以 ecm 云端统计为准
        "all_water_flow",
        "vol_water",
        "total_water",
        "vol_gas",
        "fEnergy",
        # 温度语义未标定：cold_temp 与出水温度同值非冷水；env_temp
        # 长期滞留旧值且换算后与室温明显不符，均不再出实体
        "cold_temp",
        "env_temp",
        # 工厂标定参数
        "dev_fh",
        "dev_fl",
        "dev_HH",
        "dev_HL",
        "dev_ph",
        "dev_pl",
        "dev_lpm",
        # 流量零点校准
        "vGasZ",
        "vWaterZ",
        "vWaterZT",
        # 控制参数上限
        "pwm_max",
        "load_limit",
        # 内部计时/遥控/未确认
        "remote_c",
        "reTime",
        "sClrTime",
        "softRTim_H",
        "softRTim_M",
        "sv",
        "htb",
        "CTO1",
        "CTO2",
        "t_s_gas",
    }
)

# GH 前缀燃气热水器 func_switch 功能位（位号语义经 App 实测核对）：
# 智慧云感温=bit0（实测开关时 func_switch 0->1，历史值 33=云感温+瀑布浴
# 共存）；func_switch bit5 在 App 里点亮的是瀑布浴，不是 AI智洗；
# func_swit2 bit2 点亮的是一键增容；bit3 实测点亮循环恒温（App 的
# cycleConstantTemp3 主开关），开增容会顺带清它（抓包 12->4 佐证两者
# 互斥）。舒适浴不在本机型功能清单内（属零冷水型）。节能洗在本机型
# 上未定位到位域（疑走云端），暂不暴露。
# AI智洗与恒温时段参数走云端服务（saveCld/aiWashProcess、temp_hyster/
# keep_time），不在位域里。
GAS_HEATER_BITS = (
    BitSpec("func_switch", 0, "智慧云感温", "smart_temp_adjust"),
    BitSpec("func_switch", 1, "定时预热", "timer_preheat"),
    BitSpec("func_switch", 3, "一键预热", "one_key_preheat"),
    BitSpec("func_switch", 5, "瀑布浴", "waterfall_bath"),
    BitSpec("func_swit2", 2, "一键增容", "one_key_capacity"),
    BitSpec("func_swit2", 3, "循环恒温", "cycle_constant_temp"),
)

# 零冷水型燃气热水器的功能位（取值域未实测）
GAS_HEATER_ZLS_BITS = (
    BitSpec("func_switch", 1, "定时速热", "quick_heat"),
    BitSpec("func_switch", 2, "舒适浴", "comfort_bath"),
    BitSpec("func_switch", 3, "一键增容", "one_key_capacity"),
    BitSpec("func_switch", 4, "浴缸注水", "bathtub_fill"),
    BitSpec("func_switch", 5, "AI智洗", "ai_smart_wash"),
    BitSpec("func_swit2", 2, "瀑布浴", "waterfall_bath"),
)

# 油烟机风档；档位取值未实测，先按 1/2/3 处理
WIND_PRESETS = (("1", "低风"), ("2", "中风"), ("3", "高风"))

# 已标定、可安全读改写的功能位（位号 -> 名称），功能位开关的暴露白名单。
# 热水器"模式选择器"另用 water_heater.HEATER_OPERATION_BITS
# （AI智洗=bit5、智慧云感温=bit0、标准），二者分开维护。
# 位 1（定时预热）取值域未实测，暂不暴露控制。
# 第二位域 func_swit2 的位见 FUNC_SWIT2_BITS。
OPERATION_BITS: dict[int, str] = {
    0: "智慧云感温",
    3: "一键预热",
    5: "瀑布浴",
}

# 第二功能位域的已标定位（位号 -> 模式名）；func_swit2 bit2 经 App
# 实测为一键增容，bit3 为循环恒温。读改写只动本位域。
FUNC_SWIT2_BITS: dict[int, str] = {2: "一键增容", 3: "循环恒温"}

# func_swit2 上的互斥位对：开启一个时同一写指令清除另一个
# （抓包观测 12->4：开增容清循环恒温）。
FUNC_SWIT2_MUTEX_PAIR: tuple[int, int] = (2, 3)

_SPEC_GAS_HEATER = ProductSpec(
    kind=KIND_GAS_HEATER,
    kind_name="燃气热水器",
    temp_field="heater_temp",
    temp_min=35,
    temp_max=60,
    current_temp_fields=("owater_temp", "iwater_temp"),
    bits=GAS_HEATER_BITS,
    sensors=HEATER_SENSORS,
)
_SPEC_GAS_HEATER_ZLS = replace(
    _SPEC_GAS_HEATER, kind_name="零冷水燃气热水器", bits=GAS_HEATER_ZLS_BITS
)
_SPEC_ELECTRIC_HEATER = ProductSpec(
    kind=KIND_ELECTRIC_HEATER,
    kind_name="电热水器",
    temp_field="temp",
    temp_min=30,
    temp_max=75,
    current_temp_fields=("owater_temp", "temp"),
    sensors=HEATER_SENSORS,
)
_SPEC_GAS_STOVE = ProductSpec(
    kind=KIND_GAS_STOVE,
    kind_name="燃气灶",
    has_fire=True,
    has_gear=True,
    has_light=True,
)
_SPEC_HOOD = ProductSpec(
    kind=KIND_HOOD,
    kind_name="油烟机",
    wind_field="wind",
    wind_presets=WIND_PRESETS,
    has_light=True,
)
_SPEC_INTEGRATED_STOVE = ProductSpec(
    kind=KIND_INTEGRATED_STOVE,
    kind_name="集成灶",
    wind_field="wind",
    wind_presets=WIND_PRESETS,
    has_fire=True,
    has_gear=True,
    has_light=True,
)
_SPEC_WALL_BOILER = ProductSpec(
    kind=KIND_WALL_BOILER,
    kind_name="壁挂炉",
    wind_field="wind",
    wind_presets=WIND_PRESETS,
    has_fire=True,
    has_gear=True,
    has_light=True,
)
_SPEC_GENERIC = ProductSpec(kind=KIND_GENERIC, kind_name="华帝设备")


def reserved_identifiers(spec: ProductSpec) -> set[str]:
    """动态发现跳过的属性：主实体占用字段 + 位域控制字段。

    注意 HIDDEN_IDENTIFIERS 不在此列——它们由动态发现生成默认禁用的
    诊断实体（注册表可见、可手动启用），而不是完全跳过。
    """
    reserved = {sensor.identifier for sensor in spec.sensors}
    reserved.update(spec.fault_identifiers)
    reserved.add(spec.power_field)
    if spec.temp_field:
        reserved.add(spec.temp_field)
    reserved.update(spec.current_temp_fields)
    if spec.has_fire:
        reserved.add("fire")
    if spec.has_gear:
        reserved.add("gear")
    if spec.has_light:
        reserved.add("light")
    if spec.wind_field:
        reserved.add(spec.wind_field)
    reserved.update(
        ("func_switch", "func_swit1", "func_swit2", "online_status", "controller")
    )
    return reserved


def spec_for_device(device: VattiDevice) -> ProductSpec:
    """按 productId 前缀匹配，其次按品类名关键词匹配，兜底为 generic。"""
    pid = (device.product_id or "").upper()
    if pid.startswith("GHWH"):
        return _SPEC_WALL_BOILER
    if pid in ("GH000190", "GH000191"):
        return _SPEC_GAS_HEATER_ZLS
    if pid.startswith("GH"):
        return _SPEC_GAS_HEATER
    if pid.startswith("DR"):
        return _SPEC_ELECTRIC_HEATER
    if pid.startswith("RH"):
        return _SPEC_INTEGRATED_STOVE
    if pid.startswith("ESBM"):
        return _SPEC_GAS_STOVE

    category = device.category_name or ""
    if "集成灶" in category:
        return _SPEC_INTEGRATED_STOVE
    if "油烟" in category or "烟机" in category:
        return _SPEC_HOOD
    if "壁挂" in category:
        return _SPEC_WALL_BOILER
    if "燃气灶" in category or "灶具" in category:
        return _SPEC_GAS_STOVE
    if "电热" in category:
        return _SPEC_ELECTRIC_HEATER
    if "热水器" in category:
        return _SPEC_GAS_HEATER
    return _SPEC_GENERIC
