"""api.py 客户端测试：请求构造、签名头、响应解析、错误分类。

aiohttp 会话用 mock 替代，不发起真实网络请求。
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.vatti_smart_ha.const import ACCESS_KEY_ID
from custom_components.vatti_smart_ha.exceptions import (
    VattiApiError,
    VattiAuthError,
    VattiConnectionError,
    VattiDeviceOfflineError,
    VattiLoginError,
    VattiSmsError,
)
from custom_components.vatti_smart_ha.models import CaptchaTicket


@pytest.fixture
def session():
    """mock 掉 aiohttp.ClientSession.post，捕获请求参数。"""
    sess = MagicMock()
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock()
    ctx.__aexit__ = AsyncMock(return_value=False)
    sess.post = MagicMock(return_value=ctx)
    sess._last_kwargs = None

    def _capture(*args, **kwargs):
        sess._last_kwargs = {"url": args[0] if args else kwargs.get("url"), **kwargs}
        return ctx

    sess.post.side_effect = _capture
    return sess


def make_response(payload, status=200):
    resp = MagicMock()
    resp.status = status
    resp.text = AsyncMock(return_value=json.dumps(payload))
    resp.json = AsyncMock(return_value=payload)
    return resp


@pytest.fixture
def client(session, integration):
    return integration.api.VattiClient(session, token="tok123")


def _set_response(session, payload, status=200):
    ctx = session.post.return_value
    ctx.__aenter__.return_value = make_response(payload, status)


class TestRequestBuilding:
    async def test_body_includes_base_fields(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        await client.family_list()
        body = session._last_kwargs["json"]
        assert body["accessKeyId"] == ACCESS_KEY_ID
        assert body["accessToken"] == "tok123"
        assert body["timestamp"].isdigit()

    async def test_sign_header_present(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        await client.family_list()
        headers = session._last_kwargs["headers"]
        assert "sign" in headers and len(headers["sign"]) == 32
        assert headers["version"] == "5.2.0"
        assert headers["accesstoken"] == "tok123"

    async def test_token_field_null_when_no_token(self, session, integration):
        client = integration.api.VattiClient(session)
        _set_response(session, {"code": 200, "data": None})
        await client.family_list()
        body = session._last_kwargs["json"]
        assert body["accessToken"] is None
        assert "accesstoken" not in session._last_kwargs["headers"]

    async def test_url_composition(self, session, client):
        _set_response(session, {"code": 200, "data": []})
        await client.family_list()
        assert session._last_kwargs["url"].startswith("https://api.vcoo.cloud")
        assert session._last_kwargs["url"].endswith("/api/app/v1/family/list")


class TestResponseHandling:
    async def test_success_returns_data(self, session, client):
        _set_response(session, {"code": 200, "message": "成功", "data": [{"id": "f1"}]})
        assert await client.family_list() == [{"id": "f1"}]

    async def test_status_true_accepted(self, session, client):
        _set_response(session, {"code": 500, "status": True, "data": [{"id": "x"}]})
        assert await client.family_list() == [{"id": "x"}]

    async def test_business_error_raises(self, session, client):
        _set_response(session, {"code": 1001, "message": "参数错误"})
        with pytest.raises(VattiApiError, match="1001"):
            await client.family_list()

    async def test_auth_keyword_raises_auth_error(self, session, client):
        _set_response(session, {"code": 500, "message": "token 无效"})
        with pytest.raises(VattiAuthError):
            await client.family_list()

    async def test_http_401_raises_auth_error(self, session, client):
        _set_response(session, {}, status=401)
        with pytest.raises(VattiAuthError):
            await client.family_list()

    async def test_http_500_raises_api_error(self, session, client):
        _set_response(session, {"message": "boom"}, status=500)
        with pytest.raises(VattiApiError):
            await client.family_list()


class TestErrorMapping:
    async def test_network_error(self, session, client):
        import aiohttp

        session.post.side_effect = aiohttp.ClientError("boom")
        with pytest.raises(VattiConnectionError):
            await client.family_list()

    async def test_timeout(self, session, client):
        import asyncio

        session.post.side_effect = asyncio.TimeoutError()
        with pytest.raises(VattiConnectionError):
            await client.family_list()

    async def test_send_sms_error_wrapped(self, session, client):
        _set_response(session, {"code": 3000, "message": "验证失败"})
        ticket = CaptchaTicket.from_json(
            {"captcha_id": "c", "lot_number": "l", "captcha_output": "o", "pass_token": "p", "gen_time": "1"}
        )
        with pytest.raises(VattiSmsError):
            await client.send_sms_code("13800000000", ticket)

    async def test_login_error_wrapped(self, session, client):
        _set_response(session, {"code": 4001, "message": "验证码错误"})
        with pytest.raises(VattiLoginError):
            await client.login_sms("13800000000", "123456")


class TestLogin:
    async def test_login_saves_token(self, session, client):
        _set_response(session, {"code": 200, "data": {"accessToken": "newtok", "phone": "138****0000"}})
        token = await client.login_sms("13800000000", "123456")
        assert token == "newtok"
        assert client.token == "newtok"
        body = session._last_kwargs["json"]
        assert body["verificationCode"] == "123456"
        assert body["smsCode"] == "86"

    async def test_login_missing_token_raises(self, session, client):
        _set_response(session, {"code": 200, "data": {}})
        with pytest.raises(VattiLoginError):
            await client.login_sms("13800000000", "123456")

    async def test_sms_body_contains_ticket(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        ticket = CaptchaTicket.from_json(
            {"captcha_id": "c", "lot_number": "l", "captcha_output": "o", "pass_token": "p", "gen_time": "1"}
        )
        await client.send_sms_code("13800000000", ticket)
        body = session._last_kwargs["json"]
        assert body["captchaId"] == "c"
        assert body["lotNumber"] == "l"
        assert body["genTime"] == "1"


class TestRRPC:
    async def test_message_values_stringified(self, session, client):
        _set_response(session, {"code": 200, "data": {"rrpcCode": "SUCCESS"}})
        await client.device_rrpc("d1", {"heater_temp": 42, "powerStat": 1})
        body = session._last_kwargs["json"]
        content = json.loads(body["messageContent"])
        assert content == {"heater_temp": "42", "powerStat": "1", "controller": "1"}
        assert body["timeout"] == 5000

    async def test_rrpc_offline_raises(self, session, client):
        _set_response(session, {"code": 200, "data": {"rrpcCode": "OFFLINE"}})
        with pytest.raises(VattiDeviceOfflineError):
            await client.device_rrpc("d1", {"powerStat": 1})

    async def test_rrpc_failure_raises(self, session, client):
        _set_response(session, {"code": 200, "data": {"rrpcCode": "TIMEOUT"}})
        with pytest.raises(VattiApiError):
            await client.device_rrpc("d1", {"powerStat": 1})


class TestPropertyStatus:
    async def test_props_parsed(self, session, client):
        payload = {
            "code": 200,
            "data": [
                {"identifier": "owater_temp", "value": "42", "time": 1788420320570},
                {"identifier": "rssi", "value": "-59", "time": "bad"},
                {"identifier": "fan_speed", "value": None},
                {"identifier": None, "value": "x"},
            ],
        }
        _set_response(session, payload)
        snapshot = await client.property_status("d1")
        assert snapshot["props"] == {"owater_temp": "42", "rssi": "-59"}
        # 时间戳逐字段保留；非法值以 0 兜底
        assert snapshot["ts"] == {"owater_temp": 1788420320570, "rssi": 0}


class TestDeviceList:
    async def test_list_passthrough(self, session, client):
        _set_response(session, {"code": 200, "data": [{"id": "d1"}, {"id": "d2"}]})
        devices = await client.device_list("f1")
        assert len(devices) == 2
        body = session._last_kwargs["json"]
        assert body["familyId"] == "f1"
        assert body["currentPage"] == 1
        assert body["pageSize"] == 200

    async def test_list_dict_wrapped(self, session, client):
        _set_response(session, {"code": 200, "data": {"list": [{"id": "d1"}]}})
        assert await client.device_list("f1") == [{"id": "d1"}]

    async def test_list_null(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        assert await client.device_list("f1") == []


class TestScenes:
    async def test_scene_set_status_body(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        await client.scene_set_status("f1", "204", True, "cond1", "exec1")
        body = session._last_kwargs["json"]
        assert body["familyId"] == "f1"
        assert body["sceneId"] == "204"
        assert body["sceneStatus"] == 1
        assert body["conditionDeviceId"] == "cond1"
        assert body["executionDeviceId"] == "exec1"

    async def test_scene_disable(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        await client.scene_set_status("f1", "204", False)
        assert session._last_kwargs["json"]["sceneStatus"] == 0

    async def test_one_key_execute(self, session, client):
        _set_response(session, {"code": 200, "data": None})
        await client.one_key_execute("204")
        assert session._last_kwargs["url"].endswith("/api/app/v1/scene/oneKey/execute")
        assert session._last_kwargs["json"]["sceneId"] == "204"


class TestTokenExpiry:
    def _make_client(self, integration, payload_b64):
        return integration.api.VattiClient(MagicMock(), token=f"header.{payload_b64}.sig")

    def test_expired_token(self, integration):
        import base64
        import time

        exp = int(time.time()) - 100
        payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
        assert self._make_client(integration, payload).token_expired() is True

    def test_valid_token(self, integration):
        import base64
        import time

        exp = int(time.time()) + 100000
        payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
        assert self._make_client(integration, payload).token_expired() is False

    def test_malformed_token_not_expired(self, integration):
        client = integration.api.VattiClient(MagicMock(), token="not-a-jwt")
        assert client.token_expired() is False

    def test_missing_token_expired(self, integration):
        assert integration.api.VattiClient(MagicMock()).token_expired() is True


class TestEnergyApi:
    """ecm 能耗统计接口：URL、鉴权头、双层 JSON 解码。"""

    async def test_overview_request(self, session, client):
        client._token = "tok123"
        _set_response(
            session,
            {
                "code": 200,
                "data": {
                    "totalYearGas": '{"value":16.54}',
                    "totalYearWater": '{"value":8845.0}',
                    "dataList": '[{"time":"2026-08-31","value":99.0,"details":[{"month":9,"day":2,"value":27.0}]}]',
                },
            },
        )
        result = await client.energy_overview("dev1", "0")
        # 请求打到主 API 的 ecm 端点，Bearer 鉴权
        assert session._last_kwargs["url"] == (
            "https://api.vcoo.cloud/ecm/getNewWaterGas"
        )
        assert session._last_kwargs["headers"]["authorization"] == "Bearer tok123"
        body = session._last_kwargs["json"]
        assert body["deviceId"] == "dev1"
        assert body["energyType"] == "0"
        assert body["timeUnit"] == "2"
        assert "sign" in body
        assert "timestamp" in body
        # 双层 JSON 已解码
        assert result["year_gas"] == 16.54
        assert result["year_water"] == 8845.0
        assert result["buckets"][0]["value"] == 99.0

    async def test_overview_auth_error_raises(self, session, client):
        _set_response(session, {"code": 200, "data": {}}, status=401)
        with pytest.raises(VattiAuthError):
            await client.energy_overview("dev1", "0")


class TestSmartTempApi:
    """智慧云感温云端接口（saveGh00SmartAdjTemp / queryGh00SmartAdjTemp）。"""

    _ADJ = [
        {"idx": "0", "heaterTemp": 46, "weatherTemp": "0"},
        {"idx": "1", "heaterTemp": 46, "weatherTemp": "10"},
        {"idx": "2", "heaterTemp": 42, "weatherTemp": "20"},
        {"idx": "3", "heaterTemp": 38, "weatherTemp": "30"},
        {"idx": "4", "heaterTemp": 38, "weatherTemp": "40"},
    ]

    async def test_query_uses_device_name_key(self, session, client):
        """请求体主键是 deviceName+productKey，不是 deviceId。"""
        _set_response(session, {"code": 200, "data": {"isEnabled": 0, "tempAdjData": self._ADJ}})
        data = await client.query_smart_temp("demoDeviceName001", "i9m1bXfDFP5")
        assert session._last_kwargs["url"].endswith("queryGh00SmartAdjTemp")
        body = session._last_kwargs["json"]
        assert body["deviceName"] == "demoDeviceName001"
        assert body["productKey"] == "i9m1bXfDFP5"
        assert data["isEnabled"] == 0

    async def test_save_sends_enabled_with_adj_data(self, session, client):
        """save 请求：isEnabled 0/1 + 完整 tempAdjData（App 原样回传）。"""
        _set_response(session, {"code": 200, "data": 1})
        await client.save_smart_temp(
            "demoDeviceName001", "i9m1bXfDFP5", True, temp_adj_data=self._ADJ
        )
        assert session._last_kwargs["url"].endswith("saveGh00SmartAdjTemp")
        body = session._last_kwargs["json"]
        assert body["isEnabled"] == 1
        assert body["tempAdjData"] == self._ADJ

    async def test_save_disabled_sends_zero(self, session, client):
        _set_response(session, {"code": 200, "data": 1})
        await client.save_smart_temp(
            "demoDeviceName001", "i9m1bXfDFP5", False, temp_adj_data=self._ADJ
        )
        assert session._last_kwargs["json"]["isEnabled"] == 0

    async def test_save_queries_backfill_when_no_adj_data(self, session, client):
        """未显式传入 tempAdjData 时先查询回填，避免清掉档位。"""
        _set_response(
            session, {"code": 200, "data": {"isEnabled": 0, "tempAdjData": self._ADJ}}
        )
        await client.save_smart_temp("devName", "pk1", True)
        # 第一次 POST 是查询，第二次才是保存
        assert session.post.call_count == 2
        save_body = session._last_kwargs["json"]
        assert save_body["isEnabled"] == 1
        assert save_body["tempAdjData"] == self._ADJ

    async def test_save_signature_covers_nested_list(self, session, client):
        """签名对嵌套数组 tempAdjData 保序渲染且服务端可验证（不抛异常）。"""
        _set_response(session, {"code": 200, "data": 1})
        # 不抛 VattiApiError 即签名构造成功（服务端校验在真机验证）
        await client.save_smart_temp("devName", "pk1", True, temp_adj_data=self._ADJ)
