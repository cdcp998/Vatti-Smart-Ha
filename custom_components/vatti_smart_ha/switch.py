"""开关实体：switch 平台。

按产品形态生成：
- 热水器：电源开关 + 各功能位开关（读改写位域后整值回发）
- 灶具/集成灶/壁挂炉/电热水器：电源开关
- 云端场景（可选，默认关闭）：
  - 用户联动场景 → 启停开关（sceneStatus 0/1，云端自治规则）
  - 一键场景 → 触发按钮语义的开关（执行后自动复位）
AI智洗与智慧云感温不出独立开关：二者由 water_heater 模式选择器
（AI智洗/智慧云感温/标准 三态互斥）切换。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_ENABLE_CLOUD_SCENES, DOMAIN, MANUFACTURER
from .coordinator import VattiDataCoordinator
from .device import (
    BitSpec,
    CAPACITY_ENERGY_MUTEX,
    FUNC_SWIT1_BITS,
    FUNC_SWIT2_BITS,
    HEATER_KINDS,
    OPERATION_BITS,
    ProductSpec,
)
from .entity import VattiEntity
from .exceptions import VattiError
from .models import VattiDevice

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """生成开关实体。"""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = []
    for device in coordinator.runtime.devices.values():
        spec = coordinator.runtime.specs[device.device_id]
        entities.append(VattiPowerSwitch(coordinator, device, spec))
        if spec.kind in HEATER_KINDS:
            entities.extend(_heater_bit_switches(coordinator, device, spec))
    async_add_entities(entities)

    if not entry.options.get(CONF_ENABLE_CLOUD_SCENES, False):
        return

    scene_seen: set[str] = set()
    one_key_seen: set[str] = set()

    def _build_scene_entities() -> list[SwitchEntity]:
        new_entities: list[SwitchEntity] = []
        for scene in coordinator.runtime.scenes:
            if scene.get("oneKeyScene"):
                key = str(scene.get("id") or scene.get("sceneId") or "")
                if not key or key in one_key_seen:
                    continue
                one_key_seen.add(key)
                new_entities.append(VattiOneKeySwitch(coordinator, scene))
                continue
            key = str(scene.get("id") or "")
            if not key or key in scene_seen:
                continue
            scene_seen.add(key)
            new_entities.append(VattiSceneSwitch(coordinator, scene))
        return new_entities

    async_add_entities(_build_scene_entities())
    entry.async_on_unload(
        coordinator.async_add_listener(
            lambda: async_add_entities(_build_scene_entities())
        )
    )


def _heater_bit_switches(
    coordinator, device: VattiDevice, spec: ProductSpec
) -> list[SwitchEntity]:
    """热水器的功能位开关；仅暴露已标定的模式位。

    主位域 func_switch 按 OPERATION_BITS 过滤（按位号）；func_swit1
    按 FUNC_SWIT1_BITS（节能洗）；func_swit2 按 FUNC_SWIT2_BITS
    （一键增容/循环恒温）。AI智洗与智慧云感温走模式选择器，不生成开关。
    """
    allowed: list[tuple[str, int]] = [
        ("func_switch", bit) for bit in OPERATION_BITS
    ] + [("func_swit1", bit) for bit in FUNC_SWIT1_BITS]
    allowed += [("func_swit2", bit) for bit in FUNC_SWIT2_BITS]
    allowed_set = set(allowed)
    return [
        VattiBitSwitch(coordinator, device, spec, bit)
        for bit in spec.bits
        if (bit.field, bit.bit) in allowed_set
    ]


class VattiPowerSwitch(VattiEntity, SwitchEntity):
    """设备电源开关。"""

    _attr_name = "电源"
    _attr_translation_key = "power"

    def __init__(self, coordinator, device: VattiDevice, spec: ProductSpec) -> None:
        super().__init__(coordinator, device, spec)
        self._attr_unique_id = self.scoped_unique_id(f"{device.device_id}_power")

    @property
    def is_on(self) -> bool:
        state = self.state_obj
        if state is None:
            return False
        if state.get_int(self.spec.power_field) == 1:
            return True
        return state.get_int("devStat") in (1, 2, 3, 4)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_send(
            {
                self.spec.power_field: "1",
                "devStat": "1",
            }
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_send(
            {
                self.spec.power_field: "0",
                "devStat": "0",
                "delayCloseMin": "0",
            }
        )


class VattiBitSwitch(VattiEntity, SwitchEntity):
    """热水器功能位开关：读改写整个位域字段后回发。"""

    def __init__(
        self,
        coordinator,
        device: VattiDevice,
        spec: ProductSpec,
        bit: BitSpec,
    ) -> None:
        super().__init__(coordinator, device, spec)
        self._bit = bit
        self._attr_name = bit.name
        if bit.key:
            self._attr_translation_key = f"bit_{bit.key}"
        self._attr_unique_id = self.scoped_unique_id(
            f"{device.device_id}_bit_{bit.field}_{bit.bit}"
        )

    @property
    def is_on(self) -> bool:
        state = self.state_obj
        if state is None:
            return False
        return bool(state.bit(self._bit.field, self._bit.bit))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_bit(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_bit(False)

    async def _async_set_bit(self, on: bool) -> None:
        state = self.state_obj
        if state is None:
            return
        current = state.get_int(self._bit.field) or 0
        mask = 1 << self._bit.bit
        new_value = (current | mask) if on else (current & ~mask)
        message: dict[str, str] = {}
        if new_value != current:
            message[self._bit.field] = str(new_value)
        # 跨位域互斥组（CAPACITY_ENERGY_MUTEX）：开启一键增容时同指令
        # 清节能洗位、开节能洗时清增容位（App 抓包的显式清位写法，
        # 两条指令都在同一帧里带两个字段的值）。关闭操作不联动。
        if on and (self._bit.field, self._bit.bit) in CAPACITY_ENERGY_MUTEX:
            for field, bit in CAPACITY_ENERGY_MUTEX:
                if field == self._bit.field:
                    continue
                partner = state.get_int(field) or 0
                cleared = partner & ~(1 << bit)
                if cleared != partner:
                    message[field] = str(cleared)
        if not message:
            return
        await self.async_send(message)


def _scene_device_info() -> DeviceInfo:
    """云端场景统一挂载的虚拟设备（所有场景实体共享）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, "cloud_scenes")},
        name="华帝云场景",
        manufacturer=MANUFACTURER,
        model="cloud scenes",
    )


class VattiSceneSwitch(CoordinatorEntity[VattiDataCoordinator], SwitchEntity):
    """用户联动场景启停开关。

    联动场景是云端自治规则（条件设备 -> 执行设备），开关只控制规则的
    启用/停用，规则触发由云端完成，无需 App 或 HA 在场。
    场景挂在集成虚拟设备上；状态实时读取协调器场景缓存，云端删除
    场景或变更状态后随刷新自动生效。
    """

    _attr_should_poll = False

    def __init__(
        self, coordinator: VattiDataCoordinator, scene: dict[str, Any]
    ) -> None:
        super().__init__(coordinator)
        # 实例 id 用于启停/删除；模板 sceneId 仅展示
        self.instance_id = str(scene.get("id") or "")
        scene_info = scene.get("vcooScene") or {}
        self._attr_name = str(
            scene_info.get("sceneName") or f"场景 {self.instance_id}"
        )
        # unique_id 以条目为前缀，多账号（多条目）之间不会冲突
        self._attr_unique_id = f"{coordinator.entry.entry_id}_scene_{self.instance_id}"

    def _live_scene(self) -> dict[str, Any] | None:
        """协调器缓存中的最新场景数据；场景被删除时为 None。"""
        return next(
            (
                s
                for s in self.coordinator.runtime.scenes
                if str(s.get("id")) == self.instance_id
            ),
            None,
        )

    @property
    def device_info(self) -> DeviceInfo:
        """挂到集成虚拟设备上。"""
        return _scene_device_info()

    @property
    def is_on(self) -> bool:
        """场景启用状态以协调器缓存为准。"""
        scene = self._live_scene()
        return scene is not None and scene.get("sceneStatus") == 1

    @property
    def available(self) -> bool:
        """场景仍在缓存中才可用（云端删除后自动置为不可用）。"""
        return self.coordinator.last_update_success and self._live_scene() is not None

    @property
    def extra_state_attributes(self) -> dict:
        """附带场景描述与两侧设备信息。"""
        scene = self._live_scene() or {}
        scene_info = scene.get("vcooScene") or {}
        return {
            "template_scene_id": scene.get("sceneId"),
            "scene_desc": scene_info.get("sceneDesc"),
            "when_text": scene_info.get("whenTextContent"),
            "then_text": scene_info.get("thenExecuteContent"),
            "condition_device_id": scene.get("conditionDeviceId"),
            "execution_device_id": scene.get("executionDeviceId"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_status(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_status(False)

    async def _async_set_status(self, status: bool) -> None:
        try:
            await self.coordinator.async_set_scene_status(self.instance_id, status)
        except VattiError as err:
            _LOGGER.error("场景启停失败 (%s): %s", self._attr_name, err)
            return
        # 乐观更新缓存中的状态，等待后台场景刷新校正
        scene = self._live_scene()
        if scene is not None:
            scene["sceneStatus"] = 1 if status else 0
        self.async_write_ha_state()


class VattiOneKeySwitch(CoordinatorEntity[VattiDataCoordinator], SwitchEntity):
    """一键场景触发开关：打开即执行，执行后自动复位。

    一键场景是模板型动作组（oneKey/execute），与联动规则的启停语义不同。
    """

    _attr_should_poll = False
    _attr_assumed_state = True

    def __init__(
        self, coordinator: VattiDataCoordinator, scene: dict[str, Any]
    ) -> None:
        super().__init__(coordinator)
        scene_info = scene.get("vcooScene") or {}
        self.one_key_id = str(scene.get("id") or scene_info.get("id") or "")
        self._attr_name = str(
            scene_info.get("sceneName") or f"一键场景 {self.one_key_id}"
        )
        self._attr_unique_id = (
            f"{coordinator.entry.entry_id}_onekey_{self.one_key_id}"
        )

    def _live_scene(self) -> dict[str, Any] | None:
        return next(
            (
                s
                for s in self.coordinator.runtime.scenes
                if str(s.get("id")) == self.one_key_id
            ),
            None,
        )

    @property
    def device_info(self) -> DeviceInfo:
        return _scene_device_info()

    @property
    def is_on(self) -> bool:
        return False

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success
            and bool(self.one_key_id)
            and self._live_scene() is not None
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        try:
            await self.coordinator.client.one_key_execute(self.one_key_id)
        except VattiError as err:
            _LOGGER.error("一键场景执行失败 (%s): %s", self._attr_name, err)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.async_write_ha_state()
