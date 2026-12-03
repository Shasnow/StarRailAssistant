# Yukki/ssyb：保留宿主基础事件顺序，事件实际输入由当前标题和收据共同约束。
"""处理原有特殊事件的选择和确认，以及银狼形态事件。"""

import re
import time

from loguru import logger

from .characters import Characters


class LegacyEventMixin:
    """使用已注册的入口处理原有五个事件。"""

    def _handle_selection_event(self, ocr_region, keyword, event_name=""):
        deadline = self._overlay_deadline(("selection_event", event_name), None)
        self._check_stop()
        if time.monotonic() >= deadline:
            return False
        if self._selection_event_pending is not None:
            pending_event, pending_target = self._selection_event_pending
            self._last_selection_sent = True
            # 新事件标题的一次调用不能证明旧选择已离开；旧确认循环会
            # 用两张新鲜帧认证交接，调用方随后重新定位当前事件。
            completed = self._confirm_selection_event(pending_target, pending_event, deadline=deadline)
            if pending_event == event_name or not completed:
                return completed
            # 旧收据已确认离开，只能证明旧事件结束。进入本处理器读取选项前须再次核对新事件身份。
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            if self._observe_selection_return(frame) != ("selection_event", event_name):
                return False
        self._last_selection_sent = False
        # 由 > 分隔的组按顺序具有优先级；组内空格仍表示别名。
        priority_groups = [group.split() for group in keyword.replace("＞", ">").split(">")]
        for attempt in range(2):
            self._check_stop()
            if time.monotonic() >= deadline:
                return False
            boxes = self.operator.ocr_boxes(from_x=ocr_region[0], from_y=ocr_region[1],
                                            to_x=ocr_region[2], to_y=ocr_region[3])
            if event_name == "机心巧匠":
                # 底部区域还可能显示价格，价格不能当作选项名。
                boxes = [box for box in boxes or () if re.search(r"[\u4e00-\u9fff]", box.source)]
            self._check_stop()
            if time.monotonic() >= deadline:
                return False
            logger.info(f"事件={event_name} 关键词={keyword!r} 复核={attempt + 1} "
                        f"候选={[box.source[:120] for box in boxes or ()]}")
            target = next((box for group in priority_groups for box in boxes or ()
                           if any(k in box.source.strip() for k in group)), None)
            if target is None and boxes and not any(priority_groups):
                if event_name == "机心巧匠":
                    target = next((box for box in boxes if box.source == "反击模组"),
                                  min(boxes, key=lambda box: box.left))
                else:
                    target = boxes[-1]
                logger.info(f"事件 {event_name} 未配置关键词，默认选择 {target.source}")
            if target is None:
                if attempt == 0:
                    self.operator.sleep(min(0.3, max(0, deadline - time.monotonic())))
                    continue
                self._vision.capture_sample("event_keyword_mismatch", {"event": event_name,
                    "keyword": keyword, "options": [box.source for box in boxes or ()]})
                logger.warning(f"事件 {event_name} 未找到配置关键词 {keyword!r}，停止选择")
                return False
            if time.monotonic() >= deadline:
                return False
            self._invalidate_selection_event_evidence(event_name)
            if time.monotonic() >= deadline:
                return False
            # 点击返回 False、抛异常或后续截图失败均不能证明没有输入。
            self._last_selection_sent = True
            self._selection_event_pending = (event_name, target.source)
            if not self.operator.click_box(target, after_sleep=0.5):
                return False
            return self._confirm_selection_event(target.source, event_name, deadline=deadline)
        return False

    def _confirm_selection_event(self, target_name, event_name, *, deadline=None):
        """只重试当前事件的确认按钮，不重复选择卡片；退场仍需可见证据。"""
        started = time.monotonic()
        deadline = self._overlay_deadline(("selection_event", event_name), deadline)
        self._check_stop()
        if time.monotonic() >= deadline:
            return False
        # 通用按钮可能已经属于下一个事件。每次输入（包括首次确认）都须有匹配标题的新截图。
        attempts, same_frames, ready_frames = 0, 0, 0
        last_sent = time.monotonic()
        previous_next_event, next_event_frames = "", 0
        previous_departure, departure_frames = None, 0
        frames, slowest, last_phase, frame = 0, 0.0, "unobserved", None
        for _ in range(40):
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            observed_at = time.monotonic()
            frame = self._capture_page_frame()
            phase, payload = self._observe_selection_return(frame)
            still_confirm = self._season_confirm_box(frame) if frame is not None else None
            frames += 1
            elapsed = time.monotonic() - observed_at
            slowest = max(slowest, elapsed)
            if phase != last_phase or elapsed >= 1:
                logger.debug(f"[事件退场观察] 事件={event_name} 帧={frames} 阶段={phase} "
                             f"确认按钮={still_confirm is not None} 耗时={elapsed:.2f}s")
            last_phase = phase
            ready = phase == "preparation"
            ready_frames = ready_frames + 1 if ready else 0
            next_event = payload if phase == "selection_event" and event_name else ""
            self._check_stop()
            candidate = next_event if next_event and next_event != event_name else ""
            next_event_frames = (next_event_frames + 1 if candidate == previous_next_event
                                 else 1) if candidate else 0
            previous_next_event = candidate
            departed = (not still_confirm and phase in {
                "equipment_choice", "terminal", "node", "advance", "main_menu"})
            departure_frames = (departure_frames + 1 if previous_departure is not None
                and self._same_runtime_page(previous_departure, (phase, payload)) else 1) if departed else 0
            previous_departure = (phase, payload) if departed else None
            # 在预算内开始的观测可以完成离开判断。超过时限后，这份结果不授权再次截图或输入。
            if (next_event_frames >= 2 or departure_frames >= 2
                    or (not still_confirm and ready_frames >= 2 and not next_event)):
                logger.info(f"事件 {event_name} 已确认选择 {target_name!r}")
                self._selection_event_departure = (event_name, phase)
                self._last_selection_sent = False
                self._selection_event_pending = None
                return True
            if time.monotonic() >= deadline:
                break
            same_frames = same_frames + 1 if next_event == event_name and event_name and still_confirm else 0
            if (same_frames >= 2 and (attempts == 0 or
                    attempts < 3
                    and time.monotonic() - last_sent >= 2.0)):
                self._check_stop()
                # 使用本轮定位的新按钮；下一事件、标题未知时禁止重试。
                attempts += 1
                logger.info(f"[事件确认] 事件={event_name} 确认重试={attempts}/3，不重复选择")
                if time.monotonic() >= deadline:
                    break
                self.operator.click_box(still_confirm, after_sleep=0.5)
                last_sent, same_frames = time.monotonic(), 0
            self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
        logger.warning(f"[事件退场确认] 事件={event_name} 结果=unconfirmed 阶段={last_phase} "
                       f"帧数={frames} 准备连续帧={ready_frames} 下一事件连续帧={next_event_frames} "
                       f"确认次数={attempts} 耗时={time.monotonic() - started:.2f}s 最慢帧={slowest:.2f}s")
        self._vision.capture_sample("event_not_dismissed", {"event": event_name,
            "confirm_attempts": attempts, "phase": last_phase, "frames": frames,
            "ready_frames": ready_frames, "next_event_frames": next_event_frames,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "slowest_frame_seconds": round(slowest, 3)}, frame=frame)
        return False

    def handle_the_planet_of_festivities(self):
        """处理盛会之星事件的逻辑"""
        return self._handle_selection_event((0.22, 0.29, 0.85, 0.35),
                                            self.strategy_special_events.get("盛会之星", ""), "盛会之星")

    def handle_choose_partner(self):
        """处理领航员选择事件的逻辑"""
        return self._handle_selection_event((0.25, 0.32, 0.85, 0.39),
                                            self.strategy_special_events.get("领航员", ""), "领航员")

    def handle_wish_trial(self):
        """处理命运圣杯事件的逻辑"""
        return self._handle_selection_event((0.22, 0.42, 0.85, 0.465), self.strategy_special_events.get("命运圣杯", ""), "命运圣杯")

    def handle_clara_modification(self):
        return self._handle_selection_event((.235, .33, .855, .37),
                    self.strategy_special_events.get("机心巧匠", ""), "机心巧匠")

    def detect_silver_wolf_lv999(self, *, observe_only=False):
        first = self._capture_page_frame()
        if first is None or self.detect_special_event(first, include_season=False) != "头号玩家":
            return False
        if observe_only:
            return True
        event = ("selection_event", "头号玩家")
        if self._observe_selection_return(first) != event:
            raise RuntimeError("头号玩家标题被其他界面遮挡")
        second = self._capture_page_frame()
        if second is None or second is first or self._observe_selection_return(second) != event:
            raise RuntimeError("头号玩家事件页面尚未稳定")
        if not self.handle_silver_wolf_lv999():
            raise RuntimeError("头号玩家事件未确认完成")
        return True

    def handle_silver_wolf_lv999(self):
        self._last_selection_sent = False
        self._feature_demo_hack_active = True
        try:
            result = self._handle_selection_event((0.22, 0.34, 0.85, 0.4),
                        self.strategy_special_events.get("头号玩家", ""), "头号玩家")
        finally:
            self._feature_demo_hack_active = False
        if result or self._last_selection_sent:
            name = Characters.SilverWolfLV999.name
            self._form_change_pending[name] = self._observed_prices.get(name)
            self._invalidate_character_evidence(name, "silver_wolf_event")
            self._bench_dirty = True
            self._purchase_pending_names.discard(name)
        return result
