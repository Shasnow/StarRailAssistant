# Yukki/ssyb：头像、星级和字段按区域独立校准，动态后台的物理位置由场上布局提供。
"""独立识别 S2 的角色头像、商店字形和可见星级。"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Iterable

import cv2
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image


REFERENCE_SIZE = (1920, 1080)
ASSETS = Path(__file__).with_name("feature_demo_assets")
_FIELD_ZONES = ("on_field", "off_field", "in_hand")
_ZONE_ALIASES = {"bench": "in_hand", "field": "on_field"}
_SHOP_X = (491, 760, 1028, 1297, 1566)
_FRONT_X = (740, 888, 1031, 1175)
_BENCH_X = tuple(439 + 125 * i for i in range(9))
_SHOP_ANCHOR = (1453, 366, 1585, 412)
_FIELD_ANCHOR = (903, 299, 1018, 330)

SEASON2_LAYOUT = {
    "shop": tuple((x / 1920, 0.18) for x in _SHOP_X),
    "on_field": tuple((x / 1920, 0.365) for x in _FRONT_X),
    "off_field": (),
    "in_hand": tuple((x / 1920, 0.844) for x in _BENCH_X),
}


@dataclass(frozen=True)
class SlotPrediction:
    position: int
    name: str | None
    score: float
    margin: float
    stars: int | None
    star_score: float
    visible_star_count: int | None
    price: int | None
    price_score: float
    glyph_score: float
    glyph_margin: float
    portrait_candidate: str | None
    identity_evidence: str | None
    reason: str
    box: tuple[int, int, int, int]


@dataclass(frozen=True)
class ZonePrediction:
    zone: str
    slots: tuple[SlotPrediction, ...]
    available: bool
    reason: str
    elapsed_ms: float


@dataclass(frozen=True)
class _Features:
    labels: tuple[str | int, ...]
    matrix: np.ndarray
    brightness: np.ndarray


@dataclass(frozen=True)
class _Limits:
    size: tuple[int, int]
    pad: tuple[int, int]
    threshold: float
    margin: float


@dataclass(frozen=True)
class _Match:
    accepted: str | int | None = None
    score: float = 0.
    margin: float = 0.
    ranked: tuple[tuple[str | int, float], ...] = ()


@dataclass(frozen=True)
class _RearProjectionRead:
    name: str
    stars: int
    star_score: float
    face: np.ndarray
    star_strip: np.ndarray


_LIMITS = {
    ("shop", "portrait"): _Limits((58, 44), (3, 2), .84, .12),
    ("shop", "name"): _Limits((120, 24), (3, 2), .76, .13),
    ("shop", "price"): _Limits((24, 27), (3, 2), .86, .12),
    ("on_field", "portrait"): _Limits((52, 48), (5, 3), .75, .12),
    ("off_field", "portrait"): _Limits((52, 48), (5, 3), .75, .12),
    ("in_hand", "portrait"): _Limits((52, 48), (4, 3), .78, .12),
    ("shop", "anchor"): _Limits((66, 23), (2, 1), .76, 0.),
    ("on_field", "anchor"): _Limits((69, 20), (2, 2), .73, 0.),
}

# 装备角标覆盖 52×48 场上头像的上方两角。用可见脸部对所有候选身份做小幅平移匹配。
_FACE_LIMITS = _Limits((38, 26), (2, 2), .94, .18)
# 原始后台头像尺寸为 86×72。内部裁剪避开装备角标和边框，这些像素可能在不同角色间一致。后台投影保持视口几何不变。
_REAR_FACE = (14, 18, 72, 67)
_REAR_FACE_SEARCH = (8, 4)


def reference_boxes(zone, positions=None):
    """返回 1920×1080 坐标系中逐槽裁剪范围，动态后台位置由宿主核实可见布局后提供。
    """
    zone = _ZONE_ALIASES.get(zone, zone)
    if zone == "shop":
        return tuple({
            "portrait": (x-63, 79, x+62, 182),
            "name": (x-110, 291, x+71, 321),
            "price": (x+86, 290, x+112, 321),
        } for x in _SHOP_X)
    if zone == "on_field":
        return tuple({
            "portrait": (x-42, 350, x+43, 429),
            "star": (x-36, 429, x+36, 458),
        } for x in _FRONT_X)
    if zone == "in_hand":
        return tuple({
            "portrait": (x-40, 859, x+41, 937),
            "star": (x-36, 937, x+36, 966),
        } for x in _BENCH_X)
    if zone != "off_field" or positions is None:
        return ()
    try:
        points = tuple((float(x), float(y)) for x, y in positions)
    except (TypeError, ValueError, OverflowError):
        return ()
    if (not 5 <= len(points) <= 12
            or any(not (.1 <= x <= .86 and .60 <= y <= .635) for x, y in points)
            or abs((points[0][0] + points[-1][0]) / 2 - .5) > .02
            or max(y for _, y in points) - min(y for _, y in points) > .008
            or any(not .058 <= b[0] - a[0] <= .087 for a, b in zip(points, points[1:]))):
        return ()
    return tuple({
        "portrait": (x-43, y-48, x+43, y+24),
        "star": (x-36, y+24, x+36, y+53),
    } for x, y in ((round(x * 1920), round(y * 1080)) for x, y in points))


def _scaled_box(frame, box):
    height, width = frame.shape[:2]
    return tuple(round(value * actual / base) for value, actual, base in
                 zip(box, (width, height, width, height), REFERENCE_SIZE * 2))


def _normalized_frame(image):
    if isinstance(image, Image.Image):
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        image = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
    if (not isinstance(image, np.ndarray) or image.dtype != np.uint8
            or image.ndim != 3 or image.shape[2] != 3):
        return None
    height, width = image.shape[:2]
    if height < 450 or abs(width / height - 16 / 9) > .025:
        return None
    return image


def _appearance(crop, kind):
    if kind in ("name", "price"):
        minimum = crop.min(axis=2).astype(np.float32)
        saturation = (crop.max(axis=2) - crop.min(axis=2)).astype(np.float32)
        white = np.clip((minimum - 150) / 95, 0., 1.)
        return white * np.clip((65 - saturation) / 50, 0., 1.)
    if kind == "anchor":
        return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return crop


def _sample(frame, box, limits, kind):
    left, top, right, bottom = box
    width, height = limits.size
    dx, dy = limits.pad
    mx = (right - left) * dx / width
    my = (bottom - top) * dy / height
    x0, y0, x1, y1 = _scaled_box(frame, (left-mx, top-my, right+mx, bottom+my))
    crop = frame[max(0, y0):y1, max(0, x0):x1]
    if crop.size == 0:
        return None
    pixels = cv2.resize(crop, (width + 2*dx, height + 2*dy), interpolation=cv2.INTER_AREA)
    return _appearance(pixels, kind)


def _axis_taper(component):
    widths = component.sum(axis=0)
    quarter = max(1, widths.size // 4)
    return (widths[:quarter].mean() + widths[-quarter:].mean()) / (2 * widths.max())


def _star_shape_count(frame, box):
    x0, y0, x1, y1 = _scaled_box(frame, box)
    return _star_shape(frame[y0:y1, x0:x1])


def _star_shape(crop):
    if crop.size == 0:
        return None, 0.
    pixels = cv2.resize(crop, (72, 29), interpolation=cv2.INTER_LINEAR)
    # 金色和蓝色星标最亮的像素都具有三个亮色通道，靠收尖的十字形将星标与头像分开。
    mask = (pixels.min(axis=2) >= 186).astype(np.uint8)
    count, components, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    candidates = []
    for i in range(1, count):
        left, top, width, height, area = stats[i]
        x, y = centroids[i]
        if not (7 <= width <= 16 and 7 <= height <= 15 and 27 <= area <= 100
                and 12 <= x <= 60 and 8 <= y <= 21):
            continue
        component = components[top:top+height, left:left+width] == i
        taper = max(_axis_taper(component), _axis_taper(component.T))
        if taper <= .36:
            candidates.append((float(x), float(y), float(taper)))
    if not 1 <= len(candidates) <= 3:
        return None, 0.
    candidates.sort()
    xs, ys, tapers = zip(*candidates)
    if (abs(sum(xs) / len(xs) - 36) > 6 or max(ys) - min(ys) > 2
            or any(not 13 <= b - a <= 22 for a, b in zip(xs, xs[1:]))):
        return None, 0.
    return len(candidates), 1. - max(tapers)


def _normalized_windows(pixels, size):
    if pixels.ndim == 2:
        pixels = pixels[:, :, np.newaxis]
    width, height = size
    windows = sliding_window_view(pixels, (height, width), axis=(0, 1))
    channels = pixels.shape[2]
    by_channel = windows.reshape(-1, channels, height * width).astype(np.float32, order="C")
    by_channel -= by_channel.mean(axis=2, keepdims=True)
    flat = by_channel.reshape(len(by_channel), -1)
    return flat / np.maximum(np.linalg.norm(flat, axis=1, keepdims=True), 1.e-8)


def _match(query, examples, limits, *, check_brightness=False):
    if query is None or examples is None:
        return _Match()
    # 一次向量运算比较所有候选及其局部平移位置。
    windows = _normalized_windows(query, limits.size)
    scores = (windows @ examples.matrix.T).max(axis=0)
    if check_brightness:
        brightness = query.mean() / examples.brightness
        scores[(brightness < .82) | (brightness > 1.23)] = -1.
    return _rank_matches(examples.labels, scores, limits)


def _rank_matches(labels, scores, limits):
    by_label = {}
    for label, value in zip(labels, scores):
        score = float(np.clip(value, -1., 1.))
        if math.isfinite(score) and score > -1.:
            by_label[label] = max(by_label.get(label, -1.), score)
    ranked = tuple(sorted(by_label.items(), key=lambda result: result[1], reverse=True))
    if not ranked:
        return _Match()
    label, score = ranked[0]
    # 只有实际比较过其他身份时，才记录可靠的候选间距。
    margin = score - ranked[1][1] if len(ranked) > 1 else 0.
    accepted = score >= limits.threshold and margin >= limits.margin
    return _Match(label if accepted else None, score, margin, ranked)


def _visible_face_correlations(query, templates, visible):
    # 从模板与待识别图中遮去同一批像素，再按剩余像素重新归一化，确保光带不参与评分。
    observed = query[visible].T.astype(np.float32)
    observed -= observed.mean(axis=1, keepdims=True)
    models = templates[:, :, visible]
    models -= models.mean(axis=2, keepdims=True)
    norm = np.linalg.norm(observed) * np.linalg.norm(models, axis=(1, 2))
    return np.einsum("ncp,cp->n", models, observed) / np.maximum(norm, 1.e-8)


def _projected_rear_pixels(frame, box, shear, pivot_y, offset=(0, 0)):
    left, top, right, bottom = box
    dx, dy = offset
    return cv2.warpAffine(frame, np.array(((1, shear, left + dx + shear * (top + dy - pivot_y)),
                                           (0, 1, top + dy)), dtype=np.float32),
                          (right - left, bottom - top), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


class FeatureBank:
    """批量预测只读取图像，不发送输入，也不运行 OCR。特征库缺失或损坏时返回无观测。
    无法确认的槽位不给出身份或可用价格，交回既有读取方式。
    """

    def __init__(self, asset_dir=ASSETS):
        self._features, self._star_levels, self._rear_faces = self._load(Path(asset_dir))

    @staticmethod
    def _load(asset_dir):
        try:
            manifest = json.loads((asset_dir / "manifest.json").read_text(encoding="utf-8"))
            if manifest["schema"] != 1 or manifest["season"] != 2:
                return {}, {}, ()
            entries = manifest["examples"]
        except (OSError, UnicodeError, KeyError, TypeError, ValueError):
            return {}, {}, ()
        if not isinstance(entries, list):
            return {}, {}, ()
        features = {}
        star_levels = {}
        rear_faces = []
        reference_geometry = manifest.get("reference_size") == list(REFERENCE_SIZE)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            zone, kind = entry.get("zone"), entry.get("kind")
            file_name = entry.get("file")
            label = entry.get("label")
            if (not isinstance(zone, str) or not isinstance(kind, str)
                    or ((zone, kind) not in _LIMITS and not (zone in _FIELD_ZONES and kind == "star"))
                    or not isinstance(file_name, str) or Path(file_name).name != file_name
                    or not file_name.endswith(".png")):
                continue
            if (kind == "star" and (type(label) is not int or not 1 <= label <= 3)
                    or kind == "price" and (type(label) is not int or not 0 <= label <= 5)
                    or kind not in ("price", "star") and (not isinstance(label, str) or not label)):
                continue
            try:
                with Image.open(asset_dir / file_name) as raw:
                    image = np.asarray(raw.convert("RGB"))
                pixels = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
            except (OSError, ValueError, cv2.error):
                continue
            if kind == "star":
                # 各区域的星级仅由通过形状核验的样本确认。
                if _star_shape(pixels)[0] == label:
                    star_levels.setdefault(zone, set()).add(label)
                continue
            limits = _LIMITS[(zone, kind)]
            template = _appearance(cv2.resize(pixels, limits.size, interpolation=cv2.INTER_AREA), kind)
            if float(np.std(template)) < .015:
                continue
            features.setdefault((zone, kind), []).append((label, template))
            if kind == "portrait" and zone in ("on_field", "off_field"):
                face = template[20:46, 7:45]
                if float(np.std(face)) >= .015:
                    features.setdefault((zone, "face"), []).append((label, face))
            if reference_geometry and kind == "portrait" and zone == "off_field" and pixels.shape[:2] == (72, 86):
                position = entry.get("source_box")
                if (isinstance(position, list) and len(position) == 4
                        and all(type(coordinate) is int for coordinate in position)
                        and position[2] - position[0] == 86 and position[3] - position[1] == 72
                        and 0 <= position[0] < position[2] <= REFERENCE_SIZE[0]
                        and 0 <= position[1] < position[3] <= REFERENCE_SIZE[1]):
                    left, top, right, bottom = _REAR_FACE
                    face = pixels[top:bottom, left:right]
                    if float(np.std(face, axis=(0, 1)).mean()) >= 12:
                        source_x = (position[0] + position[2]) / 2
                        rear_faces.append((label, source_x, np.ascontiguousarray(face)))
        banks = {}
        for key, examples in features.items():
            labels, templates = zip(*examples)
            size = (_FACE_LIMITS if key[1] == "face" else _LIMITS[key]).size
            banks[key] = _Features(labels, np.concatenate([
                _normalized_windows(template, size) for template in templates
            ]), np.array([max(float(template.mean()), 1.e-8) for template in templates]))
        return banks, {zone: frozenset(levels) for zone, levels in star_levels.items()}, tuple(rear_faces)

    def labels(self, zone, kind="portrait"):
        zone = _ZONE_ALIASES.get(zone, zone)
        if kind == "star":
            return self._star_levels.get(zone, frozenset())
        bank = self._features.get((zone, kind))
        return frozenset(bank.labels) if bank is not None else frozenset()

    def _read(self, frame, zone, kind, crop, *, check_brightness=False):
        limits = _LIMITS[(zone, kind)]
        query = _sample(frame, crop, limits, kind)
        return _match(query, self._features.get((zone, kind)), limits,
                      check_brightness=check_brightness)

    def field_face_matches(self, portrait, zone, expected):
        features = self._features.get((zone, "face"))
        if features is None or not expected or not isinstance(portrait, Image.Image):
            return False
        pixels = cv2.cvtColor(np.asarray(portrait.convert("RGB")), cv2.COLOR_RGB2BGR)
        size = _LIMITS[(zone, "portrait")].size
        resized = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
        match = _match(resized[18:48, 5:47], features, _FACE_LIMITS)
        return match.accepted == expected

    def projected_rear_read(self, frame, boxes, expected):
        """在有限的镜头投影变形范围内，复核较弱的后台候选。"""
        from .vision import CurrencyWarsVision

        if not expected or frame is None or frame.shape[:2] != REFERENCE_SIZE[::-1] or not self._rear_faces:
            return None
        x0, y0, x1, y1 = boxes["portrait"]
        center_x, center_y = (x0 + x1) / 2, (y0 + y1) / 2
        left, top, right, bottom = _REAR_FACE
        pad_x, pad_y = _REAR_FACE_SEARCH
        bounds = (x0 + left - pad_x, y0 + top - pad_y,
                  x0 + right + pad_x, y0 + bottom + pad_y)
        projected = {}
        best = {}
        for label, source_x, template in self._rear_faces:
            shears = CurrencyWarsVision._backend_projection_shears(
                (source_x / REFERENCE_SIZE[0], 0.), (center_x / REFERENCE_SIZE[0], 0.))
            for shear in dict.fromkeys(round(value, 2) for value in shears):
                if shear not in projected:
                    projected[shear] = _projected_rear_pixels(frame, bounds, shear, center_y)
                scores = cv2.matchTemplate(projected[shear], template, cv2.TM_CCOEFF_NORMED)
                _, score, _, location = cv2.minMaxLoc(scores)
                if score > best.get(label, (-1., 0., (0, 0)))[0]:
                    best[label] = (score, shear, location)
        match = _rank_matches(best, (row[0] for row in best.values()), _FACE_LIMITS)
        if match.accepted != expected:
            return None
        _, shear, (x, y) = best[expected]
        offset = (x - pad_x, y - pad_y)
        star_strip = _projected_rear_pixels(frame, boxes["star"], shear, center_y, offset)
        stars, score = _star_shape(star_strip)
        if stars not in self.labels("off_field", "star") or score < .64:
            return None
        face = projected[shear][y:y + bottom - top, x:x + right - left]
        return _RearProjectionRead(expected, stars, score, face, star_strip)

    def field_beam_face_matches(self, portrait, expected, occlusion):
        features = self._features.get(("on_field", "face"))
        if features is None or not isinstance(portrait, Image.Image) or not expected:
            return False
        # 只遮去当前帧中已定位的光束。重采样后被局部覆盖的像素也要排除。
        if occlusion.shape != (portrait.height, portrait.width) or occlusion.dtype != np.bool_:
            return False
        size = _LIMITS[("on_field", "portrait")].size
        pixels = cv2.cvtColor(np.asarray(portrait.convert("RGB")), cv2.COLOR_RGB2BGR)
        query = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)[18:48, 5:47]
        visible = cv2.resize(occlusion.astype(np.float32), size,
                             interpolation=cv2.INTER_AREA)[18:48, 5:47] == 0
        width, height = _FACE_LIMITS.size
        templates = features.matrix.reshape(len(features.labels), 3, height, width)
        scores = np.full(len(features.labels), -1.)
        half_scores = np.full(len(features.labels), -1.)
        expected_rows = np.array([label == expected for label in features.labels])
        for y in range(query.shape[0] - height + 1):
            for x in range(query.shape[1] - width + 1):
                window = query[y:y + height, x:x + width]
                mask = visible[y:y + height, x:x + width]
                if (mask.mean() < .57 or
                        min(mask[:13, :19].mean(), mask[:13, 19:].mean(),
                            mask[13:, :19].mean(), mask[13:, 19:].mean()) < .26):
                    continue
                values = _visible_face_correlations(window, templates, mask)
                improved = (values > scores) & expected_rows
                if improved.any():
                    half_scores[improved] = np.minimum(
                        _visible_face_correlations(window[:13], templates[improved, :, :13], mask[:13]),
                        _visible_face_correlations(window[13:], templates[improved, :, 13:], mask[13:]))
                np.maximum(scores, values, out=scores)
        match = _rank_matches(features.labels, scores, _FACE_LIMITS)
        return (match.accepted == expected
                and bool(np.any(expected_rows & (scores >= match.score - 1.e-6) & (half_scores >= .86))))

    def _visible_geometry(self, frame, zone):
        if zone == "shop":
            return self._read(frame, "shop", "anchor", _SHOP_ANCHOR,
                              check_brightness=True).accepted == "visible"
        return self._read(frame, "on_field", "anchor", _FIELD_ANCHOR).accepted == "visible"

    def predict_zone(self, image, zone, *, positions=None, indices: Iterable[int] | None = None):
        """用同一帧读取该排指定槽位。动态后台由宿主传入归一化的横、纵中心点。槽位沿用宿主从零开始的物理顺序。
        """
        started = perf_counter()
        zone = _ZONE_ALIASES.get(zone, zone)

        def result(reason, slots=(), available=False):
            return ZonePrediction(zone, slots, available, reason, (perf_counter() - started) * 1000)

        if zone not in SEASON2_LAYOUT:
            return result("unsupported_zone")
        if len(self.labels(zone)) < 2:
            return result("missing_feature_bank")
        frame = _normalized_frame(image)
        if frame is None:
            return result("unsupported_frame")
        boxes = reference_boxes(zone, positions)
        if not boxes:
            return result("layout_required")
        visible = self._visible_geometry(frame, zone)
        if zone == "in_hand":
            visible = visible or self._visible_geometry(frame, "shop")
        if not visible:
            return result("unconfirmed_zone_layout")
        if indices is None:
            indices = range(len(boxes))
        indices = dict.fromkeys(i for i in indices if type(i) is int and 0 <= i < len(boxes))
        return result("observed", tuple(
            self._slot(frame, zone, i, boxes[i])
            for i in indices
        ), True)

    def predict_board(self, image, *, positions, indices, stop_check, board_controls_confirmed=False):
        """从一张归一化窗口截图读取指定棋盘裁图。"""
        frame = _normalized_frame(image)
        if frame is None or (not board_controls_confirmed and not self._visible_geometry(frame, "on_field")):
            return None
        result = {}
        for zone in _FIELD_ZONES:
            boxes = reference_boxes(zone, positions[zone])
            slots = []
            if len(self.labels(zone)) >= 2:
                for index in sorted(indices[zone]):
                    stop_check()
                    if 0 <= index < len(boxes):
                        slots.append(self._slot(frame, zone, index, boxes[index]))
            result[zone] = tuple(slots)
        return result

    def _shop_identity(self, frame, boxes, portrait):
        if portrait.score < .77:
            return None, _Match(), None, "portrait_unresolved"
        glyph = self._read(frame, "shop", "name", boxes["name"])
        if portrait.accepted is not None:
            if glyph.accepted == portrait.accepted:
                return portrait.accepted, glyph, "portrait_and_glyph", "shop_features"
            if glyph.accepted is not None:
                return None, glyph, None, "shop_glyph_conflict"
            if portrait.score >= .91 and portrait.margin >= .16:
                return portrait.accepted, glyph, "portrait", "shop_portrait_only"
        if (glyph.accepted is not None and glyph.score >= .86 and glyph.margin >= .18
                and any(name == glyph.accepted and score >= .77 and portrait.score - score <= .07
                        for name, score in portrait.ranked[:2])):
            return glyph.accepted, glyph, "glyph_tiebreak", "shop_glyph_tiebreak"
        return None, glyph, None, "shop_identity_ambiguous"

    def _slot(self, frame, zone, index, boxes):
        portrait = self._read(frame, zone, "portrait", boxes["portrait"])
        name, reason, evidence = portrait.accepted, "portrait_unresolved", None
        price = glyph = _Match()
        stars = visible_stars = None
        star_score = 0.
        if zone == "shop":
            name, glyph, evidence, reason = self._shop_identity(frame, boxes, portrait)
            price = self._read(frame, zone, "price", boxes["price"])
            if name is not None and price.accepted is None:
                reason = "shop_price_unresolved"
        elif zone in _FIELD_ZONES and name is not None:
            evidence = "portrait"
            if name != "星神★阿哈":
                visible_stars, star_score = _star_shape_count(frame, boxes["star"])
            if visible_stars is not None and visible_stars in self.labels(zone, "star"):
                stars = visible_stars
            reason = ("unit_features" if stars is not None else
                      "star_level_unvalidated" if visible_stars is not None else "star_unresolved")
        candidate = portrait.ranked[0][0] if portrait.ranked else None
        return SlotPrediction(index, name, portrait.score, portrait.margin, stars, star_score,
                              visible_stars, price.accepted, price.score, glyph.score, glyph.margin,
                              candidate, evidence, reason, _scaled_box(frame, boxes["portrait"]))
