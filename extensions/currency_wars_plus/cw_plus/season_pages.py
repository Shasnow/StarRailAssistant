# Yukki/ssyb：茶歇与主角各自维护输入证据，普通整备仍由原流程所有。
"""共用的事件分派和 OCR 服务，茶歇与主角流程各自独立。现有调用方继续使用 SeasonPageMixin 及原方法名。
普通启动、购物、整备、战斗和角色详情保留原执行路径。
"""
from __future__ import annotations
import math
import json
import re
import time
from loguru import logger
from SRACore.operators.model import Box
from SRACore.util.errors import ThreadStoppedError
from .images import CWIMG
from .legacy_events import LegacyEventMixin
from .logic import SlotState, parse_character_name, parse_shop_level
from .paths import RESOURCE_ROOT
from .policy import parse_preparation_round
from .ocr_geometry import merge_character_name_rows, detail_name_rows
from .season_common import (PREPARATION_ACTION_ROI, PREPARATION_ACTIONS, PREPARATION_EVENT_NAMES,
    SEASON_EVENT_NAMES, SEASON_PROBE_ROIS, SPECIAL_EVENT_REGISTRY, normalized_label, rows_to_boxes,
    unique_label_box)
from .tea_break import (TeaBreakMixin, TeaPreparationPreview, TeaHealingMenu, tea_healing_action,
    TEA_HEALING_CARD_ROI, TEA_ACTION_IDENTITY, TEA_HEAL_IDENTITY, TEA_MENU_ROI,
    TEA_MENU_ROUND_ROI, TEA_SELECTED_ROI, TEA_PREVIEW_RETURN_ROI, TEA_PREVIEW_ROUND_ROI,
    TEA_PREVIEW_LEVEL_ROI, TEA_PANEL_LEVEL_ROI)
from .tea_recovery import TeaRecoveryMixin
from .protagonist_selection import PROTAGONIST_RETURN_ROI, ProtagonistSelectionMixin, spotlight_names
from .unicode_templates import load_template
from .shop_overlay import shop_character_detail_present
from .supply_choice import supply_geometry_supported, unknown_supply_modal_visible


PREPARATION_LEFT_HEADER_ROI = (.125, .042, .215, .125)
CARD_PANEL_COLLAPSE_ROI = (.21, .46, .30, .53)
CARD_PANEL_CONFIRM_ROI = (.67, .46, .885, .59)
PREPARATION_LEVEL_ROI = (.115, .780, .195, .905)
DREAM_SELECTION_PROMPT = re.compile(r"请选择[2２两]名共舞的角色")
COUNTED_SKIP_ACTION = re.compile(r"跳过[(（](\d{1,2})[/／](\d{1,2})[)）]")


class SeasonPageMixin(TeaRecoveryMixin, TeaBreakMixin, ProtagonistSelectionMixin, LegacyEventMixin):
    """提供共用分派、其余赛季事件及角色详情操作。"""

    def detect_special_event(self, frame=None, *, include_season=True) -> str:
        """同帧检测专用控件和旧事件标题；茶歇/主角不能由标题回退授权。

        include_season 仅控制前置专用控件探测。奇兽花园等仍保留中央
        精确标题路径，避免其真实模态透传到底层准备按钮。
        """
        if frame is None:
            frame = self._capture_page_frame()
        if frame is not None and include_season:
            season_event = self._season_overlay_name(frame, full_scan=True)
            if season_event:
                return season_event
        if frame is None:
            result = self.operator.ocr(from_x=0.49, from_y=0.038, to_x=0.60, to_y=0.11)
            labels = {re.sub(r"[^\u4e00-\u9fff]", "", row[1])
                      for row in merge_character_name_rows(result) or ()}
        else:
            try:
                # 联合识别已包含标题；同帧不再单独 OCR 一遍旧标题区。
                labels = self._season_title_labels(frame)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.debug(f"[事件标题] 同帧读取未确认：{type(error).__name__}")
                return ""
        if not labels:
            return ""
        matched = []
        for event, (title, handler) in self.special_events.items():
            # 未打开的整备节点也会显示这些名称。已打开的面板还须满足 _season_overlay_name 检查的独立控件。
            if event in PREPARATION_EVENT_NAMES:
                continue
            if title in labels:
                matched.append(event)
        return matched[0] if len(matched) == 1 else ""

    def handle_special_event(self):
        with self._pause_formation_for_auxiliary():
            return self._handle_special_event_impl()

    def _locate_move_selection_event(self, deadline):
        """用两张新帧确认角色选择面板已经打开，不发送输入。"""
        self._check_stop()
        first_deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT, deadline)
        if time.monotonic() >= first_deadline:
            return None
        first_frame = self._capture_page_frame()
        first = self._observe_selection_return(first_frame)
        phase, event = first
        # 整备节点和赛季面板各自拥有输入收据。
        if (phase != "selection_event" or event not in self.special_events
                or event in SEASON_EVENT_NAMES or time.monotonic() >= first_deadline):
            return None
        # 已识别的标题允许再独立读取一次。两次读取都受调用方的整备和导航时限约束。
        second_deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT, deadline)
        self.operator.sleep(min(.3, max(0, second_deadline - time.monotonic())))
        self._check_stop()
        if time.monotonic() >= second_deadline:
            return None
        current_frame = self._capture_page_frame()
        current = self._observe_selection_return(current_frame)
        if (time.monotonic() < second_deadline
                and self._stable_runtime_successor(first, first_frame, current, current_frame)):
            return current, current_frame
        return None

    def _expand_preparation_event(self, frame, panel):
        deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT)
        if self._observe_selection_return(frame)[0] != "preparation":
            raise RuntimeError("展开选项前未确认前台备战棋盘")
        fresh = self._capture_page_frame()
        current = self._collapsed_preparation_event(fresh)
        if (fresh is frame or current is None or current[:2] != panel[:2]
                or max(abs(a - b) for a, b in zip(current[2].center, panel[2].center)) > 12
                or self._observe_selection_return(fresh)[0] != "preparation"):
            raise RuntimeError("左上事件选项已变化，重新定位后再展开")
        self._check_page_navigation_deadline(deadline)
        logger.info(f"[备战事件] {current[0]} {current[1][0]}-{current[1][1]}，展开左上选项")
        if not self.operator.click_box(current[2], after_sleep=.4):
            raise RuntimeError("未能展开左上事件选项")

        deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT)
        previous = previous_frame = None
        while time.monotonic() < deadline:
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            observed = self._observe_selection_return(frame)
            if (observed[0] in {"selection_event", "equipment_choice"}
                    and previous is not None and frame is not previous_frame
                    and self._same_runtime_page(previous, observed)):
                self._check_page_navigation_deadline(deadline)
                return observed, frame
            previous, previous_frame = observed, frame
            self.operator.sleep(min(.25, max(0, deadline - time.monotonic())))
        raise RuntimeError("左上选项已展开，仍未确认前台事件内容")

    def _handle_special_event_impl(self):
        """使用有界且可中断的循环处理连锁事件。"""
        for completed in range(8):
            self._check_stop()
            frame = self._capture_page_frame()
            captured_at = time.monotonic()
            event = self.detect_special_event(frame)
            if event:
                logger.info(f"检测到特殊事件：{event}")
                handled = self.special_events[event][1]()
            else:
                panel = self._collapsed_preparation_event(frame)
                if panel is None:
                    if self._preparation_expand_box(frame) is not None:
                        raise RuntimeError("左上选项仍折叠，尚未读清事件回合")
                    return completed > 0, frame, captured_at
                observed, frame = self._expand_preparation_event(frame, panel)
                handled = self._handle_page_overlay(observed,
                    self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS), confirmed_frame=frame)
            if not handled:
                raise RuntimeError("特殊事件处理失败")
            self._coin_action_costs.clear()
            self._equipment_dirty = True
            self._invalidate_level()
        raise RuntimeError("特殊事件连续处理达到上限")

    def _season_frame_cache(self, frame):
        # 离场核对可能回看这两张截图。最多缓存此帧对，以对象身份区分帧，保证新帧有各自的 OCR。
        if frame is None:
            return {}
        if getattr(self, "_season_cached_frame", None) is not frame:
            previous_frame, previous_boxes = getattr(self, "_season_previous_cache", (None, None))
            self._season_previous_cache = (getattr(self, "_season_cached_frame", None),
                                           getattr(self, "_season_cached_boxes", None))
            self._season_cached_frame = frame
            self._season_cached_boxes = previous_boxes if frame is previous_frame else {}
        return self._season_cached_boxes

    def _season_boxes(self, frame, roi=(.05, .05, .95, .95)):
        self._check_stop()
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return []
        roi = tuple(roi)
        width, height = frame.size
        crop = tuple(round(value * (width if i % 2 == 0 else height))
                     for i, value in enumerate(roi))
        cache = self._season_frame_cache(frame)
        if crop in cache:
            return list(cache[crop])
        try:
            image = frame.crop(crop)
            protagonist_return = roi == PROTAGONIST_RETURN_ROI
            rows = self._vision._engine_ocr(image, minimum_confidence=.5 if protagonist_return else .9)
            self._check_stop()
            boxes = rows_to_boxes(rows, crop[:2], image.size)
            if protagonist_return:
                # 预览的弱标记检测复用同一组 OCR 行。只有上方严格认证的文字框可提供返回控件。
                cache['protagonist_return_rows'] = rows, image.size
            cache[crop] = tuple(boxes)
            return boxes
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception:
            self._check_stop()
            return []

    def _season_probe_boxes(self, frame):
        """同帧三个小区域拼为一次 OCR，再严格还原各区域的坐标。"""
        self._check_stop()
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return []
        cache = self._season_frame_cache(frame)
        if "probe" in cache:
            return list(cache["probe"])
        from PIL import Image
        regions = []
        for roi in SEASON_PROBE_ROIS:
            bounds = tuple(round(value * (frame.width if i % 2 == 0 else frame.height))
                           for i, value in enumerate(roi))
            regions.append((bounds, frame.crop(bounds).convert("RGB")))
        padding = 12
        canvas = Image.new("RGB", (max(image.width for _, image in regions) + 2 * padding,
            sum(image.height for _, image in regions) + padding * (len(regions) + 1)))
        offsets, y = [], padding
        for bounds, image in regions:
            canvas.paste(image, (padding, y))
            offsets.append((bounds, image.size, y))
            y += image.height + padding
        rows = self._vision._engine_ocr(canvas, minimum_confidence=.9)
        self._check_stop()
        boxes = rows_to_boxes(rows, (0, 0), canvas.size)
        restored = []
        for bounds, (width, height), y in offsets:
            for box in boxes:
                # 跨越拼接边界的 OCR 框不能贡献页面或点击证据。
                if (padding <= box.left and box.left + box.width <= padding + width
                        and y <= box.top and box.top + box.height <= y + height):
                    restored.append(Box(box.left - padding + bounds[0], box.top - y + bounds[1],
                                        box.width, box.height, source=box.source))
        cache["probe"] = tuple(restored)
        return restored

    def _season_preparation_action(self, frame):
        left, top, _, bottom = PREPARATION_ACTION_ROI
        boxes = self._season_boxes(frame, (left, top, .995, bottom))
        for index, box in enumerate(boxes):
            count = COUNTED_SKIP_ACTION.fullmatch(normalized_label(box.source))
            if count is not None and 0 < int(count[1]) <= int(count[2]):
                action = Box(box.left, box.top, box.width, box.height, source="跳过")
                action.text = normalized_label(box.source).translate(str.maketrans("（）／", "()/"))
                boxes[index] = action
        return unique_label_box(boxes, PREPARATION_ACTIONS)

    def _preparation_expand_box(self, frame):
        """在左上同一个棋盘控件中查找标签和向下的箭头。"""
        self._check_stop()
        if frame is None or frame.size != (self.operator.window_context.width,
                                           self.operator.window_context.height):
            return None
        cache = self._season_frame_cache(frame)
        if "preparation_expand" in cache:
            return next(iter(cache["preparation_expand"]), None)

        import cv2
        import numpy as np
        left, top = round(.245 * frame.width), round(.043 * frame.height)
        right, bottom = round(.345 * frame.width), round(.112 * frame.height)
        search = frame.crop((left, top, right, bottom)).convert("L")
        pattern = load_template(RESOURCE_ROOT / "preparation_event_expand.png", mode="L",
                                scale=min(frame.width / 1920, frame.height / 1080))
        box = None
        if pattern.width <= search.width and pattern.height <= search.height:
            scores = cv2.matchTemplate(np.asarray(search), np.asarray(pattern), cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score >= .90:
                box = Box(left + x, top + y, pattern.width, pattern.height, source="展开")
        if box is None:
            # OCR 裁图应排除文字下方的箭头。
            box = unique_label_box(self._season_boxes(frame, (.245, .048, .345, .084)), ("展开",))
        self._check_stop()
        cache["preparation_expand"] = (box,) if box is not None else ()
        return box

    def _preparation_header(self, frame, roi, titles):
        if frame is None:
            return None
        boxes = self._season_boxes(frame, roi)
        title = unique_label_box(boxes, titles)
        rounds = [(box, stage) for box in boxes
                  if (stage := parse_preparation_round(box.source)) is not None]
        if title is None or len(rounds) != 1:
            return None
        label, stage = rounds[0]
        if title.center[1] >= label.top or abs(title.center[0] - label.center[0]) > .025 * frame.width:
            return None
        return normalized_label(title.source), stage, title

    def _preparation_event_panel(self, frame):
        """单独读取事件面板标题，普通棋盘的回合另行读取。"""
        header = self._preparation_header(frame, PREPARATION_LEFT_HEADER_ROI, ("备战阶段", "幕后茶歇", "首领节点"))
        if header is None:
            return None
        name, stage, title = header
        expand = self._preparation_expand_box(frame)
        if expand is not None and abs(expand.center[1] - title.center[1]) > .035 * frame.height:
            expand = None
        return name, stage, expand

    def _card_panel_controls(self, frame):
        if self._preparation_expand_box(frame) is not None:
            return True
        if any(normalized_label(box.source) == "收起"
               for box in self._season_boxes(frame, CARD_PANEL_COLLAPSE_ROI)):
            return True
        labels = (normalized_label(box.source) for box in self._season_boxes(frame, CARD_PANEL_CONFIRM_ROI))
        return any(label in {"确认选择", "请选择奇美拉"} or DREAM_SELECTION_PROMPT.fullmatch(label)
                   for label in labels)

    def _card_event_preparation_board(self, frame):
        """调用方确认是整备页后，读取回合、等级和操作按钮。"""
        if frame is None or self._card_panel_controls(frame):
            return None
        button = self._season_preparation_action(frame)
        if button is None or (action := normalized_label(button.source)) not in {"出战", "跳过"}:
            return None
        header = self._preparation_header(frame, TEA_PREVIEW_ROUND_ROI, ("备战阶段",))
        left_panel = self._preparation_event_panel(frame)
        if left_panel is not None and (left_panel[0] != "备战阶段" or left_panel[2] is not None):
            return None
        if header is None and left_panel is None:
            return None
        stage = header[1] if header is not None else left_panel[1]
        if left_panel is not None and left_panel[1] != stage:
            return None
        for roi in (PREPARATION_LEVEL_ROI, TEA_PANEL_LEVEL_ROI):
            levels = [int(match[1]) for box in self._season_boxes(frame, roi)
                      if (match := re.fullmatch(r'LV[.:]?([1-9][0-9]?)', normalized_label(box.source), re.I))]
            if levels:
                return (stage, levels[0], action) if len(levels) == 1 and levels[0] <= 20 else None
        return None

    def _collapsed_preparation_event(self, frame):
        panel = self._preparation_event_panel(frame)
        return panel if panel is not None and panel[2] is not None else None

    def _season_title_labels(self, frame):
        # 合并区域可能同时读到流程节点标签。只有原中央事件标题区域可授权使用旧版标题兜底。
        if frame is None:
            return set()
        probe = self._season_probe_boxes(frame)
        boxes = [box for box in probe
                 if (.49 * frame.width <= box.left
                     and box.left + box.width <= .60 * frame.width
                     and .038 * frame.height <= box.top
                     and box.top + box.height <= .11 * frame.height)]
        rows = [([[b.left, b.top], [b.left+b.width, b.top],
                  [b.left+b.width, b.top+b.height], [b.left, b.top+b.height]], b.source, 1.0)
                for b in boxes]
        # 置信度和区域几何已校验。先拼合每行再去标点，然后与已知事件标题精确比较。
        labels = {re.sub(r"[^\u4e00-\u9fff]", "", row[1])
                  for row in merge_character_name_rows(rows) or ()}
        # “我来当（？）策划”的标点使标题超过旧版标题区的宽度。
        # 仅在更宽的标题带中匹配这个精确标题。
        silver_wolf_title = SPECIAL_EVENT_REGISTRY["头号玩家"].title
        for box in probe:
            if (.46 * frame.width <= box.left < box.left + box.width <= .63 * frame.width
                    and .04 * frame.height <= box.top < box.top + box.height <= .103 * frame.height
                    and re.sub(r"[^\u4e00-\u9fff]", "", box.source) == silver_wolf_title):
                labels.add(silver_wolf_title)
        return labels

    def _season_confirm_box(self, frame):
        if frame is None:
            return None
        from tasks.img import IMG
        titles = self._season_title_labels(frame)
        if SPECIAL_EVENT_REGISTRY["头号玩家"].title in titles:
            return unique_label_box(self._season_boxes(frame, (.68, .52, .89, .60)),
                                    ("确认选择", "确认更换"))
        if SPECIAL_EVENT_REGISTRY["机心巧匠"].title in titles:
            return unique_label_box(self._season_boxes(frame, (.68, .50, .89, .59)), ("确认选择",))
        box = unique_label_box(self._season_boxes(frame, (.32, .72, .89, .94)),
                               ("确认", "确认选择", "确认主角", "确认选择主角", "确定"))
        return box if box is not None else self._locate_page_template(IMG.ENSURE2, frame)

    def _season_overlay_name(self, frame, *, full_scan=False):
        # 右侧整备操作按钮在此区域之外。只看到它的标签不能判为已打开的事件或选择框。
        boxes = self._season_probe_boxes(frame)
        labels = {normalized_label(box.source) for box in boxes}
        titles = self._season_title_labels(frame)
        labels.update(titles)
        if full_scan and not (titles & SEASON_EVENT_NAMES.difference(PREPARATION_EVENT_NAMES)):
            # 分类器下方的 detect_special_event 直接处理这一帧的精确标题。
            # 重复做广域 OCR 无法增强该标题的授权，未知标题继续走原兜底。
            # 导航恢复、待确认事件或可见确认弹窗才需要宽范围兜底。
            # 常规商店循环只执行小区域联合识别。
            protagonist_controls = ({"选择主角", "主角光环", "选择一个角色获得主角光环"} & labels
                                    and {"确认", "确认选择", "确认主角", "确认选择主角"} & labels)
            if ("享用茶歇" not in labels and not protagonist_controls
                    and self._collapsed_preparation_event(frame) is None):
                labels.update(normalized_label(box.source) for box in
                              self._season_boxes(frame, (.08, .03, .89, .90)))
        if "享用茶歇" in labels:
            return "幕后茶歇"
        if "选择一个角色获得主角光环" in labels:
            if self._protagonist_read_frame(frame)['matched']:
                return "选择主角"
        if ("选择主角" in labels or "主角光环" in labels) and any(
                label in labels for label in ("确认", "确认选择", "确认主角", "确认选择主角")):
            return "选择主角"
        return ""

    @staticmethod
    def _same_tea_entry_board(first, second):
        return (first is not None and second is not None and first[:2] == second[:2]
                and normalized_label(first[2].source) == normalized_label(second[2].source)
                and max(abs(a-b) for a, b in zip(first[2].center, second[2].center)) <= 12)

    def _foreground_tea_entry_board(self, frame):
        board = self._tea_entry_board(frame)
        if board is not None and self._observe_selection_return(frame, full_navigation=False)[0] == "preparation":
            return board
        return None

    def _read_tea_preparation_pair(self, *, capture_first=None):
        """确认事件棋盘时只读当前画面，不触碰商店或使用缓存回合。"""
        first_frame = self._capture_page_frame() if capture_first is None else capture_first()
        first = self._foreground_tea_entry_board(first_frame)
        if first is None:
            return None
        self._check_stop()
        frame = self._capture_page_frame()
        second = self._foreground_tea_entry_board(frame)
        if frame is first_frame or not self._same_tea_entry_board(first, second):
            raise RuntimeError("茶歇棋盘的回合、等级或入口发生变化，重新定位当前页面")
        self._check_stop()
        self._record_tea_preparation(second)
        return frame, second

    def _record_tea_preparation(self, board):
        stage, level, _ = board
        self._preparation_round, self._level_cache = stage, level
        self._preparation_round_context = (self._cycle_number, self._last_completed_battle_id,
                                           self._preparation_departure_confirmed)
        if self._session_context_tracking and not self._record_checkpoint(observed_round=stage, observed_level=level):
            raise RuntimeError("茶歇棋盘回合与等级无法保存，保留现场")

    def _check_tea_entry_actions(self):
        blocker = self._preparation_hard_blocker(skip_reward=True)
        if (blocker or self._purchase_pending_names or self._pending_battle_id
                or self._equipment_batch_running or self._supply_unknown_pending is not None
                or self._bench_full_sale_receipt is not None or self._season_event_receipt is not None
                or self._last_selection_sent):
            raise RuntimeError(f"茶歇棋盘仍有待确认操作：{blocker or 'pending_action'}")

    def _wait_preparation_action(self, *, allowed=PREPARATION_ACTIONS, timeout=None):
        self._preparation_action_frame = None
        expected = getattr(self, "_expected_tea_preparation", None)
        if expected is not None:
            # 此事件跳过普通整备动作。如果页面变了，也不能改执行实际出战、跳过或其他事件。
            deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT if timeout is None else timeout)
            previous_frame, previous_board = expected
            frame = self._capture_page_frame()
            board = self._foreground_tea_entry_board(frame)
            if ("幕后茶歇" in allowed and frame is not previous_frame
                    and self._same_tea_entry_board(previous_board, board)):
                self._check_tea_entry_actions()
                self._check_page_navigation_deadline(deadline)
                return PREPARATION_ACTIONS.index("幕后茶歇"), board[2]
            raise RuntimeError("茶歇入口已变化，重新定位后再处理")
        deadline = self._page_navigation_limit(
            self.BATTLE_BUTTON_TIMEOUT if timeout is None else timeout)
        tea_deadline = self._page_navigation_limit(self.PAGE_LOCATE_TIMEOUT) if timeout is None else deadline
        previous = previous_frame = previous_board = None
        for _ in range(40):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            # 弹窗后方露出的整备操作按钮不可点击。
            phase, _ = self._observe_page_frame(frame, full_navigation=False)
            box = (self._season_preparation_action(frame)
                   if phase == "preparation" and self._preparation_action_uncovered(frame) else None)
            label = normalized_label(box.source) if box is not None else ""
            current = (label, box.center, box.text if label == "跳过" else label) if label in allowed else None
            board = self._foreground_tea_entry_board(frame) if current is not None and label == "幕后茶歇" else None
            if board is not None:
                deadline = tea_deadline  # 茶歇入口的回合和等级还须经过第二次 OCR 核对。
            if (current is not None and previous is not None and frame is not previous_frame
                    and current[0] == previous[0] and current[2] == previous[2]
                    and max(abs(a-b) for a, b in zip(current[1], previous[1])) <= 12
                    and (label != "幕后茶歇" or self._same_tea_entry_board(previous_board, board))):
                if label == "幕后茶歇":
                    self._check_tea_entry_actions()
                    self._record_tea_preparation(board)
                    self._check_page_navigation_deadline(deadline)
                    return PREPARATION_ACTIONS.index(label), board[2]
                self._preparation_action_frame = frame
                return PREPARATION_ACTIONS.index(label), box
            previous, previous_frame, previous_board = current, frame, board
            if time.monotonic() >= deadline:
                break
            self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
        return -1, None

    @staticmethod
    def _preparation_action_uncovered(frame):
        return (frame is not None and not shop_character_detail_present(frame)
                and not (supply_geometry_supported(frame) and unknown_supply_modal_visible(frame)))

    def _reconfirm_preparation_battle_action(self, previous_box):
        """在无输入的阵容门槛检查后，用第三张截图重新认证操作按钮。"""
        prior = getattr(self, "_preparation_action_frame", None)
        self._preparation_action_frame = None
        if prior is None:
            return None
        deadline = self._page_navigation_limit(self.BATTLE_BUTTON_TIMEOUT)
        frame = self._capture_page_frame()
        if (frame is None or frame is prior or not self._preparation_action_uncovered(frame)
                or self._observe_page_frame(frame, full_navigation=False)[0] != "preparation"):
            return None
        action = self._season_preparation_action(frame)
        self._check_stop()
        if (action is None or normalized_label(action.source) != "出战"
                or max(abs(a - b) for a, b in zip(previous_box.center, action.center)) > 12
                or time.monotonic() >= deadline):
            return None
        return action

    def _save_season_input(self, event, step, target, *, observed_round=None, **details):
        old = getattr(self, "_season_event_receipt", None)
        retained = {key: old[key] for key in ("choices", "rejected", "confirm_attempts")
                    if old is not None and old["event"] == event and key in old}
        retained.update(details)
        self._season_event_receipt = dict(event=event, step=step, target=target,
                                         input_attempted=True, confirmed=False, **retained)
        changes = dict(pending_actions=["season_event:" + event + ":" + step])
        if observed_round is not None:
            changes["observed_round"] = observed_round
        if not self._record_checkpoint(**changes):
            raise RuntimeError("新版事件输入前无法保存收据，保留现场")
        if observed_round is not None:
            self._preparation_round = observed_round

    def _complete_season_event(self):
        old = self._season_event_receipt
        self._season_event_receipt = None
        if not self._record_checkpoint(pending_actions=[]):
            self._season_event_receipt = old
            raise RuntimeError("新版事件退场收据无法保存，停止后续输入")
        return True

    def _card_event_returned_to_board(self, previous_frame, frame, deadline):
        if frame is None or previous_frame is None or frame is previous_frame:
            return False
        frames = (previous_frame, frame)
        if any(self._preparation_event_panel(image) is not None for image in frames):
            # 普通棋盘可能仍有面板左侧的回合标题，两张截图须独立确认为同一普通棋盘。
            boards, centers = [], []
            for image in frames:
                self._check_page_navigation_deadline(deadline)
                board = self._card_event_preparation_board(image)
                if board is None:
                    return False
                action = self._season_preparation_action(image)
                if action is None:
                    return False
                boards.append(board)
                centers.append(action.center)
            departed = boards[0] == boards[1] and max(abs(a - b) for a, b in zip(*centers)) <= 12
        else:
            # 前面的分类器已在两张截图中确认整备页。
            departed = not any(self._card_panel_controls(image) for image in frames)
        self._check_page_navigation_deadline(deadline)
        return departed

    def _season_departure(self, event, first, current, *, frame=None, previous_frame=None, deadline=None):
        if not self._same_runtime_page(first, current):
            return False
        receipt = self._season_event_receipt
        if (receipt is None or receipt["event"] != event or not receipt["input_attempted"]
                or receipt["step"] in {"entry", "opened"}):
            return False
        if event == "奇兽花园" and receipt["step"] not in {"confirm", "navigation"}:
            return False
        if event in {"梦境交织", "选择主角", "从师"} and receipt["step"] != "confirm":
            return False  # 恢复路径与正常处理器要求相同的最终输入。
        if event == "幕后茶歇" and not self._tea_submission_attempted(receipt):
            return False
        phase, payload = current
        if event in {"奇兽花园", "梦境交织", "从师"} and phase == "preparation":
            return self._card_event_returned_to_board(previous_frame, frame, deadline)
        if event == '幕后茶歇':
            if frame is None or previous_frame is None or frame is previous_frame:
                return False
            if phase == 'preparation':
                controls = []
                for observed in (previous_frame, frame):
                    self._check_page_navigation_deadline(deadline)
                    if any(normalized_label(b.source) == '返回幕后茶歇'
                            for b in self._season_boxes(observed, TEA_PREVIEW_RETURN_ROI)):
                        return False
                    controls.append(self._season_preparation_action(observed))
                    self._check_page_navigation_deadline(deadline)
                if (any(b is None for b in controls)
                        or normalized_label(controls[0].source) != normalized_label(controls[1].source)
                        or max(abs(a-b) for a,b in zip(controls[0].center,controls[1].center)) > 12):
                    return False
        return phase in {"preparation", "main_menu", "terminal", "combat", "settlement"} or (
            phase == "selection_event" and payload != event) or phase == "node"

    def _season_event_failed(self, event, step):
        evidence = f'{event}:{step}; receipt={self._season_event_receipt!r}'
        if event == '选择主角':
            evidence += '; ' + getattr(self, '_protagonist_last_blocker', 'no_identity_blocker')
            self._clear_protagonist_identity()
        self._vision.capture_sample("season_event_unconfirmed", {"event": event,
            "step": step, "receipt": self._season_event_receipt, "evidence": evidence}, critical=True)
        return False

    def _run_season_dialog(self, event, *, choose_option=None, option_roi=None):
        """在有限预算内处理选项、确认和离场，已发送的选项只补核结果。"""
        # 选择卡片、提交和离场分别需要新观测。
        deadline = self._page_navigation_limit(self.SEASON_DIALOG_TIMEOUT)
        previous = previous_frame = None
        previous_garden_round = None
        handoff = getattr(self, "_season_dialog_handoff", None)
        self._season_dialog_handoff = None
        if handoff is not None and handoff[1] != ("selection_event", event):
            handoff = None
        sent_navigation = set()
        for _ in range(32):
            self._check_page_navigation_deadline(deadline)
            if handoff is not None:
                # 调用方刚确认两张截图，期间没有输入。允许一次使用第二帧及它的同帧 OCR 缓存。
                frame, current = handoff
                previous = current
                handoff = None
                # 可以复用同一帧 OCR，但输入前仍要通过离场识别器独立的弹窗检查。
                current = self._observe_selection_return(frame, full_navigation=False)
            else:
                frame = self._capture_page_frame()
                current = self._observe_selection_return(frame, full_navigation=False)
            self._check_page_navigation_deadline(deadline)
            receipt = self._season_event_receipt
            if receipt is not None and receipt["event"] != event:
                return self._season_event_failed(event, "different_pending_event")
            if (previous is not None and previous_frame is not None and frame is not previous_frame
                    and receipt is not None and self._season_departure(event, previous, current,
                        frame=frame, previous_frame=previous_frame, deadline=deadline)):
                return self._complete_season_event()
            garden_round = None
            if event == "奇兽花园" and current == ("selection_event", event):
                header = self._preparation_header(frame, PREPARATION_LEFT_HEADER_ROI, ("备战阶段",))
                if header is not None:
                    garden_round = header[1]
                self._check_page_navigation_deadline(deadline)
            stable = (previous is not None and frame is not previous_frame
                      and self._same_runtime_page(previous, current)
                      and (previous_garden_round is None or garden_round is None
                           or previous_garden_round == garden_round))
            previous, previous_frame = current, frame
            previous_garden_round = garden_round
            if not stable:
                self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
                continue
            phase, payload = current
            if phase == "selection_event" and payload == event:
                if receipt is not None and receipt["step"] == "entry":
                    receipt["step"] = "opened"
                    if not self._record_checkpoint():
                        return False
                if event == "开拓银轨" and (receipt is None or receipt["step"] in {"opened", "option"}):
                    shelf = self._season_boxes(frame, (.21, .23, .88, .45))
                    if (sum(normalized_label(b.source) == "详情" for b in shelf) >= 2
                            and any("累计消耗解锁" in b.source for b in shelf)):
                        self._check_page_navigation_deadline(deadline)
                        self._save_season_input(event, "navigation", "收起开拓商店")
                        if not self.operator.click_point(.5, .5, after_sleep=.4, tag="收起开拓商店"):
                            return False
                        previous = None
                        continue
                if receipt is None or receipt["step"] == "opened":
                    boxes = (self._season_boxes(frame, option_roi) if option_roi is not None
                             else self._season_boxes(frame))
                    self._check_page_navigation_deadline(deadline)
                    target = choose_option(boxes) if choose_option else None
                    if target is None and event == "开拓银轨":
                        target = self._free_trailblaze_ticket(frame)
                    if target is None:
                        return self._season_event_failed(event, "option_not_grounded")
                    self._invalidate_selection_event_evidence(event)
                    self._check_page_navigation_deadline(deadline)
                    self._save_season_input(event, "option", target.source, observed_round=garden_round)
                    self._check_page_navigation_deadline(deadline)
                    if not self.operator.click_box(target, after_sleep=.4):
                        return False
                elif receipt["step"] in {"option", "confirm"}:
                    if event == "从师":
                        buttons = self._season_boxes(frame, (.67,.424,.885,.535))
                        confirm = unique_label_box(buttons, ("确认选择",))
                        if any("请选择" in normalized_label(b.source) for b in buttons):
                            confirm = None
                    elif event == "奇兽花园":
                        # 未选中的面板在提示文字下方已经显示禁用的“确认选择”。
                        buttons = self._season_boxes(frame, (.67, .48, .885, .59))
                        if any(normalized_label(box.source) == "请选择奇美拉" for box in buttons):
                            confirm = None
                        else:
                            confirm = unique_label_box(buttons, ("确认选择",))
                            if confirm is None:
                                confirm = self._season_confirm_box(frame)
                    else:
                        confirm = self._season_confirm_box(frame)
                        if confirm is None and receipt["step"] == "option":
                            confirm = unique_label_box(self._season_boxes(frame), ("领取", "打开"))
                    self._check_page_navigation_deadline(deadline)
                    if confirm is not None:
                        attempts = receipt.get("confirm_attempts", 0)
                        if attempts >= 3:
                            return self._season_event_failed(event, "confirmation_retry_limit")
                        self._save_season_input(event, "confirm", receipt["target"],
                                                observed_round=garden_round, confirm_attempts=attempts+1)
                        self._check_page_navigation_deadline(deadline)
                        if not self.operator.click_box(confirm, after_sleep=.4):
                            return False
                        previous = None  # 重试前必须取得两张匹配当前事件的新帧。
            elif receipt is not None and phase == "advance":
                if event == "奇兽花园" and receipt["step"] not in {"confirm", "navigation"}:
                    return self._season_event_failed(event, "garden_confirmation_missing")
                label, box = payload
                # 按钮坐标或动画变化不足以证明页面推进。先保存语义上的导航身份，再发送输入，避免重启后重复结果未明的对话点击。
                navigation_key = normalized_label(label)
                if receipt["step"] == "navigation" and receipt["target"] == navigation_key:
                    return self._season_event_failed(event, "navigation_receipt_unconfirmed")
                if navigation_key in sent_navigation:
                    return self._season_event_failed(event, "navigation_did_not_depart")
                sent_navigation.add(navigation_key)
                self._check_page_navigation_deadline(deadline)
                self._save_season_input(event, "navigation", navigation_key)
                self._check_page_navigation_deadline(deadline)
                if not self.operator.click_box(box, after_sleep=.4):
                    return False
            elif phase == "equipment_choice" and receipt is not None:
                if not self._handle_equipment_choice(payload, deadline):
                    return False
            self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
        return self._season_event_failed(event, "bounded_navigation_exhausted")

    def _startup_event_board_context(self):
        """会话绑定前，读取节点下方实际可见的整备棋盘。"""
        startup_titles = {SPECIAL_EVENT_REGISTRY[name].title for name in ("开拓银轨", "从师")}
        previous_frame = previous = None
        for _ in range(2):
            self._check_stop()
            frame = self._capture_page_frame()
            if frame is None or frame is previous_frame:
                return None
            titles = self._season_title_labels(frame) & startup_titles
            if len(titles) != 1:
                return None
            header = self._preparation_header(frame, PREPARATION_LEFT_HEADER_ROI, ("备战阶段",))
            if header is None:
                return None
            for roi in ((.11, .80, .195, .93), TEA_PANEL_LEVEL_ROI):
                boxes = self._season_boxes(frame, roi)
                rows = [(((b.left, b.top), (b.left + b.width, b.top + b.height)), b.source)
                        for b in boxes]
                level = parse_shop_level(rows).level
                if level is not None:
                    break
            if level is None:
                return None
            current = (titles.pop(), header[1], level)
            if current == previous:
                return dict(round=header[1], level=level)
            previous_frame, previous = frame, current
        return None

    def _free_trailblaze_ticket(self, frame):
        # 单卡商店把费用放在卡名旁边。两项都从这一行读取，钱包余额不能代替卡片价格。
        boxes = self._season_boxes(frame, (918/1920, 341/1080, 1162/1920, 465/1080))
        ticket = unique_label_box(boxes, ("星穹列车，跃迁", "星穹列车,跃迁"))
        price = unique_label_box(boxes, ("0",))
        if (ticket is not None and price is not None and price.left > ticket.left + ticket.width
                and abs(ticket.center[1] - price.center[1]) <= max(ticket.height, price.height)/2):
            return ticket
        return None

    def handle_trailblaze_store(self):
        return self._run_season_dialog("开拓银轨", choose_option=lambda boxes:
            unique_label_box(boxes, ("离开商店", "返回备战", "离开", "返回")))

    def _handle_single_card_dialog(self, event, top, bottom, *, option_roi=None):
        keyword = self.strategy_special_events.get(event, "")
        groups = [group.split() for group in keyword.replace('＞','>').split('>')]
        def choose(boxes):
            width, height = self.operator.window_context.width, self.operator.window_context.height
            options = [box for box in boxes if .22*width <= box.center[0] <= .85*width
                       and top*height <= box.center[1] <= bottom*height]
            selected = next((box for group in groups for box in options
                             if any(word in box.source for word in group)), None)
            if selected is None and not any(groups) and options:
                selected = options[-1]
            return selected
        return self._run_season_dialog(event, choose_option=choose, option_roi=option_roi)

    def handle_beast_garden(self):
        return self._handle_single_card_dialog("奇兽花园", .34, .40,
                                               option_roi=(.225, .348, .865, .398))

    def handle_mentor(self):
        def choose(boxes):
            available = {character.name: box for box in boxes
                         if (character := self._lookup_known_character(box.source)) is not None}
            for name in self._protagonist_candidate_order():
                if name in available:
                    return available[name]
            return next(iter(available.values()), None)
        return self._run_season_dialog("从师", choose_option=choose,
                                       option_roi=(.20,.301,.883,.358))

    def handle_galaxy_ranger(self):
        return self._handle_single_card_dialog("巡海游侠", .30, .36)

    def handle_double_dragon(self):
        return self._handle_single_card_dialog("双龙吟", .30, .35, option_roi=(.22, .30, .85, .35))

    def handle_world_cleansing_dragon(self):
        return self._handle_single_card_dialog("苍龙濯世", .12, .17, option_roi=(.22, .12, .85, .17))

    def handle_black_market_manager(self):
        """离开市场只尝试一次，确认退场后再清除已保存的尝试。"""
        from tasks.img import IMG

        event = "黑市主理人"
        deadline = self._page_navigation_limit(self.SEASON_DIALOG_TIMEOUT)
        previous = previous_frame = None
        for _ in range(32):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            current = self._observe_selection_return(frame)
            receipt = self._season_event_receipt
            if receipt is not None and (receipt["event"], receipt["step"]) != (event, "exit"):
                return self._season_event_failed(event, "different_pending_action")
            if current == ("selection_event", event) and any(
                    self._locate_page_template(template, frame) is not None
                    for template in (IMG.ENSURE, IMG.ENSURE2)):
                current = ("unknown", None)  # 确认框可能盖住市场标题。
            self._check_page_navigation_deadline(deadline)
            if previous is not None and frame is not previous_frame:
                if receipt is not None and self._season_departure(event, previous, current):
                    return self._complete_season_event()
                if receipt is None and previous == current == ("selection_event", event):
                    self._save_season_input(event, "exit", "esc")
                    self._check_page_navigation_deadline(deadline)
                    if not self.operator.press_key("esc"):
                        return False
            previous, previous_frame = current, frame
            self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
        return self._season_event_failed(event, "market_exit_unconfirmed")

    def _dream_confirm_box(self, frame):
        """验证两张卡片后，从确认控件所在的独立行读取它。"""
        from tasks.img import IMG
        boxes = self._season_boxes(frame, (.67, .46, .885, .57))
        if any(DREAM_SELECTION_PROMPT.fullmatch(normalized_label(box.source))
               for box in boxes):
            return None
        button = unique_label_box(boxes, ("确认选择",))
        if button is None:
            button = self._locate_page_template(IMG.ENSURE2, frame)
            if button is None:
                return None
        x, y = button.center
        if .67 * frame.width <= x <= .885 * frame.width and .50 * frame.height <= y <= .57 * frame.height:
            return button
        return None

    @staticmethod
    def _dream_card_selected(frame, name_box):
        """在 OCR 姓名附近核对卡片肩部和右上角勾号。"""
        import numpy as np

        width, height = frame.size
        x, _ = name_box.center

        def pixels(left, top, right, bottom):
            bounds = tuple(round(value) for value in (x + left * width, top * height,
                                                     x + right * width, bottom * height))
            return np.asarray(frame.crop(bounds).convert("RGB"))

        shoulders = (pixels(-.049, .206, -.032, .280), pixels(.032, .206, .049, .280))
        check = pixels(.049, .159, .062, .183)
        if not check.size or any(not sample.size for sample in shoulders):
            return None
        low, high = check.min(axis=2), check.max(axis=2)
        white = ((low >= 205) & (high - low <= 40)).mean()
        ink = (high < 100).mean()
        if white >= .45 and ink >= .04 and all(
                ((sample.min(axis=2) > 110) & (sample[:, :, 2] > 170)).mean() >= .85
                for sample in shoulders):
            return True
        if white <= .10 and all((sample.max(axis=2) < 120).mean() >= .85 for sample in shoulders):
            return False
        return None

    def handle_dream_interference(self):
        """在共用导航时限内选择两个选项并验证提交。"""
        event = "梦境交织"
        event_page = ("selection_event", event)
        deadline = self._page_navigation_limit(self.SEASON_DIALOG_TIMEOUT)
        previous = previous_frame = previous_selection = None
        option_attempts = {}
        evidence_invalidated = False
        wait_reason = "event_page_unverified"
        handoff = getattr(self, "_season_dialog_handoff", None)
        self._season_dialog_handoff = None
        if handoff is not None and handoff[1] != event_page:
            handoff = None
        for _ in range(32):
            self._check_page_navigation_deadline(deadline)
            if handoff is not None:
                frame, previous = handoff
                handoff = None
            else:
                frame = self._capture_page_frame()
            current = self._observe_selection_return(frame, full_navigation=False)
            self._check_page_navigation_deadline(deadline)
            receipt = self._season_event_receipt
            if receipt is not None and receipt["event"] != event:
                return self._season_event_failed(event, "different_pending_event")
            stable = previous is not None and frame is not previous_frame and self._same_runtime_page(previous, current)
            if (receipt is not None and receipt["step"] == "confirm" and stable
                    and self._season_departure(event, previous, current, frame=frame,
                        previous_frame=previous_frame, deadline=deadline)):
                self._check_page_navigation_deadline(deadline)
                return self._complete_season_event()
            previous, previous_frame = current, frame
            if current != event_page:
                previous_selection = None
                wait_reason = "event_page_unverified"
                self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
                continue
            boxes = sorted(self._season_boxes(frame, (.22, .30, .85, .36)), key=lambda b: b.left)
            options = {box.source: box for box in boxes}
            if len(options) != len(boxes):
                return self._season_event_failed(event, "ambiguous_option_labels")
            selection = {name: self._dream_card_selected(frame, box) for name, box in options.items()}
            verified = stable and selection == previous_selection and None not in selection.values()
            previous_selection = selection
            self._check_page_navigation_deadline(deadline)
            if not verified:
                wait_reason = "card_selection_state_unverified"
                self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
                continue
            names = list(options)
            if receipt is None or receipt["step"] in {"entry", "opened"}:
                selected = []
                keywords = self.strategy_special_events.get(event, "").replace("＞", " ").replace(">", " ").split()
                for keyword in keywords:
                    name = next((name for name in names if name not in selected and keyword in name), None)
                    if name is not None:
                        selected.append(name)
                    if len(selected) == 2:
                        break
                if keywords and not selected:
                    return self._season_event_failed(event, "configured_options_not_found")
                selected += [name for name in names if name not in selected][:2-len(selected)]
                if len(selected) != 2:
                    return self._season_event_failed(event, "two_distinct_options_required")
                self._save_season_input(event, "opened", "", choices=selected, confirm_attempts=0)
                receipt = self._season_event_receipt
            selected = receipt.get("choices", [])
            if len(selected) != 2 or len(set(selected)) != 2 or any(name not in options for name in selected):
                return self._season_event_failed(event, "selected_option_identity_changed")
            if receipt["step"] not in {"opened", "choice_1", "choice_2", "confirm"}:
                return self._season_event_failed(event, "different_pending_action")
            if any(checked and name not in selected for name, checked in selection.items()):
                return self._season_event_failed(event, "unexpected_option_selected")

            unchecked = next((name for name in selected if not selection[name]), None)
            details = {}
            if unchecked is not None:
                if receipt["step"] == "confirm":
                    return self._season_event_failed(event, "submitted_selection_changed")
                attempts = option_attempts.get(unchecked, 0)
                if attempts >= 2:
                    return self._season_event_failed(event, "option_still_unselected")
                option_attempts[unchecked] = attempts + 1
                step = f"choice_{selected.index(unchecked) + 1}"
                label, target = unchecked, options[unchecked]
            else:
                target = self._dream_confirm_box(frame)
                self._check_page_navigation_deadline(deadline)
                if target is None:
                    wait_reason = "both_selected_confirm_button_unverified"
                    self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
                    continue
                attempts = receipt.get("confirm_attempts", 0)
                if attempts >= 3:
                    return self._season_event_failed(event, "confirmation_retry_limit")
                step, label = "confirm", "、".join(selected)
                details["confirm_attempts"] = attempts + 1
            if not evidence_invalidated:
                self._invalidate_selection_event_evidence(event)
                evidence_invalidated = True
            self._check_page_navigation_deadline(deadline)
            self._save_season_input(event, step, label, **details)
            self._check_page_navigation_deadline(deadline)
            if not self.operator.click_box(target, after_sleep=.4):
                return False
            previous = previous_selection = None
        return self._season_event_failed(event, wait_reason)

    def _open_character_detail(self, area):
        """沿用 v2.25 短按住操作。停止或异常时也释放已按下的按键。"""
        self._check_stop()
        inspection_deadline = getattr(self, '_protagonist_inspection_deadline', None)
        if inspection_deadline is not None:
            self._check_page_navigation_deadline(inspection_deadline)
        down = getattr(self.operator, "mouse_down", None)
        up = getattr(self.operator, "mouse_up", None)
        if not callable(down) or not callable(up):
            return False
        attempted = False
        try:
            attempted = True
            result = down(*area, trace=False)
            if result is False:
                return False
            self.operator.sleep(.2)
            self._check_stop()
            if inspection_deadline is not None:
                self._check_page_navigation_deadline(inspection_deadline)
            return True
        finally:
            if attempted:
                if up(*area, trace=False) is False and up(*area, trace=False) is False:
                    raise RuntimeError("角色面板短按后的鼠标松开未确认")

    def _close_character_detail(self):
        self._check_stop()
        inspection_deadline = getattr(self, '_protagonist_inspection_deadline', None)
        if inspection_deadline is not None:
            self._check_page_navigation_deadline(inspection_deadline)
        return self.operator.click_point(.3, .5, trace=False)

    def _detail_identity(self):
        rows = self._vision.operator_ocr(from_x=.775, from_y=.185, to_x=.880, to_y=.258)
        return parse_character_name(detail_name_rows(rows), self._lookup_known_character)
