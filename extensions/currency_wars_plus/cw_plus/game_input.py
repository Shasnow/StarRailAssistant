# Yukki/ssyb：保留宿主的停止信号和操作器，可能已触发的付费按键交由上层查验。
"""通过本地扫描码发送 F 和 D，沿用宿主操作器及其停止事件。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from loguru import logger
from SRACore.util.errors import ThreadStoppedError


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _KeyInput(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeyInput)]


class _Input(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wintypes.DWORD), ("data", _InputUnion)]


def _send_scan(scan: int, *, release: bool) -> bool:
    flags = 0x0008 | (0x0002 if release else 0)
    event = _Input(type=1, ki=_KeyInput(wVk=0, wScan=scan, dwFlags=flags))
    return ctypes.windll.user32.SendInput(1, (_Input * 1)(event), ctypes.sizeof(_Input)) == 1


def _release_scan(scan: int) -> bool:
    """松键结果不明确时只重试松键，避免重新发送可能扣费的按下事件。"""
    try:
        if _send_scan(scan, release=True):
            return True
    except Exception:
        pass
    try:
        _send_scan(scan, release=True)
    except Exception:
        pass
    # 即使重试松键被接受，也把原结果记为未知。调用方需先观察商店再发下一次付费操作。
    return False


class GameKeyOperator:
    def __init__(self, operator):
        self._operator = operator

    def __getattr__(self, name):
        return getattr(self._operator, name)

    def _check_stop(self):
        event = getattr(self._operator, "stop_event", None)
        if event is not None and event.is_set():
            raise ThreadStoppedError("按键中断", "线程已停止")

    def press_key(self, key, presses=1, interval=0, wait=0, trace=True):
        if key not in ("f", "d"):
            return self._operator.press_key(key, presses=presses, interval=interval, wait=wait, trace=trace)
        self._check_stop()
        if wait:
            self._operator.sleep(wait)
        scan = 0x21 if key == "f" else 0x20
        for _ in range(presses):
            self._check_stop()
            if not self._operator.is_window_active():
                logger.warning("[商店输入] 游戏窗口未激活，取消F/D，不抢占焦点")
                return False
            # 一旦尝试按键，无论 SendInput 抛错、收到停止信号还是按住阶段被中断，都要尝试松键。
            accepted = False
            try:
                accepted = _send_scan(scan, release=False)
                if accepted:
                    self._check_stop()
                    self._operator.sleep(0.05)
            finally:
                released = _release_scan(scan)
            self._check_stop()
            if not accepted or not released:
                logger.warning(f"[商店输入] {key.upper()}输入未确认，必须核实画面后再决策")
                return False
            if trace:
                logger.debug(f"[商店输入] 已发送物理{key.upper()}，仍须核实画面结果")
            if interval:
                self._operator.sleep(interval)
        self._check_stop()
        return True


def adapt_game_input(operator):
    if getattr(operator, "type", None) != "Local" or isinstance(operator, GameKeyOperator):
        return operator
    return GameKeyOperator(operator)
