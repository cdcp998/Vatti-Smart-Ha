"""测试引导：注入 HA 桩模块并把集成注册为可导入的包。

集成代码只使用 HA 的少量接口，在 Python 3.14 环境无法安装完整
Home Assistant，这里用行为兼容的最小实现替代，覆盖纯逻辑层的测试。
本模块在 pytest 收集测试前执行，测试文件直接按包路径导入被测代码。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Generic, TypeVar
from unittest.mock import MagicMock

_T = TypeVar("_T")

# ---------------------------------------------------------------------------
# homeassistant 桩模块
# ---------------------------------------------------------------------------

ha = ModuleType("homeassistant")


class _Platform:
    WATER_HEATER = "water_heater"
    FAN = "fan"
    SWITCH = "switch"
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    BUTTON = "button"


class _ConfigEntry:
    def __init__(self, entry_id="test_entry", data=None, options=None) -> None:
        self.entry_id = entry_id
        self.data = data or {}
        self.options = options or {}
        self.runtime_data = None
        self._listeners = []

    def add_update_listener(self, listener):
        self._listeners.append(listener)

    def async_on_unload(self, _target):
        pass


class _Hass:
    def __init__(self) -> None:
        self.data = {}
        self.config_entries = MagicMock()
        self.services = MagicMock()
        self.async_add_job = MagicMock()


core = ModuleType("homeassistant.core")
core.HomeAssistant = _Hass
core.callback = lambda fn: fn
core.ServiceCall = MagicMock()
core.ServiceRegistry = MagicMock()


const = ModuleType("homeassistant.const")
const.Platform = _Platform
const.STATE_OFF = "off"
const.ATTR_TEMPERATURE = "temperature"
const.UnitOfTemperature = MagicMock()
const.UnitOfTemperature.CELSIUS = "°C"
const.EntityCategory = MagicMock()
const.EntityCategory.DIAGNOSTIC = "diagnostic"
const.CONF_PHONE = "phone"
const.ATTR_DEVICE_ID = "device_id"

config_entries = ModuleType("homeassistant.config_entries")
config_entries.ConfigFlow = MagicMock()
config_entries.ConfigEntry = _ConfigEntry
config_entries.ConfigEntryState = MagicMock()
config_entries.SOURCE_REAUTH = "reauth"
config_entries.OptionsFlow = type("OptionsFlow", (), {})

exceptions = ModuleType("homeassistant.exceptions")
exceptions.ConfigEntryAuthFailed = type("ConfigEntryAuthFailed", (Exception,), {})
exceptions.ConfigEntryNotReady = type("ConfigEntryNotReady", (Exception,), {})
exceptions.HomeAssistantError = type("HomeAssistantError", (Exception,), {})

util = ModuleType("homeassistant.util")

helpers = ModuleType("homeassistant.helpers")


class _UpdateCoordinator(Generic[_T]):
    """DataUpdateCoordinator 行为兼容桩：只保留协调器用到的成员。"""

    # 真实协调器初始即为成功状态；用类属性兼容 __new__ 构造的测试实例
    last_update_success = True

    def __init__(self, hass, logger, *, config_entry=None, name=None, update_interval=None) -> None:
        self.hass = hass
        self.logger = logger
        self.config_entry = config_entry
        self.name = name
        self.update_interval = update_interval
        self._listeners = []

    def async_add_listener(self, listener, _hass_job=None):
        self._listeners.append(listener)

        def _remove():
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    def async_update_listeners(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def async_config_entry_first_refresh(self) -> None:
        await self._async_update_data()

    async def async_request_refresh(self) -> None:
        await self._async_update_data()

    async def _async_update_data(self):
        raise NotImplementedError


update_coordinator = ModuleType("homeassistant.helpers.update_coordinator")
update_coordinator.DataUpdateCoordinator = _UpdateCoordinator
update_coordinator.UpdateFailed = type("UpdateFailed", (Exception,), {})


class _CoordinatorEntity(Generic[_T]):
    """CoordinatorEntity 桩：实体基类需可被继承。"""

    def __init__(self, coordinator: _UpdateCoordinator) -> None:
        self.coordinator = coordinator


update_coordinator.CoordinatorEntity = _CoordinatorEntity

aiohttp_client = ModuleType("homeassistant.helpers.aiohttp_client")
aiohttp_client.async_get_clientsession = MagicMock()

network = ModuleType("homeassistant.helpers.network")
network.get_url = MagicMock(return_value="http://1.2.3.4:8123")

device_registry = ModuleType("homeassistant.helpers.device_registry")
device_registry.DeviceInfo = dict
device_registry.async_get = MagicMock()


def _entries_for_config_entry(registry, config_entry_id):
    """模拟 HA 的注册表辅助函数：返回挂在指定条目下的设备。"""
    return [
        dev
        for dev in getattr(registry, "devices", {}).values()
        if config_entry_id in getattr(dev, "config_entries", set())
    ]


device_registry.async_entries_for_config_entry = _entries_for_config_entry

entity_registry = ModuleType("homeassistant.helpers.entity_registry")
entity_registry.async_get = MagicMock()
entity_registry.async_remove = MagicMock()

event = ModuleType("homeassistant.helpers.event")
event.async_call_later = MagicMock(return_value=lambda: None)

selector = ModuleType("homeassistant.helpers.selector")
selector.TextSelector = MagicMock()
selector.TextSelectorConfig = MagicMock()
selector.NumberSelector = MagicMock()
selector.NumberSelectorConfig = MagicMock()
selector.BooleanSelector = MagicMock()

config_validation = ModuleType("homeassistant.helpers.config_validation")
config_validation.string = lambda v: str(v)
config_validation.ensure_list = lambda v: v if isinstance(v, list) else [v]
config_validation.entity_id = lambda v: str(v)
config_validation.cv_error = ValueError

helpers.update_coordinator = update_coordinator
helpers.aiohttp_client = aiohttp_client
helpers.network = network
helpers.device_registry = device_registry
helpers.entity_registry = entity_registry
helpers.event = event
helpers.selector = selector
helpers.config_validation = config_validation

util.aiohttp_client = aiohttp_client

class _EntityBase:
    """平台实体基类桩：可被继承，并按 HA 语义从 _attr_ 属性读取公开属性。"""

    def async_write_ha_state(self) -> None:
        """Entity 桩：写状态为 no-op。"""

    def __getattr__(self, name):
        # 模拟 Entity 基类的 _attr_<name> 回退读取
        if name.startswith("_"):
            raise AttributeError(name)
        value = self.__dict__.get(f"_attr_{name}")
        if value is None and f"_attr_{name}" not in self.__dict__:
            raise AttributeError(name)
        return value


components_water_heater = ModuleType("homeassistant.components.water_heater")
components_water_heater.WaterHeaterEntity = type("WaterHeaterEntity", (_EntityBase,), {})
components_water_heater.WaterHeaterEntityFeature = MagicMock(
    TARGET_TEMPERATURE=1, ON_OFF=2, OPERATION_MODE=4
)
components_fan = ModuleType("homeassistant.components.fan")
components_fan.FanEntity = type("FanEntity", (_EntityBase,), {})
components_fan.FanEntityFeature = MagicMock(PRESET_MODE=4)
components_switch = ModuleType("homeassistant.components.switch")
components_switch.SwitchEntity = type("SwitchEntity", (_EntityBase,), {})
components_sensor = ModuleType("homeassistant.components.sensor")
components_sensor.SensorEntity = type("SensorEntity", (_EntityBase,), {})
components_sensor.SensorDeviceClass = MagicMock()
components_sensor.SensorStateClass = MagicMock()
components_binary_sensor = ModuleType("homeassistant.components.binary_sensor")
components_binary_sensor.BinarySensorEntity = type("BinarySensorEntity", (_EntityBase,), {})
components_binary_sensor.BinarySensorDeviceClass = MagicMock()
components_button = ModuleType("homeassistant.components.button")
components_button.ButtonEntity = type("ButtonEntity", (_EntityBase,), {})

components = ModuleType("homeassistant.components")
components.water_heater = components_water_heater
components.fan = components_fan
components.switch = components_switch
components.sensor = components_sensor
components.binary_sensor = components_binary_sensor
components.button = components_button

data_entry_flow = ModuleType("homeassistant.data_entry_flow")
data_entry_flow.FlowResult = dict
data_entry_flow.FlowResultType = MagicMock()

ha.core = core
ha.const = const
ha.config_entries = config_entries
ha.exceptions = exceptions
ha.util = util
ha.helpers = helpers
ha.components = components
ha.data_entry_flow = data_entry_flow

_MODULES = {
    "homeassistant": ha,
    "homeassistant.core": core,
    "homeassistant.const": const,
    "homeassistant.config_entries": config_entries,
    "homeassistant.exceptions": exceptions,
    "homeassistant.util": util,
    "homeassistant.helpers": helpers,
    "homeassistant.helpers.update_coordinator": update_coordinator,
    "homeassistant.helpers.aiohttp_client": aiohttp_client,
    "homeassistant.helpers.network": network,
    "homeassistant.helpers.device_registry": device_registry,
    "homeassistant.helpers.entity_registry": entity_registry,
    "homeassistant.helpers.event": event,
    "homeassistant.helpers.selector": selector,
    "homeassistant.components": components,
    "homeassistant.components.water_heater": components_water_heater,
    "homeassistant.components.fan": components_fan,
    "homeassistant.components.switch": components_switch,
    "homeassistant.components.sensor": components_sensor,
    "homeassistant.components.binary_sensor": components_binary_sensor,
    "homeassistant.components.button": components_button,
    "homeassistant.data_entry_flow": data_entry_flow,
}

for _name, _module in _MODULES.items():
    sys.modules.setdefault(_name, _module)

# ---------------------------------------------------------------------------
# 把 custom_components.vatti_smart_ha 注册为可导入包
# ---------------------------------------------------------------------------

# 本地目录名可能是 Vatti-Smart-Ha（用户偏好）；包名始终按 manifest domain
# vatti_smart_ha 注册。自动发现 custom_components 下含 manifest.json 的目录。
_CC_ROOT = Path(__file__).resolve().parent.parent / "custom_components"
_CANDIDATES = [
    _CC_ROOT / "vatti_smart_ha",
    _CC_ROOT / "Vatti-Smart-Ha",
]
_PKG_DIR = next((p for p in _CANDIDATES if (p / "manifest.json").exists()), _CANDIDATES[0])

if "custom_components" not in sys.modules:
    _cc = ModuleType("custom_components")
    _cc.__path__ = [str(_PKG_DIR.parent)]
    sys.modules["custom_components"] = _cc

if "custom_components.vatti_smart_ha" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "custom_components.vatti_smart_ha",
        _PKG_DIR / "__init__.py",
        submodule_search_locations=[str(_PKG_DIR)],
    )
    _pkg = importlib.util.module_from_spec(_spec)
    sys.modules["custom_components.vatti_smart_ha"] = _pkg
    _spec.loader.exec_module(_pkg)


import pytest  # noqa: E402


@pytest.fixture
def integration():
    """返回集成包；同时把子模块挂到包属性上供测试访问。"""
    import importlib as _importlib

    pkg = sys.modules["custom_components.vatti_smart_ha"]
    for name in (
        "api",
        "binary_sensor",
        "button",
        "captcha",
        "config_flow",
        "const",
        "coordinator",
        "device",
        "entity",
        "exceptions",
        "fan",
        "models",
        "sensor",
        "services",
        "signing",
        "switch",
        "water_heater",
    ):
        module = _importlib.import_module(f"custom_components.vatti_smart_ha.{name}")
        setattr(pkg, name, module)
    return pkg
