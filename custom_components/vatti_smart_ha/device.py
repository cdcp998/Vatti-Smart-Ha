"""产品能力注册表：按 productId 前缀与品类名推断设备形态。

热水器（GH 前缀）字段经过实测；灶具、油烟机、壁挂炉、电热水器的字段
取值域尚未实测，如与真机行为不符，直接调整本文件中对应的 ProductSpec。
"""

from __future__ import annotations

import re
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
        "sncode",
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
        "WpV",
        # 循环与计时
        "cycleSwitch",
        "cycleswitch",
        "countdown",
        "cclHTim1",
        "cclHTim2",
        "cclHTim3",
        # 安全探测
        "ch4",
        "CH4",
        "co",
        "CO",
        # 设备直报累计：与 App 实际口径不符（total_water 滞后、vol_gas
        # 恒 0、fEnergy 语义未明），年度数据以 ecm 云端统计为准
        "all_water_flow",
        "allwater_flow",
        "vol_water",
        "volwater",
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
        "wWaterz",
        # 控制参数上限
        "pwm_max",
        "pwm.max",
        "load_limit",
        # 内部计时/遥控/未确认
        "remote_c",
        "reTime",
        "sClrTime",
        "sclrTime",
        "softRTim_H",
        "softRTim_M",
        "SoftRTimLH",
        "sv",
        "htb",
        "CTO1",
        "CTO2",
        "t_s_gas",
        "ts_gas",
    }
)

# 标识符规范化：小写 + 去掉分隔符（./_/-）。固件侧字段拼写存在大小写
# 与分隔符漂移（pwm.max / pwm_max、sClrTime / sclrTime、volwater /
# vol_water），统一形态后再比对，避免隐藏清单漏网。
_IDENT_NORMALIZE_RE = re.compile(r"[._\-]")


def normalize_identifier(identifier: str) -> str:
    """物模型标识符的比对形态：小写、去分隔符。"""
    return _IDENT_NORMALIZE_RE.sub("", identifier.lower())


_NORMALIZED_HIDDEN = frozenset(
    normalize_identifier(name) for name in HIDDEN_IDENTIFIERS
)


def is_hidden_identifier(identifier: str) -> bool:
    """判断字段是否在隐藏清单内（大小写/分隔符不敏感）。"""
    return normalize_identifier(identifier) in _NORMALIZED_HIDDEN


# ---------------------------------------------------------------------------
# 诊断实体（动态发现的物模型字段）显示名映射，值 = (中文, 英文)。
# 键收录全部已知拼写（真机列表 + 文档拼写），匹配按规范化键进行。
# 语义分级：
#   已验证 —— 热更包协议文档字段表、App 文案或字段名自明；
#   未标定 —— 现有资料无法确认语义，保持"未标定"前缀，待验证后更新。
# 显示名经 raw_field_key() 挂到 translations 的 entity.sensor.raw_<norm>.name；
# 本表中文仅作 HA 翻译缺失时的回退显示，同步性由 tests/test_translations 保证。
RAW_FIELD_LABELS: dict[str, tuple[str, str]] = {
    # 预约/定时（order_update 同族；_w 后缀按星期位掩码理解）
    "order_switch": ("预约开关", "Reservation switch"),
    "order1": ("预约 1", "Reservation 1"),
    "order2": ("预约 2", "Reservation 2"),
    "order3": ("预约 3", "Reservation 3"),
    "order4": ("预约 4", "Reservation 4"),
    "order5": ("预约 5", "Reservation 5"),
    "1order_w": ("预约 1 星期", "Reservation 1 weekdays"),
    "2order_w": ("预约 2 星期", "Reservation 2 weekdays"),
    "3order_w": ("预约 3 星期", "Reservation 3 weekdays"),
    "4order_w": ("预约 4 星期", "Reservation 4 weekdays"),
    "5order_w": ("预约 5 星期", "Reservation 5 weekdays"),
    # 洗浴
    "bath_switch": ("洗浴开关", "Bath switch"),
    "bath_water_1": ("洗浴水量 1", "Bath water volume 1"),
    "bath_water_2": ("洗浴水量 2", "Bath water volume 2"),
    "bathMode": ("洗浴模式", "Bath mode"),
    "remain_water": ("剩余注水量", "Remaining water"),
    # 各洗浴模式目标温度
    "norTemp": ("标准浴温度", "Standard bath temp"),
    "babyTemp": ("宝宝浴温度", "Baby bath temp"),
    "womenTemp": ("美肤浴温度", "Beauty bath temp"),
    "manTemp": ("男士浴温度", "Men bath temp"),
    "oldManTemp": ("老人浴温度", "Elder bath temp"),
    # AI智洗：热更包中选中 AI智洗后 heater_temp 取值来自 softTemp
    "softTemp": ("AI智洗温度", "AI wash temp"),
    # 恒温/保温（协议文档：循环恒温回差 + 保温时长）
    "temp_hyster": ("恒温回差", "Constant-temp hysteresis"),
    "keep_time": ("保温时长", "Keep-warm duration"),
    "tempMode": ("温度模式", "Temp mode"),
    # 燃烧/负载/风机
    "fire_gear": ("火力档位", "Burner level"),
    "c_load": ("当前负载", "Current load"),
    "load_limit": ("负载上限", "Load limit"),
    "pwm.max": ("PWM 上限", "PWM max"),
    "pwm_max": ("PWM 上限", "PWM max"),
    "fan_speed": ("风机转速", "Fan speed"),
    "fan_current": ("风机电流", "Fan current"),
    "voltage": ("电压", "Voltage"),
    "boost_v": ("未标定 boost_v", "Uncalibrated boost_v"),
    "wpv": ("未标定 wpv", "Uncalibrated wpv"),
    "WpV": ("未标定 wpv", "Uncalibrated wpv"),
    "gas_source": ("气源类型", "Gas source type"),
    # 循环与计时
    "cycleSwitch": ("循环开关", "Cycle switch"),
    "cycleswitch": ("循环开关", "Cycle switch"),
    "countdown": ("倒计时", "Countdown"),
    "cclHTim1": ("未标定 cclHTim1", "Uncalibrated cclHTim1"),
    "cclHTim2": ("未标定 cclHTim2", "Uncalibrated cclHTim2"),
    "cclHTim3": ("未标定 cclHTim3", "Uncalibrated cclHTim3"),
    # 运行状态
    "run_state": ("运行状态", "Run state"),
    "dev_state": ("设备状态", "Device state"),
    "dev_state2": ("设备状态 2", "Device state 2"),
    "dev_config": ("设备配置", "Device config"),
    "warn_state": ("告警状态", "Warning state"),
    # 安全探测
    "ch4": ("甲烷浓度", "Methane concentration"),
    "CH4": ("甲烷浓度", "Methane concentration"),
    "co": ("一氧化碳浓度", "CO concentration"),
    "CO": ("一氧化碳浓度", "CO concentration"),
    # 设备直报累计（口径与 App 不符，仅供对照）
    "all_water_flow": ("累计水流量", "Total water flow"),
    "allwater_flow": ("累计水流量", "Total water flow"),
    "total_water": ("累计用水量", "Total water used"),
    "vol_water": ("累计用水量", "Total water used"),
    "volwater": ("累计用水量", "Total water used"),
    "vol_gas": ("累计用气量", "Total gas used"),
    "fEnergy": ("未标定 fEnergy", "Uncalibrated fEnergy"),
    # 温度（名称经文档验证，数值口径存疑）
    "cold_temp": ("冷水温度", "Cold water temp"),
    "env_temp": ("环境温度", "Ambient temp"),
    # 硬件与版本
    "hw_ver": ("硬件版本", "Hardware version"),
    "hw_state": ("硬件状态", "Hardware state"),
    "fw_ver": ("固件版本", "Firmware version"),
    "sncode": ("序列号", "Serial number"),
    "snCode": ("序列号", "Serial number"),
    "sysTick": ("系统滴答", "System tick"),
    "ctrl_num": ("控制计数", "Control count"),
    # 工厂标定（协议文档：工厂标定参数）
    "dev_fh": ("工厂标定 FH", "Factory calib FH"),
    "dev_fl": ("工厂标定 FL", "Factory calib FL"),
    "dev_HH": ("工厂标定 HH", "Factory calib HH"),
    "dev_HL": ("工厂标定 HL", "Factory calib HL"),
    "dev_ph": ("工厂标定 PH", "Factory calib PH"),
    "dev_pl": ("工厂标定 PL", "Factory calib PL"),
    "dev_lpm": ("工厂标定 LPM", "Factory calib LPM"),
    # 流量零点校准（协议文档：流量零点校准）
    "vGasZ": ("零点校准 vGasZ", "Zero calib vGasZ"),
    "vWaterZ": ("零点校准 vWaterZ", "Zero calib vWaterZ"),
    "vWaterZT": ("零点校准 vWaterZT", "Zero calib vWaterZT"),
    "wWaterz": ("零点校准 wWaterz", "Zero calib wWaterz"),
    # 内部计时/遥控/未确认（协议文档：内部/未确认，语义留待验证）。
    # 未标定变体的显示名统一用小写拼写，避免拼写漂移导致标签冲突。
    "remote_c": ("未标定 remote_c", "Uncalibrated remote_c"),
    "reTime": ("未标定 retime", "Uncalibrated retime"),
    "sClrTime": ("未标定 sclrtime", "Uncalibrated sclrtime"),
    "sclrTime": ("未标定 sclrtime", "Uncalibrated sclrtime"),
    "softRTim_H": ("未标定 softrtimh", "Uncalibrated softrtimh"),
    "softRTim_M": ("未标定 softrtimm", "Uncalibrated softrtimm"),
    "SoftRTimLH": ("未标定 softrtimh", "Uncalibrated softrtimh"),
    "sv": ("未标定 sv", "Uncalibrated sv"),
    "htb": ("未标定 htb", "Uncalibrated htb"),
    "CTO1": ("未标定 cto1", "Uncalibrated cto1"),
    "CTO2": ("未标定 cto2", "Uncalibrated cto2"),
    "t_s_gas": ("未标定 tsgas", "Uncalibrated tsgas"),
    "ts_gas": ("未标定 tsgas", "Uncalibrated tsgas"),
    # 云端标记位（语义未确认）
    "ygwFlag": ("未标定 ygwflag", "Uncalibrated ygwflag"),
}

RAW_FIELD_LABELS_NORM: dict[str, tuple[str, str]] = {
    normalize_identifier(identifier): label
    for identifier, label in RAW_FIELD_LABELS.items()
}


def raw_field_label(identifier: str) -> tuple[str, str] | None:
    """物模型字段的中英文显示名；未收录返回 None。"""
    return RAW_FIELD_LABELS_NORM.get(normalize_identifier(identifier))


def raw_field_key(identifier: str) -> str | None:
    """诊断实体的翻译键（translations entity.sensor.<key>.name）。

    仅对已标定语义的字段返回键（显示名不含"未标定"前缀）；语义未
    确认的字段返回 None，避免翻译固化错误标注。
    """
    label = raw_field_label(identifier)
    if label is None or label[0].startswith("未标定"):
        return None
    return f"raw_{normalize_identifier(identifier)}"

# GH 前缀燃气热水器功能位（位号语义经 2026-09-05 三组 App 抓包实测核对，
# 抓包文件：开发资料/一键增容和节能洗 互斥包 .jsonl、
# AI智洗 开启 模式切换 瀑布洗 节能洗 常规 关闭.jsonl、智慧云感温.jsonl）：
# - AI智洗 = func_swit1 bit5：App 开关报文 {"func_swit1":"32"} / {"func_swit1":"0"}；
#   func_switch bit5 是瀑布浴（{"func_switch":"32"}），不是 AI智洗
# - 一键预热 = func_switch bit3（0904 抓包 func_switch 0→32→40=32|8 的 bit3）
# - 瀑布浴 = func_switch bit5（App 模式页"瀑布洗"写 func_switch=32）
# - 一键增容 = func_swit2 bit2（{"func_swit2":"4"}）
# - 循环恒温 = func_swit2 bit3（{"func_swit2":"8"}；开增容时 App 发
#   func_swit2=12 保留本位，增容关循环恒温由设备固件自行处理）
# - 节能洗 = func_swit1 bit3（{"func_swit1":"8"}），与一键增容互斥
# 智慧云感温不占任何位域：App 开关只调 saveGh00SmartAdjTemp
# （isEnabled 0/1 + tempAdjData），全程无 RRPC——此前"func_switch bit0=
# 智慧云感温"的结论作废（bit0 语义未标定，不再暴露）。AI 智洗的助手
# 开通状态走 queryCld(aiWashProcess)，与模式位无关（抓包 AIopen=0 恒定）。
# 舒适浴不在本机型功能清单内（属零冷水型）。
# AI智洗与智慧云感温不单独出开关：AI智洗（func_swit1 bit5）与云感温
# （云端 isEnabled）都由 water_heater 模式选择器切换（用户口径：
# AI智洗/智慧云感温/标准 三态互斥），位域表仍记录 bit5 标定结论。
GAS_HEATER_BITS = (
    BitSpec("func_switch", 3, "一键预热", "one_key_preheat"),
    BitSpec("func_switch", 5, "瀑布浴", "waterfall_bath"),
    BitSpec("func_swit1", 3, "节能洗", "energy_saving_wash"),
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
# 油烟机专属（2026-12-10 App 实测 + 抓包标定）：
# 关=wGear 0（设备回 devStat 1 待机），1/2/3 档，254 爆炒，255 智感恒吸。
HOOD_WIND_PRESETS = (
    ("1", "低风"),
    ("2", "中风"),
    ("3", "高风"),
    ("254", "爆炒"),
    ("255", "智感恒吸"),
)

# 已标定、可安全读改写的功能位（位号 -> 名称），功能位开关的暴露白名单。
# AI智洗/智慧云感温由模式选择器（water_heater）切换，不在此暴露。
# 位 1（定时预热）取值域未实测，暂不暴露控制。
# 主位域 func_switch 见 OPERATION_BITS；第三位域 func_swit1 见
# FUNC_SWIT1_BITS；func_swit2 见 FUNC_SWIT2_BITS。
OPERATION_BITS: dict[int, str] = {
    3: "一键预热",
    5: "瀑布浴",
}

# func_swit1 的已标定位（位号 -> 名称）：2026-09-05 抓包实测
# {"func_swit1":"8"}=开节能洗、{"func_swit1":"0"}=关。bit5（AI智洗）
# 走模式选择器，不作位开关暴露。
FUNC_SWIT1_BITS: dict[int, str] = {3: "节能洗"}

# 第二功能位域的已标定位（位号 -> 模式名）；func_swit2 bit2 经 App
# 实测为一键增容，bit3 为循环恒温。读改写只动本位域。
FUNC_SWIT2_BITS: dict[int, str] = {2: "一键增容", 3: "循环恒温"}

# 跨位域互斥组：组内任一位开启时，同一条 RRPC 显式清掉组内其它位
# （App 抓包实锤——互斥包 .jsonl，2026-09-05 16:42）：
#   开一键增容：{"func_swit1":"0","func_swit2":"4"}
#   开节能洗：  {"func_swit2":"0","func_swit1":"8"}
# 注意增容↔循环恒温（同在 func_swit2）不在组内：App 开增容时保留
# 循环恒温位（func_swit2=12），其互斥由设备固件自行处理。
CAPACITY_ENERGY_MUTEX: frozenset[tuple[str, int]] = frozenset(
    {("func_swit1", 3), ("func_swit2", 2)}
)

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
    wind_field="wGear",
    wind_presets=HOOD_WIND_PRESETS,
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

    name = device.name or ""
    if "集成灶" in name:
        return _SPEC_INTEGRATED_STOVE
    if "油烟" in name or "烟机" in name:
        return _SPEC_HOOD
    if "壁挂" in name:
        return _SPEC_WALL_BOILER
    if "燃气灶" in name or "灶具" in name:
        return _SPEC_GAS_STOVE
    if "电热" in name:
        return _SPEC_ELECTRIC_HEATER
    if "热水器" in name:
        return _SPEC_GAS_HEATER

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
