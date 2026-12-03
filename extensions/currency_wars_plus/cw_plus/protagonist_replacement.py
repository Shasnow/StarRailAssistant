# Yukki/ssyb：替换提示的完整问题、警告和控件都须通过当前画面的认证，部分标题只作阻挡信号。
"""只读认证主角光环替换提示。调用方提供同帧且经过置信度过滤的 OCR 框，并负责新截图、双帧稳定性和所有输入。
局部提示只可阻挡背景操作。
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

from PIL import Image

MODAL_ROI = (.24, .32, .76, .69)
BODY_ROI = (.29, .425, .71, .565)
QUESTION = "是否替换该角色原有光环"
WARNING = "替换后原有光环将失效"


@dataclass(frozen=True)
class ReplacementPage:
    title: tuple
    warning: tuple
    cancel: object
    confirm: object
    evidence: tuple


def _label(value):
    return re.sub(r"[\s，,。.!！?？:：·•…]", "", str(value))


def _valid_frame(frame):
    return (isinstance(frame, Image.Image) and frame.width >= 960 and frame.height >= 540
            and abs(frame.width / frame.height - 16 / 9) <= .01)


def _bounds(box):
    try:
        values = (box.left, box.top, box.width, box.height)
        if any(isinstance(v, bool) or not math.isfinite(float(v)) for v in values):
            return None
        left, top, width, height = map(float, values)
        if width <= 0 or height <= 0 or not isinstance(box.source, str) or not _label(box.source):
            return None
        return left, top, left + width, top + height
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _within(bounds, roi, frame):
    return (roi[0] * frame.width <= bounds[0] < bounds[2] <= roi[2] * frame.width
            and roi[1] * frame.height <= bounds[1] < bounds[3] <= roi[3] * frame.height)


def _overlaps(bounds, roi, frame):
    return (bounds[0] < roi[2] * frame.width and bounds[2] > roi[0] * frame.width
            and bounds[1] < roi[3] * frame.height and bounds[3] > roi[1] * frame.height)


def _ordered_body(boxes, frame):
    """按真实行分组，再把拆开的片段从左到右排序。"""
    lines = []
    for box in sorted(boxes, key=lambda b: (b.top, b.left)):
        bounds = _bounds(box)
        center_y = (bounds[1] + bounds[3]) / 2
        for line in lines:
            anchor = _bounds(line[0])
            overlap = min(bounds[3], anchor[3]) - max(bounds[1], anchor[1])
            if (overlap >= .5 * min(bounds[3] - bounds[1], anchor[3] - anchor[1])
                    or abs(center_y - (anchor[1] + anchor[3]) / 2) <= .008 * frame.height):
                line.append(box)
                break
        else:
            lines.append([box])
    ordered = []
    for line in lines:
        line.sort(key=lambda b: b.left)
        for previous, current in zip(line, line[1:]):
            gap = current.left - (previous.left + previous.width)
            if gap < -.003 * frame.width or gap > .035 * frame.width:
                return None
        ordered.extend(line)
    return tuple(ordered)


def read_replacement_page(frame, boxes):
    """要求完整、精确的替换问题、失效警告和控件。输入框来自同帧置信度大于 0.9 的 OCR 服务，例如 _season_boxes。
    保留原 OCR 对象，包括取消按钮。标题和警告可由多个相邻片段或行组成。
    """
    if not _valid_frame(frame) or not isinstance(boxes, (tuple, list)):
        return None
    boxes = tuple(boxes)
    if not boxes:
        return None
    for box in boxes:
        bounds = _bounds(box)
        if bounds is None or not _within(bounds, MODAL_ROI, frame):
            return None
        if not .012 * frame.height <= bounds[3] - bounds[1] <= .065 * frame.height:
            return None
    cancel = [box for box in boxes if _label(box.source) == "取消"]
    confirm = [box for box in boxes if _label(box.source) == "确认"]
    if len(cancel) != 1 or len(confirm) != 1:
        return None
    cancel, confirm = cancel[0], confirm[0]
    if (not _within(_bounds(cancel), (.29, .58, .49, .675), frame)
            or not _within(_bounds(confirm), (.51, .58, .71, .675), frame)
            or not .015 * frame.width <= cancel.width <= .09 * frame.width
            or not .015 * frame.width <= confirm.width <= .09 * frame.width
            or abs((cancel.top + cancel.height / 2) - (confirm.top + confirm.height / 2)) > .015 * frame.height):
        return None
    body = []
    for box in boxes:
        bounds = _bounds(box)
        if _overlaps(bounds, BODY_ROI, frame):
            if not _within(bounds, BODY_ROI, frame):
                return None
            body.append(box)
    body = _ordered_body(body, frame)
    if not body or "".join(_label(box.source) for box in body) != QUESTION + WARNING:
        return None
    title, warning, length = [], [], 0
    for box in body:
        text = _label(box.source)
        if length < len(QUESTION):
            if length + len(text) > len(QUESTION):
                return None
            title.append(box)
        else:
            warning.append(box)
        length += len(text)
    if not title or not warning:
        return None
    # 警告可分成多行，但须位于问题下方，同时和底部控件明显分开。
    title_bottom = max(box.top + box.height for box in title)
    warning_top = min(box.top for box in warning)
    warning_bottom = max(box.top + box.height for box in warning)
    if (warning_top < title_bottom - .004 * frame.height
            or min(cancel.top, confirm.top) - warning_bottom < .025 * frame.height):
        return None
    evidence = tuple(title) + tuple(warning) + (cancel, confirm)
    return ReplacementPage(tuple(title), tuple(warning), cancel, confirm, evidence)


def replacement_page_hint(frame, boxes):
    """残缺或重复的替换文字只可阻止其他页面动作。"""
    if not _valid_frame(frame) or not isinstance(boxes, (tuple, list)):
        return False
    valid = [box for box in boxes if _bounds(box) is not None
             and _within(_bounds(box), BODY_ROI, frame)]
    ordered = _ordered_body(valid, frame)
    if ordered is None:
        # 重叠的重复 OCR 框也会阻挡背景页面。
        text = "".join(_label(box.source) for box in valid)
    else:
        text = "".join(_label(box.source) for box in ordered)
    return "是否替换" in text or "原有光环将失效" in text


def _union(boxes):
    values = [_bounds(box) for box in boxes]
    if not values or any(value is None for value in values):
        return None
    return (min(value[0] for value in values), min(value[1] for value in values),
            max(value[2] for value in values), max(value[3] for value in values))


def same_replacement_page(first, second):
    """比较文字及并集几何，允许 OCR 合理拆行。"""
    if not isinstance(first, ReplacementPage) or not isinstance(second, ReplacementPage):
        return False
    for page in (first, second):
        if ("".join(_label(box.source) for box in page.title) != QUESTION
                or "".join(_label(box.source) for box in page.warning) != WARNING
                or _label(getattr(page.cancel, "source", "")) != "取消"
                or _label(getattr(page.confirm, "source", "")) != "确认"):
            return False
    for a, b in ((first.title, second.title), (first.warning, second.warning),
                 ((first.cancel,), (second.cancel,)), ((first.confirm,), (second.confirm,))):
        left, right = _union(a), _union(b)
        if left is None or right is None or max(abs(x - y) for x, y in zip(left, right)) > 12:
            return False
    return True
