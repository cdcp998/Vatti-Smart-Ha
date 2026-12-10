"""华帝智慧家集成常量。"""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "vatti_smart_ha"
MANUFACTURER: Final = "Vatti"

# 云 API 基础信息；所有业务接口均为 POST + JSON
API_BASE: Final = "https://api.vcoo.cloud"
APP_VERSION: Final = "5.2.0"
DEFAULT_USER_AGENT: Final = "okhttp/4.12.0"
# 短信区号固定为 "86"，随验证码请求体一起提交
SMS_REGION: Final = "86"
LOGIN_SOURCE: Final = 1
LAST_LOGIN_TYPE: Final = 1
PHONE_MODEL: Final = "HomeAssistant-Vatti-Smart-Home"

ACCESS_KEY_ID: Final = "LTAI4GDu81NvNwcTUui3KAMV"

# 业务端点
EP_VERIFICATION_CODE: Final = "/api/app/v1/user/verification/code"
EP_LOGIN_CODE: Final = "/api/app/v1/user/login/code"
EP_USER_INFO: Final = "/api/app/v1/user/info"
EP_FAMILY_LIST: Final = "/api/app/v1/family/list"
EP_DEVICE_LIST: Final = "/api/app/v1/device/list"
EP_PROPERTY_STATUS: Final = "/api/app/v1/device/property/status"
EP_DEVICE_RRPC: Final = "/api/app/v1/device/rrpc"
# 智慧云感温：纯云端开关（2026-09-05 抓包标定：开关只调
# saveGh00SmartAdjTemp，isEnabled 0/1 + tempAdjData 温度映射表，
# 全程无设备 RRPC 报文）
EP_QUERY_SMART_TEMP: Final = "/api/app/v1/device/queryGh00SmartAdjTemp"
EP_SAVE_SMART_TEMP: Final = "/api/app/v1/device/saveGh00SmartAdjTemp"
# 云端场景：联动场景启停走 saveUserScene（同接口带 sceneStatus 0/1）
EP_SCENE_LIST: Final = "/api/app/v1/scene/listUserScene"
EP_SCENE_RECOMMEND: Final = "/api/app/v1/scene/recommentScene"
EP_SCENE_SAVE_USER: Final = "/api/app/v1/scene/saveUserScene"
EP_SCENE_DEL_USER: Final = "/api/app/v1/scene/delUserScene"
EP_SCENE_DETAIL: Final = "/api/app/v1/scene/userSceneDetail"
# 一键场景执行；请求体字段未实测，启用前需验证
EP_ONEKEY_EXECUTE: Final = "/api/app/v1/scene/oneKey/execute"
EP_ONEKEY_FIND: Final = "/api/app/v1/scene/oneKey/find"

# 能耗统计：主 API 下的 ecm 端点（App 能耗页 H5 实际调用），Bearer 鉴权。
# energyType 0=气、2=水；timeUnit 0=年桶、1=月桶、2=周桶（含逐日明细）。
# accessKeyId/secret 为 veetouch H5 环境变量明文内置值；签名算法见
# signing.calc_ecm_sign（已用抓包逐条验证）。
EP_ENERGY_OVERVIEW: Final = "/ecm/getNewWaterGas"
ECM_ACCESS_KEY_ID: Final = "0123456789abcdef0123456789abcdef"
ENERGY_TYPE_GAS: Final = "0"
ENERGY_TYPE_WATER: Final = "2"

# 配置项与选项键名
CONF_PHONE: Final = "phone"
CONF_TOKEN: Final = "token"
# 选定的家庭（familyId）；缺省时自动取第一个家庭
CONF_FAMILY_ID: Final = "family_id"
CONF_FAMILY_NAME: Final = "family_name"
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_ENABLE_CLOUD_SCENES: Final = "enable_cloud_scenes"
# 全量重载（设备清单+注册表标定+状态）的自动执行周期；0 表示关闭
CONF_RELOAD_INTERVAL: Final = "reload_interval"

DEFAULT_POLL_INTERVAL: Final = 5
MIN_POLL_INTERVAL: Final = 1
MAX_POLL_INTERVAL: Final = 60
DEFAULT_ENABLE_CLOUD_SCENES: Final = False
# 默认 30 分钟全量重载一次；0=关闭
DEFAULT_RELOAD_INTERVAL: Final = 1800
MIN_RELOAD_INTERVAL: Final = 300
MAX_RELOAD_INTERVAL: Final = 21600

# RRPC 请求参数
RRPC_TIMEOUT_MS: Final = 5000
# 业务 HTTP 请求超时（秒）
API_TIMEOUT: Final = 15

# 设备列表分页大小与最大翻页数
DEVICE_PAGE_SIZE: Final = 200
MAX_DEVICE_PAGES: Final = 10

# 并发拉取设备状态的协程上限；连续失败时轮询间隔按指数退避，上限对齐
# MAX_POLL_INTERVAL（默认 5s 起步：10→20→40→60 封顶）
MAX_CONCURRENT_STATUS: Final = 4
MAX_BACKOFF_INTERVAL: Final = 60

# 阿里云盾滑块 captchaId；也可在滑块页面上手动修改
DEFAULT_CAPTCHA_ID: Final = "ffff91a30eea7c6e20d8e9aa7857f38b"

# token 失效判定：HTTP/业务码 + message 关键词（小写匹配）
TOKEN_AUTH_CODES: Final[frozenset[int]] = frozenset({401, 403})
TOKEN_AUTH_KEYWORDS: Final[tuple[str, ...]] = (
    "token",
    "login",
    "auth",
    "credential",
    "expired",
)

PLATFORMS: Final[list[Platform]] = [
    Platform.WATER_HEATER,
    Platform.FAN,
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
]
