"""用当前棋盘截图为普通整备扫描提供观测。"""

from contextlib import contextmanager
from dataclasses import dataclass, replace
from os import getenv
from time import monotonic

from SRACore.util.errors import ThreadStoppedError
from tasks.img import IMG

from .bench_items import BENCH_ITEM_EVIDENCE, detect_bench_items, stable_bench_items
from .characters import Characters
from .feature_demo_runtime import _crop
from .images import CWIMG
from .layout import backend_positions_match
from .logic import SlotObservation, SlotState
from .preparation import observation_identity
from .shop_overlay import shop_character_detail_present
from .unicode_templates import load_template
from .vision import has_aha_phantasmoon_marker, image_distance


BOARD_AREAS = ("in_hand", "on_field", "off_field")
PORTRAIT_EVIDENCE = "fullscreen_portrait_and_stars"
DETAIL_TITLE = (1488, 200, 1690, 279)
BOARD_PENDING = (
    "_shopping_active", "_purchase_pending_names", "_fullscreen_independent_inventory",
    "_pending_move", "_placement_pending", "_selection_event_pending",
    "_season_event_receipt", "_runtime_node_pending", "_equipment_choice_pending",
    "_supply_unknown_pending", "_feature_demo_hack_active", "_form_change_pending",
    "_protagonist_identity_scan_context", "_protagonist_inspection_deadline",
    "_reward_fast_active", "_bench_full_failure_pending", "_fullscreen_detail_pending",
)
TRANSACTION_PENDING = BOARD_PENDING + (
    "_runtime_advance_pending", "_invest_simple_equipment_pending", "_pending_battle_id",
    "_preparation_departure_confirmed", "_shop_close_receipt",
)
MOVE_PROBE_LIMIT = 3.5
MOVE_PROBE_COOLDOWN = 2
MOVE_CONTROL_VIEWPORT = (1920, 1080)
# 已校准的 1920×1080 视口内，全屏控件的可操作位置。
MOVE_PREPARATION_CONTROLS = (
    (CWIMG.STORE, (1550, 945, 1695, 1020), .94),
    (CWIMG.BATTLE, (1590, 676, 1920, 821), .90),
    (CWIMG.PREPARATION_STAGE, (405, 20, 535, 78), .90),
)
MOVE_FOREGROUND_BLOCKERS = (
    IMG.ENSURE, IMG.ENSURE2, CWIMG.WITHDRAW_AND_SETTLE, CWIMG.CANNOT_BE_FIELDED,
    CWIMG.EQUIP, CWIMG.SYNTHESIS, CWIMG.SELECT_SIMPLE_EQUIPMENT,
    CWIMG.SELECT_INVEST_STRATEGY, CWIMG.CLICK_BLANK,
)


def enabled(task):
    demo = getattr(task, "_feature_demo", None)
    return getattr(demo, "mode", None) == "fullscreen" and not any(
        getattr(task, attribute, None) for attribute in BOARD_PENDING)


def transaction_enabled(task):
    demo = getattr(task, "_feature_demo", None)
    default = "1" if getattr(task, "_fullscreen_transaction_board", False) else "0"
    return (getenv("SRA_CW_FULLSCREEN_TRANSACTION_BOARD", default) == "1"
            and getattr(demo, "mode", None) == "fullscreen"
            and getattr(demo, "collection", None) is None)


def _collection_context(task, demo):
    return (demo.collection_run(task), getattr(task, "_preparation_id", None),
            *demo.comparison_context(task))


def _calibrated_positions(task, area, index, *, transaction=False):
    from .feature_bank_demo import SEASON2_LAYOUT, reference_boxes

    positions = tuple(getattr(task, area + "_area"))
    if not 0 <= index < len(positions):
        return ()
    if area == "off_field":
        confirmed = tuple(task._confirmed_layout_positions or ())
        # 布局刷新在原有容差内保留操作坐标。采集样本仍按精确坐标建立证据。
        same_layout = (backend_positions_match(positions, confirmed) if transaction
                       else positions == confirmed)
        return positions if (task._layout_valid and index not in task._backend_support_slots
                             and index in task._backend_ordinary_slots and index not in task._backend_unknown_slots
                             and same_layout
                             and reference_boxes(area, positions)) else ()
    expected = SEASON2_LAYOUT[area]
    return positions if len(positions) == len(expected) and all(
        abs(x - ox) < .018 and abs(y - oy) < .025
        for (x, y), (ox, oy) in zip(positions, expected)) else ()


def _clean_board_frame(task, demo, frame):
    return (frame is not None and frame.height >= 450
            and abs(frame.width / frame.height - 16 / 9) <= .025
            and getattr(task, "_coin_shop_open", None) is False
            and not getattr(task, "_fullscreen_detail_pending", False)
            and not demo.foreground(task, frame, shop=False)
            and all(task._locate_page_template(template, frame) is None
                    for template in (CWIMG.EQUIP, CWIMG.SYNTHESIS)))


def _active_move_board(task, frame):
    import cv2
    import numpy as np

    if frame.size != MOVE_CONTROL_VIEWPORT:
        return False
    # 弹窗后方的禁用控件可能保持原字形。可操作棋盘上的商店按钮空白区域应为白色。
    face = np.asarray(frame.crop((1565, 844, 1594, 890)).convert("RGB"))
    if np.mean(np.min(face, axis=2) >= 160) < .95 or shop_character_detail_present(frame):
        return False
    for template, region, threshold in MOVE_PREPARATION_CONTROLS:
        pattern = np.asarray(load_template(template, mode="L"))
        pixels = np.asarray(frame.crop(region).convert("L"))
        scores = cv2.matchTemplate(pixels, pattern, cv2.TM_CCOEFF_NORMED)
        if not float(scores.max()) >= threshold:
            return False
    return all(task._locate_page_template(template, frame) is None for template in MOVE_FOREGROUND_BLOCKERS)


def _transaction_context(task, demo, requested):
    return (demo.collection_run(task), getattr(task, "_preparation_id", None),
            *demo.comparison_context(task), task._snapshot_revision, task._experience_input_revision,
            tuple((area, tuple(getattr(task, area + "_area"))) for area in BOARD_AREAS if requested[area]))


def _transaction_blocker(task, allowed_pending):
    if task._coin_shop_open is not False:
        return "shop_not_confirmed_closed"
    return next((flag for flag in TRANSACTION_PENDING
                 if flag not in allowed_pending and getattr(task, flag, None)), None)


# Yukki/ssyb：移动两端须属于同一棋盘上下文，未知槽位保留给原逐槽读取。
def read_transaction_slots(task, scope, slots, *, allowed_pending=(), evidence_after=None,
                           first_capture=None, structural_slots=None, prior_slots=None):
    """在两张新截图上读取指定槽位。此处只产出局部读取结果，既不发布观测，也不发送输入。"""
    if not transaction_enabled(task):
        return {}
    demo = task._feature_demo
    scan = BoardScan(demo)
    requested = {area: set() for area in BOARD_AREAS}
    endpoints = tuple(dict.fromkeys(slots))
    accepted = {}
    rejected_endpoint = None
    reused_first = False
    foreground_basis = None
    try:
        blocker = _transaction_blocker(task, allowed_pending)
        if blocker:
            scan.reason = blocker
            return {}
        if not endpoints or any(area not in requested or type(index) is not int
                                for area, index in endpoints):
            scan.reason = "invalid_endpoints"
            return {}
        for area, index in endpoints:
            if not _calibrated_positions(task, area, index, transaction=True):
                scan.reason = "uncalibrated_endpoint"
                rejected_endpoint = (area, index)
                return {}
            requested[area].add(index)
        context = _transaction_context(task, demo, requested)
        if evidence_after is not None and monotonic() < evidence_after:
            scan.reason = "before_transaction"
            return {}

        # 相邻移动避免反复触发同一次慢探查，等待适当时机再试。后台识别在连续整备期内仍可能耗时。
        move_probe = scope == "move"
        window = task.operator.window_context
        viewport = window.width, window.height
        use_move_controls = move_probe and viewport == MOVE_CONTROL_VIEWPORT
        move_epoch = (context[0], task._layout_revision, viewport)
        area_group = tuple(area for area in BOARD_AREAS if requested[area])
        if move_probe:
            previous, slow = getattr(task, "_transaction_move_slow", (None, {}))
            if previous != move_epoch:
                slow = {}
                task._transaction_move_slow = move_epoch, slow
            if area_group in slow:
                slow[area_group] -= 1
                if not slow[area_group]:
                    del slow[area_group]
                scan.reason = "move_probe_previously_slow"
                return {}

        def time_available():
            if not move_probe or monotonic() - scan.started < MOVE_PROBE_LIMIT:
                return True
            slow[area_group] = MOVE_PROBE_COOLDOWN
            scan.reason = "move_probe_time_limit"
            return False

        frames = []
        for _ in range(2):
            task._check_stop()
            if not time_available():
                return {}
            if (not frames and first_capture is not None and evidence_after is not None
                    and evidence_after <= first_capture[1] <= monotonic()):
                frame = first_capture[0]
                reused_first = True
            else:
                scan.capture_attempts += 1
                with scan.measure("capture"):
                    frame = task._capture_page_frame()
            window = task.operator.window_context
            if (frame is None or frame.size != viewport or viewport != (window.width, window.height)
                    or frames and frame is frames[0]):
                scan.reason = "board_frame_pair_unconfirmed"
                return {}
            if use_move_controls:
                if not time_available():
                    return {}
                with scan.measure("preparation"):
                    active = _active_move_board(task, frame)
                if not time_available():
                    return {}
                if not active:
                    scan.reason = "board_foreground_unconfirmed"
                    return {}
            frames.append(frame)
            if len(frames) == 1:
                task.operator.sleep(.15)
        pair = scan.confirmed_frames = tuple(frames)
        if use_move_controls:
            foreground_basis = "active_preparation_controls"

        layout = None
        def authorize_backend():
            nonlocal layout
            if not requested["off_field"] or layout is not None:
                return True
            if not time_available():
                return False
            budget = {"continue_probe": time_available} if move_probe else {}
            with scan.measure("layout"):
                current = task._vision.read_backend_layout(task.off_field_area, frame_pair=pair,
                                                           remember=False, **budget)
            if not time_available():
                return False
            if (not task._layout_valid or not current.valid or not current.geometry_valid
                    or current.changed or not backend_positions_match(task.off_field_area, current.positions)
                    or set(current.protected_slots) != set(task._backend_support_slots)
                    or set(current.unknown_protected_slots) != set(task._backend_unknown_slots)
                    or set(current.ordinary_slots) != set(task._backend_ordinary_slots)):
                scan.reason = "transaction_layout_unconfirmed"
                return False
            layout = current
            return True

        observations = scan.read(task, None, requested, require_stability=True,
                                 authorize_backend=authorize_backend, structural_slots=structural_slots,
                                 board_controls_confirmed=use_move_controls)
        if observations is None:
            if scan.reason != "move_probe_time_limit":
                time_available()
            return {}
        for (area, index), before in (prior_slots or {}).items():
            observed = observations[area].get(index)
            if (observed is not None and observation_identity(observed) == observation_identity(before)
                    and (before.stars is None or observed.stars == before.stars)):
                # 只有原有逐槽读取可以确认移动未生效，拖动前的外观稳定也可能只是动画尚未开始。
                observations[area].pop(index)
        if not any(observations.values()):
            scan.reason = "no_stable_transaction_slots"
            time_available()
            return {}
        if not use_move_controls:
            # 库存读取及移动控件未经校准的视口尺寸，均保留原前景读取方式。
            first, second = pair
            identical = first.mode == second.mode and first.tobytes() == second.tobytes()
            for frame in (first,) if identical else pair:
                if not time_available():
                    return {}
                with scan.measure("preparation"):
                    if (not _clean_board_frame(task, demo, frame)
                            or any(task._locate_page_template(template, frame) is not None for template in (
                                IMG.ENSURE, CWIMG.WITHDRAW_AND_SETTLE, CWIMG.CANNOT_BE_FIELDED))):
                        scan.reason = "board_foreground_unconfirmed"
                        return {}
                if not time_available():
                    return {}
            foreground_basis = "preparation_page_classifier"
        if not authorize_backend():
            if scan.reason != "move_probe_time_limit":
                time_available()
            return {}
        if (context != _transaction_context(task, demo, requested)
                or _transaction_blocker(task, allowed_pending)):
            scan.reason = "transaction_context_changed"
            return {}
        accepted = {(area, index): observations[area][index] for area, index in endpoints
                    if index in observations[area]}
        return accepted
    except (ThreadStoppedError, InterruptedError):
        scan.reason = "interrupted"
        raise
    except Exception as error:
        task._check_stop()
        scan.reason = "transaction_board_" + type(error).__name__
        return {}
    finally:
        if scan.confirmed_frames or requested["off_field"]:
            task._vision._authenticated_backend_frame_pair = ()
        if scan.capture_attempts:
            task._vision._bench_item_frames = []
        elapsed_ms = round((monotonic() - scan.started) * 1000, 2)
        demo.emit("fullscreen_transaction_board", scope=scope, context=demo.comparison_context(task),
                  run_id=demo.collection_run(task), reason=scan.reason, capture_attempts=scan.capture_attempts,
                  reused_first=reused_first, rejected_endpoint=rejected_endpoint, foreground_basis=foreground_basis,
                  full_frames=scan.full_frames, applied=list(accepted),
                  fallback=[endpoint for endpoint in endpoints if endpoint not in accepted],
                  evidence=[dict(area=area, index=index, state=observation.state.value,
                                  name=getattr(observation.character, "name", None), stars=observation.stars)
                            for (area, index), observation in accepted.items()],
                  elapsed_ms=elapsed_ms, **{
                      phase + "_ms": round(seconds * 1000, 2) for phase, seconds in scan.phase_seconds.items()
                      if phase != "fallback"})


def publish_transaction_slot(task, area, observation, *, observed_at=None):
    task._observation_revision += 1
    reading = replace(observation, revision=task._observation_revision)
    if observed_at is None:
        task._record_slot_evidence(area, reading)
    else:
        task._record_slot_evidence(area, reading, observed_at=observed_at)
    task._set_observation(area, reading)
    return reading


def _plain_detail_frame(task, demo, frame):
    return (frame is not None and not demo.foreground(task, frame, shop=False)
            and all(task._locate_page_template(template, frame) is None
                    for template in (CWIMG.SYNTHESIS, CWIMG.WITHDRAW_AND_SETTLE, IMG.ENSURE, IMG.ENSURE2)))


def _same_board_card(frame, other, boxes):
    return (frame.size == other.size
            and image_distance(_crop(frame, boxes["portrait"]), _crop(other, boxes["portrait"])) <= .045
            and image_distance(_crop(frame, boxes["star"]), _crop(other, boxes["star"])) <= .018)


def _visible_stars(frame, boxes):
    import numpy as np
    from .feature_bank_demo import _star_shape

    return _star_shape(np.asarray(_crop(frame, boxes["star"]).convert("RGB")))[0]


@dataclass(frozen=True)
class CollectionBoardDetail:
    context: tuple
    before: object
    origin: object
    positions: tuple
    boxes: dict
    stars: int


def begin_collection_detail(task, demo, area, index, *, local_pair=None):
    from .feature_bank_demo import reference_boxes

    context = _collection_context(task, demo)
    if (area not in BOARD_AREAS or not all(context[:2])
            or any(getattr(task, flag, None) for flag in (
                "_pending_move", "_placement_pending", "_runtime_node_pending", "_form_change_pending",
                "_selection_event_pending", "_equipment_choice_pending", "_supply_unknown_pending"))):
        return None
    positions = _calibrated_positions(task, area, index)
    if not positions:
        return None
    boxes = reference_boxes(area, positions)[index]
    scan = getattr(task, "_fullscreen_board_fallback", None)
    shared = scan.collection_frames if scan is not None else None
    if shared is not None and shared[0] != context:
        return None
    if local_pair is None:
        first = task._capture_page_frame()
        if not _clean_board_frame(task, demo, first):
            return None
        # 完整扫描已经获得两张干净且相互独立的截图。
        if shared is None:
            task.operator.sleep(.10)
            before = task._capture_page_frame()
            if not _clean_board_frame(task, demo, before):
                return None
        else:
            before = first
    else:
        first, before = local_pair
        if not all(_clean_board_frame(task, demo, frame) for frame in local_pair):
            return None
    stable = shared[1] if shared is not None else (first, before)
    if (stable[0] is stable[1] or shared is not None and any(before is frame for frame in stable)
            or context != _collection_context(task, demo)):
        return None
    stars = _visible_stars(before, boxes)
    if stars is None or any(not _same_board_card(frame, before, boxes) or _visible_stars(frame, boxes) != stars
                            for frame in stable):
        return None
    return CollectionBoardDetail((*context, task._snapshot_revision), before, stable[-1], positions, boxes, stars)


def read_collection_panel(task, demo, capture, area, index, char, stars, *, panels=None):
    run_id = demo.collection_run(task)
    if (capture is None or char.is_npc or char.is_locked or char.is_hidden
            or (stars is not None and stars != capture.stars)
            or not (demo.collection.eligible(char.name, area, run_id)
                    or demo.collection.eligible_star(char.name, area, capture.stars, run_id))):
        return None
    frame = task._capture_page_frame() if panels is None else None
    if panels is None:
        result = task._read_backend_review_panel(frame, position=capture.positions[index])
        panels = ((frame, result),)
    if panels and len({id(frame) for frame, _ in panels}) == len(panels) and all(
           result is not None and (result[0].name, result[1]) == (char.name, capture.stars)
           and _plain_detail_frame(task, demo, frame)
           and frame is not capture.before and frame.size == capture.before.size
           and image_distance(_crop(frame, DETAIL_TITLE), _crop(capture.before, DETAIL_TITLE)) >= .055
           for frame, result in panels):
        return panels[-1][0]
    return None


def finish_collection_detail(task, demo, capture, area, index, observation, panel):
    if (capture.context != (*_collection_context(task, demo), task._snapshot_revision)
            or _calibrated_positions(task, area, index) != capture.positions):
        return
    # 详情关闭成功后，给面板从裁剪区域消失留出时间。
    task.operator.sleep(.10)
    after = task._capture_page_frame()
    if (after is capture.before or after is capture.origin or not _clean_board_frame(task, demo, after)
            or not _same_board_card(capture.before, after, capture.boxes)
            or _visible_stars(after, capture.boxes) != capture.stars
            or image_distance(_crop(after, DETAIL_TITLE), _crop(capture.before, DETAIL_TITLE)) > .035
            or capture.context != (*_collection_context(task, demo), task._snapshot_revision)):
        return
    demo.keep_collection_card(task, capture.origin, area, index, observation.character.name, capture.positions,
        source="board_before_character_detail",
        evidence={"identity": observation.evidence, "stars": "detail_and_stable_visible_stars",
                  "portrait": "two_clean_frames_linked_to_before_after_detail"}, stars=capture.stars,
        proof_images={"detail_panel": panel})


def collect_verified_slot_detail(task, demo, area, index, observation):
    """常规操作使槽位稳定之后，再尝试补采缺失项目。"""
    context = _collection_context(task, demo)
    character, stars = observation.character, observation.stars
    if (not all(context[:2]) or observation.state != SlotState.KNOWN
            or character is None or character.is_npc or character.is_locked or character.is_hidden
            or type(stars) is not int or not 1 <= stars <= 3
            or task._observations[area][index] is not observation or task._slot_needs_scan(area, index)
            or task._coin_shop_open is not False or not _calibrated_positions(task, area, index)
            or any(getattr(task, flag, None) for flag in (
                "_pending_move", "_placement_pending", "_purchase_pending_names", "_runtime_node_pending",
                "_form_change_pending", "_selection_event_pending", "_equipment_choice_pending",
                "_supply_unknown_pending", "_season_event_receipt", "_pending_battle_id",
                "_fullscreen_detail_pending", "_protagonist_inspection_deadline",
            ))):
        return
    deadline = getattr(task, "_preparation_deadline", None)
    if deadline is not None and deadline - monotonic() < 5:
        return
    state = getattr(task, "_collection_detail_retries", None)
    if state is None or state[0] != context[:2]:
        state = task._collection_detail_retries = (context[:2], set())
    attempted = state[1]
    key = area, character.name, stars
    if key in attempted or len(attempted) >= 2:
        return
    if not (demo.collection.eligible(character.name, area, context[0])
            or demo.collection.eligible_star(character.name, area, stars, context[0])):
        return
    attempted.add(key)
    capture = begin_collection_detail(task, demo, area, index)
    if (capture is None or capture.stars != stars
            or deadline is not None and monotonic() >= deadline
            or task._observations[area][index] is not observation or task._slot_needs_scan(area, index)):
        return
    position = capture.positions[index]
    panel = closing_frame = None
    closed = False
    try:
        if task._open_character_detail(position):
            first = task._capture_page_frame()
            first_result = task._read_backend_review_panel(first, position=position)
            task.operator.sleep(.15)
            closing_frame = task._capture_page_frame()
            result = task._read_backend_review_panel(closing_frame, position=position)
            panel = read_collection_panel(task, demo, capture, area, index, character, stars,
                                          panels=((first, first_result), (closing_frame, result)))
    finally:
        if closing_frame is None:
            closing_frame = task._capture_page_frame()
        if _collection_context(task, demo) == context and _plain_detail_frame(task, demo, closing_frame):
            closed = task._close_character_detail()
    if closed and panel is not None and task._observations[area][index] is observation:
        finish_collection_detail(task, demo, capture, area, index, observation, panel)


class DetailRead:
    """一次物理打开详情的耗时，与周边的身份识别分别计时。"""

    def __init__(self, area, index):
        self.area = area
        self.index = index
        self.started = None
        self.sent = None

    def open(self, source, action, *args, **kwargs):
        self.source = source
        self.started = monotonic()
        try:
            result = action(*args, **kwargs)
            self.sent = bool(result)
            return result
        finally:
            self.input_ms = round((monotonic() - self.started) * 1000, 2)

    def finish(self, task, observation, *, scope):
        if self.started is None:
            return
        row = dict(area=self.area, index=self.index, source=self.source, scope=scope,
                   input_sent=self.sent, input_ms=self.input_ms,
                   elapsed_ms=round((monotonic() - self.started) * 1000, 2),
                   state=observation.state.value if observation is not None else None,
                   name=getattr(getattr(observation, "character", None), "name", None),
                   stars=getattr(observation, "stars", None), evidence=getattr(observation, "evidence", None))
        scan = getattr(task, "_fullscreen_board_fallback", None)
        if scan is not None:
            scan.detail_reads.append(row)
        else:
            demo = task._feature_demo
            demo.emit("fullscreen_detail_read", context=demo.comparison_context(task),
                      run_id=demo.collection_run(task), **row)


def measure_detail_open(task, position, source, action, *args, **kwargs):
    if not task._using_fullscreen_demo():
        return action(*args, **kwargs)
    active = getattr(task, "_fullscreen_slot_detail", None)
    if active is not None:
        return active.open(source, action, *args, **kwargs)
    # 装备、采集和费用核对也可能在阵容读取之外打开详情。此处仅计其输入时间，姓名不能从上一轮扫描推断。
    area, index = next(((area, i) for area in BOARD_AREAS
                        for i, point in enumerate(getattr(task, area + "_area", ()))
                        if point == position), (None, None))
    auxiliary = DetailRead(area, index)
    try:
        return auxiliary.open(source, action, *args, **kwargs)
    finally:
        auxiliary.finish(task, None, scope="input_only")


class BoardScan:
    def __init__(self, demo):
        self.demo = demo
        self.started = monotonic()
        self.confirmed_frames = ()
        self.capture_attempts = 0
        self.phase_seconds = dict(preparation=0., layout=0., capture=0., feature=0., slot_evidence=0., fallback=0.)
        self.full_frames = 0
        self.rescans = 0
        self.detail_attempts = 0
        self.detail_fallback = 0
        self.detail_reads = []
        self.portrait_applied = []
        self.applied = {}
        self.fallback = {}
        self.reason = "page_not_confirmed"
        self.identity_misses = []
        self.identity_miss_frame = None
        self.collection_frames = None

    @contextmanager
    def measure(self, phase):
        started = monotonic()
        try:
            yield
        finally:
            self.phase_seconds[phase] += monotonic() - started

    def emit(self, task):
        elapsed = monotonic() - self.started
        phases = self.phase_seconds.copy()
        # 整备检查获取共用帧对。两次截图只计一次独立开销，与等待和验证耗时分别记录。
        phases["preparation"] -= phases["capture"]
        phases["other"] = max(0., elapsed - sum(phases.values()))
        durations = {phase + "_ms": round(seconds * 1000, 2) for phase, seconds in phases.items()}
        self.demo.emit("fullscreen_board_scan", context=self.demo.comparison_context(task),
            run_id=self.demo.collection_run(task), detail_reads=self.detail_reads,
            portrait_applied=self.portrait_applied,
            reason=self.reason, full_frames=self.full_frames, rescans=self.rescans,
            capture_attempts=self.capture_attempts, detail_attempts=self.detail_attempts,
            detail_fallback=self.detail_fallback, applied=self.applied, fallback=self.fallback,
            skipped_slots=sum(map(len, self.applied.values())),
            skip_batch=self.reason == "observed" and bool(self.applied) and not any(self.fallback.values()),
            elapsed_ms=round(elapsed * 1000, 2), **durations)
        for area, positions, slot in self.identity_misses:
            if slot.position in self.fallback.get(area, ()):
                self.demo.capture_identity_miss(task, self.identity_miss_frame, area, positions,
                                                slot, stage="board_fallback")
        self.identity_miss_frame = None

    @staticmethod
    def _has_identity(slot):
        return (slot.name is not None and slot.identity_evidence == "portrait"
                and not (slot.score < .84 or slot.margin < .15))

    @staticmethod
    def _character(task, area, slot, *, face_confirmed=False):
        if (slot.name in (None, Characters.Aeon_Aha.name)
                or not (face_confirmed or BoardScan._has_identity(slot))
                or type(slot.stars) is not int or not 1 <= slot.stars <= 3
                or slot.visible_star_count != slot.stars or slot.star_score < .64):
            return None
        char = task._lookup_known_character(slot.name)
        if (char is None or char.name != slot.name or char.is_npc or char.is_locked
                or getattr(char, "is_hidden", False)):
            return None
        # 过去看到的道具或挂锁需要用各自的新证据重新确认。
        if area == "in_hand" and task._observations[area][slot.position].state in (
                SlotState.ITEM, SlotState.LOCKED):
            return None
        return SlotObservation(slot.position, SlotState.KNOWN, char, True, PORTRAIT_EVIDENCE,
                               stars=slot.stars)

    @staticmethod
    def _face_pair(bank, first, second, area, old, new, boxes):
        if (area not in ("on_field", "off_field") or first is second or old is None or not new.name
                or old.name != new.name or old.stars is None or old.stars != new.stars
                or old.identity_evidence != "portrait" or new.identity_evidence != "portrait"
                or not all(row.score >= .75 and row.margin >= .15 for row in (old, new))
                or min(old.score, new.score) >= .84
                or old.visible_star_count != old.stars or old.star_score < .64
                or new.visible_star_count != new.stars or new.star_score < .64):
            return False
        match = getattr(bank, "field_face_matches", None)
        return (match is not None and _same_board_card(first, second, boxes)
                and match(first.crop(old.box), area, old.name)
                and match(second.crop(new.box), area, new.name))

    @staticmethod
    def _beam_character(task, bank, area, frames, old, new, boxes):
        match = getattr(bank, "field_beam_face_matches", None)
        if area != "on_field" or match is None or old is None or frames[0] is frames[1]:
            return None
        expected = new.portrait_candidate
        if (not expected or expected == Characters.Aeon_Aha.name
                or not all(row.portrait_candidate == expected and row.name in (None, expected)
                           and row.score >= .70 and row.margin >= .25 for row in (old, new))):
            return None
        from .board_light_effects import board_beam
        from .feature_bank_demo import _star_shape
        import numpy as np

        beams = tuple(board_beam(frame, boxes["portrait"]) for frame in frames)
        if any(beam is None for beam in beams):
            return None
        # 光束允许触及裁图边缘，但不能遮挡可能出现独立星标中心的区域。
        star_box = boxes["star"]
        if any(beam.mask(star_box)[8:22, 12:61].any() for beam in beams):
            return None
        star_crops = tuple(frame.crop(star_box).convert("RGB") for frame in frames)
        star_reads = tuple(_star_shape(np.asarray(crop)) for crop in star_crops)
        (first_stars, first_score), (stars, star_score) = star_reads
        if (stars is None or first_stars != stars or stars not in bank.labels(area, "star")
                or min(first_score, star_score) < .64 or image_distance(*star_crops) > .018
                or any(row.stars not in (None, stars) for row in (old, new))):
            return None
        portrait_box = boxes["portrait"]
        portraits = tuple(frame.crop(portrait_box).convert("RGB") for frame in frames)
        masks = tuple(beam.mask(portrait_box) for beam in beams)
        visible = ~(masks[0] | masks[1])
        if visible.mean() < .60:
            return None
        first, second = (np.asarray(crop, dtype=np.int16) for crop in portraits)
        if (np.abs(first[visible] - second[visible]).mean() / 255 > .045
                or not all(match(portrait, expected, mask) for portrait, mask in zip(portraits, masks))):
            return None
        confirmed = replace(new, name=expected, stars=stars, visible_star_count=stars,
                            star_score=min(first_score, star_score))
        return BoardScan._character(task, area, confirmed, face_confirmed=True)

    @staticmethod
    def _projected_rear_character(task, bank, first, second, pixels, old, new, boxes):
        from .feature_bank_demo import _normalized_frame
        import numpy as np

        read = getattr(bank, "projected_rear_read", None)
        expected = getattr(new, "portrait_candidate", None)
        if (read is None or first is second or old is None or not expected
                or expected == Characters.Aeon_Aha.name
                or not all(row.portrait_candidate == expected and row.name in (None, expected)
                           and row.score >= .70 and row.margin >= .15 for row in (old, new))):
            return None
        first_pixels = _normalized_frame(first)
        if np.array_equal(first_pixels, pixels):
            return None
        first_read = read(first_pixels, boxes, expected)
        if first_read is None:
            return None
        second_read = read(pixels, boxes, expected)
        if (second_read is None or first_read.stars != second_read.stars
                or any(row.stars not in (None, second_read.stars) for row in (old, new))):
            return None
        for field, limit in (("face", .045), ("star_strip", .018)):
            before, after = getattr(first_read, field), getattr(second_read, field)
            if np.abs(before.astype(np.int16) - after).mean() / 255 > limit:
                return None
        confirmed = replace(new, name=expected, stars=second_read.stars, visible_star_count=second_read.stars,
                            star_score=min(first_read.star_score, second_read.star_score))
        return BoardScan._character(task, "off_field", confirmed, face_confirmed=True)

    @staticmethod
    def _stable_slot(first, second, second_pixels, slot, star_box):
        # 重新数小星条中的星标。加一颗星带来的像素变化可能太少，头像平均距离未必能检测到合成。
        from .feature_bank_demo import _star_shape_count

        if first.size != second.size or second_pixels is None:
            return False
        stars, _ = _star_shape_count(second_pixels, star_box)
        return (stars == slot.stars
                and image_distance(first.crop(slot.box), second.crop(slot.box)) <= .08)

    @staticmethod
    def _aha_base_character(task, area, position, boxes, frames, old, slot):
        if area not in {"on_field", "in_hand"} or old is None or frames[0] is frames[1]:
            return None
        name = Characters.Aeon_Aha.name
        if (not all(read.name == name and read.identity_evidence == "portrait"
                    and read.score >= .75 and read.margin >= .20 for read in (old, slot))
                or (area == "in_hand" and task._observations[area][slot.position].state in (
                    SlotState.ITEM, SlotState.LOCKED))
                or not _same_board_card(*frames, boxes)
                or not all(has_aha_phantasmoon_marker(frame, position) for frame in frames)):
            return None
        char = task._lookup_known_character(name)
        if (char is None or char.name != name or char.is_npc or char.is_locked or getattr(char, "is_hidden", False)):
            return None
        # 此形态显示幻月标记计数，普通星级读取不适用。
        return SlotObservation(slot.position, SlotState.KNOWN, char, True, PORTRAIT_EVIDENCE, stars=1)

    def read(self, task, layout, requested, *, require_stability=False,
             authorize_backend=None, structural_slots=None, board_controls_confirmed=False):
        from .feature_bank_demo import FeatureBank, _normalized_frame, reference_boxes

        if self.demo._bank_failed:
            self.reason = "matcher_unavailable"
            return None
        if self.demo._bank is None:
            self.demo._bank = FeatureBank()
        bank = self.demo._bank
        frame_pair = self.confirmed_frames
        first, second = frame_pair
        self.confirmed_frames = ()
        if getattr(self.demo, "collection", None) is not None:
            self.collection_frames = (_collection_context(task, self.demo), frame_pair)
        positions = {area: tuple(getattr(task, area + "_area")) for area in BOARD_AREAS}
        permitted = {area: requested[area] & set(range(len(points))) for area, points in positions.items()}
        if layout is not None:
            permitted["off_field"].intersection_update(layout.ordinary_slots)
        positions_by_area = {area: {index: positions[area][index] for index in permitted[area]}
                             for area in BOARD_AREAS}
        results = {area: {} for area in BOARD_AREAS}
        geometry = {"board_controls_confirmed": True} if board_controls_confirmed else {}
        with self.measure("feature"):
            self.full_frames += 1
            first_predictions = bank.predict_board(first, positions=positions, indices=permitted,
                                                   stop_check=task._check_stop, **geometry)
        if first_predictions is None:
            self.reason = "geometry_unconfirmed"
            return None

        with self.measure("feature"):
            second_pixels = _normalized_frame(second)
            unresolved = {area: {} for area in BOARD_AREAS}
            for area in BOARD_AREAS:
                boxes = reference_boxes(area, positions[area])
                for slot in first_predictions[area]:
                    task._check_stop()
                    char = self._character(task, area, slot)
                    fields = boxes[slot.position]
                    if (char and self._stable_slot(first, second, second_pixels, slot, fields["star"])
                            and (not require_stability or _same_board_card(first, second, fields))):
                        results[area][slot.position] = char
                    else:
                        unresolved[area][slot.position] = slot
        needed = {area: set(positions_by_area[area]) - results[area].keys() for area in BOARD_AREAS}
        if not any(needed.values()):
            self.reason = "observed"
            return results

        with self.measure("feature"):
            self.full_frames += 1
            self.rescans += 1
            second_predictions = bank.predict_board(second_pixels, positions=positions, indices=needed,
                                                    stop_check=task._check_stop, **geometry)
        if second_predictions is None:
            self.reason = "rescan_geometry_unconfirmed"
            return None
        disputed = {area: set() for area in BOARD_AREAS}
        for area in BOARD_AREAS:
            boxes = reference_boxes(area, positions[area])
            for slot in second_predictions[area]:
                old = unresolved[area].get(slot.position)
                if slot.name == Characters.Aeon_Aha.name and not require_stability:
                    aha = self._aha_base_character(task, area, positions[area][slot.position],
                                                   boxes[slot.position], frame_pair, old, slot)
                    if aha is not None:
                        results[area][slot.position] = aha
                        continue
                if (slot.name == Characters.Aeon_Aha.name
                        or old is not None and old.name == Characters.Aeon_Aha.name
                        or old is not None and old.name is not None and slot.name is not None and (
                            old.name != slot.name or (old.stars and slot.stars and old.stars != slot.stars))):
                    disputed[area].add(slot.position)
                    continue
                if self._face_pair(bank, first, second, area, old, slot, boxes[slot.position]):
                    char = self._character(task, area, slot, face_confirmed=True)
                    if char is not None:
                        results[area][slot.position] = char
                        continue
                if require_stability:
                    # 单张头像帧不能授权交易。有争议的头像保持未知，不能改判为空槽。
                    if self._has_identity(slot) or old is not None and self._has_identity(old):
                        disputed[area].add(slot.position)
                    continue
                with self.measure("feature"):
                    char = self._beam_character(task, bank, area, frame_pair, old, slot, boxes[slot.position])
                    if char is None:
                        char = self._character(task, area, slot)
                    if (char is None and area == "off_field" and layout is not None
                            and layout.valid and getattr(layout, "geometry_valid", False)):
                        char = self._projected_rear_character(task, bank, first, second, second_pixels,
                                                              old, slot, boxes[slot.position])
                if char is not None:
                    results[area][slot.position] = char
                elif not self._has_identity(slot):
                    self.identity_misses.append((area, positions[area], slot))

        for area in BOARD_AREAS:
            remaining = {index: positions_by_area[area][index] for index in
                         needed[area] - results[area].keys() - disputed[area]
                         if structural_slots is None or (area, index) in structural_slots}
            if not remaining:
                continue
            if area == "off_field" and authorize_backend is not None and not authorize_backend():
                return None
            source = frame_pair.__getitem__
            kwargs = {"backend_frame_pair": frame_pair} if area == "off_field" else {}
            if area == "on_field" and not require_stability and first is not second:
                kwargs["allow_front_beam"] = True
            with self.measure("slot_evidence"):
                empty = task._vision.read_empty_slots(area, remaining, frame_source=source, **kwargs)
            for index in remaining:
                if empty.get(index) is True:
                    results[area][index] = SlotObservation(index, SlotState.EMPTY, occupied=False,
                                                           evidence="two_empty_frames")
            if area != "in_hand":
                continue
            remaining = {index: position for index, position in remaining.items()
                         if index not in results[area]}
            with self.measure("slot_evidence"):
                locked = task._vision.read_locked_bench_slots(remaining, frame_source=source)
            for index in locked:
                results[area][index] = SlotObservation(index, SlotState.LOCKED, occupied=False,
                                                       evidence="two_locked_frames")
            item_positions = {index: position for index, position in remaining.items()
                              if index not in results[area]}
            if item_positions:
                with self.measure("slot_evidence"):
                    items = stable_bench_items(detect_bench_items(first, item_positions),
                                               detect_bench_items(second, item_positions))
                for index, item in items.items():
                    results[area][index] = SlotObservation(index, SlotState.ITEM, occupied=True,
                        evidence=BENCH_ITEM_EVIDENCE, item_kind=item.kind)
        if self.identity_misses:
            self.identity_miss_frame = second
        self.reason = "observed"
        return results

    def apply(self, task, observations, requested, observed_at):
        for area in BOARD_AREAS:
            accepted = requested[area] & observations[area].keys()
            self.applied[area] = sorted(accepted)
            self.fallback[area] = sorted(requested[area] - accepted)
            for index in sorted(accepted):
                task._observation_revision += 1
                observation = replace(observations[area][index], revision=task._observation_revision)
                task._record_slot_evidence(area, observation, observed_at=observed_at)
                task._set_observation(area, observation)
                if observation.evidence == PORTRAIT_EVIDENCE:
                    self.portrait_applied.append(dict(area=area, index=index, name=observation.character.name,
                                                      stars=observation.stars))
                if (self.collection_frames is not None and observation.evidence == PORTRAIT_EVIDENCE
                        and observation.character.name != Characters.Aeon_Aha.name):
                    task._observe_collection_evidence(self._collect_feature_observation, task, area, index, observation)

    def _collect_feature_observation(self, task, area, index, observation):
        from .feature_bank_demo import reference_boxes

        name = observation.character.name
        context, (first, second) = self.collection_frames
        if (context != _collection_context(task, self.demo) or not all(context[:2])
                or not (self.demo.collection.eligible(name, area, context[0])
                        or self.demo.collection.eligible_star(name, area, observation.stars, context[0]))):
            return
        positions = _calibrated_positions(task, area, index)
        if not positions:
            return
        boxes = reference_boxes(area, positions)[index]
        if (first is not second and _same_board_card(first, second, boxes)
                and _visible_stars(first, boxes) == _visible_stars(second, boxes) == observation.stars):
            self.demo.keep_collection_card(task, second, area, index, name, positions,
                source="fullscreen_board_features",
                evidence={"identity": PORTRAIT_EVIDENCE, "stars": "two_clean_frames"}, stars=observation.stars)
