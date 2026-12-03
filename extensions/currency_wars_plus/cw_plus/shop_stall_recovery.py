"""只恢复经独立证据确认未生效的采购。正常路径提供已有观测，只有两次确认失败时本模块才额外读取。
"""
from dataclasses import dataclass


_ITEM_PREFIX = "item:"


class PurchaseConfirmationRequired(RuntimeError):
    """已发送输入但交易结果未确定，导航不能重放它。"""


class PurchaseRosterConfirmationRequired(PurchaseConfirmationRequired):
    """交易已成功但阵容证据不完整，继续补核阵容，避免再发购买。"""


def purchase_diagnostic(card, before_offer, after_offer, before_coins, coins,
                        before_reading, after_reading):
    def offer_summary(offer):
        return dict(state=getattr(getattr(offer, 'state', None), 'value', None),
            reason=str(getattr(offer, 'reason', ''))[:160],
            cards=[dict(slot=c.slot_index, name=c.character.name, price=c.price)
                   for c in getattr(offer, 'cards', ())[:5]])

    def wallet_summary(reading, value):
        return dict(value=value, reliable=getattr(reading, 'reliable', False) is True,
            source=str(getattr(reading, 'source', ''))[:160],
            reason=str(getattr(reading, 'reason', ''))[:160],
            candidates=repr(getattr(reading, 'candidates', ()))[:600])

    return dict(slot=card.slot_index, name=card.character.name, price=card.price,
        target=list(card.target), before=offer_summary(before_offer), after=offer_summary(after_offer),
        before_wallet=wallet_summary(before_reading, before_coins),
        after_wallet=wallet_summary(after_reading, coins))


def _shop_occupants(offer):
    return tuple((card.slot_index, card.character.name, card.price) for card in offer.cards) + tuple(
        (item.slot_index, _ITEM_PREFIX + item.name, item.price) for item in getattr(offer, "items", ()))


def shop_positions(offer):
    ignored = getattr(offer, "ignored_item_slots", frozenset())
    positions = tuple((slot, name) for slot, name, _ in _shop_occupants(offer) if slot not in ignored)
    return positions + tuple((slot, _ITEM_PREFIX) for slot in sorted(ignored))


def shop_signature(offer):
    state = getattr(getattr(offer, "state", None), "value", None)
    if state != "ready" or getattr(offer, "reason", "").startswith("partial"):
        return None
    ignored = getattr(offer, "ignored_item_slots", frozenset())
    if ignored - {item.slot_index for item in getattr(offer, "items", ())}:
        return None  # 只有商品类别一致无法证实同一笔交易的收据未变。
    return _shop_occupants(offer)


def purchase_inventory_signature(card, offer, before_copies):
    """验证事件后确认所需的输入前库存和商品快照。"""
    if type(before_copies) is not int or before_copies < 0:
        return None
    signature = shop_signature(offer)
    if signature is None or (card.slot_index, card.character.name, card.price) not in signature:
        return None
    return signature


def reliable_balance(reading, coins):
    return (type(coins) is int and coins >= 0 and reading is not None
            and getattr(reading, "reliable", False) is True
            and type(getattr(reading, "value", None)) is int and reading.value == coins)


def purchase_slot_replenished(before, after, slot, name):
    """只允许被点击的槽位出现新识别且不同的商品。"""
    if before is None or after is None:
        return False
    old = {index: (character, price) for index, character, price in before}
    new = {index: (character, price) for index, character, price in after}
    if len(old) != len(before) or len(new) != len(after) or old.keys() != new.keys():
        return False
    if slot not in old or old[slot][0] != name:
        return False
    replacement = new[slot][0]
    if not isinstance(replacement, str) or replacement == name or replacement.startswith(_ITEM_PREFIX):
        return False
    return all(old[index] == new[index] for index in old if index != slot)


def confirmed_noop_receipts(observations, before_coins):
    return (len(observations) == 2 and observations[0] is not None
            and observations[0] == observations[1] and observations[0][1] == before_coins)


def capture_purchase_noop_state(engine, character):
    """仅保存即将被此输入作废的证据，当前不进行 I/O。"""
    name = character.name
    slots = {(area, index): observation
             for area, observations in engine._observations.items()
             for index, observation in enumerate(observations)
             if observation.character is not None and observation.character.name == name}
    return dict(slots=slots,
        evidence={key: engine._slot_evidence.get(key) for key in slots},
        dirty={key for key in slots if key in engine._dirty_slots},
        bench_dirty=engine._bench_dirty,
        character=character, stars=character.stars,
        pending=name in engine._purchase_pending_names)


def resolve_page_purchase_noop(engine, ticket):
    """按价格证据处理卡住的采购。实付价格明确的输入，须用两张未变的完整新商店截图及独立、可信且未变的余额恢复该槽位。
    免费或未读到价格的失败仍须核实实际库存，因为成交或合成后卡片可能暂时滞留。其他收据和未决输入继续保留。
    """
    cycle = getattr(engine, "_active_demand_cycle", None) or {}
    name = ticket["card"].character.name
    earlier = cycle.get("receipts", {}).get(name, 0)
    initial = cycle.get("before", {}).get(name)
    batch_receipt = (ticket["was_pending"] and type(initial) is int
                     and initial >= 0 and type(earlier) is int and earlier > 0)
    before_copies = initial + earlier if batch_receipt else ticket["before_copies"]
    if (not confirmed_noop_receipts(ticket["observations"], ticket["before_coins"])
            or ticket["was_pending"] and not batch_receipt
            or type(before_copies) is not int or before_copies < 0
            or getattr(engine, "_placement_pending", False)
            or getattr(engine, "_pending_move", None) is not None
            or getattr(engine, "_form_change_pending", {})
            or getattr(engine, "_runtime_node_pending", None) is not None):
        return False
    state = ticket["state"]
    name = ticket["card"].character.name
    if batch_receipt or ticket["card"].price is None or ticket["card"].price == 0:
        # 免费采购可能已经合成，而商店画面仍未更新。两次余额相等不足以证明库存没变。
        pending_before = set(engine._purchase_pending_names)
        other_pending = pending_before - {name}
        confirmed = (engine._recheck_purchased_characters({name}, allow_verified_absent={name})
                     if before_copies == 0 else engine._recheck_purchased_characters({name}))
        ticket["closed"] = bool(confirmed or getattr(engine, "_coin_shop_open", None) is False)
        engine._purchase_pending_names.update(other_pending)
        actual = engine._held_purchase_copies(name) if confirmed else None
        ticket["inventory_copies"] = actual
        if (not confirmed or type(actual) is not int or engine._bench_dirty
                or actual < before_copies):
            engine._purchase_pending_names.update(pending_before | {name})
            return False
        ticket["inventory_confirmed"] = actual >= before_copies + 1
        if ticket["inventory_confirmed"]:
            engine._purchase_pending_names.add(name)
        elif not state["pending"]:
            engine._purchase_pending_names.discard(name)
        if not ticket["inventory_confirmed"]:
            # 经独立核实的失败槽位，在关店再开后继续跳过。既有页面标识或 D 刷新规则仍能使缓存失效。
            failed = getattr(engine, "_shop_stall_failed_cards", None)
            if failed is not None:
                card = ticket["card"]
                failed.add((card.slot_index, name, card.price))
        return True
    for (area, index), observation in state["slots"].items():
        current = engine._observations[area][index]
        if current.character is None or current.character.name != name:
            return False
    for key, observation in state["slots"].items():
        area, index = key
        engine._observations[area][index] = observation
        if key in state["dirty"]:
            engine._dirty_slots.add(key)
        else:
            engine._dirty_slots.discard(key)
        evidence = state["evidence"][key]
        if evidence is None:
            engine._slot_evidence.pop(key, None)
        else:
            engine._slot_evidence[key] = evidence
    state["character"].stars = state["stars"]
    engine._bench_dirty = state["bench_dirty"]
    if not state["pending"]:
        engine._purchase_pending_names.discard(name)
    return True


def purchase_noop_evidence(card, before_offer, after_offer, before_coins, coins,
                           before_reading, after_reading, *, allow_zero_unpriced=False):
    """核对完整未变的页面和独立可信的余额读数。费用为零或未知时，只有明确授权才可跳过本页，不能进入严格的付费重建。
    卡片被替换、消失，OCR 不完整、钱不足或余额变化时均拒绝恢复。检查完整一页还能发现其他自动商店动作。
    """
    valid_price = (type(card.price) is int and card.price > 0 or allow_zero_unpriced
                   and (card.price is None or type(card.price) is int and card.price >= 0))
    if (not valid_price or type(before_coins) is not int or before_coins < 0
            or card.price is not None and before_coins < card.price
            or not reliable_balance(before_reading, before_coins)
            or not reliable_balance(after_reading, coins) or coins != before_coins):
        return None
    signature = shop_signature(before_offer)
    if signature is None or signature != shop_signature(after_offer):
        return None
    target = (card.slot_index, card.character.name, card.price)
    if sum(entry == target for entry in signature) != 1:
        return None
    return signature, before_coins


@dataclass(frozen=True)
class StallDecision:
    status: str
    reason: str
    offer: object = None
    coins: int | None = None
    cost: int | None = None


def prepare_stalled_shop_rebuild(engine, card, *, before_coins, before_copies,
                                 was_pending, observations, actions, purchases,
                                 refreshes, limits, reserve, opening_allowed, reopen=True,
                                 confirmed_copies=None):
    """验证付费操作未生效后返回当前页，此处只观察。调用方跳过失败格后继续按原经济策略处理。
    保留旧调用方的关键字参数兼容性，D 和 F 的授权、费用与预算继续由原流程决定。
    """
    if (was_pending or type(before_copies) is not int or before_copies < 0
            or not confirmed_noop_receipts(observations, before_coins)):
        return StallDecision("uncertain", "purchase_not_confirmed")
    name = card.character.name
    if (getattr(engine, "_placement_pending", False)
            or getattr(engine, "_pending_move", None) is not None
            or getattr(engine, "_form_change_pending", {})
            or getattr(engine, "_runtime_node_pending", None) is not None):
        return StallDecision("uncertain", "purchase_not_confirmed")
    # 丢弃商店页之前，须先结清当前收据和更早的批次收据。
    names = set(engine._purchase_pending_names) | {name}
    confirmed = (engine._recheck_purchased_characters(names, allow_verified_absent={name})
                 if before_copies == 0 else engine._recheck_purchased_characters(names))
    if not confirmed:
        engine._purchase_pending_names.update(names)
        return StallDecision("uncertain", "purchase_recheck_unknown")
    # 重新开店的页面也须认证，在此之前保留当前收据。故障分支的后续读取遇到停止或异常时，收据仍然有效。
    engine._purchase_pending_names.add(name)
    actual = engine._held_purchase_copies(name)
    if type(actual) is not int or actual != before_copies or engine._bench_dirty:
        engine._purchase_pending_names.add(name)
        return StallDecision("uncertain", "purchase_stall_inventory_changed")
    if confirmed_copies is not None and any(engine._held_purchase_copies(unit) != count
                                            for unit, count in confirmed_copies.items()):
        engine._purchase_pending_names.update(names)
        return StallDecision("uncertain", "purchase_recheck_unknown")
    if engine._purchase_pending_names - {name}:
        engine._purchase_pending_names.add(name)
        return StallDecision("uncertain", "purchase_recheck_unknown")
    if not reopen:
        engine._purchase_pending_names.discard(name)
        engine._purchase_before_copies.pop(name, None)
        engine._record_checkpoint(phase="preparation", pending_actions=[])
        return StallDecision("noop", "purchase_stall_verified_noop", coins=before_coins)
    if not engine._set_shop_open(True):
        engine._purchase_pending_names.add(name)
        return StallDecision("uncertain", "shop_not_open_after_recheck")
    # 重开店和核对角色的间隔，外部自动购买可能已发生。
    offer = engine._scan_store()
    coins = engine.get_coins()
    if (shop_signature(offer) != observations[0][0] or coins != before_coins
            or not reliable_balance(engine._last_coin_observation, coins)):
        engine._purchase_pending_names.add(name)
        engine._invalidate_roster_evidence("shop_stall_context_changed")
        return StallDecision("uncertain", "purchase_stall_context_changed")
    engine._purchase_pending_names.discard(name)
    engine._purchase_before_copies.pop(name, None)
    engine._record_checkpoint(phase="preparation", pending_actions=[])
    return StallDecision("noop", "purchase_stall_verified_noop", offer, coins)
