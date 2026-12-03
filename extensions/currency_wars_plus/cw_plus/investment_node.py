# Yukki/ssyb：报价和已发送的选择绑定到同一次投资，确认和退场分别验证。
"""认证投资页控件，在恢复过程中保留有界的输入收据。"""

from base64 import b64decode, b64encode
from dataclasses import dataclass
import re
import time
import unicodedata

import cv2
import numpy as np
from loguru import logger
from SRACore.operators.model import Box
from SRACore.util.errors import ThreadStoppedError
from tasks.img import IMG

from .images import CWIMG
from .season_common import normalized_label, rows_to_boxes
from .unicode_templates import load_match_template


NODE = CWIMG.SELECT_INVEST_STRATEGY
RECEIPT_PREFIX = "investment_node:"
CARD_CENTERS = (.24, .50, .76)
BADGE_CENTERS = (.328, .588, .848)
CARD_NAME = re.compile(r"[\u3400-\u9fffA-Za-z0-9·・★]+(?:,[\u3400-\u9fffA-Za-z0-9·・★]+)*\+?\Z")
CARD_TITLE_ROI = (.13, .421, .87, .485)
CARD_TITLE_Y = .454
TITLE_CANDIDATE_CONFIDENCE = .85
INVESTMENT_SUCCESSORS = {(1, 2): (1, 3), (2, 1): (2, 2), (3, 1): (3, 2)}
ART_MASK_SHAPE = (12, 8)
TITLE_MASK_SHAPE = (48, 7)
ART_MASK_BYTES = 12
TITLE_MASK_BYTES = 42
VISUAL_RECEIPT = "v2:"
OBSERVATION_RECEIPT = "observe"
OBSERVATION_SECONDS = 42
RECOVERY_SECONDS = 8
STARTUP_DEPARTURE_SECONDS = 60
MAX_SELECTIONS = 2


class InvestmentNodeStalled(RuntimeError):
    """投资流程已使用自己的观测预算，并保留最近一次输入记录。"""


@dataclass(frozen=True)
class InvestmentPage:
    deck: tuple[str, ...] | None
    selection: str
    confirmation: Box | None = None
    target: tuple[int, float] = (1, .5)
    visual: tuple[tuple[int, int], ...] | None = None


def _crop(frame, roi):
    return frame.crop(tuple(round(point * frame.size[index % 2]) for index, point in enumerate(roi)))


def _located_at(box, frame, x, y, tolerance):
    return box is not None and max(abs(box.center[0] / frame.width - x),
        abs(box.center[1] / frame.height - y)) < tolerance


def _valid_card_name(name):
    return 2 <= len(name.removesuffix("+")) <= 23 and CARD_NAME.fullmatch(name) is not None


def _labels_by_slot(frame, boxes, center_y, validator):
    names = [[] for _ in CARD_CENTERS]
    for box in boxes:
        name = normalized_label(unicodedata.normalize("NFKC", box.source))
        if not validator(name) or abs(box.center[1] / frame.height - center_y) > .017:
            continue
        for index, x in enumerate(CARD_CENTERS):
            if abs(box.center[0] / frame.width - x) < .08:
                names[index].append((name, box))
                break
    return names


def _three_labels(task, frame, roi, center_y, validator):
    names = _labels_by_slot(frame, task._season_boxes(frame, roi), center_y, validator)
    return tuple(slot[0][0] for slot in names) if all(len(slot) == 1 for slot in names) else None


def _reread_card_title(task, frame, index, name, box):
    # 检测到的卡框确定横向范围。标题带取窄区，把副标题和插图排除在独立识别裁图外。
    center, margin = CARD_CENTERS[index], round(.006 * frame.width)
    left = max(round((center - .08) * frame.width), box.left - margin)
    right = min(round((center + .08) * frame.width), box.left + box.width + margin)
    crop = frame.crop((left, round(.439 * frame.height), right, round(.466 * frame.height)))
    task._check_stop()
    result = task.operator.ocr_engine(crop, use_det=False, use_cls=False, use_rec=True)
    task._check_stop()
    texts, scores = getattr(result, "txts", None), getattr(result, "scores", None)
    return (texts is not None and scores is not None and len(texts) == len(scores) == 1
            and np.isfinite(scores[0]) and scores[0] > .9
            and normalized_label(unicodedata.normalize("NFKC", texts[0])) == name)


def _card_titles(task, frame):
    try:
        bounds = tuple(round(point * frame.size[index % 2]) for index, point in enumerate(CARD_TITLE_ROI))
        crop = frame.crop(bounds)
        raw = task._vision._engine_ocr(crop, minimum_confidence=TITLE_CANDIDATE_CONFIDENCE)
        strong = _labels_by_slot(frame, rows_to_boxes(raw, bounds[:2], crop.size), CARD_TITLE_Y, _valid_card_name)
        if any(len(slot) > 1 for slot in strong):
            return None
        if not all(strong):
            candidates = _labels_by_slot(frame, rows_to_boxes(raw, bounds[:2], crop.size,
                confidence=TITLE_CANDIDATE_CONFIDENCE), CARD_TITLE_Y, _valid_card_name)
            for index, slot in enumerate(strong):
                if slot:
                    continue
                candidate = candidates[index]
                if len(candidate) != 1 or not _reread_card_title(task, frame, index, *candidate[0]):
                    return None
                slot.extend(candidate)
        deck = tuple(slot[0][0] for slot in strong)
        return deck if len(set(deck)) == 3 else None
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception:
        task._check_stop()
        return None


def _confirmation(frame):
    """已验证的可用按钮为浅色中性底配深色字。归档的未选中画面中，同一个居中字形呈深紫底浅字。模板未匹配时，按钮状态继续未知。
    """
    left, top, right, bottom = (.475, .885, .535, .937)
    region = _crop(frame, (left, top, right, bottom)).convert("RGB")
    template = load_match_template(IMG.ENSURE2, True)
    height, width = template.shape
    gray = np.asarray(region.convert("L"))
    if region.width < width or region.height < height:
        return "unknown", None
    minimum, maximum, dark, light = cv2.minMaxLoc(cv2.matchTemplate(
        gray, template, cv2.TM_CCOEFF_NORMED))
    for value, (x, y), selected in ((maximum, light, True), (-minimum, dark, False)):
        if value < .90:
            continue
        rgb = np.asarray(region)[y:y + height, x:x + width]
        # 只比较模板背景像素。文字和旁边的勾号反差相反，应从底色测量中剔除。
        red, green, blue = np.median(rgb[template >= 205], axis=0)
        if selected and min(red, green, blue) >= 175 and max(red, green, blue) - min(red, green, blue) <= 34:
            return "selected", Box(round(left * frame.width) + x, round(top * frame.height) + y,
                                   width, height, source=IMG.ENSURE2)
        if not selected and max(red, green) <= 100 and blue >= max(red, green) + 14:
            return "unselected", None
    return "unknown", None


def _visual_mask(frame, roi, size, threshold):
    gray = np.asarray(_crop(frame, roi).convert("L"))
    small = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    return int.from_bytes(np.packbits(small > threshold).tobytes(), "big")


def _valid_visual(cards):
    return (len(cards) == len(set(cards)) == 3 and all(
        6 <= art.bit_count() <= 82 and 3 <= title.bit_count() <= 180 for art, title in cards))


def _card_visual(frame):
    # 避开悬停或选中边框、收藏角标和动态背景，保留中央插图的形状及能区分标题的字形。
    if frame.width < 640 or frame.height < 360:
        return None
    cards = tuple((_visual_mask(frame, (x - .045, .276, x + .045, .367), ART_MASK_SHAPE, 150),
                   _visual_mask(frame, (x - .10, .438, x + .10, .469), TITLE_MASK_SHAPE, 135))
                  for x in CARD_CENTERS)
    return cards if _valid_visual(cards) else None


def _mask_distance(first, second):
    return (first ^ second).bit_count() / (first | second).bit_count()


def _same_visual(first, current):
    return first is not None and current is not None and len(first) == len(current) == 3 and all(
        _mask_distance(a[0], b[0]) <= .12 and _mask_distance(a[1], b[1]) <= .16
        for a, b in zip(first, current))


def _different_visual(first, current):
    # 尝试确认后，单凭卡片移动、插图变化或标题变化，都不足以证实是一次新报价。
    return first is not None and current is not None and len(first) == len(current) == 3 and all(
        _mask_distance(a[0], b[0]) > .33 and _mask_distance(a[1], b[1]) > .42
        for a in first for b in current)


def read_investment(task, frame, *, with_deck=True):
    """读取页面控件，标题文本仍供诊断和兼容旧收据使用。"""
    window = task.operator.window_context
    if frame is None or tuple(frame.size) != (window.width, window.height):
        return None
    if not _located_at(task._locate_page_template(NODE, frame), frame, .50, .093, .035):
        return None
    selection, confirmation = _confirmation(frame)
    if selection == "unknown":
        return InvestmentPage(None, selection)
    deck = _card_titles(task, frame) if with_deck else None
    target = (1, .5)
    if selection == "unselected":
        badge = task._locate_page_template(CWIMG.COLLECTION, frame)
        for index, center in enumerate(BADGE_CENTERS):
            if _located_at(badge, frame, center, .214, .04):
                target = (index, badge.center[0] / frame.width - .085)
                break
    return InvestmentPage(deck, selection, confirmation, target, _card_visual(frame))


def _same_controls(first, current):
    if first is None or current is None or first.selection not in ("selected", "unselected"):
        return False
    if first.selection != current.selection:
        return False
    if current.selection == "unselected" and (first.target[0] != current.target[0]
            or abs(first.target[1] - current.target[1]) > .012):
        return False
    if current.confirmation is None or first.confirmation is None:
        return first.confirmation is current.confirmation is None
    return max(abs(a - b) for a, b in zip(first.confirmation.center, current.confirmation.center)) <= 12


def _same_page(first, current):
    return _same_controls(first, current) and first.deck is not None and first.deck == current.deck


def _refreshes_unspent(task, frames):
    return all(_three_labels(task, source, (.17, .773, .83, .814), .792,
                            lambda label: label == "刷新次数1") == ("刷新次数1",) * 3
               for source in frames)


def active_receipt(task):
    if getattr(task, "_runtime_node_pending", None) == NODE:
        receipt = getattr(task, "_runtime_node_receipt", None)
        if receipt is not None and "investment_deck" in receipt:
            return receipt
    return None


def receipt_summary(receipt):
    reward = receipt["investment_reward"] or "none"
    cards = receipt.get("investment_visual")
    if cards is not None:
        packed = b"".join(art.to_bytes(ART_MASK_BYTES, "big") + title.to_bytes(TITLE_MASK_BYTES, "big")
                          for art, title in cards)
        identity = VISUAL_RECEIPT + b64encode(packed).decode("ascii")
    elif receipt["investment_deck"] is not None:
        identity = "|".join(receipt["investment_deck"]).replace("，", ",")
    else:
        identity = OBSERVATION_RECEIPT
    return (f"{RECEIPT_PREFIX}{receipt['investment_selections']}:"
            f"{int(receipt['confirmation_attempted'])}:{reward}:{receipt['investment_slot']}:"
            + identity)


def _read_receipt_identity(identity):
    if identity == OBSERVATION_RECEIPT:
        return {"investment_deck": None}
    if not identity.startswith(VISUAL_RECEIPT):
        names = tuple(identity.replace("，", ",").split("|"))
        if len(names) == len(set(names)) == 3 and all(_valid_card_name(name) for name in names):
            return {"investment_deck": names}
        return None
    encoded = identity.removeprefix(VISUAL_RECEIPT)
    try:
        raw = b64decode(encoded, validate=True)
    except ValueError:
        return None
    stride = ART_MASK_BYTES + TITLE_MASK_BYTES
    if len(raw) != 3 * stride or b64encode(raw).decode("ascii") != encoded:
        return None
    cards = tuple((int.from_bytes(raw[i:i + ART_MASK_BYTES], "big"),
                   int.from_bytes(raw[i + ART_MASK_BYTES:i + stride], "big"))
                  for i in range(0, len(raw), stride))
    return {"investment_deck": None, "investment_visual": cards} if _valid_visual(cards) else None


def checkpoint_receipt(checkpoint):
    summaries = [entry for entry in getattr(checkpoint, "pending_actions", ())
                 if entry.startswith(RECEIPT_PREFIX)]
    if not summaries:
        return None
    if len(summaries) == 1:
        parts = summaries[0].split(":", 5)
        if (len(parts) == 6 and parts[1] in ("0", "1", "2") and parts[2] in ("0", "1")
                and parts[4] in ("-1", "0", "1", "2")):
            _, count, confirmed, reward, slot, recorded_identity = parts
            identity = _read_receipt_identity(recorded_identity)
            if (identity is not None and reward in {"none", "simple", "equipment"} and (count != "0" or confirmed == "1")
                    and (reward == "none" or confirmed == "1") and (count == "0") == (slot == "-1")):
                return dict(node=NODE, selection_attempted=count != "0", selection_returned=False,
                    confirmation_attempted=confirmed == "1", **identity,
                    investment_selections=int(count), investment_slot=int(slot),
                    investment_reward=None if reward == "none" else reward)
    raise InvestmentNodeStalled("投资策略检查点收据无法核验，已保留现场")


def startup_preparation_pair(task):
    """独立读取普通整备帧。此处只观测，不借用预览状态。"""
    stage = first = None
    deadline = task._page_navigation_limit(STARTUP_DEPARTURE_SECONDS)
    for _ in range(2):
        task._check_stop()
        if time.monotonic() >= deadline:
            return None
        frame = task._capture_page_frame()
        if frame is None or frame is first:
            return None
        if any("返回投资" in normalized_label(box.source)
               for box in task._season_boxes(frame, (.85, .025, .99, .087))):
            return None
        observed = task._card_event_preparation_board(frame)
        if (observed is None or time.monotonic() >= deadline
                or task._observe_selection_return(frame)[0] != "preparation"
                or time.monotonic() >= deadline):
            return None
        if first is not None:
            return observed[:2] if observed == stage else None
        first, stage = frame, observed
        task.operator.sleep(.25)
    return None


def checkpoint_preparation_departure(checkpoint, observed_round):
    if (len(checkpoint.pending_actions) != 1 or checkpoint.season_event_receipt is not None
            or checkpoint.pending_battle_id is not None or checkpoint.association == "uncertain"
            or checkpoint.phase not in {"stage_transition", "preparation", "ready", "stopped", "recovering"}):
        return False
    if observed_round == checkpoint.observed_round:
        return True
    if INVESTMENT_SUCCESSORS.get(checkpoint.observed_round) != observed_round:
        return False
    events = checkpoint.confirmed_events
    round_label = f"{observed_round[0]}-{observed_round[1]}"
    if f"investment_preview_context_verified:{round_label}" in events:
        return True
    # 到达预期下一回合的棋盘仍不足以证明推进，须核对同一场已记战斗、投资节点及其后发生的原生整备事件。
    battle = f"battle_entered:{checkpoint.last_counted_battle_id}"
    cycle = f"cycle:{checkpoint.completed_cycles}:page:"
    node = cycle + "select_invest_strategy.png"
    return (battle in events and node in events and events.index(battle) < events.index(node)
            and any(cycle + name in events[events.index(node) + 1:]
                    for name in ("fold.png", "preparation_stage.png")))


def _persist(task):
    if not task._record_checkpoint(phase="stage_transition"):
        raise InvestmentNodeStalled("投资策略输入收据无法保存，已保留现场")


def _log(task, evidence, page=None, frame=None, *, failure=False):
    receipt = active_receipt(task) or {}
    detail = {"evidence": evidence, "deck": page.deck if page is not None else receipt.get("investment_deck"),
        "visual_card_group": page.visual is not None if page is not None else bool(receipt.get("investment_visual")),
        "selection": page.selection if page is not None else None,
        "confirmation": page.confirmation.center if page is not None and page.confirmation is not None else None,
        "selection_attempts": receipt.get("investment_selections", 0), "card_slot": receipt.get("investment_slot"),
        "confirmation_attempted": receipt.get("confirmation_attempted", False),
        "reward_attempted": receipt.get("investment_reward")}
    if failure:
        logger.warning(f"[投资策略] {detail}")
        if frame is not None:
            task._vision.capture_sample("investment_node_unresolved", detail, critical=True, frame=frame)
    else:
        logger.info(f"[投资策略] {detail}")


def _start_receipt(task, page, *, selection_attempted, visual):
    task._invalidate_roster_evidence("investment_reward_unknown")
    task._record_runtime_node_input(NODE, selection_attempted=selection_attempted)
    receipt = task._runtime_node_receipt
    receipt.update(investment_deck=None, investment_visual=visual, investment_selections=0, investment_reward=None,
                   investment_slot=page.target[0] if selection_attempted else -1)
    return receipt


def _save_reward(task, receipt, reward):
    receipt["investment_reward"] = reward
    task._invest_simple_equipment_pending = reward == "simple"
    _persist(task)


def _legacy_group(task, first_frame, frame):
    first = _card_titles(task, first_frame)
    current = _card_titles(task, frame)
    return current if first is not None and first == current else None


def run_investment(task, deadline):
    """推进一次已认证的投资，同一张获证实的卡最多补试一次。"""
    receipt = active_receipt(task)
    resuming = receipt is not None
    deadline = task._page_navigation_limit(RECOVERY_SECONDS if resuming else OBSERVATION_SECONDS, deadline)
    if getattr(task, "_runtime_node_pending", None) is not None and receipt is None:
        raise InvestmentNodeStalled("待确认的节点收据与投资页不一致")
    previous = previous_runtime = previous_frame = last_frame = last_page = None
    legacy_reviewed = in_flight = False
    last_selection_at = (receipt.get("investment_last_selection_at", time.monotonic())
                         if receipt is not None and receipt["investment_selections"] else -float("inf"))
    for _ in range(64):
        task._check_stop()
        if time.monotonic() >= deadline:
            break
        frame = task._capture_page_frame()
        if frame is None or frame is previous_frame:
            previous = previous_runtime = None
            task.operator.sleep(min(.55, max(0.0, deadline - time.monotonic())))
            continue
        page = read_investment(task, frame, with_deck=False)
        if page is None:
            in_flight = False
        last_frame, last_page = frame, page
        if time.monotonic() >= deadline:
            break
        if _same_controls(previous, page):
            stable_visual = _same_visual(previous.visual, page.visual)
            confirmed = receipt is not None and receipt["confirmation_attempted"]
            before_visual = receipt.get("investment_visual") if receipt is not None else None
            before_names = receipt.get("investment_deck") if receipt is not None else None
            identity_matches = (stable_visual and _same_visual(before_visual, previous.visual)
                                and _same_visual(before_visual, page.visual))
            if resuming and not confirmed and page.selection == "unselected":
                # 已持久化的选择尝试可能跨过进程重启。取消自动重放并保留这次收据。
                break
            review_needed = (confirmed and page.selection == "unselected"
                             or not confirmed and page.selection == "selected")
            if before_names is not None and review_needed and not legacy_reviewed:
                legacy_reviewed = True
                names = _legacy_group(task, previous_frame, frame)
                if names is None or (not confirmed and names != before_names):
                    break  # 每次调用最多补读一组旧版帧对，保留原收据。
            else:
                names = None

            if confirmed:
                different = (stable_visual and _different_visual(before_visual, previous.visual)
                             and _different_visual(before_visual, page.visual))
                if page.selection == "unselected" and (different or (
                        names is not None and not set(before_names) & set(names))):
                    if not _refreshes_unspent(task, (previous_frame, frame)):
                        break
                    task._check_page_navigation_deadline(deadline)
                    _log(task, "successor_investment_deck", page)
                    task._finish_investment_departure("next_investment_deck")
                    return False
                if resuming and page.selection == "unselected" and (stable_visual or legacy_reviewed):
                    break  # 无法证明当时报价是新报价时，保留旧输入的限制。
                if resuming and page.selection == "unselected" and before_visual is before_names is None:
                    break  # 只读收据不能授权操作尚未绑定的新报价。
            else:
                if page.selection == "selected" and page.confirmation is not None:
                    conflicting_visual = stable_visual and _different_visual(before_visual, page.visual)
                    continuous = in_flight and time.monotonic() - last_selection_at <= RECOVERY_SECONDS
                    if not (receipt is None or identity_matches or names is not None
                            or (continuous and not conflicting_visual)):
                        if before_visual is before_names is None or conflicting_visual:
                            break
                        previous, previous_runtime, previous_frame = page, None, frame
                        task.operator.sleep(min(.25, max(0.0, deadline - time.monotonic())))
                        continue
                    receipt = receipt or _start_receipt(task, page, selection_attempted=False,
                                                       visual=page.visual if stable_visual else None)
                    task._check_page_navigation_deadline(deadline)
                    receipt["confirmation_attempted"] = True
                    _persist(task)
                    task._check_page_navigation_deadline(deadline)
                    _log(task, "selected_confirmation_enabled", page)
                    input_returned = task.operator.click_box(page.confirmation, after_sleep=.4)
                    logger.info(f"[投资策略] 已发送一次确认，输入返回={bool(input_returned)}，等待退场")
                    legacy_reviewed = False
                    previous = previous_runtime = None
                    previous_frame = frame
                    continue
                if (page.selection == "unselected" and (receipt is None or (in_flight and identity_matches and
                            receipt["selection_returned"] is False
                            and receipt["investment_selections"] < MAX_SELECTIONS))
                        and time.monotonic() - last_selection_at >= 1.25):
                    receipt = receipt or _start_receipt(task, page, selection_attempted=True,
                                                       visual=page.visual if stable_visual else None)
                    task._check_page_navigation_deadline(deadline)
                    receipt["investment_selections"] += 1
                    _persist(task)
                    task._check_page_navigation_deadline(deadline)
                    _log(task, "same_card_still_unselected" if receipt["investment_selections"] > 1
                         else "first_card_unselected", page)
                    # 角标位置变化或消失可能改变策略默认槽位，重试仍指向收据中的原卡。
                    slot = receipt["investment_slot"]
                    x = page.target[1] if page.target[0] == slot else CARD_CENTERS[slot]
                    last_selection_at = receipt["investment_last_selection_at"] = time.monotonic()
                    receipt["selection_returned"] = bool(task.operator.click_point(
                        x, .38, after_sleep=.4, tag="选择投资策略卡面"))
                    in_flight = True
                    previous = previous_runtime = None
                    previous_frame = frame
                    continue
        observed = None
        if page is None and receipt is not None:
            # 无关截图中的局部信息不能授权点击奖励，也不能结清旧投资收据。
            simple = task._locate_page_template(CWIMG.SELECT_SIMPLE_EQUIPMENT, frame)
            observed = (("investment_simple_equipment", simple) if simple is not None else
                task._observe_page_frame(frame, full_navigation=False, ignore_pending_equipment=True))
            if time.monotonic() >= deadline:
                break
            same_simple = bool(previous_runtime and previous_runtime[0] == observed[0]
                == "investment_simple_equipment" and max(abs(a - b) for a, b in
                    zip(previous_runtime[1].center, observed[1].center)) <= 12)
            stable = previous_runtime is not None and (same_simple or
                (observed[0] != "investment_simple_equipment" and
                 task._stable_runtime_successor(previous_runtime, previous_frame, observed, frame)))
            if stable:
                phase, payload = observed
                if receipt["confirmation_attempted"] and receipt["investment_reward"] is None:
                    if phase == "investment_simple_equipment":
                        _save_reward(task, receipt, "simple")
                        task._check_page_navigation_deadline(deadline)
                        task.operator.click_point(.8, .25, after_sleep=.4, tag="阿哈大悦选择装备4")
                        _log(task, "simple_equipment_input")
                        previous = previous_runtime = None
                        previous_frame = frame
                        continue
                    if phase == "equipment_choice" and payload is not None and payload.matched:
                        if task._handle_equipment_choice(payload, deadline, observe_departure=False,
                                before_input=lambda: _save_reward(task, receipt, "equipment")):
                            _log(task, "equipment_input")
                        previous = previous_runtime = None
                        previous_frame = frame
                        continue
                independent_advance = (receipt["confirmation_attempted"] and phase == "advance"
                    and payload[1].source in (CWIMG.CLICK_BLANK, CWIMG.NEXT_STEP))
                if independent_advance or task._runtime_page_leaves_node(observed, NODE):
                    _log(task, "successor:" + phase)
                    task._finish_investment_departure(phase)
                    return False
        previous, previous_runtime, previous_frame = page, observed, frame
        interval = .55 if receipt is not None and receipt["confirmation_attempted"] else .25
        task.operator.sleep(min(interval, max(0.0, deadline - time.monotonic())))
    task._check_stop()
    _log(task, "no_confirmed_investment_departure", last_page, last_frame, failure=True)
    raise InvestmentNodeStalled("投资策略有界核验结束，未确认退场，已保留输入收据和现场")


def finish_investment_departure(task, phase):
    receipt = active_receipt(task)
    if receipt is None:
        return
    task._runtime_node_pending = None
    checkpoint = getattr(task._session_store, "checkpoint", None)
    pending = [entry for entry in getattr(checkpoint, "pending_actions", ())
               if not entry.startswith(RECEIPT_PREFIX)]
    if not task._record_checkpoint(pending_actions=pending):
        task._runtime_node_pending = CWIMG.SELECT_INVEST_STRATEGY
        raise InvestmentNodeStalled("投资策略退场已确认，但无法清除待确认记录")
    receipt.update(departure_confirmed=True, departure_at=time.monotonic())
    task._invest_simple_equipment_pending = False
    if receipt["investment_reward"] is not None:
        task._equipment_choice_pending = None
        task._invalidate_equipment_resources("investment_equipment_confirmed")
        task._invalidate_level()
        task._coin_action_costs.clear()
        task._last_coins_read = task._last_coin_observation = None
    if task._selection_event_pending is None:
        task._last_selection_sent = False
    logger.info(f"[节点退场] 已连续两帧确认后继={phase}，解除投资策略收据")
