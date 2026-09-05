"""华帝云 API 异步客户端。

协议要点：
- 所有业务接口均为 POST + JSON
- 请求体固定包含 accessKeyId / accessToken / timestamp（毫秒字符串）
- 签名放在 HTTP 头 sign 中，算法见 signing.py
- 登录后业务接口要求 HTTP 头 accesstoken
- 响应封装为 {"code": 200, "message": ..., "data": ...}，code=200 视为成功
- 物模型属性的 value 均为字符串
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

import aiohttp

from .const import (
    ACCESS_KEY_ID,
    API_TIMEOUT,
    APP_VERSION,
    API_BASE,
    DEFAULT_USER_AGENT,
    DEVICE_PAGE_SIZE,
    ECM_ACCESS_KEY_ID,
    EP_DEVICE_LIST,
    EP_DEVICE_RRPC,
    EP_ENERGY_OVERVIEW,
    EP_FAMILY_LIST,
    EP_LOGIN_CODE,
    EP_ONEKEY_EXECUTE,
    EP_PROPERTY_STATUS,
    EP_QUERY_SMART_TEMP,
    EP_SAVE_SMART_TEMP,
    EP_SCENE_DETAIL,
    EP_SCENE_LIST,
    EP_SCENE_RECOMMEND,
    EP_SCENE_SAVE_USER,
    EP_USER_INFO,
    EP_VERIFICATION_CODE,
    LAST_LOGIN_TYPE,
    LOGIN_SOURCE,
    PHONE_MODEL,
    RRPC_TIMEOUT_MS,
    SMS_REGION,
    TOKEN_AUTH_CODES,
    TOKEN_AUTH_KEYWORDS,
)
from .exceptions import (
    VattiApiError,
    VattiAuthError,
    VattiConnectionError,
    VattiDeviceOfflineError,
    VattiLoginError,
    VattiSmsError,
)
from .models import CaptchaTicket
from .signing import calc_ecm_sign, calc_sign


def _as_list(data: Any) -> list[dict[str, Any]]:
    """把响应 data 归一化为字典列表，兼容 list / {list: [...]} 等形态。"""
    if data is None:
        return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("list", "records", "deviceList", "rows"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return [data]
    return []


class VattiClient:
    """华帝云 API 客户端；token 存于实例内，由配置条目注入。"""

    def __init__(
        self, session: aiohttp.ClientSession, token: str | None = None
    ) -> None:
        self._session = session
        self._token = token

    @property
    def token(self) -> str | None:
        return self._token

    def update_token(self, token: str | None) -> None:
        self._token = token

    def token_expired(self) -> bool:
        """按 JWT payload 中的 exp 判断是否过期（本地解析，不校验签名）。"""
        if not self._token:
            return True
        try:
            payload_b64 = self._token.split(".")[1]
            payload_b64 += "=" * (-len(payload_b64) % 4)
            payload = json.loads(base64.urlsafe_b64decode(payload_b64))
            exp = int(payload.get("exp", 0))
        except (ValueError, IndexError, TypeError):
            return False
        return exp > 0 and exp < time.time()

    async def _request(
        self,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        token: bool = True,
        timeout: float = API_TIMEOUT,
    ) -> Any:
        """发起 POST 请求并返回 data 字段；失败时抛出对应异常。"""
        payload: dict[str, Any] = {
            "accessKeyId": ACCESS_KEY_ID,
            "accessToken": self._token if token else None,
            "timestamp": str(int(time.time() * 1000)),
        }
        if body:
            payload.update(body)
        headers = {
            "Content-Type": "application/json; charset=UTF-8",
            "version": APP_VERSION,
            "User-Agent": DEFAULT_USER_AGENT,
            "sign": calc_sign(payload),
        }
        if token and self._token:
            headers["accesstoken"] = self._token
        try:
            async with self._session.post(
                API_BASE + path,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status in (401, 403):
                    raise VattiAuthError(f"HTTP {resp.status}: token 无效")
                if resp.status >= 400:
                    text = await resp.text()
                    raise VattiApiError(
                        f"HTTP {resp.status}: {text[:200]}", code=resp.status
                    )
                try:
                    data = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise VattiApiError(f"响应不是合法 JSON: {path}") from err
        except asyncio.TimeoutError as err:
            raise VattiConnectionError(f"请求超时: {path}") from err
        except aiohttp.ClientError as err:
            raise VattiConnectionError(f"网络错误: {path}: {err}") from err
        return self._check(data, path)

    @staticmethod
    def _check(data: Any, path: str) -> Any:
        """校验业务码；token 失效时抛 VattiAuthError 以触发重新认证。"""
        if not isinstance(data, dict):
            return data
        code = data.get("code")
        message = str(data.get("message") or data.get("msg") or "")
        try:
            code_num = int(code)
        except (TypeError, ValueError):
            code_num = None
        if code_num == 200 or data.get("status") is True:
            return data.get("data")
        lowered = message.lower()
        if code_num in TOKEN_AUTH_CODES or any(
            k in lowered for k in TOKEN_AUTH_KEYWORDS
        ):
            raise VattiAuthError(f"token 无效 ({code} {message})")
        raise VattiApiError(f"{path} 失败: {code} {message}", code=code)

    # ------------------------------------------------------------------
    # 登录链路（无需 token）
    # ------------------------------------------------------------------
    async def send_sms_code(self, phone: str, ticket: CaptchaTicket) -> None:
        """携带滑块票据请求发送短信验证码。"""
        body: dict[str, Any] = {
            "phone": phone,
            "smsCode": SMS_REGION,
            "smsType": None,
            **ticket.to_request(),
        }
        try:
            await self._request(EP_VERIFICATION_CODE, body, token=False)
        except VattiApiError as err:
            raise VattiSmsError(str(err), code=err.code) from err

    async def login_sms(self, phone: str, verification_code: str) -> str:
        """短信验证码登录，成功后保存 token 并返回。"""
        body: dict[str, Any] = {
            "phone": phone,
            "smsCode": SMS_REGION,
            "verificationCode": verification_code,
            "source": LOGIN_SOURCE,
            "lastLoginType": LAST_LOGIN_TYPE,
            "phoneModel": PHONE_MODEL,
        }
        try:
            data = await self._request(EP_LOGIN_CODE, body, token=False)
        except VattiApiError as err:
            raise VattiLoginError(str(err), code=err.code) from err
        token = data.get("accessToken") if isinstance(data, dict) else None
        if not token:
            raise VattiLoginError("登录响应缺少 accessToken")
        self._token = str(token)
        return self._token

    # ------------------------------------------------------------------
    # 账号与设备
    # ------------------------------------------------------------------
    async def user_info(self) -> Any:
        """查询用户信息，用于登录后校验 token 有效性。"""
        return await self._request(EP_USER_INFO)

    async def family_list(self) -> list[dict[str, Any]]:
        return _as_list(await self._request(EP_FAMILY_LIST))

    async def device_list(self, family_id: str, page: int = 1) -> list[dict[str, Any]]:
        body = {
            "familyId": family_id,
            "currentPage": page,
            "pageSize": DEVICE_PAGE_SIZE,
        }
        return _as_list(await self._request(EP_DEVICE_LIST, body))

    async def property_status(self, device_id: str) -> dict[str, Any]:
        """拉取物模型属性快照。

        返回 {"props": {identifier: value}, "ts": {identifier: 上报毫秒}}。
        设备按事件上报，云端快照大量字段是陈旧缓存，时间戳用于展示
        与新鲜度判断，缺时间戳的字段以 0 兜底。
        """
        data = await self._request(EP_PROPERTY_STATUS, {"deviceId": device_id})
        props: dict[str, str] = {}
        ts: dict[str, int] = {}
        for item in _as_list(data):
            identifier = item.get("identifier")
            value = item.get("value")
            if identifier is None or value is None:
                continue
            props[str(identifier)] = str(value)
            raw_ts = item.get("time")
            try:
                ts[str(identifier)] = int(raw_ts)
            except (TypeError, ValueError):
                ts[str(identifier)] = 0
        return {"props": props, "ts": ts}

    async def device_rrpc(self, device_id: str, message: dict[str, Any]) -> None:
        """下发 RRPC 指令；message 的值会统一转为字符串。"""
        content = {k: str(v) for k, v in message.items()}
        content.setdefault("controller", "1")
        message_content = json.dumps(
            content, separators=(",", ":"), ensure_ascii=False
        )
        body = {
            "deviceId": device_id,
            "messageContent": message_content,
            "timeout": RRPC_TIMEOUT_MS,
            "isForce": None,
            "cancelAutoAdjTemp": None,
        }
        data = await self._request(EP_DEVICE_RRPC, body)
        rrpc_code = data.get("rrpcCode") if isinstance(data, dict) else None
        if rrpc_code and str(rrpc_code).upper() != "SUCCESS":
            if "OFFLINE" in str(rrpc_code).upper():
                raise VattiDeviceOfflineError(f"设备离线: {device_id}")
            raise VattiApiError(f"RRPC 失败: {rrpc_code}", code=rrpc_code)

    async def set_properties(self, device_id: str, props: dict[str, Any]) -> None:
        """以属性键值形式下发控制指令（封装为单帧 RRPC）。"""
        await self.device_rrpc(device_id, props)

    # ------------------------------------------------------------------
    # 智慧云感温：纯云端开关（2026-09-05 抓包标定）。
    # App 开/关云感温只调 saveGh00SmartAdjTemp（isEnabled 0/1，附带完整
    # tempAdjData 温度映射表），全程无 RRPC；请求体主键是
    # deviceName + productKey，不是 deviceId。
    # ------------------------------------------------------------------
    async def query_smart_temp(
        self, device_name: str, product_key: str
    ) -> dict[str, Any]:
        """查询智慧云感温配置。

        返回 {"isEnabled": 0/1, "tempAdjData": [{idx, heaterTemp,
        weatherTemp}, ...], "area"/"nowWeather" 等}；tempAdjData 为按
        气温档映射的目标出水温度表。
        """
        body = {"deviceName": str(device_name), "productKey": str(product_key)}
        data = await self._request(EP_QUERY_SMART_TEMP, body)
        return data if isinstance(data, dict) else {}

    async def save_smart_temp(
        self,
        device_name: str,
        product_key: str,
        enabled: bool,
        temp_adj_data: list[dict[str, Any]] | None = None,
    ) -> None:
        """保存智慧云感温开关状态。

        App 的 save 请求总是携带完整 tempAdjData（App 从查询结果原样
        回传）；未显式传入时先查询一次回填，避免清掉用户调好的档位。
        """
        if temp_adj_data is None:
            current = await self.query_smart_temp(device_name, product_key)
            temp_adj_data = current.get("tempAdjData")
        body: dict[str, Any] = {
            "deviceName": str(device_name),
            "productKey": str(product_key),
            "isEnabled": 1 if enabled else 0,
        }
        if temp_adj_data:
            body["tempAdjData"] = temp_adj_data
        await self._request(EP_SAVE_SMART_TEMP, body)

    # ------------------------------------------------------------------
    # 云端场景
    # 联动场景为云端自治规则：saveUserScene 同接口带 sceneStatus 0/1 做启停
    # 一键场景可主动执行（oneKey/execute）
    # ------------------------------------------------------------------
    async def scene_list(self, family_id: str) -> list[dict[str, Any]]:
        return _as_list(await self._request(EP_SCENE_LIST, {"familyId": family_id}))

    async def scene_recommend(self, family_id: str) -> list[dict[str, Any]]:
        return _as_list(
            await self._request(EP_SCENE_RECOMMEND, {"familyId": family_id})
        )

    async def scene_set_status(
        self,
        family_id: str,
        scene_id: str,
        status: bool,
        condition_device_id: str | None = None,
        execution_device_id: str | None = None,
    ) -> None:
        """启停用户联动场景；sceneStatus: 1 启用 / 0 停用。"""
        body: dict[str, Any] = {
            "familyId": family_id,
            "sceneId": str(scene_id),
            "sceneStatus": 1 if status else 0,
        }
        if condition_device_id:
            body["conditionDeviceId"] = str(condition_device_id)
        if execution_device_id:
            body["executionDeviceId"] = str(execution_device_id)
        await self._request(EP_SCENE_SAVE_USER, body)

    async def scene_detail(self, family_id: str, scene_instance_id: str) -> Any:
        """查询单个用户场景详情。"""
        body = {"familyId": family_id, "id": str(scene_instance_id)}
        return await self._request(EP_SCENE_DETAIL, body)

    async def one_key_execute(self, scene_id: str) -> Any:
        """执行一键场景；请求体字段未实测，启用前需验证。"""
        body = {"sceneId": str(scene_id)}
        return await self._request(EP_ONEKEY_EXECUTE, body)

    # ------------------------------------------------------------------
    # 能耗统计：主 API 下的 ecm 端点（App 能耗页实际使用）
    # ------------------------------------------------------------------
    async def energy_overview(self, device_id: str, energy_type: str) -> dict[str, Any]:
        """拉取年度汇总与周分桶日明细。

        - 请求打到主 API（API_BASE + /ecm/getNewWaterGas），Bearer 鉴权；
        - sign 用 H5 拦截器同款算法（calc_ecm_sign，抓包逐条验证）；
        - 响应 data 的 totalYearGas/totalYearWater/dataList 都是 JSON 字符串
          （双层编码），逐层解码；
        - totalYearGas 单位 m³、totalYearWater 单位 L（App 显示吨）；
        - 周桶 value：气为 0.01 m³、水为 m³；桶内 details 为逐日值。
        """
        timestamp = int(time.time() * 1000)
        payload: dict[str, Any] = {
            "deviceId": str(device_id),
            "energyType": str(energy_type),
            "timeUnit": "2",
            "timestamp": timestamp,
            "accessKeyId": ECM_ACCESS_KEY_ID,
            "accessToken": self._token or "",
        }
        payload["sign"] = calc_ecm_sign(payload)
        headers = {
            "authorization": f"Bearer {self._token}" if self._token else "",
            "Content-Type": "application/json",
        }
        try:
            async with self._session.post(
                API_BASE + EP_ENERGY_OVERVIEW,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=API_TIMEOUT),
            ) as resp:
                if resp.status in (401, 403):
                    raise VattiAuthError(f"HTTP {resp.status}: token 无效")
                if resp.status >= 400:
                    text = await resp.text()
                    raise VattiApiError(
                        f"HTTP {resp.status}: {text[:200]}", code=resp.status
                    )
                try:
                    data = await resp.json(content_type=None)
                except (aiohttp.ContentTypeError, ValueError) as err:
                    raise VattiApiError("能耗统计响应不是合法 JSON") from err
        except asyncio.TimeoutError as err:
            raise VattiConnectionError("能耗统计请求超时") from err
        except aiohttp.ClientError as err:
            raise VattiConnectionError(f"能耗统计网络错误: {err}") from err
        content = self._check(data, EP_ENERGY_OVERVIEW)
        if not isinstance(content, dict):
            raise VattiApiError("能耗统计响应缺少 data")

        def _decode(key: str, default: Any) -> Any:
            value = content.get(key)
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except ValueError:
                    return default
            return value if value is not None else default

        year_gas_raw = _decode("totalYearGas", {})
        year_water_raw = _decode("totalYearWater", {})
        buckets = _decode("dataList", [])
        return {
            "year_gas": float(year_gas_raw.get("value") or 0.0),
            "year_water": float(year_water_raw.get("value") or 0.0),
            "buckets": buckets if isinstance(buckets, list) else [],
        }
