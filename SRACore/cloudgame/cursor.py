"""云直连输入共享游标状态。"""

from __future__ import annotations

import threading


class CursorState:
    """线程安全的归一化鼠标坐标，可在多个操作器实例间共享。"""

    def __init__(self, x: float = 0.5, y: float = 0.5) -> None:
        self._lock = threading.Lock()
        self._x = float(x)
        self._y = float(y)

    def get(self) -> tuple[float, float]:
        with self._lock:
            return self._x, self._y

    def set(self, x: float, y: float) -> None:
        with self._lock:
            self._x = float(x)
            self._y = float(y)

    def reset(self) -> None:
        self.set(0.5, 0.5)
