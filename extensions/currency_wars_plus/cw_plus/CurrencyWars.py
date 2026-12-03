import enum
import hashlib
import sys
from pathlib import Path
from dataclasses import dataclass, field, replace
import json
import re
import time
import uuid
from contextlib import contextmanager, nullcontext
from collections.abc import Callable
from typing import Any

from loguru import logger

from SRACore.operators.model import Box
from SRACore.task import Executable
from SRACore.util.errors import ErrorCode, SRAError, ThreadStoppedError
from .characters import Character, Characters, Positioning
from tasks.img import IMG, DUIMG
from .images import CWIMG
from .season_pages import SeasonPageMixin, normalized_label
from .season_common import SEASON_EVENT_NAMES, bind_special_events
from .protagonist_selection import (
    DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK, parse_protagonist_priority, guard_protagonist_startup,
)
from .ocr_geometry import merge_character_name_rows, detail_name_rows
from .season_rules import validate_strategy_season, is_final_round, VERIFIED_EXPERIENCE_REQUIREMENTS
from .unicode_templates import load_template, load_match_template, template_cache_key, locate_first
from .paths import CALIBRATION_ROOT, RESOURCE_ROOT, default_data_dir, resolve_strategy_path
from .logic import (
    SlotState, SlotObservation, ShopState, ActionResult, SellResult, ShoppingResult,
    parse_character_name, permits_store_feature_name, scan_store_cards, scan_store_slot,
    store_slot_review_bounds, validate_main_c_config,
    parse_shop_level, ShopObservation,
)

from .formation import (
    validate_formation_config, select_formation_stage, formation_change_allowed,
    plan_formation_move, confirmed_trait_counts, stage_upgrade_allowed,
    UNRELIABLE_EVIDENCE,
    evaluate_role_requirements, role_purchase_targets, role_protected_names,
    resolve_effective_targets, plan_formation_sequence, validate_formation_sequence,
    _placement_areas,
)
from .vision import (
    CurrencyWarsVision, has_aha_phantasmoon_marker, image_distance,
    deployment_timer_slots, protagonist_aura_guide_highlight,
    RESULT_HEALTH_ROI, FINAL_HEALTH_ROI, FOCUSED_LEVEL_ROI,
    TERMINAL_STATES, TERMINAL_STATE_ORDER,
)
from .preparation import (
    MoveStatus, MoveResult, PreparationResult, Readiness, classify_move,
    observation_identity, validate_preparation_budget, recovery_signature,
)
from .layout import (LayoutObservation, validate_backend_layout,
    backend_rectangle_candidates, revalidate_backend_layout, layout_diagnostics,
    backend_positions_match)
from .bench_full import FullBenchObservation, observe_full_bench
from .bench_items import BENCH_ITEM_KIND, BENCH_ITEM_EVIDENCE
from .session import GAME_VERSION, SEASON_ID, SessionStore, _association_issue, pending_garden_confirmation
from .runtime_rebuild import (RuntimeFlowFailure, capture_runtime_recovery,
                             restore_runtime_recovery)
from .preparation_recovery import PreparationRecoveryMixin
from .final_round_shop import FinalRoundShopMixin, FinalShopState, shopping_closed_event
from .shop_overlay import (
    SHOP_PROBABILITY_TITLE_ROI, detect_shop_probability_overlay, observe_shop_probability_panel,
    shop_character_detail_present,
)
from .equipment_choice import (
    EQUIPMENT_CHOICE_TITLE_ROI, EquipmentChoiceObservation, equipment_choice_geometry,
    detect_equipment_choice, same_equipment_choice,
)
from .investment_node import (InvestmentNodeStalled, RECEIPT_PREFIX as INVESTMENT_RECEIPT_PREFIX,
    active_receipt as active_investment_receipt, checkpoint_receipt as checkpoint_investment_receipt,
    receipt_summary as investment_receipt_summary, finish_investment_departure, run_investment,
    startup_preparation_pair as investment_startup_preparation_pair)
from .encounter_node import observe_pending_encounter, run_encounter
from .supply_choice import (
    SupplyUnconfirmed, detect_unknown_supply_choice, same_unknown_supply_choice, supply_geometry_supported,
    unknown_supply_modal_visible,
)
from .economy import (
    parse_economy_config, select_economy_stage, next_economy_action, can_afford_purchase,
    evaluate_all_in_policy, next_final_round_action, plan_experience_presses, confirmed_experience_presses,
)
from .policy import (
    parse_preparation_round, parse_experience_progress, parse_experience_cap,
    parse_opening_policy_config,
)
from .equipment_policy import parse_equipment_config, allowed_order
from .shopping_batch import ShoppingBatch
from .collection_operations import collection_plan, collection_preparation, priority_role_rank
from .shop_stall_recovery import (purchase_noop_evidence, prepare_stalled_shop_rebuild,
    reliable_balance, shop_positions, shop_signature, capture_purchase_noop_state, resolve_page_purchase_noop,
    PurchaseConfirmationRequired, PurchaseRosterConfirmationRequired, purchase_diagnostic,
    purchase_inventory_signature, purchase_slot_replenished)
from .post_battle_route import (TERMINAL_TEMPLATES, confirmed_route,
    page_id as post_battle_page_id, probe as probe_post_battle_route, same_pair, trace_encounter)
from .reward_fast import (parse_reward_fast_rounds, is_reward_fast_round,
    reward_fast_cached_demand, RewardPurchaseEvidence)
from .coins import (
    coin_roi_evidence, coin_recovery_roi, select_coin_read, choose_coin_read, validate_coin_change,
    select_action_cost, EXPERIENCE_COST_ROI, REFRESH_COST_ROI, ground_coin_rows,
)
from .feature_demo_runtime import FEATURE_PRICE_PROOF, PRICE_PROOF, FeatureDemoRuntime
from .fullscreen_board import BOARD_AREAS, PORTRAIT_EVIDENCE, BoardScan, enabled as fullscreen_board_enabled
from .fullscreen_board import (DetailRead, begin_collection_detail, collect_verified_slot_detail,
                               finish_collection_detail, measure_detail_open, read_collection_panel,
                               publish_transaction_slot, read_transaction_slots, transaction_enabled)
from .fullscreen_shop import (SHOP_INPUT_WITHHELD_PREFIX, FullscreenShopOffer, ShopActionCheck, ShopReadMetrics,
                              character_only_shop,
                              collect_natural_shop_before_close,
                              collect_shop_cards, collection_shop_context,
                              confirm_fullscreen_purchase, confirm_fullscreen_shop_action,
                              external_shop_vacancy_allowed,
                              observe_visual_shop_items,
                              read_fullscreen_shop, read_missing_shop_card_prices,
                              read_missing_shop_item_prices, reload_external_shop_inventory,
                              review_character_only_shop, review_external_shop_vacancy,
                              same_ignored_shop_items, shop_layout_matches)


class Difficulty(enum.IntEnum):
    """难度模式枚举"""
    LOWEST = 0
    HIGHEST = 1
    CURRENT = 2


class CurrencyWarsPage(enum.IntEnum):
    """货币战争页面枚举"""
    START = 1
    PREPARATION = 2
    BOSS_PREVIEW = 3
    RECOVERY = 4
    INVESTMENT_RECOVERY = 5
    CHARACTER_DETAIL = 6
    UNKNOWN = -1


class StageName(enum.StrEnum):
    """关卡阶段名称枚举"""
    REPLENISH_STAGE = '补给阶段'
    ENCOUNTER_NODE = '遭遇节点'
    FOLD = '无'
    SELECT_INVEST_STRATEGY = '选择投资策略'
    CLICK_BLANK = '点击空白处关闭'
    GAME_OVER = '游戏结束'
    MAIN_MENU = '主界面'


@dataclass
class _StageNavigationBudget:
    """页面识别和动作分派共用同一个固定的连续页面上限。"""
    deadline: float
    chain_deadline: float
    allocated: set[tuple] = field(default_factory=set)

    def grant_once(self, phase, seconds):
        if phase not in self.allocated:
            self.allocated.add(phase)
            self.deadline = min(self.chain_deadline, time.monotonic() + seconds)


@dataclass(frozen=True)
class _ShopCloseReceipt:
    attempts: int
    sent_at: float


@dataclass(frozen=True)
class _CrystalBoardHandoff:
    cycle: int
    frame: Any
    confirmed_at: float
    fold: Box | None = None


@dataclass(frozen=True)
class _ReviewedShopObservation(ShopObservation):
    context: tuple = ()
    retried: bool = False
    external_vacancies: frozenset[int] = frozenset()
    empty_slots: frozenset[int] = frozenset()


class CurrencyWars(FinalRoundShopMixin, PreparationRecoveryMixin, SeasonPageMixin, Executable):
    # 这些限制适用于页面切换，不适用于购物或布阵动作。
    FLOW_REVISION = "plusv2.01"
    PAGE_LOCATE_TIMEOUT = 45
    PAGE_LOCATE_CONFIRM_GRACE = 15
    WINDOW_READY_TIMEOUT = 30
    ENTRY_TRANSITION_TIMEOUT = 30
    STAGE_TRANSITION_TIMEOUT = 60
    BATTLE_BUTTON_TIMEOUT = 15
    PREPARATION_GRACE_SECONDS = 45
    PREPARATION_CONFIRM_SECONDS = 3
    REWARD_TRANSITION_TIMEOUT = 120
    EVENT_TRANSITION_TIMEOUT = 15
    SEASON_DIALOG_TIMEOUT = 300  # 选项、提交和退场共用，仍受外层导航截止时间限制。
    SHOP_STATE_TIMEOUT = 30
    SHOP_CLOSE_ATTEMPTS = 3
    CRYSTAL_FOLD_HANDOFF_SECONDS = 12
    CRYSTAL_PRECLOSE_FRAME_SECONDS = 3
    STAGE_SETTLE_SECONDS = 3
    BATTLE_TIMEOUT = 600
    BATTLE_MAX_WAIT_SECONDS = 3600  # 已确认战斗可延长等待；同一战斗及恢复共享总上限。
    REWARD_BACKEND_RECHECK_ATTEMPTS = 2  # 同一准备期跨恢复/串行交接共用，不重复全读。
    FLOW_RECOVERY_ATTEMPTS = 2
    FLOW_RECOVERY_STEPS = 12
    FLOW_RECOVERY_SECONDS = 90
    AUTO_RESUME_DELAYS = (10, 30, 60)  # 同一处无进展故障的额外续跑轮次。
    STARTUP_RECOVERY_ATTEMPTS = 5  # 两次立即尝试，加三次延迟续试。
    STARTUP_RECOVERY_SECONDS = 300  # 同一启动的准备页认证共享无进展上限。
    DIFFICULTY_SELECTION_TIMEOUT = 60
    DIFFICULTY_MAX_CLICKS = 40
    STRATEGY_APPLIED_IMAGE = str(RESOURCE_ROOT / "cancel_apply.png")
    SHOP_REFRESH_COST = 2  # 按用户要求恢复 S1 默认预算；可靠实际费用优先。
    FINAL_ROUND_REFRESH_LIMIT = 80  # 包含免费刷新和同回合恢复。

    SHOP_EXPERIENCE_COST = 4  # 按用户要求恢复 S1 默认预算；可靠实际费用优先。

    def __init__(self, operator, runtimes, *, data_dir=None, fullscreen=False, diagnostics_enabled=False):
        super().__init__(operator)
        # 扩展存档和诊断使用独立目录，避免与原版任务互相覆盖。
        self._data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self._fullscreen_transaction_board = fullscreen
        self._feature_demo = FeatureDemoRuntime.from_environment(
            self._data_dir, logger.warning, fullscreen=fullscreen, diagnostics_enabled=diagnostics_enabled)
        self.runtimes = runtimes
        self.special_events: dict[str, tuple[str, Callable[[], bool]]] = bind_special_events(self)
        self._season_event_receipt = None
        self._protagonist_modal_templates = (CWIMG.WITHDRAW_AND_SETTLE,
            CWIMG.EQUIPMENT_TRACKING_TITLE, CWIMG.SELECT_SIMPLE_EQUIPMENT)
        self._protagonist_confirmation_templates = (IMG.ENSURE, IMG.ENSURE2)
        self.is_continue = False  # 是否是继续挑战
        self.is_game_over = False
        self.difficulty: int = Difficulty.LOWEST
        self.on_field_character: list[Character | None] = [None, None, None, None]  # 前台角色列表
        self.on_field_area: list[tuple[float, float]] = [
            (0.386, 0.365),
            (0.464, 0.365),
            (0.536, 0.365),
            (0.611, 0.365)
        ]
        self.off_field_character: list[Character | None] = [None, None, None, None, None, None]  # 后台角色列表
        self.off_field_area: list[tuple[float, float]] = [
            (0.3056, 0.620),
            (0.3806, 0.620),
            (0.4525, 0.620),
            (0.5264, 0.620),
            (0.6004, 0.620),
            (0.6738, 0.620)
        ]
        self.in_hand_character: list[Character | None] = [None, None, None, None, None, None, None, None,
                                                          None]  # 备战席角色列表
        self.in_hand_area: list[tuple[float, float]] = [
            (0.229, 0.844),
            (0.297, 0.844),
            (0.358, 0.844),
            (0.426, 0.844),
            (0.488, 0.844),
            (0.556, 0.844),
            (0.618, 0.844),
            (0.684, 0.844),
            (0.749, 0.844)
        ]  # 备战席区域
        self.store_area: list[tuple[float, float]] = [
            (0.25, 0.18),
            (0.40, 0.18),
            (0.55, 0.18),
            (0.68, 0.18),
            (0.80, 0.18)
        ]
        self.max_team_size = 3  # 最大队伍人数
        self.is_running = False
        self._startup_failed = False
        self._startup_observation_retryable = False
        self._observation_sample_times = {}
        self.min_coins = 40  # 最小金币数
        self.min_level = 7  # 商店等级
        self.mid_level = 7  # 商店等级
        self.strategy_characters: dict[str, int] = dict()  # 在攻略中的角色及其预期星级
        self.strategy_code = ""  # 当前使用的攻略代码
        self.strategy_special_events: dict[str, str] = dict()  # 攻略中的特殊事件处理
        self._protagonist_priority: tuple[str, ...] = ()
        self._protagonist_frontline_fallback = DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK
        self.is_overclock = False  # 超频博弈
        self.is_complex_invest_strategy_selection_enabled = False  # 是否启用复杂投资策略选择逻辑
        self._default_off_field_area = list(self.off_field_area)
        self.main_c = None
        self.main_c_search_level = 5
        self.main_c_search_min_coins = 0
        self.main_c_search_purchase_reserve_gold = 0
        self.main_c_first_fielded_confirmed = False
        self._observation_revision = 0
        self._observations = {
            area: [SlotObservation(i, SlotState.UNKNOWN) for i in range(len(getattr(self, area + "_area")))]
            for area in ("on_field", "off_field", "in_hand")
        }
        self._level_cache = None
        self._bench_full = False
        self._equipment_dirty = True
        self._equipment_checked = {}
        self._bench_full_failure_pending = False
        self._bench_full_sale_receipt = None
        self._equipment_resource_revision = 0
        self._equipment_attempts = {}
        self._equipment_choice_pending = None
        self._supply_fallback_allowed = False
        self._supply_unknown_choice = None
        self._supply_unknown_frame = None
        self._supply_selected_unknown = None
        self._supply_unknown_pending = None
        self._supply_raw_frame = None
        self._crystal_board_handoff = None
        self._crystal_preclose_capture = None
        self._last_scan_completed = {}
        self._purchase_pending_names = set()
        # 此集合只存真实交易收据。同名角色收到新输入时，在点击前撤销旧收据，即使点击失败也一样。
        self._confirmed_purchase_names = set()
        self._last_purchase_diagnostics = []
        self._last_store_frame = None
        self._purchase_frame_before = None
        self._runtime_diagnostics = None
        self._placement_pending = False
        self._startup_strategy_placement_dirty = False
        self.phase_seconds = {}
        self.formation_config = None
        self._effective_targets = None
        self._effective_targets_key = None
        self._preparation_assessment_cache = None
        self._terminal_route_screen = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        self._formation_plan_incomplete = False
        self._formation_successor_prefix_pending = False
        self.economy_config = None
        self.opening_policy_config = None
        self.reward_fast_rounds = ()
        self.manual_pause_config = None
        self._reward_fast_active = False
        self._reward_fast_page_ledger = None
        self._economy_stage_index = None
        self._economy_evidence_recheck_attempted = False
        self._economy_level_rechecked = False
        self._preparation_round = None
        self._round_read_attempts = 0
        self._all_in_decision = None
        self._all_in_budget = None
        self._confirmed_battle_count = 0
        self._confirmed_battle_lower_bound = 0
        self._pending_battle_id = None
        self._battle_entry_confirmed = False
        self._last_completed_battle_id = None
        self.equipment_interval_battles = None
        self.equipment_config = None
        self._equipment_others_checked = False
        self._equipment_battles_since_check = 0
        self._equipment_batch_running = False
        self._equipment_batch_attempts = 0
        self._equipment_metrics = dict(skipped=0, due=0, unconfirmed=0)
        self._shopping_active = False
        self._shopping_review_partial = False
        self._shop_visibility_revision = 0
        self._preparation_shop_counts = dict(purchases=0, attempts=0, refreshes=0, experiences=0)
        self.shopping_budget = {"actions": 60, "seconds": 90, "purchases": 60,
                                "refreshes": 60, "experiences": 60}
        self._strategy_path = None
        self._observed_prices = {}
        self._form_change_pending = {}
        self._dirty_slots = set()
        self._last_selection_sent = False
        self._selection_event_pending = None
        self._runtime_node_pending = None
        self._runtime_advance_pending = None
        self._invest_simple_equipment_pending = False
        self._last_shopping_result = None
        self._last_level_read = None
        self._population_confirmed_level = None
        self._last_coins_read = None
        self._coin_shop_open = None
        self._shop_close_receipt = None
        self._last_coin_observation = None
        self._coin_action_costs = {}
        self._purchase_before_copies = {}
        self.preparation_budget = validate_preparation_budget(None)
        self._snapshot_revision = 0
        self._layout_revision = 0
        self._layout_valid = False
        self._confirmed_layout_positions = ()
        self._backend_support_slots = {}
        self._backend_unknown_slots = set()
        self._backend_ordinary_slots = ()
        self._backend_identity_confirmed = False
        self._pending_move = None
        self._last_move_result = MoveResult(MoveStatus.REJECTED, "no_move_attempted")
        self._move_failures = {}
        self._fielding_rejections = set()
        self._timed_deployment_slots = frozenset()
        self._aura_guide_attempted = False
        self._last_preparation_result = None
        self._preparation_deadline = None
        self._preparation_rewards_collected = False
        self._preparation_shopping_complete = False
        self._startup_shopping_complete = False
        self._startup_battle_shopping = None
        self._final_shop_state = self._startup_final_shop_state = None
        self._preparation_departure_confirmed = False
        self._formation_deadline = None
        self._preparation_attempts = 0
        self._preparation_moves = 0
        self._preparation_recoveries = 0
        self._field_observed_at = None
        # 只接纳真实完整观测；缓存复用和逻辑赋值不能延长有效期。
        self._slot_evidence = {}
        self._backend_layout_observed_at = None
        self._recovery_backend_reuse = None
        self._reward_backend_recheck = None
        self._experience_input_revision = 0
        self._bench_observed_at = None
        self._bench_dirty = True
        self._population_current = None
        self._population_read_key = None
        self._sale_population_retry_used = False
        self._population_auto_retries = 0
        self._population_next_retry_at = 0.0
        self._last_health_read = None
        self._health_read_attempts = 0
        self._last_battle_outcome = "unknown"
        self._cycle_number = 0
        self._session_store = None
        self._session_context_tracking = False
        self._checkpoint_write_failed = False
        self._preparation_id = None
        self._startup_collection_preparation = None
        self._startup_collection_open_revision = None
        self._runtime_flow_failure = None
        self._runtime_retired = False
        self._runtime_rebuild_active = False
        self._runtime_game_index = 0
        self._flow_recovery_attempts = 0
        self._strategy_fingerprint = "default"
        self._implicit_protagonist_fallback_fingerprint = None
        self._health_roi = None
        self._empty_roster_needs_shop = False
        self._vision = CurrencyWarsVision(
            operator, CALIBRATION_ROOT / "profile.json",
            self._data_dir / "diagnostics", stop_check=self._check_stop)
        self._vision.layout_api = (LayoutObservation, backend_rectangle_candidates,
            layout_diagnostics, revalidate_backend_layout, validate_backend_layout)

    @staticmethod
    def _parse_manual_pause_config(raw):
        """该配置为可选 JSON。省略或填 null 时沿用现有流程。"""
        if raw is None:
            return None
        if not isinstance(raw, dict) or not raw.keys() <= {"round", "message", "skip_equipment_after"}:
            raise ValueError("manual_pause 只支持 round、message 和 skip_equipment_after")
        label = raw.get("round")
        if not isinstance(label, str) or re.fullmatch(r"[1-9]-[1-9]", label) is None:
            raise ValueError("manual_pause.round 必须为 x-y 回合，例如 3-6")
        message = raw.get("message", "请手动调整后重新启动同一攻略继续。")
        if (not isinstance(message, str) or not message.strip() or len(message) > 240
                or any(ord(char) < 32 for char in message)):
            raise ValueError("manual_pause.message 必须为1至240字的单行提示")
        skip_equipment = raw.get("skip_equipment_after", False)
        if type(skip_equipment) is not bool:
            raise ValueError("manual_pause.skip_equipment_after 必须为布尔值")
        return tuple(int(part) for part in label.split("-")), message.strip(), skip_equipment

    def _manual_equipment_locked(self):
        """只有确认过的人工干预才允许关闭自动推荐。"""
        config = getattr(self, "manual_pause_config", None)
        if config is None or not config[2]:
            return False
        checkpoint = getattr(self._session_store, "checkpoint", None)
        marker = "manual_pause:" + "-".join(str(v) for v in config[0])
        return bool(checkpoint is not None and not checkpoint.finalized
            and checkpoint.strategy_fingerprint == self._strategy_fingerprint
            and marker in checkpoint.confirmed_events)

    # Yukki/ssyb：同一局同一攻略的人工暂停只确认一次，确认写盘成功后才恢复整备输入。
    def _pause_for_manual_action(self):
        """每局已核实对局按攻略在首次整备输入前停一次。确认记录写入本局存档内已有的事件日志，原对局、轮换和存档格式保持原状。
        回合未知或写盘失败时直接停止，确认无效。
        """
        config = getattr(self, "manual_pause_config", None)
        if config is None:
            return False  # 旧攻略 JSON 走原路径，此处不做 OCR、不写存档、不发送输入。
        self._check_stop()
        boundary, message, _ = config
        marker = "manual_pause:" + "-".join(str(v) for v in boundary)
        store = self._session_store
        checkpoint = getattr(store, "checkpoint", None)
        if (checkpoint is not None and not checkpoint.finalized
                and checkpoint.strategy_fingerprint == self._strategy_fingerprint
                and marker in checkpoint.confirmed_events):
            return False
        current = self._read_preparation_round()
        if current is None:
            self.is_running = False
            logger.warning("[手动接管] 当前备战回合未确认，已停止；不会提前记为已接管。请检查现场后重启。")
            raise ThreadStoppedError("手动接管回合未确认，停止本次运行")
        if current < boundary:
            return False
        if (checkpoint is None or checkpoint.finalized
                or checkpoint.strategy_fingerprint != self._strategy_fingerprint
                or self._placement_pending or self._pending_move is not None
                or self._purchase_pending_names or self._pending_battle_id
                or (getattr(self, "_reward_fast_page_ledger", None) or {}).get("pending") is not None):
            self.is_running = False
            logger.warning("[手动接管] 会话或前一动作尚未确认，已停止；未记为已接管。")
            raise ThreadStoppedError("手动接管会话或动作未确认，停止本次运行")
        # _read_preparation_round 用两张不同的当前帧核实回合。确认记录写盘失败就停止。
        self._check_stop()
        before_acknowledgement = store.checkpoint
        saved = self._record_checkpoint(phase="stopped", execution_status="stopped",
            confirmed_event=marker, pending_actions=[], observed_round=current)
        self.is_running = False
        if not saved:
            # SessionStore 会在内存保留写盘失败的记录。外层停止处理不能补写此前已报告未保存的确认。
            store.checkpoint = before_acknowledgement
            logger.error("[手动接管] 保存停止记录失败，已停止；修复存档问题后再重启。")
            raise ThreadStoppedError("手动接管记录保存失败，停止本次运行")
        label = "-".join(str(v) for v in current)
        if current > boundary:
            logger.warning(f"[手动接管] 已超过配置回合，在当前{label}备战补停。")
        logger.warning(f"[手动接管] 已在{label}备战停止。{message} 同一局、同一攻略重新启动后跳过此次停止。")
        raise ThreadStoppedError("已保存手动接管进度，停止本次运行")

    def _check_stop(self):
        if getattr(self, "_runtime_retired", False):
            raise ThreadStoppedError("旧货币战争任务已完成串行交接")
        event = getattr(self.operator, "stop_event", None)
        if event is not None and event.is_set():
            raise ThreadStoppedError("货币战争任务已停止")

    @contextmanager
    def _timed(self, phase):
        started = time.monotonic()
        try:
            yield
        finally:
            elapsed = time.monotonic() - started
            self.phase_seconds[phase] = self.phase_seconds.get(phase, 0.0) + elapsed
            logger.debug(f"[货币战争耗时] {phase}: {elapsed:.2f}s")

    def _resume_rotation_terminal_session(self, fingerprint):
        rotation = getattr(self, "_strategy_rotation", None)
        if (rotation is None or not self.is_continue
                or getattr(self, "_recovery_page", None) != "terminal"
                or rotation.state['active_run'] is None):
            return None
        checkpoint, reason, _ = self._session_store._read()
        if checkpoint is None:
            raise ValueError(f"轮换终局记录无法核验：{reason}")
        if checkpoint.terminal_outcome == "unknown":
            return None
        screen = self._stable_terminal_screen(self._vision.read_battle_screen())
        if screen is None:
            raise ValueError("轮换终局页面尚未确认，保留原胜负记录并停止恢复")
        expected = "success" if checkpoint.terminal_outcome == "won" else "failure"
        if screen.outcome in ("success", "failure") and screen.outcome != expected:
            raise ValueError("轮换终局胜负与原记录冲突，停止恢复")
        return self._session_store.resume_terminal(fingerprint,
            expected_run_id=rotation.state['active_run'], observed_step=screen.state,
            session_mode="overclock" if self.is_overclock else "standard")

    def _session_fingerprint(self):
        fingerprint = self._strategy_fingerprint
        if len(fingerprint) == 64:
            return fingerprint
        return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()

    def _resume_garden_preparation(self, fingerprint):
        store = self._session_store
        previous, _, _ = store._read()
        mode = 'overclock' if self.is_overclock else 'standard'
        if not pending_garden_confirmation(previous, fingerprint, mode):
            return None
        deadline = self._page_navigation_limit(self.FLOW_RECOVERY_SECONDS)
        first_frame = first_board = None
        for _ in range(2):
            self._check_page_navigation_deadline(deadline)
            frame = self._capture_page_frame()
            if frame is None or frame is first_frame:
                return None
            if self._observe_selection_return(frame, full_navigation=True)[0] != 'preparation':
                return None
            board = self._card_event_preparation_board(frame)
            self._check_page_navigation_deadline(deadline)
            if board is None:
                return None
            if first_board is None:
                first_frame, first_board = frame, board
                self.operator.sleep(.25)
        if board != first_board:
            return None
        stage, level, _ = board
        if stage == previous.observed_round:
            return None  # 正常的同上下文路径已经保留该收据。
        recovery = store.reconcile_garden_departure(fingerprint, expected=previous, session_mode=mode,
            observed_round=stage, observed_level=level,
            check_boundary=lambda: self._check_page_navigation_deadline(deadline))
        self._preparation_round, self._level_cache = stage, level
        logger.info(f'[奇兽花园恢复] 两帧确认已返回 {stage[0]}-{stage[1]} Lv.{level} 备战；旧收据归档至 {recovery.detail}')
        return recovery

    @guard_protagonist_startup
    def _begin_session(self):
        self._session_context_tracking = False
        self._startup_shopping_complete = False
        self._startup_battle_shopping = None
        self._final_shop_state = self._startup_final_shop_state = None
        self._startup_collection_preparation = None
        self._startup_collection_open_revision = None
        self._startup_unopened_tea = None
        self._startup_tea_panel_expected = None
        self.__dict__.pop('_protagonist_unowned_startup_preview', None)
        self.__dict__.pop('_protagonist_startup_expected', None)
        if self._session_store is None:
            self._session_store = SessionStore(self._data_dir / "state" / "current_run.json")
        fingerprint = self._session_fingerprint()
        rotation = getattr(self, "_strategy_rotation", None)
        if rotation is not None and not self.is_continue:
            rotation.ensure_new_game_allowed()
        recovery = self._resume_rotation_terminal_session(fingerprint)
        if recovery is None and self.is_continue:
            recovery = self._resume_garden_preparation(fingerprint)
        current_round, level = None, None
        tea_context_deadline = None
        tea_entry_expected = None
        protagonist_context = None
        investment_expected = None
        investment_board = None
        session_mode = "overclock" if self.is_overclock else "standard"
        if self.is_continue and recovery is None:
            previous = self._session_store._read()[0]
            if (previous is not None and not previous.finalized
                    and any(entry.startswith(INVESTMENT_RECEIPT_PREFIX) for entry in previous.pending_actions)):
                investment_expected = previous
                self._session_store.checkpoint = None
                located = getattr(self, "_recovery_page", None)
                if located == "node":
                    context = self._startup_event_board_context()
                    if context is not None:
                        current_round, level = context["round"], context["level"]
                elif (located == "preparation" and previous.strategy_fingerprint == fingerprint
                      and previous.session_mode == session_mode
                      and (previous.game_version, previous.season_id) == (GAME_VERSION, SEASON_ID)):
                    investment_board = investment_startup_preparation_pair(self)
                    if investment_board is not None:
                        current_round, level = investment_board
                self._preparation_round, self._level_cache = current_round, level
        if self.is_continue and recovery is None and investment_expected is None:
            protagonist_context = self._prepare_pending_protagonist_context(fingerprint)
            tea_context_deadline = self._prepare_pending_tea_context(fingerprint)
            tea_entry_expected = self._startup_tea_entry_expected
            # 先读取现场，再恢复历史；这些读数不能写回待核验的旧会话。
            self._preparation_round = None
            self._round_read_attempts = 0
            self._level_cache = None
            context = {}
            self._startup_tea_context_probe = tea_context_deadline is not None
            try:
                preview = (self._read_startup_tea_preview_context(tea_context_deadline)
                    if protagonist_context is None and tea_entry_expected is None else None)
                if (protagonist_context is None and tea_context_deadline is None
                        and self._startup_tea_panel_expected is None
                        and preview is None):
                    protagonist_context = self._prepare_unowned_protagonist_preview_context(fingerprint)
                    if protagonist_context is None and self._season_event_receipt is None:
                        old = self._session_store._read()[0]
                        if old is None or (old.season_event_receipt is None and not old.pending_actions):
                            self._startup_unopened_tea = self._read_tea_preparation_pair()
                if protagonist_context is not None:
                    context = protagonist_context
                elif tea_entry_expected is not None or self._startup_tea_panel_expected is not None:
                    context = self._startup_tea_entry_context
                elif preview is not None:
                    context = dict(round=preview.observed_round, level=preview.observed_level)
                elif self._startup_unopened_tea is not None:
                    _, board = self._startup_unopened_tea
                    context = dict(round=board[0], level=board[1])
                elif getattr(self, "_startup_tea_successor_expected", None) is not None:
                    # 同一对已核实的整备截图同时提供两个上下文字段。
                    recovery = self._reconcile_pending_tea_successor(
                        fingerprint, None, None, tea_context_deadline)
                    context = dict(round=self._preparation_round, level=self._level_cache)
                else:
                    event_context = (self._startup_event_board_context()
                                    if getattr(self, "_recovery_page", None) == "node" else None)
                    for label, reader in (("round", self._read_preparation_round), ("level", self.get_level)):
                        try:
                            self._check_page_navigation_deadline(tea_context_deadline)
                            if event_context is not None:
                                context[label] = event_context[label]
                            elif label == "level" and (context["round"] is None
                                    or not self._set_shop_open(True, transaction_observation=True)):
                                # 先等待 begin() 将叠层页面的输入收据绑定到本局，再处理该页面。
                                context[label] = None
                            else:
                                # 等级ROI属于展开商店，不能拿收起商店或战斗页的数字核验。
                                context[label] = reader()
                        except (ThreadStoppedError, InterruptedError):
                            raise
                        except Exception as error:
                            self._check_stop()
                            context[label] = None
                            logger.warning(f"[续跑恢复] 无法核验{label}：{type(error).__name__}；不沿用旧历史")
            finally:
                self._startup_tea_context_probe = False
            self._check_page_navigation_deadline(tea_context_deadline)
            self._check_stop()
            current_round, level = context["round"], context["level"]
            self._preparation_round, self._level_cache = current_round, level
        if recovery is None:
            if tea_context_deadline is not None and tea_entry_expected is None:
                recovery = self._reconcile_pending_tea_successor(
                    fingerprint, current_round, level, tea_context_deadline)
        restoring_selection = protagonist_context is not None or self._startup_tea_panel_expected is not None
        expected_selection = (self._protagonist_startup_expected if protagonist_context is not None
                              else self._startup_tea_panel_expected)
        inherited_context = None
        used_verified_begin = recovery is None
        if used_verified_begin:
            if restoring_selection and self._session_store._read()[0] != expected_selection:
                self._session_store.checkpoint = None
                raise RuntimeError('选择事件的存档在恢复前已变化')
            if self.is_continue and self._using_fullscreen_demo():
                inherited_context = self._verify_inherited_demo_context(current_round, level)
            if self.is_continue and (current_round is None or self._is_final_round(current_round)):
                previous = self._session_store._read()[0]
                if (previous is not None and not previous.finalized
                        and self._is_final_round(previous.observed_round)
                        and (current_round is not None or previous.pending_battle_id is None)
                        and FinalShopState.from_checkpoint(previous) is not None
                        and (previous.association == "uncertain"
                             or previous.strategy_fingerprint != fingerprint
                             or _association_issue(previous, session_mode, current_round, level) is not None)):
                    self._session_store.checkpoint = None
                    raise PurchaseConfirmationRequired("终局预算无法关联到原准备期，已保留存档")
            try:
                recovery = self._session_store.begin(fingerprint, resume=self.is_continue,
                    verify_context=True, session_mode=session_mode,
                    observed_round=current_round, observed_level=level, verified_tea_entry=tea_entry_expected,
                    expected_investment=investment_expected,
                    verified_investment_departure=investment_board is not None)
            except BaseException:
                if restoring_selection or tea_entry_expected is not None or investment_expected is not None:
                    self._session_store.checkpoint = None  # 上下文验证失败时，跳过尚未初始化的计数器。
                raise
        if investment_expected is not None and not recovery.persisted:
            self._session_store.checkpoint = None
            raise InvestmentNodeStalled("投资续跑核对无法保存，已保留存档")
        if inherited_context is not None and recovery.persisted and recovery.resumed:
            marker, record = inherited_context
            temporary = marker.with_suffix(".tmp")
            temporary.write_text(json.dumps(dict(record, status="verified")) + "\n", encoding="utf-8")
            temporary.replace(marker)
        if (tea_context_deadline is not None or restoring_selection) and not recovery.persisted:
            if restoring_selection or tea_entry_expected is not None:
                self._session_store.checkpoint = None
            raise RuntimeError("事件上下文恢复无法持久化，保留收据并停止重入")
        checkpoint = recovery.checkpoint
        if self.is_continue and recovery.resumed and self._is_final_round(current_round):
            final_shop_resume = FinalShopState.from_checkpoint(checkpoint)
            if final_shop_resume is not None and checkpoint.pending_actions:
                self._session_store.checkpoint = None
                raise PurchaseConfirmationRequired("终局采购或整备还有待核对收据，保留原操作记录")
        else:
            final_shop_resume = None
        if investment_board is not None:
            self._runtime_node_pending = self._runtime_node_receipt = None
            self._invest_simple_equipment_pending = False
            logger.info(f"[投资策略] 双帧确认已退至 {current_round} Lv.{level} 备战，结束投资专属恢复")
        if recovery.resumed and (investment := checkpoint_investment_receipt(checkpoint)) is not None:
            self._runtime_node_pending = CWIMG.SELECT_INVEST_STRATEGY
            self._runtime_node_receipt = investment
            self._invest_simple_equipment_pending = investment["investment_reward"] == "simple"
        self._season_event_receipt = getattr(checkpoint, "season_event_receipt", None)
        self._cycle_number = checkpoint.completed_cycles
        self._confirmed_battle_count = checkpoint.confirmed_battle_count
        self._confirmed_battle_lower_bound = checkpoint.confirmed_battle_lower_bound
        self._pending_battle_id = checkpoint.pending_battle_id
        self._battle_entry_confirmed = bool(checkpoint.pending_battle_id and
            (checkpoint.phase in ("combat", "settlement", "terminal_navigation")
             or "battle_entered:" + checkpoint.pending_battle_id in checkpoint.confirmed_events))
        self._equipment_battles_since_check = checkpoint.equipment_battles_since_check
        self._economy_stage_index = (checkpoint.active_economy_stage_index
            if checkpoint.confirmed_battle_count is not None or checkpoint.active_economy_stage_index > 0
            else None)
        self._vision.begin_sample_scope(checkpoint.run_id, str(time.time_ns()))
        logger.info(f"[续跑恢复] 局标识={checkpoint.run_id} 累计脚本循环={self._cycle_number} "
                    f"原因={recovery.reason} 关联={checkpoint.association} "
                    f"历史页面={checkpoint.phase} 历史待确认={checkpoint.pending_actions} "
                    f"confirmed_battles={checkpoint.confirmed_battle_count} "
                    f"confirmed_battle_lower_bound={checkpoint.confirmed_battle_lower_bound} "
                    f"battle_count_unknown={checkpoint.confirmed_battle_count is None} "
                    f"economy_stage={self._economy_stage_index} equipment_since_check={self._equipment_battles_since_check}；现场状态重新观察")
        if not recovery.persisted:
            self._checkpoint_write_failed = True
            logger.warning(f"[续跑恢复] 检查点写入失败：{self._session_store.last_error}")
        rotation = getattr(self, "_strategy_rotation", None)
        if rotation is not None:
            if not recovery.persisted:
                raise RuntimeError("轮换对局存档保存失败，停止开局")
            rotation.bind(checkpoint)
        if ((tea_context_deadline is not None or restoring_selection)
                and self._session_store._read()[0] != checkpoint):
            self._session_store.checkpoint = None  # 外层发生异常或接到停止时，保留磁盘上已变化的状态。
            raise RuntimeError("茶歇恢复检查点前存档已变化，保留收据并停止重入")
        if ((self._startup_unopened_tea is not None or self._startup_tea_panel_expected is not None)
                and self._tea_successor_initial_strategy_plan()):
            # 首次观测前加载攻略就已设置此标记，事件棋盘此时没有待结清的布阵输入。
            self._placement_pending = False
        self._session_context_tracking = True
        demo = getattr(self, "_feature_demo", None)
        if demo is not None:
            demo.emit("game_session", run_id=checkpoint.run_id, continued=self.is_continue)
            if recovery.persisted and getattr(demo, "collection", None) is not None:
                demo.track_collection_window(checkpoint.run_id)
        self._startup_strategy_placement_dirty = False
        unowned_preview = getattr(self, '_protagonist_unowned_startup_preview', None)
        record_options = dict(phase="recovering" if self.is_continue else "preparation")
        if unowned_preview is not None:
            if (checkpoint.season_event_receipt is not None or checkpoint.pending_actions
                    or checkpoint.pending_battle_id is not None):
                self._session_store.checkpoint = None
                raise RuntimeError('主角阵容查看页会话出现待确认动作，禁止覆盖')
            # 此收据只描述当前观测到的打开事件，尚未尝试进入、施加效果、拖动或确认。
            self._season_event_receipt = dict(event='选择主角', step='opened', target='',
                input_attempted=False, confirmed=False)
            record_options['pending_actions'] = ['season_event:选择主角:opened']
        verified_context = (
            self.is_continue and used_verified_begin and recovery.resumed
            and recovery.reason in {"resumed", "resumed_same_context", "resumed_investment_preparation"}
            and checkpoint.association == "resumed"
            and current_round is not None and level is not None)
        if (verified_context and checkpoint.phase in {"preparation", "ready", "recovering", "stopped", "battle_entry_pending"}
                and getattr(self, "_recovery_page", None) in {None, "preparation"}
                and checkpoint.pending_battle_id is not None and not self._battle_entry_confirmed
                and checkpoint.season_event_receipt is None and not self._is_final_round(current_round)
                and self._startup_unopened_tea is None
                and self._shopping_closed_event(current_round) in checkpoint.confirmed_events
                and all(action in {"确认出战后实际页面", "出战按钮重试1/2", "出战按钮重试2/2"}
                        for action in checkpoint.pending_actions)):
            if not recovery.persisted:
                self._session_store.checkpoint = None
                raise PurchaseConfirmationRequired("旧出战续跑检查点保存失败，保留原操作记录")
            self._record_startup_battle_shopping_checkpoint(**record_options)
            checkpoint_saved = True
            self._startup_battle_shopping = self._session_store.checkpoint
        else:
            checkpoint_saved = self._record_checkpoint(**record_options)
        verified_resume_context = (
            verified_context and recovery.persisted and checkpoint_saved
            and checkpoint.phase in {"preparation", "ready", "recovering", "stopped"}
            and checkpoint.pending_battle_id is None)
        verified_preparation_resume = (
            verified_resume_context and not checkpoint.pending_actions
            and checkpoint.season_event_receipt is None and self._startup_unopened_tea is None)
        if verified_resume_context and self._shopping_closed_event(current_round) in checkpoint.confirmed_events:
            self._startup_shopping_complete = True
        self._startup_final_shop_state = final_shop_resume
        if (verified_preparation_resume and self._preparation_id is None
                and getattr(demo, "collection", None) is not None):
            # 核验开局时要求模式和回合一致，等级不得倒退。先保留采集身份，整备预算留给正式游戏循环。
            self._startup_collection_preparation = (checkpoint.run_id, current_round, str(uuid.uuid4()))
        if restoring_selection and self._checkpoint_write_failed:
            self._session_store.checkpoint = None
            raise RuntimeError('选择事件恢复检查点保存失败，保留收据并停止重入')
        if restoring_selection and self._session_store._read()[0] != self._session_store.checkpoint:
            self._session_store.checkpoint = None
            raise RuntimeError('选择事件恢复保存后存档已变化，保留磁盘记录')
        self.__dict__.pop('_protagonist_startup_expected', None)
        self.__dict__.pop('_protagonist_unowned_startup_preview', None)
        if tea_context_deadline is not None:
            if self._checkpoint_write_failed:
                raise RuntimeError("茶歇恢复检查点保存失败，停止重入")
            if self._season_event_receipt is not None:
                self._reenter_pending_tea(tea_context_deadline)
        receipt = checkpoint.season_event_receipt
        if (verified_resume_context and self._using_fullscreen_demo() and inherited_context is None
                and protagonist_context is not None and unowned_preview is None
                and receipt is not None and receipt["event"] == "选择主角"
                and checkpoint.pending_actions == ("season_event:选择主角:" + receipt["step"],)):
            # start_game 仍须等待原处理器完成并保存离开页面的证据。
            return checkpoint.run_id
        if (verified_preparation_resume and not restoring_selection and unowned_preview is None
                and tea_context_deadline is None and tea_entry_expected is None):
            return checkpoint.run_id

    def _record_checkpoint(self, **changes):
        if self._session_store is None:
            return True
        investment = active_investment_receipt(self)
        if investment is not None:
            pending = changes.get("pending_actions")
            if pending is None:
                pending = getattr(self._session_store.checkpoint, "pending_actions", ())
            changes["pending_actions"] = [entry for entry in pending
                if not entry.startswith(INVESTMENT_RECEIPT_PREFIX)] + [investment_receipt_summary(investment)]
        changes.setdefault("completed_cycles", self._cycle_number)
        changes.setdefault("season_event_receipt", getattr(self, "_season_event_receipt", None))
        if (final_shop_event := self._final_shop_checkpoint_event()) is not None:
            changes.setdefault("final_shop_event", final_shop_event)
        if self._session_context_tracking:
            if self._preparation_round is not None:
                changes.setdefault("observed_round", self._preparation_round)
            if self._level_cache is not None:
                changes.setdefault("observed_level", self._level_cache)
        result = self._session_store.record(**changes)
        if not result:
            self._checkpoint_write_failed = True
            logger.warning(f"[续跑恢复] 无法保存检查点：{self._session_store.last_error}")
        demo = getattr(self, "_feature_demo", None)
        if getattr(demo, "collection", None) is not None and (result or changes.get("phase") == "stopped"):
            demo.track_collection_window(demo.collection_run(self), finished=changes.get("phase") == "stopped")
        return result

    def _record_startup_battle_shopping_checkpoint(self, **changes):
        store = self._session_store
        previous = store.checkpoint
        if store._read()[0] != previous:
            store.checkpoint = None
            raise PurchaseConfirmationRequired("旧出战续跑核对前存档已变化，保留磁盘记录")
        self._check_stop()
        saved = self._record_checkpoint(require_current=True, **changes)
        if store._read()[0] != (store.checkpoint if saved else previous):
            store.checkpoint = None
            raise PurchaseConfirmationRequired("旧出战续跑保存期间存档已变化，保留磁盘记录")
        if not saved:
            store.checkpoint = previous
            raise PurchaseConfirmationRequired("旧出战续跑检查点保存失败，保留原操作记录")

    def _restore_shopping_after_startup_battle(self):
        resumed = getattr(self, "_startup_battle_shopping", None)
        if resumed is None:
            return None
        store = self._session_store
        checkpoint = store.checkpoint
        round_label = resumed.observed_round
        if (resumed.pending_battle_id is not None
                or checkpoint is None or checkpoint.run_id != resumed.run_id
                or checkpoint.completed_cycles != resumed.completed_cycles
                or self._cycle_number != resumed.completed_cycles or checkpoint.observed_round != round_label
                or checkpoint.pending_battle_id is not None or checkpoint.pending_actions
                or checkpoint.season_event_receipt is not None or self._pending_battle_id is not None
                or self._season_event_receipt is not None or self._pending_move is not None
                or self._preparation_departure_confirmed
                or self._purchase_pending_names or active_investment_receipt(self) is not None
                or self._shopping_closed_event(round_label) not in checkpoint.confirmed_events):
            store.checkpoint = None
            raise PurchaseConfirmationRequired("旧出战后的会话或待确认动作已变化，保留磁盘记录")
        # 整备花费前，从当前棋盘重新读回合。
        self._preparation_round = self._preparation_round_context = None
        self._round_read_attempts = 0
        tracking = self._session_context_tracking
        self._session_context_tracking = False
        try:
            observed_round = self._read_preparation_round()
        finally:
            self._session_context_tracking = tracking
            if store._read()[0] != checkpoint:
                store.checkpoint = None
        if store.checkpoint is None:
            raise PurchaseConfirmationRequired("旧出战后的备战核对期间存档已变化，保留磁盘记录")
        if observed_round is None:
            raise PurchaseConfirmationRequired("无法核对旧出战后的备战回合，已保留本轮购物结束记录")
        self._record_startup_battle_shopping_checkpoint(phase="preparation", observed_round=observed_round)
        self._startup_battle_shopping = None
        if observed_round == round_label:
            logger.info(f"[续跑恢复] 已确认原备战回合={round_label}，沿用已结束的本轮购物")
        return observed_round == round_label

    def _clear_transaction_evidence(self):
        """新局或新准备阶段开始时，统一清理上一阶段的消费观测。"""
        self._coin_action_costs.clear()
        self._purchase_before_copies.clear()
        self._last_coins_read = None
        self._last_coin_observation = None

    # Yukki：同一准备期共享恢复额度，不能靠重入重置。
    def _begin_preparation(self):
        if self._preparation_deadline is not None:
            return
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        if ledger.get("pending") is not None:
            raise RuntimeError("奖励交易未确认，不能重置准备期或购买额度")
        resumed_shopping_complete = self._restore_shopping_after_startup_battle()
        now = time.monotonic()
        # 只有真正进入新的整备期才更换此标识。时限补偿、页面恢复和任务交接沿用原标识。
        startup_id = None
        if self._startup_collection_preparation is not None:
            demo = self._feature_demo
            startup_id = collection_shop_context(self, demo)[2]
            self._startup_collection_preparation = None
        self._preparation_id = startup_id or str(uuid.uuid4())
        self._expired_preparation_recheck = None
        reuse = self._recovery_backend_reuse
        if reuse is not None and reuse.get("awaiting_preparation"):
            reuse["preparation_id"] = self._preparation_id
            reuse["awaiting_preparation"] = False
        else:
            self._recovery_backend_reuse = None
        self._reward_backend_recheck = None
        self._preparation_deadline = now + self.preparation_budget["total_seconds"]
        self._reward_fast_active = False
        self._reward_fast_page_ledger = None
        self._preparation_rewards_collected = False
        self._preparation_shopping_complete = (self._startup_shopping_complete if resumed_shopping_complete is None
                                              else resumed_shopping_complete)
        self._startup_shopping_complete = False
        self._shopping_closed_during_unknown_overflow = False
        self._preparation_departure_confirmed = False
        self._formation_deadline = None
        self._preparation_attempts = self._preparation_recoveries = 0
        self._post_purchase_placement_pending = False
        self._preparation_optimization_finished = False
        self._purchase_finish_used = False
        self._purchase_finish_deadline = None
        self._purchase_finish_attempt_limit = None
        self._purchase_finish_names = set()
        self._preparation_moves = 0
        self._last_preparation_result = None
        self._fielding_rejections.clear()
        self._timed_deployment_slots = frozenset()
        self._aura_guide_attempted = False
        self._preparation_assessment_cache = None
        self._equipment_batch_attempts = 0
        self._economy_recovery_attempts = 0
        self._economy_evidence_recheck_attempted = False
        self._economy_level_rechecked = False
        if resumed_shopping_complete is None:
            self._preparation_round = self._preparation_round_context = None
            self._round_read_attempts = 0
        self._all_in_decision = None
        self._all_in_budget = None
        self._preparation_shop_counts = dict(purchases=0, attempts=0, refreshes=0, experiences=0)
        self._shop_stall_rebuild_used = False
        self._shop_stall_failed_cards = set()
        self._shop_stall_page_signature = None
        self._final_purchase_names = set()
        self._final_finish_context = None
        self._final_finish_active = False
        self._final_shop_state = None
        if self._startup_final_shop_state is not None:
            self._restore_final_shop_preparation(self._startup_final_shop_state)
            self._startup_final_shop_state = None
        self._deferred_purchase_cycle = None
        self._population_read_key = None
        self._sale_population_retry_used = False
        self._population_auto_retries = 0
        self._population_next_retry_at = 0.0
        self._clear_transaction_evidence()
        if resumed_shopping_complete is None:
            self._record_checkpoint(phase="preparation", pending_actions=[] if self._pending_move is None else None)

    def _effective_formation(self):
        # 同时冻结可变角色属性；部分观测替换
        # 不经过 _set_observation。历史目标仍传入解析器。
        identity_ready = self._backend_identity_ready()
        cache_key = (self.formation_config, self._snapshot_revision, identity_ready, self.main_c,
            recovery_signature(self._observations, layout_revision=self._layout_revision,
                layout_valid=self._layout_valid, capacity=self.max_team_size, population=None))
        if self._effective_targets is not None and self._effective_targets_key == cache_key:
            return self._effective_targets
        self._effective_targets = resolve_effective_targets(self.formation_config,
            self._observations, self.max_team_size, self._effective_targets,
            npc_population_confirmed=identity_ready,
            protected_names=(self.main_c,) if self.main_c else ())
        self._effective_targets_key = cache_key
        if self.formation_config is not None:
            npc_count = self._effective_targets.npc_count
            strategy_capacity = self._effective_targets.strategy_capacity
            stage = self._effective_targets.stage
            fallbacks = tuple(sorted(self._effective_targets.position_fallbacks.items()))
            key = (self.max_team_size, npc_count, strategy_capacity, stage.name if stage else None,
                   fallbacks, identity_ready)
            if key != getattr(self, "_formation_population_log_key", None):
                self._formation_population_log_key = key
                npc_description = str(npc_count) if identity_ready else "未确认"
                logger.info(f"[攻略人口] 游戏总上限={self.max_team_size} NPC占用={npc_description} "
                            f"普通角色名额={strategy_capacity} 阶段={key[3]} 临时站位={dict(fallbacks)}")
        return self._effective_targets

    def _backend_identity_ready(self):
        """完整几何不代表已确定所有支援身份或普通人口名额。"""
        return (self._layout_valid and self._backend_identity_confirmed
                and not self._backend_unknown_slots)

    def _formation_stage(self):
        return self._effective_formation().stage

    def _purchase_goals(self):
        goals = dict(self.strategy_characters)
        for name, stars in self._effective_formation().purchase_targets.items():
            goals[name] = max(goals.get(name, 0), stars)
        if self.economy_config is not None and self.formation_config is not None:
            gate = self.formation_config.upgrade_gate
            if gate is not None:
                for name, stars in gate.fielded.items():
                    goals[name] = max(goals.get(name, 0), stars)
        return goals

    def _role_evaluations(self):
        stage = self._formation_stage()
        return evaluate_role_requirements(self.formation_config, stage, self._observations)

    def _role_purchase_goals(self):
        stage = self._formation_stage()
        return role_purchase_targets(self.formation_config, stage, self._observations)

    def _role_placement_unresolved(self, evaluation):
        if not evaluation.bench_candidates:
            return False
        stage = self._formation_stage()
        # 移动失败仍属于关键布阵缺口；只有已确认
        # 没有合法移动时，才能使用配置的软性要求。
        if plan_formation_move(self.formation_config, stage, self._observations,
                               self.max_team_size, excluded_moves=self._excluded_moves()) is not None:
            return True
        field = [o for area in ("on_field", "off_field") for o in self._observations[area]]
        if all(observation_identity(o) is not None for o in field):
            return False
        known = sum(o.state == SlotState.KNOWN and observation_identity(o) is not None for o in field)
        return not (self._population_current == self.max_team_size == known)

    def _reconcile_pending_move_evidence(self):
        """仅归并拖拽后真实读取的端点；不读屏、不扫描、不发送输入。"""
        pending = self._pending_move
        if pending is None:
            return not self._placement_pending
        if pending.get("event_confirmation_pending"):
            return False
        if pending["layout"] != self._layout_revision:
            return self._reconcile_rebuilt_move_evidence(pending)
        touches_backend = "off_field" in (pending["source"][0], pending["target"][0])
        if touches_backend and not self._backend_identity_ready():
            return False
        now = time.monotonic()
        ends = []
        for endpoint, position in zip((pending["source"], pending["target"]), pending["positions"]):
            area, index = endpoint
            if (not 0 <= index < len(self._observations[area])
                    or index >= len(getattr(self, area + "_area"))
                    or getattr(self, area + "_area")[index] != position
                    or endpoint in self._dirty_slots
                    or (area == "off_field" and index not in self._backend_ordinary_slots)):
                return False
            observation = self._observations[area][index]
            receipt = pending.get("endpoint_evidence", {}).get(endpoint)
            if (receipt is None or receipt[0] is not observation
                    or receipt[2:] != (self._layout_revision, position)
                    or not pending["evidence_after"] <= receipt[1] <= now
                    or now - receipt[1] >= self.preparation_budget["field_refresh_seconds"]
                    or observation_identity(observation) is None):
                return False
            ends.append(observation)
        return self._finish_pending_move(pending, ends)

    def _reconcile_rebuilt_move_evidence(self, pending):
        """布局变化后按整行实读的现状收尾，旧后台索引已失效。"""
        after = pending.get("evidence_after")
        layout_at = self._backend_layout_observed_at
        now = time.monotonic()
        if (after is None or layout_at is None or not after <= layout_at <= now
                or not self._backend_identity_ready() or not self.off_field_area):
            return False
        endpoints = (pending["source"], pending["target"])
        positions = pending.get("positions", ())
        if len(positions) != 2 or not any(area == "off_field" for area, _ in endpoints):
            return False
        rebuild = {"off_field"}
        slots = set()
        for (area, index), at_drag in zip(endpoints, positions):
            if area == "in_hand":
                rebuild.add(area)
            elif area == "on_field":
                if (not 0 <= index < len(self.on_field_area) or index >= len(self._observations[area])
                        or self.on_field_area[index] != at_drag):
                    return False
                slots.add((area, index))
        for area in rebuild:
            count = len(getattr(self, area + "_area"))
            if not count or len(self._observations[area]) != count:
                return False
            slots.update((area, index) for index in range(count))
        for area, index in slots:
            if self._slot_needs_scan(area, index, now):
                return False
            observed_at = self._slot_evidence[(area, index)][1]
            if not after <= observed_at <= now:
                return False
        return self._finish_rebuilt_move()

    def _finish_rebuilt_move(self):
        if not self._record_checkpoint(phase="preparation", pending_actions=[]):
            return False
        self._pending_move = None
        self._placement_pending = False
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        self._reconcile_purchase_pending()
        return True

    def _resolve_pending_move(self):
        pending = self._pending_move
        if pending is None:
            if self._placement_pending:
                self._invalidate_roster_evidence("move_intent_missing")
                self.refresh_character(equip=False)
            return not self._placement_pending
        if pending.get("event_confirmation_pending"):
            return False
        touches_backend = "off_field" in (pending["source"][0], pending["target"][0])
        if touches_backend and not self._layout_valid:
            # 布局恢复认证坐标前，绝不检查旧后台移动端点。
            # 不能重放拖拽。
            self._placement_pending = True
            return False
        if pending["layout"] != self._layout_revision and touches_backend:
            if self._reconcile_rebuilt_move_evidence(pending):
                return True
            # 旧后台索引已不再对应拖拽目标。
            # 重建该行及另一受影响区域，
            # 保留可靠且无关的前台观测。
            self.refresh_backend_character(equip=False)
            if not self._layout_valid:
                self._placement_pending = True
                return False
            affected = {"off_field"}
            for area, index in (pending["source"], pending["target"]):
                if area == "in_hand":
                    self.get_in_hand_area(True)
                    affected.add(area)
                elif area == "on_field":
                    self._set_observation(area, self._observe_slot(area, index, count_stars=True))
                    if observation_identity(self._observations[area][index]) is None:
                        return False
            if not self._layout_valid or any(observation_identity(o) is None
                    for area in affected for o in self._observations[area]):
                self._placement_pending = True
                return False
            return self._finish_rebuilt_move()
        if self._pending_move_still_ambiguous(pending):
            return False
        if any(index >= len(self._observations[area]) for area, index in (pending["source"], pending["target"])):
            return False
        ends = self._read_pending_move_endpoints(pending)
        if self._finish_pending_move(pending, ends):
            return True
        review_context = self._ambiguous_move_review_context(pending)
        if review_context is not None:
            pending["ambiguous_source_review"] = review_context
        return False

    def _read_pending_move_endpoints(self, pending, *, target_first=False, first_capture=None):
        source, target = pending["source"], pending["target"]
        source_before, target_before = pending["source_before"], pending["target_before"]
        same_name = observation_identity(source_before) == observation_identity(target_before)
        count_stars = (same_name and source_before.stars != target_before.stars
                       or source[0] != "in_hand" or target[0] != "in_hand")
        endpoints = (target, source) if target_first else (source, target)
        started = time.monotonic()
        after_input = pending.get("evidence_after")
        use_board = transaction_enabled(self)
        fast = {}

        def context():
            return (self._preparation_id, self._layout_revision, self._layout_valid,
                    self._shop_visibility_revision, getattr(self, "_reward_transaction_epoch", 0),
                    self._coin_shop_open, tuple(tuple(getattr(self, area + "_area")[index:index + 1])
                                                for area, index in endpoints))

        board_context = None
        if (use_board and after_input is not None and pending.get("drag_succeeded") is True
                and not pending.get("fielding_rejected") and not pending.get("event_handled")
                and pending.get("preparation_id") == self._preparation_id
                and pending["layout"] == self._layout_revision
                and len(pending["positions"]) == 2
                and all(getattr(self, area + "_area")[index] == position
                        for (area, index), position in zip((source, target), pending["positions"]))):
            board_context = context()
            allowed_pending = ("_pending_move", "_placement_pending")
            if (self._coin_shop_open is False and getattr(self, "_shopping_formation_closed_revision", None)
                    == self._shop_visibility_revision):
                # 终局升级路径已为布阵关店。移动识别仍须独立确认两张可操作的棋盘截图。
                allowed_pending += ("_shopping_active",)
            fast = read_transaction_slots(self, "move", endpoints,
                allowed_pending=allowed_pending, evidence_after=after_input,
                first_capture=first_capture, prior_slots={source: source_before, target: target_before},
                structural_slots={source} if target_before.state == SlotState.EMPTY else set())

        fallback_started = time.monotonic()
        readings = {}
        for area, index in endpoints:
            if (area, index) not in fast:
                observed = self._observe_slot(area, index, count_stars=count_stars,
                                                use_backup_ocr=area == "off_field")
                self._set_observation(area, observed)
                readings[area, index] = observed
        if fast and (pending is not self._pending_move or board_context != context()):
            # 原识别器可能发现布局变化。此时丢弃已失效的两张快速读取截图，避免混用两套布局。
            for area, index in fast:
                readings[area, index] = SlotObservation(index, SlotState.UNKNOWN,
                                                        evidence="move_context_changed")
                pending["endpoint_evidence"].pop((area, index), None)
                self._dirty_slots.add((area, index))
            fast.clear()
        for (area, index), observed in fast.items():
            readings[area, index] = publish_transaction_slot(self, area, observed)
        if self._using_fullscreen_demo():
            finished = time.monotonic()
            demo = self._feature_demo
            demo.emit("fullscreen_move_confirmation", context=demo.comparison_context(self),
                run_id=demo.collection_run(self), attempt="immediate" if target_first else "pending",
                enabled=use_board, applied=list(fast), fallback=[end for end in endpoints if end not in fast],
                board_ms=round((fallback_started - started) * 1000, 2),
                fallback_ms=round((finished - fallback_started) * 1000, 2),
                elapsed_ms=round((finished - started) * 1000, 2))
        return readings[source], readings[target]

    def _classify_pending_move(self, pending, source_after, target_after):
        # 部署成功后，消耗品可能占据腾出的备战席槽位。
        bench_deployment = (pending.get("drag_succeeded") is True and not pending.get("fielding_rejected")
                            and pending["layout"] == self._layout_revision
                            and pending["source"][0] == "in_hand"
                            and pending["target"][0] in ("on_field", "off_field"))
        result = classify_move(pending["source_before"], pending["target_before"],
                               source_after, target_after, bench_deployment=bench_deployment)
        return self._confirm_fielding_rejection(pending, result)

    def _finish_pending_move(self, pending, ends):
        """确认双端点并完成布阵记账。"""
        result = self._classify_pending_move(pending, *ends)
        self._last_move_result = replace(result, source=pending["source"], target=pending["target"])
        if result.status == MoveStatus.INDETERMINATE:
            return False
        if result.status == MoveStatus.CONFIRMED_UNCHANGED:
            key = self._move_key(*pending["source"], *pending["target"])
            self._move_failures[key] = self._move_failures.get(key, 0) + 1
            if self._formation_plan and self._formation_plan[0].reason == "protected_successor_prefix":
                self._formation_successor_prefix_pending = False
                self._formation_plan_incomplete = False
        else:
            self._reconcile_purchase_pending()
            if self._formation_plan:
                move = self._formation_plan[0]
                if ((move.source_area, move.source_index), (move.target_area, move.target_index)) == (
                        pending["source"], pending["target"]):
                    self._formation_plan = self._formation_plan[1:]
                    self._formation_plan_incomplete = (bool(self._formation_plan)
                        or self._formation_successor_prefix_pending)
        self._pending_move = None
        self._placement_pending = False
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        self._reconcile_purchase_pending()
        if (self._record_checkpoint(phase="preparation", pending_actions=[])
                and result.status == MoveStatus.CONFIRMED_CHANGED):
            self._collect_verified_inventory_details(
                (*pending["target"], ends[1]), (*pending["source"], ends[0]))
        return True

    def _move_key(self, source_area, source_index, target_area, target_index):
        source = self._observations[source_area][source_index]
        target = self._observations[target_area][target_index]
        effective = self._effective_formation()
        return (source_area, source_index, target_area, target_index, self._layout_revision,
                observation_identity(source), observation_identity(target), self.max_team_size,
                source.stars, target.stars,
                (effective.stage.on_field, effective.stage.off_field,
                 tuple(sorted(effective.assignments.items()))) if effective.stage is not None else None)

    def _fielding_rejection_key(self, source_area, source_index, target_area):
        source = self._observations[source_area][source_index]
        return (source_area, source_index, target_area, self._layout_revision,
                observation_identity(source), source.stars, self.max_team_size)

    def _fielding_rejection_matches(self, key):
        source_area, source_index, target_area = key[:3]
        if source_index >= len(self._observations[source_area]):
            return False
        current = self._fielding_rejection_key(source_area, source_index, target_area)
        # 星级未读到，不能证明这是不同角色。
        return (key[:5] == current[:5] and key[6:] == current[6:]
                and (key[5] is None or current[5] is None or key[5] == current[5]))

    def _confirm_fielding_rejection(self, pending, result):
        source_area, source_index = pending["source"]
        target_area, _ = pending["target"]
        if (pending.get("fielding_rejected") and source_area == "in_hand"
                and target_area in ("on_field", "off_field")
                and result.status == MoveStatus.CONFIRMED_UNCHANGED):
            before_stars = pending["source_before"].stars
            after_stars = self._observations[source_area][source_index].stars
            if before_stars is not None and after_stars is not None and before_stars != after_stars:
                return result
            key = self._fielding_rejection_key(source_area, source_index, target_area)
            if key[5] is None and before_stars is not None:
                key = key[:5] + (before_stars,) + key[6:]
            self._fielding_rejections.add(key)
            name = pending["source_before"].character.name
            logger.warning(f"[布阵跳过] 游戏提示{name}当前无法上场且两端未变化，"
                           f"本整备期跳过备战[{source_index}]进入{target_area}的全部槽位")
            return replace(result, reason="game_cannot_be_fielded")
        return result

    def _excluded_moves(self):
        threshold = self.preparation_budget["move_retries"] + 1
        result = set()
        for key, count in self._move_failures.items():
            source_area, source_index, target_area, target_index = key[:4]
            if (count >= threshold and source_index < len(self._observations[source_area])
                    and target_index < len(self._observations[target_area])
                    and key == self._move_key(source_area, source_index, target_area, target_index)):
                result.add(key[:4])
        for key in self._fielding_rejections:
            source_area, source_index, target_area = key[:3]
            if self._fielding_rejection_matches(key):
                result.update((source_area, source_index, target_area, target_index)
                              for target_index in range(len(self._observations[target_area])))
        result.update(("in_hand", index, area, target_index)
                      for index in self._timed_deployment_slots
                      for area in ("on_field", "off_field")
                      for target_index in range(len(self._observations[area])))
        return result

    def _read_timed_deployment_slots(self):
        positions = {index: self.in_hand_area[index]
                     for index, obs in enumerate(self._observations["in_hand"])
                     if obs.state == SlotState.KNOWN}
        slots = deployment_timer_slots(self._capture_page_frame(), positions) if positions else frozenset()
        if slots != self._timed_deployment_slots:
            self._timed_deployment_slots = slots
            self._preparation_assessment_cache = None
            if slots:
                logger.info(f"[上阵锁定] 备战席暂不可上阵：{sorted(slots)}")
        return slots

    def _unknown_field_gaps(self):
        return tuple(f"field_unknown:{area}[{i}]:{o.evidence}"
                     for area in ("on_field", "off_field")
                     for i, o in enumerate(self._observations[area])
                     if observation_identity(o) is None)

    def _preparation_recovery_signature(self):
        return (self._backend_identity_ready(), tuple(sorted(self._backend_unknown_slots)),
                recovery_signature(self._observations,
                    layout_revision=self._layout_revision, layout_valid=self._layout_valid,
                    capacity=self.max_team_size, population=self._population_current,
                    dirty_slots=self._dirty_slots, bench_dirty=self._bench_dirty,
                    placement_pending=self._placement_pending, pending_move=self._pending_move,
                    excluded_moves=self._excluded_moves()),
                self._preparation_attempts, self._preparation_moves)

    def _population_conflict(self, known=None):
        if known is None:
            known = sum(o.state == SlotState.KNOWN and observation_identity(o) is not None
                        for area in ("on_field", "off_field") for o in self._observations[area])
        if known > self.max_team_size:
            return "population_capacity_conflict"
        if self._population_current is not None and (
                known > self._population_current or self._population_current > self.max_team_size):
            return "population_observation_conflict"
        return None

    def _recover_preparation_observations(self, reason):
        # 仅恢复缺失证据；可靠备战区角色无须再次执行完整 OCR。
        if reason in {"purchase_recheck_unknown", "purchase_transaction_unconfirmed"}:
            ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
            if ledger.get("pending") is not None:
                # 该收据独占一次库存补读机会，通用整备恢复不得清除收据或重复读取。
                return
            names = set(self._purchase_pending_names)
            if names:
                active = self._shopping_active
                self._shopping_active = True  # 补核收据期间禁止触发补给或事件输入。
                try:
                    self._recheck_purchased_characters(names)
                finally:
                    self._shopping_active = active
            elif self._bench_dirty:
                self.get_in_hand_area(True)
            return
        if (reason in {"backend_layout_not_confirmed", "backend_identity_not_confirmed"}
                or not self._layout_valid or self._backend_unknown_slots
                or any(observation_identity(obs) is None for obs in self._observations["off_field"])):
            self.refresh_backend_character(equip=False, recover_layout=True)
            if (not self._layout_valid or self._backend_unknown_slots
                    or time.monotonic() >= self._formation_deadline):
                return
            # 后台补读不代表前台和备战席的缺口已经完成。
            # 继续使用原截止时间，不能为这次恢复重开整备额度。
        if reason == "pending_move_unresolved":
            # 现有端点凭据交给归并；仍缺失时才在期限内补读。
            # 此处全量扫描会重复该恢复。
            return
        if reason in {"no_confirmed_frontline", "population_capacity_conflict",
                      "population_observation_conflict"}:
            if reason.startswith("population_"):
                self._invalidate_roster_evidence(reason)
            self.refresh_character(equip=False)
        else:
            for area in ("on_field", "off_field"):
                for i, old in enumerate(tuple(self._observations[area])):
                    self._check_stop()
                    if time.monotonic() >= self._formation_deadline:
                        return
                    if observation_identity(old) is None or (
                            old.state == SlotState.KNOWN and old.stars is None and not old.character.is_npc):
                        self._set_observation(area, self._observe_slot(
                            area, i, count_stars=True, use_backup_ocr=area == "off_field"))
            self._reconcile_placed()
            self._confirm_main_c_fielded()
        if time.monotonic() >= self._formation_deadline:
            return
        if self._bench_dirty or any(observation_identity(o) is None or (
                o.state == SlotState.KNOWN and o.stars is None and not o.character.is_npc)
                for o in self._observations["in_hand"]):
            self.get_in_hand_area(True)
        self._complete_incremental_field_observation()

    def _preparation_hard_blocker(self, *, reward_fast=False, skip_reward=False):
        """预算检查前后及复用就绪缓存前，均使用同一套事实核实规则。"""
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        if ledger.get("pending") is not None:
            return "purchase_transaction_unconfirmed"
        if self._placement_pending or self._pending_move is not None:
            return "pending_move_unresolved"
        if self._form_change_pending:
            return "form_change_not_confirmed"
        if (self._runtime_node_pending or self._selection_event_pending is not None
                or self._equipment_choice_pending is not None
                or getattr(self, "_supply_unknown_pending", None) is not None):
            return "page_action_not_confirmed"
        if skip_reward:
            # 跳过按钮不发起真实战斗，不需要可出战阵容；待确认输入仍须先结清。
            return None
        if not self._layout_valid:
            return "backend_layout_not_confirmed"
        if not self._backend_identity_ready():
            return "backend_identity_not_confirmed"
        if not reward_fast:
            if self._purchase_pending_names or self._bench_dirty:
                return "purchase_recheck_unknown"
            if self._unknown_field_gaps() or any(area in ("on_field", "off_field")
                    for area, _ in self._dirty_slots):
                return "field_observation_not_confirmed"
        return None

    def _assess_preparation(self):
        hard_reason = self._preparation_hard_blocker()
        if hard_reason:
            return PreparationResult(Readiness.BLOCKED, hard_reason, gaps=self._unknown_field_gaps())
        self._complete_incremental_field_observation()
        if getattr(self, "_preparation_optimization_finished", False):
            return self._assess_existing_roster()
        # 这里评估记录的证据，不读取实时屏幕；
        # 在任何决策输入变化前，与战斗门槛和日志共享结果。
        key = (self.formation_config, self._snapshot_revision,
               self._preparation_recovery_signature(), self._formation_plan_incomplete,
               self.main_c, self.main_c_first_fielded_confirmed, self._backend_identity_ready())
        cached = self._preparation_assessment_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        result = self._evaluate_preparation()
        self._preparation_assessment_cache = (key, result)
        return result

    def _evaluate_preparation(self):
        gaps = []
        field_gaps = self._unknown_field_gaps()
        hard_reason = self._preparation_hard_blocker()
        if hard_reason:
            return PreparationResult(Readiness.BLOCKED, hard_reason, gaps=field_gaps)
        if not self._layout_valid:
            return PreparationResult(Readiness.BLOCKED, "backend_layout_not_confirmed", gaps=field_gaps)
        if self._placement_pending or self._pending_move is not None:
            return PreparationResult(Readiness.BLOCKED, "pending_move_unresolved", gaps=field_gaps)
        if not self._backend_identity_ready():
            return PreparationResult(Readiness.BLOCKED, "backend_identity_not_confirmed", gaps=field_gaps)
        if self._formation_plan_incomplete or self._formation_successor_prefix_pending:
            return PreparationResult(Readiness.BLOCKED, "formation_plan_incomplete", gaps=field_gaps)
        if not self._confirmed_frontline():
            return PreparationResult(Readiness.BLOCKED, "no_confirmed_frontline", gaps=field_gaps)
        if self._main_c_in_hand():
            return PreparationResult(Readiness.BLOCKED, "main_c_waiting_for_placement", gaps=field_gaps)
        known_count = sum(o.state == SlotState.KNOWN and observation_identity(o) is not None
                          for area in ("on_field", "off_field") for o in self._observations[area])
        conflict = self._population_conflict(known_count)
        if conflict:
            return PreparationResult(Readiness.BLOCKED, conflict, gaps=field_gaps)
        effective = self._effective_formation()
        stage = effective.stage
        desired = set(stage.on_field + stage.off_field) if stage else set()
        if effective.gaps:
            return PreparationResult(Readiness.BLOCKED, "effective_target_unknown", gaps=effective.gaps + field_gaps)
        for role, evaluation in self._role_evaluations().items():
            if evaluation.state == "satisfied":
                continue
            gaps.append(f"role:{role}:{evaluation.state}:{evaluation.reason}")
            if self._role_placement_unresolved(evaluation) or evaluation.on_missing == "block":
                return PreparationResult(Readiness.BLOCKED, "role_not_ready", gaps=tuple(gaps) + field_gaps)
        missing = sorted(desired - {o.character.name for area in ("on_field", "off_field")
                                   for o in self._observations[area] if o.state == SlotState.KNOWN})
        if missing:
            gaps.append("stage_missing:" + ",".join(missing))
        required_region_gap = False
        if stage is not None:
            for area in ("on_field", "off_field"):
                present = {o.character.name for o in self._observations[area]
                           if o.state == SlotState.KNOWN and observation_identity(o) is not None}
                expected = set(getattr(stage, area)) - present
                misplaced = [o.character.name for other in ("on_field", "off_field", "in_hand")
                             if other != area for index, o in enumerate(self._observations[other])
                             if other != "in_hand" or index not in self._timed_deployment_slots
                             if observation_identity(o) is not None and o.state == SlotState.KNOWN
                             and o.character.name in expected]
                if misplaced:
                    gaps.append("target_area:" + area + ":" + ",".join(misplaced))
                    required = set(effective.assignments.values()) | {
                        rule.name for rule in self.formation_config.position_rules
                        if rule.area == area and rule.name in getattr(stage, area)}
                    required_region_gap = required_region_gap or bool(set(misplaced) & required)
        if self._population_current is not None and self._population_current < self.max_team_size:
            gaps.append(f"population:{self._population_current}/{self.max_team_size}")
        held_missing = any(o.state == SlotState.KNOWN and observation_identity(o) is not None
                           and not o.character.is_locked and not o.character.is_npc and not getattr(o.character, "is_hidden", False)
                           and o.character.name in missing and index not in self._timed_deployment_slots
                           for index, o in enumerate(self._observations["in_hand"]))
        if field_gaps and held_missing and known_count < self.max_team_size:
            return PreparationResult(Readiness.BLOCKED, "deployment_target_unknown",
                                     gaps=tuple(gaps) + field_gaps)
        if required_region_gap:
            return PreparationResult(Readiness.BLOCKED, "effective_target_not_placed", gaps=tuple(gaps))
        moves = plan_formation_sequence(self.formation_config, stage, self._observations,
                                       self.max_team_size, (), excluded_moves=self._excluded_moves())
        if moves:
            return PreparationResult(Readiness.BLOCKED, "safe_improvement_remaining", gaps=tuple(gaps))
        return PreparationResult(Readiness.DEGRADED if gaps else Readiness.READY,
                                 "confirmed_gaps" if gaps else "roster_confirmed", gaps=tuple(gaps))

    @contextmanager
    def _pause_formation_for_auxiliary(self):
        """出售和事件耗时从常规布阵计时中扣除，但计入总时限。购物已单独补偿，嵌套调用不得重复补偿。一次性收尾按实际经过时间计。
        """
        outer = not getattr(self, "_formation_auxiliary_active", False)
        started = time.monotonic()
        deadline = self._formation_deadline
        credit = (outer and deadline is not None and deadline > started
                  and getattr(self, "_shopping_clock_started", None) is None
                  and not getattr(self, "_purchase_finish_used", False))
        if outer:
            self._formation_auxiliary_active = True
        try:
            yield
        finally:
            if outer:
                self._formation_auxiliary_active = False
            if credit and self._formation_deadline == deadline:
                self._formation_deadline = min(self._preparation_deadline,
                    deadline + time.monotonic() - started)

    def _try_purchase_finish(self):
        now = time.monotonic()
        if (not getattr(self, "_post_purchase_placement_pending", False)
                or getattr(self, "_preparation_optimization_finished", False)
                or getattr(self, "_purchase_finish_used", False)
                or self._preparation_deadline is None or now >= self._preparation_deadline
                or self._formation_deadline is None or now < self._formation_deadline
                or self._preparation_attempts >= self.preparation_budget["actions"]
                or self._placement_pending or self._pending_move is not None):
            return False
        names = {self.main_c} if self._main_c_in_hand() else set()
        for evaluation in self._role_evaluations().values():
            if self._role_placement_unresolved(evaluation):
                names.update(evaluation.bench_candidates)
        if not names:
            return False
        self._purchase_finish_used = True
        self._purchase_finish_names = names
        self._formation_plan = ()
        self._purchase_finish_deadline = min(self._preparation_deadline, now + 60)
        self._formation_deadline = self._purchase_finish_deadline
        self._purchase_finish_attempt_limit = min(self.preparation_budget["actions"],
                                                  self._preparation_attempts + 3)
        logger.warning(f"[购后收尾] 本准备期仅一次，最多60秒/3次移动，目标={sorted(names)}")
        return True

    def _purchase_finish_exhausted(self):
        return (getattr(self, "_purchase_finish_used", False)
                and (time.monotonic() >= self._purchase_finish_deadline
                     or self._preparation_attempts >= self._purchase_finish_attempt_limit))

    def _preparation_budget_spent(self):
        if (not getattr(self, "_preparation_optimization_finished", False)
                and self._preparation_deadline is None and self._formation_deadline is None
                and not getattr(self, "_purchase_finish_used", False)):
            return False
        now = time.monotonic()
        return (getattr(self, "_preparation_optimization_finished", False)
                or (self._preparation_deadline is not None and now >= self._preparation_deadline)
                or (self._formation_deadline is not None and now >= self._formation_deadline)
                or self._purchase_finish_exhausted())

    def _assess_existing_roster(self):
        """运营优化结束后，是否允许出战取决于实际的出战安全证据。"""
        # 补读可能恰好跨过期限；先消费已取得的证据，不重启 OCR/布局扫描。
        self._reconcile_pending_move_evidence()
        gaps = self._unknown_field_gaps()
        dirty = any(area in ("on_field", "off_field") for area, _ in self._dirty_slots)
        desired = self._evaluate_preparation()
        reason = (self._preparation_hard_blocker() or
                  ("formation_plan_incomplete" if self._formation_successor_prefix_pending else
                  "field_observation_not_confirmed" if gaps or dirty else
                  "no_confirmed_frontline" if not self._confirmed_frontline() else
                  self._population_conflict()))
        if reason:
            if desired.state == Readiness.BLOCKED:
                # 超时仍保留当前硬性缺口及角色职责，不让通用的场地未知
                # 描述覆盖最初阻止就绪的原因。
                return replace(desired, reason="preparation_time_budget", blocked_reason=desired.reason)
            return PreparationResult(Readiness.BLOCKED, "preparation_time_budget",
                                     gaps=gaps, blocked_reason=reason)
        return replace(desired, state=Readiness.DEGRADED, reason="budget_finished_continue_battle",
                       blocked_reason="")

    def prepare_for_battle(self):
        """有界的观测、布阵、确认流程，由所有入口共用。"""
        self._begin_preparation()
        if self._health_roi is not None and self._last_preparation_result is None:
            self._last_health_read = self._vision.read_squad_health(self._health_roi)
        if self._formation_deadline is None:
            self._formation_deadline = min(self._preparation_deadline,
                time.monotonic() + self.preparation_budget["seconds"])
        self._try_purchase_finish()
        recovery_baseline = recovery_reason = None
        for _ in range(self.preparation_budget["recoveries"] + 2):
            self._check_stop()
            ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
            if ledger.get("pending") is not None:
                result = PreparationResult(Readiness.BLOCKED, "purchase_transaction_unconfirmed",
                                           gaps=self._unknown_field_gaps())
                break
            self._try_purchase_finish()
            if time.monotonic() >= self._formation_deadline or self._purchase_finish_exhausted():
                self._preparation_optimization_finished = True
                result = self._assess_existing_roster()
                if result.state != Readiness.BLOCKED:
                    logger.info(f"[整备收尾] 预算已用尽，跳过后续运营，使用已确认阵容出战；攻略缺口={result.gaps}")
                break
            if not self._layout_valid:
                result = PreparationResult(Readiness.BLOCKED, "backend_layout_not_confirmed",
                                           gaps=self._unknown_field_gaps())
            elif ((self._placement_pending or self._pending_move is not None)
                    and not self._resolve_pending_move()):
                result = PreparationResult(Readiness.BLOCKED, "pending_move_unresolved",
                                           gaps=self._unknown_field_gaps())
            else:
                if self._bench_dirty:
                    self.get_in_hand_area(True)
                self._refresh_dirty_field()
                previous_capacity = self.max_team_size
                self.update_max_team_size()
                if self.max_team_size != previous_capacity:
                    # 容量变化可能增减后台槽位；先认证当前布局，再允许规划拖拽。
                    previous_layout = self._layout_revision
                    self.refresh_backend_character(equip=False)
                    if self._layout_valid and self._layout_revision != previous_layout:
                        self.update_max_team_size()
                # 拖拽会使人口缓存失效，须在此前检查冲突。
                if not self._population_conflict():
                    # 首次主 C 可能要等本次备战席扫描完成后才能确认。
                    self._try_purchase_finish()
                    self.place_character()
                    if self._population_current is None and time.monotonic() < self._formation_deadline:
                        self.update_max_team_size()
                result = self._assess_preparation()
            if result.state != Readiness.BLOCKED:
                break
            signature = self._preparation_recovery_signature()
            if (recovery_baseline == signature and recovery_reason == result.reason
                    and not (result.reason in {"backend_layout_not_confirmed", "backend_identity_not_confirmed"}
                             and self._preparation_recoveries < self.preparation_budget["recoveries"])):
                result = replace(result, reason="preparation_no_progress", blocked_reason=result.reason)
                logger.warning(f"[整备恢复] 补读后无新增有效证据，原因={result.blocked_reason} 缺口={result.gaps}")
                break
            if (self._preparation_recoveries >= self.preparation_budget["recoveries"]
                    or time.monotonic() >= self._formation_deadline):
                if self._try_purchase_finish():
                    continue
                if time.monotonic() >= self._formation_deadline:
                    result = replace(result, reason="preparation_time_budget", blocked_reason=result.reason)
                break
            self._preparation_recoveries += 1
            recovery_baseline, recovery_reason = signature, result.reason
            logger.info(f"[整备恢复] 第{self._preparation_recoveries}次补读，原因={result.reason} 缺口={result.gaps}")
            self._recover_preparation_observations(result.reason)
        if self._preparation_budget_spent():
            self._preparation_optimization_finished = True
            result = self._assess_existing_roster()
            rechecked = (self._recover_expired_preparation()
                if self._preparation_deadline is not None
                and time.monotonic() >= self._preparation_deadline else None)
            if rechecked is not None:
                result = rechecked
        self._last_preparation_result = replace(result, moves=self._preparation_moves,
            attempts=self._preparation_attempts, recoveries=self._preparation_recoveries)
        logger.info(f"[整备检查] {self._last_preparation_result} "
                    f"观察版本={self._snapshot_revision} 布局版本={self._layout_revision}")
        if result.state == Readiness.BLOCKED:
            if (not self._layout_valid or result.reason == "backend_layout_not_confirmed"
                    or result.blocked_reason == "backend_layout_not_confirmed"):
                self._vision.capture_layout_failure("backend_layout_not_confirmed", terminal=True)
            sample = self._vision.capture_sample("preparation_blocked",
                {"evidence": result.reason + ";cause=" + result.blocked_reason + ";" + ";".join(result.gaps)}, critical=True)
            logger.error(f"[整备检查] 未确认就绪，截图={sample} "
                         f"采样原因={self._vision.last_sample_reason}")
        return self._last_preparation_result

    def _record_battle_screen(self, screen):
        outcome = getattr(screen, "outcome", "unknown")
        if outcome in ("success", "failure"):
            newly_confirmed = self._last_battle_outcome != outcome
            self._last_battle_outcome = outcome
            if newly_confirmed:
                self._record_checkpoint(phase="settlement", last_outcome=outcome,
                                        last_battle_outcome=outcome, pending_actions=[])
        if screen.state in {"result_ready", "result_animation"}:
            self._finish_result_observation(screen)

    def _finish_result_observation(self, screen=None, *, template=False, context=False, departed=False):
        """离开本场结算前补读血量；胜负与页面身份分别认证。"""
        self._check_stop()
        if departed:
            if self._last_health_read is None or self._last_health_read.current is None:
                self._result_health_status = {"state": "failed" if self._health_read_attempts else "skipped",
                    "reason": (self._last_health_read.reason if self._last_health_read is not None
                        else "page_departed_before_health"), "page_departed": True,
                    "attempts": self._health_read_attempts}
                logger.info("[结算血量] 页面已交接，保留未知；不在后续页面读取旧ROI")
            return
        ocr_result = (getattr(screen, "state", None) in {"result_ready", "result_animation"}
            and getattr(screen, "outcome", "unknown") in {"success", "failure"})
        if not (ocr_result or template and context):
            self._result_health_status = {"state": "not_attempted", "reason": "result_page_not_authenticated",
                "attempts": self._health_read_attempts, "page_state": getattr(screen, "state", "unknown"),
                "result_text": getattr(screen, "raw_text", "")[:480]}
            logger.debug(f"[结算血量] {self._result_health_status}")
            return
        if (self._health_read_attempts >= 2 or self._last_health_read is not None
                and self._last_health_read.current is not None):
            return
        expected_outcome = getattr(screen, "outcome", "unknown")

        def same_result_page(frame):
            self._check_stop()
            observed = self._vision.read_battle_screen(frame)
            if observed.state in TERMINAL_STATES:
                return False
            outcome = getattr(observed, "outcome", "unknown")
            if (expected_outcome in {"success", "failure"} and outcome in {"success", "failure"}
                    and expected_outcome != outcome):
                return False
            if (observed.state in {"result_ready", "result_animation"}
                    and outcome in {"success", "failure"}):
                return True
            return bool(template and context and
                self._locate_page_template(CWIMG.CONTINUE, frame) is not None)

        self._health_read_attempts += 1
        self._last_health_read = self._vision.read_squad_health(
            RESULT_HEALTH_ROI, page_validator=same_result_page)
        self._result_health_status = {"state": "confirmed" if self._last_health_read.current is not None else "failed",
            "reason": self._last_health_read.reason, "attempts": self._health_read_attempts,
            "current": self._last_health_read.current, "outcome": self._last_battle_outcome,
            "page_evidence": "stable_result_template_context" if template else getattr(screen, "evidence", ""),
            "result_text": getattr(screen, "raw_text", "")[:480]}
        logger.info(f"[结算血量] {self._result_health_status}")

    def _record_execution_stop(self, status):
        if (self._session_store is not None and self._session_store.checkpoint is not None
                and not self._session_store.checkpoint.finalized):
            self._record_checkpoint(phase="stopped", execution_status=status)

    def _record_started_resume(self, run_id):
        """恢复的游戏循环即将进入时，再更新执行状态。"""
        store = self._session_store
        checkpoint = store.checkpoint if store is not None else None
        if (not self.is_running or self._startup_failed or self.is_game_over
                or self._checkpoint_write_failed or checkpoint is None
                or checkpoint.run_id != run_id or checkpoint.finalized or checkpoint.terminal_outcome != "unknown"
                or checkpoint.phase not in {"recovering", "preparation", "ready"}
                or checkpoint.execution_status not in {"stopped", "error"}
                or checkpoint.pending_actions or checkpoint.pending_battle_id is not None
                or checkpoint.season_event_receipt is not None or self._season_event_receipt is not None
                or self._pending_move is not None or self._pending_battle_id is not None
                or active_investment_receipt(self) is not None):
            return
        self._check_stop()
        if store._read()[0] != checkpoint:
            store.checkpoint = None
            raise RuntimeError("续跑启动完成前存档已变化，保留磁盘记录")
        self._check_stop()
        if not self._record_checkpoint(execution_status="running", require_current=True):
            if store._read()[0] != checkpoint:
                store.checkpoint = None
                raise RuntimeError("续跑状态保存期间存档已变化，保留磁盘记录")
            store.checkpoint = checkpoint  # 避免后续写盘把未提交的状态发布出去。

    def _stable_terminal_screen(self, first):
        if first.state not in TERMINAL_STATES:
            return None
        self._check_stop()
        self.operator.sleep(0.3)
        second = self._vision.read_battle_screen()
        self._check_stop()
        a, b = getattr(first, "terminal_point", None), getattr(second, "terminal_point", None)
        if (second.state != first.state or second.outcome != first.outcome or a is None or b is None
                or max(abs(a[i] - b[i]) for i in (0, 1)) > 0.01):
            return None
        return second

    def _record_terminal_screen(self, screen):
        self._confirm_completed_battle("stable_terminal:" + screen.state)
        changes = dict(phase="terminal_navigation", execution_status="running",
                       terminal_navigation_step=screen.state,
                       terminal_evidence=screen.evidence,
                       confirmed_event="terminal_page:" + screen.state,
                       pending_actions=["确认终局页面操作与返回主菜单"])
        if not self._record_checkpoint(**changes):
            raise RuntimeError("已认证终局页面的证据保存失败，保留页面，不推进结算")
        if screen.state == "final_summary" and screen.outcome in ("success", "failure"):
            if not self._record_checkpoint(
                    terminal_outcome="won" if screen.outcome == "success" else "lost",
                    last_battle_outcome=screen.outcome,
                    confirmed_event="terminal:" + screen.outcome):
                raise RuntimeError("终局胜负证据保存失败，保留页面，不推进结算")
            self._last_battle_outcome = screen.outcome

    def _lookup_known_character(self, name):
        char = Characters.get_character(name)
        if char is None or char.is_locked or (char.cost <= 0 and not char.is_npc):
            return None
        # 不能把此前注册的 OCR 噪声当成真实角色定义。
        if name.strip().isdecimal() and name.strip() != Characters.username:
            return None
        return char

    def _area_name(self, characters):
        for name in ("on_field", "off_field", "in_hand"):
            if characters is getattr(self, name + "_character"):
                return name
        raise ValueError("未知角色区域")

    @staticmethod
    def _complete_slot_observation(observation):
        if observation_identity(observation) is None:
            return False
        return (observation.state != SlotState.KNOWN or observation.character.is_npc
                or type(observation.stars) is int and 1 <= observation.stars <= 3)

    def _record_slot_evidence(self, area_type, observation, *, observed_at=None):
        """登记一次真实读取，绝不以缓存对象、人口或逻辑空场刷新时效。"""
        key = (area_type, observation.slot_index)
        pending = self._pending_move
        if pending is not None and key in (pending["source"], pending["target"]):
            receipts = pending.setdefault("endpoint_evidence", {})
            receipts.pop(key, None)
            # 移动身份确认与完整星级扫描不同；同名交换仍由 classify_move 核对星级。
            if (pending.get("evidence_after") is not None
                    and observation_identity(observation) is not None
                    and observation.evidence in {"name_match", "empty_detector", "two_empty_frames",
                                                 "backend_ordinary_panel_review", "backend_empty_review",
                                                 PORTRAIT_EVIDENCE, BENCH_ITEM_EVIDENCE}):
                read_at = time.monotonic() if observed_at is None else observed_at
                if read_at >= pending["evidence_after"]:
                    receipts[key] = (observation, read_at, self._layout_revision,
                                     getattr(self, area_type + "_area")[observation.slot_index])
        self._slot_evidence.pop(key, None)
        if not self._complete_slot_observation(observation):
            return
        if observation.evidence == "two_frame_locked_support":
            observed_at = self._backend_layout_observed_at
        elif observation.evidence in {"name_match", "empty_detector", "two_empty_frames",
                                      "two_locked_frames", "backend_ordinary_panel_review",
                                      "backend_empty_review", PORTRAIT_EVIDENCE, BENCH_ITEM_EVIDENCE}:
            observed_at = time.monotonic() if observed_at is None else observed_at
        else:
            return
        if observed_at is not None:
            self._slot_evidence[key] = (observation, observed_at)

    def _slot_needs_scan(self, area, index, now=None):
        observation = self._observations[area][index]
        key = (area, index)
        receipt = self._slot_evidence.get(key)
        return (key in self._dirty_slots or not self._complete_slot_observation(observation)
                or receipt is None or receipt[0] is not observation
                or (time.monotonic() if now is None else now) - receipt[1]
                    >= self.preparation_budget["field_refresh_seconds"])

    def _invalidate_roster_evidence(self, reason):
        """未知来源可同时改动任意身份/星级；保留历史，但恢复完整读取。"""
        if not reason.startswith("purchase_recheck"):
            self._mark_reward_transaction_context_change(reason)
        self._slot_evidence.clear()
        self._field_observed_at = self._bench_observed_at = None
        self._bench_dirty = True
        self._purchase_scan_baseline = None
        self._invalidate_backend_layout(reason)
        for area in ("on_field", "in_hand"):
            for index in range(len(self._observations[area])):
                self._set_observation(area, SlotObservation(index, SlotState.UNKNOWN,
                    evidence=reason))
        self._dirty_slots.update((area, index) for area, observations in self._observations.items()
                                 for index in range(len(observations)))
        logger.info(f"[角色证据失效] 来源={reason}，奖励身份/合成影响未知，恢复完整识别")

    # ssyb：分区证据齐备时保留真实时间，避免重复全场扫描。
    def _complete_incremental_field_observation(self):
        """分区真实补读完成后恢复全场标记；不读取画面、不刷新槽位时效。"""
        if self._field_observed_at is not None:
            return False
        if (not self._backend_identity_ready() or self._pending_move is not None
                or self._placement_pending or self._purchase_pending_names
                or self._runtime_node_pending or self._selection_event_pending is not None
                or self._equipment_choice_pending is not None or self._form_change_pending
                or self._population_conflict() is not None):
            return False
        now = time.monotonic()
        observed_times = []
        for area in ("on_field", "off_field"):
            slots = self._observations[area]
            if len(slots) != len(getattr(self, area + "_area")):
                return False
            for index, observation in enumerate(slots):
                if self._slot_needs_scan(area, index, now):
                    return False
                receipt = self._slot_evidence[(area, index)]
                if receipt[1] > now:
                    return False
                observed_times.append(receipt[1])
        if not observed_times:
            return False
        # 保留最早的实际观测时间，无需为旧证据续期。
        self._field_observed_at = min(observed_times)
        logger.debug("[分区识别收尾] 前后台真实观测已齐全，恢复全场标记，不追加扫描")
        return True

    def _set_observation(self, area_type, observation):
        if (observation.state == SlotState.ITEM
                and (area_type != "in_hand" or observation_identity(observation) is None)):
            observation = SlotObservation(observation.slot_index, SlotState.UNKNOWN,
                evidence="invalid_item_evidence", revision=observation.revision)
        reviewed = (getattr(self, "_backend_identity_review_receipts", {}).get(observation.slot_index)
                    if area_type == "off_field" else None)
        if (area_type == "off_field" and observation.slot_index in self._backend_unknown_slots):
            # 只有本轮实际完成的有限身份复核可以解除疑点；普通 OCR、容量或旧空位不能授权。
            receipt = getattr(self, "_backend_identity_review_receipts", {}).get(observation.slot_index)
            if (receipt is not None and receipt[0] is observation
                    and receipt[1:] == (self._layout_revision, self._backend_identity_context())
                    and self._layout_valid
                    and observation.slot_index not in self._backend_support_slots):
                self._backend_unknown_slots.discard(observation.slot_index)
                self._backend_ordinary_slots = tuple(sorted(set(self._backend_ordinary_slots)
                                                          | {observation.slot_index}))
                self._backend_identity_confirmed = not self._backend_unknown_slots
                self._invalidate_backend_identity_dependents(observation.slot_index)
                logger.info(f"[后台身份] 槽={observation.slot_index} 当前准备页两帧普通身份复核完成；"
                            f"剩余疑点={sorted(self._backend_unknown_slots)}")
            else:
                observation = SlotObservation(observation.slot_index, SlotState.UNKNOWN,
                    evidence="backend_identity_unknown", revision=observation.revision)
        self._snapshot_revision += 1
        observations = self._observations[area_type]
        if observation.slot_index >= len(observations):
            observations.extend(SlotObservation(i, SlotState.UNKNOWN)
                                for i in range(len(observations), observation.slot_index + 1))
        observations[observation.slot_index] = observation
        if (reviewed is not None and reviewed[1:] ==
                (self._layout_revision, self._backend_identity_context())
                and observation_identity(reviewed[0]) == observation_identity(observation)
                and self._complete_slot_observation(observation)):
            self._backend_identity_review_receipts[observation.slot_index] = (
                observation, reviewed[1], reviewed[2])
        key = (area_type, observation.slot_index)
        complete = self._complete_slot_observation(observation)
        if observation.state != SlotState.UNKNOWN:
            self._dirty_slots.discard(key)
        receipt = self._slot_evidence.get(key)
        if not complete or receipt is None or receipt[0] is not observation:
            self._slot_evidence.pop(key, None)
        identity = observation_identity(observation)
        if identity is not None:
            # 替换或升级确认后，清除旧角色的拒绝记录。
            for key in tuple(self._fielding_rejections):
                if key[:2] != (area_type, observation.slot_index):
                    continue
                stars_changed = (key[5] is not None and observation.stars is not None
                                 and key[5] != observation.stars)
                if key[4] != identity or stars_changed:
                    self._fielding_rejections.discard(key)
        characters = getattr(self, area_type + "_character")
        if observation.state == SlotState.KNOWN:
            characters[observation.slot_index] = observation.character
        elif observation.state in (SlotState.EMPTY, SlotState.LOCKED, SlotState.ITEM):
            characters[observation.slot_index] = None
        # UNKNOWN 保留历史值，但任何动作都不能使用该值。
        if area_type != "in_hand" and observation.state == SlotState.KNOWN:
            char = observation.character
            char.is_placed = True
            if observation.stars is not None:
                char.stars = max(observation.stars, self._confirmed_field_stars(char.name))

    def _confirmed_field_stars(self, name):
        return max((obs.stars or 0 for area in ("on_field", "off_field")
                    for obs in self._observations[area]
                    if obs.state == SlotState.KNOWN and obs.character.name == name), default=0)

    def _reconcile_placed(self):
        field_observations = self._observations["on_field"] + self._observations["off_field"]
        for char in {id(c): c for c in Characters.characters.values()}.values():
            if any(obs.state == SlotState.KNOWN and obs.character is char for obs in field_observations):
                char.is_placed = True
            elif not any(obs.state == SlotState.UNKNOWN and
                         getattr(self, area + "_character")[i] is char
                         for area in ("on_field", "off_field")
                         for i, obs in enumerate(self._observations[area])):
                char.is_placed = False

    def _invalidate_level(self):
        self._experience_input_revision += 1
        self._level_cache = None

    def _confirm_main_c_fielded(self):
        if not self.main_c or self.main_c_first_fielded_confirmed:
            return self.main_c_first_fielded_confirmed
        if self._pending_move is not None:
            return False
        char = self._lookup_known_character(self.main_c)
        if char is None:
            return False
        areas = ("on_field",) if char.position == Positioning.OnField else (
            ("off_field",) if char.position == Positioning.OffField else ("on_field", "off_field"))
        for area in areas:
            if any(obs.state == SlotState.KNOWN and obs.character.name == self.main_c
                   and obs.evidence != "pending_drag" for obs in self._observations[area]):
                self.main_c_first_fielded_confirmed = True
                logger.info(f"主C {self.main_c} 已确认上阵，恢复当前阶段运营" if self.economy_config is not None
                            else f"主C {self.main_c} 已确认上阵，恢复正常升级条件和刷新门槛 min_coins={self.min_coins}")
                return True
        return False

    def _can_upgrade(self, level):
        self._confirm_main_c_fielded()
        if level is None:
            return False
        if self.main_c and not self.main_c_first_fielded_confirmed and level >= self.main_c_search_level:
            return False
        decision = stage_upgrade_allowed(self.formation_config, self._observations,
                                         level, self._observed_prices)
        if not decision.allowed:
            logger.info(f"阵容升级条件未满足：{decision.reason}")
        return decision.allowed

    def _main_c_in_hand(self):
        return bool(self.main_c and not self.main_c_first_fielded_confirmed and any(
            observation_identity(obs) == ("known", self.main_c) and index not in self._timed_deployment_slots
            for index, obs in enumerate(self._observations["in_hand"])))

    def _buy_experience_batch(self, level, coins, *, target_level, reserve, limit,
                              final_push=False, final_round=False, confirmed_progress=None,
                              expected_price=None, upgrade_confirmed=False):
        requested_target = target_level
        if type(level) is not int or self._coin_shop_open is not True:
            return level, coins, 0, "shop_not_open_after_recheck"
        if not final_round:
            if self.economy_config is not None:
                target_level = min(target_level, self.economy_config.stages[-1].target_level)
            if not final_push:
                if not upgrade_confirmed and not self._can_upgrade(level):
                    return level, coins, 0, "experience_upgrade_gate"
                if self.main_c and not self.main_c_first_fielded_confirmed:
                    target_level = min(target_level, self.main_c_search_level)
                gate = self.formation_config.upgrade_gate if self.formation_config else None
                if gate is not None and level < gate.from_level:
                    target_level = min(target_level, gate.from_level)
        if not reliable_balance(self._last_coin_observation, coins):
            return level, coins, 0, "unknown_coins"
        if final_round and not self._confirmed_open_store_frame(self._capture_page_frame()):
            return level, coins, 0, "shop_not_open_after_recheck"
        price = self._read_action_cost("experience")
        if type(price) is not int or price < 0:
            return level, coins, 0, "unknown_action_cost"
        if expected_price is not None and price != expected_price:
            return level, coins, 0, "final_round_cost_changed"
        if price > 0 and coins - price < reserve:
            return level, coins, 0, "xp_reserve_floor"
        reusable = (confirmed_progress is not None and final_round
                    and confirmed_progress[0] == self._experience_context_key(level))
        progress = (confirmed_progress[1] if reusable
                    else self._experience_progress_at_level(level))
        # 实测正常费用可用于连续操作。免费、折扣或仅使用默认费用时，只授权下一次按键，随后重新读价。
        stable_price = (price == self.SHOP_EXPERIENCE_COST
                        and self._coin_action_costs.get("experience") == price)
        planned = plan_experience_presses(level=level, progress=progress, target_level=target_level,
            coins=coins, reserve=reserve, price=price, stable_price=stable_price, limit=limit)
        if not planned:
            if limit <= 0:
                blocked = "action_limit"
            elif level >= target_level:
                blocked = "target_reached"
            elif progress is None:
                blocked = "experience_unconfirmed"
            elif progress == (0, 0):
                blocked = "level_capped"
            elif VERIFIED_EXPERIENCE_REQUIREMENTS.get(level, progress[1]) != progress[1]:
                blocked = "experience_requirement_conflict"
            else:
                blocked = "experience_plan_invalid"
            affordable = max(0, coins - reserve) // price if price else 1
            logger.info(f"[经验连按] 未输入 F，原因={blocked} L={level} xp={progress} "
                        f"target={target_level} requested_target={requested_target} gold={coins} "
                        f"reserve={reserve} price={price} stable_price={stable_price} limit={limit} "
                        f"affordable={affordable} presses=0 "
                        f"level_ocr={getattr(getattr(self, '_last_level_read', None), 'raw_text', '')!r}")
            return level, coins, 0, "experience_budget" if limit <= 0 else "experience_no_progress"
        logger.info(f"[经验连按] L={level} xp={progress} target={target_level} gold={coins} "
                    f"reserve={reserve} price={price} presses={planned}")
        self._send_experience_presses(planned)
        receipt = self._confirm_experience_batch(level, progress, coins, price, planned)
        if receipt is None:
            return level, coins, planned, "experience_no_progress"
        after_level, after_progress, after_coins, accepted = receipt
        if accepted == planned:
            return after_level, after_coins, accepted, ""
        missing = planned - accepted
        if (not self._confirmed_open_store_frame(self._capture_page_frame())
                or self._read_action_cost("experience") != price
                or self._coin_action_costs.get("experience") != price):
            return after_level, after_coins, accepted, "experience_no_progress"
        logger.info(f"[经验连按] 已确认 {accepted}/{planned} 次，补按 {missing} 次，"
                    f"等级={after_level} 经验={after_progress} 金币={after_coins}")
        self._send_experience_presses(missing)
        receipt = self._confirm_experience_batch(after_level, after_progress, after_coins, price, missing)
        if receipt is None:
            return after_level, after_coins, planned, "experience_no_progress"
        after_level, _, after_coins, retried = receipt
        return after_level, after_coins, accepted + retried, "" if retried == missing else "experience_no_progress"

    def _send_experience_presses(self, presses):
        self._check_stop()
        if (getattr(self, "_reward_fast_page_ledger", None) or {}).get("pending") is not None:
            self._mark_reward_transaction_context_change("later_spending:experience")
        self._experience_input_revision += 1
        self._shop_visibility_revision += 1
        self._coin_action_costs.clear()
        self._population_read_key = None
        self._invalidate_level()
        # 返回 False 时可能已发送部分输入，或松键结果未知。决定是否继续前仍由调用方核对收据。
        try:
            self.operator.press_key("f", presses=presses, interval=0.5)
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            logger.warning(f"[经验连按] 输入状态不确定：{type(error).__name__}，先核对结果")
        self.operator.sleep(0.5)

    def _refresh_shop(self, *, expected_cost=None):
        """按一次 D 前重新核对实测费用，必要时采用恢复后的 S1 预算规则。"""
        self._refresh_cost_before = self._read_action_cost("refresh")
        actual = self._refresh_cost_before
        if type(actual) is not int or actual < 0:
            logger.warning("[刷新输入] 无有效费用预算，保留金币，不发送 D")
            return False
        if expected_cost is not None and actual != expected_cost:
            logger.warning(f"[刷新输入] 费用由 {expected_cost} 变为 {actual}，重新决策前不发送 D")
            return False
        self._check_stop()
        self._coin_action_costs.clear()
        self._shop_visibility_revision += 1
        return bool(self.operator.press_key("d"))

    def _observe_slot(self, area_type, index, count_stars=False, use_backup_ocr=False, *, record_evidence=True):
        observed_at = time.monotonic()
        demo = getattr(self, "_feature_demo", None)
        captured = {} if demo is not None and demo.active_zone is not None else None
        collection_capture = {} if getattr(demo, "collection", None) is not None else None
        options = {"demo_capture": captured} if captured is not None else {}
        if collection_capture is not None:
            options["collection_capture"] = collection_capture
        if not record_evidence:
            options["record_evidence"] = False
        detail = DetailRead(area_type, index) if self._using_fullscreen_demo() else None
        previous = getattr(self, "_fullscreen_slot_detail", None)
        if detail is not None:
            self._fullscreen_slot_detail = detail
        observation = None
        try:
            observation = self._observe_slot_impl(area_type, index, count_stars, use_backup_ocr, **options)
            if (count_stars and observation.state == SlotState.KNOWN
                    and observation.character.name == Characters.Aeon_Aha.name
                    and observation.stars is None):
                # 面板关闭后读取同一个槽位，避免详情遮挡右侧备战席。
                position = getattr(self, area_type + "_area")[index]
                if has_aha_phantasmoon_marker(self._capture_page_frame(), position):
                    # 升格前的阿哈以幻月之力显示成长，阵容仍按一张基础牌计。
                    observation = replace(observation, stars=1)
                    logger.info(f"[角色星级] {area_type}[{index}] 星神★阿哈通过幻月之力标记确认基础星级=1")
        finally:
            if detail is not None:
                self._fullscreen_slot_detail = previous
                detail.finish(self, observation, scope="slot_identity")
        if record_evidence:
            self._record_slot_evidence(area_type, observation, observed_at=observed_at)
            if area_type == 'on_field' and getattr(self, '_protagonist_identity_scan_context', None) is not None:
                self._record_protagonist_identity(observation, observed_at=observed_at)
        if captured:
            demo.compare_detail(self, zone=area_type, index=index, observation=observation, **captured)
        if (collection_capture and collection_capture.get("closed") and collection_capture.get("panel")
                and observation.state == SlotState.KNOWN):
            self._observe_collection_evidence(finish_collection_detail, self, demo,
                collection_capture["capture"], area_type, index, observation, collection_capture["panel"])
        return observation

    def _observe_collection_evidence(self, operation, *args, **options):
        try:
            return operation(*args, **options)
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            self._feature_demo.emit("collection_error", stage=operation.__name__, reason=type(error).__name__)
            return None

    def _collect_verified_inventory_details(self, *slots):
        demo = getattr(self, "_feature_demo", None)
        plan = getattr(demo, "collection", None)
        if plan is None:
            return
        priorities = plan.policy.get("priority_roles", ())
        if priorities and len(slots) > 1:
            def detail_priority(slot):
                area, _, observation = slot
                name = getattr(observation.character, "name", None)
                rank = priority_role_rank(plan.policy, name)
                if rank < len(priorities) and area in (self._observe_collection_evidence(plan.remaining, name) or ()):
                    return rank
                return len(priorities)

            slots = sorted(slots, key=detail_priority)
        for area, index, observation in slots:
            self._observe_collection_evidence(collect_verified_slot_detail, self, demo, area, index, observation)

    def _open_character_detail(self, area):
        scan = getattr(self, "_fullscreen_board_fallback", None)
        if scan is not None:
            scan.detail_attempts += 1
        if self._using_fullscreen_demo():
            self._fullscreen_detail_pending = True
        opened = measure_detail_open(self, area, "character_detail", super()._open_character_detail, area)
        if scan is not None and opened:
            scan.detail_fallback += 1
        return opened

    def _close_character_detail(self):
        closed = super()._close_character_detail()
        if closed and self._using_fullscreen_demo():
            self._fullscreen_detail_pending = False
        return closed

    def _observe_slot_impl(self, area_type, index, count_stars=False, use_backup_ocr=False, *,
                           demo_capture=None, collection_capture=None, record_evidence=True):
        self._check_stop()
        if area_type == "off_field" and not self._layout_valid:
            return SlotObservation(index, SlotState.UNKNOWN, evidence="layout_unconfirmed")
        if area_type == "off_field" and index in self._backend_unknown_slots:
            options = {"collection_capture": collection_capture} if collection_capture is not None else {}
            return self._observe_backend_identity(index, **options)
        if (area_type == "off_field" and index not in self._backend_support_slots
                and index not in self._backend_ordinary_slots):
            return SlotObservation(index, SlotState.UNKNOWN, evidence="backend_slot_not_authenticated")
        area = getattr(self, area_type + "_area")[index]
        previous = self._observations[area_type][index]
        if area_type == "in_hand" and previous.state == SlotState.ITEM:
            # 道具没有角色面板；直接重验当前双帧，禁止点击它来读取角色名字。
            item = self._read_bench_item_observations({index: area}, record_evidence=record_evidence).get(index)
            if item is not None:
                return item
        self._observation_revision += 1
        support = getattr(self, "_backend_support_slots", {}).get(index) if area_type == "off_field" else None
        if support is not None:
            # 布局读取器已在两张当前帧上认证该锁定占位。
            # 它没有普通角色面板或星级面板。
            return SlotObservation(index, SlotState.KNOWN, support, True,
                "two_frame_locked_support", self._observation_revision, None)
        # 始终关闭旧面板，包括身份未知或无需装备的情况。
        closed = self._close_character_detail()
        if demo_capture is not None and closed is not False:
            demo_capture.update(self._feature_demo.begin_detail(self, area_type, index))
        if collection_capture is not None and closed:
            collection_capture["capture"] = self._observe_collection_evidence(begin_collection_detail,
                self, self._feature_demo, area_type, index)
        try:
            if not self._open_character_detail(area):
                return SlotObservation(index, SlotState.UNKNOWN, evidence="click_failed",
                                       revision=self._observation_revision)
            results = self._vision.operator_ocr(from_x=0.775, from_y=0.185, to_x=0.880, to_y=0.258)
            char = parse_character_name(detail_name_rows(results), self._lookup_known_character)
            if (char is None and area_type == 'on_field'
                    and getattr(self, '_protagonist_identity_scan_context', None) is not None):
                from .protagonist_detail import retry_protagonist_detail
                char = retry_protagonist_detail(self, area_type, index, results)
            if char is None and use_backup_ocr:
                backup = self._vision.operator_ocr(from_x=0.775, from_y=0.445, to_x=0.880, to_y=0.486)
                char = parse_character_name(merge_character_name_rows(backup), self._lookup_known_character)
            if char is not None:
                stars = None
                if count_stars and not char.is_npc:
                    boxes = self.operator.locate_all(CWIMG.STAR, from_x=0.83, from_y=0.15,
                                                     to_x=0.87, to_y=0.17, trace=False)
                    valid = []
                    for box in boxes or ():
                        if not any(box.distance(other) < 3 for other in valid):
                            valid.append(box)
                    if 1 <= len(valid) <= 3:
                        stars = len(valid)
                if collection_capture and collection_capture.get("capture") is not None:
                    collection_capture["panel"] = self._observe_collection_evidence(read_collection_panel,
                        self, self._feature_demo, collection_capture["capture"], area_type, index, char, stars)
                return SlotObservation(index, SlotState.KNOWN, char, True, "name_match",
                                       self._observation_revision, stars)
            if area_type == "in_hand":
                item = self._read_bench_item_observations({index: area}, record_evidence=record_evidence).get(index)
                if item is not None:
                    return item
            # 检测器必须提供明确的空位证据；仅 OCR 缺失不能证明空位。
            detector = getattr(self.operator, "currency_wars_slot_is_empty", None)
            empty = detector(area_type, index) if callable(detector) else None
            if empty is None:
                empty = self._vision.slot_is_empty(area_type, index, area)
            if area_type == "off_field" and empty is None:
                layout_reason = getattr(self._vision, "last_slot_reason", "")
                if layout_reason in {"dynamic_layout_unreadable", "dynamic_layout_changed"}:
                    self._defer_backend_layout(layout_reason)
                    return SlotObservation(index, SlotState.UNKNOWN, evidence=layout_reason,
                                           revision=self._observation_revision)
            if empty is True:
                return SlotObservation(index, SlotState.EMPTY, occupied=False,
                                       evidence="empty_detector", revision=self._observation_revision)
            # 场上空位基线持续有效，直到动作以该槽位为目标。
            # 续局也可通过实时 0/N 读数建立同样的基线。
            # 文本冲突会使该基线也失效。
            if (area_type != "in_hand" and previous.state == SlotState.EMPTY
                    and empty is not False
                    and previous.evidence in ("new_game_empty", "zero_population")
                    and not any(str(item[1]).strip() and not str(item[1]).strip().isdecimal()
                                for item in results or ())):
                return SlotObservation(index, SlotState.EMPTY, occupied=False,
                                       evidence=previous.evidence, revision=self._observation_revision)
            reason = ("occupied_name_unknown" if empty is False else
                      getattr(self._vision, "last_slot_reason", "") or "unrecognized_name")
            self._vision.capture_sample("unknown_slot_" + area_type,
                {"area": area_type, "index": index, "evidence": reason, "position": list(area)})
            return SlotObservation(index, SlotState.UNKNOWN, evidence=reason,
                                   revision=self._observation_revision)
        finally:
            closed = self._close_character_detail()
            if collection_capture is not None:
                collection_capture["closed"] = closed

    def _invalidate_backend_identity_dependents(self, index):
        """单槽身份改变仅撤销其证据及依赖计划；不改其他槽对象或真实读取时间。"""
        self._population_current = self._population_read_key = None
        self._effective_targets_key = None
        self._preparation_assessment_cache = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        self._equipment_dirty = True
        self._move_failures.clear()
        self._fielding_rejections = {key for key in self._fielding_rejections
                                    if key[:2] != ("off_field", index)}

    def _backend_identity_context(self):
        preparation_id = getattr(self, "_preparation_id", None)
        if preparation_id is not None:
            checkpoint = getattr(getattr(self, "_session_store", None), "checkpoint", None)
            return (getattr(checkpoint, "run_id", None), preparation_id)
        # 旧夹具尚未真正进入准备期；正式运行以稳定准备期ID为准，绝不关联deadline。
        return (self._cycle_number, self._preparation_round)

    def _backend_new_identity_doubts(self, layout):
        """布局复核不能遗漏其他槽的新疑点；仅当前仍新鲜的真实回执可解释旧角标。"""
        reviews = getattr(self, "_backend_identity_review_receipts", {})
        observations = self._observations["off_field"]
        context = (self._layout_revision, self._backend_identity_context())
        new_doubts = set(layout.unknown_protected_slots) - self._backend_unknown_slots
        return {index for index in new_doubts if not (
            index in range(len(observations)) and index in reviews
            and reviews[index][0] is observations[index]
            and reviews[index][1:] == context
            and index not in layout.protected_slots
            and not self._slot_needs_scan("off_field", index))}

    def _backend_review_layout_matches(self, layout, positions, index):
        return (layout.valid and layout.geometry_valid
                and len(layout.positions) == len(positions)
                and all(abs(a - b) <= 0.002 for old, new in zip(positions, layout.positions)
                        for a, b in zip(old, new))
                and index not in layout.protected_slots
                and set(layout.protected_slots) == set(self._backend_support_slots)
                and not self._backend_new_identity_doubts(layout)
                and (layout.ordinary_count_confirmed or layout.reason == "backend_identity_partial"))

    def _reject_backend_identity_review(self, layout, positions):
        if not layout.valid:
            self._defer_backend_layout("backend_identity_review_layout_unconfirmed")
            return
        geometry_same = (layout.valid and layout.geometry_valid
            and len(layout.positions) == len(positions)
            and all(abs(a - b) <= .002 for old, new in zip(positions, layout.positions)
                    for a, b in zip(old, new)))
        if not geometry_same or layout.reason == "backend_support_profile_unavailable":
            self._invalidate_backend_layout("backend_identity_review_layout_unconfirmed")
            return
        # 新支援头像与当前分类冲突时只隔离改变的身份，未改变槽的观测时效保持不变。
        changed = ((set(layout.protected_slots) ^ set(self._backend_support_slots))
                   | self._backend_new_identity_doubts(layout))
        self._backend_unknown_slots.update(changed)
        self._backend_identity_confirmed = False
        self._backend_ordinary_slots = tuple(i for i in self._backend_ordinary_slots if i not in changed)
        self._backend_support_slots = {i: char for i, char in self._backend_support_slots.items()
                                       if i not in changed}
        for index in changed:
            self._invalidate_backend_identity_dependents(index)
            self._set_observation("off_field", SlotObservation(index, SlotState.UNKNOWN,
                evidence="backend_support_identity_conflict"))

    def _read_backend_review_panel(self, frame, *, position=None):
        """姓名、星级和页面必须来自同一新鲜帧，不使用过去的角色面板。"""
        import pyscreeze
        if frame is None or self._observe_page_frame(frame, full_navigation=False) != ("preparation", None):
            return None
        width, height = frame.size
        crop = frame.crop((round(.775 * width), round(.185 * height),
                           round(.880 * width), round(.258 * height)))
        rows = self._vision._engine_ocr(crop.convert("L"), minimum_confidence=0.9)
        char = parse_character_name(detail_name_rows(rows), self._lookup_known_character)
        if char is None or char.is_npc or char.is_locked:
            return None
        pixels = frame.crop((round(.83 * width), round(.15 * height),
                             round(.87 * width), round(.17 * height)))
        template = load_match_template(CWIMG.STAR, pyscreeze.GRAYSCALE_DEFAULT)
        matches = []
        try:
            for box in pyscreeze.locateAll(template, pixels,
                    grayscale=pyscreeze.GRAYSCALE_DEFAULT, confidence=self.operator.tm_confidence):
                self._check_stop()
                if not any(abs(box.left - other.left) < 3 and abs(box.top - other.top) < 3
                           for other in matches):
                    matches.append(box)
        except pyscreeze.ImageNotFoundException:
            pass
        if 1 <= len(matches) <= 3:
            return char, len(matches)
        if (char.name == Characters.Aeon_Aha.name and position is not None
                and has_aha_phantasmoon_marker(frame, position)):
            return char, 1
        return None

    def _observe_backend_identity(self, index, *, collection_capture=None):
        """疑点槽只允许一次面板打开、两帧身份读取；复核期间仍禁止拖拽和出售。"""
        unknown = SlotObservation(index, SlotState.UNKNOWN, evidence="backend_identity_unknown")
        if not self._layout_valid or index in self._backend_support_slots:
            return unknown
        if not self._set_shop_open(False):
            return unknown
        positions, revision = tuple(self.off_field_area), self._layout_revision
        context = self._backend_identity_context()
        before = self._vision.read_backend_layout(positions)
        if not self._backend_review_layout_matches(before, positions, index):
            self._reject_backend_identity_review(before, positions)
            return unknown
        observed = None
        try:
            if self._observe_page_frame(self._capture_page_frame(), full_navigation=False) != ("preparation", None):
                return unknown
            self.operator.click_point(.5, .5, trace=False)
            # 明确双帧空位也可解除疑点；单次检测器或 OCR 空白不构成空位证据。
            empty_frames = []
            for frame_index in range(2):
                if frame_index:
                    self.operator.sleep(.15)
                frame = self._capture_page_frame()
                if self._observe_page_frame(frame, full_navigation=False) != ("preparation", None):
                    return unknown
                empty_frames.append(frame)
            empty = self._vision._slot_is_empty("off_field", index, positions[index],
                frame_source=lambda number: empty_frames[number], identity_review=True)
            if empty is None and self._vision.last_slot_reason in {
                    "dynamic_layout_unreadable", "dynamic_layout_changed"}:
                self._defer_backend_layout(self._vision.last_slot_reason)
                return unknown
            if empty is True:
                self._observation_revision += 1
                observed = SlotObservation(index, SlotState.EMPTY, occupied=False,
                    evidence="backend_empty_review", revision=self._observation_revision)
            else:
                scan = getattr(self, "_fullscreen_board_fallback", None)
                if scan is not None:
                    scan.detail_attempts += 1
                if collection_capture is not None:
                    collection_capture["capture"] = self._observe_collection_evidence(begin_collection_detail,
                        self, self._feature_demo, "off_field", index, local_pair=tuple(empty_frames))
                if not measure_detail_open(self, positions[index], "backend_identity", self.operator.click_point,
                                           *positions[index], after_sleep=.2, trace=False):
                    return unknown
                first_panel = self._capture_page_frame()
                first = self._read_backend_review_panel(first_panel, position=positions[index])
                self.operator.sleep(.15)
                self._check_stop()
                second_panel = self._capture_page_frame()
                second = self._read_backend_review_panel(second_panel, position=positions[index])
                if scan is not None and (first is not None or second is not None):
                    scan.detail_fallback += 1
                if (first is None or second is None
                        or first[0].name != second[0].name or first[1] != second[1]):
                    return unknown
                self._observation_revision += 1
                observed = SlotObservation(index, SlotState.KNOWN, second[0], True,
                    "backend_ordinary_panel_review", self._observation_revision, second[1])
                if collection_capture and collection_capture.get("capture") is not None:
                    collection_capture["panel"] = self._observe_collection_evidence(read_collection_panel,
                        self, self._feature_demo, collection_capture["capture"], "off_field", index,
                        second[0], second[1], panels=((first_panel, first), (second_panel, second)))
        finally:
            # 读取期间页面可能已离开；仅当前准备页仍可授权关面板坐标。
            if self._observe_page_frame(self._capture_page_frame(), full_navigation=False) == ("preparation", None):
                closed = self.operator.click_point(.5, .5, trace=False)
                if collection_capture is not None:
                    collection_capture["closed"] = closed
            else:
                self._layout_valid = self._backend_identity_confirmed = False
        if (not self._set_shop_open(False) or revision != self._layout_revision
                or context != self._backend_identity_context()):
            return unknown
        after = self._vision.read_backend_layout(positions)
        if not self._backend_review_layout_matches(after, positions, index):
            self._reject_backend_identity_review(after, positions)
            return unknown
        if not hasattr(self, "_backend_identity_review_receipts"):
            self._backend_identity_review_receipts = {}
        self._backend_identity_review_receipts[index] = (observed, revision, context)
        return observed

    def _partial_store_context(self):
        window = self.operator.window_context
        return (window.width, window.height, tuple(self.store_area), self._layout_revision,
                self._shop_visibility_revision, getattr(self, "_reward_transaction_epoch", 0))

    def _confirmed_open_store_frame(self, frame):
        phase, fold = self._observe_page_frame(frame, full_navigation=False)
        self._check_stop()
        if phase == "preparation" and fold is not None:
            return True
        self._shop_visibility_revision += 1
        return False

    def _review_partial_store(self, offer, frame, crop, results, context, *, metrics=None, strict=False,
                              foreground_confirmed=False):
        """补读同一张已认证商店帧上的未知槽，保留其余槽原有证据。"""
        if (not foreground_confirmed and not self._confirmed_open_store_frame(frame)
                or context != self._partial_store_context()):
            return ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
        unresolved = set(offer.unresolved_slots)
        cards = list(offer.cards)
        demo = getattr(self, "_feature_demo", None)
        strict = strict or (demo is not None and demo.verified)
        origin = round(.19 * frame.width)
        slot_bounds = {}
        for slot, left, right in store_slot_review_bounds(results, self.store_area, frame.width, unresolved):
            self._check_stop()
            slot_bounds[slot] = (left - origin, right - origin)
            try:
                roi = crop.crop((left - origin, 0, right - origin, crop.height))
                rows = (metrics.read(self._vision._engine_ocr, roi) if metrics is not None
                        else self._vision._engine_ocr(roi))
                card = scan_store_slot(rows, self._lookup_known_character,
                    self.store_area, frame.width, slot, left, right, roi.height)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.debug(f"[商店识别] 槽位={slot} 局部补读未完成：{type(error).__name__}")
                continue
            if card is not None and (not strict or permits_store_feature_name(results,
                    self._lookup_known_character, card.character.name, *slot_bounds[slot], crop.height, cropped=False)):
                cards.append(card)
                unresolved.remove(slot)
        if unresolved:
            # 有些长名只在整行视野内读全。整行彩色若漏掉任何原占用槽，
            # 或已有名称、价格冲突，不能把该页当作已补全。
            try:
                rows = (metrics.read(self._vision._engine_ocr, crop, whole_row=True) if metrics is not None
                        else self._vision._engine_ocr(crop))
                color_offer = scan_store_cards(rows,
                    self._lookup_known_character, self.store_area, frame.width)
                color_cards = {card.slot_index: card for card in color_offer.cards}
                if (color_offer.state == ShopState.READY and not color_offer.unresolved_slots
                        and unresolved <= color_cards.keys()
                        and not any(item.slot_index in color_cards for item in offer.items)
                        and (not strict or all(slot in slot_bounds and permits_store_feature_name(results,
                            self._lookup_known_character, color_cards[slot].character.name,
                            *slot_bounds[slot], crop.height, cropped=False) for slot in unresolved))
                        and all(card.slot_index in color_cards
                            and card.character.name == color_cards[card.slot_index].character.name
                            and (card.price is None or color_cards[card.slot_index].price in (None, card.price))
                            for card in cards)):
                    for card in cards:
                        if card.price is not None or color_cards[card.slot_index].price is None:
                            color_cards[card.slot_index] = card
                    cards = list(color_cards.values())
                    unresolved.clear()
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.debug(f"[商店识别] 彩色补读未完成：{type(error).__name__}")
        self._check_stop()
        if context != self._partial_store_context():
            return ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
        logger.debug(f"[商店识别] 局部补读槽位={offer.unresolved_slots} 仍未知={sorted(unresolved)}")
        return replace(offer, cards=tuple(sorted(cards, key=lambda card: card.slot_index)),
            reason=offer.reason if unresolved else "", unresolved_slots=tuple(sorted(unresolved)))

    def _scan_store(self, *, expected_slots=(), receipt_frames=None, planning=False, collection_retry=False,
                    planning_previous=None):
        self._check_stop()
        # 同一页未变化的文字像素可复用 OCR；每次仍取新截图确认实际牌面。
        context = self._partial_store_context() if self._shopping_review_partial else None
        demo = getattr(self, "_feature_demo", None)
        fullscreen = demo is not None and demo.mode == "fullscreen"
        metrics = ShopReadMetrics() if fullscreen else None
        review_items = (fullscreen and (planning or self._shopping_active) and receipt_frames is None
                        and not collection_retry and character_only_shop(self, demo))
        try_features = fullscreen and planning and not expected_slots and receipt_frames is None
        fast_context = self._partial_store_context() if try_features else None
        collect = (fullscreen and (collection_retry or planning and not expected_slots)
                   and receipt_frames is None and getattr(demo, "collection", None) is not None)
        if collect:
            capture_context = collection_shop_context(self, demo)
            if not collection_retry or demo.collection_shop_page != capture_context:
                demo.collection_shop_new_names = frozenset()
            demo.collection_shop_page = capture_context
        frame = self._capture_page_frame()
        foreground_confirmed = False
        if demo is not None:
            withheld = demo.foreground(self, frame, shop=True)
            if withheld:
                demo.emit("skip", zone="shop", reason=withheld, context=demo.comparison_context(self))
                if metrics is not None:
                    metrics.reason = withheld
                    metrics.report(demo, self, "fullscreen_shop_scan", outcome="blocked", planning=planning)
                if frame is not None or demo.verified or fullscreen:
                    self._shop_visibility_revision += 1
                    return ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
            else:
                foreground_confirmed = True
        isolate_slots = (demo is not None and (demo.verified or fullscreen and planning or review_items)
                         and context is not None and receipt_frames is None)
        started = time.monotonic()
        results = None
        self._last_store_frame = frame if self._vision.diagnostics_enabled else None
        width = self.operator.window_context.width
        same_frame = (frame is not None and callable(getattr(frame, "crop", None))
                      and callable(getattr(self.operator, "ocr_engine", None)))
        if try_features and same_frame:
            try:
                fast_offer = read_fullscreen_shop(self, demo, frame, fast_context, metrics)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                metrics.reason = type(error).__name__
            else:
                if fast_offer is not None:
                    if collect:
                        names = self._observe_collection_evidence(collect_shop_cards, self, demo, fast_offer,
                            frame, capture_context, metrics, empty=fast_offer.empty_slots)
                        demo.collection_shop_new_names = names or frozenset()
                    metrics.report(demo, self, "fullscreen_shop_scan", outcome="feature_complete", planning=True)
                    return fast_offer
        if same_frame:
            try:
                width, height = frame.size
                crop = frame.crop((round(0.19 * width), round(0.26 * height),
                                   round(0.88 * width), round(0.31 * height))).convert("RGB")
                image = crop.convert("L")
                results = (metrics.read(self._vision._engine_ocr, image, whole_row=True) if metrics is not None
                           else self._vision._engine_ocr(image))
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                same_frame = False
                logger.debug(f"[商店识别] 同帧读取未完成：{type(error).__name__}；转现场OCR")
        if not same_frame:
            width = self.operator.window_context.width
            if metrics is not None:
                metrics.whole_row_ocr_reads += 1
            results = self.operator.ocr(from_x=0.19, from_y=0.26, to_x=0.88, to_y=0.31)
        parsing = {"isolate_slots": True} if isolate_slots and same_frame else {}
        item_context = (self._partial_store_context()
                        if fullscreen and same_frame and shop_layout_matches(self.store_area) else None)
        item_options = {"reviewed_items": True} if item_context is not None else {}
        offer = scan_store_cards(results, self._lookup_known_character, self.store_area, width,
                                 **parsing, **item_options)
        raw_offer = offer
        # 在扫描报告中保留原同帧解析器未识别的槽位。
        ocr_gaps = set(offer.unresolved_slots) if fullscreen and same_frame else set()
        if item_context is not None and offer.item_price_candidates:
            offer = read_missing_shop_item_prices(self, offer, frame, item_context, metrics)
        missing_previous_card = planning_previous is not None and (
            {card.slot_index for card in planning_previous.cards} - {card.slot_index for card in offer.cards})
        if review_items and foreground_confirmed and item_context is not None and not missing_previous_card:
            try:
                mixed = review_character_only_shop(self, demo, offer, results, frame, item_context, metrics)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                metrics.reason = type(error).__name__
                mixed = None
            if mixed is not None:
                metrics.report(demo, self, "fullscreen_shop_scan", outcome="item_category_complete", planning=planning,
                               ignored_item_slots=sorted(mixed.ignored_item_slots), item_two_frames=True,
                               original_unresolved_slots=sorted(ocr_gaps), unresolved_slots=[],
                               items={item.slot_index: {"name": item.name, "price": item.price} for item in mixed.items})
                return mixed
        if item_context is not None and planning:
            offer = read_missing_shop_card_prices(self, offer, results, frame, item_context, metrics)
        item_slots = {item.slot_index for item in offer.items}
        if context is not None and expected_slots and offer.state == ShopState.READY:
            # 新帧单独解析。即使 OCR 漏字，上一帧的占用点也须重新取得本帧证据。
            unresolved = (set(expected_slots) | set(offer.unresolved_slots)) - item_slots - {
                card.slot_index for card in offer.cards}
            if unresolved:
                offer = replace(offer, reason="partial_unrecognized_cards",
                                unresolved_slots=tuple(sorted(unresolved)))
        reviewed_partial = context is not None and bool(offer.unresolved_slots)
        if reviewed_partial:
            options = {"metrics": metrics, "strict": isolate_slots,
                       "foreground_confirmed": foreground_confirmed} if metrics is not None else {}
            offer = (self._review_partial_store(offer, frame, crop, results, context, **options) if same_frame
                     else ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed"))
        elif (same_frame and not item_slots
              and (offer.state == ShopState.UNKNOWN or offer.reason.startswith("partial"))):
            # 只有名称/槽位识别不完整才使用同帧彩色后备；价格未知直接交给采购。
            try:
                rows = (metrics.read(self._vision._engine_ocr, crop, whole_row=True) if metrics is not None
                        else self._vision._engine_ocr(crop))
                color_offer = scan_store_cards(rows,
                    self._lookup_known_character, self.store_area, width, **parsing)
                original_names = {card.slot_index: card.character.name for card in offer.cards}
                color_names = {card.slot_index: card.character.name for card in color_offer.cards}
                if (color_offer.state == ShopState.READY and not color_offer.reason.startswith("partial")
                        and all(color_names.get(slot) == name for slot, name in original_names.items())):
                    offer = color_offer
                    logger.debug("[商店识别] 同帧彩色后备补全名称与槽位")
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.debug(f"[商店识别] 彩色后备未完成：{type(error).__name__}")
        if (context is not None and expected_slots and offer.state in (ShopState.READY, ShopState.UNKNOWN)
                and not reviewed_partial):
            if not same_frame or not (foreground_confirmed or self._confirmed_open_store_frame(frame)):
                offer = ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
            elif offer.state == ShopState.UNKNOWN:
                offer = ShopObservation(ShopState.UNKNOWN, reason="partial_store")
            elif not set(expected_slots) <= {card.slot_index for card in offer.cards} | item_slots:
                # 整行灰度全漏时，彩色结果仍必须独立看见上一帧的占用点。
                missing = set(expected_slots) - {card.slot_index for card in offer.cards} - item_slots
                offer = replace(offer, reason="partial_unrecognized_cards", unresolved_slots=tuple(sorted(missing)))
        if (offer.state == ShopState.UNKNOWN and not item_slots
                and offer.reason not in ("store_page_not_confirmed", "partial_store")):
            empty_slots = self._vision.slot_is_empty_batch("store", self.store_area)
            if (len(empty_slots) == len(self.store_area)
                    and all(value is True for value in empty_slots.values())):
                offer = ShopObservation(ShopState.EMPTY, reason="verified_empty_slots")
            else:
                self._vision.capture_sample("unknown_store", {"reason": offer.reason})
        ocr_elapsed = time.monotonic() - started
        empty = set()
        external_vacancies = frozenset()
        if (missing_previous_card and planning and receipt_frames is None and same_frame
                and foreground_confirmed and item_context is not None):
            try:
                empty.update(review_external_shop_vacancy(self, demo, planning_previous, raw_offer,
                    offer, frame, item_context, metrics))
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                metrics.reason = type(error).__name__
            if empty:
                external_vacancies = frozenset(card.slot_index for card in planning_previous.cards
                                                if card.slot_index in empty)
                if offer.state == ShopState.UNKNOWN:
                    offer = ShopObservation(ShopState.EMPTY, reason="verified_empty_slots")
                else:
                    unresolved = tuple(index for index in offer.unresolved_slots if index not in external_vacancies)
                    offer = replace(offer, unresolved_slots=unresolved, reason=offer.reason if unresolved else "")
        if (isolate_slots or item_slots) and offer.state == ShopState.READY:
            scan_context = item_context if item_slots else context
            if not same_frame or scan_context != self._partial_store_context():
                return ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
            missing = set(range(len(self.store_area))) - {card.slot_index for card in offer.cards} - item_slots
            holes = missing - set(offer.unresolved_slots) - empty
            if holes and not external_vacancies:
                empty.update(demo.empty_store_slots(self, frame, holes, scan_context))
            unpriced = {card.slot_index for card in offer.cards if card.price is None}
            unresolved = tuple(sorted((missing - empty) | unpriced))
            if unresolved:
                offer = replace(offer, reason="partial_unrecognized_cards", unresolved_slots=unresolved)
                reviewed_partial = True
        if demo is not None and not fullscreen and same_frame and offer.state != ShopState.FULL:
            prediction = demo.compare_shop(self, frame, offer, ocr_elapsed, empty)
            recoverable_unknown = offer.state == ShopState.UNKNOWN and offer.reason in (
                "no_known_store_cards", "no_ocr_text", "prices_or_symbols_only", "partial_store")
            if isolate_slots and context == self._partial_store_context() and (
                    offer.state == ShopState.READY and offer.unresolved_slots or recoverable_unknown):
                unknown = (set(offer.unresolved_slots) if offer.state == ShopState.READY
                           else set(range(len(self.store_area))))
                missing = unknown - {card.slot_index for card in offer.cards}
                candidates = demo.shop_recovery_candidates(self, frame, prediction, results, missing)
                if candidates:
                    cards = tuple(sorted((*offer.cards, *candidates), key=lambda card: card.slot_index))
                    # 特征辅助识别的槽位仍待认证。只有在受保护的点击前重新逐槽读到两次，才允许使用。
                    offer = ShopObservation(ShopState.READY, cards, "partial_unrecognized_cards",
                                            tuple(sorted(unknown)))
                    reviewed_partial = True
        if planning and item_context is not None and foreground_confirmed:
            observed_items = observe_visual_shop_items(self, offer, results, frame, item_context, metrics)
            if observed_items:
                # 新读到的道具只可记录。现有攻略尚未授权使用，保留部分页面的输入限制。
                offer = replace(offer, items=tuple(sorted((*offer.items, *observed_items),
                                                        key=lambda item: item.slot_index)))
        for card in offer.cards:
            if card.price is None or card.price_evidence == FEATURE_PRICE_PROOF:
                continue
            name = card.character.name
            previous = self._observed_prices.get(name)
            if name == Characters.SilverWolfLV999.name and previous is not None and previous != card.price:
                self._invalidate_character_evidence(name, f"observed_price:{previous}->{card.price}")
            self._observed_prices[name] = card.price
        if collect and same_frame:
            names = self._observe_collection_evidence(collect_shop_cards, self, demo, offer, frame,
                capture_context, metrics, whole_rows=results, empty=empty)
            demo.collection_shop_new_names |= names or frozenset()
        self._reconcile_form_change_pending()
        if receipt_frames is not None and same_frame:
            receipt_frames.append(frame)
        if metrics is not None:
            metrics.reason = metrics.reason or offer.reason or "ordinary_store_read"
            metrics.report(demo, self, "fullscreen_shop_scan",
                           outcome="ocr_fallback" if try_features else "original_ocr", planning=planning,
                           original_unresolved_slots=sorted(ocr_gaps),
                           unresolved_slots=list(offer.unresolved_slots), ignored_item_slots=[],
                           external_vacancies=sorted(external_vacancies),
                           item_slot_candidates=sorted(metrics.item_slot_candidates),
                           item_two_frames=metrics.item_frames_confirmed,
                           items={item.slot_index: {"name": item.name, "price": item.price} for item in offer.items})
            if offer.state != ShopState.EMPTY:
                for index, slot in metrics.identity_misses.items():
                    if index not in empty and index not in item_slots:
                        demo.capture_identity_miss(self, frame, "shop", self.store_area, slot,
                                                   stage="shop_planning")
            if (ocr_gaps and offer.state == ShopState.READY and shop_layout_matches(self.store_area)
                    and (context is None or context == self._partial_store_context())):
                resolved = {card.slot_index for card in offer.cards} | empty | item_slots
                for index in sorted((ocr_gaps & set(offer.unresolved_slots)) - resolved):
                    demo.capture_shop_ocr_gap(self, frame, self.store_area, index, planning=planning)
        if context is not None and (external_vacancies or (
                (reviewed_partial or expected_slots) and offer.state == ShopState.READY)):
            if context != self._partial_store_context():
                return ShopObservation(ShopState.UNKNOWN, reason="store_page_not_confirmed")
            return _ReviewedShopObservation(offer.state, offer.cards, offer.reason,
                offer.unresolved_slots, context, bool(expected_slots), external_vacancies,
                frozenset(empty) if external_vacancies else frozenset(), items=offer.items)
        return offer

    def _confirm_purchase(self, card, before_coins):
        self._confirmed_purchase_snapshot = None
        self._confirmed_purchase_shop_closed = False
        self._confirmed_purchase_form_inventory = None
        before_offer = getattr(self, "_purchase_offer_before", None)
        mixed_before = bool(getattr(before_offer, "ignored_item_slots", ()))
        if card.character.name == Characters.SilverWolfLV999.name:
            slot_evidence = getattr(self, "_purchase_event_slot_before", None) if mixed_before else None
            receipt = self._silver_purchase_event_receipt(card, before_offer,
                self._purchase_before_copies.get(card.character.name), retain_inventory=True,
                **({"partial_evidence": slot_evidence} if slot_evidence is not None else {}))
            if receipt is not None:
                self._confirmed_purchase_snapshot = receipt
                return ActionResult.CONFIRMED
        if mixed_before or card.character.name != Characters.SilverWolfLV999.name:
            receipt = confirm_fullscreen_purchase(self, getattr(self, "_feature_demo", None), before_offer,
                card, before_coins, getattr(self, "_purchase_coin_read_before", None))
            if receipt is not None:
                self._confirmed_purchase_snapshot = receipt
                return ActionResult.CONFIRMED
        after = self._scan_store()
        if after.reason == "store_page_not_confirmed":
            return ActionResult.INDETERMINATE
        if after.state == ShopState.FULL:
            return ActionResult.FAILED
        remaining = next((c for c in after.cards if c.slot_index == card.slot_index), None)
        after_items = getattr(after, "items", ())
        same_items = (same_ignored_shop_items(before_offer, after) if mixed_before
                      else after_items == getattr(before_offer, "items", ()))
        item_at_target = any(item.slot_index == card.slot_index for item in after_items)
        coins = self._read_coins_after_action(before_coins, card.price, "purchase")
        if self._vision.diagnostics_enabled:
            details = purchase_diagnostic(card, before_offer,
                after, before_coins, coins, getattr(self, '_purchase_coin_read_before', None),
                self._last_coin_observation)
            self._last_purchase_diagnostics = (self._last_purchase_diagnostics + [details])[-2:]
        spent = before_coins - coins if before_coins is not None and coins is not None else None
        observations = getattr(self, "_purchase_confirmation_observations", None)
        if observations is not None:
            observations.append(purchase_noop_evidence(card,
                before_offer, after, before_coins, coins,
                getattr(self, "_purchase_coin_read_before", None), self._last_coin_observation))
        changed = same_items and (after.state == ShopState.EMPTY or
                   (after.state == ShopState.READY and remaining is None and not item_at_target
                    and not after.reason.startswith("partial")))
        if mixed_before:
            changed = changed and card.slot_index in getattr(after, "empty_slots", ())
        if not changed and same_items and remaining is None and not item_at_target:
            changed = not mixed_before and self._vision.slot_is_empty("store", card.slot_index, card.target) is True
        price_match = validate_coin_change(before_coins, coins,
            expected_spend=card.price, allow_zero=True)
        if card.price is None:
            balance_read = self._last_coin_observation
            reliable_balance = (balance_read is not None and balance_read.reliable
                                and balance_read.value == coins)
            if changed and reliable_balance and spent is not None and spent > 0:
                logger.info(f"[未知价格购后确认] {card.character.name} 商品已消失，"
                            f"实际金币={before_coins}->{coins}，支出={spent}")
                self._confirmed_purchase_snapshot = (after, coins)
                return ActionResult.CONFIRMED
            if (same_items and after.state == ShopState.READY and not after.reason.startswith("partial")
                    and remaining is not None and remaining.character.name == card.character.name
                    and reliable_balance and coins == before_coins):
                # 外层会再确认一次；只跳过本页这个未成交槽位，不重复点击。
                self._confirmed_purchase_snapshot = (after, coins)
                return ActionResult.FAILED
        if changed and price_match.accepted is True and spent != 0:
            self._confirmed_purchase_snapshot = (after, coins)
            return ActionResult.CONFIRMED
        if changed:
            # 免费或折扣输入需要真实库存证据；
            # 仅余额不变不能区分点击未生效。
            before = self._purchase_before_copies.get(card.character.name)
            if before is None:
                before = self._held_purchase_copies(card.character.name)
            if self._recheck_purchased_characters({card.character.name}):
                actual = self._held_purchase_copies(card.character.name)
                if before is not None and actual is not None and actual >= before + 1:
                    self._confirmed_purchase_shop_closed = True
                    coins = self.get_coins()
                    logger.info(f"[金币校验] action=purchase name={card.character.name} "
                        f"before={before_coins} after={coins} reason=inventory_confirmed "
                        f"charge={price_match.reason}；按现场金额继续")
                    self._confirmed_purchase_snapshot = (None, coins)
                    return ActionResult.CONFIRMED
        if (not changed and observations is not None and len(observations) == 2
                and self._confirm_replenished_purchase(card, self._purchase_offer_before, after,
                    self._purchase_before_copies.get(card.character.name), before_coins,
                    self._purchase_coin_read_before, coins, self._purchase_epoch)):
            self._confirmed_purchase_shop_closed = True
            return ActionResult.CONFIRMED
        return ActionResult.INDETERMINATE

    def _demo_purchase_foreground_clear(self, card):
        demo = getattr(self, "_feature_demo", None)
        if demo is None:
            return True
        reason = demo.foreground(self, self._capture_page_frame(), shop=True)
        if not reason:
            return True
        demo.purchase_log(self, "withheld", reason, card)
        return False

    def _shop_purchase_input_clear(self, offer, card, coins):
        if isinstance(offer, FullscreenShopOffer) or getattr(offer, "external_vacancies", ()):
            return self._fullscreen_shop_input_clear(offer, coins, "purchase", card=card)
        accepted = self._demo_purchase_foreground_clear(card)
        return ShopActionCheck(accepted, "" if accepted else "shop_not_open_after_recheck")

    def _mixed_silver_event_slot(self, offer, card, before_copies):
        """无法读出道具身份时，用已有的形态事件侧槽证据判断。"""
        if (not isinstance(offer, FullscreenShopOffer) or not offer.ignored_item_slots
                or type(before_copies) is not int or before_copies < 0):
            return None
        return self._feature_demo.recheck_card(self, offer, card)

    def _fullscreen_shop_input_clear(self, offer, coins, action, *, card=None):
        if getattr(offer, "external_vacancies", ()):
            return ShopActionCheck(False, SHOP_INPUT_WITHHELD_PREFIX + "external_shop_change")
        if not isinstance(offer, FullscreenShopOffer):
            return ShopActionCheck(True)
        return confirm_fullscreen_shop_action(self, self._feature_demo, offer, coins, action, card=card)

    def _paid_slot_replenished(self, card, offer, after, before_coins, before_reading, coins):
        return (type(card.price) is int and card.price > 0
                and reliable_balance(before_reading, before_coins)
                and reliable_balance(self._last_coin_observation, coins)
                and before_coins - coins == card.price
                and purchase_slot_replenished(shop_signature(offer), shop_signature(after),
                                              card.slot_index, card.character.name))

    # Yukki/ssyb：原商店槽位自动补牌后，仍须核对原商品的扣款和库存增量。
    def _confirm_replenished_purchase(self, card, offer, after, before_copies,
                                     before_coins, before_reading, coins, epoch):
        """在同一奖励轮次确认自动补牌前的商品确已成交。"""
        name = card.character.name
        if (type(before_copies) is not int or before_copies < 0
                or getattr(self, "_reward_transaction_epoch", 0) != epoch
                or not self._paid_slot_replenished(card, offer, after, before_coins, before_reading, coins)):
            return False
        pending = self._purchase_pending_names | {name}
        try:
            confirmed = (self._recheck_purchased_characters({name})
                and getattr(self, "_reward_transaction_epoch", 0) == epoch
                and self._held_purchase_copies(name) == before_copies + 1)
        finally:
            self._purchase_pending_names.update(pending)
        if confirmed:
            logger.info(f"[商店恢复] {name} 已扣 {card.price} 金币、原槽补牌且库存新增一份")
        return confirmed

    def _confirm_sale(self, index, character, before_coins, *, before_reading=None):
        after = self._observe_slot("in_hand", index, count_stars=True)
        self._set_observation("in_hand", after)
        if after.state == SlotState.EMPTY:
            return ActionResult.CONFIRMED
        # 金币收入仅在此独立拖拽窗口内作为佐证。
        coins = self.get_coins()
        if before_coins is not None and coins is not None and coins > before_coins:
            if after.state == SlotState.KNOWN and after.character.name != character.name:
                return ActionResult.CONFIRMED
            receipt = getattr(self, "_bench_full_sale_receipt", None)
            if (after.state == SlotState.ITEM and after.evidence == BENCH_ITEM_EVIDENCE
                    and receipt is None and not self._bench_full and not self._bench_full_failure_pending
                    and reliable_balance(before_reading, before_coins)
                    and reliable_balance(self._last_coin_observation, coins)):
                logger.info(f"[出售复核] 槽位={index} {character.name} 原位被双帧确认道具补入，"
                            f"金币={before_coins}->{coins}")
                return ActionResult.CONFIRMED
            if (receipt is not None and receipt["index"] == index and receipt["queued"] > 0
                    and after.state == SlotState.KNOWN):
                pressure = self._read_full_bench_recovery()
                if pressure.known and pressure.queued == receipt["queued"] - 1:
                    # 仅该故障处理链中，金币增加和队列恰好减少一张共同证明
                    # 出售成功；同名补位不再触发第二次拖拽。
                    logger.info(f"[满员恢复] 出售已确认，溢出同名补位：{character.name} "
                                f"队列={receipt['queued']}->{pressure.queued}")
                    return ActionResult.CONFIRMED

        return ActionResult.INDETERMINATE

    def run(self):
        self._report_runtime_identity()
        self.is_running = True
        self._runtime_flow_failure = None
        return self._run_remaining_games(0)

    def _run_remaining_games(self, start_index, *, resume_current=False):
        """更换当前任务对象时沿用原定运行局数。"""
        if self.runtimes == 0:
            return True
        for i in range(start_index, self.runtimes):
            if not self.is_running:
                break
            self._runtime_game_index = i
            logger.info(f"第{i + 1}次进入货币战争，剩余{self.runtimes - i - 1}次")
            try:
                self._check_stop()
                if resume_current and i == start_index:
                    # 此路径绕过 start_game 和 _begin_session，因为两者会丢弃旧收据或重新启用配置中的局数。
                    battle_before = self._last_completed_battle_id
                    started = self._recover_runtime_flow(
                        "existing recovery exhausted; serial engine handoff",
                        self.FLOW_RECOVERY_ATTEMPTS + len(self.AUTO_RESUME_DELAYS) + 1)
                    if not started:
                        self._mark_runtime_rebuild_failure(RuntimeError("重建后当前页面仍未确认"))
                        self._record_execution_stop("error")
                        return False
                    if (self._last_completed_battle_id != battle_before
                            or self._preparation_departure_confirmed):
                        self._cycle_number += 1
                        self._preparation_deadline = self._formation_deadline = None
                        self._preparation_departure_confirmed = False
                        if self._last_completed_battle_id != battle_before:
                            self._flow_recovery_attempts = self._auto_resume_attempts = 0
                        self._record_checkpoint(phase="preparation")
                    transaction_recheck = getattr(self,
                        "_resume_reward_fast_transaction_after_rebuild", None)
                    ledger = self._reward_fast_page_ledger
                    if ledger is not None and ledger.get("pending") is not None:
                        if not callable(transaction_recheck) or not transaction_recheck():
                            self._mark_runtime_rebuild_failure(RuntimeError("重建后原奖励交易仍未确认"))
                            self._record_execution_stop("error")
                            return False
                else:
                    rotation = getattr(self, "_strategy_rotation", None)
                    if rotation is not None:
                        if not rotation.prepare(self):
                            logger.info("[攻略轮换] 已完成列表，停止开新局")
                            break
                        logger.info(f"[攻略轮换] 本局攻略={rotation.current_path.stem}")
                    started = self.start_game()
                if self._startup_failed:
                    return False
                if started and not self.is_game_over:
                    self.game_loop()
                self._runtime_game_index = i + 1
            except ThreadStoppedError:
                self._record_execution_stop("stopped")
                raise
            except InterruptedError:
                self._record_execution_stop("stopped")
                raise
            except Exception as e:
                self._record_execution_stop("error")
                logger.error(e)
                return False
        try:
            self.handle_ending()
            return True
        except ThreadStoppedError:
            self._record_execution_stop("stopped")
            raise
        except InterruptedError:
            self._record_execution_stop("stopped")
            raise
        except Exception as error:
            self._record_execution_stop("error")
            logger.error(error)
            return False

    def _mark_runtime_rebuild_failure(self, error):
        """只有运行期导航故障耗尽内层恢复额度后，才可请求外层任务交接。"""
        if self._has_pending_protagonist_event() or self._expired_preparation_terminal():
            return False
        if (isinstance(error, (PurchaseConfirmationRequired, InvestmentNodeStalled, SupplyUnconfirmed))
                or active_investment_receipt(self) is not None):
            return False
        if (isinstance(error, RuntimeError) and self.is_running and not self.is_game_over
                and not self._startup_failed
                and getattr(self, "_flow_recovery_attempts", 0) >= self.FLOW_RECOVERY_ATTEMPTS
                and getattr(self, "_auto_resume_attempts", 0) >= len(self.AUTO_RESUME_DELAYS)):
            clock = getattr(self, "_battle_wait_clock", None)
            if (self._pending_battle_id and clock is not None
                    and clock[0] == self._pending_battle_id
                    and time.monotonic() - clock[1] >= self.BATTLE_MAX_WAIT_SECONDS):
                return False
            self._runtime_flow_failure = RuntimeFlowFailure(
                "runtime_recovery_exhausted", str(error)[:240])
            return True
        return False

    def export_runtime_rebuild_context(self):
        return capture_runtime_recovery(self)

    def resume_runtime_rebuild(self, context):
        """继续原对局并保留其收据和已消耗的额度。"""
        self._check_stop()
        try:
            restore_runtime_recovery(self, context)
        except (ValueError, TypeError, OSError) as error:
            logger.error(f"[串行任务重建] 原存档或上下文未通过核验：{error}")
            return False
        logger.warning("[串行任务重建] 原任务已返回，在同一宿主线程认证当前页面并恢复原对局")
        return self._run_remaining_games(self._runtime_game_index, resume_current=True)

    def handle_ending(self):
        """ 处理游戏结束逻辑，默认退出货币战争页面 """
        self._check_stop()
        if self.operator.wait_img(CWIMG.START_CURRENCY_WARS, timeout=self.PAGE_LOCATE_TIMEOUT) is None:
            self._fail_battle("result_main_menu_missing")
        self._check_stop()
        return self.operator.press_key("esc")

    def reset_character(self):
        """仅重置游戏状态，保留攻略优先级及角色定义。"""
        self._clear_protagonist_flow()
        self._session_context_tracking = False
        self._preparation_id = None
        self._startup_collection_preparation = None
        self._startup_collection_open_revision = None
        self._runtime_rebuild_active = False
        self._reward_fast_active = False
        self._reward_fast_page_ledger = None
        self._reward_backend_recheck = None
        self._recovery_backend_reuse = None
        for char in {id(c): c for c in Characters.characters.values()}.values():
            char.is_placed = False
            char.stars = 0
        self.on_field_character[:] = [None] * len(self.on_field_area)
        self.off_field_area = list(self._default_off_field_area)
        self.off_field_character[:] = [None] * len(self.off_field_area)
        self._backend_support_slots = {}
        self._backend_unknown_slots = set()
        self._backend_ordinary_slots = ()
        self._backend_identity_confirmed = False
        self._vision.reset_backend_layout()
        self.in_hand_character[:] = [None] * len(self.in_hand_area)
        self._observations = {
            area: [SlotObservation(i, SlotState.UNKNOWN) for i in range(len(getattr(self, area + "_area")))]
            for area in ("on_field", "off_field", "in_hand")
        }
        self.max_team_size = 3
        self.is_continue = False
        self._runtime_node_pending = None
        self._runtime_advance_pending = None
        self._invest_simple_equipment_pending = False
        self._last_selection_sent = False
        self._selection_event_pending = None
        self._economy_stage_index = None
        self._economy_evidence_recheck_attempted = False
        self._economy_level_rechecked = False
        self._preparation_round = None
        self._round_read_attempts = 0
        self._all_in_decision = None
        self._equipment_others_checked = False
        self._coin_shop_open = None
        self._shop_close_receipt = None
        self._clear_transaction_evidence()
        self._all_in_budget = None
        self._confirmed_battle_count = 0
        self._confirmed_battle_lower_bound = 0
        self._pending_battle_id = None
        self._battle_entry_confirmed = False
        self._last_completed_battle_id = None
        self._equipment_battles_since_check = 0
        self._equipment_batch_running = False
        self._equipment_batch_attempts = 0
        self._equipment_metrics = dict(skipped=0, due=0, unconfirmed=0)
        self._confirmed_layout_positions = ()
        self.main_c_first_fielded_confirmed = False
        self._level_cache = None
        self._bench_full = False
        self._equipment_dirty = True
        self._equipment_checked.clear()
        self._bench_full_failure_pending = False
        self._bench_full_sale_receipt = None
        self._equipment_attempts.clear()
        self._equipment_choice_pending = None
        self._equipment_resource_revision += 1
        self._population_read_key = None
        self._sale_population_retry_used = False
        self._population_auto_retries = 0
        self._population_next_retry_at = 0.0
        self._effective_targets = None
        self._effective_targets_key = None
        self._preparation_assessment_cache = None
        self._terminal_route_screen = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        self._formation_plan_incomplete = False
        self._formation_successor_prefix_pending = False
        self._purchase_pending_names.clear()
        self._confirmed_purchase_names.clear()
        self._placement_pending = False
        self._observed_prices.clear()
        self._form_change_pending.clear()
        self._dirty_slots.clear()
        self.phase_seconds.clear()
        self._last_shopping_result = None
        self._last_level_read = None
        self._population_confirmed_level = None

        self._pending_move = None
        self._move_failures.clear()
        self._fielding_rejections.clear()
        self._preparation_deadline = self._formation_deadline = None
        self._preparation_rewards_collected = False
        self._preparation_departure_confirmed = False
        self._field_observed_at = self._bench_observed_at = None
        self._slot_evidence.clear()
        self._backend_layout_observed_at = None
        self._experience_input_revision += 1
        self._bench_dirty = True
        self._population_current = None
        self._last_health_read = None
        self._last_battle_outcome = "unknown"
        self._terminal_health_read = False
        self._snapshot_revision += 1
        self._layout_revision += 1
        self._layout_valid = False

    def set_difficulty(self, mode: int):
        """设置难度模式：0=最低难度，1=最高难度，2=当前难度（不切换）"""
        self.difficulty = mode

    def set_overclock(self, overclock: bool):
        self.is_overclock = overclock

    def page_locate(self, depth = 0) -> CurrencyWarsPage:
        """
        定位到货币战争页面

        :return: CurrencyWarsPage 枚举值，表示当前所在页面；如果未识别到任何目标页面，则返回 CurrencyWarsPage.UNKNOWN
        """
        if depth > 5:
            raise RuntimeError("页面定位递归过深，可能存在无限循环")
        deadline = time.monotonic() + self.PAGE_LOCATE_TIMEOUT
        self._recovery_page = None
        self._startup_located_tea_entry = None
        entry_attempts, previous, previous_frame = depth, None, None
        entered_from_world = False
        reward_previous, reward_frame = None, None
        confirmation_deadline = None
        detail_close_sent = False
        detail_pending = False
        while time.monotonic() < (confirmation_deadline or deadline):
            self._check_stop()
            frame = self._capture_page_frame()
            # 会话建立时独立复核收据和两张新截图，再允许输入。已核实的奖励页直接分派，沿用下方待处理茶歇入口的方式。
            if self._startup_submitted_tea_reward(frame) is not None:
                self._check_stop()
                self._recovery_page = "node"
                logger.info("[页面定位] 已核对茶歇提交收据与领奖页面，进入续跑")
                return CurrencyWarsPage.RECOVERY
            board = self._tea_entry_board(frame, folded_only=True)
            if board is not None:
                if self._locate_pending_tea_entry(frame, ("preparation", None)):
                    # 此处仅分派页面。会话建立时验证存档和两张新截图。
                    self._check_stop()
                    if time.monotonic() >= deadline:
                        break
                    stage, level, _ = board
                    logger.info(f"[页面定位] 识别到 {stage[0]}-{stage[1]} Lv.{level} 幕后茶歇的折叠选项，进入事件恢复")
                    self._recovery_page = "node"
                    return CurrencyWarsPage.RECOVERY
                observed = self._observe_selection_return(frame, full_navigation=False)
            else:
                # 匹配到首页按钮后，仍核对前景控件。此分支无需在全屏搜索通用过渡文字。
                menu_candidate = frame is not None and self._locate_page_template(
                    CWIMG.START_CURRENCY_WARS, frame) is not None
                observed = (self._observe_page_frame(frame, full_navigation=False)
                            if menu_candidate else self._observe_page_frame(frame))
            if (observed[0] == "unknown" and frame is not None
                    and self._locate_page_template(CWIMG.INVEST_ENVIRONMENT, frame) is not None):
                from .entry_recovery import _read_page
                if _read_page(self, frame)[0] == "investment":
                    observed = ("investment", None)
            phase, _ = observed
            if phase == "preparation" and shop_character_detail_present(frame):
                detail_pending = True
                if not detail_close_sent:
                    if self._using_fullscreen_demo() and self._fullscreen_resume_checkpoint() is None:
                        return CurrencyWarsPage.CHARACTER_DETAIL
                    if not self._dismiss_shop_character_detail(frame, deadline):
                        return CurrencyWarsPage.CHARACTER_DETAIL
                    detail_close_sent = True
                    previous = previous_frame = None
                    confirmation_deadline = None
                    deadline = time.monotonic() + self.PAGE_LOCATE_TIMEOUT
                self.operator.sleep(.3)
                continue
            stable = (frame is not None and frame is not previous_frame
                      and previous is not None and self._same_runtime_page(previous, observed))
            self._check_stop()
            finished = time.monotonic()
            read_only_page = frame is not None and phase in {"preparation", "main_menu", "boss_preview", "investment"}
            # 扫描候选的 OCR 即使刚超过发现预算，也可再独立确认一次。只有匹配的第二帧可使用该额度，页面变化不延长发现时间。
            observation_deadline = (confirmation_deadline if stable and read_only_page
                                    and confirmation_deadline is not None else deadline)
            if (read_only_page and not stable and frame is not previous_frame
                    and (finished < deadline or confirmation_deadline is None)
                    and finished < deadline + self.PAGE_LOCATE_CONFIRM_GRACE):
                confirmation_deadline = max(deadline + self.PAGE_LOCATE_CONFIRM_GRACE,
                                            finished + self.PAGE_LOCATE_TIMEOUT)
            else:
                confirmation_deadline = None
            if finished >= observation_deadline:
                if confirmation_deadline is not None:
                    previous, previous_frame = observed, frame
                    continue
                break
            if self._locate_pending_tea_entry(frame, observed):
                self._check_stop()
                if time.monotonic() >= observation_deadline:
                    break
                self._recovery_page = "node"
                return CurrencyWarsPage.RECOVERY
            # 茶歇奖励提交后的启动确认有独立边界。保留全局分类器规则，等级缺失继续视为未知。
            reward = self._startup_submitted_tea_reward(frame,observed) if phase == 'unknown' else None
            if time.monotonic() >= observation_deadline:
                break
            signature = ((reward[0], tuple((normalized_label(b.source), b.left,b.top,b.width,b.height)
                         for b in reward[2])) if reward is not None else None)
            if (frame is not reward_frame and signature is not None and reward_previous is not None
                    and signature[0] == reward_previous[0]
                    and len(signature[1]) == len(reward_previous[1])
                    and all(a[0]==b[0] and max(abs(x-y) for x,y in zip(a[1:],b[1:]))<=12
                            for a,b in zip(signature[1],reward_previous[1]))):
                self._recovery_page='node'
                return CurrencyWarsPage.RECOVERY
            reward_previous,reward_frame=signature,frame
            # 启动定位也使用上层弹窗优先级，不接受露出的准备按钮。
            if phase in {"terminal", "combat", "settlement", "node", "advance",
                         "equipment_choice", "selection_event", "shop_probability", "protagonist_preview",
                         "protagonist_replacement"}:
                self._recovery_page = phase if phase in {"terminal", "combat", "settlement"} else "node"
                return CurrencyWarsPage.RECOVERY
            previous, previous_frame = observed, frame
            if stable and phase == "main_menu":
                self._startup_page_frame = frame
                logger.info("[页面定位] 已定位到货币战争开始页面")
                return CurrencyWarsPage.START
            if stable and phase == "preparation":
                suffix = "（第二帧在确认宽限内完成）" if time.monotonic() >= deadline else ""
                self._recovery_page = "preparation"
                logger.info("[页面定位] 已定位到货币战争准备阶段" + suffix)
                return CurrencyWarsPage.PREPARATION
            if stable and phase == "investment":
                logger.info("[页面定位] 已定位到投资环境选择页面")
                return CurrencyWarsPage.INVESTMENT_RECOVERY
            if stable and phase == "boss_preview":
                logger.info("[页面定位] 已定位到对局首领展示页面")
                return CurrencyWarsPage.BOSS_PREVIEW
            if stable and phase == "bonus_points":
                self.operator.press_key("esc")
                previous = None
                continue  # 输入后必须重新认证页面。
            if stable and phase == "entry":
                if entry_attempts >= 6:
                    break
                entry_attempts += 1
                if self._locate_page_template(CWIMG.CURRENCY_WARS, frame) is not None:
                    self.operator.press_key("f")
                else:
                    logger.info("[页面定位] 正在定位到货币战争开始页面")
                    guide_hotkey = self.settings.General.hotkeyF4
                    self.operator.press_key(str(guide_hotkey).lower())
                    remaining = min(self.ENTRY_TRANSITION_TIMEOUT, max(0, deadline - time.monotonic()))
                    if not self.operator.wait_img(IMG.F4, timeout=remaining):
                        logger.error(SRAError(ErrorCode.WAIT_TIMEOUT, "等待指南界面超时"))
                        self.operator.press_key("esc")
                        break
                    remaining = min(self.ENTRY_TRANSITION_TIMEOUT, max(0, deadline - time.monotonic()))
                    box = self.operator.wait_img(IMG.COSMIC_STRIFE, timeout=remaining)
                    if box is None or time.monotonic() >= deadline:
                        break
                    self.operator.click_box(box, after_sleep=1)
                    self.operator.click_point(0.242, 0.30, after_sleep=0.8)
                    self.operator.click_point(0.7786, 0.8194, after_sleep=1)
                if not entered_from_world:
                    # 两张世界界面截图可能用尽发现预算，导航完成后仅开启一次目标页面的观测窗口。
                    entered_from_world = True
                    deadline = time.monotonic() + self.PAGE_LOCATE_TIMEOUT
                    logger.info("[页面定位] 已操作大世界入口，开始独立确认活动页面")
                previous, previous_frame = None, None
                confirmation_deadline = None
            self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
        logger.error("[页面定位] 检测超时，未识别到任何目标页面")
        return CurrencyWarsPage.CHARACTER_DETAIL if detail_pending else CurrencyWarsPage.UNKNOWN

    def _wait_startup_window(self):
        """先等待本地客户区可用，再开始消耗页面识别预算。"""
        probe = getattr(self.operator, 'get_win_region', None)
        if not callable(probe):
            return True  # 浏览器操作器自行管理窗口生命周期。
        deadline = time.monotonic() + self.WINDOW_READY_TIMEOUT
        last_error = 'window_unavailable'
        while time.monotonic() < deadline:
            self._check_stop()
            try:
                region = probe(active_window=False)
                if region is not None and region.width > 0 and region.height > 0:
                    return True
                last_error = 'empty_client_area'
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                last_error = type(error).__name__ + ': ' + str(error)[:160]
            self.operator.sleep(min(1, max(0, deadline - time.monotonic())))
        logger.error('[启动窗口] 游戏窗口尚未就绪或已最小化：' + last_error)
        return False

    def _using_fullscreen_demo(self):
        return getattr(getattr(self, "_feature_demo", None), "mode", None) == "fullscreen"

    def _fullscreen_resume_checkpoint(self):
        store = self._session_store or SessionStore(self._data_dir / "state/current_run.json")
        checkpoint, _, _ = store._read()
        if (checkpoint is not None and not checkpoint.finalized
                and (checkpoint.game_version, checkpoint.season_id) == (GAME_VERSION, SEASON_ID)
                and checkpoint.strategy_fingerprint == self._session_fingerprint()
                and checkpoint.session_mode == ("overclock" if self.is_overclock else "standard")):
            return checkpoint
        return None

    def _fullscreen_shadow_import(self, checkpoint):
        marker = self._data_dir / "state/fullscreen_shadow_import.json"
        if checkpoint is None or not marker.is_file():
            return
        record = json.loads(marker.read_text(encoding="utf-8"))
        if record.get("status") == "imported" and record.get("run_id") == checkpoint.run_id:
            return marker, record

    def _verify_inherited_demo_context(self, observed_round, level):
        checkpoint = self._fullscreen_resume_checkpoint()
        if checkpoint is None:
            raise RuntimeError("全屏体验版无法核验续跑记录，请返回货币战争主菜单。")
        inherited = self._fullscreen_shadow_import(checkpoint)
        if inherited is None:
            return
        issue = _association_issue(checkpoint, checkpoint.session_mode, observed_round, level)
        if issue is not None:
            raise RuntimeError(f"影子存档与全屏试玩的现场无法核对（{issue}），已保留存档。"
                               "可用 Start-Feature-Demo.cmd --mode shadow 恢复原对局。")
        return inherited

    def start_game(self):
        """开始一局货币战争。
        拆分原复杂流程为多个独立步骤，提升可读性与可维护性。
        返回 True 表示进入对局并完成初始策略与备战席识别
            False 表示流程中断或失败。
        """
        self._startup_failed = False
        self._startup_page_frame = None
        self._vision.begin_sample_scope("startup", str(time.time_ns()))
        if not self._wait_startup_window():
            return self._fail_startup('startup_window_not_ready',
                '游戏窗口尚未就绪或已最小化；请进入游戏并恢复窗口后再运行')
        fullscreen = self._using_fullscreen_demo()
        checkpoint = self._fullscreen_resume_checkpoint() if fullscreen else None
        can_continue = not fullscreen or checkpoint is not None
        first_inherited_resume = fullscreen and self._fullscreen_shadow_import(checkpoint) is not None
        if self.strategy_code and can_continue and not first_inherited_resume:
            frame = self._capture_page_frame()
            if self._strategy_code_dialog(frame):
                if not self.handle_game_entered(recover_dialog=True):
                    return False
            else:
                entry = self._strategy_code_list_entry(frame)
                if entry is not None:
                    self.operator.sleep(.3)
                    second = self._capture_page_frame()
                    current = self._strategy_code_list_entry(second)
                    if (second is not frame and current is not None
                            and max(abs(a - b) for a, b in zip(entry.center, current.center)) <= 12):
                        logger.info("[攻略码恢复] 启动时仍在攻略列表，继续打开输入弹窗")
                        if not self.handle_game_entered(recover_entry=current):
                            return False
        page = self.page_locate()
        supply = None
        demo = getattr(self, "_feature_demo", None)
        if page == CurrencyWarsPage.UNKNOWN and demo is not None and demo.mode in {"shadow", "fullscreen"}:
            # 已确认的账号补给弹窗独立于对局归属，关闭后的页面仍须通过下方原有的入口检查。
            from .entry_recovery import recover_train_supply
            supply = recover_train_supply(self)
            if supply is True:
                page = self.page_locate()
        if page == CurrencyWarsPage.UNKNOWN and supply is None and can_continue and not first_inherited_resume:
            from .entry_recovery import recover_invest_environment
            if recover_invest_environment(self, trigger='startup_page_not_found') is not None:
                page = CurrencyWarsPage.INVESTMENT_RECOVERY
        if page == CurrencyWarsPage.CHARACTER_DETAIL:
            return self._fail_startup("startup_character_detail_foreground",
                "角色详情仍遮挡准备界面，确认关闭后即可继续")
        if page == CurrencyWarsPage.UNKNOWN:
            return self._fail_startup("startup_page_not_found", "页面定位失败，无法开始游戏")
        if not can_continue and page != CurrencyWarsPage.START:
            return self._fail_startup("fullscreen_unowned_run",
                "全屏体验版无法确认这个对局归属。请回到货币战争主菜单开新局，或用影子模式继续原对局。")
        if first_inherited_resume and page not in {CurrencyWarsPage.START, CurrencyWarsPage.PREPARATION}:
            return self._fail_startup("fullscreen_inherited_context_unverified",
                "首次继承时需要核对原局准备页的回合和等级。请回到准备页，或用影子模式继续原对局。")
        self.is_running = True  # 标记任务运行中
        if not self._handle_page_enter(page):
            return self._fail_startup("startup_entry_failed", "进入对局流程失败")

        resumed_run_id = self._begin_session()
        if self._season_event_receipt is not None:
            pending_handler = self.special_events.get(self._season_event_receipt["event"])
            if pending_handler is None or not pending_handler[1]():
                return self._fail_startup("startup_season_event_unconfirmed",
                    "新版事件输入仍待确认；保留收据，不重放选择或移动")
            if resumed_run_id is not None:
                checkpoint = self._session_store.checkpoint
                if (self._season_event_receipt is not None or checkpoint is None
                        or checkpoint.run_id != resumed_run_id or checkpoint.pending_actions
                        or checkpoint.pending_battle_id is not None or checkpoint.season_event_receipt is not None):
                    resumed_run_id = None
            if self._startup_tea_panel_expected is not None:
                self._startup_unopened_tea = self._read_tea_preparation_pair()
        if page == CurrencyWarsPage.RECOVERY:
            if not self._recover_live_page():
                return self._fail_startup("startup_recovery_failed", "无法确认恢复后的准备界面")
            if self.is_game_over:
                return True
        if not self.handle_game_entered():
            return False
        # 一次性的进入/攻略钩子使用其原有边界；共享预算从首次初始化开始。
        started = time.monotonic()
        context = self._startup_recovery_context = dict(active=True, started=started,
            deadline=started + self.STARTUP_RECOVERY_SECONDS, attempts=0,
            confirmed_flow_seconds=0.0, budget_reason="")
        try:
            # 只重试初始化观测；会话、攻略和新局角色初始化均不重放。
            while True:
                self._check_stop()
                if context["attempts"] >= self.STARTUP_RECOVERY_ATTEMPTS:
                    context["budget_reason"] = "attempt_limit"
                elif time.monotonic() >= context["deadline"]:
                    context["budget_reason"] = "time_limit"
                if context["budget_reason"]:
                    return self._fail_startup("startup_recovery_exhausted", "准备页初始化共享恢复额度已耗尽")
                if context["attempts"] >= 2:
                    delay = self.AUTO_RESUME_DELAYS[context["attempts"] - 2]
                    self.operator.sleep(min(delay, max(0, context["deadline"] - time.monotonic())))
                    self._check_stop()
                    if time.monotonic() >= context["deadline"]:
                        context["budget_reason"] = "time_limit"
                        return self._fail_startup("startup_recovery_exhausted", "准备页初始化共享等待时间已耗尽")
                context["attempts"] += 1
                self._startup_observation_retryable = False
                try:
                    initialized = self._initialize_game()
                except (ThreadStoppedError, InterruptedError):
                    raise
                except RuntimeError as error:
                    # 子导航可能在首次输入前因自己的短时限抛错；只接管
                    # 已明确耗尽的导航额度，其他初始化错误仍按原语义传播。
                    if (time.monotonic() < context["deadline"]
                            and not str(error).startswith("页面导航额度已耗尽")):
                        raise
                    self._startup_observation_retryable = True
                    initialized = False
                    self._record_observation_issue("startup_navigation_timeout", str(error))
                if initialized:
                    break
                if not self._startup_observation_retryable:
                    return self._fail_startup("startup_initialization_failed", "对局初始化失败")
                self._record_observation_issue("startup_shop_not_closed",
                    f"继续进度的商店收起尚未确认，保留同一对局；"
                    f"尝试={context['attempts']}/{self.STARTUP_RECOVERY_ATTEMPTS}")
                if time.monotonic() >= context["deadline"]:
                    continue
                try:
                    observed = self._probe_runtime_page()
                    self._check_stop()
                    if time.monotonic() >= context["deadline"]:
                        continue
                    self.operator.sleep(min(0.3, max(0, context["deadline"] - time.monotonic())))
                    current = self._probe_runtime_page()
                    self._check_stop()
                    if not self._same_runtime_page(observed, current):
                        continue
                    phase = current[0]
                    # 战斗和终局交给各自既有边界；其余页面不得越过共享导航期限。
                    if phase in {"terminal", "combat", "settlement"} or (
                            time.monotonic() < context["deadline"] and phase in {
                            "node", "advance", "equipment_choice", "selection_event", "shop_probability"}):
                        self._recovery_page = phase if phase in {"terminal", "combat", "settlement"} else "node"
                        if self._recover_live_page() and self.is_game_over:
                            return True
                except (ThreadStoppedError, InterruptedError):
                    raise
                except Exception as error:
                    self._record_observation_issue("startup_page_recheck",
                        f"现场页面恢复尚未完成：{type(error).__name__} {error}")
            if not self.handle_game_initialized():
                return False
            if resumed_run_id is not None:
                self._record_started_resume(resumed_run_id)
            logger.info("[启动流程] 对局启动成功")
            self.is_game_over = False
            return True
        finally:
            context["active"] = False

    # Yukki：启动失败先保留原因，再交回有限恢复流程。
    def _fail_startup(self, reason: str, message: str) -> bool:
        # RerollStart 的生命周期钩子有意返回 False；
        # 只有已确认的进入或初始化失败才能中止整个任务。
        self._startup_failed = True
        self.is_running = False
        context = getattr(self, "_startup_recovery_context", None)
        details = {"evidence": message}
        if context is not None and context["active"]:
            details.update(attempts=context["attempts"],
                elapsed_seconds=max(0, time.monotonic() - context["started"]),
                no_progress_seconds=max(0, time.monotonic() - context["started"]
                    - context["confirmed_flow_seconds"]), budget_reason=context["budget_reason"])
        logger.error(f"[启动流程] 原因={reason}；{message}；恢复={details}")
        self._check_stop()
        try:
            sample = self._vision.capture_sample(reason, details, critical=True,
                related_images=(('classified_start_page', getattr(self, '_startup_page_frame', None)),)
                    if reason == 'startup_entry_failed' else ())
            logger.info(f"[启动诊断] 保存原因={self._vision.last_sample_reason}")
            if sample is not None:
                logger.warning(f"[启动诊断] 已保存失败时游戏画面：{sample}")
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            logger.warning(f"[启动诊断] 采样未完成，保留启动失败结果：{type(error).__name__} {error}")
        return False

    def _record_observation_issue(self, reason, message):
        """识别缺口留存运行日志；采样故障不妨碍后续自动复核。"""
        self._check_stop()
        logger.warning(f"[识别继续] 原因={reason}；{message}；任务保持运行")
        now = time.monotonic()
        sample_times = getattr(self, "_observation_sample_times", None)
        if sample_times is None:
            self._observation_sample_times = sample_times = {}
        if now - sample_times.get(reason, float("-inf")) < 30:
            return
        sample_times[reason] = now
        try:
            sample = self._vision.capture_sample(reason, {"evidence": str(message)[:480]}, critical=True)
            logger.info(f"[识别留证] 原因={reason} 截图={sample} "
                        f"保存结果={getattr(self._vision, 'last_sample_reason', 'unknown')}")
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            logger.warning(f"[识别留证] 原因={reason} 采样未完成：{type(error).__name__} {error}；"
                           "错误仍保留在独立运行日志，继续自动复核")

    def _reset_entry_characters(self):
        self.reset_character()
        rotation = getattr(self, "_strategy_rotation", None)
        if rotation is None or rotation.state["active_run"] is None:
            return
        store = self._session_store or SessionStore(self._data_dir / "state" / "current_run.json")
        checkpoint = store._read()[0]
        if (checkpoint is None or checkpoint.finalized
                or checkpoint.run_id != rotation.state["active_run"]
                or checkpoint.strategy_fingerprint != self._session_fingerprint()):
            raise ValueError("开局页面与轮换续跑记录无法核对，保留记录并停止")
        self.is_continue = True
        logger.info("[开局续跑] 已核对未结算的轮换记录，继续当前对局")

    def _handle_page_enter(self, page: CurrencyWarsPage) -> bool:
        """
        根据页面类型处理进入逻辑
        :param page: 页面枚举值
        :return: True-进入成功，False-进入失败
        """
        if page == CurrencyWarsPage.START:
            # 开始页面 → 执行进入流程
            return self._enter_from_start_page()
        elif page == CurrencyWarsPage.BOSS_PREVIEW:
            # 启动停止时可能已进入新局；继续执行现有首领或环境钩子，
            # 不再重复点击进入。
            logger.info("[进入流程] 已在对局首领展示页，继续下一步")
            self._reset_entry_characters()
            if not self._handle_boss_info_flow():
                return False
            return self._handle_invest_environment_flow()
        elif page == CurrencyWarsPage.INVESTMENT_RECOVERY:
            # 仅在页面定位失败且已正向确认恢复到投资页时进入此分支，避免重放入口或强敌导航。
            self._reset_entry_characters()
            return self._handle_invest_environment_flow()
        elif page == CurrencyWarsPage.PREPARATION:
            # 准备阶段 → 跳过进入流程
            self.is_continue = True
            logger.info("[进入流程] 已处于准备阶段，跳过进入流程")
            return True
        elif page == CurrencyWarsPage.RECOVERY:
            self.is_continue = True
            self.is_game_over = False
            return True
        else:
            return False

    def _resume_battle_phase(self, phase, *, after_sleep, evidence):
        """共用接管已观测的战斗或结果页，绝不重放战斗输入。"""
        if phase == "combat" and self._pending_battle_id is None:
            self._pending_battle_id = str(uuid.uuid4())
            if not self._record_checkpoint(pending_battle_id=self._pending_battle_id):
                return None
        if self._pending_battle_id is not None:
            self._battle_entry_confirmed = True
            if not self._record_checkpoint(confirmed_event="battle_entered:" + self._pending_battle_id):
                return None
        box, point, ready = self._wait_battle_result(in_combat=phase == "combat")
        if box is None and point is None and not ready:
            return None
        # 完成状态由结果认证，与导航点击是否成功无关。
        # 同一场战斗的计数保持幂等。
        self._confirm_completed_battle(evidence)
        if ready:
            return True
        self._check_stop()
        if box is not None:
            return self.operator.click_box(box, after_sleep=after_sleep)
        return self.operator.click_point(*point, after_sleep=after_sleep, tag="恢复：继续挑战")

    def _recover_live_page(self):
        # 当前观测页面决定恢复方式；已保存摘要
        # 仅为历史，绝不授权重复购买、拖拽或选择。
        phase = getattr(self, "_recovery_page", "node")
        if phase in ("terminal", "combat", "settlement"):
            context = getattr(self, "_startup_recovery_context", None)
            active = context is not None and context["active"]
            started = time.monotonic()
            previous_pause = getattr(self, "_startup_recovery_paused", False)
            navigation_deadline = getattr(self, "_page_navigation_deadline", None)
            self._startup_recovery_paused = True
            self._page_navigation_deadline = None
            try:
                if phase == "terminal":
                    return self.handle_game_over(None)
                # 原战斗 ID 和累计 3600 秒计时留在 _resume_battle_phase 内。
                if not self._resume_battle_phase(phase, after_sleep=self.STAGE_SETTLE_SECONDS,
                                                 evidence="resumed_settlement_or_stage"):
                    return False
            finally:
                self._startup_recovery_paused = previous_pause
                self._page_navigation_deadline = navigation_deadline
                if active:
                    elapsed = max(0, time.monotonic() - started)
                    context["deadline"] += elapsed
                    context["confirmed_flow_seconds"] += elapsed
        if not self.stage_transition():
            return False
        self._confirm_completed_battle("resumed_post_battle_node")
        if self.is_game_over:
            return True
        self._record_checkpoint(phase="preparation", pending_actions=[])
        return True

    # ==================== 进入流程辅助方法 ====================
    def _enter_from_start_page(self) -> bool:
        """
        从开始页面进入对局
        :return: True-进入成功，False-进入失败
        """
        # 等待开始按钮
        index, box = self.operator.wait_any_img(
            [CWIMG.START_CURRENCY_WARS, CWIMG.INSTRUCTIONS],
            timeout=self.PAGE_LOCATE_TIMEOUT,
            interval=0.5
        )
        if index == -1:
            logger.error("[进入流程] 未识别到开始按钮")
            return False
        if index == 1:
            self.operator.press_key("esc")  # 赛季扩充说明
            box = self.operator.wait_img(CWIMG.START_CURRENCY_WARS,
                                         timeout=self.PAGE_LOCATE_TIMEOUT)  # 重新获取开始游戏按钮
        if box is None:
            logger.error("[进入流程] 关闭说明后仍未找到开始按钮")
            return False
        # 保留原有成功进入顺序：目标 LOGO 出现时停止点击。
        # 若等待它消失，会在页面已经变化后再次点击，
        # 这是 2026-10-08 启动回归问题。
        if not self.operator.do_while(
            lambda: self.operator.click_box(box),  # NOQA  # pyright: ignore[reportArgumentType]
            lambda: self.operator.locate(CWIMG.LOGO) is None,
            interval=2,
            max_iterations=10
        ):
            logger.warning('点击开始按钮达到重试上限')
            return False
        self.operator.sleep(1)  # 等待界面响应
        if self.is_overclock:
            self.operator.click_point(0.15625, 0.4167, after_sleep=1, tag="点击超频博弈")
        else:
            self.operator.click_point(0.15625, 0.2315, after_sleep=1, tag="点击标准博弈")

        # 选择进入方式（标准进入/继续进度）
        enter_type, enter_box = self.operator.wait_any_img(
            [CWIMG.ENTER_GAME, CWIMG.CONTINUE_PROGRESS],
            timeout=self.ENTRY_TRANSITION_TIMEOUT
        )
        if enter_box is None:
            logger.error("[进入流程] 未识别到任何进入方式（标准/继续）")
            return False

        # 执行对应进入逻辑
        if enter_type == 0:  # 标准进入
            return self._enter_new_game(enter_box)
        elif enter_type == 1:  # 继续进度
            return self._enter_continue_game(enter_box)

        return False

    def _enter_new_game(self, enter_button_box) -> bool:
        """
        新游戏进入流程
        :param enter_button_box: 进入按钮坐标框
        :return: True-成功，False-失败
        """
        rotation = getattr(self, "_strategy_rotation", None)
        if rotation is not None:
            rotation.ensure_new_game_allowed()
        self.reset_character()
        # 1. 点击进入按钮
        if not self.operator.click_box(enter_button_box, after_sleep=1.5):
            logger.error("[新游戏] 点击进入按钮失败")
            return False

        # 2. 难度选择
        if not self._select_difficulty():
            return False

        # 3. 点击开始对局
        if not self.operator.click_img(CWIMG.START_GAME, after_sleep=1):
            logger.error("[新游戏] 点击开始对局按钮失败")
            return False

        # 4. 处理首领信息。
        if not self._handle_boss_info_flow():
            return False

        # 5. 处理投资环境
        return self._handle_invest_environment_flow()

    def _select_difficulty(self) -> bool:
        """难度选择逻辑（抽离后更易维护）"""
        self._check_stop()
        if self.difficulty == Difficulty.HIGHEST:
            # 最高难度：点击返回最高职级
            logger.info("[难度选择] 选择最高难度")
            self.operator.click_img(CWIMG.RETURN_HIGHEST_RANK, after_sleep=0.8)
        elif self.difficulty == Difficulty.LOWEST:
            # 仅箭头消失不能证明已到最低难度；
            # 选择页面本身必须在两次读取中仍可见。
            logger.info("[难度选择] 选择最低难度")
            deadline = time.monotonic() + self.DIFFICULTY_SELECTION_TIMEOUT
            clicks, ready_frames = 0, 0
            while time.monotonic() < deadline:
                self._check_stop()
                index, box = self.operator.locate_any(
                    [CWIMG.DOWN_ARROW, CWIMG.START_GAME], trace=False)
                self._check_stop()
                if time.monotonic() >= deadline:
                    break
                if box is not None and index == 1:
                    ready_frames += 1
                    if ready_frames >= 2:
                        return True
                else:
                    ready_frames = 0
                    if box is not None and index == 0:
                        if clicks >= self.DIFFICULTY_MAX_CLICKS:
                            logger.error("[难度选择] 降低职级达到点击上限，停止启动")
                            return False
                        if not self.operator.click_box(box, after_sleep=0.5):
                            logger.error("[难度选择] 降低职级点击失败，停止启动")
                            return False
                        clicks += 1
                self.operator.sleep(0.3)
            logger.error("[难度选择] 未能在时限内确认最低职级，停止启动")
            return False
        elif self.difficulty == Difficulty.CURRENT:
            # 当前难度：不操作
            logger.info("[难度选择] 保持当前难度")
        else:
            logger.warning(f"[难度选择] 未知难度模式：{self.difficulty}，使用当前难度")
        self._check_stop()
        return True

    def _handle_boss_info_flow(self) -> bool:
        """处理首领信息流程，抽离为独立方法。"""
        # 等待下一步提示
        next_step_box = self.operator.wait_img(
            CWIMG.NEXT_STEP,
            timeout=self.ENTRY_TRANSITION_TIMEOUT
        )
        if not next_step_box:
            logger.error("[Boss信息] 未识别到下一步提示")
            return False

        # 处理首领信息并点击下一步。
        self.operator.sleep(0.5)
        self.handle_boss_info()
        if not self.operator.click_box(next_step_box, after_sleep=2):
            logger.error("[Boss信息] 点击下一步按钮失败")
            return False
        blank = self.operator.locate(CWIMG.CLICK_BLANK, trace=False)
        if blank is not None:
            self.operator.click_box(blank, after_sleep=0.5)
        return True

    def _handle_invest_environment_flow(self) -> bool:
        # 检查投资环境界面
        if not self.operator.wait_img(CWIMG.INVEST_ENVIRONMENT,
                                      timeout=self.ENTRY_TRANSITION_TIMEOUT):
            from .entry_recovery import recover_invest_environment
            if recover_invest_environment(self) is None:
                logger.error("[投资环境] 未识别到投资环境界面")
                return False
        self.operator.sleep(1)  # 等待界面稳定
        self.handle_invest_environment()
        # 有些情况下点击投资环境界面后会再次弹出投资环境界面，需要再次处理
        if self.operator.locate(CWIMG.INVEST_ENVIRONMENT):
            self.handle_invest_environment()
        self.operator.sleep(4)
        return True

    # ==================== 继续进度进入逻辑（重构后） ====================
    def _enter_continue_game(self, continue_button_box) -> bool:
        """
        继续进度进入流程（重构后，异常处理更规范）
        :param continue_button_box: 继续按钮坐标框
        :return: True-成功，False-失败
        """
        if self._using_fullscreen_demo() and self._fullscreen_resume_checkpoint() is None:
            return self._fail_startup("fullscreen_unowned_run",
                "全屏体验版没有与当前攻略匹配的续跑记录，请用影子模式继续原对局，或在主菜单开新局。")
        self.is_continue = True
        # 点击继续按钮
        if not self.operator.click_box(continue_button_box, after_sleep=1):
            logger.error("[继续进度] 点击继续按钮失败")
            return False

        try:
            # 等待空白提示并点击
            self.operator.sleep(2)
            click_blank_box = self.operator.wait_img(
                CWIMG.CLICK_BLANK,
                timeout=self.ENTRY_TRANSITION_TIMEOUT
            )
            if not click_blank_box:
                logger.error("[继续进度] 未识别到点击空白提示")
                return False
            self.operator.click_box(click_blank_box, after_sleep=2)
            logger.info("[继续进度] 进入对局成功")
            return True
        except ThreadStoppedError:
            raise
        except Exception as e:
            logger.error(f"[继续进度] 流程异常：{str(e)}", exc_info=True)
            return False

    # ==================== 对局初始化（重构后） ====================
    def _initialize_game(self) -> bool:
        """
        对局初始化（重构后，区分继续进度和新游戏）
        :return: True-初始化成功，False-初始化失败
        """
        deadline = self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS)
        self.operator.sleep(min(1, max(0, deadline - time.monotonic())))
        self._check_stop()
        if time.monotonic() >= deadline:
            self._startup_observation_retryable = True
            return False
        if self.is_continue:
            # 继续进度：获取前台角色信息
            logger.info("[初始化] 继续进度")
            tea = getattr(self, "_startup_unopened_tea", None)
            resumed_shopping = getattr(self, "_startup_battle_shopping", None)
            if (resumed_shopping is not None and (tea is not None
                    or resumed_shopping != self._session_store.checkpoint
                    or self._session_store._read()[0] != resumed_shopping
                    or resumed_shopping.pending_battle_id != self._pending_battle_id
                    or self._battle_entry_confirmed)):
                self._session_store.checkpoint = None
                raise PurchaseConfirmationRequired("旧出战待核期间会话已变化，保留磁盘记录")
            if tea is not None:
                # 事件棋盘没有普通商店和阵容设置。begin 后再次读取事件页，再将初始化交给游戏循环。
                earlier_frame, earlier_board = tea
                frame = self._capture_page_frame()
                page = self._observe_selection_return(frame, full_navigation=False)
                board = self._tea_entry_board(frame) if page[0] == "preparation" else None
                if frame is earlier_frame or not self._same_tea_entry_board(earlier_board, board):
                    action = self._season_preparation_action(frame) if page[0] == "preparation" else None
                    if action is not None and normalized_label(action.source) != "幕后茶歇":
                        self._startup_unopened_tea = None
                    self._startup_observation_retryable = True
                    return False
                self._check_page_navigation_deadline(deadline)
                self._startup_unopened_tea = None
            elif not self._set_shop_open(False):
                self._startup_observation_retryable = True
                logger.warning("[初始化] 继续进度的准备界面尚未确认，继续自动复核")
                return False
            if (resumed_shopping is not None and (resumed_shopping != self._session_store.checkpoint
                    or resumed_shopping.pending_battle_id != self._pending_battle_id
                    or self._battle_entry_confirmed)):
                self._session_store.checkpoint = None
                raise PurchaseConfirmationRequired("旧出战待核期间会话已变化，保留磁盘记录")
            if self._pending_battle_id is not None:
                if self._battle_entry_confirmed:
                    self._confirm_completed_battle("resumed_confirmed_preparation")
                else:
                    if resumed_shopping is not None:
                        self._record_startup_battle_shopping_checkpoint(pending_battle_id=None, pending_actions=[])
                        self._startup_battle_shopping = self._session_store.checkpoint
                    elif not self._record_checkpoint(pending_battle_id=None):
                        self._fail_battle("battle_checkpoint_not_saved")
                    self._pending_battle_id = None
                    logger.warning("[真实战斗] 准备页已确认；清除缺入战证据的旧点击意图，不计战斗")
            if tea is None:
                self.refresh_character(equip=False)
        else:
            for area in ('on_field', 'off_field'):
                self._observations[area] = [SlotObservation(i, SlotState.EMPTY, occupied=False,
                    evidence='new_game_empty') for i in range(len(getattr(self, area + '_area')))]
        # 新局从空场开始；续局必须观测实际场地。
        return True

    def handle_boss_info(self) -> None:
        """处理进入对局后可能出现的首领信息提示框。
若需额外操作，例如记录首领信息或调整攻略，可在此方法中实现。
"""
        ...

    def handle_invest_environment(self) -> None:
        """处理投资环境界面

        标准模式下，简单地选择中间的投资环境或选择尚未收集的投资环境，点击确定即可。
        """
        if not self.operator.click_img(CWIMG.COLLECTION):
            self.operator.click_point(0.5, 0.5, tag="选择中间的投资环境")
        self.operator.click_img(IMG.ENSURE2, after_sleep=1)
        if self.operator.locate(CWIMG.INVEST_ENVIRONMENT):
            self.operator.click_point(0.5, 0.5, after_sleep=1)
            self.operator.click_img(IMG.ENSURE2, after_sleep=1)

    def _open_strategy_menu(self):
        """只重试准备页上的攻略入口，返回实际出现的下一级控件。"""
        deadline = time.monotonic() + self.ENTRY_TRANSITION_TIMEOUT
        button = self.operator.wait_img(CWIMG.STRATEGY, timeout=self.ENTRY_TRANSITION_TIMEOUT)
        self._check_stop()
        if button is None or time.monotonic() >= deadline:
            return -1, None
        self.operator.click_box(button, after_sleep=1)
        retries = 0
        previous_frame = previous_center = None
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self._capture_page_frame()
            page = self._startup_return_phase(frame)
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            if page == "strategy":
                for index, template in enumerate((CWIMG.ENTER_STRATEGY_CODE, CWIMG.HOT_STRATEGIES)):
                    control = self._locate_page_template(template, frame)
                    if control is not None and time.monotonic() < deadline:
                        return index, control
            button = (self._locate_page_template(CWIMG.STRATEGY, frame)
                      if page == "preparation" and retries < 3 else None)
            center = button.center if button is not None else None
            if (center is not None and previous_center is not None and frame is not previous_frame
                    and max(abs(a-b) for a, b in zip(center, previous_center)) <= 12):
                self._check_stop()
                if time.monotonic() >= deadline:
                    break
                retries += 1
                logger.info(f"[攻略入口] 准备页仍显示攻略按钮，重试 {retries}/3")
                self.operator.click_box(button, after_sleep=1)
                center = None
            previous_frame, previous_center = frame, center
            self.operator.sleep(min(.25, max(0, deadline - time.monotonic())))
        self._check_stop()
        return -1, None

    def _strategy_code_dialog(self, frame):
        return self._strategy_code_confirm_box(frame) is not None

    def _strategy_code_confirm_box(self, frame):
        if frame is None:
            return None
        confirm = self._locate_page_template(IMG.ENSURE2, frame)
        if confirm is None:
            return None
        x, y = confirm.center
        if not (.54 * frame.width < x < .70 * frame.width
                and .62 * frame.height < y < .76 * frame.height):
            return None
        if any(normalized_label(box.source) == '输入攻略码'
               for box in self._season_boxes(frame, (.40, .27, .60, .35))):
            return confirm
        return None

    def _strategy_code_list_entry(self, frame):
        if frame is None:
            return None
        entry = self._locate_page_template(CWIMG.ENTER_STRATEGY_CODE, frame)
        if entry is None:
            return None
        x, y = entry.center
        if (.68 * frame.width < x < .88 * frame.width
                and .85 * frame.height < y < .98 * frame.height
                and self._startup_return_phase(frame) == "strategy"):
            return entry
        return None

    def _open_strategy_code_dialog(self, entry):
        deadline = self._page_navigation_limit(self.ENTRY_TRANSITION_TIMEOUT)
        if entry is None or time.monotonic() >= deadline:
            return False
        self.operator.click_box(entry, after_sleep=1)
        previous_frame = previous_center = None
        retries = 0
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self._capture_page_frame()
            if self._strategy_code_dialog(frame):
                return True
            entry = self._strategy_code_list_entry(frame)
            center = entry.center if entry is not None else None
            if (retries < 2 and center is not None and previous_center is not None
                    and frame is not previous_frame and time.monotonic() < deadline
                    and max(abs(a - b) for a, b in zip(center, previous_center)) <= 12):
                retries += 1
                logger.info(f"[攻略码恢复] 仍在攻略列表，重新点击输入按钮 {retries}/2")
                self.operator.click_box(entry, after_sleep=1)
                center = None
            previous_frame, previous_center = frame, center
            self.operator.sleep(min(.3, max(0, deadline - time.monotonic())))
        return False

    def handle_game_entered(self, *, recover_dialog=False, recover_entry=None) -> bool:
        """初始化前应用新局攻略；开局重刷钩子保持独立。"""
        if not self.strategy_code or (self.is_continue and not recover_dialog and recover_entry is None):
            return True
        step = "open_strategy"
        try:
            self._check_stop()
            if recover_dialog:
                if not self._strategy_code_dialog(self._capture_page_frame()):
                    return self._fail_startup('strategy_code_dialog_changed', '恢复时攻略码弹窗已变化')
                logger.info('[攻略码恢复] 已确认输入攻略码弹窗，替换旧码并提交一次')
            elif recover_entry is not None:
                step = "open_code_entry"
                if not self._open_strategy_code_dialog(recover_entry):
                    return self._fail_startup("strategy_code_dialog_missing", "攻略码输入页面未确认")
            else:
                index, entry = self._open_strategy_menu()
                if entry is None:
                    return self._fail_startup("strategy_open_failed", "未能确认攻略页面已打开")
                step = "open_code_entry"
                if index == 1:
                    self._check_stop()
                    if not self.operator.click_box(entry, after_sleep=1):
                        return self._fail_startup("strategy_navigation_failed", "切换攻略页面失败")
                    entry = self.operator.wait_img(CWIMG.ENTER_STRATEGY_CODE,
                                                   timeout=self.ENTRY_TRANSITION_TIMEOUT)
                self._check_stop()
                if not self._open_strategy_code_dialog(entry):
                    return self._fail_startup("strategy_code_dialog_missing", "攻略码输入页面未确认")
            self._check_stop()
            if not self.operator.click_point(0.5, 0.5, after_sleep=1, tag="攻略码输入框"):
                return self._fail_startup("strategy_code_focus_failed", "攻略码输入框点击失败")
            step = "paste_code"
            self._check_stop()
            if recover_dialog and not self.operator.press_key('ctrl+a'):
                return self._fail_startup('strategy_code_select_failed', '无法选中原攻略码')
            self.operator.copy(self.strategy_code)
            self._check_stop()
            self.operator.paste()
            self.operator.sleep(1)

            step = "confirm_code"
            confirm = self._strategy_code_confirm_box(self._capture_page_frame())
            self._check_stop()
            if confirm is None or not self.operator.click_box(confirm, after_sleep=1):
                return self._fail_startup("strategy_code_confirm_failed", "攻略码提交失败")
            step = "apply_strategy"
            apply = self.operator.wait_img(CWIMG.APPLY_STRATEGY, timeout=self.ENTRY_TRANSITION_TIMEOUT)
            self._check_stop()
            if apply is None or not self.operator.click_box(apply, after_sleep=1):
                return self._fail_startup("strategy_apply_failed", "未能应用分享码对应攻略")
            # 已有的“取消应用”图像是攻略已应用的明确证据；
            # 仅发送点击或按钮消失都不是。
            if not self._confirm_startup_images((self.STRATEGY_APPLIED_IMAGE,),
                                                self.ENTRY_TRANSITION_TIMEOUT):
                return self._fail_startup("strategy_apply_unconfirmed", "攻略应用结果未确认")

            step = "return_to_preparation"
            if self._return_to_startup_preparation():
                logger.info("[启动流程] 攻略已应用并返回准备界面")
                return True
            return self._fail_startup("strategy_return_unconfirmed", "应用攻略后未能确认准备界面")
        except ThreadStoppedError:
            raise
        except Exception as error:
            return self._fail_startup("strategy_import_error",
                                      f"攻略导入异常，步骤={step}：{error}")

    def _startup_equipment_tracking_close(self, frame):
        """仅在同一帧中配对当前弹窗的标题与关闭控件，并返回该控件。"""
        self._check_stop()
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return None
        title = self._locate_page_template(CWIMG.EQUIPMENT_TRACKING_TITLE, frame)
        if title is None:
            return None
        close = self._locate_page_template(CWIMG.EQUIPMENT_TRACKING_CLOSE, frame)
        if close is None:
            return None
        width, height = frame.size
        tx, ty = title.center
        cx, cy = close.center
        # 关闭按钮须位于同一标题栏且明显在标题右侧，屏幕其他位置的叉号不能作为点击依据。
        if not (0.25 * width <= tx <= 0.42 * width
                and 0.15 * height <= ty <= 0.38 * height
                and 0.30 * width <= cx - tx <= 0.48 * width
                and abs(cy - ty) <= 0.035 * height):
            return None
        self._check_stop()
        return close

    def _startup_return_phase(self, frame):
        """用当前帧的两个整备控件及明确的弹窗排除条件判断页面。此处只检查现有像素，不触发 OCR、额外截图、模板等待或输入。
        整备页也显示左上角退出图标，单独看到它无法排除弹窗。
        """
        self._check_stop()
        if frame is None or tuple(frame.size) != (
                self.operator.window_context.width, self.operator.window_context.height):
            return "unknown"
        if shop_character_detail_present(frame):
            return "blocked"
        locate = lambda template: self._locate_page_template(template, frame)
        # 这些文字属于确认或放弃弹窗。透过弹窗看到整备控件时，既不能认作启动成功，也不能再按 Esc。
        for template in (IMG.ENSURE, IMG.ENSURE2,
                         CWIMG.WITHDRAW_AND_SETTLE):
            if locate(template) is not None:
                return "blocked"
        # 应用攻略并离开页面后可能出现装备追踪。装备追踪弹窗后的整备控件不能作为启动证据。
        if locate(CWIMG.EQUIPMENT_TRACKING_TITLE) is not None:
            return ("equipment_tracking"
                    if self._startup_equipment_tracking_close(frame) is not None else "blocked")
        # 攻略导航各层都要求正向识别页面，未知页和退出菜单不尝试按 Esc。
        for template in (self.STRATEGY_APPLIED_IMAGE, CWIMG.ENTER_STRATEGY_CODE,
                         CWIMG.HOT_STRATEGIES, CWIMG.BACK_PREPARE_PAGE,
                         CWIMG.APPLY_STRATEGY):
            if locate(template) is not None:
                return "strategy"
        if locate(CWIMG.PREPARATION_STAGE) is None:
            return "unknown"
        if self._season_preparation_action(frame) is not None or locate(CWIMG.FOLD) is not None:
            return "preparation"
        return "unknown"

    def _return_to_startup_preparation(self):
        """直接核实两张新截图，省去原本以三秒为一段的轮询。总预算限制后续观测和导航。
        只允许在到期前已启动的第二次有效读取完成整备确认，超时后不授权输入或第三次截图。
        """
        started = time.monotonic()
        deadline = started + self.ENTRY_TRANSITION_TIMEOUT
        previous, stable, escapes, frames, misses = None, 0, 0, 0, 0
        tracking_closes = 0
        slowest = 0.0
        while time.monotonic() < deadline:
            self._check_stop()
            observed_at = time.monotonic()
            frame = self._capture_page_frame()
            phase = self._startup_return_phase(frame)
            self._check_stop()
            now = time.monotonic()
            frames += 1
            slowest = max(slowest, now - observed_at)
            stable = stable + 1 if phase == previous else 1
            previous = phase
            if phase == "preparation" and stable >= 2:
                if now - started >= 3 or misses or tracking_closes:
                    logger.info(f"[启动返回确认] 结果=confirmed 帧数={frames} "
                                f"Esc={escapes} 追踪关闭={tracking_closes} 耗时={now - started:.2f}s "
                                f"最慢帧={slowest:.2f}s")
                return True
            if now >= deadline:
                break
            if phase == "equipment_tracking":
                if stable >= 2 and tracking_closes == 0:
                    close = self._startup_equipment_tracking_close(frame)
                    self._check_stop()
                    if time.monotonic() >= deadline:
                        break
                    if close is not None:
                        tracking_closes += 1
                        if not self.operator.click_box(close):
                            logger.warning("[启动返回确认] 结果=tracking_close_failed")
                            return False
                        logger.info("[启动返回确认] 已确认装备追踪弹窗，尝试关闭一次；重新观察准备界面")
                        previous, stable = None, 0
                        self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
                        continue
                # 弹窗持续存在或重复出现时，最多执行一次关闭动作。
                misses += 1
                self.operator.sleep(min(0.2, max(0, deadline - time.monotonic())))
                continue
            if phase == "strategy" and stable >= 2:
                if escapes >= 3:
                    break
                self._check_stop()
                if time.monotonic() >= deadline:
                    break
                if not self.operator.press_key("esc"):
                    logger.warning(f"[启动返回确认] 结果=escape_failed 帧数={frames} "
                                   f"Esc={escapes} 耗时={time.monotonic() - started:.2f}s")
                    return False
                escapes += 1
                previous, stable = None, 0
                self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
            elif phase not in ("preparation", "strategy"):
                misses += 1
                # 只有观测失败或受到阻塞时才退避。两帧确认成功时，直接接受当前结果，无需额外等待或未来输入。
                self.operator.sleep(min(0.2, max(0, deadline - now)))
        self._check_stop()
        logger.warning(f"[启动返回确认] 结果=unconfirmed 阶段={previous} 帧数={frames} "
                       f"连续证据={stable} Esc={escapes} 追踪关闭={tracking_closes} "
                       f"耗时={time.monotonic() - started:.2f}s 最慢帧={slowest:.2f}s")
        return False

    def _confirm_startup_images(self, templates, timeout):
        """要求两次新鲜的明确观测，不再发送输入。"""
        deadline = time.monotonic() + timeout
        stable = 0
        while time.monotonic() < deadline:
            self._check_stop()
            index, box = self.operator.locate_any(list(templates), trace=False)
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            stable = stable + 1 if box is not None and index >= 0 else 0
            if stable >= 2:
                return True
            self.operator.sleep(0.3)
        return False

    def handle_game_initialized(self) -> bool:  # NOQA
        """对局初始化完成后的处理逻辑，默认不操作；子类可重写以添加逻辑。
        在角色放置和备战席识别完成后、正式进入游戏循环前调用。
        返回值：True 表示继续游戏循环，False 表示中止进入流程。
        """
        return True

    def abort_and_return(self) -> bool:
        """中止当前对局并返回开始页面"""
        logger.info("中止当前对局并返回开始页面")
        index, box = self.operator.wait_any_img([CWIMG.QUIT, CWIMG.WITHDRAW_AND_SETTLE])
        if index<0:
            return False
        if index == 0:
            self.operator.click_box(box, after_sleep=1)
            self.operator.click_img(CWIMG.WITHDRAW_AND_SETTLE)
        elif index == 1:
            self.operator.click_box(box)
        b = self.operator.wait_img(CWIMG.NEXT_STEP)
        if b is None:
            return False
        self.handle_game_over(None)
        return True

    def _ensure_shopping_observations(self, *, force=False):
        """打开经济运营商店前，先解决不完整的棋盘证据。"""
        self._complete_incremental_field_observation()
        if self.economy_config is None and not force:
            return True
        while True:
            self._check_stop()
            for area, observations in self._observations.items():
                for index, obs in enumerate(observations):
                    missing = observation_identity(obs) is None or (
                        obs.state == SlotState.KNOWN and not getattr(obs.character, "is_npc", False)
                        and (type(obs.stars) is not int or not 1 <= obs.stars <= 3))
                    if missing or (area, index) in self._dirty_slots:
                        if area == "in_hand":
                            self._bench_dirty = True
                        else:
                            self._dirty_slots.add((area, index))
            if self._layout_valid and not self._dirty_slots and not self._bench_dirty:
                return True
            # 使用准备阶段已有的恢复额度；首个主力
            # 仍可能尚未获得，只要求已有证据明确。
            if not self._resume_shopping_after(ShoppingResult(
                    ActionResult.INDETERMINATE, reason="purchase_targets_unknown")):
                return False

    def _shopping_evidence_gaps(self):
        gaps = []
        if not self._layout_valid:
            diagnostics = getattr(self._vision, "last_layout_diagnostics", {})
            reason = (diagnostics.get("evidence", "backend_layout_not_confirmed")
                      if isinstance(diagnostics, dict) else "backend_layout_not_confirmed")
            gaps.append("layout=" + str(reason))
        for area, observations in self._observations.items():
            missing = []
            for index, obs in enumerate(observations):
                complete = self._complete_slot_observation(obs)
                if complete and (area, index) not in self._dirty_slots:
                    continue
                evidence = obs.evidence
                if not complete and obs.state == SlotState.KNOWN and observation_identity(obs) is not None:
                    evidence = f"stars_unconfirmed({obs.character.name})"
                missing.append(f"{index}:{evidence}")
            if missing:
                gaps.append(area + "=[" + ",".join(missing) + "]")
        now = time.monotonic()
        stale_field = [f"{area}[{index}]" for area in ("on_field", "off_field")
                       for index in range(len(self._observations[area]))
                       if self._slot_needs_scan(area, index, now)]
        if stale_field:
            gaps.append("field_receipts=[" + ",".join(stale_field) + "]")
        return "; ".join(gaps) or "no_slot_gap"

    def _resume_shopping_after(self, result):
        """按原有恢复额度补读购物证据，不在这里布阵或出售。"""
        if result.reason == "purchase_roster_unconfirmed":
            return self._resume_confirmed_purchase_roster(result)
        self._stop_uncertain_purchase(result)
        if (result.reason == "purchase_baseline_unknown"
                and self._purchase_pending_names - self._confirmed_purchase_names):
            self._stop_uncertain_purchase(replace(result,
                result=ActionResult.INDETERMINATE, reason="purchase_recheck_unknown"))
        if getattr(result, "confirmed_purchases", 0) > 0:
            self._post_purchase_placement_pending = True
        if result.reason in {"partial_store", SHOP_INPUT_WITHHELD_PREFIX + "fresh_shop_row_conflict"}:
            self._check_stop()
            checkpoint = getattr(self._session_store, "checkpoint", None)
            if not any((result.attempted_purchases, result.confirmed_purchases, result.refreshes,
                        result.experience_purchases, self._purchase_pending_names,
                        (getattr(self, "_deferred_purchase_cycle", None) or {}).get("receipts"),
                        self._preparation_hard_blocker(skip_reward=True), self._season_event_receipt,
                        self._runtime_advance_pending, self._invest_simple_equipment_pending,
                        self._supply_unknown_pending, self._bench_full_failure_pending,
                        getattr(checkpoint, "pending_actions", ()))):
                logger.info(f"[商店识别] 本页无未结输入，原因={result.reason}，保留余额并转入整备")
                return False
        if (result.reason == "purchase_evidence_unknown" and not self._purchase_pending_names
                and getattr(result, "attempted_purchases", 0) == 0):
            logger.warning("[购前识别] 未发送购买输入，结束本轮购物并继续整备；原因=" + result.reason)
            return False
        if result.reason in {"economy_evidence_not_confirmed", "shop_not_open",
                             "final_round_page_unknown"} and not self._purchase_pending_names:
            self._record_observation_issue(result.reason,
                "本轮购物证据不足，保留余额并继续已确认棋盘的整备，后续准备阶段重新读取")
            return False
        if result.reason == "shopping_evidence_deferred":
            if self._purchase_pending_names:
                raise RuntimeError("购后动作尚未确认，不能降级跳过："
                                   + ",".join(sorted(self._purchase_pending_names)))
            return False
        if result.reason in {"unknown_coins", "unknown_coins_after_refresh",
                "economy_gold_not_confirmed", "unknown_xp_cost", "unknown_roll_cost",
                "unknown_action_cost", "experience_no_progress", "refresh_no_progress",
                "final_round_refresh_not_confirmed"}:
            if self._purchase_pending_names:
                attempts = getattr(self, "_economy_recovery_attempts", 0)
                if attempts < self.preparation_budget["recoveries"]:
                    self._economy_recovery_attempts = attempts + 1
                    self._recover_preparation_observations("purchase_recheck_unknown")
            logger.warning(f"[金币校验] 本轮消费结束：{result.reason}；记录错误，继续整备和后续任务")
            return False
        recover_reasons = {"purchase_recheck_unknown", "purchase_targets_unknown", "purchase_baseline_unknown",
            "purchase_space_unknown", "upgrade_gate_unknown", "upgrade_gate_demand_unknown",
            "unknown_level", "unknown_coins", "economy_gold_not_confirmed",
            "purchase_evidence_unknown", "full_shop_recovery_unknown",
            "shop_not_open_after_recheck", "unknown", "partial_store",
            "final_round_unknown", "final_round_page_unknown",
            "final_round_experience_unknown", "final_round_upgrade_not_confirmed",
            "final_round_refresh_not_confirmed"}
        if result.reason in recover_reasons or result.reason.startswith(SHOP_INPUT_WITHHELD_PREFIX):
            attempts = getattr(self, "_economy_recovery_attempts", 0)
            if attempts >= self.preparation_budget["recoveries"]:
                # 已发送购买输入必须结清观测；不能把未确认合成或落位
                # 当作可跳过的优化。仅纯识别不足允许转入整备门槛。
                if self._purchase_pending_names or result.reason in {
                        "purchase_recheck_unknown", "purchase_evidence_unknown"}:
                    raise RuntimeError("购后证据恢复无进展：" + result.reason
                                       + "；当前缺口=" + self._shopping_evidence_gaps())
                logger.warning("[购物恢复] 补读额度已用完，暂停消费并转入整备："
                               + result.reason + "；当前缺口=" + self._shopping_evidence_gaps())
                return False
            self._economy_recovery_attempts = attempts + 1
            logger.info(f"[购物恢复] 原因={result.reason} 补读={attempts + 1}，沿用本准备期购物额度")
            self._check_stop()
            if not self._set_shop_open(False):
                raise RuntimeError("购物恢复未确认准备界面")
            self._invalidate_level()
            if result.reason == "upgrade_gate_unknown":
                from .silver_wolf_fee_recovery import recover_unknown_silver_wolf_fee
                if recover_unknown_silver_wolf_fee(self, result,
                        battle_template=CWIMG.BATTLE, stop_type=ThreadStoppedError, logger=logger):
                    return True
            if result.reason == "final_round_unknown":
                self._round_read_attempts = 0
            if not self._layout_valid or self._backend_unknown_slots:
                logger.info("[购物恢复] 后台布局失效，先重新确认完整布局和角色")
                self.refresh_backend_character(equip=False, recover_layout=True)
                if not self._layout_valid:
                    # 后续有界恢复可以重试布局；
                    # 读取单个槽位不能修复缺失的布局证据。
                    logger.warning("[购物恢复] 后台布局仍未确认，保留未知状态等待下一次恢复")
                    return True
            for area in ("on_field", "off_field"):
                for i, obs in enumerate(self._observations[area]):
                    if obs.state == SlotState.UNKNOWN or (obs.character is not None
                            and not obs.character.is_npc and obs.stars is None):
                        self._dirty_slots.add((area, i))
            self._refresh_dirty_field()
            if self._bench_dirty or any(o.state == SlotState.UNKNOWN for o in self._observations["in_hand"]):
                self.get_in_hand_area(True)
            return True
        if result.result != ActionResult.CONFIRMED:
            raise RuntimeError("购物动作未确认：" + result.reason)
        return False

    def _purchase_recheck_failure_reason(self):
        pending = self._purchase_pending_names
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        if (pending and pending <= self._confirmed_purchase_names
                and ledger.get("pending") is None):
            return "purchase_roster_unconfirmed"
        return "purchase_recheck_unknown"

    # Yukki/ssyb：已成交采购和后续阵容核对分别结清，恢复旧阵容时不得重复扣费。
    def _resume_confirmed_purchase_roster(self, result):
        """使用现有恢复额度补读证据，避免重复购买。"""
        names = set(self._purchase_pending_names)
        if self._purchase_recheck_failure_reason() != "purchase_roster_unconfirmed":
            self._stop_uncertain_purchase(replace(result, reason="purchase_recheck_unknown"))
            raise PurchaseConfirmationRequired("购后交易凭据不完整，停止消费并保留现场")
        self._post_purchase_placement_pending = True
        active = self._shopping_active
        self._shopping_active = True  # 补核阵容期间禁止触发补给或事件输入。
        owns_shopping_clock = getattr(self, "_shopping_clock_started", None) is None
        if owns_shopping_clock:
            self._shopping_clock_started = time.monotonic()
        try:
            while self._economy_recovery_attempts < self.preparation_budget["recoveries"]:
                self._check_stop()
                self._economy_recovery_attempts += 1
                logger.info(f"[购买已确认/阵容待复核] 角色={sorted(names)} "
                    f"补读={self._economy_recovery_attempts}/{self.preparation_budget['recoveries']}；"
                    "沿用原购物额度，仅重新观察，不重复购买")
                if not self._record_checkpoint(phase="purchase_roster_pending", pending_actions=[
                        "purchase_confirmed_roster_pending:" + name for name in sorted(names)]):
                    raise PurchaseRosterConfirmationRequired("购买已确认，但阵容复核收据无法保存，保留现场")
                if self._recheck_purchased_characters(names):
                    if not self._record_checkpoint(phase="preparation", pending_actions=[]):
                        raise PurchaseRosterConfirmationRequired("阵容已读全，但复核结果无法保存，停止后续输入")
                    logger.info("[购买已确认/阵容已复核] 按当前真实库存重新计算需求")
                    return True
            details = dict(reason="purchase_roster_unconfirmed", transaction_status="confirmed",
                roster_status="unconfirmed", names=sorted(names),
                confirmed_purchases=result.confirmed_purchases, gaps=self._shopping_evidence_gaps())
            logger.error(f"[购买已确认/阵容待复核] 补读额度用完：{details}")
            self._record_checkpoint(phase="purchase_roster_pending", execution_status="error",
                pending_actions=["purchase_confirmed_roster_pending:" + name for name in sorted(names)])
            # 重新截取当前阵容，旧的展开商店交易帧无法充当本次基线。
            self._vision.capture_sample("purchase_roster_unconfirmed", details, critical=True)
            raise PurchaseRosterConfirmationRequired("购买已确认成功，但阵容仍有未识别或过期槽位，"
                "已保留存档并停止；不会重复购买。原因=purchase_roster_unconfirmed；"
                + self._shopping_evidence_gaps())
        except (ThreadStoppedError, InterruptedError, PurchaseConfirmationRequired):
            raise
        except Exception as error:
            # 观测失败时，保留已成交记录及未完成的阵容核对。若交给通用页面恢复，这部分待办可能被清除。
            raise PurchaseRosterConfirmationRequired(
                "购买已确认，阵容补读异常，已停止后续输入：" + str(error)) from error
        finally:
            if owns_shopping_clock:
                self._credit_shopping_time()
            self._shopping_active = active

    def _stop_uncertain_purchase(self, result):
        """让结果未明的交易留待补证，避免通用页面恢复重复输入。"""
        uncertain = {'purchase_not_confirmed', 'purchase_stall_inventory_changed',
                     'purchase_stall_context_changed', 'purchase_recheck_unknown'}
        if (result.reason not in uncertain or result.result == ActionResult.CONFIRMED
                or not (result.attempted_purchases or self._purchase_pending_names)):
            return
        details = dict(reason=result.reason, attempts=result.attempted_purchases,
            pending=sorted(self._purchase_pending_names))
        if self._vision.diagnostics_enabled:
            details['confirmations'] = self._last_purchase_diagnostics
        logger.error(f"[购买待核实] {details}")
        self._record_checkpoint(phase='purchase_pending', execution_status='error')
        if self._vision.diagnostics_enabled:
            try:
                sample = self._vision.capture_sample('purchase_unconfirmed', details, critical=True,
                    frame=self._last_store_frame,
                    related_images=(('before_purchase', self._purchase_frame_before),))
                logger.warning(f"[购买诊断] 画面={sample}；保存结果={self._vision.last_sample_reason}")
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                logger.warning(f"[购买诊断] 保存未完成：{type(error).__name__}")
        raise PurchaseConfirmationRequired('购物结果尚未确认，已保留存档并停止本次运行，'
            '避免重复购买；请检查游戏画面及购买诊断。原因=' + result.reason)

    def _capture_page_frame(self):
        """一张帧属于一次观测流程，绝不沿用到下一输入动作。"""
        self._check_stop()
        self._vision._terminal_action_frame = None
        capture = getattr(self.operator, "screenshot", None)
        if not callable(capture):
            return None
        try:
            frame = capture()
        except ThreadStoppedError:
            raise
        except Exception:
            return None
        self._check_stop()
        return frame

    def _locate_page_template(self, template, frame):
        self._check_stop()
        if frame is None:
            return self.operator.locate(template, trace=False)
        if getattr(self, "_page_match_frame", None) is not frame:
            previous_frame, previous_results, previous_pixels = getattr(
                self, "_page_match_previous", (None, None, None))
            self._page_match_previous = (getattr(self, "_page_match_frame", None),
                                        getattr(self, "_page_match_results", None),
                                        getattr(self, "_page_match_pixels", None))
            self._page_match_frame = frame
            self._page_match_results = previous_results if frame is previous_frame else {}
            self._page_match_pixels = previous_pixels if frame is previous_frame else {}
        # 自有图片读取错误仍直接报告；非自有路径错误保持原匹配失败语义。
        image = load_template(template)
        try:
            import pyscreeze
            grayscale = pyscreeze.GRAYSCALE_DEFAULT
            version = template_cache_key(template)
        except ThreadStoppedError:
            raise
        except Exception:
            return None
        # 文件版本变更立即失效。此结果缓存最多属于一张截图，包含未命中结果。
        key = (version, self.operator.tm_confidence, grayscale)
        if version is not None and key in self._page_match_results:
            match = self._page_match_results[key]
            self._check_stop()
            return Box(*match, source=template) if match is not None else None
        try:
            haystack = frame
            if getattr(pyscreeze, "_useOpenCV", False):
                if grayscale not in self._page_match_pixels:
                    self._page_match_pixels[grayscale] = pyscreeze._load_cv2(frame, grayscale)
                haystack = self._page_match_pixels[grayscale]
                image = load_match_template(template, grayscale)
                match = locate_first(image, haystack, confidence=self.operator.tm_confidence)
            else:
                match = pyscreeze.locate(image, haystack,
                    confidence=self.operator.tm_confidence)
        except ThreadStoppedError:
            raise
        except pyscreeze.ImageNotFoundException:
            match = None
        except Exception:
            return None
        self._check_stop()
        if version is not None:
            self._page_match_results[key] = match
        return Box(*match, source=template) if match is not None else None

    def _runtime_advance_candidate(self, frame=None, *, allow_ocr=True):
        """识别导航标签，绝不识别任意可点击的商店选项。"""
        for template, label in ((CWIMG.CLICK_BLANK, "点击空白处关闭"),
                                (CWIMG.NEXT_STEP, "下一步")):
            self._check_stop()
            box = self._locate_page_template(template, frame)
            if box is not None:
                return label, box
        if not allow_ocr:
            return None
        read_boxes = getattr(self.operator, "ocr_boxes", None)
        if frame is None and not callable(read_boxes):
            return None
        allowed = {"下一步", "下一页", "继续", "继续挑战", "进入下阶段", "进入下一阶段",
                   "前往下一阶段", "点击屏幕", "点击屏幕继续", "点击任意处继续",
                   "点击任意位置继续", "点击空白处继续", "点击空白继续",
                   "点击空白处关闭", "点击空白加速"}
        if frame is None:
            boxes = read_boxes(from_x=0.05, from_y=0.35, to_x=0.95, to_y=0.98,
                               confidence=0.9, trace=False)
        else:
            width, height = self.operator.window_context.width, self.operator.window_context.height
            roi = (width * 0.05, height * 0.35, width * 0.95, height * 0.98)
            left, top = int(roi[0]), int(roi[1])
            try:
                rows = self._vision._engine_ocr(frame.crop(roi).convert("L"),
                                                minimum_confidence=0.9)
            except ThreadStoppedError:
                raise
            except Exception:
                rows = None
            boxes = []
            for row in rows or ():
                try:
                    # 遵循 operator.ocr_boxes 的严格置信度阈值，
                    # 也适用于返回未过滤旧式元组的引擎。
                    if not isinstance(row[1], str) or not row[2] > 0.9:
                        continue
                    boxes.append(Box(row[0][0][0] + left, row[0][0][1] + top,
                        row[0][2][0] - row[0][0][0], row[0][2][1] - row[0][0][1], source=row[1]))
                except (IndexError, TypeError, ValueError):
                    continue
        self._check_stop()
        candidates = []
        for box in boxes or ():
            label = re.sub(r"[\s·。！!…]", "", box.source)
            if label in allowed:
                candidates.append((label, box))
        if len(candidates) != 1:
            return None
        label, box = candidates[0]
        if frame is not None and label == "点击空白处继续":
            notice = self._strong_enemy_notice(frame)
            if notice is not None:
                return "点击空白处关闭", notice[0]
        return label, box

    def _observe_page_frame(self, frame, *, ignore_pending_equipment=False,
                            ignore_pending_selection=False, full_navigation=True,
                            post_battle_ocr_light=False):
        """同帧只读分类：终局、阻挡弹窗、节点、底层页面依次认证。

        pending 的忽略开关仅用于各自确认循环读取退场证据；普通入口
        不得忽略未完成的输入，也不得在截图失败后拼接多张帧的命中结果。
        """
        self._check_stop()
        if frame is None:
            return "unknown", None
        window = self.operator.window_context.width, self.operator.window_context.height
        if tuple(frame.size) != window:
            return "unknown", None
        replacement = self._protagonist_replacement(frame)
        if replacement is not None:
            return 'protagonist_replacement', replacement
        if self._protagonist_replacement_hint(frame):
            return 'unknown', None
        protagonist_dialog = self._protagonist_read_frame(frame)
        protagonist_preview = self._protagonist_preview(frame)
        preview_marker = self._protagonist_preview_hint(frame)
        # 高频商店确认和已预筛的战后页面只对终局模板候选执行完整结果 OCR。
        terminal_candidate = (not protagonist_dialog['matched'] and protagonist_preview is None
            and ((full_navigation and not post_battle_ocr_light) or any(
                self._vision._terminal_template_point(frame, name) is not None
                for name in TERMINAL_TEMPLATES)))
        screen = self._vision.read_battle_screen(frame) if terminal_candidate else None
        if screen is not None and screen.state in TERMINAL_STATES:
            return "terminal", screen
        equipment_choice = self._read_equipment_choice(frame)
        if equipment_choice is not None and equipment_choice.matched:
            return "equipment_choice", equipment_choice
        if self._equipment_choice_pending is not None and equipment_choice is None:
            # 识别失败不能证明已离开弹窗，包括专门的退场确认循环。
            return "unknown", None
        if self._equipment_choice_pending is not None and not ignore_pending_equipment:
            # 选择输入未完成认证时，露出的底层按钮不能恢复普通流程。
            return ("equipment_choice", equipment_choice) if (
                equipment_choice is not None and not equipment_choice.present) else ("unknown", None)
        if equipment_choice is not None and equipment_choice.present:
            return "unknown", None
        if self._locate_page_template(CWIMG.SELECT_SIMPLE_EQUIPMENT, frame) is not None:
            return "unknown", None  # 简易奖励装备仍覆盖底层节点/准备页。
        if protagonist_preview is not None:
            return "protagonist_preview", protagonist_preview
        if preview_marker:
            return "unknown", None  # 预览证据不全时，其灰暗商店不可操作。
        if protagonist_dialog['matched']:
            return "selection_event", "选择主角"
        season_full_scan = (full_navigation or getattr(self, "_season_event_receipt", None) is not None
            or any(self._locate_page_template(template, frame) is not None
                   for template in (IMG.ENSURE, IMG.ENSURE2)))
        season_event = self._season_overlay_name(frame, full_scan=season_full_scan)
        if season_event:
            return "selection_event", season_event
        blank = self._locate_page_template(CWIMG.CLICK_BLANK, frame)
        if blank is not None:
            return "advance", ("点击空白处关闭", blank)
        # 投资策略自身具有确认按钮；完整标题须先于通用未知选择阻挡判定。
        if self._locate_page_template(CWIMG.SELECT_INVEST_STRATEGY, frame) is not None:
            return "node", CWIMG.SELECT_INVEST_STRATEGY
        event = self.detect_special_event(frame, include_season=False)
        if event:
            return "selection_event", event
        for node in (CWIMG.ENCOUNTER_NODE, CWIMG.REPLENISH_STAGE):
            if self._locate_page_template(node, frame) is not None:
                return "node", node
        if self._locate_page_template(IMG.ENSURE2, frame) is not None:
            return "unknown", None  # 未识别的选择弹窗不能透传底层准备按钮。
        if self._selection_event_pending is not None and not ignore_pending_selection:
            return "unknown", None
        probability_close = self._read_shop_probability_overlay(frame)
        if probability_close is not None:
            return "shop_probability", probability_close
        if (ignore_pending_selection and self._tea_entry_attempted(self._season_event_receipt)
                and self._tea_entry_board(frame, folded_only=True) is not None):
            # 优先识别上方的前景弹窗。看到折叠控件即可确认此整备棋盘，无需扫描无关导航。
            return "preparation", None
        if screen is not None and screen.state in ("result_ready", "result_animation"):
            return "settlement", screen
        if self._locate_page_template(CWIMG.CONTINUE, frame) is not None:
            return "settlement", None
        if self._locate_page_template(CWIMG.SETTLE, frame) is not None:
            return "settlement", None
        if self._combat_screen_confirmed(frame):
            return "combat", None
        if self._locate_page_template(CWIMG.START_CURRENCY_WARS, frame) is not None:
            return "main_menu", None
        if (self._locate_page_template(CWIMG.BOSS_PREVIEW, frame) is not None
                or (self._locate_page_template(CWIMG.BOSS_LINEUP_TITLE, frame) is not None
                    and self._locate_page_template(CWIMG.NEXT_STEP, frame) is not None)):
            return "boss_preview", None
        if self._locate_page_template(DUIMG.BONUS_POINTS, frame) is not None:
            return "bonus_points", None
        # 首领等专用页面先于通用“下一步”，保留各自初始化钩子。
        # 常规商店操作不扫描大范围导航文字；不能确认时交给有界恢复。
        advance = self._runtime_advance_candidate(frame, allow_ocr=full_navigation)
        if advance is not None:
            return "advance", advance
        fold = self._locate_page_template(CWIMG.FOLD, frame)
        pending_season = getattr(self, "_season_event_receipt", None)
        if (pending_season is not None and ignore_pending_selection and any(
                self._locate_page_template(template, frame) is not None
                for template in (IMG.ENSURE, IMG.ENSURE2, CWIMG.WITHDRAW_AND_SETTLE))):
            return "unknown", None  # 未能读出的前景弹窗仍会阻挡背景操作。
        if (pending_season is not None and not ignore_pending_selection
                and not getattr(self, "_startup_tea_context_probe", False)
                and not getattr(self, "_protagonist_preparation_probe", False)
                and (fold is not None or self._season_preparation_action(frame) is not None
                     or self._locate_page_template(CWIMG.PREPARATION_STAGE, frame) is not None)):
            return "selection_event", pending_season["event"]
        if fold is not None:
            return "preparation", fold
        # 已完成前景检查。整备标题和行动按钮可各自独立作证，标题不足时再读行动按钮。
        if (self._locate_page_template(CWIMG.PREPARATION_STAGE, frame) is not None
                or self._season_preparation_action(frame) is not None):
            return "preparation", None
        if self._locate_page_template(IMG.ENTER, frame) is not None:
            return "entry", None
        return "unknown", None

    def _confirmation_outside_event_button(self, template, frame, event_button):
        """排除同一事件按钮的子图后，检查是否另有独立确认按钮。"""
        self._check_stop()
        try:
            import pyscreeze
        except ImportError:
            return True
        try:
            image = load_match_template(template, pyscreeze.GRAYSCALE_DEFAULT)
            haystack = self._page_match_pixels.get(pyscreeze.GRAYSCALE_DEFAULT, frame)
            for match in pyscreeze.locateAll(image, haystack,
                    confidence=self.operator.tm_confidence):
                self._check_stop()
                x, y, width, height = match
                if not (event_button.left <= x and event_button.top <= y
                        and x + width <= event_button.left + event_button.width
                        and y + height <= event_button.top + event_button.height):
                    return True
            return False
        except (ThreadStoppedError, InterruptedError):
            raise
        except pyscreeze.ImageNotFoundException:
            return False
        except Exception:
            return True  # 完整匹配结果不可用时，继续阻挡。

    def _observe_selection_return(self, frame, *, full_navigation=False):
        """读取事件离开后的页面时，只有确认或恢复流程可以忽略旧收据，以免其遮蔽当前整备状态。
        可见的确认、放弃和装备追踪弹窗仍阻挡背景整备控件，本方法只观察。
        """
        self._check_stop()
        diagnostic = dict(stage='frame')
        self._selection_return_diagnostic = diagnostic
        if frame is None:
            return "unknown", None
        for template in (CWIMG.WITHDRAW_AND_SETTLE, CWIMG.EQUIPMENT_TRACKING_TITLE):
            if self._locate_page_template(template, frame) is not None:
                diagnostic.update(stage='foreground_template', blocker=Path(template).name)
                return "unknown", None
        confirmations = [box for template in (IMG.ENSURE, IMG.ENSURE2)
                         if (box := self._locate_page_template(template, frame)) is not None]
        if confirmations:
            event_button = self._locate_page_template(IMG.ENSURE2, frame)
            # 通用确认模板可能相互重叠。只有同一按钮内的命中才可交给
            # 完整页面识别；另一个位置的确认弹窗依然阻挡，不能透传准备页。
            if event_button is None or any(not (
                    event_button.left <= box.left
                    and event_button.top <= box.top
                    and box.left + box.width <= event_button.left + event_button.width
                    and box.top + box.height <= event_button.top + event_button.height)
                    for box in confirmations):
                diagnostic['stage'] = 'independent_confirmation'
                return "unknown", None
            if any(self._confirmation_outside_event_button(template, frame, event_button)
                   for template in (IMG.ENSURE, IMG.ENSURE2)):
                diagnostic['stage'] = 'confirmation_outside_event'
                return "unknown", None
        observed = self._observe_page_frame(frame, ignore_pending_selection=True,
                                             full_navigation=full_navigation)
        diagnostic.update(stage='classified', page=observed[0],
            payload=observed[1][:64] if isinstance(observed[1], str) else None)
        if confirmations and observed[0] != "selection_event":
            diagnostic['stage'] = 'unrecognized_confirmation'
            return "unknown", None  # 按钮重叠不能代替精确事件标题认证。
        return observed

    def _probe_runtime_page(self, *, ignore_pending_selection=False):
        """重新开始页面分类，不重置当前对局或准备预算。"""
        self._runtime_probe_frame = None
        trace = getattr(self, "_encounter_trace", None)
        started = time.monotonic() if trace else None
        frame = self._capture_page_frame()
        record = trace.capture(frame, "legacy", started) if trace else None
        if ignore_pending_selection:
            observed = self._observe_selection_return(frame, full_navigation=True)
        else:
            observed = self._observe_page_frame(frame)
        if trace:
            record.update(legacy_page=post_battle_page_id(observed), recognized_ms=trace.offset())
        self._runtime_probe_frame = frame
        return observed


    def _page_navigation_limit(self, seconds, deadline=None):
        """嵌套导航共享调用方剩余额度，不能重新取得完整等待时间。"""
        limits = [time.monotonic() + seconds]
        limits.extend(value for value in (deadline, getattr(self, "_page_navigation_deadline", None))
                      if value is not None)
        context = getattr(self, "_startup_recovery_context", None)
        if context is not None and context["active"] and not getattr(self, "_startup_recovery_paused", False):
            limits.append(context["deadline"])
        return min(limits)

    @contextmanager
    def _page_navigation_scope(self, deadline):
        previous = getattr(self, "_page_navigation_deadline", None)
        self._page_navigation_deadline = min(previous, deadline) if previous is not None else deadline
        try:
            yield self._page_navigation_deadline
        finally:
            self._page_navigation_deadline = previous

    def _check_page_navigation_deadline(self, deadline=None):
        self._check_stop()
        limits = [deadline, getattr(self, "_page_navigation_deadline", None)]
        context = getattr(self, "_startup_recovery_context", None)
        if context is not None and context["active"] and not getattr(self, "_startup_recovery_paused", False):
            limits.append(context["deadline"])
        if any(limit is not None and time.monotonic() >= limit for limit in limits):
            raise RuntimeError("页面导航额度已耗尽，保留待确认状态并停止发送输入")

    def _overlay_deadline(self, observed, deadline):
        phase, payload = observed
        season_dialog = phase == "selection_event" and payload in SEASON_EVENT_NAMES
        if phase == "selection_event" and payload in ("头号玩家", "机心巧匠"):
            # 确认前读两张标题截图，确认后读两张后续截图。实机整页分类单帧可能耗时 13 秒。
            return self._page_navigation_limit(self.SEASON_DIALOG_TIMEOUT, deadline)
        return self._page_navigation_limit(
            self.SEASON_DIALOG_TIMEOUT if season_dialog else self.EVENT_TRANSITION_TIMEOUT, deadline)

    def _handle_page_overlay(self, observed, deadline, *, confirmed_frame=None):
        """调用者已用两张新鲜帧确认的弹窗；输入之后由调用者重新分类。"""
        self._check_stop()
        if self._is_protagonist_overlay(observed):
            if not self._dispatch_protagonist_overlay(observed):
                return False
            self._coin_action_costs.clear()
            self._equipment_dirty = True
            return True
        deadline = self._overlay_deadline(observed, deadline)
        if time.monotonic() >= deadline:
            return False
        phase, payload = observed
        if phase == "equipment_choice":
            return self._handle_equipment_choice(payload, deadline)
        if phase == "selection_event":
            # 第二张新分类截图只由同步恢复调用方当次提供。发送输入后就丢弃该次授权。
            self._season_dialog_handoff = ((confirmed_frame, observed)
                if confirmed_frame is not None else None)
            try:
                with self._page_navigation_scope(deadline):
                    if not self.special_events[payload][1]():
                        return False
            finally:
                self._season_dialog_handoff = None
            self._coin_action_costs.clear()
            self._equipment_dirty = True
            return True
        if phase == "shop_probability":
            return self.operator.click_point(*payload, after_sleep=0.5,
                                              tag="恢复：关闭商店刷新概率")
        return False

    @staticmethod
    def _same_runtime_page(first, second):
        if first[0] != second[0] or first[0] == "unknown":
            return False
        if first[0] == 'protagonist_replacement':
            from .protagonist_selection import ProtagonistSelectionMixin
            return ProtagonistSelectionMixin._same_protagonist_replacement(first[1], second[1])
        if first[0] == 'protagonist_preview':
            from .protagonist_selection import ProtagonistSelectionMixin
            return ProtagonistSelectionMixin._same_protagonist_preview(first[1], second[1])
        if first[0] == "advance":
            a, b = first[1], second[1]
            return a[0] == b[0] and max(abs(x - y) for x, y in zip(a[1].center, b[1].center)) <= 24
        if first[0] == "shop_probability":
            return max(abs(a - b) for a, b in zip(first[1], second[1])) <= 0.005
        if first[0] == "equipment_choice":
            return same_equipment_choice(first[1], second[1]) or (
                first[1] is not None and second[1] is not None
                and not first[1].present and not second[1].present)
        return first[1] == second[1] if first[0] in ("node", "selection_event") else True

    def _stable_runtime_successor(self, first, first_frame, current, current_frame):
        """证据只来自两张不同的新鲜帧；等待时限由调用者决定。"""
        return (first_frame is not None and current_frame is not None
                and current_frame is not first_frame and self._same_runtime_page(first, current))

    def _record_runtime_node_input(self, node, *, selection_attempted=True):
        """紧接改变节点的输入前记账；读取失败不构成已尝试输入。"""
        if self._runtime_node_pending is not None:
            raise RuntimeError("节点已有待确认输入，禁止重复选择")
        self._runtime_node_pending = node
        self._runtime_node_receipt = dict(node=node, selection_attempted=selection_attempted,
            selection_returned=False, confirmation_attempted=False)

    def _ocr_advance_blocked(self, first_frame, current_frame):
        # 未结束的奖励或确认弹窗后也可能显示通用导航文字。只有位于前景的提示才允许点击。
        if (self._runtime_node_pending is not None or self._selection_event_pending is not None
                or self._season_event_receipt is not None or self._equipment_choice_pending is not None
                or self._supply_unknown_pending is not None or self._invest_simple_equipment_pending):
            return True
        return any(self._locate_page_template(template, frame) is not None
                   for frame in (first_frame, current_frame)
                   for template in (IMG.ENSURE, IMG.ENSURE2, CWIMG.WITHDRAW_AND_SETTLE))

    @staticmethod
    def _runtime_page_leaves_node(observed, node):
        phase, payload = observed
        return (phase in {"preparation", "main_menu", "terminal", "combat", "settlement", "selection_event"}
                or (phase == "node" and payload != node))

    def _accept_runtime_node_departure(self, first, current):
        """仅由两张新鲜、稳定的下一页面证据解除旧节点收据。"""
        if not self._same_runtime_page(first, current):
            return
        phase, payload = current
        if phase != "advance" or payload[0] != self._runtime_advance_pending:
            self._runtime_advance_pending = None
        event_receipt = self._selection_event_pending
        if (event_receipt is not None and phase == "selection_event"
                and payload != event_receipt[0]):
            logger.info(f"[事件交接] 双帧确认 {event_receipt[0]} -> {payload}，结束旧收据并重新选择新事件")
            self._selection_event_pending = None
            self._last_selection_sent = False
        pending = self._runtime_node_pending
        if pending is None:
            return
        if not self._runtime_page_leaves_node(current, pending):
            return
        if active_investment_receipt(self) is not None:
            self._finish_investment_departure(phase)
            return
        self._runtime_node_pending = None
        receipt = getattr(self, "_runtime_node_receipt", None)
        if isinstance(receipt, dict) and receipt.get("node") == pending:
            receipt["departure_confirmed"] = True
            receipt["departure_at"] = time.monotonic()
        self._invest_simple_equipment_pending = False
        if self._selection_event_pending is None:
            self._last_selection_sent = False
        logger.info(f"[节点退场] 已连续两帧确认阶段={phase}，解除节点输入收据={pending}")

    def _accept_runtime_successor(self, first, current):
        """调用方完成稳定性和待确认事件核验后，更新共同的交接状态。"""
        self._accept_runtime_node_departure(first, current)
        if self._shop_close_receipt is None:
            return
        if first == current == ("preparation", None):
            # 确认备战页可以跨越收店动画；只有两帧都已收起才能确认收店。
            self._confirm_shop_state(False)
        elif current[0] in {"main_menu", "terminal", "combat", "settlement"}:
            # 已离开商店所属的备战画面，旧输入不再约束下一家商店。
            self._shop_close_receipt = None

    def _protagonist_aura_guide(self, frame):
        if not protagonist_aura_guide_highlight(frame):
            return False
        boxes = self._season_boxes(frame, (.140, .195, .375, .276))
        text = "".join(normalized_label(box.source).removeprefix("提示").lstrip("：:")
                       for box in sorted(boxes, key=lambda box: box.top))
        return "现在你可以重选主角光环" in text

    def _recover_protagonist_aura_guide(self):
        """教程页离开后再继续同一次整备。"""
        first = self._capture_page_frame()
        if not self._protagonist_aura_guide(first):
            return None
        if self._aura_guide_attempted or self._season_event_receipt is not None:
            return False
        self.operator.sleep(.3)
        second = self._capture_page_frame()
        if second is first or not self._protagonist_aura_guide(second):
            return False
        self._check_stop()
        self._aura_guide_attempted = True
        deadline = self._page_navigation_limit(self.ENTRY_TRANSITION_TIMEOUT)
        logger.info("[引导恢复] 双帧确认重选主角光环引导，点击高亮区域")
        if not self.operator.click_point(.066, .157, after_sleep=.5, tag="重选主角光环引导"):
            return False
        previous = previous_page = previous_page_frame = None
        returned = False
        while time.monotonic() < deadline:
            self._check_stop()
            frame = self._capture_page_frame()
            highlighted = protagonist_aura_guide_highlight(frame)
            if (not highlighted
                    and self._startup_return_phase(frame) == "preparation"):
                if previous is not None and frame is not previous:
                    self._bench_dirty = True
                    self._population_read_key = None
                    self._preparation_assessment_cache = None
                    self.refresh_backend_character(equip=False, recover_layout=True)
                    logger.info("[引导恢复] 已确认引导退场，重新观察当前整备页")
                    return True
                previous = frame
                previous_page = previous_page_frame = None
            else:
                previous = None
                if not returned and not highlighted:
                    page = self._protagonist_read_frame(frame)
                    if (page["back"] is not None and frame is not previous_page_frame
                            and self._same_protagonist_page(previous_page, page)):
                        if time.monotonic() >= deadline:
                            break
                        returned = True
                        logger.info("[引导恢复] 已确认主角光环选择页，使用返回备战界面按钮")
                        if not self.operator.click_box(page["back"], after_sleep=.5):
                            return False
                    previous_page, previous_page_frame = page, frame
                else:
                    previous_page = previous_page_frame = None
            self.operator.sleep(min(.3, max(0, deadline - time.monotonic())))
        return False

    def _recover_runtime_flow(self, error, attempt=1):
        """有界的页面恢复：仅执行导航，保留进行中的动作。"""
        self._check_stop()
        self._crystal_board_handoff = None
        self._crystal_preclose_capture = None
        if isinstance(error, (InvestmentNodeStalled, SupplyUnconfirmed)):
            return False  # 当前交易已用完自己的取证时间。
        if active_investment_receipt(self) is not None:
            try:
                run_investment(self, self._page_navigation_limit(self.STAGE_TRANSITION_TIMEOUT))
            except InvestmentNodeStalled:
                return False
        protagonist_pending = self._has_pending_protagonist_event()
        if not protagonist_pending:
            guide = self._recover_protagonist_aura_guide()
            if guide is not None:
                return guide
            if self._expired_preparation_terminal():
                logger.error("[流程恢复] 同一过期准备期已完成唯一只读复核且无进展，保留现场停止")
                return False
            rechecked = (self._recover_expired_preparation(for_navigation=True)
                if self._preparation_deadline is not None
                and time.monotonic() >= self._preparation_deadline else None)
            if rechecked is not None:
                return rechecked.state != Readiness.BLOCKED
        clock = getattr(self, "_battle_wait_clock", None)
        if (self._pending_battle_id and clock is not None and clock[0] == self._pending_battle_id
                and time.monotonic() - clock[1] >= self.BATTLE_MAX_WAIT_SECONDS):
            logger.warning("[流程恢复] 同一战斗总等待上限已到，不重置计时或重复发送战斗输入")
            return False
        logger.warning(f"[流程恢复] 第{attempt}次，从当前画面重新定位：{error}")
        if not protagonist_pending:
            self._vision.capture_sample("runtime_recovery", {"evidence": str(error)[:240]}, critical=True)
        recovery_started = time.monotonic()
        deadline = recovery_started + self.FLOW_RECOVERY_SECONDS
        old_deadlines = self._preparation_deadline, self._formation_deadline
        battle_before_recovery = self._last_completed_battle_id
        # 页面导航使用独立边界，不能重置准备阶段预算。
        self._preparation_deadline = self._formation_deadline = None
        actions = {}
        try:
            if self._supply_unknown_pending is not None:
                logger.info("[未知奖励兜底] 恢复先确认已发送的奖励选择，不重复选择或操作底层棋盘")
                self._finish_unknown_supply_choice()
            if protagonist_pending:
                if not self._recover_protagonist_event():
                    return False
                self._coin_action_costs.clear()
                self._equipment_dirty = True
                actions["selection_event:选择主角"] = 1
                deadline = time.monotonic() + self.FLOW_RECOVERY_SECONDS
            submitted_tea = self._tea_submission_attempted(self._season_event_receipt)
            if self._tea_entry_attempted(self._season_event_receipt) or submitted_tea:
                # 茶歇处理器自行识别前景页面，包括通用恢复无法分类的奖励页和强敌提示。
                tea_limit = deadline if submitted_tea else self._page_navigation_limit(self.STARTUP_RECOVERY_SECONDS)
                with self._page_navigation_scope(tea_limit):
                    if not self.handle_tea_break():
                        return False
                self._preparation_departure_confirmed = True
                return self.stage_transition()
            for _ in range(self.FLOW_RECOVERY_STEPS):
                self._check_stop()
                if time.monotonic() >= deadline:
                    break
                # 已发送的选择只补观察，避免重发。旧收据不能遮蔽证明离开事件的两张整备帧。常规探查仍遵循未决输入限制。
                probe_options = ({"ignore_pending_selection": True}
                                 if (self._selection_event_pending is not None
                                     or self._season_event_receipt is not None) else {})
                first = self._probe_runtime_page(**probe_options)
                first_frame = getattr(self, '_runtime_probe_frame', None)
                self.operator.sleep(0.3)
                self._runtime_probe_frame = None
                current = self._probe_runtime_page(**probe_options)
                if not self._stable_runtime_successor(first, first_frame, current, self._runtime_probe_frame):
                    continue
                phase, payload = current
                if self._is_protagonist_overlay(current):
                    key = "selection_event:选择主角"
                    if actions.get(key):
                        return False
                    actions[key] = 1
                    self._accept_runtime_successor(first, current)
                    logger.info(f"[流程恢复] 已定位阶段={phase}，交由主角事件核实")
                    if not self._handle_page_overlay(current, deadline, confirmed_frame=self._runtime_probe_frame):
                        return False
                    deadline = time.monotonic() + self.FLOW_RECOVERY_SECONDS
                    continue
                if phase != "terminal" and time.monotonic() >= deadline:
                    break
                season_receipt = self._season_event_receipt
                if (season_receipt is not None and self._season_departure(
                        season_receipt["event"], first, current,
                        frame=self._runtime_probe_frame, previous_frame=first_frame, deadline=deadline)):
                    # 恢复所用的两张截图已经证明离开事件，保留这份整备证据，避免被旧收据挡住后再次截图。
                    if not self._complete_season_event():
                        return False
                elif season_receipt is not None and (
                        phase in {"preparation", "node", "main_menu", "combat", "settlement"}
                        or (phase == "selection_event" and payload != season_receipt["event"])):
                    # 未决输入仍归当前事件。事件处理器、奖励弹窗及已认证的结束页继续走各自的路径。
                    logger.warning(f"[流程恢复] 已定位 {phase}，事件退场仍未核实："
                                   f"{season_receipt['event']} / {season_receipt['step']}")
                    return False
                self._accept_runtime_successor(first, current)
                logger.info(f"[流程恢复] 已定位阶段={phase}")
                if phase == "selection_event":
                    key = "selection_event:" + payload
                    if actions.get(key, 0) >= 1:
                        break
                    actions[key] = 1
                    if not self._handle_page_overlay(current, deadline,
                            confirmed_frame=self._runtime_probe_frame):
                        return False
                    self._coin_action_costs.clear()
                    self._equipment_dirty = True
                    continue  # 必须重新定位，不能把露出的准备按钮当作退场。
                if phase == "equipment_choice":
                    actions[phase] = actions.get(phase, 0) + 1
                    if not self._handle_equipment_choice(payload, deadline):
                        return False
                    continue
                if phase == "shop_probability":
                    if actions.get(phase, 0) >= 1:
                        break
                    self._check_stop()
                    actions[phase] = 1
                    if not self.operator.click_point(*payload, after_sleep=0.5,
                            tag="恢复：关闭商店刷新概率"):
                        return False
                    continue
                if phase == "preparation":
                    if self._selection_event_pending is not None:
                        event, target = self._selection_event_pending
                        self._check_stop()
                        self._selection_event_pending = None
                        self._last_selection_sent = False
                        logger.info(f"[事件恢复] 事件={event} 已连续两帧确认返回准备界面，"
                                    f"清除待确认选择={target!r}，不重复选择")
                    if self._pending_battle_id is not None:
                        if self._battle_entry_confirmed:
                            self._confirm_completed_battle("recovered_confirmed_preparation")
                        else:
                            if not self._record_checkpoint(pending_battle_id=None):
                                return False
                            self._pending_battle_id = None
                    self._invalidate_level()
                    self._population_read_key = None
                    same_preparation = (old_deadlines[0] is not None
                        and not self._preparation_departure_confirmed
                        and self._last_completed_battle_id == battle_before_recovery
                        and not any(action not in {"shop_probability", "equipment_choice"}
                                    and not action.startswith("selection_event:")
                                    for action in actions))
                    if same_preparation:
                        logger.info("[准备恢复] 仍在同一准备期，保留已完成收集和可靠槽位，只补读缺口")
                        if self._purchase_pending_names:
                            # 输入可能成功，而其后确认失败。
                            # 即使尚未记录脏状态，也要重新检查可能发生的合成。
                            self._bench_dirty = True
                            self._dirty_slots.update((area, index)
                                for area in ("on_field", "off_field")
                                for index, obs in enumerate(self._observations[area])
                                if obs.character is not None
                                and obs.character.name in self._purchase_pending_names)
                    else:
                        # 战斗、奖励节点或页面推进都可能改变角色列表。
                        self._preparation_rewards_collected = False
                        self._preparation_round = None
                        self._round_read_attempts = 0
                        self._invalidate_roster_evidence("runtime_context_changed")
                    # 原流程已失败且连续两帧确认准备界面；错误名称不应
                    # 再挡住提示检查。先查提示，避免商店状态确认提前跳过。
                    bench_recovered = self._recover_full_bench_failure(error, deadline)
                    if bench_recovered is False:
                        return False
                    # 满员分支已经完成页面、库存和场上复核；耗时扫描后
                    # 不再用过期的导航额度否定其成功结果。
                    # 两帧已确认到达备战，商店核验使用自己的时限，仍遵守外层截止。
                    if bench_recovered is not True and not self._set_shop_open(False):
                        continue
                    backend_refreshed = False
                    recheck = self._reward_backend_recheck
                    if (same_preparation and self._reward_fast_active and recheck is not None
                            and recheck["context"] == self._backend_identity_context()):
                        attempts = recheck["attempts"]
                        if not self._recheck_reward_backend():
                            return False
                        backend_refreshed = recheck["attempts"] > attempts
                    elif not self._layout_valid:
                        self.refresh_backend_character(equip=False, recover_layout=True)
                        if not self._layout_valid:
                            return False
                        backend_refreshed = True
                    if backend_refreshed and self._backend_identity_ready():
                        self._remember_recovery_backend(same_preparation)
                    if same_preparation:
                        self._resume_pending_move_after_selection_event()
                    self._runtime_node_pending = None
                    self._selection_event_pending = None
                    self._last_selection_sent = False
                    self._record_checkpoint(phase="preparation", execution_status="running")
                    return True
                if phase == "main_menu":
                    self.handle_main_menu(None)
                    return True
                if phase == "terminal":
                    return self.handle_game_over(None, first_screen=payload)
                if phase in ("combat", "settlement"):
                    if actions.get(phase, 0) >= 1:
                        break
                    actions[phase] = 1
                    resumed = self._resume_battle_phase(phase, after_sleep=0.5,
                                                        evidence="recovered_settlement_or_stage")
                    if resumed is None:
                        break
                    if not resumed:
                        continue
                    # 真实战斗可能持续超过短暂的页面导航预算。
                    deadline = time.monotonic() + self.FLOW_RECOVERY_SECONDS
                    continue
                if phase == "advance":
                    label, box = payload
                    if self._runtime_advance_pending == label:
                        continue
                    if actions.get(label, 0) >= 2:
                        break
                    actions[label] = actions.get(label, 0) + 1
                    self._check_stop()
                    if label == "点击空白处关闭":
                        self.operator.click_point(0.5, 0.70, after_sleep=0.5, tag="恢复：" + label)
                    else:
                        if box.source != CWIMG.NEXT_STEP:
                            if self._ocr_advance_blocked(first_frame, self._runtime_probe_frame):
                                return False
                            self._check_page_navigation_deadline(deadline)
                            self._runtime_advance_pending = label
                        self.operator.click_box(box, after_sleep=0.5)
                    logger.info(f"[流程恢复] 推进={label}，重新识别下一画面")
                    continue
                if phase == "node":
                    if payload == CWIMG.SELECT_INVEST_STRATEGY and self._runtime_node_pending is None:
                        if self._last_selection_sent:
                            return False
                        self._confirm_completed_battle("recovered_post_battle_node")
                        with self._page_navigation_scope(deadline):
                            self.handle_invest_strategy(None)
                        continue
                    if self._runtime_node_pending == payload:
                        # 已尝试的选择不重放；有独立按钮时仅沿用合法确认。
                        if actions.get(payload, 0) < 1:
                            actions[payload] = 1
                            with self._page_navigation_scope(deadline):
                                if payload == CWIMG.SELECT_INVEST_STRATEGY:
                                    self._confirm_invest_strategy(deadline)
                                elif payload == CWIMG.REPLENISH_STAGE:
                                    self.handle_replenish_stage(None)
                                    continue  # 确认或等待后重新观察，不重选卡片。
                                elif payload == CWIMG.ENCOUNTER_NODE:
                                    observe_pending_encounter(self)
                        logger.warning("[流程恢复] 节点输入已尝试，仅观察退场，不重复选择")
                        continue
                    if actions.get(payload, 0) >= 1 or self._last_selection_sent:
                        logger.warning("[流程恢复] 选择动作尚未确认，保留现场，禁止重复选择")
                        continue
                    self._confirm_completed_battle("recovered_post_battle_node")
                    handlers = {CWIMG.ENCOUNTER_NODE: self.handle_encounter_node,
                        CWIMG.REPLENISH_STAGE: self.handle_replenish_stage,
                        CWIMG.SELECT_INVEST_STRATEGY: self.handle_invest_strategy}
                    actions[payload] = 1
                    with self._page_navigation_scope(deadline):
                        handlers[payload](None)
            self._vision.capture_sample("runtime_recovery_no_progress",
                {"evidence": "no_confirmed_preparation_or_terminal_after_bounded_recovery"}, critical=True)
            return False
        except (ThreadStoppedError, InterruptedError, InvestmentNodeStalled):
            raise
        except Exception as recovery_error:
            logger.warning(f"[流程恢复] 未能完成：{recovery_error}")
            return False
        finally:
            elapsed = time.monotonic() - recovery_started
            # 导航拥有独立的有限额度；保留剩余准备时间，
            # 但绝不能恢复已经耗尽的预算。
            self._preparation_deadline, self._formation_deadline = (
                value + elapsed if value is not None and value > recovery_started else value
                for value in old_deadlines)

    def _auto_resume_failed_flow(self, error):
        """重新启动当前页面恢复，保留对局、交易收据和同一战斗总计时。"""
        if (isinstance(error, (PurchaseConfirmationRequired, InvestmentNodeStalled))
                or active_investment_receipt(self) is not None):
            return False
        if self._expired_preparation_terminal():
            logger.error("[自动续跑] 同一过期准备期无新增安全证据，不重放识别和运营")
            return False
        while self._auto_resume_attempts < len(self.AUTO_RESUME_DELAYS):
            self._check_stop()
            if self._has_pending_protagonist_event():
                # 新定位的收据仍归事件处理。该次动作已经发送，通用延迟重试不能再接管。
                return (self._protagonist_recovery_available()
                        and self._recover_runtime_flow(error, self.FLOW_RECOVERY_ATTEMPTS + 1))
            clock = getattr(self, "_battle_wait_clock", None)
            if (self._pending_battle_id and clock is not None
                    and clock[0] == self._pending_battle_id
                    and time.monotonic() - clock[1] >= self.BATTLE_MAX_WAIT_SECONDS):
                logger.warning("[自动续跑] 同一战斗等待总上限已到，保留存档后停止")
                return False
            delay = self.AUTO_RESUME_DELAYS[self._auto_resume_attempts]
            self._auto_resume_attempts += 1
            logger.warning(f"[自动续跑] 第{self._auto_resume_attempts}/{len(self.AUTO_RESUME_DELAYS)}轮，"
                           f"等待{delay}秒后重新定位当前对局：{error}")
            started = time.monotonic()
            old_deadlines = self._preparation_deadline, self._formation_deadline
            try:
                for _ in range(delay):
                    self._check_stop()
                    self.operator.sleep(1)
                self._check_stop()
            finally:
                elapsed = time.monotonic() - started
                self._preparation_deadline, self._formation_deadline = (
                    value + elapsed if value is not None and value > started else value
                    for value in old_deadlines)
            # 不调用 start_game/reset_character：未确认输入仍由原来的收据核验。
            if self._recover_runtime_flow(error, self.FLOW_RECOVERY_ATTEMPTS + self._auto_resume_attempts):
                self._record_checkpoint(execution_status="running")
                logger.info("[自动续跑] 当前页面已确认，继续原对局；无进展重试次数仍保留")
                return True
        logger.error("[自动续跑] 同一处故障的续跑轮次已用完，保留诊断与存档")
        return False

    def handle_next_step(self, _previous=None):
        # NEXT_STEP 由开局、过渡和终局页面共用；
        # 只有终局识别器可以将它解释为对局结果。
        screen = self._vision.read_battle_screen()
        if screen.state in TERMINAL_STATES:
            return self.handle_game_over(None, first_screen=screen)
        self._check_page_navigation_deadline()
        first = self.operator.locate(CWIMG.NEXT_STEP, trace=False)
        self.operator.sleep(0.3)
        second = self.operator.locate(CWIMG.NEXT_STEP, trace=False)
        self._check_page_navigation_deadline()
        if first is None or second is None or max(abs(x - y) for x, y in zip(first.center, second.center)) > 24:
            raise RuntimeError("下一步按钮尚未稳定")
        if not self.operator.click_box(second, after_sleep=0.5):
            raise RuntimeError("下一步按钮点击失败")
        return False

    def _shopping_closed_event(self, round_label):
        return shopping_closed_event(self._cycle_number, round_label)

    def _record_preparation_shopping_closed(self):
        if self._session_context_tracking and self._preparation_round is not None and not self._is_final_round():
            if not self._record_checkpoint(confirmed_event=self._shopping_closed_event(self._preparation_round)):
                raise RuntimeError("本轮购物结束记录保存失败，暂缓整备")

    def _complete_preparation_shopping(self, first_preparation):
        result = None
        if not self._preparation_shopping_complete:
            # 即使后续整备需要恢复，也不能用售款或新腾出的槽位再次采购。
            self._preparation_shopping_complete = True
            if (not first_preparation or self.opening_policy_config is not None
                    or collection_plan(self) is not None
                    or (self._read_preparation_round() is None or self._is_final_round())):
                with self._timed("shopping"):
                    result = self.shopping()
                self._resume_shopping_after(result)

        self._settle_preparation_shopping(result)
        self._record_preparation_shopping_closed()

    def _settle_preparation_shopping(self, result):
        if (self._coin_shop_open is not False or (result is not None and result.reason in {
                "shop_not_open", "final_round_page_unknown"})) and not self._set_shop_open(False):
            self._fail_battle("shopping_shop_not_closed")
        if not self._recover_purchase_accounting():
            self._resume_shopping_after(ShoppingResult(ActionResult.INDETERMINATE,
                reason=self._purchase_recheck_failure_reason()))
            if not self._recover_purchase_accounting():
                raise PurchaseRosterConfirmationRequired("购后库存与采购收据未能核对")

    def _prepare_roster_and_sell(self):
        with self._timed("preparation_confirmation"):
            if self._is_final_round() and self._final_purchase_names:
                self._finish_final_purchases()
            prepared = self.prepare_for_battle()
        if prepared.state == Readiness.BLOCKED:
            self._fail_battle("preparation_" + prepared.reason)
        sale = SellResult(ActionResult.CONFIRMED, reason="no_pre_battle_sales")
        if not self._preparation_budget_spent() and self._needs_pre_battle_cleanup():
            with self._timed("selling"):
                sale = self.sell_character()
            if sale.attempted and sale.result != ActionResult.CONFIRMED:
                if self._confirmed_final_shop_round() and self._final_shop_state is not None:
                    raise PurchaseConfirmationRequired("终局出售动作未确认，保留原操作记录：" + sale.reason)
                raise RuntimeError("出战前出售动作未确认：" + sale.reason)
            if sale.confirmed:
                logger.info(f"[出战前余牌清理] 已确认出售={sale.confirmed}")
        return sale

    def _prepare_round_economy(self, first_preparation):
        overflow_closed = getattr(self, "_shopping_closed_during_unknown_overflow", False)
        if overflow_closed:
            self._shopping_closed_during_unknown_overflow = False
            if self._preparation_round is None:
                self._round_read_attempts = 0
                self._read_preparation_round()
        if not self._preparation_shopping_complete or self._final_shop_state is not None:
            self._read_preparation_round()
        if self._confirmed_final_shop_round():
            if overflow_closed:
                self._preparation_shopping_complete = False
            return self._complete_final_preparation()
        if self._final_shop_state is not None:
            self._settle_preparation_shopping(None)
            return self._prepare_roster_and_sell()
        self._complete_preparation_shopping(first_preparation)
        if self._confirmed_final_shop_round() and self._final_shop_state is not None:
            return self._complete_final_preparation()
        return self._prepare_roster_and_sell()

    def game_loop(self):
        first_preparation = self._confirmed_battle_count == 0
        recovery_attempts = (getattr(self, "_flow_recovery_attempts", 0)
                             if self._runtime_rebuild_active else 0)
        if not self._runtime_rebuild_active:
            self._auto_resume_attempts = 0
        self._flow_recovery_attempts = recovery_attempts
        try:
            while self.is_running and not self.is_game_over:
                battle_before = self._last_completed_battle_id
                try:
                    round_started = time.monotonic()
                    phase_before = dict(self.phase_seconds)
                    self._check_stop()
                    resuming_preparation = self._preparation_deadline is not None
                    self._begin_preparation()
                    aura_recovery = self._recover_protagonist_aura_guide()
                    if aura_recovery is not None:
                        self._crystal_board_handoff = None  # 应用攻略可能已经发送输入。
                    if aura_recovery is False:
                        self._fail_battle("protagonist_aura_guide_unconfirmed")
                    crystal_handoff = self._active_crystal_handoff()
                    tea_preparation = (self._read_tea_preparation_pair(capture_first=self._capture_crystal_preclose_frame)
                        if crystal_handoff is not None and crystal_handoff.fold is not None
                        else self._read_tea_preparation_pair())
                    self._pause_for_manual_action()
                    if tea_preparation is not None:
                        self._check_tea_entry_actions()
                    expired_recheck = (self._recover_expired_preparation()
                        if tea_preparation is None and self._preparation_deadline is not None
                        and time.monotonic() >= self._preparation_deadline else None)
                    if expired_recheck is not None and expired_recheck.state == Readiness.BLOCKED:
                        self._fail_battle("preparation_" + expired_recheck.reason)
                    self._reward_fast_active = bool(tea_preparation is None and expired_recheck is None and self.reward_fast_rounds
                        and not self._placement_pending and self._pending_move is None
                        and is_reward_fast_round(self.reward_fast_rounds, self._read_preparation_round()))
                    if (tea_preparation is not None or expired_recheck is not None
                            or self._reward_fast_active or self._preparation_rewards_collected):
                        self._crystal_board_handoff = self._crystal_preclose_capture = None
                    if tea_preparation is not None:
                        sale = SellResult(ActionResult.CONFIRMED, reason="tea_event_board")
                        logger.info(f"[幕后茶歇] 双帧确认回合={self._preparation_round} 等级={self._level_cache}，进入茶歇事件")
                    elif expired_recheck is not None:
                        # 原预算仍已耗尽。实际空槽收据和原有出战门槛共同决定能否进入战斗，已做过的运营操作不再执行。
                        sale = SellResult(ActionResult.CONFIRMED, reason="expired_empty_recheck")
                    elif self._reward_fast_active:
                        with self._timed("reward_fast_shopping"):
                            reward_shopping = self._reward_fast_shopping()
                        if reward_shopping.result != ActionResult.CONFIRMED:
                            raise RuntimeError("奖励回合自然商店未确认：" + reward_shopping.reason)
                        sale = SellResult(ActionResult.CONFIRMED, reason="reward_fast_deferred")
                    else:
                        if not self._preparation_rewards_collected:
                            with self._timed("crystals"):
                                self.harvest_crystals()
                        else:
                            logger.info("[准备恢复] 本准备期已收集水晶，跳过重复收集")
                        fullscreen_observed = self._read_preparation_roster(resuming_preparation)
                        if not fullscreen_observed:
                            with self._timed("dirty_field_scan"):
                                self._refresh_dirty_field()
                        if not self._layout_valid:
                            # 奖励会增加支援并移动整排后台；先重新建模，
                            # 再读取人口和选择攻略阶段。
                            self.refresh_backend_character(equip=False, recover_layout=True)
                        self._empty_roster_needs_shop = False
                        self.handle_characters_updated()
                        self.update_max_team_size()
                        sale = self._prepare_round_economy(first_preparation)
                        if not self._preparation_budget_spent() and self._equipment_due():
                            with self._timed("equipment"):
                                equipment_completed = self._process_equipment()
                                if self.equipment_interval_battles is not None and not equipment_completed:
                                    raise RuntimeError("装备批次中断，重新定位准备界面")
                                self._equipment_dirty = self._needs_equipment_check()
                            # 装备操作可能残留面板或使某一身份失效。
                            # 使用同一实际目标重新评估所有硬性门槛。
                            if (self.equipment_interval_battles is None
                                    and not self._set_shop_open(False)):
                                self._fail_battle("equipment_preparation_not_confirmed")
                            self._preparation_assessment_cache = None
                            final_ready = self._assess_preparation()
                            if final_ready.state == Readiness.BLOCKED:
                                final_ready = self.prepare_for_battle()
                                if final_ready.state == Readiness.BLOCKED:
                                    self._fail_battle("equipment_" + final_ready.reason)
                        elif self.equipment_interval_battles is not None and not self._preparation_budget_spent():
                            self._process_equipment()  # 记录跳过的区间，不打开面板。
                        if time.monotonic() >= self._preparation_deadline:
                            prepared = self.prepare_for_battle()
                            if prepared.state == Readiness.BLOCKED:
                                self._fail_battle("preparation_" + prepared.reason)
                    self._record_checkpoint(phase="ready", pending_actions=[])
                    self._expected_tea_preparation = tea_preparation
                    try:
                        completed = (self.battle(reward_fast=True) if self._reward_fast_active
                                     else self.battle())
                    finally:
                        self._expected_tea_preparation = None
                    if not completed:
                        if self.is_game_over:
                            break
                        raise RuntimeError("出战流程未完成，重新定位当前页面")
                    if not self.stage_transition():
                        raise RuntimeError("关卡切换未完成，重新定位当前页面")
                    if self.is_game_over:
                        break
                    self._cycle_number += 1
                    first_preparation = self._confirmed_battle_count == 0
                    self._record_checkpoint(phase="preparation", confirmed_event=f"cycle:{self._cycle_number}")
                    self._report_round(self._cycle_number, round_started, phase_before, sale)
                    self._preparation_deadline = self._formation_deadline = None
                    recovery_attempts = 0
                    self._flow_recovery_attempts = 0
                    self._auto_resume_attempts = 0
                except (ThreadStoppedError, InterruptedError):
                    raise
                except Exception as error:
                    if isinstance(error, (PurchaseConfirmationRequired, InvestmentNodeStalled, SupplyUnconfirmed)):
                        raise
                    if self._last_completed_battle_id != battle_before:
                        recovery_attempts = 0
                        self._flow_recovery_attempts = 0
                        self._auto_resume_attempts = 0
                    recovered = False
                    if recovery_attempts < self.FLOW_RECOVERY_ATTEMPTS:
                        recovery_attempts += 1
                        self._flow_recovery_attempts = recovery_attempts
                        recovered = self._recover_runtime_flow(error, recovery_attempts)
                    if not recovered and not self._auto_resume_failed_flow(error):
                        self._mark_runtime_rebuild_failure(error)
                        raise
                    if self.is_game_over:
                        break
                    if (self._last_completed_battle_id != battle_before
                            or self._preparation_departure_confirmed):
                        self._cycle_number += 1
                        first_preparation = self._confirmed_battle_count == 0
                        self._preparation_deadline = self._formation_deadline = None
                        self._preparation_departure_confirmed = False
                        self._record_checkpoint(phase="preparation")
                        if self._last_completed_battle_id != battle_before:
                            recovery_attempts = 0
                            self._flow_recovery_attempts = 0
                            self._auto_resume_attempts = 0
                    # 带着相同待处理动作和额度重新进入页面检查。
                    # 仅到达准备页面不算进展。
        finally:
            event = getattr(self.operator, "stop_event", None)
            self._record_execution_stop("stopped" if not self.is_running
                or event is not None and event.is_set() else "error")
            # 外层任务交接须能读取完整收据。旧任务退出 finally 后已没有待发的输入。
            if self._runtime_flow_failure is None and not self._expired_preparation_terminal():
                self.reset_character()
        return True

    def _recovery_backend_signature(self):
        return (self._layout_revision, tuple(self.off_field_area),
                tuple(id(obs) for obs in self._observations["off_field"]),
                tuple(sorted(self._backend_support_slots)), tuple(self._backend_ordinary_slots),
                tuple(sorted(self._backend_unknown_slots)))

    def _remember_recovery_backend(self, same_preparation):
        """只给实际恢复中刚读完的后台一次复用机会，时效仍由逐槽回执决定。"""
        self._recovery_backend_reuse = dict(
            signature=self._recovery_backend_signature(),
            preparation_id=self._preparation_id if same_preparation else None,
            awaiting_preparation=not same_preparation)

    def _take_recovery_backend_reuse(self):
        receipt, self._recovery_backend_reuse = self._recovery_backend_reuse, None
        return bool(receipt is not None and not receipt["awaiting_preparation"]
            and receipt["preparation_id"] == self._preparation_id
            and self._backend_identity_ready() and self._pending_move is None
            and not self._placement_pending and not self._purchase_pending_names
            and receipt["signature"] == self._recovery_backend_signature())

    def _read_preparation_roster(self, resuming_preparation):
        fullscreen = fullscreen_board_enabled(self)
        needs_bench = self._bench_dirty or self._bench_observed_at is None
        if fullscreen:
            if needs_bench:
                self._open_supply_items()
            self._complete_incremental_field_observation()
            needs_field = self._field_observed_at is None
            with self._timed("fullscreen_board_scan"):
                if self._refresh_fullscreen_board(bench=needs_bench, field=needs_field,
                        rear_due=not resuming_preparation):
                    return True

        with self._timed("bench_scan"):
            # 奖励可能改变任意备战区槽位；购买与移动已经标记其受影响证据。
            if self._bench_dirty or self._bench_observed_at is None:
                if fullscreen:
                    self.get_in_hand_area(True, collect_supply=False)
                else:
                    self.get_in_hand_area(True)
        self._complete_incremental_field_observation()
        if self._field_observed_at is None:
            with self._timed("field_full_scan"):
                options = {"fullscreen": False} if fullscreen else {}
                self.refresh_character(equip=False,
                    reuse_backend=self._take_recovery_backend_reuse(), **options)
        elif not resuming_preparation:
            # 局部复核保留实际逐槽读数时间。后台结构仍取新双帧。
            with self._timed("backend_layout_scan"):
                self.refresh_backend_character(equip=False)
            now = time.monotonic()
            due = {("on_field", i) for i in range(len(self.on_field_area))
                   if self._slot_needs_scan("on_field", i, now)}
            self._dirty_slots.update(due)
            logger.debug(f"[角色时效检查] 前台待补读={len(due)}，"
                         f"检查点={self.preparation_budget['field_refresh_seconds']}秒")
        return False

    def _refresh_fullscreen_board(self, *, bench=False, field=False, rear_due=False,
                                  reuse_backend=False):
        self._check_stop()
        if not fullscreen_board_enabled(self):
            return False
        dirty_field = {key for key in self._dirty_slots if key[0] != "in_hand"}
        if not (bench or field or rear_due or dirty_field):
            return False

        scan = BoardScan(self._feature_demo)
        try:
            with scan.measure("preparation"):
                if not self._layout_valid:
                    self.operator.move_to(0.5, 0.5)
                    self.operator.sleep(0.2)
                if (not self._set_shop_open(False, board_scan=scan)
                        or not scan.confirmed_frames or not fullscreen_board_enabled(self)):
                    return False
            observed_at = time.monotonic()
            with scan.measure("layout"):
                if not self.refresh_backend_character(board_scan=scan):
                    scan.reason = "layout_unconfirmed"
                    return False

            requested = {area: set() for area in BOARD_AREAS}
            if bench:
                requested["in_hand"].update(range(len(self.in_hand_area)))
            for area in ("on_field", "off_field"):
                requested[area].update(i for dirty_area, i in dirty_field if dirty_area == area
                                       and i < len(self._observations[area]))
            if field:
                requested["on_field"].update(range(len(self.on_field_area)))
            elif rear_due:
                requested["on_field"].update(i for i in range(len(self.on_field_area))
                                              if self._slot_needs_scan("on_field", i))
            force_rear = field and not (reuse_backend and self._backend_identity_ready())
            requested["off_field"].update(i for i in range(len(self.off_field_area))
                if force_rear or self._slot_needs_scan("off_field", i))
            requested["off_field"].difference_update(self._backend_support_slots)

            try:
                observations = scan.read(self, scan.layout, requested)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                scan.reason = "board_read_" + type(error).__name__
                logger.warning(f"[整盘识别] 恢复原流程：{error}")
                return False
            finally:
                scan.confirmed_frames = ()
                self._vision._authenticated_backend_frame_pair = ()
                self._vision._bench_item_frames = []
            if observations is None or not fullscreen_board_enabled(self):
                return False
            for index in self._backend_support_slots:
                self._set_observation("off_field", self._observe_slot("off_field", index, True))

            # 任一未决槽位打开详情前，先提交当前各槽的同帧收据。后续沿用原有逐槽读取。
            scan.apply(self, observations, requested, observed_at)
            self._fullscreen_board_fallback = scan
            try:
                for area in BOARD_AREAS:
                    if not requested[area]:
                        continue
                    indices = set(scan.fallback[area])
                    with scan.measure("fallback") if indices else nullcontext():
                        self._get_character_in_area(getattr(self, area + "_area"),
                            getattr(self, area + "_character"), True, count_stars=True,
                            use_backup_ocr=area == "off_field", indices=indices)
            finally:
                self._fullscreen_board_fallback = None
            if bench:
                self._finish_in_hand_area()
            if field:
                self._finish_refresh_character(False)
            else:
                self._reconcile_placed()
                self._confirm_main_c_fielded()
                self._reconcile_purchase_pending()
            return True
        except (ThreadStoppedError, InterruptedError):
            scan.reason = "interrupted"
            raise
        finally:
            scan.confirmed_frames = ()
            self._vision._authenticated_backend_frame_pair = ()
            scan.emit(self)

    def refresh_character(self, equip=True, *, recover_layout=False, reuse_backend=False, fullscreen=True):
        """刷新完整角色列表；局部布局恢复使用后台入口。"""
        self._check_stop()
        if (fullscreen and not equip and not recover_layout
                and self._refresh_fullscreen_board(field=True, reuse_backend=reuse_backend)):
            return
        # 扫描前台前也须认证页面，否则概率弹窗
        # 可能使商店文本被误当成角色面板观测。
        if not self._set_shop_open(False):
            self._invalidate_backend_layout("preparation_not_confirmed")
            self._field_observed_at = None
            self._population_current = self._population_read_key = None
            for area in ("on_field", "off_field"):
                for i in range(len(self._observations[area])):
                    self._set_observation(area, SlotObservation(i, SlotState.UNKNOWN,
                        evidence="preparation_not_confirmed"))
            self._vision.last_layout_diagnostics = {"evidence": "layout_preparation_not_confirmed"}
            self._vision.capture_layout_failure("layout_preparation_not_confirmed")
            logger.warning("[场地识别] 未确认商店及浮层收起，暂停前后台扫描")
            return False
        scan_equip = equip and self.equipment_interval_battles is None
        self.get_on_field_area(True, equip=scan_equip)
        self.refresh_backend_character(equip=scan_equip, recover_layout=recover_layout,
                                       force_characters=not (reuse_backend and not scan_equip
                                           and not recover_layout and self._backend_identity_ready()))
        self._finish_refresh_character(equip)

    def _finish_refresh_character(self, equip):
        if self._pending_move is None:
            self._placement_pending = False
        self._field_observed_at = time.monotonic()
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        if equip:
            self._equipment_dirty = self._needs_equipment_check()

    def _invalidate_backend_layout(self, reason):
        """撤销动作所需的后台证据，保留历史仅供重建定位。"""
        self._recovery_backend_reuse = None
        self._layout_valid = False
        self._backend_layout_observed_at = None
        self._backend_identity_confirmed = False
        self._population_current = self._population_read_key = None
        self._effective_targets_key = None
        self._preparation_assessment_cache = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        for i in range(len(self._observations["off_field"])):
            self._set_observation("off_field", SlotObservation(
                i, SlotState.UNKNOWN, evidence=reason))

    def _defer_backend_layout(self, reason):
        """暂停动作权限但保留已确认的结构/身份；新布局通过认证后才重建。"""
        if not self._confirmed_layout_positions:
            self._invalidate_backend_layout(reason)
            return
        self._layout_valid = False
        self._backend_layout_observed_at = None
        self._recovery_backend_reuse = None
        self._last_scan_completed["off_field"] = False
        self._effective_targets_key = None
        self._preparation_assessment_cache = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        logger.info(f"[布局待复核] 原因={reason}，保留已确认坐标和角色记录，暂停后台动作")

    def refresh_backend_character(self, equip=False, *, recover_layout=False,
                                  force_characters=False, board_scan=None):
        """每次认证布局/支援双帧，普通身份仅补读失效、过期或显式全扫槽。"""
        self._check_stop()
        if board_scan is None and (recover_layout or not self._layout_valid):
            # 普通恢复与备用恢复都必须先认证准备页面；
            # 隐藏的商店不能成为布局候选。
            if not self._set_shop_open(False):
                self._invalidate_backend_layout("layout_unconfirmed")
                self._vision.last_layout_diagnostics = {"evidence": "layout_preparation_not_confirmed"}
                self._vision.capture_layout_failure("layout_preparation_not_confirmed")
                return False
            self.operator.move_to(0.5, 0.5)
            self.operator.sleep(0.5 if recover_layout else 0.2)
        layout_observed_at = time.monotonic()
        diagnostics = getattr(self, '_runtime_diagnostics', None)
        if diagnostics is not None:
            diagnostics.mark('backend_layout_enter', recover=recover_layout,
                slots=len(self.off_field_area), round=self._preparation_round)
        frame_source = {"frame_pair": board_scan.confirmed_frames} if board_scan is not None else {}
        layout = self._vision.read_backend_layout(
            self._confirmed_layout_positions if recover_layout else self.off_field_area,
            recover=recover_layout, **frame_source)
        if diagnostics is not None:
            diagnostics.mark('backend_layout_exit', valid=layout.valid, reason=layout.reason)
        if layout.valid and not layout.geometry_valid:
            layout = replace(layout, valid=False, reason="layout_geometry_not_confirmed")
        initial_empty = {}
        if layout.valid:
            same_positions = (len(layout.positions) == len(self.off_field_area) and
                all(abs(a - b) <= 0.002 for old, new in zip(self.off_field_area, layout.positions)
                    for a, b in zip(old, new)))
            if (not self._confirmed_layout_positions and same_positions
                    and layout.ordinary_count_confirmed and not layout.protected_slots
                    and not layout.unknown_protected_slots and self._pending_move is None):
                # 首次认证标准布局时保留已确认的新局空场；不继承历史角色身份。
                initial_empty = {i: observation for i, observation in
                    enumerate(self._observations["off_field"])
                    if i in layout.ordinary_slots and observation.state == SlotState.EMPTY
                    and observation.evidence == "new_game_empty"}
            # 恢复会把当前帧与近期锚点比较；提交布局变化时，
            # 也须相对于棋盘动作实际使用的坐标判断。
            # 坐标变化才重建整行；单槽身份变化不删除其他槽观测或延长读取时间。
            changed = not backend_positions_match(self.off_field_area, layout.positions)
            if not changed:
                reviews = getattr(self, "_backend_identity_review_receipts", {})
                # 当前准备期内、仍有效的实际面板复核可继续解释通用角标。
                resolved = {i for i in layout.unknown_protected_slots if i in reviews
                    and layout.reason == "backend_identity_partial"
                    and reviews[i][0] is self._observations["off_field"][i]
                    and reviews[i][1:] == (self._layout_revision, self._backend_identity_context())
                    and i not in layout.protected_slots and not self._slot_needs_scan("off_field", i)}
                unknown = tuple(i for i in layout.unknown_protected_slots if i not in resolved)
                ordinary = tuple(sorted(set(layout.ordinary_slots) | resolved))
                layout = replace(layout, unknown_protected_slots=unknown, ordinary_slots=ordinary,
                    ordinary_count_confirmed=not unknown,
                    ordinary_count=len(ordinary) if not unknown else None)
            layout = replace(layout, changed=changed)
        if layout.valid and layout.changed:
            self._layout_revision += 1
            self.off_field_area = list(layout.positions)
            self.off_field_character[:] = [None] * len(layout.positions)
            self._observations["off_field"] = [SlotObservation(i, SlotState.UNKNOWN,
                evidence="layout_changed") for i in range(len(layout.positions))]
            for i, observation in initial_empty.items():
                self._observations["off_field"][i] = observation
            self._equipment_checked.clear()
            self._equipment_dirty = True
            self._population_current = self._population_read_key = None
            self._effective_targets_key = None
            self._preparation_assessment_cache = None
            self._formation_plan = ()
            self._formation_plan_stage = None
            # 保留未确认拖拽本身，由 _resolve_pending_move 按新版本重建端点。
            self._move_failures.clear()
            self._fielding_rejections.clear()
            self._snapshot_revision += 1
            self._dirty_slots = {(area, i) for area, i in self._dirty_slots if area != "off_field"}
            self._slot_evidence = {key: value for key, value in self._slot_evidence.items()
                                   if key[0] != "off_field"}
            logger.info(f"[布局确认] 后台布局版本={self._layout_revision} "
                        f"总槽位={len(layout.positions)} 支援槽={layout.protected_slots}，重建坐标及动作证据")
        if layout.valid:
            old_classes = {i: ("support" if i in self._backend_support_slots else
                              "unknown" if i in self._backend_unknown_slots else "ordinary")
                           for i in range(len(self.off_field_area))}
            self._backend_layout_observed_at = layout_observed_at
            self._layout_valid = True
            self._confirmed_layout_positions = tuple(layout.positions)
            self._backend_unknown_slots = set(layout.unknown_protected_slots)
            self._backend_ordinary_slots = tuple(layout.ordinary_slots)
            self._backend_identity_confirmed = bool(
                layout.ordinary_count_confirmed and not self._backend_unknown_slots)
            self._backend_support_slots = {
                index: Character("锁定支援单位", 0, Positioning.OffField,
                                 is_locked=True, is_npc=True)
                for index in layout.protected_slots
            }
            if not layout.changed:
                for i in range(len(self.off_field_area)):
                    category = ("support" if i in self._backend_support_slots else
                                "unknown" if i in self._backend_unknown_slots else "ordinary")
                    if old_classes.get(i) != category:
                        self._invalidate_backend_identity_dependents(i)
                        self._set_observation("off_field", SlotObservation(i, SlotState.UNKNOWN,
                            evidence="backend_identity_changed"))
            if layout.protected_slots:
                logger.info(f"[布局确认] 锁定支援单位已通过两帧认证，后台槽={layout.protected_slots}，计入人口并禁止移动")
            logger.info(f"[后台身份] 总槽位={len(layout.positions)} 支援={len(layout.protected_slots)} "
                        f"普通候选={len(layout.ordinary_slots)} 未知={sorted(self._backend_unknown_slots)} "
                        f"身份结构确认={self._backend_identity_confirmed}")
            recovered_borders = self._vision.last_layout_diagnostics.get("layout_recovered_borders", [])
            if recovered_borders:
                logger.info(f"[布局补读] 分段边框候选已通过整行双帧确认，补读框={len(recovered_borders)}")
            if self._backend_unknown_slots:
                logger.warning(f"[布局确认] 完整边框已确认，身份未知槽={sorted(self._backend_unknown_slots)}；"
                               "保留坐标并禁止操作，不推算NPC数量或空位")
                self._vision.capture_layout_failure("backend_identity_partial")
        else:
            details = self._vision.last_layout_diagnostics
            logger.warning(f"[布局确认] 拒绝本帧候选，旧坐标等待复核：{layout.reason}；"
                           f"候选框={details.get('layout_candidate_count')} "
                           f"相邻间距={details.get('layout_gaps', [])}")
            detector = details.get('layout_detector', {})
            segments = detector.get('segments', {})
            logger.warning(f"[边框恢复] 各阶段={detector.get('stages', {})} "
                           f"锚点={segments.get('anchors')} 原因={segments.get('reason', '')} "
                           f"逐槽={[(p.get('center'), p.get('reason'), p.get('hypothesis_count'), p.get('distinct_border_count')) for p in segments.get('probes', [])]}")
            self._vision.capture_layout_failure(layout.reason)
            self._defer_backend_layout("layout_unconfirmed")
        if board_scan is not None:
            board_scan.layout = layout
            return self._layout_valid
        if self._layout_valid:
            # 锁定支援由刚完成的布局双帧提供证据，无须打开普通角色面板。
            for index in self._backend_support_slots:
                self._set_observation("off_field", self._observe_slot("off_field", index, True))
            now = time.monotonic()
            indices = {i for i in range(len(self.off_field_area))
                       if i not in self._backend_support_slots and
                       (force_characters or equip or self._slot_needs_scan("off_field", i, now))}
            if indices:
                self.get_off_field_area(True, equip=equip and self.equipment_interval_battles is None,
                                        indices=indices)
            logger.debug(f"[后台增量识别] 普通槽待读={len(indices)}，当前布局可用={self._layout_valid}")
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        return self._layout_valid

    def _needs_equipment_check(self):
        role_names = ({p.name for providers in self.formation_config.roles.values() for p in providers}
                      if self.formation_config is not None else set())
        eligible = set(allowed_order(self.equipment_config,
            self.strategy_characters.keys() | role_names, self._preparation_round))
        return any(o.state == SlotState.KNOWN and o.character is not None
                   and not o.character.is_locked and not o.character.is_npc and not getattr(o.character, "is_hidden", False) and o.character.name in eligible
                   and self._equipment_checked.get(o.character.name) != self._equipment_signature(o)
                   for area in ("on_field", "off_field") for i, o in enumerate(self._observations[area]))

    def _equipment_signature(self, observation):
        return (observation.stars, self._observed_prices.get(observation.character.name),
                self._equipment_resource_revision)

    def _invalidate_equipment_resources(self, reason):
        self._equipment_resource_revision += 1
        self._equipment_attempts.clear()
        self._equipment_dirty = True
        logger.debug(f"[装备资源] 版本={self._equipment_resource_revision} 原因={reason}")

    def _process_equipment(self):
        if self._manual_equipment_locked():
            return False  # 交接后沿用用户设置的星徽位置。
        throttled = self.equipment_interval_battles is not None
        if throttled and not self._equipment_due():
            self._equipment_metrics["skipped"] += 1
            logger.info(f"[装备节奏] skipped={self._equipment_metrics['skipped']} "
                        f"since_check={self._equipment_battles_since_check} interval={self.equipment_interval_battles}")
            return False
        if throttled and self._equipment_batch_attempts >= 2:
            logger.warning("[装备节奏] 本准备期已达有限整批尝试上限，保留到期批次")
            return False
        self._equipment_batch_attempts += 1
        self._equipment_metrics["due"] += 1
        started = time.monotonic()
        completed = False
        if throttled and not self._record_checkpoint(equipment_batch_state="in_progress"):
            self._fail_battle("equipment_checkpoint_not_saved")
        self._equipment_batch_running = True
        try:
            # 先解析身份，避免优先角色身份未知时被跳过，
            # 反而给低优先级角色分配装备。
            for area in ("on_field", "off_field"):
                for index in range(len(self._observations[area])):
                    self._check_stop()
                    if self._preparation_deadline is not None and time.monotonic() >= self._preparation_deadline:
                        return False
                    obs = self._observations[area][index]
                    if (area, index) in self._dirty_slots or observation_identity(obs) is None:
                        obs = self._observe_slot(area, index, count_stars=True,
                                                 use_backup_ocr=area == "off_field")
                        self._set_observation(area, obs)
            slots = [(area, index, obs) for area in ("on_field", "off_field")
                     for index, obs in enumerate(self._observations[area])]
            priority_pending = False
            if self.equipment_config is not None:
                priority_pending = any(observation_identity(obs) is None
                    and getattr(getattr(self, area + "_character")[index], "name", None)
                    in self.equipment_config.priority_characters for area, index, obs in slots)
                slots = [(area, index, obs) for area, index, obs in slots
                         if obs.state == SlotState.KNOWN and observation_identity(obs) is not None]
                order = allowed_order(self.equipment_config,
                    [obs.character.name for _, _, obs in slots],
                    None if priority_pending else self._preparation_round)
                if priority_pending:
                    logger.info("[装备优先级] 优先角色身份补读未确认，暂缓给其他角色使用装备")
                slots = sorted((item for item in slots if item[2].character.name in order),
                               key=lambda item: order.index(item[2].character.name))
            for area, index, obs in slots:
                self._check_stop()
                if self._preparation_deadline is not None and time.monotonic() >= self._preparation_deadline:
                    return False
                self._equip_observation(area, index, obs)
            if throttled:
                if not self._set_shop_open(False):
                    return False
                if self._session_store is not None:
                    if not self._session_store.complete_equipment_check():
                        self._fail_battle("equipment_checkpoint_not_saved")
                self._equipment_battles_since_check = 0
            if self._equipment_others_available() and not priority_pending:
                self._equipment_others_checked = True
            completed = True
            return True
        finally:
            self._equipment_batch_running = False
            if throttled and not completed:
                self._record_checkpoint(equipment_batch_state="interrupted")
            logger.info(f"[装备节奏] batch_completed={completed} due={self._equipment_metrics['due']} "
                        f"unconfirmed={self._equipment_metrics['unconfirmed']} seconds={time.monotonic() - started:.2f}")

    def _equip_observation(self, area, index, obs):
        if self._manual_equipment_locked():
            return
        if self.equipment_interval_battles is not None and not self._equipment_batch_running:
            return
        if self._preparation_deadline is not None and time.monotonic() >= self._preparation_deadline:
            return
        if obs.state != SlotState.KNOWN or observation_identity(obs) is None:
            return
        char = obs.character
        roles = ({p.name for providers in self.formation_config.roles.values() for p in providers}
                 if self.formation_config is not None else set())
        if char.is_locked or char.is_npc or getattr(char, "is_hidden", False) or char.name not in self.strategy_characters.keys() | roles:
            return
        if char.name not in allowed_order(self.equipment_config, [char.name], self._preparation_round):
            return
        signature = self._equipment_signature(obs)
        if self._equipment_checked.get(char.name) == signature:
            return
        key = (char.name, signature)
        if self._equipment_attempts.get(key, 0) >= 2:
            return
        self._equipment_attempts[key] = self._equipment_attempts.get(key, 0) + 1
        self._check_stop()
        status = "unconfirmed"
        if not self._open_character_detail(getattr(self, area + "_area")[index]):
            return
        try:
            # 点击 v2.25 固定推荐控件前，详情面板仍须确认是预期角色。
            identified = self._detail_identity()
            if identified is None or identified.name != char.name:
                return
            if self._preparation_deadline is not None and time.monotonic() >= self._preparation_deadline:
                return
            if self.operator.click_point(.77, .75, after_sleep=.5, trace=False):
                _, box = self.operator.locate_any([CWIMG.EQUIP, CWIMG.SYNTHESIS], confidence=0.8)
                if self._preparation_deadline is not None and time.monotonic() >= self._preparation_deadline:
                    return
                if box is not None and self.operator.click_box(box, after_sleep=0.5):
                    # 输入成功不能确认库存或装备变化。
                    # 未验证效果时，仅保留次数有界的尝试记录；
                    # 新的资源修订号允许重新检查。
                    status = "input_completed"
        finally:
            self._check_stop()
            self._close_character_detail()
        if status == "unconfirmed":
            self._equipment_metrics["unconfirmed"] += 1
        logger.debug(f"[装备检查] {char.name} 资源版本={self._equipment_resource_revision} 状态={status}")

    def get_coins(self):
        # 首次读取与横向恢复共用原图，不能把两种裁剪当成两帧确认。
        self._check_stop()
        frame = self._capture_page_frame()
        opened = self._coin_shop_open
        if opened is None:
            opened = self._locate_page_template(CWIMG.FOLD, frame) is not None
        original_region = coin_roi_evidence(opened, frame)
        attempts = []
        sample_images = []

        def read(*, wider=False):
            self._check_stop()
            region = coin_recovery_roi(original_region, frame) if wider else original_region
            roi = region.roi
            context = getattr(self.operator, "window_context", None)
            width, height = getattr(context, "width", 1920), getattr(context, "height", 1080)
            source = region.reason
            numeric_x_min = None
            crop_box = None
            geometry = None
            same_frame = (frame is not None and callable(getattr(frame, "crop", None))
                and callable(getattr(self.operator, "ocr_engine", None)))
            if same_frame:
                try:
                    width, height = frame.size
                    crop_box = tuple(round(value * (width if index % 2 == 0 else height))
                                     for index, value in enumerate(roi))
                    source_crop = frame.crop(crop_box).convert("RGB")
                    image = source_crop.convert("L" if wider else "RGB")
                    sample_images.append(("coin_recovery" if wider else "coin_original", image))
                    size = image.size
                    rows = self._vision._engine_ocr(image, minimum_confidence=0.0)
                    rows, geometry = ground_coin_rows(rows, source_crop)
                    source += ":same_frame_gray" if wider else ":same_frame_color"
                    if wider and region.anchored and region.icon_exclusion_right is not None:
                        numeric_x_min = max(0, round(region.icon_exclusion_right * width) - crop_box[0])
                except ThreadStoppedError:
                    raise
                except Exception as error:
                    same_frame = False
                    self._check_stop()
                    logger.warning(f"[金币识别] 同帧引擎未完成：{type(error).__name__}；转现场OCR")
            if not same_frame:
                # 现场 OCR 会另取截图，不能沿用旧帧上的图标锚点或裁剪认证。
                fallback = coin_roi_evidence(opened)
                roi = fallback.roi
                if wider:
                    roi = (roi[0], 0.818, roi[2], 0.890)
                rows = self.operator.ocr(from_x=roi[0], from_y=roi[1], to_x=roi[2], to_y=roi[3],
                    grayscale=wider, confidence=0.0, trace=False)
                size = (round(roi[2]*width)-round(roi[0]*width),
                        round(roi[3]*height)-round(roi[1]*height))
                source = fallback.reason + ":ocr_new_frame"
                numeric_x_min = None
                crop_box = None
                geometry = None
            self._check_stop()
            observation = select_coin_read(rows, roi_size=size, source=source,
                                           numeric_x_min=numeric_x_min)
            attempts.append({"method": "horizontal_recovery" if wider else "original",
                "source": source, "roi": list(roi), "crop_box": list(crop_box) if crop_box else None,
                "numeric_x_min": numeric_x_min, "coins": observation.value,
                "reliable": observation.reliable, "reason": observation.reason,
                "geometry": geometry,
                "rows": [{"text": candidate.raw_text, "score": candidate.confidence,
                          "box": list(candidate.bounds) if candidate.bounds else None,
                          "issues": list(candidate.issues)} for candidate in observation.candidates[:8]],
                "text": " | ".join(candidate.raw_text for candidate in observation.candidates)[:240],
                "scores": [candidate.confidence for candidate in observation.candidates[:16]]})
            return observation
        observation = read()
        if not observation.reliable:
            other = read(wider=True)
            observation = choose_coin_read((observation, other))
            logger.warning(f"[金币识别] 来源={observation.source} 候选={observation.candidates} "
                f"选择={observation.value} 原因={observation.reason} 可靠={observation.reliable}；按证据继续")
            if (not observation.reliable and frame is not None
                    and all(":same_frame_" in attempt["source"] for attempt in attempts)):
                self._vision.capture_sample("unknown_coins_geometry",
                    {"source": observation.source, "evidence": observation.reason,
                     "ocr_attempts": attempts}, frame=frame, related_images=sample_images)
        self._last_coin_observation = observation
        self._last_coins_read = observation.value
        return self._last_coins_read

    def _read_action_cost(self, action):
        """可靠按钮费用优先；读不到时按 S1 默认费用预算，不把默认值当 OCR 证据。"""
        if action not in ("experience", "refresh"):
            raise ValueError("未知商店费用动作")
        default = self.SHOP_EXPERIENCE_COST if action == "experience" else self.SHOP_REFRESH_COST
        if self._coin_shop_open is not True:
            # 价格按钮只在展开商店中可用；不能读取同坐标下的棋盘或角色。
            self._coin_action_costs.pop(action, None)
            return default
        cached = self._coin_action_costs.get(action)
        evidence = getattr(self, "_coin_action_cost_observations", {}).get(action)
        if (type(cached) is int and cached >= 0 and evidence is not None
                and evidence.reliable is True and evidence.cost == cached):
            return cached
        self._coin_action_costs.pop(action, None)
        # 余额上方是利息预估，不能据此推断免费刷新。
        roi = EXPERIENCE_COST_ROI if action == "experience" else REFRESH_COST_ROI
        frame = self._capture_page_frame()
        context = getattr(self.operator, "window_context", None)
        width, height = getattr(context, "width", 1920), getattr(context, "height", 1080)
        source = "experience_price" if action == "experience" else "refresh_price"
        same_frame = (frame is not None and callable(getattr(frame, "crop", None))
            and callable(getattr(self.operator, "ocr_engine", None)))
        if same_frame:
            try:
                width, height = frame.size
                image = frame.crop(tuple(value * (width if index % 2 == 0 else height)
                                         for index, value in enumerate(roi))).convert("RGB")
                size = image.size
                rows = self._vision._engine_ocr(image, minimum_confidence=0.0)
                source += ":same_frame"
                # 小裁剪的 OCR 框可能覆盖整图；沿用金币的原图字形核实，
                # 真正截断、低置信度或字数冲突仍保留未知。
                rows, geometry = ground_coin_rows(rows, image, kind="action_cost")
                if geometry.get("bounds_source") == "source_pixels":
                    source += ":source_pixels"
            except ThreadStoppedError:
                raise
            except Exception as error:
                same_frame = False
                self._check_stop()
                logger.warning(f"[费用识别] 同帧引擎未完成：{type(error).__name__}；转现场OCR")
        if not same_frame:
            rows = self.operator.ocr(from_x=roi[0], from_y=roi[1], to_x=roi[2], to_y=roi[3],
                grayscale=False, confidence=0.0, trace=False)
            size = (round(roi[2]*width)-round(roi[0]*width),
                    round(roi[3]*height)-round(roi[1]*height))
            source += ":ocr_new_frame"
        self._check_stop()
        # 恢复 S1 的付费默认值，但不将默认值缓存为可靠读数。免费动作仍须明确读到可靠的零费用。
        reading = select_action_cost(rows, action=action, default_cost=default,
                                     roi_size=size, source=source)
        if (same_frame and not reading.reliable and reading.observation.candidates
                and all(candidate.issues and set(candidate.issues) <= {"box_at_crop_boundary"}
                        for candidate in reading.observation.candidates)):
            # S2 小按钮可能把检测框铺满裁剪。只补取同一原帧外围像素，
            # 不补白、不移除边界规则，也不接受扩框后变成另一价格的结果。
            try:
                bounds = tuple(round(value * (width if index % 2 == 0 else height))
                               for index, value in enumerate(roi))
                expanded = (max(0, bounds[0] - 6), max(0, bounds[1] - 6),
                            min(width, bounds[2] + 6), min(height, bounds[3] + 6))
                recovered_image = frame.crop(expanded).convert("RGB")
                recovered_rows = self._vision._engine_ocr(recovered_image, minimum_confidence=0.0)
                recovered_rows, _ = ground_coin_rows(recovered_rows, recovered_image, kind="action_cost")
                recovered = select_action_cost(recovered_rows, action=action, default_cost=default,
                    roi_size=recovered_image.size, source=source + ":expanded_source_pixels")
                original_values = {candidate.value for candidate in reading.observation.candidates}
                if recovered.reliable and original_values == {recovered.cost}:
                    reading = recovered
                    source = reading.observation.source
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.debug(f"[费用识别] 原帧扩框未确认：{type(error).__name__}")
        if not hasattr(self, "_coin_action_cost_observations"):
            self._coin_action_cost_observations = {}
        self._coin_action_cost_observations[action] = reading
        if reading.reliable and type(reading.cost) is int and reading.cost >= 0:
            self._coin_action_costs[action] = reading.cost
            logger.info(f"[费用识别] action={action} fee={reading.cost} "
                f"来源={source} 原因={reading.reason} 证据={reading.observation.candidates}")
            return reading.cost
        logger.debug(f"[费用识别] action={action} fee={reading.cost} "
            f"原因={reading.reason} 证据={reading.observation.candidates}；使用 S1 默认预算，非实际价格证据")
        return reading.cost

    def _experience_progress_at_level(self, level):
        raw = getattr(self._last_level_read, "raw_text", "")
        progress = parse_experience_progress(raw, level=level) if parse_experience_cap(raw, level=level) is False else None
        if progress is None:
            progress = self._read_experience_progress(level, recognize_cap=True)
        return progress

    def _experience_context_key(self, level):
        # 该凭据只由终局同一次决策传给首批 F；中间路径只有只读检查。
        # F、等级失效和面板认证入口递增版本；角色事件改变快照版本。
        # 凭据不保存为会话缓存，不允许跨另一动作或另一次决策传递。
        return (level, self._experience_input_revision, self._coin_shop_open,
                self._preparation_round, self._snapshot_revision, self._layout_revision,
                self._level_cache, id(self._last_level_read))

    def _get_character_in_area(self, areas, target_character_list, force=False,
                               equip=False, count_stars=False, use_backup_ocr=False,
                               indices=None):
        demo = getattr(self, "_feature_demo", None)
        if demo is None or getattr(demo, "mode", None) == "fullscreen":
            return self._read_character_area(areas, target_character_list, force, equip,
                                             count_stars, use_backup_ocr, indices)
        with demo.detail_batch(self, self._area_name(target_character_list), tuple(areas)):
            return self._read_character_area(areas, target_character_list, force, equip,
                                             count_stars, use_backup_ocr, indices)

    def _read_character_area(self, areas, target_character_list, force, equip, count_stars,
                             use_backup_ocr, indices):
        area_type = self._area_name(target_character_list)
        self._last_scan_completed[area_type] = True
        for index in range(len(areas)):
            if indices is not None and index not in indices:
                continue
            self._check_stop()
            if area_type == "off_field" and not self._layout_valid:
                break
            old = self._observations[area_type][index]
            if not force and old.state == SlotState.KNOWN:
                continue
            try:
                overrides = (getattr(self, "_bench_scan_overrides", None) if area_type == "in_hand" else
                             getattr(self, "_backend_scan_overrides", None) if area_type == "off_field" else None)
                obs = overrides.get(index) if overrides is not None else None
                if obs is old:
                    continue  # 此交易未影响该已确认身份。
                if obs is None:
                    obs = self._observe_slot(area_type, index, count_stars, use_backup_ocr)
                self._set_observation(area_type, obs)
                if obs.evidence == "backend_ordinary_panel_review":
                    self._collect_verified_inventory_details((area_type, index, obs))
                if obs.state != SlotState.KNOWN or not equip:
                    continue
                self._equip_observation(area_type, index, obs)
            except ThreadStoppedError:
                raise
            except Exception as error:
                self._set_observation(area_type, SlotObservation(
                    index, SlotState.UNKNOWN, evidence="observation_error"))
                logger.warning(f"角色识别失败 {area_type}[{index}]: {error}")
        self._last_scan_completed[area_type] = (area_type != "off_field" or self._layout_valid) and all(
            observation_identity(obs) is not None and (
                not count_stars or obs.state != SlotState.KNOWN or obs.character.is_npc
                or type(obs.stars) is int and 1 <= obs.stars <= 3)
            for obs in self._observations[area_type])
        if equip and self.equipment_interval_battles is not None and not self._equipment_batch_running:
            # 扫描仅登记工作；到期批次在最终布阵后执行。
            self._equipment_dirty = True
        return target_character_list

    def get_off_field_area(self, force=False, equip=False, *, indices=None):
        # 支援退场留下的空位与其他普通空位使用同一对新鲜帧；
        # 不逐个点击空位并重复 OCR，从而为布阵保留整备时间。
        overrides = {}
        positions = {i: self.off_field_area[i] for i in self._backend_ordinary_slots
                     if (indices is None or i in indices)
                     and i not in self._backend_unknown_slots and i not in self._backend_support_slots
                     and (force or self._observations["off_field"][i].state != SlotState.KNOWN)}
        if self._layout_valid and positions:
            self._check_stop()
            self.operator.click_point(0.5, 0.5, trace=False)
            try:
                observed_at = time.monotonic()
                values = self._vision.read_empty_slots("off_field", positions)
                reasons = getattr(self._vision, "last_empty_slot_reasons", {})
                unresolved = {i: reasons.get(i, "missing_result") for i in positions
                              if values.get(i) is not True}
                logger.info(f"[后台批量空槽] 已确认空槽={sorted(i for i, empty in values.items() if empty is True)} "
                            f"待逐槽识别={unresolved}")
                layout_changed = any(reasons.get(i) == "dynamic_layout_changed" for i in positions)
                layout_unreadable = any(reasons.get(i) == "dynamic_layout_unreadable" for i in positions)
                if layout_changed or layout_unreadable:
                    self._last_scan_completed["off_field"] = False
                    self._dirty_slots.update(("off_field", i) for i in positions)
                    self._defer_backend_layout("dynamic_layout_changed" if layout_changed else "dynamic_layout_unreadable")
                    if layout_changed and not getattr(self, "_backend_auto_rebuild_active", False):
                        logger.info("[后台动态恢复] 连续两帧完整布局显示变化，重新认证支援和人口后提交新布局")
                        self._backend_auto_rebuild_active = True
                        try:
                            self.refresh_backend_character(equip=False, recover_layout=True)
                        finally:
                            self._backend_auto_rebuild_active = False
                    elif layout_unreadable:
                        logger.info("[后台暂缓] 本次最多四帧未形成连续稳定证据，交由原整备额度只读复核；"
                                    f"最近两帧={getattr(self._vision, 'last_dynamic_layout_frames', [])}")
                    return
                for i, empty in values.items():
                    if i in positions and empty is True:
                        self._observation_revision += 1
                        overrides[i] = SlotObservation(i, SlotState.EMPTY, occupied=False,
                            evidence="two_empty_frames", revision=self._observation_revision)
                        self._record_slot_evidence("off_field", overrides[i], observed_at=observed_at)
            except ThreadStoppedError:
                raise
            except Exception as error:
                self._vision._failure(error)
                self._defer_backend_layout("dynamic_layout_unreadable")
                logger.warning(f"[后台空位] 批量读取异常，暂停后台操作等待复核：{type(error).__name__}")
                return
        self._backend_scan_overrides = overrides
        try:
            self._get_character_in_area(self.off_field_area, self.off_field_character, force,
                                        equip, True, True, indices=indices)
        finally:
            self._backend_scan_overrides = None
        self._reconcile_placed()

    def get_on_field_area(self, force=False, equip=False, *, indices=None):
        self._get_character_in_area(self.on_field_area, self.on_field_character, force,
                                    equip, True, indices=indices)
        self._reconcile_placed()

    def _supply_pause(self, seconds):
        # 打包操作器的 sleep 不支持取消，因此每次等待须短。
        remaining = seconds
        while remaining > 0:
            self._check_stop()
            step = min(0.2, remaining)
            self.operator.sleep(step)
            remaining -= step
        self._check_stop()

    def _fail_supply(self, reason):
        sample = self._vision.capture_sample(reason, {"evidence": "supply_reward_not_confirmed"},
                                             critical=True, frame=self._supply_raw_frame)
        logger.error(f"[补给箱] {reason}，停止本次任务，避免重复开启或误点角色；截图={sample}")
        raise SupplyUnconfirmed(f"补给箱未完成：{reason}")

    def _press_supply_open(self, target):
        # 保留原始按下与松开输入路径；失败时始终释放。
        released = False
        try:
            self._check_stop()
            if not self.operator.mouse_down(*target.center):
                return False
            self._supply_pause(0.15)
            released = bool(self.operator.mouse_up())
            self._check_stop()
            return released
        finally:
            if not released:
                self._release_pointer_unconditionally()

    def _supply_input(self, act, failure, *args, **kwargs):
        # 驱动可能在输入已经送达后抛错。保留本地收据，避免把该异常交给整局恢复。
        try:
            return act(*args, **kwargs)
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            logger.debug(f"[补给箱] 输入送达未知，原因={failure} 异常={type(error).__name__}")
            self._fail_supply(failure)

    def _read_supply_frame(self, image=None):
        self._check_stop()
        self._supply_unknown_choice = self._supply_unknown_frame = None
        try:
            image = self._capture_page_frame() if image is None else image
            self._supply_raw_frame = image
            if image is None or image.size != (self.operator.window_context.width,
                                               self.operator.window_context.height):
                return None
            if image.mode != "RGB":
                image = image.convert("RGB")
            width, height = image.size
            crop = image.crop((round(width * 0.08), round(height * 0.05),
                               round(width * 0.92), round(height * 0.65)))
            # 先在同一帧验证标题和指引文字。标题偏低或卡片布局不熟悉时，沿用原扫描。
            prompt = self._supply_header_prompt(image)
            if prompt:
                self._check_stop()
                return crop, prompt
            result = self._vision._engine_ocr(crop)
            if result is None:
                return None  # OCR 失败不能证明弹窗已关闭。
            prompt = self._supply_prompt_text(result)
            # 总是优先调用原有标题识别。普通奖励、购物和战斗不需要几何兜底。
            if not prompt and (self._supply_fallback_allowed or self._supply_unknown_pending is not None):
                unknown = detect_unknown_supply_choice(image, result)
                if unknown is not None:
                    self._supply_unknown_choice, self._supply_unknown_frame = unknown, image
                    prompt = "unknown_supply:" + unknown.instruction
                elif (self._supply_unknown_pending is not None
                        and self._supply_unknown_pending.get("allow_geometry_confirmation")
                        and unknown_supply_modal_visible(image)):
                    prompt = "unknown_supply:pending_modal"
            self._check_stop()
            return crop, prompt
        except ThreadStoppedError:
            raise
        except Exception as error:
            self._vision._failure(error)
            logger.debug(f"[补给箱] 奖励页面读取失败：{type(error).__name__}")
            return None

    def _supply_header_prompt(self, image):
        width, height = image.size
        header = image.crop((round(width * .18), round(height * .025),
                             round(width * .89), round(height * .16)))
        rows = self._vision._engine_ocr(header)
        return None if rows is None else self._supply_prompt_text(rows)

    @staticmethod
    def _supply_prompt_text(results):
        """选择指令与奖励名须属于同一文字块，不能拼接两侧 HUD 标签。"""
        rows = []
        for row in results:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            text = re.sub(r"\s+", "", str(row[1]))
            if "难度" in text or "装备追踪" in text:
                continue
            try:
                points = row[0].tolist() if hasattr(row[0], "tolist") else row[0]
                box = (min(p[0] for p in points), min(p[1] for p in points),
                       max(p[0] for p in points), max(p[1] for p in points))
            except (TypeError, ValueError, IndexError):
                box = None
            rows.append((text, box))
        rewards = ("装备", "武器", "武装箱", "角色", "专家", "聘用书", "星徽秘典")
        # 武装箱、聘用书和星徽秘典会把标题与“请选择”分行显示；
        # 部分旧 OCR 没有几何框，完整奖励标题和指令仍可共同认证。
        title = next((text for text, _ in rows
                      if text.endswith(("武装箱", "聘用书", "星徽秘典")) and len(text) <= 16), "")
        instruction = next((text for text, _ in rows
                            if text.startswith(("请选择", "请挑选"))), "")
        if title and instruction:
            return title + instruction
        for text, box in rows:
            if not any(word in text for word in ("选择", "挑选")):
                continue
            if any(word in text for word in rewards):
                return text
            if box is None:
                continue
            for other, target in rows:
                if target is None or not any(word in other for word in rewards):
                    continue
                height = max(1, box[3] - box[1], target[3] - target[1])
                overlap = min(box[2], target[2]) - max(box[0], target[0])
                below = overlap > 0 and (0 <= target[1] - box[3] <= 2 * height
                    or 0 <= box[1] - target[3] <= 2 * height)
                same_row = abs((box[1] + box[3]) - (target[1] + target[3])) <= height
                adjacent = (0 <= target[0] - box[2] <= 2 * height
                            or 0 <= box[0] - target[2] <= 2 * height)
                if below or same_row and adjacent:
                    return text + other
        return ""

    @staticmethod
    def _supply_target_frame(frame, unknown=None):
        # 选择点击周围的游戏区域为 (0.73, 0.13) 到 (0.87, 0.40)。
        # 输入帧已裁剪为 (0.08, 0.05) 到 (0.92, 0.65)。
        width, height = frame.size
        if unknown is not None:
            x0, y0, x1, y1 = unknown.cards[-1]
            return frame.crop((round(width * (x0 - .08) / .84),
                               round(height * (y0 - .05) / .60),
                               round(width * (x1 - .08) / .84),
                               round(height * (y1 - .05) / .60)))
        return frame.crop((round(width * (0.73 - 0.08) / 0.84),
                           round(height * (0.13 - 0.05) / 0.60),
                           round(width * (0.87 - 0.08) / 0.84),
                           round(height * (0.40 - 0.05) / 0.60)))

    def _wait_supply_choice(self):
        self._supply_fallback_allowed = True
        self._supply_selected_unknown = None
        try:
            return self._wait_supply_choice_impl()
        finally:
            self._supply_fallback_allowed = False

    def _wait_supply_choice_impl(self):
        deadline = time.monotonic() + self.ENTRY_TRANSITION_TIMEOUT
        last_frame, last_prompt, stable, stable_since = None, "", 0, None
        last_unknown = last_raw = None
        self._supply_pause(2.0)
        while True:
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            observed = self._read_supply_frame()
            raw = self._supply_raw_frame
            if observed is not None and raw is not None and raw is not last_raw:
                frame, prompt = observed
                unknown = self._supply_unknown_choice
                if prompt:
                    unchanged = (last_frame is not None and prompt == last_prompt
                                 and ((unknown is None and last_unknown is None)
                                      or same_unknown_supply_choice(last_unknown, unknown))
                                 and image_distance(frame, last_frame) <= 0.02
                                 and image_distance(self._supply_target_frame(frame, unknown),
                                                    self._supply_target_frame(last_frame, last_unknown)) <= 0.008)
                    if unchanged:
                        stable += 1
                    else:
                        stable, stable_since = 1, time.monotonic()
                    last_frame, last_prompt, last_raw = frame, prompt, raw
                    last_unknown = unknown
                    if stable >= 2 and time.monotonic() - stable_since >= 1.2:
                        self._supply_selected_unknown = unknown
                        logger.info("[补给箱] 奖励提示及点击区域已持续稳定，准备选择")
                        return frame, prompt
                else:
                    last_frame, last_prompt, stable, stable_since = None, "", 0, None
                    last_unknown = None
            else:
                last_frame, last_prompt, stable, stable_since = None, "", 0, None
                last_unknown = None
            self._supply_pause(0.35)
        return None

    @staticmethod
    def _supply_source_pixels(frame, target):
        # 证据应包含 OPEN 上方的道具图，避免只认共用文字。
        x, y = target.center
        half_width = round(frame.width * .025)
        return frame.crop((x - half_width, y - round(frame.height * .09),
                          x + half_width, y + round(frame.height * .02)))

    def _supply_board_clear(self, frame, *, title_checked=False):
        if (frame is None or shop_character_detail_present(frame)
                or (supply_geometry_supported(frame) and unknown_supply_modal_visible(frame))):
            return False
        if any(self._locate_page_template(template, frame) is not None
               for template in (IMG.ENSURE, IMG.ENSURE2, CWIMG.WITHDRAW_AND_SETTLE)):
            return False
        if not title_checked and self._supply_header_prompt(frame):
            return False
        return self._observe_page_frame(frame, full_navigation=False) == ("preparation", None)

    def _recheck_supply_source(self, target, source_frame):
        """在两张清晰的新棋盘帧上复核原道具来源。"""
        if not supply_geometry_supported(source_frame):
            return "unknown", None
        previous_frame = previous_state = None
        source_pixels = self._supply_source_pixels(source_frame, target)
        # 中央奖励面板会挡住棋盘上方，即使触发源和下方整备控件看起来没有变化。
        bounds = tuple(round(v * source_frame.size[i % 2])
                       for i, v in enumerate((.23, .045, .89, .39)))
        uncovered_board = source_frame.crop(bounds)
        for _ in range(2):
            frame = self._capture_page_frame()
            if frame is None or frame is source_frame or frame is previous_frame:
                return "unknown", None
            observed = self._read_supply_frame(frame)
            if (observed is None or observed[1] or not self._supply_board_clear(frame, title_checked=True)
                    or image_distance(frame.crop(bounds), uncovered_board) > .045):
                return "unknown", None
            x, y = target.center
            # 全局搜索到的 OPEN 可能来自下一个箱子。只在原槽位附近匹配，再核对道具图和按钮。
            slot_bounds = (target.left - 12, target.top - 12,
                           target.left + target.width + 12, target.top + target.height + 12)
            local = self._locate_page_template(CWIMG.OPEN, frame.crop(slot_bounds))
            found = (Box(local.left + slot_bounds[0], local.top + slot_bounds[1], local.width,
                         local.height, source=CWIMG.OPEN) if local is not None else None)
            state = "departed" if found is None else "same"
            distance = image_distance(self._supply_source_pixels(frame, found or target), source_pixels)
            if (found is not None and distance > .02) or (found is None and distance <= .045):
                return "unknown", None
            if previous_state is not None:
                return (state, found) if state == previous_state else ("unknown", None)
            previous_frame, previous_state = frame, state
            self._supply_pause(.25)
        return "unknown", None

    def _wait_supply_result(self, choice_frame):
        deadline = time.monotonic() + self.ENTRY_TRANSITION_TIMEOUT
        last_frame, last_raw, stable, confirmation_sent = None, None, 0, False
        if self._supply_unknown_pending is not None:
            confirmation_sent = self._supply_unknown_pending["confirmation_sent"]
        self._supply_pause(0.5)
        while True:
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            observed = self._read_supply_frame()
            raw = self._supply_raw_frame
            if observed is None or raw is None or raw is last_raw:
                last_frame, stable = None, 0
                self._supply_pause(0.35)
                continue
            frame, prompt = observed
            if prompt:
                last_frame, stable = None, 0
                if not confirmation_sent:
                    confirm = self._locate_page_template(IMG.ENSURE2, raw)
                    if confirm is not None:
                        confirmation_sent = True
                        if self._supply_unknown_pending is not None:
                            self._supply_unknown_pending["confirmation_sent"] = True
                        if not self._supply_input(self.operator.click_box, "supply_confirmation_click_failed", confirm):
                            self._fail_supply("supply_confirmation_click_failed")
                        logger.info("[补给箱] 已发送奖励确认，等待返回备战界面")
            elif (image_distance(frame, choice_frame) > 0.035
                  and self._supply_board_clear(raw, title_checked=True)):
                stable = (stable + 1 if last_frame is not None
                          and image_distance(frame, last_frame) <= 0.02 else 1)
                last_frame = frame
                if stable >= 2:
                    logger.info("[补给箱] 已确认奖励选择完成并返回备战界面")
                    return
            else:
                last_frame, stable = None, 0
            last_raw = raw
            self._supply_pause(0.35)
        self._fail_supply("supply_result_timeout")

    def _finish_unknown_supply_choice(self):
        pending = self._supply_unknown_pending
        self._wait_supply_result(pending["frame"])
        self._supply_unknown_pending = self._supply_selected_unknown = None
        self._supply_unknown_choice = self._supply_unknown_frame = None
        self._invalidate_equipment_resources("supply_reward")
        self._invalidate_level()

    def _select_unknown_supply_choice(self, choice_frame, unknown):
        self._check_stop()
        details = {"evidence": "stable_single_choice_and_complete_card_row",
                   "text": list(unknown.text), "cards": list(unknown.cards),
                   "choice_point": list(unknown.choice_point)}
        try:
            sample = self._vision.capture_sample("supply_unknown_choice", details,
                                                  frame=self._supply_unknown_frame)
        except ThreadStoppedError:
            raise
        except Exception as error:
            sample = None
            logger.warning(f"[未知奖励兜底] 诊断保存未完成：{type(error).__name__}")
        logger.warning(f"[未知奖励兜底] 原规则未识别标题；提示={unknown.instruction!r} "
                       f"选项数={len(unknown.cards)} 文字={unknown.text} "
                       f"选择最右项={unknown.choice_point} 截图={sample}")
        self._check_stop()
        self._invalidate_roster_evidence("supply_reward_unknown")
        # 发送前先消耗本次输入机会。页面恢复和串行交接只确认结果，不能用同一收据再次选择。
        self._supply_unknown_pending = {"frame": choice_frame, "confirmation_sent": False,
                                        "allow_geometry_confirmation": True}
        if not self._supply_input(self.operator.click_point, "supply_choice_click_failed",
                                  *unknown.choice_point, tag="补给箱：未知奖励选择最右项"):
            self._fail_supply("supply_choice_click_failed")
        self._finish_unknown_supply_choice()

    def _open_supply_items(self):
        if self._supply_unknown_pending is not None:
            self._finish_unknown_supply_choice()
        attempted_points = []
        for item in range(9):
            self._check_stop()
            frame = self._capture_page_frame()
            self._supply_raw_frame = frame
            if frame is None:
                self._fail_supply("supply_source_frame_missing")
            target = self._locate_page_template(CWIMG.OPEN, frame)
            if target is None:
                return
            point = target.center
            if any((point[0] - old[0]) ** 2 + (point[1] - old[1]) ** 2 <= 24 ** 2
                   for old in attempted_points):
                self._fail_supply("supply_source_unchanged")
            attempted_points.append(point)
            if not self._supply_board_clear(frame):
                self._fail_supply("supply_source_foreground_unconfirmed")
            with self._timed("supply_choice"):
                choice = self._open_supply_source(item, target, frame)
            if choice is None:
                continue
            choice_frame, _ = choice
            if self._supply_selected_unknown is not None:
                self._select_unknown_supply_choice(choice_frame, self._supply_selected_unknown)
                continue
            equipment_choice = self._read_equipment_choice(self._supply_raw_frame)
            if self._equipment_choice_pending is not None or (
                    equipment_choice is not None and equipment_choice.present):
                # 通用三选一卡片与旧补给默认坐标不同，使用真实卡框中心处理。
                if not self._supply_input(self._handle_equipment_choice,
                        "supply_equipment_choice_unconfirmed", equipment_choice,
                        time.monotonic() + self.ENTRY_TRANSITION_TIMEOUT):
                    self._fail_supply("supply_equipment_choice_unconfirmed")
                continue
            # 保留末项奖励偏好，装备、角色或星徽选项确认稳定后再点击。
            self._invalidate_roster_evidence("supply_reward_unknown")
            self._supply_unknown_pending = {"frame": choice_frame, "confirmation_sent": False}
            if not self._supply_input(self.operator.click_point, "supply_choice_click_failed",
                                      0.8, 0.25, tag="补给箱：选择已稳定的奖励"):
                self._fail_supply("supply_choice_click_failed")
            self._finish_unknown_supply_choice()
        if self.operator.locate(CWIMG.OPEN) is not None:
            self._fail_supply("supply_item_limit")

    def _open_supply_source(self, item, target, source_frame):
        source_target = target
        waited_for_late_choice = False
        for attempt in range(1, 6):
            logger.info(f"[补给箱] 开启第{item + 1}件，位置={target.center}，本箱尝试={attempt}/5")
            if not self._supply_input(self._press_supply_open, "supply_open_failed", target):
                self._fail_supply("supply_open_failed")
            self._supply_input(self.operator.move_to, "supply_pointer_move_failed", 0.96, 0.5)
            choice = self._wait_supply_choice()
            if choice is not None:
                return choice
            state, new_target = self._recheck_supply_source(source_target, source_frame)
            logger.info(f"[补给箱] 选择等待超时后的局部复核，本箱尝试={attempt}/5 证据={state}")
            if state == "unknown" and not waited_for_late_choice:
                # 晚到的奖励可以凭自身证据处理，无需看到 OPEN。每个来源只可再开启一次只读观测窗口。
                waited_for_late_choice = True
                choice = self._wait_supply_choice()
                if choice is not None:
                    return choice
                state, new_target = self._recheck_supply_source(source_target, source_frame)
                logger.info(f"[补给箱] 延迟奖励窗口结束后的局部复核，证据={state}")
            if state == "departed":
                self._invalidate_roster_evidence("supply_reward_unknown")
                self._invalidate_equipment_resources("supply_reward")
                self._invalidate_level()
                return None
            if state != "same":
                break
            target = new_target
        self._fail_supply("supply_choice_timeout")

    def _read_bench_item_observations(self, positions, *, use_empty_frames=False, observed_at=None,
                                     record_evidence=True):
        """道具是已确认占位；不发输入，不授予空位或角色权限。"""
        reader = getattr(self._vision, "read_bench_items", None)
        if not positions or not callable(reader):
            return {}
        self._check_stop()
        observed_at = time.monotonic() if observed_at is None else observed_at
        try:
            items = reader(positions, use_empty_frames=use_empty_frames)
            self._check_stop()
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            logger.debug(f"[备战席道具] 认证不可用，保留未知：{type(error).__name__}")
            return {}
        if not isinstance(items, dict):
            return {}
        observations = {}
        for index, kind in items.items():
            if (type(index) is not int or not 0 <= index < len(self.in_hand_area)
                    or index not in positions or kind != BENCH_ITEM_KIND):
                continue
            self._observation_revision += 1
            observation = SlotObservation(index, SlotState.ITEM, occupied=True,
                evidence=BENCH_ITEM_EVIDENCE, revision=self._observation_revision, item_kind=kind)
            if record_evidence:
                self._record_slot_evidence("in_hand", observation, observed_at=observed_at)
            observations[index] = observation
            if self._observations["in_hand"][index].state != SlotState.ITEM:
                logger.info(f"[备战席道具] 槽位={index} 类型={kind} 已双帧确认，保留占格")
        return observations

    def _read_bench_empty_observations(self, *, indices=None, record_evidence=True):
        """读取空位及不可用锁定槽位；两者均不代表存在角色。"""
        self._check_stop()
        reader = getattr(self._vision, "read_empty_slots", None)
        if not callable(reader):
            return {}
        positions = self.in_hand_area if indices is None else {
            index: self.in_hand_area[index] for index in indices}
        try:
            observed_at = time.monotonic()
            empty = reader("in_hand", positions)
            self._check_stop()
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._check_stop()
            logger.debug(f"备战席批量空位检测不可用，恢复逐槽识别：{error}")
            return {}
        if not isinstance(empty, dict):
            return {}
        observations = {}
        positions = dict(enumerate(positions)) if indices is None else positions
        for index in positions:
            if empty.get(index) is True:
                self._observation_revision += 1
                observations[index] = SlotObservation(index, SlotState.EMPTY, occupied=False,
                    evidence="two_empty_frames", revision=self._observation_revision)
                if record_evidence:
                    self._record_slot_evidence("in_hand", observations[index], observed_at=observed_at)
        unresolved = {index: point for index, point in positions.items() if index not in observations}
        locked_reader = getattr(self._vision, "read_locked_bench_slots", None)
        if unresolved and callable(locked_reader):
            locked_observed_at = time.monotonic()
            locked = locked_reader(unresolved)
            self._check_stop()
            if isinstance(locked, (set, frozenset)):
                for index in sorted(locked & unresolved.keys()):
                    self._observation_revision += 1
                    observations[index] = SlotObservation(index, SlotState.LOCKED,
                        occupied=False, evidence="two_locked_frames", revision=self._observation_revision)
                    if record_evidence:
                        self._record_slot_evidence("in_hand", observations[index], observed_at=locked_observed_at)
                    unresolved.pop(index)
        observations.update(self._read_bench_item_observations(unresolved,
            use_empty_frames=True, observed_at=observed_at, record_evidence=record_evidence))
        return observations

    def get_in_hand_area(self, force=False, *, collect_supply=True):
        # 补给在购物前处理；当前商店商品仍在确认时，
        # 合成验证不能启动另一轮奖励流程。
        self._check_stop()
        if collect_supply and not self._shopping_active:
            self._open_supply_items()
        owns_overrides = getattr(self, "_bench_scan_overrides", None) is None
        try:
            if owns_overrides:
                needs_scan = force or any(obs.state != SlotState.KNOWN for obs in self._observations["in_hand"])
                self._bench_scan_overrides = self._read_bench_empty_observations() if needs_scan else {}
            self._get_character_in_area(self.in_hand_area, self.in_hand_character,
                                        force, count_stars=True)
        finally:
            if owns_overrides:
                self._bench_scan_overrides = None
        self._finish_in_hand_area()

    def _finish_in_hand_area(self):
        complete = self._last_scan_completed.get("in_hand", False)
        if complete:
            self._bench_observed_at = time.monotonic()
        self._bench_dirty = not complete
        self._reconcile_purchase_pending()
        if any(o.state == SlotState.EMPTY for o in self._observations["in_hand"]):
            self._bench_full = False
        locked_count = sum(o.state == SlotState.LOCKED for o in self._observations["in_hand"])
        item_count = sum(o.state == SlotState.ITEM for o in self._observations["in_hand"])
        logger.info(f"备战席已识别 {self.in_hand_character_count}，锁定 {locked_count}，道具 {item_count}，未知 {self.in_hand_unknown_count}")

    def _read_equipment_choice(self, frame=None):
        """只使用同一张新鲜帧认证通用装备三选一的标题与实际卡框。"""
        self._check_stop()
        if not callable(getattr(self.operator, "screenshot", None)) or not callable(
                getattr(self.operator, "ocr_engine", None)):
            return None
        cards, partial = (), False
        try:
            frame = self._capture_page_frame() if frame is None else frame
            window = self.operator.window_context.width, self.operator.window_context.height
            if frame is None or tuple(frame.size) != window:
                return None
            geometry = equipment_choice_geometry(frame)
            if geometry is None:
                return None
            cards, partial = geometry
            if (not cards and not partial and self._equipment_choice_pending is None
                    and self._locate_page_template(CWIMG.SELECT_EQUIPMENT, frame) is None):
                return EquipmentChoiceObservation(False, False, (), None, "equipment_no_three_cards")
            title_roi = tuple(round(value * window[index % 2])
                              for index, value in enumerate(EQUIPMENT_CHOICE_TITLE_ROI))
            title = self._vision._engine_ocr(frame.crop(title_roi), minimum_confidence=0.95)
            self._check_stop()
            return detect_equipment_choice(frame, title, cards=cards, partial=partial)
        except ThreadStoppedError:
            raise
        except Exception as error:
            self._check_stop()
            logger.debug(f"[装备三选一] 同帧识别未确认：{type(error).__name__}")
            if cards or partial or self._equipment_choice_pending is not None:
                # 几何已证明上层弹窗，OCR 异常不能授权点击其露出的底层按钮。
                return EquipmentChoiceObservation(False, True, cards or (), None,
                                                   "equipment_ocr_failed_with_pending_modal")
            return None

    def _handle_equipment_choice(self, first, deadline, *, observe_departure=True, before_input=None):
        """只选择稳定的真实卡片一次，并等待弹窗消失和底层准备页面重新认证。"""
        self._check_stop()
        deadline = self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT, deadline)
        if self._equipment_choice_pending is None:
            if first is None or not first.matched:
                return False
            self.operator.sleep(0.25)
            self._check_stop()
            if time.monotonic() >= deadline:
                return False
            second = self._read_equipment_choice()
            self._check_stop()
            if not same_equipment_choice(first, second) or time.monotonic() >= deadline:
                return False
            # 点击可能已生效但其返回值或后续识别失败，因此输入前就保留待确认状态。
            if before_input is not None:
                before_input()
                self._check_page_navigation_deadline(deadline)
            self._equipment_choice_pending = second
            sent = self.operator.click_point(*second.choice_point, after_sleep=0.2,
                tag="装备三选一：选择已认证的最右卡片")
            if not sent:
                return False
            logger.info(f"[装备三选一] 已发送最右卡片选择，位置={second.choice_point}；等待页面确认")
        if not observe_departure:
            return True
        confirmed, previous_state = 0, None
        for _ in range(30):
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            frame = self._capture_page_frame()
            phase, payload = self._observe_page_frame(frame, ignore_pending_equipment=True,
                                                       full_navigation=False)
            state = ("shop" if payload is not None else "preparation") if phase == "preparation" else None
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            confirmed = confirmed + 1 if state is not None and state == previous_state else (
                1 if state is not None else 0)
            previous_state = state
            if confirmed >= 2:
                self._equipment_choice_pending = None
                self._invalidate_equipment_resources("equipment_choice_confirmed")
                self._invalidate_level()
                # 奖励可能改变折扣或免费次数，必须重新读取消费证据。
                self._coin_action_costs.clear()
                self._last_coins_read = None
                self._last_coin_observation = None
                logger.info("[装备三选一] 已连续确认弹窗消失和底层准备页面，恢复当前准备期")
                return True
            self.operator.sleep(0.25)
        logger.warning("[装备三选一] 输入结果尚未确认，保留待确认状态，禁止重复选择或点击底层控件")
        return False

    def _read_shop_probability_overlay(self, frame=None):
        """在同一张客户区帧上认证标题与关闭控件。"""
        self._check_stop()
        if not callable(getattr(self.operator, "screenshot", None)) or not callable(
                getattr(self.operator, "ocr_engine", None)):
            return None
        try:
            if frame is None:
                frame = self.operator.screenshot()
            self._check_stop()
            window = (self.operator.window_context.width, self.operator.window_context.height)
            if frame is None or tuple(frame.size) != window:
                return None
            panel = observe_shop_probability_panel(frame)
            if not panel.present:
                return None
            roi = tuple(round(value * window[i % 2])
                        for i, value in enumerate(SHOP_PROBABILITY_TITLE_ROI))
            title = self._vision._engine_ocr(frame.crop(roi), minimum_confidence=0.9)
            result = detect_shop_probability_overlay(frame, title, panel_observation=panel)
            demo = getattr(self, "_feature_demo", None)
            if result.matched and getattr(demo, "collection", None) is not None:
                demo.save_collection_probability_panel(frame)
            return result.close_point if result.matched else None
        except ThreadStoppedError:
            raise
        except Exception as error:
            self._check_stop()
            logger.debug(f"[商店概率弹窗] 识别未确认：{type(error).__name__}")
            return None

    def _confirm_shop_state(self, opened):
        if not opened:
            self._shop_close_receipt = None
        if self._coin_shop_open is not opened:
            self._coin_action_costs.clear()
        self._coin_shop_open = opened
        self._last_coins_read = None

    def _dismiss_shop_character_detail(self, first, deadline):
        """两张截图通过认证后，沿用正常的详情关闭操作。"""
        if time.monotonic() >= deadline:
            return False
        self.operator.sleep(.15)
        frame = self._capture_page_frame()
        if (frame is first or not shop_character_detail_present(frame)
                or self._observe_page_frame(frame, full_navigation=False)[0] != "preparation"
                or time.monotonic() >= deadline):
            return False
        self._check_stop()
        closed = self._close_character_detail()
        if closed:
            logger.info("[角色详情] 已在两帧备战画面确认详情浮层，发送一次关闭并重新确认")
        return closed

    def _shop_expand_point(self, frame):
        """返回当前帧中商店行动区域内可见的“商店”文字。"""
        box = self._locate_page_template(CWIMG.STORE, frame)
        if box is None:
            return None
        x, y = box.center[0] / frame.width, box.center[1] / frame.height
        return (x, y) if .814 <= x <= .876 and .890 <= y <= .930 else None

    def _set_shop_open(self, opened, *, deadline=None, transaction_observation=False, board_scan=None,
                       crystal_handoff=None):
        """使用商店或棋盘坐标前，先确认面板状态。"""
        self._crystal_board_handoff = None
        preclose, self._crystal_preclose_capture = getattr(self, "_crystal_preclose_capture", None), None
        if opened or crystal_handoff is None or transaction_observation or board_scan is not None:
            crystal_handoff = preclose = None
        crystal_closing = crystal_handoff is not None
        self._experience_input_revision += 1
        caller_deadline = deadline
        deadline = self._page_navigation_limit(self.SHOP_STATE_TIMEOUT, deadline)
        # 收店是页面核验及超时收尾，使用自身和上层导航的有限时间；
        # 不能被已耗尽的运营时间挡住，否则恢复成功后连新帧都读不到。
        # 展店仍沿用准备额度，不因此重新开放购买、布阵或装备操作。
        if opened and self._preparation_deadline is not None and not self._shopping_active:
            deadline = min(deadline, self._preparation_deadline)
        read_deadline = deadline
        acted = False
        opposite_frames = 0
        probability_close_sent = False
        previous_overlay = None
        overlay_deadline = None
        handled_overlays = set()
        handled_investment = False
        previous_page = None
        previous_frame = None
        confirmed = 0
        demo = getattr(self, "_feature_demo", None)
        collecting = getattr(demo, "collection", None) is not None
        natural_shop = None
        detail_close_sent = False
        clean_after_detail = 0
        for _ in range(30):
            self._check_stop()
            if time.monotonic() >= read_deadline:
                break
            if preclose is not None:
                probe, captured_at = preclose
                preclose = None
                age = time.monotonic() - captured_at
                if (probe is not None and probe is not crystal_handoff.frame
                        and 0 <= age <= self.CRYSTAL_PRECLOSE_FRAME_SECONDS):
                    frame = probe
                    logger.debug(f"[水晶] 同回合备战入口新帧进入收店核验，时龄={age:.3f}s")
                else:
                    frame = self._capture_page_frame()
            elif board_scan is None:
                frame = self._capture_page_frame()
            else:
                board_scan.capture_attempts += 1
                with board_scan.measure("capture"):
                    frame = self._capture_page_frame()
            if frame is None or frame is previous_frame:
                confirmed = opposite_frames = clean_after_detail = 0
                previous_page = previous_overlay = None
                self.operator.sleep(0.3)
                continue
            preceding_frame, previous_frame = previous_frame, frame
            supply_foreground = (crystal_closing and supply_geometry_supported(frame)
                                 and unknown_supply_modal_visible(frame))
            fold = (self._reconfirm_crystal_fold(frame, crystal_handoff)
                    if crystal_handoff is not None and not supply_foreground else None)
            crystal_handoff = None  # 后续读取用新观测开始。
            if supply_foreground:
                observed = "unknown", None
            else:
                observed = (("preparation", fold) if fold is not None
                            else self._observe_page_frame(frame, full_navigation=False))
            self._check_stop()
            if time.monotonic() >= read_deadline:
                break
            if time.monotonic() >= deadline and observed != ("preparation", None):
                # 收起点击后的延长窗口只允许两帧核验，不授权再次点击。
                confirmed = 0
                previous_page = None
                self.operator.sleep(0.3)
                continue
            phase, payload = observed
            if phase == "preparation" and shop_character_detail_present(frame):
                self._shop_visibility_revision += 1
                self._coin_shop_open = self._last_coins_read = None
                self._coin_action_costs.clear()
                confirmed = opposite_frames = clean_after_detail = 0
                previous_page = previous_overlay = None
                if (transaction_observation or board_scan is not None
                        or getattr(self, "_startup_tea_context_probe", False)
                        or getattr(self, "_protagonist_context_probe", False)):
                    if board_scan is not None:
                        board_scan.reason = "detail_foreground"
                    logger.warning("[商店界面] 角色详情遮挡，未发送商店操作")
                    return False
                if not detail_close_sent:
                    if not self._dismiss_shop_character_detail(frame, deadline):
                        logger.warning("[商店界面] 无法确认角色详情关闭，保留当前页面和交易记录")
                        return False
                    detail_close_sent = True
                self.operator.sleep(.3)
                continue
            prior_page, previous_page = previous_page, observed
            if prior_page is not None:
                self._accept_runtime_node_departure(prior_page, observed)
            if phase != "preparation":
                clean_after_detail = 0
                self._shop_visibility_revision += 1
                if (transaction_observation or getattr(self, "_startup_tea_context_probe", False)
                        or getattr(self, "_protagonist_context_probe", False)):
                    return False  # 此调用方只可观察当前商店交易。
                # 所有入口共享弹窗优先级，底层 FOLD/战斗按钮不再授权切换。
                if overlay_deadline is None:
                    overlay_deadline = self._overlay_deadline(observed, deadline)
                if time.monotonic() >= overlay_deadline:
                    break
                confirmed = opposite_frames = 0
                stable = previous_overlay is not None and self._same_runtime_page(previous_overlay, observed)
                previous_overlay = observed
                if phase in {"terminal", "combat", "settlement", "main_menu"}:
                    break
                if not stable:
                    self.operator.sleep(0.3)
                    continue
                if active_investment_receipt(self) is not None:
                    with self._page_navigation_scope(overlay_deadline):
                        run_investment(self, overlay_deadline)
                elif phase in {"equipment_choice", "selection_event", "shop_probability"}:
                    key = (phase, payload if phase == "selection_event" else None)
                    if key in handled_overlays or (phase == "shop_probability" and probability_close_sent):
                        break
                    handled_overlays.add(key)
                    probability_close_sent |= phase == "shop_probability"
                    if not self._handle_page_overlay(observed, overlay_deadline):
                        break
                elif phase == "advance" and payload[0] == "点击空白处关闭":
                    key = (phase, payload[0])
                    if key in handled_overlays:
                        break
                    handled_overlays.add(key)
                    with self._page_navigation_scope(overlay_deadline):
                        self.handle_click_blank(None)
                elif phase == "node" and payload == CWIMG.SELECT_INVEST_STRATEGY:
                    if handled_investment:
                        break
                    handled_investment = True
                    with self._page_navigation_scope(overlay_deadline):
                        if self._runtime_node_pending == payload:
                            self._confirm_invest_strategy(overlay_deadline)
                        else:
                            self.handle_invest_strategy(None)
                else:
                    break  # 未知弹窗/其他节点交由页面恢复，不发送底层输入。
                previous_page = previous_overlay = None
                continue  # 操作后不能复用任何底层页面确认结果。
            previous_overlay = None
            overlay_deadline = None
            if detail_close_sent and clean_after_detail < 2:
                clean_after_detail = clean_after_detail + 1 if (
                    prior_page is not None and self._same_runtime_page(prior_page, observed)) else 1
                if clean_after_detail < 2:
                    self.operator.sleep(.3)
                    continue
            fold = payload
            state = fold is not None
            close_receipt = self._shop_close_receipt
            # 上个调用的收店仍在确认时，先确认收起，再接受展店请求。
            target = opened and close_receipt is None
            if state is target:
                if (board_scan is not None and not target
                        and any(self._locate_page_template(template, frame) is not None
                                for template in (CWIMG.EQUIP, CWIMG.SYNTHESIS))):
                    board_scan.reason = "detail_foreground"
                    return False
                opposite_frames = 0
                confirmed += 1
                if confirmed >= 2:
                    self._confirm_shop_state(target)
                    if target is opened:
                        if board_scan is not None and not opened:
                            board_scan.confirmed_frames = (preceding_frame, frame)
                        if natural_shop is not None:
                            self._observe_collection_evidence(collect_natural_shop_before_close, self, demo,
                                                              *natural_shop)
                        return True
                    confirmed = 0
            else:
                confirmed = 0
                opposite_frames += 1
                if opened:
                    may_toggle = target and not acted
                else:
                    # 连续两帧仍见收起按钮，且留足动画时间，才可重试同一次收店。
                    may_toggle = close_receipt is None or (
                        close_receipt.attempts < self.SHOP_CLOSE_ATTEMPTS and opposite_frames >= 2
                        and time.monotonic() - close_receipt.sent_at >= 2.0)
                if may_toggle:
                    self._check_stop()
                    if time.monotonic() >= deadline:
                        break
                    if opened:
                        expand = self._shop_expand_point(frame)
                        if expand is None:
                            self.operator.sleep(.3)
                            continue
                        if time.monotonic() >= deadline:
                            break
                    if collecting:
                        capture_context = collection_shop_context(self, demo)
                        key = capture_context[1:]
                        if opened:
                            demo.collection_shop_close_sample_key = key
                        elif (all(key) and not transaction_observation and close_receipt is None
                              and self._startup_collection_open_revision != self._shop_visibility_revision
                              and demo.collection_shop_close_sample_key != key
                              and demo.collection_shop_page != capture_context
                              and not (self._shopping_active or self._purchase_pending_names
                                       or getattr(self, "_fullscreen_independent_inventory", False))):
                            demo.collection_shop_close_sample_key = key
                            natural_shop = frame, capture_context
                    acted = True
                    opposite_frames = 0
                    previous_page = None
                    self._shop_visibility_revision += 1
                    if opened:
                        if collecting and transaction_observation and not self._session_context_tracking:
                            self._startup_collection_open_revision = self._shop_visibility_revision
                        clicked = self.operator.click_point(*expand,
                            after_sleep=0.5, tag="准备阶段：展开商店")
                    else:
                        attempts = 1 if close_receipt is None else close_receipt.attempts + 1
                        # 返回失败或中断时，输入仍可能已经发出。
                        self._shop_close_receipt = _ShopCloseReceipt(attempts, time.monotonic())
                        self._coin_shop_open = self._last_coins_read = None
                        logger.info(f"[商店界面] 收起尝试={attempts}/{self.SHOP_CLOSE_ATTEMPTS}")
                        clicked = self.operator.click_box(fold, after_sleep=0.5)
                    if not clicked:
                        break
                    if not opened and close_receipt is None:
                        read_deadline = self._page_navigation_limit(self.SHOP_STATE_TIMEOUT, caller_deadline)
            self.operator.sleep(0.3)
        logger.warning(f"[商店界面] 未确认{'展开' if opened else '收起'}，已发送切换={acted}")
        self._record_observation_issue("shop_state_unconfirmed",
            f"目标={'展开' if opened else '收起'} 已发送切换={acted} 连续确认帧={confirmed}")
        return False

    def _active_crystal_handoff(self):
        handoff = getattr(self, "_crystal_board_handoff", None)
        if handoff is None or handoff.cycle != self._cycle_number:
            return None
        age_limit = self.SHOP_STATE_TIMEOUT if handoff.fold is None else self.CRYSTAL_FOLD_HANDOFF_SECONDS
        return handoff if 0 <= time.monotonic() - handoff.confirmed_at <= age_limit else None

    def _capture_crystal_preclose_frame(self):
        frame = self._capture_page_frame()
        self._crystal_preclose_capture = frame, time.monotonic()
        return frame

    @staticmethod
    def _same_crystal_fold(first, second):
        return (first is not None and second is not None
                and (first.left, first.top, first.width, first.height)
                == (second.left, second.top, second.width, second.height))

    def _reconfirm_crystal_fold(self, frame, handoff):
        if (handoff.cycle != self._cycle_number or handoff.fold is None or frame is handoff.frame
                or not 0 <= time.monotonic() - handoff.confirmed_at <= self.CRYSTAL_FOLD_HANDOFF_SECONDS
                or self._shop_close_receipt is not None or self._pending_move is not None
                or self._runtime_node_pending is not None or self._selection_event_pending is not None
                or self._season_event_receipt is not None or self._equipment_choice_pending is not None):
            return None
        if frame.mode != handoff.frame.mode or frame.size != handoff.frame.size:
            return None
        fold = self._locate_page_template(CWIMG.FOLD, frame)
        if (self._same_crystal_fold(handoff.fold, fold) and not shop_character_detail_present(frame)
                and frame.tobytes() == handoff.frame.tobytes()):
            # 核对整个新视口。只要像素有变化，当前帧就交由完整的前景分类器判断。
            logger.debug("[水晶] 新帧的完整画面及折叠位置与战后确认一致")
            return fold
        return None

    def _confirm_crystal_shop_closed(self):
        handoff = self._active_crystal_handoff()
        self._crystal_board_handoff = None
        if handoff is not None:
            if handoff.fold is not None:
                return self._set_shop_open(False, crystal_handoff=handoff)
            deadline = min(handoff.confirmed_at + self.SHOP_STATE_TIMEOUT,
                           self._page_navigation_limit(self.SHOP_STATE_TIMEOUT))
            if time.monotonic() < deadline:
                frame = self._capture_page_frame()
                if (frame is not None and frame is not handoff.frame and self._shop_expand_point(frame) is not None
                        and not shop_character_detail_present(frame)
                        and self._observe_page_frame(frame, full_navigation=False) == ("preparation", None)
                        and time.monotonic() < deadline):
                    self._experience_input_revision += 1
                    self._confirm_shop_state(False)
                    logger.debug("[水晶] 沿用关卡切换收店证据，新帧再次确认关闭")
                    return True
        return self._set_shop_open(False)

    def harvest_crystals(self):
        if self._preparation_rewards_collected:
            return
        # 战后页面可能仍被商店遮住掉落物。
        with self._timed("crystal_shop_confirmation"):
            shop_closed = self._confirm_crystal_shop_closed()
        if not shop_closed:
            self._fail_battle("crystals_shop_not_closed")
        # 水晶奖励沿用同页批量采购的复核节奏，允许批次内暂时多买。
        # 保留既有身份、星级和读取时效，交给原有购后局部复核/常规扫描更新，
        # 不因未知奖励清空全场记录，也不增加领取专用的全场复核。
        logger.info("收集水晶")
        if self.operator.type == "Local":
            for points in ((0.68, 0.20, 0.82, 0.18), (0.68, 0.25, 0.82, 0.25),
                           (0.68, 0.30, 0.83, 0.30), (0.68, 0.35, 0.84, 0.35),
                           (0.68, 0.40, 0.83, 0.40)):
                if not self._safe_drag_to(*points, trace=False):
                    self._fail_battle("crystal_input_failed")
                self.operator.sleep(0.3)
        else:
            # 浏览器不支持滑动，拖动可能无法正确触发收集
            for x in range(66, 85, 2):
                for y in range(20, 41, 5):
                    self._check_stop()
                    if not self.operator.click_point(x / 100, y / 100, trace=False):
                        self._fail_battle("crystal_input_failed")

        # 事件识别可能需要页面恢复，因此先提交领取状态。
        self._preparation_rewards_collected = True
        self._bench_dirty = True
        self._invalidate_equipment_resources("preparation_rewards_collected")
        self.detect_silver_wolf_lv999()  # 也许开出银狼了

    @property
    def in_hand_unknown_count(self):
        return sum(obs.state == SlotState.UNKNOWN for obs in self._observations["in_hand"])

    def _read_full_bench_recovery(self):
        """故障分支专用；相同提示和队列数量必须在两张新截图中稳定。"""
        first = observe_full_bench(self._capture_page_frame())
        self.operator.sleep(0.2)
        self._check_stop()
        second = observe_full_bench(self._capture_page_frame())
        if (first.known and second.known
                and (first.full, first.queued) == (second.full, second.queued)):
            return second
        return FullBenchObservation(False)

    # Yukki：先排清满员队列，再恢复场上识别与普通整备。
    def _recover_full_bench_failure(self, error, deadline):
        """返回 None 沿用旧恢复；True 为已恢复；False 为仍有缺口。"""
        pending = getattr(self, "_bench_full_failure_pending", False)
        pressure = self._read_full_bench_recovery()
        logger.info(f"[满员检查] 原失败={error}，证据稳定={pressure.known}，"
                    f"提示={pressure.full}，匹配={pressure.score:.3f}，"
                    f"溢出={pressure.queued}，续接={pending}")
        if not pressure.known or not pressure.full and not pending:
            return False if pending else None
        if (self._pending_move is not None
                or self._purchase_pending_names or self._selection_event_pending is not None):
            logger.warning("[满员恢复] 尚有未确认输入，保留角色和原动作等待复核")
            return False
        self._bench_full_failure_pending = True
        self._bench_full = True
        logger.info(f"[满员恢复] 原失败={error}，已确认备战席已满提示，溢出={pressure.queued}")
        if not self._set_shop_open(False, deadline=deadline):
            logger.warning("[满员恢复] 备战席可见页面未确认，暂停出售")
            return False
        if self._bench_dirty or any(observation_identity(o) is None
                                   for o in self._observations["in_hand"]):
            self.get_in_hand_area(True, collect_supply=False)
        # 溢出卡遮挡后台时，不把重新扫描场上当作出售入口条件。
        # 这里只卖静态保护名单之外的备战席角色；每次输入前仍重读源槽。
        # 补位造成的场上变化先标脏，提示消失后统一扫描，不用于中途选牌。
        sold = 0
        for _ in range(18):
            self._check_stop()
            if not pressure.known or time.monotonic() >= deadline:
                logger.warning("[满员恢复] 提示尚未稳定或恢复额度结束，保留进展等待后续恢复")
                return False
            if pressure.known and not pressure.full and pressure.queued == 0:
                logger.info("[满员恢复] 提示已消失且溢出已清空，开始统一扫描场上与库存")
                self.get_in_hand_area(True, collect_supply=False)
                before_field = self._read_full_bench_recovery()
                if not before_field.known or before_field.full or before_field.queued != 0:
                    self._bench_dirty = True
                    logger.warning("[满员恢复] 库存复核期间提示或队列发生变化，暂缓场上扫描")
                    return False
                self.refresh_character(equip=False, recover_layout=True)
                if not self._layout_valid:
                    logger.warning("[满员恢复] 清理后场上布局尚未确认，暂停返回原流程")
                    return False
                self._population_read_key = None
                self.update_max_team_size()
                final_pressure = self._read_full_bench_recovery()
                if not final_pressure.known or final_pressure.full or final_pressure.queued != 0:
                    self._bench_dirty = True
                    logger.warning("[满员恢复] 统一复核期间提示或队列发生变化，保留恢复状态")
                    return False
                complete = (not self._bench_dirty and self._sale_transition_blocker() is None
                    and all(observation_identity(o) is not None
                            for o in self._observations["in_hand"]))
                if not complete:
                    return False
                self._bench_full_failure_pending = False
                self._bench_full = not self._has_confirmed_bench_space()
                logger.info("[满员恢复] 提示已消失、溢出队列已清空、库存已复核，返回原准备流程")
                self._record_checkpoint(phase="preparation", pending_actions=[])
                return True
            if not pressure.full:
                logger.info("[满员恢复] 提示已退但队列尚未清空，等待补位，不追加出售")
                return False
            if not self._opening_action_allowed("sell"):
                logger.warning("[满员恢复] 当前攻略尚未允许出售，不改变原有开局限制")
                return False
            candidates = self._full_bench_sell_candidates()
            if not candidates:
                logger.warning("[满员恢复] 无安全余牌可卖，保留主C、职责、攻略材料及过渡角色；"
                               "不强制刷新或绕过攻略购买经验")
                return False
            index, _ = candidates[0]
            # 常规回合的溢出清理结清本轮采购。终局仍须按腾位和售款重新判断。
            if not self._confirmed_final_shop_round():
                if not self._preparation_shopping_complete and self._preparation_round is None:
                    self._shopping_closed_during_unknown_overflow = True
                self._preparation_shopping_complete = True
                self._record_preparation_shopping_closed()
            self._record_checkpoint(phase="preparation", pending_actions=[f"满员恢复出售槽位{index}"])
            before_pressure = pressure
            self._bench_full_sale_receipt = {"index": index, "queued": pressure.queued,
                                            "bench_only": True, "deadline": deadline}
            try:
                sale = self._sell_character_batch(candidates[:1])
            finally:
                self._bench_full_sale_receipt = None
            if sale.attempted == 0 and sale.reason in (
                    "source_changed", "full_bench_queue_changed", "full_bench_warning_cleared"):
                logger.info("[满员恢复] 出售前提示、队列或源槽位已变化，按新观测重判，不发送旧计划")
                pressure = self._read_full_bench_recovery()
                continue
            if sale.result != ActionResult.CONFIRMED or sale.confirmed != 1:
                logger.warning(f"[满员恢复] 出售尚未确认，停止追加输入：{sale.reason}")
                return False
            sold += 1
            self._field_observed_at = self._backend_layout_observed_at = None
            self._population_current = self._population_read_key = None
            self._layout_valid = self._backend_identity_confirmed = False
            self._dirty_slots.update((area, i) for area in ("on_field", "off_field")
                                     for i in range(len(self._observations[area])))
            for settle_attempt in range(4):
                self.operator.sleep(0.5)
                self._check_stop()
                pressure = self._read_full_bench_recovery()
                if (pressure.known and (not pressure.full and pressure.queued == 0
                        or type(pressure.queued) is int and 0 < pressure.queued < before_pressure.queued)):
                    break
                if time.monotonic() >= deadline:
                    return False
            else:
                logger.warning("[满员恢复] 出售已确认，补位或提示退场尚未确认，停止追加输入")
                return False
            logger.info(f"[满员恢复] 本轮已确认出售={sold}，提示={pressure.full}，"
                        f"剩余溢出={pressure.queued}；提示消失前暂缓场上扫描")
        logger.warning("[满员恢复] 达到本轮出售上限，未将满员状态标记为恢复")
        return False

    def _full_bench_sell_candidates(self):
        """失败清理专用：不依赖场上几何，只选所有保护名单外的角色。"""
        if not getattr(self, "_bench_full_failure_pending", False):
            return []
        config = self.formation_config
        if config is None:
            return self._sell_candidates()  # 旧攻略继续要求原有场上证据。
        protected = set(self.strategy_characters) | set(config.purchase_targets) | set(config.root_positions)
        collection = collection_preparation(self)
        if collection is not None:
            protected.update(collection.protected_roles)
        protected.add(self.main_c)
        protected.update(config.protect_until_fielded)
        protected.update(config.protect_until_fielded.values())
        requirements = list(config.role_requirements.values())
        for stage in config.stages:
            protected.update(stage.on_field + stage.off_field + stage.requires_fielded
                             + stage.requires_available + stage.priority)
            protected.update(stage.requires_stars)
            protected.update(stage.position_fallbacks)
            requirements.extend(stage.role_requirements.values())
        for providers in config.roles.values():
            protected.update(provider.name for provider in providers)
        for requirement in requirements:
            protected.update(requirement.candidates + requirement.interim_candidates)
        for group in config.assignment_groups.values():
            protected.update(candidate.name for candidate in group.candidates)
            protected.update(group.replace_from)
        for rule in config.position_rules:
            protected.add(rule.name)
            protected.update(rule.requires_assignment.values())
        traits = set(config.preserve_traits)
        if config.upgrade_gate is not None:
            protected.update(config.upgrade_gate.fielded)
            protected.update(config.upgrade_gate.prices)
            traits.update(config.upgrade_gate.traits)
        protected.update(name for name, tags in config.traits.items() if traits.intersection(tags))
        # 保留场上当前及待确认的历史身份，不用旧星级证明某份攻略材料多余。
        for area in ("on_field", "off_field"):
            protected.update(char.name for char in getattr(self, area + "_character") if char is not None)
            protected.update(obs.character.name for obs in self._observations[area] if obs.character is not None)
        return [(obs.slot_index, obs.character) for obs in self._observations["in_hand"]
                if self._sale_usable_observation(obs) and obs.character.name not in protected]

    def _has_confirmed_bench_space(self):
        return any(obs.state == SlotState.EMPTY and observation_identity(obs) is not None
                   for obs in self._observations["in_hand"])

    def _sale_usable_observation(self, obs):
        char = obs.character
        return (obs.state == SlotState.KNOWN and char is not None
                and obs.evidence not in UNRELIABLE_EVIDENCE
                and not char.is_locked and not char.is_npc and not getattr(char, "is_hidden", False)
                and self._lookup_known_character(char.name) is not None)

    def _sale_requirement_goals(self):
        goals = self._purchase_goals()
        collection = collection_preparation(self)
        if collection is not None:
            for name in collection.protected_roles:
                goals.setdefault(name, None)
        config = self.formation_config
        if config is not None:
            stage = self._formation_stage()
            for name in role_protected_names(config, stage, self._observations):
                goals[name] = None
            for stage in config.stages:
                for name in stage.on_field + stage.off_field + stage.requires_fielded + stage.requires_available:
                    goals.setdefault(name, None)
            if config.upgrade_gate is not None:
                for name, stars in config.upgrade_gate.fielded.items():
                    goals[name] = max(goals.get(name) or 0, stars)
                for name, price in config.upgrade_gate.prices.items():
                    observed = self._observed_prices.get(name)
                    if type(observed) is not int or observed < price:
                        goals[name] = None
            fielded = {obs.character.name for area in ("on_field", "off_field")
                       for obs in self._observations[area] if self._sale_usable_observation(obs)}
            for protected, successor in config.protect_until_fielded.items():
                if protected not in fielded and successor not in fielded:
                    goals.setdefault(protected, None)
        return goals

    def _sale_interim_reserve(self, goals):
        """仅保留可靠开局或前台仍需要的备战区角色。"""
        areas = ("on_field", "off_field")
        fielded = {obs.character.name for area in areas for obs in self._observations[area]
                   if self._sale_usable_observation(obs)}
        occupied = sum(obs.state not in (SlotState.EMPTY, SlotState.LOCKED)
                       or observation_identity(obs) is None
                       for area in areas for obs in self._observations[area])
        remaining = max(0, self.max_team_size - occupied) if type(self.max_team_size) is int else 0
        openings = {area: sum(obs.state == SlotState.EMPTY and obs.evidence not in UNRELIABLE_EVIDENCE
                              for obs in self._observations[area]) for area in areas}
        hand = sorted((obs for obs in self._observations["in_hand"]
                       if self._sale_usable_observation(obs)),
                      key=lambda obs: (obs.character.name not in goals, -(obs.stars or 0), obs.slot_index))
        stage = self._formation_stage()

        def fits(obs, area):
            if stage is not None:
                return area in _placement_areas(self.formation_config, stage, obs)
            position = obs.character.position
            return position in (Positioning.OnOffField,
                                Positioning.OnField if area == "on_field" else Positioning.OffField)

        reserved = set()
        has_front = any(self._sale_usable_observation(obs) for obs in self._observations["on_field"])
        if not has_front:
            front = next((obs for obs in hand if obs.character.name not in fielded and fits(obs, "on_field")), None)
            if front is not None:
                reserved.add(front.slot_index)
                fielded.add(front.character.name)
                has_front = True
                remaining = max(0, remaining - 1)
                openings["on_field"] = max(0, openings["on_field"] - 1)
        if has_front:
            for obs in hand:
                if remaining <= 0:
                    break
                if obs.slot_index in reserved or obs.character.name in fielded:
                    continue
                area = next((area for area in areas if openings[area] and fits(obs, area)), None)
                if area is not None:
                    reserved.add(obs.slot_index)
                    fielded.add(obs.character.name)
                    openings[area] -= 1
                    remaining -= 1
        return reserved

    def _sell_candidates(self):
        goals = self._sale_requirement_goals()
        interim = self._sale_interim_reserve(goals)
        protect_interim = self._sale_transition_blocker() is not None
        # 在场上或备战区保留一个实际完成的实例。
        # 按名称整体保护会永久保留所有多余副本；
        # 但未绑定实例便取消保护，又可能卖掉已经完成的那个实例。
        retained = {}
        for name, goal in goals.items():
            if type(goal) is not int or name in self._purchase_pending_names:
                continue
            matches = [(area, o) for area in self._observations for o in self._observations[area]
                       if self._sale_usable_observation(o) and o.character.name == name]
            if any(o.stars is None for _, o in matches):
                continue
            complete = [(area, o) for area, o in matches if type(o.stars) is int and o.stars >= goal]
            if complete:
                area, best = max(complete, key=lambda pair: (pair[1].stars,
                    pair[0] != "in_hand", -pair[1].slot_index))
                retained[name] = (area, best.slot_index)
        collection = collection_preparation(self)
        retained_for_collection = collection.retain_bench(self) if collection is not None else ()
        candidates = []
        for obs in self._observations["in_hand"]:
            char = obs.character
            if not self._sale_usable_observation(obs) or obs.slot_index in interim:
                continue
            if char.name in retained_for_collection:
                continue
            if protect_interim and char.name not in goals:
                continue
            if self.main_c == char.name and not self.main_c_first_fielded_confirmed:
                continue
            if char.name in goals:
                goal = goals[char.name]
                if goal is None or char.name not in retained or retained[char.name] == ("in_hand", obs.slot_index):
                    continue
                if any(o.state == SlotState.UNKNOWN and
                       (o.character or getattr(self, area + "_character")[i]) is not None and
                       (o.character or getattr(self, area + "_character")[i]).name == char.name
                       for area in self._observations for i, o in enumerate(self._observations[area])):
                    continue
            candidates.append((obs.slot_index, char))
        return candidates

    def _sale_transition_blocker(self):
        """场上情况不确定，不能证明临时备战区角色已多余。"""
        if not self._layout_valid:
            return "layout_unconfirmed"
        if self._pending_move is not None or self._placement_pending:
            return "placement_pending"
        if any(area != "in_hand" for area, _ in self._dirty_slots):
            return "field_dirty"
        field = [obs for area in ("on_field", "off_field") for obs in self._observations[area]]
        if any(observation_identity(obs) is None for obs in field):
            return "field_unknown"
        capacity, current = self.max_team_size, self._population_current
        # 人口 OCR 缺失不能冻结多余备战区角色清理；
        # 已确认的场上身份与临时预留仍会保护占位角色。
        if type(capacity) is not int or type(current) is not int:
            return None
        if not 1 <= capacity <= len(field) or not 0 <= current <= capacity:
            return "population_conflict"
        # 锁定 NPC 虽不能移动或出售，仍占用游戏人口。
        # 不能用可出售资格来统计场上人数。
        known = sum(obs.state == SlotState.KNOWN for obs in field)
        if known != current:
            return "population_conflict"
        return None

    def _needs_pre_battle_cleanup(self):
        """仅依据缓存证据决策，不重复扫描已干净的备战区。"""
        if (self._preparation_deadline is not None
                and time.monotonic() >= self._preparation_deadline):
            return False
        return bool(self._sell_candidates())

    def _log_sale_transition_blocker(self):
        reason = self._sale_transition_blocker()
        if reason:
            logger.info(f"[过渡牌保护] 场地证据未确认或冲突，保留非攻略角色：{reason}")

    def sell_character(self):
        self._check_stop()
        if self._preparation_budget_spent():
            return SellResult(ActionResult.CONFIRMED, 0, 0, "preparation_budget_finished")
        with self._pause_formation_for_auxiliary():
            return self._sell_character_impl()

    def _sell_character_impl(self):
        """清理可靠的多余备战区角色，不等待备战区满员。"""
        self._check_stop()
        if not self._opening_action_allowed("sell"):
            return SellResult(ActionResult.CONFIRMED, reason=("opening_round_unknown"
                if self._preparation_round is None else "opening_sales_locked"))
        self._log_sale_transition_blocker()
        has_space = self._has_confirmed_bench_space()
        if has_space:
            self._bench_full = False
        candidates = self._sell_candidates()
        if not candidates:
            if has_space:
                return SellResult(ActionResult.CONFIRMED, reason="space_confirmed")
            if self.in_hand_unknown_count and not self._bench_full:
                return SellResult(ActionResult.INDETERMINATE, reason="unknown_occupancy")
            return SellResult(ActionResult.INDETERMINATE, reason="no_safe_candidates")
        return self._sell_character_batch(candidates)

    def _handle_sell_character(self, force=False):
        # 为调用方保留 force，但它不能绕过角色保护。
        self._check_stop()
        if not self._opening_action_allowed("sell"):
            return SellResult(ActionResult.CONFIRMED, reason=("opening_round_unknown"
                if self._preparation_round is None else "opening_sales_locked"))
        self._log_sale_transition_blocker()
        return self._sell_character_batch(self._sell_candidates())

    def _sell_character_batch(self, candidates):
        """入口检查仅消耗一次；每次尝试出售后重新规划。"""
        if self._pending_move is not None:
            return SellResult(ActionResult.CONFIRMED, reason="pending_move_unresolved")
        attempted = confirmed = 0
        receipt = getattr(self, "_bench_full_sale_receipt", None)
        read_candidates = (self._full_bench_sell_candidates
            if receipt is not None and receipt.get("bench_only")
            and getattr(self, "_bench_full_failure_pending", False) else self._sell_candidates)
        sale_context = (getattr(self, "_preparation_id", None), self._confirmed_battle_count)
        previous_context, withheld_names = getattr(self, "_unconfirmed_sale_names", (None, set()))
        if previous_context != sale_context:
            withheld_names = set()
        self._unconfirmed_sale_names = sale_context, withheld_names

        def candidate_reader():
            return [candidate for candidate in read_candidates() if candidate[1].name not in withheld_names]

        candidates = [candidate for candidate in candidates if candidate[1].name not in withheld_names]
        deadline = time.monotonic() + 30
        if self._preparation_deadline is not None:
            deadline = min(deadline, self._preparation_deadline)
        if receipt is not None and receipt.get("bench_only") and "deadline" in receipt:
            deadline = min(deadline, receipt["deadline"])

        def finish_timed_batch():
            # 预算检查发生在拖拽之间；已确认出售保持确认状态，
            # 即使另一多余角色须等到下批次才能处理。
            if attempted == confirmed:
                logger.info(f"[余牌清理] 本批已确认出售={confirmed}，剩余余牌留待后续清理")
                return SellResult(ActionResult.CONFIRMED, attempted, confirmed,
                                  "cleanup_deferred_time_budget")
            return SellResult(ActionResult.INDETERMINATE, attempted, confirmed, "time_budget")

        for _ in range(9):
            self._check_stop()
            if time.monotonic() >= deadline:
                return finish_timed_batch()
            if not candidates:
                has_space = self._has_confirmed_bench_space()
                if has_space:
                    self._bench_full = False
                result = ActionResult.CONFIRMED if confirmed or has_space else ActionResult.INDETERMINATE
                return SellResult(result, attempted, confirmed,
                                  "cleanup_complete" if confirmed else "no_safe_candidates")
            index, char = candidates[0]
            # 拖拽前重新观测，不能信任偏移或溢出槽位。
            obs = self._observe_slot("in_hand", index, count_stars=True)
            self._set_observation("in_hand", obs)
            if (not self._sale_usable_observation(obs) or obs.character.name != char.name
                    or (index, char) not in candidate_reader()):
                return SellResult(ActionResult.INDETERMINATE, attempted, confirmed, "source_changed")
            before_coins = self.get_coins()
            before_reading = self._last_coin_observation
            if time.monotonic() >= deadline:
                return finish_timed_batch()
            if receipt is not None and receipt.get("bench_only") and self._bench_full_failure_pending:
                current_pressure = self._read_full_bench_recovery()
                if not current_pressure.known:
                    return SellResult(ActionResult.INDETERMINATE, attempted, confirmed, "full_bench_warning_unknown")
                if not current_pressure.full:
                    return SellResult(ActionResult.CONFIRMED, attempted, confirmed, "full_bench_warning_cleared")
                if current_pressure.queued != receipt["queued"]:
                    return SellResult(ActionResult.INDETERMINATE, attempted, confirmed, "full_bench_queue_changed")
                if time.monotonic() >= deadline:
                    return finish_timed_batch()
            source = self.in_hand_area[index]
            final_sale = self._confirmed_final_shop_round() and self._final_shop_state is not None
            if final_sale:
                self._write_final_shop_state(self._final_shop_state,
                    pending_actions=[f"终局出售确认：{char.name} 备战槽位{index}"])
            attempted += 1
            logger.info(f"尝试出售备战席[{index}] {char.name}")
            bench_was_dirty = self._bench_dirty
            self._bench_dirty = True
            # 拖动或随后读取抛出异常时，游戏可能已经收到了输入。
            withheld_names.add(char.name)
            if not self._safe_drag_to(*source, 0.05, 0.86):
                return SellResult(ActionResult.FAILED, attempted, confirmed, "drag_failed")
            self.operator.sleep(0.5)
            self._check_stop()
            result = self._confirm_sale(index, char, before_coins, before_reading=before_reading)
            if result != ActionResult.CONFIRMED:
                # 只重新观测一次，绝不再次发送不确定的拖拽。
                result = self._confirm_sale(index, char, before_coins, before_reading=before_reading)
                if result != ActionResult.CONFIRMED:
                    return SellResult(result, attempted, confirmed, "sale_not_confirmed")
            withheld_names.discard(char.name)
            confirmed += 1
            self._reconcile_placed()
            if final_sale:
                self._write_final_shop_state(self._final_shop_state, pending_actions=[])
            logger.info(f"已确认出售 {char.name}")
            if getattr(self, "_bench_full_sale_receipt", None) is not None:
                # 失败专用处理链负责等待队列补位和重读库存；普通批量出售不变。
                return SellResult(ActionResult.CONFIRMED, attempted, confirmed, "full_bench_one_sale_confirmed")
            # 原位为空或道具已被双帧确认，后续出售仍逐槽核对来源。
            # 新角色可能来自压缩或合成，继续沿用完整补读。
            after = self._observations["in_hand"][index]
            if after.state in (SlotState.EMPTY, SlotState.ITEM):
                self._bench_dirty = bench_was_dirty
                if after.state == SlotState.EMPTY:
                    self._bench_full = False
            else:
                self.get_in_hand_area(True)
            if self._has_confirmed_bench_space():
                self._bench_full = False
            candidates = candidate_reader()
            if not candidates:
                return SellResult(ActionResult.CONFIRMED, attempted, confirmed, "cleanup_complete")
        return SellResult(ActionResult.INDETERMINATE, attempted, confirmed, "action_budget")

    def _confirmed_frontline(self):
        return [obs.character for obs in self._observations["on_field"]
                if obs.state == SlotState.KNOWN and obs.character is not None
                and not obs.character.is_npc and not obs.character.is_locked and not getattr(obs.character, "is_hidden", False)
                and obs.evidence not in UNRELIABLE_EVIDENCE]

    def _ensure_battle_roster(self):
        if self._preparation_budget_spent():
            self._preparation_optimization_finished = True
            return self._assess_existing_roster().state != Readiness.BLOCKED
        if (self._preparation_deadline is not None
                and time.monotonic() >= self._preparation_deadline):
            return False
        if (self._formation_deadline is not None
                and time.monotonic() >= self._formation_deadline
                and (self._unknown_field_gaps() or any(area in ("on_field", "off_field")
                                                     for area, _ in self._dirty_slots))):
            return False
        if self._confirmed_frontline():
            return self._assess_preparation().state != Readiness.BLOCKED
        logger.warning("[出战检查] 前台没有已确认角色，重新识别并尝试布阵")
        self._check_stop()
        self.refresh_character(equip=False)
        self.update_max_team_size()
        self.place_character()
        return self._assess_preparation().state != Readiness.BLOCKED

    def _fail_battle(self, reason):
        metadata = {"evidence": reason}
        if reason.startswith("result_"):
            # 即使普通未知样本在此前已用完会话配额，
            # 仍保留最后一次实际识别。
            metadata["ocr_attempts"] = list(self._vision.last_battle_attempts)
        sample = self._vision.capture_sample("battle_" + reason, metadata, critical=True)
        phase = "结算" if reason.startswith("result_") else "出战"
        logger.error(f"[{phase}检查] {reason}，交由主流程重新定位恢复；截图={sample}")
        logger.error(f"[诊断保存] {self._vision.last_sample_reason}")
        raise RuntimeError(f"{phase}未确认：{reason}")

    def _report_preflight(self, action="battle"):
        roster = {area: [(i, o.state.value, o.character.name if o.character is not None else None,
                         o.stars, o.evidence, o.revision) for i, o in enumerate(observations)]
                  for area, observations in self._observations.items()}
        checkpoint = self._session_store.checkpoint if self._session_store is not None else None
        logger.info(f"[出战快照] 操作={action} 局标识={checkpoint.run_id if checkpoint else 'untracked'} "
                    f"累计循环={self._cycle_number} 观察版本={self._snapshot_revision} "
                    f"布局版本={self._layout_revision} 人口={self._population_current}/{self.max_team_size} "
                    f"待确认={self._pending_move} 职责={self._role_evaluations()} "
                    f"就绪={self._assess_preparation()} 阵容与备战={roster}")

    def _post_battle_stage(self, allow_preparation=False, *, deadline=None):
        frame = self._capture_page_frame()
        phase, payload = self._observe_page_frame(frame, full_navigation=False)
        if phase == "equipment_choice":
            if not self._handle_equipment_choice(payload,
                    self._page_navigation_limit(self.EVENT_TRANSITION_TIMEOUT, deadline)):
                raise RuntimeError("装备三选一尚未完成，交由有界页面恢复")
            return None  # 输入后由下一次新帧确认，不能复用底层控件。
        if phase == "node":
            return payload
        if phase == "selection_event":
            return IMG.ENSURE2  # 已确认事件标题，交由关卡入口处理。
        if phase == "advance" and payload[0] == "点击空白处关闭":
            return CWIMG.CLICK_BLANK
        if allow_preparation and phase == "preparation":
            return CWIMG.FOLD if payload is not None else CWIMG.PREPARATION_STAGE
        if allow_preparation and phase == "main_menu":
            return CWIMG.START_CURRENCY_WARS
        return None

    def _combat_screen_confirmed(self, frame=None):
        """入战、等待和恢复共用同帧的 Q 或组合战斗控件证据。"""
        if frame is None:
            frame = self._capture_page_frame()
        self._check_stop()
        confirmed = (self._locate_page_template(IMG.Q, frame) is not None
                     or self._vision.read_combat_screen(frame).state == "combat")
        self._check_stop()
        return confirmed

    def _battle_wait_limits(self):
        """同一待确认战斗跨入战、等待和异常恢复共享一个总计时。"""
        clock = getattr(self, "_battle_wait_clock", None)
        if clock is None or clock[0] != self._pending_battle_id:
            clock = self._battle_wait_clock = (self._pending_battle_id, time.monotonic())
        return clock[1], clock[1] + self.BATTLE_MAX_WAIT_SECONDS

    def _wait_battle_entry(self, allow_combat=True):
        # 货币战争可能完全不出现 Q。等待明确的战斗或结果证据，
        # 不能声明 UNKNOWN 帧证明已进入战斗。
        started = time.monotonic()
        deadline = started + (self.BATTLE_TIMEOUT if allow_combat else self.REWARD_TRANSITION_TIMEOUT)
        confirmation_sent = False
        preparation_since = None
        retry_count, retry_page_frames = 0, 0
        last_entry_input = started
        next_stage, next_stage_frames = None, 0
        pending_logged = False
        page = None
        combat_frames = 0
        if allow_combat:
            self._battle_wait_limits()
        # locate_any 按顺序匹配。同帧出现结算控件和残留的 Q 时，优先转交结算。
        targets = [CWIMG.SETTLE, CWIMG.CONTINUE]
        if allow_combat:
            targets.append(IMG.Q)
        while True:
            self._check_stop()
            index, box = self.operator.locate_any(targets, trace=False)
            self._check_stop()
            if box is not None and 0 <= index < len(targets):
                if targets[index] != IMG.Q:
                    self._record_battle_screen(self._vision.read_battle_screen())
                    return index + 1  # 1=结算动画，2=继续挑战
                self._battle_entry_confirmed = bool(self._pending_battle_id)
                self._record_checkpoint(phase="combat", pending_actions=[],
                    confirmed_event="battle_entered:" + self._pending_battle_id
                    if self._pending_battle_id else None)
                return 0  # 已进入战斗
            screen = self._vision.read_battle_screen()
            self._record_battle_screen(screen)
            if screen.state in TERMINAL_STATES:
                return 3
            if screen.state == "result_ready" and screen.continue_point is not None:
                return 2
            if screen.state == "result_animation":
                return 3
            if allow_combat:
                combat_frames = combat_frames + 1 if self._combat_screen_confirmed() else 0
                if combat_frames >= 2:
                    self._battle_entry_confirmed = bool(self._pending_battle_id)
                    self._record_checkpoint(phase="combat", pending_actions=[],
                        confirmed_event="battle_entered:" + self._pending_battle_id
                        if self._pending_battle_id else None)
                    logger.info("[入战识别] 已连续确认战斗控件与角色栏，等待实际结算")
                    return 0
            stage = self._post_battle_stage()
            next_stage_frames = (next_stage_frames + 1 if stage == next_stage else 1) if stage else 0
            next_stage = stage
            if stage is not None and next_stage_frames >= 2:
                logger.info(f"[出战检查] 已连续确认战斗后节点={stage}，转交关卡切换")
                self._finish_result_observation(departed=True)
                return 4
            self._check_stop()
            # 只可重试已正向识别的同一个整备动作。按钮消失不足以确认战斗或结算。
            if time.monotonic() - last_entry_input >= 2 and retry_count < 2:
                retry_frame = self._capture_page_frame()
                retry_page = self._observe_page_frame(retry_frame, full_navigation=False)
                action = self._season_preparation_action(retry_frame) if retry_page[0] == "preparation" else None
                expected = "出战" if allow_combat else "跳过"
                retry_page_frames = retry_page_frames + 1 if action is not None and action.source.strip() == expected else 0
                if retry_page_frames >= 2:
                    self._check_stop()
                    if self._pending_move is not None or self._placement_pending:
                        return -1
                    retry_count += 1
                    retry_page_frames = 0
                    last_entry_input = time.monotonic()
                    if not self._record_checkpoint(phase="battle_entry_pending", pending_actions=[f"{expected}按钮重试{retry_count}/2"]):
                        return -1
                    if not self.operator.click_box(action, after_sleep=.5):
                        return -1
                    logger.info(f"[出战重试] 同一准备按钮仍在，重新定位后点击 {retry_count}/2")
            if time.monotonic() - started >= self.PREPARATION_GRACE_SECONDS:
                late_frame = self._capture_page_frame()
                page, _ = self._observe_page_frame(late_frame, full_navigation=False)
                self._check_stop()
                if page == "preparation":
                    if preparation_since is None:
                        preparation_since = time.monotonic()
                else:
                    preparation_since = None
                if (preparation_since is not None and
                        time.monotonic() - preparation_since >= self.PREPARATION_CONFIRM_SECONDS):
                    logger.error("[入战识别] 出战后仍持续处于准备界面")
                    return -1
                if not pending_logged:
                    pending_logged = True
                    logger.info("[入战识别] 暂未捕获战斗提示，继续等待明确战斗或结算画面")
            if time.monotonic() >= deadline:
                break
            if allow_combat and not confirmation_sent:
                confirmation = self.operator.locate(IMG.ENSURE, trace=False)
                if confirmation is not None:
                    confirmation_sent = True
                    if not self.operator.click_box(confirmation):
                        self._fail_battle("confirmation_click_failed")
                    logger.info("[出战检查] 已点击编队确认，等待战斗界面证据")
            self._check_stop()
            self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
        if allow_combat and self._pending_battle_id and page == "unknown":
            _, limit = self._battle_wait_limits()
            logger.info("[入战识别] 加载超时，保留本次出战并只读等待战斗或结算")
            while time.monotonic() < limit:
                self._check_stop()
                frame = self._capture_page_frame()
                phase, _ = self._observe_page_frame(frame, full_navigation=False)
                if phase == "settlement":
                    return 2
                if phase == "terminal":
                    return 3
                if phase == "combat" and combat_frames:
                    return 0
                combat_frames = int(phase == "combat")
                if phase not in {"unknown", "combat"}:
                    break  # 其他已知页面仍由常规恢复流程处理。
                self.operator.sleep(min(15, max(0, limit - time.monotonic())))
        return -1

    def _wait_battle_result(self, in_combat=False):
        """返回继续按钮框、继续点击点及下一阶段是否就绪。"""
        self._terminal_route_screen = None
        deadline = time.monotonic() + (self.BATTLE_TIMEOUT if in_combat else self.REWARD_TRANSITION_TIMEOUT)
        started, hard_deadline = self._battle_wait_limits() if in_combat else (None, None)
        if in_combat:
            deadline = min(deadline, hard_deadline)
        reward_seen = not in_combat
        accelerated = False
        next_stage, next_stage_frames = None, 0
        # 明确奖励证据出现后，为结算设置独立截止时间。
        while True:
            self._check_stop()
            if in_combat and not reward_seen and time.monotonic() >= hard_deadline:
                break
            frame = self._capture_page_frame()
            button = self._locate_page_template(CWIMG.CONTINUE, frame)
            self._check_stop()
            if button is not None:
                screen = (self._vision.read_battle_screen(frame)
                    if frame is not None else self._vision.read_battle_screen())
                self._record_battle_screen(screen)
                self._finish_result_observation(screen, template=True,
                    context=bool(self._pending_battle_id and self._battle_entry_confirmed)
                        or reward_seen and self._last_battle_outcome in {"success", "failure"})
                return button, None, False
            settlement = self._locate_page_template(CWIMG.SETTLE, frame)
            self._check_stop()
            screen = self._vision.read_battle_screen(frame) if frame is not None else self._vision.read_battle_screen()
            self._record_battle_screen(screen)
            self._check_stop()
            if screen.state in TERMINAL_STATES:
                stable = self._stable_terminal_screen(screen)
                if stable is not None:
                    self._terminal_route_screen = (time.monotonic(), stable)
                    self._record_terminal_screen(stable)
                    return None, None, True
            if screen.state == "result_ready" and screen.continue_point is not None:
                return None, screen.continue_point, False
            if settlement is not None or screen.state == "result_animation":
                if not reward_seen:
                    reward_seen = True
                    deadline = time.monotonic() + self.REWARD_TRANSITION_TIMEOUT
                    logger.info("已识别挑战结算，等待奖励动画结束和继续挑战按钮")
                if (screen.state == "result_animation" and screen.accelerate_point is not None
                        and not accelerated):
                    accelerated = True
                    if not self.operator.click_point(*screen.accelerate_point, after_sleep=0.5,
                                                     tag="结算动画：点击已识别的空白加速提示"):
                        self._fail_battle("result_acceleration_failed")
                next_stage, next_stage_frames = None, 0
            else:
                stage = self._post_battle_stage(allow_preparation=reward_seen)
                next_stage_frames = (next_stage_frames + 1 if stage == next_stage else 1) if stage else 0
                next_stage = stage
                if stage is not None and next_stage_frames >= 2:
                    logger.info(f"[结算检查] 已连续确认下一阶段={stage}，转交关卡切换")
                    self._finish_result_observation(departed=True)
                    return None, None, True
            if time.monotonic() >= deadline:
                if (in_combat and not reward_seen and time.monotonic() < hard_deadline
                        and self._combat_screen_confirmed(frame)):
                    self.operator.sleep(0.5)
                    self._check_stop()
                    if self._combat_screen_confirmed():
                        deadline = min(time.monotonic() + self.BATTLE_TIMEOUT, hard_deadline)
                        logger.info(f"[战斗等待] 连续两帧仍在战斗，继续等待结算；"
                                    f"累计={time.monotonic() - started:.0f}s 总上限={self.BATTLE_MAX_WAIT_SECONDS}s")
                        continue
                break
            self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))
        self._check_stop()
        if reward_seen:
            self._fail_battle("result_timeout")
        return None, None, False

    def _reward_fast_reserve(self, coins):
        """只确认日常采购保留量，不执行经验、刷新或阵容门槛。"""
        level = self.get_level() if self.economy_config is not None else None
        if self.economy_config is not None and level is None:
            return None, None
        searching_main = bool(self.main_c and not self.main_c_first_fielded_confirmed
            and level is not None and level >= self.main_c_search_level)
        if self.economy_config is None:
            # 旧配置的金币门槛限制经验与刷新，不限制当前页买牌。
            return coins, 0
        args = dict(confirmed_battle_count=self._confirmed_battle_count,
            confirmed_battle_lower_bound=getattr(self, "_confirmed_battle_lower_bound", 0),
            recheck_level_lower_bound=getattr(self, "_economy_level_rechecked", False),
            previous_index=self._economy_stage_index, current_level=level)
        baseline = select_economy_stage(self.economy_config, **args)
        confirmed_coins = None
        if any(stage.upgrade_gold is not None and coins >= stage.upgrade_gold
               for stage in self.economy_config.stages[baseline.index + 1:]):
            self.operator.sleep(0.1)
            confirmed_coins = self.get_coins()
            if confirmed_coins != coins:
                return None, None
        selected = select_economy_stage(self.economy_config, coins=coins,
            confirmed_coins=confirmed_coins, **args)
        if selected.index != self._economy_stage_index:
            if not self._record_checkpoint(active_economy_stage_index=selected.index):
                return None, None
            self._economy_stage_index = selected.index
        reserve = (self.main_c_search_min_coins if searching_main else
                   self.economy_config.stages[selected.index].reserve_gold)
        return coins, reserve

    def _mark_reward_transaction_context_change(self, reason):
        self._reward_transaction_epoch = getattr(self, "_reward_transaction_epoch", 0) + 1
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        if ledger.get("pending") is not None:
            ledger["pending"]["context_change"] = reason

    def _reward_fast_transaction_context_valid(self, pending):
        evidence = pending["evidence"]
        return (evidence.page_key == (self._cycle_number, self._preparation_round)
            and evidence.preparation_id == getattr(self, "_preparation_id", None)
            and evidence.context_epoch == getattr(self, "_reward_transaction_epoch", 0)
            and evidence.layout_revision == self._layout_revision
            and self._pending_move is None and not self._placement_pending
            and not self._form_change_pending and not self._runtime_node_pending
            and self._selection_event_pending is None and self._equipment_choice_pending is None)

    def _reward_fast_capture_pending(self, card, coins, offer, was_pending, ledger):
        complete = (self._layout_valid and self._backend_identity_ready()
            and not self._bench_dirty and not self._dirty_slots
            and all(not self._slot_needs_scan(area, index)
                for area, slots in self._observations.items() for index in range(len(slots))))
        copies = self._held_purchase_copies(card.character.name) if complete else None
        evidence = RewardPurchaseEvidence(
            getattr(self, "_preparation_id", None), ledger["key"], str(uuid.uuid4()),
            card.slot_index, card.character.name, card.price, card.price_evidence, coins,
            getattr(self, "_last_coin_observation", None), copies,
            tuple((item.slot_index, item.character.name, item.price) for item in offer.cards),
            frozenset(ledger["attempted"] | {(card.slot_index, card.character.name)}), self._layout_revision,
            getattr(self, "_reward_transaction_epoch", 0))
        return dict(evidence=evidence, card=card, offer=offer, was_pending=was_pending,
            baseline=(self._layout_revision,
                {area: tuple(slots) for area, slots in self._observations.items()}),
            quick_recheck_used=False, inventory_recheck_used=False,
            recovery_required=False, rebuild_receipt_used=False, resolution="pending")

    def _reward_fast_inventory_receipt(self, pending, offer, coins):
        """只允许一次有界的实际库存读取。看到当前阵容并不能证明旧交易成交。"""
        evidence = pending["evidence"]
        pending["inventory_recheck_used"] = True  # 在任何 I/O 或失败发生前先消耗额度。
        if not self._reward_fast_transaction_context_valid(pending):
            pending["resolution"] = "context_changed"
            return ActionResult.INDETERMINATE
        name = evidence.name
        other_pending = set(self._purchase_pending_names) - {name}
        self._purchase_scan_baseline = pending["baseline"]
        try:
            checked = self._recheck_purchased_characters({name},
                allow_verified_absent={name} if evidence.before_copies == 0 else ())
        finally:
            self._purchase_scan_baseline = None
            self._purchase_pending_names.update(other_pending)
        actual = self._held_purchase_copies(name) if checked and not self._bench_dirty else None
        pending["inventory_copies"] = actual
        trusted = (self._reward_fast_transaction_context_valid(pending)
            and reliable_balance(evidence.before_reading, evidence.before_coins)
            and reliable_balance(getattr(self, "_last_coin_observation", None), coins)
            and type(evidence.before_copies) is int and type(actual) is int)
        reliable_page = (offer.state in (ShopState.READY, ShopState.EMPTY)
            and not offer.reason.startswith("partial"))
        current = set(shop_positions(offer))
        before = {(slot, name) for slot, name, _ in evidence.shop_signature}
        expected = before - {(evidence.slot_index, evidence.name)}
        page_matches = reliable_page and current in (before, expected)
        replenished = purchase_slot_replenished(evidence.shop_signature,
            shop_signature(offer), evidence.slot_index, evidence.name)
        if trusted:
            delta, spent = actual - evidence.before_copies, evidence.before_coins - coins
            paid = type(evidence.price) is int and evidence.price > 0
            if delta == 1 and (paid and spent == evidence.price
                    and (not reliable_page or page_matches or replenished)
                    or not paid and spent >= 0 and page_matches):
                pending["resolution"] = "inventory_purchase_confirmed"
                return ActionResult.CONFIRMED
            if delta == 0 and spent == 0 and reliable_page and current == before:
                pending["resolution"] = "inventory_no_effect"
                return ActionResult.FAILED
        # _reconcile_purchase_pending 可能清除当前已识别角色的待购标记。旧动作的未决结果仍归本收据。
        self._purchase_pending_names.add(name)
        pending["resolution"] = "inventory_cannot_attribute"
        return ActionResult.INDETERMINATE

    def _reward_fast_pending_receipt(self, pending):
        evidence = pending["evidence"]
        offer, coins = pending["offer"], evidence.before_coins
        if pending["recovery_required"] or not self._reward_fast_transaction_context_valid(pending):
            pending["recovery_required"] = True
            return ActionResult.INDETERMINATE, offer, coins
        confirmation = ActionResult.INDETERMINATE
        if not pending["quick_recheck_used"]:
            pending["quick_recheck_used"] = True
            confirmation, offer, coins = self._reward_fast_purchase_receipt(
                pending["card"], evidence.before_coins, pending["offer"],
                before_reading=evidence.before_reading)
        if confirmation == ActionResult.INDETERMINATE and not pending["inventory_recheck_used"]:
            confirmation = self._reward_fast_inventory_receipt(pending, offer, coins)
            # 库存读取会关闭商店。结清本次动作后才能重新开店，再处理新的自然商店页。
            if confirmation != ActionResult.INDETERMINATE and not self._set_shop_open(True):
                confirmation = ActionResult.INDETERMINATE
            if not self._reward_fast_transaction_context_valid(pending):
                self._purchase_pending_names.add(evidence.name)
                confirmation = ActionResult.INDETERMINATE
        if confirmation == ActionResult.INDETERMINATE:
            pending["recovery_required"] = True
        return confirmation, offer, coins

    def _resume_reward_fast_transaction_after_rebuild(self):
        """外层唯一一次重建最多提供一份新的商店观测收据，不发送输入。"""
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        pending = ledger.get("pending")
        if pending is None:
            return True
        if pending["rebuild_receipt_used"] or not self._reward_fast_transaction_context_valid(pending):
            return False
        pending["rebuild_receipt_used"] = True
        evidence = pending["evidence"]
        if not self._set_shop_open(True, transaction_observation=True):
            return False
        try:
            confirmation, offer, _ = self._reward_fast_purchase_receipt(
                pending["card"], evidence.before_coins, pending["offer"],
                before_reading=evidence.before_reading, allow_event_input=False)
        finally:
            closed = self._set_shop_open(False, transaction_observation=True)
        if confirmation == ActionResult.INDETERMINATE or not closed:
            return False
        name = evidence.name
        if confirmation == ActionResult.CONFIRMED:
            ledger["receipts"][name] = ledger["receipts"].get(name, 0) + 1
            self._confirmed_purchase_names.add(name)
            self._preparation_shop_counts["purchases"] += 1
            self._post_purchase_placement_pending = self._equipment_dirty = True
        elif not pending["was_pending"] and name not in ledger["receipts"]:
            self._purchase_pending_names.discard(name)
        pending["resolution"] = "rebuild_" + confirmation.value
        ledger.setdefault("transactions", []).append(pending)
        ledger["pending"] = None
        return self._record_checkpoint(phase="preparation", pending_actions=[])

    def _reward_fast_purchase_receipt(self, card, before_coins, offer, *, before_reading=None,
                                     allow_event_input=True):
        """普通速战读取商店和余额；形态事件打断时另行核实真实库存。"""
        signature = set(shop_positions(offer))
        expected = signature - {(card.slot_index, card.character.name)}
        last = None
        for attempt in range(2):
            self._check_stop()
            if card.character.name == Characters.SilverWolfLV999.name and not allow_event_input:
                if self.detect_silver_wolf_lv999(observe_only=True):
                    return ActionResult.INDETERMINATE, offer, before_coins
            elif card.character.name == Characters.SilverWolfLV999.name:
                pending = (self._reward_fast_page_ledger or {}).get("pending")
                receipt = self._silver_purchase_event_receipt(card, offer,
                    pending["evidence"].before_copies if pending is not None else None)
                if receipt is not None:
                    return ActionResult.CONFIRMED, *receipt
            after = self._scan_store()
            coins = self._read_coins_after_action(before_coins, card.price, "purchase")
            reliable = (after.state in (ShopState.READY, ShopState.EMPTY)
                        and not after.reason.startswith("partial"))
            current = set(shop_positions(after))
            trusted = (reliable_balance(before_reading, before_coins)
                and reliable_balance(getattr(self, "_last_coin_observation", None), coins))
            if not trusted or type(coins) is not int or coins < 0 or coins > before_coins:
                last = None
            elif (after.state == ShopState.FULL and coins == before_coins
                    and type(card.price) is int and card.price > 0):
                return ActionResult.FAILED, after, coins
            elif reliable and current == signature and coins == before_coins:
                # 判定未触发的输入仍需两张价格和身份齐全的商店帧，以及可信的前后余额。OCR 两次读到同一个整数不足以清除未决交易。
                noop = purchase_noop_evidence(card, offer, after, before_coins, coins,
                    before_reading, getattr(self, "_last_coin_observation", None),
                    allow_zero_unpriced=False)
                if noop is not None and last == ("unchanged", noop):
                    return ActionResult.FAILED, after, coins
                last = ("unchanged", noop) if noop is not None else None
            elif reliable and current == expected:
                spent = before_coins - coins
                exact_paid = type(card.price) is int and card.price > 0 and spent == card.price
                if exact_paid or last == ("changed", coins):
                    return ActionResult.CONFIRMED, after, coins
                # 免费、折扣或未知费用需要第二个独立页面/余额证据。
                if card.price is None or spent <= card.price:
                    last = ("changed", coins)
                else:
                    last = None
            else:
                last = None
            if attempt == 0:
                self.operator.sleep(0.3)
        return ActionResult.INDETERMINATE, after, coins

    def _reward_fast_shopping(self):
        """只采购自然商店这一页，真实合成和落位留待下一普通准备期。"""
        self._check_stop()
        key = (self._cycle_number, self._preparation_round)
        ledger = getattr(self, "_reward_fast_page_ledger", None)
        if ledger is not None and ledger.get("pending") is not None and ledger["key"] != key:
            return ShoppingResult(ActionResult.INDETERMINATE,
                reason="reward_fast_transaction_context_changed")
        if ledger is not None and ledger.get("pending") is not None and ledger["pending"]["recovery_required"]:
            return ShoppingResult(ActionResult.INDETERMINATE,
                reason="reward_fast_transaction_recovery_required")
        if ledger is None or ledger["key"] != key:
            ledger = dict(key=key, attempted=set(), receipts={}, demand=None, pending=None,
                          attempted_count=0, completed=False, free_stale_names=set())
            self._reward_fast_page_ledger = ledger
        if ledger["completed"]:
            return self._last_shopping_result
        prior = dict(self._preparation_shop_counts)
        attempted = purchased = 0
        result, reason = ActionResult.CONFIRMED, "reward_fast_natural_page"
        self._shopping_active = True
        try:
            if not self._set_shop_open(True):
                result, reason = ActionResult.INDETERMINATE, "reward_fast_shop_not_open"
            else:
                offer = None
                if ledger["pending"] is not None:
                    pending = ledger["pending"]
                    card, was_pending = pending["card"], pending["was_pending"]
                    epoch = getattr(self, "_reward_transaction_epoch", 0)
                    confirmation, offer, _ = self._reward_fast_pending_receipt(pending)
                    if confirmation == ActionResult.INDETERMINATE:
                        result, reason = confirmation, "reward_fast_transaction_recovery_required"
                    else:
                        ledger.setdefault("transactions", []).append(pending)
                        ledger["pending"] = None
                        name = card.character.name
                        if confirmation == ActionResult.CONFIRMED:
                            ledger["receipts"][name] = ledger["receipts"].get(name, 0) + 1
                            self._confirmed_purchase_names.add(name)
                            purchased += 1
                            self._post_purchase_placement_pending = True
                            self._equipment_dirty = True
                        else:
                            # 免费采购可能已合成，而旧商品卡还留在界面上。保留该角色待核状态直到常规脏区扫描。
                            # 此时无需强求看到可能已消失的独立副本。
                            if card.price in (None, 0) and offer.state != ShopState.FULL:
                                ledger.setdefault("free_stale_names", set()).add(name)
                            if not was_pending and name not in ledger["receipts"]:
                                self._purchase_pending_names.discard(name)
                        if not self._record_checkpoint(phase="preparation", pending_actions=[]):
                            result, reason = ActionResult.INDETERMINATE, "reward_fast_checkpoint_failed"
                        elif getattr(self, "_reward_transaction_epoch", 0) != epoch:
                            reason = "reward_fast_event_completed"
                if result == ActionResult.CONFIRMED and offer is None:
                    offer = self._read_shopping_offer(None)
                if result != ActionResult.CONFIRMED or reason == "reward_fast_event_completed":
                    pass
                elif offer.state == ShopState.FULL:
                    reason = "reward_fast_bench_full"
                elif (offer.state not in (ShopState.READY, ShopState.EMPTY)
                        or offer.reason.startswith("partial")):
                    result, reason = ActionResult.INDETERMINATE, "reward_fast_shop_unknown"
                else:
                    if ledger["demand"] is None:
                        goals = self._purchase_goals()
                        for name, stars in self._role_purchase_goals().items():
                            goals[name] = max(goals.get(name, 0), stars)
                        ledger["demand"] = reward_fast_cached_demand(goals, self._observations)
                    targets = [card for card in offer.cards
                        if ledger["demand"].get(card.character.name, 0) > ledger["receipts"].get(card.character.name, 0)
                        and card.character.name not in ledger.get("free_stale_names", ())
                        and not card.character.is_locked and not card.character.is_npc and not getattr(card.character, "is_hidden", False)]
                    targets.sort(key=lambda card: (
                        not (card.character.name == self.main_c and not self.main_c_first_fielded_confirmed),
                        -(card.character.priority or 0), card.slot_index))
                    coins = self.get_coins() if targets else None
                    reserve = None
                    if targets and coins is not None:
                        coins, reserve = self._reward_fast_reserve(coins)
                    if targets and (coins is None or reserve is None):
                        result, reason = ActionResult.INDETERMINATE, "reward_fast_economy_unknown"
                    for planned in targets if result == ActionResult.CONFIRMED else ():
                        self._check_stop()
                        name = planned.character.name
                        identity = (planned.slot_index, name)
                        if (identity in ledger["attempted"]
                                or name in ledger.get("free_stale_names", ())
                                or ledger["receipts"].get(name, 0) >= ledger["demand"].get(name, 0)):
                            continue
                        card = next((item for item in offer.cards
                            if (item.slot_index, item.character.name) == identity), None)
                        if card is None:
                            continue
                        # 沿用普通商店的未知价格单次尝试，之后必须读取实际支出。
                        if card.price is not None and not can_afford_purchase(coins, card.price, reserve):
                            continue
                        actions = sum(prior[k] for k in ("attempts", "refreshes", "experiences")) + attempted
                        if actions >= self.shopping_budget["actions"]:
                            reason = "reward_fast_action_budget"
                            break
                        if prior["purchases"] + purchased >= self.shopping_budget["purchases"]:
                            reason = "reward_fast_purchase_budget"
                            break
                        was_pending = name in self._purchase_pending_names
                        pending = self._reward_fast_capture_pending(card, coins, offer, was_pending, ledger)
                        if (name == Characters.SilverWolfLV999.name
                                and (self._purchase_pending_names or purchase_inventory_signature(
                                    card, offer, pending["evidence"].before_copies) is None)):
                            reason = "reward_fast_purchase_baseline_deferred"
                            logger.info(f"[购前暂缓] 奖励速战缺少 {name} 的库存或商店证据，留待普通购物")
                            continue
                        if not (check := self._shop_purchase_input_clear(offer, card, coins)):
                            reason = (check.reason if isinstance(offer, FullscreenShopOffer)
                                      else "reward_fast_shop_not_open")
                            result = ActionResult.INDETERMINATE
                            break
                        if isinstance(offer, FullscreenShopOffer):
                            pending["evidence"] = replace(pending["evidence"],
                                before_reading=self._last_coin_observation)
                        if not self._record_checkpoint(phase="purchase_pending", pending_actions=[
                                f"奖励速战购买复核：{name} 商店槽位{card.slot_index}"]):
                            result, reason = ActionResult.INDETERMINATE, "reward_fast_checkpoint_failed"
                            break
                        ledger["attempted"].add(identity)
                        ledger["attempted_count"] += 1
                        attempted += 1
                        ledger["pending"] = pending
                        self._purchase_pending_names.add(name)
                        self._confirmed_purchase_names.discard(name)
                        self._bench_dirty = True
                        self._invalidate_character_evidence(name, "reward_fast_purchase", level_changed=False)
                        if not self.operator.click_point(*card.target, after_sleep=0.5):
                            result, reason = ActionResult.FAILED, "reward_fast_purchase_click_failed"
                            break
                        self._coin_action_costs.clear()
                        self.operator.move_to(0.5, 0.5)
                        epoch = getattr(self, "_reward_transaction_epoch", 0)
                        confirmation, after, balance = self._reward_fast_purchase_receipt(
                            card, coins, offer, before_reading=ledger["pending"]["evidence"].before_reading)
                        if confirmation == ActionResult.INDETERMINATE:
                            result, reason = confirmation, "reward_fast_purchase_not_confirmed"
                            break
                        ledger["pending"]["resolution"] = "shop_" + confirmation.value
                        ledger.setdefault("transactions", []).append(ledger["pending"])
                        ledger["pending"] = None
                        offer, coins = after, balance
                        if confirmation == ActionResult.FAILED:
                            if card.price in (None, 0) and offer.state != ShopState.FULL:
                                ledger.setdefault("free_stale_names", set()).add(name)
                                logger.info(f"[奖励速战] {name} 免费/未知价画面未变，"
                                            "本页不再点击同名槽，保留库存待下普通准备期复核")
                            if not was_pending and name not in ledger["receipts"]:
                                self._purchase_pending_names.discard(name)
                            if offer.state == ShopState.FULL:
                                reason = "reward_fast_bench_full"
                                break
                            continue
                        ledger["receipts"][name] = ledger["receipts"].get(name, 0) + 1
                        self._confirmed_purchase_names.add(name)
                        purchased += 1
                        self._post_purchase_placement_pending = True
                        self._equipment_dirty = True
                        if not self._record_checkpoint(phase="preparation", pending_actions=[]):
                            result, reason = ActionResult.INDETERMINATE, "reward_fast_checkpoint_failed"
                            break
                        logger.info(f"[奖励速战] 已确认购买 {name}；余额={coins} 保留={reserve}，下轮统一整备")
                        if (name == Characters.SilverWolfLV999.name and
                                (getattr(self, "_reward_transaction_epoch", 0) != epoch or self.detect_silver_wolf_lv999())):
                            break  # 事件后旧页的需求、价格与保留金币均已失效。
        finally:
            self._shopping_active = False
            self._preparation_shop_counts = dict(prior,
                attempts=prior["attempts"] + attempted, purchases=prior["purchases"] + purchased)
            if sys.exc_info()[0] is None and not self._set_shop_open(False):
                result, reason = ActionResult.INDETERMINATE, "reward_fast_shop_not_closed"
        self._last_shopping_result = ShoppingResult(result, attempted, purchased, 0, 0, reason)
        if result == ActionResult.CONFIRMED:
            ledger["completed"] = True
        logger.info(f"[奖励速战] 自然商店结束：{self._last_shopping_result}")
        return self._last_shopping_result

    def _recheck_reward_backend(self):
        """奖励速战后台补读最多两次，同一准备期的恢复和串行交接不续期。"""
        self._check_stop()
        if self._backend_identity_ready():
            return True
        context = self._backend_identity_context()
        state = self._reward_backend_recheck
        if state is None or state["context"] != context:
            state = self._reward_backend_recheck = dict(context=context, attempts=0)
        if state["attempts"] >= self.REWARD_BACKEND_RECHECK_ATTEMPTS:
            logger.warning("[奖励速战后台] 同一准备期补识别额度已用完，保留未确认状态，不重复全读")
            return False
        state["attempts"] += 1  # 所有 I/O 前消费，异常和恢复也不能返还次数。
        logger.info(f"[奖励速战后台] 补识别={state['attempts']}/{self.REWARD_BACKEND_RECHECK_ATTEMPTS}")
        self.refresh_backend_character(equip=False, recover_layout=True)
        return self._backend_identity_ready()

    def battle(self, *, reward_fast=False) -> bool:
        """按实际按钮出战或跳过；跳过分支只等待结算，不计真实战斗。"""
        self._post_battle_route_handoff = None
        self._check_stop()
        reward_fast = bool(reward_fast and is_reward_fast_round(
            self.reward_fast_rounds, self._preparation_round))
        # 休整和主角节点共用整备动作坐标，但不生成战斗收据，也不增加已确认场次数。
        protagonist_completed = False
        for _ in range(4):
            pending = self._season_event_receipt
            if pending is not None:
                handler = self.special_events.get(pending["event"])
                if handler is None or not handler[1]():
                    self._fail_battle("season_event_pending_unconfirmed")
                if pending["event"] == "幕后茶歇":
                    self._preparation_departure_confirmed = True
                    return True
                protagonist_completed |= pending["event"] == "选择主角"
            with self._timed("preparation_action_location"):
                index, battle_box = self._wait_preparation_action()
            action_confirmed_at = time.monotonic()
            if index not in (2, 3):
                break
            if index == 3:
                if not self._enter_protagonist_selection(battle_box):
                    self._fail_battle("season_event_not_completed")
                protagonist_completed = True
                continue
            event = "幕后茶歇"
            self._save_season_input(event, "entry", event)
            expanding = normalized_label(battle_box.source) == "展开"
            if expanding:
                logger.info("[幕后茶歇] 左上选项仍折叠，先展开当前事件")
            if not self.operator.click_box(battle_box, after_sleep=.5):
                self._fail_battle("season_event_entry_unconfirmed")
            handled = self.handle_tea_break(awaiting_panel=True) if expanding else self.special_events[event][1]()
            if not handled:
                self._fail_battle("season_event_not_completed")
            self._preparation_departure_confirmed = True
            return True
        else:
            self._fail_battle("season_event_chain_limit")
        if battle_box is None or index not in (0, 1):
            self._fail_battle("battle_button_missing")
        if index == 0 and reward_fast and not self._backend_identity_ready():
            hard_reason = self._preparation_hard_blocker(reward_fast=True)
            if hard_reason not in ("backend_layout_not_confirmed", "backend_identity_not_confirmed"):
                self._fail_battle("preparation_" + (hard_reason or "backend_identity_not_confirmed"))
            # 只为真实出战补齐后台门槛；SKIP 仍走原有无需阵容的推进分支。
            with self._timed("reward_fast_backend_recheck"):
                if not self._recheck_reward_backend():
                    self._fail_battle("preparation_" + (self._preparation_hard_blocker(reward_fast=True)
                                                      or "backend_identity_not_confirmed"))
            # 补读可能打开角色面板或收起商店，必须重新定位出战按钮。
            with self._timed("preparation_action_recheck"):
                _, battle_box = self._wait_preparation_action(allowed=("出战",))
            if battle_box is None:
                self._fail_battle("battle_button_missing")
        if index == 0 and not reward_fast:
            recheck_battle_box = False
            if protagonist_completed and not self._confirmed_frontline():
                recheck_battle_box = True
                # 完成常规备战席补给检查后，用同一对新帧复核场上和待更新的备战席。
                if self._bench_dirty and fullscreen_board_enabled(self):
                    self._open_supply_items()
                if not self._refresh_fullscreen_board(bench=self._bench_dirty, field=True):
                    self.refresh_character(equip=False, fullscreen=False)
            if (protagonist_completed or self._preparation_budget_spent()) and (
                    self._preparation_hard_blocker() == "purchase_recheck_unknown"):
                recheck_battle_box = True
                # 已确认采购或事件可能使备战席证据过期，即使可选的购物和布阵时间已用完。
                logger.info(f"[出战前库存复核] 待核实角色={sorted(self._purchase_pending_names)} "
                            f"备战席需重读={self._bench_dirty}")
                self._recover_preparation_observations("purchase_recheck_unknown")
            # 已有可靠前台时，阵容门槛只读取内存证据。前台为空的分支可能打开详情并部署角色。
            if not self._preparation_budget_spent() and (
                    not getattr(self, "_observations", None) or not self._confirmed_frontline()):
                recheck_battle_box = True
            if not self._ensure_battle_roster():
                recheck_battle_box = True
                if not self._confirmed_frontline():
                    self._fail_battle("no_confirmed_frontline")
                prepared = self.prepare_for_battle()
                if prepared.state == Readiness.BLOCKED:
                    self._fail_battle("preparation_" + prepared.reason)
        self._check_stop()
        if self._placement_pending or self._pending_move is not None:
            self._fail_battle("preparation_pending_move_unresolved")
        hard_reason = self._preparation_hard_blocker(reward_fast=reward_fast, skip_reward=index == 1)
        if hard_reason:
            self._fail_battle("preparation_" + hard_reason)
        if (index == 0 and not reward_fast and self._preparation_deadline is not None
                and time.monotonic() >= self._preparation_deadline):
            if not self._ensure_battle_roster():
                self._fail_battle("preparation_" + self._assess_existing_roster().blocked_reason)
        if reward_fast:
            if index == 0:
                logger.info(f"[奖励速战] 回合={self._preparation_round} 沿用现有阵容出战；完整整备留到下一准备阶段")
            else:
                logger.info(f"[奖励速战] 回合={self._preparation_round} 已识别跳过按钮，沿用页面推进，不计真实战斗")
        else:
            self._report_preflight("battle" if index == 0 else "skip_reward")
        if index == 0 and not reward_fast:
            with self._timed("preparation_action_recheck"):
                battle_box = (self._reconfirm_preparation_battle_action(battle_box)
                              if not recheck_battle_box and time.monotonic() - action_confirmed_at <= 2 else None)
                if battle_box is None:
                    _, battle_box = self._wait_preparation_action(allowed=("出战",))
                if battle_box is None:
                    self._fail_battle("battle_button_missing")
        self._last_battle_outcome = "unknown"
        self._last_health_read = None
        self._health_read_attempts = 0
        route = confirmed_route(self) if index == 0 and not protagonist_completed else None
        if index == 0:
            # 同一未解决战斗绝不创建新身份标识。
            if self._pending_battle_id is not None:
                self._fail_battle("previous_battle_unconfirmed")
            self._pending_battle_id = str(uuid.uuid4())
            self._battle_entry_confirmed = False
            if not self._record_checkpoint(pending_battle_id=self._pending_battle_id):
                self._fail_battle("battle_checkpoint_not_saved")
        self._record_checkpoint(phase="battle_entry_pending", pending_actions=["确认出战后实际页面"])
        if battle_box is None or not self.operator.click_box(battle_box, after_sleep=1.5):
            self._fail_battle("battle_click_failed")
        logger.info("已点击出战，等待进入战斗确认" if index == 0 else "已点击跳过，等待结算确认")
        entry = self._wait_battle_entry(allow_combat=index == 0)
        if entry < 0:
            self._fail_battle("entry_timeout")
        # 已确认的跳过切换也会结束本轮准备，
        # 但不计为真实战斗，也不借用战斗奖励领取状态。
        self._preparation_departure_confirmed = True
        if index == 0:
            # 此独立战斗输入后，明确的战斗、结算
            # 或两帧一致的战后节点可认证已进入战斗。
            self._battle_entry_confirmed = True
            if not self._record_checkpoint(confirmed_event="battle_entered:" + self._pending_battle_id):
                self._fail_battle("battle_checkpoint_not_saved")
        if entry == 4:
            self._post_battle_result_at = time.monotonic()
            if self._confirm_completed_battle("post_battle_node") and route is not None:
                self._post_battle_route_handoff = (route, self._last_completed_battle_id, self._cycle_number)
            return True
        if entry == 0:
            # Q 证明进入战斗，不能证明自动战斗已启用。V 会切换
            # 当前设置，较晚读取后按 V 可能反而关闭自动战斗。
            logger.info("已确认进入战斗，保持当前自动战斗状态，等待挑战结束")
            continue_box, continue_point, stage_ready = self._wait_battle_result(in_combat=True)
            if continue_box is None and continue_point is None and not stage_ready:
                self._fail_battle("combat_wait_timeout")
        else:
            logger.info("已确认挑战结算，等待奖励动画结束和继续挑战按钮")
            continue_box, continue_point, stage_ready = self._wait_battle_result()
        if continue_box is None and continue_point is None and not stage_ready:
            self._fail_battle("result_not_confirmed")
        self._post_battle_result_at = time.monotonic()
        confirmed = self._confirm_completed_battle("settlement_or_next_stage")
        logger.info("挑战结束")
        self._check_stop()
        if stage_ready:
            completed = True
        elif continue_box is not None:
            completed = self.operator.click_box(continue_box, after_sleep=self.STAGE_SETTLE_SECONDS)
        else:
            completed = self.operator.click_point(*continue_point, after_sleep=self.STAGE_SETTLE_SECONDS,
                                                  tag="点击已确认的继续挑战按钮")
        if completed and confirmed and route is not None:
            self._post_battle_route_handoff = (route, self._last_completed_battle_id, self._cycle_number)
        return completed

    def _probe_first_post_battle_page(self, route):
        self._runtime_probe_frame = None
        trace = getattr(self, "_encounter_trace", None)
        started = time.monotonic() if trace else None
        frame = self._capture_page_frame()
        if trace:
            record = trace.capture(frame, "priority", started)
            details = record["priority"] = {}
            result = probe_post_battle_route(self, frame, route, details=details)
            record["priority_finished_ms"] = trace.offset()
        else:
            result = probe_post_battle_route(self, frame, route)
        if result is None:
            result = self._observe_page_frame(frame), None
            if trace:
                record["legacy_page"] = post_battle_page_id(result[0])
        if trace:
            record["recognized_ms"] = trace.offset()
        self._runtime_probe_frame = frame
        return result

    # Yukki/ssyb：节点、弹窗及其后续页各自取得当前证据，场景推进才会开启新的观察窗口。
    def _wait_stage_ready(self, img_list, budget=None, *, after_node=None, post_battle_route=None):
        # 过渡标题可能在稳定等待期间改变；
        # 仅在固定等待窗口内重新观测到同一阶段后操作。
        if budget is None:
            deadline = self._page_navigation_limit(self.STAGE_TRANSITION_TIMEOUT)
            budget = _StageNavigationBudget(deadline, deadline)
        handled = set()
        candidate = None
        route = post_battle_route if after_node is None else None
        trace = getattr(self, "_encounter_trace", None)
        while True:
            self._check_stop()
            remaining = budget.deadline - time.monotonic()
            if remaining <= 0 and candidate is None:
                return -1
            if candidate is None:
                if route is None:
                    first = self._probe_runtime_page()
                else:
                    first, first_signature = self._probe_first_post_battle_page(route)
                    if first_signature is None:
                        logger.debug(f"[战后优先识别] {route.kind} 首帧未认证，回到原识别")
                        if trace:
                            trace.event("first_frame_fallback")
                        route = None
                first_frame = self._runtime_probe_frame
            else:
                first, first_frame = candidate
                candidate = None
            observed_at = time.monotonic()
            remaining = budget.deadline - observed_at
            confirm_start = budget.deadline
            confirm_end = min(budget.chain_deadline, budget.deadline + self.PAGE_LOCATE_CONFIRM_GRACE)
            if (first_frame is not None and first[0] in {"preparation", "node", "advance"}
                    and remaining <= self.STAGE_SETTLE_SECONDS and observed_at < confirm_end):
                # 首张候选帧在时限内取得时，只给复核读取留出窗口，原动作截止时间不延长。
                confirm_start = confirm_end
                confirm_end = min(budget.chain_deadline, confirm_start + self.PAGE_LOCATE_CONFIRM_GRACE)
            if observed_at >= confirm_start:
                return -1
            if first[0] == "terminal":
                self._terminal_route_screen = (time.monotonic(), first[1])
                return -2
            if first[0] == "unknown":
                self._supply_pause(min(0.5, remaining))
                continue
            self._supply_pause(min(self.STAGE_SETTLE_SECONDS, confirm_start - observed_at))
            current_started = time.monotonic()
            if current_started >= confirm_start:
                return -1
            confirmed_route_kind = None
            if route is None:
                current = self._probe_runtime_page()
            else:
                current, current_signature = self._probe_first_post_battle_page(route)
                current_frame = self._runtime_probe_frame
                if (same_pair(first_frame, current_frame, first_signature, current_signature)
                        and self._stable_runtime_successor(first, first_frame, current, current_frame)
                        and (first[0] != "preparation" or bool(first[1]) == bool(current[1]))):
                    confirmed_route_kind = route.kind
                else:
                    logger.debug(f"[战后优先识别] {route.kind} 双帧未认证，回到原识别")
                    if trace:
                        trace.event("pair_fallback", first=first_signature, current=current_signature)
                    first = self._observe_page_frame(first_frame)
                    if current_signature is not None:
                        current = self._observe_page_frame(current_frame)
                route = None
            self._check_stop()
            completed = time.monotonic()
            if completed >= confirm_end:
                return -1
            if first[0] == "terminal" or current[0] == "terminal":
                if completed >= budget.deadline:
                    return -1
                terminal = first if first[0] == "terminal" else current
                self._terminal_route_screen = (time.monotonic(), terminal[1])
                return -2
            current_frame = self._runtime_probe_frame
            if self._stable_runtime_successor(first, first_frame, current, current_frame):
                previous_node = self._runtime_node_pending
                phase, payload = current
                template = None
                advance_label = None
                if phase == "node":
                    template = payload
                elif phase == "advance":
                    label, box = payload
                    if label == "点击空白处关闭":
                        template = CWIMG.CLICK_BLANK
                    elif label == "下一步" and box.source == CWIMG.NEXT_STEP:
                        template = CWIMG.NEXT_STEP
                    else:
                        advance_label = label
                elif phase == "preparation":
                    template = CWIMG.FOLD if payload is not None else CWIMG.PREPARATION_STAGE
                elif phase == "main_menu":
                    template = CWIMG.START_CURRENCY_WARS
                page_key = ("advance", advance_label) if advance_label else ("stage", template)
                if completed >= budget.deadline:
                    # 已开始的观测可以证明页面推进。旧阶段的额度到期后，不能再对重复页面发出输入。
                    left_node = (previous_node is not None and after_node in (None, previous_node)
                                 and phase in {"selection_event", "node"}
                                 and self._runtime_page_leaves_node(current, previous_node))
                    new_stage = (phase in ("node", "advance") and after_node is None and previous_node is None
                                 and (template in img_list or advance_label is not None)
                                 and page_key not in budget.allocated)
                    if phase != "preparation" and not left_node and not new_stage:
                        return -1
                self._accept_runtime_successor(first, current)
                if phase == "advance" and self._runtime_advance_pending == payload[0]:
                    continue
                if previous_node == after_node and self._runtime_node_pending is None:
                    after_node = None
                if phase in {"equipment_choice", "selection_event", "shop_probability"}:
                    key = (phase, payload if phase == "selection_event" else None)
                    if key in handled:
                        return -1
                    # 链内可为首个前景页面、已确认的节点离开或第二个独立弹窗单独分配窗口。挡住未决节点的弹窗不会重置该节点计时。
                    if after_node is None and self._runtime_node_pending is None:
                        budget.grant_once(key, self.FLOW_RECOVERY_SECONDS)
                    if time.monotonic() >= budget.deadline:
                        return -1
                    handled.add(key)
                    if trace:
                        trace.event("overlay", page=post_battle_page_id(current))
                    if phase == "selection_event":
                        resolved = self._handle_page_overlay(current, budget.deadline,
                            confirmed_frame=current_frame)
                    else:
                        resolved = self._handle_page_overlay(current, budget.deadline)
                    if not resolved:
                        return -1
                    continue  # 弹窗处理完成后，重新取得整张帧再分类。
                if template not in img_list and advance_label is None:
                    continue
                if after_node is None and self._runtime_node_pending is None:
                    budget.grant_once(page_key, self.STAGE_TRANSITION_TIMEOUT)
                if advance_label is not None:
                    if self._ocr_advance_blocked(first_frame, current_frame):
                        return -1
                    self._check_page_navigation_deadline(budget.deadline)
                    self._runtime_advance_pending = advance_label
                    if not self.operator.click_box(box, after_sleep=0.5):
                        return -1
                    logger.info(f"[关卡切换] 已点击双帧确认的{advance_label}，等待退场")
                    continue
                index = img_list.index(template)
                if trace:
                    trace.event("dispatch", page=post_battle_page_id(current),
                                sequence=trace.count, priority=confirmed_route_kind is not None)
                if confirmed_route_kind is not None:
                    logger.info(f"[战后优先识别] 关号={self._preparation_round} 页面={confirmed_route_kind} 双帧认证")
                self._record_checkpoint(phase="stage_transition",
                    confirmed_event=f"cycle:{self._cycle_number}:page:{Path(str(img_list[index])).name}")
                if (phase == "preparation" and self._same_crystal_fold(first[1], payload)
                        and self._preparation_action_uncovered(first_frame)
                        and self._preparation_action_uncovered(current_frame)):
                    self._crystal_board_handoff = _CrystalBoardHandoff(self._cycle_number + 1, current_frame,
                                                                      completed, payload)
                elif first == current == ("preparation", None) and (
                        self._shop_expand_point(current_frame) is not None
                        and not shop_character_detail_present(current_frame)):
                    self._crystal_board_handoff = _CrystalBoardHandoff(self._cycle_number + 1, current_frame,
                                                                      completed)
                return index
            # 动画在两帧之间结束时，后帧已是下一页面的首帧；中间没有发送输入。
            if current_started < budget.deadline:
                candidate = (current, current_frame)
            logger.debug("[关卡切换] 稳定等待后画面已变化，重新确认当前阶段")

    def stage_transition(self):
        """实现关卡切换逻辑，通过识别图片状态执行对应操作"""
        stage_started = time.monotonic()
        self._crystal_board_handoff = None
        self._crystal_preclose_capture = None
        handoff = getattr(self, "_post_battle_route_handoff", None)
        self._post_battle_route_handoff = None
        # 续跑、恢复及节点退场不会取得这次战斗的首轮提示。
        route = (handoff[0] if handoff is not None
                 and handoff[1:] == (self._last_completed_battle_id, self._cycle_number) else None)
        budget = _StageNavigationBudget(self._page_navigation_limit(self.STAGE_TRANSITION_TIMEOUT),
            self._page_navigation_limit(3 * self.STAGE_TRANSITION_TIMEOUT))
        if active_investment_receipt(self) is not None:
            route = None
            run_investment(self, budget.deadline)
        terminal = self._terminal_route_screen
        self._terminal_route_screen = None
        screen = terminal[1] if terminal is not None and time.monotonic() - terminal[0] <= 2 else None
        # 优先探查在首张截图检查全部结束页模板。未通过的候选仍在这一帧完成常规分类和结算 OCR 后才允许输入。
        if screen is None and route is None:
            screen = self._vision.read_battle_screen()
        if screen is not None and screen.state in TERMINAL_STATES:
            with self._page_navigation_scope(budget.chain_deadline):
                return self.handle_game_over(None, first_screen=screen)
        # 定义状态配置：(图片路径, 状态名称, 处理函数, 是否为终止状态)
        stage_config = [
            (
                CWIMG.REPLENISH_STAGE,
                StageName.REPLENISH_STAGE,
                self.handle_replenish_stage
            ),
            (
                CWIMG.ENCOUNTER_NODE,
                StageName.ENCOUNTER_NODE,
                self.handle_encounter_node
            ),
            (
                CWIMG.FOLD,
                StageName.FOLD,
                lambda prev_stage: True,  # 目标状态，无需处理
            ),
            (
                CWIMG.SELECT_INVEST_STRATEGY,
                StageName.SELECT_INVEST_STRATEGY,
                self.handle_invest_strategy
            ),
            (
                CWIMG.CLICK_BLANK,
                StageName.CLICK_BLANK,
                self.handle_click_blank
            ),
            (
                CWIMG.NEXT_STEP,
                "下一步",
                self.handle_next_step
            ),
            (
                CWIMG.START_CURRENCY_WARS,
                StageName.MAIN_MENU,
                self.handle_main_menu
            ),
            (
                CWIMG.PREPARATION_STAGE,
                StageName.FOLD,
                lambda prev_stage: True,
            ),
            (
                CWIMG.BATTLE,
                StageName.FOLD,
                lambda prev_stage: True,
            )
        ]

        img_list = [cfg[0] for cfg in stage_config]

        # 等待初始状态
        if route is None:
            stage_index = self._wait_stage_ready(img_list, budget)
        else:
            with trace_encounter(self, route, stage_started):
                stage_index = self._wait_stage_ready(img_list, budget, post_battle_route=route)
        prev_stage_name: StageName | None = None
        advance_attempts = 0

        while True:  # 用无限循环 + 内部break控制退出
            self._check_stop()
            if stage_index == -2:
                terminal = self._terminal_route_screen
                self._terminal_route_screen = None
                with self._page_navigation_scope(budget.chain_deadline):
                    return self.handle_game_over(None, first_screen=terminal[1] if terminal else None)
            # 检查是否超时（未识别到任何状态）
            if stage_index == -1:
                raise RuntimeError("关卡状态检测超时，未识别到任何图片")

            # 获取当前状态配置
            img_path, stage_name, handle_func = stage_config[stage_index]
            logger.info(f"检测到状态：{stage_name}({img_path})")
            if stage_name == prev_stage_name == StageName.ENCOUNTER_NODE:
                self._vision.capture_sample("encounter_stage_repeated",
                                             {"evidence": "encounter_reappeared_after_confirmation"})
                raise RuntimeError("遭遇节点确认后重复出现，停止重复选择")

            if img_path == CWIMG.NEXT_STEP:
                advance_attempts += 1
                if advance_attempts > 2:
                    raise RuntimeError("下一步点击后画面未推进，转交页面恢复")
            else:
                advance_attempts = 0
            # 页面恢复期间保留不确定的选择输入。
            if img_path in (CWIMG.ENCOUNTER_NODE, CWIMG.SELECT_INVEST_STRATEGY):
                if self._runtime_node_pending == img_path:
                    raise RuntimeError("节点选择尚未确认，转交页面恢复")
            if (img_path == CWIMG.REPLENISH_STAGE and self._runtime_node_pending == img_path
                    and self._runtime_node_receipt["confirmation_attempted"]):
                raise RuntimeError("已提交补给选择，转交页面恢复核实退场")
            # 执行状态处理函数
            try:
                with self._page_navigation_scope(budget.deadline):
                    self._check_page_navigation_deadline()
                    is_terminal = handle_func(prev_stage_name)
                logger.info(f"状态 {stage_name} 处理完成")
            except (ThreadStoppedError, InvestmentNodeStalled):
                raise
            except Exception as e:
                raise RuntimeError(f"处理状态 {stage_name} 时发生异常: {str(e)}") from e

            # 更新上一阶段名称
            prev_stage_name = stage_name

            # 若当前是终止状态，直接退出循环
            if is_terminal:
                logger.info(f"达到终止状态：{stage_name}，退出关卡切换流程")
                if getattr(self.handle_stage_transitioned, "__func__", None) is not CurrencyWars.handle_stage_transitioned:
                    self._crystal_board_handoff = None  # 被覆写的钩子可能发送输入。
                return self.handle_stage_transitioned()

            receipt = getattr(self, "_runtime_node_receipt", None)
            after_node = img_path if img_path in (
                CWIMG.REPLENISH_STAGE, CWIMG.ENCOUNTER_NODE, CWIMG.SELECT_INVEST_STRATEGY) else None
            if (isinstance(receipt, dict) and receipt.get("node") == img_path
                    and receipt.pop("departure_confirmed", False)):
                # 只有两帧真实退场证明可以给下一页面自己的等待时间。
                # 整条链及外层导航仍有固定上限，未知画面与重复节点不能续期。
                budget.grant_once(("departure", img_path), self.STAGE_TRANSITION_TIMEOUT)
                after_node = None
                logger.info("[关卡推进] 已认证节点退场，等待下一页面；保留整条导航上限")
            # 非终止状态，继续等待下一个状态
            stage_index = self._wait_stage_ready(img_list, budget, after_node=after_node)

    def handle_main_menu(self, _: StageName | None) -> bool:
        """处理主菜单界面的逻辑"""
        store = self._session_store
        if store is not None and (store.checkpoint is None or not store.checkpoint.finalized
                                  or getattr(store, "_finalization_pending", False)):
            if (store.checkpoint is None or not store.checkpoint.finalized) and not store.has_terminal_evidence():
                raise RuntimeError("当前主菜单缺少已认证的整局终局证据，保留续跑记录，不结算或轮换")
            for _ in range(2):
                self._check_stop()
                if store.finalize("returned_to_main_menu"):
                    break
            else:
                raise RuntimeError(f"对局结束检查点保存失败：{store.last_error}")
        demo = getattr(self, "_feature_demo", None)
        if getattr(demo, "collection", None) is not None:
            demo.track_collection_window(demo.collection_run(self), finished=True)
        rotation = getattr(self, "_strategy_rotation", None)
        if rotation is not None:
            if store is None or store.checkpoint is None:
                raise RuntimeError("结算缺少对局存档，停止攻略轮换")
            if rotation.complete(store.checkpoint):
                logger.info(f"[攻略轮换] 结算已保存；下一攻略={rotation.current_path.stem}；"
                            f"列表已完成={rotation.exhausted}")
        self.is_game_over = True
        return True

    def handle_stage_transitioned(self) -> bool:  # NOQA
        """关卡切换完成后的处理逻辑，默认不操作；子类可重写以添加逻辑。
        在关卡切换流程完成后、正式进入下一轮游戏循环前调用。
        返回值：True 表示继续游戏循环，False 表示中止任务。
        """
        return True

    def handle_characters_updated(self):
        """角色信息更新后的处理逻辑（如有）。默认实现为无操作，可重写此方法以添加额外逻辑。"""
        if all(c is None for c in self.on_field_character + self.off_field_character + self.in_hand_character):
            # 如果所有角色信息均为None，打开商店界面购买角色
            self._empty_roster_needs_shop = True

    def handle_game_over(self, _: StageName | None, *, first_screen=None) -> bool:
        """导航已认证的终局页面；仅在主菜单结束记录。"""
        deadline = self._page_navigation_limit(self.REWARD_TRANSITION_TIMEOUT)
        attempts, last_click, rank = {}, {}, -1
        order = TERMINAL_STATE_ORDER
        while time.monotonic() < deadline:
            self._check_stop()
            if self.operator.locate(CWIMG.START_CURRENCY_WARS, trace=False) is not None:
                self.operator.sleep(0.3)
                self._check_stop()
                if self.operator.locate(CWIMG.START_CURRENCY_WARS, trace=False) is not None:
                    self.handle_main_menu(None)
                    return True
            screen = first_screen if first_screen is not None else self._vision.read_battle_screen()
            first_screen = None
            stable = self._stable_terminal_screen(screen)
            if stable is None:
                self.operator.sleep(0.5)
                continue
            if order[stable.state] < rank:
                self._fail_battle("result_terminal_page_regressed")
            rank = order[stable.state]
            self._record_terminal_screen(stable)
            if stable.state == "final_summary" and not getattr(self, "_terminal_health_read", False):
                self._terminal_health_read = True
                self._last_health_read = self._vision.read_squad_health(FINAL_HEALTH_ROI)
                logger.info(f"[终局状态] 整局结果={stable.outcome} 小队生命值={self._last_health_read.current}")
                # 生命值 OCR 已使用新帧，绝不能复用旧按钮。
                continue
            state = stable.state
            if time.monotonic() - last_click.get(state, -float("inf")) < 5:
                self.operator.sleep(0.5)
                continue
            if attempts.get(state, 0) >= 2:
                self._fail_battle("result_terminal_page_not_changed")
            self._check_stop()
            if time.monotonic() >= deadline:
                break
            attempts[state] = attempts.get(state, 0) + 1
            last_click[state] = time.monotonic()
            clicked = self.operator.click_point(*stable.terminal_point, after_sleep=0.5,
                                                tag="终局：" + state)
            self._record_checkpoint(terminal_navigation_step=state + "_pending",
                pending_actions=["等待终局页面迁移" if clicked else "终局按钮点击失败，重新观察"])
            if time.monotonic() < deadline:
                self.operator.move_to(0.5, 0.5)
        self._fail_battle("result_terminal_navigation_timeout")

    def _wait_post_battle_departure(self, excluded_stage, *, deadline=None):
        """一次确认输入后，等待连续两帧相同的下一阶段，不重复发送输入。"""
        deadline = self._page_navigation_limit(self.ENTRY_TRANSITION_TIMEOUT, deadline)
        next_stage, next_stage_frames = None, 0
        while True:
            self._check_stop()
            if time.monotonic() >= deadline:
                return None
            stage = self._post_battle_stage(allow_preparation=True, deadline=deadline)
            if time.monotonic() >= deadline:
                return None
            if stage == excluded_stage:
                stage = None
            next_stage_frames = (next_stage_frames + 1 if stage == next_stage else 1) if stage else 0
            next_stage = stage
            if stage is not None and next_stage_frames >= 2:
                # 两次 _post_battle_stage 均从新帧取得同一下一阶段。
                self._accept_runtime_node_departure(("node", stage), ("node", stage))
                return stage
            if time.monotonic() >= deadline:
                return None
            self.operator.sleep(min(0.5, max(0, deadline - time.monotonic())))

    def handle_click_blank(self, _: StageName | None) -> bool:
        """仅关闭一次已确认的强敌提示，然后等待离开。"""
        deadline = self._page_navigation_limit(self.ENTRY_TRANSITION_TIMEOUT)
        self._check_page_navigation_deadline(deadline)
        prompt = self.operator.locate(CWIMG.CLICK_BLANK, trace=False)
        self._check_page_navigation_deadline(deadline)
        if prompt is None:
            frame = self._capture_page_frame()
            if frame is None:
                return False
            observed = self._observe_selection_return(frame, full_navigation=False)
            notice = self._strong_enemy_notice(frame) if self._tea_reward_foreground_clear(frame, observed) else None
            self._check_page_navigation_deadline(deadline)
            if notice is None:
                return False
            clicked = self.operator.click_box(notice[0], after_sleep=1)
        else:
            clicked = self.operator.click_point(0.5, 0.70, after_sleep=1,
                                                tag="关闭已确认的强敌来袭提示")
        if not clicked:
            raise RuntimeError("强敌提示关闭失败")
        stage = self._wait_post_battle_departure(CWIMG.CLICK_BLANK, deadline=deadline)
        if stage is not None:
            logger.info(f"[强敌提示] 已确认退场，下一阶段={stage}")
            return False
        self._vision.capture_sample("boss_notice_departure_timeout",
            {"evidence": "no_confirmed_next_stage_after_boss_notice"}, critical=True)
        raise RuntimeError("强敌提示确认后仍未退场")

    def handle_invest_strategy(self, prev_stage: StageName | None) -> bool:
        """选择一次投资，并认证真实后继页面。"""
        return run_investment(self, self._page_navigation_limit(self.STAGE_TRANSITION_TIMEOUT))

    def _confirm_invest_strategy(self, deadline):
        if active_investment_receipt(self) is not None:
            run_investment(self, deadline)

    def _finish_investment_departure(self, phase):
        return finish_investment_departure(self, phase)

    def handle_replenish_stage(self, _: StageName | None):
        from .replenish_stage import handle_replenish
        return handle_replenish(self, self._page_navigation_limit(self.STAGE_TRANSITION_TIMEOUT))

    def handle_encounter_node(self, _: StageName | None) -> bool:
        return run_encounter(self)

    def _invalidate_selection_event_evidence(self, event_name):
        """按事件影响失效；保留已有缺口、动作收据及每个槽位的真实读取时间。"""
        self._mark_reward_transaction_context_change("selection_event:" + event_name)
        if event_name == "头号玩家":
            self._invalidate_character_evidence(Characters.SilverWolfLV999.name,
                "silver_wolf_event_input", level_changed=False)
            self._bench_dirty = True
        elif event_name in {"领航员", "盛会之星", "机心巧匠"}:
            # 羁绊、巨星增益和克拉拉模组保留角色身份、星级及布局。
            # 上场动作已标记待重读的端点，事件退场后仍须核验实际槽位。
            self._effective_targets_key = None
            self._preparation_assessment_cache = None
            self._formation_plan = ()
            self._formation_plan_stage = None
            logger.info(f"[事件局部复核] 事件={event_name} 保留角色身份、星级和布局；"
                        "沿用移动两端及已有待确认槽位，刷新装备和消费证据")
        else:
            # 试炼和未知事件仍可能发放角色或引起合成，保留完整复核。
            self._invalidate_roster_evidence("selection_event:" + event_name)
        # 输入可能已经生效但返回 False/抛异常；必须在输入前撤销效果缓存，
        # 后续只确认退场时也不会漏掉复制装备、折扣等变化。
        self._invalidate_equipment_resources("selection_event")
        self._invalidate_level()
        self._coin_action_costs.clear()
        self._last_coins_read = self._last_coin_observation = None

    def _silver_purchase_event_receipt(self, card, offer, before_copies, *, partial_evidence=None,
                                       retain_inventory=False):
        """形态事件打断采购时，事件奖励无法证明原交易扣款。"""
        name = card.character.name
        if name != Characters.SilverWolfLV999.name:
            return None
        before = (purchase_inventory_signature(card, offer, before_copies)
                  if partial_evidence is None else partial_evidence)
        pending_names = self._purchase_pending_names.copy()
        try:
            if not self.detect_silver_wolf_lv999():
                return None
            # 形态变化可能重置星级或发放金币。确认采购须看到实际新增的同名副本，并核实变化只落在被点击的槽位。
            event_epoch = getattr(self, "_reward_transaction_epoch", 0)
            if before is None:
                raise ValueError("缺少购前商店或库存证据")
            expected = (tuple(item for item in before if item[0] != card.slot_index)
                        if partial_evidence is None else None)
            inventory_after = time.monotonic()
            if (not self._recheck_purchased_characters({name})
                    or self._held_purchase_copies(name) != before_copies + 1):
                raise ValueError("形态变化后未能独立确认新增一份库存")
            inventory_context = None
            if retain_inventory and partial_evidence is None:
                from .fullscreen_board import transaction_enabled

                if transaction_enabled(self):
                    inventory_context = self._silver_purchase_inventory_context(name, inventory_after)
            observation_only = {"transaction_observation": True} if partial_evidence is not None else {}
            if not self._set_shop_open(True, **observation_only):
                raise ValueError("复核库存后未返回商店")
            if partial_evidence is not None:
                if not self._feature_demo.confirm_silver_event_slot(self, card, partial_evidence, event_epoch):
                    raise ValueError("部分商店形态变化后未确认其余槽位及购买位置连续性")
                return None, self.get_coins()
            demo = getattr(self, "_feature_demo", None)
            review_prices = (demo is not None and demo.mode in ("shadow", "fullscreen")
                             and any(price is None for _, _, price in expected))
            receipt_frames = []
            scan_options = {"receipt_frames": receipt_frames} if review_prices else {}
            previous_signature = None
            recovered_price = False
            for _ in range(2):
                after = self._scan_store(**scan_options)
                signature = () if after.state == ShopState.EMPTY else shop_signature(after)
                if ((previous_signature is not None and signature != previous_signature)
                        or getattr(self, "_reward_transaction_epoch", 0) != event_epoch):
                    raise ValueError("复核库存后未能确认本次购买槽位消失或补入新牌")
                if signature != expected and not purchase_slot_replenished(
                        before, signature, card.slot_index, name):
                    if not review_prices or not self._silver_event_neighbor_price_recovered(expected, after):
                        raise ValueError("复核库存后未能确认本次购买槽位消失或补入新牌")
                    recovered_price = True
                previous_signature = signature
            if recovered_price and not self._silver_event_empty_slot_proven(card, receipt_frames, event_epoch):
                raise ValueError("相邻槽补读价格后，未能在两张商店帧确认本次购买槽位为空")
            coins = self.get_coins()
            if (inventory_context is not None
                    and inventory_context == self._silver_purchase_inventory_context(name, inventory_after)):
                self._confirmed_purchase_form_inventory = card
            return after, coins
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._purchase_pending_names.add(name)
            if partial_evidence is not None:
                self._feature_demo.purchase_log(self, "unconfirmed", "silver_event_continuity_unverified", card,
                                                evidence=str(error))
            ledger = self._reward_fast_page_ledger
            if ledger is not None and ledger.get("pending") is not None:
                ledger["pending"]["recovery_required"] = True
            self._record_checkpoint(phase="purchase_pending", execution_status="error")
            raise PurchaseConfirmationRequired("头号玩家事件期间购买待核实：" + str(error)) from error
        finally:
            self._purchase_pending_names.update(pending_names)

    def _silver_purchase_inventory_context(self, name, observed_after):
        if (self._bench_dirty or self._dirty_slots or not self._backend_identity_ready()
                or self._pending_move is not None or self._placement_pending or self._form_change_pending
                or self._selection_event_pending is not None or self._equipment_choice_pending is not None
                or self._runtime_node_pending or getattr(self._feature_demo, "collection", None) is not None):
            return None
        matches = [(area, index) for area, slots in self._observations.items() for index, slot in enumerate(slots)
                   if slot.character is not None and slot.character.name == name]
        if not matches or any(self._slot_needs_scan(*key)
                              or self._slot_evidence[key][1] < observed_after for key in matches):
            return None
        return (getattr(self, "_preparation_id", None), self._cycle_number, self._preparation_round,
                self._layout_revision, self._snapshot_revision, getattr(self, "_reward_transaction_epoch", 0))

    @staticmethod
    def _silver_event_neighbor_price_recovered(expected, after):
        signature = shop_signature(after)
        if signature is None or after.unresolved_slots or len(after.cards) != len(expected):
            return False
        neighbors = {index: (name, price) for index, name, price in expected}
        if len(neighbors) != len(expected) or {card.slot_index for card in after.cards} != neighbors.keys():
            return False
        for card in after.cards:
            name, price = neighbors[card.slot_index]
            if card.character.name != name:
                return False
            if card.price != price and not (
                    price is None and type(card.price) is int and 0 <= card.price <= 99
                    and card.price_evidence == PRICE_PROOF):
                return False
        return True

    def _silver_event_empty_slot_proven(self, card, frames, epoch):
        context = self._partial_store_context()
        if (len(frames) != 2 or frames[0] is frames[1] or context[-1] != epoch
                or not 0 <= card.slot_index < len(self.store_area)
                or card.target != self.store_area[card.slot_index]
                or not all(self._confirmed_open_store_frame(frame) for frame in frames)):
            return False
        result = self._vision.read_empty_slots("store", {card.slot_index: card.target},
                                               frame_source=frames.__getitem__)
        return result.get(card.slot_index) is True and context == self._partial_store_context()

    def _read_preparation_round(self):
        """读取两个当前准备阶段标签，绝不根据战斗次数推断。"""
        if self._preparation_round is not None or self._round_read_attempts >= 2:
            return self._preparation_round
        self._round_read_attempts += 1
        answers, texts = [], []
        rois = ((0.105, 0.02, 0.20, 0.135), (0.205, 0.02, 0.285, 0.105))
        for frame in range(2):
            candidates = set()
            for index, roi in enumerate(rois):
                self._check_stop()
                rows = self._vision.operator_ocr(from_x=roi[0], from_y=roi[1], to_x=roi[2], to_y=roi[3],
                                         grayscale=False, confidence=0.9, trace=False)
                raw = " | ".join(str(row[1]).strip() for row in rows or ())
                texts.append(raw)
                # 分别认证每种布局中的标签；打开商店后被遮挡的
                # 第二标题不能当成额外回合。
                header = re.sub(r"[\s|]+", "", raw)
                if header.startswith("首领节点"):
                    header = "备战阶段" + header[len("首领节点"):]
                answer = parse_preparation_round(header) if header.startswith("备战阶段") else None
                if answer is not None:
                    candidates.add((index, answer))
            answers.append(candidates if len({value for _, value in candidates}) == 1 else set())
            if frame == 0:
                self.operator.sleep(0.15)
        stable = answers[0] & answers[1]
        if stable:
            self._preparation_round = next(iter(stable))[1]
            self._preparation_round_context = (self._cycle_number,
                self._last_completed_battle_id, self._preparation_departure_confirmed)
            if self._session_context_tracking:
                self._record_checkpoint(observed_round=self._preparation_round)
        elif self._read_tea_preparation_pair() is not None:
            logger.info(f"[备战关卡] 幕后茶歇 round={self._preparation_round} 等级={self._level_cache}")
        logger.info(f"[备战关卡] round={self._preparation_round} OCR={texts}")
        return self._preparation_round

    def _is_final_round(self, round_label=...):
        """使用配置中的终局回合规则，默认恢复为 S1 的 3-7。"""
        return (collection_plan(self) is None
                and is_final_round(self._preparation_round if round_label is ... else round_label))

    def _opening_action_allowed(self, action):
        """仅依据已确认的当前准备回合解锁出售或刷新。"""
        self._check_stop()
        if self._is_final_round():
            return True
        config = self.opening_policy_config
        boundary = getattr(config, action + "_from_round", None)
        if boundary is None:
            return True
        current = self._read_preparation_round()
        allowed = current is not None and current >= boundary
        if not allowed:
            logger.info(f"[开局保护] action={action} round={current} from_round={boundary}；"
                        "保留过渡牌，只采购当前商店中的攻略目标")
        return allowed

    def _read_experience_progress(self, level, *, recognize_cap=False):
        if recognize_cap and level == 4 and self._using_fullscreen_demo():
            return self._read_enlarged_experience_progress(level)
        answers = []
        for frame in range(2):
            self._check_stop()
            rows = self._vision.operator_ocr(from_x=0.115, from_y=0.76, to_x=0.195, to_y=0.94,
                                     grayscale=False, confidence=0.9, trace=False)
            raw = " | ".join(str(row[1]).strip() for row in rows or ())
            progress = parse_experience_progress(raw, level=level)
            if recognize_cap:
                cap = parse_experience_cap(raw, level=level)
                if cap is True:
                    progress = (0, 0)
                elif cap is None:
                    progress = None
            answers.append(progress)
            if frame == 0:
                self.operator.sleep(0.15)
        return answers[0] if answers[0] is not None and answers[0] == answers[1] else None

    def _read_enlarged_experience_progress(self, level):
        """在两张新鲜且已认证的商店截图上读取界面的原始分数形式。"""
        from PIL import Image

        context = self._partial_store_context()
        answers, texts = [], []
        previous = None
        for attempt in range(2):
            if attempt:
                self.operator.sleep(0.15)
            self._check_stop()
            frame = self._capture_page_frame()
            if (frame is None or frame is previous or self._coin_shop_open is not True
                    or self._feature_demo.foreground(self, frame, shop=True)
                    or context != self._partial_store_context()):
                return None
            previous = frame
            crop = frame.crop(tuple(round(coordinate * dimension) for coordinate, dimension in
                                    zip(FOCUSED_LEVEL_ROI, frame.size * 2))).convert("RGB")
            crop = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
            try:
                rows = self._vision._engine_ocr(crop, minimum_confidence=0.9)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as error:
                self._check_stop()
                logger.info(f"[经验读取] 放大双帧 L={level} 第 {attempt + 1} 帧 OCR={type(error).__name__}")
                return None
            raw = " | ".join(str(row[1]).strip() for row in rows or ())
            texts.append(raw)
            progress = parse_experience_progress(raw, level=level)
            answers.append(progress if progress is not None and parse_experience_cap(raw, level=level) is False
                           and progress[1] == VERIFIED_EXPERIENCE_REQUIREMENTS[level] else None)
        if context != self._partial_store_context():
            return None
        confirmed = answers[0] if answers[0] == answers[1] else None
        logger.info(f"[经验读取] 放大双帧 L={level} OCR={texts!r} xp={confirmed}")
        return confirmed

    def _recheck_economy_evidence(self):
        """每个准备阶段只补读一次关卡和等级，未知历史不由回合反推。"""
        self._check_stop()
        if self._economy_evidence_recheck_attempted:
            return self._economy_level_rechecked
        self._economy_evidence_recheck_attempted = True
        self._economy_level_rechecked = False
        deadline = self._preparation_deadline
        if deadline is not None and time.monotonic() >= deadline:
            return False
        if not self._set_shop_open(False):
            return False
        self._preparation_round = None
        previous_attempts = self._round_read_attempts
        self._round_read_attempts = 0
        try:
            current_round = self._read_preparation_round()
        finally:
            # 保险补读不重新授予常规关卡读取额度。
            self._round_read_attempts = max(previous_attempts, 2)
        self._check_stop()
        if deadline is not None and time.monotonic() >= deadline:
            return False
        if not self._set_shop_open(True):
            return False
        self._invalidate_level()
        level = self.get_level()
        self._economy_level_rechecked = (current_round is not None and level is not None
            and (deadline is None or time.monotonic() < deadline))
        logger.info(f"[经济复核] round={current_round} L={level} "
                    f"confirmed={self._economy_level_rechecked} "
                    f"battle_lower_bound={self._confirmed_battle_lower_bound}；本准备阶段最多一次")
        return self._economy_level_rechecked

    def _economy_context(self, level, coins):
        # 只有可能触发永久金币阶段升级时，才需要第二次读取。
        # 普通决策仅使用一次真实的动作后余额。
        self._check_stop()
        if coins is None:
            return None
        baseline = select_economy_stage(self.economy_config,
            confirmed_battle_count=self._confirmed_battle_count,
            confirmed_battle_lower_bound=getattr(self, "_confirmed_battle_lower_bound", 0),
            recheck_level_lower_bound=getattr(self, "_economy_level_rechecked", False),
            previous_index=self._economy_stage_index, current_level=level)
        confirmed_coins = None
        if any(stage.upgrade_gold is not None and coins >= stage.upgrade_gold
               for stage in self.economy_config.stages[baseline.index + 1:]):
            self.operator.sleep(0.1)
            confirmed_coins = self.get_coins()
            if confirmed_coins != coins:
                logger.warning(f"[经济决策] 金币读数冲突={coins}/{confirmed_coins}；复读后继续，不中止任务")
                reread = self.get_coins()
                stable = reread is not None and reread == confirmed_coins
                coins = reread if reread is not None else confirmed_coins if confirmed_coins is not None else coins
                confirmed_coins = coins if stable else None
        self._economy_balance = coins
        selected = select_economy_stage(self.economy_config,
            confirmed_battle_count=self._confirmed_battle_count,
            confirmed_battle_lower_bound=getattr(self, "_confirmed_battle_lower_bound", 0),
            recheck_level_lower_bound=getattr(self, "_economy_level_rechecked", False),
            coins=coins, confirmed_coins=confirmed_coins,
            previous_index=self._economy_stage_index, current_level=level)
        if selected.index != self._economy_stage_index:
            if not self._record_checkpoint(active_economy_stage_index=selected.index):
                return None
            self._economy_stage_index = selected.index
        stage = self.economy_config.stages[selected.index]
        searching_main = bool(self.main_c and not self.main_c_first_fielded_confirmed
            and level is not None and level >= self.main_c_search_level)
        target = stage.target_level
        if self.main_c and not self.main_c_first_fielded_confirmed and level is not None and level < self.main_c_search_level:
            target = min(target, self.main_c_search_level)
        reserve = self.main_c_search_min_coins if searching_main else stage.reserve_gold
        self._all_in_decision = None
        if self.economy_config.all_in_round is not None:
            current_round = self._read_preparation_round()
            progress = None
            if (current_round is not None and current_round >= self.economy_config.all_in_round
                    and level < self.economy_config.stages[-1].target_level):
                progress = self._read_experience_progress(level)
            self._all_in_decision = evaluate_all_in_policy(self.economy_config,
                current_round=current_round, level=level, coins=coins,
                experience_current=progress[0] if progress else None,
                experience_required=progress[1] if progress else None,
                xp_cost=self._read_action_cost("experience"))
            decision = self._all_in_decision
            if decision.enabled:
                target, reserve, searching_main = decision.target_level, 0, False
            logger.info(f"[全额运营] round={current_round} L={level} target={decision.target_level} "
                        f"gold={coins} xp={progress} cost={decision.upgrade_cost} reason={decision.reason}")
        return selected, target, reserve, searching_main

    def _economy_unmet_goals(self):
        goals = self._purchase_goals()
        for name, stars in self._role_purchase_goals().items():
            goals[name] = max(goals.get(name, 0), stars)
        unmet = {}
        unknown = any(observation_identity(o) is None for slots in self._observations.values() for o in slots)
        for name, stars in goals.items():
            owned = [o for slots in self._observations.values() for o in slots
                     if o.state == SlotState.KNOWN and observation_identity(o) is not None
                     and o.character.name == name]
            if any(type(o.stars) is int and o.stars >= stars for o in owned):
                continue
            if owned and any(o.stars is None for o in owned):
                unknown = True
            unmet[name] = stars
        return unmet, unknown and bool(unmet)

    def _fullscreen_purchase_baseline(self, offer):
        if (not isinstance(offer, FullscreenShopOffer) or not self._layout_valid
                or self._bench_dirty or self._dirty_slots or self._purchase_pending_names
                or self._pending_move is not None or self._placement_pending or self._form_change_pending
                or self._runtime_node_pending or self._selection_event_pending is not None
                or self._equipment_choice_pending is not None):
            return None
        baseline = {area: tuple(slots) for area, slots in self._observations.items()}
        if not all(observation_identity(obs) is not None for slots in baseline.values() for obs in slots):
            return None
        spaces = sum(obs.state == SlotState.EMPTY for obs in baseline["in_hand"])
        return dict(baseline=(self._layout_revision, baseline), epoch=offer.context[-1],
                    spaces=spaces, expected={}, reason=None)

    def _recheck_fullscreen_purchase_batch(self, names, scope):
        if scope is None:
            return self._recheck_purchased_characters(names)
        same_epoch = scope["epoch"] == getattr(self, "_reward_transaction_epoch", 0)
        exact = same_epoch and names == scope["expected"].keys()
        self._purchase_scan_baseline = scope["baseline"] if exact else (None, {})
        try:
            if exact:
                return self._recheck_purchased_characters(names, expected_copies=scope["expected"])
            if same_epoch:
                from .fullscreen_board import transaction_enabled

                if transaction_enabled(self):
                    return self._recheck_purchased_characters(names, pair_baseline=scope["baseline"])
            return self._recheck_purchased_characters(names)
        finally:
            self._purchase_scan_baseline = None

    def _recheck_purchased_characters(self, names, *, allow_verified_absent=(), expected_copies=None,
                                     pair_baseline=None):
        previous = getattr(self, "_fullscreen_independent_inventory", False)
        self._fullscreen_independent_inventory = True
        try:
            options = {} if pair_baseline is None else {"pair_baseline": pair_baseline}
            confirmed = self._recheck_purchased_characters_independently(names,
                allow_verified_absent=allow_verified_absent, expected_copies=expected_copies, **options)
        finally:
            self._fullscreen_independent_inventory = previous
        if confirmed and getattr(getattr(self, "_feature_demo", None), "collection", None) is not None:
            self._collect_verified_inventory_details(*(
                (area, index, observation) for area in ("off_field", "on_field", "in_hand")
                for index, observation in enumerate(self._observations[area])
                if observation.character is not None and observation.character.name in names))
        return confirmed

    # Yukki/ssyb：批量棋盘观测只提交已核实的槽位，缺口由原逐槽读取补齐。
    def _recheck_fullscreen_purchase_board(self, names, before, expected_copies, allow_verified_absent, *, handoff=False):
        from .fullscreen_board import (publish_transaction_slot, read_transaction_slots,
                                       transaction_enabled)

        if not transaction_enabled(self):
            return False
        demo = self._feature_demo
        started = time.monotonic()
        slots, observed, supplemental = {}, {}, {}
        reused_slots = 0
        detail_requested_slots = 0

        def finish(reason):
            applied = reason in {"dual_frame_confirmed", "mixed_inventory_confirmed"}
            demo.emit("fullscreen_purchase_board_recheck", context=demo.comparison_context(self),
                run_id=demo.collection_run(self),
                scope="post_purchase_handoff" if handoff else "post_purchase_inventory",
                outcome="hit" if applied else "fallback", reason=reason,
                units=sorted(names), requested_slots=len(slots), confirmed_slots=len(observed), reused_slots=reused_slots,
                detail_requested_slots=detail_requested_slots, detail_confirmed_slots=len(supplemental),
                elapsed_ms=round((time.monotonic() - started) * 1000, 2))
            return applied

        if (not names or not self._backend_identity_ready() or self._purchase_pending_names - names
                or self._pending_move is not None or self._placement_pending or self._form_change_pending
                or self._runtime_node_pending or self._selection_event_pending is not None
                or self._equipment_choice_pending is not None or getattr(demo, "collection", None) is not None):
            return finish("transaction_context_unconfirmed")

        current = {(area, index): slot for area, units in self._observations.items()
                   for index, slot in enumerate(units)}
        baseline = ({(area, index): slot for area, units in before.items() for index, slot in enumerate(units)}
                    if before is not None else current)
        if (baseline.keys() != current.keys() or any(observation_identity(slot) is None for slot in baseline.values())
                or any(old is not current[key] and getattr(old.character, "name", None) not in names
                       for key, old in baseline.items())):
            return finish("inventory_baseline_unconfirmed")

        def equivalents(inventory):
            counts = dict.fromkeys(names, 0)
            for slot in inventory.values():
                name = getattr(slot.character, "name", None)
                if name in counts:
                    if type(slot.stars) is not int or not 1 <= slot.stars <= 3:
                        return None
                    counts[name] += 3 ** (slot.stars - 1)
            return counts

        if expected_copies is not None:
            allowed_counts = {name: {count} for name, count in expected_copies.items()}
        elif before is not None and (counts := equivalents(baseline)) is not None:
            # 这条路径也可为未确认的奖励回合采购独立读库存。实际变化仍由调用方归因。
            allowed_counts = {name: ({count + 1} if name in self._confirmed_purchase_names
                                     else {count, count + 1}) for name, count in counts.items()}
        elif before is None and all(name in self._confirmed_purchase_names
                and type(self._purchase_before_copies.get(name)) is int for name in names):
            allowed_counts = {name: {self._purchase_before_copies[name] + 1} for name in names}
        else:
            return finish("purchase_count_unconfirmed")

        supports = {("off_field", index) for index in self._backend_support_slots}
        if any(key not in current or self._slot_needs_scan(*key) for key in supports):
            return finish("support_observation_expired")

        def needs_fresh_evidence(key, slot):
            if (before is None or slot is not baseline[key] or key in self._dirty_slots
                    or not self._complete_slot_observation(slot) or slot.state != SlotState.KNOWN
                    or slot.character.name in names):
                return True
            # 原增量读取保留无关且证据齐全的备战角色。定向采购也保留与该交易无关、证据仍有效的场上角色。
            return key[0] != "in_hand" and expected_copies is None and self._slot_needs_scan(*key)

        slots = {key: slot for key, slot in current.items()
                 if key not in supports and needs_fresh_evidence(key, slot)}
        reused_slots = len(current) - len(slots)
        pair_started = time.monotonic()
        observed = read_transaction_slots(self, "purchase_handoff_inventory" if handoff else "purchase_inventory",
            tuple(slots),
            allowed_pending=("_shopping_active", "_purchase_pending_names", "_fullscreen_independent_inventory",
                             "_reward_fast_active"))
        if (not observed or observed.keys() - slots.keys()
                or any(after.slot_index != index or not self._complete_slot_observation(after)
                       or after.occupied is not (after.state in (SlotState.KNOWN, SlotState.ITEM))
                       for (_, index), after in observed.items())):
            return finish("dual_frame_incomplete")

        def unrelated_changed(key, after):
            old = baseline[key]
            old_name, new_name = (getattr(slot.character, "name", None) for slot in (old, after))
            return ((observation_identity(old) != observation_identity(after) or old.stars != after.stars)
                    and (any(name is not None and name not in names for name in (old_name, new_name))
                         or old.state in (SlotState.LOCKED, SlotState.ITEM)
                         or after.state in (SlotState.LOCKED, SlotState.ITEM)))

        if any(unrelated_changed(key, after) for key, after in observed.items()):
            return finish("unrelated_inventory_changed")
        missing = tuple(key for key in slots if key not in observed)
        if missing:
            # 没有已确认采购时，沿用原收据恢复流程。
            if not names <= self._confirmed_purchase_names:
                return finish("dual_frame_incomplete")
            detail_requested_slots = len(missing)
            for key, observation, observed_at in self._read_purchase_inventory_gaps(missing):
                if unrelated_changed(key, observation):
                    return finish("unrelated_inventory_changed")
                supplemental[key] = (observation, observed_at)
            if len(supplemental) != len(missing):
                return finish("mixed_inventory_incomplete")
            if time.monotonic() - pair_started >= self.preparation_budget["field_refresh_seconds"]:
                return finish("mixed_inventory_expired")

        inventory = {**current, **observed,
                     **{key: result for key, (result, _) in supplemental.items()}}
        actual = equivalents(inventory)
        if actual is None or any(name not in allowed_counts or count not in allowed_counts[name]
                or (count == 0 and name not in allow_verified_absent) for name, count in actual.items()):
            return finish("copy_count_unconfirmed")
        if supplemental and self._population_conflict(sum(
                area != "in_hand" and slot.state == SlotState.KNOWN for (area, _), slot in inventory.items())):
            return finish("inventory_population_conflict")

        for (area, _), slot in observed.items():
            publish_transaction_slot(self, area, slot, observed_at=pair_started)
        for (area, _), (slot, observed_at) in supplemental.items():
            publish_transaction_slot(self, area, slot, observed_at=observed_at)
        self._last_scan_completed["in_hand"] = True
        self._finish_in_hand_area()
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        self._complete_incremental_field_observation()
        return finish("mixed_inventory_confirmed" if supplemental else "dual_frame_confirmed")

    def _read_purchase_inventory_gaps(self, missing):
        """已认证的采购棋盘保持一致时，暂存原有的逐槽读取结果。"""
        areas = ("on_field", "off_field", "in_hand")

        def context():
            return (self._partial_store_context(), self._snapshot_revision, self._preparation_round,
                    getattr(self, "_preparation_id", None),
                    tuple(tuple(getattr(self, area + "_area")) for area in areas))

        expected = context()
        if getattr(self, "_fullscreen_detail_pending", False):
            return
        bench_indices = tuple(index for area, index in missing if area == "in_hand")
        bench_at = time.monotonic()
        bench = (self._read_bench_empty_observations(indices=bench_indices, record_evidence=False)
                 if bench_indices else {})
        for area, index in missing:
            if (context() != expected or not self._backend_identity_ready() or self._coin_shop_open is not False
                    or getattr(self, "_shop_close_receipt", None)
                    or getattr(self, "_fullscreen_detail_pending", False)):
                return
            self._check_stop()
            slot, observed_at = (bench.get(index), bench_at) if area == "in_hand" else (None, None)
            if slot is None:
                previous = self._observations[area][index]
                if previous.state in {SlotState.LOCKED, SlotState.ITEM}:
                    return
                observed_at = time.monotonic()
                slot = self._observe_slot(area, index, count_stars=True, use_backup_ocr=area == "off_field",
                                          record_evidence=False)
            if (context() != expected or not self._backend_identity_ready() or self._coin_shop_open is not False
                    or getattr(self, "_shop_close_receipt", None)
                    or getattr(self, "_fullscreen_detail_pending", False)
                    or slot.slot_index != index or not self._complete_slot_observation(slot)
                    or slot.evidence not in {"name_match", "empty_detector", "two_empty_frames",
                                             "two_locked_frames", BENCH_ITEM_EVIDENCE}
                    or slot.occupied is not (slot.state in (SlotState.KNOWN, SlotState.ITEM))):
                return
            yield (area, index), slot, observed_at

    def _recheck_purchased_characters_independently(self, names, *, allow_verified_absent=(), expected_copies=None,
                                                   pair_baseline=None):
        """重读已购角色及新落位，复用未受影响的身份。
        基线仅适用于普通购买交易。
        事件、移动、交易基线冲突需要完整读取；单槽未知和过期仅补缺。
        """
        legacy_baseline = getattr(self, "_purchase_scan_baseline", None)
        baseline = legacy_baseline if pair_baseline is None else pair_baseline
        allow_verified_absent = set(allow_verified_absent)
        try:
            self._check_stop()
            epoch = getattr(self, "_reward_transaction_epoch", 0)
            if not self._set_shop_open(False):
                return False
            reusable = (isinstance(baseline, tuple) and len(baseline) == 2
                and (baseline is getattr(self, "_purchase_scan_baseline", None) or baseline is pair_baseline)
                and baseline[0] == self._layout_revision and self._layout_valid
                and self._pending_move is None and not self._runtime_node_pending
                and not self._form_change_pending and isinstance(baseline[1], dict)
                and (expected_copies is None or epoch == getattr(self, "_reward_transaction_epoch", 0)
                     and self._selection_event_pending is None and self._equipment_choice_pending is None)
                and all(area in baseline[1] and len(baseline[1][area]) == len(slots)
                    for area, slots in self._observations.items()))
            before = baseline[1] if reusable else None
            # 无关观测发生变化，是另一动作的证据，
            # 不能据此继续把较旧快照视为权威状态。
            if reusable:
                reusable = all(old is current or old.character is not None and old.character.name in names
                    for area, slots in self._observations.items()
                    for old, current in zip(before[area], slots))
            if (epoch == getattr(self, "_reward_transaction_epoch", 0) and (baseline is None or reusable)
                    and self._recheck_fullscreen_purchase_board(names, before, expected_copies, allow_verified_absent)):
                return True
            if pair_baseline is not None:
                # 完整的两张棋盘帧可用来证实合成。复核失败时继续走原有的完整库存恢复。
                baseline, reusable, before = legacy_baseline, False, None
            self._complete_incremental_field_observation()
            missing_marker = self._field_observed_at is None
            full_scan = ((baseline is not None and not reusable) or not self._layout_valid
                         or bool(allow_verified_absent))
            performed_full_scan = False
            actual_conflict = False
            if missing_marker and not full_scan:
                logger.info("[购后增量核实] 缺全场完成标记，按真实逐槽收据补缺；不作废未受影响观测")
            for attempt in range(2):
                self._check_stop()
                scoped = expected_copies is not None and reusable and not full_scan and attempt == 0
                if not scoped and not full_scan and self._layout_valid:
                    now = time.monotonic()
                    expired_support = tuple(index for index in self._backend_support_slots
                        if self._slot_needs_scan("off_field", index, now))
                    if expired_support:
                        # 单槽读取只返回支援缓存，不能刷新其双帧认证时间。
                        # 沿用本次两轮补读额度，先从当前准备页重新认证后台。
                        revision = self._layout_revision
                        support_slots = frozenset(self._backend_support_slots)
                        logger.info(f"[购后支援复核] 过期槽={expired_support}，重新认证后台双帧")
                        self.refresh_backend_character(equip=False, recover_layout=True)
                        if not self._layout_valid:
                            self._purchase_pending_names.update(names)
                            return False
                        if (self._layout_revision != revision
                                or frozenset(self._backend_support_slots) != support_slots
                                or self._backend_unknown_slots):
                            # 几何或支援身份发生变化时，旧交易基线不能授权复用。
                            full_scan, reusable = True, False
                incremental = reusable and not full_scan and attempt == 0
                pass_before = {area: tuple(slots) for area, slots in self._observations.items()}
                vacancies = self._read_bench_empty_observations()
                if incremental and any(before["in_hand"][index].state == SlotState.KNOWN
                        and before["in_hand"][index].character.name not in names for index in vacancies):
                    # 购买不可能使无关的已占用槽位消失。
                    full_scan, incremental = True, False
                    scoped = False
                    actual_conflict = True
                if full_scan:
                    # 不明来源变化不能只切换局部循环标志；撤销旧布局/身份，
                    # 重建真实后台坐标后再读取所有场上角色及备战席。
                    self._invalidate_roster_evidence("purchase_recheck_conflict")
                    self.refresh_character(equip=False, recover_layout=True)
                    performed_full_scan = True
                    vacancies = self._read_bench_empty_observations()
                elif not self._layout_valid:
                    # 仅重建当前后台；前台和备战席的独立真实收据仍然保留。
                    self.refresh_backend_character(equip=False, recover_layout=True)
                # 完整身份扫描仍必须遵守当前锁定槽位；
                # 点击它们不会出现角色面板。
                overrides = {index: obs for index, obs in vacancies.items()
                             if not full_scan or obs.state in (SlotState.LOCKED, SlotState.ITEM)}
                if incremental:
                    for index, old in enumerate(before["in_hand"]):
                        if (index not in overrides and old is self._observations["in_hand"][index]
                                and old.state == SlotState.KNOWN and observation_identity(old) is not None
                                and old.character.name not in names and type(old.stars) is int
                                and 1 <= old.stars <= 3
                                and ("in_hand", index) not in self._dirty_slots):
                            overrides[index] = old
                    reused = sum(obs.state == SlotState.KNOWN for obs in overrides.values())
                    logger.info(f"[购后增量核实] 复用未变化角色={reused}，批量确认空位={len(vacancies)}，"
                                f"备战席需读身份星级={len(self.in_hand_area) - len(overrides)}")
                elif attempt and not full_scan:
                    # 上一次补读中已经确认的角色不因另一格 UNKNOWN 而重读。
                    for index, old in enumerate(self._observations["in_hand"]):
                        if (index not in overrides and self._complete_slot_observation(old)
                                and not self._slot_needs_scan("in_hand", index)):
                            overrides[index] = old
                backend_indices = set()
                for area in ("on_field", "off_field"):
                    for index, obs in enumerate(self._observations[area]):
                        historical = getattr(self, area + "_character")[index]
                        character = obs.character or historical
                        if (not full_scan and ((area, index) in self._dirty_slots
                                or character is not None and character.name in names
                                or not scoped and self._slot_needs_scan(area, index, time.monotonic()))):
                            if area == "off_field":
                                backend_indices.add(index)
                                continue
                            observed = self._observe_slot(area, index, count_stars=True,
                                use_backup_ocr=area == "off_field")
                            self._set_observation(area, observed)
                if backend_indices:
                    # 逐角色 OCR 前，用两张共用的新帧确认后台空槽。其他收据沿用原观测时间。
                    revision = self._layout_revision
                    self.get_off_field_area(force=True, equip=False, indices=backend_indices)
                    if not self._layout_valid or self._layout_revision != revision:
                        self._purchase_pending_names.update(names)
                        logger.warning("[购后补读] 后台布局已变化，保留交易凭据，等待当前布局复核")
                        return False
                self._bench_scan_overrides = overrides
                try:
                    self.get_in_hand_area(True)
                finally:
                    self._bench_scan_overrides = None
                self._check_stop()
                self._reconcile_purchase_pending()
                self._complete_incremental_field_observation()
                # 局部重试仍与交易前的已知身份比较；UNKNOWN 恢复为原身份不是新变化。
                comparison = before if reusable and not performed_full_scan else pass_before
                unexpected = not full_scan and any(observation_identity(old) is not None
                    and observation_identity(obs) is not None
                    and observation_identity(old) != observation_identity(obs)
                    and (old.character is not None and old.character.name not in names
                         or obs.character is not None and obs.character.name not in names)
                    for area, slots in self._observations.items()
                    for old, obs in zip(comparison[area], slots))
                actual_conflict = bool(unexpected)
                matches = {name: [obs for slots in self._observations.values() for obs in slots
                    if obs.character is not None and obs.character.name == name] for name in names}
                exact = expected_copies is None or all(self._held_purchase_copies(name) == count
                    for name, count in expected_copies.items())
                if (not unexpected and exact and not self._bench_dirty and all(observation_identity(obs) is not None
                        for obs in self._observations["in_hand"]) and all(
                        (all(obs.state == SlotState.KNOWN and observation_identity(obs) is not None
                             and type(obs.stars) is int for obs in matches[name]) if matches[name] else
                          name in allow_verified_absent and performed_full_scan and self._layout_valid
                         and self._backend_identity_ready()
                         and self._held_purchase_copies(name) == 0
                         and all(self._complete_slot_observation(obs) and (area, index) not in self._dirty_slots
                             for area, slots in self._observations.items()
                             for index, obs in enumerate(slots))) for name in names)
                        and (scoped or all(not self._slot_needs_scan(area, index, time.monotonic())
                            for area in ("on_field", "off_field")
                            for index in range(len(self._observations[area]))))):
                    if scoped:
                        logger.info(f"[购后库存] 局部独立确认={expected_copies}")
                    return True
                stale = [(area, index) for area in ("on_field", "off_field")
                         for index in range(len(self._observations[area]))
                         if self._slot_needs_scan(area, index)]
                unknown = [(area, index) for area, slots in self._observations.items()
                           for index, obs in enumerate(slots)
                           if not self._complete_slot_observation(obs)]
                logger.info(f"[购后补读] 尝试={attempt + 1}/2 身份冲突={actual_conflict} "
                            f"布局确认={self._layout_valid} 缺身份星级={unknown} 失效或过期槽={stale}")
                full_scan = actual_conflict or scoped
                if attempt == 0:
                    if scoped:
                        logger.info(f"[购后库存] 局部复核未完成，恢复完整识别；份数相符={exact} 身份冲突={unexpected}")
                    else:
                        logger.info("[购后增量核实] " + ("发现无关角色身份冲突，恢复完整识别"
                            if actual_conflict else "仅补读未确认或过期槽，保留其余真实观测"))
                    self._check_stop()
                    self.operator.sleep(0.3)
            # 让外层恢复路径仍能看到未解决的交易。
            if actual_conflict:
                self._invalidate_roster_evidence("purchase_recheck_unresolved_conflict")
            self._purchase_pending_names.update(names)
            return False
        finally:
            self._bench_scan_overrides = None
            self._purchase_scan_baseline = None

    def _economy_upgrade_gate(self, level, unmet):
        """区分可采购补齐的业务缺口与缺失证据。"""
        gate = self.formation_config.upgrade_gate if self.formation_config else None
        decision = stage_upgrade_allowed(self.formation_config, self._observations, level, self._observed_prices)
        if decision.allowed:
            return True, False, False, decision.reason
        if gate is None or level is None:
            return None, None, False, decision.reason
        field = [o for area in ("on_field", "off_field") for o in self._observations[area]]
        bench = self._observations["in_hand"]
        unknown_field = any(observation_identity(o) is None for o in field)
        actionable = needs_prepare = False
        for name, stars in gate.fielded.items():
            owned = [o for o in field + bench if o.state == SlotState.KNOWN and o.character.name == name]
            if any(observation_identity(o) is None or o.stars is None for o in owned):
                return None, None, False, "upgrade_gate_stars_unknown"
            if any(o.state == SlotState.KNOWN and o.character.name == name and o.stars >= stars for o in field):
                continue
            if unknown_field:
                return None, None, False, "upgrade_gate_roster_unknown"
            needs_prepare |= any(o.state == SlotState.KNOWN and o.character.name == name and o.stars >= stars for o in bench)
            actionable |= name in unmet
        for name, price in gate.prices.items():
            if name not in self._observed_prices:
                return None, None, False, "upgrade_gate_price_unknown"
            present = any(o.state == SlotState.KNOWN and o.character.name == name for o in field)
            if present and self._observed_prices[name] >= price:
                continue
            if unknown_field:
                return None, None, False, "upgrade_gate_roster_unknown"
            # 场上角色的备战区副本属于合成材料。
            needs_prepare |= not present and any(
                o.state == SlotState.KNOWN and o.character.name == name for o in bench)
            actionable |= name in unmet
        counts = confirmed_trait_counts(self.formation_config, self._observations)
        for trait, count in gate.traits.items():
            if counts.get(trait, 0) >= count:
                continue
            if unknown_field:
                return None, None, False, "upgrade_gate_traits_unknown"
            field_names = {o.character.name for o in field if o.state == SlotState.KNOWN}
            members = {name for name, traits in self.formation_config.traits.items()
                       if trait in traits and name not in field_names}
            needs_prepare |= any(o.state == SlotState.KNOWN and o.character.name in members for o in bench)
            actionable |= bool(members & unmet.keys())
        return False, actionable, needs_prepare, decision.reason

    def _economy_space_safe(self, unmet):
        if any(o.state == SlotState.EMPTY and observation_identity(o) is not None for o in self._observations["in_hand"]):
            return True
        # 备战区满员时，只有明确观测到可合成，才允许接收新卡。
        for name in unmet:
            counts = {}
            for slots in self._observations.values():
                for o in slots:
                    if o.state == SlotState.KNOWN and observation_identity(o) is not None and o.character.name == name:
                        counts[o.stars] = counts.get(o.stars, 0) + 1
            if counts.get(1, 0) >= 2:
                return True
        if any(observation_identity(o) is None for o in self._observations["in_hand"]):
            return None
        return False

    def _confirm_experience_batch(self, before_level, before_progress, before_coins, price, planned):
        previous = None
        for read in range(2):
            self._check_stop()
            level = self.get_level()
            progress = self._experience_progress_at_level(level) if type(level) is int else None
            coins = self.get_coins()
            accepted = None
            if reliable_balance(self._last_coin_observation, coins):
                accepted = confirmed_experience_presses(before_level=before_level,
                    before_progress=before_progress, before_coins=before_coins, level=level,
                    progress=progress, coins=coins, price=price, planned=planned)
            receipt = (level, progress, coins, accepted)
            # 完整收据需证明每一次按键。确认次数较少时，要待新观测一致后才允许补发。
            if accepted is not None and (accepted == planned or receipt == previous):
                logger.info(f"[经验连按] 已确认 {accepted}/{planned} 次，"
                            f"等级={level} 经验={progress} 金币={coins}")
                return receipt
            previous = receipt
            if read == 0:
                self.operator.sleep(0.3)
                self._invalidate_level()
        logger.warning(f"[经验连按] 结果未能核对：发送={planned} "
                       f"输入前={(before_level, before_progress, before_coins)} "
                       f"读回={(level, progress, coins)} 单价={price}；结束本轮购物")
        return None

    def _read_coins_after_action(self, before, cost, action):
        """对付费和免费读数排序，其他变化仍保留观测余额。"""
        ledger = getattr(self, "_reward_fast_page_ledger", None) or {}
        if action != "purchase" and ledger.get("pending") is not None:
            self._mark_reward_transaction_context_change("later_spending:" + action)
        coins = self.get_coins()
        change = validate_coin_change(before, coins, expected_spend=cost, allow_zero=True)
        if coins is None or change.accepted is not False:
            return coins
        first = self._last_coin_observation
        self.operator.sleep(0.1)
        reread = self.get_coins()
        second = self._last_coin_observation
        # 注入或测试读取器可能提供整数，而没有 OCR 证据。
        # 此时绝不复用其他输入留下的过期观测。
        if (first is not None and second is not None and first.value == coins
                and second.value == reread):
            chosen = choose_coin_read((first, second), before=before,
                expected_spend=cost, allow_zero=True)
            coins = chosen.value if chosen.value is not None else reread
            self._last_coin_observation = chosen
        elif reread is not None:
            coins = reread
        self._last_coins_read = coins
        actual = before - coins if type(before) is int and type(coins) is int else None
        logger.warning(f"[金币校验] action={action} expected={cost} actual={actual} "
            f"before={before} after={coins} reread={reread}；记录差异并按现场余额继续")
        return coins

    def _confirm_completed_battle(self, evidence):
        if not self._pending_battle_id or not self._battle_entry_confirmed:
            return False
        battle_id = self._pending_battle_id
        if self._session_store is not None:
            if not self._session_store.confirm_battle(battle_id):
                # 使用同一 ID 重试，绝不通过第二笔交易推进。
                if not self._session_store.confirm_battle(battle_id):
                    self._fail_battle("battle_checkpoint_not_saved")
            checkpoint = self._session_store.checkpoint
            self._confirmed_battle_count = checkpoint.confirmed_battle_count
            self._confirmed_battle_lower_bound = checkpoint.confirmed_battle_lower_bound
            self._equipment_battles_since_check = checkpoint.equipment_battles_since_check
        else:
            if self._confirmed_battle_count is not None:
                self._confirmed_battle_count += 1
            self._confirmed_battle_lower_bound += 1
            self._equipment_battles_since_check += 1
        self._last_completed_battle_id = battle_id
        self._pending_battle_id = None
        self._battle_entry_confirmed = False
        logger.info(f"[真实战斗] id={battle_id} confirmed={self._confirmed_battle_count} "
                    f"lower_bound={self._confirmed_battle_lower_bound} "
                    f"equipment_since_check={self._equipment_battles_since_check} evidence={evidence}")
        return True

    def _equipment_others_available(self):
        return (self.equipment_config is not None and self._preparation_round is not None
                and self._preparation_round >= self.equipment_config.others_from_round)

    def _equipment_due(self):
        if self.equipment_config is not None:
            self._read_preparation_round()
            if self._equipment_others_available() and not self._equipment_others_checked:
                return True
        if self.equipment_interval_battles is None:
            return self._equipment_dirty or self._needs_equipment_check()
        return self._equipment_battles_since_check >= self.equipment_interval_battles

    def _credit_shopping_time(self):
        """购物期间暂停准备阶段限制；棋盘清理期间不暂停。"""
        started = getattr(self, "_shopping_clock_started", None)
        if started is None:
            return
        elapsed = time.monotonic() - started
        if self._preparation_deadline is not None:
            self._preparation_deadline += elapsed
        if self._formation_deadline is not None:
            self._formation_deadline += elapsed
        self._shopping_clock_started = None

    def _held_purchase_copies(self, name):
        """仅从真实且已核对的观测统计等价一星副本数。"""
        copies = 0
        for slots in self._observations.values():
            for obs in slots:
                if observation_identity(obs) is None:
                    return None
                if obs.state == SlotState.KNOWN and obs.character.name == name:
                    if type(obs.stars) is not int or not 1 <= obs.stars <= 3:
                        return None
                    copies += 3 ** (obs.stars - 1)
        return copies

    def _demand_cycle_goals(self, cycle):
        return {name: stars for name, stars in cycle.get("goals", {}).items()
                if cycle["before"][name] + cycle["receipts"].get(name, 0) < 3 ** (stars - 1)}

    def _settle_demand_purchases(self, cycle, progress, *, replenished_name=None, partial_name=None):
        """将本轮购买用于布阵或经验门槛前，先观测这一轮购物结果。"""
        receipts = cycle.get("receipts", {})
        if not receipts:
            return
        self._check_stop()
        exact_name = replenished_name or partial_name
        logger.info(f"[搜牌结算] 统一复核持有和合成：{receipts}")
        self._purchase_scan_baseline = cycle.get("baseline")
        try:
            if not self._recheck_purchased_characters(set(receipts)):
                reason = ("purchase_not_confirmed" if exact_name
                          else self._purchase_recheck_failure_reason())
                self._purchase_pending_names.update(receipts)
                progress.update(result=ActionResult.INDETERMINATE, reason=reason)
                return
        finally:
            self._purchase_scan_baseline = None
        progress["closed"] = True
        def holdings_match():
            for name, count in receipts.items():
                actual = self._held_purchase_copies(name)
                if name == exact_name and actual != cycle["before"][name] + count:
                    return False
                if actual is None or (name not in cycle["transformed"]
                        and actual < cycle["before"][name] + count):
                    return False
            return True

        if not holdings_match():
            logger.info("[搜牌结算] 持有份数与采购记录不符，完整复核一次前后台和备战席")
            self._purchase_scan_baseline = (None, {})
            try:
                confirmed = self._recheck_purchased_characters(set(receipts))
            finally:
                self._purchase_scan_baseline = None
            if not confirmed or not holdings_match():
                self._purchase_pending_names.update(receipts)
                reason = ("purchase_not_confirmed" if exact_name
                          else self._purchase_recheck_failure_reason())
                progress.update(result=ActionResult.INDETERMINATE, reason=reason)
                return
        if replenished_name:
            logger.info(f"[商店恢复] {replenished_name} 已通过扣款、原槽补牌与库存复核")
        progress["purchases"] += sum(receipts.values())
        if self._is_final_round():
            # 库存确认和首次上场分别记账。此处只可结清本周期已经核实的收据。
            self._purchase_pending_names.difference_update(receipts)
            names = getattr(self, "_final_purchase_names", set())
            names.update(receipts)
            self._final_purchase_names = names
            self._post_purchase_placement_pending = True
        cycle.clear()
        self._record_checkpoint(phase="preparation", pending_actions=[])

    def _purchase_demand_page(self, offer, *, max_attempts, max_purchases,
                              skipped_slots, progress, cycle=None, defer=False,
                              spendable_coins=None, transaction_coins=None,
                              verified_failed_cards=(), partial_reserve=0):
        """跨页面保留临时购买账本，在真实边界确认。
        每页结束后读取一次金币。
        角色商品消失仅允许下一次购物输入；星级门槛、布阵与出售必须依赖真实库存证据，绝不能依赖预测合成或预测空位。
        """
        progress.update(offer=offer, closed=False, coins=None, reset_offer=False,
                        result=ActionResult.CONFIRMED, reason="", stall=None)
        if getattr(offer, "external_vacancies", ()):
            progress.update(result=ActionResult.INDETERMINATE, reason="shopping_evidence_deferred")
            return
        cycle = {} if cycle is None else cycle
        partial = offer.reason.startswith("partial")
        demo = getattr(self, "_feature_demo", None)
        guarded = (partial and isinstance(offer, _ReviewedShopObservation)
                   and demo is not None and (demo.verified or demo.mode == "fullscreen"))
        if guarded and cycle.get("receipts"):
            self._settle_demand_purchases(cycle, progress)
            if not progress["reason"]:
                progress.update(result=ActionResult.INDETERMINATE, reason="partial_store")
            return
        if not cycle.get("receipts"):
            cycle.clear()
            goals, unknown = self._economy_unmet_goals()
            if unknown:
                progress.update(result=ActionResult.INDETERMINATE, reason="purchase_targets_unknown")
                return
            if (Characters.SilverWolfLV999.name in goals
                    and (not self._layout_valid or self._bench_dirty or self._dirty_slots
                         or self._purchase_pending_names)):
                progress["reason"] = "purchase_baseline_unknown"
                logger.info("[购前暂缓] 先复核库存，再为连续采购建立起始持有量")
                return
            before = {name: self._held_purchase_copies(name) for name in goals}
            if any(value is None for value in before.values()):
                progress.update(result=ActionResult.INDETERMINATE, reason="purchase_targets_unknown")
                return
            level = self.get_level()
            cycle.update(goals=goals, roles=self._role_purchase_goals(), before=before,
                receipts={}, transformed=set(),
                spaces=sum(o.state == SlotState.EMPTY and observation_identity(o) is not None
                           for o in self._observations["in_hand"]),
                gate=self._economy_upgrade_gate(level, goals), level=level,
                baseline=(self._layout_revision, {area: tuple(slots)
                          for area, slots in self._observations.items()})
                    if not self._bench_dirty and not self._dirty_slots else None)
        if partial and not guarded:
            progress.update(result=ActionResult.INDETERMINATE, reason="partial_store")
            return
        unmet = self._demand_cycle_goals(cycle)
        roles = cycle["roles"]
        targets = [c for c in offer.cards if c.character.name in unmet
                   and c.slot_index not in skipped_slots
                   and (c.slot_index, c.character.name, c.price) not in verified_failed_cards
                   and not c.character.is_locked and not c.character.is_npc and not getattr(c.character, "is_hidden", False)]
        targets.sort(key=lambda c: (
            not (c.character.name == self.main_c and not self.main_c_first_fielded_confirmed),
            c.character.name not in roles, -(c.character.priority or 0), c.slot_index))
        if partial:
            excluded = skipped_slots | {c.slot_index for c in offer.cards
                if (c.slot_index, c.character.name, c.price) in verified_failed_cards}
            guard_coins = (transaction_coins if transaction_coins is not None
                           else getattr(self._last_coin_observation, "value", None))
            if spendable_coins is not None and guard_coins != spendable_coins:
                guard_coins = None
            if demo.mode == "fullscreen" and guard_coins is not None and self.get_coins() != guard_coins:
                guard_coins = None
            chosen, guard = demo.purchase_target(self, offer, unmet, roles, excluded,
                                                 guard_coins, partial_reserve)
            if chosen not in targets:
                demo.purchase_log(self, "withheld", guard, chosen, unresolved=offer.unresolved_slots)
                progress.update(result=ActionResult.INDETERMINATE, reason="partial_store")
                return
            targets = [chosen]
        receipts = cycle["receipts"]
        starting_count = sum(receipts.values())
        settle_now = False
        reviewed_offer = isinstance(offer, (_ReviewedShopObservation, FullscreenShopOffer))
        for planned in targets:
            self._check_stop()
            card = planned
            fullscreen_offer = isinstance(offer, FullscreenShopOffer)
            if fullscreen_offer or isinstance(offer, _ReviewedShopObservation):
                if self._partial_store_context() != offer.context:
                    progress.update(offer=None, reset_offer=True)
                    settle_now = True
                    break
                reviewed_offer = True
            if reviewed_offer:
                # 购后帧重新认证仍在本页目标的名称、槽位与费用。
                card = next((current for current in offer.cards if current.slot_index == planned.slot_index
                             and current.character.name == planned.character.name
                             and (not fullscreen_offer or current.price == planned.price)), None)
                if card is None:
                    settle_now = True
                    break
            name = card.character.name
            if name not in self._demand_cycle_goals(cycle):
                continue
            if spendable_coins is not None:
                if card.price is None:
                    progress.update(result=ActionResult.INDETERMINATE, reason="unknown_purchase_cost")
                    break
                if not can_afford_purchase(spendable_coins, card.price, partial_reserve):
                    progress["reason"] = "purchase_reserve_floor"
                    break
            if progress["attempts"] >= max_attempts:
                progress["reason"] = "action_budget"
                break
            if sum(receipts.values()) - starting_count >= max_purchases:
                progress["reason"] = "purchase_budget"
                break
            if cycle["spaces"] <= 0:
                progress["reason"] = "purchase_space_blocked"
                break
            partial_evidence = demo.recheck_card(self, offer, card) if partial and cycle.get("baseline") is not None else None
            if partial and partial_evidence is None:
                demo.purchase_log(self, "withheld", "fresh_slot_or_price_unverified", card)
                progress.update(result=ActionResult.INDETERMINATE, reason="partial_store")
                return
            guard_coins = (spendable_coins if spendable_coins is not None else transaction_coins
                           if transaction_coins is not None
                           else getattr(self._last_coin_observation, "value", None))
            event_before_copies = None
            event_slot_evidence = None
            if name == Characters.SilverWolfLV999.name:
                # 本批次已有的确认记录可以累加，不能沿用标脏的槽位缓存。
                event_before_copies = cycle["before"][name] + receipts.get(name, 0)
                if not partial and purchase_inventory_signature(card, offer, event_before_copies) is None:
                    event_slot_evidence = self._mixed_silver_event_slot(offer, card, event_before_copies)
                    if event_slot_evidence is None:
                        progress["reason"] = "purchase_baseline_unknown"
                        logger.info(f"[购前暂缓] 商店槽位 {card.slot_index} 缺少完整的购前证据")
                        break
            if not partial and not (check := self._shop_purchase_input_clear(offer, card, guard_coins)):
                progress.update(result=ActionResult.INDETERMINATE, reason=check.reason)
                return
            noop_state = capture_purchase_noop_state(self, card.character)
            noop_before_copies = cycle["before"][name] + receipts.get(name, 0)
            noop_before_reading = self._last_coin_observation
            noop_before_coins = (spendable_coins if spendable_coins is not None else transaction_coins
                if transaction_coins is not None
                else getattr(noop_before_reading, "value", None))
            self._last_purchase_diagnostics = []
            self._purchase_frame_before = self._last_store_frame
            progress["coins"] = None
            if not self._record_checkpoint(phase="purchase_pending", pending_actions=[
                    f"搜牌购买复核：{name} 商店槽位{card.slot_index}"]):
                progress.update(result=ActionResult.INDETERMINATE, reason="purchase_checkpoint_failed")
                return
            self._purchase_pending_names.add(name)
            was_confirmed = name in self._confirmed_purchase_names
            self._confirmed_purchase_names.discard(name)
            progress["attempts"] += 1
            logger.info(f"[连续采购] 尝试购买 商店[{card.slot_index}] {name} 价格={card.price}")
            if partial:
                demo.purchase_log(self, "attempt", "two_live_slot_reads", card,
                                  gold=noop_before_coins, reserve=partial_reserve,
                                  unresolved=offer.unresolved_slots)
            self._bench_dirty = True
            self._invalidate_character_evidence(name, "purchase_input", level_changed=False)
            epoch = getattr(self, "_reward_transaction_epoch", 0)
            self._shop_visibility_revision += 1
            if not self.operator.click_point(*card.target, after_sleep=0.5):
                progress.update(result=ActionResult.FAILED, reason="purchase_click_failed")
                return
            self._coin_action_costs.clear()
            self._check_stop()
            self.operator.move_to(0.5, 0.5)
            if partial:
                silver_receipt = (self._silver_purchase_event_receipt(card, offer, event_before_copies,
                    partial_evidence=partial_evidence) if name == Characters.SilverWolfLV999.name else None)
                if silver_receipt is not None:
                    _, coins = silver_receipt
                    cycle["baseline"] = None  # 实际获得奖励后，观测上下文已经变化。
                    self._invalidate_level()
                    paid = True  # 已确认准确的新增库存，且所有非目标槽位的身份保持连续。
                else:
                    gone = demo.confirm_target_empty(self, card, epoch)
                    coins = self._read_coins_after_action(noop_before_coins, card.price, "purchase") if gone else None
                    paid = (gone and reliable_balance(noop_before_reading, noop_before_coins)
                            and reliable_balance(self._last_coin_observation, coins)
                            and noop_before_coins - coins == card.price
                            and epoch == getattr(self, "_reward_transaction_epoch", 0))
                if not paid:
                    demo.purchase_log(self, "unconfirmed", "target_disappearance_or_debit_unverified", card)
                    progress.update(result=ActionResult.INDETERMINATE, reason="purchase_not_confirmed")
                    return
                receipts[name] = 1
                cycle["spaces"] -= 1
                progress.update(offer=None, coins=coins, reset_offer=True)
                self._settle_demand_purchases(cycle, progress, partial_name=name)
                verified = progress["purchases"] == 1
                if verified:
                    self._confirmed_purchase_names.add(name)
                demo.purchase_log(self, "confirmed" if verified else "unconfirmed",
                    ("silver_event_slot_continuity_inventory" if silver_receipt is not None
                     else "same_slot_debit_inventory") if verified else "inventory_delta_unverified", card,
                    gold_before=noop_before_coins, gold_after=coins)
                return
            signature = set(shop_positions(offer))
            expected = signature - {(card.slot_index, name)}
            changed = unchanged = False
            paid_before_event = False
            noop_frames = []
            event_options = {"partial_evidence": event_slot_evidence} if event_slot_evidence is not None else {}
            for _ in range(2):
                self._check_stop()
                event_receipt = self._silver_purchase_event_receipt(card, offer, event_before_copies, **event_options)
                if event_receipt is not None:
                    after, progress["coins"] = event_receipt
                    changed, unchanged = True, False
                    break
                after = self._scan_store()
                noop_frames.append(after)
                if self._vision.diagnostics_enabled:
                    self._last_purchase_diagnostics = (self._last_purchase_diagnostics + [
                        purchase_diagnostic(card, offer, after, noop_before_coins, None,
                            noop_before_reading, None)])[-2:]
                self._check_stop()
                reliable = after.state in (ShopState.READY, ShopState.EMPTY) and not after.reason.startswith("partial")
                if getattr(offer, "ignored_item_slots", ()):
                    reliable = reliable and same_ignored_shop_items(offer, after)
                current = set(shop_positions(after))
                changed = reliable and current == expected
                unchanged = reliable and current == signature
                if changed:
                    if (name == Characters.SilverWolfLV999.name and type(card.price) is int and card.price > 0
                            and reliable_balance(noop_before_reading, noop_before_coins)):
                        coins = self.get_coins()
                        paid_before_event = (reliable_balance(self._last_coin_observation, coins)
                                             and noop_before_coins - coins == card.price)
                    break
                self.operator.sleep(0.3)
            if name == Characters.SilverWolfLV999.name and event_receipt is None and not paid_before_event:
                event_receipt = self._silver_purchase_event_receipt(card, offer, event_before_copies, **event_options)
                if event_receipt is not None:
                    after, progress["coins"] = event_receipt
                    changed, unchanged = True, False
            if not changed and purchase_slot_replenished(shop_signature(offer),
                    shop_signature(after), card.slot_index, name):
                coins = self.get_coins()
                if (getattr(self, "_reward_transaction_epoch", 0) != epoch
                        or not self._paid_slot_replenished(
                            card, offer, after, noop_before_coins, noop_before_reading, coins)):
                    progress.update(result=ActionResult.INDETERMINATE, reason="purchase_not_confirmed")
                    return
                receipts[name] = receipts.get(name, 0) + 1
                cycle["spaces"] -= 1
                progress.update(offer=None, coins=coins)
                self._settle_demand_purchases(cycle, progress, replenished_name=name)
                return
            if unchanged:
                observations = []
                for frame in noop_frames:
                    balance = self.get_coins()
                    if self._vision.diagnostics_enabled:
                        self._last_purchase_diagnostics = (self._last_purchase_diagnostics + [
                            purchase_diagnostic(card, offer, frame, noop_before_coins, balance,
                                noop_before_reading, self._last_coin_observation)])[-2:]
                    observations.append(purchase_noop_evidence(card, offer, frame,
                        noop_before_coins, balance, noop_before_reading, self._last_coin_observation,
                        allow_zero_unpriced=True))
                ticket = dict(card=card, before_coins=noop_before_coins,
                    before_copies=noop_before_copies, was_pending=noop_state["pending"],
                    observations=observations, state=noop_state, verified=False)
                progress["stall"] = ticket
                verified = resolve_page_purchase_noop(self, ticket)
                if ticket.get("closed"):
                    progress["closed"] = True
                if not verified:
                    progress.update(result=ActionResult.INDETERMINATE, reason="purchase_not_confirmed")
                    return
                ticket["verified"] = True
                if was_confirmed:
                    self._confirmed_purchase_names.add(name)
                progress["coins"] = balance
                if ticket.get("closed"):
                    # 免费或价格未读出的输入已用实际库存核实，旧阵容和点击目标均已作废。
                    progress["closed"] = True
                    if ticket.get("inventory_confirmed"):
                        self._confirmed_purchase_names.add(name)
                        receipts[name] = receipts.get(name, 0) + 1
                        cycle["spaces"] = max(0, cycle["spaces"] - 1)
                        cycle["baseline"] = None
                        self._purchase_pending_names.add(name)
                        progress["offer"] = None
                        logger.info(f"[连续采购] {name} 店牌尚未退场，但真实库存已确认新增；只计本次输入一份")
                    else:
                        skipped_slots.add(card.slot_index)
                        progress["offer"] = after
                        logger.info(f"[连续采购] {name} 真实库存确认未成交，退出旧页并跳过槽位{card.slot_index}")
                    if receipts:
                        self._settle_demand_purchases(cycle, progress)
                    if not receipts and not self._purchase_pending_names:
                        self._record_checkpoint(phase="preparation", pending_actions=[])
                    return
                skipped_slots.add(card.slot_index)
                offer = after
                progress["offer"] = offer
                logger.info(f"[连续采购] {name} 两帧完整牌面及可靠余额未变，已确认未成交，当前页跳过槽位{card.slot_index}")
                continue
            if changed and event_receipt is None:
                coins = self._read_coins_after_action(noop_before_coins, card.price, "purchase")
                charge = validate_coin_change(noop_before_coins, coins,
                                              expected_spend=card.price, allow_zero=card.price == 0)
                if charge.accepted is not True:
                    progress.update(result=ActionResult.INDETERMINATE, reason="purchase_not_confirmed")
                    return
                progress["coins"] = coins
            receipts[name] = receipts.get(name, 0) + 1
            if changed:
                self._confirmed_purchase_names.add(name)
            if spendable_coins is not None:
                spendable_coins = progress["coins"]
            cycle["spaces"] -= 1
            offer = after
            progress["offer"] = offer if changed else None
            if progress["reason"]:
                settle_now = True
                break
            if event_receipt is not None or (paid_before_event and self.detect_silver_wolf_lv999()):
                if changed:
                    cycle["transformed"].add(name)
                cycle["baseline"] = None
                progress["reset_offer"] = True
                self._invalidate_level()
                progress["offer"] = after if event_receipt is not None else self._scan_store()
                settle_now = True
                break
            if card.price == 0:
                # 免费成交需要闭店以真实库存补证。
                settle_now = True
                break
            if not changed:
                cycle["baseline"] = None
                settle_now = True
                break
        if partial:
            progress.update(result=ActionResult.INDETERMINATE, reason="partial_store")
        if cycle["spaces"] <= 0 and not progress["reason"]:
            progress["reason"] = "purchase_space_blocked"
        if receipts and (not defer or settle_now or progress["reason"] or cycle["spaces"] <= 0):
            self._settle_demand_purchases(cycle, progress)
        elif progress["attempts"]:
            self._check_stop()
            if progress["coins"] is None:
                progress["coins"] = self.get_coins()
            if progress["coins"] is None:
                progress.update(result=ActionResult.INDETERMINATE, reason="unknown_coins")
            logger.info(f"[连续采购] 本页结束，累计待复核={receipts} 实际金币={progress['coins']}；保留商店等待经济判断")
        if not receipts and not self._purchase_pending_names:
            self._record_checkpoint(phase="preparation", pending_actions=[])


    def _read_shopping_offer(self, offer):
        """复用当前页；识别未知时按原间隔补读一次，恢复决策留给调用方。"""
        demo = getattr(self, "_feature_demo", None)
        options = {"planning": True} if demo is not None and demo.mode == "fullscreen" else {}
        retry = {"collection_retry": True} if getattr(demo, "collection", None) is not None else {}
        if isinstance(offer, (_ReviewedShopObservation, FullscreenShopOffer)) and (
                self._partial_store_context() != offer.context):
            offer = None
        if offer is None:
            offer = self._scan_store(**options)
        if offer.state == ShopState.UNKNOWN:
            self.operator.sleep(0.3)
            offer = self._scan_store(**retry)
        if isinstance(offer, _ReviewedShopObservation) and offer.unresolved_slots and not offer.retried:
            self.operator.sleep(0.3)
            if self._partial_store_context() == offer.context:
                expected = set(offer.unresolved_slots) | {card.slot_index for card in offer.cards}
                vacancy_review = {"planning_previous": offer} if (
                    options and external_shop_vacancy_allowed(self)) else {}
                offer = self._scan_store(expected_slots=expected, **options, **retry, **vacancy_review)
            else:
                offer = self._scan_store(**retry)
        return offer

    # Yukki/ssyb：终局关店后只给已购角色一次有时限的上场收尾。
    def _finish_final_purchases(self):
        """每次终局整备只给一次机会收尾刚买到且已核实的角色。此处使用独立的绝对时限，购物耗时不会返还，恢复也不会重授。
        普通布阵和装备额度继续保持已消耗状态。
        """
        self._check_stop()
        if not self._is_final_round() or not self._preparation_budget_spent():
            return False
        if (self._purchase_pending_names or self._pending_move is not None
                or self._placement_pending or self._runtime_node_pending
                or self._selection_event_pending or self._equipment_choice_pending
                or self._form_change_pending or not self._layout_valid
                or not self._backend_identity_ready() or self._population_conflict()
                or self._dirty_slots or self._bench_dirty):
            return False
        bought = getattr(self, "_final_purchase_names", set())
        needed = {self.main_c} if self._main_c_in_hand() else set()
        for role in self._role_evaluations().values():
            if self._role_placement_unresolved(role):
                needed.update(role.bench_candidates)
        names = needed & bought
        if not names:
            return False
        context = getattr(self, "_final_finish_context", None)
        if context is None:
            context = dict(deadline=time.monotonic() + 60, attempts=0,
                           names=frozenset(names), done=False, permitted=None)
            self._final_finish_context = context
        if context["done"]:
            return False
        changed = False
        self._final_finish_active = True
        try:
            with self._page_navigation_scope(context["deadline"]):
                for _ in range(3):
                    self._check_stop()
                    if time.monotonic() >= context["deadline"] or context["attempts"] >= 3:
                        break
                    if not self._set_shop_open(False):
                        break
                    if (self._pending_move is not None or self._placement_pending
                            or self._runtime_node_pending or self._selection_event_pending
                            or self._equipment_choice_pending or self._purchase_pending_names):
                        break
                    candidates = []
                    stage = self._formation_stage()
                    if self.formation_config is not None and stage is not None:
                        planned = plan_formation_sequence(self.formation_config, stage,
                            self._observations, self.max_team_size, (self.main_c,),
                            excluded_moves=self._excluded_moves())
                        if planned:
                            m = planned[0]
                            candidates = [(m.source_area, m.source_index, m.target_area, m.target_index)]
                    else:
                        for index, obs in enumerate(self._observations["in_hand"]):
                            if obs.state != SlotState.KNOWN or obs.character.name not in context["names"]:
                                continue
                            for area, position in (("on_field", Positioning.OnField),
                                                   ("off_field", Positioning.OffField)):
                                if obs.character.position not in (position, Positioning.OnOffField):
                                    continue
                                candidates.extend(("in_hand", index, area, i)
                                    for i, target in enumerate(self._observations[area])
                                    if target.state == SlotState.EMPTY)
                    moved = False
                    for move in candidates:
                        if context["attempts"] >= 3 or time.monotonic() >= context["deadline"]:
                            break
                        area, index, target_area, target_index = move
                        obs = self._observations[area][index]
                        if (area != "in_hand" or target_area not in ("on_field", "off_field")
                                or obs.state != SlotState.KNOWN
                                or obs.character.name not in context["names"]):
                            continue
                        context["permitted"] = move
                        moved = self.swap_character_between_areas(*move)
                        context["permitted"] = None
                        changed |= moved
                        if moved or self._pending_move is not None or self._placement_pending:
                            break
                    if not moved or self._pending_move is not None or self._placement_pending:
                        break
            return changed
        finally:
            context["done"] = True
            context["permitted"] = None
            self._final_finish_active = False
            logger.info(f"[终局购后收尾] 尝试={context['attempts']}/3 主C已上场={self.main_c_first_fielded_confirmed}；不续预算")

    def _tracked_purchase_demand_page(self, offer, **kwargs):
        """仅保留未结清收据，原先排除特定副本的算法照常使用。"""
        cycle = kwargs.setdefault("cycle", {})
        # 无价采购后，开店时记录的单个余额数可能已失效。每张收据使用最近的 CoinRead，且须可靠并与输入后两次独立读数一致。
        kwargs["transaction_coins"] = None
        self._active_demand_cycle = cycle
        try:
            return self._purchase_demand_page(offer, **kwargs)
        finally:
            self._active_demand_cycle = None
            if cycle.get("receipts"):
                self._deferred_purchase_cycle = cycle
            elif getattr(self, "_deferred_purchase_cycle", None) is cycle:
                self._deferred_purchase_cycle = None

    # Yukki：异常恢复不能把未确认的额外输入并入旧账。
    def _recover_purchase_accounting(self):
        cycle = getattr(self, "_deferred_purchase_cycle", None)
        if not cycle or not cycle.get("receipts"):
            return True
        receipts = dict(cycle["receipts"])
        pending_before = set(self._purchase_pending_names)
        try:
            confirmed = self._recheck_purchased_characters(set(receipts))
        finally:
            self._purchase_pending_names.update(pending_before)
        if not confirmed:
            return False
        if (self._pending_move is not None or self._placement_pending or self._bench_dirty
                or any(self._held_purchase_copies(name) != cycle["before"][name] + count
                       for name, count in receipts.items())):
            self._purchase_pending_names.update(receipts)
            return False
        # 严格比较可避免把未确认的额外输入归到先前已确认的收据，也可保留该输入的未决状态。
        self._preparation_shop_counts["purchases"] += sum(receipts.values())
        self._purchase_pending_names.difference_update(receipts)
        if self._is_final_round():
            self._final_purchase_names.update(receipts)
        cycle.clear()
        self._deferred_purchase_cycle = None
        logger.info(f"[采购记账恢复] 已按真实库存补记且仅记一次：{receipts}")
        return True

    def _shopping_final_round(self):
        """应用攻略经济规则前，先花费最终准备阶段的金币。"""
        self._invalidate_level()
        self._shopping_active = True
        self._shopping_review_partial = True
        self._shopping_clock_started = time.monotonic()
        prior = dict(self._preparation_shop_counts)
        attempted = purchased = refreshes = experiences = 0
        result, reason = ActionResult.CONFIRMED, "final_round_gold_exhausted"
        offer = None
        skipped_slots = set()
        purchase_cycle = {}
        unchanged_refreshes = 0
        shop_opened = False
        page = dict(attempts=0, purchases=0)
        logger.info(f"[终局运营] 零保留采购，搜牌累计上限={self.FINAL_ROUND_REFRESH_LIMIT}")
        try:
            if self._purchase_pending_names:
                if not self._recheck_purchased_characters(set(self._purchase_pending_names)):
                    result, reason = ActionResult.INDETERMINATE, self._purchase_recheck_failure_reason()
            if result == ActionResult.CONFIRMED and not self._ensure_shopping_observations(force=True):
                result, reason = ActionResult.INDETERMINATE, "shopping_evidence_deferred"
            if result == ActionResult.CONFIRMED:
                self._reconcile_form_change_pending()
                if (self._pending_move is not None and not self._resolve_pending_move()
                        or self._placement_pending or self._purchase_pending_names
                        or self._form_change_pending or self._runtime_node_pending
                        or self._selection_event_pending is not None
                        or self._equipment_choice_pending is not None):
                    result, reason = ActionResult.INDETERMINATE, "shopping_evidence_deferred"
                elif not any(obs.state == SlotState.EMPTY and observation_identity(obs) is not None
                             for obs in self._observations["in_hand"]):
                    reason = "purchase_space_blocked"
                else:
                    shop_opened = self._set_shop_open(True)
                    if not shop_opened:
                        result, reason = ActionResult.INDETERMINATE, "shop_not_open"
            balance = None
            external_balance_needed = False
            while shop_opened and result == ActionResult.CONFIRMED:
                self._check_stop()
                if purchase_cycle.get("receipts") and purchase_cycle["spaces"] <= 0:
                    reason = "purchase_space_blocked"
                    break
                coins = self.get_coins() if balance is None else balance
                if external_balance_needed and not reliable_balance(self._last_coin_observation, coins):
                    coins = None
                external_balance_needed = False
                level = self.get_level()
                if level is None or coins is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_level" if level is None else "unknown_coins"
                    break
                offer = self._read_shopping_offer(offer)
                if getattr(offer, "external_vacancies", ()):
                    recovery = reload_external_shop_inventory(self, offer)
                    if recovery:
                        reason = recovery
                        if recovery != "purchase_space_blocked":
                            result = ActionResult.INDETERMINATE
                        break
                    offer = balance = None
                    external_balance_needed = True
                    purchase_cycle.clear()
                    skipped_slots.clear()
                    continue
                if offer.state == ShopState.FULL:
                    self._bench_full = True
                    reason = "purchase_space_blocked"
                    break
                if offer.state == ShopState.UNKNOWN:
                    result = ActionResult.INDETERMINATE
                    reason = "partial_store" if offer.reason == "partial_store" else "unknown"
                    break
                try:
                    self._tracked_purchase_demand_page(offer, max_attempts=5, max_purchases=5,
                        skipped_slots=skipped_slots, progress=page, cycle=purchase_cycle,
                        defer=True, spendable_coins=coins, transaction_coins=coins)
                finally:
                    attempted += page["attempts"]
                    purchased += page["purchases"]
                    page["attempts"] = page["purchases"] = 0
                if page["reason"]:
                    result, reason = page["result"], page["reason"]
                    break
                if page["closed"]:
                    reason = "purchase_inventory_settled"
                    break
                if purchase_cycle.get("receipts") and purchase_cycle["spaces"] <= 0:
                    reason = "purchase_space_blocked"
                    break
                offer = page["offer"]
                if page["coins"] is not None:
                    coins = balance = page["coins"]
                xp_cost = self._read_action_cost("experience")
                if xp_cost is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_action_cost"
                    break
                progress = (self._read_experience_progress(level, recognize_cap=True)
                            if coins >= xp_cost else None)
                progress_receipt = ((self._experience_context_key(level), progress)
                                    if progress is not None else None)
                decision = next_final_round_action(level=level, coins=coins,
                    experience_current=progress[0] if progress else None,
                    experience_required=progress[1] if progress else None,
                    level_capped=progress == (0, 0), xp_cost=xp_cost)
                logger.info(f"[终局运营] L={level} gold={coins} xp={progress} "
                            f"next_level={decision.target_level} upgrade_cost={decision.upgrade_cost} "
                            f"action={decision.action} reason={decision.reason}")
                if decision.action == "recover" or (decision.action == "save" and coins != 0):
                    result = ActionResult.INDETERMINATE if decision.action == "recover" else ActionResult.CONFIRMED
                    reason = decision.reason
                    break
                if offer is None:
                    continue
                if decision.action == "buy_xp":
                    if not (check := self._fullscreen_shop_input_clear(offer, coins, "experience")):
                        result, reason = ActionResult.INDETERMINATE, check.reason
                        break
                    observed_level, balance, count, xp_reason = self._buy_experience_batch(
                        level, coins, target_level=decision.target_level, reserve=0,
                        limit=decision.purchases, final_round=True,
                        confirmed_progress=progress_receipt, expected_price=xp_cost)
                    experiences += count
                    if xp_reason:
                        reason = xp_reason
                        break
                    if observed_level != level:
                        offer = None
                        skipped_slots.clear()
                    continue
                roll_cost = self._read_action_cost("refresh")
                if roll_cost is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_roll_cost"
                    break
                if coins < roll_cost:
                    reason = "final_round_gold_exhausted" if coins == 0 else "final_round_no_affordable_action"
                    logger.info(f"[终局运营] 剩余金币={coins}，当前商店无可买需求牌且不足刷新费用")
                    break
                if prior["refreshes"] + refreshes >= self.FINAL_ROUND_REFRESH_LIMIT:
                    reason = "final_round_refresh_limit"
                    logger.info(f"[终局运营] 已达到已确认终局搜牌上限={self.FINAL_ROUND_REFRESH_LIMIT}，"
                                f"当前页需求牌已处理，剩余金币={coins}，停止刷新")
                    break
                if offer is None:
                    continue
                signature = shop_positions(offer)
                if not (check := self._fullscreen_shop_input_clear(offer, coins, "refresh")):
                    result, reason = ActionResult.INDETERMINATE, check.reason
                    break
                # 即使确认失败，也计算此次输入；恢复不能重新授予该额度。
                if self._final_shop_state is not None:
                    self._write_final_shop_state(replace(self._final_shop_state,
                        refreshes=self._final_shop_state.refreshes + 1))
                refreshes += 1
                if not self._refresh_shop(expected_cost=roll_cost):
                    result, reason = ActionResult.FAILED, "refresh_click_failed"
                    break
                self._coin_action_costs.clear()
                self.operator.sleep(0.5)
                after = self._scan_store()
                if after.state == ShopState.FULL:
                    self._bench_full = True
                    reason = "purchase_space_blocked"
                    break
                if after.state == ShopState.UNKNOWN:
                    result, reason = ActionResult.INDETERMINATE, "unknown"
                    break
                after_coins = self._read_coins_after_action(coins, roll_cost, "refresh")
                self._coin_action_costs.pop("refresh", None)
                if after_coins is None:
                    result, reason = ActionResult.INDETERMINATE, "final_round_refresh_not_confirmed"
                    break
                new_signature = shop_positions(after)
                logger.info(f"[终局运营] 搜牌={prior['refreshes'] + refreshes}/{self.FINAL_ROUND_REFRESH_LIMIT} "
                            f"金币={coins}->{after_coins} 牌面变化={signature != new_signature}")
                if after_coins == coins:
                    unchanged_refreshes = unchanged_refreshes + 1 if signature == new_signature else 0
                    if unchanged_refreshes >= 2:
                        result, reason = ActionResult.CONFIRMED, "refresh_no_progress"
                        break
                else:
                    unchanged_refreshes = 0
                # 刷新实际花费金币时，即使商品完全相同也算进展。
                offer, balance = after, after_coins
                skipped_slots.clear()
        finally:
            self._invalidate_level()
            try:
                if sys.exc_info()[0] is None:
                    if purchase_cycle.get("receipts") and result == ActionResult.CONFIRMED:
                        page.update(result=ActionResult.CONFIRMED, reason="", closed=False)
                        self._settle_demand_purchases(purchase_cycle, page)
                        purchased += page["purchases"]
                        if page["reason"]:
                            result, reason = page["result"], page["reason"]
                    elif shop_opened and not self._set_shop_open(False):
                        self._fail_battle("shopping_shop_not_closed")
            finally:
                self._credit_shopping_time()
                self._preparation_shop_counts = dict(attempts=prior["attempts"] + attempted,
                    purchases=prior["purchases"] + purchased, refreshes=prior["refreshes"] + refreshes,
                    experiences=prior["experiences"] + experiences)
                self._shopping_active = False
                self._shopping_review_partial = False
        self._last_shopping_result = ShoppingResult(result, attempted, purchased, refreshes, experiences, reason)
        logger.info(f"[终局运营] 本次结束：{self._last_shopping_result}")
        return self._last_shopping_result

    def shopping(self):
        """先应用强制最终回合规则，再应用攻略购物规则。"""
        self._check_stop()
        collection = collection_preparation(self)
        if not self._recover_purchase_accounting():
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                reason=self._purchase_recheck_failure_reason())
            return self._last_shopping_result
        budget_spent = self._preparation_budget_spent()
        if not self._set_shop_open(False):
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                reason="final_round_page_unknown")
            return self._last_shopping_result
        # 超时豁免只能使用本准备期两张认证帧得到的回合。
        # 无来源或跨战斗的旧缓存不授权消费，重读仍消耗原有最多两次额度。
        if (budget_spent and self._preparation_round is not None
                and getattr(self, "_preparation_round_context", None) != (
                    self._cycle_number, self._last_completed_battle_id,
                    self._preparation_departure_confirmed)):
            self._preparation_round = None
        current_round = self._read_preparation_round()
        if budget_spent and not self._confirmed_final_shop_round():
            self._last_shopping_result = ShoppingResult(ActionResult.CONFIRMED,
                reason="preparation_budget_finished")
            return self._last_shopping_result
        # 无经济配置或仍有购后待确认动作，也不能绕过动态布局认证。
        if not self._layout_valid:
            self.refresh_backend_character(equip=False, recover_layout=True)
            if not self._layout_valid:
                self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                    reason="shopping_evidence_deferred")
                return self._last_shopping_result
        bench = self._observations["in_hand"]
        if (bench and not self._bench_dirty and self._pending_move is None
                and not self._placement_pending and not self._purchase_pending_names
                and all(obs.state != SlotState.EMPTY and observation_identity(obs) is not None for obs in bench)):
            # 容量已经没有余地时，不为不会发生的采购补扫其他位置。
            logger.info("[购物批次] 已确认备战席无可用空位，交回整备")
            self._last_shopping_result = ShoppingResult(ActionResult.CONFIRMED,
                reason="purchase_space_blocked")
            return self._last_shopping_result
        if self._is_final_round(current_round):
            return self._run_confirmed_final_shop_batch()
        # 商店仍处于收起状态。结清上阵拖拽后，买入才可使用腾出的备战格。
        if (self._pending_move is not None and not self._reconcile_pending_move_evidence()
                and (self._preparation_budget_spent() or not self._resolve_pending_move())):
            logger.info("[购物暂缓] 上阵拖拽尚未确认，交回整备复核")
            self._last_shopping_result = ShoppingResult(ActionResult.CONFIRMED,
                reason="pending_move_unresolved")
            return self._last_shopping_result
        if self._purchase_pending_names:
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                reason=self._purchase_recheck_failure_reason())
            return self._last_shopping_result
        if not self._ensure_shopping_observations(force=True):
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                reason="shopping_evidence_deferred")
            return self._last_shopping_result
        opening_batch = ShoppingBatch.from_observations(self._observations)
        if opening_batch is None or not opening_batch.space_safe:
            self._last_shopping_result = (
                ShoppingResult(ActionResult.INDETERMINATE, reason="purchase_targets_unknown") if opening_batch is None
                else ShoppingResult(ActionResult.CONFIRMED, reason="purchase_space_blocked"))
            return self._last_shopping_result
        if (self.economy_config is not None
                and (current_round is None or self._confirmed_battle_count is None)):
            if not self._recheck_economy_evidence():
                self._set_shop_open(False)
                self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                    reason="final_round_unknown" if current_round is None else "economy_evidence_not_confirmed")
                return self._last_shopping_result
            current_round = self._preparation_round
        if self._is_final_round(current_round):
            return self._run_confirmed_final_shop_batch()
        if self._preparation_budget_spent():
            if self._coin_shop_open is True and not self._set_shop_open(False):
                self._fail_battle("shopping_shop_not_closed")
            self._last_shopping_result = ShoppingResult(ActionResult.CONFIRMED,
                reason="preparation_budget_finished")
            return self._last_shopping_result
        if current_round is None:
            self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                reason="final_round_unknown")
            return self._last_shopping_result
        self._invalidate_level()
        attempted = purchased = refreshes = experiences = 0
        purchased_in_offer = False
        recheck_names = set(self._purchase_pending_names)
        unchanged_refreshes = 0
        skipped_purchase_cards = set()
        verified_failed_cards = getattr(self, "_shop_stall_failed_cards", set())
        self._shop_stall_failed_cards = verified_failed_cards
        result = ActionResult.CONFIRMED
        reason = "finished"
        self._shopping_clock_started = time.monotonic()
        self._shopping_active = True
        self._shopping_review_partial = True
        prior = dict(self._preparation_shop_counts)
        shop_opened = False
        self._shopping_deadline = None
        limits = dict(self.shopping_budget)
        batch = None
        batch_goals = {}
        role_goals = {}
        batch_upgrade_gate = None
        batch_gate_level = None
        batch_gate_targets = {}
        normal_exit = False
        balance = None
        skipped_page_slots = set()
        page_progress = dict(attempts=0, purchases=0)
        purchase_cycle = {}
        fullscreen_purchase_scope = None
        try:
            # 在采购输入前确认开局刷新限制。
            refresh_allowed = self._opening_action_allowed("refresh")
            shop_opened = self._set_shop_open(True)
            if not shop_opened:
                self._last_shopping_result = ShoppingResult(ActionResult.INDETERMINATE,
                    0, 0, 0, 0, "shop_not_open")
                logger.warning(f"商店本轮结束：{self._last_shopping_result}")
                return self._last_shopping_result
            # 读取与合成恢复各自拥有有限保护；
            # 动作预算仅统计购买、刷新和经验输入。
            offer = self._read_shopping_offer(None) if collection is not None else None
            offer_revision, evaluated_revision = 0, -1
            refreshed_offer = allow_mid_upgrade = False
            refresh_stalled = False
            remaining_targets = []
            self._shopping_deadline = None
            passes = 0
            external_balance_needed = False
            while passes < limits["actions"] * 4 + 10:
                passes += 1
                collection_refresh = False
                self._check_stop()
                if not recheck_names and not purchase_cycle.get("receipts"):
                    self._confirm_main_c_fielded()
                if batch is not None and not batch.space_safe:
                    reason = "purchase_space_blocked"
                    break
                if purchase_cycle.get("receipts") and purchase_cycle["spaces"] <= 0:
                    reason = "purchase_space_blocked"
                    break
                offer = self._read_shopping_offer(offer)
                if getattr(offer, "external_vacancies", ()):
                    recovery = reload_external_shop_inventory(self, offer)
                    if recovery:
                        reason = recovery
                        if recovery != "purchase_space_blocked":
                            result = ActionResult.INDETERMINATE
                        break
                    opening_batch = ShoppingBatch.from_observations(self._observations)
                    if opening_batch is None:
                        result, reason = ActionResult.INDETERMINATE, "purchase_targets_unknown"
                        break
                    if not opening_batch.space_safe:
                        reason = "purchase_space_blocked"
                        break
                    offer = batch = balance = fullscreen_purchase_scope = None
                    external_balance_needed = True
                    offer_revision += 1
                    purchased_in_offer = refreshed_offer = False
                    remaining_targets = []
                    purchase_cycle.clear()
                    skipped_page_slots.clear()
                    continue
                if offer.state == ShopState.FULL:
                    self._bench_full = True
                    reason = "purchase_space_blocked"
                    break
                if offer.state == ShopState.UNKNOWN:
                    result = ActionResult.INDETERMINATE
                    reason = "partial_store" if offer.reason == "partial_store" else "unknown"
                    break
                # 失败槽位的标记在按 F 重新开店或购买其他槽位后仍有效。只有该槽位身份变化或实际按 D 刷新才清除。
                current_signature = shop_signature(offer)
                if offer.state == ShopState.EMPTY and not offer.reason.startswith("partial"):
                    current_signature = ()
                if current_signature is not None:
                    verified_failed_cards.intersection_update(current_signature)
                    self._shop_stall_page_signature = current_signature
                level = self.get_level()
                if self.economy_config is not None and level is None:
                    # 阶段恢复与首个主力保留量都依赖等级；
                    # 绝不能按猜测的更低保留量花费。
                    self.operator.sleep(0.3)
                    self._invalidate_level()
                    level = self.get_level()
                    if level is None:
                        result, reason = ActionResult.INDETERMINATE, "unknown_level"
                        break
                coins = balance if balance is not None else self.get_coins()
                if external_balance_needed and not reliable_balance(self._last_coin_observation, coins):
                    coins = None
                external_balance_needed = False
                balance = coins
                if coins is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_coins"
                    break
                economy_context = None
                if self.economy_config is not None:
                    economy_context = self._economy_context(level, coins)
                    if economy_context is None:
                        result, reason = ActionResult.INDETERMINATE, "economy_gold_not_confirmed"
                        break
                    coins = balance = self._economy_balance
                searching_main = bool(self.main_c and not self.main_c_first_fielded_confirmed
                                      and level is not None and level >= self.main_c_search_level)
                reserve = (self.main_c_search_min_coins if searching_main else
                           (0 if self.is_overclock else self.min_coins))
                if economy_context is not None:
                    stage_selection, effective_target, reserve, searching_main = economy_context
                if batch is None and not purchase_cycle.get("receipts"):
                    batch = opening_batch
                    role_goals = self._role_purchase_goals()
                    batch_goals = dict(self._purchase_goals())
                    for name, stars in role_goals.items():
                        batch_goals[name] = max(batch_goals.get(name, 0), stars)
                    if self.economy_config is not None:
                        batch_upgrade_gate = self._economy_upgrade_gate(level, batch.missing_goals(batch_goals))
                        batch_gate_level = level
                        gate = self.formation_config.upgrade_gate if self.formation_config else None
                        if gate is not None:
                            batch_gate_targets = {name: 1 for name in gate.prices if name in batch_goals}
                            trait_counts = confirmed_trait_counts(self.formation_config, self._observations)
                            for name, traits in self.formation_config.traits.items():
                                if name in batch_goals and any(trait in traits and trait_counts.get(trait, 0) < count
                                                               for trait, count in gate.traits.items()):
                                    batch_gate_targets[name] = 1
                            batch_gate_targets.update({name: stars for name, stars in gate.fielded.items()
                                                       if name in batch_goals})
                    logger.info(f"[购物批次] 待购目标={batch.missing_goals(batch_goals)}")
                all_in = self._all_in_decision is not None and self._all_in_decision.enabled
                final_push = all_in and level < self._all_in_decision.target_level
                demo = getattr(self, "_feature_demo", None)
                verified_partial = bool(demo is not None and offer.reason.startswith("partial")
                    and (demo.verified or demo.mode == "fullscreen" and isinstance(offer, _ReviewedShopObservation)))
                if offer.reason.startswith("partial") and not verified_partial:
                    result, reason = ActionResult.INDETERMINATE, "partial_store"
                    break
                if all_in:
                    # 每个准备阶段只固定一次由余额推导的额度；
                    # 余额未变时，恢复不能重新授予额度。
                    if self._all_in_budget is None:
                        self._all_in_budget = (coins + prior["attempts"] + prior["refreshes"]
                            + prior["experiences"] + attempted + refreshes + experiences + 1)
                    for key in ("actions", "purchases", "refreshes", "experiences"):
                        limits[key] = max(limits[key], self._all_in_budget)
                logger.info(f"[搜牌预算] 首次主C搜索={searching_main} 等级={level} 金币={coins} "
                            f"有效保留={reserve} 刷新费用=按当前按钮实价识别")
                if verified_partial and recheck_names:
                    result, reason = ActionResult.INDETERMINATE, "partial_store"
                    break
                page_mode = verified_partial
                if page_mode:
                    batch = None
                    actions = prior["attempts"] + prior["refreshes"] + prior["experiences"] + attempted + refreshes + experiences
                    self._tracked_purchase_demand_page(offer,
                        max_attempts=max(0, limits["actions"] - actions),
                        max_purchases=max(0, limits["purchases"] - prior["purchases"] - purchased
                            - sum(purchase_cycle.get("receipts", {}).values())),
                        skipped_slots=skipped_page_slots, progress=page_progress,
                        # 零保留只取消储备线，仍须逐张检查实际可支付余额。
                        cycle=purchase_cycle, defer=True, spendable_coins=coins,
                        transaction_coins=coins,
                        verified_failed_cards=verified_failed_cards, partial_reserve=reserve)
                    page_attempts = page_progress["attempts"]
                    attempted += page_attempts
                    page_progress["attempts"] = 0
                    purchased_in_offer |= bool(page_attempts and purchase_cycle.get("receipts"))
                    if page_progress["coins"] is not None:
                        coins = balance = page_progress["coins"]
                    purchased += page_progress["purchases"]
                    purchased_in_offer |= page_progress["purchases"] > 0
                    page_progress["attempts"] = page_progress["purchases"] = 0
                    evaluated_revision = offer_revision
                    offer = page_progress["offer"]
                    if page_progress["reset_offer"]:
                        skipped_page_slots.clear()
                    if page_progress["closed"]:
                        shop_opened = False
                    if page_progress["reason"]:
                        result, reason = page_progress["result"], page_progress["reason"]
                        break
                    if page_progress["closed"]:
                        reason = "purchase_inventory_settled"
                        break
                    if page_progress.get("offer") is None:
                        continue
                targets = []
                for card in (() if page_mode else offer.cards):
                    char = card.character
                    card_key = (card.slot_index, char.name)
                    if ((card.slot_index, char.name, card.price) in verified_failed_cards
                            or card_key in skipped_purchase_cards
                            or char.is_locked or char.is_npc or getattr(char, "is_hidden", False)):
                        continue
                    goal = batch_goals.get(char.name, 0)
                    if goal and batch.can_buy(char.name, goal):
                        targets.append(card)
                targets.sort(key=lambda card: (
                    not (card.character.name == self.main_c and not self.main_c_first_fielded_confirmed),
                    card.character.name not in role_goals,
                    -(card.character.priority or 0), card.slot_index))
                collection_purchase = False
                if collection is not None and not targets and not page_mode and not recheck_names:
                    targets = collection.shop_targets(self, offer, coins, reserve,
                                                        skipped_purchase_cards, verified_failed_cards)
                    collection_purchase = bool(targets)
                if collection is not None:
                    collection.observe_refreshed_page(self, targets)
                evaluated_revision = offer_revision
                remaining_targets = [c.character.name for c in targets]
                actions = prior["attempts"] + prior["refreshes"] + prior["experiences"] + attempted + refreshes + experiences
                logger.info(f"[商店页] 当前版本={offer_revision} 已评估版本={evaluated_revision} "
                            f"需求={[c.character.name for c in targets]} 输入动作={actions}")
                if targets:
                    card = targets[0]
                    if prior["purchases"] + purchased >= limits["purchases"]:
                        reason = "purchase_budget"
                        break
                    if actions >= limits["actions"]:
                        reason = "action_budget"
                        break
                    if card.price is None:
                        result, reason = ActionResult.INDETERMINATE, "unknown_purchase_cost"
                        break
                    if not can_afford_purchase(coins, card.price, reserve):
                        reason = "purchase_reserve_floor"
                        break
                    prior_copies = batch.held_copies(card.character.name)
                    if not recheck_names:
                        fullscreen_purchase_scope = self._fullscreen_purchase_baseline(offer)
                    if collection_purchase:
                        if prior_copies != 0:
                            skipped_purchase_cards.add((card.slot_index, card.character.name))
                            continue
                        if not isinstance(offer, FullscreenShopOffer):
                            context = self._partial_store_context()
                            reviewed = _ReviewedShopObservation(offer.state, offer.cards, offer.reason,
                                offer.unresolved_slots, context, items=offer.items)
                            if (demo.recheck_card(self, reviewed, card) is None or self.get_coins() != coins
                                    or not reliable_balance(self._last_coin_observation, coins)
                                    or context != self._partial_store_context()):
                                skipped_purchase_cards.add((card.slot_index, card.character.name))
                                continue
                    event_slot_evidence = None
                    if card.character.name == Characters.SilverWolfLV999.name:
                        if purchase_inventory_signature(card, offer, prior_copies) is None:
                            event_slot_evidence = self._mixed_silver_event_slot(offer, card, prior_copies)
                            if event_slot_evidence is None:
                                if offer.unresolved_slots:
                                    result, reason = ActionResult.INDETERMINATE, "partial_store"
                                else:
                                    reason = "purchase_baseline_unknown"
                                logger.info(f"[购前暂缓] {card.character.name} 需要补读库存和商店证据")
                                break
                    if not (check := self._shop_purchase_input_clear(offer, card, coins)):
                        result, reason = ActionResult.INDETERMINATE, check.reason
                        break
                    if not self._record_checkpoint(phase="purchase_pending", pending_actions=[
                            f"购买确认：{card.character.name} 商店槽位{card.slot_index}"]):
                        result, reason = ActionResult.INDETERMINATE, "purchase_checkpoint_failed"
                        break
                    logger.info(f"尝试购买商店[{card.slot_index}] {card.character.name}")
                    self._purchase_before_copies[card.character.name] = prior_copies
                    was_purchase_pending = card.character.name in self._purchase_pending_names
                    was_confirmed = card.character.name in self._confirmed_purchase_names
                    self._bench_dirty = True
                    self._purchase_pending_names.add(card.character.name)
                    self._confirmed_purchase_names.discard(card.character.name)
                    self._invalidate_character_evidence(card.character.name, "purchase_attempt", level_changed=False)
                    self._purchase_confirmation_observations = []
                    self._purchase_offer_before = offer
                    self._purchase_event_slot_before = event_slot_evidence
                    self._purchase_coin_read_before = self._last_coin_observation
                    self._last_purchase_diagnostics = []
                    self._purchase_frame_before = self._last_store_frame
                    attempted += 1
                    if collection_purchase:
                        collection.purchase_attempts.add(card.character.name)
                    self._shop_visibility_revision += 1
                    if not self.operator.click_point(*card.target, after_sleep=0.5):
                        result, reason = ActionResult.FAILED, "purchase_click_failed"
                        break
                    self._coin_action_costs.clear()
                    self.operator.move_to(0.5, 0.5)
                    self._confirmed_purchase_snapshot = None
                    self._confirmed_purchase_shop_closed = False
                    epoch = getattr(self, "_reward_transaction_epoch", 0)
                    self._purchase_epoch = epoch
                    confirmation = self._confirm_purchase(card, coins)
                    if confirmation != ActionResult.CONFIRMED:
                        self.operator.sleep(0.3)
                        confirmation = self._confirm_purchase(card, coins)
                    if confirmation != ActionResult.CONFIRMED:
                        stall = prepare_stalled_shop_rebuild(self, card,
                            before_coins=coins,
                            before_copies=self._purchase_before_copies.get(card.character.name),
                            was_pending=was_purchase_pending,
                            observations=self._purchase_confirmation_observations,
                            actions=prior["attempts"] + prior["refreshes"] + prior["experiences"]
                                + attempted + refreshes + experiences,
                            purchases=prior["purchases"] + purchased
                                + sum(purchase_cycle.get("receipts", {}).values()),
                            refreshes=prior["refreshes"] + refreshes,
                            limits=limits, reserve=reserve, opening_allowed=refresh_allowed, reopen=False,
                            confirmed_copies={name: batch.held_copies(name) for name in recheck_names})
                        if stall.status == "noop":
                            if was_confirmed:
                                self._confirmed_purchase_names.add(card.character.name)
                            verified_failed_cards.add((card.slot_index, card.character.name, card.price))
                            self._shop_stall_page_signature = shop_signature(stall.offer)
                            offer, balance = stall.offer, stall.coins
                            recheck_names.clear()
                            fullscreen_purchase_scope = None
                            reason = "purchase_stall_deferred"
                            break
                        if stall.reason != "purchase_not_confirmed":
                            result, reason = ActionResult.INDETERMINATE, stall.reason
                            break
                    if confirmation != ActionResult.CONFIRMED:
                        result, reason = confirmation, "purchase_not_confirmed"
                        break
                    purchased += 1
                    self._confirmed_purchase_names.add(card.character.name)
                    batch.record_purchase(card.character.name)
                    remaining_targets.remove(card.character.name)
                    snapshot = self._confirmed_purchase_snapshot
                    offer, balance = snapshot if snapshot is not None else (None, None)
                    purchased_in_offer = True
                    form_inventory_confirmed = getattr(self, "_confirmed_purchase_form_inventory", None) is card
                    if form_inventory_confirmed:
                        name = card.character.name
                        self._confirmed_purchase_form_inventory = None
                        self._purchase_pending_names.discard(name)
                        demo.emit("fullscreen_purchase_receipt_reuse", context=demo.comparison_context(self),
                                  run_id=demo.collection_run(self), name=name, reason="confirmed_form_inventory")
                    elif self._confirmed_purchase_shop_closed:
                        recheck_names.discard(card.character.name)
                        self._purchase_pending_names.discard(card.character.name)
                    else:
                        recheck_names.add(card.character.name)
                        self._purchase_pending_names.add(card.character.name)
                        self._bench_dirty = True
                    self._record_checkpoint(phase="preparation", pending_actions=[])
                    if card.character.name in recheck_names:
                        self._invalidate_character_evidence(card.character.name, "purchase_or_merge", level_changed=False)
                    self._equipment_dirty = True
                    logger.info(f"已确认购买 {card.character.name}")
                    if fullscreen_purchase_scope is not None:
                        fullscreen_purchase_scope["expected"][card.character.name] = batch.held_copies(card.character.name)
                    if collection_purchase:
                        collection.purchases.add(card.character.name)
                    if self._confirmed_purchase_shop_closed:
                        reason = "purchase_inventory_settled"
                        break
                    if card.character.name == Characters.SilverWolfLV999.name:
                        if getattr(self, "_reward_transaction_epoch", 0) != epoch or self.detect_silver_wolf_lv999():
                            reason = "purchase_followup_pending"
                            break
                    continue  # 根据已确认的购买后页面规划。
                if level is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_level"
                    break
                if offer.reason.startswith("partial"):
                    result, reason = ActionResult.INDETERMINATE, "partial_store"
                    break
                if refresh_stalled:
                    result, reason = ActionResult.CONFIRMED, "refresh_no_progress"
                    break
                if actions >= limits["actions"]:
                    reason = "action_budget"
                    break
                if final_push:
                    if verified_partial:
                        demo.purchase_log(self, "withheld", "strategy_prioritizes_experience")
                        result, reason = ActionResult.INDETERMINATE, "partial_store"
                        break
                    actions = prior["attempts"] + prior["refreshes"] + prior["experiences"] + attempted + refreshes + experiences
                    if actions >= limits["actions"] or prior["experiences"] + experiences >= limits["experiences"]:
                        reason = "experience_budget"
                        break
                    if not (check := self._fullscreen_shop_input_clear(offer, coins, "experience")):
                        result, reason = ActionResult.INDETERMINATE, check.reason
                        break
                    post_experience_level, balance, charged, xp_stop = self._buy_experience_batch(level, coins,
                        target_level=self._all_in_decision.target_level, reserve=reserve,
                        limit=min(limits["actions"] - actions, limits["experiences"] - prior["experiences"] - experiences),
                        final_push=True)
                    experiences += charged
                    if xp_stop:
                        reason = xp_stop
                        if reason in ("unknown_coins", "unknown_action_cost", "shop_not_open_after_recheck"):
                            result = ActionResult.INDETERMINATE
                        break
                    if (post_experience_level != level or self._form_change_pending
                            or self._runtime_node_pending is not None):
                        offer = None
                    refreshed_offer = False
                    continue
                economy_decision = None
                xp_cost, roll_cost = self._read_action_cost("experience"), self._read_action_cost("refresh")
                if self.economy_config is not None:
                    gate = self.formation_config.upgrade_gate if self.formation_config else None
                    if purchase_cycle.get("receipts"):
                        if (gate is not None and level < effective_target and type(purchase_cycle["level"]) is int
                                and purchase_cycle["level"] < gate.from_level <= level):
                            reason = "candidate_needs_preparation"
                            break
                        unmet, demand_unknown = self._demand_cycle_goals(purchase_cycle), False
                        allowed, gate_actionable, needs_prepare, gate_reason = purchase_cycle["gate"]
                        space_safe = purchase_cycle["spaces"] > 0
                    elif batch is not None:
                        unmet, demand_unknown = batch.missing_goals(batch_goals), False
                        if level >= effective_target:
                            allowed, gate_actionable, needs_prepare, gate_reason = True, False, False, "batch_target_level_reached"
                        elif (gate is not None and batch_gate_level < gate.from_level <= level
                              and recheck_names):
                            reason = "candidate_needs_preparation"
                            break
                        else:
                            if not recheck_names and level != batch_gate_level:
                                batch_upgrade_gate = self._economy_upgrade_gate(level, unmet)
                                batch_gate_level = level
                            allowed, gate_actionable, needs_prepare, gate_reason = batch_upgrade_gate
                            if gate is not None and allowed is False and level >= gate.from_level:
                                # 买到材料后只有闭店实盘才能核对星级和羁绊。
                                gate_missing = batch.missing_goals(batch_gate_targets)
                                needs_prepare |= bool(recheck_names & (batch_gate_targets.keys() - gate_missing.keys()))
                                gate_actionable = gate_actionable and bool(gate_missing.keys() & unmet.keys())
                        space_safe = batch.space_safe
                    else:
                        unmet, demand_unknown = self._economy_unmet_goals()
                        allowed, gate_actionable, needs_prepare, gate_reason = self._economy_upgrade_gate(level, unmet)
                        space_safe = self._economy_space_safe(unmet)
                    collection_demand = (not unmet and collection is not None
                                         and collection.refresh_useful(self, coins, reserve, roll_cost, level=level))
                    economy_decision = next_economy_action(level=level, coins=coins,
                        target_level=effective_target, reserve_gold=reserve,
                        purchase_reserve_gold=0 if all_in else self.economy_config.purchase_reserve_gold,
                        xp_cost=xp_cost, roll_cost=roll_cost,
                        upgrade_allowed=allowed, has_purchase_targets=None if demand_unknown else bool(unmet) or collection_demand,
                        space_safe=space_safe, needs_prepare=needs_prepare,
                        first_main_search=searching_main, gate_has_purchase_targets=gate_actionable,
                        first_main_purchase_reserve_gold=self.main_c_search_purchase_reserve_gold)
                    collection_refresh = collection_demand and economy_decision.action == "roll"
                    logger.info(f"[经济决策] mode=stages stage={stage_selection.index} stage_reason={stage_selection.reason} "
                        f"battles={self._confirmed_battle_count} L={level} target={effective_target} gold={coins} R={reserve} "
                        f"P={0 if all_in else self.main_c_search_purchase_reserve_gold if searching_main else self.economy_config.purchase_reserve_gold} xp_cost={xp_cost} "
                        f"roll_cost={roll_cost} action={economy_decision.action} "
                        f"reason={economy_decision.reason} gate={gate_reason}")
                    if economy_decision.action in ("save", "prepare", "recover"):
                        result = ActionResult.INDETERMINATE if economy_decision.action == "recover" else ActionResult.CONFIRMED
                        reason = economy_decision.reason
                        break
                elif (xp_cost is None or roll_cost is None):
                    result, reason = ActionResult.INDETERMINATE, "unknown_action_cost"
                    break
                elif coins < (roll_cost if searching_main else min(xp_cost, roll_cost)):
                    reason = "low_coins"
                    break
                if (economy_decision is not None and economy_decision.action == "buy_xp" or
                        economy_decision is None and (level < self.min_level or refreshed_offer and allow_mid_upgrade and level < self.mid_level
                        and not purchased_in_offer) and coins >= xp_cost and self._can_upgrade(level)):
                    if prior["experiences"] + experiences >= limits["experiences"]:
                        reason = "experience_budget"
                        break
                    if not (check := self._fullscreen_shop_input_clear(offer, coins, "experience")):
                        result, reason = ActionResult.INDETERMINATE, check.reason
                        break
                    xp_target = (effective_target if economy_decision is not None
                                 else self.min_level if level < self.min_level else self.mid_level)
                    xp_reserve = reserve + (0 if all_in or economy_decision is None else self.economy_config.purchase_reserve_gold)
                    post_experience_level, balance, charged, xp_stop = self._buy_experience_batch(level, coins,
                        target_level=xp_target, reserve=xp_reserve,
                        limit=min(limits["actions"] - actions, limits["experiences"] - prior["experiences"] - experiences),
                        upgrade_confirmed=True)
                    experiences += charged
                    if xp_stop:
                        reason = xp_stop
                        if reason in ("unknown_coins", "unknown_action_cost", "shop_not_open_after_recheck"):
                            result = ActionResult.INDETERMINATE
                        break
                    if (economy_decision is None or post_experience_level != level
                            or self._form_change_pending or self._runtime_node_pending is not None):
                        offer = None
                    refreshed_offer = False
                    continue
                if (economy_decision is None and roll_cost != 0
                        and coins - roll_cost < reserve + (self.main_c_search_purchase_reserve_gold if searching_main else 0)):
                    reason = "coin_reserve"
                    break
                # 个别目标未成交或星级未知，不妨碍有独立可靠证据的经验购买；
                # 但不能直接刷新丢弃该页目标。经验分支已经在上方处理。
                if skipped_purchase_cards:
                    reason = "shopping_evidence_deferred"
                    break
                recovery_refresh = bool(verified_failed_cards)
                if recovery_refresh and getattr(self, "_shop_stall_rebuild_used", False):
                    reason = "purchase_stall_deferred"
                    break
                if prior["refreshes"] + refreshes >= limits["refreshes"]:
                    reason = "refresh_budget"
                    break
                # 没有剩余购买输入额度时，绝不刷新生成新商品页。
                # 每次确认都保留有限的恢复边界。
                if actions + 1 >= limits["actions"]:
                    reason = "action_budget"
                    break
                if prior["purchases"] + purchased + sum(purchase_cycle.get("receipts", {}).values()) >= limits["purchases"]:
                    reason = "purchase_budget"
                    break
                signature = shop_positions(offer)
                if not refresh_allowed:
                    reason = "opening_round_unknown" if self._preparation_round is None else "opening_refresh_locked"
                    break
                if not (check := self._fullscreen_shop_input_clear(offer, coins, "refresh")):
                    result, reason = ActionResult.INDETERMINATE, check.reason
                    break
                if recovery_refresh:
                    # 按 D 仍受上方已有的经济、开局和输入门槛约束。
                    if not reliable_balance(self._last_coin_observation, coins):
                        reason = "purchase_stall_refresh_balance_unknown"
                        break
                    refresh_reading = getattr(self, "_coin_action_cost_observations", {}).get("refresh")
                    if (type(roll_cost) is not int or roll_cost < 0 or refresh_reading is None
                            or getattr(refresh_reading, "reliable", False) is not True
                            or type(getattr(refresh_reading, "cost", None)) is not int
                            or refresh_reading.cost != roll_cost):
                        reason = "purchase_stall_refresh_cost_unknown"
                        break
                    # 在检查真正的整备时限前，先记入本次购物耗时补偿。
                    self._credit_shopping_time()
                    self._shopping_clock_started = time.monotonic()
                    self._check_stop()
                    if self._preparation_budget_spent():
                        reason = "preparation_budget_finished"
                        break
                    self._shop_stall_rebuild_used = True
                    self._observed_prices.clear()
                    self._purchase_scan_baseline = None
                    logger.warning("[商店恢复] 原经济规则允许刷新，使用本准备期唯一故障重建输入")
                if collection_refresh:
                    collection.begin_refresh()
                if not self._refresh_shop(expected_cost=roll_cost):
                    result, reason = ActionResult.FAILED, "refresh_click_failed"
                    break
                verified_failed_cards.clear()
                self._shop_stall_page_signature = None
                self._coin_action_costs.clear()
                refreshes += 1
                offer_revision += 1
                skipped_page_slots.clear()
                self.operator.sleep(0.5)
                after = self._scan_store(planning=True) if demo is not None and demo.mode == "fullscreen" else self._scan_store()
                if recovery_refresh and (after.state not in (ShopState.READY, ShopState.EMPTY)
                        or after.reason.startswith("partial")):
                    self._invalidate_roster_evidence("shop_stall_refresh_unconfirmed")
                    result, reason = ActionResult.INDETERMINATE, "purchase_stall_refresh_unconfirmed"
                    break
                if after.state == ShopState.FULL:
                    self._bench_full = True
                    reason = "purchase_space_blocked"
                    break
                if after.state == ShopState.UNKNOWN:
                    result, reason = ActionResult.INDETERMINATE, "unknown_after_refresh"
                    break
                new_signature = shop_positions(after)
                coins_after = self._read_coins_after_action(coins, roll_cost, "refresh")
                self._coin_action_costs.pop("refresh", None)
                balance = coins_after
                if recovery_refresh:
                    charge = validate_coin_change(coins, coins_after,
                        expected_spend=roll_cost, allow_zero=True)
                    if (after.state not in (ShopState.READY, ShopState.EMPTY)
                            or after.reason.startswith("partial")
                            or not reliable_balance(self._last_coin_observation, coins_after)
                            or charge.accepted is not True):
                        self._invalidate_roster_evidence("shop_stall_refresh_unconfirmed")
                        result, reason = ActionResult.INDETERMINATE, "purchase_stall_refresh_unconfirmed"
                        break
                if coins_after is None:
                    result, reason = ActionResult.INDETERMINATE, "unknown_coins_after_refresh"
                    break
                unchanged_refreshes = (unchanged_refreshes + 1
                    if signature == new_signature and coins_after == coins else 0)
                refresh_stalled = unchanged_refreshes >= 2
                # 下一决策复用此真实余额；
                # 商品变化即使未扣标准两金币，也可能有效。
                logger.info(f"[刷新结果] 金币={coins}->{coins_after} "
                            f"牌面变化={signature != new_signature} 连续未变化={unchanged_refreshes}")
                # 任何 F 输入、刷新边界或时间边界前，都须先评估刷新后的页面。
                # 其快照可以复用，直到真实输入
                # 或角色面板检查使它失效。
                offer = after
                refreshed_offer = True
                allow_mid_upgrade = not purchased_in_offer
                purchased_in_offer = False
            else:
                reason = "action_budget"
            normal_exit = True
        finally:
            self._shopping_deadline = None
            self._invalidate_level()
            try:
                if shop_opened and sys.exc_info()[0] is None:
                    self._check_stop()
                    if normal_exit and purchase_cycle.get("receipts") and result == ActionResult.CONFIRMED:
                        page_progress.update(offer=offer, closed=False, coins=None,
                                             result=ActionResult.CONFIRMED, reason="")
                        self._settle_demand_purchases(purchase_cycle, page_progress)
                        purchased += page_progress["purchases"]
                        page_progress["purchases"] = 0
                        if page_progress["reason"]:
                            result, reason = page_progress["result"], page_progress["reason"]
                    elif (normal_exit and recheck_names and recheck_names <= self._confirmed_purchase_names
                          and not self._purchase_pending_names - recheck_names):
                        logger.info(f"[购物批次] 统一复核={sorted(recheck_names)} "
                                    f"购物退出原因={reason}")
                        if fullscreen_purchase_scope is None:
                            expected = {name: batch.held_copies(name) for name in recheck_names} if batch else None
                            verified = self._recheck_purchased_characters(recheck_names, expected_copies=expected)
                        else:
                            verified = self._recheck_fullscreen_purchase_batch(recheck_names, fullscreen_purchase_scope)
                        if not verified:
                            result, reason = ActionResult.INDETERMINATE, self._purchase_recheck_failure_reason()
                    elif not self._set_shop_open(False):
                        self._fail_battle("shopping_shop_not_closed")
            finally:
                # 恢复相同额度，停止或关闭失败时也如此。
                self._credit_shopping_time()
                self._preparation_shop_counts = dict(attempts=prior["attempts"] + attempted + page_progress["attempts"],
                    purchases=prior["purchases"] + purchased + page_progress["purchases"], refreshes=prior["refreshes"] + refreshes,
                    experiences=prior["experiences"] + experiences)
                self._shopping_active = False
                self._shopping_review_partial = False
        logger.info(f"[商店收尾] 当前版本={offer_revision} 已评估版本={evaluated_revision} "
                    f"当前页已评估={offer_revision == evaluated_revision} 尚未处理={remaining_targets} 退出原因={reason}")
        self._last_shopping_result = ShoppingResult(result, attempted, purchased, refreshes, experiences, reason)
        logger.info(f"商店本轮结束：{self._last_shopping_result}")
        return self._last_shopping_result

    @property
    def current_team_size(self):
        # 未知历史占位仍计数，避免不安全的超员布阵。
        return sum(c is not None for c in self.on_field_character + self.off_field_character)

    @property
    def in_hand_character_count(self):
        return sum(obs.state == SlotState.KNOWN for obs in self._observations["in_hand"])

    def get_level(self):
        if self._level_cache is not None:
            return self._level_cache
        observation = self._vision.read_level(parse_shop_level)
        self._level_cache = observation.level
        self._last_level_read = observation
        if observation.level is not None:
            self._population_confirmed_level = observation.level
        if observation.level is not None and self._session_context_tracking:
            self._record_checkpoint(observed_level=observation.level)
        logger.info(f"商店等级={observation.level} 来源={observation.evidence} "
                    f"原因={observation.reason} OCR={observation.raw_text!r}")
        if observation.level is None:
            attempts = getattr(self._vision, "last_level_attempts", ())
            details = [f"{item.get('method')}:{item.get('reason')}" for item in attempts
                       if isinstance(item, dict)]
            logger.warning(f"[等级读取] 重试明细={details}；本轮暂停搜牌和购买经验")
        return observation.level

    def _population_observation_key(self):
        return (self._layout_revision, self._layout_valid, self._backend_identity_ready(),
            tuple(sorted(self._backend_unknown_slots)), tuple(sorted(self._backend_support_slots)),
            getattr(self, "_population_confirmed_level", None), self.max_team_size, tuple(
            (observation_identity(o), bool(getattr(o.character, "is_npc", False)),
             bool(getattr(o.character, "is_locked", False))) for area in ("on_field", "off_field")
            for o in self._observations[area]))

    def _population_retry_context(self):
        # 角色缓存替换不代表人口栏已经变化，不能反复绕过失败补读额度。
        # 新准备期、真实布局或已读等级变化才允许新一轮初读。
        return (self._preparation_id, self._layout_revision,
                tuple(sorted(self._backend_support_slots)),
                getattr(self, "_population_confirmed_level", None))

    def _record_population_issue(self, reason, raw_text=""):
        """识别不足是可恢复事件；日志持续留存，不改变任务运行状态。"""
        self._population_next_retry_at = time.monotonic() + 2.0
        self._population_failed = True
        attempts = getattr(self._vision, "last_population_attempts", ())
        details = [{key: item.get(key) for key in ("frame_index", "text", "scores", "reason", "variants")}
                   for item in attempts[:2] if isinstance(item, dict)] if isinstance(attempts, (list, tuple)) else []
        logger.warning(f"[人口继续] 原因={reason} 当前人数未知，保留此前上限={self.max_team_size}；"
                       f"继续已确认棋盘的整备，自动补读最多2次/间隔至少2秒；"
                       f"文本={str(raw_text)[:240]} OCR={details} "
                       f"截图={getattr(self._vision, 'last_population_sample', None)} "
                       f"采样={getattr(self._vision, 'last_sample_reason', 'unknown')}")

    # ssyb：人口上限与实际人数分别核实，避免单次识别污染状态。
    def update_max_team_size(self, *, retry_failed=False):
        self._check_stop()
        if not self._layout_valid:
            # 总人口可能已含新支援，未知后台不能按零 NPC 解释。
            self._population_current = self._population_read_key = None
            return
        retry_context = self._population_retry_context()
        if getattr(self, "_population_retry_context_key", None) != retry_context:
            self._population_retry_context_key = retry_context
            self._population_failed = False
            self._population_auto_retries = 0
            self._population_next_retry_at = 0.0
        key = self._population_observation_key()
        same_key = self._population_read_key == key
        retrying = same_key or self._population_failed
        if retrying:
            if same_key and self._population_current is not None:
                return
            if (self._preparation_deadline is not None
                    and time.monotonic() >= self._preparation_deadline):
                return
            if retry_failed:
                if self._sale_population_retry_used:
                    return
                # 卖出前的专用额度不因自动补读或页面恢复而重新授予。
                self._sale_population_retry_used = True
                logger.info("[人口确认] 卖出前重试失败读数，使用增强对比度的两帧识别")
            else:
                if (self._population_auto_retries >= 2
                        or time.monotonic() < self._population_next_retry_at):
                    return
                self._population_auto_retries += 1
                logger.info(f"[人口继续] 自动补读={self._population_auto_retries}/2，使用新的两帧证据")
        self._population_read_key = key
        try:
            population = (self._vision.read_population(enhance=True) if retrying
                          else self._vision.read_population())
            current, capacity = population.current, population.capacity
        except (ThreadStoppedError, InterruptedError):
            raise
        except Exception as error:
            self._population_current = None
            try:
                self._vision.last_population_sample = self._vision.capture_sample("unknown_population", {
                    "population_reason": "population_read_error:" + type(error).__name__,
                    "error_type": type(error).__name__}, critical=True)
            except (ThreadStoppedError, InterruptedError):
                raise
            except Exception as sample_error:
                logger.warning(f"[人口留证] 采样未完成：{type(sample_error).__name__} {sample_error}；继续扩展日志留存")
            self._record_population_issue("population_read_error:" + type(error).__name__, str(error))
            return
        # 新上限必须先与可靠角色证据核对，不能先把 10/11 写成 0/1
        # 再报告冲突，否则攻略阶段和后续恢复都会沿用损坏的容量。
        known = sum(o.state == SlotState.KNOWN and observation_identity(o) is not None
                    for area in ("on_field", "off_field") for o in self._observations[area])
        if capacity is not None and (capacity < known or current is not None and current < known):
            self._population_current = None
            self._record_population_issue("population_roster_conflict", population.raw_text)
            return
        self._population_current = current if capacity is not None else None
        if population.capacity is not None:
            previous_capacity = self.max_team_size
            self.max_team_size = population.capacity
            if previous_capacity != self.max_team_size:
                self._placement_pending = True
                self._effective_targets_key = None
                logger.info(f"[人口更新] 总上限={previous_capacity}->{self.max_team_size}，重新计算角色名额并补位")
            if self._population_current is None:
                self._record_population_issue(population.reason, population.raw_text)
            else:
                self._population_failed = False
                self._population_auto_retries = 0
                self._population_next_retry_at = 0.0
            self._population_read_key = self._population_observation_key()
            logger.info(f"[人口确认] 当前={population.current}/{population.capacity} "
                        f"来源={population.evidence}")
            if population.current == 0:
                if not self._backend_identity_ready():
                    logger.warning("[人口确认] 零读数不能解除未知支援保护，保留槽位证据等待认证")
                    return
                if self._population_conflict():
                    logger.warning("[人口确认] 零人口与已确认角色冲突，保留场地证据等待补读")
                    return
                first = self._observe_page_frame(self._capture_page_frame(), full_navigation=False)
                self.operator.sleep(0.15)
                second = self._observe_page_frame(self._capture_page_frame(), full_navigation=False)
                if first[0] == second[0] == "preparation":
                    # 实时、稳定且完整的分子证明整个场地为空；
                    # 孤立的容量数字绝不能提供此证据。
                    for area in ("on_field", "off_field"):
                        for i in range(len(self._observations[area])):
                            self._observation_revision += 1
                            self._set_observation(area, SlotObservation(
                                i, SlotState.EMPTY, occupied=False, evidence="zero_population",
                                revision=self._observation_revision))
                    self._reconcile_placed()
                    logger.info("[人口确认] 已确认空战斗区，允许放置起手角色")
                else:
                    self._population_current = self._population_read_key = None
                    logger.warning("[人口确认] 准备页未通过弹窗优先检查，保留场地证据")
                    return
            self._population_read_key = self._population_observation_key()
            return
        attempts = getattr(self._vision, "last_population_attempts", ())
        self._record_population_issue(population.reason, population.raw_text)
        details = [{key: item.get(key) for key in ("text", "scores", "reason")}
                   for item in attempts if isinstance(item, dict)] if isinstance(attempts, (list, tuple)) else []
        logger.debug(f"[人口确认] 完整读数未确认：{population.reason}，当前人口未知，OCR={details}")
        # 独立容量现在也由视觉层以真实 /N 结构和两帧一致确认。
        # 两帧都未读到时保留上一次容量，不再拿另一处单帧裸数字覆盖它。
        logger.debug(f"[人口确认] 沿用此前队伍上限={self.max_team_size}，当前人数继续未知")
        self._population_read_key = self._population_observation_key()

    def load_strategy(self, name):
        # 轮换会在同一新引擎中预校验多份攻略。只有加载仍处于规划阶段才沿用既有来源记录，并在 unload_strategy 清除观测或待办前完成检查。
        initial_source = (
            self._strategy_path is None and not self._placement_pending)
        preserved_source = (
            self._startup_strategy_placement_dirty and self._strategy_path is not None
            and all(o.state == SlotState.UNKNOWN and o.evidence == "strategy_changed"
                    for area in ("on_field", "off_field") for o in self._observations[area]))
        startup_placement_dirty = bool((initial_source or preserved_source)
            and self._session_store is None and not self._session_context_tracking
            and self._preparation_id is None and self._pending_move is None
            and not self._dirty_slots and self._observation_revision == 0
            and self._snapshot_revision == 0 and self._layout_revision == 0
            and not self._layout_valid and not self._backend_identity_confirmed
            and self._preparation_moves == 0
            and self._last_move_result.reason == "no_move_attempted"
            and self._equipment_choice_pending is None
            and self._selection_event_pending is None
            and not self._purchase_pending_names and not self._confirmed_purchase_names
            and self._pending_battle_id is None
            and (self._reward_fast_page_ledger or {}).get("pending") is None
            and not self._shopping_active and not self._form_change_pending
            and self._runtime_node_pending is None
            and getattr(self, "_season_event_receipt", None) is None)
        self._startup_strategy_placement_dirty = False
        path = resolve_strategy_path(name)
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
        validate_strategy_season(data)
        main_c, search_level = validate_main_c_config(data, self._lookup_known_character)
        # 改变当前攻略前，验证所有状态修改输入。
        normalized = {}
        placements = {}
        priorities = {}
        for area, positioning in (("on_field", Positioning.OnField), ("off_field", Positioning.OffField)):
            roster = data.get(area, {})
            if not isinstance(roster, dict):
                raise ValueError(f"攻略 {area} 必须是角色与星级的对象")
            for i, (name, goal) in enumerate(roster.items()):
                char = self._lookup_known_character(name)
                if char is None:
                    raise ValueError(f"攻略 {area} 的角色无法加载：{name}")
                if type(goal) is not int or goal <= 0:
                    raise ValueError(f"攻略角色 {name} 的目标星级无效")
                target = 3 if goal >= 9 else (2 if goal > 3 else goal)
                normalized[char.name] = max(normalized.get(char.name, 0), target)
                placements[char.name] = placements[char.name] + positioning if char.name in placements else positioning
                priorities[char.name] = max(priorities.get(char.name, 0), 99 - i)
        for key, default in (("min_coins", 40), ("main_c_search_min_coins", 0),
                             ("main_c_search_purchase_reserve_gold", 0),
                             ("min_level", 7), ("mid_level", 7)):
            value = data.get(key, default)
            if type(value) is not int or value < 0:
                raise ValueError(f"攻略参数 {key} 无效")
        economy = parse_economy_config(data.get("economy"),
            main_c_search_level=search_level if main_c else None)
        opening_policy = parse_opening_policy_config(data.get("opening_policy"))
        reward_fast_rounds = parse_reward_fast_rounds(data.get("reward_fast_rounds"))
        manual_pause = self._parse_manual_pause_config(data.get("manual_pause"))
        equipment_interval = data.get("equipment_interval_battles")
        if "equipment_interval_battles" in data and (type(equipment_interval) is not int or equipment_interval <= 0):
            raise ValueError("equipment_interval_battles 必须为正整数")
        equipment = parse_equipment_config(data.get("equipment"), self._lookup_known_character)
        if equipment is not None:
            if equipment_interval is not None and equipment_interval != equipment.interval_battles:
                raise ValueError("请在 equipment.interval_battles 中统一配置装备间隔")
            equipment_interval = equipment.interval_battles
        formation = validate_formation_config(data, self._lookup_known_character)
        preparation_budget = validate_preparation_budget(data.get("preparation_budget"))
        health_roi = data.get("health_roi")
        if health_roi is not None and (not isinstance(health_roi, list) or len(health_roi) != 4
                or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in health_roi)
                or health_roi[0] >= health_roi[2] or health_roi[1] >= health_roi[3]):
            raise ValueError("health_roi 必须是归一化的有效矩形区域")
        if formation:
            formation_names = {n for stage in formation.stages
                               for n in stage.on_field + stage.off_field}
            role_names = {p.name for providers in formation.roles.values() for p in providers}
            if not formation_names <= normalized.keys() | role_names:
                raise ValueError("阶段阵容角色必须同时定义在攻略购买名单中")
        budget = {"actions": 60, "seconds": 90, "purchases": 60, "refreshes": 60, "experiences": 60}
        overrides = data.get("shopping_budget", {})
        if not isinstance(overrides, dict) or not overrides.keys() <= budget.keys():
            raise ValueError("shopping_budget 必须是有效预算参数对象")
        for key, value in overrides.items():
            if type(value) is not int or value < (1 if key in ("actions", "seconds") else 0) or value > 300:
                raise ValueError(f"shopping_budget.{key} 无效")
            budget[key] = value
        events = data.get("special_events", {})
        if not isinstance(events, dict) or any(not isinstance(k, str) or not isinstance(v, str)
                                               for k, v in events.items()):
            raise ValueError("special_events 必须是事件与关键词字符串的对象")
        for keyword in events.values():
            groups = keyword.replace("＞", ">").split(">")
            if len(groups) > 1 and any(not group.strip() for group in groups):
                raise ValueError("special_events 的优先级组不能为空，请用 > 分隔非空关键词组")
        protagonist_priority = parse_protagonist_priority(
            events.get("选择主角", ""), self._lookup_known_character)
        protagonist_fallback = data.get("protagonist_frontline_fallback", DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK)
        if not isinstance(protagonist_fallback, bool):
            raise ValueError("protagonist_frontline_fallback 必须是布尔值")
        self.unload_strategy()
        self.formation_config = formation
        self.preparation_budget = preparation_budget
        self._health_roi = tuple(health_roi) if health_roi is not None else None
        self._strategy_fingerprint = hashlib.sha256(json.dumps(data, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if ('protagonist_frontline_fallback' in data
                and protagonist_fallback is DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK):
            implicit = data.copy()
            del implicit['protagonist_frontline_fallback']
            self._implicit_protagonist_fallback_fingerprint = hashlib.sha256(json.dumps(
                implicit, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.shopping_budget = budget
        self.economy_config = economy
        self.equipment_config = equipment
        self.equipment_interval_battles = equipment_interval
        self._strategy_path = Path(path).resolve()
        self.strategy_characters.update(normalized)
        for name, position in placements.items():
            char = self._lookup_known_character(name)
            char.position = position
            char.priority = priorities[name]
        self.min_coins = data.get("min_coins", 40)
        self.min_level = data.get("min_level", 7)
        self.mid_level = data.get("mid_level", 7)
        self.strategy_code = data.get("share_code", "")
        self.strategy_special_events = data.get("special_events", {})
        self._protagonist_priority = protagonist_priority
        self._protagonist_frontline_fallback = protagonist_fallback
        self.main_c = main_c
        self.opening_policy_config = opening_policy
        self.reward_fast_rounds = reward_fast_rounds
        self.manual_pause_config = manual_pause
        self.main_c_search_level = search_level
        self.main_c_search_min_coins = data.get("main_c_search_min_coins", 0)
        self.main_c_search_purchase_reserve_gold = data.get("main_c_search_purchase_reserve_gold", 0)
        self.main_c_first_fielded_confirmed = False
        self._invalidate_level()
        self._equipment_dirty = True
        self._startup_strategy_placement_dirty = startup_placement_dirty
        logger.info(f"[经济配置] mode={'stages' if economy else 'legacy'} stages={getattr(economy, 'stages', ())} "
                    f"purchase_reserve={getattr(economy, 'purchase_reserve_gold', 0)} "
                    f"main_search_purchase_reserve={self.main_c_search_purchase_reserve_gold} "
                    f"all_in_round={getattr(economy, 'all_in_round', None)} equipment={equipment} "
                    f"equipment_interval={equipment_interval} opening_policy={opening_policy}；"
                    "正常购物不限制总秒数，启用阶段表时覆盖旧等级与金币门槛")
        logger.info(f"已加载攻略: {data.get('title', '')}，前期主C: {self.main_c or '未启用'}")

    def unload_strategy(self):
        for char in {id(c): c for c in Characters.characters.values()}.values():
            char.reset()
        self.min_coins, self.min_level, self.mid_level = 40, 7, 7
        self.economy_config = None
        self.opening_policy_config = None
        self.reward_fast_rounds = ()
        self.manual_pause_config = None
        self._reward_fast_active = False
        self._reward_fast_page_ledger = None
        self._economy_stage_index = None
        self._preparation_round = None
        self._round_read_attempts = 0
        self._all_in_decision = None
        self.equipment_config = None
        self._all_in_budget = None
        self._equipment_others_checked = False
        self.equipment_interval_battles = None
        self.strategy_characters.clear()
        self.strategy_code = ""
        self.strategy_special_events.clear()
        self._protagonist_priority = ()
        self._protagonist_frontline_fallback = DEFAULT_PROTAGONIST_FRONTLINE_FALLBACK
        self.formation_config = None
        self._effective_targets = None
        self._formation_plan = ()
        self._formation_plan_stage = None
        self._formation_plan_incomplete = False
        self._formation_successor_prefix_pending = False
        self.preparation_budget = validate_preparation_budget(None)
        self._health_roi = None
        self._strategy_fingerprint = "default"
        self._implicit_protagonist_fallback_fingerprint = None
        self._strategy_path = None
        self._observed_prices.clear()
        self._form_change_pending.clear()
        self._dirty_slots.clear()
        self.main_c = None
        self.main_c_search_level = 5
        self.main_c_search_min_coins = 0
        self.main_c_search_purchase_reserve_gold = 0
        self.main_c_first_fielded_confirmed = False
        self._purchase_pending_names.clear()
        self._confirmed_purchase_names.clear()
        self._invalidate_level()
        self._equipment_checked.clear()
        self._equipment_attempts.clear()
        self._population_read_key = None
        for area in ("on_field", "off_field"):
            self._observations[area] = [SlotObservation(i, SlotState.UNKNOWN,
                evidence="strategy_changed") for i in range(len(getattr(self, area + "_area")))]
        self._placement_pending = True

    def place_character(self):
        self._begin_preparation()
        if not self._layout_valid:
            logger.info("[布阵保护] 后台布局或支援身份未确认，等待重建后再规划")
            return False
        conflict = self._population_conflict()
        if conflict:
            logger.warning(f"[布阵保护] 人口证据冲突，等待补读：{conflict}")
            return False
        if self._formation_deadline is None:
            self._formation_deadline = min(self._preparation_deadline,
                time.monotonic() + self.preparation_budget["seconds"])
        self._read_timed_deployment_slots()
        collection = collection_preparation(self)
        if collection is not None and not collection.sample_held(self):
            return False
        if self.formation_config is not None:
            placed = self._place_stage_formation()
            return (collection is not None and collection.place(self)) or placed
        placed = False

        def deploy(index, preferred_area=None):
            obs = self._observations["in_hand"][index]
            char = self.in_hand_character[index]
            if (index in self._timed_deployment_slots
                    or obs.state != SlotState.KNOWN or char is None or char.is_locked or char.is_npc or getattr(char, "is_hidden", False)
                    or char.is_placed or self._lookup_known_character(char.name) is None):
                return False
            for area, position in (("on_field", Positioning.OnField), ("off_field", Positioning.OffField)):
                if preferred_area is not None and area != preferred_area:
                    continue
                if char.position not in (position, Positioning.OnOffField):
                    continue
                target = getattr(self, area + "_character")
                if self._place_to_target(index, target, "前台" if area == "on_field" else "后台"):
                    self._confirm_main_c_fielded()
                    return True
            return False

        # 前后台都优先安排首个主力，再用队友填充。
        if self.main_c and not self.main_c_first_fielded_confirmed:
            for index, obs in enumerate(self._observations["in_hand"]):
                self._check_stop()
                if obs.state == SlotState.KNOWN and obs.character.name == self.main_c:
                    placed = deploy(index) or placed
                    break
        for area in ("on_field", "off_field"):
            for index in range(len(self.in_hand_character)):
                self._check_stop()
                placed = deploy(index, area) or placed
        self.ensure_on_field_not_empty()
        self._confirm_main_c_fielded()
        return (collection is not None and collection.place(self)) or placed

    def place_on_field_character(self, character_in_hand: int) -> bool:
        """将手中的角色放置到前台（前台角色专用，优先占位）"""
        return self._place_to_target(
            character_in_hand,
            target_characters=self.on_field_character,
            area_type="前台"
        )

    def place_off_field_character(self, character_in_hand: int) -> bool:
        """将手中的角色放置到后台（后台角色专用）"""
        return self._place_to_target(
            character_in_hand,
            target_characters=self.off_field_character,
            area_type="后台"
        )

    def ensure_on_field_not_empty(self) -> bool:
        """校验前台角色列表是否为空。

        若前台（on_field_character）全部为空，则从后台（off_field_character）中按顺序取第一个非空角色，
        将其移动到前台第一个位置（索引 0）。

        :return: 若无需处理或移动成功返回 True；若前台为空且后台也无角色可移动则返回 False。
        """
        if any(o.state == SlotState.KNOWN and observation_identity(o) is not None
               for o in self._observations["on_field"]):
            return True
        if not self._layout_valid:
            return False

        for off_index, char in enumerate(self.off_field_character):
            obs = self._observations["off_field"][off_index]
            if (char is None or char.is_locked or char.is_npc or getattr(char, "is_hidden", False) or obs.state != SlotState.KNOWN
                    or observation_identity(obs) is None):
                continue
            logger.info(f"前台为空，提升后台角色 {char.name} (off_field[{off_index}]) 到前台 on_field[0]")
            return self.swap_character_between_areas(
                source_area_type='off_field',
                source_index=off_index,
                target_area_type='on_field',
                target_index=0,
            )

        logger.warning("前台为空且后台无角色可提升")
        return False

    def _place_to_target(self, character_in_hand, target_characters, area_type):
        if not 0 <= character_in_hand < len(self.in_hand_character):
            return False
        obs = self._observations["in_hand"][character_in_hand]
        char = self.in_hand_character[character_in_hand]
        if (obs.state != SlotState.KNOWN or char is None or char.is_locked or char.is_npc or getattr(char, "is_hidden", False)
                or char.is_placed):
            return False
        area = "on_field" if area_type == "前台" else "off_field"
        first_main = char.name == self.main_c and not self.main_c_first_fielded_confirmed
        if (self.main_c and not self.main_c_first_fielded_confirmed and not first_main
                and self.current_team_size >= self.max_team_size - 1):
            main = self._lookup_known_character(self.main_c)
            allowed_areas = ("on_field", "off_field") if main.position == Positioning.OnOffField else (
                ("on_field",) if main.position == Positioning.OnField else ("off_field",))
            replaceable = any(
                candidate.state == SlotState.KNOWN and not candidate.character.is_locked
                and not candidate.character.is_npc and not getattr(candidate.character, "is_hidden", False) and candidate.character.name != self.main_c
                for main_area in allowed_areas for candidate in self._observations[main_area])
            # 若填满另一区域会使首个主力无处上场，则保留一个人口槽位。
            if area not in allowed_areas and not replaceable:
                return False

        if self.current_team_size < self.max_team_size:
            for i, target in enumerate(target_characters):
                if target is None and self._observations[area][i].state == SlotState.EMPTY:
                    return self.swap_character_between_areas("in_hand", character_in_hand, area, i)
        first_main = char.name == self.main_c and not self.main_c_first_fielded_confirmed
        allowed = [
            (i, target) for i, target in enumerate(target_characters)
            if target is not None and self._observations[area][i].state == SlotState.KNOWN
            and not target.is_locked and not target.is_npc and not getattr(target, "is_hidden", False) and target.name != char.name
            and (first_main or (target.priority or 0) < (char.priority or 0))
        ]
        if not allowed:
            return False
        target_index, _ = min(allowed, key=lambda pair: pair[1].priority or 0)
        return self.swap_character_between_areas("in_hand", character_in_hand, area, target_index)

    def swap_character_between_areas(self, source_area_type, source_index,
                                     target_area_type, target_index):
        self._last_move_result = MoveResult(MoveStatus.REJECTED, "invalid_move",
            (source_area_type, source_index), (target_area_type, target_index))
        conflict = self._population_conflict()
        if conflict:
            self._last_move_result = replace(self._last_move_result, reason=conflict)
            return False
        field_areas = ("on_field", "off_field")
        bench_index = None
        if source_area_type == "in_hand" and target_area_type in field_areas:
            bench_index = source_index
        elif target_area_type == "in_hand" and source_area_type in field_areas:
            bench_index = target_index
        if bench_index is not None and bench_index in self._read_timed_deployment_slots():
            self._last_move_result = replace(self._last_move_result, reason="deployment_timer_locked")
            return False
        final_finish = getattr(self, "_final_finish_active", False)
        if final_finish:
            context = self._final_finish_context
            move = (source_area_type, source_index, target_area_type, target_index)
            if (context["done"] or context["permitted"] != move or context["attempts"] >= 3
                    or time.monotonic() >= context["deadline"]):
                return False
            context["attempts"] += 1
        elif self._preparation_deadline is not None:
            if self._purchase_finish_exhausted():
                self._last_move_result = replace(self._last_move_result, reason="purchase_finish_budget")
                return False
            if self._preparation_attempts >= self.preparation_budget["actions"]:
                self._last_move_result = replace(self._last_move_result, reason="preparation_action_budget")
                return False
            if time.monotonic() >= min(self._preparation_deadline,
                    self._formation_deadline or self._preparation_deadline):
                self._last_move_result = replace(self._last_move_result, reason="preparation_time_budget")
                return False
            self._preparation_attempts += 1
        valid = ("on_field", "off_field", "in_hand")
        if source_area_type not in valid or target_area_type not in valid:
            return False
        source_chars = getattr(self, source_area_type + "_character")
        target_chars = getattr(self, target_area_type + "_character")
        if not (0 <= source_index < len(source_chars) and 0 <= target_index < len(target_chars)):
            return False
        source_obs = self._observations[source_area_type][source_index]
        target_obs = self._observations[target_area_type][target_index]
        source_char = source_chars[source_index]
        target_char = target_chars[target_index]
        if any(area == "off_field" and index in self._backend_unknown_slots
               for area, index in ((source_area_type, source_index), (target_area_type, target_index))):
            self._last_move_result = replace(self._last_move_result, reason="backend_slot_protected_unknown")
            return False
        if "off_field" in (source_area_type, target_area_type) and not self._layout_valid:
            self._last_move_result = replace(self._last_move_result, reason="backend_layout_not_confirmed")
            return False
        if any(area == "off_field" and index not in self._backend_ordinary_slots
               for area, index in ((source_area_type, source_index), (target_area_type, target_index))):
            self._last_move_result = replace(self._last_move_result, reason="backend_slot_not_authenticated")
            return False
        if (source_obs.state != SlotState.KNOWN or source_char is None
                or source_char.is_locked or source_char.is_npc or getattr(source_char, "is_hidden", False)
                or target_obs.state in (SlotState.UNKNOWN, SlotState.LOCKED, SlotState.ITEM)
                or (target_char is not None and (target_char.is_locked or target_char.is_npc or getattr(target_char, "is_hidden", False)))):
            return False
        if self._pending_move is not None or observation_identity(source_obs) is None or observation_identity(target_obs) is None:
            return False
        if any(key[:3] == (source_area_type, source_index, target_area_type)
               and self._fielding_rejection_matches(key) for key in self._fielding_rejections):
            self._last_move_result = replace(self._last_move_result, reason="game_cannot_be_fielded")
            return False
        if source_area_type == "in_hand" and target_area_type != "in_hand" and target_obs.state == SlotState.EMPTY:
            possible_occupied = sum(o.state not in (SlotState.EMPTY, SlotState.LOCKED)
                                   or observation_identity(o) is None
                for area in ("on_field", "off_field") for o in self._observations[area])
            if possible_occupied >= self.max_team_size:
                self._last_move_result = replace(self._last_move_result, reason="population_capacity_guard")
                return False
        # 中央保护规则也覆盖备用布阵和优先级排序。
        predicted = {area: list(slots) for area, slots in self._observations.items()}
        predicted[source_area_type][source_index] = replace(target_obs, slot_index=source_index)
        predicted[target_area_type][target_index] = replace(source_obs, slot_index=target_index)
        stage = self._formation_stage()
        decision = formation_change_allowed(self.formation_config, self._observations, predicted, stage=stage)
        if not decision.allowed:
            self._last_move_result = replace(self._last_move_result, reason=decision.reason)
            logger.info(f"拒绝阵容替换：{decision.reason}")
            return False
        self._check_stop()
        if final_finish:
            self._check_page_navigation_deadline(self._final_finish_context["deadline"])
        source = getattr(self, source_area_type + "_area")[source_index]
        target = getattr(self, target_area_type + "_area")[target_index]
        self._population_current = None
        self._population_read_key = None
        self._equipment_dirty = True
        self._invalidate_level()
        self._placement_pending = True
        self._pending_move = pending = {
            "source": (source_area_type, source_index), "target": (target_area_type, target_index),
            "source_before": source_obs, "target_before": target_obs,
            "layout": self._layout_revision, "positions": (source, target),
            "preparation_id": self._preparation_id,
        }
        self._record_checkpoint(phase="move_pending", pending_actions=[
            f"swap:{source_area_type}:{source_index}:{source_char.name}->{target_area_type}:{target_index}"])
        # 拖拽一旦以槽位为目标，初始空位基线就失效。
        # 历史占位仅作为受保护且未确认的值保留。
        self._set_observation(source_area_type, SlotObservation(
            source_index, SlotState.UNKNOWN, evidence="pending_drag"))
        self._set_observation(target_area_type, SlotObservation(
            target_index, SlotState.UNKNOWN, evidence="pending_drag"))
        self._dirty_slots.update({(source_area_type, source_index), (target_area_type, target_index)})
        dragged = self._safe_drag_to(*source, *target, trace=False)
        pending["drag_succeeded"] = bool(dragged)
        self.operator.sleep(0.5)
        fielding_rejected = bool(self.operator.locate(
            CWIMG.CANNOT_BE_FIELDED, from_x=0.25, from_y=0.25, to_x=0.75, to_y=0.75))
        pending["fielding_rejected"] = bool(dragged and fielding_rejected)
        if fielding_rejected:
            self.operator.click_point(0.5, 0.5, after_sleep=1)
        first_capture = None
        evidence_after = time.monotonic()
        if source_area_type == "in_hand" and target_area_type != "in_hand":
            if dragged and not fielding_rejected:
                outcome = self.handle_special_event()
                if isinstance(outcome, tuple):
                    event_handled, frame, captured_at = outcome
                    pending["event_handled"] = event_handled
                    if not event_handled and frame is not None:
                        first_capture = frame, captured_at
                    else:
                        evidence_after = time.monotonic()
        # 只接受拖拽和随后的事件处理完成之后取得的端点，不继承拖拽前缓存。
        pending["evidence_after"] = evidence_after
        pending["endpoint_evidence"] = {}
        # 确认两个端点，包括返回备战区角色的星级。
        # 复用这些已打开的面板，避免后续强制全量扫描备战区。
        ends = self._read_pending_move_endpoints(pending, target_first=True, first_capture=first_capture)
        if pending is not self._pending_move:
            raise RuntimeError("拖拽确认期间待确认动作已变化，交由整备恢复")
        source_after, target_after = self._handle_pending_move_selection_event(pending, ends)
        result = self._classify_pending_move(pending, source_after, target_after)
        self._last_move_result = replace(result, source=(source_area_type, source_index),
                                        target=(target_area_type, target_index))
        if (target_after.state == SlotState.KNOWN and target_after.character.name == source_char.name
                and source_after.state == SlotState.UNKNOWN):
            # 历史身份可保护占位角色，但绝不能认证移动。
            source_chars[source_index] = target_char
        self._reconcile_placed()
        success = bool(result)
        self._placement_pending = result.status == MoveStatus.INDETERMINATE
        if not self._placement_pending:
            self._pending_move = None
            self._record_checkpoint(phase="preparation", pending_actions=[])
        if success:
            if self._preparation_deadline is not None:
                self._preparation_moves += 1
            self._confirm_main_c_fielded()
            self._reconcile_purchase_pending()
            if self._record_checkpoint(phase="preparation", pending_actions=[]):
                self._collect_verified_inventory_details(
                    (target_area_type, target_index, target_after),
                    (source_area_type, source_index, source_after))
        logger.info(f"[换人确认] 结果={result.status} 原因={result.reason} "
                    f"来源={source_area_type}[{source_index}]:{observation_identity(source_after)} "
                    f"目标={target_area_type}[{target_index}]:{observation_identity(target_after)} "
                    f"布局版本={self._layout_revision} 观察版本={self._snapshot_revision}")
        if not success:
            self._vision.capture_sample("formation_move_" + result.status.value,
                {"evidence": f"source={source_area_type}:{source_index};target={target_area_type}:{target_index};"
                             f"layout={self._layout_revision};reason={result.reason}"}, critical=True)
        return success

    def sort_characters_by_priority(self, area_type: str) -> bool:
        """
        对指定区域的角色按优先级进行排序，高优先级角色靠前

        :param area_type: 区域类型 ('on_field', 'off_field')
        :return: 排序操作是否成功
        """
        # 验证区域类型
        if area_type not in ['on_field', 'off_field']:
            logger.error(f"无效的区域类型: {area_type}，只支持 'on_field' 或 'off_field'")
            return False

        # 获取区域信息
        if area_type == 'on_field':
            characters = self.on_field_character
            area_name = "前台"
        else:  # 后台区域。
            characters = self.off_field_character
            area_name = "后台"

        if (area_type == "off_field" and not self._layout_valid
                or any(observation_identity(obs) is None for obs in self._observations[area_type])):
            return False
        logger.info(f"开始对{area_name}区域角色按优先级排序")

        # 创建包含角色、索引和优先级的列表
        char_info_list = []
        for i, char in enumerate(characters):
            if (self._observations[area_type][i].state == SlotState.LOCKED
                    or char is not None and (char.is_locked or char.is_npc or getattr(char, "is_hidden", False))
                    or area_type == "off_field" and i in self._backend_support_slots):
                continue
            if char is not None:
                char_info_list.append({
                    'character': char,
                    'index': i,
                    'priority': char.priority
                })
            else:
                char_info_list.append({
                    'character': None,
                    'index': i,
                    'priority': -1  # 空位置优先级设为-1，排在最后
                })

        # 按优先级降序排序（高优先级在前）
        sorted_char_info = sorted(char_info_list, key=lambda x: x['priority'], reverse=True)

        # 执行排序交换
        success_count = 0
        movable_positions = [info['index'] for info in char_info_list]
        for target_pos, target_info in zip(movable_positions, sorted_char_info):
            current_pos = target_info['index']

            # 如果已经在正确位置，跳过
            if current_pos == target_pos:
                continue

            # 找到目标位置当前的角色信息
            target_current_info: dict[str, Any] | None = None
            for info in char_info_list:
                if info['index'] == target_pos:
                    target_current_info = info
                    break

            # 如果目标位置为空或优先级较低，执行交换
            if (target_current_info is None or
                    target_current_info['character'] is None or
                    target_current_info['priority'] <= target_info['priority']):

                # 执行交换
                if self.swap_character_between_areas(
                        source_area_type=area_type,
                        source_index=current_pos,
                        target_area_type=area_type,
                        target_index=target_pos
                ):
                    success_count += 1
                    logger.info(f"{area_name}区域位置交换: [{current_pos}] <-> [{target_pos}]")

                    # 更新char_info_list中的索引信息
                    for info in char_info_list:
                        if info['index'] == current_pos:
                            info['index'] = target_pos
                        elif info['index'] == target_pos:
                            info['index'] = current_pos

        logger.info(f"{area_name}区域优先级排序完成，成功交换 {success_count} 次")
        return success_count > 0

    def sort_all_areas_by_priority(self) -> bool:
        """
        对所有区域（前台和后台）的角色按优先级进行排序

        :return: 排序操作是否成功
        """
        logger.info("开始对所有区域进行优先级排序")

        field_success = self.sort_characters_by_priority('on_field')
        offfield_success = self.sort_characters_by_priority('off_field')

        overall_success = field_success or offfield_success

        if overall_success:
            logger.info("所有区域优先级排序完成")
        else:
            logger.info("无需进行排序操作")

        return overall_success

    # Yukki：拖动异常后的按键释放不依赖原移动是否成功。
    def _release_pointer_unconditionally(self):
        # 紧急释放绕过带停止检查的操作器包装，但绝不绕过停止请求本身。
        try:
            if self.operator.type == "Local":
                import pyautogui
                pyautogui.mouseUp(button="left")
            elif getattr(self.operator, "driver", None) is not None:
                from selenium.webdriver.common.actions.action_builder import ActionBuilder
                actions = ActionBuilder(self.operator.driver)
                actions.pointer_action.pointer_up()
                actions.perform()
            else:
                return False
            return True
        except Exception as error:
            logger.warning(f"中断拖动后释放鼠标失败：{error}")
            return False

    def _safe_drag_to(self, *args, **kwargs):
        self._check_stop()
        if getattr(self, "_final_finish_active", False):
            self._check_page_navigation_deadline(self._final_finish_context["deadline"])
        completed = False
        try:
            completed = bool(self.operator.drag_to(*args, **kwargs))
            self._check_stop()
            return completed
        finally:
            event = getattr(self.operator, "stop_event", None)
            if not completed or (event is not None and event.is_set()):
                self._release_pointer_unconditionally()

    def _reconcile_form_change_pending(self):
        """事件退场并重新确认库存后结束形态待核实，不要求商店价格变化。"""
        if (not self._form_change_pending or self._bench_dirty
                or self._selection_event_pending is not None or self._pending_move is not None):
            return
        observations = [(area, index, obs) for area, slots in self._observations.items()
                        for index, obs in enumerate(slots)]
        complete = all(observation_identity(obs) is not None and (area, index) not in self._dirty_slots
                       for area, index, obs in observations)
        for name in tuple(self._form_change_pending):
            matches = [(area, index, obs) for area, index, obs in observations
                       if obs.character is not None and obs.character.name == name]
            confirmed = (all(obs.state == SlotState.KNOWN and observation_identity(obs) is not None
                             and type(obs.stars) is int and 1 <= obs.stars <= 3
                             and (area, index) not in self._dirty_slots
                             for area, index, obs in matches) if matches else complete)
            if confirmed:
                self._form_change_pending.pop(name, None)
                logger.info(f"[形态复核] {name} 事件已退场且库存已重新确认，清除待确认标记；"
                            f"最近实际价格={self._observed_prices.get(name)}")

    def _reconcile_purchase_pending(self):
        if self._bench_dirty:
            return  # 未观测的购买落位或合成槽位，不能沿用旧 EMPTY。
        self._reconcile_form_change_pending()
        observations = [o for area in self._observations for o in self._observations[area]]
        complete = all(observation_identity(o) is not None for o in observations)
        for name in list(self._purchase_pending_names):
            matches = [o for o in observations if o.state == SlotState.KNOWN
                       and o.character is not None and o.character.name == name]
            main_purchase_on_bench = (name == self.main_c
                and name in self._confirmed_purchase_names
                and any(observation_identity(o) == ("known", name) and self._complete_slot_observation(o)
                        for o in self._observations["in_hand"]))
            if not matches:
                if complete:
                    self._purchase_pending_names.discard(name)
            elif (all(o.stars is not None and observation_identity(o) is not None for o in matches)
                  and (name != self.main_c or self.main_c_first_fielded_confirmed or main_purchase_on_bench)):
                # 交易获证实后，解除未知交易对就绪的阻塞。首次部署仍交由布阵规划。
                self._purchase_pending_names.discard(name)

    def _invalidate_character_evidence(self, name, reason, *, level_changed=True):
        self._snapshot_revision += 1
        char = self._lookup_known_character(name)
        if char is not None:
            char.stars = 0
        for area, observations in self._observations.items():
            for index, obs in enumerate(observations):
                if obs.character is not None and obs.character.name == name:
                    # 形态事件后身份和占用证据仍保留，但星级证据失效。
                    observations[index] = replace(obs, stars=None)
                    self._slot_evidence.pop((area, index), None)
                    self._dirty_slots.add((area, index))
        self._equipment_dirty = True
        self._equipment_checked.pop(name, None)
        if level_changed:
            self._invalidate_level()
        logger.info(f"角色星级证据失效：{name}，原因={reason}")

    def _refresh_dirty_field(self):
        pending = [(area, index) for area, index in sorted(self._dirty_slots.copy())
                   if area != "in_hand" and index < len(self._observations[area])]
        needs_input = any(area != "off_field" or self._layout_valid for area, _ in pending)
        if needs_input and not self._set_shop_open(False):
            self._fail_battle("field_scan_shop_not_closed")
        for area, index in pending:
            obs = self._observe_slot(area, index, count_stars=True,
                                     use_backup_ocr=area == "off_field")
            self._set_observation(area, obs)
        self._reconcile_placed()
        self._confirm_main_c_fielded()
        self._reconcile_purchase_pending()

    def _place_stage_formation(self):
        placed = False
        if self._placement_pending and self._pending_move is None and all(
                observation_identity(o) is not None for area in ("on_field", "off_field")
                for o in self._observations[area]):
            self._placement_pending = False
        self._begin_preparation()
        if self._formation_deadline is None:
            self._formation_deadline = min(self._preparation_deadline,
                time.monotonic() + self.preparation_budget["seconds"])
        while self._preparation_attempts < self.preparation_budget["actions"]:
            self._check_stop()
            if (self._placement_pending or time.monotonic() >= self._formation_deadline
                    or self._purchase_finish_exhausted()):
                break
            stage = self._formation_stage()
            if stage is None:
                return placed
            for area, position in (("on_field", Positioning.OnField), ("off_field", Positioning.OffField)):
                for name in getattr(stage, area):
                    self._lookup_known_character(name).position = position
            preferred = (self.main_c,) if self.main_c and not self.main_c_first_fielded_confirmed else ()
            if self._formation_plan and (stage != self._formation_plan_stage or not validate_formation_sequence(
                    self.formation_config, stage, self._observations, self.max_team_size,
                    self._formation_plan, preferred, excluded_moves=self._excluded_moves())):
                self._formation_plan = ()
                logger.warning("[布阵计划] 目标或实际端点已变化，停止旧计划并重新规划")
            if not self._formation_plan:
                self._formation_plan = plan_formation_sequence(self.formation_config, stage, self._observations,
                    self.max_team_size, preferred, excluded_moves=self._excluded_moves())
                self._formation_plan_stage = stage
            if not self._formation_plan:
                # 成功重新建立目标后，关闭被中断的中间计划；
                # 仅要求实际持有目标到位，尚未买到的角色不能永久保留旧计划标记。
                # 全部区域身份仍须可靠，不能因未读到备战区目标就认为它已消失。
                held = {o.character.name for area, slots in self._observations.items()
                        for index, o in enumerate(slots)
                        if area != "in_hand" or index not in self._timed_deployment_slots
                        if o.state == SlotState.KNOWN and observation_identity(o) is not None}
                if (all(observation_identity(o) is not None
                        for slots in self._observations.values() for o in slots)
                        and all(any(o.state == SlotState.KNOWN and observation_identity(o) is not None
                                    and o.character.name == name for o in self._observations[area])
                                for area in ("on_field", "off_field")
                                for name in getattr(stage, area) if name in held)):
                    self._formation_plan_incomplete = False
                    self._formation_successor_prefix_pending = False
                logger.info(f"[布阵] 阶段={stage.name} 无更多安全移动，排除候选={len(self._excluded_moves())}")
                break
            move = self._formation_plan[0]
            key = self._move_key(move.source_area, move.source_index, move.target_area, move.target_index)
            snapshot, layout = self._snapshot_revision, self._layout_revision
            logger.info(f"[布阵] 阶段={stage.name} 原因={move.reason} "
                f"{move.source_area}[{move.source_index}]->{move.target_area}[{move.target_index}] "
                f"观察版本={snapshot} 布局版本={layout}")
            self._check_stop()
            if (snapshot, layout) != (self._snapshot_revision, self._layout_revision):
                continue
            attempts_before = self._preparation_attempts
            prefix_was_pending = self._formation_successor_prefix_pending
            prefix_attempt = move.reason == "protected_successor_prefix"
            if prefix_attempt:
                # 在输入前保留交接意图；只有双端确认后才会重算并释放旧保护。
                self._formation_successor_prefix_pending = True
                self._formation_plan_incomplete = True
            changed = self.swap_character_between_areas(move.source_area, move.source_index,
                move.target_area, move.target_index)
            if self._preparation_attempts == attempts_before:
                self._preparation_attempts += 1
            if changed:
                placed = True
                self._move_failures.pop(key, None)
                self._formation_plan = self._formation_plan[1:]
                self._formation_plan_incomplete = (bool(self._formation_plan)
                    or self._formation_successor_prefix_pending)
            elif self._last_move_result.status == MoveStatus.INDETERMINATE or self._placement_pending:
                break
            else:
                self._formation_plan = ()
                if prefix_attempt:
                    self._formation_successor_prefix_pending = prefix_was_pending
                    self._formation_plan_incomplete = prefix_was_pending
                increment = (1 if self._last_move_result.status == MoveStatus.CONFIRMED_UNCHANGED
                    else self.preparation_budget["move_retries"] + 1)
                self._move_failures[key] = self._move_failures.get(key, 0) + increment
        self._confirm_main_c_fielded()
        return placed

    def _report_round(self, number, started, phase_before, sale):
        phases = {key: round(value - phase_before.get(key, 0), 2)
                  for key, value in self.phase_seconds.items() if value > phase_before.get(key, 0)}
        counts = {area: {state.value: sum(o.state == state for o in observations) for state in SlotState}
                  for area, observations in self._observations.items()}
        roster = {area: [(o.character.name, o.stars) for o in self._observations[area]
                         if o.state == SlotState.KNOWN] for area in ("on_field", "off_field")}
        level = self._last_level_read.level if self._last_level_read else None
        stage = self._formation_stage()
        logger.info(f"货币战争回合={number} 总耗时={time.monotonic()-started:.2f}s "
                    f"阶段={stage.name if stage else '固定阵容'} 主C已上阵={self.main_c_first_fielded_confirmed} "
                    f"最近读取等级={level} 最近读取金币={self._last_coins_read} 血量={self._last_health_read.current if self._last_health_read else None} 本场结果={self._last_battle_outcome} "
                    f"场上名称与星级={roster} 羁绊={confirmed_trait_counts(self.formation_config, self._observations)} "
                    f"槽位={counts} 卖出={sale.confirmed} 商店={self._last_shopping_result} 分段={phases}")

    def _report_runtime_identity(self):
        # 仅磁盘哈希不能识别运行中应用缓存的类。
        logger.info(f"货币战争内存流程版本={self.FLOW_REVISION} "
                    f"阶段等待秒数：页面={self.PAGE_LOCATE_TIMEOUT} "
                    f"入局={self.ENTRY_TRANSITION_TIMEOUT} 关卡={self.STAGE_TRANSITION_TIMEOUT} "
                    f"出战按钮={self.BATTLE_BUTTON_TIMEOUT} 准备宽限={self.PREPARATION_GRACE_SECONDS} "
                    f"结算={self.REWARD_TRANSITION_TIMEOUT} 事件={self.EVENT_TRANSITION_TIMEOUT} "
                    f"稳定={self.STAGE_SETTLE_SECONDS} 战斗复核={self.BATTLE_TIMEOUT} "
                    f"战斗总上限={self.BATTLE_MAX_WAIT_SECONDS}")
        paths = [Path(__file__).resolve()]
        for name in ("logic", "formation", "vision", "characters", "preparation", "layout", "session", "economy", "shop_overlay", "equipment_choice", "policy", "equipment_policy", "shopping_batch", "coins", "images", "paths", "stop_compat"):
            module = sys.modules.get(f"{__package__}.{name}")
            location = getattr(module, "__file__", None)
            if location:
                paths.append(Path(location).resolve())
            else:
                logger.warning(f"无法核验已导入模块路径：{__package__}.{name}")
        if self._strategy_path:
            paths.append(self._strategy_path)
        for path in paths:
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                logger.info(f"货币战争运行文件={path} SHA256={digest}")
            except OSError as error:
                logger.warning(f"无法核验运行文件 {path}: {error}")
        logger.info(f"货币战争运行参数：min_coins={self.min_coins} min_level={self.min_level} "
                    f"mid_level={self.mid_level} main_c={self.main_c} "
                    f"search_level={self.main_c_search_level} "
                    f"main_c_search_min_coins={self.main_c_search_min_coins} "
                    f"main_c_search_purchase_reserve_gold={self.main_c_search_purchase_reserve_gold} "
                    f"action_costs=observed_only "
                    f"economy={self.economy_config} equipment_interval={self.equipment_interval_battles} "
                    f"budgets={self.shopping_budget} shopping_total_seconds=unlimited")
