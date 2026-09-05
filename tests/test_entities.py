"""实体逻辑测试：热水器、油烟机、开关、传感器（基于协调器桩）。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.vatti_smart_ha.exceptions import VattiApiError
from custom_components.vatti_smart_ha.models import DeviceState, VattiDevice


def _device(device_id="d1"):
    return VattiDevice.from_api({"id": device_id, "nickname": "热水器", "productId": "GH000174", "status": 1})


@pytest.fixture
async def env(integration):
    """协调器 + 一台已注册的燃气热水器设备。"""
    hass = MagicMock()
    hass.async_create_task = lambda coro: asyncio.get_event_loop().create_task(coro)
    entry = MagicMock()
    entry.options = {}
    entry.async_on_unload = MagicMock()
    entry.runtime_data = integration.coordinator.VattiRuntimeData(client=MagicMock())
    client = entry.runtime_data.client
    client.family_list = AsyncMock(return_value=[{"familyId": "f1"}])
    client.device_list = AsyncMock(return_value=[{"id": "d1", "productId": "GH000174", "status": 1, "nickname": "热水器", "snCode": ""}])
    client.property_status = AsyncMock(
        return_value={
            "props": {
                "powerStat": "1",
                "heater_temp": "42",
                "owater_temp": "40",
                "iwater_temp": "20",
                "func_switch": "40",  # bit3 + bit5
                "func_swit1": "0",
                "func_swit2": "12",
                "master_err": "0",
                "err_lock": "0",
                "rssi": "-59",
                # 物模型属性里的设备序列号（181245 抓包实测；
                # device/list 的 snCode 字段实测为空串）
                "snCode": "1725001001901",
                "weird_new_field": "158",
            },
            "ts": {"powerStat": 1788420320570},
        }
    )
    coord = integration.coordinator.VattiDataCoordinator.__new__(
        integration.coordinator.VattiDataCoordinator
    )
    coord.hass = hass
    coord.entry = entry
    coord.client = client
    coord._fail_streak = 0
    coord._poll_cycles = 0
    coord._last_reload_at = 0.0
    coord._tasks = set()
    coord._scene_task = None
    coord._energy_task = None
    coord._reload_task = None
    coord._status_failures = set()
    coord.logger = MagicMock()
    coord.update_interval = timedelta(seconds=30)
    coord.async_update_listeners = MagicMock()
    await coord._async_update_data()
    return integration, coord, client


def _make_sensor(env, identifier, device_class=None, unit=None):
    integration, coord, _client = env
    device = coord.runtime.devices["d1"]
    spec = coord.runtime.specs["d1"]
    sensor_spec = integration.device.SensorSpec(identifier, identifier, unit, device_class)
    return integration.sensor.VattiSensor(coord, device, spec, sensor_spec)


class TestSpec:
    def test_specs_registered(self, env):
        _integration, coord, _client = env
        spec = coord.runtime.specs["d1"]
        assert spec.kind == "gas_water_heater"
        assert spec.temp_field == "heater_temp"

    def test_device_info_has_no_picture(self, env):
        """DeviceInfo 不携带 picture：新版 HA 注册表已移除该字段。"""
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        entity = integration.water_heater.VattiWaterHeater(coord, device, spec)
        assert "picture" not in entity.device_info
        assert entity.device_info["name"] == device.name
        # 序列号取自物模型属性 snCode（device/list 的 snCode 为空）
        assert entity.device_info["serial_number"] == "1725001001901"

    def test_device_info_no_sn_code_no_serial_key(self, env):
        """状态快照和 device/list 都没有 snCode 时，不设置该键。"""
        from custom_components.vatti_smart_ha.models import VattiDevice

        integration, coord, _client = env
        bare = VattiDevice.from_api(
            {"id": "d2", "productId": "GH000174", "status": 1, "nickname": "x"}
        )
        spec = coord.runtime.specs["d1"]
        entity = integration.water_heater.VattiWaterHeater(coord, bare, spec)
        assert "serial_number" not in entity.device_info


class TestWaterHeater:
    def _entity(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        return integration.water_heater.VattiWaterHeater(coord, device, spec)

    def test_current_temperature(self, env):
        entity = self._entity(env)
        assert entity.current_temperature == 40.0

    def test_target_temperature(self, env):
        entity = self._entity(env)
        assert entity.target_temperature == 42.0

    def test_current_operation_ai_wash_priority(self, env):
        # func_swit1=32 -> bit5 (AI智洗)
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "32", "powerStat": "1", "heater_temp": "42"},
        )
        entity = self._entity(env)
        assert entity.current_operation == "AI智洗"

    def test_current_operation_cloud_temp(self, env):
        # 智慧云感温：云感温缓存 isEnabled=1（无位域）
        integration, coord, _client = env
        coord.runtime.smart_temp["d1"] = {"isEnabled": 1}
        entity = self._entity(env)
        assert entity.current_operation == "智慧云感温"

    def test_current_operation_standard_when_other_bits(self, env):
        # 仅 bit3 (一键预热，物理开关位) 置位时模式选择器显示"标准"
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_switch": "8", "powerStat": "1", "heater_temp": "42"},
        )
        entity = self._entity(env)
        assert entity.current_operation == "标准"

    def test_current_operation_off(self, env):
        _integration, coord, client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1", props={"powerStat": "0", "heater_temp": "42"}
        )
        entity = self._entity(env)
        # 关机返回 off（HA state 派生自 current_operation，前端译为"关闭"）
        assert entity.current_operation == "off"

    def test_operation_list(self, env):
        entity = self._entity(env)
        assert entity.operation_list == ["AI智洗", "智慧云感温", "标准"]

    def test_supported_features(self, env):
        entity = self._entity(env)
        from homeassistant.components import water_heater as wh_module

        wh = wh_module.WaterHeaterEntityFeature
        assert entity.supported_features == (
            wh.TARGET_TEMPERATURE | wh.ON_OFF | wh.OPERATION_MODE
        )

    async def test_set_temperature_clamped(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_temperature(**{"temperature": 99})
        entity.async_send.assert_awaited_once_with({"heater_temp": "60"})
        await entity.async_set_temperature(**{"temperature": 10})
        entity.async_send.assert_awaited_with({"heater_temp": "35"})

    async def test_turn_on_off(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_turn_on()
        entity.async_send.assert_awaited_with({"powerStat": "1"})
        await entity.async_turn_off()
        entity.async_send.assert_awaited_with({"powerStat": "0"})

    async def test_set_operation_mode_ai_wash(self, env):
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "0", "powerStat": "1"},
        )
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        # 切到"AI智洗"：读改写 func_swit1 置 bit5 -> 32
        await entity.async_set_operation_mode("AI智洗")
        entity.async_send.assert_awaited_once_with({"func_swit1": "32", "powerStat": "1"})

    async def test_set_operation_mode_ai_wash_disables_smart_temp(self, env):
        """AI智洗与云感温互斥：切 AI智洗时若云感温开着则顺带关闭。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "0", "powerStat": "1"},
        )
        coord.runtime.smart_temp["d1"] = {"isEnabled": 1}
        coord.async_set_smart_temp = AsyncMock()
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("AI智洗")
        entity.async_send.assert_awaited_once_with({"func_swit1": "32", "powerStat": "1"})
        coord.async_set_smart_temp.assert_awaited_once_with("d1", False)

    async def test_set_operation_mode_smart_temp_calls_cloud(self, env):
        """切到"智慧云感温"只调云端开关，不发 RRPC。"""
        integration, coord, _client = env
        coord.async_set_smart_temp = AsyncMock()
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("智慧云感温")
        entity.async_send.assert_not_awaited()
        coord.async_set_smart_temp.assert_awaited_once_with("d1", True)

    async def test_set_operation_mode_standard(self, env):
        """标准 = 清 AI智洗位 + 关云感温。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "32", "powerStat": "1"},  # AI智洗开
        )
        coord.runtime.smart_temp["d1"] = {"isEnabled": 1}
        coord.async_set_smart_temp = AsyncMock()
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("标准")
        entity.async_send.assert_awaited_once_with({"func_swit1": "0", "powerStat": "1"})
        coord.async_set_smart_temp.assert_awaited_once_with("d1", False)

    async def test_set_operation_mode_standard_keeps_other_bits(self, env):
        """标准只清 AI智洗位：一键预热等其他物理位保留。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_switch": "40", "func_swit1": "40", "powerStat": "1"},
        )
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        # func_swit1=40（节能洗|AI智洗）：只清 AI智洗位 -> 8（节能洗保留）
        await entity.async_set_operation_mode("标准")
        entity.async_send.assert_awaited_once_with({"func_swit1": "8", "powerStat": "1"})

    async def test_set_operation_mode_already_on(self, env):
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "32", "powerStat": "1"},  # AI智洗已置位
        )
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("AI智洗")
        entity.async_send.assert_not_awaited()

    async def test_set_operation_mode_unknown(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("不存在")
        entity.async_send.assert_not_awaited()

    async def test_set_operation_mode_unknown(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_operation_mode("不存在")
        entity.async_send.assert_not_awaited()


class TestPowerSwitch:
    def _entity(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        return integration.switch.VattiPowerSwitch(coord, device, spec)

    def test_is_on(self, env):
        assert self._entity(env).is_on is True

    def test_is_on_when_off(self, env):
        _integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(device_id="d1", props={"powerStat": "0"})
        assert self._entity(env).is_on is False

    async def test_turn_on(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_turn_on()
        entity.async_send.assert_awaited_with({"powerStat": "1"})

    async def test_turn_off(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_turn_off()
        entity.async_send.assert_awaited_with({"powerStat": "0"})


class TestBitSwitch:
    def _entity(self, env, bit=2):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        bit_spec = integration.device.BitSpec("func_switch", bit, f"bit{bit}")
        return integration.switch.VattiBitSwitch(coord, device, spec, bit_spec)

    def test_is_on(self, env):
        # func_switch=40 -> bit3 on, bit2 off
        assert self._entity(env, 3).is_on is True
        assert self._entity(env, 2).is_on is False

    async def test_turn_on_set_bit(self, env):
        entity = self._entity(env, 2)
        entity.async_send = AsyncMock()
        await entity.async_turn_on()
        # 40 | 4 = 44
        entity.async_send.assert_awaited_once_with({"func_switch": "44"})

    async def test_turn_off_clears_bit(self, env):
        entity = self._entity(env, 3)
        entity.async_send = AsyncMock()
        await entity.async_turn_off()
        # 40 & ~8 = 32
        entity.async_send.assert_awaited_once_with({"func_switch": "32"})

    async def test_no_op_when_unchanged(self, env):
        entity = self._entity(env, 3)
        entity.async_send = AsyncMock()
        await entity.async_turn_on()  # 已置位
        entity.async_send.assert_not_awaited()

    async def test_func_swit2_mutex_clears_partner(self, env):
        """开节能洗（func_swit1 bit3）时同指令清除一键增容（func_swit2 bit2）。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "0", "func_swit2": "4"},  # 增容开
        )
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        bit_spec = integration.device.BitSpec("func_swit1", 3, "节能洗")
        entity = integration.switch.VattiBitSwitch(coord, device, spec, bit_spec)
        entity.async_send = AsyncMock()
        # 抓包写法：{"func_swit2":"0","func_swit1":"8"}（一帧两字段）
        await entity.async_turn_on()
        entity.async_send.assert_awaited_once_with(
            {"func_swit1": "8", "func_swit2": "0"}
        )

    async def test_capacity_turn_on_clears_energy_wash(self, env):
        """开一键增容（func_swit2 bit2）时同指令清除节能洗（func_swit1 bit3）。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "8", "func_swit2": "0"},  # 节能洗开
        )
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        bit_spec = integration.device.BitSpec("func_swit2", 2, "一键增容")
        entity = integration.switch.VattiBitSwitch(coord, device, spec, bit_spec)
        entity.async_send = AsyncMock()
        # 抓包写法：{"func_swit1":"0","func_swit2":"4"}
        await entity.async_turn_on()
        entity.async_send.assert_awaited_once_with(
            {"func_swit2": "4", "func_swit1": "0"}
        )

    async def test_capacity_turn_on_keeps_cycle_temp(self, env):
        """开增容不清循环恒温：增容↔循环恒温的互斥由设备固件处理
        （App 抓包开增容发 func_swit2=12 保留循环恒温位）。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "0", "func_swit2": "8"},  # 循环恒温开
        )
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        bit_spec = integration.device.BitSpec("func_swit2", 2, "一键增容")
        entity = integration.switch.VattiBitSwitch(coord, device, spec, bit_spec)
        entity.async_send = AsyncMock()
        # 8 | 4 = 12：循环恒温位保留
        await entity.async_turn_on()
        entity.async_send.assert_awaited_once_with({"func_swit2": "12"})

    async def test_mutex_not_triggered_on_turn_off(self, env):
        """互斥只在开启时联动，关闭不发送额外字段。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1",
            props={"func_swit1": "8", "func_swit2": "4"},
        )
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        bit_spec = integration.device.BitSpec("func_swit1", 3, "节能洗")
        entity = integration.switch.VattiBitSwitch(coord, device, spec, bit_spec)
        entity.async_send = AsyncMock()
        await entity.async_turn_off()
        entity.async_send.assert_awaited_once_with({"func_swit1": "0"})

    def test_ai_wash_and_smart_temp_have_no_switch_entity(self, env):
        """AI智洗/智慧云感温不再出独立开关：统一由模式选择器切换。"""
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        entities = integration.switch._heater_bit_switches(coord, device, spec)
        names = {e._attr_name for e in entities}
        # 位开关只剩：一键预热/瀑布浴/节能洗/一键增容/循环恒温
        assert names == {
            "一键预热", "瀑布浴", "节能洗", "一键增容", "循环恒温",
        }
        assert not hasattr(integration.switch, "VattiSmartTempSwitch")


class TestBinarySensor:
    def _online(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        return integration.binary_sensor.VattiOnlineSensor(coord, device, spec)

    def _fault(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        return integration.binary_sensor.VattiFaultSensor(coord, device, spec)

    def test_online_true(self, env):
        assert self._online(env).is_on is True

    def test_online_false_when_device_offline(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        device.online = False
        spec = coord.runtime.specs["d1"]
        entity = integration.binary_sensor.VattiOnlineSensor(coord, device, spec)
        assert entity.is_on is False

    def test_fault_off(self, env):
        assert self._fault(env).is_on is False

    def test_fault_on(self, env):
        _integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1", props={"master_err": "1", "err_lock": "0"}
        )
        assert self._fault(env).is_on is True


class TestSensors:
    def test_temperature_sensor(self, env):
        entity = _make_sensor(env, "owater_temp", device_class="temperature", unit="°C")
        assert entity.native_value == 40.0

    def test_state_string_field(self, env):
        entity = _make_sensor(env, "func_switch")
        assert entity.native_value == "40"

    def test_rssi_percentage_app_semantics(self, env):
        """WiFi 信号按 App 口径换算百分比（-60dBm -> 45.45%）。"""
        integration, coord, _client = env
        state = coord.runtime.states["d1"]
        entity = _make_sensor(env, "rssi", unit="%")
        assert entity.native_value == 46.36  # (-59+110)/110*100
        state.props["rssi"] = "-60"
        assert entity.native_value == 45.45  # 抓包比对：App 同值显示 45.45%
        state.props["rssi"] = "-110"
        assert entity.native_value == 0.0
        state.props["rssi"] = "0"
        assert entity.native_value == 100.0
        state.props["rssi"] = "-200"
        # 超界钳制到 0-100
        assert entity.native_value == 0.0
        state.props["rssi"] = "abc"
        assert entity.native_value == "abc"

    def test_sensor_reports_timestamp(self, env):
        """快照字段的上报时间进入属性；无时间戳字段为空串。"""
        from datetime import datetime

        integration, coord, _client = env
        state = coord.runtime.states["d1"]
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        entity = _make_sensor(env, "rssi", unit="%")
        _ = integration, spec
        assert entity.extra_state_attributes["raw_value"] == "-59"
        state.props_ts["rssi"] = 1788420320570
        expected = datetime.fromtimestamp(1788420320570 / 1000).strftime("%Y-%m-%d %H:%M:%S")
        assert entity.extra_state_attributes["reported_at"] == expected
        state.props_ts["rssi"] = 0
        assert entity.extra_state_attributes["reported_at"] == ""

    def test_missing_field_unknown(self, env):
        entity = _make_sensor(env, "not_reported")
        assert entity.native_value is None

    def test_dynamic_name_prefix(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        dyn = integration.sensor._dynamic_specs(coord, device, spec)
        names = {s.identifier: s.name for s in dyn}
        assert names.get("weird_new_field") == "未标定 weird_new_field"
        # 规格内字段不会重复出现在动态列表
        assert "owater_temp" not in names

    def test_dynamic_known_field_uses_label(self, env):
        """已知拼写字段显示标定名并挂翻译键；未标定字段保持前缀。"""
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        state = coord.runtime.states["d1"]
        state.props["pwm.max"] = "100"
        state.props["babyTemp"] = "38"
        state.props["sv"] = "1"
        state.props["SoftRTimLH"] = "0"
        dyn = integration.sensor._dynamic_specs(coord, device, spec)
        by_id = {s.identifier: s for s in dyn}
        # 已标定语义：显示中文，带翻译键，默认禁用
        pwm = by_id["pwm.max"]
        assert pwm.name == "PWM 上限"
        assert pwm.key == "raw_pwmmax"
        assert pwm.default_disabled is True
        assert by_id["babyTemp"].name == "宝宝浴温度"
        assert by_id["babyTemp"].key == "raw_babytemp"
        # 语义未确认：仍保留"未标定"前缀，无翻译键
        sv = by_id["sv"]
        assert sv.name == "未标定 sv"
        assert sv.key is None
        # SoftRTimLH 与 softRTim_H 是同族拼写漂移，规范化后共用未标定名
        assert by_id["SoftRTimLH"].name == "未标定 softrtimh"


class TestEnergySensor:
    """能耗传感器：取值、单位、状态类、附加属性。"""

    def _entities(self, env):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        return {
            e._stats_attr: e
            for e in integration.sensor._energy_entities(coord, device)
        }

    def test_entities_created_for_heater(self, env):
        by_attr = self._entities(env)
        assert set(by_attr) == {
            "gas_today",
            "water_today",
            "gas_week",
            "water_week",
            "gas_year",
            "water_year",
        }

    async def test_rebuild_deduplicates_energy_entities(self, env):
        """多次重建（每轮监听触发）不得重复提交同 unique_id 的实体。

        曾因 _build() 里能耗实体未进 seen 集合，每 30 秒轮询重提 6 个
        实体，HA 打出 336 条 "does not generate unique IDs" 警告。
        """
        integration, coord, _client = env

        listeners: list = []

        def _capture_listener(cb):
            listeners.append(cb)

        coord.async_add_listener = _capture_listener
        coord.runtime.specs["d1"] = coord.runtime.specs["d1"]

        hass = MagicMock()
        hass.data = {integration.const.DOMAIN: {coord.entry.entry_id: coord}}
        entry = MagicMock()
        entry.entry_id = coord.entry.entry_id
        added_batches: list[list] = []

        def _add_entities(new_entities):
            added_batches.append(list(new_entities))

        await integration.sensor.async_setup_entry(hass, entry, _add_entities)
        assert len(listeners) == 1
        added_flat = [e for batch in added_batches for e in batch]
        # 首轮构建：规格传感器 + 动态传感器 + 6 个能耗实体，全部就绪
        energy = [
            e
            for e in added_flat
            if isinstance(e, integration.sensor.VattiEnergySensor)
        ]
        assert len(energy) == 6
        # 模拟后续每轮刷新触发的重建：不得再提交任何实体（含能耗）
        listeners[0]()
        listeners[0]()
        repeat = [e for batch in added_batches[1:] for e in batch]
        assert repeat == []
        # 全部提交里 unique_id 无重复
        uids = [e.unique_id for e in added_flat]
        assert len(uids) == len(set(uids))

    def test_values_and_units(self, env):
        integration, coord, _client = env
        from custom_components.vatti_smart_ha.coordinator import EnergyStats

        coord.runtime.energy["d1"] = EnergyStats(
            gas_today=0.12,
            water_today=0.035,
            gas_week=0.8,
            water_week=0.21,
            gas_year=16.54,
            water_year=8.845,
            gas_week_series={"2026-09-01": 0.3},
            updated_at=123.0,
        )
        by_attr = self._entities(env)
        assert by_attr["gas_today"].native_value == 0.12
        assert by_attr["gas_today"].native_unit_of_measurement == "m³"
        assert by_attr["water_today"].native_value == 0.035
        assert by_attr["water_today"].native_unit_of_measurement == "m³"
        assert by_attr["gas_week"].native_value == 0.8
        assert by_attr["water_week"].native_value == 0.21
        # 年度：气直读 m³；水由 L 换算 m³（App 显示吨）
        assert by_attr["gas_year"].native_value == 16.54
        assert by_attr["water_year"].native_value == 8.845

    def test_state_classes(self, env):
        from homeassistant.components.sensor import SensorStateClass

        by_attr = self._entities(env)
        assert by_attr["gas_today"].state_class == SensorStateClass.TOTAL_INCREASING
        assert by_attr["gas_week"].state_class == SensorStateClass.TOTAL
        assert by_attr["water_today"].state_class == SensorStateClass.TOTAL_INCREASING
        assert by_attr["water_week"].state_class == SensorStateClass.TOTAL

    def test_no_stats_unknown(self, env):
        by_attr = self._entities(env)
        assert by_attr["gas_today"].native_value is None

    def test_week_series_attribute(self, env):
        integration, coord, _client = env
        from custom_components.vatti_smart_ha.coordinator import EnergyStats

        coord.runtime.energy["d1"] = EnergyStats(
            gas_week_series={"2026-09-01": 0.3}, updated_at=5.0
        )
        by_attr = self._entities(env)
        attrs = by_attr["gas_today"].extra_state_attributes
        assert attrs["week_series"] == {"2026-09-01": 0.3}
        assert attrs["updated_at"] == 5.0
        # 产品元信息仍保留
        assert attrs["kind"] == "gas_water_heater"

    def test_energy_unique_id_scoped_by_entry(self, env):
        """unique_id 带 entry 前缀，同设备多条目不再冲突。"""
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        by_attr = {
            e._stats_attr: e
            for e in integration.sensor._energy_entities(coord, device)
        }
        assert by_attr["gas_today"].unique_id == f"{coord.entry.entry_id}_d1_energy_gas_today"

    def test_online_sensor_reads_device_list_status(self, env):
        """在线状态以 device/list 为准，不受陈旧 online_status 干扰。"""
        integration, coord, _client = env
        coord.runtime.states["d1"] = DeviceState(
            device_id="d1", props={"online_status": "0"}  # 陈旧缓存
        )
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        entity = integration.binary_sensor.VattiOnlineSensor(coord, device, spec)
        # device/list status=1 -> 在线（即使物模型缓存说是 0）
        assert entity.is_on is True
        device.online = False
        assert entity.is_on is False


class TestLegacyEntityPurge:
    """旧格式 unique_id 的孤儿注册项随条目设置自动清理。"""

    class _FakeRegistry:
        def __init__(self, entries):
            from unittest.mock import MagicMock

            self.entities = entries
            self.async_remove = MagicMock()

    class _FakeEntry:
        def __init__(self, entity_id, unique_id, entry_id, platform="vatti_smart_ha"):
            from unittest.mock import MagicMock

            self.entity_id = entity_id
            self.unique_id = unique_id
            self.config_entry_id = entry_id
            self.platform = platform
            self.id = MagicMock()

    def test_purges_legacy_format_only(self, env):
        integration, coord, _client = env
        coord.entry.entry_id = "e1"
        entry_id = "e1"
        entries = {
            "sensor.old": self._FakeEntry("sensor.old", "d1_energy_gas_today", entry_id),
            "sensor.new": self._FakeEntry(
                "sensor.new", f"{entry_id}_d1_energy_gas_today", entry_id
            ),
            "switch.other_entry": self._FakeEntry(
                "switch.other_entry", "legacy_id", "other_entry"
            ),
            "binary_sensor.other_platform": self._FakeEntry(
                "binary_sensor.other_platform",
                "d1_online",
                entry_id,
                platform="other_platform",
            ),
        }
        registry = self._FakeRegistry(entries)
        from homeassistant.helpers import entity_registry as ha_er

        ha_er.async_get.return_value = registry
        integration._async_purge_legacy_entities(coord.hass, coord.entry)
        # 只有本条目名下、旧格式（无 entry 前缀）的注册项被删除
        registry.async_remove.assert_called_once_with("sensor.old")

    def test_purge_noop_when_no_legacy(self, env):
        integration, coord, _client = env
        coord.entry.entry_id = "e1"
        entry_id = "e1"
        entries = {
            "sensor.new": self._FakeEntry(
                "sensor.new", f"{entry_id}_d1_energy_gas_today", entry_id
            ),
        }
        registry = self._FakeRegistry(entries)
        from homeassistant.helpers import entity_registry as ha_er

        ha_er.async_get.return_value = registry
        integration._async_purge_legacy_entities(coord.hass, coord.entry)
        registry.async_remove.assert_not_called()


class TestFan:
    def _entity(self, env):
        integration, coord, _client = env
        device = VattiDevice.from_api(
            {"id": "hood1", "nickname": "油烟机", "productId": "XXHOOD01", "categoryName": "油烟机", "status": 1}
        )
        coord.runtime.devices["hood1"] = device
        spec = integration.device.spec_for_device(device)
        coord.runtime.specs["hood1"] = spec
        return integration.fan.VattiHoodFan(coord, device, spec)

    def test_presets(self, env):
        entity = self._entity(env)
        assert entity.preset_modes == ["低风", "中风", "高风"]

    def test_is_on_by_wind(self, env):
        entity = self._entity(env)
        coord = entity.coordinator
        coord.runtime.states["hood1"] = DeviceState(device_id="hood1", props={"wind": "2"})
        assert entity.is_on is True
        assert entity.preset_mode == "中风"

    def test_is_off_wind_zero(self, env):
        entity = self._entity(env)
        entity.coordinator.runtime.states["hood1"] = DeviceState(
            device_id="hood1", props={"wind": "0"}
        )
        assert entity.is_on is False

    async def test_set_preset(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_set_preset_mode("高风")
        entity.async_send.assert_awaited_with({"wind": "3", "powerStat": "1"})

    async def test_turn_off(self, env):
        entity = self._entity(env)
        entity.async_send = AsyncMock()
        await entity.async_turn_off()
        entity.async_send.assert_awaited_with({"wind": "0", "powerStat": "0"})


class TestSceneSwitch:
    """场景开关：实时读协调器缓存、乐观更新、云端删除置不可用。"""

    _SCENE = {
        "id": "s1",
        "sceneId": "204",
        "sceneStatus": 1,
        "vcooScene": {"sceneName": "离家模式", "sceneDesc": "desc"},
    }

    def _entity(self, env, scene=None):
        integration, coord, _client = env
        coord.client.scene_list = AsyncMock(return_value=[])
        coord.client.scene_recommend = AsyncMock(return_value=[])
        coord.runtime.scenes = [dict(scene or self._SCENE)]
        return integration.switch.VattiSceneSwitch(coord, scene or self._SCENE)

    def test_is_on_reads_live_cache(self, env):
        entity = self._entity(env)
        assert entity.is_on is True
        # 协调器刷新替换缓存后，实体读取新数据而非构造时的快照
        entity.coordinator.runtime.scenes = [{"id": "s1", "sceneStatus": 0}]
        assert entity.is_on is False

    def test_scene_removed_unavailable(self, env):
        entity = self._entity(env)
        assert entity.available is True
        entity.coordinator.runtime.scenes = []
        assert entity.available is False
        assert entity.is_on is False

    def test_unique_id_scoped_by_entry(self, env):
        entity = self._entity(env)
        assert entity.unique_id == str(entity.coordinator.entry.entry_id) + "_scene_s1"

    async def test_toggle_optimistic_update(self, env):
        integration, coord, _client = env
        coord.client.scene_set_status = AsyncMock()
        entity = self._entity(env)
        await entity.async_turn_on()
        coord.client.scene_set_status.assert_awaited_once()
        # 乐观更新写入缓存，状态立即可见
        assert entity.is_on is True
        await entity.async_turn_off()
        assert entity.is_on is False

    async def test_toggle_failure_keeps_state(self, env):
        integration, coord, _client = env
        coord.client.scene_set_status = AsyncMock(
            side_effect=VattiApiError("接口错误")
        )
        entity = self._entity(env)
        await entity.async_turn_off()  # 不应抛出
        assert entity.is_on is True  # 状态保持原样

    def test_one_key_switch_reads_live_cache(self, env):
        integration, coord, _client = env
        coord.client.scene_list = AsyncMock(return_value=[])
        coord.client.scene_recommend = AsyncMock(return_value=[])
        scene = {"id": "k1", "oneKeyScene": True, "vcooScene": {"sceneName": "回家"}}
        coord.runtime.scenes = [dict(scene)]
        entity = integration.switch.VattiOneKeySwitch(coord, scene)
        assert entity.available is True
        coord.runtime.scenes = []
        assert entity.available is False


class TestButtons:
    """刷新与重载按钮。"""

    def _make(self, env, cls):
        integration, coord, _client = env
        device = coord.runtime.devices["d1"]
        spec = coord.runtime.specs["d1"]
        return cls(coord, device, spec)

    async def test_refresh_button_pulls_device(self, env):
        integration, coord, _client = env
        coord.client.property_status = AsyncMock(
            return_value={"props": {"powerStat": "1"}, "ts": {}}
        )
        entity = self._make(env, integration.button.VattiRefreshButton)
        await entity.async_press()
        coord.client.property_status.assert_awaited_once_with("d1")

    async def test_reload_button_pulls_everything(self, env):
        integration, coord, _client = env
        from homeassistant.helpers import device_registry as ha_dr

        registry = MagicMock()
        registry.devices = {}
        ha_dr.async_get.return_value = registry
        coord.hass.config_entries.async_reload = AsyncMock()
        coord.client.family_list = AsyncMock(return_value=[{"familyId": "f2"}])
        coord.client.device_list = AsyncMock(
            return_value=[
                {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"}
            ]
        )
        coord.client.property_status = AsyncMock(
            return_value={"props": {"powerStat": "0"}, "ts": {}}
        )
        coord.runtime.family_id = "stale"
        entity = self._make(env, integration.button.VattiReloadButton)
        await entity.async_press()
        # 家庭缓存被重建，状态逐台重拉
        assert coord.runtime.family_id == "f2"
        assert coord.runtime.states["d1"].props == {"powerStat": "0"}
        # 注册表完成标定
        assert ha_dr.async_get.called

    def test_reload_button_unique_id(self, env):
        integration, coord, _client = env
        entity = self._make(env, integration.button.VattiReloadButton)
        assert entity.unique_id == f"{coord.entry.entry_id}_d1_reload"


class TestServices:
    """集成服务注册与行为。"""

    def _setup(self, integration, hass):
        hass.services.has_service = MagicMock(return_value=False)
        integration.services.async_setup_services(hass)
        handler = None
        for args, _kwargs in hass.services.async_register.call_args_list:
            if args[0] == "vatti_smart_ha" and args[1] == "reload":
                handler = args[2]
        return handler

    async def test_reload_service_reloads_all_entries(self, env):
        integration, coord, _client = env
        hass = coord.hass
        handler = self._setup(integration, hass)
        assert handler is not None
        hass.data = {"vatti_smart_ha": {"e1": coord, "e2": MagicMock()}}
        hass.config_entries.async_reload = AsyncMock()
        await handler(MagicMock())
        assert hass.config_entries.async_reload.await_count == 2

    async def test_reload_service_without_entries_raises(self, env):
        integration, coord, _client = env
        hass = coord.hass
        handler = self._setup(integration, hass)
        hass.data = {"vatti_smart_ha": {}}
        with pytest.raises(Exception):
            await handler(MagicMock())
