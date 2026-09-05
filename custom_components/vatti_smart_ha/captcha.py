"""滑块验证票据处理与本地滑块页托管。

配置流程中的滑块验证方案：
1. 集成把 GT4 滑块页面挂到 HA 的 HTTP 端口下（/vatti_captcha 路径），
   通过 http 集成注册视图；HA 的 HTTP 端口在容器/反代环境必然已映射，
   浏览器一定能访问；
2. http 集成不可用时退回独立临时端口服务；
3. 用户在浏览器完成滑块后，页面把票据 JSON 自动回传并同时显示在
   文本框中供手动复制；
4. 配置流程中票据输入框留空提交即使用自动回传的票据，粘贴亦可。

票据是一次性的：短信发送失败后需要重新完成滑块。
"""

from __future__ import annotations

import asyncio
import logging
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web

from homeassistant.core import HomeAssistant

from .const import DEFAULT_CAPTCHA_ID
from .exceptions import VattiCaptchaError
from .models import CaptchaTicket

_LOGGER = logging.getLogger(__name__)

_ASSETS = Path(__file__).parent / "captcha_assets"
# 挂在 /api/ 前缀下：该路径由 HA 后端直接处理，不会被前端服务 worker
# 的 app-shell 路由拦截（/vatti_captcha 会被 SPA 重定向回首页）
_VIEW_URLPATH = "/api/vatti_captcha"

# 票据回传后保留的秒数；超时视为过期，需重新滑块
TICKET_TTL_SECONDS = 300


# 页面与接口的免缓存响应头；票据端点被缓存会导致旧票据覆盖新票据
_NO_CACHE_HEADERS = {"Cache-Control": "no-store, no-cache, must-revalidate"}


def parse_ticket_text(text: str) -> CaptchaTicket:
    """解析用户粘贴的票据文本，容忍多余空白与代码围栏。"""
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    text = text.strip().strip("`\"'").strip()
    if not text:
        raise VattiCaptchaError("票据内容为空")
    return CaptchaTicket.from_json(text)


def _candidate_hosts(hass: HomeAssistant) -> list[str]:
    """给出滑块页面的候选访问地址主机名（按优先级）。

    不再提供 127.0.0.1 候选：回环地址只有在"浏览器恰好运行在 HA
    所在机器上"时才可达，对手机/局域网其他设备的用户是死链接，
    除此之外仅兜底 homeassistant.local（HAOS 的 mDNS 名称）。
    """
    hosts: list[str] = []
    try:
        from homeassistant.helpers.network import get_url

        url = get_url(hass, allow_cloud=False)
        host = urlparse(url).hostname
        if host:
            hosts.append(str(host))
    except Exception:  # noqa: BLE001 - 未配置内外网地址时走兜底
        pass
    if "homeassistant.local" not in hosts:
        hosts.append("homeassistant.local")
    return hosts


class CaptchaTicketStore:
    """票据缓存：页面回传写入，配置流取走消费。"""

    def __init__(self) -> None:
        self._ticket: CaptchaTicket | None = None
        self._received_at: float = 0.0

    def put(self, ticket: CaptchaTicket) -> None:
        self._ticket = ticket
        self._received_at = time.time()

    def take(self) -> CaptchaTicket | None:
        """取走票据（取后即清）；超过 TTL 或不存在时返回 None。"""
        if self._ticket is None:
            return None
        if time.time() - self._received_at > TICKET_TTL_SECONDS:
            self._ticket = None
            return None
        ticket = self._ticket
        self._ticket = None
        return ticket

    def peek(self) -> CaptchaTicket | None:
        """查看缓存但不消费。"""
        if self._ticket is None:
            return None
        if time.time() - self._received_at > TICKET_TTL_SECONDS:
            self._ticket = None
            return None
        return self._ticket


# 进程级共享：同一 HA 实例内的多次尝试不必重复滑块
_SHARED_STORE = CaptchaTicketStore()


def get_shared_store() -> CaptchaTicketStore:
    return _SHARED_STORE


async def _read_asset(hass: HomeAssistant, name: str) -> str:
    """读取资源文件；文件 IO 放到执行器避免阻塞事件循环。"""
    def _read() -> str:
        return (_ASSETS / name).read_text(encoding="utf-8")

    return await hass.async_add_executor_job(_read)


async def _handle_ticket_request(
    request: web.Request, store: CaptchaTicketStore
) -> web.Response:
    """解析页面回传的票据 JSON 并写入缓存；两种托管方式共用。"""
    try:
        payload = await request.json()
    except ValueError:
        return web.json_response(
            {"ok": False, "error": "invalid json"},
            status=HTTPStatus.BAD_REQUEST,
        )
    try:
        ticket = CaptchaTicket.from_json(payload)
    except VattiCaptchaError as err:
        return web.json_response(
            {"ok": False, "error": str(err)},
            status=HTTPStatus.BAD_REQUEST,
            headers=_NO_CACHE_HEADERS,
        )
    store.put(ticket)
    _LOGGER.info("已收到滑块票据 (lot_number=%s)", ticket.lot_number)
    return web.json_response({"ok": True}, headers=_NO_CACHE_HEADERS)


# embedded 视图为进程级常驻，只注册一次；重复调用 register_view 会堆积路由
_VIEWS_REGISTERED = False


def _register_views(hass: HomeAssistant, store: CaptchaTicketStore) -> bool:
    """把滑块页视图注册到 HA 的 HTTP 组件；http 集成不可用时返回 False。"""
    global _VIEWS_REGISTERED
    try:
        from homeassistant.components.http import HomeAssistantView
    except ImportError:
        return False
    if _VIEWS_REGISTERED:
        return True

    class _VattiCaptchaPageView(HomeAssistantView):
        """GET /vatti_captcha：滑块页面。"""

        url = _VIEW_URLPATH
        extra_urls = [_VIEW_URLPATH + "/"]
        name = "api:vatti_captcha:page"
        requires_auth = False

        async def get(self, request: web.Request) -> web.Response:
            html = await _read_asset(request.app["hass"], "index.html")
            return web.Response(
                text=html.replace("__DEFAULT_CAPTCHA_ID__", DEFAULT_CAPTCHA_ID),
                content_type="text/html",
                charset="utf-8",
                headers=_NO_CACHE_HEADERS,
            )

    class _VattiCaptchaJsView(HomeAssistantView):
        """GET /vatti_captcha/ct4.js：GT4 加载脚本。"""

        url = _VIEW_URLPATH + "/ct4.js"
        name = "api:vatti_captcha:js"
        requires_auth = False

        async def get(self, request: web.Request) -> web.Response:
            js = await _read_asset(request.app["hass"], "ct4.js")
            return web.Response(
                text=js,
                content_type="application/javascript",
                charset="utf-8",
                headers=_NO_CACHE_HEADERS,
            )

    class _VattiCaptchaTicketView(HomeAssistantView):
        """POST /vatti_captcha/ticket：页面回传票据。"""

        url = _VIEW_URLPATH + "/ticket"
        name = "api:vatti_captcha:ticket"
        requires_auth = False

        async def post(self, request: web.Request) -> web.Response:
            return await _handle_ticket_request(request, store)

    hass.http.register_view(_VattiCaptchaPageView())
    hass.http.register_view(_VattiCaptchaJsView())
    hass.http.register_view(_VattiCaptchaTicketView())
    _VIEWS_REGISTERED = True
    return True


class CaptchaTicketServer:
    """滑块页面服务：优先挂 HA HTTP 端口，退回独立临时端口。"""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._runner: web.AppRunner | None = None
        self._port: int | None = None
        self.mode: str | None = None
        self.urls: list[str] = []
        self.store: CaptchaTicketStore = get_shared_store()

    async def start(self) -> list[str]:
        """启动服务，返回可访问的页面地址列表。"""
        if self.mode is not None:
            return self.urls

        if self._try_embedded():
            self.mode = "embedded"
            port = self._get_hass_port()
            suffix = f":{port}" if port else ""
            self.urls = [
                f"http://{host}{suffix}{_VIEW_URLPATH}/"
                for host in _candidate_hosts(self._hass)
            ]
            _LOGGER.info("滑块验证页面已挂载到 HA HTTP 端口: %s", self.urls[0])
            return self.urls

        await self._start_standalone()
        return self.urls

    def _try_embedded(self) -> bool:
        """把视图注册到 HA 的 HTTP 组件。"""
        try:
            return _register_views(self._hass, self.store)
        except Exception as err:  # noqa: BLE001 - http 组件未就绪等情况
            _LOGGER.debug("挂载到 HA HTTP 端口失败，改用独立端口: %s", err)
            return False

    async def _start_standalone(self) -> None:
        """独立临时端口服务（http 集成不可用时的退路）。"""
        store = self.store
        hass = self._hass

        async def _page(request: web.Request) -> web.Response:
            html = await _read_asset(hass, "index.html")
            return web.Response(
                text=html.replace("__DEFAULT_CAPTCHA_ID__", DEFAULT_CAPTCHA_ID),
                content_type="text/html",
                charset="utf-8",
                headers=_NO_CACHE_HEADERS,
            )

        async def _js(request: web.Request) -> web.Response:
            js = await _read_asset(hass, "ct4.js")
            return web.Response(
                text=js,
                content_type="application/javascript",
                charset="utf-8",
                headers=_NO_CACHE_HEADERS,
            )

        async def _ticket(request: web.Request) -> web.Response:
            return await _handle_ticket_request(request, store)

        app = web.Application()
        app.router.add_get(_VIEW_URLPATH, _page)
        app.router.add_get(_VIEW_URLPATH + "/", _page)
        app.router.add_get(_VIEW_URLPATH + "/ct4.js", _js)
        app.router.add_post(_VIEW_URLPATH + "/ticket", _ticket)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", 0)
        await site.start()
        # AppRunner.addresses 是启动后的公开访问器，避免触碰 aiohttp 私有属性
        if self._runner.addresses:
            host, port = self._runner.addresses[0][:2]
            self._port = int(port)
        else:  # pragma: no cover - aiohttp 启动失败时应已抛异常
            raise RuntimeError("独立滑块服务启动后未监听任何地址")
        self.mode = "standalone"
        self.urls = [
            f"http://{host_addr}:{self._port}{_VIEW_URLPATH}/"
            for host_addr in _candidate_hosts(self._hass)
        ]
        _LOGGER.info("滑块验证页面已启动（独立端口）: %s", self.urls[0])

    def _get_hass_port(self) -> int | None:
        """取 HA HTTP 监听端口；取不到时返回 None（反代默认 443 场景）。"""
        try:
            port = getattr(self._hass.http, "server_port", None)
            if port:
                return int(port)
        except (AttributeError, TypeError, ValueError):
            pass
        return None

    async def stop(self) -> None:
        """关闭独立端口服务；embedded 视图随 HA 进程常驻，无需清理。"""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._port = None
        self.mode = None
        self.urls = []
