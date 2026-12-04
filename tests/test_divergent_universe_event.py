# -*- coding: utf-8 -*-
"""差分宇宙事件站点：多模态定位画框 → 回落 OCR 读事件名 → 对齐 → 前进交互。

离线测试：假 Operator 顶替真实键鼠、截图与多模态调用，不启动游戏、不读用户配置。
"""
from __future__ import annotations

import pytest
from PIL import Image

from SRACore.models.app_settings import AppSettings
from SRACore.operators.ioperator import IOperator
from SRACore.operators.model import Box, WindowContext
from tasks.divergent_universe.DivergentUniverse import DivergentUniverse
from tasks.img import DUIMG


class _FakeLLMVision:
    """只暴露 ``enabled``，其余交给假 Operator 的 ``llm_locate``。"""

    def __init__(self, enabled: bool):
        self.enabled = enabled


class _FakeOperator(IOperator):
    """记录输入、按需返回预设结果的假 Operator。

    ``ocr_script`` 非空时按调用次序逐次返回，用尽后返回空列表，
    便于构造「前几帧看不到、后来看到」的扫描场景。
    """

    def __init__(self, ocr_results: list[Box] | None = None, width: int = 1920, height: int = 1080,
                 ocr_script: list[list[Box]] | None = None,
                 llm_enabled: bool = False, llm_results: list[Box | None] | None = None):
        super().__init__(ocr_engine=None, settings=AppSettings.from_dict({}),  # type: ignore[arg-type]
                         window_context=WindowContext(width=width, height=height))
        self.ocr_results = ocr_results or []
        self.ocr_script = ocr_script
        self.moves: list[int] = []
        self.presses: list[str] = []
        self.holds: list[str] = []
        self.clicked: list[Box] = []
        self.ocr_calls = 0
        self._fake_llm = _FakeLLMVision(llm_enabled)
        self.llm_results = llm_results or []
        self.llm_calls: list[str] = []

    @property
    def llm_vision(self):  # 覆盖真实实现，避免读 settings 构造客户端
        return self._fake_llm

    def llm_locate(self, template, **kwargs):
        self.llm_calls.append(template)
        return self.llm_results.pop(0) if self.llm_results else None

    def is_window_active(self) -> bool:
        return True

    def screenshot(self, **kwargs):
        return Image.new("RGB", (self.window_context.width, self.window_context.height))

    def ocr_boxes(self, *args, **kwargs):
        index = self.ocr_calls
        self.ocr_calls += 1
        if self.ocr_script is not None:
            return list(self.ocr_script[index]) if index < len(self.ocr_script) else []
        return list(self.ocr_results)

    def click_point(self, *args, **kwargs):
        return True

    def click_box(self, box, *args, **kwargs):
        self.clicked.append(box)
        return True

    def click_img(self, template, *args, **kwargs):
        return True

    def press_key(self, key, *args, **kwargs):
        self.presses.append(key)
        return True

    def hold_key(self, *args, **kwargs):
        self.holds.append(args[0] if args else kwargs.get("key"))
        return True

    def key_down(self, *args, **kwargs):
        return True

    def key_up(self, *args, **kwargs):
        return True

    def copy(self, text):
        return None

    def paste(self):
        return None

    def move_rel(self, x_offset, y_offset=0, *args, **kwargs):
        self.moves.append(x_offset)
        return True

    def move_to(self, *args, **kwargs):
        return True

    def mouse_down(self, *args, **kwargs):
        return True

    def mouse_up(self, *args, **kwargs):
        return True

    def scroll(self, *args, **kwargs):
        return True


def _task(ocr_results: list[Box] | None = None,
          ocr_script: list[list[Box]] | None = None,
          llm_results: list[Box | None] | None = None) -> tuple[DivergentUniverse, _FakeOperator]:
    operator = _FakeOperator(ocr_results, ocr_script=ocr_script,
                             llm_enabled=bool(llm_results), llm_results=llm_results)
    return DivergentUniverse(operator, 1), operator


def _box(left: int, top: int, width: int, height: int, source: str = "") -> Box:
    return Box(left, top, width, height, source=source)


def _frame(left: int, top: int, width: int, height: int) -> Box:
    """多模态定位结果：source 是模板图路径。"""
    return _box(left, top, width, height, DUIMG.EVENT_FRAME)


# ── 多模态定位画框 ──


def test_llm_scan_rotates_but_never_forwards():
    """多模态也要转一圈（画框可能在身后），但绝不前进重扫。"""
    task, operator = _task(llm_results=[None] * DivergentUniverse.SCAN_STEPS)
    assert task._scan_for_event() is None
    assert operator.llm_calls and all(call == DUIMG.EVENT_FRAME for call in operator.llm_calls)
    assert operator.ocr_calls == 0
    assert len(operator.moves) == DivergentUniverse.SCAN_STEPS   # 转满一圈
    assert operator.holds == []                                  # 一次都没有前进
    assert operator.presses == ["capslock"]                      # 只重置一次视角


def test_llm_scan_returns_frame_without_forwarding():
    """转到一半看到画框就返回，剩下的角度不再转，也不前进。"""
    task, operator = _task(llm_results=[None, _frame(800, 200, 180, 240)])
    found = task._scan_for_event()
    assert found is not None and found.source == DUIMG.EVENT_FRAME
    assert len(operator.moves) == 1
    assert operator.holds == []


def test_llm_scan_stops_after_one_turn_unlike_ocr():
    """同样找不到时，多模态只转一圈就收工，OCR 要转满 MAX_SCAN_ROUNDS 轮。"""
    task, operator = _task(llm_results=[None] * 999)
    task._scan_for_event()
    assert len(operator.moves) == DivergentUniverse.SCAN_STEPS

    ocr_task, ocr_operator = _task([])
    ocr_operator._fake_llm = _FakeLLMVision(False)
    ocr_task._scan_for_event()
    assert len(ocr_operator.moves) == DivergentUniverse.SCAN_STEPS * DivergentUniverse.MAX_SCAN_ROUNDS


def test_llm_miss_does_not_fall_back_to_ocr():
    """多模态已启用并转完一圈仍未找到，就是没事件，不能再去读事件名。"""
    task, operator = _task([_box(800, 200, 200, 40, "一场雨的诞生")], llm_results=[None] * 999)
    assert task._scan_for_event() is None
    assert operator.ocr_calls == 0


def test_llm_disabled_uses_ocr_scan():
    """未启用多模态时完全不发请求，直接走 OCR 扫描。"""
    task, operator = _task([_box(800, 200, 200, 40, "一场雨的诞生")], llm_results=[_frame(1, 2, 3, 4)])
    operator._fake_llm = _FakeLLMVision(False)
    found = task._scan_for_event()
    assert found is not None and found.source == "一场雨的诞生"
    assert operator.llm_calls == []
    assert task._locate_event_frame() is None


def test_llm_frame_wins_over_ascii_event_name():
    """多模态不受事件名过滤规则影响：事件名是 ??? 或纯 ASCII 也照样定位。"""
    task, operator = _task([_box(800, 200, 40, 20, "???")], llm_results=[_frame(700, 150, 200, 260)])
    found = task._scan_for_event()
    assert found is not None and found.source == DUIMG.EVENT_FRAME
    assert operator.ocr_calls == 0


# ── 事件名称识别（OCR 回落路径） ──


def test_event_name_is_accepted():
    task, _ = _task([_box(800, 200, 200, 40, "「模拟宇宙」的邀请")])
    found = task._detect_event_by_name()
    assert found is not None and found.source == "「模拟宇宙」的邀请"


def test_ascii_and_short_and_debug_platform_are_skipped():
    """纯 ASCII、单字符、造物调试台都不是事件名。"""
    task, _ = _task([
        _box(1, 1, 10, 10, "F"),
        _box(2, 2, 10, 10, "Ver 2.0"),
        _box(3, 3, 10, 10, "造物调试台"),
        _box(4, 4, 10, 10, "一场雨的诞生"),
    ])
    found = task._detect_event_by_name()
    assert found is not None and found.source == "一场雨的诞生"


def test_no_event_name_returns_none():
    task, _ = _task([])
    assert task._scan_for_event() is None


# ── 扫描（OCR 路径） ──


def test_scan_finds_event_on_first_frame_without_forwarding():
    task, operator = _task([_box(800, 200, 200, 40, "一场雨的诞生")])
    found = task._scan_for_event_by_name()
    assert found is not None and found.source == "一场雨的诞生"
    assert len(operator.moves) == 1      # 转一步就看到了
    assert "w" not in operator.holds


def test_scan_advances_after_each_unfruitful_round():
    """一圈扫不到就前进一段再扫，这是 OCR 方案的必要步骤（事件名要走近才显示）。"""
    script: list[list[Box]] = [[] for _ in range(DivergentUniverse.SCAN_STEPS)] + [
        [_box(820, 210, 200, 40, "一场雨的诞生")]
    ]
    task, operator = _task(ocr_script=script)
    found = task._scan_for_event_by_name()
    assert found is not None
    assert len(operator.moves) == DivergentUniverse.SCAN_STEPS
    assert operator.holds.count("w") == 1


def test_scan_gives_up_after_max_rounds():
    task, operator = _task([])
    assert task._scan_for_event_by_name() is None
    rounds = DivergentUniverse.MAX_SCAN_ROUNDS
    assert len(operator.moves) == DivergentUniverse.SCAN_STEPS * rounds
    assert operator.holds.count("w") == rounds
    assert operator.presses.count("capslock") == rounds


# ── 对齐 ──


def test_align_rotates_toward_target():
    task, operator = _task()
    target = _box(1000, 200, 200, 40, "一场雨的诞生")  # 中心 1100，屏幕中心 960
    task._align_horizontal(target, lambda: _box(860, 200, 200, 40, "一场雨的诞生"))
    assert operator.moves and operator.moves[0] == 140


def test_align_stops_when_already_centred():
    task, operator = _task()
    centred = _box(860, 200, 200, 40, "一场雨的诞生")  # 中心 960
    task._align_horizontal(centred, lambda: _box(860, 200, 200, 40, "一场雨的诞生"))
    assert operator.moves == []


def test_align_stops_when_target_is_lost():
    task, operator = _task()
    task._align_horizontal(_box(1100, 200, 200, 40, "一场雨的诞生"), lambda: None)
    assert len(operator.moves) == 1


def test_align_refinds_same_event_by_name():
    """对齐时用事件名重新匹配，不会跳到另一个事件上。

    视野里另有一个事件（中心 290）在，但重新匹配必须命中同名那个（中心 960），
    所以转一次 330px 就居中结束；若错配到另一个事件，会反复震荡。
    """
    task, operator = _task([_box(200, 300, 180, 40, "别的事件"),
                            _box(870, 200, 180, 40, "一场雨的诞生")])
    start = _box(1200, 200, 180, 40, "一场雨的诞生")
    task._align_horizontal(start,
                           lambda: operator.ocr_match(text=start.source, from_x=0.24,
                                                      from_y=0.0, to_x=0.77, to_y=0.5))
    assert operator.moves == [330]


def test_detect_target_accepts_box_list_and_none():
    box = _box(10, 20, 30, 40)
    assert DivergentUniverse._detect_target(lambda: box) is box
    assert DivergentUniverse._detect_target(lambda: [box]) is box
    assert DivergentUniverse._detect_target(lambda: []) is None
    assert DivergentUniverse._detect_target(lambda: None) is None


def test_redetector_redetects_whole_frame_for_llm():
    """多模态结果没有文本可比，对齐时只能重跑一次定位。"""
    task, operator = _task(llm_results=[_frame(700, 150, 200, 260), _frame(860, 150, 200, 260)])
    start = _frame(1200, 150, 200, 260)   # 中心 1300，屏幕中心 960
    operator._fake_llm = _FakeLLMVision(True)
    task._align_horizontal(start, task._event_redetector(start))
    assert operator.ocr_calls == 0
    assert len(operator.llm_calls) == 2          # 每次旋转后都重新跑一遍定位
    assert operator.moves[0] == 340
    assert operator.moves[-1] == -160            # 第二次回到中心，第三次判定已居中


def test_redetector_uses_name_for_ocr():
    """OCR 结果按事件名重匹配，避免旋转后跳到另一个事件上。"""
    task, operator = _task([_box(870, 200, 180, 40, "一场雨的诞生")])
    start = _box(1200, 200, 180, 40, "一场雨的诞生")
    operator._fake_llm = _FakeLLMVision(False)
    task._align_horizontal(start, task._event_redetector(start))
    assert operator.ocr_calls == 1 and operator.moves == [330]


# ── 站点选择 ──

# 复现实机日志：三张站点卡之外还混入步数「1」和装饰贴图的误识别「ww」
_STATION_OCR = [
    _box(1579, 729, 125, 66, "1"),
    _box(720, 735, 68, 42, "财富"),
    _box(1292, 736, 66, 40, "空白"),
    _box(1013, 754, 82, 49, "奖励"),
    _box(1291, 771, 67, 30, "ww"),
]


def test_station_options_drop_ui_noise():
    task = DivergentUniverse(_FakeOperator(ocr_results=list(_STATION_OCR)), 1)
    assert [name for name, _ in task._station_options()] == ["财富", "奖励"]


def test_next_station_falls_back_to_leftmost_station_instead_of_noise():
    """没有优先站点时选最左边的站点卡，不能把「1」这类噪声当成站点。"""
    operator = _FakeOperator(ocr_results=list(_STATION_OCR))
    task = DivergentUniverse(operator, 1)
    assert task.handle_next_station_select() is True
    assert task.current_station == "财富"
    assert [box.source for box in operator.clicked] == ["财富"]


def test_next_station_prefers_priority_station():
    operator = _FakeOperator(ocr_results=[_box(720, 735, 68, 42, "财富"),
                                          _box(1013, 754, 82, 49, "商店")])
    task = DivergentUniverse(operator, 1)
    task.handle_next_station_select()
    assert task.current_station == "商店"
    assert operator.clicked[0].source == "商店"


# ── 左上角 HUD 兜底识别站点 ──


def test_hud_station_name_is_normalised():
    """左上角 HUD 文本带位面前缀，要归一成站点名。"""
    task = DivergentUniverse(_FakeOperator(ocr_results=[_box(34, 11, 245, 26, "(16/20) 第三位面-奖励")]), 1)
    assert task._detect_station_name() == "奖励"


def test_hud_station_name_split_by_ocr():
    task = DivergentUniverse(_FakeOperator(ocr_results=[_box(34, 11, 180, 26, "第三位面-"),
                                                        _box(220, 11, 60, 26, "精英")]), 1)
    assert task._detect_station_name() == "精英"


def test_unknown_station_raises_when_hud_unreadable():
    task = DivergentUniverse(_FakeOperator(ocr_results=[_box(34, 11, 80, 26, "16/20")]), 1)
    assert task.current_station == DivergentUniverse.UNKNOWN_STATION
    with pytest.raises(RuntimeError):
        task.station()


def test_known_station_skips_hud_ocr():
    operator = _FakeOperator(ocr_results=[_box(34, 11, 245, 26, "第三位面-奖励")])
    task = DivergentUniverse(operator, 1)
    task.current_station = "商店"
    assert task.station() is True
    assert operator.ocr_calls == 0


def test_success_ends_run_instead_of_navigating():
    """探索成功已返回主界面，必须结束本次对局，不能再去找随意门。"""
    operator = _FakeOperator(ocr_results=[_box(699, 950, 127, 32, "返回主界面")])
    task = DivergentUniverse(operator, 1)
    task.is_running = True
    task.handle_success()
    assert task.is_running is False
    assert [box.source for box in operator.clicked] == ["返回主界面"]
