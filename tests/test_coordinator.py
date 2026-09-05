"""coordinator.py 逻辑测试：退避、设备分页、控制后刷新、场景同步。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.vatti_smart_ha.exceptions import VattiApiError, VattiAuthError, VattiConnectionError
from custom_components.vatti_smart_ha.models import VattiDevice
from custom_components.vatti_smart_ha.coordinator import energy_value


def _device(device_id="d1", **overrides):
    return VattiDevice.from_api({"id": device_id, "nickname": "n", "productId": "GH000174", "status": 1, **overrides})


@pytest.fixture
def coordinator(integration):
    """构造带 mock 客户端的协调器实例。"""
    hass = MagicMock()
    hass.async_create_task = lambda coro: asyncio.get_event_loop().create_task(coro)
    entry = MagicMock()
    entry.options = {}
    entry.runtime_data = integration.coordinator.VattiRuntimeData(client=MagicMock())
    client = entry.runtime_data.client
    client.family_list = AsyncMock(return_value=[{"familyId": "f1"}])
    client.device_list = AsyncMock(return_value=[])
    client.property_status = AsyncMock(return_value={"props": {}, "ts": {}})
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
    coord._confirm_handles = []
    coord._scene_task = None
    coord._energy_task = None
    coord._reload_task = None
    coord._status_failures = set()
    coord._smart_temp_tasks = set()
    coord.logger = MagicMock()
    coord.update_interval = timedelta(seconds=30)
    coord.async_update_listeners = MagicMock()
    coord.async_set_updated_data = MagicMock()
    return coord


class TestBackoff:
    def test_initial_interval(self, coordinator):
        assert coordinator._interval_seconds() == 5

    def test_apply_backoff_doubles(self, coordinator):
        coordinator._apply_backoff()
        assert coordinator._fail_streak == 1
        assert coordinator.update_interval == timedelta(seconds=10)

    def test_backoff_sequence(self, coordinator):
        for expected in (10, 20, 40, 60, 60):
            coordinator._apply_backoff()
            assert coordinator.update_interval == timedelta(seconds=expected)

    def test_backoff_capped(self, coordinator):
        for _ in range(10):
            coordinator._apply_backoff()
        assert coordinator.update_interval == timedelta(seconds=60)

    def test_reset_backoff(self, coordinator):
        coordinator._apply_backoff()
        coordinator._apply_backoff()
        coordinator.reset_backoff()
        assert coordinator._fail_streak == 0
        assert coordinator.update_interval == timedelta(seconds=5)

    def test_options_interval(self, coordinator):
        coordinator.entry.options = {"poll_interval": 55}
        assert coordinator._interval_seconds() == 55
        coordinator.reset_backoff()
        assert coordinator.update_interval == timedelta(seconds=55)

    def test_options_interval_clamped(self, coordinator):
        """旧配置存的超范围值（此前的 10–600）自动收敛到 1–60。"""
        coordinator.entry.options = {"poll_interval": 600}
        assert coordinator._interval_seconds() == 60
        coordinator.entry.options = {"poll_interval": 0}
        assert coordinator._interval_seconds() == 1


class TestUpdateData:
    async def test_success_collects_states(self, coordinator):
        coordinator.client.device_list.return_value = [
            {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"},
            {"id": "d2", "productId": "GH000174", "status": 1, "nickname": "b"},
        ]
        coordinator.client.property_status.side_effect = [
            {"props": {"owater_temp": "40"}, "ts": {"owater_temp": 1}},
            {"props": {"owater_temp": "41"}, "ts": {}},
        ]
        result = await coordinator._async_update_data()
        assert result["d1"].props == {"owater_temp": "40"}
        assert result["d2"].props == {"owater_temp": "41"}
        assert coordinator.runtime.family_id == "f1"
        assert set(coordinator.runtime.devices) == {"d1", "d2"}

    async def test_single_device_failure_does_not_fail_update(self, coordinator):
        coordinator.client.device_list.return_value = [
            {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"},
            {"id": "d2", "productId": "GH000174", "status": 1, "nickname": "b"},
        ]

        async def _props(device_id):
            if device_id == "d1":
                raise VattiConnectionError("timeout")
            return {"props": {"ok": "1"}, "ts": {}}

        coordinator.client.property_status.side_effect = _props
        result = await coordinator._async_update_data()
        assert "d2" in result
        assert "d1" not in result

    async def test_auth_error_raises_config_entry_auth_failed(self, coordinator):
        import homeassistant.exceptions as ha_exceptions

        coordinator.client.device_list.side_effect = VattiAuthError("token 失效")
        with pytest.raises(ha_exceptions.ConfigEntryAuthFailed):
            await coordinator._async_update_data()

    async def test_connection_error_raises_update_failed(self, coordinator):
        import homeassistant.helpers.update_coordinator as uc

        coordinator.client.family_list.side_effect = VattiConnectionError("down")
        with pytest.raises(uc.UpdateFailed):
            await coordinator._async_update_data()
        # 退避已生效（5s 起步，首个失败翻倍到 10s）
        assert coordinator.update_interval == timedelta(seconds=10)

    async def test_api_error_raises_update_failed(self, coordinator):
        import homeassistant.helpers.update_coordinator as uc

        coordinator.client.family_list.side_effect = VattiApiError("boom", code=500)
        with pytest.raises(uc.UpdateFailed):
            await coordinator._async_update_data()

    async def test_no_family_raises(self, coordinator):
        import homeassistant.helpers.update_coordinator as uc

        coordinator.client.family_list.return_value = []
        with pytest.raises(uc.UpdateFailed):
            await coordinator._async_update_data()

    async def test_family_id_field_preferred(self, coordinator):
        """真实报文主键是 familyId（抓包确认），id 只是兜底。"""
        coordinator.client.family_list.return_value = [
            {"familyId": "fam_real", "name": "家"}
        ]
        assert await coordinator._async_resolve_family() == "fam_real"

    async def test_family_missing_both_fields_raises(self, coordinator):
        import homeassistant.helpers.update_coordinator as uc

        coordinator.client.family_list.return_value = [{"name": "家"}]
        with pytest.raises(uc.UpdateFailed):
            await coordinator._async_update_data()


class TestDevicePaging:
    async def test_pagination_stops_on_short_page(self, coordinator):
        coordinator.client.device_list.side_effect = [
            [{"id": f"d{i}", "productId": "GH000174", "status": 1, "nickname": "n"} for i in range(200)],
            [{"id": "d_last", "productId": "GH000174", "status": 1, "nickname": "n"}],
        ]
        devices = await coordinator._async_refresh_devices("f1")
        assert len(devices) == 201
        assert coordinator.client.device_list.await_count == 2

    async def test_pagination_stops_on_empty(self, coordinator):
        coordinator.client.device_list.side_effect = [[], [], []]
        devices = await coordinator._async_refresh_devices("f1")
        assert devices == []
        assert coordinator.client.device_list.await_count == 1

    async def test_invalid_entries_skipped(self, coordinator):
        coordinator.client.device_list.return_value = [
            {"productId": "GH000174"},  # 无 id
            {"id": "ok", "productId": "GH000174", "status": 1, "nickname": "n"},
        ]
        devices = await coordinator._async_refresh_devices("f1")
        assert [d.device_id for d in devices] == ["ok"]


class TestCommand:
    @pytest.fixture(autouse=True)
    def _device_state(self, coordinator, integration):
        """预置一台带状态缓存的热水器。"""
        device = VattiDevice.from_api(
            {"id": "d1", "nickname": "热水器", "productId": "GH000174", "status": 1}
        )
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = integration.device.spec_for_device(device)
        coordinator.runtime.states["d1"] = integration.models.DeviceState(
            device_id="d1", props={"powerStat": "0"}
        )

    async def test_send_command_optimistic_then_confirm(self, coordinator):
        coordinator.client.device_rrpc = AsyncMock()
        coordinator.client.property_status = AsyncMock(
            return_value={"props": {"powerStat": "0"}, "ts": {"powerStat": 0}}
        )
        coordinator.async_update_listeners = MagicMock()

        await coordinator.async_send_command(
            "d1", {"powerStat": 1, "controller": "1", "timeout": 5000}
        )
        # 乐观回显：指令值立即进入状态缓存（信封字段除外），旧值不覆盖
        assert coordinator.runtime.states["d1"].props["powerStat"] == "1"
        coordinator.async_update_listeners.assert_called_once()
        # 延时确认已调度；立即不做状态拉取
        from homeassistant.helpers import event as ha_event

        ha_event.async_call_later.assert_called()
        args = ha_event.async_call_later.call_args.args
        assert args[1] == 2.0
        assert coordinator.client.property_status.await_count == 0

        # 确认刷新以设备真实上报为准
        confirm = args[2]
        await confirm(None)
        assert coordinator.runtime.states["d1"].props == {"powerStat": "0"}

    async def test_send_command_no_state_no_merge(self, coordinator):
        coordinator.client.device_rrpc = AsyncMock()
        coordinator.runtime.states.clear()
        await coordinator.async_send_command("d1", {"powerStat": 1})
        from homeassistant.helpers import event as ha_event

        ha_event.async_call_later.assert_called()
        # 没有状态缓存时不抛错
        assert "d1" not in coordinator.runtime.states

    async def test_property_status_timestamps_kept(self, coordinator):
        """快照的时间戳写入 DeviceState.props_ts，供实体展示上报时间。"""
        coordinator.client.property_status = AsyncMock(
            return_value={
                "props": {"powerStat": "1", "env_temp": "158"},
                "ts": {"powerStat": 1788420320570, "env_temp": 1786842938489},
            }
        )
        await coordinator.async_refresh_device("d1")
        state = coordinator.runtime.states["d1"]
        assert state.props_ts["env_temp"] == 1786842938489
        assert state.reported_at_str("env_temp") != ""
        # 无时间戳字段返回空串
        state.props_ts["env_temp"] = 0
        assert state.reported_at_str("env_temp") == ""

    async def test_refresh_device_swallows_errors(self, coordinator):
        coordinator.client.property_status = AsyncMock(side_effect=VattiApiError("boom"))
        await coordinator.async_refresh_device("d1")  # 不应抛出
        # 拉取失败时旧状态缓存保留（乐观值不被清掉）
        assert coordinator.runtime.states["d1"].props["powerStat"] == "0"


class TestScenes:
    async def test_refresh_scenes_caches(self, coordinator):
        coordinator.client.scene_list = AsyncMock(return_value=[{"id": "s1", "sceneStatus": 1}])
        coordinator.client.scene_recommend = AsyncMock(return_value=[{"sceneId": 204}])
        scenes = await coordinator.async_refresh_scenes()
        assert scenes == [{"id": "s1", "sceneStatus": 1}]
        assert coordinator.runtime.scenes_recommended == [{"sceneId": 204}]

    async def test_refresh_scenes_failure_returns_cache(self, coordinator):
        coordinator.runtime.scenes = [{"id": "cached"}]
        coordinator.client.scene_list = AsyncMock(side_effect=VattiConnectionError("down"))
        assert await coordinator.async_refresh_scenes() == [{"id": "cached"}]

    async def test_set_scene_status_passes_ids(self, coordinator):
        coordinator.runtime.scenes = [
            {
                "id": "s1",
                "sceneId": "204",
                "sceneStatus": 0,
                "conditionDeviceId": "c1",
                "executionDeviceId": "e1",
            }
        ]
        coordinator.client.scene_set_status = AsyncMock()
        coordinator.client.scene_list = AsyncMock(return_value=[])
        await coordinator.async_set_scene_status("s1", True)
        coordinator.client.scene_set_status.assert_awaited_once_with(
            "f1", "204", True, condition_device_id="c1", execution_device_id="e1"
        )

    async def test_periodic_scene_sync(self, coordinator):
        coordinator.entry.options = {"enable_cloud_scenes": True}
        coordinator.client.device_list.return_value = []
        coordinator.client.scene_list = AsyncMock(return_value=[])
        coordinator.client.scene_recommend = AsyncMock(return_value=[])
        # 第 5 个周期触发场景同步
        for _ in range(5):
            await coordinator._async_update_data()
        await asyncio.sleep(0)
        coordinator.client.scene_list.assert_awaited()

    async def test_no_periodic_sync_when_disabled(self, coordinator):
        coordinator.entry.options = {"enable_cloud_scenes": False}
        coordinator.client.device_list.return_value = []
        coordinator.client.scene_list = AsyncMock(return_value=[])
        for _ in range(6):
            await coordinator._async_update_data()
        await asyncio.sleep(0)
        coordinator.client.scene_list.assert_not_awaited()


def _patch_registry(coordinator):
    """device_registry 桩挂载，返回假注册表。"""
    registry = TestReloadAllData._FakeRegistry()
    from homeassistant.helpers import device_registry as ha_dr

    ha_dr.async_get.return_value = registry
    return registry


class TestReloadAllData:
    """手动全量重载：设备清单 + 注册表标定 + 状态 + 场景 + 能耗。"""

    class _FakeRegistry:
        """device_registry 桩：记录注册调用，支持按 id 移除。"""

        def __init__(self):
            from unittest.mock import MagicMock

            self.devices = {}
            self.created = []

        def async_get_or_create(self, **kwargs):
            self.created.append(kwargs)
            from unittest.mock import MagicMock

            entry = MagicMock()
            entry.config_entries = {kwargs["config_entry_id"]}
            # identifiers 是 frozenset，可直接作 dict 键
            entry.identifiers = frozenset(kwargs["identifiers"])
            self.devices[entry.identifiers] = entry
            return entry

        def async_remove_device(self, device_id):
            self.devices.pop(device_id, None)

    def _patch_registry(self, coordinator):
        from homeassistant.helpers import device_registry as ha_dr

        registry = self._FakeRegistry()
        ha_dr.async_get.return_value = registry
        return registry

    async def test_reload_rebuilds_everything(self, coordinator):
        registry = self._patch_registry(coordinator)
        coordinator.hass.config_entries.async_reload = AsyncMock()
        coordinator.client.family_list = AsyncMock(
            return_value=[{"familyId": "f9"}]
        )
        coordinator.client.device_list = AsyncMock(
            return_value=[
                {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"}
            ]
        )
        coordinator.client.property_status = AsyncMock(
            return_value={"props": {"powerStat": "1"}, "ts": {"powerStat": 1}}
        )
        coordinator.client.scene_list = AsyncMock(return_value=[])
        coordinator.runtime.family_id = "stale_family"
        coordinator.entry.options = {"enable_cloud_scenes": True}
        coordinator._poll_cycles = 7

        await coordinator.async_reload_all_data()

        # 家庭缓存被清掉并重新解析
        assert coordinator.runtime.family_id == "f9"
        # 设备清单重建，状态逐台写入
        assert "d1" in coordinator.runtime.devices
        assert coordinator.runtime.states["d1"].props == {"powerStat": "1"}
        # 注册表已标定：新设备注册，厂商/型号写入
        assert registry.created and registry.created[0]["name"] == "a"
        assert registry.created[0]["model"] == coordinator.runtime.devices["d1"].model
        # 周期计数归零，下个轮询周期即同步场景与能耗
        assert coordinator._poll_cycles == 0
        await asyncio.sleep(0)
        coordinator.client.scene_list.assert_awaited()

    async def test_reload_removes_stale_registry_devices(self, coordinator):
        """云端已删除的设备：注册表移除且自动重载条目清理实体。"""
        from unittest.mock import MagicMock

        registry = self._patch_registry(coordinator)
        stale = MagicMock()
        stale.id = "reg-gone"
        stale.config_entries = {coordinator.entry.entry_id}
        stale.identifiers = frozenset({("vatti_smart_ha", "gone")})
        # 真实注册表按 device_id 索引；桩以 identifiers 为键，移除时同步
        registry.devices[frozenset({("vatti_smart_ha", "gone")})] = stale
        _orig_remove = registry.async_remove_device

        def _remove(device_id):
            _orig_remove(device_id)
            for key, entry in list(registry.devices.items()):
                if entry.id == device_id:
                    registry.devices.pop(key)

        registry.async_remove_device = _remove

        coordinator.hass.config_entries.async_reload = AsyncMock()
        coordinator.client.family_list = AsyncMock(return_value=[{"familyId": "f1"}])
        coordinator.client.device_list = AsyncMock(
            return_value=[
                {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"}
            ]
        )
        coordinator.client.property_status = AsyncMock(
            return_value={"props": {}, "ts": {}}
        )
        await coordinator.async_reload_all_data()
        # 陈旧设备已从注册表移除
        assert frozenset({("vatti_smart_ha", "gone")}) not in registry.devices
        # 设备清单有变化，调度了条目重载
        coordinator.hass.config_entries.async_reload.assert_called_with(
            coordinator.entry.entry_id
        )

    async def test_reload_single_failure_keeps_old_state(self, coordinator):
        _patch_registry(coordinator)
        coordinator.hass.config_entries.async_reload = AsyncMock()
        coordinator.client.family_list = AsyncMock(return_value=[{"familyId": "f1"}])
        coordinator.client.device_list = AsyncMock(
            return_value=[
                {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"}
            ]
        )
        coordinator.client.property_status = AsyncMock(
            side_effect=VattiConnectionError("down")
        )
        # 预置旧状态，重载失败时保留
        from custom_components.vatti_smart_ha.models import DeviceState

        old = DeviceState(device_id="d1", props={"powerStat": "0"})
        coordinator.runtime.states["d1"] = old
        await coordinator.async_reload_all_data()
        assert coordinator.runtime.states["d1"] is old


class TestScheduledReload:
    """定时全量重载（reload_interval 选项）。"""

    def test_reload_due_respects_interval(self, coordinator):
        import time as time_mod

        coordinator.entry.options = {"reload_interval": 1800}
        coordinator._last_reload_at = time_mod.time() - 60
        assert coordinator._reload_due() is False
        coordinator._last_reload_at = time_mod.time() - 1801
        assert coordinator._reload_due() is True

    def test_reload_disabled_when_zero(self, coordinator):
        coordinator.entry.options = {"reload_interval": 0}
        coordinator._last_reload_at = 0.0
        assert coordinator._reload_due() is False

    async def test_poll_triggers_scheduled_reload(self, coordinator):
        _patch_registry(coordinator)
        coordinator.hass.config_entries.async_reload = AsyncMock()
        coordinator.client.device_list = AsyncMock(
            return_value=[
                {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "a"}
            ]
        )
        coordinator.entry.options = {"reload_interval": 300}
        coordinator._last_reload_at = 0.0
        await coordinator._async_update_data()
        # 重载标记已刷新，重载任务已排入
        assert coordinator._last_reload_at > 0.0
        assert coordinator._reload_task is not None
        # 等后台重载跑完再验证全量流程执行过
        await asyncio.wait_for(coordinator._reload_task, timeout=2)
        assert coordinator.client.property_status.await_count >= 1


class TestEnergy:
    """能耗统计解析与刷新。"""

    @pytest.fixture(autouse=True)
    def _heater(self, coordinator, integration):
        """注册一台燃气热水器供能耗刷新遍历。"""
        device = VattiDevice.from_api(
            {"id": "d1", "nickname": "热水器", "productId": "GH000174", "status": 1}
        )
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = integration.device.spec_for_device(device)

    def test_energy_value_numbers(self):
        assert energy_value(0.07) == 0.07
        assert energy_value(3) == 3.0
        assert energy_value("1.5") == 1.5
        assert energy_value({"value": 12}) == 12.0
        assert energy_value(None) is None
        assert energy_value(True) is None
        assert energy_value("abc") is None

    async def test_refresh_energy_for_heater(self, coordinator):
        """ecm 响应：气 0.01 m³ 定点、水 m³ 直读；本周=当前周桶、今日=今天明细。"""
        from datetime import date

        today = date.today()
        today_detail = {"month": today.month, "day": today.day, "value": 15.0}
        buckets_gas = [
            {
                "time": "2026-08-24",
                "value": 178.0,
                "details": [
                    {"month": 8, "day": 24, "value": 10.0},
                    {"month": 8, "day": 25, "value": 23.0},
                ],
            },
            {
                "time": "2026-08-31",
                "value": 99.0,
                "beginMonth": 8,
                "endMonth": today.month,
                "endDay": today.day,
                "details": [
                    {"month": today.month, "day": max(today.day - 1, 1), "value": 21.0},
                    today_detail,
                ],
            },
        ]
        buckets_water = [
            {
                "time": "2026-08-31",
                "value": 0.2,
                "beginMonth": 8,
                "endMonth": today.month,
                "endDay": today.day,
                "details": [{"month": today.month, "day": today.day, "value": 0.02}],
            }
        ]
        coordinator.client.energy_overview = AsyncMock(
            side_effect=[
                {"year_gas": 16.54, "year_water": 8845.0, "buckets": buckets_gas},
                {"year_gas": 16.54, "year_water": 8845.0, "buckets": buckets_water},
            ]
        )
        await coordinator._async_refresh_energy(list(coordinator.runtime.devices.values()))
        stats = coordinator.runtime.energy["d1"]
        # 年度：气直读；水 8845 L -> 8.845 m³
        assert stats.gas_year == 16.54
        assert stats.water_year == 8.845
        # 本周 = 当前周桶的值（不是 6 桶求和），气按 0.01 换算
        assert stats.gas_week == 0.99
        assert stats.gas_today == 0.15
        assert stats.gas_week_series["2026-08-31"] == 0.99
        assert stats.gas_week_series["2026-08-24"] == 1.78
        # 水：直读
        assert stats.water_week == 0.2
        assert stats.water_today == 0.02
        assert stats.updated_at > 0

    async def test_refresh_energy_today_missing_is_zero(self, coordinator):
        """周桶里没有今天的明细（当天尚无上报）时，今日值按 0 处理。"""
        buckets = [
            {
                "time": "2026-08-31",
                "value": 99.0,
                "details": [{"month": 8, "day": 31, "value": 30.0}],
            }
        ]
        coordinator.client.energy_overview = AsyncMock(
            return_value={"year_gas": 16.54, "year_water": 8845.0, "buckets": buckets}
        )
        await coordinator._async_refresh_energy(list(coordinator.runtime.devices.values()))
        stats = coordinator.runtime.energy["d1"]
        # 无今天的明细但桶存在：今日 0，本周取桶值
        assert stats.gas_today == 0.0
        assert stats.gas_week == 0.99

    async def test_refresh_energy_failure_keeps_old(self, coordinator):
        coordinator.client.energy_overview = AsyncMock(
            side_effect=[
                {"year_gas": 16.54, "year_water": 8845.0, "buckets": []},
                {"year_gas": 16.54, "year_water": 8845.0, "buckets": []},
            ]
        )
        await coordinator._async_refresh_energy(list(coordinator.runtime.devices.values()))
        # 第二次拉取失败，旧值保留
        coordinator.client.energy_overview = AsyncMock(
            side_effect=VattiConnectionError("down")
        )
        await coordinator._async_refresh_energy(list(coordinator.runtime.devices.values()))
        stats = coordinator.runtime.energy["d1"]
        assert stats.updated_at > 0

    async def test_periodic_energy_refresh_triggered(self, coordinator):
        # 每页都返回同一设备（列表末尾有该设备时 app 也是翻页探底）
        coordinator.client.device_list.side_effect = None
        coordinator.client.device_list.return_value = [
            {"id": "d1", "productId": "GH000174", "status": 1, "nickname": "x"}
        ]
        coordinator.client.energy_overview = AsyncMock(
            return_value={"year_gas": 0, "year_water": 0, "buckets": []}
        )
        for _ in range(5):
            await coordinator._async_update_data()
        await asyncio.sleep(0)
        coordinator.client.energy_overview.assert_awaited()


class TestSmartTemp:
    """智慧云感温云端开关：状态同步与控制。"""

    _ADJ = [
        {"idx": "0", "heaterTemp": 46, "weatherTemp": "0"},
        {"idx": "1", "heaterTemp": 46, "weatherTemp": "10"},
    ]

    async def test_refresh_smart_temp_stores_config(self, coordinator):
        """燃气热水器的云感温配置写入 runtime.smart_temp。"""
        device = _device()
        device.device_name = "demoDeviceName001"
        device.product_key = "i9m1bXfDFP5"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = MagicMock(kind="gas_water_heater")
        coordinator.client.query_smart_temp = AsyncMock(
            return_value={"isEnabled": 0, "tempAdjData": self._ADJ}
        )
        await coordinator.async_refresh_smart_temp()
        entry = coordinator.runtime.smart_temp["d1"]
        assert entry["isEnabled"] == 0
        assert entry["tempAdjData"] == self._ADJ
        assert entry["updated_at"] > 0

    async def test_refresh_skips_device_without_name(self, coordinator):
        """deviceName 缺失的设备不发起查询。"""
        coordinator.runtime.devices["d1"] = _device()
        coordinator.runtime.specs["d1"] = MagicMock(kind="gas_water_heater")
        coordinator.client.query_smart_temp = AsyncMock()
        await coordinator.async_refresh_smart_temp()
        coordinator.client.query_smart_temp.assert_not_awaited()

    async def test_refresh_skips_non_heater(self, coordinator):
        """非热水器品类不查询云感温。"""
        device = _device()
        device.device_name = "name1"
        device.product_key = "pk1"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = MagicMock(kind="gas_stove")
        coordinator.client.query_smart_temp = AsyncMock()
        await coordinator.async_refresh_smart_temp()
        coordinator.client.query_smart_temp.assert_not_awaited()

    async def test_refresh_failure_keeps_old(self, coordinator):
        device = _device()
        device.device_name = "name1"
        device.product_key = "pk1"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = MagicMock(kind="gas_water_heater")
        coordinator.runtime.smart_temp["d1"] = {
            "isEnabled": 1, "tempAdjData": self._ADJ, "updated_at": 1.0,
        }
        coordinator.client.query_smart_temp = AsyncMock(
            side_effect=VattiConnectionError("down")
        )
        await coordinator.async_refresh_smart_temp()
        entry = coordinator.runtime.smart_temp["d1"]
        assert entry["isEnabled"] == 1
        assert entry["updated_at"] == 1.0

    async def test_set_smart_temp_optimistic_and_confirm(self, coordinator):
        """开关成功后乐观回显 isEnabled，并触发确认刷新。"""
        device = _device()
        device.device_name = "name1"
        device.product_key = "pk1"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.specs["d1"] = MagicMock(kind="gas_water_heater")
        coordinator.runtime.smart_temp["d1"] = {"isEnabled": 0}
        coordinator.client.save_smart_temp = AsyncMock()
        coordinator.client.query_smart_temp = AsyncMock(
            return_value={"isEnabled": 1, "tempAdjData": self._ADJ}
        )
        # mock 吞掉协程参数会产生 never-awaited 噪音，改为直接关闭
        coordinator.spawn_task = MagicMock(side_effect=lambda coro: coro.close())
        await coordinator.async_set_smart_temp("d1", True)
        coordinator.client.save_smart_temp.assert_awaited_once_with(
            "name1", "pk1", True, temp_adj_data=None
        )
        assert coordinator.runtime.smart_temp["d1"]["isEnabled"] == 1
        coordinator.async_update_listeners.assert_called()
        # 确认刷新已调度
        coordinator.spawn_task.assert_called_once()

    async def test_set_smart_temp_noop_when_same(self, coordinator):
        """目标状态与缓存一致时不发请求。"""
        device = _device()
        device.device_name = "name1"
        device.product_key = "pk1"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.smart_temp["d1"] = {"isEnabled": 1}
        coordinator.client.save_smart_temp = AsyncMock()
        await coordinator.async_set_smart_temp("d1", True)
        coordinator.client.save_smart_temp.assert_not_awaited()

    async def test_set_smart_temp_unknown_device_raises(self, coordinator):
        from custom_components.vatti_smart_ha.exceptions import VattiApiError

        with pytest.raises(VattiApiError):
            await coordinator.async_set_smart_temp("ghost", True)

    async def test_set_smart_temp_api_failure_keeps_state(self, coordinator):
        """保存接口失败：丢弃乐观标记、保留旧缓存、不上报监听者。"""
        device = _device()
        device.device_name = "name1"
        device.product_key = "pk1"
        coordinator.runtime.devices["d1"] = device
        coordinator.runtime.smart_temp["d1"] = {"isEnabled": 0}
        coordinator.client.save_smart_temp = AsyncMock(
            side_effect=VattiConnectionError("down")
        )
        listeners = coordinator.async_update_listeners
        listeners.reset_mock()
        await coordinator.async_set_smart_temp("d1", True)
        assert coordinator.runtime.smart_temp["d1"]["isEnabled"] == 0
        assert "d1" not in coordinator._smart_temp_tasks
        listeners.assert_not_called()
