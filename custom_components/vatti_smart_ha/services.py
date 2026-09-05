"""集成级服务：立即刷新、重载与云端场景操作。

服务作用于全部已加载条目：
- refresh：device_id 列表逐台刷新（按 device_id 路由到所属条目）
- reload：重载全部配置条目，重建设备/状态/能耗数据（替换文件或
  异常恢复后使用，无需登出重登）
- execute_scene：优先在拥有该场景的条目上执行，找不到时回退第一个条目
"""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import VattiDataCoordinator
from .exceptions import VattiError

_LOGGER = logging.getLogger(__name__)

ATTR_SCENE_ID = "scene_id"

SERVICE_REFRESH = "refresh"
SERVICE_RELOAD = "reload"
SERVICE_EXECUTE_SCENE = "execute_scene"

REFRESH_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string]),
    }
)

SCENE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_SCENE_ID): cv.string,
    }
)


def _coordinators(hass: HomeAssistant) -> list[VattiDataCoordinator]:
    """全部已加载条目的协调器。"""
    return list(hass.data.get(DOMAIN, {}).values())


def _require_coordinators(hass: HomeAssistant) -> list[VattiDataCoordinator]:
    coordinators = _coordinators(hass)
    if not coordinators:
        raise HomeAssistantError("没有已配置的华帝智慧家条目")
    return coordinators


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """注册服务；重复注册会被 has_service 守卫跳过。"""
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def async_refresh(call: ServiceCall) -> None:
        coordinators = _require_coordinators(hass)
        unknown: set[str] = set(call.data[ATTR_DEVICE_ID])
        for coordinator in coordinators:
            owned = [
                device_id
                for device_id in call.data[ATTR_DEVICE_ID]
                if device_id in coordinator.runtime.devices
            ]
            if not owned:
                continue
            unknown.difference_update(owned)
            for device_id in owned:
                await coordinator.async_refresh_device(device_id)
        for device_id in sorted(unknown):
            _LOGGER.warning("refresh: 未找到设备 %s", device_id)

    async def async_execute_scene(call: ServiceCall) -> None:
        coordinators = _require_coordinators(hass)
        scene_id = call.data[ATTR_SCENE_ID]
        coordinator = next(
            (
                c
                for c in coordinators
                if any(str(s.get("id")) == scene_id for s in c.runtime.scenes)
            ),
            coordinators[0],
        )
        try:
            await coordinator.client.one_key_execute(scene_id)
        except VattiError as err:
            raise HomeAssistantError(f"一键场景执行失败: {err}") from err

    async def async_reload(_call: ServiceCall) -> None:
        """重载全部配置条目：重建客户端与协调器并重新拉取全部数据。

        更新集成文件后调用本服务即可生效，不需要登出重登。
        """
        entry_ids = list(hass.data.get(DOMAIN, {}).keys())
        if not entry_ids:
            raise HomeAssistantError("没有已配置的华帝智慧家条目")
        for entry_id in entry_ids:
            await hass.config_entries.async_reload(entry_id)
        _LOGGER.info("华帝智慧家条目已重载: %s", ", ".join(entry_ids))

    hass.services.async_register(
        DOMAIN, SERVICE_REFRESH, async_refresh, schema=REFRESH_SCHEMA
    )
    hass.services.async_register(DOMAIN, SERVICE_RELOAD, async_reload)
    hass.services.async_register(
        DOMAIN, SERVICE_EXECUTE_SCENE, async_execute_scene, schema=SCENE_SCHEMA
    )


@callback
def async_unload_services(hass: HomeAssistant) -> None:
    """最后一个条目卸载后移除集成服务。"""
    hass.services.async_remove(DOMAIN, SERVICE_REFRESH)
    hass.services.async_remove(DOMAIN, SERVICE_RELOAD)
    hass.services.async_remove(DOMAIN, SERVICE_EXECUTE_SCENE)
