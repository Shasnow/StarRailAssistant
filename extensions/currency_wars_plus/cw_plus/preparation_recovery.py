# Yukki/ssyb：耗尽的整备只补核原故障，未决动作和已用额度随恢复继续保留。
"""对未决移动和整备超时执行有限的复核。"""
from __future__ import annotations

import math
import time

from loguru import logger

from .collection_operations import collection_plan
from .logic import SlotObservation, SlotState
from .preparation import PreparationResult, Readiness, observation_identity
from .policy import parse_preparation_round
from .session import GAME_VERSION, SEASON_ID


class PreparationRecoveryMixin:
    EXPIRED_PREPARATION_RECHECK_SECONDS = 45.0

    def _pending_move_endpoint_matches(self, endpoint, position, layout):
        area, index = endpoint
        return (0 <= index < len(self._observations[area])
                and tuple(getattr(self, area + "_area")[index:index + 1]) == (position,)
                and (area != "off_field" or (layout == self._layout_revision and self._layout_valid
                    and index in self._backend_ordinary_slots)))

    def _pending_move_coordinates_match(self, pending):
        return (pending is self._pending_move
                and pending["preparation_id"] == self._preparation_id
                and pending["layout"] == self._layout_revision
                and not getattr(self, "_preparation_departure_confirmed", False)
                and all(self._pending_move_endpoint_matches(endpoint, position, pending["layout"])
                        for endpoint, position in zip((pending["source"], pending["target"]),
                                                      pending["positions"])))

    def _reset_pending_move_event_evidence(self, pending, *, evidence_after):
        pending["evidence_after"] = evidence_after
        pending["endpoint_evidence"].clear()
        pending.pop("ambiguous_source_review", None)
        for endpoint, position in zip((pending["source"], pending["target"]), pending["positions"]):
            if self._pending_move_endpoint_matches(endpoint, position, pending["layout"]):
                area, index = endpoint
                self._set_observation(area, SlotObservation(
                    index, SlotState.UNKNOWN, evidence="event_invalidated"))
                self._dirty_slots.add(endpoint)

    def _resume_pending_move_after_selection_event(self):
        pending = self._pending_move
        if (pending is None or not pending.get("event_confirmation_pending")
                or pending["preparation_id"] != self._preparation_id
                or self._preparation_departure_confirmed):
            return
        for endpoint, position in zip((pending["source"], pending["target"]), pending["positions"]):
            if endpoint[0] == "off_field" and pending["layout"] != self._layout_revision:
                continue  # 原有移动恢复会重建整排后台观测。
            if not self._pending_move_endpoint_matches(endpoint, position, pending["layout"]):
                return
        self._reset_pending_move_event_evidence(pending, evidence_after=time.monotonic())
        pending.pop("event_confirmation_pending")

    def _handle_pending_move_selection_event(self, pending, ends):
        if (not self._using_fullscreen_demo() or collection_plan(self) is not None
                or pending["source"][0] != "in_hand" or pending["target"][0] not in ("on_field", "off_field")
                or not pending["drag_succeeded"] or pending["fielding_rejected"]
                or pending.get("event_handled") is not False or pending.get("event_probe_attempted")
                or self._selection_event_pending is not None or self._season_event_receipt is not None
                or any(observation_identity(end) is not None for end in ends)
                or not self._pending_move_coordinates_match(pending)):
            return ends
        pending["event_probe_attempted"] = True
        preparation_deadline = self._preparation_deadline
        if getattr(self, "_final_finish_active", False):
            finish_deadline = self._final_finish_context["deadline"]
            preparation_deadline = (min(preparation_deadline, finish_deadline)
                                    if preparation_deadline is not None else finish_deadline)
        located = self._locate_move_selection_event(preparation_deadline)
        if not self._pending_move_coordinates_match(pending):
            raise RuntimeError("选择事件识别期间拖拽端点已变化，交由整备恢复")
        if located is None:
            return ends
        observed, frame = located
        pending["event_confirmation_pending"] = observed[1]
        pending["event_handled"] = True
        self._reset_pending_move_event_evidence(pending, evidence_after=None)
        self._selection_event_departure = None
        logger.info(f"[换人确认] 双端点未读清，确认事件={observed[1]}，保留原拖拽")
        deadline = self._page_navigation_limit(self.SEASON_DIALOG_TIMEOUT, preparation_deadline)
        with self._pause_formation_for_auxiliary():
            completed = self._handle_page_overlay(observed, deadline, confirmed_frame=frame)
        if (not completed or self._selection_event_pending is not None
                or self._selection_event_departure != (observed[1], "preparation")):
            raise RuntimeError("上阵后的选择事件仍需确认返回备战，保留原拖拽")
        if not self._pending_move_coordinates_match(pending):
            raise RuntimeError("选择事件退场后的拖拽端点已变化，交由整备恢复")
        self._reset_pending_move_event_evidence(pending, evidence_after=time.monotonic())
        ends = self._read_pending_move_selection_endpoints(pending, deadline)
        pending.pop("event_confirmation_pending")
        return ends

    def _read_pending_move_selection_endpoints(self, pending, deadline):
        def page_context():
            return (self._layout_valid, self._shop_visibility_revision, self._coin_shop_open,
                    getattr(self, "_reward_transaction_epoch", 0))

        context = page_context()
        endpoints = (pending["target"], pending["source"])
        readings = {}
        for area, index in endpoints:
            self._check_page_navigation_deadline(deadline)
            observed_at = time.monotonic()
            observed = self._observe_slot(area, index, count_stars=True,
                                          use_backup_ocr=area == "off_field", record_evidence=False)
            if not self._pending_move_coordinates_match(pending) or page_context() != context:
                raise RuntimeError("读取选择事件退场后的拖拽端点时画面已变化，交由整备恢复")
            readings[area, index] = observed, observed_at
        # 两份读数都须归属事件后的同一棋盘，才可提交观测。
        for (area, _), (observed, observed_at) in readings.items():
            self._record_slot_evidence(area, observed, observed_at=observed_at)
            self._set_observation(area, observed)
        return readings[pending["source"]][0], readings[pending["target"]][0]

    def _ambiguous_move_review_context(self, pending):
        """已完成整备时，只有原位置腾空这一点仍存在歧义。"""
        if (not getattr(self, "_preparation_optimization_finished", False) or not self._preparation_id
                or self._preparation_round is None or self._preparation_departure_confirmed
                or pending["layout"] != self._layout_revision
                or observation_identity(pending["target_before"]) != ("empty", None)):
            return None
        source, target = pending["source"], pending["target"]
        endpoints = (source, target)
        positions_at_drag = pending.get("positions", ())
        if len(positions_at_drag) != 2:
            return None
        for (area, index), position in zip(endpoints, positions_at_drag):
            positions = getattr(self, area + "_area")
            if (not 0 <= index < len(positions) or positions[index] != position
                    or index >= len(self._observations[area])
                    or (area == "off_field" and (not self._backend_identity_ready()
                        or index not in self._backend_ordinary_slots))):
                return None
        origin, destination = (self._observations[area][index] for area, index in endpoints)
        receipt = pending.get("endpoint_evidence", {}).get(target)
        identity = observation_identity(destination)
        now = time.monotonic()
        if (origin.state != SlotState.UNKNOWN or origin.evidence != "ambiguous_slot"
                or identity is None or identity[0] != "known"
                or identity != observation_identity(pending["source_before"])
                or receipt is None or receipt[0] is not destination or target in self._dirty_slots
                or receipt[2:] != (self._layout_revision, positions_at_drag[1])
                or pending.get("evidence_after") is None
                or not pending["evidence_after"] <= receipt[1] <= now
                or now - receipt[1] >= self.preparation_budget["field_refresh_seconds"]):
            return None
        return (self._preparation_id, self._preparation_round, self._layout_revision,
                endpoints, positions_at_drag, identity, destination.stars)

    def _pending_move_still_ambiguous(self, pending):
        # 一次完整的两端读取只授予一次被动复核。再次失败时，下一次导航仍可按原流程打开详情面板。
        previous = pending.pop("ambiguous_source_review", None)
        if previous is None or previous != self._ambiguous_move_review_context(pending):
            return False
        area, index = pending["source"]
        values = self._vision.read_empty_slots(area, {index: pending["positions"][0]})
        reason = self._vision.last_empty_slot_reasons.get(index)
        if area == "off_field" and reason in {"dynamic_layout_changed", "dynamic_layout_unreadable"}:
            self._defer_backend_layout(reason)
            return True
        if values.get(index) is None and reason == "ambiguous_slot":
            logger.info(f"[换人复核] {area}[{index}] 仍缺少空槽证据，保留待确认拖拽")
            return True
        return False

    def _expired_preparation_key(self):
        deadline = getattr(self, '_preparation_deadline', None)
        preparation_id = getattr(self, '_preparation_id', None)
        if (not isinstance(preparation_id, str) or not preparation_id
                or type(deadline) not in (int, float) or not math.isfinite(deadline)
                or deadline > time.monotonic()
                or getattr(self, '_preparation_departure_confirmed', False)):
            return None
        return (preparation_id, self._cycle_number, self._last_completed_battle_id,
                deadline, self._layout_revision, tuple(self.off_field_area))

    def _expired_preparation_signature(self):
        # 新建 UNKNOWN 对象、增加重试计数或识别到页面，均不足以证明进展。
        observations = []
        for area in ('on_field', 'off_field', 'in_hand'):
            for index, observation in enumerate(self._observations[area]):
                receipt = self._slot_evidence.get((area, index))
                proof = (receipt[1], getattr(self, area + '_area')[index]) if (receipt is not None
                    and receipt[0] is observation
                    and self._complete_slot_observation(observation)) else None
                observations.append((area, index, observation_identity(observation),
                    observation.stars, observation.evidence, proof))
        return (tuple(observations), tuple(sorted(self._dirty_slots)),
            self._bench_dirty, self._placement_pending, self._pending_move is not None,
            tuple(sorted(self._purchase_pending_names)), self._population_current,
            self.max_team_size, self._layout_valid, self._backend_identity_ready(),
            tuple(self._backend_ordinary_slots), tuple(sorted(self._backend_unknown_slots)),
            tuple(sorted(self._backend_support_slots)),
            tuple(repr(getattr(self, attribute, None)) for attribute in (
                '_pending_move', '_season_event_receipt', '_selection_event_pending',
                '_equipment_choice_pending', '_runtime_node_pending', '_form_change_pending',
                '_pending_battle_id', '_supply_unknown_pending', '_reward_fast_page_ledger',
                '_post_purchase_placement_pending', '_invest_simple_equipment_pending')))

    def _expired_preparation_terminal(self):
        ledger = getattr(self, '_expired_preparation_recheck', None)
        return bool(ledger is not None and ledger.get('status') == 'failed'
            and ledger.get('key') == self._expired_preparation_key()
            and ledger.get('signature') == self._expired_preparation_signature())

    def _expired_preparation_targets(self):
        if (self._expired_preparation_key() is None
                or self._preparation_hard_blocker() != 'field_observation_not_confirmed'
                or self.is_game_over or self._season_event_receipt is not None
                or self._supply_unknown_pending is not None
                or self._pending_battle_id is not None
                or self._invest_simple_equipment_pending
                or self._post_purchase_placement_pending
                or self._formation_plan_incomplete or self._formation_successor_prefix_pending
                or not self._confirmed_frontline() or self._main_c_in_hand()
                or self._population_conflict() is not None):
            return None
        targets = {}
        for area in ('on_field', 'off_field'):
            slots = self._observations[area]
            positions = getattr(self, area + '_area')
            if len(slots) != len(positions):
                return None
            for index, observation in enumerate(slots):
                if observation.slot_index != index:
                    return None
                if observation_identity(observation) is not None:
                    continue
                if (area != 'off_field' or observation.state != SlotState.UNKNOWN
                        or observation.evidence != 'ambiguous_slot'
                        or observation.character is not None
                        or index not in self._backend_ordinary_slots
                        or index in self._backend_unknown_slots
                        or index in self._backend_support_slots):
                    return None
                targets[index] = positions[index]
        if (not targets or any(key not in {('off_field', i) for i in targets}
                for key in self._dirty_slots)):
            return None
        return targets

    def _expired_preparation_checkpoint(self):
        store = self._session_store
        checkpoint = store.checkpoint if store is not None else None
        if (checkpoint is None or checkpoint.finalized
                or checkpoint.terminal_outcome != 'unknown'
                or checkpoint.strategy_fingerprint != self._strategy_fingerprint
                or checkpoint.session_mode != ('overclock' if self.is_overclock else 'standard')
                or (checkpoint.game_version, checkpoint.season_id) != (GAME_VERSION, SEASON_ID)
                or checkpoint.pending_actions or checkpoint.season_event_receipt is not None
                or self._checkpoint_write_failed or store.last_error is not None):
            return None
        persisted, reason, _ = store._read()
        if reason != 'loaded' or persisted != checkpoint:
            return None
        return checkpoint

    def _expired_preparation_other_evidence_fresh(self, targets):
        now = time.monotonic()
        for area in ('on_field', 'off_field'):
            for index, observation in enumerate(self._observations[area]):
                if area == 'off_field' and index in targets:
                    continue
                receipt = self._slot_evidence.get((area, index))
                if (self._slot_needs_scan(area, index, now) or receipt is None
                        or type(receipt[1]) not in (int, float)
                        or not math.isfinite(receipt[1]) or receipt[1] > now):
                    return False
        return True

    def _expired_preparation_frame_round(self, frame):
        answers = set()
        for roi in ((.105, .02, .18, .135), (.205, .02, .285, .105)):
            raw = ' '.join(box.source for box in self._season_boxes(frame, roi))
            if '备战阶段' in ''.join(raw.split()):
                answer = parse_preparation_round(raw)
                if answer is not None:
                    answers.add(answer)
        return next(iter(answers)) if len(answers) == 1 else None

    def _expired_preparation_failed(self, ledger, reason, frames=()):
        ledger.update(status='failed', reason=reason,
            signature=self._expired_preparation_signature())
        # 恢复失败可能意味着状态或未决动作已变。构造诊断时不结算移动两端，也不修改收据。
        result = ledger.get('assessment')
        if result is None:
            result = PreparationResult(Readiness.BLOCKED, 'preparation_time_budget',
                gaps=self._unknown_field_gaps(), blocked_reason=reason)
        ledger['result'] = result
        self._last_preparation_result = result
        logger.error(f"[过期准备只读复核] 停止同故障恢复；原因={reason} "
            f"准备期={ledger['key'][0]} 缺口={result.gaps}")
        # 诊断复用实际用于决策的帧。收到停止后不额外截图、不更改失败结果、不发送输入。
        event = getattr(self.operator, 'stop_event', None)
        if frames and frames[-1] is not None and not (event is not None and event.is_set()):
            try:
                self._vision.capture_sample('expired_preparation_no_progress',
                    {'evidence': reason, 'preparation_id': ledger['key'][0]},
                    frame=frames[-1], related_images=(('previous', frames[0]),), critical=True)
            except Exception as error:
                if isinstance(error, InterruptedError) or type(error).__name__ == 'ThreadStoppedError':
                    raise
                self._check_stop()
                logger.warning(f"[过期准备只读复核] 诊断未保存：{type(error).__name__}")
            self._check_stop()
        return result

    def _recover_expired_preparation(self, *, frame_pair=None, for_navigation=False):
        """非此故障返回 None，命中此故障时返回原有的安全评估。"""
        self._check_stop()
        key = self._expired_preparation_key()
        ledger = getattr(self, '_expired_preparation_recheck', None)
        signature = self._expired_preparation_signature() if key is not None else None
        if ledger is not None and ledger.get('key') == key:
            if ledger.get('signature') == signature:
                if ledger.get('status') == 'deferred':
                    if for_navigation:
                        # 明确识别到其他阶段时交回原导航器，避免重复执行这组定向检查。
                        if ledger.get('navigation_delegated'):
                            return self._expired_preparation_failed(ledger, 'deferred_context_no_progress')
                        ledger['navigation_delegated'] = True
                        return None
                    return ledger['result']
                if ledger.get('status') == 'passed':
                    if not self._expired_preparation_other_evidence_fresh({}):
                        return self._expired_preparation_failed(ledger, 'recovered_roster_evidence_expired')
                    return self._assess_existing_roster()
                if ledger.get('status') == 'failed':
                    result = ledger.get('result')
                    return result if result is not None else PreparationResult(Readiness.BLOCKED,
                        'preparation_time_budget', gaps=self._unknown_field_gaps(),
                        blocked_reason=ledger.get('reason', 'empty_recheck_allowance_consumed'))
        targets = self._expired_preparation_targets()
        if targets is None:
            return None
        # 没有会话的测试及旧夹具沿用原路径。实际存档验证失败时以只读失败结束。
        if self._session_store is None:
            return None
        if ledger is not None and ledger.get('key') == key:
            return self._expired_preparation_failed(ledger, 'empty_recheck_allowance_consumed')
        read_started_at = time.monotonic()
        ledger = dict(key=key, signature=signature, status='checking', reason='started',
            read_started_at=read_started_at,
            deadline=read_started_at + self.EXPIRED_PREPARATION_RECHECK_SECONDS)
        self._expired_preparation_recheck = ledger  # 先消耗本次额度，再开始读取。
        frames = []

        def check():
            self._check_stop()
            if time.monotonic() >= ledger['deadline']:
                raise TimeoutError('expired_preparation_recheck_deadline')
            if (self._expired_preparation_key() != key
                    or self._expired_preparation_signature() != signature):
                raise ValueError('expired_preparation_state_changed')

        try:
            check()
            checkpoint = self._expired_preparation_checkpoint()
            if checkpoint is None:
                return self._expired_preparation_failed(ledger, 'checkpoint_not_confirmed')
            if not self._expired_preparation_other_evidence_fresh(targets):
                return self._expired_preparation_failed(ledger, 'other_slot_evidence_not_fresh')
            observed = []
            for number in range(2):
                check()
                if frame_pair is None:
                    frame = self._capture_page_frame()
                else:
                    frame = frame_pair[number]
                frames.append(frame)
                if frame is None or number and frame is frames[0]:
                    return self._expired_preparation_failed(ledger, 'fresh_frame_pair_missing', frames)
                observed.append(self._observe_page_frame(frame, full_navigation=False))
                check()
                if number == 0 and frame_pair is None:
                    self.operator.sleep(0.2)
            if (any(page[0] != 'preparation' for page in observed)
                    or not self._same_runtime_page(*observed)):
                # 正向识别到其他阶段时仍由现有导航状态机接管，不发送空槽相关输入。
                if all(page[0] not in ('preparation', 'unknown') for page in observed):
                    result = PreparationResult(Readiness.BLOCKED, 'preparation_context_changed',
                        gaps=self._unknown_field_gaps(), blocked_reason='actual_page:' + observed[-1][0])
                    ledger.update(status='deferred', reason='actual_page:' + observed[-1][0], result=result)
                    if for_navigation:
                        ledger['navigation_delegated'] = True
                        return None
                    return result
                return self._expired_preparation_failed(ledger, 'same_preparation_pair_not_confirmed', frames)
            rounds = tuple(self._expired_preparation_frame_round(frame) for frame in frames)
            check()
            expected = self._preparation_round
            if rounds[0] is not None and rounds[0] == rounds[1] and rounds[0] != expected:
                # 真正的新整备回合超出旧故障范围。交回原导航器，不新发预算、不清历史，也不因 OCR 缺失判为空。
                reason = 'actual_round:' + '-'.join(str(value) for value in rounds[0])
                result = PreparationResult(Readiness.BLOCKED, 'preparation_context_changed',
                    gaps=self._unknown_field_gaps(), blocked_reason=reason)
                ledger.update(status='deferred', reason=reason, result=result)
                if for_navigation:
                    ledger['navigation_delegated'] = True
                    return None
                return result
            if (expected is None or rounds != (expected, expected)
                    or checkpoint.observed_round is not None
                    and checkpoint.observed_round != expected):
                return self._expired_preparation_failed(ledger, 'same_preparation_round_not_confirmed', frames)
            values = self._vision.read_empty_slots('off_field', targets,
                frame_source=lambda number: frames[number])
            check()
            if self._expired_preparation_checkpoint() != checkpoint:
                return self._expired_preparation_failed(ledger, 'checkpoint_changed_during_recheck', frames)
            if not self._expired_preparation_other_evidence_fresh(targets):
                return self._expired_preparation_failed(ledger, 'other_slot_evidence_expired_during_recheck', frames)
            reasons = self._vision.last_empty_slot_reasons
            # 部分结果不能清除已占用或未知的端点。只提交逐槽双帧证实为空的真实收据。
            for index in targets:
                if values.get(index) is True and reasons.get(index) == 'two_empty_frames':
                    self._observation_revision += 1
                    observation = SlotObservation(index, SlotState.EMPTY, occupied=False,
                        evidence='two_empty_frames', revision=self._observation_revision)
                    self._set_observation('off_field', observation)
                    self._record_slot_evidence('off_field', observation, observed_at=read_started_at)
            self._preparation_optimization_finished = True
            self._complete_incremental_field_observation()
            result = self._assess_existing_roster()
            if result.state == Readiness.BLOCKED:
                ledger['assessment'] = result
                return self._expired_preparation_failed(ledger,
                    'empty_recheck_no_safe_roster:' + (result.blocked_reason or result.reason), frames)
            ledger.update(status='passed', reason='two_empty_frames_original_roster_safe',
                signature=self._expired_preparation_signature(), result=result)
            self._last_preparation_result = result
            logger.info(f"[过期准备只读复核] 两帧空槽={sorted(targets)}；沿用原出战检查，"
                f"不重开预算/运营；准备期={key[0]}")
            return result
        except Exception as error:
            # _check_stop 抛出的异常仍按取消处理。将额度标记为已消耗，由宿主传播原异常。
            event = getattr(self.operator, 'stop_event', None)
            if isinstance(error, InterruptedError) or event is not None and event.is_set():
                ledger.update(status='failed', reason='stopped',
                    signature=self._expired_preparation_signature())
                raise
            if type(error).__name__ == 'ThreadStoppedError':
                ledger.update(status='failed', reason='stopped',
                    signature=self._expired_preparation_signature())
                raise
            return self._expired_preparation_failed(ledger,
                str(error) if isinstance(error, (TimeoutError, ValueError)) else
                'empty_recheck_exception:' + type(error).__name__, frames)
