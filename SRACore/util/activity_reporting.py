"""用户活跃事件上报：由后端进程上报 start/heartbeat/logout。

前端只在退出时上报 logout，直接启动后端或 Docker 部署时不会产生任何事件，
因此把活跃事件下沉到后端：启动即上报一次，运行期间定时心跳，正常退出时补报使用时长。
事件写入 YumeMiZuki v1 ``/v1/ingest/events``，与前端使用同一设备标识（``profile.txt``）。
"""
from __future__ import annotations

import atexit
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid

from loguru import logger

from SRACore.util.const import VERSION
from SRACore.util.error_reporting import REPORT_API_KEY, REPORT_API_URL, get_device_id

_REPORT_URL = f"{REPORT_API_URL}/v1/ingest/events"
_SESSION_ID = str(uuid.uuid4())
_HEARTBEAT_INTERVAL = 30 * 60  # 30 分钟，保证长时间运行的 Docker 容器每天都有活跃记录
_REPORT_TIMEOUT = 5

_started = False
_stop_reported = False
_state_lock = threading.RLock()
_last_report_time = 0.0


def report_activity(event_type: str, session_duration: int = 0) -> None:
    """上报一条活跃事件；失败只写 debug 日志，不影响业务。"""
    try:
        payload = {
            "deviceId": get_device_id(),
            "sessionId": _SESSION_ID,
            "appVersion": VERSION,
            "eventType": event_type,
            "eventData": "",
            "timestamp": int(time.time()),
            "sessionDuration": max(session_duration, 0),
        }
        _post_json(_REPORT_URL, payload)
    except Exception as report_error:  # pragma: no cover - 防御性路径
        logger.debug(f"Activity report failed: {report_error}")


def install_activity_reporting() -> None:
    """启动活跃上报：立即上报 start，后台定时心跳，退出时上报 logout（重复调用无副作用）。"""
    global _started, _last_report_time
    if _started:
        return
    # 测试进程不上报，避免污染线上统计（子进程会继承该环境变量）
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    _started = True
    _last_report_time = time.time()
    atexit.register(_report_logout)
    threading.Thread(target=_heartbeat_loop, name="activity-report", daemon=True).start()


def _heartbeat_loop() -> None:
    report_activity("start", 0)
    while True:
        time.sleep(_HEARTBEAT_INTERVAL)
        report_activity("heartbeat", _elapsed_since_last_report())


def _report_logout() -> None:
    global _stop_reported
    with _state_lock:
        if _stop_reported:
            return
        _stop_reported = True
    report_activity("logout", _elapsed_since_last_report())


def _elapsed_since_last_report() -> int:
    """返回距上次上报的秒数（增量），避免累计时长被重复计算。"""
    global _last_report_time
    with _state_lock:
        now = time.time()
        duration = int(now - _last_report_time)
        _last_report_time = now
    return max(duration, 0)


def _post_json(url: str, payload: dict) -> tuple[int, str]:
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


__all__ = ["install_activity_reporting", "report_activity"]
