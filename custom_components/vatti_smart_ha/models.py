"""设备与状态数据模型。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .exceptions import VattiCaptchaError


@dataclass(slots=True)
class CaptchaTicket:
    """滑块验证通过后的票据五元组。"""

    captcha_id: str
    lot_number: str
    captcha_output: str
    pass_token: str
    gen_time: str

    def to_request(self) -> dict[str, str]:
        """转成发短信接口要求的请求体字段。"""
        return {
            "captchaId": self.captcha_id,
            "lotNumber": self.lot_number,
            "captchaOutput": self.captcha_output,
            "passToken": self.pass_token,
            "genTime": self.gen_time,
        }

    @classmethod
    def from_json(cls, value: Any) -> CaptchaTicket:
        """解析滑块页面输出的票据 JSON（键为下划线风格）。

        同时兼容驼峰风格键名与 {"result": {...}} 包装形态。
        """
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError as err:
                raise VattiCaptchaError("票据不是合法 JSON") from err
        if not isinstance(value, dict):
            raise VattiCaptchaError("票据格式无法识别")

        def _has_ticket(d: dict) -> bool:
            return any(d.get(k) for k in ("captcha_id", "captchaId"))

        # {"result": {...}} 包装形态：顶层无票据字段时下沉一层
        if not _has_ticket(value):
            for wrapper_key in ("result", "data"):
                nested = value.get(wrapper_key)
                if isinstance(nested, dict) and _has_ticket(nested):
                    value = nested
                    break

        def pick(*keys: str) -> str:
            for k in keys:
                v = value.get(k)
                if v:
                    return str(v)
            return ""

        ticket = cls(
            captcha_id=pick("captcha_id", "captchaId"),
            lot_number=pick("lot_number", "lotNumber"),
            captcha_output=pick("captcha_output", "captchaOutput"),
            pass_token=pick("pass_token", "passToken"),
            gen_time=pick("gen_time", "genTime"),
        )
        missing = [
            name
            for name in (
                "captcha_id",
                "lot_number",
                "captcha_output",
                "pass_token",
                "gen_time",
            )
            if not getattr(ticket, name)
        ]
        if missing:
            raise VattiCaptchaError(f"票据缺少字段: {', '.join(missing)}")
        return ticket


@dataclass(slots=True)
class VattiDevice:
    """设备列表条目的规范化模型。"""

    device_id: str
    name: str
    product_id: str
    product_key: str
    # 云端设备名（device/list 的 deviceName）：智慧云感温等云端接口的
    # 请求体用的是 deviceName+productKey，不是 deviceId
    device_name: str
    model: str
    category_name: str
    family_id: str
    online: bool
    # 设备序列号（device/list 的 snCode），进 HA 设备信息 serial_number
    sn_code: str = ""
    picture_url: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> VattiDevice:
        """从 device/list 元素构造；缺少 id 时抛 ValueError。"""
        device_id = str(data.get("id") or data.get("deviceId") or "")
        if not device_id:
            raise ValueError("设备数据缺少 id 字段")
        name = (
            data.get("nickname")
            or data.get("deviceName")
            or data.get("model")
            or device_id
        )
        online = _is_online(data)
        return cls(
            device_id=device_id,
            name=str(name),
            product_id=str(data.get("productId") or ""),
            product_key=str(data.get("productKey") or ""),
            device_name=str(data.get("deviceName") or ""),
            model=str(data.get("model") or ""),
            category_name=str(data.get("categoryName") or ""),
            family_id=str(data.get("familyId") or ""),
            online=online,
            # 设备序列号（snCode）：设备信息 serial_number 的数据源
            sn_code=str(data.get("snCode") or ""),
            # 云端产品图（OSS URL）；缺省为空时不设置设备图片
            picture_url=str(data.get("picUrl") or data.get("pictureUrl") or ""),
            raw=data,
        )


def _is_online(data: dict[str, Any]) -> bool:
    """在线状态可能来自 status（0/1）或 statusDesc（中文/英文）。"""
    status = data.get("status")
    if status in (1, "1", True):
        return True
    desc = str(data.get("statusDesc") or "").strip().lower()
    return desc in ("online", "在线")


@dataclass(slots=True)
class DeviceState:
    """单台设备的物模型属性快照。

    所有值都是字符串；缺失或为空的 identifier 不会出现在 props 中。
    props_ts 记录每个字段的上报时间（毫秒时间戳）：设备按事件上报，
    云端快照里大量字段是数天前的陈旧缓存，展示与判断都以它为准。
    """

    device_id: str
    props: dict[str, str] = field(default_factory=dict)
    props_ts: dict[str, int] = field(default_factory=dict)
    fetched_at: float = 0.0

    def get(self, identifier: str) -> str | None:
        return self.props.get(identifier)

    def get_int(self, identifier: str) -> int | None:
        value = self.get(identifier)
        if value is None or value == "":
            return None
        try:
            return int(float(value))
        except ValueError:
            return None

    def get_float(self, identifier: str) -> float | None:
        value = self.get(identifier)
        if value is None or value == "":
            return None
        try:
            return float(value)
        except ValueError:
            return None

    def bit(self, identifier: str, bit: int) -> bool | None:
        """读取位域字段的某一位；字段缺失时返回 None。"""
        value = self.get_int(identifier)
        if value is None:
            return None
        return bool((value >> bit) & 1)

    def reported_at_str(self, identifier: str) -> str:
        """字段的上报时间（本地时区文本）；无时间戳时返回空串。"""
        ts = self.props_ts.get(identifier, 0)
        if ts <= 0:
            return ""
        return datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M:%S")
