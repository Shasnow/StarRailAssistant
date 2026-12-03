# Yukki/ssyb：本季新增事件仍使用稳定的规范名称，供界面分派和跨运行收据关联。
"""特殊事件注册，以及赛季事件共用的文本和几何识别。"""
from __future__ import annotations
from dataclasses import dataclass
import math
import re
from SRACore.operators.model import Box


@dataclass(frozen=True)
class _SpecialEvent:
    title: str
    handler_name: str
    persists_receipt: bool = False
    preparation_action: bool = False


# 沿用原分派顺序及存档中使用的规范名称。
SPECIAL_EVENT_REGISTRY = {
    "领航员": _SpecialEvent("选择伙伴", "handle_choose_partner"),
    "盛会之星": _SpecialEvent("盛会之星", "handle_the_planet_of_festivities"),
    "命运圣杯": _SpecialEvent("祈愿试炼", "handle_wish_trial"),
    "头号玩家": _SpecialEvent("我来当策划", "handle_silver_wolf_lv999"),
    "机心巧匠": _SpecialEvent("机心巧匠", "handle_clara_modification"),
    "开拓银轨": _SpecialEvent("开拓商店", "handle_trailblaze_store", persists_receipt=True),
    "奇兽花园": _SpecialEvent("奇兽花园", "handle_beast_garden", persists_receipt=True),
    "梦境交织": _SpecialEvent("梦境交织", "handle_dream_interference", persists_receipt=True),
    "巡海游侠": _SpecialEvent("巡海游侠", "handle_galaxy_ranger", persists_receipt=True),
    "从师": _SpecialEvent("从师", "handle_mentor", persists_receipt=True),
    "黑市主理人": _SpecialEvent("黑市主理人", "handle_black_market_manager", persists_receipt=True),
    "双龙吟": _SpecialEvent("双龙吟", "handle_double_dragon", persists_receipt=True),
    "苍龙濯世": _SpecialEvent("苍龙濯世", "handle_world_cleansing_dragon", persists_receipt=True),
    # battle() 中的整备动作索引与此顺序一一对应。
    "幕后茶歇": _SpecialEvent("幕后茶歇", "handle_tea_break", persists_receipt=True, preparation_action=True),
    "选择主角": _SpecialEvent("选择主角", "handle_protagonist_selection", persists_receipt=True, preparation_action=True),
}

SEASON_EVENT_NAMES = frozenset(name for name, event in SPECIAL_EVENT_REGISTRY.items()
                               if event.persists_receipt)
PREPARATION_EVENT_NAMES = tuple(name for name, event in SPECIAL_EVENT_REGISTRY.items()
                                if event.preparation_action)
PREPARATION_ACTIONS = ("出战", "跳过", *PREPARATION_EVENT_NAMES)
PREPARATION_ACTION_ROI = (.90, .65, .98, .75)


SEASON_PROBE_ROIS = ((.32, .03, .70, .13), (.68, .54, .89, .64),
                     (.36, .84, .65, .90))


def bind_special_events(task):
    return {name: (event.title, getattr(task, event.handler_name))
            for name, event in SPECIAL_EVENT_REGISTRY.items()}


def normalized_label(text):
    return re.sub(r"[\s·•。！!…]", "", str(text))


def rows_to_boxes(rows, origin, size, *, confidence=.9):
    """OCR 位置越界或几何无效时拒绝点击。"""
    result = []
    for row in rows or ():
        try:
            points, text, score = row[:3]
            if not isinstance(text, str) or not text.strip() or isinstance(score, bool):
                continue
            if not math.isfinite(float(score)) or float(score) <= confidence:
                continue
            points = [(float(x), float(y)) for x, y in points]
            if len(points) != 4 or any(not math.isfinite(x) or not math.isfinite(y)
                    or not 0 <= x <= size[0] or not 0 <= y <= size[1] for x, y in points):
                continue
            left, right = min(x for x, _ in points), max(x for x, _ in points)
            top, bottom = min(y for _, y in points), max(y for _, y in points)
            if right <= left or bottom <= top:
                continue
            result.append(Box(round(left + origin[0]), round(top + origin[1]),
                              round(right - left), round(bottom - top), source=text.strip()))
        except (ValueError, TypeError, IndexError, OverflowError):
            continue
    return result


def unique_label_box(boxes, labels):
    wanted = {normalized_label(label) for label in labels}
    matches = [box for box in boxes if normalized_label(box.source) in wanted]
    return matches[0] if len(matches) == 1 else None
