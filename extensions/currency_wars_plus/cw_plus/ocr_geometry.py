"""用原始计数像素核实 OCR 的裁剪边界，不改写 OCR 字符或分数。"""
from __future__ import annotations

import math
import re


_DETAIL_POSITION_LABELS = {"前台", "后台", "前后台", "前台角色", "后台角色", "前台/后台"}


def merge_character_name_rows(rows):
    """仅当同一行的重叠文字一致时合并姓名片段。几何和相同的前后缀都要支持删去重复部分。文字冲突时保留未知，避免把变体合并成基础角色。
    此过程不用模糊匹配补字。
    """
    if not rows:
        return rows
    fragments = []
    try:
        for row in rows:
            points, text, score = row[:3]
            if not isinstance(text, str) or not text:
                continue
            if isinstance(score, bool) or not math.isfinite(float(score)) or not 0 <= float(score) <= 1:
                return []
            score = float(score)
            points = [(float(x), float(y)) for x, y in points]
            if len(points) != 4 or any(not math.isfinite(v) for point in points for v in point):
                return []
            left, right = min(x for x, y in points), max(x for x, y in points)
            top, bottom = min(y for x, y in points), max(y for x, y in points)
            if right <= left or bottom <= top:
                return []
            fragments.append((left, top, right, bottom, text, score))
    except (ValueError, TypeError, IndexError, OverflowError):
        return []
    fragments.sort(key=lambda item: (item[1], item[0]))
    lines = []
    for left, top, right, bottom, text, score in fragments:
        same = next((line for line in reversed(lines)
                     if min(bottom, line[3]) - max(top, line[1])
                        >= .5 * min(bottom-top, line[3]-line[1])
                     and left <= line[2] + max(12, (bottom-top)*1.5)
                     and right >= line[0] - max(12, (bottom-top)*1.5)), None)
        if same is None:
            lines.append([left, top, right, bottom, text, score])
            continue
        if left < same[2]:
            if text == same[4] and abs(left-same[0]) <= 3 and abs(right-same[2]) <= 3:
                same[5] = min(float(same[5]), float(score))
                continue
            overlap = same[2]-left
            width_per_char = (right-left)/len(text)
            estimate = min(len(text), max(1, round(overlap/width_per_char)))
            agreements = [n for n in range(1, min(len(same[4]), len(text))+1)
                          if same[4][-n:] == text[:n] and abs(n-estimate) <= 1]
            if not agreements:
                return []
            text = text[max(agreements):]
        same[2], same[3], same[1] = max(right, same[2]), max(bottom, same[3]), min(top, same[1])
        same[4] += text
        same[5] = min(float(same[5]), float(score))
    return [([[l, t], [r, t], [r, b], [l, b]], text, score)
            for l, t, r, b, text, score in lines]


def foreground_pixels(image, *, kind):
    """保留人口栏的亮字及红字，或金币栏随背景变化的黑/白数字。"""
    image = image.convert('RGB')
    width, height = image.size
    pixels = image.load()
    light_background = False
    if kind in ('coins', 'action_cost'):
        probes = [pixels[x, y] for x in (width // 4, width // 2, 3 * width // 4)
                  for y in (0, height - 1)]
        light_background = sum(min(rgb) >= 150 and max(rgb) - min(rgb) <= 45
                               for rgb in probes) >= 3
    selected = set()
    minimum = 90 if kind == 'action_cost' else 150
    for y in range(height):
        for x in range(width):
            red, green, blue = pixels[x, y]
            if kind == 'population':
                # 未满员时计数会变红；保留原亮字规则，并认证红色字形。
                keep = ((green >= 105 and blue - green <= 45)
                        or (red >= 170 and red - green >= 65 and red - blue >= 45))
            elif light_background:
                keep = max(red, green, blue) <= 110 and max(red, green, blue) - min(red, green, blue) <= 40
            else:
                # 无免费刷新时，次数显示为灰字；仍须与深色背景分离。
                keep = min(red, green, blue) >= minimum and max(red, green, blue) - min(red, green, blue) <= 40
            if keep:
                selected.add((x, y))
    return selected


def _glyph_components(points, size):
    width, height = size
    points = set(points)
    components = []
    while points:
        seed = points.pop()
        component, pending = {seed}, [seed]
        while pending:
            x, y = pending.pop()
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                neighbor = x + dx, y + dy
                if neighbor in points:
                    points.remove(neighbor)
                    component.add(neighbor)
                    pending.append(neighbor)
        left, top = min(x for x, y in component), min(y for x, y in component)
        right, bottom = max(x for x, y in component) + 1, max(y for x, y in component) + 1
        # 金币浅色面板的外部深色背景可能落入裁剪；它跨满高度，不是数字。
        if top == 0 and bottom == height and right - left >= width * .2:
            continue
        if len(component) >= 8 and right - left >= 2 and bottom - top >= max(6, min(10, height * .15)):
            components.append((left, top, right, bottom))
    return sorted(components)


# Yukki：裁剪修复只恢复原始像素，不改写识别字符。
def ground_crop_rows(rows, source_image, *, kind, scale=1):
    """单条贴边 OCR 的几何框可由完整原图字形核实；真正截断仍保留未知。

    RapidOCR 可以返回覆盖全图的识别框，也可能把检测框扩到边界。
    只有每个实际字符均有一份连通字形、同一行且四周有原图余量时，
    才用像素框代替这种宽泛的框。阈值、文本、分数均保持原值。
    多条或非数字 OCR 不做替换，也不从杂乱内容中寻找子串。
    """
    evidence = {'bounds_source': 'ocr', 'reason': 'ocr_geometry_unchanged'}
    if not isinstance(rows, (list, tuple)) or len(rows) != 1:
        return rows, evidence
    try:
        box, text, score = rows[0]
        if not isinstance(text, str) or isinstance(score, bool):
            return rows, evidence
        score = float(score)
        if not math.isfinite(score) or not 0 <= score <= 1:
            return rows, evidence
        normalized = re.sub(r'\s+', '', text).translate(str.maketrans('０１２３４５６７８９／', '0123456789/'))
        pattern = r'(?:[0-9]{1,2})?/[0-9]{1,2}' if kind == 'population' else r'[0-9]{1,3}'
        if not re.fullmatch(pattern, normalized):
            return rows, evidence
        if hasattr(box, 'tolist'):
            box = box.tolist()
        if len(box) != 4 or any(len(point) != 2 or any(isinstance(value, bool) for value in point) for point in box):
            return rows, evidence
        points = [(float(x), float(y)) for x, y in box]
        width, height = source_image.size
        if any(not math.isfinite(x) or not math.isfinite(y) or not 0 <= x <= width * scale
               or not 0 <= y <= height * scale for x, y in points):
            return rows, evidence
        original = (min(x for x, y in points), min(y for x, y in points),
                    max(x for x, y in points), max(y for x, y in points))
        touches = (original[0] <= 1 or original[1] <= 1
                   or original[2] >= width * scale - 1 or original[3] >= height * scale - 1)
        if not touches:
            return rows, evidence
        components = _glyph_components(foreground_pixels(source_image, kind=kind), (width, height))
        evidence.update(ocr_box=list(original), glyph_boxes=[list(part) for part in components[:8]])
        if len(components) != len(normalized):
            evidence['reason'] = 'pixel_character_count_unverified'
            return rows, evidence
        left, top = min(part[0] for part in components), min(part[1] for part in components)
        right, bottom = max(part[2] for part in components), max(part[3] for part in components)
        if left < 2 or top < 2 or right > width - 2 or bottom > height - 2:
            evidence['reason'] = 'actual_ink_at_crop_boundary'
            return rows, evidence
        if any(min(part[3], bottom) - max(part[1], top) < .6 * (bottom - top) for part in components):
            evidence['reason'] = 'pixel_characters_not_on_one_row'
            return rows, evidence
        # 每个原始字形必须落在 OCR 的观测区，不能借用另一处数字解释该框。
        if not (original[0] / scale - 3 <= left and right <= original[2] / scale + 3
                and original[1] / scale - 3 <= top and bottom <= original[3] / scale + 3):
            evidence['reason'] = 'pixel_characters_outside_ocr_box'
            return rows, evidence
        new_box = [[x * scale, y * scale] for x, y in
                   ((left, top), (right, top), (right, bottom), (left, bottom))]
        evidence.update(bounds_source='source_pixels', reason='complete_source_pixel_characters',
                        grounded_box=[left * scale, top * scale, right * scale, bottom * scale])
        return [(new_box, text, score)], evidence
    except (TypeError, ValueError, IndexError, OverflowError, AttributeError):
        return rows, evidence


def _title_with_overlapping_position_icon(rows):
    """精确的独立站位标签和小图标发生裁切时，从局部几何恢复一条标题。"""
    if not isinstance(rows, (list, tuple)) or len(rows) != 3:
        return []
    parts = [merge_character_name_rows([row]) for row in rows]
    if not all(parts):
        return []
    icons, labels, titles = [], [], []
    for (row,) in parts:
        text = re.sub(r"\s+", "", row[1])
        if text == "日":
            icons.append(row)
        elif text in _DETAIL_POSITION_LABELS:
            labels.append(row)
        else:
            titles.append(row)
    if not len(icons) == len(labels) == len(titles) == 1:
        return []

    def bounds(row):
        (left, top), _, (right, bottom), _ = row[0]
        return left, top, right, bottom

    icon_left, icon_top, icon_right, icon_bottom = bounds(icons[0])
    label_left, label_top, label_right, label_bottom = bounds(labels[0])
    title_left, title_top, title_right, title_bottom = bounds(titles[0])
    icon_width = icon_right - icon_left
    label_height = label_bottom - label_top
    if (0 <= label_top - title_bottom <= title_bottom - title_top
            and title_left <= icon_left < label_left < icon_right <= title_right
            and label_right > icon_right
            and 0 < icon_right - label_left <= .25 * icon_width
            and label_top <= icon_top < icon_bottom <= label_bottom
            and icon_width <= label_height and icon_bottom - icon_top <= .85 * label_height):
        return titles
    return []


def detail_name_rows(rows):
    """排除详情标题下方的站位角标，同时保留姓名噪声供严格解析。角标图标有时会被读成类似“日前台”的字形。
    仅当它位于标题正下方、单独一行、尺寸更小且横向对齐时，可去掉这个前缀。其他下方文字和同一行的冲突仍交给严格的白名单姓名解析器。
    """
    merged = merge_character_name_rows(rows)
    if not merged:
        return _title_with_overlapping_position_icon(rows) or merged

    def label_kind(row):
        text = re.sub(r"\s+", "", row[1])
        if text in _DETAIL_POSITION_LABELS:
            return "plain"
        # 底部被裁切的角标可能读成“前后全”。
        # 只有第二行的大小和位置都满足小角标的对齐条件时，才继续处理。
        if text == "前后全":
            return "noisy_badge"
        if text[:1] in {"日", "口", "目", "曰", "田", "□"} and text[1:] in _DETAIL_POSITION_LABELS:
            return "icon"
        return None

    names = [row for row in merged if label_kind(row) is None]
    if not names:
        return []
    name_left = min(min(point[0] for point in row[0]) for row in names)
    name_right = max(max(point[0] for point in row[0]) for row in names)
    name_bottom = max(max(point[1] for point in row[0]) for row in names)
    name_height = max(max(point[1] for point in row[0]) - min(point[1] for point in row[0])
                      for row in names)
    result = []
    for row in merged:
        kind = label_kind(row)
        left, right = min(point[0] for point in row[0]), max(point[0] for point in row[0])
        top, bottom = min(point[1] for point in row[0]), max(point[1] for point in row[0])
        below = top >= name_bottom
        if kind == "plain" and below:
            continue  # 沿用原来的精确标签判断。
        if (kind in {"icon", "noisy_badge"} and below and top - name_bottom <= name_height
                and bottom - top <= .85 * name_height
                and min(right, name_right) > max(left, name_left)):
            continue
        result.append(row)
    return result
