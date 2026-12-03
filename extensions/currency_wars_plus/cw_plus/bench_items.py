"""在已校准的备战席识别非角色道具卡。完整的发光矩形边框、带颜色的卡面和无角色站位角标共同标识道具。
大多数消耗品可由边框识别，S2 指环还使用图标验证较暗的边缘。识别过程只读画面。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path

BENCH_ITEM_KIND = "framed_consumable"
BENCH_ITEM_EVIDENCE = "two_frame_bench_item"
BENCH_POSITIONS = tuple((x, .844) for x in (.229, .297, .358, .426, .488, .556, .618, .684, .749))


@dataclass(frozen=True)
class BenchItemCard:
    index: int
    kind: str
    box: tuple[int, int, int, int]
    score: float
    ring_position: tuple[int, int] | None = None
    requires_ring: bool = False


def _badge_present(rgb):
    # 黑底白字的站位角标足以确认角色身份，选中导致卡片变亮时仍然有效。
    badge = rgb[12:54, 90:116]
    dark = (badge.max(axis=2) < 80).mean()
    white = (badge.min(axis=2) > 180).mean()
    return dark >= .35 and white >= .035


@lru_cache(maxsize=1)
def _ring_template():
    import numpy as np
    from PIL import Image

    path = Path(__file__).parent / "resources/bench_item_ring.png"
    try:
        with Image.open(path) as image:
            return np.asarray(image.convert("RGB"))
    except OSError:
        return None


def _ring_position(rgb):
    import cv2

    template = _ring_template()
    if template is None:
        return None
    region = rgb[22:108, 21:113]
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    if not math.isfinite(score) or score < .88 or abs(x - 19) > 8 or abs(y - 21) > 4:
        return None
    return x + 21, y + 22


def _frame_evidence(rgb):
    if rgb.shape != (152, 130, 3):
        return None
    if _badge_present(rgb):
        return None
    values = rgb.astype("float32")
    light = (values.min(axis=2) > 140) & (values.mean(axis=2) > 185)
    sides = (
        light[4:15, 12:-12].max(axis=0).mean(),
        light[137:149, 12:-12].max(axis=0).mean(),
        light[15:-15, 2:12].max(axis=1).mean(),
        light[15:-15, 118:128].max(axis=1).mean(),
    )
    weakest, average = min(sides), sum(sides) / 4
    if weakest < .70 or average < .85:
        return None
    # 亮边框必须围住较暗且有饱和度的卡面。纯白矩形和图标内容均不能证明道具身份。
    inner = values[18:134, 16:114]
    # 裁掉图标本身，只用卡片内缘判断。图标中心的亮度和形状不参与匹配。
    rim = (inner[:10], inner[-10:], inner[10:-10, :10], inner[10:-10, -10:])
    count = sum(part.shape[0] * part.shape[1] for part in rim)
    coloured = sum(((part.max(axis=2) - part.min(axis=2) > 40)
                    & (part.max(axis=2) > 140)).sum() for part in rim) / count
    white = sum((part.min(axis=2) > 180).sum() for part in rim) / count
    strong_frame = weakest >= .94 and average >= .96
    dim_rim = coloured < .45
    if white > .55 or (dim_rim and (coloured < .36 or not strong_frame)):
        return None
    footer = values[122:137, 22:108]
    if (footer.max(axis=2) < 75).mean() > .30:
        return None
    ring = _ring_position(rgb) if strong_frame else None
    if dim_rim and ring is None:
        return None
    return float(weakest), ring, dim_rim


# Yukki/ssyb：道具依靠独立边框和无站位角标共同确认，避免把占用格误当可购空位。
def detect_bench_items(image, positions):
    """只返回有正向证据的道具卡，其余槽位保持未知。当前校准适用于 1920×1080 的备战席。
    坐标未经校准、边框残缺、弹窗遮挡或存在角色角标时，均不确认道具。
    """
    if image is None or tuple(getattr(image, "size", ())) != (1920, 1080):
        return {}
    import numpy as np
    pixels = np.asarray(image.convert("RGB"))
    matches = {}
    for index, point in dict(positions).items():
        if (type(index) is not int or not 0 <= index < 9
                or not isinstance(point, (tuple, list)) or len(point) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)
                or any(abs(a - b) > .002 for a, b in zip(point, BENCH_POSITIONS[index]))):
            continue
        cx, cy = round(point[0] * 1920), round(point[1] * 1080)
        found = []
        # 现有点击锚点与卡片中心相差几像素，搜索范围限制在原槽位内。
        for dx in (0, -4, 4, -8, 8):
            box = cx + dx - 65, cy - 76, cx + dx + 65, cy + 76
            left, top, right, bottom = box
            evidence = _frame_evidence(pixels[top:bottom, left:right])
            if evidence is not None:
                score, ring, dim_rim = evidence
                ring_position = (left + ring[0], top + ring[1]) if ring is not None else None
                found.append(BenchItemCard(index, BENCH_ITEM_KIND, box, score, ring_position, dim_rim))
        if found:
            matches[index] = max(found, key=lambda item: item.score)
    return matches


def stable_bench_items(first, second):
    """两张独立截图须识别出同类道具，且卡片位置一致。"""
    stable = {}
    for index, item in second.items():
        previous = first.get(index)
        if (previous is None or previous.kind != item.kind
                or any(abs(a - b) > 4 for a, b in zip(item.box, previous.box))):
            continue
        if (previous.requires_ring or item.requires_ring) and (
                previous.ring_position is None or item.ring_position is None
                or any(abs(a - b) > 4 for a, b in zip(previous.ring_position, item.ring_position))):
            continue
        stable[index] = item
    return stable
