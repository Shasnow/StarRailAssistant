# Yukki/ssyb：补给未知时先以界面单选提示和完整卡片边框识别候选。
"""通过单选提示和卡片边框识别尚未熟悉的补给奖励。"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re


class SupplyUnconfirmed(RuntimeError):
    """当前补给交易缺少可安全结清的证据。"""


@dataclass(frozen=True)
class UnknownSupplyChoice:
    instruction: str
    cards: tuple[tuple[float, float, float, float], ...]
    choice_point: tuple[float, float]
    text: tuple[str, ...]


def _instruction(image, rows):
    width, height = image.size
    origin = round(width * .08), round(height * .05)
    crop_size = round(width * .92) - origin[0], round(height * .65) - origin[1]
    found, text = [], []
    for row in rows if isinstance(rows, (tuple, list)) else ():
        if not isinstance(row, (tuple, list)) or len(row) != 3 or not isinstance(row[1], str):
            continue
        label = re.sub(r'\s+', '', row[1])
        if label:
            text.append(label[:80])
        if not re.fullmatch(r'(?:请选择|请挑选)[1一１](?:个|件|名|项|张|种).{0,16}', label):
            continue
        try:
            if isinstance(row[2], bool) or not .90 <= float(row[2]) <= 1:
                continue
            points = row[0].tolist() if hasattr(row[0], 'tolist') else row[0]
            if len(points) != 4:
                continue
            points = [(float(x), float(y)) for x, y in points]
            if any(not math.isfinite(x) or not math.isfinite(y)
                   or not 0 <= x <= crop_size[0] or not 0 <= y <= crop_size[1] for x, y in points):
                continue
            xs, ys = zip(*points)
            box = (min(xs) + origin[0], min(ys) + origin[1],
                   max(xs) + origin[0], max(ys) + origin[1])
            cx, cy = (box[0] + box[2]) / 2 / width, (box[1] + box[3]) / 2 / height
            if (.25 <= cx <= .75 and .05 <= cy <= .18
                    and box[2] - box[0] >= width * .025 and box[3] - box[1] >= height * .01):
                found.append((label, box))
        except (TypeError, ValueError, OverflowError, IndexError):
            continue
    return (found[0], tuple(text[:24])) if len(found) == 1 else None


def _overlap(a, b):
    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    total = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - area
    return area / max(1, total)


def _card_row(image, instruction_box=None):
    # OpenCV 已由宿主提供，仅在兜底路径导入并扫描。
    import cv2
    import numpy as np

    width, height = image.size
    if width < 640 or height < 360 or abs(width / height - 16 / 9) > .02:
        return ()
    scale = min(1, 960 / width)
    frame = image.convert('RGB')
    if scale != 1:
        frame = frame.resize((round(width * scale), round(height * scale)))
    w, h = frame.size
    rgb = np.asarray(frame)
    edges = cv2.Canny(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), 12, 36)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    complete, partial = [], []
    for contour in contours:
        x, y, cw, ch = cv2.boundingRect(contour)
        if not (.075 * w <= cw <= .25 * w and .12 * h <= ch <= .40 * h
                and .10 * h <= y <= .23 * h and .12 * w <= x and x + cw <= .92 * w):
            continue
        border = edges[max(0, y - 2):y + ch + 2, max(0, x - 2):x + cw + 2] > 0
        coverage = (border[:5].any(axis=0).mean(), border[-5:].any(axis=0).mean(),
                    border[:, :5].any(axis=1).mean(), border[:, -5:].any(axis=1).mean())
        box = x, y, x + cw, y + ch
        if min(coverage) >= .90:
            complete.append(box)
        elif sum(value >= .85 for value in coverage) >= 3:
            partial.append(box)
    # 同一张实物卡的嵌套边缘只能计为一个选项。
    boxes = []
    for box in sorted(complete, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True):
        if not any(_overlap(box, old) > .60 for old in boxes):
            boxes.append(box)
    groups = set()
    for ref in boxes:
        rw, rh = ref[2] - ref[0], ref[3] - ref[1]
        row = tuple(sorted(b for b in boxes
            if abs((b[2] - b[0]) - rw) <= .012 * w
            and abs((b[3] - b[1]) - rh) <= .015 * h
            and abs(b[1] - ref[1]) <= .012 * h and abs(b[3] - ref[3]) <= .015 * h))
        if not 2 <= len(row) <= 6:
            continue
        gaps = [b[0] - a[2] for a, b in zip(row, row[1:])]
        if not all(.005 * w <= gap <= .08 * w for gap in gaps) or max(gaps) - min(gaps) > .012 * w:
            continue
        if instruction_box is not None:
            ix = (instruction_box[0] + instruction_box[2]) / 2 / width * w
            ib = instruction_box[3] / height * h
            if not (0 <= min(b[1] for b in row) - ib <= .10 * h
                    and abs((row[0][0] + row[-1][2]) / 2 - ix) <= .10 * w):
                continue
        # 补给选择卡之间有深色面板覆盖棋盘。
        if any(float(rgb[round((a[1] + a[3]) / 2) - 2:round((a[1] + a[3]) / 2) + 3,
                         round((a[2] + b[0]) / 2) - 2:round((a[2] + b[0]) / 2) + 3].mean()) > 80
               for a, b in zip(row, row[1:])):
            continue
        if any(abs(p[1] - ref[1]) <= .012 * h and abs(p[3] - ref[3]) <= .015 * h
               and not any(_overlap(p, b) > .40 for b in row) for p in partial):
            continue
        groups.add(row)
    if len(groups) != 1:
        return ()
    return tuple((x0 / w, y0 / h, x1 / w, y1 / h) for x0, y0, x1, y1 in groups.pop())


def detect_unknown_supply_choice(image, rows):
    """标题可缺失，但必须在指定位置读到单选指引和完整一排卡片。"""
    try:
        instruction = _instruction(image, rows)
        if instruction is None:
            return None
        (label, box), text = instruction
        cards = _card_row(image, box)
        if not cards:
            return None
        last = cards[-1]
        return UnknownSupplyChoice(label, cards,
            ((last[0] + last[2]) / 2, (last[1] + last[3]) / 2), text)
    except (AttributeError, TypeError, ValueError, ZeroDivisionError, IndexError):
        return None


def same_unknown_supply_choice(first, second):
    return (first is not None and second is not None and first.instruction == second.instruction
            and len(first.cards) == len(second.cards)
            and max(abs(a - b) for old, new in zip(first.cards, second.cards)
                    for a, b in zip(old, new)) <= .006)


def unknown_supply_modal_visible(image):
    """输入后 OCR 漏读，无法证明之前的卡片弹窗已经关闭。"""
    try:
        if not supply_geometry_supported(image):
            return True
        return bool(_card_row(image))
    except (AttributeError, TypeError, ValueError, ZeroDivisionError, IndexError):
        return True


def supply_geometry_supported(image):
    width, height = image.size
    return width >= 640 and height >= 360 and abs(width / height - 16 / 9) <= .02
