"""SRA 云直连操作器：把 IOperator 输入映射到当前 CloudGameService 云会话。"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from typing import Any

from loguru import logger
from PIL import Image

from SRACore.cloudgame.accounts import CloudAccountError
from SRACore.operators.ioperator import IOperator
from SRACore.operators.model import WindowContext
from SRACore.services.cloud_game_service import CloudGameService
from SRACore.util.errors import CloudGameFrameError, ThreadStoppedError
from SRACore.cloudgame.runtime import RECOVERY_TIMEOUT


# 官方 HSR 网页 SDK 在 WebPC/WebKeyboard 下会把修饰键拆成
# “通用键 + 左右专用键”两次上报，例如左 Ctrl -> [17, 162]。
# 直连沿用同样的键码集合，避免 PC 游戏端只收到通用或只收到专用键。
_MODIFIER_CODES: dict[str, tuple[int, ...]] = {
    "ctrl": (17, 162),
    "control": (17, 162),
    "ctrlleft": (17, 162),
    "controlleft": (17, 162),
    "ctrlright": (17, 163),
    "controlright": (17, 163),
    "shift": (16, 160),
    "shiftleft": (16, 160),
    "lshift": (16, 160),
    "shiftright": (16, 161),
    "rshift": (16, 161),
    "alt": (18, 164),
    "altleft": (18, 164),
    "lalt": (18, 164),
    "option": (18, 164),
    "optionleft": (18, 164),
    "altright": (18, 165),
    "optionright": (18, 165),
    "win": (91,),
    "winleft": (91,),
    "cmd": (91,),
    "command": (91,),
    "winright": (92,),
    "cmdright": (92,),
    "commandright": (92,),
}

_KEY_CODES: dict[str, tuple[int, ...]] = {
    # 控制键
    "backspace": (8,),
    "tab": (9,),
    "enter": (13,),
    "return": (13,),
    "shift": _MODIFIER_CODES["shift"],
    "ctrl": _MODIFIER_CODES["ctrl"],
    "control": _MODIFIER_CODES["control"],
    "alt": _MODIFIER_CODES["alt"],
    "option": _MODIFIER_CODES["option"],
    "pause": (19,),
    "capslock": (20,),
    "esc": (27,),
    "escape": (27,),
    "space": (32,),
    "pageup": (33,),
    "page_up": (33,),
    "pgup": (33,),
    "pagedown": (34,),
    "page_down": (34,),
    "pgdn": (34,),
    "end": (35,),
    "home": (36,),
    "left": (37,),
    "arrowleft": (37,),
    "leftarrow": (37,),
    "up": (38,),
    "arrowup": (38,),
    "uparrow": (38,),
    "right": (39,),
    "arrowright": (39,),
    "rightarrow": (39,),
    "down": (40,),
    "arrowdown": (40,),
    "downarrow": (40,),
    "printscreen": (44,),
    "prtsc": (44,),
    "insert": (45,),
    "ins": (45,),
    "delete": (46,),
    "del": (46,),
    "numlock": (144,),
    "scrolllock": (145,),
    # 标点 / OEM 键
    ";": (186,),
    ":": (186,),
    "=": (187,),
    "equals": (187,),
    "plus": (187,),
    ",": (188,),
    "comma": (188,),
    "-": (189,),
    "minus": (189,),
    "_": (189,),
    ".": (190,),
    "period": (190,),
    "/": (191,),
    "slash": (191,),
    "`": (192,),
    "grave": (192,),
    "[": (219,),
    "leftbracket": (219,),
    "\\": (220,),
    "backslash": (220,),
    "]": (221,),
    "rightbracket": (221,),
    "'": (222,),
    "quote": (222,),
    "divide": (111,),
    "multiply": (106,),
    "subtract": (109,),
    "decimal": (110,),
}

# 修饰键别名指向同一组键码；其余左右专用修饰名由字典直接覆盖。
for _alias, _codes in _MODIFIER_CODES.items():
    _KEY_CODES.setdefault(_alias, _codes)

for _index in range(1, 25):
    _KEY_CODES[f"f{_index}"] = (111 + _index,)

for _index in range(10):
    _KEY_CODES[f"numpad{_index}"] = (96 + _index,)

for _index in range(10):
    _KEY_CODES[str(_index)] = (48 + _index,)

for _index in range(26):
    _letter = chr(ord("a") + _index)
    _KEY_CODES[_letter] = (65 + _index,)


def key_codes(key: str) -> tuple[int, ...]:
    """把 SRA 键名转换为一个或多个 Windows 虚拟键码。"""

    if not isinstance(key, str) or not key.strip():
        raise ValueError(f"invalid key: {key!r}")
    normalized = key.strip().lower()
    codes = _KEY_CODES.get(normalized)
    if codes is not None:
        return codes
    if len(normalized) == 1:
        if normalized.isalpha():
            return (ord(normalized.upper()),)
        if normalized.isdigit():
            return (ord(normalized),)
    raise ValueError(f"unsupported key: {key!r}")


def _split_combo(key: str) -> list[str]:
    if not isinstance(key, str):
        raise ValueError(f"invalid key combination: {key!r}")
    parts = [part.strip() for part in key.split("+") if part.strip()]
    if not parts:
        raise ValueError(f"invalid key combination: {key!r}")
    return parts


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


class CloudDirectOperator(IOperator):
    """把 SRA IOperator 输入映射到当前 CloudGameService 会话。"""

    type = "CloudDirect"

    def __init__(
        self,
        ocr_engine: Any,
        settings: Any,
        service: CloudGameService,
        *,
        stop_event: threading.Event | None = None,
        window_context: WindowContext | None = None,
    ) -> None:
        super().__init__(ocr_engine, settings, stop_event, window_context)
        self.service = service
        self.runtime = service.input_runtime
        self._cursor = service.input_cursor
        self.wheel_scale = 1.0
        self.press_delay = 0.03
        self.move_delay = 0.1
        self.click_delay = 0.05
        self.post_click_delay = 0.5
        self.clipboard = ""
        self.virtual_size: tuple[int, int] | None = (1920, 1080)
        self.type = "CloudDirect"

    # ------------------------------------------------------------------
    # 基础能力
    # ------------------------------------------------------------------
    def _check_stop(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            raise ThreadStoppedError("云直连操作中断", "线程已停止")

    def _send(self, action: dict[str, Any]) -> bool:
        deadline = time.monotonic() + RECOVERY_TIMEOUT
        while True:
            if (
                action.get("type") in ("key_up", "up")
                and self.stop_event is not None
                and self.stop_event.is_set()
            ):
                # 取消也应尽力松键；若正在恢复，runtime 会在新通道先补发松开。
                return bool(self.runtime.send_input(action))
            self._check_stop()
            if self.runtime.send_input(action):
                return True
            if not self.runtime.running or time.monotonic() >= deadline:
                return False
            self.sleep(0.05)

    def _size(self) -> tuple[float, float]:
        width = float(self.window_context.width)
        height = float(self.window_context.height)
        if width <= 0 or height <= 0:
            raise ValueError("window_context width/height must be positive")
        return width, height

    def set_frame_size(self, width: int, height: int) -> None:
        """同步云视频帧的虚拟像素尺寸，供后续坐标归一化使用。"""
        if int(width) <= 0 or int(height) <= 0:
            raise ValueError("frame size must be positive")
        self.window_context.width = int(width)
        self.window_context.height = int(height)

    def is_window_active(self) -> bool:
        return bool(self.runtime.ready)

    def launch(self, channel: int, path: str) -> bool:
        del channel, path
        # 云直连没有本地进程，等 login 收到目标账号后再连接，避免先启动面板账号。
        self._check_stop()
        return True

    def login(
        self, account: str, password: str, relogin: bool = False, account_tag: str = ""
    ) -> int:
        del account, password
        try:
            account_id = account_tag.strip() or None
            if account_id and self.service.store.selected_id() != account_id:
                # select 会校验账号，避免失效的指定账号被静默替换为面板账号。
                self.service.store.select(account_id)
            return (
                1
                if self.service.ensure_connected(
                    force_password=relogin, stop_event=self.stop_event,
                    account_id=account_id,
                )
                else -1
            )
        except CloudAccountError as error:
            logger.error("云直连登录失败：{}", error)
            return -1

    def qrcode_login(
        self, timeout: float = 180.0, relogin: bool = False, account_tag: str = ""
    ) -> int:
        del timeout
        return self.login("", "", relogin=relogin, account_tag=account_tag)

    def kill(self) -> None:
        self.service.disconnect()

    def dispose(self) -> None:
        # Operator 会随任务销毁，但实时预览继续共用当前云会话。
        return None

    # ------------------------------------------------------------------
    # 坐标归一化
    # ------------------------------------------------------------------
    def _offset_pixels(self, value: int | float, extent: int) -> float:
        # 与 SRA Operator 一致：偏移 float 表示比例，int 表示像素。
        if isinstance(value, float):
            return float(int(extent * value))
        return float(value)

    def _normalized_point(
        self,
        x: int | float,
        y: int | float,
        x_offset: int | float = 0,
        y_offset: int | float = 0,
        mode: str = "auto",
    ) -> tuple[float, float]:
        if mode not in ("auto", "abs", "rel"):
            raise ValueError(f"Invalid mode: {mode!r}, expected 'auto', 'abs' or 'rel'")
        if mode == "abs":
            x, y = int(x), int(y)
        elif mode == "rel":
            x, y = float(x), float(y)

        width, height = self._size()
        offset_x = self._offset_pixels(x_offset, self.window_context.width)
        offset_y = self._offset_pixels(y_offset, self.window_context.height)

        if isinstance(x, int) and isinstance(y, int):
            return (
                _clamp01((float(x) + offset_x) / width),
                _clamp01((float(y) + offset_y) / height),
            )
        if isinstance(x, float) and isinstance(y, float):
            return (
                _clamp01(float(x) + offset_x / width),
                _clamp01(float(y) + offset_y / height),
            )
        raise ValueError(
            f"Invalid arguments: expected 'int, int' or 'float, float', got "
            f"'{type(x).__name__}, {type(y).__name__}'"
        )

    @staticmethod
    def _button(button: str) -> str:
        if button not in ("left", "right", "middle"):
            raise ValueError(f"unsupported mouse button: {button!r}")
        return button

    def _move_to_normalized(self, x: float, y: float) -> bool:
        width, height = self._size()
        cursor_x, cursor_y = self._cursor.get()
        dx = (x - cursor_x) * width
        dy = (y - cursor_y) * height
        ok = self._send({"type": "move", "x": x, "y": y, "dx": dx, "dy": dy})
        if ok:
            self._cursor.set(x, y)
        return ok

    # ------------------------------------------------------------------
    # 鼠标
    # ------------------------------------------------------------------
    def move_to(
        self, x: int | float, y: int | float, duration: float = 0.0, trace: bool = True
    ) -> bool:
        del trace
        self._check_stop()
        nx, ny = self._normalized_point(x, y)
        return self._move_to_smooth(nx, ny, float(duration))

    def _move_to_smooth(self, x: float, y: float, duration: float) -> bool:
        if duration <= 0:
            return self._move_to_normalized(x, y)
        start_x, start_y = self._cursor.get()
        steps = max(1, min(60, int(duration / 0.02 + 0.5)))
        step_delay = duration / steps
        for index in range(1, steps + 1):
            self._check_stop()
            progress = index / steps
            if not self._move_to_normalized(
                start_x + (x - start_x) * progress,
                start_y + (y - start_y) * progress,
            ):
                return False
            self.sleep(step_delay)
        self._check_stop()
        return True

    def move_rel(self, x_offset: int, y_offset: int, trace: bool = True) -> bool:
        del trace
        self._check_stop()
        width, height = self._size()
        dx = float(x_offset)
        dy = float(y_offset)
        cursor_x, cursor_y = self._cursor.get()
        nx = _clamp01(cursor_x + dx / width)
        ny = _clamp01(cursor_y + dy / height)
        ok = self._send({"type": "move", "x": nx, "y": ny, "dx": dx, "dy": dy})
        if ok:
            self._cursor.set(nx, ny)
        return ok

    def mouse_down(
        self,
        x: int | float,
        y: int | float,
        trace: bool = True,
        button: str = "left",
    ) -> bool:
        del trace
        self._check_stop()
        nx, ny = self._normalized_point(x, y)
        ok = self._send(
            {"type": "down", "button": self._button(button), "x": nx, "y": ny}
        )
        if ok:
            self._cursor.set(nx, ny)
        return ok

    def _mouse_up_at(self, nx: float, ny: float, button: str) -> bool:
        ok = self._send(
            {"type": "up", "button": self._button(button), "x": nx, "y": ny}
        )
        if ok:
            self._cursor.set(nx, ny)
        return ok

    def mouse_up(
        self,
        x: int | float | None = None,
        y: int | float | None = None,
        trace: bool = True,
        button: str = "left",
    ) -> bool:
        del trace
        self._check_stop()
        if (x is None) != (y is None):
            raise ValueError("mouse_up requires both x and y or neither")
        if x is None or y is None:
            nx, ny = self._cursor.get()
        else:
            nx, ny = self._normalized_point(x, y)  # type: ignore[arg-type]
        return self._mouse_up_at(nx, ny, button)

    def click_point(
        self,
        x: int | float,
        y: int | float,
        x_offset: int | float = 0,
        y_offset: int | float = 0,
        after_sleep: float = 0,
        tag: str = "",
        trace: bool = True,
        mode: str = "auto",
    ) -> bool:
        del tag, trace
        self._check_stop()
        nx, ny = self._normalized_point(x, y, x_offset, y_offset, mode)
        if not self._move_to_normalized(nx, ny):
            return False
        if self.move_delay > 0:
            self.sleep(self.move_delay)
        if not self._send({"type": "down", "button": "left", "x": nx, "y": ny}):
            return False
        try:
            if self.click_delay > 0:
                self.sleep(self.click_delay)
        finally:
            ok = self._send({"type": "up", "button": "left", "x": nx, "y": ny})
        self.sleep(max(float(after_sleep), self.post_click_delay))
        return ok

    def drag_to(
        self,
        from_x: int | float,
        from_y: int | float,
        to_x: int | float,
        to_y: int | float,
        duration: float = 0.5,
        trace: bool = True,
    ) -> bool:
        self._check_stop()
        if not self.mouse_down(from_x, from_y, trace=trace):
            return False
        moved = False
        released = False
        try:
            if self.click_delay > 0:
                self.sleep(self.click_delay)
            moved = self.move_to(to_x, to_y, duration, trace=trace)
        finally:
            cursor_x, cursor_y = self._cursor.get()
            released = self._mouse_up_at(cursor_x, cursor_y, "left")
        return moved and released

    def scroll(
        self,
        clicks: int,
        x: int | float | None = None,
        y: int | float | None = None,
        trace: bool = True,
    ) -> bool:
        del trace
        self._check_stop()
        if (x is None) != (y is None):
            raise ValueError("scroll requires both x and y or neither")
        if x is not None and y is not None:
            if not self.move_to(x, y):
                return False
        if clicks == 0:
            return True
        return self._send({"type": "scroll", "delta": float(clicks) * self.wheel_scale})

    # ------------------------------------------------------------------
    # 键盘
    # ------------------------------------------------------------------
    def _codes_for_tokens(self, tokens: Iterable[str]) -> list[int]:
        codes: list[int] = []
        for token in tokens:
            codes.extend(key_codes(token))
        return codes

    def _send_keys_down(
        self, codes: Iterable[int], *, capslock: bool = False, numlock: bool = False
    ) -> bool:
        pressed: list[int] = []
        for code in codes:
            if not self._send(
                {
                    "type": "key_down",
                    "key_code": int(code),
                    "capslock": bool(capslock),
                    "numlock": bool(numlock),
                }
            ):
                # 保持按键状态一致，失败时释放已经按下的部分。
                for pressed_code in reversed(pressed):
                    self._send({"type": "key_up", "key_code": pressed_code})
                return False
            pressed.append(int(code))
        return True

    def _send_keys_up(
        self, codes: Iterable[int], *, capslock: bool = False, numlock: bool = False
    ) -> bool:
        ok = True
        for code in codes:
            if not self._send(
                {
                    "type": "key_up",
                    "key_code": int(code),
                    "capslock": bool(capslock),
                    "numlock": bool(numlock),
                }
            ):
                ok = False
        return ok

    def press_key(
        self,
        key: str,
        presses: int = 1,
        interval: float = 0,
        wait: float = 0,
        trace: bool = True,
    ) -> bool:
        del trace
        self._check_stop()
        if presses < 0:
            raise ValueError("presses must be non-negative")
        codes = self._codes_for_tokens(_split_combo(key))
        if wait > 0:
            self.sleep(wait)
        for index in range(presses):
            self._check_stop()
            if not self._send_keys_down(codes):
                return False
            try:
                if self.press_delay > 0:
                    self.sleep(self.press_delay)
            finally:
                released = self._send_keys_up(reversed(codes))
            if not released:
                return False
            if interval > 0 and index + 1 < presses:
                self.sleep(interval)
        return True

    def hold_key(self, key: str, duration: float = 0, trace: bool = True) -> bool:
        del trace
        self._check_stop()
        if duration < 0:
            raise ValueError("duration must be non-negative")
        codes = self._codes_for_tokens(_split_combo(key))
        if not self._send_keys_down(codes):
            return False
        try:
            self.sleep(duration)
            self._check_stop()
        finally:
            released = self._send_keys_up(reversed(codes))
        return released

    def key_down(self, key: str, trace: bool = True) -> bool:
        del trace
        self._check_stop()
        return self._send_keys_down(self._codes_for_tokens(_split_combo(key)))

    def key_up(self, key: str, trace: bool = True) -> bool:
        del trace
        self._check_stop()
        return self._send_keys_up(reversed(self._codes_for_tokens(_split_combo(key))))

    # ------------------------------------------------------------------
    # 文本与剪贴板
    # ------------------------------------------------------------------
    def copy(self, text: str) -> None:
        self.clipboard = str(text)

    def paste(self) -> None:
        self._check_stop()
        text = self.clipboard
        if text:
            self._send({"type": "clipboard", "text": text})

    def type_text(self, text: str) -> bool:
        """通过 SDK 的 IME 输入通道发送文本（SRA 可选扩展接口）。"""
        self._check_stop()
        if not text:
            return True
        return self._send({"type": "ime", "text": str(text)})

    # ------------------------------------------------------------------
    # 画面
    # ------------------------------------------------------------------
    def screenshot(
        self,
        *,
        from_x: float | None = None,
        from_y: float | None = None,
        to_x: float | None = None,
        to_y: float | None = None,
        background: bool = False,
        resize: tuple[int, int] | None = None,
        save_path: str | None = None,
        jpeg_quality: int | None = None,
    ) -> Image.Image:
        del background
        self._check_stop()
        frame = self.runtime.capture_frame(
            timeout=RECOVERY_TIMEOUT, stop_event=self.stop_event
        )
        self._check_stop()
        if frame is None:
            raise CloudGameFrameError("云直连视频帧不可用：连接已断开或等待新帧超时")
        if not isinstance(frame, Image.Image):
            raise TypeError(
                f"cloud runtime returned {type(frame).__name__}, expected PIL.Image.Image"
            )
        img = frame
        # SRA 的 OCR 模板及部分任务以 1920x1080 为硬编码基准；先把云视频帧
        # 统一到虚拟桌面尺寸，再让 window_context 与这个虚拟坐标空间一致。
        if self.virtual_size is not None and img.size != self.virtual_size:
            img = img.resize(self.virtual_size, Image.Resampling.LANCZOS)
        self.set_frame_size(*img.size)

        crop_values = (from_x, from_y, to_x, to_y)
        if any(value is not None for value in crop_values):
            if any(value is None for value in crop_values):
                raise ValueError("crop bounds must all be provided")
            assert (
                from_x is not None
                and from_y is not None
                and to_x is not None
                and to_y is not None
            )
            if not (0.0 <= from_x < to_x <= 1.0 and 0.0 <= from_y < to_y <= 1.0):
                raise ValueError("crop bounds must satisfy 0 <= from < to <= 1")
            width, height = img.size
            img = img.crop(
                (
                    from_x * width,
                    from_y * height,
                    to_x * width,
                    to_y * height,
                )
            )

        if resize is not None:
            if resize[0] <= 0 or resize[1] <= 0:
                raise ValueError("resize dimensions must be positive")
            img = img.resize((int(resize[0]), int(resize[1])), Image.Resampling.LANCZOS)

        if save_path:
            if jpeg_quality is not None:
                if not 0 <= jpeg_quality <= 100:
                    raise ValueError("jpeg_quality must be in 0..100")
                img.convert("RGB").save(save_path, format="JPEG", quality=jpeg_quality)
            else:
                img.save(save_path)
        return img
