"""华帝智慧家配置流程、重新认证流程与选项流程。

正常添加：
  user(手机号) -> captcha(滑块票据) -> sms(验证码) -> 创建条目

重新认证（token 失效或被顶号时由 HA 自动唤起）：
  reauth_confirm -> captcha -> sms -> 更新条目中的 token 并重载

滑块方案：集成在临时端口托管滑块页面，用户在浏览器完成滑块后把票据
JSON 粘贴回配置流程；票据是一次性的，发送失败需重新滑块。
"""

from __future__ import annotations

import html
import re
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    TextSelector,
    TextSelectorConfig,
)

from .api import VattiClient
from .captcha import CaptchaTicketServer, parse_ticket_text
from .const import (
    CONF_ENABLE_CLOUD_SCENES,
    CONF_FAMILY_ID,
    CONF_FAMILY_NAME,
    CONF_PHONE,
    CONF_POLL_INTERVAL,
    CONF_RELOAD_INTERVAL,
    CONF_TOKEN,
    DEFAULT_ENABLE_CLOUD_SCENES,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_RELOAD_INTERVAL,
    DOMAIN,
    MAX_POLL_INTERVAL,
    MAX_RELOAD_INTERVAL,
    MIN_POLL_INTERVAL,
    MIN_RELOAD_INTERVAL,
)
from .exceptions import (
    VattiApiError,
    VattiCaptchaError,
    VattiConnectionError,
    VattiLoginError,
    VattiSmsError,
)
from .models import CaptchaTicket

_PHONE_RE = re.compile(r"^1\d{10}$")


def _normalize_phone(raw: str) -> str:
    """去掉空格、连字符，并剥离 +86 前缀。"""
    phone = re.sub(r"[\s\-+]", "", raw or "")
    if len(phone) == 13 and phone.startswith("86"):
        phone = phone[2:]
    return phone


def _mask_phone(phone: str) -> str:
    return f"{phone[:3]}****{phone[-4:]}" if len(phone) >= 7 else phone


def _has_entry_with_phone(hass: HomeAssistant, phone: str) -> bool:
    """按手机号判重，兜底旧版创建的无 unique_id 条目。

    unique_id 判重只覆盖带 unique_id 的条目；早期版本创建的条目没
    有该字段，同一账号可被重复添加，造成实体 unique_id 冲突与双协
    调器并发轮询，必须按 data 里保存的手机号再查一遍。
    """
    for existing in hass.config_entries.async_entries():
        if getattr(existing, "source", "") == "ignore":
            continue
        if _normalize_phone(str(existing.data.get(CONF_PHONE) or "")) == phone:
            return True
    return False


def _family_key(family: dict[str, Any]) -> str:
    """家庭主键：抓包确认条目主键为 familyId（id 字段不存在）。"""
    return str(family.get("familyId") or family.get("id") or "")


def _family_mapping(families: list[dict[str, Any]]) -> dict[str, str]:
    """构造家庭下拉选择映射 {familyId: 名称}；id 缺失或重复的条目跳过。"""
    mapping: dict[str, str] = {}
    for family in families:
        key = _family_key(family)
        if key and key not in mapping:
            mapping[key] = str(family.get("name") or key)
    return mapping


def format_urls(urls: list[str]) -> str:
    """候选地址渲染为链接列表，每项在新标签页打开。

    必须输出带 target="_blank" 的 <a> 标签，不能用 Markdown 链接：
    配置流弹窗（step-flow-form 的 _clickHandler → isNavigationClick）
    会把描述里同源、无 target 的左键链接当作站内路由处理——先关闭
    配置弹窗再做 SPA 跳转；滑块页不在前端路由表里，最终被重定向回
    首页。target="_blank" 让拦截逻辑直接放行，浏览器新开标签页直连
    HA 后端的滑块页，配置流程原样保留。<a> 的 href/title/target
    属性在 HA 前端 xss 白名单内，不会被标签过滤。
    """
    return "\n".join(
        f'- <a href="{html.escape(url, quote=True)}" target="_blank">'
        f"{html.escape(url)}</a>"
        for url in urls
    )


def format_url_link(url: str) -> str:
    """主链接：新标签页打开的锚点，锚文本为地址本身（语言无关）。

    注意：HTML 必须经占位符传入描述，翻译模板（translations 的
    description）里绝不能出现 <a ...> 等带属性的 HTML 标签——配置流
    描述经 HA 的 ICU MessageFormat 解析，ICU 标签不支持属性，会直接
    抛 INVALID_TAG，整个描述退化为 "Translation error: INVALID_TAG"。
    """
    safe = html.escape(url, quote=True)
    return f'<a href="{safe}" target="_blank">{safe}</a>'


class VattiConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """华帝智慧家配置流程。"""

    VERSION = 1

    def __init__(self) -> None:
        self._phone: str | None = None
        self._captcha_server: CaptchaTicketServer | None = None
        self._reauth_entry: config_entries.ConfigEntry | None = None
        self._pending_token: str | None = None
        self._families: list[dict[str, Any]] = []

    @callback
    def async_remove(self) -> None:
        """流程被取消或结束时关闭滑块页服务（HA 以 callback 方式通知）。

        async_remove 是同步回调，用 hass.async_create_task 安排异步关闭。
        """
        if self._captcha_server is not None:
            server = self._captcha_server
            self._captcha_server = None
            self.hass.async_create_task(server.stop())

    async def _async_close_captcha(self) -> None:
        if self._captcha_server is not None:
            await self._captcha_server.stop()
            self._captcha_server = None

    def _new_client(self) -> VattiClient:
        return VattiClient(async_get_clientsession(self.hass))

    def _resolve_ticket(self, text: str) -> CaptchaTicket:
        """优先使用用户粘贴的票据；留空时取页面自动回传的缓存票据。"""
        if text.strip():
            return parse_ticket_text(text)
        cached = self._captcha_server.store.take() if self._captcha_server else None
        if cached is None:
            raise VattiCaptchaError("未收到自动回传的票据，请先完成滑块或手动粘贴票据")
        return cached

    # ------------------------------------------------------------------
    # 正常添加
    # ------------------------------------------------------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """第一步：输入手机号。"""
        errors: dict[str, str] = {}
        if user_input is not None:
            phone = _normalize_phone(str(user_input[CONF_PHONE]))
            if not _PHONE_RE.match(phone):
                # 字段级错误：前端在输入框旁展示，而非表单顶部
                errors[CONF_PHONE] = "invalid_phone"
            else:
                await self.async_set_unique_id(phone)
                self._abort_if_unique_id_configured()
                if _has_entry_with_phone(self.hass, phone):
                    return self.async_abort(reason="already_configured")
                self._phone = phone
                return await self.async_step_captcha()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_PHONE): str}),
            errors=errors,
        )

    async def async_step_captcha(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """第二步：滑块票据并发送短信验证码。"""
        errors: dict[str, str] = {}
        if self._captcha_server is None:
            self._captcha_server = CaptchaTicketServer(self.hass)
            await self._captcha_server.start()
        placeholders = {
            "phone": _mask_phone(self._phone or ""),
            "urls": format_urls(self._captcha_server.urls),
            "url_plain": self._captcha_server.urls[0],
            # 主链接锚点：HTML 经占位符进描述，翻译模板保持纯文本
            # （ICU 模板含 <a href=...> 会抛 INVALID_TAG，见 format_url_link）
            "url_link": format_url_link(self._captcha_server.urls[0]),
        }
        if user_input is not None:
            try:
                ticket = self._resolve_ticket(str(user_input.get("ticket_json") or ""))
                await self._new_client().send_sms_code(self._phone or "", ticket)
            except VattiCaptchaError as err:
                errors["base"] = "invalid_ticket"
                placeholders["detail"] = str(err)
            except VattiSmsError as err:
                errors["base"] = "sms_send_failed"
                placeholders["detail"] = str(err)
            except VattiConnectionError:
                errors["base"] = "cannot_connect"
            else:
                return await self.async_step_sms()
        return self.async_show_form(
            step_id="captcha",
            data_schema=vol.Schema(
                {
                    vol.Optional("ticket_json"): TextSelector(
                        TextSelectorConfig(multiline=True)
                    )
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_sms(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """第三步：输入短信验证码并登录。"""
        errors: dict[str, str] = {}
        placeholders = {"phone": _mask_phone(self._phone or "")}
        if user_input is not None:
            client = self._new_client()
            try:
                token = await client.login_sms(
                    self._phone or "",
                    str(user_input["verification_code"]),
                )
                await client.user_info()
            except VattiLoginError as err:
                errors["base"] = "invalid_code"
                placeholders["detail"] = str(err)
            except VattiApiError as err:
                errors["base"] = "login_failed"
                placeholders["detail"] = str(err)
            except VattiConnectionError:
                errors["base"] = "cannot_connect"
            else:
                await self._async_close_captcha()
                self._pending_token = token
                if self._reauth_entry is not None:
                    # 重新认证保留原条目的家庭选择等既有字段
                    merged = {**self._reauth_entry.data, CONF_PHONE: self._phone, CONF_TOKEN: token}
                    return await self._async_finish_reauth(merged)
                return await self.async_step_family()
        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema({vol.Required("verification_code"): str}),
            errors=errors,
            description_placeholders=placeholders,
        )

    # ------------------------------------------------------------------
    # 家庭选择
    # ------------------------------------------------------------------
    async def async_step_family(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """登录成功后选择家庭；单家庭自动跳过，拉取失败自动跳过。"""
        if user_input is not None and self._families:
            family_id = str(user_input["family_id"])
            family_name = next(
                (
                    str(f.get("name") or "")
                    for f in self._families
                    if _family_key(f) == family_id
                ),
                "",
            )
            return self.async_create_entry(
                title=f"华帝智慧家 {_mask_phone(self._phone or '')}",
                data={
                    CONF_PHONE: self._phone,
                    CONF_TOKEN: self._pending_token,
                    CONF_FAMILY_ID: family_id,
                    CONF_FAMILY_NAME: family_name,
                },
            )
        try:
            client = self._new_client()
            client.update_token(self._pending_token)
            self._families = await client.family_list()
        except (VattiConnectionError, VattiApiError):
            # 家庭列表拉取失败不阻塞添加：运行时自动取第一个家庭
            return self._async_create_entry_auto_family()
        if len(self._families) <= 1:
            return self._async_create_entry_auto_family()
        return self.async_show_form(
            step_id="family",
            data_schema=vol.Schema(
                {vol.Required("family_id"): vol.In(_family_mapping(self._families))}
            ),
        )

    def _async_create_entry_auto_family(self) -> FlowResult:
        """不带家庭选择创建条目（运行时自动取第一个家庭）。"""
        return self.async_create_entry(
            title=f"华帝智慧家 {_mask_phone(self._phone or '')}",
            data={CONF_PHONE: self._phone, CONF_TOKEN: self._pending_token},
        )

    # ------------------------------------------------------------------
    # 重新认证
    # ------------------------------------------------------------------
    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """token 失效时由 HA 自动唤起。"""
        self._phone = entry_data.get(CONF_PHONE)
        entry_id = self.context.get("entry_id")
        if entry_id:
            self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id)
        if not self._phone or self._reauth_entry is None:
            return self.async_abort(reason="reauth_failed")
        await self.async_set_unique_id(self._phone)
        self._abort_if_unique_id_mismatch()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """确认后走与正常添加相同的滑块 + 短信流程。"""
        if user_input is not None:
            return await self.async_step_captcha()
        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"phone": _mask_phone(self._phone or "")},
        )

    async def _async_finish_reauth(self, data: dict[str, Any]) -> FlowResult:
        entry = self._reauth_entry
        assert entry is not None  # noqa: S101 - async_step_reauth 已校验
        self.hass.config_entries.async_update_entry(entry, data=data)
        await self.hass.config_entries.async_reload(entry.entry_id)
        return self.async_abort(reason="reauth_successful")

    # ------------------------------------------------------------------
    # 选项
    # ------------------------------------------------------------------
    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> VattiOptionsFlow:
        return VattiOptionsFlow()


class VattiOptionsFlow(config_entries.OptionsFlow):
    """选项：轮询间隔、自动全量重载间隔、家庭切换与云场景开关。"""

    def __init__(self) -> None:
        self._family_names: dict[str, str] = {}

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            # 服务端兜底校验（selector 仅是前端约束）
            try:
                interval = int(user_input[CONF_POLL_INTERVAL])
            except (TypeError, ValueError):
                interval = DEFAULT_POLL_INTERVAL
            user_input[CONF_POLL_INTERVAL] = max(
                MIN_POLL_INTERVAL, min(MAX_POLL_INTERVAL, interval)
            )
            try:
                reload_interval = int(user_input.get(CONF_RELOAD_INTERVAL, 0))
            except (TypeError, ValueError):
                reload_interval = DEFAULT_RELOAD_INTERVAL
            # 0 表示关闭，其余夹到允许区间
            user_input[CONF_RELOAD_INTERVAL] = (
                0
                if reload_interval == 0
                else max(MIN_RELOAD_INTERVAL, min(MAX_RELOAD_INTERVAL, reload_interval))
            )
            # 家庭选择属于条目数据（data），从选项提交里剥离后写入；
            # update listener 随即重载条目，协调器按新家庭重建设备清单
            family_id = str(user_input.pop(CONF_FAMILY_ID, "") or "")
            if family_id and family_id != str(
                self.config_entry.data.get(CONF_FAMILY_ID) or ""
            ):
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        **self.config_entry.data,
                        CONF_FAMILY_ID: family_id,
                        CONF_FAMILY_NAME: self._family_names.get(family_id, ""),
                    },
                )
            return self.async_create_entry(title="", data=user_input)
        options = self.config_entry.options
        errors: dict[str, str] = {}
        family_mapping: dict[str, str] = {}
        try:
            client = VattiClient(
                async_get_clientsession(self.hass),
                token=str(self.config_entry.data.get(CONF_TOKEN) or ""),
            )
            self._family_names = _family_mapping(await client.family_list())
            family_mapping = dict(self._family_names)
        except (VattiConnectionError, VattiApiError):
            # 家庭列表拉取失败时隐藏家庭选择，其余选项照常可改
            errors["base"] = "cannot_connect"
        current_family = str(self.config_entry.data.get(CONF_FAMILY_ID) or "")
        if current_family and current_family not in family_mapping:
            family_mapping[current_family] = str(
                self.config_entry.data.get(CONF_FAMILY_NAME) or current_family
            )
        schema: dict[Any, Any] = {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_POLL_INTERVAL, max=MAX_POLL_INTERVAL, step=1
                )
            ),
            vol.Required(
                CONF_RELOAD_INTERVAL,
                default=options.get(CONF_RELOAD_INTERVAL, DEFAULT_RELOAD_INTERVAL),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0, max=MAX_RELOAD_INTERVAL, step=300
                )
            ),
        }
        if family_mapping:
            schema[
                vol.Required(
                    CONF_FAMILY_ID,
                    default=current_family or next(iter(family_mapping)),
                )
            ] = vol.In(family_mapping)
        schema[
            vol.Required(
                CONF_ENABLE_CLOUD_SCENES,
                default=options.get(
                    CONF_ENABLE_CLOUD_SCENES, DEFAULT_ENABLE_CLOUD_SCENES
                ),
            )
        ] = BooleanSelector()
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(schema), errors=errors
        )
