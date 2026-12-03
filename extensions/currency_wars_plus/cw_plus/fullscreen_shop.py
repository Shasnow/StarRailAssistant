"""批量观测商店，并在决定使用观测前以新帧确认。"""

from dataclasses import dataclass, field, replace
from hashlib import sha256
from numbers import Real
import re
from time import monotonic
import sqlite3

from SRACore.util.errors import ThreadStoppedError

from .bench_full import observe_full_bench
from .feature_demo_runtime import FEATURE_PRICE_PROOF, PRICE_PROOF, STORE_ROI, _crop, _scaled_bounds
from .images import CWIMG
from .logic import (ShopCard, ShopItem, ShopObservation, ShopState, SlotState, confirm_shop_item_prices,
                    parse_character_name, permits_store_feature_name, read_independent_store_digit, scan_store_cards,
                    store_slot_review_bounds)
from .preparation import observation_identity
from .paths import DEFAULT_STRATEGY, STRATEGY_ROOT
from .shop_stall_recovery import reliable_balance


SHOP_INPUT_WITHHELD_PREFIX = "shop_input_withheld:"


@dataclass(frozen=True)
class FullscreenShopOffer(ShopObservation):
    context: tuple = ()
    fingerprint: tuple = ()
    frame: object = field(default=None, compare=False, repr=False)
    empty_slots: frozenset = frozenset()
    ignored_item_slots: frozenset = frozenset()


@dataclass(frozen=True)
class ShopActionCheck:
    accepted: bool
    reason: str = ""

    def __bool__(self):
        return self.accepted


@dataclass
class ShopReadMetrics:
    started: float = field(default_factory=monotonic)
    whole_row_ocr_reads: int = 0
    local_ocr_reads: int = 0
    price_ocr_reads: int = 0
    price_ocr_ms: float | None = None
    feature_ms: float | None = None
    slots: dict = field(default_factory=dict)
    identity_misses: dict = field(default_factory=dict)
    item_slot_candidates: frozenset = frozenset()
    item_frames_confirmed: bool = False
    reason: str = ""

    def read(self, engine, image, *, whole_row=False, **options):
        if whole_row:
            self.whole_row_ocr_reads += 1
        else:
            self.local_ocr_reads += 1
        return engine(image, **options)

    def report(self, demo, task, event, *, outcome, **extra):
        demo.emit(event, zone="shop", outcome=outcome, reason=self.reason,
                  context=demo.comparison_context(task), feature_ms=self.feature_ms,
                  elapsed_ms=round((monotonic() - self.started) * 1000, 2),
                  whole_row_ocr_reads=self.whole_row_ocr_reads,
                  whole_row_ocr_saved=int(outcome == "feature_complete"
                                          or event == "fullscreen_shop_receipt" and outcome == "confirmed"),
                  local_ocr_reads=self.local_ocr_reads, price_ocr_reads=self.price_ocr_reads,
                  price_ocr_ms=self.price_ocr_ms,
                  slots=self.slots, **extra)


def _row_crop(frame):
    return frame.crop(tuple(round(coordinate * dimension) for coordinate, dimension in
                            zip(STORE_ROI, frame.size * 2))).convert("RGB")


def shop_layout_matches(positions):
    from .feature_bank_demo import SEASON2_LAYOUT

    return len(positions) == 5 and all(
        abs(x - known_x) < .022 and abs(y - known_y) < .025
        for (x, y), (known_x, known_y) in zip(positions, SEASON2_LAYOUT["shop"]))


def _bench_clear(frame):
    image = frame if frame.size == (1920, 1080) else frame.resize((1920, 1080))
    pressure = observe_full_bench(image)
    return pressure.known and not pressure.full and not pressure.queued


def _fingerprint(frame):
    from .feature_bank_demo import reference_boxes

    return tuple(sha256(_crop(frame, bounds).convert("RGB").tobytes()).digest()
                 for slot in reference_boxes("shop") for bounds in slot.values())


def _localized_text(task, frame, bounds, metrics):
    """向 OCR 提供已定位且互不重叠的文本图像。"""
    import cv2
    import numpy as np

    recognize = getattr(task.operator.ocr_engine, "recognize_txt", None)
    if not callable(recognize):
        return ()
    crops = [cv2.cvtColor(np.asarray(_crop(frame, box).convert("RGB")), cv2.COLOR_RGB2BGR) for box in bounds]
    started = monotonic()
    metrics.local_ocr_reads += 1
    metrics.price_ocr_reads += 1
    try:
        reading = recognize(crops)
    finally:
        metrics.price_ocr_ms = round((metrics.price_ocr_ms or 0.) + (monotonic() - started) * 1000, 2)
    task._check_stop()
    if (reading.txts is None or reading.scores is None
            or len(reading.txts) != len(bounds) or len(reading.scores) != len(bounds)):
        return ()
    return tuple(zip(reading.txts, reading.scores))


def _independent_prices(task, frame, indices, metrics):
    from .feature_bank_demo import reference_boxes

    boxes = reference_boxes("shop")
    reading = _localized_text(task, frame, [boxes[index]["price"] for index in indices], metrics)
    return {index: int(text) for index, (text, score) in zip(indices, reading)
            if isinstance(text, str) and text.isdecimal() and len(text) <= 2 and score >= .85}


_ITEM_NAME = re.compile(r"[\u3400-\u9fff]+(?:[，·][\u3400-\u9fff]+)*")


def _item_name(text):
    if not isinstance(text, str):
        return None
    text = text.strip().replace(",", "，")
    return text if 2 <= len(text) <= 14 and _ITEM_NAME.fullmatch(text) else None


def _item_price(text):
    return int(text) if isinstance(text, str) and re.fullmatch(r"[0-9０-９]{1,2}", text.strip()) else None


def _confident_footer_reading(score):
    return isinstance(score, Real) and not isinstance(score, bool) and .9 <= score <= 1


def _shop_item_frame(frame, center):
    return _shop_item_panel(_crop(frame, (center - 110, 79, center + 112, 321)))


def _shop_item_panel(panel):
    """需要同时看到道具边框和价格栏分隔线，插图与文字不参与这个判断。"""
    import numpy as np

    panel = panel.convert("RGB")
    if panel.size != (222, 242):
        panel = panel.resize((222, 242))
    pixels = np.asarray(panel, dtype=np.int16)
    r, g, b = np.moveaxis(pixels, -1, 0)
    red = (r >= 100) & (r - g >= 50) & (r - b >= 20)
    surround = (red[3:21, 19:69], red[3:21, 159:212], red[36:166, 9:28],
                red[36:166, 192:212], red[192:202, 16:205])
    badge = pixels[:30, 192:217]
    position_badge = (badge.max(axis=2) < 80).mean() >= .35 and (badge.min(axis=2) > 180).mean() >= .035
    if position_badge or min(part.mean() for part in surround) < .8 or red[214:239, 139:183].mean() < .5:
        return False
    # 深色横线贯穿卡片，将上方面板与底部红色栏隔开。红色头像或无结构的色块不具备此横线。
    return any(((r[y - 2, 32:192] - r[y, 32:192] >= 45)
                & (r[y + 2, 32:192] - r[y, 32:192] >= 55)
                & red[y + 2, 32:192]).mean() >= .85 for y in range(206, 210))


def character_only_shop(task, demo):
    """只有内置且经过审核的角色攻略可跳过未识别名称的道具商品。"""
    strategy = getattr(task, "_strategy_path", None)
    return (strategy is not None and strategy.parent == STRATEGY_ROOT.resolve()
            and strategy.stem == DEFAULT_STRATEGY
            and strategy.suffix == ".json" and not getattr(task, "is_overclock", True)
            and getattr(demo, "collection", None) is None)


def _shop_item_slots(task, frame):
    from .feature_bank_demo import SEASON2_LAYOUT

    if (not shop_layout_matches(task.store_area) or frame.height < 450
            or abs(frame.width / frame.height - 16 / 9) > .025):
        return frozenset()
    return frozenset(index for index, (x, _) in enumerate(SEASON2_LAYOUT["shop"])
                     if _shop_item_frame(frame, round(x * 1920)))


def same_ignored_shop_items(before, after):
    """匹配商品类别，同时保留独立观测到的道具冲突证据。"""
    expected = getattr(before, "ignored_item_slots", frozenset())
    actual = getattr(after, "ignored_item_slots", frozenset())
    if expected != actual:
        return False
    named_before = {item.slot_index: item for item in getattr(before, "items", ())}
    named_after = {item.slot_index: item for item in getattr(after, "items", ())}
    return all(named_before[index] == named_after[index]
               for index in expected & named_before.keys() & named_after.keys())


def _item_footer_rows(rows, frame, name_bounds, price_bounds):
    origin_x, origin_y = round(STORE_ROI[0] * frame.width), round(STORE_ROI[1] * frame.height)
    parsed = []
    for row in rows or ():
        try:
            points, text, confidence = row
            left, right = min(x for x, _ in points) + origin_x, max(x for x, _ in points) + origin_x
            top, bottom = min(y for _, y in points) + origin_y, max(y for _, y in points) + origin_y
        except (TypeError, ValueError):
            return None
        if name_bounds[0] <= left < right <= name_bounds[2] and name_bounds[1] <= top < bottom <= name_bounds[3]:
            label = _item_name(text)
            index = 0
        elif price_bounds[0] <= left < right <= price_bounds[2] and price_bounds[1] <= top < bottom <= price_bounds[3]:
            label = _item_price(text)
            index = 1
        else:
            continue
        if label is None or not _confident_footer_reading(confidence):
            return None
        parsed.append((index, label))
    if len(parsed) != 2 or {index for index, _ in parsed} != {0, 1}:
        return None
    values = dict(parsed)
    return values[0], values[1]


def observe_visual_shop_items(task, offer, rows, frame, context, metrics):
    """记录红色道具卡可见的标题与费用，保留原采购权限。"""
    from .feature_bank_demo import SEASON2_LAYOUT, reference_boxes

    if (offer.state != ShopState.READY or not offer.unresolved_slots
            or task._coin_shop_open is not True or context != task._partial_store_context()
            or not shop_layout_matches(task.store_area) or frame.height < 450
            or abs(frame.width / frame.height - 16 / 9) > .025):
        return ()
    known = {card.slot_index for card in (*offer.items, *offer.cards)}
    boxes = reference_boxes("shop")
    candidates, localized_bounds = {}, []
    for index in sorted(set(offer.unresolved_slots) - known):
        task._check_stop()
        center = round(SEASON2_LAYOUT["shop"][index][0] * 1920)
        if not _shop_item_frame(frame, center):
            continue
        name_bounds = (center - 116, 285, center + 76, 326)
        price_bounds = (center + 80, 286, center + 117, 326)
        evidence = _item_footer_rows(rows, frame, _scaled_bounds(frame, name_bounds),
                                    _scaled_bounds(frame, price_bounds))
        if evidence is None or task._lookup_known_character(evidence[0]) is not None:
            continue
        candidates[index] = evidence
        localized_bounds.extend((boxes[index]["name"], boxes[index]["price"]))
    if not candidates:
        return ()
    try:
        labels = _localized_text(task, frame, localized_bounds, metrics)
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception:
        task._check_stop()
        return ()
    if not labels or context != task._partial_store_context():
        return ()
    items = []
    for (index, (name, price)), (raw_name, name_score), (raw_price, price_score) in zip(
            candidates.items(), labels[::2], labels[1::2]):
        if (_confident_footer_reading(name_score) and _confident_footer_reading(price_score)
                and (_item_name(raw_name), _item_price(raw_price)) == (name, price)):
            items.append(ShopItem(index, name, price))
    return tuple(items)


def read_missing_shop_item_prices(task, offer, frame, context, metrics):
    """只检查当前帧中与完整道具名相邻的缺失价格。"""
    from .feature_bank_demo import reference_boxes

    if task._coin_shop_open is not True or context != task._partial_store_context():
        return offer
    positions = reference_boxes("shop")
    indices = [candidate.slot_index for candidate in offer.item_price_candidates
               if candidate.right_edge <= _scaled_bounds(frame, positions[candidate.slot_index]["price"])[0]]
    if not indices:
        return offer
    try:
        prices = _independent_prices(task, frame, indices, metrics)
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception:
        task._check_stop()
        return offer
    if context != task._partial_store_context():
        return offer
    return confirm_shop_item_prices(offer, prices)


def read_missing_shop_card_prices(task, offer, rows, frame, context, metrics):
    """在同一帧的各个已校准位置补读漏掉的数字。"""
    from .feature_bank_demo import reference_boxes

    if (offer.state != ShopState.READY or task._coin_shop_open is not True
            or context != task._partial_store_context() or not shop_layout_matches(task.store_area)):
        return offer
    indices = [card.slot_index for card in offer.cards
               if card.price is None and card.price_evidence == "price_not_observed"]
    if not indices:
        return offer
    try:
        prices = _independent_prices(task, frame, indices, metrics)
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception:
        task._check_stop()
        return offer
    if not prices or context != task._partial_store_context():
        return offer
    # 用当前帧的 OCR 几何位置交叉核验局部数字。与已知商品名重叠的文字片段不能判成价格。
    positions = reference_boxes("shop")
    x0, y0 = round(STORE_ROI[0] * frame.width), round(STORE_ROI[1] * frame.height)
    joined = list(rows)
    for index, price in prices.items():
        left, top, right, bottom = _scaled_bounds(frame, positions[index]["price"])
        joined.append(([(left - x0, top - y0), (right - x0, top - y0),
                        (right - x0, bottom - y0), (left - x0, bottom - y0)], str(price), .85))
    reviewed = scan_store_cards(joined, task._lookup_known_character, task.store_area,
                                frame.width, isolate_slots=True)
    recovered = {card.slot_index: card for card in reviewed.cards if card.price_evidence == PRICE_PROOF}
    return replace(offer, cards=tuple(recovered[card.slot_index]
        if card.slot_index in prices and card.slot_index in recovered
        and recovered[card.slot_index].character.name == card.character.name else card
        for card in offer.cards))


def collection_shop_context(task, demo):
    run_id = demo.collection_run(task)
    preparation_id = task._preparation_id
    startup = task._startup_collection_preparation
    if preparation_id is None and startup is not None and startup[:2] == (run_id, task._preparation_round):
        preparation_id = startup[2]
    return task._partial_store_context(), run_id, preparation_id


def _collection_shop_context_matches(task, demo, context, closed_after_capture):
    store, run_id, preparation_id = context
    if closed_after_capture:
        store = (*store[:-2], store[-2] + 1, store[-1])
    return (bool(run_id and preparation_id) and (store, run_id, preparation_id) == collection_shop_context(task, demo)
            and task._coin_shop_open is (not closed_after_capture))


def collect_shop_cards(task, demo, offer, frame, context, metrics, *, whole_rows=(), empty=(),
                       closed_after_capture=False):
    """使用前景扫描的原始像素及每个物理槽位各自的价格。"""
    from .feature_bank_demo import reference_boxes

    _, run_id, _ = context
    if (not _collection_shop_context_matches(task, demo, context, closed_after_capture)
            or not shop_layout_matches(task.store_area)
            or getattr(task, "_form_change_pending", None)
            or getattr(task, "_fullscreen_detail_pending", False)
            or offer.state in (ShopState.EMPTY, ShopState.FULL)
            or offer.reason == "store_page_not_confirmed"
            or frame.height < 450 or abs(frame.width / frame.height - 16 / 9) > .025
            or not closed_after_capture and not _bench_clear(frame)
            or any(task._locate_page_template(template, frame) is not None
                   for template in (CWIMG.EQUIP, CWIMG.SYNTHESIS))):
        return frozenset()
    feature_offer = isinstance(offer, FullscreenShopOffer)
    cards = {card.slot_index: card for card in offer.cards}
    blocked = set(empty) | {item.slot_index for item in (*offer.items, *offer.item_price_candidates)}
    boxes = reference_boxes("shop")
    candidates = {}
    origin = round(STORE_ROI[0] * frame.width)
    height = round(STORE_ROI[3] * frame.height) - round(STORE_ROI[1] * frame.height)
    try:
        for index, left, right in store_slot_review_bounds(
                whole_rows, task.store_area, frame.width, set(range(len(boxes))) - blocked):
            task._check_stop()
            card = cards.get(index)
            if feature_offer or card is not None and card.price_evidence == PRICE_PROOF:
                char = card.character if card else None
                identity = "portrait_and_glyph" if feature_offer else "shop_ocr_same_slot"
            else:
                if card is not None and (not demo.collection.eligible(card.character.name, "shop", run_id)
                                        or card.price_evidence != "price_not_observed"):
                    continue
                name_image = _crop(frame, boxes[index]["name"]).convert("RGB")
                name_rows = metrics.read(task._vision._engine_ocr, name_image, minimum_confidence=.90)
                char = parse_character_name(name_rows, task._lookup_known_character)
                if card is not None and (char is None or char.name != card.character.name):
                    continue
                identity = "shop_name_band_ocr"
            if (char is None or char.is_npc or char.is_locked or char.is_hidden or not char.purchasable
                    or not demo.collection.eligible(char.name, "shop", run_id)
                    or not permits_store_feature_name(whole_rows, task._lookup_known_character, char.name,
                                                       left - origin, right - origin, height, cropped=False)):
                continue
            feature = metrics.slots.get(index, {})
            if feature.get("identity") in {"portrait_and_glyph", "glyph_tiebreak"} and feature["name"] != char.name:
                continue
            candidates[index] = (char.name, identity, card.price if card else None)
        prices = {}
        if feature_offer:
            prices = {index: metrics.slots.get(index, {}).get("independent_price") for index in candidates}
        elif candidates:
            try:
                prices = _independent_prices(task, frame, list(candidates), metrics)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception:
                task._check_stop()
            for index in sorted(candidates.keys() - prices.keys()):
                roi = _crop(frame, boxes[index]["price"]).convert("RGB")
                rows = metrics.read(task._vision._engine_ocr, roi, minimum_confidence=.85)
                prices[index] = read_independent_store_digit(rows, roi.width, roi.height)
        if not _collection_shop_context_matches(task, demo, context, closed_after_capture):
            if closed_after_capture:
                metrics.reason = "shop_context_changed"
            return frozenset()
        new_names = set()
        source = ("fullscreen_shop_natural_before_close" if closed_after_capture else
                  "fullscreen_shop_features" if feature_offer else "fullscreen_shop_ocr")
        for index, (name, identity, ordinary_price) in candidates.items():
            price = prices.get(index)
            slot = metrics.slots.setdefault(index, {})
            if type(price) is not int or not 0 <= price <= 99 or (ordinary_price is not None and price != ordinary_price):
                slot.update(collection="price_unconfirmed", collection_name=name)
                continue
            unseen = "shop" in demo.collection.remaining(name)
            outcome = demo.keep_collection_card(task, frame, "shop", index, name, task.store_area, source=source,
                evidence={"identity": identity, "price": "independent_same_slot_digit",
                          "ordinary_price": ordinary_price, "shop_capture_context": context}, price=price)
            slot.update(collection=outcome, collection_name=name, collection_price=price)
            if unseen and outcome == "pending":
                new_names.add(name)
        return frozenset(new_names)
    except (ThreadStoppedError, InterruptedError):
        raise
    except (OSError, ValueError, sqlite3.Error) as error:
        demo.emit("collection_error", zone="shop", reason=type(error).__name__)
        return frozenset()


def collect_natural_shop_before_close(task, demo, frame, context):
    """正常关店获得确认后，再读取此前获准留存的关店前帧。"""
    metrics = ShopReadMetrics()
    report = dict(capture_context=context, read_only=True, ocr_named_slots=0, confirmed_slots=0, retained_slots=0)
    _, run_id, _ = context
    if not _collection_shop_context_matches(task, demo, context, True):
        metrics.reason = "shop_context_changed"
    elif not demo.collection.has_zone_targets("shop", run_id):
        metrics.reason = "no_run_eligible_shop_gaps"
    elif (not shop_layout_matches(task.store_area) or frame.height < 450
          or abs(frame.width / frame.height - 16 / 9) > .025):
        metrics.reason = "shop_geometry_unconfirmed"
    elif (getattr(task, "_feature_demo_hack_active", False)
          or getattr(task, "_form_change_pending", None)
          or any(task._locate_page_template(template, frame) is not None
                 for template in (CWIMG.EQUIP, CWIMG.SYNTHESIS)) or demo.hack_prompt(task, frame)):
        metrics.reason = "shop_foreground_withheld"
    # 可见的溢出托盘不足以判定商店被阻挡。对于只读扫描，只有明确的阻塞告警才构成该限制。
    if not metrics.reason:
        normalized = frame if frame.size == (1920, 1080) else frame.resize((1920, 1080))
        if observe_full_bench(normalized).score >= .94:
            metrics.reason = "bench_full_warning"
    if not metrics.reason:
        rows = metrics.read(task._vision._engine_ocr, _row_crop(frame).convert("L"), whole_row=True)
        offer = scan_store_cards(rows, task._lookup_known_character, task.store_area, frame.width,
                                 isolate_slots=True, reviewed_items=True)
        metrics.slots = {card.slot_index: dict(name=card.character.name, ocr_price=card.price,
                                              ocr_price_evidence=card.price_evidence) for card in offer.cards}
        collect_shop_cards(task, demo, offer, frame, context, metrics, whole_rows=rows, closed_after_capture=True)
        confirmed = sum("collection_price" in slot for slot in metrics.slots.values())
        retained = sum(slot.get("collection") == "pending" for slot in metrics.slots.values())
        report.update(ocr_named_slots=len(offer.cards), confirmed_slots=confirmed, retained_slots=retained)
        metrics.reason = metrics.reason or ("retained" if retained else offer.reason or "no_new_confirmed_candidates")
    metrics.report(demo, task, "fullscreen_shop_scan", outcome="natural_before_close", planning=False, **report)


def _read_slots(task, demo, frame, positions, metrics):
    prediction = demo._predict(task, frame, "shop", positions)
    if prediction is None:
        metrics.reason = "feature_unavailable"
        return None
    metrics.feature_ms = prediction.elapsed_ms
    if not prediction.available:
        metrics.reason = prediction.reason
        return None
    slots = sorted(prediction.slots, key=lambda slot: slot.position)
    if [slot.position for slot in slots] != list(range(len(positions))):
        metrics.reason = "incomplete_slot_batch"
        return None

    identity_evidence = {"portrait_and_glyph", "glyph_tiebreak"}
    metrics.identity_misses = {slot.position: slot for slot in slots
                               if slot.name is None or slot.identity_evidence not in identity_evidence}
    cards = []
    holes = set()
    for slot in slots:
        index = slot.position
        metrics.slots[index] = dict(name=slot.name, identity=slot.identity_evidence,
                                   feature_price=slot.price, reason=slot.reason)
        if slot.name is None and slot.price is None and slot.reason == "portrait_unresolved":
            holes.add(index)
            continue
        character = task._lookup_known_character(slot.name) if slot.name is not None else None
        if (character is None or character.name != slot.name
                or slot.identity_evidence not in identity_evidence):
            metrics.reason = "slot_name_unconfirmed"
            return None
        if type(slot.price) is not int or slot.price <= 0:
            metrics.reason = "price_feature_unconfirmed"
            return None
        cards.append(ShopCard(index, character, positions[index], character.name, slot.price, FEATURE_PRICE_PROOF))
    return tuple(cards), frozenset(holes)


def _confirm_prices(task, frame, cards, metrics):
    prices = _independent_prices(task, frame, [card.slot_index for card in cards], metrics) if cards else {}
    for card in cards:
        price = prices.get(card.slot_index)
        metrics.slots[card.slot_index]["independent_price"] = price
        if price != card.price:
            metrics.reason = "slot_price_unconfirmed"
            return False
    return True


def _confirm_empty(task, positions, holes, frames, metrics):
    empty = task._vision.read_empty_slots("store", {i: positions[i] for i in sorted(holes)},
                                         frame_source=frames.__getitem__)
    for index in holes:
        if empty.get(index) is True:
            metrics.slots[index]["empty"] = "calibrated_two_frames"
            metrics.identity_misses.pop(index, None)
    if any(empty.get(index) is not True for index in holes):
        metrics.reason = "empty_slots_unconfirmed"
        return False
    return True


def external_shop_vacancy_allowed(task):
    """只有交易处于空闲状态，才可把商品消失判为外部变化。"""
    checkpoint = getattr(getattr(task, "_session_store", None), "checkpoint", None)
    return (getattr(task, "_coin_shop_open", None) is True
            and not any(getattr(task, name, None) for name in (
                "_purchase_pending_names", "_pending_move", "_placement_pending", "_form_change_pending",
                "_runtime_node_pending", "_selection_event_pending", "_equipment_choice_pending",
                "_season_event_receipt", "_pending_battle_id", "_supply_unknown_pending",
                "_runtime_advance_pending", "_invest_simple_equipment_pending", "_reward_fast_active",
                "_bench_full", "_bench_full_failure_pending"))
            and not (getattr(task, "_deferred_purchase_cycle", None) or {}).get("receipts")
            and not (getattr(task, "_reward_fast_page_ledger", None) or {}).get("pending")
            and not getattr(checkpoint, "pending_actions", ())
            and not getattr(checkpoint, "pending_battle_id", None)
            and not getattr(checkpoint, "season_event_receipt", None)
            and getattr(checkpoint, "phase", None) not in {
                "purchase_pending", "purchase_roster_pending", "move_pending", "battle_entry_pending"})


def _observed_store_slots(offer):
    return ({card.slot_index for card in offer.cards} | {item.slot_index for item in offer.items}
            | {item.slot_index for item in offer.item_price_candidates} | set(offer.unresolved_slots))


def review_external_shop_vacancy(task, demo, previous, raw_offer, offer, first, context, metrics):
    """在两张新商店帧上复核旧商品位置，不生成采购收据。"""
    positions = tuple(task.store_area)
    disappeared = {card.slot_index for card in previous.cards} - _observed_store_slots(raw_offer)
    occupied = {card.slot_index for card in offer.cards} | {item.slot_index for item in offer.items}
    disappeared -= occupied
    all_blank = raw_offer.reason == "no_ocr_text" and offer.reason == "partial_store"
    if (not disappeared or not (offer.state == ShopState.READY or all_blank)
            or not external_shop_vacancy_allowed(task) or not shop_layout_matches(positions)
            or context != previous.context or context != task._partial_store_context()
            or not _bench_clear(first)):
        return frozenset()
    candidates = frozenset(range(len(positions))) if all_blank else frozenset(disappeared)
    if candidates & _shop_item_slots(task, first):
        return frozenset()
    task.operator.sleep(.15)
    second = demo._sale_frame(task, context, first)
    if (second is None or not _bench_clear(second) or first.size != second.size
            or first.tobytes() == second.tobytes() or candidates & _shop_item_slots(task, second)):
        return frozenset()
    answers = task._vision.read_empty_slots("store", {i: positions[i] for i in sorted(candidates)},
                                          frame_source=(first, second).__getitem__)
    empty = frozenset(index for index in candidates if answers.get(index) is True)
    if not empty or (all_blank and empty != candidates):
        return frozenset()
    rows = metrics.read(task._vision._engine_ocr, _row_crop(second).convert("L"), whole_row=True)
    second_offer = scan_store_cards(rows, task._lookup_known_character, positions, second.width,
                                    isolate_slots=True, reviewed_items=True)
    if all_blank:
        if second_offer.reason != "no_ocr_text":
            return frozenset()
    else:
        if second_offer.item_price_candidates:
            second_offer = read_missing_shop_item_prices(task, second_offer, second, context, metrics)
        second_offer = read_missing_shop_card_prices(task, second_offer, rows, second, context, metrics)
        if (second_offer.state != ShopState.READY or _signature(second_offer.cards) != _signature(offer.cards)
                or second_offer.items != offer.items):
            return frozenset()
    empty -= _observed_store_slots(second_offer)
    for frame in (first, second):
        if not empty:
            return frozenset()
        prediction = demo._predict(task, frame, "shop", positions, indices=tuple(sorted(empty)))
        if prediction is None or not prediction.available:
            return frozenset()
        empty &= {slot.position for slot in prediction.slots if slot.name is None and slot.price is None
                  and slot.reason == "portrait_unresolved"}
        if empty:
            empty -= _independent_prices(task, frame, sorted(empty), metrics).keys()
    task._check_stop()
    if (context != task._partial_store_context() or not external_shop_vacancy_allowed(task)
            or all_blank and empty != candidates):
        return frozenset()
    return empty


def reload_external_shop_inventory(task, offer):
    """购物规划使用新一行前，先重建购买基线。"""
    if offer.context != task._partial_store_context() or not external_shop_vacancy_allowed(task):
        return "shopping_evidence_deferred"
    task._invalidate_roster_evidence("external_shop_change")
    if not task._set_shop_open(False) or not task._ensure_shopping_observations(force=True):
        return "shopping_evidence_deferred"
    if not any(slot.state == SlotState.EMPTY and observation_identity(slot) is not None
               for slot in task._observations["in_hand"]):
        return "purchase_space_blocked"
    return "" if task._set_shop_open(True) else "shop_not_open"


def _mixed_shop_row(task, offer, rows, frame, context, items, frames, metrics):
    positions = tuple(task.store_area)
    occupied = {card.slot_index for card in offer.cards}
    named_items = {item.slot_index for item in offer.items}
    if (offer.state not in (ShopState.READY, ShopState.EMPTY)
            and offer.reason not in ("no_known_store_cards", "no_ocr_text", "prices_or_symbols_only")):
        return None
    if occupied & items or named_items - items or set(offer.unresolved_slots) - items:
        return None
    offer = read_missing_shop_card_prices(task, offer, rows, frame, context, metrics)
    if any(type(card.price) is not int or card.price <= 0 or card.price_evidence != PRICE_PROOF
           for card in offer.cards):
        return None
    holes = frozenset(range(len(positions))) - occupied - items
    for index in holes | items:
        metrics.slots.setdefault(index, {})
    if holes and not _confirm_empty(task, positions, holes, frames, metrics):
        return None
    task._check_stop()
    if context != task._partial_store_context():
        return None
    for index in items:
        metrics.slots[index]["item"] = "confirmed_two_frames"
        metrics.identity_misses.pop(index, None)
    return FullscreenShopOffer(ShopState.READY, offer.cards, context=context, frame=frame,
                               empty_slots=holes, ignored_item_slots=items, items=offer.items)


def review_character_only_shop(task, demo, offer, rows, frame, context, metrics):
    """核实混合商品行，并排除道具卡，不将其纳入采购候选。"""
    if (not character_only_shop(task, demo) or getattr(task, "_form_change_pending", None)
            or context != task._partial_store_context() or offer.state == ShopState.FULL):
        return None
    candidates = _shop_item_slots(task, frame)
    metrics.item_slot_candidates = candidates
    if not candidates or not _bench_clear(frame):
        return None
    pending = set(offer.unresolved_slots)
    if pending - candidates or candidates.intersection(card.slot_index for card in offer.cards):
        return None
    second = demo._sale_frame(task, context, frame)
    if second is None or second is frame or not _bench_clear(second) or candidates != _shop_item_slots(task, second):
        return None
    metrics.item_frames_confirmed = True
    visible_items = observe_visual_shop_items(task, offer, rows, frame, context, metrics)
    if visible_items:
        offer = replace(offer, items=tuple(sorted((*offer.items, *visible_items), key=lambda item: item.slot_index)))
    mixed = _mixed_shop_row(task, offer, rows, frame, context, candidates, (frame, second), metrics)
    if mixed is not None:
        metrics.reason = "character_only_items_confirmed"
    return mixed


def _recheck_mixed_shop(task, demo, offer, frame, context, metrics, *, purchased=None):
    if not character_only_shop(task, demo) or frame is offer.frame:
        metrics.reason = "fresh_shop_item_unconfirmed"
        return None
    metrics.item_slot_candidates = _shop_item_slots(task, frame)
    if metrics.item_slot_candidates != offer.ignored_item_slots:
        metrics.reason = "fresh_shop_item_conflict"
        return None
    previous = offer.frame
    if purchased is not None:
        previous = demo._sale_frame(task, context, frame)
        if (previous is None or previous is frame or not _bench_clear(previous)
                or _shop_item_slots(task, previous) != offer.ignored_item_slots):
            metrics.reason = "purchase_shop_item_unconfirmed"
            return None
    metrics.item_frames_confirmed = True
    rows = metrics.read(task._vision._engine_ocr, _row_crop(frame).convert("L"), whole_row=True)
    actual = scan_store_cards(rows, task._lookup_known_character, task.store_area, frame.width,
                              isolate_slots=True, reviewed_items=True)
    if offer.items and actual.unresolved_slots:
        visible = observe_visual_shop_items(task, actual, rows, frame, context, metrics)
        actual = replace(actual, items=tuple(sorted((*actual.items, *visible), key=lambda item: item.slot_index)))
    frames = (frame, previous) if purchased is not None else (previous, frame)
    mixed = _mixed_shop_row(task, actual, rows, frame, context, offer.ignored_item_slots, frames, metrics)
    target = frozenset({purchased.slot_index}) if purchased is not None else frozenset()
    expected = tuple(card for card in offer.cards if card.slot_index not in target)
    if (mixed is None or not same_ignored_shop_items(offer, mixed) or _signature(mixed.cards) != _signature(expected)
            or mixed.empty_slots != offer.empty_slots | target):
        metrics.reason = "fresh_shop_row_conflict"
        return None
    return mixed


# Yukki/ssyb：按物理格读取角色、道具和空槽，后续点击仍以新帧核对目标及价格。
def read_fullscreen_shop(task, demo, frame, context, metrics, *, purchase=None):
    """认证整排槽位，空位置使用局部双帧检查。"""
    positions = tuple(task.store_area)
    pending = getattr(task, "_purchase_pending_names", None)
    # 已确认的采购可等到回合末读棋盘，新一排商店仍须独立认证。尚未结清的输入仍阻塞后续操作。
    confirmed_round_purchases = (pending and task._shopping_active
        and getattr(task, "_shopping_clock_started", None) is not None and task._shopping_review_partial
        and task._layout_valid and not task._pending_move and not task._runtime_node_pending
        and task._selection_event_pending is None and task._equipment_choice_pending is None
        and pending.issubset(task._confirmed_purchase_names))
    if (context != task._partial_store_context() or task._coin_shop_open is not True
            or getattr(task, "_form_change_pending", None)
            or purchase is None and pending and not confirmed_round_purchases
            or getattr(task, "_bench_full", False) or getattr(task, "_bench_full_failure_pending", False)
            or not shop_layout_matches(positions) or not _bench_clear(frame)):
        metrics.reason = "shop_geometry_or_transaction_pending"
        return None
    read = _read_slots(task, demo, frame, positions, metrics)
    if read is None:
        return None
    cards, holes = read
    if purchase is not None:
        previous, card = purchase
        remaining = tuple(other for other in previous.cards if other.slot_index != card.slot_index)
        if holes != previous.empty_slots | {card.slot_index} or _signature(cards) != _signature(remaining):
            metrics.reason = "purchase_slot_or_live_offers_changed"
            return None
    if holes:
        second = demo._sale_frame(task, context, frame)
        if second is None or not _bench_clear(second):
            metrics.reason = "empty_slot_frame_unconfirmed"
            return None
        second_metrics = ShopReadMetrics()
        reviewed = _read_slots(task, demo, second, positions, second_metrics)
        if second_metrics.feature_ms is not None:
            metrics.feature_ms = round((metrics.feature_ms or 0.) + second_metrics.feature_ms, 2)
        if reviewed is None or reviewed[1] != holes or _signature(reviewed[0]) != _signature(cards):
            metrics.reason = "empty_slot_frame_changed"
            return None
        if not _confirm_empty(task, positions, holes, (frame, second), metrics):
            return None
    if not _confirm_prices(task, frame, cards, metrics):
        return None
    task._check_stop()
    if context != task._partial_store_context():
        metrics.reason = "shop_context_changed"
        return None
    metrics.reason = "all_slots_confirmed"
    return FullscreenShopOffer(ShopState.READY if cards else ShopState.EMPTY, cards,
                               context=context, fingerprint=_fingerprint(frame), frame=frame, empty_slots=holes)


def _signature(cards):
    return tuple((card.slot_index, card.character.name, card.price) for card in cards)


def _same_card(first, second):
    return (first is not None and first.slot_index == second.slot_index
            and first.target == second.target and first.character.name == second.character.name
            and first.price == second.price and first.price_evidence == PRICE_PROOF)


def confirm_fullscreen_purchase(task, demo, offer, card, before_coins, before_reading):
    if not isinstance(offer, FullscreenShopOffer) or demo is None or demo.mode != "fullscreen":
        return None
    metrics = ShopReadMetrics()
    receipt = None
    try:
        context = task._partial_store_context()
        expected_context = (*offer.context[:-2], offer.context[-2] + 1, offer.context[-1])
        if context != expected_context or card not in offer.cards or offer.items and not offer.ignored_item_slots:
            metrics.reason = "purchase_context_changed"
            return None
        if (not reliable_balance(before_reading, before_coins)
                or type(card.price) is not int or not 0 < card.price <= before_coins):
            metrics.reason = "purchase_starting_balance_unconfirmed"
            return None
        frame = demo._sale_frame(task, context, offer.frame)
        if frame is None:
            metrics.reason = "purchase_foreground_unconfirmed"
            return None
        if offer.ignored_item_slots:
            if not _bench_clear(frame):
                metrics.reason = "purchase_foreground_unconfirmed"
                return None
            after = _recheck_mixed_shop(task, demo, offer, frame, context, metrics, purchased=card)
        else:
            after = read_fullscreen_shop(task, demo, frame, context, metrics, purchase=(offer, card))
        if after is None:
            return None
        coins = task._read_coins_after_action(before_coins, card.price, "purchase")
        if (not reliable_balance(task._last_coin_observation, coins) or before_coins - coins != card.price
                or context != task._partial_store_context()):
            metrics.reason = "purchase_debit_or_context_unconfirmed"
            return None
        metrics.reason = "same_page_target_empty_and_exact_debit"
        receipt = after, coins
        return receipt
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception as error:
        task._check_stop()
        metrics.reason = type(error).__name__
        return None
    finally:
        metrics.report(demo, task, "fullscreen_shop_receipt",
                       outcome="confirmed" if receipt is not None else "ocr_fallback",
                       target_slot=card.slot_index)


def _row_recheck_slots(offer, actual, slot_count):
    expected = {card.slot_index: card for card in offer.cards}
    observed = {card.slot_index: card for card in actual.cards}
    entries = {}
    for slot in range(slot_count):
        before, after = expected.get(slot), observed.get(slot)
        expected_name = before.character.name if before is not None else None
        actual_name = after.character.name if after is not None else None
        expected_price = before.price if before is not None else None
        actual_price = after.price if after is not None else None
        if slot in actual.unresolved_slots:
            reason = "unresolved_slot"
        elif after is None:
            reason = "missing_name"
        elif actual_name != expected_name:
            reason = "name_conflict"
        elif actual_price is None:
            reason = "missing_price" if after.price_evidence == "price_not_observed" else after.price_evidence
        elif actual_price != expected_price:
            reason = "price_conflict"
        else:
            reason = "matches"
        entries[slot] = dict(expected_name=expected_name, expected_price=expected_price,
                             actual_name=actual_name, actual_price=actual_price,
                             price_evidence=after.price_evidence if after is not None else None, reason=reason)
    return entries


def confirm_fullscreen_shop_action(task, demo, offer, coins, action, *, card=None):
    """沿用原支出及收据流程，在发送输入前重新截取商店画面。"""
    metrics = ShopReadMetrics()
    shop_visible = None

    def finish(reason, accepted=False, **evidence):
        metrics.reason = reason
        metrics.report(demo, task, "fullscreen_shop_action",
                       outcome="confirmed" if accepted else "withheld",
                       action=action, target_slot=card.slot_index if card is not None else None,
                       shop_visible=shop_visible, ignored_item_slots=sorted(offer.ignored_item_slots),
                       item_slot_candidates=sorted(metrics.item_slot_candidates),
                       item_two_frames=metrics.item_frames_confirmed, **evidence)
        return ShopActionCheck(accepted, "" if accepted else SHOP_INPUT_WITHHELD_PREFIX + reason)

    try:
        if offer.context != task._partial_store_context():
            return finish("shop_context_changed")
        if card is not None and card not in offer.cards:
            return finish("fresh_target_not_in_offer")
        if (type(coins) is not int or coins < 0 or task.get_coins() != coins
                or not reliable_balance(task._last_coin_observation, coins)
                or (card is not None and (type(card.price) is not int or not 0 < card.price <= coins))):
            return finish("fresh_balance_unconfirmed")
        frame = demo._sale_frame(task, offer.context, offer.frame)
        if frame is None:
            return finish("fresh_shop_foreground_unconfirmed")
        shop_visible = True
        if not _bench_clear(frame):
            return finish("fresh_shop_foreground_unconfirmed", foreground_blocker="bench_full_warning")
        if offer.ignored_item_slots:
            actual = _recheck_mixed_shop(task, demo, offer, frame, offer.context, metrics)
            if actual is None:
                return finish(metrics.reason)
            if card is not None:
                current = next((current for current in actual.cards if current.slot_index == card.slot_index), None)
                if not _same_card(current, card):
                    return finish("fresh_target_or_price_unconfirmed")
            if task._vision.diagnostics_enabled:
                task._last_store_frame = frame
            return finish("fresh_shop_and_balance_confirmed", True)
        if offer.empty_slots:
            positions = tuple(task.store_area)
            read = _read_slots(task, demo, frame, positions, metrics)
            if read is None:
                return finish(metrics.reason)
            cards, holes = read
            if holes != offer.empty_slots or _signature(cards) != _signature(offer.cards):
                return finish("fresh_shop_slot_or_price_conflict")
            if not _confirm_empty(task, positions, holes, (offer.frame, frame), metrics):
                return finish(metrics.reason)
            if not _confirm_prices(task, frame, cards, metrics):
                return finish(metrics.reason)
            task._check_stop()
            if offer.context != task._partial_store_context():
                return finish("shop_context_changed")
            if task._vision.diagnostics_enabled:
                task._last_store_frame = frame
            return finish("fresh_shop_and_balance_confirmed", True)
        unchanged = _fingerprint(frame) == offer.fingerprint
        if unchanged and card is not None:
            metrics.local_ocr_reads += 1
            current = demo._live_card(task, frame, card.slot_index)
            if current is not None and (current.character.name != card.character.name
                    or current.price not in (None, card.price)):
                return finish("fresh_target_or_price_conflict")
            unchanged = _same_card(current, card)
        if not unchanged:
            crop = _row_crop(frame).convert("L")
            rows = metrics.read(task._vision._engine_ocr, crop, whole_row=True)
            actual = scan_store_cards(rows, task._lookup_known_character, task.store_area, frame.width)
            if actual.state == offer.state and not actual.unresolved_slots:
                observed_slots = _row_recheck_slots(offer, actual, len(task.store_area))
                if all(entry["reason"] in ("matches", "missing_price") for entry in observed_slots.values()):
                    actual = read_missing_shop_card_prices(task, actual, rows, frame, offer.context, metrics)
            if (actual.state != offer.state or actual.unresolved_slots
                    or _signature(actual.cards) != _signature(offer.cards)):
                metrics.slots = _row_recheck_slots(offer, actual, len(task.store_area))
                evidence = dict(ocr_state=actual.state.value, ocr_reason=actual.reason,
                                unresolved_slots=actual.unresolved_slots)
                if task._vision.diagnostics_enabled:
                    sample = task._vision.capture_sample("fresh_shop_row_conflict",
                        {"evidence": f"action={action};state={actual.state.value};reason={actual.reason};"
                                     f"unresolved={actual.unresolved_slots}"}, frame=frame,
                        related_images=(("whole_row_ocr_input", crop), ("expected_shop_row", _row_crop(offer.frame))))
                    evidence.update(sample=str(sample) if sample is not None else None,
                                    sample_reason=task._vision.last_sample_reason)
                return finish("fresh_shop_row_conflict", **evidence)
            if card is not None:
                current = next((c for c in actual.cards if c.slot_index == card.slot_index), None)
                if not _same_card(current, card):
                    return finish("fresh_target_or_price_unconfirmed")
        task._check_stop()
        if offer.context != task._partial_store_context():
            return finish("shop_context_changed")
        if task._vision.diagnostics_enabled:
            task._last_store_frame = frame
        return finish("fresh_shop_and_balance_confirmed", True)
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception as error:
        task._check_stop()
        return finish(type(error).__name__)
