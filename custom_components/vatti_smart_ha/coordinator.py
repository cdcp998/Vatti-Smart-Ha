"""DataUpdateCoordinator：设备列表与物模型属性轮询。

- 周期默认 30 秒，可在选项中调整
- 单台设备状态失败不影响整体刷新
- 连续失败时轮询间隔指数退避（30 -> 60 -> 120 ... 上限 600 秒），恢复后复位
- 捕获 VattiAuthError 后触发重新认证流程
- 运行时数据（设备表、状态表、家庭 id）挂在 entry.runtime_data 上
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Coroutine
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import VattiClient
from .const import (
    CONF_FAMILY_ID,
    CONF_RELOAD_INTERVAL,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_RELOAD_INTERVAL,
    DEVICE_PAGE_SIZE,
    DOMAIN,
    ENERGY_TYPE_GAS,
    ENERGY_TYPE_WATER,
    MANUFACTURER,
    MAX_BACKOFF_INTERVAL,
    MAX_CONCURRENT_STATUS,
    MAX_DEVICE_PAGES,
    MAX_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
)
from .device import ENERGY_KINDS, HEATER_KINDS, ProductSpec, spec_for_device
from .exceptions import VattiApiError, VattiAuthError, VattiConnectionError
from .models import DeviceState, VattiDevice

_LOGGER = logging.getLogger(__name__)

# 周期性同步的触发周期（每 5 个轮询周期一次）
_PERIODIC_SYNC_EVERY = 5

# 控制后确认刷新的延时（秒）：给设备上报新状态留出时间
CONFIRM_REFRESH_DELAY = 2.0

# rrpc 消息中的控制信封字段；不属于物模型属性，不参与乐观回显
_RRPC_ENVELOPE_KEYS = frozenset({"controller", "timeout"})
# 设备状态拉取失败告警的最小间隔（秒），避免离线设备每轮询刷 warning
_FAILURE_LOG_INTERVAL = 600


def energy_value(data: Any) -> float | None:
    """从能耗接口的归一化值中提取数值；无法解析时返回 None。"""
    if data is None or isinstance(data, bool):
        return None
    if isinstance(data, (int, float)):
        return float(data)
    if isinstance(data, str):
        try:
            return float(data)
        except ValueError:
            return None
    if isinstance(data, dict):
        for key in ("value", "c", "total", "consumption", "count"):
            parsed = energy_value(data.get(key))
            if parsed is not None:
                return parsed
    return None


@dataclass
class EnergyStats:
    """单设备用气/用水统计（数据来自 veetouch ecm，单位均为 m³）。

    气的周桶/日明细原始值为 0.01 m³，水的直接为 m³，刷新时已换算。
    年度汇总同样来自 ecm：气直读 m³，水 L 换算 m³（App 显示吨）。
    """

    gas_today: float | None = None
    water_today: float | None = None
    gas_week: float | None = None
    water_week: float | None = None
    gas_year: float | None = None
    water_year: float | None = None
    gas_week_series: dict[str, float] = field(default_factory=dict)
    water_week_series: dict[str, float] = field(default_factory=dict)
    updated_at: float = 0.0


@dataclass
class VattiRuntimeData:
    """配置条目运行时数据。"""

    client: VattiClient
    devices: dict[str, VattiDevice] = field(default_factory=dict)
    states: dict[str, DeviceState] = field(default_factory=dict)
    specs: dict[str, ProductSpec] = field(default_factory=dict)
    scenes: list[dict[str, Any]] = field(default_factory=list)
    scenes_recommended: list[dict[str, Any]] = field(default_factory=list)
    energy: dict[str, EnergyStats] = field(default_factory=dict)
    # 智慧云感温配置（云端接口，device_id -> {isEnabled, tempAdjData}）
    smart_temp: dict[str, dict[str, Any]] = field(default_factory=dict)
    family_id: str | None = None


class VattiDataCoordinator(DataUpdateCoordinator[dict[str, DeviceState]]):
    """轮询家庭列表、设备列表与各设备物模型属性。"""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: VattiClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL)
            ),
        )
        self.client = client
        self.entry = entry
        # 初始间隔走与运行期一致的钳制逻辑（兼容旧配置存的超范围值）
        self._set_interval(self._interval_seconds())
        self._fail_streak = 0
        self._poll_cycles = 0
        # 上次全量重载的时间戳；用于按选项间隔自动重载
        self._last_reload_at: float = time.time()
        # 后台任务登记表：卸载条目时统一取消
        self._tasks: set[asyncio.Task] = set()
        self._scene_task: asyncio.Task | None = None
        self._energy_task: asyncio.Task | None = None
        self._reload_task: asyncio.Task | None = None
        # 控制后确认刷新的定时器句柄：卸载时取消
        self._confirm_handles: list[Any] = []
        # 持续拉取失败的设备集合：首次失败 warning，之后 debug
        self._status_failures: set[str] = set()
        # 云感温开关的下发在途标记：避免刷新覆盖乐观回显
        self._smart_temp_tasks: set[str] = set()

    @property
    def runtime(self) -> VattiRuntimeData:
        """运行时数据快捷访问。"""
        return self.entry.runtime_data

    def _interval_seconds(self) -> float:
        """轮询间隔：条目选项值钳制到 MIN–MAX（旧配置的超范围值自动收敛）。"""
        try:
            value = int(
                self.entry.options.get("poll_interval", DEFAULT_POLL_INTERVAL)
            )
        except (TypeError, ValueError):
            return DEFAULT_POLL_INTERVAL
        return float(max(MIN_POLL_INTERVAL, min(MAX_POLL_INTERVAL, value)))

    def spawn_task(self, coro: Coroutine[Any, Any, Any]) -> None:
        """创建后台任务并登记，卸载/关闭时统一取消。"""
        task = self.hass.async_create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _spawn_periodic(
        self, attr: str, coro: Coroutine[Any, Any, Any]
    ) -> None:
        """周期性后台任务：上一轮未完成时跳过本轮，避免任务堆积。"""
        pending = getattr(self, attr)
        if pending is not None and not pending.done():
            return
        task = self.hass.async_create_task(coro)
        setattr(self, attr, task)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def async_cancel_background_tasks(self) -> None:
        """取消所有已登记的后台任务与定时器（卸载条目时调用）。"""
        for handle in self._confirm_handles:
            handle()
        self._confirm_handles.clear()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def reset_backoff(self) -> None:
        """恢复常规轮询间隔（例如控制成功后）。"""
        self._fail_streak = 0
        self._set_interval(self._interval_seconds())

    def _apply_backoff(self) -> None:
        """连续失败时指数退避：首个失败翻倍到 2 倍间隔，封顶 MAX_BACKOFF_INTERVAL。"""
        self._fail_streak += 1
        delay = min(
            self._interval_seconds() * (2 ** self._fail_streak),
            MAX_BACKOFF_INTERVAL,
        )
        self._set_interval(delay)

    def _set_interval(self, seconds: float) -> None:
        self.update_interval = timedelta(seconds=seconds)

    async def _async_update_data(self) -> dict[str, DeviceState]:
        try:
            return await self._async_refresh_internal()
        except VattiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except VattiConnectionError as err:
            self._apply_backoff()
            raise UpdateFailed(f"网络错误: {err}") from err
        except VattiApiError as err:
            self._apply_backoff()
            raise UpdateFailed(f"接口错误: {err}") from err

    async def _async_refresh_internal(self) -> dict[str, DeviceState]:
        family_id = await self._async_resolve_family()
        devices = await self._async_refresh_devices(family_id)

        sem = asyncio.Semaphore(MAX_CONCURRENT_STATUS)
        results: dict[str, DeviceState] = {}

        async def _one(device: VattiDevice) -> None:
            async with sem:
                try:
                    snapshot = await self.client.property_status(device.device_id)
                except (VattiConnectionError, VattiApiError) as err:
                    if device.device_id in self._status_failures:
                        _LOGGER.debug(
                            "设备状态拉取失败 (%s): %s", device.name, err
                        )
                    else:
                        self._status_failures.add(device.device_id)
                        _LOGGER.warning(
                            "设备状态拉取失败 (%s): %s", device.name, err
                        )
                    return
            self._status_failures.discard(device.device_id)
            results[device.device_id] = DeviceState(
                device_id=device.device_id,
                props=snapshot["props"],
                props_ts=snapshot["ts"],
                fetched_at=time.time(),
            )

        await asyncio.gather(*(_one(d) for d in devices))
        self.runtime.states = results
        self._fail_streak = 0
        self._set_interval(self._interval_seconds())
        # 位域轨迹：每轮把关键位域值追加到配置目录日志，用于对照 App
        # 操作标定模式位（App 控制页下发走 MQTT，HTTP 抓包不可见）
        self._trace_bits(results)
        # 云感温配置（isEnabled）不在物模型快照里，单独周期同步
        self._poll_cycles += 1
        if self.entry.options.get("enable_cloud_scenes", False) and (
            self._poll_cycles % _PERIODIC_SYNC_EVERY == 0
        ):
            self._spawn_periodic("_scene_task", self.async_refresh_scenes())
        if self._poll_cycles % 2 == 1:
            self._spawn_periodic("_energy_task", self._async_refresh_energy(devices))
            # 云感温配置同步：与能耗同频（首个轮询周期即拉取，之后每
            # 2 个周期一次），避免开关初始长时间不可用
            self.spawn_task(self.async_refresh_smart_temp())
        # 定时全量重载：到间隔后由后台任务执行（不阻塞本轮状态发布）
        if self._reload_due():
            self._last_reload_at = time.time()
            self._spawn_periodic("_reload_task", self.async_reload_all_data())

        return results

    def _reload_due(self) -> bool:
        """按选项 reload_interval 判断是否到了自动全量重载的时间；0=关闭。"""
        try:
            interval = int(
                self.entry.options.get(CONF_RELOAD_INTERVAL, DEFAULT_RELOAD_INTERVAL)
            )
        except (TypeError, ValueError):
            interval = DEFAULT_RELOAD_INTERVAL
        if interval <= 0:
            return False
        return time.time() - self._last_reload_at >= interval

    async def _async_refresh_energy(self, devices: list[VattiDevice]) -> None:
        """拉取热水器/壁挂炉的用气/用水统计，失败保留旧值。

        ecm 接口一次返回年度汇总与最近 6 个周分桶（含逐日明细），气与
        水分两次调用（energyType 0/2）。口径对齐 App：
        - 本周 = 包含今天的最后一个周桶的 value（即本周一至今天的
          逐日累计，桶内 details 加总等于该值；不是 6 桶求和）；
        - 今日 = 该周桶里与今天日期匹配的逐日明细，当天尚无用气/水
          时该日明细为 0，今日值即为 0；
        - 年度 = totalYearGas/totalYearWater；
        - 气的周桶/日值为 0.01 m³ 定点，换算后统一 m³。
        """
        today = date.today()
        for device in devices:
            spec = self.runtime.specs.get(device.device_id)
            if spec is None or spec.kind not in ENERGY_KINDS:
                continue
            stats = self.runtime.energy.get(device.device_id) or EnergyStats()
            for name, energy_type in (("gas", ENERGY_TYPE_GAS), ("water", ENERGY_TYPE_WATER)):
                try:
                    overview = await self.client.energy_overview(
                        device.device_id, energy_type
                    )
                except (VattiConnectionError, VattiApiError) as err:
                    _LOGGER.debug("能耗统计拉取失败 (%s %s): %s", device.name, name, err)
                    continue
                # 年度汇总：气直读 m³；水 ecm 给 L，换算 m³（App 显示吨）
                if name == "gas":
                    stats.gas_year = overview["year_gas"] or None
                else:
                    stats.water_year = (
                        round(overview["year_water"] / 1000.0, 3) or None
                    )
                scale = 0.01 if name == "gas" else 1.0
                series: dict[str, float] = {}
                for bucket in overview["buckets"]:
                    bucket_time = str(bucket.get("time") or "")
                    if bucket_time:
                        series[bucket_time] = round(
                            float(bucket.get("value") or 0.0) * scale, 3
                        )
                setattr(stats, f"{name}_week_series", series)
                # 本周 = 包含今天的最后一个周桶；明细缺失时取最后一个桶兜底
                current = self._current_week_bucket(overview["buckets"], today)
                if current is not None:
                    setattr(
                        stats,
                        f"{name}_week",
                        round(float(current.get("value") or 0.0) * scale, 3),
                    )
                    today_value = self._today_value(current, today)
                    setattr(
                        stats,
                        f"{name}_today",
                        round(today_value * scale, 4) if today_value is not None else 0.0,
                    )
                else:
                    setattr(stats, f"{name}_week", None)
                    setattr(stats, f"{name}_today", None)
            stats.updated_at = time.time()
            self.runtime.energy[device.device_id] = stats

    @staticmethod
    def _current_week_bucket(
        buckets: list[dict[str, Any]], today: date
    ) -> dict[str, Any] | None:
        """取覆盖今天的周桶；都不覆盖时取最后一个桶兜底。"""
        for bucket in reversed(buckets):
            details = bucket.get("details")
            if not isinstance(details, list) or not details:
                continue
            for item in details:
                try:
                    if (
                        int(item.get("month", 0)) == today.month
                        and int(item.get("day", 0)) == today.day
                    ):
                        return bucket
                except (TypeError, ValueError):
                    continue
            # 明细里没有今天：按桶的结束日期判断（beginDay/endDay 跨月）
            try:
                end_day = int(bucket.get("endDay", 0))
                end_month = int(bucket.get("endMonth", bucket.get("beginMonth", 0)))
                if (end_month, end_day) >= (today.month, today.day):
                    return bucket
            except (TypeError, ValueError):
                continue
        return buckets[-1] if buckets else None

    @staticmethod
    def _today_value(bucket: dict[str, Any], today: date) -> float | None:
        """取周桶内与今天日期匹配的日明细值；没有今天时返回 None（按 0 处理）。"""
        details = bucket.get("details")
        if not isinstance(details, list):
            return None
        for item in details:
            try:
                month, day = int(item.get("month", 0)), int(item.get("day", 0))
            except (TypeError, ValueError):
                continue
            if month == today.month and day == today.day:
                value = item.get("value")
                return float(value) if isinstance(value, (int, float)) else 0.0
        return None

    async def _async_resolve_family(self) -> str:
        """确定家庭：优先用配置里选定的 familyId，否则取第一个。

        抓包确认家庭条目的主键为 familyId（id 字段不存在）。选定的
        家庭被云端删除时回退到第一个家庭并告警，避免集成整体不可用。
        """
        if self.runtime.family_id:
            return self.runtime.family_id
        families = await self.client.family_list()
        if not families:
            raise VattiApiError("账号下没有家庭（family）")
        configured = str(self.entry.data.get(CONF_FAMILY_ID) or "")
        if configured:
            for family in families:
                if str(family.get("familyId") or family.get("id") or "") == configured:
                    self.runtime.family_id = configured
                    return configured
            _LOGGER.warning(
                "配置的家庭 %s 不在账号家庭列表中，回退到第一个家庭", configured
            )
        first = families[0]
        family_id = str(first.get("familyId") or first.get("id") or "")
        if not family_id:
            raise VattiApiError("家庭数据缺少 familyId 字段")
        self.runtime.family_id = family_id
        return family_id

    async def _async_refresh_devices(self, family_id: str) -> list[VattiDevice]:
        devices: list[VattiDevice] = []
        for _page in range(1, MAX_DEVICE_PAGES + 1):
            raw_list = await self.client.device_list(family_id, _page)
            if not raw_list:
                break
            for item in raw_list:
                try:
                    devices.append(VattiDevice.from_api(item))
                except ValueError:
                    _LOGGER.debug("忽略缺少 id 的设备条目")
            if len(raw_list) < DEVICE_PAGE_SIZE:
                break
        self.runtime.devices = {d.device_id: d for d in devices}
        self.runtime.specs = {d.device_id: spec_for_device(d) for d in devices}
        return devices

    _TRACE_FIELDS = ("powerStat", "func_switch", "func_swit1", "func_swit2")
    _TRACE_PATH = "vatti_bits_trace.log"
    _trace_last: dict[str, str] | None = None

    def _trace_bits(self, states: dict[str, DeviceState]) -> None:
        """把位域值经 executor 线程追加写入轨迹文件（位标定排查用）。

        文件 IO 不能跑在事件循环里（HA 会告警 blocking call）；只记录
        与上次不同的行，日志不会随轮询无限膨胀。
        """
        lines: list[str] = []
        stamp = datetime.now().strftime("%H:%M:%S")
        snapshot: dict[str, str] = {}
        for device_id, state in states.items():
            parts = [
                f"{name}={state.props[name]}"
                for name in self._TRACE_FIELDS
                if name in state.props
            ]
            if not parts:
                continue
            sig = " ".join(parts)
            snapshot[device_id] = sig
            last = (self._trace_last or {}).get(device_id)
            if sig != last:
                lines.append(f"{stamp} {device_id} {sig}")
        self._trace_last = snapshot
        if not lines:
            return
        path = self.hass.config.path(self._TRACE_PATH)
        try:
            self.hass.async_add_executor_job(
                self._write_trace_file, path, "\n".join(lines) + "\n"
            )
        except (OSError, RuntimeError) as err:
            _LOGGER.debug("位域轨迹写入失败: %s", err)

    @staticmethod
    def _write_trace_file(path: str, content: str) -> None:
        """executor 线程里执行的实际文件追加写。"""
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(content)

    # ------------------------------------------------------------------
    # 控制与场景
    # ------------------------------------------------------------------
    async def async_send_command(self, device_id: str, message: dict[str, Any]) -> None:
        """下发控制指令；立即乐观回显，延时确认设备真实状态。

        设备收到指令后需要数百毫秒到数秒才会把新状态上报云端，立即
        刷新只会拉回旧值，界面看起来"没反应/没保存"。因此下发成功后
        先把指令内容合并进本地状态缓存（乐观回显），再在设备上报周期
        之后做一次确认刷新，以设备真实状态为准。
        """
        await self.client.device_rrpc(device_id, message)
        self._apply_optimistic_state(device_id, message)
        self.async_update_listeners()
        # async_call_later 是 helpers.event 的模块函数，返回取消句柄
        handle = async_call_later(
            self.hass, CONFIRM_REFRESH_DELAY, self._async_confirm_state(device_id)
        )
        self._confirm_handles.append(handle)

    def _apply_optimistic_state(self, device_id: str, message: dict[str, Any]) -> None:
        """把下发的属性值合并进状态缓存；控制信封字段除外。"""
        state = self.runtime.states.get(device_id)
        if state is None:
            return
        for key, value in message.items():
            if key in _RRPC_ENVELOPE_KEYS:
                continue
            state.props[key] = str(value)
        state.fetched_at = time.time()

    def _async_confirm_state(self, device_id: str):
        """生成延时确认回调：以设备上报的真实状态覆盖乐观值。"""

        async def _run(_now: Any = None) -> None:
            await self.async_refresh_device(device_id)

        return _run

    async def async_refresh_device(self, device_id: str) -> None:
        try:
            snapshot = await self.client.property_status(device_id)
        except (VattiConnectionError, VattiApiError) as err:
            _LOGGER.debug("控制后刷新失败: %s", err)
            return
        self.runtime.states[device_id] = DeviceState(
            device_id=device_id,
            props=snapshot["props"],
            props_ts=snapshot["ts"],
            fetched_at=time.time(),
        )
        self.async_update_listeners()

    async def async_reload_all_data(self) -> None:
        """重载云端数据：设备注册表标定、家庭、设备清单、逐台状态、场景与能耗。

        与"立即刷新"不同，本方法先重新拉取家庭与设备清单（新绑定的
        设备立即可见），同步设备注册表，再逐台刷新物模型状态，最后同
        步场景与能耗统计；不重建实体平台，正常无需登出重登。设备清单
        有增减时自动重载配置条目，让实体列表同步重建。token 失效时
        HA 会自动发起重新认证。
        """
        _LOGGER.info("开始重载设备数据")
        previous_ids = set(self.runtime.devices)
        # 家庭可能被解绑/重建，清缓存强制重新解析
        self.runtime.family_id = None
        family_id = await self._async_resolve_family()
        devices = await self._async_refresh_devices(family_id)
        self._sync_device_registry(devices)

        if set(self.runtime.devices) != previous_ids:
            # 设备清单有增减：调度条目重载，实体平台随之重建
            _LOGGER.info(
                "设备清单变化（%d -> %d 台），自动重载配置条目",
                len(previous_ids),
                len(self.runtime.devices),
            )
            self.hass.async_create_task(
                self.hass.config_entries.async_reload(self.entry.entry_id)
            )

        sem = asyncio.Semaphore(MAX_CONCURRENT_STATUS)
        failures: set[str] = set()

        async def _one(device: VattiDevice) -> None:
            async with sem:
                try:
                    snapshot = await self.client.property_status(device.device_id)
                except (VattiConnectionError, VattiApiError) as err:
                    _LOGGER.warning("重载状态失败 (%s): %s", device.name, err)
                    failures.add(device.device_id)
                    return
            self.runtime.states[device.device_id] = DeviceState(
                device_id=device.device_id,
                props=snapshot["props"],
                props_ts=snapshot["ts"],
                fetched_at=time.time(),
            )

        await asyncio.gather(*(_one(d) for d in devices))
        _ = failures  # 失败设备保留旧状态缓存，下个轮询周期自动重试

        self._fail_streak = 0
        self._set_interval(self._interval_seconds())
        # 置零周期计数：下个轮询周期即同步场景与能耗统计
        self._poll_cycles = 0
        if self.entry.options.get("enable_cloud_scenes", False):
            self._spawn_periodic("_scene_task", self.async_refresh_scenes())
        self._spawn_periodic(
            "_energy_task", self._async_refresh_energy(list(self.runtime.devices.values()))
        )
        self.async_update_listeners()
        _LOGGER.info("设备数据重载完成: %d 台", len(devices))

    def _sync_device_registry(self, devices: list[VattiDevice]) -> None:
        """设备注册表与云端清单对齐。

        - 新设备：注册条目（名称/厂商/型号随云端数据更新）；
        - 已有设备：补写缺失字段；
        - 云端已删除、且仅由本条目注册的设备：从注册表移除（其实体
          随之清理；设备清单变化触发的条目重载也会重建实体列表）。
        """
        registry = dr.async_get(self.hass)
        known: set[str] = set()
        for device in devices:
            registry.async_get_or_create(
                config_entry_id=self.entry.entry_id,
                identifiers={(DOMAIN, device.device_id)},
                manufacturer=MANUFACTURER,
                name=device.name,
                model=device.model,
            )
            known.add(device.device_id)
        # 遍历用官方辅助函数（registry.devices 作映射查询已弃用，
        # HA 2027.9 起移除）；只删仅由本条目注册的设备——还挂在其它
        # 条目下的（len(config_entries) != 1）不动。
        for dev in dr.async_entries_for_config_entry(registry, self.entry.entry_id):
            config_entries = getattr(dev, "config_entries", set()) or set()
            if len(config_entries) != 1:
                continue
            for domain, device_id in getattr(dev, "identifiers", set()):
                if domain == DOMAIN and device_id not in known:
                    _LOGGER.info("移除云端已删除的设备注册项: %s", device_id)
                    registry.async_remove_device(dev.id)

    async def async_refresh_scenes(self) -> list[dict[str, Any]]:
        """拉取用户场景与推荐场景列表；失败时返回缓存。

        用户场景条目含实例 id（启停/删除用）与模板 sceneId。
        刷新成功后通知监听者，让场景实体立即读取新缓存。
        """
        try:
            family_id = await self._async_resolve_family()
            scenes = await self.client.scene_list(family_id)
            self.runtime.scenes = scenes
            try:
                self.runtime.scenes_recommended = await self.client.scene_recommend(
                    family_id
                )
            except (VattiConnectionError, VattiApiError) as err:
                _LOGGER.debug("推荐场景拉取失败: %s", err)
            self.async_update_listeners()
            return scenes
        except (VattiConnectionError, VattiApiError) as err:
            _LOGGER.warning("云端场景列表拉取失败: %s", err)
            return self.runtime.scenes

    # ------------------------------------------------------------------
    # 智慧云感温（云端开关，不占位域）
    # ------------------------------------------------------------------
    async def async_refresh_smart_temp(self) -> None:
        """拉取热水器的智慧云感温配置；失败时保留旧值。"""
        for device in self.runtime.devices.values():
            spec = self.runtime.specs.get(device.device_id)
            if spec is None or spec.kind not in HEATER_KINDS:
                continue
            if not device.device_name or not device.product_key:
                continue
            try:
                data = await self.client.query_smart_temp(
                    device.device_name, device.product_key
                )
            except (VattiConnectionError, VattiApiError) as err:
                _LOGGER.debug("云感温配置拉取失败 (%s): %s", device.name, err)
                continue
            config = self.runtime.smart_temp.setdefault(device.device_id, {})
            config["isEnabled"] = data.get("isEnabled")
            config["tempAdjData"] = data.get("tempAdjData")
            config["updated_at"] = time.time()

    async def async_set_smart_temp(self, device_id: str, enabled: bool) -> None:
        """开/关智慧云感温（saveGh00SmartAdjTemp，isEnabled 0/1）。

        App 的 save 请求携带完整 tempAdjData；若本地缓存缺失则由
        client.save_smart_temp 内部先查询回填。成功后乐观写入缓存
        （isEnabled 立即生效），并做一次确认刷新校正。
        """
        device = self.runtime.devices.get(device_id)
        if device is None:
            raise VattiApiError(f"未知设备: {device_id}")
        config = self.runtime.smart_temp.get(device_id) or {}
        current = config.get("isEnabled")
        if current is not None and bool(current) == enabled:
            return
        self._smart_temp_tasks.add(device_id)
        try:
            await self.client.save_smart_temp(
                device.device_name,
                device.product_key,
                enabled,
                temp_adj_data=config.get("tempAdjData"),
            )
        except VattiAuthError:
            self._smart_temp_tasks.discard(device_id)
            raise
        except (VattiConnectionError, VattiApiError) as err:
            self._smart_temp_tasks.discard(device_id)
            _LOGGER.error("云感温开关保存失败 (%s): %s", device.name, err)
            return
        # 乐观回显 + 确认刷新（与 RRPC 控制同节奏）
        stored = self.runtime.smart_temp.setdefault(device_id, {})
        stored["isEnabled"] = 1 if enabled else 0
        stored["updated_at"] = time.time()
        self._smart_temp_tasks.discard(device_id)
        self.async_update_listeners()
        self.spawn_task(self.async_refresh_smart_temp())

    async def async_set_scene_status(
        self, instance_id: str, status: bool
    ) -> None:
        """启停用户联动场景（sceneStatus 0/1），成功后刷新场景缓存。"""
        scene = next(
            (s for s in self.runtime.scenes if str(s.get("id")) == str(instance_id)),
            None,
        )
        family_id = self.runtime.family_id or await self._async_resolve_family()
        scene_id = str((scene or {}).get("sceneId") or "")
        await self.client.scene_set_status(
            family_id,
            scene_id,
            status,
            condition_device_id=(scene or {}).get("conditionDeviceId"),
            execution_device_id=(scene or {}).get("executionDeviceId"),
        )
        self.spawn_task(self.async_refresh_scenes())
