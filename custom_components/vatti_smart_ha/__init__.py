"""华帝智慧家集成入口。

启动顺序：
1. 构建 API 客户端并注入条目中保存的 token
2. 初始化运行时数据（entry.runtime_data）与数据协调器
3. 首次刷新失败时抛 ConfigEntryNotReady / ConfigEntryAuthFailed，
   HA 会分别做 setup 重试与自动发起重新认证
4. 转发到各实体平台并注册选项变更监听

token 独占说明：同一账号再次登录会使旧 token 失效（顶号）。集成把 token
保存在条目数据中，失效时通过重新认证流程换新，不重建实体。
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import VattiClient
from .const import (
    CONF_ENABLE_CLOUD_SCENES,
    CONF_PHONE,
    CONF_TOKEN,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import VattiDataCoordinator, VattiRuntimeData
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """设置集成。"""
    async_setup_services(hass)

    # 同账号（同手机号）重复条目防护：旧版本允许重复添加，导致实体
    # unique_id 冲突（平台拒绝加载）与双协调器并发轮询。发现旧条目
    # 时自动卸载移除，只保留当前这个。
    phone = str(entry.data.get(CONF_PHONE) or "")
    if phone:
        for existing in hass.config_entries.async_entries():
            if (
                existing.entry_id != entry.entry_id
                and existing.domain == DOMAIN
                and str(existing.data.get(CONF_PHONE) or "") == phone
            ):
                _LOGGER.warning(
                    "检测到同账号重复条目 %s，自动移除旧条目", existing.title
                )
                await hass.config_entries.async_unload(existing.entry_id)
                hass.config_entries.async_remove(existing.entry_id)

    client = VattiClient(async_get_clientsession(hass), token=entry.data[CONF_TOKEN])
    if client.token_expired():
        # token 过期时直接进入重新认证，避免无意义的首次轮询失败
        raise ConfigEntryAuthFailed("token 已过期，请重新认证")

    entry.runtime_data = VattiRuntimeData(client=client)

    coordinator = VattiDataCoordinator(hass, entry, client)
    entry.async_on_unload(coordinator.async_cancel_background_tasks)
    await coordinator.async_config_entry_first_refresh()

    if entry.options.get(CONF_ENABLE_CLOUD_SCENES, False):
        # 选项开启时立即同步一次场景列表，让场景实体尽快出现
        coordinator.spawn_task(coordinator.async_refresh_scenes())

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    # 平台搭建完成后清理旧格式 unique_id 的孤儿注册项（不带条目前缀，
    # 集成不再提供），前端"不再提供此实体"的提示随之消失
    _async_purge_legacy_entities(hass, entry)
    return True


@callback
def _async_purge_legacy_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """删除本条目下 unique_id 不带 entry_id 前缀的孤儿注册实体。

    unique_id 格式迁移（旧 `{device_id}_xxx` -> 新 `{entry_id}_{device_id}_xxx`）
    后，旧注册项成为"集成不再提供"的孤儿；三个点重载即自动删除，无需
    手动到实体注册表清理。
    """
    registry = er.async_get(hass)
    removed = 0
    for entity_entry in list(registry.entities.values()):
        if entity_entry.config_entry_id != entry.entry_id:
            continue
        if entity_entry.platform != DOMAIN:
            continue
        unique_id = entity_entry.unique_id or ""
        if unique_id.startswith(f"{entry.entry_id}_"):
            continue
        registry.async_remove(entity_entry.entity_id)
        removed += 1
    if removed:
        _LOGGER.info("已清理 %d 个旧格式实体注册项（%s）", removed, entry.title)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载实体平台并清理协调器后台任务。"""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if not hass.data.get(DOMAIN):
            async_unload_services(hass)
    return unloaded


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """选项变更后重载条目，让新的轮询间隔与场景开关生效。"""
    await hass.config_entries.async_reload(entry.entry_id)
