"""models.py 数据模型测试。"""

from __future__ import annotations

import pytest

from custom_components.vatti_smart_ha.exceptions import VattiCaptchaError
from custom_components.vatti_smart_ha.models import CaptchaTicket, DeviceState, VattiDevice


class TestCaptchaTicket:
    def test_from_json_snake_case(self):
        ticket = CaptchaTicket.from_json(
            {
                "captcha_id": "cid",
                "lot_number": "lot",
                "captcha_output": "out",
                "pass_token": "tok",
                "gen_time": "123",
            }
        )
        assert ticket.captcha_id == "cid"
        assert ticket.lot_number == "lot"

    def test_from_json_camel_case(self):
        ticket = CaptchaTicket.from_json(
            {
                "captchaId": "cid",
                "lotNumber": "lot",
                "captchaOutput": "out",
                "passToken": "tok",
                "genTime": "123",
            }
        )
        assert ticket.to_request() == {
            "captchaId": "cid",
            "lotNumber": "lot",
            "captchaOutput": "out",
            "passToken": "tok",
            "genTime": "123",
        }

    def test_from_json_string(self):
        raw = '{"captcha_id":"cid","lot_number":"lot","captcha_output":"out","pass_token":"tok","gen_time":"1"}'
        assert CaptchaTicket.from_json(raw).lot_number == "lot"

    def test_from_json_invalid_string(self):
        with pytest.raises(VattiCaptchaError):
            CaptchaTicket.from_json("not json")

    def test_from_json_missing_field(self):
        data = {"captcha_id": "cid", "lot_number": "lot"}  # 缺 3 个字段
        with pytest.raises(VattiCaptchaError, match="缺少字段"):
            CaptchaTicket.from_json(data)

    def test_from_json_non_dict(self):
        with pytest.raises(VattiCaptchaError):
            CaptchaTicket.from_json([1, 2, 3])


def _device_data(**overrides):
    data = {
        "id": "dev1",
        "nickname": "主卧热水器",
        "deviceName": "devName0",
        "productId": "GH000174",
        "productKey": "i9m1bXfDFP5",
        "model": "JSQ30-i12581E-16",
        "categoryName": "燃气热水器",
        "familyId": "fam1",
        "status": 1,
    }
    data.update(overrides)
    return data


class TestVattiDevice:
    def test_from_api_full(self):
        device = VattiDevice.from_api(_device_data())
        assert device.device_id == "dev1"
        assert device.name == "主卧热水器"
        assert device.product_id == "GH000174"
        assert device.online is True

    def test_picture_url_captured(self):
        url = "https://oss.vcoo.cloud/veevcoo/product-manage/x.png"
        device = VattiDevice.from_api(_device_data(picUrl=url))
        assert device.picture_url == url
        # 驼峰别名兼容
        device2 = VattiDevice.from_api(_device_data(pictureUrl=url))
        assert device2.picture_url == url

    def test_picture_url_default_empty(self):
        device = VattiDevice.from_api(_device_data())
        assert device.picture_url == ""

    def test_sn_code_captured(self):
        device = VattiDevice.from_api(_device_data(snCode="1730J5A1B2C3D4E5"))
        assert device.sn_code == "1730J5A1B2C3D4E5"

    def test_sn_code_default_empty(self):
        device = VattiDevice.from_api(_device_data())
        assert device.sn_code == ""

    def test_name_fallback_chain(self):
        device = VattiDevice.from_api(_device_data(nickname=None))
        assert device.name == "devName0"
        device2 = VattiDevice.from_api(_device_data(nickname=None, deviceName=None))
        assert device2.name == "JSQ30-i12581E-16"

    def test_status_desc_online_chinese(self):
        device = VattiDevice.from_api(_device_data(status=None, statusDesc="在线"))
        assert device.online is True

    def test_status_desc_online_english(self):
        device = VattiDevice.from_api(_device_data(status=0, statusDesc="Online"))
        assert device.online is True

    def test_offline(self):
        device = VattiDevice.from_api(_device_data(status=0))
        assert device.online is False

    def test_missing_id_raises(self):
        with pytest.raises(ValueError):
            VattiDevice.from_api(_device_data(id=None))

    def test_device_id_fallback(self):
        device = VattiDevice.from_api(_device_data(id=None, deviceId="fallback"))
        assert device.device_id == "fallback"


class TestDeviceState:
    def test_get(self):
        state = DeviceState(device_id="d1", props={"owater_temp": "42"})
        assert state.get("owater_temp") == "42"
        assert state.get("missing") is None

    def test_get_int(self):
        state = DeviceState(device_id="d1", props={"a": "7", "b": "", "c": "x"})
        assert state.get_int("a") == 7
        assert state.get_int("b") is None
        assert state.get_int("c") is None
        assert state.get_int("missing") is None

    def test_get_int_float_string(self):
        state = DeviceState(device_id="d1", props={"a": "7.9"})
        assert state.get_int("a") == 7

    def test_get_float(self):
        state = DeviceState(device_id="d1", props={"a": "-59.5"})
        assert state.get_float("a") == -59.5

    def test_bit(self):
        state = DeviceState(device_id="d1", props={"func_switch": "40"})
        # 40 = 0b101000 -> bit3 与 bit5 为真
        assert state.bit("func_switch", 3) is True
        assert state.bit("func_switch", 5) is True
        assert state.bit("func_switch", 1) is False
        assert state.bit("missing", 1) is None

    def test_bit_negative_value(self):
        # rssi 类负值字符串按补码位处理不崩溃
        state = DeviceState(device_id="d1", props={"v": "-59"})
        assert isinstance(state.bit("v", 0), bool)

