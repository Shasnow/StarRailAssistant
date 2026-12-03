# Yukki/ssyb：重启只恢复已核实的上下文，原提交机会不随窗口关闭或重开而恢复。
"""恢复被中断的茶歇时不重放已提交的输入，仅供启动钩子调用。旧收据、精确的画面证据、原会话事务和共用时限继续生效。
是否开战及购物或布阵是否就绪仍由原流程决定。
"""
from __future__ import annotations
import json
import math
import re
import time
from loguru import logger
from SRACore.util.errors import ThreadStoppedError
from .logic import SlotState
from .policy import parse_preparation_round
from .season_common import PREPARATION_ACTION_ROI, normalized_label, rows_to_boxes, unique_label_box
from .session import SessionStore, pending_tea_entry
from .tea_break import (TeaPreparationPreview, TEA_ACTION_IDENTITY, TEA_HEAL_IDENTITY,
    TEA_HEALING_CARD_ROI, TEA_MENU_ROI, TEA_MENU_ROUND_ROI, TEA_SELECTED_ROI,
    TEA_PREVIEW_RETURN_ROI, TEA_PREVIEW_ROUND_ROI, TEA_PREVIEW_LEVEL_ROI,
    TEA_REWARD_NAVIGATION_FLAGS, tea_healing_action)

class TeaRecoveryMixin:
    """管理启动上下文、可逆导航和持久化的后续页交接。"""

    def _locate_pending_tea_entry(self, frame, page):
        if page[0] not in ("preparation", "selection_event"):
            return False
        store = self._session_store or SessionStore(self._data_dir / "state/current_run.json")
        old, _, _ = store._read()
        fingerprint = self._session_fingerprint()
        if not pending_tea_entry(old, fingerprint, "overclock" if self.is_overclock else "standard"):
            return False
        if page[0] == "preparation":
            if self._tea_entry_board(frame) is None and self._tea_preparation_preview(frame) is None:
                return False
        elif page[1] == "幕后茶歇":
            card = self._season_boxes(frame, TEA_HEALING_CARD_ROI)
            if tea_healing_action(card, frame.size) is None:
                return False
        elif page[1] not in self.special_events or self._tea_panel_board_context(frame) is None:
            return False
        # 单次观测只用于启动分派。Begin 会读取两张新前景帧，再接受上下文或点击返回。实机上下文通过校验前，停止或错误清理不能发布计数或改写旧收据。
        store.checkpoint = None
        self._startup_located_tea_entry = old
        return True

    def _startup_submitted_tea_reward(self, frame, observed=None):
        """启动分派仅观察，原 begin 仍负责核验上下文。"""
        from .session import GAME_VERSION,SEASON_ID
        store=self._session_store or SessionStore(self._data_dir/'state/current_run.json')
        old,_,_=store._read()
        fingerprint = self._session_fingerprint()
        if (old is None or old.finalized or old.terminal_outcome!='unknown'
                or old.strategy_fingerprint!=fingerprint
                or (old.game_version,old.season_id)!=(GAME_VERSION,SEASON_ID)
                or old.session_mode!=('overclock' if self.is_overclock else 'standard')
                or old.observed_round is None or old.observed_level is None
                or old.pending_battle_id is not None
                or not self._tea_submission_attempted(old.season_event_receipt)
                or tuple(old.pending_actions)!=('season_event:幕后茶歇:'+old.season_event_receipt['step'],)):
            return None
        return self._tea_reward_surface(frame,old.observed_round,receipt=old.season_event_receipt,observed=observed)

    def _tea_preparation_preview(self, frame):
        """调用方先认证整备页，才读取此特定视图。顶部返回控件、阶段或回合以及可见等级必须归属同一帧。商店状态和不可见数值保持未知。
        此方法不更新全局页面分类，也无输入。
        """
        button = unique_label_box(self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI),
                                  ("返回幕后茶歇",))
        if (button is None or button.width > .13*frame.width
                or button.height > .04*frame.height):
            return None
        phase_boxes = self._season_boxes(frame, TEA_PREVIEW_ROUND_ROI)
        title = unique_label_box(phase_boxes, ("备战阶段",))
        rounds = [(box, parse_preparation_round(box.source)) for box in phase_boxes]
        rounds = [(box, value) for box, value in rounds if value is not None]
        levels = [(box, re.fullmatch(r"LV[.:]?([1-9][0-9]?)", normalized_label(box.source), re.I))
                  for box in self._season_boxes(frame, TEA_PREVIEW_LEVEL_ROI)]
        levels = [(box, int(match[1])) for box, match in levels if match is not None]
        if title is None or len(rounds) != 1 or len(levels) != 1:
            return None
        round_box, observed_round = rounds[0]
        level_box, observed_level = levels[0]
        if not (title.top+title.height <= round_box.top
                and abs(title.center[0]-round_box.center[0]) <= .02*frame.width
                and round_box.width <= .06*frame.width
                and level_box.width <= .075*frame.width
                and level_box.height <= .07*frame.height
                and 1 <= observed_level <= 20):
            return None
        return TeaPreparationPreview(observed_round, observed_level, button,
                                     (button, title, round_box, level_box))

    def _read_startup_tea_preview_context(self, deadline):
        """保存原收据后，再读取一对新的截图。"""
        if not getattr(self, '_startup_tea_preview', False):
            return None
        direction, preview = self._pending_tea_navigation(deadline, preparation_only=True)
        if direction != 'tea_preview':
            raise RuntimeError("茶歇备战查看页已变化，保留收据并停止恢复")
        return preview

    def _saved_panel_context(self, old, fingerprint, mode):
        """用面板下方茶歇的回合和等级来恢复此面板的收据。"""
        from .session import GAME_VERSION, SEASON_ID
        receipt = getattr(old, "season_event_receipt", None)
        if (not receipt or receipt["event"] not in self.special_events
                or receipt["event"] in ("幕后茶歇", "选择主角")
                or old.finalized or old.terminal_outcome != "unknown"
                or (old.game_version, old.season_id) != (GAME_VERSION, SEASON_ID)
                or old.strategy_fingerprint != fingerprint or old.session_mode != mode
                or old.pending_battle_id is not None or old.observed_round is None
                or old.observed_level is None or old.pending_actions != (
                    "season_event:" + receipt["event"] + ":" + receipt["step"],)):
            return None
        deadline = self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS)
        previous = previous_frame = None
        for _ in range(2):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            page = self._observe_selection_return(frame, full_navigation=False)
            context = None
            if page == ("selection_event", receipt["event"]):
                context = self._tea_panel_board_context(frame)
            elif page[0] == "preparation":
                board = self._tea_entry_board(frame)
                if board is not None and normalized_label(board[2].source) == "幕后茶歇":
                    context = board[:2]
            self._check_page_navigation_deadline(deadline)
            if previous is None and context is None:
                return None  # 该事件也可能位于普通非茶歇棋盘上。
            self._session_store.checkpoint = None
            if context is None or context[0] != old.observed_round or context[1] < old.observed_level:
                raise RuntimeError("茶歇前置事件的回合或等级与原存档不一致")
            current = (page[0], context)
            if previous is not None and (frame is previous_frame or current != previous):
                raise RuntimeError("茶歇前置事件的双帧现场不一致，保留原收据")
            previous, previous_frame = current, frame
        self._startup_tea_panel_expected = old
        return dict(round=context[0], level=context[1])

    def _prepare_pending_tea_context(self, fingerprint):
        """原上下文检查前，只允许可逆导航。导航前保存完整且未经改写的旧收据。该步骤不结算事件，也不重发旧选项或动作。
        在整备页重启时可重复同一次只读上下文核对。
        """
        from .session import GAME_VERSION, SEASON_ID
        self._startup_tea_preview = False
        self._startup_tea_entry_context = None
        self._startup_tea_entry_expected = None
        self._startup_tea_panel_expected = None
        self._startup_tea_successor_expected = None
        for flag in TEA_REWARD_NAVIGATION_FLAGS.values():
            setattr(self, flag, False)
        self._startup_tea_action_receipt = False
        self._startup_tea_allow_menu_reopen = False
        self._startup_tea_allow_reselect = False
        self._startup_tea_confirmation_deadline = None
        store = self._session_store
        old, _, _ = store._read()
        located = getattr(self, "_startup_located_tea_entry", None)
        mode = "overclock" if self.is_overclock else "standard"
        entry = pending_tea_entry(old, fingerprint, mode)
        if located is not None and (old != located or not entry):
            store.checkpoint = None
            raise RuntimeError("茶歇入口定位后存档已变化，停止恢复")
        if entry:
            store.checkpoint = None
            self._season_event_receipt = dict(old.season_event_receipt)
            deadline = self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS)
            self._startup_tea_confirmation_deadline = deadline
            direction, target = self._pending_tea_navigation(deadline, entry_only=True)
            if direction == "return":
                # 完整的入口收据已经落盘。打开此视图只用于观察，不选择餐品或推进收据。
                if store._read()[0] != old:
                    raise RuntimeError("茶歇返回备战前存档已变化，保留收据")
                self._check_page_navigation_deadline(deadline)
                if not self.operator.click_box(target, after_sleep=.4):
                    raise RuntimeError("茶歇返回备战输入未确认，保留收据")
                direction, target = self._pending_tea_navigation(
                    deadline, preparation_only=True, entry_only=True)
                if direction != "tea_preview":
                    raise RuntimeError("茶歇返回后未识别到备战查看页，保留收据")
            if direction == "tea_preview":
                self._startup_tea_preview = True
                current_round, level = target.observed_round, target.observed_level
            elif direction in ("tea_entry_board", "tea_panel"):
                current_round, level = target[:2]
            else:
                raise RuntimeError("茶歇入口回合与等级未确认，保留收据")
            self._startup_tea_entry_context = dict(round=current_round, level=level)
            self._startup_tea_entry_expected = old
            return deadline
        self._startup_tea_entry_context = self._saved_panel_context(old, fingerprint, mode)
        if self._startup_tea_entry_context is not None:
            return None
        legacy = dict(event="幕后茶歇", step="option", target="享用茶歇",
                      input_attempted=True, confirmed=False)
        if (old is None or old.finalized or old.terminal_outcome != "unknown"
                or old.strategy_fingerprint != fingerprint
                or (old.game_version, old.season_id) != (GAME_VERSION, SEASON_ID)
                or old.session_mode != ("overclock" if self.is_overclock else "standard")
                or old.observed_round is None or old.observed_level is None
                or not (old.season_event_receipt == legacy
                    or self._tea_menu_receipt(old.season_event_receipt)
                    or self._tea_healing_attempted(old.season_event_receipt)
                    or self._tea_submission_attempted(old.season_event_receipt))
                or tuple(old.pending_actions) != (
                    "season_event:幕后茶歇:" + old.season_event_receipt['step'],)
                or old.pending_battle_id is not None):
            return None
        self._startup_tea_action_receipt = old.season_event_receipt != legacy
        self._startup_tea_expected_round = old.observed_round
        if self._startup_tea_action_receipt:
            self._season_event_receipt = dict(old.season_event_receipt)
        # 此处属于启动认证，含实际商店与等级读取，沿用已有限定的启动时限。不要用 15 秒的事件转场额度替代，也不能在各段导航间补发总时限。
        deadline = self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS)
        self._startup_tea_confirmation_deadline = deadline
        direction, target = self._pending_tea_navigation(deadline)
        active=(self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT,deadline)
                if self._tea_submission_attempted(old.season_event_receipt) else deadline)
        self._check_page_navigation_deadline(active)
        if store._read()[0] != old:
            raise RuntimeError("茶歇启动导航前存档已变化，停止恢复")
        # 内存中的同一收据也须保留，包括错误或停止时的存档路径。
        self._season_event_receipt = dict(old.season_event_receipt)
        store.checkpoint = old
        if not store._save():
            raise RuntimeError("茶歇启动导航前无法保存原收据")
        self._check_page_navigation_deadline(active)
        if direction == "tea_intro":
            self._save_tea_reversible_navigation(active)
            if not self.operator.click_box(target, after_sleep=.4):
                raise RuntimeError("茶歇开场说明未退场，保留原收据")
            logger.info("[幕后茶歇] 续跑时双帧确认并点击开场教学气泡")
            direction, target = self._pending_tea_navigation(deadline)
            if direction == "tea_intro":
                raise RuntimeError("茶歇开场说明仍可见，保留原收据")
        for _ in TEA_REWARD_NAVIGATION_FLAGS:
            if direction not in TEA_REWARD_NAVIGATION_FLAGS:
                break
            self._save_tea_reward_navigation(direction, target, active)
            self._check_page_navigation_deadline(active)
            if not self.operator.click_box(target,after_sleep=.4):
                raise RuntimeError('茶歇领奖后继导航未确认，保留原收据')
            direction,target=self._pending_tea_navigation(deadline)
            active=self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT,deadline)
        if direction == "return":
            for attempt in range(2):
                self._save_tea_reversible_navigation(active)
                if not self.operator.click_box(target, after_sleep=.4):
                    raise RuntimeError("茶歇返回备战输入未确认，保留原收据")
                direction, target = self._pending_tea_navigation(deadline)
                if direction != "return":
                    break
                logger.info("[幕后茶歇] 教学提示退场后仍在选项页，再次核对返回按钮")
            if direction not in {"tea_preview", "entry", "tea_context"}:
                raise RuntimeError("茶歇返回备战后未确认目标页面，保留原收据")
        self._startup_tea_preview = direction == "tea_preview"
        if direction == "tea_context" and self._tea_submission_attempted(old.season_event_receipt):
            self._startup_tea_successor_expected = old
        return deadline

    def _pending_tea_navigation(self, deadline, *, preparation_only=False, entry_only=False):
        """保留原有门槛，使用已经读取的帧诊断失败。"""
        trace = []
        try:
            return self._pending_tea_navigation_observe(deadline,
                preparation_only=preparation_only, entry_only=entry_only, trace=trace)
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._capture_pending_tea_navigation_failure(trace, preparation_only, error)
            raise

    def _pending_tea_navigation_observe(self, deadline, *, preparation_only=False, entry_only=False, trace):
        """读取两张新且相符的页面截图，不能从存档推断控件当前可用。"""
        previous, previous_frame = None, None
        for _ in range(24):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            observation = dict(iteration=_ + 1, page='classification_incomplete',
                               payload=None, direction=None, target=None,
                               fresh_frame=frame is not previous_frame)
            trace.append((frame, observation))
            del trace[:-2]
            if entry_only or getattr(self, '_startup_tea_action_receipt', False):
                page = self._observe_selection_return(frame, full_navigation=False)
            else:
                page = self._observe_page_frame(frame, ignore_pending_selection=True, full_navigation=False)
            observation.update(page=page[0], payload=page[1] if isinstance(page[1], str) else None)
            target, evidence, direction, preview = None, [], None, None
            reward = (self._tea_reward_surface(frame, getattr(self,'_startup_tea_expected_round',None),observed=page)
                      if not preparation_only and not entry_only else None)
            board = self._tea_entry_board(frame) if entry_only and page[0] == "preparation" else None
            panel = None
            if (entry_only and not preparation_only and page[0] == "selection_event"
                    and page[1] != "幕后茶歇" and page[1] in self.special_events):
                panel = self._tea_panel_board_context(frame)
            if board is not None:
                direction, target, evidence = "tea_entry_board", board[2], (board[2],)
            elif panel is not None:
                direction = "tea_panel"
            elif reward is not None:
                direction,target,evidence=reward
                if getattr(self, TEA_REWARD_NAVIGATION_FLAGS[direction], False):
                    direction,target,evidence=None,None,[]
            elif page[0] == "preparation":
                target = self._season_preparation_action(frame)
                preview_marker = any(normalized_label(box.source) == "返回幕后茶歇"
                    for box in self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI))
                if preview_marker:
                    preview = self._tea_preparation_preview(frame)
                    if preview is not None and target is None:
                        direction, target, evidence = "tea_preview", preview.return_box, preview.evidence
                elif not entry_only and target is not None and normalized_label(target.source) == "幕后茶歇":
                    direction, evidence = "entry", [target]
                elif not entry_only and target is not None and self._tea_submission_attempted(self._season_event_receipt):
                    direction,evidence='tea_context',[target]
            elif page == ("selection_event", "幕后茶歇") and not preparation_only:
                card = self._season_boxes(frame, TEA_HEALING_CARD_ROI)
                if tea_healing_action(card, frame.size) is not None:
                    target = unique_label_box(self._season_boxes(frame, (.84, .03, .99, .095)),
                                              ("返回备战界面",))
                    if (target is not None and target.width <= .13*frame.width
                            and target.height <= .04*frame.height):
                        direction, evidence = "return", card + [target]
                        if not entry_only and self._tea_menu_receipt(self._season_event_receipt):
                            intro = self._tea_intro_boxes(frame)
                            if intro:
                                direction, target = "tea_intro", max(intro, key=lambda b: b.width)
                                evidence = [*intro, target]

                elif not entry_only and getattr(self, '_startup_tea_action_receipt', False):
                    menu = self._tea_healing_menu(frame)
                    if (menu is not None
                            and menu.observed_round == self._startup_tea_expected_round):
                        direction, target, evidence = 'return', menu.return_box, menu.evidence
            observation.update(direction=direction,
                               target=str(target.source)[:80] if target is not None else None)
            self._check_page_navigation_deadline(deadline)
            controls = tuple(sorted((normalized_label(b.source), b.left, b.top, b.width, b.height)
                                    for b in evidence))
            context = (page[1], *panel) if panel is not None else board[:2] if board is not None else None
            signature = (direction, controls, context) if direction else None
            if (frame is not None and frame is not previous_frame and signature is not None
                    and previous is not None and signature[0] == previous[0]
                    and signature[2] == previous[2]
                    and len(signature[1]) == len(previous[1])
                    and all(a[0] == b[0] and max(abs(x-y) for x,y in zip(a[1:],b[1:])) <= 12
                            for a,b in zip(signature[1],previous[1]))):
                if board is not None:
                    return direction, board
                if panel is not None:
                    return direction, panel
                return direction, preview if direction == "tea_preview" else target
            previous, previous_frame = signature, frame
            self.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
        raise RuntimeError("茶歇启动导航页面或按钮未确认，保留原收据")

    def _reenter_pending_tea(self, deadline):
        """重新打开已核实为同一局的茶歇页，并保留该页原收据。"""
        if not self._session_store.checkpoint or self._session_store.checkpoint.season_event_receipt != self._season_event_receipt:
            raise RuntimeError("茶歇重入收据不一致")
        entry_only = self._tea_entry_attempted(self._season_event_receipt)
        if entry_only and not self._startup_tea_preview:
            return  # 事件处理器在消耗有限的进入重试前会核验当前棋盘。
        direction, target = self._pending_tea_navigation(
            deadline, preparation_only=True, entry_only=entry_only)
        if direction == "tea_preview":
            checkpoint = self._session_store.checkpoint
            if (not getattr(self, '_startup_tea_preview', False)
                    or target.observed_round != checkpoint.observed_round
                    or checkpoint.observed_level is None
                    or target.observed_level < checkpoint.observed_level):
                raise RuntimeError("茶歇重入前现场上下文已变化，保留收据")
            target = target.return_box
        elif getattr(self, '_startup_tea_preview', False):
            raise RuntimeError("茶歇重入前查看页已变化，保留收据")
        if self._tea_submission_attempted(self._season_event_receipt):
            deadline=self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT,deadline)
        self._check_page_navigation_deadline(deadline)
        if self._session_store._read()[0] != self._session_store.checkpoint:
            self._session_store.checkpoint = None  # 避免外层停止或异常存档覆盖已变化的内容。
            raise RuntimeError("茶歇重入前存档已变化，停止恢复")
        if not self._session_store._save():
            raise RuntimeError("茶歇重入前无法保存原收据")
        self._check_page_navigation_deadline(deadline)
        if direction=='tea_context' and self._tea_submission_attempted(self._season_event_receipt):
            return  # 原 begin 已验证实际上下文，此处不发送整备输入。
        if not self.operator.click_box(target, after_sleep=.4):
            raise RuntimeError("茶歇重入输入未确认，保留原收据")
        # 原同局 begin 已成功。可逆导航在每次经确认的启动中最多一次，独立于旧导航计数。最终提交收据不授权任一种导航。
        selected = self._tea_healing_attempted(self._season_event_receipt)
        self._startup_tea_allow_menu_reopen = selected or self._tea_menu_receipt(self._season_event_receipt)
        self._startup_tea_allow_reselect = selected

    def _tea_successor_initial_strategy_plan(self):
        """只有纯启动攻略规划尚未发出任何需要确认的布阵输入。"""
        return bool(getattr(self, '_startup_strategy_placement_dirty', False)
            and self.is_continue and not self._session_context_tracking
            and self._strategy_path is not None and self._preparation_id is None
            and self._pending_move is None and not self._dirty_slots
            and self._observation_revision == 0 and self._snapshot_revision == 0
            and self._layout_revision == 0 and not self._layout_valid
            and not self._backend_identity_confirmed and self._preparation_moves == 0
            and self._last_move_result.reason == 'no_move_attempted'
            and all(o.state == SlotState.UNKNOWN and o.evidence == 'strategy_changed'
                    for area in ('on_field', 'off_field') for o in self._observations[area]))

    def _tea_successor_boxes(self, frame, roi, *, confidence=.95):
        """使用高置信度的正向证据。较弱文字仍可作为阻挡条件。"""
        if frame is None or frame.size != (self.operator.window_context.width,
                                          self.operator.window_context.height):
            return []
        bounds = tuple(round(v * (frame.width if i % 2 == 0 else frame.height))
                       for i, v in enumerate(roi))
        crop = frame.crop(bounds)
        self._check_stop()
        rows = self._vision._engine_ocr(crop, minimum_confidence=confidence)
        self._check_stop()
        return rows_to_boxes(rows, bounds[:2], crop.size, confidence=confidence)

    def _tea_successor_frame(self, frame):
        """在当前帧正向确认普通整备、回合和商店等级。"""
        from .logic import parse_shop_level
        from .images import CWIMG
        initial_plan = self._tea_successor_initial_strategy_plan()
        memory = dict(equipment=self._equipment_choice_pending is not None,
            selection=self._selection_event_pending is not None,
            move=getattr(self, '_pending_move', None) is not None,
            placement=bool(getattr(self, '_placement_pending', False)),
            purchase_count=len(getattr(self, '_purchase_pending_names', ())),
            battle=getattr(self, '_pending_battle_id', None) is not None,
            reward=(getattr(self, '_reward_fast_page_ledger', None) or {}).get('pending') is not None,
            startup_strategy_dirty=bool(getattr(self, '_startup_strategy_placement_dirty', False)),
            initial_strategy_plan_only=initial_plan)
        diagnostic = dict(stage='memory', memory=memory,
            frame_size=list(frame.size) if frame is not None else None,
            window_size=[self.operator.window_context.width, self.operator.window_context.height])
        self._tea_successor_frame_diagnostic = diagnostic
        blocked = [name for name in ('equipment','selection','move','battle','reward') if memory[name]]
        if memory['placement'] and not initial_plan:blocked.append('placement')
        if memory['purchase_count']:blocked.append('purchase')
        if frame is None:blocked.append('frame_missing')
        diagnostic['blocked'] = blocked
        if blocked:
            return None
        diagnostic['stage'] = 'foreground'
        observed = self._observe_selection_return(frame, full_navigation=True)
        diagnostic['page'] = observed[0]
        diagnostic['foreground'] = dict(getattr(self, '_selection_return_diagnostic', {}))
        if observed[0] != 'preparation':
            return None
        diagnostic['stage'] = 'shop'
        diagnostic['fold'] = self._locate_page_template(CWIMG.FOLD, frame) is not None
        shop = None
        if not diagnostic['fold']:
            shop = unique_label_box(self._tea_successor_boxes(frame, (.81, .885, .88, .934)), ('商店',))
            diagnostic['closed_shop'] = shop is not None
            if shop is None:
                return None
        diagnostic['stage'] = 'action'
        action_boxes = self._tea_successor_boxes(frame, PREPARATION_ACTION_ROI)
        diagnostic['action_rows'] = [str(b.source)[:64] for b in action_boxes[:4]]
        action = unique_label_box(action_boxes,
                                  ('出战', '跳过', '选择主角'))
        # 前景分类结果和商店控件共同认证整备页。
        if action is None or normalized_label(action.source) not in {'出战', '跳过', '选择主角'}:
            return None
        diagnostic['stage'] = 'screen_blockers'
        wide = self._tea_successor_boxes(frame, (.05, .02, .99, .95), confidence=.9)
        forbidden = ('茶歇', '奖励', '领取', '开启', '美餐时间', '摇一摇', '查看',
                     '返回备战', '确认', '确定', '强敌来袭', '点击空白')
        diagnostic['screen_blockers'] = [str(b.source)[:64] for b in wide
            if any(word in normalized_label(b.source) for word in forbidden)][:4]
        if diagnostic['screen_blockers']:
            return None
        diagnostic['stage'] = 'round'
        answers, proof = [], [action]
        if shop is not None:
            proof.append(shop)
        for roi in ((.105, .02, .18, .135), (.205, .02, .285, .105)):
            boxes = self._tea_successor_boxes(frame, roi)
            raw = ''.join(str(b.source) for b in sorted(boxes, key=lambda b: (b.top, b.left)))
            value = parse_preparation_round(raw) if '备战阶段' in normalized_label(raw) else None
            if value is not None:
                answers.append(value)
                proof.extend(boxes)
        diagnostic['round_answers'] = [list(v) for v in answers]
        if not answers or len(set(answers)) != 1:
            return None
        diagnostic['stage'] = 'level'
        boxes = self._tea_successor_boxes(frame, (.115, .780, .195, .905))
        diagnostic['level_rows'] = [str(b.source)[:64] for b in boxes[:4]]
        if shop is not None and unique_label_box(boxes, ('购买经验',)) is None:
            return None
        if sum(bool(re.search(r'(?:lv[.:]?|等级)', normalized_label(b.source), re.I))
               for b in boxes) != 1:
            return None
        rows = [([[b.left,b.top],[b.left+b.width,b.top],
                  [b.left+b.width,b.top+b.height],[b.left,b.top+b.height]],b.source,1.0) for b in boxes]
        level = parse_shop_level(rows).level
        if level is None:
            return None
        diagnostic.update(stage='verified', level=level)
        proof.extend(boxes)
        return dict(round=list(answers[0]), level=level, action=normalized_label(action.source),
            ocr=[dict(text=str(b.source),box=[b.left,b.top,b.width,b.height]) for b in proof],
            screen_ocr=[dict(text=str(b.source),box=[b.left,b.top,b.width,b.height]) for b in wide[:256]])

    def _reconcile_pending_tea_successor(self, fingerprint, current_round, level, deadline):
        """从已认证的整备页读取两个上下文字段，或交叉复核现有读数。"""
        import io
        store = self._session_store
        old, _, _ = store._read()
        expected = getattr(self, '_startup_tea_successor_expected', None)
        if expected is not None and old != expected:
            store.checkpoint = None
            raise ValueError('茶歇后继验证前存档已变化，保留现有存档')
        if (old is None or old.observed_round == current_round
                or not self._tea_submission_attempted(old.season_event_receipt)):
            return None  # 其余未决情况继续由现有 begin 门槛处理。
        trace, observations = [], []
        boss_notice_advanced = getattr(self, '_tea_boss_notice_advanced', False)
        evidence = dict(old_round=old.observed_round, observed_round=current_round,
            old_level=old.observed_level, observed_level=level, receipt=old.season_event_receipt,
            association='uncertain', same_game_proven=False, reward_collection_proven=False,
            boss_notice_advanced=boss_notice_advanced,
            session_mode='overclock' if self.is_overclock else 'standard',
            mode_source='active_runtime_configuration_matches_checkpoint; not same-game evidence',
            strategy_fingerprint=fingerprint)
        try:
            for _ in range(2):
                self._check_page_navigation_deadline(deadline)
                frame = self._capture_page_frame()
                trace.append((frame, dict(page='tea_successor_classification_incomplete')))
                self._tea_successor_frame_diagnostic = dict(stage='not_started')
                try:
                    observation = self._tea_successor_frame(frame)
                finally:
                    trace[-1][1]['diagnostic'] = dict(getattr(self, '_tea_successor_frame_diagnostic', {}))
                observations.append(observation)
                trace[-1][1].update(page='preparation' if observation else 'unverified',
                    observation=observation,
                    diagnostic=dict(getattr(self, '_tea_successor_frame_diagnostic', {})))
                self._check_page_navigation_deadline(deadline)
                if _ == 0:
                    self.operator.sleep(min(.15, max(0, deadline-time.monotonic())))
            evidence['observations'] = observations
            if (trace[0][0] is trace[1][0] or any(o is None for o in observations)
                    or observations[0]['round'] != observations[1]['round']
                    or observations[0]['level'] != observations[1]['level']
                    or (current_round is not None and observations[0]['round'] != list(current_round))
                    or (level is not None and observations[0]['level'] != level)
                    or observations[0]['action'] != observations[1]['action']):
                raise ValueError('茶歇后继普通备战双帧或回合等级未确认')
            # 须看到同一组受限的 OCR 控件。数值相同的另一页面不能复用此截图对。
            a, b = observations[0]['ocr'], observations[1]['ocr']
            if (len(a) != len(b) or any(x['text'] != y['text'] or
                    max(abs(v-w) for v,w in zip(x['box'],y['box'])) > 12 for x,y in zip(a,b))):
                raise ValueError('茶歇后继备战控件漂移')
            if current_round is None:
                current_round = tuple(observations[0]['round'])
                if self._preparation_round is None:
                    self._preparation_round = current_round
            if level is None:
                level = observations[0]['level']
                if self._level_cache is None:
                    self._level_cache = level
            evidence.update(observed_round=current_round, observed_level=level)
            active = self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT, deadline)

            def boundary():
                self._check_page_navigation_deadline(active)
                if (self._strategy_fingerprint != fingerprint
                        or ('overclock' if self.is_overclock else 'standard') != old.session_mode
                        or self._preparation_round != current_round or self._level_cache != level):
                    raise ValueError('茶歇后继认证后上下文漂移')

            if current_round == old.observed_round:
                boundary()
                if store._read()[0] != old:
                    raise ValueError('茶歇备战双帧核对后存档已变化')
                return None

            pngs = []
            for frame, _ in trace:
                output = io.BytesIO()
                frame.save(output, format='PNG')
                pngs.append(output.getvalue())
                boundary()
            recovery = store.reconcile_submitted_tea_successor(fingerprint, expected=old,
                session_mode='overclock' if self.is_overclock else 'standard',
                observed_round=current_round, observed_level=level, evidence=evidence,
                frame_pngs=pngs, check_boundary=boundary, boss_notice_advanced=boss_notice_advanced)
            evidence['archive'] = recovery.detail
            self._capture_tea_successor_evidence(trace, evidence, 'committed')
            boundary()  # 诊断 I/O 不能延长已核验的预算。
            self._season_event_receipt = None
            return recovery
        except (ThreadStoppedError, InterruptedError):
            store.checkpoint = None
            raise
        except Exception as error:
            store.checkpoint = None
            evidence['observations'] = observations
            self._capture_tea_successor_evidence(trace, evidence, str(error))
            raise

    def _capture_pending_tea_navigation_failure(self, trace, preparation_only, error):
        """使用现有 SRA 配额保存一份样本，不重新截图、OCR 或输入。
        缓存框绑定到最终主帧，最近的引擎裁图明确不绑定该帧，不能当作页面证据。采样失败、关闭或耗尽额度时，恢复规则仍照常执行。
        """
        vision = getattr(self, '_vision', None)
        if (not getattr(vision, 'diagnostics_enabled', False) or not trace
                or trace[-1][0] is None):
            return
        self._check_stop()
        try:
            frame = trace[-1][0]
            details = dict(stage='after_return' if preparation_only else 'initial_navigation',
                error_type=type(error).__name__, error=str(error)[:240],
                observations=[entry[1] for entry in trace], validated_ocr=[])
            if getattr(self, '_season_cached_frame', None) is frame:
                for roi, boxes in list(getattr(self, '_season_cached_boxes', {}).items())[-4:]:
                    details['validated_ocr'].append(dict(roi=roi, rows=[dict(
                        text=str(box.source)[:64], box=[box.left, box.top, box.width, box.height])
                        for box in boxes[:4]]))
            related = [('previous_navigation_frame', trace[-2][0])] if len(trace) > 1 else []
            attempts = []
            for index, item in enumerate(getattr(vision, '_recent_ocr_samples', ())[-2:]):
                observed, crop, rows, cache_hit = item
                label = 'recent_engine_crop_' + str(index + 1)
                clean = []
                for row in (rows or ())[:4]:
                    try:
                        points, text, score = row[:3]
                        score = float(score)
                        points = [[float(x), float(y)] for x, y in points[:4]]
                        if not math.isfinite(score) or any(not math.isfinite(v) for p in points for v in p):
                            continue
                        clean.append(dict(text=str(text)[:72], score=score, box=points))
                    except (TypeError, ValueError, IndexError, OverflowError):
                        continue
                related.append((label, crop))
                attempts.append(dict(method='recent_engine_input_not_registered_to_primary_frame',
                    source=label, frame_size=list(crop.size), rows=clean))
            metadata = dict(evidence=details, ocr_attempts=attempts)
            # 给 capture_sample 自己写入的附带字段及缩进预留空间。
            while len(json.dumps(metadata, ensure_ascii=False, indent=2).encode('utf-8')) > 6000:
                if attempts:
                    attempts.pop()
                elif details['validated_ocr']:
                    details['validated_ocr'].pop()
                else:
                    break
            sample = vision.capture_sample('tea_startup_navigation_unconfirmed', metadata,
                critical=True, frame=frame, related_images=tuple(related))
            diagnostics = getattr(self, '_runtime_diagnostics', None)
            if diagnostics is not None:
                diagnostics.mark('tea_startup_navigation_unconfirmed', stage=details['stage'],
                    observations=details['observations'], sample=str(sample or ''),
                    sample_result=str(getattr(vision, 'last_sample_reason', 'unknown')))
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception:
            self._check_stop()  # 诊断失败时保留原错误。

    def _capture_tea_successor_evidence(self, trace, evidence, result):
        """只复用最后一次读取的截图对，包括失败或已过期的观测。"""
        vision = getattr(self, '_vision', None)
        if (not trace or trace[-1][0] is None
                or not getattr(vision, 'diagnostics_enabled', False)):
            return
        self._check_stop()
        try:
            details = dict(evidence, result=str(result)[:240])
            details['frame_diagnostics'] = [dict(entry[1].get('diagnostic') or {}) for entry in trace[-2:]]
            details['observations'] = [None if o is None else dict(
                round=o['round'], level=o['level'], action=o['action'], ocr=o['ocr'][:8])
                for o in evidence.get('observations', ())]
            # 持久归档保留完整 OCR。诊断附带记录限制在原 8 KiB 内，确保两张实际图都能保存。
            while len(json.dumps(details, ensure_ascii=False, indent=2).encode('utf-8')) > 6000:
                rows = next((o['ocr'] for o in details['observations'] if o and o['ocr']), None)
                if rows is None:
                    rows = next((d[key] for d in details['frame_diagnostics']
                        for key in ('action_rows','screen_blockers','level_rows','round_answers')
                        if d.get(key)), None)
                if rows is None:break
                rows.pop()
            vision.capture_sample('tea_successor_reconciliation',
                dict(evidence=details), critical=True,
                frame=trace[-1][0], related_images=(('previous_preparation_frame', trace[-2][0]),)
                if len(trace) > 1 and trace[-2][0] is not None else ())
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception:
            self._check_stop()
