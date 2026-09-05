"""device.py 产品注册表测试。"""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.vatti_smart_ha.device import (  # noqa: E402
    KIND_ELECTRIC_HEATER,
    KIND_GAS_HEATER,
    KIND_GAS_STOVE,
    KIND_GENERIC,
    KIND_HOOD,
    KIND_INTEGRATED_STOVE,
    KIND_WALL_BOILER,
    reserved_identifiers,
    spec_for_device,
)
from custom_components.vatti_smart_ha.models import VattiDevice  # noqa: E402


def _device(product_id="", category_name="", **overrides):
    return VattiDevice.from_api(
        {
            "id": "d1",
            "nickname": "n",
            "productId": product_id,
            "categoryName": category_name,
            "status": 1,
            **overrides,
        }
    )


def test_gas_heater_by_product_id():
    spec = spec_for_device(_device("GH000174"))
    assert spec.kind == KIND_GAS_HEATER
    assert spec.temp_field == "heater_temp"
    assert spec.temp_min == 35 and spec.temp_max == 60


def test_zero_cold_heater_has_five_bits():
    spec = spec_for_device(_device("GH000190"))
    assert spec.kind == KIND_GAS_HEATER
    assert len(spec.bits) == 6


def test_bit_map_recalibrated_from_captures():
    """位映射经 2026-09-05 三组抓包核对：AI智洗/节能洗在 func_swit1。"""
    from custom_components.vatti_smart_ha.device import (
        CAPACITY_ENERGY_MUTEX,
        FUNC_SWIT1_BITS,
        FUNC_SWIT2_BITS,
        OPERATION_BITS,
    )

    spec = spec_for_device(_device("GH000174"))
    # 瀑布浴在主位域 bit5（此前误标为 AI智洗）
    waterfall = [b for b in spec.bits if b.name == "瀑布浴"]
    assert len(waterfall) == 1
    assert waterfall[0].field == "func_switch"
    assert waterfall[0].bit == 5
    assert OPERATION_BITS == {3: "一键预热", 5: "瀑布浴"}
    # 节能洗在 func_swit1 bit3（AI智洗.jsonl：swit1=8 开节能洗）
    assert FUNC_SWIT1_BITS == {3: "节能洗"}
    energy = [b for b in spec.bits if b.name == "节能洗"]
    assert (energy[0].field, energy[0].bit) == ("func_swit1", 3)
    # AI智洗不出位开关（func_swit1 bit5 由模式选择器切换），位域表不含它
    assert not [b for b in spec.bits if b.name == "AI智洗"]
    # 增容/循环恒温在 func_swit2
    assert FUNC_SWIT2_BITS == {2: "一键增容", 3: "循环恒温"}
    capacity = [b for b in spec.bits if b.name == "一键增容"]
    cycle = [b for b in spec.bits if b.name == "循环恒温"]
    assert (capacity[0].field, capacity[0].bit) == ("func_swit2", 2)
    assert (cycle[0].field, cycle[0].bit) == ("func_swit2", 3)
    # 互斥组是增容↔节能洗（跨位域），增容↔循环恒温由固件处理
    assert CAPACITY_ENERGY_MUTEX == frozenset(
        {("func_swit1", 3), ("func_swit2", 2)}
    )
    # 舒适浴不在本机型功能清单内（属零冷水型），不得出现
    assert not [b for b in spec.bits if b.name == "舒适浴"]
    # 智慧云感温不在任何位域（纯云端开关 saveGh00SmartAdjTemp）
    assert not [b for b in spec.bits if b.name == "智慧云感温"]


def test_electric_heater_by_prefix():
    spec = spec_for_device(_device("DR000059"))
    assert spec.kind == KIND_ELECTRIC_HEATER
    assert spec.temp_field == "temp"


def test_wall_boiler_by_prefix():
    spec = spec_for_device(_device("GHWH0033"))
    assert spec.kind == KIND_WALL_BOILER
    assert spec.wind_field == "wind"


def test_integrated_stove_by_prefix():
    spec = spec_for_device(_device("RH000028"))
    assert spec.kind == KIND_INTEGRATED_STOVE


def test_gas_stove_by_prefix():
    spec = spec_for_device(_device("ESBM002c"))
    assert spec.kind == KIND_GAS_STOVE
    assert spec.has_fire is True


def test_category_fallback_hood():
    spec = spec_for_device(_device("XX0001", "油烟机"))
    assert spec.kind == KIND_HOOD


def test_category_fallback_gas_stove():
    spec = spec_for_device(_device("XX0001", "燃气灶"))
    assert spec.kind == KIND_GAS_STOVE


def test_category_fallback_electric_heater():
    spec = spec_for_device(_device("XX0001", "电热水器"))
    assert spec.kind == KIND_ELECTRIC_HEATER


def test_category_fallback_wall_boiler():
    spec = spec_for_device(_device("XX0001", "燃气壁挂炉"))
    assert spec.kind == KIND_WALL_BOILER


def test_category_fallback_water_heater_generic():
    spec = spec_for_device(_device("XX0001", "热水器"))
    assert spec.kind == KIND_GAS_HEATER


def test_unknown_is_generic():
    spec = spec_for_device(_device("XX0001", "奇怪的东西"))
    assert spec.kind == KIND_GENERIC
    assert spec.temp_field is None


def test_reserved_identifiers_cover_entity_fields():
    spec = spec_for_device(_device("GH000174"))
    reserved = reserved_identifiers(spec)
    assert "heater_temp" in reserved
    assert "powerStat" in reserved
    assert "owater_temp" in reserved
    assert "func_switch" in reserved
    assert "online_status" in reserved
    assert "master_err" in reserved
    # 规格内传感器不再重复生成
    for sensor in spec.sensors:
        assert sensor.identifier in reserved
    # 隐藏清单字段不再被 reserved 挡住——它们由动态发现生成禁用实体
    from custom_components.vatti_smart_ha.device import HIDDEN_IDENTIFIERS

    assert not (HIDDEN_IDENTIFIERS & reserved)


def test_hidden_fields_become_disabled_dynamic_entities():
    """隐藏清单字段动态发现为"诊断 + 默认禁用"实体，不再完全不生成。"""
    from custom_components.vatti_smart_ha.device import HIDDEN_IDENTIFIERS
    from custom_components.vatti_smart_ha.models import DeviceState
    from custom_components.vatti_smart_ha.sensor import _dynamic_specs

    d = _device("GH000174")
    spec = spec_for_device(d)

    class _Coord:
        entry = MagicMock()
        runtime = MagicMock()
        runtime.states = {
            d.device_id: DeviceState(
                device_id=d.device_id,
                props={
                    "cold_temp": "32",
                    "env_temp": "158",
                    "snCode": "ABC123",  # 非数值
                },
            )
        }
        runtime.specs = {d.device_id: spec}

    specs = {s.identifier: s for s in _dynamic_specs(_Coord(), d, spec)}
    # 数值型隐藏字段生成禁用实体
    assert "cold_temp" in specs
    assert specs["cold_temp"].default_disabled is True
    assert specs["cold_temp"].diagnostic is True
    assert specs["env_temp"].default_disabled is True
    # 非数值字段不生成
    assert "snCode" not in specs


def test_reserved_includes_fire_gear_light_when_enabled():
    spec = spec_for_device(_device("RH000028"))
    reserved = reserved_identifiers(spec)
    assert "fire" in reserved
    assert "gear" in reserved
    assert "light" in reserved
    assert "wind" in reserved


def test_unverified_fields_disabled_not_hidden():
    """实测口径不符/语义未标定的字段生成默认禁用实体，年度数据走 ecm 云端。

    - cold_temp 与出水温度同值非冷水；env_temp 长期滞留旧值且换算
      与室温不符；
    - total_water 滞后、vol_gas 恒 0、fEnergy 语义未明；
    - all_water_flow/vol_water 为设备直报累计，与年度口径重复。
    """
    spec = spec_for_device(_device("GH000174"))
    by_id = {s.identifier: s for s in spec.sensors}
    # 已标定的实体里不含这些字段
    for identifier in (
        "cold_temp",
        "env_temp",
        "total_water",
        "vol_gas",
        "fEnergy",
        "all_water_flow",
        "vol_water",
    ):
        assert identifier not in by_id
    # 动态发现为它们生成默认禁用的实体规格
    from custom_components.vatti_smart_ha.device import HIDDEN_IDENTIFIERS

    for identifier in ("cold_temp", "env_temp", "total_water", "vol_gas", "fEnergy"):
        assert identifier in HIDDEN_IDENTIFIERS
    # 保留的温度实体：进水/出水与 App 实测一致
    assert "iwater_temp" in by_id
    assert "owater_temp" in by_id


def test_hidden_identifiers_not_calibrated():
    """工厂标定/内部字段全部隐藏，不生成动态实体。"""
    from custom_components.vatti_smart_ha.device import HIDDEN_IDENTIFIERS

    for name in ("dev_fh", "vWaterZ", "pwm_max", "remote_c", "t_s_gas", "htb"):
        assert name in HIDDEN_IDENTIFIERS


def test_real_device_dump_fully_covered():
    """真机上报的全部字段：标定、保留、或生成默认禁用实体，不允许出现启用的"未标定"实体。"""
    from custom_components.vatti_smart_ha.device import HIDDEN_IDENTIFIERS, spec_for_device

    real_dump = {
        "powerStat": "1", "heater_temp": "42", "owater_temp": "40",
        "iwater_temp": "29", "cold_temp": "32", "func_switch": "40",
        "func_swit2": "12", "master_err": "0", "err_lock": "0",
        "rssi": "-59", "water_flow": "18", "all_water_flow": "26",
        "fan_speed": "0", "hw_ver": "19", "hw_state": "0",
        "sysTick": "1850510845", "env_temp": "158", "run_state": "0",
        "dev_state": "0", "ygwFlag": "0", "temp_hyster": "5",
        "keep_time": "30", "tempMode": "1", "norTemp": "42",
        "babyTemp": "38", "womenTemp": "40", "manTemp": "45",
        "softTemp": "40", "oldManTemp": "40",
        # 真机 dump 的未标定字段
        "1order_w": "0", "2order_w": "0", "3order_w": "0",
        "4order_w": "0", "5order_w": "0", "bath_switch": "0",
        "bath_water_1": "0", "bath_water_2": "0", "bathMode": "0",
        "boost_v": "0", "c_load": "0", "cclHTim1": "285218048",
        "cclHTim2": "0", "cclHTim3": "0", "ch4": "0", "co": "0",
        "countdown": "0", "CTO1": "0", "CTO2": "0", "ctrl_num": "17",
        "cycleSwitch": "0", "dev_config": "1", "dev_fh": "185",
        "dev_fl": "93", "dev_HH": "159", "dev_HL": "76",
        "dev_lpm": "16", "dev_ph": "37", "dev_pl": "216",
        "dev_state2": "0", "fan_current": "0", "fEnergy": "0",
        "fire_gear": "0", "fw_ver": "1026", "gas_source": "0",
        "htb": "0", "load_limit": "16", "order_switch": "0",
        "order1": "0", "order2": "0", "order3": "0", "order4": "0",
        "order5": "0", "pwm_max": "100", "remain_water": "0",
        "remote_c": "0", "reTime": "0", "sClrTime": "0",
        "snCode": "1725001001901", "softRTim_H": "0", "softRTim_M": "0",
        "sv": "0", "t_s_gas": "21", "total_water": "6",
        "vGasZ": "0", "vol_gas": "0", "vol_water": "0",
        "voltage": "0", "vWaterZ": "0", "vWaterZT": "0", "warn_state": "0",
        "wpv": "0",
        "func_swit1": "0",
    }
    spec = spec_for_device(_device("GH000174"))
    reserved = reserved_identifiers(spec)
    calibrated = {s.identifier for s in spec.sensors}
    for identifier in real_dump:
        assert (
            identifier in calibrated
            or identifier in reserved
            or identifier in HIDDEN_IDENTIFIERS
        ), f"字段 {identifier} 未覆盖，会生成未标定动态实体"


def test_hidden_identifier_matching_normalized():
    """隐藏清单按规范化键匹配：真机拼写的大小写/分隔符漂移不漏网。"""
    from custom_components.vatti_smart_ha.device import is_hidden_identifier

    # 真机 2026-09 上报的拼写（与隐藏清单存档拼写存在漂移）
    variants = (
        "sncode", "snCode", "SNCODE",
        "pwm.max", "pwm_max", "PWM_MAX",
        "CH4", "ch4", "CO", "co",
        "WpV", "wpv", "WPV",
        "allwater_flow", "all_water_flow",
        "volwater", "vol_water",
        "ts_gas", "t_s_gas",
        "sclrTime", "sClrTime",
        "cycleswitch", "cycleSwitch",
        "wWaterz", "vWaterZT", "vWaterZ",
        "SoftRTimLH", "softRTim_M",
    )
    for ident in variants:
        assert is_hidden_identifier(ident), f"{ident} 应命中隐藏清单"
    for keep in ("heater_temp", "rssi", "owater_temp", "iwater_temp", "water_flow"):
        assert not is_hidden_identifier(keep), f"{keep} 不应命中隐藏清单"


def test_raw_field_labels_cover_known_spellings():
    """已知拼写的物模型字段全部有诊断显示名；未知字段返回 None。"""
    from custom_components.vatti_smart_ha.device import raw_field_label

    for ident in (
        "pwm.max", "pwm_max", "sncode", "snCode", "WpV", "wpv",
        "allwater_flow", "all_water_flow", "volwater", "vol_water",
        "ts_gas", "t_s_gas", "sclrTime", "sClrTime", "CH4", "ch4",
        "cycleswitch", "cycleSwitch", "wWaterz", "vWaterZ", "vWaterZT",
        "babyTemp", "softTemp", "remain_water", "bathMode", "order1",
        "1order_w", "fEnergy", "sv", "htb", "CTO1", "env_temp",
    ):
        assert raw_field_label(ident) is not None, f"{ident} 缺显示名"
    assert raw_field_label("totally_unknown_field") is None


def test_raw_label_spelling_variants_agree():
    """同一字段的不同拼写必须映射到完全相同的显示名。"""
    from custom_components.vatti_smart_ha.device import (
        RAW_FIELD_LABELS,
        RAW_FIELD_LABELS_NORM,
        normalize_identifier,
    )

    for ident, label in RAW_FIELD_LABELS.items():
        norm_key = normalize_identifier(ident)
        assert RAW_FIELD_LABELS_NORM[norm_key] == label, f"{ident} 标签不一致"
