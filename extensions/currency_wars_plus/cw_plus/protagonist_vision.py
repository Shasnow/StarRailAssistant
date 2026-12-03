# Yukki/ssyb：匿名头像用于确认拖动落点，角色身份由独立的前台详情提供。
"""只读识别 S2 主角对话框的像素特征。调用方认证对话框，并把前台索引绑定到独立读得的角色身份。
这里仅比较该索引的渲染头像与中央放置目标，并检查确认控件。整个过程不发输入、不做 OCR、不读写文件、不改状态、也不增加时限。
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import cv2
import numpy as np
from PIL import Image


FRONT_CENTERS = (.420, .474, .528, .582)
TARGET_ROI = (.470, .350, .530, .470)
MATCH_THRESHOLD = .88
MATCH_MARGIN = .08
STRUCTURE_THRESHOLD = .94
STRUCTURE_MARGIN = .12
ALIGNED_RAW_THRESHOLD = .80
DISTINCT_PORTRAIT_MARGIN = .24
DISTINCT_ALIGNED_RGB_FLOOR = .72


@dataclass(frozen=True)
class TargetEvidence:
    matched: bool = False
    reason: str = "unreadable"
    scores: tuple[float, ...] = ()
    margin: float = 0.0
    structural_scores: tuple[float, ...] = ()
    structural_margin: float = 0.0
    grayscale_scores: tuple[float, ...] = ()
    aligned_scores: tuple[float, ...] = ()
    method: str = "none"


@dataclass(frozen=True)
class ConfirmEvidence:
    enabled: bool = False
    reason: str = "unreadable"
    body_light_fractions: tuple[float, ...] = ()
    label_light_fraction: float = 0.0
    label_dark_fraction: float = 0.0


def _valid_frame(frame):
    return (isinstance(frame, Image.Image) and frame.width >= 960
            and frame.height >= 540
            and abs(frame.width / frame.height - 16 / 9) <= .01)


def _crop(frame, roi):
    return frame.crop(tuple(round(value * (frame.width if i % 2 == 0 else frame.height))
                            for i, value in enumerate(roi))).convert("RGB")


def _index_valid(index):
    return type(index) is int and 0 <= index < len(FRONT_CENTERS)


def _card_frame_present(frame, index):
    """预期前台槽位四周须有实测的四条边。几何约束只认证画面布局，槽位是否占用及相似排列的后台或 NPC 能否移动都需另外核实。
    """
    center = FRONT_CENTERS[index]
    gray = np.asarray(_crop(frame, (center - .028, .522, center + .028, .625)))
    gray = cv2.cvtColor(gray, cv2.COLOR_RGB2GRAY)
    dx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    dy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    height, width = gray.shape

    def local_x(value):
        return max(0, min(width, round((value - (center - .028)) / .056 * width)))

    def local_y(value):
        return max(0, min(height, round((value - .522) / .103 * height)))

    for offset in (-.022, .022):
        edge = dx[local_y(.537):local_y(.612),
                  local_x(center + offset - .004):local_x(center + offset + .004)]
        if not edge.size or float((edge.max(axis=1) > 45).mean()) < .75:
            return False
    for y in (.531, .616):
        edge = dy[local_y(y - .005):local_y(y + .005),
                  local_x(center - .019):local_x(center + .019)]
        if not edge.size or float((edge.max(axis=0) > 45).mean()) < .75:
            return False
    return True


def front_portrait(frame, index):
    """返回去掉角标和星级行的匿名头像。空卡、低纹理、布局偏移、窗口几何失效或索引超出前台四格时返回 None。后台不在此读取范围。
    """
    if not _valid_frame(frame) or not _index_valid(index):
        return None
    if not _card_frame_present(frame, index):
        return None
    center = FRONT_CENTERS[index]
    image = _crop(frame, (center - .016, .552, center + .012, .591))
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    if gray.std() < 18 or float((cv2.Laplacian(gray, cv2.CV_32F) ** 2).mean()) < 80:
        return None
    return image


def _best_score(search, portrait):
    source = np.asarray(portrait)
    best = -1.0
    # 已选头像大于前台缩略图，匹配时在限定缩放范围内搜索。
    for step in range(15, 42):
        scale = step / 20
        width, height = round(source.shape[1] * scale), round(source.shape[0] * scale)
        if width < 20 or height < 20 or width > search.shape[1] or height > search.shape[0]:
            continue
        resized = cv2.resize(source, (width, height), interpolation=cv2.INTER_CUBIC)
        if resized.std() < 12:
            continue
        scores = cv2.matchTemplate(search, resized, cv2.TM_CCOEFF_NORMED)
        score = float(cv2.minMaxLoc(scores)[1])
        if math.isfinite(score):
            best = max(best, min(1.0, score))
    return best


def _structural_match(search, portrait, sigma):
    """匹配重采样的头像，限制缩略图量化对结果的影响。暗色缩略图先量化再被游戏放大，因此用随窗口缩放的亚像素低通比较剩余结构。
    胜出位置还须保留原始 RGB 和亮度一致性，只有模糊结构相似时继续保持未知。
    """
    source = np.asarray(portrait).astype(np.float32)
    search = search.astype(np.float32)
    smooth_search = cv2.GaussianBlur(search, (0, 0), sigma)
    gray_search = cv2.cvtColor(smooth_search, cv2.COLOR_RGB2GRAY)
    best, gray_score, aligned_score = -1.0, -1.0, -1.0
    for step in range(30, 83):
        scale = step / 40
        width, height = round(source.shape[1] * scale), round(source.shape[0] * scale)
        if width < 20 or height < 20 or width > search.shape[1] or height > search.shape[0]:
            continue
        resized = cv2.resize(source, (width, height), interpolation=cv2.INTER_CUBIC)
        smooth = cv2.GaussianBlur(resized, (0, 0), sigma)
        score_map = cv2.matchTemplate(smooth_search, smooth, cv2.TM_CCOEFF_NORMED)
        _minimum, score, _min_point, point = cv2.minMaxLoc(score_map)
        if not math.isfinite(score) or score <= best:
            continue
        raw_map = cv2.matchTemplate(search, resized, cv2.TM_CCOEFF_NORMED)
        gray_map = cv2.matchTemplate(gray_search, cv2.cvtColor(smooth, cv2.COLOR_RGB2GRAY),
                                     cv2.TM_CCOEFF_NORMED)
        best = min(1.0, float(score))
        aligned_score = float(raw_map[point[1], point[0]])
        gray_score = float(gray_map[point[1], point[0]])
    return best, gray_score, aligned_score


def target_evidence(frame, index, portraits=None, *, allow_aha_color_shift=False):
    """在所有可读的前台头像中要求强且唯一的匹配。
    调用方可在拖动前冻结四槽头像，以便源卡消失或变暗后仍能比较，且仍须自行核对对话框、身份和操作归属。
    冻结头像须与本窗口裁图像素尺寸一致。后台截图不参与。收据和前台身份均指向阿哈时，调用方可允许选中卡出现该角色特有的颜色变化。
    """
    if not _valid_frame(frame) or not _index_valid(index):
        return TargetEvidence(reason="invalid_frame_or_front_index")
    if portraits is None:
        portraits = tuple(front_portrait(frame, candidate) for candidate in range(4))
    else:
        if not isinstance(portraits, (tuple, list)) or len(portraits) != 4:
            return TargetEvidence(reason="invalid_frozen_portraits")
        validated = []
        for candidate, portrait in enumerate(portraits):
            if portrait is None:
                validated.append(None)
                continue
            center = FRONT_CENTERS[candidate]
            expected = (round((center + .012) * frame.width) - round((center - .016) * frame.width),
                        round(.591 * frame.height) - round(.552 * frame.height))
            if not isinstance(portrait, Image.Image) or portrait.size != expected:
                return TargetEvidence(reason="invalid_frozen_portraits")
            portrait = portrait.convert("RGB")
            gray = cv2.cvtColor(np.asarray(portrait), cv2.COLOR_RGB2GRAY)
            if gray.std() < 18 or float((cv2.Laplacian(gray, cv2.CV_32F) ** 2).mean()) < 80:
                return TargetEvidence(reason="invalid_frozen_portraits")
            validated.append(portrait)
        portraits = tuple(validated)
    if portraits[index] is None:
        return TargetEvidence(reason="front_portrait_unconfirmed")
    # 空目标格自带亮框，只比较框内部纹理，避免亮框被当成已选头像。
    inner = cv2.cvtColor(np.asarray(_crop(frame, (.478, .363, .522, .458))),
                         cv2.COLOR_RGB2GRAY)
    if inner.std() < 15:
        return TargetEvidence(reason="target_empty_or_low_texture")
    search = np.asarray(_crop(frame, TARGET_ROI))
    scores = tuple(_best_score(search, portrait) if portrait is not None else -1.0
                   for portrait in portraits)
    best_other = max(score for candidate, score in enumerate(scores) if candidate != index)
    margin = scores[index] - best_other
    structure = tuple(_structural_match(search, portrait, .8 * frame.width / 1280)
                      if portrait is not None else (-1.0, -1.0, -1.0)
                      for portrait in portraits)
    # 前台卡相较中央预览稍向左倾。结构和亮度相符、且只有原始颜色不符时才重查几何，并比较所有竞争头像。
    chosen_structure, chosen_gray, chosen_rgb = structure[index]
    rectified = False
    if (margin >= MATCH_MARGIN and chosen_structure >= STRUCTURE_THRESHOLD
            and chosen_gray >= STRUCTURE_THRESHOLD and chosen_rgb < ALIGNED_RAW_THRESHOLD):
        corrected = []
        for portrait, original in zip(portraits, structure):
            if portrait is None:
                corrected.append(original)
                continue
            width, height = portrait.size
            shear = .05
            matrix = np.float32([[1, shear, -shear * (height - 1) / 2], [0, 1, 0]])
            upright = cv2.warpAffine(np.asarray(portrait), matrix, (width, height),
                                     borderMode=cv2.BORDER_REPLICATE)
            candidate = _structural_match(search, Image.fromarray(upright), .8 * frame.width / 1280)
            corrected.append(max(original, candidate))
        rectified = corrected[index] != structure[index]
        structure = tuple(corrected)
    structural_scores = tuple(item[0] for item in structure)
    structural_margin = structural_scores[index] - max(
        score for candidate, score in enumerate(structural_scores) if candidate != index)
    details = dict(scores=scores, margin=margin, structural_scores=structural_scores,
                   structural_margin=structural_margin,
                   grayscale_scores=tuple(item[1] for item in structure),
                   aligned_scores=tuple(item[2] for item in structure))
    if scores[index] >= MATCH_THRESHOLD and margin >= MATCH_MARGIN:
        return TargetEvidence(True, "unique_front_portrait_match", method="raw_rgb", **details)
    _, gray_score, aligned_score = structure[index]
    structure_confirmed = (structural_scores[index] >= STRUCTURE_THRESHOLD
                           and gray_score >= STRUCTURE_THRESHOLD)
    structural_supported = structure_confirmed and aligned_score >= ALIGNED_RAW_THRESHOLD
    if structural_supported and structural_margin >= STRUCTURE_MARGIN and margin >= MATCH_MARGIN:
        method = "rectified_structure" if rectified else "resampled_structure"
        return TargetEvidence(True, "unique_front_portrait_match", method=method, **details)
    # 前台卡和选中卡的渲染差异可能降低 RGB 一致性。胜出的头像须在原始 RGB、结构以及同一对齐位置的亮度和 RGB 上明确领先其余候选。
    normal_color = (aligned_score >= DISTINCT_ALIGNED_RGB_FLOOR
                    and min(margin, structural_margin) >= DISTINCT_PORTRAIT_MARGIN)
    aha_color_shift = (allow_aha_color_shift and scores[index] >= .70 and aligned_score >= .70
                       and margin >= .27 and structural_margin >= .30)
    competitor_margin = DISTINCT_PORTRAIT_MARGIN if normal_color else .27
    if (structure_confirmed and (normal_color or aha_color_shift)
            and all(gray_score - other_gray >= competitor_margin
                    and aligned_score - other_rgb >= competitor_margin
                    for candidate, (_, other_gray, other_rgb) in enumerate(structure)
                    if candidate != index)):
        method = "high_margin_structure" if normal_color else "aha_selected_color_shift"
        return TargetEvidence(True, "unique_front_portrait_match", method=method, **details)
    if ((scores[index] >= MATCH_THRESHOLD or structural_supported)
            and (margin < MATCH_MARGIN or structural_margin < STRUCTURE_MARGIN)):
        return TargetEvidence(reason="target_portrait_ambiguous", **details)
    return TargetEvidence(reason="target_portrait_mismatch", **details)


def target_matches(frame, index, portraits=None):
    return target_evidence(frame, index, portraits=portraits).matched


def confirm_evidence(frame, box):
    """可用按钮须有浅色底和清晰对比的深色字。
    实际失败截图中的禁用按钮为紫底弱字，文字像素三个通道均低于 180，单凭 OCR 读到标签不足以确认。
    已保存的有效拖动后截图为白底深字。其他样式保持未知，测得比例仅用于诊断。
    """
    if not _valid_frame(frame) or box is None:
        return ConfirmEvidence(reason="invalid_frame_or_box")
    try:
        coordinates = (box.left, box.top, box.width, box.height)
        if any(isinstance(value, bool) or not math.isfinite(float(value)) for value in coordinates):
            return ConfirmEvidence(reason="invalid_box")
        left, top, width, height = map(float, coordinates)
        right, bottom = left + width, top + height
        if not (.46 * frame.width <= left < right <= .54 * frame.width
                and .86 * frame.height <= top < bottom <= .91 * frame.height
                and .008 * frame.width <= width <= .08 * frame.width
                and .008 * frame.height <= height <= .045 * frame.height):
            return ConfirmEvidence(reason="invalid_box_geometry")
        # 分别检查文字两侧的按钮底色，避开 OCR 标签本身。
        fractions = []
        for roi in ((.405, .866, .445, .903), (.550, .866, .590, .903)):
            pixels = np.asarray(_crop(frame, roi)).astype(np.int16)
            light_fill = (pixels.min(axis=2) >= 180) & (np.ptp(pixels, axis=2) <= 55)
            fractions.append(float(light_fill.mean()))
        label = np.asarray(frame.crop((round(left), round(top), round(right), round(bottom)))
                           .convert("RGB")).astype(np.int16)
        light = (label.min(axis=2) >= 180) & (np.ptp(label, axis=2) <= 55)
        dark = label.max(axis=2) <= 110
        details = dict(body_light_fractions=tuple(fractions),
                       label_light_fraction=float(light.mean()),
                       label_dark_fraction=float(dark.mean()))
        if any(fraction < .65 for fraction in fractions):
            return ConfirmEvidence(reason="button_body_not_enabled", **details)
        if float(light.mean()) < .30 or not .035 <= float(dark.mean()) <= .65:
            return ConfirmEvidence(reason="label_contrast_unconfirmed", **details)
        return ConfirmEvidence(True, "light_body_dark_label", **details)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return ConfirmEvidence(reason="invalid_box")


def confirm_enabled(frame, box):
    """为无需诊断明细的调用方返回兼容的布尔结果。"""
    return confirm_evidence(frame, box).enabled
