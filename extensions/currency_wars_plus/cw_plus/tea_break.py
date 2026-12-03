# Yukki/ssyb：每个茶歇步骤凭当次画面获得授权，选择和提交使用不同的收据状态。
"""茶歇依次打开面板、选择餐品、确认并观察退场，交互顺序沿用官方 handle_tea_break。
Plus 保留自己的回血策略、可核实的 OCR 目标、持久化收据和有限等待。打开菜单或点选餐品只记录当前步骤，最终提交另行确认。
重启导航及后续页对齐见 tea_recovery.py。
"""
from __future__ import annotations
import math
import json
import re
import time
from dataclasses import dataclass
from loguru import logger
from SRACore.operators.model import Box
from SRACore.util.errors import ThreadStoppedError
from tasks.img import IMG
from .images import CWIMG
from .policy import parse_preparation_round
from .season_common import normalized_label, rows_to_boxes, unique_label_box
from .session import pending_tea_entry, tea_entry_attempted

TEA_HEALING_CARD_ROI = (.68, .54, .91, .83)


TEA_ACTION_IDENTITY = "享用茶歇/摇一摇"


TEA_HEAL_IDENTITY = "美餐时间/回复20小队生命值"


TEA_MENU_ROI = (.46, .12, .89, .64)


TEA_MENU_ROUND_ROI = (.45, .03, .49, .095)


TEA_SELECTED_ROI = (.46, .12, .98, .64)


TEA_PREVIEW_RETURN_ROI = (.84, .03, .99, .095)


TEA_PREVIEW_ROUND_ROI = (.205, .02, .285, .105)


TEA_PREVIEW_LEVEL_ROI = (.115, .815, .195, .905)


TEA_PANEL_LEVEL_ROI = (.13, .808, .183, .873)


TEA_REWARD_NAVIGATION_FLAGS = {
    "tea_tutorial": "_tea_reward_hint_advanced",
    "tea_reward_open": "_tea_reward_open_advanced",
    "tea_boss_continue": "_tea_boss_notice_advanced",
}


def _box_inside(box, roi, frame):
    return (roi[0] * frame.width <= box.left < box.left + box.width <= roi[2] * frame.width
            and roi[1] * frame.height <= box.top < box.top + box.height <= roi[3] * frame.height)


@dataclass(frozen=True)
class TeaPreparationPreview:
    """单张实际茶歇整备帧中读出的字段及 OCR 按钮。"""
    observed_round: tuple[int, int]
    observed_level: int
    return_box: Box
    evidence: tuple


@dataclass(frozen=True)
class TeaHealingMenu:
    """子菜单显示可选的回血效果，实际回血须另有收据。"""
    observed_round: tuple[int, int]
    healing_box: Box
    return_box: Box
    evidence: tuple


def tea_healing_action(boxes, size):
    """把当前右侧卡片中的三个独立标签关联起来。区域只约束证据，点击使用实际动作的 OCR 框，标题和效果文字均不可点击。
    所有行须先通过 rows_to_boxes 的置信度和几何校验。
    """
    width, height = size
    if width <= 0 or height <= 0:
        return None
    def inside(box, roi):
        values = (box.left, box.top, box.width, box.height)
        return (all(math.isfinite(v) for v in values) and box.width > 0 and box.height > 0
                and roi[0]*width <= box.left < box.left+box.width <= roi[2]*width
                and roi[1]*height <= box.top < box.top+box.height <= roi[3]*height)
    card = [box for box in boxes if inside(box, TEA_HEALING_CARD_ROI)]
    title = unique_label_box(card, ("享用茶歇",))
    action = unique_label_box(card, ("摇一摇",))
    effects = [box for box in card if re.fullmatch(r"回复[1-9][0-9]*小队生命值",
                                                  normalized_label(box.source))]
    if title is None or action is None or len(effects) != 1:
        return None
    effect = effects[0]
    if not (inside(title, (.70, .56, .90, .64))
            and inside(effect, (.70, .68, .90, .75))
            and inside(action, (.71, .74, .89, .82))
            and title.top+title.height < effect.top < effect.top+effect.height < action.top
            and .12*height <= action.center[1]-title.center[1] <= .23*height
            and max(abs(box.center[0]-title.center[0]) for box in (effect, action)) <= .035*width
            and action.width <= .12*width and action.height <= .05*height):
        return None
    return action


class TeaBreakMixin:
    """只执行茶歇流程，共用的事件服务由 SeasonPageMixin 提供。"""

    _tea_entry_attempted = staticmethod(tea_entry_attempted)

    def _tea_board_controls(self, frame, *, panel_open=False):
        button = self._season_preparation_action(frame)
        if button is None or normalized_label(button.source) != '幕后茶歇':
            return None
        if any(normalized_label(box.source) in {'返回幕后茶歇', '返回备战界面'}
               for box in self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI)):
            return None
        # 展开选项面板后，宽裁图若读不到等级，单独从暗色等级区补读，避开下方经验分数。
        level_rois = ((TEA_PREVIEW_LEVEL_ROI, TEA_PANEL_LEVEL_ROI) if panel_open
                      else (TEA_PREVIEW_LEVEL_ROI, (.11, .80, .195, .93)))
        for roi in level_rois:
            levels = [int(match[1]) for box in self._season_boxes(frame, roi)
                      if (match := re.fullmatch(r'LV[.:]?([1-9][0-9]?)',
                                                normalized_label(box.source), re.I))]
            if levels:
                return (levels[0], button) if len(levels) == 1 and levels[0] <= 20 else None
        return None

    def _tea_panel_board_context(self, frame):
        """选项面板打开时，读取其下方茶歇整备的回合和等级。"""
        panel = self._preparation_event_panel(frame)
        if panel is None:
            return None
        title, stage, expand = panel
        # 事件面板展开后，左侧标题仍可能显示“备战阶段”。
        # 同一帧中的茶歇按钮仍可确认下层属于该事件棋盘。
        if title == '备战阶段' and expand is not None:
            return None
        controls = self._tea_board_controls(frame, panel_open=True)
        return (stage, controls[0]) if controls is not None else None

    def _tea_entry_board(self, frame, *, folded_only=False):
        """选择当前可见的展开控件，或无遮挡棋盘上的茶歇入口。"""
        if folded_only and self._preparation_expand_box(frame) is None:
            return None
        controls = self._tea_board_controls(frame)
        if controls is None:
            return None
        level, button = controls
        panel = self._preparation_event_panel(frame)
        if panel is not None:
            title, stage, expand = panel
            if title == '幕后茶歇' and expand is not None:
                return stage, level, expand
            return None
        if folded_only or self._preparation_expand_box(frame) is not None:
            return None  # 即使回合无法识别，面板仍遮挡后方棋盘。

        header = self._season_boxes(frame, TEA_PREVIEW_ROUND_ROI)
        title = unique_label_box(header, ('备战阶段',))
        rounds = [(box, value) for box in header
                  if (value := parse_preparation_round(box.source)) is not None]
        if title is None or len(rounds) != 1:
            return None
        round_box, stage = rounds[0]
        if (title.center[1] >= round_box.top
                or abs(title.center[0] - round_box.center[0]) > .025 * frame.width):
            return None
        return stage, level, button

    @staticmethod
    def _tea_submission_attempted(receipt):
        return (isinstance(receipt, dict) and type(receipt.get('confirm_attempts')) is int
            and receipt == dict(event='幕后茶歇', step='tea_submit', target='美餐时间/确认',
            choices=[TEA_ACTION_IDENTITY, TEA_HEAL_IDENTITY], confirm_attempts=1,
            input_attempted=True, confirmed=False))

    @staticmethod
    def _tea_menu_receipt(receipt):
        return (receipt is not None and receipt.get('event') == '幕后茶歇'
            and receipt.get('step') == 'tea_action' and receipt.get('target') == '摇一摇'
            and receipt.get('choices') == [TEA_ACTION_IDENTITY]
            and receipt.get('input_attempted') is True and receipt.get('confirmed') is False
            and set(receipt) <= {'event','step','target','choices','input_attempted','confirmed','confirm_attempts'}
            and type(receipt.get('confirm_attempts', 0)) is int
            and receipt.get('confirm_attempts', 0) in (0, 1))

    @staticmethod
    def _tea_healing_attempted(receipt):
        # 旧版 tea_heal 只代表已选中餐品，不能证明回血已提交。
        if not isinstance(receipt, dict):
            return False
        fields = {k:v for k,v in receipt.items() if k != 'confirm_attempts'}
        return (fields == dict(event='幕后茶歇', step='tea_heal', target='美餐时间',
                choices=[TEA_ACTION_IDENTITY, TEA_HEAL_IDENTITY], input_attempted=True, confirmed=False)
            and type(receipt.get('confirm_attempts',0)) is int
            and receipt.get('confirm_attempts',0) in (0,1))

    @staticmethod
    def _tea_action_attempted(receipt):
        # 用已验证的 choices 字段保存餐品和动作身份，_save_season_input 在后续收据中保留该值。
        return (receipt is not None and receipt.get("event") == "幕后茶歇"
                and receipt.get("step") in {"tea_action", "tea_followup", "navigation"}
                and receipt.get("choices") == [TEA_ACTION_IDENTITY]
                and receipt.get("input_attempted") is True and receipt.get("confirmed") is False)

    def _tea_healing_menu(self, frame):
        # 只复用同一帧、同一区域内已经验证的 OCR 框。分类器的广域结果覆盖整个菜单，避免再次执行同范围 OCR，也避免借用旧帧证据。
        bounds = tuple(round(v * (frame.width if i % 2 == 0 else frame.height))
                       for i, v in enumerate(TEA_MENU_ROI))
        wide = tuple(round(v * (frame.width if i % 2 == 0 else frame.height))
                     for i, v in enumerate((.08, .03, .89, .90)))
        cache = self._season_frame_cache(frame)
        boxes = ([b for b in cache[wide] if bounds[0] <= b.left
                  and b.left+b.width <= bounds[2] and bounds[1] <= b.top
                  and b.top+b.height <= bounds[3]] if wide in cache
                 else self._season_boxes(frame, TEA_MENU_ROI))
        title = unique_label_box(boxes, ("享用茶歇",))
        heal = unique_label_box(boxes, ("美餐时间",))
        effect = unique_label_box(boxes, ("回复20小队生命值",))
        back = unique_label_box(boxes, ("返回",))
        top = unique_label_box(self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI),
                               ("返回备战界面",))
        rounds = [(b, parse_preparation_round(b.source))
                  for b in self._season_boxes(frame, TEA_MENU_ROUND_ROI)]
        rounds = [(b, value) for b, value in rounds if value is not None]
        if any(b is None for b in (title, heal, effect, back, top)) or len(rounds) != 1:
            return None
        round_box, observed_round = rounds[0]
        def inside(b, roi):
            return (roi[0]*frame.width <= b.left < b.left+b.width <= roi[2]*frame.width
                and roi[1]*frame.height <= b.top < b.top+b.height <= roi[3]*frame.height)
        if not (inside(title, (.46,.125,.54,.18))
                and inside(heal, (.58,.35,.68,.40))
                and inside(effect, (.58,.42,.73,.48))
                and inside(back, (.58,.53,.66,.59))
                and top.width <= .13*frame.width and top.height <= .04*frame.height
                and heal.top+heal.height < effect.top < effect.top+effect.height < back.top
                and abs(heal.left-effect.left) <= .015*frame.width
                and abs(heal.left-back.left) <= .015*frame.width):
            return None
        return TeaHealingMenu(observed_round, heal, top,
                              (title, heal, effect, back, top, round_box))

    def _tea_selected_card(self, frame):
        """认证选中的白色卡片及其紫色 OCR 按钮。区域边界只验证证据。点击必须使用实际 OCR 框，下方独立返回项不会授权确认。
        """
        boxes = self._season_boxes(frame, TEA_SELECTED_ROI)
        labels = ('享用茶歇', '美餐时间', '回复20小队生命值', '返回', '确认')
        found = [unique_label_box(boxes, (label,)) for label in labels]
        top = unique_label_box(self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI), ('返回备战界面',))
        rounds = [(b, parse_preparation_round(b.source)) for b in
                  self._season_boxes(frame, TEA_MENU_ROUND_ROI)]
        rounds = [(b, value) for b, value in rounds if value is not None]
        if any(b is None for b in (*found, top)) or len(rounds) != 1:
            return None
        title, heal, effect, back, confirm = found
        def inside(b, roi):
            return (roi[0]*frame.width <= b.left < b.left+b.width <= roi[2]*frame.width
                and roi[1]*frame.height <= b.top < b.top+b.height <= roi[3]*frame.height)
        if not (inside(title, (.46,.125,.54,.18))
                and inside(heal, (.58,.35,.68,.40))
                and inside(effect, (.58,.42,.73,.48))
                and inside(back, (.58,.53,.66,.59))
                and inside(confirm, (.88,.42,.95,.48))
                and top.width <= .13*frame.width and top.height <= .04*frame.height
                and heal.top+heal.height < effect.top < effect.top+effect.height < back.top
                and abs(heal.left-effect.left) <= .015*frame.width
                and abs(heal.left-back.left) <= .015*frame.width
                and effect.left+effect.width < confirm.left
                and abs(effect.center[1]-confirm.center[1]) <= .015*frame.height
                and confirm.width <= .055*frame.width and confirm.height <= .045*frame.height):
            return None
        # 白色选中行要连通效果和按钮，紫色周边须属于当前按钮，下方选项行保持暗色。所有采样来自当前 OCR 几何，本身不产生输入。
        def fraction(bounds, predicate):
            pixels = list(frame.crop(tuple(round(v) for v in bounds)).convert('RGB').getdata())
            return sum(predicate(*rgb) for rgb in pixels)/len(pixels) if pixels else 0
        white = lambda r,g,b: min(r,g,b) >= 205 and max(r,g,b)-min(r,g,b) <= 40
        purple = lambda r,g,b: 80 <= r <= 190 and 70 <= g <= 190 and b >= 180 and b-r >= 30
        dark = lambda r,g,b: max(r,g,b) < 160
        gap = .012*frame.width
        row_y = effect.center[1]
        if not (fraction((effect.left+effect.width+gap, row_y-8,
                          confirm.left-gap, row_y+8), white) >= .85
                and fraction((confirm.left-12, confirm.top-4,
                              confirm.left+confirm.width+12, confirm.top+confirm.height+4), purple) >= .55
                and fraction((effect.left+effect.width+gap, back.center[1]-8,
                              confirm.left-gap, back.center[1]+8), dark) >= .85):
            return None
        return (rounds[0][1], confirm, (*found, top, rounds[0][0]))

    @staticmethod
    def _tea_unselected_card(frame, menu):
        # 未选菜单为暗色。若已经出现白色选中卡，不能仅因 OCR 漏读确认标签就再次选择。
        effect = menu.evidence[2]
        pixels = list(frame.crop((round(effect.left+effect.width+30), effect.top,
                                  round(.86*frame.width), effect.top+effect.height)).convert('RGB').getdata())
        return bool(pixels) and sum(max(rgb)<160 for rgb in pixels)/len(pixels) >= .85

    def _strong_enemy_notice(self, frame, boxes=None):
        """通过版式读取提示，允许阵营和敌人名称变化。"""
        if frame is None:
            return None
        if boxes is None:
            boxes = self._season_boxes(frame, (.43, .33, .76, .78))
        title = unique_label_box(boxes, ('强敌来袭',))
        button = unique_label_box(boxes, ('点击空白处继续',))
        if title is None or button is None:
            return None
        factions = [box for box in boxes if _box_inside(box, (.475, .41, .68, .46), frame)
                    and re.fullmatch(r'[一-龥]{2,16}', normalized_label(box.source))]
        enemies = [box for box in boxes if _box_inside(box, (.475, .45, .76, .51), frame)
                   and re.fullmatch(r'等级[1-9][0-9]{0,2}[「『（(]?[一-龥].{1,31}',
                                    normalized_label(box.source))]
        if len(factions) != 1 or len(enemies) != 1:
            return None
        faction, enemy = factions[0], enemies[0]
        if not (_box_inside(title, (.475, .34, .58, .41), frame)
                and _box_inside(button, (.44, .70, .56, .77), frame)
                and title.top + title.height < faction.top < enemy.top
                and max(abs(box.left - title.left) for box in (faction, enemy)) <= .015 * frame.width):
            return None
        pixels = self._locate_page_template(CWIMG.CLICK_BLANK, frame)
        if pixels is not None and (max(abs(a-b) for a,b in zip(pixels.center, button.center)) > 12
                or pixels.width > .12 * frame.width or pixels.height > .05 * frame.height):
            return None
        return button, (title, faction, enemy, button)

    def _tea_reward_surface(self, frame, observed_round, *, receipt=None, observed=None):
        """茶歇提交有记录后，区分奖励、教程与强敌页。区域用来核实当前像素，输入仍使用实际 OCR 框。
        后续页未知时保持现有回血收据并暂停输入。
        """
        if not self._tea_submission_attempted(receipt if receipt is not None
                else getattr(self, '_season_event_receipt', None)):
            return None
        observed=(self._observe_selection_return(frame,full_navigation=False)
                  if observed is None else observed)
        if not self._tea_reward_foreground_clear(frame,observed):
            return None
        wide = self._season_boxes(frame, (.08,.03,.89,.90))
        labels = {normalized_label(b.source) for b in wide}
        if labels & {'确认','确认选择','撤退并结算','退出并结算'}:
            return None

        if '领取茶歇奖励' in labels:
            title = unique_label_box(wide, ('领取茶歇奖励',))
            back = unique_label_box(self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI), ('返回备战界面',))
            button = unique_label_box(self._season_boxes(frame, (.469, .885, .531, .936)), ('开启',))
            stage = [(box, value) for box in self._season_boxes(frame, (.449, .028, .487, .094))
                     if (value := parse_preparation_round(box.source)) is not None]
            if (any(box is None for box in (title, back, button)) or len(stage) != 1
                    or stage[0][1] != observed_round
                    or not _box_inside(title, (.40, .15, .60, .22), frame)
                    or not _box_inside(button, (.469, .885, .531, .936), frame)
                    or abs(title.center[0] - button.center[0]) > .015 * frame.width):
                return None
            return 'tea_reward_open', button, (title, stage[0][0], back, button)

        if '强敌来袭' in labels:
            notice = self._strong_enemy_notice(frame, wide)
            return ('tea_boss_continue', *notice) if notice is not None else None
        if not ({'离开幕后茶歇前，','不要忘记领取你的奖励哦'} & labels):
            return None
        boxes = self._season_boxes(frame, (.37,.175,.66,.222))
        first = unique_label_box(boxes, ('离开幕后茶歇前，',))
        last = unique_label_box(boxes, ('不要忘记领取你的奖励哦！',))
        back = unique_label_box(self._season_boxes(frame, TEA_PREVIEW_RETURN_ROI), ('返回备战界面',))
        rounds = [(b,parse_preparation_round(b.source)) for b in self._season_boxes(frame,TEA_MENU_ROUND_ROI)]
        rounds = [(b,r) for b,r in rounds if r is not None]
        if any(b is None for b in (first,last,back)) or len(rounds)!=1 or rounds[0][1]!=observed_round:
            return None
        if not (first.left+first.width <= last.left+4
                and abs(first.center[1]-last.center[1]) <= .01*frame.height
                and .09*frame.width <= first.width <= .12*frame.width
                and .14*frame.width <= last.width <= .18*frame.width
                and max(first.height,last.height) <= .04*frame.height
                and back.width <= .13*frame.width and back.height <= .04*frame.height):
            return None
        def fraction(bounds,predicate):
            pixels=list(frame.crop(tuple(round(v) for v in bounds)).convert('RGB').getdata())
            return sum(predicate(*rgb) for rgb in pixels)/len(pixels) if pixels else 0
        cyan=lambda r,g,b: 55<=r<=175 and g>=170 and b>=155 and g-r>=35
        left,top=first.left,min(first.top,last.top)
        right,bottom=last.left+last.width,max(first.top+first.height,last.top+last.height)
        # 同时核对青色文字、对话框横边与向下的箭头，其位置取自当前文字框。
        if not (fraction((first.left,first.top,first.left+first.width,first.top+first.height),cyan)>=.10
                and fraction((last.left,last.top,right,last.top+last.height),cyan)>=.10
                and fraction((left-.015*frame.width,top-.023*frame.height,
                              right+.04*frame.width,top-.019*frame.height),cyan)>=.20
                and fraction((right+.030*frame.width,bottom+.001*frame.height,
                              right+.040*frame.width,bottom+.019*frame.height),cyan)>=.035):
            return None
        return 'tea_tutorial',last,(first,last,back,rounds[0][0])

    def _tea_intro_boxes(self, frame):
        roi = (.325, .165, .727, .259)
        boxes = tuple(b for b in self._season_boxes(frame, roi) if _box_inside(b, roi, frame))
        text = ''.join(normalized_label(b.source) for b in boxes)
        if '与伙伴对话触发特殊事件' in text and '休息一下' in text and '小队生命' in text:
            return boxes
        return ()

    def _save_tea_reversible_navigation(self, deadline):
        """退场获得核实前，茶歇导航保留已提交收据。"""
        self._check_page_navigation_deadline(deadline)
        store=self._session_store
        old=store.checkpoint
        if old is None or store._read()[0]!=old or old.season_event_receipt!=self._season_event_receipt:
            store.checkpoint=None
            raise RuntimeError('茶歇导航前存档已变化，停止恢复')
        if not store._save():
            raise RuntimeError('茶歇导航前无法保存原收据')
        self._check_page_navigation_deadline(deadline)
        if store._read()[0]!=store.checkpoint:
            store.checkpoint=None
            raise RuntimeError('茶歇导航保存后存档已变化，停止恢复')

    def _save_tea_reward_navigation(self, kind, target, deadline):
        self._save_tea_reversible_navigation(deadline)
        setattr(self, TEA_REWARD_NAVIGATION_FLAGS[kind], True)
        logger.info(f"[幕后茶歇] 在领奖流程点击「{target.source}」")

    def _tea_board_checkpoint(self, context, finished_panel):
        checkpoint = self._session_store.checkpoint
        if checkpoint is None or (checkpoint.observed_round, checkpoint.observed_level) != context:
            return None
        mode = 'overclock' if self.is_overclock else 'standard'
        if pending_tea_entry(checkpoint, self._session_fingerprint(), mode):
            return checkpoint
        # 前景处理器自行写入和清除收据。它返回后，只有同局且同棋盘才可恢复被延后的入口。
        if (finished_panel == (checkpoint.run_id, context)
                and checkpoint.season_event_receipt is None and not checkpoint.pending_actions
                and checkpoint.pending_battle_id is None and not checkpoint.finalized):
            return checkpoint
        return None

    def _finish_panel_before_entry(self, current, frame, deadline):
        self._save_tea_reversible_navigation(deadline)
        # 入口可逆。在前景处理器输入前落下自己的收据之前，保留旧入口记录，以便重启后观察到对应的一方。
        self._season_event_receipt = None
        try:
            logger.info(f"[备战事件] 先处理已展开的「{current[1]}」事件")
            return self._handle_page_overlay(current, deadline, confirmed_frame=frame)
        finally:
            checkpoint = self._session_store.checkpoint
            if self._season_event_receipt is None and checkpoint is not None:
                self._season_event_receipt = checkpoint.season_event_receipt

    def handle_tea_break(self, *, awaiting_panel=False):
        trace = []
        try:
            result = self._handle_tea_break_observe(trace, awaiting_panel=awaiting_panel)
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._capture_tea_confirmation_failure(trace, error)
            raise
        if not result:
            self._capture_tea_confirmation_failure(trace, 'bounded_or_input_authority_exhausted')
        else:
            self._startup_tea_confirmation_deadline = None
        return result

    def _handle_tea_break_observe(self, trace, *, awaiting_panel=False):
        """分别认证菜单、点选和最终提交。整个调用及启动导航共用一个有限总时限。只有读到当前步骤的新截图对后，才给该步骤 15 秒。
        过期的旧步骤不再恢复。已持久化的 tea_submit 在重启后只允许观察。
        """
        event = "幕后茶歇"
        deadline = self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS,
            getattr(self, '_startup_tea_confirmation_deadline', None))
        step_deadlines = {}
        intro_advanced = False
        previous, previous_control, previous_frame = None, None, None
        finished_panel = None
        self._season_dialog_handoff = None
        legacy = dict(event=event, step="option", target="享用茶歇",
                      input_attempted=True, confirmed=False)
        for iteration in range(40):
            receipt = self._season_event_receipt
            menu_opened = self._tea_menu_receipt(receipt)
            selected = self._tea_healing_attempted(receipt)
            submitted = self._tea_submission_attempted(receipt)
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            observation = dict(iteration=iteration+1, page='classification_incomplete',
                control=None, fresh_frame=frame is not previous_frame,
                receipt_stage=receipt.get('step') if receipt else None)
            trace.append((frame, observation))
            del trace[:-2]
            current = self._observe_selection_return(frame, full_navigation=False)
            observation['page'] = current[0]
            self._check_page_navigation_deadline(deadline)
            if receipt is not None and receipt.get('event') != event:
                return False
            fresh = frame is not None and frame is not previous_frame
            if (fresh and previous is not None and submitted
                    and self._season_departure(event, previous, current, frame=frame,
                        previous_frame=previous_frame, deadline=deadline)):
                return self._complete_season_event()
            stable = fresh and previous is not None and self._same_runtime_page(previous, current)
            previous, previous_frame = current, frame
            control, target = None, None
            if self._tea_entry_attempted(receipt) or (finished_panel is not None and receipt is None):
                if current[0] == 'preparation':
                    board = self._tea_entry_board(frame)
                    if board is not None and board[0] == self._preparation_round:
                        stage, level, target = board
                        label = normalized_label(target.source)
                        if not awaiting_panel or label == '展开':
                            control = ('tea_entry_retry', label, target.center, (stage, level))
                        else:
                            observation['waiting_for_expanded_event'] = True
                elif current[0] == 'selection_event' and current[1] != event and current[1] in self.special_events:
                    context = self._tea_panel_board_context(frame)
                    if context is not None:
                        control = ('tea_panel', current[1], (), context)
            reward=self._tea_reward_surface(frame,getattr(self,'_preparation_round',None),observed=current) if submitted else None
            if reward is not None and not getattr(self, TEA_REWARD_NAVIGATION_FLAGS[reward[0]], False):
                _,target,evidence=reward
                control=(reward[0],target.source,
                    tuple(v for b in evidence for v in (b.left,b.top,b.width,b.height)),
                    tuple(normalized_label(b.source) for b in evidence))
                # 局部奖励识别器已经认证当前页面，全局分类器仍沿用原规则并可将其视为未知页。
                stable=fresh and previous_control is not None
            if submitted and current == ('selection_event',event):
                # 阶段诊断仅提供只读信息，不会再次授权提交。
                observation['selected_card_still_visible'] = self._tea_selected_card(frame) is not None
                self._check_page_navigation_deadline(deadline)
            if current == ('selection_event',event) and not submitted:
                boxes = self._season_boxes(frame, TEA_HEALING_CARD_ROI)
                self._check_page_navigation_deadline(deadline)
                action = tea_healing_action(boxes, frame.size)
                unopened = receipt is None or receipt.get('step') in {'entry','opened'}
                reopen = ((menu_opened or selected)
                          and getattr(self,'_startup_tea_allow_menu_reopen',False))
                intro = self._tea_intro_boxes(frame) if action is not None else ()
                if intro:
                    if not intro_advanced:
                        target = max(intro, key=lambda b: b.width)
                        control = ('tea_intro', '茶歇说明', tuple(v for b in intro for v in b.center),
                                   tuple(normalized_label(b.source) for b in intro))
                elif action is not None and (unopened or receipt == legacy or reopen):
                    target = action
                    evidence = sorted((normalized_label(b.source), b.center) for b in boxes
                        if normalized_label(b.source) in {'享用茶歇','摇一摇'}
                        or re.fullmatch(r'回复[1-9][0-9]*小队生命值', normalized_label(b.source)))
                    control = ('tea_reopen' if reopen else 'tea_action', target.source,
                        tuple(v for _,center in evidence for v in center),tuple(t for t,_ in evidence))
                elif selected and action is None:
                    card = self._tea_selected_card(frame)
                    self._check_page_navigation_deadline(deadline)
                    observed_round = getattr(self,'_preparation_round',None)
                    if card is not None and card[0] == observed_round:
                        target, evidence = card[1:]
                        control = ('tea_submit', '美餐时间/确认',
                            tuple(v for b in evidence for v in (b.left,b.top,b.width,b.height)),
                            tuple(normalized_label(b.source) for b in evidence))
                    elif card is None and getattr(self,'_startup_tea_allow_reselect',False):
                        menu = self._tea_healing_menu(frame)
                        # 只有与存档完全一致的未选菜单才允许可逆地重选，局部已选卡不足以授权。
                        if (menu is not None and menu.observed_round == observed_round
                                and not any(normalized_label(b.source) == '确认'
                                    for b in self._season_boxes(frame, TEA_SELECTED_ROI))
                                and self._tea_unselected_card(frame, menu)):
                            target, evidence = menu.healing_box, menu.evidence
                            control = ('tea_reselect', target.source,
                                tuple(v for b in evidence for v in (b.left,b.top,b.width,b.height)),
                                tuple(normalized_label(b.source) for b in evidence))
                elif menu_opened and action is None:
                    menu = self._tea_healing_menu(frame)
                    self._check_page_navigation_deadline(deadline)
                    observed_round = getattr(self,'_preparation_round',None)
                    if (menu is not None and menu.observed_round == observed_round):
                        target = menu.healing_box
                        control = ('tea_heal', target.source,
                            tuple(v for b in menu.evidence for v in (b.left,b.top,b.width,b.height)),
                            tuple(normalized_label(b.source) for b in menu.evidence))
                elif not (unopened or receipt == legacy or menu_opened or selected):
                    return False
            observation['control'] = control[0] if control else None
            if (stable and control is not None and previous_control is not None
                    and control[:2] == previous_control[:2] and control[3] == previous_control[3]
                    and len(control[2]) == len(previous_control[2])
                    and all(abs(a-b) <= 12 for a,b in zip(control[2],previous_control[2]))):
                kind = control[0]
                if kind in ('tea_entry_retry', 'tea_panel'):
                    checkpoint = self._tea_board_checkpoint(control[3], finished_panel)
                    if checkpoint is None:
                        return False
                    if kind == 'tea_panel':
                        if not self._finish_panel_before_entry(current, frame, deadline):
                            return False
                        awaiting_panel = False
                        logger.info(f"[幕后茶歇] 「{current[1]}」已退场，重新识别本回合的茶歇入口")
                        finished_panel = (checkpoint.run_id, control[3])
                        previous, previous_control, previous_frame = None, None, None
                        continue
                if kind == 'tea_entry_retry' or kind not in step_deadlines:
                    step_deadlines[kind] = self._page_navigation_limit(
                        self.EVENT_TRANSITION_TIMEOUT, deadline)
                active = step_deadlines[kind]
                self._check_page_navigation_deadline(active)
                if kind not in ('tea_entry_retry', 'tea_intro') and kind not in TEA_REWARD_NAVIGATION_FLAGS:
                    self._invalidate_selection_event_evidence(event)
                self._check_page_navigation_deadline(active)
                if kind == 'tea_entry_retry':
                    label = control[1]
                    key = (checkpoint.run_id, stage, label)
                    if getattr(self, '_tea_entry_retry_key', None) != key:
                        self._tea_entry_retry_key, self._tea_entry_retries = key, 0
                    if self._tea_entry_retries >= 2:
                        logger.warning(f"[幕后茶歇] {stage[0]}-{stage[1]} 点击「{label}」两次后界面仍未变化")
                        return False
                    self._save_tea_reversible_navigation(active)
                    if receipt is None:
                        self._save_season_input(event, 'entry', event)
                    awaiting_panel = label == '展开'
                    self._tea_entry_retries += 1
                    logger.info(f"[幕后茶歇] {stage[0]}-{stage[1]} Lv.{level} 点击「{label}」"
                                f"（{self._tea_entry_retries}/2）")
                elif kind == 'tea_intro':
                    self._save_tea_reversible_navigation(active)
                    intro_advanced = True
                    if menu_opened:
                        self._startup_tea_allow_menu_reopen = True
                    logger.info("[幕后茶歇] 双帧确认开场教学气泡，点击说明后重新识别选项")
                elif kind in TEA_REWARD_NAVIGATION_FLAGS:
                    self._save_tea_reward_navigation(kind, target, active)
                elif kind in {'tea_reopen','tea_reselect'}:
                    # 可逆导航保留点选和菜单收据，包括旧版的实际 confirm_attempts=1。
                    if not self._record_checkpoint():
                        raise RuntimeError("茶歇可逆导航前无法保存原收据")
                    if kind == 'tea_reopen': self._startup_tea_allow_menu_reopen = False
                    else: self._startup_tea_allow_reselect = False
                else:
                    choices = ([TEA_ACTION_IDENTITY] if kind == 'tea_action'
                               else [TEA_ACTION_IDENTITY,TEA_HEAL_IDENTITY])
                    details = dict(confirm_attempts=1) if kind == 'tea_submit' else {}
                    if kind == 'tea_submit':
                        for flag in TEA_REWARD_NAVIGATION_FLAGS.values():
                            setattr(self, flag, False)
                    self._save_season_input(event,kind,control[1],choices=choices,**details)
                self._check_page_navigation_deadline(active)
                if not self.operator.click_box(target,after_sleep=.4):
                    return False
                previous, previous_control, previous_frame = None, None, None
            else:
                previous_control = control if fresh else None
            self.operator.sleep(min(.25,max(0,deadline-time.monotonic())))
        return False

    def _capture_tea_confirmation_failure(self, trace, reason):
        """只使用最后已读的截图对及有限的同帧 OCR。"""
        vision = getattr(self, '_vision', None)
        if not getattr(vision, 'diagnostics_enabled', False) or not trace or trace[-1][0] is None:
            return
        self._check_stop()
        try:
            frame = trace[-1][0]
            evidence = dict(stage='tea_selection_or_final_submission', reason=str(reason)[:240],
                observations=[entry[1] for entry in trace], validated_ocr=[],
                receipt=self._season_event_receipt)
            if getattr(self, '_season_cached_frame', None) is frame:
                for roi, boxes in list(getattr(self, '_season_cached_boxes', {}).items())[-4:]:
                    evidence['validated_ocr'].append(dict(roi=roi, rows=[dict(text=str(b.source)[:48],
                        box=[b.left,b.top,b.width,b.height]) for b in boxes[:6]]))
            while len(json.dumps(evidence, ensure_ascii=False, indent=2).encode('utf-8')) > 5000:
                if not evidence['validated_ocr']:
                    break
                evidence['validated_ocr'].pop()
            vision.capture_sample('tea_healing_unconfirmed', dict(evidence=evidence), critical=True, frame=frame,
                related_images=(('previous_tea_frame',trace[-2][0]),) if len(trace)>1 else ())
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception:
            self._check_stop()

    def _tea_reward_foreground_clear(self, frame, observed):
        """已出现前景弹窗时，它的优先级高于局部奖励判断。"""
        if (observed[0] not in {'unknown','advance'}
                or (observed[0]=='advance' and observed[1][0]!='点击空白处关闭')
                or self._equipment_choice_pending is not None
                or self._selection_event_pending is not None):
            return False
        if any(self._locate_page_template(template,frame) is not None for template in (
                IMG.ENSURE,IMG.ENSURE2,CWIMG.WITHDRAW_AND_SETTLE,CWIMG.SELECT_SIMPLE_EQUIPMENT,
                CWIMG.EQUIPMENT_TRACKING_TITLE)):
            return False
        equipment=self._read_equipment_choice(frame)
        return equipment is None or (not equipment.present and not equipment.matched)
