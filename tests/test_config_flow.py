"""config_flow.py 与 captcha.py 纯函数测试。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.vatti_smart_ha.captcha import parse_ticket_text
from custom_components.vatti_smart_ha.config_flow import (
    VattiConfigFlow,
    _mask_phone,
    _normalize_phone,
)
from custom_components.vatti_smart_ha.exceptions import VattiCaptchaError


class TestNormalizePhone:
    def test_plain(self):
        assert _normalize_phone("13800000000") == "13800000000"

    def test_spaces(self):
        assert _normalize_phone("138 0000 0000") == "13800000000"

    def test_dashes(self):
        assert _normalize_phone("138-0000-0000") == "13800000000"

    def test_plus86(self):
        assert _normalize_phone("+8613800000000") == "13800000000"

    def test_86_prefix(self):
        assert _normalize_phone("8613800000000") == "13800000000"

    def test_landline_untouched(self):
        # 非手机号长度不做 86 剥离
        assert _normalize_phone("861012345678") == "861012345678"


class TestMaskPhone:
    def test_full(self):
        assert _mask_phone("13800001111") == "138****1111"

    def test_short(self):
        assert _mask_phone("12345") == "12345"


class TestParseTicket:
    def test_snake_case(self):
        text = '{"captcha_id":"c","lot_number":"l","captcha_output":"o","pass_token":"p","gen_time":"1"}'
        ticket = parse_ticket_text(text)
        assert ticket.captcha_id == "c"
        assert ticket.lot_number == "l"

    def test_code_fence(self):
        text = '```json\n{"captcha_id":"c","lot_number":"l","captcha_output":"o","pass_token":"p","gen_time":"1"}\n```'
        assert parse_ticket_text(text).lot_number == "l"

    def test_quoted(self):
        text = "'{\"captcha_id\":\"c\",\"lot_number\":\"l\",\"captcha_output\":\"o\",\"pass_token\":\"p\",\"gen_time\":\"1\"}'"
        assert parse_ticket_text(text).captcha_id == "c"

    def test_nested_result(self):
        text = '{"result": {"captcha_id":"c","lot_number":"l","captcha_output":"o","pass_token":"p","gen_time":"1"}}'
        assert parse_ticket_text(text).captcha_id == "c"

    def test_empty_raises(self):
        with pytest.raises(VattiCaptchaError):
            parse_ticket_text("   ")

    def test_invalid_json_raises(self):
        with pytest.raises(VattiCaptchaError):
            parse_ticket_text("{bad json")

    def test_missing_fields_raises(self):
        with pytest.raises(VattiCaptchaError):
            parse_ticket_text('{"lot_number":"l"}')


class TestCaptchaPage:
    """滑块页资源与挂载路径守卫。"""

    @staticmethod
    def _assets_dir() -> Path:
        """自动发现集成目录（本地目录名可能是 Vatti-Smart-Ha）。"""
        root = Path(__file__).resolve().parent.parent / "custom_components"
        for name in ("vatti_smart_ha", "Vatti-Smart-Ha"):
            p = root / name
            if (p / "manifest.json").exists():
                return p / "captcha_assets"
        return root / "vatti_smart_ha" / "captcha_assets"

    _ASSETS = property(lambda self: self._assets_dir())

    def test_page_posts_to_relative_ticket(self):
        """回传地址按挂载路径推导（兼容无尾斜杠/反代子路径），退回相对解析。"""
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert "var MOUNT = '/api/vatti_captcha';" in html
        assert "location.pathname.indexOf(MOUNT)" in html
        assert "new URL('ticket', location.href)" in html
        assert "fetch('/ticket'" not in html

    def test_page_has_retry_button(self):
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert 'id="retry"' in html

    def test_gt4_panel_centered(self):
        """GT4 弹出层强制视口居中，避免锚点靠上时面板越出视口。"""
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert ".geetest_box_wrap" in html
        assert "translate(-50%, -50%)" in html
        assert "position: fixed" in html

    def test_card_vertically_centered(self):
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert "display: flex" in html
        assert "margin: auto" in html

    def test_page_js_relative_reference(self):
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert 'src="./ct4.js"' in html

    def test_page_has_no_captcha_id_input(self):
        """captchaId 输入框已移除，改为 URL 参数覆盖。"""
        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert 'id="cid"' not in html
        assert "params.get('captchaId')" in html

    def test_view_path_under_api_prefix(self):
        """挂载点必须在 /api/ 下，避开前端服务 worker 的 SPA 路由。"""
        integration = sys.modules["custom_components.vatti_smart_ha"]
        assert integration.captcha._VIEW_URLPATH == "/api/vatti_captcha"

    def test_links_open_new_window(self):
        """config_flow 生成的链接必须带 target="_blank"。

        HA 配置流弹窗会把描述里同源、无 target 的左键链接按站内路由
        处理（先关弹窗再 SPA 跳转），滑块页不在前端路由表里，点击会
        被送回首页；target="_blank" 使拦截逻辑放行并新开标签页。
        """
        import custom_components.vatti_smart_ha as integration

        html = (self._ASSETS / "index.html").read_text(encoding="utf-8")
        assert html
        source = Path(integration.config_flow.__file__)
        code = source.read_text(encoding="utf-8")
        assert 'target="_blank"' in code
        assert "<a " in code

    def test_format_urls_render_blank_links(self):
        """候选地址每项都是带 target="_blank" 的链接，禁止退回 Markdown 链接。"""
        from custom_components.vatti_smart_ha.config_flow import format_urls

        url = "http://x:8123/api/vatti_captcha/"
        urls = format_urls([url])
        assert f'<a href="{url}" target="_blank">{url}</a>' in urls
        assert f"]({url})" not in urls

    def test_format_urls_escapes_html(self):
        """候选地址进入 href/文本前做 HTML 转义。"""
        from custom_components.vatti_smart_ha.config_flow import format_urls

        urls = format_urls(['http://x:8123/a?b=1&c="2"'])
        assert '<a href="http://x:8123/a?b=1&amp;c=&quot;2&quot;" target="_blank">' in urls

    def test_format_url_link(self):
        """主链接占位符：带 target=_blank 的锚点，HTML 经转义。"""
        from custom_components.vatti_smart_ha.config_flow import format_url_link

        url = "http://x:8123/api/vatti_captcha/"
        assert format_url_link(url) == f'<a href="{url}" target="_blank">{url}</a>'
        escaped = format_url_link('http://x:8123/a?b=1&c="2"')
        assert "&amp;" in escaped and "&quot;" in escaped

    def test_translations_have_no_html(self):
        """翻译模板必须是 ICU 纯文本：不允许任何 < 标签。

        配置流描述经 HA 的 ICU MessageFormat 解析，ICU 标签不支持属
        性，模板里出现 <a href=...> 会抛 INVALID_TAG，整个描述退化为
        "Translation error: INVALID_TAG"。HTML 只能经占位符传入。
        注意 HA 翻译的步骤键是单数 "step"；遍历必须取对键，否则
        测试空转（本测试的前身就是这样漏掉了 INVALID_TAG 回归）。
        """
        import json

        translations_dir = Path(__file__).resolve().parent.parent / "custom_components" / "vatti_smart_ha" / "translations"
        for path in translations_dir.glob("*.json"):
            strings = json.loads(path.read_text(encoding="utf-8"))
            config = strings.get("config", {})
            assert "step" in config, f"{path.name} 缺 config.step 段"
            for step in config.get("step", {}).values():
                for key, value in step.items():
                    if isinstance(value, str):
                        assert "<" not in value, (
                            f"{path.name} {key} 含 HTML/标签字符，会触发 ICU INVALID_TAG"
                        )

    def test_translations_main_link_uses_placeholder(self):
        """滑块步骤主链接必须经 url_link 占位符注入。"""
        import json

        translations_dir = Path(__file__).resolve().parent.parent / "custom_components" / "vatti_smart_ha" / "translations"
        for path in translations_dir.glob("*.json"):
            strings = json.loads(path.read_text(encoding="utf-8"))
            description = strings["config"]["step"]["captcha"]["description"]
            assert "{url_link}" in description, f"{path.name} 缺 url_link 占位符"

    def test_no_deprecated_async_add_job(self):
        """async_add_job 已弃用，必须使用 async_create_task。"""
        source = Path(__file__).resolve().parent.parent / "custom_components" / "vatti_smart_ha" / "config_flow.py"
        assert "async_add_job" not in source.read_text(encoding="utf-8")


class TestLegacyPhoneDedupe:
    """旧版条目无 unique_id，按手机号兜底判重。"""

    def _entry(self, phone, source="user"):
        entry = MagicMock()
        entry.source = source
        entry.data = {"phone": phone} if phone is not None else {}
        return entry

    def test_detects_same_phone_normalized(self):
        from custom_components.vatti_smart_ha.config_flow import _has_entry_with_phone

        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [
            self._entry("+8613800000000")
        ]
        assert _has_entry_with_phone(hass, "13800000000") is True

    def test_ignores_other_phones_and_disabled_entries(self):
        from custom_components.vatti_smart_ha.config_flow import _has_entry_with_phone

        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [
            self._entry("13911112222"),
            self._entry("13800000000", source="ignore"),
        ]
        assert _has_entry_with_phone(hass, "13800000000") is False

    def test_empty_phone_entries_dont_match(self):
        from custom_components.vatti_smart_ha.config_flow import _has_entry_with_phone

        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [self._entry(None)]
        assert _has_entry_with_phone(hass, "13800000000") is False


class TestCandidateHosts:
    """滑块页候选主机：不得包含回环地址。"""

    def test_no_loopback_in_candidates(self):
        """127.0.0.1 只有浏览器跑在 HA 本机时才可达，不应作为候选展示。"""
        import custom_components.vatti_smart_ha.captcha as captcha

        hass = MagicMock()
        hosts = captcha._candidate_hosts(hass)
        assert "127.0.0.1" not in hosts
        assert "localhost" not in hosts
        assert "homeassistant.local" in hosts


class TestFamilyMapping:
    """家庭映射纯函数与协调器选家庭行为。"""

    def test_mapping_prefers_family_id_and_skips_empty(self):
        from custom_components.vatti_smart_ha.config_flow import _family_mapping

        assert _family_mapping(
            [
                {"familyId": "f1", "name": "我的家"},
                {"id": "x", "name": "无 familyId 但重复键"},  # 无 familyId，键取 id
                {"name": "缺键"},
                {"familyId": "f1", "name": "重复"},
            ]
        ) == {"f1": "我的家", "x": "无 familyId 但重复键"}

    def test_mapping_falls_back_to_key_as_name(self):
        from custom_components.vatti_smart_ha.config_flow import _family_mapping

        assert _family_mapping([{"familyId": "f9"}]) == {"f9": "f9"}

    async def test_coordinator_prefers_configured_family(self, integration):
        """配置了 family_id 时按选定家庭解析，忽略第一个。"""
        coord = integration.coordinator.VattiDataCoordinator.__new__(
            integration.coordinator.VattiDataCoordinator
        )
        entry = MagicMock()
        entry.data = {"family_id": "f2"}
        coord.entry = entry
        runtime = integration.coordinator.VattiRuntimeData(client=MagicMock())
        coord.entry.runtime_data = runtime
        client = MagicMock()
        client.family_list = AsyncMock(
            return_value=[
                {"familyId": "f1", "name": "第一"},
                {"familyId": "f2", "name": "第二"},
            ]
        )
        runtime.client = client
        coord.client = client
        assert await coord._async_resolve_family() == "f2"

    async def test_coordinator_falls_back_when_family_missing(self, integration):
        """选定家庭被云端删除时回退第一个并继续工作。"""
        coord = integration.coordinator.VattiDataCoordinator.__new__(
            integration.coordinator.VattiDataCoordinator
        )
        entry = MagicMock()
        entry.data = {"family_id": "gone"}
        coord.entry = entry
        runtime = integration.coordinator.VattiRuntimeData(client=MagicMock())
        coord.entry.runtime_data = runtime
        client = MagicMock()
        client.family_list = AsyncMock(return_value=[{"familyId": "f1", "name": "第一"}])
        runtime.client = client
        coord.client = client
        assert await coord._async_resolve_family() == "f1"
