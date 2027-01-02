"""抽卡资源预测的顶栏星琼识别。"""
from __future__ import annotations

import pytest

from extensions.warp_forecast import _find_top_bar_jade


def _text(text: str, confidence: float = 0.99):
    box = [[10, 10], [80, 10], [80, 30], [10, 30]]
    return box, text, confidence


@pytest.mark.parametrize("results", [None, [], [_text("星琼")], [_text("123", 0.3)]])
def test_missing_jade_is_not_zero(results) -> None:
    assert _find_top_bar_jade(results) is None


@pytest.mark.parametrize("text, expected", [("0", 0), ("星琼 0", 0), ("1,234", 1234)])
def test_recognized_jade_balance(text: str, expected: int) -> None:
    assert _find_top_bar_jade([_text(text)]) == expected
