"""实体共享基类。"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import VattiDataCoordinator
from .device import ProductSpec
from .exceptions import VattiError
from .models import DeviceState, VattiDevice

_LOGGER = logging.getLogger(__name__)


class VattiEntity(CoordinatorEntity[VattiDataCoordinator]):
    """华帝设备实体基类。

    子类必须在 __init__ 中自行设置 _attr_unique_id（各平台后缀不同）。
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: VattiDataCoordinator,
        device: VattiDevice,
        spec: ProductSpec,
    ) -> None:
        super().__init__(coordinator)
        self.device = device
        self.spec = spec
        # 注意：不要在 DeviceInfo 里传 picture——新版 HA 的设备注册表
        # 已移除该字段，传入会让所有实体添加失败（TypeError）。
        # 设备图片请在 HA 设备页手动设置。
        #
        # 序列号：device/list 的 snCode 实测为空串（181245 抓包），
        # 真实值在物模型属性 snCode（property/status，如 "1725001001901"）。
        # __init__ 发生在首刷之后，状态快照可用；取不到时回退
        # device/list 的 sn_code。snCode 是静态字段，注册一次即可。
        sn_code = ""
        state = self.coordinator.runtime.states.get(device.device_id)
        if state is not None:
            sn_code = state.get("snCode") or state.get("sncode") or ""
        if not sn_code:
            sn_code = device.sn_code
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.device_id)},
            name=device.name,
            manufacturer=MANUFACTURER,
            model=device.model or spec.kind_name,
            # 设备序列号；取不到时不设置该键，避免空值显示
            **({"serial_number": sn_code} if sn_code else {}),
        )

    def scoped_unique_id(self, suffix: str) -> str:
        """条目级唯一 ID：entry_id 前缀，多条目（多账号）间永不冲突。"""
        return f"{self.coordinator.entry.entry_id}_{suffix}"

    @property
    def state_obj(self) -> DeviceState | None:
        """当前设备状态快照。"""
        return self.coordinator.runtime.states.get(self.device.device_id)

    @property
    def available(self) -> bool:
        """设备列表里存在且协调器最近一次刷新成功才视为可用。"""
        return (
            self.coordinator.last_update_success
            and self.device.device_id in self.coordinator.runtime.devices
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """附带产品元信息，便于排查字段问题。"""
        return {
            "product_id": self.device.product_id,
            "kind": self.spec.kind,
            "online": self.device.online,
        }

    async def async_send(self, message: dict[str, Any]) -> None:
        """下发控制指令并记录异常；实体状态等待协调器刷新。"""
        try:
            await self.coordinator.async_send_command(self.device.device_id, message)
        except VattiError as err:
            _LOGGER.error("控制指令下发失败 (%s): %s", self.device.name, err)
