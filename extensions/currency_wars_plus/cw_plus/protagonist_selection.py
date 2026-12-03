# Yukki/ssyb：角色优先级决定候选顺序，预览、实际拖动和提交结果各有独立的证据。
"""处理主角节点的左侧效果、优先角色、拖动和确认。沿用宿主规则，遇到替换提示时放弃该角色并尝试下一候选。
Plus 以当前标签和拖动目标为证据，保存被拒绝角色，并避免重放结果未明的拖动或确认。
通过原事件分派回到 battle()，此节点不增加战斗场次。
"""
from __future__ import annotations
import json
import math
from functools import lru_cache, wraps
from pathlib import Path
from dataclasses import dataclass
from dataclasses import asdict, replace
import re
import time
import uuid
from loguru import logger
from .characters import Characters
from .season_common import unique_label_box, normalized_label, rows_to_boxes
from .logic import SlotState
from .policy import parse_preparation_round
from .protagonist_vision import (FRONT_CENTERS, front_portrait, target_matches, confirm_enabled,
    target_evidence, confirm_evidence)
from .protagonist_diagnostics import ProtagonistDiagnosticsMixin
from .protagonist_replacement import (MODAL_ROI, read_replacement_page,
    replacement_page_hint, same_replacement_page)


DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK = True
PROTAGONIST_RETURN_ROI = (.83, .025, .995, .10)
PROTAGONIST_LEVEL_ROI = (.115, .78, .195, .905)
PROTAGONIST_DIM_LEVEL_ROI = (247/1920, 889/1080, 350/1920, 935/1080)
PROTAGONIST_LEVEL_LABEL = re.compile(r'LV[.:]?([1-9][0-9]?)', re.I)


def guard_protagonist_startup(method):
    """会话建立失败时撤销已提交拖动的操作授权。"""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        self.__dict__.pop('_protagonist_effect_resume_context', None)
        self.__dict__.pop('_protagonist_drag_resume_authorized', None)
        self.__dict__.pop('_protagonist_replacement_resume_authorized', None)
        try:
            return method(self, *args, **kwargs)
        except BaseException as error:
            self.__dict__.pop('_protagonist_effect_resume_context', None)
            self.__dict__.pop('_protagonist_drag_resume_authorized', None)
            self.__dict__.pop('_protagonist_drag_resume_navigation', None)
            self.__dict__.pop('_protagonist_replacement_resume_authorized', None)
            self.__dict__.pop('_protagonist_replacement_resume_navigation', None)
            if getattr(self, '_protagonist_diagnostic_state', None) is not None:
                try:
                    self._protagonist_diagnostics_finish('startup_exception', exception=error)
                except BaseException:
                    pass  # 诊断失败时保留原有的停止信号或错误。
            raise
    return guarded


def parse_protagonist_priority(value, lookup_character):
    """核验可选的精确角色名排序，阵容优先级沿用原配置。"""
    if not isinstance(value, str):
        raise ValueError('special_events.选择主角 必须是用 > 分隔角色名的字符串')
    if not value.strip():
        return ()
    names = []
    for raw_name in value.replace('＞', '>').split('>'):
        name = raw_name.strip()
        if not name:
            raise ValueError('special_events.选择主角 的优先级角色不能为空')
        character = lookup_character(name)
        if (character is None or character.is_npc or character.is_locked
                or getattr(character, 'is_hidden', False)):
            raise ValueError(f'special_events.选择主角 包含不可配置的角色：{name}')
        if character.name in names:
            raise ValueError(f'special_events.选择主角 包含重复角色：{character.name}')
        names.append(character.name)
    return tuple(names)


@lru_cache(maxsize=1)
def spotlight_names():
    catalogue = json.loads(Path(__file__).with_name('season_47_spotlights.json').read_text(encoding='utf-8'))
    if catalogue.get('game_version') != '4.7' or catalogue.get('season_id') != '2':
        raise ValueError('主角光环目录赛季不符')
    return frozenset(item['name'] for item in catalogue['spotlights'])


@dataclass(frozen=True)
class ProtagonistPreparationPreview:
    observed_round: tuple[int, int]
    observed_level: int
    button: object
    evidence: tuple


class ProtagonistSelectionMixin(ProtagonistDiagnosticsMixin):
    """使用现有收据规则，独立处理主角选择交互。"""

    # 遇到替换可能要重新预览整份阵容并选择第二个角色，然后才核对确认和退场。
    PROTAGONIST_FLOW_SECONDS = 300
    # 恢复中可能重新查看阵容并完成选择，再核对后续页。整段流程共用一个截止时间。
    PROTAGONIST_RECEIPT_RECOVERY_SECONDS = PROTAGONIST_FLOW_SECONDS

    def _protagonist_deadline(self):
        # 调用方的硬时限始终有效，主角事件跨越进入、检查、选择和恢复保留自己的截止时间。
        if not hasattr(self, '_protagonist_flow_deadline'):
            self._protagonist_flow_deadline = time.monotonic() + self.PROTAGONIST_FLOW_SECONDS
        return self._page_navigation_limit(self.PROTAGONIST_FLOW_SECONDS, self._protagonist_flow_deadline)

    def _has_pending_protagonist_event(self):
        receipt = getattr(self, '_season_event_receipt', None)
        return receipt is not None and receipt['event'] == '选择主角'

    @staticmethod
    def _is_protagonist_overlay(observed):
        return (observed == ('selection_event', '选择主角')
            or observed[0] in ('protagonist_preview', 'protagonist_replacement'))

    def _clear_protagonist_flow(self):
        self._clear_protagonist_identity()
        for name in ('_protagonist_flow_deadline', '_protagonist_roster', '_protagonist_roster_evidence',
                     '_protagonist_roster_return_used', '_protagonist_return_preview',
                     '_protagonist_entry_retry_used', '_protagonist_recovery_attempted',
                     '_protagonist_preview_returns',
                     '_protagonist_last_blocker', '_protagonist_drag_portraits',
                     '_protagonist_drag_resume_authorized', '_protagonist_replacement_resume_authorized',
                     '_protagonist_effect_resume_context', '_protagonist_unfinished_confirm_targets'):
            self.__dict__.pop(name, None)

    def _enter_protagonist_selection(self, button):
        """从当前整备动作经双帧核验后进入。"""
        if (button is None or normalized_label(button.source) != '选择主角'
                or self._season_event_receipt is not None):
            return False
        deadline = self._protagonist_deadline()
        self._check_page_navigation_deadline(deadline)
        self._seed_protagonist_roster()
        self._check_page_navigation_deadline(deadline)
        self._save_season_input('选择主角', 'entry', '选择主角')
        self._check_page_navigation_deadline(deadline)
        if not self.operator.click_box(button, after_sleep=.5):
            return False
        return self.special_events['选择主角'][1]()

    def _dispatch_protagonist_overlay(self, observed):
        phase, payload = observed
        receipt = self._season_event_receipt
        if receipt is not None and not self._has_pending_protagonist_event():
            return False
        if phase == 'protagonist_replacement' and (
                receipt is None or receipt['step'] not in ('confirm', 'replacement_cancel')):
            return False
        if phase == 'protagonist_preview' and (receipt is None or (
                receipt['step'] not in ('entry', 'opened')
                and not (receipt['step'] == 'replacement_cancel'
                         and getattr(self, '_protagonist_replacement_resume_authorized', False))
                and not (receipt['step'] == 'drag'
                         and getattr(self, '_protagonist_drag_resume_authorized', False))
                and not self._can_resume_protagonist_effect(receipt, payload))):
            return False
        # 运行时定位器只识别前景页面，原生处理器在输入前仍独立核验新帧中的控件。
        return self.special_events['选择主角'][1]()

    def _protagonist_recovery_available(self):
        return (not getattr(self, '_protagonist_recovery_attempted', False)
                and time.monotonic() < self._protagonist_deadline())

    def _recover_protagonist_event(self):
        """恢复页面导航前只核实原交易一次。"""
        if not self._protagonist_recovery_available():
            logger.warning('[主角事件恢复] 已达补核次数或事件时限，保留原收据')
            return False
        self._protagonist_recovery_attempted = True
        logger.info(f'[主角事件恢复] 待核实步骤={self._season_event_receipt["step"]}，沿用事件截止')
        return self.special_events['选择主角'][1]()

    def _protagonist_replacement_boxes(self, frame):
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return ()
        cache = self._season_frame_cache(frame)
        if 'protagonist_replacement_boxes' not in cache:
            # 先做低开销的只读面板检查，避免在普通商店帧上使用大范围 OCR。输入前仍须由下方完整的文字和控件读取认证当前弹窗。
            if callable(getattr(frame, 'crop', None)):
                pixels = frame.crop((round(.30*frame.width), round(.36*frame.height),
                    round(.70*frame.width), round(.55*frame.height))).resize((16, 10)).convert('RGB')
                neutral = sum(min(p) >= 170 and max(p)-min(p) <= 55 for p in pixels.getdata())
                if neutral < 120:
                    cache['protagonist_replacement_boxes'] = ()
                    return ()
            cache['protagonist_replacement_boxes'] = tuple(self._season_boxes(frame, MODAL_ROI))
        return cache['protagonist_replacement_boxes']

    def _protagonist_replacement(self, frame):
        return read_replacement_page(frame, self._protagonist_replacement_boxes(frame))

    def _protagonist_replacement_hint(self, frame):
        return replacement_page_hint(frame, self._protagonist_replacement_boxes(frame))

    @staticmethod
    def _same_protagonist_replacement(first, second):
        return same_replacement_page(first, second)

    def _protagonist_candidate_order(self):
        """优先使用事件配置的明确排序，其次使用攻略 JSON 原有的姓名顺序。"""
        return tuple(dict.fromkeys((*getattr(self, '_protagonist_priority', ()),
                                    *self.strategy_characters)))

    @staticmethod
    def _protagonist_observed_confirm_preview(receipt):
        return (isinstance(receipt, dict) and receipt.get('event') == '选择主角'
                and receipt.get('step') == 'opened' and receipt.get('target') == ''
                and receipt.get('input_attempted') is False and receipt.get('confirmed') is False
                and isinstance(receipt.get('choices'), list) and len(receipt['choices']) == 1
                and isinstance(receipt.get('rejected'), list) and bool(receipt['rejected']))

    def _protagonist_candidates(self, frame, previous_frame, receipt):
        available = {}
        unstable_names = set()
        order = self._protagonist_candidate_order()
        rejected = set(receipt.get('rejected', ()))
        for index, name, priority in getattr(self, '_protagonist_roster', ()):
            char = self._lookup_known_character(name)
            if (char is not None and not char.is_npc and not char.is_locked
                    and not getattr(char, 'is_hidden', False) and name not in rejected):
                if self._protagonist_same_portrait(frame, previous_frame, index):
                    available[name] = (index, name, priority)
                else:
                    unstable_names.add(name)
        partial = getattr(self, '_protagonist_partial_roster', None)
        if partial is not None:
            target, index = partial['target'], partial['index']
            observed = (self._observations['on_field'][index]
                if 0 <= index < len(self._observations['on_field'])
                and index < len(self.on_field_area) else None)
            reasons = []
            if (getattr(self, '_protagonist_identity_verified_context', None) != partial['context']
                    or order != partial['order']
                    or tuple(receipt.get('rejected', ())) != partial['rejected']
                    or tuple(receipt.get('choices', ())) != partial['choices']
                    or receipt.get('event') != '选择主角' or receipt.get('confirmed') is not False):
                reasons.append('partial_selection_context_changed')
            if partial['scope'] == 'authorized_pending_drag':
                if (receipt.get('step') != 'drag' or receipt.get('target') != target
                        or not getattr(self, '_protagonist_drag_resume_authorized', False)):
                    reasons.append('partial_pending_drag_authority_changed')
            elif receipt.get('step') not in ('opened', 'effect', 'replacement_cancel'):
                reasons.append('partial_selection_step_changed')
            if (observed is None or not self._fresh_protagonist_identity(index, observed)
                    or getattr(observed.character, 'name', None) != target):
                reasons.append('partial_required_identity_not_fresh')
            if target not in available or available[target][0] != index:
                reasons.append('partial_required_portrait_not_stable_or_selectable')
            if reasons:
                from loguru import logger
                details = dict(scope=partial['scope'], required=target, index=index,
                    actual_available=list(available), blocked_by=reasons)
                self._protagonist_partial_candidate_blocker = details
                logger.info('[主角候选认证] ' + json.dumps(details, ensure_ascii=False))
                self._protagonist_identity_blocker('partial_candidate:' + ','.join(reasons))
                return []
            self.__dict__.pop('_protagonist_partial_candidate_blocker', None)
            return [available[target]]
        configured = [available[name] for name in order if name in available]
        if configured or not getattr(self, '_protagonist_frontline_fallback', DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK):
            return configured
        # 清理部分恢复状态后，重试可保留既有阵容。
        evidence = getattr(self, '_protagonist_roster_evidence', {})
        if (evidence.get('scope') != 'complete_frontline' or evidence.get('accepted') is not True
                or unstable_names.intersection(order)):
            return []
        return sorted(available.values(), key=lambda candidate: (-candidate[2], candidate[0]))

    def _protagonist_preview_marker(self, frame):
        return unique_label_box(self._season_boxes(frame, PROTAGONIST_RETURN_ROI),
                                ('返回主角选择',))

    def _protagonist_preview_hint(self, frame):
        """弱识别、重复或拆行的返回文字仅能阻挡整备，不能作为输入依据。"""
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return False
        cache = self._season_frame_cache(frame)
        if 'protagonist_preview_hint' in cache:
            return cache['protagonist_preview_hint']
        boxes = self._season_boxes(frame, PROTAGONIST_RETURN_ROI)
        text = ''.join(normalized_label(b.source) for b in sorted(boxes, key=lambda b: (b.top,b.left)))
        found = '返回主角' in text
        if not found and callable(getattr(frame, 'crop', None)):
            observation = cache.get('protagonist_return_rows')
            if observation is None:
                # 严格读取可能在返回任何行之前失败。保留弱读取的重试机会，后续错误按原样传播。
                bounds = tuple(round(v*(frame.width if i%2 == 0 else frame.height))
                               for i,v in enumerate(PROTAGONIST_RETURN_ROI))
                crop = frame.crop(bounds)
                rows = self._vision._engine_ocr(crop, minimum_confidence=.5)
                observation = rows, crop.size
            rows, size = observation
            weak = rows_to_boxes(rows, (0,0), size, confidence=.5)
            text = ''.join(normalized_label(b.source) for b in sorted(weak, key=lambda b: (b.top,b.left)))
            found = '返回主角' in text
        cache['protagonist_preview_hint'] = found
        return found

    def _protagonist_confirmed_board(self, frame, checkpoint):
        button = self._season_preparation_action(frame)
        if button is None or normalized_label(button.source) != "出战":
            return False
        header = self._preparation_header(frame, (.205, .02, .285, .105), ("备战阶段",))
        levels = [int(m[1]) for box in self._season_boxes(frame, (.11, .80, .195, .93))
                  if (m := re.fullmatch(r"LV[.:]?([1-9][0-9]?)", normalized_label(box.source), re.I))]
        return (header is not None and header[1] == checkpoint.observed_round
                and levels == [checkpoint.observed_level] and not self._protagonist_preview_hint(frame)
                and self._observe_selection_return(frame)[0] == "preparation")

    def _boss_protagonist_entry_pair(self, deadline):
        """必经的强敌入口会在商店变暗时显示当前回合和等级。"""
        previous = None
        previous_frame = None
        for _ in range(2):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            button = self._season_preparation_action(frame)
            if button is None or normalized_label(button.source) != "选择主角":
                return None
            header = self._preparation_header(frame, (.105,.02,.20,.135), ("首领节点",))
            if not header or self._protagonist_preview_hint(frame):
                return None
            levels = [int(m[1]) for b in self._season_boxes(frame, (.115,.78,.195,.905))
                      if (m := re.fullmatch(r"LV[.:]?([1-9][0-9]?)", normalized_label(b.source), re.I))]
            if len(levels) != 1 or levels[0] > 20:
                return None
            current = (header[1], levels[0], button.center)
            if (frame is not previous_frame and previous is not None
                    and current[:2] == previous[:2]
                    and max(abs(a-b) for a,b in zip(current[2], previous[2])) <= 12):
                self._check_page_navigation_deadline(deadline)
                return current[0], current[1], button
            previous, previous_frame = current, frame
        return None

    def _dim_protagonist_level(self, frame, level_boxes):
        bounds = tuple(round(value * size) for value, size in zip(
            PROTAGONIST_DIM_LEVEL_ROI, frame.size * 2))
        # 备用裁图从经验进度分数上方读取等级。按暗色样式读取前先核对经验面板标题。
        purchase = unique_label_box(level_boxes, ('购买经验',))
        panel_matches = (purchase is not None
            and bounds[0] <= purchase.center[0] <= bounds[2]
            and 0 <= bounds[1] - (purchase.top + purchase.height) <= .03 * frame.height)
        blue = frame.crop(bounds).convert('RGB').getchannel('B')
        scale = 3
        readings = []
        # 其他配色继续用原读取。两种对比模式都得到高置信度的等级时，读数必须一致。
        for threshold in ((50, 80) if panel_matches else (50,)):
            contrast = blue.point(lambda pixel: 255 if pixel > threshold else 0)
            image = contrast.resize((blue.width * scale, blue.height * scale)).convert('RGB')
            rows = self._vision._engine_ocr(image, minimum_confidence=.9)
            candidates = []
            for box in rows_to_boxes(rows, (0, 0), image.size):
                match = PROTAGONIST_LEVEL_LABEL.fullmatch(normalized_label(box.source))
                if match is None:
                    continue
                physical = type(box)(
                    bounds[0] + round(box.left / scale), bounds[1] + round(box.top / scale),
                    round(box.width / scale), round(box.height / scale), source=box.source)
                candidates.append((physical, int(match[1])))
            if len(candidates) > 1:
                return None
            readings.extend(candidates)
        if not readings or len({level for _, level in readings}) != 1:
            return None
        return readings[0]

    def _protagonist_preview(self, frame):
        """只读阵容预览独立显示回合和等级。变暗的商店不能运营，此读取器也不会打开预览或借用存档上下文。局部预览标记继续阻止普通整备。
        """
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return None
        button = self._protagonist_preview_marker(frame)
        if button is None or button.width > .14*frame.width or button.height > .05*frame.height:
            return None
        for template in (*getattr(self, '_protagonist_modal_templates', ()),
                         *getattr(self, '_protagonist_confirmation_templates', ())):
            if self._locate_page_template(template, frame) is not None:
                return None
        round_boxes = self._season_boxes(frame, (.205, .02, .285, .105))
        phase = unique_label_box(round_boxes, ('备战阶段',))
        rounds = [(box, parse_preparation_round(box.source)) for box in round_boxes]
        rounds = [(box, value) for box,value in rounds if value is not None]
        if len(rounds) != 1:
            return None
        round_box, observed_round = rounds[0]
        if phase is None:
            if '备战阶段' not in normalized_label(round_box.source):
                return None
            phase = round_box
        elif (phase.top+phase.height > round_box.top+4
                or abs(phase.center[0]-round_box.center[0]) > .025*frame.width):
            return None
        # 投资节点预览可能透出底层棋盘的“出战”文字。
        # 只有通过核验的右上角返回按钮可接收输入。
        action = unique_label_box(self._season_boxes(frame, (.90, .65, .98, .75)), ('选择主角', '出战'))
        if action is None or round_box.width > .08*frame.width:
            return None
        level_boxes = self._season_boxes(frame, PROTAGONIST_LEVEL_ROI)
        levels = [(box, int(match[1])) for box in level_boxes
                  if (match := PROTAGONIST_LEVEL_LABEL.fullmatch(normalized_label(box.source)))]
        if not levels and callable(getattr(frame, 'crop', None)):
            dim_level = self._dim_protagonist_level(frame, level_boxes)
            if dim_level is not None:
                levels.append(dim_level)
        if len(levels) != 1:
            return None
        level_box, level = levels[0]
        if (not 1 <= level <= 20 or not 0 < level_box.width <= .075*frame.width
                or not 0 < level_box.height <= .07*frame.height):
            return None
        return ProtagonistPreparationPreview(observed_round, level, button,
            (button, phase, round_box, level_box, action))

    @staticmethod
    def _same_protagonist_preview(first, second):
        return (first is not None and second is not None
            and first.observed_round == second.observed_round
            and first.observed_level == second.observed_level
            and len(first.evidence) == len(second.evidence)
            and all(normalized_label(a.source) == normalized_label(b.source)
                and max(abs(x-y) for x,y in zip(a.center,b.center)) <= 12
                for a,b in zip(first.evidence,second.evidence)))

    def _read_protagonist_preview_pair(self, deadline):
        previous = previous_frame = None
        for _ in range(12):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            current = self._protagonist_preview(frame)
            self._check_page_navigation_deadline(deadline)
            if frame is not previous_frame and self._same_protagonist_preview(previous, current):
                return current
            previous, previous_frame = current, frame
            self.operator.sleep(.15)
        return None

    def _protagonist_read_frame(self, frame):
        """读取真实标题和控件。头像卡上的角色身份由独立校验提供。"""
        result = dict(matched=False, title=None, back=None, confirm=None, effect=None)
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return result
        boxes = self._season_probe_boxes(frame)
        title = unique_label_box(boxes, ("选择一个角色获得主角光环", "选择主角", "主角光环"))
        confirm = unique_label_box(boxes, ("确认", "确认选择", "确认主角", "确认选择主角"))
        if title is None or confirm is None:
            return result
        if not (.32*frame.width <= title.left < title.left+title.width <= .70*frame.width
                and .03*frame.height <= title.top < title.top+title.height <= .13*frame.height
                and .36*frame.width <= confirm.center[0] <= .65*frame.width
                and .84*frame.height <= confirm.center[1] <= .92*frame.height):
            return result
        back = unique_label_box(self._season_boxes(frame, PROTAGONIST_RETURN_ROI), ("返回备战界面",))
        if normalized_label(title.source) == "选择一个角色获得主角光环" and back is None:
            return result
        # 替换或放弃弹窗显示时，背景控件不可操作。
        for template in (getattr(self, '_protagonist_modal_templates', ())):
            if self._locate_page_template(template, frame) is not None:
                return result
        # 排除当前已知底部按钮本身，再查找是否还有放弃或替换之类的其他通用确认框。
        button = type(confirm)(round(.388*frame.width), round(.854*frame.height),
            round(.214*frame.width), round(.062*frame.height), source='主角确认区')
        for template in getattr(self, '_protagonist_confirmation_templates', ()):
            if (self._locate_page_template(template, frame) is not None
                    and self._confirmation_outside_event_button(template, frame, button)):
                return result
        receipt = getattr(self, '_season_event_receipt', None) or {}
        choices = receipt.get('choices') if receipt.get('event') == '选择主角' else None
        allowed = spotlight_names()
        if choices:
            allowed = allowed.intersection(choices)
        effect = None
        for region in ((.10, .35, .33, .44), (.67, .35, .90, .44)):
            effects = [box for box in self._season_boxes(frame, region) if box.source in allowed]
            if len(effects) == 1:
                effect = effects[0]
                break
        result.update(matched=True, title=title, back=back, confirm=confirm, effect=effect)
        return result

    @staticmethod
    def _same_protagonist_page(first, second):
        if not first or not second or not first['matched'] or not second['matched']:
            return False
        for name in ('title', 'back', 'confirm', 'effect'):
            a, b = first[name], second[name]
            if a is None or b is None:
                if a is not b:
                    return False
            elif (normalized_label(a.source) != normalized_label(b.source)
                    or max(abs(x-y) for x,y in zip(a.center,b.center)) > 12):
                return False
        return True

    def _clear_protagonist_identity(self):
        for name in ('_protagonist_identity_receipts', '_protagonist_identity_scan_context',
                     '_protagonist_identity_verified_context', '_protagonist_partial_roster',
                     '_protagonist_partial_candidate_blocker', '_protagonist_partial_cancel_proof'):
            self.__dict__.pop(name, None)

    def _record_protagonist_identity(self, observation, *, observed_at):
        """保留本次预览扫描实际读到的姓名，星级仍待独立确认。"""
        context = getattr(self, '_protagonist_identity_scan_context', None)
        index = observation.slot_index
        receipts = getattr(self, '_protagonist_identity_receipts', {})
        receipts.pop(index, None)
        char = observation.character
        if (context is None or self._pending_move is not None
                or not 0 <= index < len(self.on_field_area)
                or observation.state != SlotState.KNOWN or observation.evidence != 'name_match'
                or char is None or char.is_npc or char.is_locked or getattr(char, 'is_hidden', False)
                or self._lookup_known_character(char.name) is not char
                or not math.isfinite(observed_at)):
            return
        receipts[index] = (observation, observed_at, tuple(self.on_field_area[index]), context)
        self._protagonist_identity_receipts = receipts

    def _fresh_protagonist_identity(self, index, observation):
        receipt = getattr(self, '_protagonist_identity_receipts', {}).get(index)
        context = getattr(self, '_protagonist_identity_verified_context', None)
        char = observation.character
        if (receipt is None or context is None or receipt[0] is not observation
                or receipt[3] != context or receipt[2] != tuple(self.on_field_area[index])
                or observation.slot_index != index or self._pending_move is not None
                or ('on_field', index) in self._dirty_slots
                or observation.state != SlotState.KNOWN or observation.evidence != 'name_match'
                or char is None or char.is_npc or char.is_locked or getattr(char, 'is_hidden', False)
                or self._lookup_known_character(char.name) is not char
                or not math.isfinite(receipt[1])):
            return False
        age = time.monotonic() - receipt[1]
        return 0 <= age < self.preparation_budget['field_refresh_seconds']

    def _protagonist_identity_blocker(self, reason):
        slots = []
        for index, obs in enumerate(self._observations['on_field']):
            slots.append(f'{index}:{obs.state.name}/{getattr(obs.character, "name", "")}'
                f'/stars={obs.stars}/global_fresh={not self._slot_needs_scan("on_field", index)}'
                f'/name_fresh={self._fresh_protagonist_identity(index, obs)}')
        self._protagonist_last_blocker = reason + '; ' + '; '.join(slots)
        return False

    def _seed_protagonist_roster(self):
        """只冻结本次新读出的前台身份，隐藏格、NPC 和后台不计入。"""
        self._protagonist_roster = ()
        self.__dict__.pop('_protagonist_partial_roster', None)
        if self._pending_move is not None:
            return False
        candidates, fresh_candidates, missing = [], [], []
        known_names = []
        for index, observation in enumerate(self._observations['on_field']):
            fresh = self._fresh_protagonist_identity(index, observation)
            current = not self._slot_needs_scan('on_field', index) or fresh
            if observation.state == SlotState.EMPTY and current:
                continue
            char = observation.character
            if observation.state == SlotState.KNOWN and char is not None:
                known_names.append(char.name)
            if (observation.state != SlotState.KNOWN or char is None
                    or char.is_npc or char.is_locked or getattr(char, 'is_hidden', False)
                    or not current):
                missing.append(index)
                continue
            item = (index, char.name, char.priority or 0)
            candidates.append(item)
            if fresh:
                fresh_candidates.append(item)
        receipt = getattr(self, '_season_event_receipt', None)
        rejected = (receipt.get('rejected', ()) if isinstance(receipt, dict) else ())
        order = self._protagonist_candidate_order()
        remaining = []
        for name in order:
            char = self._lookup_known_character(name)
            if (char is not None and not char.is_npc and not char.is_locked
                    and not getattr(char, 'is_hidden', False) and name not in rejected):
                remaining.append(name)
        top = remaining[0] if remaining else None
        scope = 'complete_frontline'

        def decision(reason, *, accepted=False, roster=()):
            details = dict(scope=scope, configured_order=list(order), top_remaining=top,
                unknown_indices=[i for i, o in enumerate(self._observations['on_field'])
                    if o.state == SlotState.UNKNOWN], unverified_indices=list(missing),
                available=[name for _, name, _ in (fresh_candidates if missing else candidates)],
                selected=(receipt.get('target') if scope == 'authorized_pending_drag'
                    else top) if accepted and missing else None,
                accepted=accepted, reason=reason)
            self._protagonist_roster_evidence = details
            logger.info('[主角阵容认证] ' + json.dumps(details, ensure_ascii=False))
            if not accepted:
                return self._protagonist_identity_blocker(reason)
            self._protagonist_roster = tuple(roster)
            return bool(roster)

        duplicates = sorted({name for name in known_names if known_names.count(name) > 1})
        if duplicates:
            return decision('duplicate_frontline_identity:' + ','.join(duplicates))
        if not missing:
            return decision('complete_frontline_verified', accepted=bool(candidates), roster=candidates)

        # 普通棋盘不完整时仍然阻塞。只有事件自己的前后核实预览可以提供独立的姓名读数，且仅供已有的可恢复选择意图使用。
        scope = 'partial_scope_unverified'
        if getattr(self, '_protagonist_identity_verified_context', None) is None:
            return decision('partial_scope_unverified')
        if (not isinstance(receipt, dict) or receipt.get('event') != '选择主角'
                or receipt.get('confirmed') is not False
                or not isinstance(receipt.get('choices'), list) or len(receipt['choices']) != 1
                or receipt['choices'][0] not in spotlight_names()):
            return decision('partial_scope_unverified')
        if self._protagonist_observed_confirm_preview(receipt):
            scope = 'observed_opened_preview'
        elif (receipt.get('step') == 'replacement_cancel'
                and receipt.get('input_attempted') is True
                and receipt.get('target') in rejected
                and getattr(self, '_protagonist_replacement_resume_authorized', False)):
            scope = 'authorized_replacement_cancel'
        elif (receipt.get('step') == 'drag' and receipt.get('input_attempted') is True
                and receipt.get('target') not in rejected
                and getattr(self, '_protagonist_drag_resume_authorized', False)):
            scope = 'authorized_pending_drag'
        else:
            return decision('partial_scope_unverified')
        if scope == 'authorized_pending_drag':
            matches = [item for item in fresh_candidates if item[1] == receipt.get('target')]
            if len(matches) != 1:
                return decision('partial_pending_drag_target_unverified:' + str(receipt.get('target', '')))
        elif top is None or not any(name == top for _, name, _ in fresh_candidates):
            return decision('partial_top_candidate_unverified:' + str(top))
        # 保留真实槽位索引，未知槽保持 UNKNOWN。四张对话头像仍全部参加后续的目标和分差比较。
        required = receipt['target'] if scope == 'authorized_pending_drag' else top
        required_index = next(index for index, name, _ in fresh_candidates if name == required)
        self._protagonist_partial_roster = dict(scope=scope, target=required, index=required_index,
            context=self._protagonist_identity_verified_context, order=tuple(order),
            rejected=tuple(rejected), choices=tuple(receipt['choices']))
        return decision('partial_recovery_target_verified', accepted=True, roster=fresh_candidates)

    def _protagonist_reinspect_partial_cancel(self, deadline, frame, previous_frame, page, previous):
        """经一次实际取消并核实退场后，才重新读取预览身份。确认输入前原阵容证据已作废。
        取消后走可逆返回并重新扫描实际预览，再按配置选择下一角色。
        """
        proof = self.__dict__.pop('_protagonist_partial_cancel_proof', None)
        receipt = self._season_event_receipt
        partial = getattr(self, '_protagonist_partial_roster', None)
        if (proof is None or partial != proof['partial'] or receipt != proof['receipt']
                or receipt.get('event') != '选择主角' or receipt.get('input_attempted') is not True
                or receipt.get('confirmed') is not False or receipt.get('target') != partial['target']
                or tuple(receipt.get('choices', ())) != partial['choices']
                or tuple(receipt.get('rejected', ())) != tuple(dict.fromkeys(
                    (*partial['rejected'], partial['target'])))
                or receipt.get('step') != 'replacement_cancel'
                or frame is previous_frame or previous_frame is None
                or not self._same_protagonist_page(previous, page)
                or not page.get('matched') or page.get('effect') is None
                or receipt.get('choices') != [page['effect'].source]
                or tuple(self._protagonist_candidate_order()) != partial['order']):
            return self._protagonist_identity_blocker('partial_cancel_chain_not_authenticated')
        self._check_page_navigation_deadline(deadline)
        # 每份证据来自新认证的弹窗和新保存的取消记录。它只授予一次新的返回机会，不能再次取消。
        self._protagonist_roster_return_used = False
        old_authorized = getattr(self, '_protagonist_replacement_resume_authorized', False)
        self._protagonist_replacement_resume_authorized = True
        try:
            self._protagonist_diagnostics_gate(dict(kind='partial_cancel_identity_reinspection',
                ready=True, previous_target=receipt['target'], rejected=list(receipt['rejected']),
                action='reversible_preview_rescan', old_identity_reused=False, blocked_by=[]),
                frame=frame, previous_frame=previous_frame)
            return self._protagonist_prepare_roster(deadline, page=page, resume_replacement=True)
        finally:
            self._protagonist_replacement_resume_authorized = old_authorized

    @staticmethod
    def _protagonist_same_portrait(first, second, index):
        from PIL import ImageChops, ImageStat
        a, b = front_portrait(first, index), front_portrait(second, index)
        if a is None or b is None or a.size != b.size:
            return False
        return max(ImageStat.Stat(ImageChops.difference(a.convert('RGB'), b.convert('RGB'))).mean) <= 8

    def _protagonist_return_to_preparation(self, deadline, page):
        receipt = getattr(self, '_season_event_receipt', None)
        pending_drag = (receipt is not None and receipt.get('event') == '选择主角'
                        and receipt.get('step') == 'drag')
        if pending_drag and not (getattr(self, '_protagonist_drag_resume_authorized', False)
                                 or getattr(self, '_protagonist_drag_resume_navigation', False)):
            return False
        pending_replacement = (receipt is not None and receipt.get('event') == '选择主角'
                               and receipt.get('step') == 'replacement_cancel')
        if pending_replacement and not (getattr(self, '_protagonist_replacement_resume_authorized', False)
                                        or getattr(self, '_protagonist_replacement_resume_navigation', False)):
            return False
        if page['back'] is None or getattr(self, '_protagonist_roster_return_used', False):
            return False
        self._check_page_navigation_deadline(deadline)
        self._protagonist_roster_return_used = True  # 先消耗输入机会，再发送结果可能未知的操作。
        expected = getattr(self, '_protagonist_startup_expected', None)
        if expected is not None:
            if self._session_store._read()[0] != expected:
                self._session_store.checkpoint = None
                raise RuntimeError('主角启动返回前存档已变化')
            # begin() 前引擎计数仍为初始值，此时应保存原有的完整检查点。
            saved = self._session_store._save()
        else:
            saved = self._record_checkpoint()
        if not saved:
            return False
        self._check_page_navigation_deadline(deadline)
        if not self.operator.click_box(page['back'], after_sleep=.3):
            return False
        previous = previous_frame = previous_preview = None
        self._protagonist_return_preview = None
        for _ in range(12):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            preview = self._protagonist_preview(frame)
            if preview is not None:
                self._check_page_navigation_deadline(deadline)
                if frame is not previous_frame and self._same_protagonist_preview(previous_preview, preview):
                    self._protagonist_return_preview = preview
                    return True
                previous_preview, previous_frame, previous = preview, frame, None
                continue
            if self._protagonist_preview_hint(frame):
                previous = previous_frame = previous_preview = None
                continue
            if pending_drag or pending_replacement:
                # 已提交的拖动仅可检查该事件自身的预览。普通整备页无法证明此次输入已经结清。
                previous = previous_frame = previous_preview = None
                continue
            previous_preview = None
            current = self._observe_selection_return(frame, full_navigation=False)
            self._check_page_navigation_deadline(deadline)
            action = self._season_preparation_action(frame) if current[0] == 'preparation' else None
            key = action.center if action is not None and normalized_label(action.source) == '选择主角' else None
            if (key is not None and previous is not None and frame is not previous_frame
                    and max(abs(x-y) for x,y in zip(key, previous)) <= 12):
                return True
            previous, previous_frame = key, frame
        return False

    def _inspect_protagonist_frontline(self, deadline, context, *, force_all=False):
        self._protagonist_inspection_deadline = deadline
        self._protagonist_identity_scan_context = context
        self._protagonist_identity_receipts = {}
        try:
            scanned = set()
            for _ in range(2):
                self._check_page_navigation_deadline(deadline)
                slots = self._observations['on_field']
                known = [obs.character.name for obs in slots if obs.state == SlotState.KNOWN
                         and obs.character is not None]
                indices = [i for i, obs in enumerate(slots) if i not in scanned and (
                    force_all or self._slot_needs_scan('on_field', i)
                    or obs.state == SlotState.KNOWN and obs.character is not None
                    and known.count(obs.character.name) > 1)]
                if not indices:
                    break
                logger.info(f'[主角阵容补读] 前排格={indices}')
                self.get_on_field_area(True, equip=False, indices=indices)
                scanned.update(indices)
            self._check_page_navigation_deadline(deadline)
        finally:
            self.__dict__.pop('_protagonist_inspection_deadline', None)
            self.__dict__.pop('_protagonist_identity_scan_context', None)

    def _protagonist_prepare_roster(self, deadline, page=None, preview=None, resume_drag=False,
                                   resume_replacement=False):
        receipt = self._season_event_receipt
        if receipt is not None and receipt['event'] != '选择主角':
            return False
        # 恢复出的效果只能检查该事件自己的预览。
        resume_effect = self._can_resume_protagonist_effect(receipt, preview)
        observed_confirm_preview = self._protagonist_observed_confirm_preview(receipt)
        permitted_steps = ('entry', 'opened') + (('drag',) if resume_drag else ()) + (
            ('replacement_cancel',) if resume_replacement else ())
        if receipt is not None and receipt['step'] not in permitted_steps and not resume_effect:
            return False
        if resume_drag and (receipt is None or receipt['step'] != 'drag'
                or not getattr(self, '_protagonist_drag_resume_authorized', False)):
            return False
        if resume_replacement and (receipt is None or receipt['step'] != 'replacement_cancel'
                or not getattr(self, '_protagonist_replacement_resume_authorized', False)):
            return False
        if page is not None:
            if not self._protagonist_return_to_preparation(deadline, page):
                return False
            preview = getattr(self, '_protagonist_return_preview', None)
        if preview is not None:
            key = (receipt['step'], receipt['target'], tuple(receipt.get('rejected', ()))) if (
                resume_effect or resume_drag or resume_replacement or observed_confirm_preview) else ('entry',)
            returns = self.__dict__.setdefault('_protagonist_preview_returns', set())
            if key in returns:
                return False
            self._clear_protagonist_identity()
            self.__dict__.pop('_protagonist_last_blocker', None)
            before = self._read_protagonist_preview_pair(deadline)
            if not self._same_protagonist_preview(preview, before):
                return self._protagonist_identity_blocker('preview_changed_before_inspection')
            # 此页面只允许盘面检查输入，商店、装备、布阵、出售和普通整备动作等待均停用。
            context = (before.observed_round, before.observed_level, object())
            self._inspect_protagonist_frontline(deadline, context,
                force_all=resume_effect or resume_drag or resume_replacement or observed_confirm_preview)
            after = self._read_protagonist_preview_pair(deadline)
            if (not self._same_protagonist_preview(before, after)
                    or self._season_event_receipt != receipt):
                self._clear_protagonist_identity()
                return self._protagonist_identity_blocker('preview_changed_after_inspection')
            self._protagonist_identity_verified_context = context
            if not self._seed_protagonist_roster():
                self._clear_protagonist_identity()
                return False
            self._check_page_navigation_deadline(deadline)
            if resume_effect or resume_drag or resume_replacement or observed_confirm_preview:
                if not self._record_checkpoint():
                    return False
            else:
                self._save_season_input('选择主角', 'entry', '选择主角')
            self._check_page_navigation_deadline(deadline)
            returns.add(key)
            return bool(self.operator.click_box(after.button, after_sleep=.3))
        if getattr(self, '_protagonist_entry_retry_used', False):
            return False
        self._protagonist_entry_retry_used = True
        if receipt and receipt['step'] == 'entry':
            boss = self._boss_protagonist_entry_pair(deadline)
            if boss is not None:
                current_frame = self._capture_page_frame()
                panel = self._collapsed_preparation_event(current_frame)
                if panel is not None and panel[:2] == ('首领节点', boss[0]):
                    observed, expanded = self._expand_preparation_event(current_frame, panel)
                    if observed == ('selection_event', '选择主角'):
                        return True
                    if observed[0] == 'selection_event' and observed[1] in self.special_events:
                        if not self._finish_panel_before_entry(observed, expanded, deadline):
                            return False
                        if self._season_event_receipt is not None:
                            return False
                        _, action = self._wait_preparation_action(allowed=('选择主角',),
                            timeout=max(0, deadline-time.monotonic()))
                        if action is None:
                            return False
                        self._check_page_navigation_deadline(deadline)
                        self._save_season_input('选择主角', 'entry', '选择主角')
                        self._check_page_navigation_deadline(deadline)
                        return bool(self.operator.click_box(action, after_sleep=.5))
                    return False
                action = self._season_preparation_action(current_frame)
                header = self._preparation_header(current_frame, (.105,.02,.20,.135), ('首领节点',))
                if (action is None or normalized_label(action.source) != '选择主角'
                        or not self._preparation_action_uncovered(current_frame)
                        or header is None or header[1] != boss[0]
                        or max(abs(a-b) for a,b in zip(action.center,boss[2].center)) > 12):
                    return False
                self._check_page_navigation_deadline(deadline)
                self._save_season_input('选择主角', 'entry', '选择主角')
                self._check_page_navigation_deadline(deadline)
                return bool(self.operator.click_box(action, after_sleep=.5))
        self._protagonist_preparation_probe = True
        try:
            self._check_page_navigation_deadline(deadline)
            if not self._set_shop_open(False, deadline=deadline):
                return False
            _, before = self._wait_preparation_action(allowed=('选择主角',),
                timeout=max(0, deadline-time.monotonic()))
            if before is None or normalized_label(before.source) != '选择主角':
                return False
            self._clear_protagonist_identity()
            context = (self._preparation_round, self._level_cache, object())
            self._inspect_protagonist_frontline(deadline, context)
            _, action = self._wait_preparation_action(allowed=('选择主角',),
                timeout=max(0, deadline-time.monotonic()))
            if (action is None or normalized_label(action.source) != '选择主角'
                    or max(abs(a-b) for a,b in zip(action.center,before.center)) > 12):
                self._clear_protagonist_identity()
                return False
            self._protagonist_identity_verified_context = context
            if not self._seed_protagonist_roster():
                self._clear_protagonist_identity()
                return False
        finally:
            self._protagonist_preparation_probe = False
        self._check_page_navigation_deadline(deadline)
        if action is None:
            return False
        if resume_drag or resume_replacement or observed_confirm_preview:
            if not self._record_checkpoint():
                return False
        else:
            self._save_season_input('选择主角', 'entry', '选择主角')
        self._check_page_navigation_deadline(deadline)
        return bool(self.operator.click_box(action, after_sleep=.3))

    def _prepare_unowned_protagonist_preview_context(self, fingerprint):
        """观察尚无操作归属的预览，不伪造过去的输入。对局归属和历史计数由 begin() 决定。
        这里仅提供当前可见回合和等级，并保护未决交易的既有归属。
        """
        store = self._session_store
        old, old_reason, _ = store._read()
        frame = self._capture_page_frame()
        if self._protagonist_replacement(frame) is not None or self._protagonist_replacement_hint(frame):
            raise RuntimeError('主角替换弹窗缺少可恢复的原确认收据，禁止覆盖或操作')
        current = self._protagonist_preview(frame)
        if (current is None and self._protagonist_preview_marker(frame) is None
                and not self._protagonist_preview_hint(frame)):
            return None
        # 可见但未完整验证的预览应在这里停止。该检查页面上的普通商店当前不可操作。
        if old is None and old_reason != 'checkpoint_missing':
            raise RuntimeError('主角阵容查看页的原存档无法核验，禁止接管')
        if old is not None and (old.season_event_receipt is not None
                or old.pending_actions or old.pending_battle_id is not None):
            raise RuntimeError('主角阵容查看页仍有待确认动作，禁止建立新的事件归属')
        if (self._season_event_receipt is not None or self._pending_battle_id is not None
                or self._pending_move is not None or self._purchase_pending_names
                or self._selection_event_pending is not None or self._equipment_choice_pending is not None
                or self._runtime_node_pending is not None or self._form_change_pending
                or self._supply_unknown_pending is not None):
            raise RuntimeError('主角阵容查看页仍有内存待确认动作，禁止接管')
        deadline = getattr(self, '_protagonist_flow_deadline', None)
        if deadline is None:
            deadline = self._page_navigation_limit(self.PROTAGONIST_FLOW_SECONDS)
            self._protagonist_flow_deadline = deadline
        try:
            preview = self._read_protagonist_preview_pair(deadline)
            if preview is None or (current is not None
                    and not self._same_protagonist_preview(current, preview)):
                raise RuntimeError('未归属的主角阵容查看页缺少一致的回合等级双帧')
            self._check_page_navigation_deadline(deadline)
            latest, latest_reason, _ = store._read()
            if latest != old or (old is None and latest_reason != old_reason):
                store.checkpoint = None
                raise RuntimeError('主角阵容查看页核验期间存档已变化，保留磁盘记录')
        except BaseException:
            latest, latest_reason, _ = store._read()
            if latest != old or (old is None and latest_reason != old_reason):
                store.checkpoint = None
            raise
        self._protagonist_startup_expected = old
        self._protagonist_unowned_startup_preview = preview
        return dict(round=preview.observed_round, level=preview.observed_level)

    def _can_resume_protagonist_effect(self, receipt, preview):
        return (receipt is not None and receipt.get('event') == '选择主角'
                and receipt.get('step') == 'effect' and preview is not None
                and getattr(self, '_protagonist_effect_resume_context', None)
                == (preview.observed_round, preview.observed_level, receipt.get('target')))

    def _protagonist_missing_effect(self, frame):
        boxes = self._season_boxes(frame, (.385, .803, .605, .852))
        return unique_label_box(boxes, ('尚未选择主角光环',)) is not None

    def _prepare_pending_protagonist_effect(self, old, receipt, fingerprint):
        from loguru import logger

        migrate = old.strategy_fingerprint != fingerprint
        if migrate and (getattr(self, '_strategy_rotation', None) is not None
                or old.strategy_fingerprint != getattr(self, '_implicit_protagonist_fallback_fingerprint', None)):
            return None
        effect = receipt.get('target')
        if (effect not in spotlight_names() or receipt.get('choices') != [effect]
                or receipt.get('input_attempted') is not True or receipt.get('confirmed') is not False
                or old.equipment_batch_state == 'in_progress'):
            return None
        store = self._session_store
        store.checkpoint = None
        original = store.path.read_bytes()
        deadline = self._page_navigation_limit(self.PROTAGONIST_RECEIPT_RECOVERY_SECONDS)
        preview = self._read_protagonist_preview_pair(deadline)
        if (preview is None or preview.observed_round != old.observed_round
                or preview.observed_level != old.observed_level):
            raise RuntimeError('主角效果续跑缺少同回合、同等级的阵容查看双帧，保留原收据')
        self._check_page_navigation_deadline(deadline)
        if store._read()[0] != old or store.path.read_bytes() != original:
            store.checkpoint = None
            raise RuntimeError('主角效果续跑核验期间存档已变化')
        if migrate:
            archive = store.path.parent / 'archive' / ('protagonist-effect-preview-' + uuid.uuid4().hex)
            archive.mkdir(parents=True, exist_ok=False)
            store._archive_write(archive / 'original_checkpoint.json', original)
            self._check_page_navigation_deadline(deadline)
            candidate = replace(old, strategy_fingerprint=fingerprint)
            store.checkpoint = candidate
            if not store._save(expected_contents=original) or store._read()[0] != candidate:
                store.checkpoint = None
                raise RuntimeError('主角效果攻略指纹迁移失败，原收据已归档')
            old = candidate
            logger.info(f'[主角效果续跑] 等价攻略配置的原存档已归档至 {archive}')
        self._protagonist_startup_expected = old
        self._protagonist_effect_resume_context = (old.observed_round, old.observed_level, effect)
        self._protagonist_flow_deadline = deadline
        return dict(round=old.observed_round, level=old.observed_level)

    def _prepare_pending_protagonist_context(self, fingerprint):
        """冷启动读取当前上下文时保留所有未决收据。待确认时可只读观察同上下文中已打开的阵容预览，或针对确证的替换弹窗在写盘后取消一次。
        重启后只读取已保存取消所对应的对话或预览。待结清的拖动允许检查阵容，效果选择、拖动和确认均不得重放。
        对话中须先从两张新帧同时核实同一个唯一选中头像、已保存效果和可用确认按钮。
        重启时若已位于预览，只在此读上下文，调用方仍须返回并重新核对原目标。原会话建立过程继续负责对局归属和持久化验证。
        """
        import hashlib
        from PIL import Image
        from .session import GAME_VERSION, SEASON_ID
        self.__dict__.pop('_protagonist_unfinished_confirm_targets', None)
        self.__dict__.pop('_protagonist_drag_resume_authorized', None)
        self.__dict__.pop('_protagonist_drag_resume_navigation', None)
        self.__dict__.pop('_protagonist_replacement_resume_authorized', None)
        self.__dict__.pop('_protagonist_replacement_resume_navigation', None)
        store = self._session_store
        old, _, _ = store._read()
        memory_receipt = getattr(self, '_season_event_receipt', None)
        receipt = getattr(old, 'season_event_receipt', None)
        if (old is None or old.finalized or old.terminal_outcome != 'unknown'
                or (old.game_version, old.season_id) != (GAME_VERSION, SEASON_ID)
                or old.session_mode != ('overclock' if self.is_overclock else 'standard')
                or old.observed_round is None or old.observed_level is None
                or old.pending_battle_id is not None or not isinstance(receipt, dict)
                or receipt.get('event') != '选择主角'
                or tuple(old.pending_actions) != ('season_event:选择主角:'+receipt['step'],)):
            return None
        if receipt['step'] == 'effect':
            return self._prepare_pending_protagonist_effect(old, receipt, fingerprint)
        if old.strategy_fingerprint != fingerprint or receipt['step'] not in (
                'entry', 'opened', 'drag', 'confirm', 'replacement_cancel'):
            return None
        pending_drag = receipt['step'] == 'drag'
        pending_replacement = receipt['step'] in ('confirm', 'replacement_cancel')
        pending_committed = pending_drag or pending_replacement
        if pending_committed:
            char = self._lookup_known_character(receipt.get('target', ''))
            choices = receipt.get('choices')
            if (receipt.get('input_attempted') is not True or receipt.get('confirmed') is not False
                    or char is None or char.is_npc or char.is_locked or getattr(char, 'is_hidden', False)
                    or char.name != receipt['target']
                    or (receipt['step'] != 'replacement_cancel' and char.name in receipt.get('rejected', ()))
                    or (receipt['step'] == 'replacement_cancel' and char.name not in receipt.get('rejected', ()))
                    or not isinstance(choices, list) or len(choices) != 1
                    or choices[0] not in spotlight_names()):
                return None
        startup_checkpoint_bytes = None
        if receipt['step'] == 'confirm':
            try:
                startup_checkpoint_bytes = store.path.read_bytes()
            except BaseException:
                store.checkpoint = None
                raise
        deadline = self._page_navigation_limit(self.PROTAGONIST_RECEIPT_RECOVERY_SECONDS)
        if pending_committed:
            self._season_event_receipt = dict(receipt)
            self._protagonist_diagnostics_begin(deadline)
        previous = previous_frame = previous_preview = None
        previous_target_index = previous_replacement = None
        previous_drag_state = None
        departure_frame = None
        page = preview = None
        observed_confirm_preview = False
        for _ in range(12):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            if pending_committed:
                self._protagonist_diagnostics_observe(frame, previous_frame=previous_frame)
            if pending_replacement:
                replacement = self._protagonist_replacement(frame)
                if replacement is not None:
                    fresh = previous_frame is not None and frame is not previous_frame
                    stable = fresh and self._same_protagonist_replacement(previous_replacement, replacement)
                    blocked = ([] if stable else ['replacement_not_stable'])
                    if receipt['step'] == 'replacement_cancel':
                        blocked.append('cancellation_already_committed_no_replay')
                    self._protagonist_diagnostics_gate(dict(kind='pending_replacement_startup',
                        target=receipt['target'], ready=not blocked, page_stable=bool(stable),
                        action='cancel_replacement_only', replacement_current=dict(
                            title=[box.source for box in replacement.title],
                            warning=[box.source for box in replacement.warning],
                            cancel_center=tuple(replacement.cancel.center),
                            confirm_center=tuple(replacement.confirm.center)), blocked_by=blocked),
                        frame=frame, previous_frame=previous_frame)
                    if receipt['step'] == 'confirm' and stable:
                        self._check_page_navigation_deadline(deadline)
                        if store._read()[0] != old:
                            store.checkpoint = None
                            raise RuntimeError('主角替换取消前存档已变化')
                        store.checkpoint = old
                        next_receipt = dict(receipt, step='replacement_cancel',
                            rejected=list(dict.fromkeys([*receipt.get('rejected', ()), receipt['target']])))
                        if not store.record(season_event_receipt=next_receipt,
                                pending_actions=['season_event:选择主角:replacement_cancel']):
                            store.checkpoint = None
                            raise RuntimeError('主角替换取消前无法保存原收据')
                        saved = store.checkpoint
                        if (saved is None or saved.season_event_receipt != next_receipt
                                or tuple(saved.pending_actions) != ('season_event:选择主角:replacement_cancel',)
                                or replace(saved, updated_at=old.updated_at,
                                    season_event_receipt=old.season_event_receipt,
                                    pending_actions=old.pending_actions) != old
                                or store._read()[0] != saved):
                            store.checkpoint = None
                            raise RuntimeError('主角替换取消保存期间存档已变化')
                        # 点击前先消耗并保存取消机会。即使写盘与点击之间发生停止，重启也不会重复提交取消。
                        old, receipt = saved, next_receipt
                        self._protagonist_startup_expected = old
                        self._season_event_receipt = dict(receipt)
                        self._check_page_navigation_deadline(deadline)
                        if not self.operator.click_box(replacement.cancel, after_sleep=.3):
                            raise RuntimeError('主角替换取消未确认，保留已提交的取消收据')
                        self._check_page_navigation_deadline(deadline)
                        if store._read()[0] != old:
                            store.checkpoint = None
                            raise RuntimeError('主角替换取消后存档已变化')
                        previous = previous_frame = previous_preview = previous_replacement = None
                        continue
                    previous_replacement, previous_frame = replacement, frame
                    previous = previous_preview = None
                    continue
                if self._protagonist_replacement_hint(frame):
                    previous = previous_frame = previous_preview = previous_replacement = None
                    continue
                previous_replacement = None
                if receipt['step'] == 'confirm':
                    # 游戏保存的进度可在旧弹窗已消失时重新打开对应阵容预览。这里只能证明选择尚未结束，无法确认取消或光环已经生效。
                    current_preview = self._protagonist_preview(frame)
                    if current_preview is None and self._protagonist_confirmed_board(frame, old):
                        if departure_frame is not None and frame is not departure_frame:
                            self._check_page_navigation_deadline(deadline)
                            if store._read()[0] != old:
                                raise RuntimeError('主角确认退场核验期间存档已变化')
                            store.checkpoint = old
                            if not store.record(season_event_receipt=None, pending_actions=[]):
                                raise RuntimeError('主角确认退场保存失败')
                            self._season_event_receipt = None
                            self._protagonist_startup_expected = store.checkpoint
                            return dict(round=old.observed_round, level=old.observed_level)
                        departure_frame = frame
                        continue
                    departure_frame = None
                    observed = (self._observe_page_frame(frame, ignore_pending_selection=True,
                        full_navigation=False) if current_preview is not None else ('unknown', None))
                    preview_phase = (observed[0] == 'protagonist_preview'
                        and self._same_protagonist_preview(current_preview, observed[1]))
                    fresh = previous_frame is not None and frame is not previous_frame
                    stable = fresh and self._same_protagonist_preview(previous_preview, current_preview)
                    pending_memory = []
                    if memory_receipt is not None and memory_receipt != receipt:
                        pending_memory.append('different_memory_receipt')
                    if self._season_event_receipt != receipt:
                        pending_memory.append('memory_receipt_changed')
                    for name in ('_pending_battle_id', '_pending_move', '_selection_event_pending',
                                 '_equipment_choice_pending', '_runtime_node_pending', '_supply_unknown_pending'):
                        if getattr(self, name, None) is not None:
                            pending_memory.append(name)
                    # load_strategy 在输入前把布阵计划设为待刷新。复用已核实的启动来源判断，并保留此标记供实际阵容重建。
                    initial_strategy_plan = (bool(getattr(self, '_placement_pending', False))
                        and self._tea_successor_initial_strategy_plan())
                    for name in ('_purchase_pending_names', '_form_change_pending',
                                 '_post_purchase_placement_pending'):
                        if getattr(self, name, None):
                            pending_memory.append(name)
                    if getattr(self, '_placement_pending', False) and not initial_strategy_plan:
                        pending_memory.append('_placement_pending')
                    if (getattr(self, '_reward_fast_page_ledger', None) or {}).get('pending') is not None:
                        pending_memory.append('_reward_fast_page_ledger.pending')
                    blocked = []
                    if current_preview is None:
                        blocked.append('complete_protagonist_preview_missing')
                    if not preview_phase:
                        blocked.append('preview_phase_not_grounded')
                    if not fresh:
                        blocked.append('distinct_frame_pair_missing')
                    if not stable:
                        blocked.append('preview_not_stable')
                    if current_preview is not None:
                        if current_preview.observed_round != old.observed_round:
                            blocked.append('saved_round_mismatch')
                        if current_preview.observed_level != old.observed_level:
                            blocked.append('saved_level_mismatch')
                    if pending_memory:
                        blocked.append('other_memory_transaction_pending')
                    if old.equipment_batch_state == 'in_progress':
                        blocked.append('equipment_batch_in_progress')
                    if not isinstance(previous_frame, Image.Image) or not isinstance(frame, Image.Image):
                        blocked.append('archive_requires_two_PIL_frames')
                    self._protagonist_diagnostics_gate(dict(kind='pending_confirm_preview_startup',
                        ready=not blocked, action='observe_opened_without_input',
                        original_receipt=dict(receipt), target=receipt['target'],
                        skip_reason='unfinished_confirm_target',
                        observed_context=(dict(round=current_preview.observed_round,
                            level=current_preview.observed_level) if current_preview is not None else None),
                        expected_context=dict(round=old.observed_round, level=old.observed_level),
                        observed_phase=observed[0], page_stable=bool(stable),
                        distinct_frames=bool(fresh), pending_memory=pending_memory,
                        placement_pending=bool(getattr(self, '_placement_pending', False)),
                        startup_strategy_dirty=bool(getattr(self, '_startup_strategy_placement_dirty', False)),
                        initial_strategy_plan_only=initial_strategy_plan,
                        ignored_plan_only_placement=initial_strategy_plan,
                        blocked_by=blocked), frame=frame, previous_frame=previous_frame)
                    if not blocked:
                        self._check_page_navigation_deadline(deadline)
                        if store._read()[0] != old:
                            store.checkpoint = None
                            raise RuntimeError('主角未完成确认观察前存档已变化')
                        try:
                            if store.path.read_bytes() != startup_checkpoint_bytes:
                                raise RuntimeError('主角未完成确认归档前原始存档已变化')
                            archive_dir = store.path.parent / 'archive' / (
                                'protagonist-confirm-preview-' + str(old.run_id) + '-' + uuid.uuid4().hex)
                            archive_dir.mkdir(parents=True, exist_ok=False)
                            checkpoint_copy = archive_dir / 'original_checkpoint.json'
                            checkpoint_copy.write_bytes(startup_checkpoint_bytes)
                            frame_metadata = []
                            for index, (decision_frame, decision_preview) in enumerate((
                                    (previous_frame, previous_preview), (frame, current_preview))):
                                frame_path = archive_dir / ('decision_frame_%s.png' % index)
                                decision_frame.save(frame_path, format='PNG')
                                with Image.open(frame_path) as check_image:
                                    check_image.load()
                                    if (check_image.size != decision_frame.size
                                            or check_image.mode != decision_frame.mode
                                            or check_image.tobytes() != decision_frame.tobytes()):
                                        raise RuntimeError('主角未完成确认归档截图像素校验失败')
                                frame_metadata.append(dict(file=frame_path.name,
                                    sha256=hashlib.sha256(frame_path.read_bytes()).hexdigest(),
                                    size=list(decision_frame.size),
                                    round=list(decision_preview.observed_round),
                                    level=decision_preview.observed_level,
                                    evidence=[dict(source=box.source, left=box.left, top=box.top,
                                        width=box.width, height=box.height) for box in decision_preview.evidence]))
                            metadata = dict(reason='unfinished_confirm_target',
                                original_receipt=dict(receipt), original_run_id=old.run_id,
                                original_checkpoint_sha256=hashlib.sha256(startup_checkpoint_bytes).hexdigest(),
                                original_context=dict(round=list(old.observed_round), level=old.observed_level),
                                observed_context=dict(round=list(current_preview.observed_round),
                                    level=current_preview.observed_level), frames=frame_metadata)
                            metadata_path = archive_dir / 'metadata.json'
                            metadata_path.write_text(json.dumps(metadata, ensure_ascii=False,
                                sort_keys=True, indent=2), encoding='utf-8')
                            if (checkpoint_copy.read_bytes() != startup_checkpoint_bytes
                                    or json.loads(metadata_path.read_text(encoding='utf-8')) != metadata):
                                raise RuntimeError('主角未完成确认原始证据归档校验失败')
                            self._protagonist_diagnostics_gate(dict(kind='pending_confirm_preview_archived',
                                ready=True, action='observe_opened_without_input',
                                original_receipt=dict(receipt), target=receipt['target'],
                                skip_reason='unfinished_confirm_target', archive_path=str(archive_dir),
                                original_checkpoint_sha256=metadata['original_checkpoint_sha256'],
                                observed_context=metadata['observed_context'], blocked_by=[]),
                                frame=frame, previous_frame=previous_frame)
                            self._check_stop()
                            self._check_page_navigation_deadline(deadline)
                            if (store._read()[0] != old
                                    or store.path.read_bytes() != startup_checkpoint_bytes):
                                raise RuntimeError('主角未完成确认归档后原始存档已变化')
                        except BaseException:
                            store.checkpoint = None
                            raise
                        try:
                            store.checkpoint = old
                            next_receipt = dict(event='选择主角', step='opened', target='',
                                input_attempted=False, confirmed=False, choices=list(receipt['choices']),
                                rejected=list(dict.fromkeys([*receipt.get('rejected', ()), receipt['target']])))
                            if not store.record(season_event_receipt=next_receipt,
                                    pending_actions=['season_event:选择主角:opened']):
                                store.checkpoint = None
                                raise RuntimeError('主角未完成确认观察无法保存新收据')
                            saved = store.checkpoint
                            if (saved is None or saved.season_event_receipt != next_receipt
                                    or tuple(saved.pending_actions) != ('season_event:选择主角:opened',)
                                    or replace(saved, updated_at=old.updated_at,
                                        season_event_receipt=old.season_event_receipt,
                                        pending_actions=old.pending_actions) != old
                                    or store._read()[0] != saved):
                                store.checkpoint = None
                                raise RuntimeError('主角未完成确认观察保存期间存档已变化')
                            self._protagonist_unfinished_confirm_targets = {receipt['target']}
                            old, receipt = saved, next_receipt
                            self._protagonist_startup_expected = old
                            self._season_event_receipt = dict(receipt)
                            pending_drag = pending_replacement = pending_committed = False
                            observed_confirm_preview = True
                            self._check_page_navigation_deadline(deadline)
                            preview = current_preview
                            break
                        except BaseException:
                            store.checkpoint = None
                            raise
                    previous = previous_replacement = previous_target_index = None
                    previous_preview = current_preview if preview_phase else None
                    previous_frame = frame if preview_phase else None
                    continue
            current_preview = self._protagonist_preview(frame)
            if current_preview is not None:
                if frame is not previous_frame and self._same_protagonist_preview(previous_preview, current_preview):
                    preview = current_preview
                    break
                previous_preview, previous_frame, previous_target_index = current_preview, frame, None
                continue
            if self._protagonist_preview_hint(frame):
                previous = previous_frame = previous_preview = previous_target_index = None
                continue
            previous_preview = None
            current = self._protagonist_read_frame(frame)
            target_index = None
            if pending_replacement and (not current['matched'] or current['effect'] is None
                    or receipt['choices'] != [current['effect'].source]):
                previous, previous_frame = current, frame
                continue
            if pending_drag:
                # 第一次读取只授权可逆的阵容检查。选中索引还须在新阵容中绑定到阿哈。
                targets = [target_evidence(frame, index, allow_aha_color_shift=(
                    receipt['target'] == Characters.Aeon_Aha.name)) for index in range(4)]
                button = confirm_evidence(frame, current.get('confirm'))
                matches = [index for index, evidence in enumerate(targets) if evidence.matched]
                target_index = matches[0] if len(matches) == 1 else None
                effect_same = (current['effect'] is not None
                               and receipt['choices'] == [current['effect'].source])
                drag_state = 'confirm_enabled' if button.enabled else None
                if (drag_state is None and button.reason == 'button_body_not_enabled'
                        and current['matched'] and effect_same and target_index is not None
                        and not receipt.get('effect_restoration_attempted')
                        and self._protagonist_missing_effect(frame)):
                    drag_state = 'effect_missing'
                fresh = previous_frame is not None and frame is not previous_frame
                stable_page = self._same_protagonist_page(previous, current)
                blocked = []
                if not current['matched']:
                    blocked.append('page_not_grounded')
                if not fresh:
                    blocked.append('distinct_frame_pair_missing')
                if not stable_page:
                    blocked.append('page_not_stable')
                if not effect_same:
                    blocked.append('saved_effect_title_mismatch')
                if target_index is None:
                    blocked.append('selected_target_not_unique')
                elif target_index != previous_target_index:
                    blocked.append('selected_target_index_not_stable')
                if drag_state is None:
                    blocked.append('confirm_current:' + button.reason)
                elif drag_state != previous_drag_state:
                    blocked.append('candidate_effect_state_not_stable')
                self._protagonist_diagnostics_observe(frame, previous_frame=previous_frame,
                    page=current, stable=stable_page)
                self._protagonist_diagnostics_gate(dict(kind='pending_drag_startup',
                    target=receipt['target'], ready=not blocked,
                    action='reversible_roster_inspection_only', candidate_targets=[asdict(item) for item in targets],
                    selected_target_indices=matches, confirm_current=asdict(button),
                    observed_drag_state=drag_state,
                    effect_title_matches=effect_same, page_matched=bool(current['matched']),
                    page_stable=stable_page, fresh_frame=fresh, blocked_by=blocked),
                    frame=frame, previous_frame=previous_frame)
                self._check_page_navigation_deadline(deadline)
                if not current['matched'] or not effect_same or drag_state is None or target_index is None:
                    previous, previous_frame, previous_target_index = current, frame, None
                    previous_drag_state = None
                    continue
            if (current['matched'] and frame is not previous_frame
                    and self._same_protagonist_page(previous, current)
                    and (not pending_drag or (target_index == previous_target_index
                        and drag_state == previous_drag_state))):
                page = current
                break
            # 上次可逆返回可能已到达整备页。
            if not pending_committed and not current['matched']:
                observed = self._observe_page_frame(frame, ignore_pending_selection=True, full_navigation=False)
                if observed[0] == 'preparation':
                    break
            previous, previous_frame, previous_target_index = current, frame, target_index
            if pending_drag:
                previous_drag_state = drag_state
        else:
            raise RuntimeError('主角选择启动页面未确认，保留原收据')
        try:
            self._check_page_navigation_deadline(deadline)
            if store._read()[0] != old:
                store.checkpoint = None
                raise RuntimeError('主角选择启动存档已变化')
            if (preview is not None and not pending_committed
                    and (preview.observed_round, preview.observed_level)
                    != (old.observed_round, old.observed_level)):
                # 已打开的预览遮住其他控件，只有预览上的回合和等级可用于恢复自身收据。
                store.checkpoint = None
                raise ValueError('待核实主角阵容查看页与原收据的回合或等级不一致')
            store.checkpoint = old
            self._protagonist_startup_expected = old
            self._season_event_receipt = dict(receipt)
        except BaseException:
            if observed_confirm_preview:
                store.checkpoint = None
            raise
        try:
            if not store._save():
                raise RuntimeError('主角选择启动前无法保存原收据')
            self._check_page_navigation_deadline(deadline)
            if pending_drag:
                self._protagonist_drag_resume_navigation = True
            if pending_replacement:
                self._protagonist_replacement_resume_navigation = True
            with self._page_navigation_scope(deadline):
                if page is not None and not self._protagonist_return_to_preparation(deadline, page):
                    raise RuntimeError('主角选择返回备战未确认，保留原收据')
                # 真实上下文读取只可忽略本次尚未提交的进入操作。其他弹窗继续阻塞，不分派其输入。
                self._season_event_receipt = None
                self._protagonist_context_probe = True
                preview = preview or getattr(self, '_protagonist_return_preview', None)
                if preview is not None:
                    current = self._read_protagonist_preview_pair(deadline)
                    if not self._same_protagonist_preview(preview, current):
                        raise RuntimeError('主角阵容查看页的回合或等级未形成一致双帧')
                    current_round, level = current.observed_round, current.observed_level
                else:
                    if pending_committed:
                        raise RuntimeError('待核实主角拖放只能从真实阵容查看页读取上下文')
                    boss = self._boss_protagonist_entry_pair(deadline) if receipt['step'] == 'entry' else None
                    if boss is not None:
                        current_round, level, _ = boss
                    else:
                        current_round = self._read_preparation_round()
                        if current_round is None or not self._set_shop_open(True):
                            raise RuntimeError('主角选择返回后回合或商店未确认')
                        level = self.get_level()
                    self._check_page_navigation_deadline(deadline)
                    if level is None:
                        raise RuntimeError('主角选择返回后等级未确认')
                if pending_committed and (current_round != old.observed_round or level < old.observed_level):
                    raise ValueError('待核实主角拖放与现场回合或等级不一致，保留原收据')
        except BaseException:
            if observed_confirm_preview:
                store.checkpoint = None
            self.__dict__.pop('_protagonist_drag_resume_authorized', None)
            self.__dict__.pop('_protagonist_replacement_resume_authorized', None)
            raise
        finally:
            self._season_event_receipt = dict(receipt)
            self._protagonist_context_probe = False
            self.__dict__.pop('_protagonist_drag_resume_navigation', None)
            self.__dict__.pop('_protagonist_replacement_resume_navigation', None)
            if store._read()[0] != old:
                # 取消或超时时也执行此检查，避免外层异常或停止流程覆盖已经变化的外部存档。
                store.checkpoint = None
        if store._read()[0] != old:
            store.checkpoint = None
            raise RuntimeError('主角选择上下文读取期间存档已变化，保留磁盘记录')
        self._protagonist_flow_deadline = deadline
        if pending_drag:
            self._protagonist_drag_resume_authorized = True
        if pending_replacement:
            self._protagonist_replacement_resume_authorized = True
        return dict(round=current_round, level=level)

    def handle_protagonist_selection(self):
        receipt = self._season_event_receipt
        if self._protagonist_observed_confirm_preview(receipt):
            self._protagonist_unfinished_confirm_targets = {receipt['rejected'][-1]}
        deadline = self._protagonist_deadline()
        self._protagonist_diagnostics_begin(deadline)
        try:
            with self._page_navigation_scope(deadline):
                result = self._run_protagonist_selection()
        except Exception as error:
            self._protagonist_diagnostics_finish('exception', exception=error)
            raise
        self._protagonist_diagnostics_finish('completed' if result else 'unconfirmed')
        return result

    def _protagonist_confirmation_ready(self, frame, previous_frame, page, previous, stable, receipt):
        """用两张实际帧逐项计算全部门槛，避免短路隐藏失败原因。"""
        indices = [index for index, name, _ in getattr(self, '_protagonist_roster', ())
                   if name == receipt['target']]
        index = indices[0] if len(indices) == 1 else None
        char = self._lookup_known_character(receipt['target'])
        selectable = (index is not None and char is not None and not char.is_npc
                      and not char.is_locked and not getattr(char, 'is_hidden', False))
        allow_aha_color_shift = selectable and char.name == Characters.Aeon_Aha.name == receipt['target']
        portraits = getattr(self, '_protagonist_drag_portraits', None)
        target_now = target_evidence(frame, index, portraits=portraits, allow_aha_color_shift=allow_aha_color_shift)
        target_before = target_evidence(previous_frame, index, portraits=portraits, allow_aha_color_shift=allow_aha_color_shift)
        button_now = confirm_evidence(frame, page.get('confirm'))
        button_before = confirm_evidence(previous_frame, (previous or {}).get('confirm'))
        blocked = []
        if not page.get('matched'):
            blocked.append('page_not_grounded')
        if not stable:
            blocked.append('page_not_stable')
        if previous_frame is None or frame is previous_frame:
            blocked.append('distinct_frame_pair_missing')
        if not selectable:
            blocked.append('target_identity_not_unique_or_selectable')
        for label, observed in (('current', page), ('previous', previous or {})):
            effect = observed.get('effect')
            if effect is None or receipt.get('choices') != [effect.source]:
                blocked.append('effect_identity_changed:' + label)
        for label, evidence in (('target_current', target_now), ('target_previous', target_before)):
            if not evidence.matched:
                blocked.append(label + ':' + evidence.reason)
        for label, evidence in (('confirm_current', button_now), ('confirm_previous', button_before)):
            if not evidence.enabled:
                blocked.append(label + ':' + evidence.reason)
        info = dict(kind='post_drag_confirmation', ready=not blocked, blocked_by=blocked,
            target=receipt['target'], index=index, page_matched=bool(page.get('matched')),
            page_stable=bool(stable), distinct_frames=previous_frame is not None and frame is not previous_frame,
            target_current=asdict(target_now), target_previous=asdict(target_before),
            confirm_current=asdict(button_now), confirm_previous=asdict(button_before),
            portrait_source='frozen_before_drag' if portraits is not None else 'current_front_cards')
        self._protagonist_diagnostics_gate(info, frame=frame, previous_frame=previous_frame)
        return not blocked

    def _restore_missing_protagonist_effect(self, deadline, frame, previous_frame, page, previous, receipt):
        if receipt.get('effect_restoration_attempted'):
            return False
        effect = page['effect']
        if effect is None or receipt.get('choices') != [effect.source]:
            return False
        indices = [i for i, name, _ in getattr(self, '_protagonist_roster', ()) if name == receipt['target']]
        if len(indices) != 1:
            return False
        portraits = getattr(self, '_protagonist_drag_portraits', None)
        for observed, controls in ((previous_frame, previous), (frame, page)):
            if (not target_evidence(observed, indices[0], portraits=portraits).matched
                    or confirm_evidence(observed, controls['confirm']).reason != 'button_body_not_enabled'
                    or not self._protagonist_missing_effect(observed)):
                return False
        self._check_page_navigation_deadline(deadline)
        self._season_event_receipt = dict(receipt, effect_restoration_attempted=True)
        if not self._record_checkpoint():
            self._season_event_receipt = receipt
            raise RuntimeError('主角光环补选前无法保存拖放收据')
        self._check_page_navigation_deadline(deadline)
        logger.info(f'[主角效果续跑] 双帧确认当前缺少光环，为 {receipt["target"]} 补选 {effect.source}')
        if not self.operator.click_box(effect, after_sleep=.3):
            raise RuntimeError('主角光环补选输入未确认，保留原拖放和补选记录')
        return True

    def _run_protagonist_selection(self):
        receipt = self._season_event_receipt
        if receipt is not None and receipt['event'] != '选择主角':
            return self._season_event_failed('选择主角', 'different_pending_event')
        deadline = self._protagonist_deadline()
        previous = previous_frame = previous_departure = previous_replace = previous_preview = None
        previous_entry = None
        for _ in range(48):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            self._protagonist_diagnostics_observe(frame, previous_frame)
            receipt = self._season_event_receipt
            if receipt is not None and receipt['step'] in ('confirm', 'replacement_cancel'):
                replacement = self._protagonist_replacement(frame)
                if replacement is not None:
                    previous_entry = None
                    replacement_stable = (frame is not previous_frame
                        and self._same_protagonist_replacement(previous_replace, replacement))
                    self._protagonist_diagnostics_gate(dict(kind='replacement_prompt',
                        ready=replacement_stable and receipt['step'] == 'confirm',
                        action='cancel_replacement_and_skip_existing_aura', target=receipt['target'],
                        rejected=list(receipt.get('rejected', ())), configured_order=list(self._protagonist_candidate_order()),
                        title=[box.source for box in replacement.title],
                        warning=[box.source for box in replacement.warning],
                        cancel=asdict(replacement.cancel) if hasattr(replacement.cancel, '__dataclass_fields__') else dict(
                            source=replacement.cancel.source, center=replacement.cancel.center),
                        page_stable=replacement_stable,
                        blocked_by=(['cancel_already_attempted_waiting_for_departure']
                            if receipt['step'] == 'replacement_cancel' else [] if replacement_stable
                            else ['replacement_distinct_frame_pair_missing'])), frame=frame, previous_frame=previous_frame)
                    if receipt['step'] == 'confirm' and replacement_stable:
                        partial = getattr(self, '_protagonist_partial_roster', None)
                        partial_cancel = (dict(partial) if partial is not None
                            and receipt['target'] == partial['target']
                            and tuple(receipt.get('rejected', ())) == partial['rejected']
                            and tuple(receipt.get('choices', ())) == partial['choices']
                            and tuple(self._protagonist_candidate_order()) == partial['order'] else None)
                        rejected = list(dict.fromkeys([*receipt.get('rejected', []), receipt['target']]))
                        self._check_page_navigation_deadline(deadline)
                        self._save_season_input('选择主角', 'replacement_cancel', receipt['target'], rejected=rejected)
                        self._check_page_navigation_deadline(deadline)
                        if not self.operator.click_box(replacement.cancel, after_sleep=.3):
                            return False
                        if partial_cancel is not None:
                            self._protagonist_partial_cancel_proof = dict(partial=partial_cancel,
                                receipt=dict(self._season_event_receipt))
                        previous_replace = previous_frame = previous = None
                        continue
                    previous_replace, previous_frame, previous = replacement, frame, None
                    continue
                if self._protagonist_replacement_hint(frame):
                    previous_entry = None
                    self._protagonist_diagnostics_gate(dict(kind='replacement_prompt', ready=False,
                        target=receipt['target'], blocked_by=['replacement_text_or_controls_not_fully_grounded']),
                        frame=frame, previous_frame=previous_frame)
                    previous_replace = previous_frame = previous = None
                    continue
                previous_replace = None
            page = self._protagonist_read_frame(frame)
            self._check_page_navigation_deadline(deadline)
            stable = frame is not previous_frame and self._same_protagonist_page(previous, page)
            self._protagonist_diagnostics_observe(frame, previous_frame, page=page, stable=stable)
            drag_ready = (self._protagonist_confirmation_ready(
                frame, previous_frame, page, previous, stable, receipt)
                if receipt is not None and receipt['step'] == 'drag' else False)
            if not page['matched']:
                preview = self._protagonist_preview(frame)
                if preview is not None:
                    previous_entry = None
                    resume_effect = self._can_resume_protagonist_effect(receipt, preview)
                    resume_drag = (receipt is not None and receipt['step'] == 'drag'
                        and getattr(self, '_protagonist_drag_resume_authorized', False))
                    resume_replacement = (receipt is not None and receipt['step'] == 'replacement_cancel'
                        and getattr(self, '_protagonist_replacement_resume_authorized', False))
                    if (receipt is not None and (receipt['step'] in ('entry', 'opened')
                            or resume_effect or resume_drag or resume_replacement)
                            and frame is not previous_frame
                            and self._same_protagonist_preview(previous_preview, preview)):
                        if not self._protagonist_prepare_roster(deadline, preview=preview, resume_drag=resume_drag,
                                resume_replacement=resume_replacement):
                            return self._season_event_failed('选择主角', 'preview_frontline_identity_not_confirmed')
                        previous = previous_frame = previous_preview = previous_departure = None
                        continue
                    # 即使能看到底层整备或选择控件，阵容预览也无法证明已提交或已离开。
                    previous_preview, previous_frame = preview, frame
                    previous = previous_departure = None
                    continue
                previous_preview = None
                observed = self._observe_selection_return(frame, full_navigation=False)
                self._check_page_navigation_deadline(deadline)
                if (receipt is not None and receipt['step'] == 'confirm'
                        and frame is not previous_frame and previous_departure is not None
                        and self._season_departure('选择主角', previous_departure, observed)):
                    result = self._complete_season_event()
                    if result:
                        self._clear_protagonist_flow()
                    return result
                entry = (self._season_preparation_action(frame) if observed[0] == 'preparation'
                    and receipt is not None and receipt['step'] in ('entry', 'opened')
                    and self._preparation_action_uncovered(frame) else None)
                entry = entry.center if entry is not None and normalized_label(entry.source) == '选择主角' else None
                self._check_page_navigation_deadline(deadline)
                if (entry is not None and previous_entry is not None and frame is not previous_frame
                        and max(abs(a-b) for a,b in zip(entry, previous_entry)) <= 12):
                    if not self._protagonist_prepare_roster(deadline):
                        return self._season_event_failed('选择主角', 'frontline_identity_not_confirmed')
                    previous = previous_frame = previous_departure = None
                    previous_entry = None
                    continue
                previous_entry = entry
                previous_departure = observed
                previous, previous_frame = page, frame
                continue
            previous_departure = previous_preview = None
            previous_entry = None
            if not stable:
                previous, previous_frame = page, frame
                self.operator.sleep(.2)
                continue
            if receipt is not None and receipt['step'] == 'confirm':
                previous, previous_frame = page, frame
                continue  # 结果不确定的确认或拖动禁止重放。
            if (receipt is not None and receipt['step'] == 'replacement_cancel'
                    and getattr(self, '_protagonist_partial_cancel_proof', None) is not None):
                if not self._protagonist_reinspect_partial_cancel(deadline, frame, previous_frame, page, previous):
                    return self._season_event_failed('选择主角', 'partial_cancel_fresh_identity_not_confirmed')
                previous = previous_frame = None
                continue
            if receipt is None:
                self._check_page_navigation_deadline(deadline)
                self._save_season_input('选择主角', 'opened', '')
                receipt = self._season_event_receipt
            if not getattr(self, '_protagonist_roster', ()):
                resume_drag = (receipt is not None and receipt['step'] == 'drag'
                    and getattr(self, '_protagonist_drag_resume_authorized', False))
                resume_replacement = (receipt is not None and receipt['step'] == 'replacement_cancel'
                    and getattr(self, '_protagonist_replacement_resume_authorized', False))
                if receipt is not None and receipt['step'] not in ('entry', 'opened') and not resume_drag and not resume_replacement:
                    return self._season_event_failed('选择主角', 'frontline_identity_not_retained')
                if not self._protagonist_prepare_roster(deadline, page, resume_drag=resume_drag,
                        resume_replacement=resume_replacement):
                    return self._season_event_failed('选择主角', 'frontline_identity_not_confirmed')
                previous = previous_frame = None
                continue
            if receipt['step'] == 'entry':
                self._check_page_navigation_deadline(deadline)
                self._save_season_input('选择主角', 'opened', '')
                receipt = self._season_event_receipt
            if receipt['step'] == 'replacement_cancel':
                partial = getattr(self, '_protagonist_partial_roster', None)
                if partial is not None and tuple(receipt.get('rejected', ())) != partial['rejected']:
                    return self._season_event_failed('选择主角', 'partial_cancel_chain_not_authenticated')
                self._save_season_input('选择主角', 'effect', '', confirm_attempts=0)
                receipt = self._season_event_receipt
            if receipt['step'] == 'opened':
                effect = page['effect']
                if effect is None:
                    return self._season_event_failed('选择主角', 'effect_not_grounded')
                observed_confirm_preview = self._protagonist_observed_confirm_preview(receipt)
                preserve_effect = False
                if observed_confirm_preview:
                    if receipt['choices'] != [effect.source]:
                        return self._season_event_failed('选择主角', 'recovered_effect_identity_changed')
                    current_button = confirm_evidence(frame, page['confirm'])
                    previous_button = confirm_evidence(previous_frame, previous['confirm'])
                    preserve_effect = current_button.enabled and previous_button.enabled
                    self._protagonist_diagnostics_gate(dict(kind='recovered_effect_state', ready=True,
                        recovery_reason='unfinished_confirm_target', skipped_roles=list(receipt['rejected']),
                        effect=effect.source,
                        action='retain_current_effect' if preserve_effect else 'ground_effect_for_next_role',
                        confirm_current=asdict(current_button), confirm_previous=asdict(previous_button),
                        blocked_by=[]), frame=frame, previous_frame=previous_frame)
                self._check_page_navigation_deadline(deadline)
                self._save_season_input('选择主角', 'effect', effect.source, choices=[effect.source])
                self._check_page_navigation_deadline(deadline)
                if not preserve_effect and not self.operator.click_box(effect, after_sleep=.3):
                    return False
                previous = previous_frame = None
                continue
            if receipt['step'] == 'effect':
                if page['effect'] is None or receipt.get('choices') != [page['effect'].source]:
                    return self._season_event_failed('选择主角', 'effect_identity_changed')
                candidates = self._protagonist_candidates(frame, previous_frame, receipt)
                order = self._protagonist_candidate_order()
                selected = candidates[0][1] if candidates else None
                fallback_enabled = getattr(self, '_protagonist_frontline_fallback', DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK)
                selection_source = None
                if selected is not None:
                    selection_source = 'configured' if selected in order else 'frontline_fallback'
                empty_reason = ('no_verified_selectable_frontline_role' if fallback_enabled
                                else 'no_configured_role_without_aura')
                self._protagonist_diagnostics_gate(dict(kind='configured_role_selection', ready=bool(candidates),
                    configured_order=list(order), frontline_fallback_enabled=fallback_enabled,
                    selection_source=selection_source,
                    skipped_roles=list(receipt.get('rejected', ())),
                    skip_reasons={name: ('unfinished_confirm_target' if name in getattr(
                        self, '_protagonist_unfinished_confirm_targets', ()) else 'previously_rejected_role')
                        for name in receipt.get('rejected', ())},
                    eligible=[name for _, name, _ in candidates],
                    selected=selected, blocked_by=[] if candidates else [empty_reason]),
                    frame=frame, previous_frame=previous_frame)
                if not candidates:
                    return self._season_event_failed('选择主角', empty_reason)
                index, name, _priority = candidates[0]
                self._check_page_navigation_deadline(deadline)
                self._protagonist_drag_portraits = tuple(front_portrait(frame, i) for i in range(4))
                self._save_season_input('选择主角', 'drag', name)
                self.__dict__.pop('_protagonist_effect_resume_context', None)
                self._check_page_navigation_deadline(deadline)
                if not self.operator.drag_to(FRONT_CENTERS[index], .56, .5, .4):
                    return False
                previous = previous_frame = None
                continue
            if receipt['step'] == 'drag':
                if drag_ready:
                    self._check_page_navigation_deadline(deadline)
                    self._invalidate_selection_event_evidence('选择主角')
                    self._save_season_input('选择主角', 'confirm', receipt['target'])
                    self._check_page_navigation_deadline(deadline)
                    if not self.operator.click_box(page['confirm'], after_sleep=.4):
                        return False
                    previous = previous_frame = None
                    continue
                if self._restore_missing_protagonist_effect(deadline, frame, previous_frame, page, previous, receipt):
                    previous = previous_frame = None
                    continue
            previous, previous_frame = page, frame
            self.operator.sleep(.2)
        return self._season_event_failed('选择主角', 'bounded_navigation_exhausted')
