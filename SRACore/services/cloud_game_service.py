from __future__ import annotations

import logging
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from PIL import Image

from SRACore.cloudgame.accounts import CloudAccountError, CloudAccountStore
from SRACore.cloudgame.cursor import CursorState
from SRACore.cloudgame.core.auth import (
    PasswordLoginError,
    RETCODE_TOKEN_INVALID,
    parse_cookie_header,
)
from SRACore.util.const import AppRootDir

# Loguru 接收数字时会显示匿名的 Level N，而不是标准级别名。
_CLOUD_LOG_LEVELS = {
    5: "TRACE",
    logging.DEBUG: "DEBUG",
    logging.INFO: "INFO",
    logging.WARNING: "WARNING",
    logging.ERROR: "ERROR",
    logging.CRITICAL: "CRITICAL",
}


@dataclass
class _LoginAttempt:
    id: str
    account_id: str
    force_password: bool = False
    state: str = "authenticating"
    message: str = "正在验证云账户"
    challenge: dict[str, Any] | None = None
    challenge_data: dict[str, Any] | None = None
    token: str | None = None
    response: str | None = None
    cancelled: bool = False
    resume: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class _RuntimeProxy:
    """稳定代理：账户切换后，已创建的 Operator 仍读取当前 runtime。"""

    def __init__(self, service: CloudGameService) -> None:
        self._service = service

    @property
    def ready(self) -> bool:
        runtime = self._service.runtime
        return bool(runtime and runtime.ready)

    @property
    def running(self) -> bool:
        runtime = self._service.runtime
        return bool(runtime and runtime.running)

    def send_input(self, action: dict[str, Any]) -> bool:
        runtime = self._service.runtime
        return bool(runtime and runtime.send_input(action))

    def capture_frame(
        self, timeout: float = 5.0, *, stop_event: Any = None
    ) -> Image.Image | None:
        runtime = self._service.runtime
        return (
            runtime.capture_frame(timeout, stop_event=stop_event) if runtime else None
        )


class CloudGameService:
    """SRA 唯一云会话的所有者；账户切换与重连都经此服务串行化。"""

    def __init__(self, store: CloudAccountStore | None = None) -> None:
        self.store = store or CloudAccountStore()
        self._lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._runtime: Any | None = None
        self._active_account_id: str | None = None
        self._attempt: _LoginAttempt | None = None
        self._input_cursor = CursorState()
        self.input_runtime = _RuntimeProxy(self)

    @property
    def input_cursor(self) -> CursorState:
        """跨 Operator 实例共享的鼠标位置，保证分次 HTTP 输入坐标一致。"""
        return self._input_cursor

    @property
    def runtime(self) -> Any | None:
        with self._lock:
            return self._runtime

    def wallet_info(self) -> dict[str, Any]:
        runtime = self.runtime
        if runtime is None or not runtime.ready:
            raise CloudAccountError("请先连接云游戏")
        return runtime.wallet_info()

    def begin_login(
        self,
        account_id: str | None = None,
        *,
        account: str | None = None,
        password: str | None = None,
        force_password: bool = False,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        account_id = account_id or self.store.selected_id()
        if account_id is None:
            raise CloudAccountError("请先创建或选择云账户")
        if type(replace_existing) is not bool:
            raise CloudAccountError("replace_existing 必须是布尔值")
        if account is not None or password is not None:
            if (
                not isinstance(account, str)
                or not account.strip()
                or not isinstance(password, str)
                or not password
            ):
                raise CloudAccountError("请输入完整的账号和密码")

        with self._lock:
            previous = self._attempt
            runtime = self._runtime
            attempt_active = previous is not None and not previous.done.is_set()
            runtime_active = runtime is not None and runtime.running
            if (attempt_active or runtime_active) and not replace_existing:
                return {"confirmation_required": True}
            if attempt_active:
                previous.cancelled = True
                previous.resume.set()
            attempt = _LoginAttempt(uuid.uuid4().hex, account_id, force_password)
            self._attempt = attempt

        try:
            self.store.select(account_id)
            if account is not None and password is not None:
                self.store.save_password(account_id, account, password)
        except Exception as exc:
            with self._lock:
                attempt.state = "failed"
                attempt.message = self._safe_error(exc)
                attempt.done.set()
            return self._attempt_view(attempt)

        threading.Thread(
            target=self._run_attempt,
            args=(attempt,),
            name="sra-cloud-login",
            daemon=True,
        ).start()
        return self._attempt_view(attempt)

    def ensure_connected(
        self, force_password: bool = False, stop_event: Any = None,
        account_id: str | None = None,
    ) -> bool:
        if account_id is None:
            account_id = self.store.selected_id()
        else:
            self.store.get(account_id)
        if account_id is None:
            raise CloudAccountError("请先在云游戏面板选择账户")
        with self._lock:
            runtime = self._runtime
            reuse = (
                not force_password
                and self._active_account_id == account_id
                and runtime is not None
                and runtime.running
            )
        if reuse:
            # 恢复中的现有实例仍归当前账户所有，不能另起登录/调度取代它。
            while runtime is self.runtime and runtime.running:
                if stop_event is not None and stop_event.is_set():
                    raise CloudAccountError("云登录已取消")
                if runtime.ready:
                    return True
                time.sleep(0.1)
            raise CloudAccountError("云游戏连接恢复失败；请检查网络与账户状态")
        with self._lock:
            attempt = self._attempt
            if attempt and not attempt.done.is_set():
                if attempt.account_id != account_id or force_password:
                    raise CloudAccountError("另一项云登录正在进行")
                run_here = False
            else:
                attempt = self._new_attempt(account_id, force_password)
                run_here = True
        if run_here:
            self._run_attempt(attempt, stop_event)
        else:
            while not attempt.done.wait(0.2):
                if stop_event is not None and stop_event.is_set():
                    raise CloudAccountError("云登录已取消")
        if attempt.state != "connected":
            raise CloudAccountError(attempt.message or "云直连未连接")
        return True

    def _new_attempt(self, account_id: str, force_password: bool) -> _LoginAttempt:
        with self._lock:
            if self._attempt and not self._attempt.done.is_set():
                raise CloudAccountError("云登录正在进行")
            attempt = _LoginAttempt(uuid.uuid4().hex, account_id, force_password)
            self._attempt = attempt
            return attempt

    def _run_attempt(self, attempt: _LoginAttempt, stop_event: Any = None) -> None:
        runtime = None
        try:
            with self._operation_lock:
                self._check_cancelled(attempt)
                self._close_runtime()
                data = self.store.get(attempt.account_id)
                game = self._make_game(data)
                self._ensure_login(game, data, attempt)
                self._check_cancelled(attempt)

                from SRACore.cloudgame.runtime import CloudGameRuntime

                runtime = CloudGameRuntime(
                    game, auto_claim=True, thread_name="sra-cloud-direct"
                )
                with self._lock:
                    self._runtime = runtime
                    self._active_account_id = attempt.account_id
                    attempt.state = "connecting"
                    attempt.message = "正在连接云游戏"
                runtime.start()
                while True:
                    if stop_event is not None and stop_event.is_set():
                        attempt.cancelled = True
                    self._check_cancelled(attempt)
                    if runtime.ready:
                        attempt.state = "connected"
                        attempt.message = "云游戏已连接"
                        return
                    if runtime.error is not None or not runtime.running:
                        raise CloudAccountError("云游戏连接失败；请检查网络与账户状态")
                    time.sleep(0.1)
        except Exception as exc:
            if runtime is not None:
                runtime.close()
            with self._lock:
                if self._runtime is runtime:
                    self._runtime = None
                    self._active_account_id = None
                if attempt.cancelled:
                    attempt.state = "cancelled"
                    attempt.message = "云登录已取消"
                else:
                    attempt.state = "failed"
                    attempt.message = self._safe_error(exc)
            if not isinstance(exc, CloudAccountError):
                logger.warning("云直连失败，错误类型：{}", type(exc).__name__)
        finally:
            with self._lock:
                attempt.challenge = None
                attempt.challenge_data = None
                attempt.token = None
                attempt.done.set()

    def _make_game(self, data: dict[str, Any]) -> Any:
        from SRACore.cloudgame.core.cloud_game import CloudGame, CloudGameCallbacks
        from SRACore.cloudgame.core.config import CoreConfig
        from SRACore.cloudgame.core.models import CloudGameConfig
        from SRACore.cloudgame.profile import desktop_profile

        def report(message: str, level: int) -> None:
            logger.log(_CLOUD_LOG_LEVELS.get(level, "INFO"), "云直连：{}", message)

        return CloudGame(
            CloudGameConfig(
                core_config=CoreConfig(desktop_profile(data["profile"])),
                root_dir=AppRootDir,
                ws_log_payload=False,
            ),
            cookie=data["cookie"],
            callbacks=CloudGameCallbacks(on_status=report, on_dispatch_log=report),
        )

    def _ensure_login(
        self, game: Any, data: dict[str, Any], attempt: _LoginAttempt
    ) -> None:
        cookie = data["cookie"]
        auth = game.authenticator
        if cookie and not attempt.force_password:
            try:
                valid, info = auth.check(cookie)
            except Exception:
                raise CloudAccountError("云登录状态检查失败；未尝试密码登录") from None
            if valid:
                game._apply_credentials(cookie)
                return
            if (
                not isinstance(info, dict)
                or info.get("retcode") != RETCODE_TOKEN_INVALID
            ):
                code = info.get("retcode") if isinstance(info, dict) else None
                raise CloudAccountError(self._check_error(code))

        credentials = data["password_login"]
        if not credentials["account"] or not credentials["password"]:
            raise CloudAccountError("登录状态已失效；请重新输入账号和密码")
        profile = data["profile"]
        device_id = profile.get("device_profile", {}).get("device_id")
        bootstrap = parse_cookie_header(cookie)
        if device_id:
            bootstrap.setdefault("_MHYUUID", device_id)
        try:
            new_cookie = auth.login_password(
                credentials["account"],
                credentials["password"],
                encrypted=True,
                existing_cookie="; ".join(
                    f"{key}={value}" for key, value in bootstrap.items()
                ),
                verify=False,
                on_status=lambda _message: None,
                on_aigis=lambda challenge: self._wait_for_captcha(attempt, challenge),
                on_sms_code=lambda challenge: self._wait_for_sms(attempt, challenge),
            )
        except PasswordLoginError as exc:
            if exc.aigis is not None:
                raise CloudAccountError("登录需要完成验证码") from None
            if exc.verify is not None:
                raise CloudAccountError(
                    "账号需要其他身份验证；请检查绑定方式"
                ) from None
            raise CloudAccountError(self._check_error(exc.retcode)) from None
        except Exception as exc:
            self._check_cancelled(attempt)
            if isinstance(exc, CloudAccountError):
                raise
            raise CloudAccountError("云密码登录失败；请检查账号、密码和网络") from None

        self._check_cancelled(attempt)
        try:
            valid, info = auth.check(new_cookie)
        except Exception:
            raise CloudAccountError("登录成功后检查云 Cookie 失败") from None
        if not valid:
            code = info.get("retcode") if isinstance(info, dict) else None
            raise CloudAccountError(self._check_error(code))
        self.store.save_cookie(attempt.account_id, new_cookie)
        game._apply_credentials(new_cookie)

    @staticmethod
    def _check_error(code: Any) -> str:
        if code == RETCODE_TOKEN_INVALID:
            return "云登录状态已失效"
        if type(code) is int:
            return f"云登录被拒绝（错误码 {code}）"
        return "云账户验证失败；请检查登录状态"

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        if isinstance(exc, CloudAccountError):
            return str(exc)
        if isinstance(exc, PasswordLoginError):
            return CloudGameService._check_error(exc.retcode)
        return "云直连失败；请检查网络、账户信息或服务状态"

    def _wait_for_captcha(
        self, attempt: _LoginAttempt, challenge: dict[str, Any]
    ) -> str:
        token = secrets.token_urlsafe(32)
        session_id = str(challenge.get("session_id") or "")
        if not session_id:
            raise CloudAccountError("验证码挑战缺少会话标识")
        with self._lock:
            attempt.state = "waiting_captcha"
            attempt.message = "请打开验证码页面并完成人工验证"
            attempt.challenge_data = dict(challenge)
            attempt.token = token
            attempt.challenge = {
                "type": "captcha",
                "url": f"/cloudgame/captcha/{token}",
            }
            attempt.response = None
            attempt.resume.clear()
        if not attempt.resume.wait(300) or attempt.cancelled:
            raise CloudAccountError("等待验证码超时或已取消")
        response = attempt.response or ""
        if not response.startswith(session_id + ";"):
            raise CloudAccountError("验证码结果与当前登录请求不匹配")
        with self._lock:
            attempt.state = "authenticating"
            attempt.message = "验证码已通过，正在继续登录"
            attempt.challenge = None
            attempt.challenge_data = None
            attempt.token = None
        return response

    def _wait_for_sms(self, attempt: _LoginAttempt, challenge: dict[str, Any]) -> str:
        mobile = str(challenge.get("mobile") or "")
        methods = challenge.get("methods") or []
        safe_methods = [int(value) for value in methods if type(value) is int]
        with self._lock:
            attempt.state = "waiting_sms"
            attempt.message = "验证码已发送，请输入短信验证码"
            attempt.challenge = {
                "type": "sms",
                "mobile": mobile,
                "methods": safe_methods,
            }
            attempt.response = None
            attempt.resume.clear()
        if not attempt.resume.wait(300) or attempt.cancelled:
            raise CloudAccountError("等待短信验证码超时或已取消")
        code = attempt.response or ""
        if not code.isdigit() or len(code) > 16:
            raise CloudAccountError("短信验证码格式无效")
        with self._lock:
            attempt.state = "authenticating"
            attempt.message = "短信验证码已提交，正在继续登录"
            attempt.challenge = None
        return code

    @staticmethod
    def _matches_captcha_token(expected: Any, received: Any) -> bool:
        if not isinstance(expected, str) or not isinstance(received, str):
            return False
        try:
            return secrets.compare_digest(
                expected.encode("utf-8"), received.encode("utf-8")
            )
        except UnicodeEncodeError:
            return False

    def captcha_page(self, token: str) -> str | None:
        with self._lock:
            attempt = self._attempt
            if (
                not attempt
                or not attempt.token
                or not self._matches_captcha_token(attempt.token, token)
            ):
                return None
            challenge = dict(attempt.challenge_data or {})
        from SRACore.cloudgame.core.aigis import render_solver_page

        return render_solver_page(
            challenge,
            post_path=f"/cloudgame/captcha/{token}/result",
        )

    def submit_captcha(self, token: str, header: str) -> bool:
        if not isinstance(header, str) or not header or len(header) > 16384:
            return False
        with self._lock:
            attempt = self._attempt
            if (
                not attempt
                or not attempt.token
                or not self._matches_captcha_token(attempt.token, token)
                or not attempt.challenge_data
                or not header.startswith(
                    str(attempt.challenge_data.get("session_id") or "") + ";"
                )
            ):
                return False
            attempt.response = header
            attempt.resume.set()
            return True

    def submit_sms(self, attempt_id: str, code: str) -> bool:
        if not isinstance(code, str) or not code.isdigit() or len(code) > 16:
            return False
        with self._lock:
            attempt = self._attempt
            if (
                not attempt
                or attempt.id != attempt_id
                or attempt.state != "waiting_sms"
            ):
                return False
            attempt.response = code
            attempt.resume.set()
            return True

    def status(self) -> dict[str, Any]:
        with self._lock:
            runtime = self._runtime
            attempt = self._attempt
            connected = bool(runtime and runtime.ready)
            # 已完成的登录跟随 runtime 的恢复与终止状态，不继续显示假连接。
            login = self._attempt_view(attempt) if attempt else None
            if login is not None and attempt.state == "connected" and not connected:
                if runtime is not None and runtime.running:
                    login.update(
                        state="connecting", message="云游戏连接中断，正在恢复原会话"
                    )
                elif runtime is not None and runtime.error is not None:
                    login.update(
                        state="failed",
                        message="云游戏连接已结束或自动恢复失败，请手动连接",
                    )
                else:
                    login = None
            return {
                "account_id": self._active_account_id,
                "connected": connected,
                "running": bool(runtime and runtime.running),
                "login": login,
            }

    @staticmethod
    def _attempt_view(attempt: _LoginAttempt) -> dict[str, Any]:
        return {
            "id": attempt.id,
            "account_id": attempt.account_id,
            "state": attempt.state,
            "message": attempt.message,
            "challenge": dict(attempt.challenge) if attempt.challenge else None,
        }

    def disconnect(self) -> None:
        with self._lock:
            attempt = self._attempt
            if attempt and not attempt.done.is_set():
                attempt.cancelled = True
                attempt.resume.set()
        with self._operation_lock:
            self._close_runtime()

    def _close_runtime(self) -> None:
        with self._lock:
            runtime = self._runtime
            self._runtime = None
            self._active_account_id = None
        self._input_cursor.reset()
        if runtime is not None:
            runtime.close()
            if runtime.close_error is not None:
                logger.warning(
                    "云会话关闭未完全确认：{}", type(runtime.close_error).__name__
                )

    @staticmethod
    def _check_cancelled(attempt: _LoginAttempt) -> None:
        if attempt.cancelled:
            raise CloudAccountError("云登录已取消")


def get_cloud_game_service() -> CloudGameService:
    global _service
    with _service_lock:
        if _service is None:
            _service = CloudGameService()
        return _service


def shutdown_cloud_game_service() -> None:
    global _service
    with _service_lock:
        service = _service
    if service is not None:
        service.disconnect()


_service: CloudGameService | None = None
_service_lock = threading.Lock()
