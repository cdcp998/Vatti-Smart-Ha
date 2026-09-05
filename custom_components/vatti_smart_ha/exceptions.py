"""华帝智慧家集成异常体系。

分层约定：
- VattiConnectionError: 网络层故障（超时/DNS/断连），协调器做指数退避重试
- VattiApiError: 服务端返回非成功业务码（携带 code）
- VattiAuthError: token 失效或被顶号，应触发重新认证流程
- VattiSmsError / VattiLoginError / VattiCaptchaError: 配置流程专用
"""


class VattiError(Exception):
    """集成基础异常。"""


class VattiConnectionError(VattiError):
    """网络层故障，例如超时、DNS 失败、连接被重置。"""


class VattiApiError(VattiError):
    """服务端返回非成功业务码。"""

    def __init__(self, message: str, code: object = None) -> None:
        """携带业务码，便于上层区分错误类型。"""
        super().__init__(message)
        self.code = code


class VattiAuthError(VattiApiError):
    """token 无效或已失效（含被其他客户端顶号）。"""


class VattiSmsError(VattiApiError):
    """短信验证码请求被拒绝，例如滑动验证未通过或触发频控。"""


class VattiLoginError(VattiApiError):
    """短信验证码登录失败。"""


class VattiDeviceOfflineError(VattiApiError):
    """设备离线，或 RRPC 指令未得到成功应答。"""


class VattiCaptchaError(VattiError):
    """滑块票据缺失、格式无法识别或字段不完整。"""
