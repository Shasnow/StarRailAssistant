# Yukki/ssyb：用同帧标题、页签和可见叉号确定敌方情报的关闭位置。
"""只读识别启动时的敌方情报叠层。何时调用本识别器、如何获取不同截图与分配输入额度由恢复控制器决定。
关闭框以当前画面可见的四条斜臂定位，避免使用固定坐标。
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import cv2
import numpy as np
from PIL import Image

from .season_common import normalized_label, rows_to_boxes, unique_label_box

TITLE_ROI = (.045, .035, .14, .083)
TABS_ROI = (.63, .115, .98, .16)
CLOSE_ROI = (.94, .02, .995, .105)


@dataclass(frozen=True)
class EnemyInfoObservation:
    close: object
    title: object
    tabs: tuple
    evidence: tuple
    geometry: dict


def _valid_frame(task, frame):
    return (isinstance(frame, Image.Image)
        and frame.size == (task.operator.window_context.width, task.operator.window_context.height)
        and frame.width >= 960 and frame.height >= 540
        and abs(frame.width / frame.height - 16 / 9) <= .01)


def _bounds(frame, roi):
    return tuple(round(v * (frame.width if i % 2 == 0 else frame.height)) for i, v in enumerate(roi))


def _inside(box, frame, roi):
    try:
        values = box.left, box.top, box.width, box.height
        if any(isinstance(v, bool) or not math.isfinite(float(v)) for v in values):
            return False
        left, top, width, height = map(float, values)
        return (roi[0] * frame.width <= left < left + width <= roi[2] * frame.width
            and roi[1] * frame.height <= top < top + height <= roi[3] * frame.height
            and height >= .012 * frame.height)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def _close_geometry(frame):
    """要求识别到一个紧凑、均衡且具有四条较长斜臂的叉号。"""
    left, top, right, bottom = _bounds(frame, CLOSE_ROI)
    rgb = np.asarray(frame.crop((left, top, right, bottom)).convert("RGB")).astype(np.int16)
    mask = ((rgb.min(axis=2) >= 200) & (np.ptp(rgb, axis=2) <= 45)).astype(np.uint8)
    scale = frame.width / 1920
    kernel = max(3, round(7 * scale))
    kernel += kernel % 2 == 0
    joined = cv2.dilate(mask, np.ones((kernel, kernel), dtype=np.uint8))
    count, labels, stats, _centers = cv2.connectedComponentsWithStats(joined, 8)
    candidates = []
    for number in range(1, count):
        x, y, width, height, _area = map(int, stats[number])
        yy, xx = np.nonzero(mask[y:y + height, x:x + width])
        if not len(xx):
            continue
        xx, yy = xx + x, yy + y
        x0, y0, x1, y1 = int(xx.min()), int(yy.min()), int(xx.max()) + 1, int(yy.max()) + 1
        width, height = x1 - x0, y1 - y0
        if (not 24 * scale <= width <= 52 * scale
                or not 24 * scale <= height <= 52 * scale
                or not .80 <= width / height <= 1.25
                or x0 <= 0 or y0 <= 0 or x1 >= mask.shape[1] or y1 >= mask.shape[0]):
            continue
        fill = len(xx) / (width * height)
        if len(xx) < 80 * scale * scale or not .08 <= fill <= .35:
            continue
        dx, dy = xx - (x0 + x1 - 1) / 2, yy - (y0 + y1 - 1) / 2
        distance = np.minimum(np.abs(dx - dy), np.abs(dx + dy))
        support = float((distance <= max(1.35, 2.5 * scale)).mean())
        if support < .90:
            continue
        gap = .12 * max(width, height)
        arms, correlations = [], []
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            arm = (dx * sx > gap) & (dy * sy > gap)
            size = int(arm.sum())
            arms.append(size)
            if size < max(3, .12 * len(xx)):
                break
            correlation = float(np.corrcoef(dx[arm], dy[arm])[0, 1])
            correlations.append(correlation)
            if (not math.isfinite(correlation) or abs(correlation) < .80
                    or correlation * sx * sy <= 0):
                break
        if (len(correlations) != 4 or max(arms) > 1.5 * min(arms)
                or int(((np.abs(dx) <= gap) & (np.abs(dy) <= gap)).sum()) < max(1, 3 * scale * scale)):
            continue
        candidates.append(dict(bbox=[left + x0, top + y0, width, height],
            diagonal_support=support, white_fill=fill, arm_pixels=arms,
            arm_correlations=correlations, neutral_white_pixels=int(len(xx))))
    if len(candidates) != 1:
        return None
    return dict(candidates[0], candidate_count=1, frame_size=list(frame.size),
                close_roi=list(CLOSE_ROI), method="four_diagonal_arms_from_actual_pixels")


def _modal_blocked(task, frame):
    locate = getattr(task, "_locate_page_template", None)
    if not callable(locate):
        return True
    templates = (*getattr(task, "_protagonist_modal_templates", ()),
                 *getattr(task, "_protagonist_confirmation_templates", ()))
    return any(locate(template, frame) is not None for template in dict.fromkeys(templates))


def enemy_info(task, frame):
    """核对精确标题、两个页签、无额外弹窗及当前可见的唯一叉号。"""
    task._check_stop()
    if not _valid_frame(task, frame):
        return None
    title = unique_label_box(task._season_boxes(frame, TITLE_ROI), ("敌方信息",))
    if title is None or not _inside(title, frame, TITLE_ROI):
        return None
    tabs = task._season_boxes(frame, TABS_ROI)
    details = unique_label_box(tabs, ("详情",))
    skills = unique_label_box(tabs, ("技能",))
    if (details is None or skills is None or not _inside(details, frame, TABS_ROI)
            or not _inside(skills, frame, TABS_ROI)
            or details.left + details.width >= skills.left
            or abs(details.center[1] - skills.center[1]) > .015 * frame.height):
        return None
    geometry = _close_geometry(frame)
    if geometry is None or _modal_blocked(task, frame):
        return None
    task._check_stop()
    close = type(title)(*geometry["bbox"], source="enemy_info_close_geometry")
    return EnemyInfoObservation(close, title, (details, skills), (title, details, skills), geometry)


def enemy_info_hint(task, frame):
    """敌方情报文字不全或置信不足时，只阻止操作背景页面。"""
    task._check_stop()
    if not _valid_frame(task, frame):
        return False
    boxes = task._season_boxes(frame, TITLE_ROI)
    text = "".join(normalized_label(box.source) for box in sorted(boxes, key=lambda b: (b.top, b.left)))
    if "敌方" in text:
        return True
    crop = frame.crop(_bounds(frame, TITLE_ROI))
    rows = task._vision._engine_ocr(crop, minimum_confidence=.5)
    weak = rows_to_boxes(rows, (0, 0), crop.size, confidence=.5)
    text = "".join(normalized_label(box.source) for box in sorted(weak, key=lambda b: (b.top, b.left)))
    task._check_stop()
    if "敌方" in text:
        return True
    # 只丢失标题时，背景的下一步按钮仍不可点击。
    tabs = task._season_boxes(frame, TABS_ROI)
    return (unique_label_box(tabs, ("详情",)) is not None
            and unique_label_box(tabs, ("技能",)) is not None
            and _close_geometry(frame) is not None)


def same_enemy_info(first, second):
    if not isinstance(first, EnemyInfoObservation) or not isinstance(second, EnemyInfoObservation):
        return False
    for observation in (first, second):
        if (normalized_label(observation.title.source) != "敌方信息"
                or tuple(normalized_label(box.source) for box in observation.tabs) != ("详情", "技能")
                or observation.close.source != "enemy_info_close_geometry"
                or observation.geometry.get("candidate_count") != 1):
            return False
    size = first.geometry.get("frame_size")
    if size != second.geometry.get("frame_size") or not isinstance(size, list) or len(size) != 2:
        return False
    tolerance = max(6, size[0] / 160)
    for a, b in zip((first.title, *first.tabs, first.close), (second.title, *second.tabs, second.close)):
        if (normalized_label(a.source) != normalized_label(b.source)
                or max(abs(x - y) for x, y in zip(a.center, b.center)) > tolerance
                or abs(a.width - b.width) > tolerance or abs(a.height - b.height) > tolerance):
            return False
    return True
