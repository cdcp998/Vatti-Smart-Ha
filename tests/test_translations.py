"""实体翻译一致性：源码里的 translation_key 必须在两份翻译里都有条目。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.vatti_smart_ha import (
    binary_sensor,
    button,
    device,
    sensor,
    switch,
)


def _translations_dir() -> Path:
    return Path(device.__file__).resolve().parent / "translations"


def _load(platform: str) -> dict[str, str]:
    """返回 {文件名:键} -> 名称 的映射，跨 zh-Hans/en 两份。"""
    out: dict[str, str] = {}
    for path in _translations_dir().glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        section = data.get("entity", {}).get(platform, {})
        for key, value in section.items():
            out[f"{path.name}:{key}"] = value.get("name", "")
    return out


def _keys(platform: str) -> set[str]:
    """所有语言文件里该平台已有的键。"""
    return {k.split(":", 1)[1] for k in _load(platform)}


def test_all_spec_keys_have_translations():
    """SensorSpec/BitSpec 里带 key 的定义，翻译文件必须覆盖。"""
    for item in device.HEATER_SENSORS:
        if item.key:
            assert item.key in _keys("sensor"), f"sensor.{item.key} 缺翻译"
    for spec_bits in (device.GAS_HEATER_BITS, device.GAS_HEATER_ZLS_BITS):
        for bit in spec_bits:
            if bit.key:
                assert f"bit_{bit.key}" in _keys("switch"), (
                    f"switch.bit_{bit.key} 缺翻译"
                )


def test_static_entity_keys_have_translations():
    """各实体类挂的 translation_key 必须有翻译条目。"""
    static = {
        ("button", button.VattiRefreshButton._attr_translation_key),
        ("button", button.VattiReloadButton._attr_translation_key),
        ("binary_sensor", binary_sensor.VattiOnlineSensor._attr_translation_key),
        ("binary_sensor", binary_sensor.VattiFaultSensor._attr_translation_key),
        ("switch", switch.VattiPowerSwitch._attr_translation_key),
        ("switch", "bit_waterfall_bath"),
        ("sensor", "energy_gas_today"),
    }
    for platform, key in static:
        assert key, f"{platform} 实体缺少 translation_key"
        for path in _translations_dir().glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = data.get("entity", {}).get(platform, {}).get(key)
            assert entry and entry.get("name"), f"{path.name} 缺 {platform}.{key}"


def test_energy_keys_match_definitions():
    """能耗实体的 translation_key 与 _energy_entities 的 6 个定义一致。"""
    import inspect

    src = inspect.getsource(sensor._energy_entities)
    keys = set(re.findall(r'"(energy_\w+)"', src))
    missing = keys - _keys("sensor")
    assert not missing, f"缺失翻译的能耗键: {missing}"


def test_raw_field_keys_have_translations():
    """已标定语义的诊断字段必须有 raw_* 翻译键且两语言同构；未标定字段不得进翻译。"""
    from custom_components.vatti_smart_ha.device import (
        RAW_FIELD_LABELS,
        normalize_identifier,
    )

    calibrated = {
        f"raw_{normalize_identifier(i)}": (zh, en)
        for i, (zh, en) in RAW_FIELD_LABELS.items()
        if not zh.startswith("未标定")
    }
    zh = _keys("sensor")
    zh_map: dict[str, str] = {}
    en_map: dict[str, str] = {}
    for path in _translations_dir().glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        section = data.get("entity", {}).get("sensor", {})
        target = zh_map if path.name.startswith("zh") else en_map
        for key, item in section.items():
            target[key] = item.get("name", "")

    missing = set(calibrated) - set(zh_map)
    assert not missing, f"zh-Hans 缺失 raw_* 翻译键: {sorted(missing)}"
    # 两份语言文件的 sensor 段键集合必须完全一致（同构，防漂移）
    assert set(zh_map) == set(en_map), (
        f"中英翻译键不一致: {sorted(set(zh_map) ^ set(en_map))}"
    )
    # 未标定字段不得进翻译（显示名由"未标定 <identifier>"回退给出）
    uncalibrated = {
        f"raw_{normalize_identifier(i)}": zh
        for i, (zh, en) in RAW_FIELD_LABELS.items()
        if zh.startswith("未标定")
    }
    leaked = set(uncalibrated) & set(zh_map)
    assert not leaked, f"未标定字段不应有翻译键: {sorted(leaked)}"
    # 标签内容与 device 表一致，英文不得残留中文
    for key, (zh_label, en_label) in calibrated.items():
        assert zh_map[key] == zh_label, f"zh {key} 标签与 device 表不一致"
        assert en_map[key] == en_label, f"en {key} 标签与 device 表不一致"
        assert not re.search(r"[\u4e00-\u9fff]", en_map[key]), f"en {key} 残留中文"


def test_raw_labels_cover_hidden_and_dump():
    """隐藏清单全部字段在 RAW_FIELD_LABELS 有条目（含未标定命名）。"""
    from custom_components.vatti_smart_ha.device import (
        HIDDEN_IDENTIFIERS,
        RAW_FIELD_LABELS,
        normalize_identifier,
    )

    labeled = {normalize_identifier(i) for i in RAW_FIELD_LABELS}
    missing = [
        name
        for name in HIDDEN_IDENTIFIERS
        if normalize_identifier(name) not in labeled
    ]
    assert not missing, f"HIDDEN_IDENTIFIERS 中缺显示名的字段: {missing}"


def test_no_chinese_in_english_translations():
    """英文翻译不得残留中文（防止复制后忘改）。"""
    en = _translations_dir() / "en.json"
    data = en.read_text(encoding="utf-8")
    entity = json.loads(data).get("entity", {})
    for platform, items in entity.items():
        for key, value in items.items():
            assert not re.search(r"[\u4e00-\u9fff]", value.get("name", "")), (
                f"en.json entity.{platform}.{key} 残留中文"
            )
