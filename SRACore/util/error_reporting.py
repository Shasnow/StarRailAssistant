"""后端错误上报：把未处理异常发送到 YumeMiZuki v1 上报接口。

与前端 ``ReportService.ReportError`` 使用同一套 v1 契约：
- ``/s/api/v1/ingest/errors`` 使用 ``X-Api-Key`` 识别应用，服务端计算指纹并短时去重；
- 上报失败只写 debug 日志，绝不影响主流程；
- 设备标识复用 ``%APPDATA%/SRA/profile.txt``，与前端上报保持同一设备。
"""
from __future__ import annotations

import json
import platform
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from loguru import logger

from SRACore.util.const import AppDataDir, LogsDir, VERSION

REPORT_API_URL = "https://shasnow.top/s/api"
REPORT_API_KEY = "ymz_app_wj2bqOUVK6RZ62cItQBV9xvdeqnAv9suyCzcGkK-5OU"
_REPORT_URL = f"{REPORT_API_URL}/v1/ingest/errors"
_MAX_ERROR_TYPE = 128
_MAX_MESSAGE = 512
_MAX_STACK_TRACE = 8000
_MAX_SOURCE = 32
_MAX_OS_VERSION = 128
_MAX_RECENT_LOGS = 16000
_RECENT_LOG_LINES = 100
_REPORT_TIMEOUT = 3

_installed = False
_device_id: str | None = None
_device_lock = threading.Lock()


def get_device_id() -> str:
    """读取（必要时创建）与前端共用的设备标识。"""
    global _device_id
    with _device_lock:
        if _device_id:
            return _device_id

        profile_path: Path = AppDataDir / "profile.txt"
        try:
            if profile_path.exists():
                value = profile_path.read_text(encoding="utf-8").strip()
                if value:
                    _device_id = value
                    return value
        except OSError:
            pass

        value = str(uuid.uuid4())
        try:
            profile_path.parent.mkdir(parents=True, exist_ok=True)
            profile_path.write_text(value, encoding="utf-8")
        except OSError:
            pass
        _device_id = value
        return value


def report_exception(exception: BaseException, source: str = "unhandled") -> None:
    """上报一个异常；任何失败都静默处理，避免上报本身引发二次崩溃。"""
    try:
        payload = {
            "deviceId": get_device_id(),
            "appVersion": VERSION,
            "errorType": _truncate(
                f"{type(exception).__module__}.{type(exception).__qualname__}", _MAX_ERROR_TYPE
            ),
            "message": _truncate(str(exception), _MAX_MESSAGE),
            "stackTrace": _truncate(_format_stack(exception), _MAX_STACK_TRACE),
            "source": _truncate(source, _MAX_SOURCE),
            "osVersion": _truncate(platform.platform(), _MAX_OS_VERSION),
            "recentLogs": _read_recent_logs(),
            "timestamp": int(time.time()),
        }
        response_status, response_body = _post_json(_REPORT_URL, payload)
        if not 200 <= response_status < 300:
            logger.debug(f"Error report rejected: {response_status} {response_body}")
    except Exception as report_error:  # pragma: no cover - 防御性路径
        logger.debug(f"Error report failed: {report_error}")


def install_error_reporting() -> None:
    """安装主线程与子线程的未处理异常钩子（重复调用无副作用）。"""
    global _installed
    if _installed:
        return
    _installed = True

    previous_sys_hook = sys.excepthook
    previous_thread_hook = threading.excepthook

    def _sys_excepthook(exc_type, exc_value, exc_tb):
        # 用户主动中断与正常退出不算错误
        if exc_value is not None and not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            report_exception(exc_value, "unhandled")
        previous_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_excepthook(args: threading.ExceptHookArgs):
        try:
            if args.exc_value is not None and not issubclass(args.exc_type, SystemExit):
                report_exception(args.exc_value, "thread")
        finally:
            # 保留默认的 stderr 堆栈输出，便于本地排查
            previous_thread_hook(args)

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook


def _read_recent_logs() -> str:
    """读取当前日志文件末尾的最近 100 行；读取失败时返回空字符串。"""
    try:
        candidates = [path for path in LogsDir.glob("SRA*.log") if path.is_file()]
        if not candidates:
            return ""
        log_path = max(candidates, key=lambda path: path.stat().st_mtime)
        size = log_path.stat().st_size
        # 只读文件末尾，避免把整天的大日志全部载入内存
        read_size = min(size, 256 * 1024)
        with log_path.open("rb") as log_file:
            log_file.seek(size - read_size)
            text = log_file.read().decode("utf-8", errors="replace")
        lines = text.splitlines()[-_RECENT_LOG_LINES:]
        return _truncate("\n".join(lines), _MAX_RECENT_LOGS)
    except OSError:
        return ""


def _post_json(url: str, payload: dict) -> tuple[int, str]:
    """最小化 POST 实现：不依赖通知模块，避免异常处理器引入额外导入。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": f"StarRailAssistant/{VERSION}",
            "X-Api-Key": REPORT_API_KEY,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_REPORT_TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")


def _format_stack(exception: BaseException) -> str:
    try:
        return "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))
    except Exception:  # pragma: no cover - 防御性路径
        return str(exception)


def _truncate(value: str, limit: int) -> str:
    if not value:
        return ""
    return value if len(value) <= limit else value[:limit]


__all__ = ["REPORT_API_KEY", "REPORT_API_URL", "get_device_id", "report_exception", "install_error_reporting"]
