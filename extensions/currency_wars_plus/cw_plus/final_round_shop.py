"""将终局整备的购物边界与会话收据一同保存。"""

from dataclasses import dataclass, replace
import hashlib
import json
import math
import time

from loguru import logger

from .logic import ActionResult, SellResult, ShoppingResult, SlotState
from .preparation import observation_identity
from .season_rules import VERIFIED_FINAL_PREPARATION_ROUND
from .session import FINAL_SHOP_EVENT_PREFIX
from .shop_stall_recovery import PurchaseConfirmationRequired, reliable_balance


@dataclass(frozen=True)
class FinalShopState:
    cycle: int
    phase: str = "first"
    refreshes: int = 0
    baseline: tuple | None = None

    @classmethod
    def from_checkpoint(cls, checkpoint):
        cycle = checkpoint.completed_cycles
        prefix = f"{FINAL_SHOP_EVENT_PREFIX}{cycle}:"
        for event in reversed(checkpoint.confirmed_events):
            if event.startswith(prefix):
                values, budget = json.loads(event[len(prefix):])
                phase, refreshes, baseline = values
                if (phase not in ("first", "active", "between", "done") or type(refreshes) is not int
                        or refreshes < 0 or not isinstance(budget, list) or len(budget) != 8
                        or not _valid_deadline(budget[0])
                        or budget[1] is not None and not _valid_deadline(budget[1])
                        or any(type(count) is not int or count < 0 for count in budget[2:6])
                        or any(flag not in (0, 1) for flag in budget[6:])):
                    raise ValueError("Invalid final round shopping checkpoint")
                if baseline is not None:
                    free, gold, field = baseline
                    if (type(free) is not int or free < 0
                            or gold is not None and (type(gold) is not int or gold < 0)
                            or field is not None and (not isinstance(field, str) or len(field) != 24)):
                        raise ValueError("Invalid final round shopping evidence")
                final_round = VERIFIED_FINAL_PREPARATION_ROUND
                if (final_round is not None
                        and shopping_closed_event(cycle, final_round) in checkpoint.confirmed_events):
                    # 旧版有时在阶段仍为 between 时写入关闭标记。继续沿用原预算和关闭状态。
                    phase, baseline = "done", None
                return cls(cycle, phase, refreshes,
                           tuple(baseline) if baseline is not None else None), budget
        return None

    def event(self, budget):
        values = (self.phase, self.refreshes, self.baseline)
        payload = json.dumps((values, budget), separators=(",", ":"), allow_nan=False)
        return f"{FINAL_SHOP_EVENT_PREFIX}{self.cycle}:{payload}"


def _valid_deadline(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def shopping_closed_event(cycle, round_label):
    return f"shopping_closed:{cycle}:{round_label[0]}-{round_label[1]}"


# Yukki/ssyb：把终局商店打开、批次提交和关店分别记账，重启后保持已花费的预算。
class FinalRoundShopMixin:
    def _confirmed_final_shop_round(self):
        return (not self._reward_fast_active and self._is_final_round()
                and getattr(self, "_preparation_round_context", None) == (
                    self._cycle_number, self._last_completed_battle_id,
                    self._preparation_departure_confirmed)
                and not self._preparation_departure_confirmed)

    def _final_shop_checkpoint_event(self):
        state = getattr(self, "_final_shop_state", None)
        if state is None or state.cycle != self._cycle_number or self._preparation_deadline is None:
            return None
        offset = time.time() - time.monotonic()
        formation = self._formation_deadline
        budgets = (
            round(self._preparation_deadline + offset, 3),
            round(formation + offset, 3) if formation is not None else None,
            self._preparation_attempts, self._preparation_moves, self._preparation_recoveries,
            self._economy_recovery_attempts, int(self._preparation_optimization_finished),
            int(self._purchase_finish_used),
        )
        return state.event(budgets)

    def _restore_final_shop_preparation(self, saved):
        state, budgets = saved
        if state.cycle != self._cycle_number:
            return
        self._final_shop_state = state
        self._preparation_shopping_complete = state.phase == "done"
        offset = time.monotonic() - time.time()
        preparation, formation, self._preparation_attempts, self._preparation_moves, \
            self._preparation_recoveries, self._economy_recovery_attempts, finished, finish_used = budgets
        self._preparation_deadline = min(self._preparation_deadline, preparation + offset)
        if formation is not None:
            self._formation_deadline = min(self._preparation_deadline, formation + offset)
        # 延长的部署额度仅可使用一次。进程重启后缺少原购买目标，不再恢复这份额度。
        self._preparation_optimization_finished = bool(finished or finish_used)
        self._preparation_shop_counts["refreshes"] = state.refreshes
        logger.info(f"[终局运营] 从同一回合续跑：阶段={state.phase} 已用搜牌额度={state.refreshes}")

    def _write_final_shop_state(self, state, **changes):
        self._check_stop()
        old_state = self._final_shop_state
        store = self._session_store
        checkpoint = store.checkpoint if store is not None else None
        self._final_shop_state = state
        changes["require_current"] = True
        if self._record_checkpoint(**changes):
            return
        self._final_shop_state = old_state
        if store is not None:
            store.checkpoint = checkpoint if store._read()[0] == checkpoint else None
        raise PurchaseConfirmationRequired("终局运营检查点无法保存，暂停下一笔操作")

    def _final_shop_board_evidence(self, *, read_gold):
        """使用已确认的槽位及不区分顺序的场上身份作为进展证据。"""
        if (self._preparation_hard_blocker(skip_reward=True)
                or self._pending_battle_id is not None or self._purchase_pending_names
                or self._bench_dirty or self._bench_full_failure_pending
                or self._coin_shop_open is not False or not self._layout_valid):
            return None
        bench = self._observations["in_hand"]
        if not bench or any(observation_identity(obs) is None for obs in bench):
            return None
        free = sum(obs.state == SlotState.EMPTY for obs in bench)
        digest = self._final_shop_field_signature()
        gold = self.get_coins() if read_gold else None
        if not reliable_balance(self._last_coin_observation, gold):
            gold = None
        return free, gold, digest

    def _final_shop_field_signature(self):
        if not self._backend_identity_ready():
            return None
        field = []
        for area in ("on_field", "off_field"):
            observations = self._observations[area]
            if any((area, index) in self._dirty_slots or not self._complete_slot_observation(obs)
                   for index, obs in enumerate(observations)):
                return None
            field.append(sorted((obs.character.name, obs.stars or 0) for obs in observations
                                if obs.state == SlotState.KNOWN))
        return hashlib.sha256(repr(field).encode("utf-8")).hexdigest()[:24]

    def _final_shop_has_progress(self, current, *, confirmed_sale=False):
        if current is None or current[0] == 0 or self._preparation_budget_spent():
            return False
        state = self._final_shop_state
        if state.phase == "first":
            return True
        if state.phase != "between":
            return False
        free, gold, field = current
        before_gold = None
        if state.baseline is not None:
            before_free, before_gold, before_field = state.baseline
            if free > before_free or (field is not None and before_field is not None and field != before_field):
                return True
        if gold is None:
            return False
        # 关店后的棋盘扫描可能在布阵前读不到金币。只有刚完成的出售可替代这次缺失的比较。
        balance_changed = (confirmed_sale and gold > 0) if before_gold is None else gold > before_gold
        if not balance_changed:
            return False
        self.operator.sleep(0.15)
        return self.get_coins() == gold and reliable_balance(self._last_coin_observation, gold)

    def _run_confirmed_final_shop_batch(self):
        if not self._confirmed_final_shop_round():
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                                                        reason="final_round_unknown")
            return self._last_shopping_result
        if self._final_shop_state is None:
            self._write_final_shop_state(FinalShopState(self._cycle_number, phase="active"))
        elif self._final_shop_state.phase == "done":
            self._last_shopping_result = ShoppingResult(ActionResult.CONFIRMED,
                                                        reason="final_round_shopping_complete")
            return self._last_shopping_result
        return self._shopping_final_round()

    def _complete_final_preparation(self):
        state = self._final_shop_state
        # 旧关闭标记没有持久化的 D 刷新次数或出售前证据。
        if (state is None and self._preparation_shopping_complete
                or state is not None and state.phase == "done"):
            self._settle_preparation_shopping(None)
            return self._prepare_roster_and_sell()
        round_label = self._preparation_round
        if state is None:
            self._write_final_shop_state(FinalShopState(self._cycle_number))
        if self._coin_shop_open is not False and not self._set_shop_open(False):
            self._fail_battle("shopping_shop_not_closed")
        if self._final_shop_state.phase == "active":
            # 被中断的批次可能已发送物理输入。关闭该记录后，从实际棋盘建立新的批后基线。
            self._settle_preparation_shopping(None)
            checkpoint = getattr(self._session_store, "checkpoint", None)
            if getattr(checkpoint, "pending_actions", ()):
                raise PurchaseConfirmationRequired("终局采购还有待核对收据，暂停后续操作")
            self._write_final_shop_state(replace(self._final_shop_state, phase="between",
                baseline=self._final_shop_board_evidence(read_gold=True)))

        sale = SellResult(ActionResult.CONFIRMED, reason="no_pre_battle_sales")
        current = self._final_shop_board_evidence(read_gold=self._final_shop_state.phase == "between")
        eligible = self._final_shop_has_progress(current)
        while True:
            self._check_stop()
            if eligible and not self._preparation_budget_spent():
                self._write_final_shop_state(replace(self._final_shop_state, phase="active"))
                # 商店可能尚未真正打开，但读取证据和写入存档已经耗尽原预算。
                if not self._preparation_budget_spent():
                    logger.info(f"[终局运营] 评估新批次，备战席空位={current[0]} 金币={current[1]} "
                                f"已用搜牌额度={self._final_shop_state.refreshes}")
                    with self._timed("shopping"):
                        result = self.shopping()
                    self._resume_shopping_after(result)
                    self._settle_preparation_shopping(result)
                    self._write_final_shop_state(replace(self._final_shop_state, phase="between",
                        baseline=self._final_shop_board_evidence(read_gold=True)))
            elif self._final_shop_state.phase == "between" and self._final_shop_state.baseline is None:
                self._write_final_shop_state(replace(self._final_shop_state, baseline=current))

            receipt = self._prepare_roster_and_sell()
            sale = replace(receipt, attempted=sale.attempted + receipt.attempted,
                           confirmed=sale.confirmed + receipt.confirmed)
            if self._preparation_budget_spent():
                break
            current = self._final_shop_board_evidence(read_gold=self._final_shop_state.phase == "between")
            eligible = self._final_shop_has_progress(current,
                confirmed_sale=receipt.result == ActionResult.CONFIRMED and receipt.confirmed > 0)
            if not eligible:
                break
        closing = ({"confirmed_event": self._shopping_closed_event(round_label)}
                   if self._session_context_tracking else {})
        self._write_final_shop_state(replace(self._final_shop_state, phase="done", baseline=None), **closing)
        self._preparation_shopping_complete = True
        logger.info(f"[终局运营] 结束购物，已用搜牌额度={self._final_shop_state.refreshes} "
                    f"已确认出售={sale.confirmed}")
        return sale
