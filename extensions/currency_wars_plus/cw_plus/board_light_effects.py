# Yukki/ssyb：光束遮罩只覆盖卡片外两端能证实的范围，保留局部身份和星级证据。
"""定位横穿棋盘槽位、两端仍露在槽外的细光束。"""

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class BoardBeam:
    slope: float
    intercept: float
    half_width: float

    def mask(self, box):
        left, top, right, bottom = box
        columns = np.arange(left, right)
        rows = np.arange(top, bottom)[:, None]
        return np.abs(rows - (self.slope * columns + self.intercept)) <= self.half_width


def board_beam(frame, box):
    """查找经像素证据确认且穿过槽位两侧的紫色光迹。"""
    if not isinstance(frame, Image.Image) or frame.size != (1920, 1080):
        return None
    left, top, right, bottom = box
    pad = 16
    bounds = left - pad, top - pad, right + pad, bottom + pad
    rgb = np.asarray(frame.crop(bounds).convert("RGB"), dtype=np.int16)
    red, green, blue = rgb.transpose(2, 0, 1)
    violet = (blue >= 155) & (blue - green >= 55) & (red >= 75) & (red - green >= 12)
    length = right - left + 2 * pad
    lines = cv2.HoughLinesP(violet.astype(np.uint8), 1, np.pi / 180, 15,
                            minLineLength=round(length * .55), maxLineGap=13)
    if lines is None:
        return None
    columns = np.arange(length)
    pixels = np.arange(violet.shape[0])[:, None]
    supported = []
    for x0, y0, x1, y1 in lines[:, 0]:
        if x1 == x0:
            continue
        slope = (int(y1) - int(y0)) / (int(x1) - int(x0))
        if not -.77 <= slope <= -.30:
            continue
        rows = y0 + slope * (columns - x0)
        near = violet & (np.abs(pixels - rows) <= 3)
        coverage = near.any(axis=0)
        if not (coverage[:pad].mean() >= .81 and coverage[-pad:].mean() >= .81
                and coverage[pad:-pad].mean() >= .92):
            continue
        supported.append((coverage.mean(), slope, rows))
    if not supported:
        return None
    _, _, rows = max(supported, key=lambda item: item[0])
    # 只用卡片外的两端拟合中心线，避免头像颜色干扰后续对比区域。
    exterior = (columns < pad) | (columns >= length - pad)
    rail_y, rail_x = np.nonzero(violet & exterior & (np.abs(pixels - rows) <= 10))
    slope, intercept = np.polyfit(rail_x, rail_y, 1)
    deviations = np.abs(rail_y - (slope * rail_x + intercept))
    if np.quantile(deviations, .90) > 7.5:
        return None
    return BoardBeam(float(slope), float(intercept + bounds[1] - slope * bounds[0]), 8.)
