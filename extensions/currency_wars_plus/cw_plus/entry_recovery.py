# Yukki/ssyb：原入口定位失败后才启用此恢复，未辨认的前景页面持续阻挡背景导航。
"""在限定观察和输入额度内恢复已知的启动页和投资页。投资选择、开局和重置仍归原流程。
允许操作的控件须由同帧的正向证据确认，发送前即消耗机会，同次恢复中不重试。
"""
from __future__ import annotations

import json
import math
import time

from loguru import logger
from tasks.img import SGIMG

from .entry_overlay import enemy_info, enemy_info_hint, same_enemy_info
from .images import CWIMG
from .season_common import normalized_label, unique_label_box

RECOVERY_SECONDS = 30
MAX_FRAMES = 12
TRAIN_SUPPLY_HEADER = (.25, .03, .75, .16)
TRAIN_SUPPLY_REWARD = (.35, .45, .65, .69)
TRAIN_SUPPLY_FOOTER = (.20, .72, .80, .99)
TRAIN_SUPPLY_CLAIM = "点击领取今日补给"
TRAIN_SUPPLY_CLOSE = "点击空白处关闭"


def _box_valid(box, frame):
    if box is None or frame is None:
        return False
    try:
        values = tuple(float(v) for v in (box.left, box.top, box.width, box.height))
        return (all(math.isfinite(v) for v in values) and values[2] > 0 and values[3] > 0
            and 0 <= values[0] < values[0] + values[2] <= frame.width
            and 0 <= values[1] < values[1] + values[3] <= frame.height)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False


def _same_box(first, second):
    return (first is not None and second is not None
        and max(abs(a-b) for a, b in zip(first.center, second.center)) <= 12
        and abs(first.width-second.width) <= 12 and abs(first.height-second.height) <= 12)


def _supply_text_boxes(task, frame, roi):
    left, top, right, bottom = roi
    return [box for box in task._season_boxes(frame, roi)
            if _box_valid(box, frame)
            and left * frame.width <= box.center[0] <= right * frame.width
            and top * frame.height <= box.center[1] <= bottom * frame.height]


def _supply_reward_evidence(task, frame):
    reward = _supply_text_boxes(task, frame, TRAIN_SUPPLY_REWARD)
    numbers = [box for box in reward if normalized_label(box.source).isdigit()]
    names = [box for box in reward if normalized_label(box.source) == "星琼"]
    combined = [box for box in reward if normalized_label(box.source) == "90星琼"]
    if len(numbers) == len(names) == 1 and not combined:
        amount, name = numbers[0], names[0]
        if (normalized_label(amount.source) == "90" and amount.center[1] < name.center[1]
                and abs(amount.center[0] - name.center[0]) <= .03 * frame.width):
            return amount, name
    if len(combined) == 1 and not numbers and not names:
        return tuple(combined)
    return ()


def _read_train_supply(task, frame):
    if frame is None or tuple(frame.size) != (task.operator.window_context.width,
                                            task.operator.window_context.height):
        return None
    art = task._locate_page_template(SGIMG.TRAIN_SUPPLY, frame)
    if not _box_valid(art, frame):
        title = unique_label_box(_supply_text_boxes(task, frame, TRAIN_SUPPLY_HEADER), ("列车补给",))
        if title is None:
            return None
        footer = _supply_text_boxes(task, frame, TRAIN_SUPPLY_FOOTER)
        claim = unique_label_box(footer, (TRAIN_SUPPLY_CLAIM,))
        if claim is not None:
            reward = _supply_reward_evidence(task, frame)
            if reward:
                return "revealed", (title, *reward), claim
        return "unconfirmed", (title,), None
    footer = _supply_text_boxes(task, frame, TRAIN_SUPPLY_FOOTER)
    if any(normalized_label(box.source) == TRAIN_SUPPLY_CLAIM for box in footer):
        claim = unique_label_box(footer, (TRAIN_SUPPLY_CLAIM,))
        if claim is not None and not _supply_reward_evidence(task, frame):
            return "claim", (art,), claim
        return "unconfirmed", (art,), None
    return "close", (art,), unique_label_box(footer, (TRAIN_SUPPLY_CLOSE,))


def _same_supply_control(first_frame, first, second_frame, second):
    return (second_frame is not first_frame and second is not None
            and first[0] == second[0] and len(first[1]) == len(second[1])
            and all(_same_box(a, b) for a, b in zip(first[1], second[1]))
            and _same_box(first[2], second[2]))


def recover_train_supply(task):
    """面板不存在时返回 None，受到阻挡时返回 False，允许寻找下一页时返回 True。"""
    deadline = task._page_navigation_limit(RECOVERY_SECONDS)
    first_frame = task._capture_page_frame()
    first = _read_train_supply(task, first_frame)
    if first is None:
        return None
    if first[0] not in ("claim", "revealed") or first[2] is None or time.monotonic() >= deadline:
        return False
    task.operator.sleep(.2)
    second_frame = task._capture_page_frame()
    second = _read_train_supply(task, second_frame)
    if (not _same_supply_control(first_frame, first, second_frame, second)
            or time.monotonic() >= deadline):
        return False
    task._check_stop()
    if second[0] == "revealed":
        logger.info("[启动补给] 两帧确认已展示90星琼，点击识别到的补给提示一次")
        return bool(task.operator.click_box(second[2], after_sleep=.3))
    logger.info("[启动补给] 两帧确认列车补给，点击领取一次")
    if not task.operator.click_box(second[2], after_sleep=4):
        return False

    # 原领取文字可能继续显示。只有另外证实奖励已揭晓，或同一面板显示明确的关闭控件时，才允许输入。
    after_frame = task._capture_page_frame()
    after = _read_train_supply(task, after_frame)
    if (after is None or after_frame is second_frame or after[0] not in ("close", "revealed")
            or after[2] is None or (after[0] == "close" and not _same_box(second[1][0], after[1][0]))
            or time.monotonic() >= deadline):
        return True
    task.operator.sleep(.2)
    latest_frame = task._capture_page_frame()
    latest = _read_train_supply(task, latest_frame)
    if (_same_supply_control(after_frame, after, latest_frame, latest)
            and time.monotonic() < deadline):
        task._check_stop()
        if latest[0] == "revealed":
            logger.info("[启动补给] 两帧确认90星琼已展示，点击识别到的补给提示一次")
        else:
            logger.info("[启动补给] 同一面板两帧确认关闭提示，点击一次")
        task.operator.click_box(latest[2], after_sleep=.3)
    return True


def _other_modal(task, frame, *, investment=False):
    # 投资页原生确认交由原处理器。通用确认框不能授权点击其后方的强敌或空白控件。
    templates = tuple(getattr(task, '_protagonist_modal_templates', ()))
    if not investment:
        templates += tuple(getattr(task, '_protagonist_confirmation_templates', ()))
    return any(task._locate_page_template(template, frame) is not None for template in templates)


def _read_page(task, frame):
    if frame is None or tuple(frame.size) != (task.operator.window_context.width,
                                            task.operator.window_context.height):
        return 'unknown', None, 'invalid_frame'
    enemy = enemy_info(task, frame)
    if enemy is not None:
        return 'enemy', enemy, 'enemy_information'
    if enemy_info_hint(task, frame):
        return 'unknown', None, 'partial_enemy_information_blocks_background'
    investment = task._locate_page_template(CWIMG.INVEST_ENVIRONMENT, frame)
    if _box_valid(investment, frame):
        if _other_modal(task, frame, investment=True):
            return 'unknown', None, 'independent_modal_over_investment'
        return 'investment', (investment,), 'investment_title_grounded'
    if _other_modal(task, frame):
        return 'unknown', None, 'independent_modal_blocks_navigation'
    boss = task._locate_page_template(CWIMG.BOSS_PREVIEW, frame)
    if not _box_valid(boss, frame):
        boss = task._locate_page_template(CWIMG.BOSS_LINEUP_TITLE, frame)
    next_step = task._locate_page_template(CWIMG.NEXT_STEP, frame)
    if (_box_valid(boss, frame) and _box_valid(next_step, frame)
            and .50*frame.width <= next_step.center[0] <= .98*frame.width
            and .80*frame.height <= next_step.center[1] <= .99*frame.height):
        return 'boss', (boss, next_step), 'boss_and_next_step_grounded'
    blank = task._locate_page_template(CWIMG.CLICK_BLANK, frame)
    if (_box_valid(blank, frame) and .10*frame.width <= blank.center[0] <= .90*frame.width
            and .50*frame.height <= blank.center[1] <= .99*frame.height):
        return 'blank', (blank,), 'click_blank_prompt_grounded'
    return 'unknown', None, 'no_allowed_entry_page'


def recover_invest_environment(task, *, trigger='investment_wait_timeout'):
    """返回已认证的当前投资选框，失败时保留既有状态。仅在原投资等待失败或原启动定位报告 UNKNOWN 后调用。
    局部截止时间受调用方已用的导航预算约束，会话、轮换和整备状态不在这里写入。
    """
    deadline = task._page_navigation_limit(RECOVERY_SECONDS)
    attempted = dict(close=False, next=False, blank=False)
    frames_seen = 0
    previous_phase = previous = previous_frame = last_frame = None
    last_reason = 'not_observed'
    decisions = []
    details = dict(kind='investment_entry_recovery', trigger=trigger,
        deadline=deadline, max_frames=MAX_FRAMES)

    def check():
        task._check_stop()
        if time.monotonic() >= deadline:
            return False
        task._check_page_navigation_deadline(deadline)
        return True

    def finish(reason, *, result=None, exception=None, sample=True):
        details.update(status='grounded' if result is not None else 'unconfirmed', reason=reason,
            last_observation_reason=last_reason, frames_seen=frames_seen, attempted=dict(attempted),
            remaining_seconds=max(0, deadline-time.monotonic()))
        if exception is not None:
            details['exception'] = dict(type=type(exception).__name__, message=str(exception)[:512])
        task._entry_recovery_diagnostic = dict(details)
        logger.info('[进入异常恢复] ' + json.dumps(details, ensure_ascii=False))
        if sample and last_frame is not None:
            related = []
            if previous_frame is not None and previous_frame is not last_frame:
                related.append(('previous_observed_frame', previous_frame))
            related.extend(decisions)
            try:
                task._vision.capture_sample('entry_invest_recovery', dict(details), critical=True,
                    frame=last_frame, related_images=tuple(related))
            except Exception as error:
                # 诊断 I/O 的异常应让位于导航失败或用户停止。
                if isinstance(error, InterruptedError) or type(error).__name__ == 'ThreadStoppedError':
                    raise
                logger.warning('[进入异常恢复] 判断原帧留证失败：' + type(error).__name__)
        if result is not None and not check():
            details.update(status='unconfirmed', reason='time_budget_exhausted_after_diagnostic')
            task._entry_recovery_diagnostic = dict(details)
            logger.info('[进入异常恢复] ' + json.dumps(details, ensure_ascii=False))
            return None
        return result

    try:
        logger.info('[进入异常恢复] trigger=' + trigger + '，开始有界只读页面核验')
        for frames_seen in range(1, MAX_FRAMES + 1):
            if not check():
                return finish('time_budget_exhausted')
            frame = task._capture_page_frame()
            last_frame = frame
            phase, current, last_reason = _read_page(task, frame)
            if not check():
                return finish('time_budget_exhausted_after_observation')
            fresh = previous_frame is not None and frame is not previous_frame
            stable = fresh and phase == previous_phase and (
                same_enemy_info(previous, current) if phase == 'enemy' else
                current is not None and previous is not None and len(previous) == len(current)
                and all(_same_box(a, b) for a, b in zip(previous, current)))
            if stable and phase == 'investment':
                return finish('investment_page_reauthenticated', result=current[0])
            action = ('close' if phase == 'enemy' else 'next' if phase == 'boss' else
                      'blank' if phase == 'blank' else None)
            if stable and action is not None:
                if attempted[action]:
                    last_reason = action + '_input_already_consumed_waiting_for_departure'
                else:
                    if not check():
                        return finish('time_budget_exhausted_before_' + action)
                    target = current.close if phase == 'enemy' else current[-1]
                    attempted[action] = True  # 在输入结果可能不确定之前先消耗机会。
                    decisions.append(('before_' + action, frame))
                    logger.info('[进入异常恢复] 已认证' + phase + '，仅发送一次' + action)
                    if not task.operator.click_box(target, after_sleep=.3):
                        return finish(action + '_input_unconfirmed')
                    if not check():
                        return finish('time_budget_exhausted_after_' + action)
                    # 转场核实后才开始观察目标页面。每个动作只能尝试一次，总导航上限仍生效。
                    deadline = task._page_navigation_limit(RECOVERY_SECONDS)
                    details['deadline'] = deadline
                    previous_phase = previous = previous_frame = None
                    continue
            previous_phase, previous, previous_frame = phase, current, frame
            task.operator.sleep(min(.15, max(0, deadline-time.monotonic())))
        return finish('frame_budget_exhausted')
    except BaseException as error:
        stopped = isinstance(error, InterruptedError) or type(error).__name__ == 'ThreadStoppedError'
        finish('stopped' if stopped else 'exception', exception=error, sample=not stopped)
        raise
