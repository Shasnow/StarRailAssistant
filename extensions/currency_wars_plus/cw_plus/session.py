"""有界的本地会话提示，不包含棋盘观测或可执行动作。
调用方须确认实时页面和角色列表后才能继续。
待处理动作只是供人阅读的摘要，绝不是恢复时重放的指令。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Sequence
import uuid

CHECKPOINT_VERSION = 6
GAME_VERSION = "4.7"
SEASON_ID = "2"
DEFAULT_MAX_BYTES = 64 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_EVENTS = 64
MAX_PENDING_ACTIONS = 16
MAX_SUMMARY_CHARS = 256
MAX_CYCLES = 2**31 - 1
FINAL_SHOP_EVENT_PREFIX = "final_shop:"
_UNSET = object()
_V2_FIELDS = {"last_battle_outcome", "terminal_outcome", "terminal_evidence",
              "terminal_confirmed_at", "execution_status", "terminal_navigation_step"}
_V3_FIELDS = {"confirmed_battle_count", "active_economy_stage_index", "pending_battle_id",
              "last_counted_battle_id", "equipment_battles_since_check",
              "last_equipment_check_battle_id", "equipment_batch_state"}
_V4_FIELDS = {"session_mode", "observed_round", "observed_level"}
_V5_FIELDS = {"confirmed_battle_lower_bound"}
_V6_FIELDS = {"game_version", "season_id", "season_event_receipt"}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _text(value: object, label: str, limit: int) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(char) < 32 for char in value)):
        raise ValueError(f"Invalid {label}")
    return value


def _uuid(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Invalid {label}")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise ValueError(f"Invalid {label}") from exc
    if str(parsed) != value:
        raise ValueError(f"Invalid {label}")
    return value


def _fingerprint(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("strategy_fingerprint must be a SHA256 hex digest")
    return value


def _summaries(value: object, label: str, maximum: int) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or len(value) > maximum:
        raise ValueError(f"Invalid {label}")
    result = tuple(_text(item, label, MAX_SUMMARY_CHARS) for item in value)
    if len(set(result)) != len(result):
        raise ValueError(f"Duplicate {label}")
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate checkpoint field")
        result[key] = value
    return result


def _event_receipt(value):
    """持久化事件输入曾被尝试的证据，恢复时据此观察结果。"""
    if value is None:
        return None
    keys = {"event", "step", "target", "input_attempted", "confirmed"}
    optional = {"choices", "rejected", "confirm_attempts", "effect_restoration_attempted"}
    if not isinstance(value, dict) or not keys <= set(value) or set(value) - keys - optional:
        raise ValueError("Invalid season event receipt fields")
    for key in ("event", "step"):
        _text(value[key], "season event " + key, MAX_SUMMARY_CHARS)
    target = value["target"]
    if (not isinstance(target, str) or len(target) > MAX_SUMMARY_CHARS
            or any(ord(char) < 32 for char in target)):
        raise ValueError("Invalid season event target")
    if any(type(value[key]) is not bool for key in ("input_attempted", "confirmed")):
        raise ValueError("Invalid season event confirmation flag")
    for key, maximum in (("choices", 2), ("rejected", 12)):
        if key in value:
            _summaries(value[key], "season event " + key, maximum)
    if "confirm_attempts" in value and (type(value["confirm_attempts"]) is not int
            or not 0 <= value["confirm_attempts"] <= 3):
        raise ValueError("Invalid event confirmation attempts")
    if "effect_restoration_attempted" in value and (value["event"] != "选择主角"
            or value["step"] != "drag" or value["effect_restoration_attempted"] is not True):
        raise ValueError("Invalid protagonist effect restoration receipt")
    return dict(value)


def _context(mode, observed_round, level):
    if mode not in (None, "standard", "overclock"):
        raise ValueError("Invalid session mode")
    if observed_round is not None:
        if (not isinstance(observed_round, (tuple, list)) or len(observed_round) != 2
                or any(type(v) is not int or not 1 <= v <= 99 for v in observed_round)):
            raise ValueError("Invalid observed round")
        observed_round = tuple(observed_round)
    if level is not None and (type(level) is not int or not 1 <= level <= 20):
        raise ValueError("Invalid observed level")
    return mode, observed_round, level


def _association_issue(old, mode, observed_round, level):
    # 用户约定：同攻略的未结束记录，模式、回合、等级一致就按同一局续跑。
    # 无须再区分相同上下文的人工重开；单独模式一致仍不足以恢复历史。
    # 终局历史不进入新的实时跟踪；终局页由调用方重新认证。
    if old.terminal_outcome != "unknown":
        return "previous_game_terminal"
    if old.session_mode != mode or mode is None:
        return "session_mode_changed_or_unknown"
    if old.observed_round is None or observed_round is None:
        return "session_round_unverified"
    if observed_round != old.observed_round:
        # 停止期间可能手动推进甚至重开，不能从回合差推算战斗次数。
        return "session_round_changed"
    if old.observed_level is None or level is None:
        return "session_level_unverified"
    if level < old.observed_level:
        return "session_level_regressed"
    return None


def tea_entry_attempted(receipt):
    return (isinstance(receipt, dict) and receipt.get("input_attempted") is True
            and receipt.get("confirmed") is False
            and receipt == dict(event="幕后茶歇", step="entry", target="幕后茶歇",
                                input_attempted=True, confirmed=False))


def pending_tea_entry(checkpoint, fingerprint, mode):
    return (checkpoint is not None and not checkpoint.finalized
            and checkpoint.terminal_outcome == "unknown"
            and (checkpoint.game_version, checkpoint.season_id) == (GAME_VERSION, SEASON_ID)
            and checkpoint.strategy_fingerprint == fingerprint
            and checkpoint.session_mode == mode and mode in ("standard", "overclock")
            and checkpoint.observed_round is not None and checkpoint.observed_level is not None
            and checkpoint.pending_battle_id is None
            and checkpoint.pending_actions == ("season_event:幕后茶歇:entry",)
            and tea_entry_attempted(checkpoint.season_event_receipt))


def pending_garden_confirmation(checkpoint, fingerprint, mode):
    receipt = checkpoint.season_event_receipt if checkpoint is not None else None
    return bool(receipt and not checkpoint.finalized and checkpoint.terminal_outcome == 'unknown'
        and (checkpoint.game_version, checkpoint.season_id) == (GAME_VERSION, SEASON_ID)
        and checkpoint.strategy_fingerprint == fingerprint and checkpoint.session_mode == mode
        and mode in ('standard', 'overclock') and checkpoint.pending_battle_id is None
        and checkpoint.equipment_batch_state != 'in_progress'
        and checkpoint.observed_round is not None and checkpoint.observed_level is not None
        and checkpoint.pending_actions == ('season_event:奇兽花园:confirm',)
        and receipt['event'] == '奇兽花园' and receipt['step'] == 'confirm'
        and receipt['input_attempted'] and not receipt['confirmed'] and receipt['target']
        and receipt.get('confirm_attempts', 0) >= 1)


@dataclass(frozen=True)
class SessionCheckpoint:
    run_id: str
    strategy_fingerprint: str
    version: int = CHECKPOINT_VERSION
    completed_cycles: int = 0
    phase: str = "unknown"
    last_outcome: str = "none"
    confirmed_events: tuple[str, ...] = ()
    pending_actions: tuple[str, ...] = ()
    finalized: bool = False
    association: str = "new"
    previous_run_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    last_battle_outcome: str = "unknown"
    terminal_outcome: str = "unknown"
    terminal_evidence: str = "none"
    terminal_confirmed_at: str = "none"
    execution_status: str = "running"
    terminal_navigation_step: str = "none"
    # 脚本循环包含非战斗节点，绝不用于重建实际战斗历史。
    # None 表示恢复前的历史未知。
    confirmed_battle_count: int | None = 0
    # 历史总数未知时，仍保留本次跟踪中真实完成的场次数下界。
    # 不能把下界冒充精确总数，也不能从循环、回合或入战意图推算。
    confirmed_battle_lower_bound: int = 0
    active_economy_stage_index: int = 0
    pending_battle_id: str | None = None
    last_counted_battle_id: str | None = None
    equipment_battles_since_check: int = 0
    last_equipment_check_battle_id: str | None = None
    equipment_batch_state: str = "idle"
    # 仅用于关联核验，不用于恢复棋盘或推算战斗次数。
    session_mode: str | None = None
    observed_round: tuple[int, int] | None = None
    observed_level: int | None = None
    game_version: str = GAME_VERSION
    season_id: str = SEASON_ID
    season_event_receipt: dict | None = None


def _validated(checkpoint: SessionCheckpoint) -> SessionCheckpoint:
    if type(checkpoint.version) is not int or checkpoint.version != CHECKPOINT_VERSION:
        raise ValueError("Unsupported checkpoint version")
    _uuid(checkpoint.run_id, "run_id")
    _fingerprint(checkpoint.strategy_fingerprint)
    _text(checkpoint.game_version, "game_version", 32)
    _text(checkpoint.season_id, "season_id", 32)
    event_receipt = _event_receipt(checkpoint.season_event_receipt)
    if type(checkpoint.completed_cycles) is not int or not 0 <= checkpoint.completed_cycles <= MAX_CYCLES:
        raise ValueError("Invalid completed_cycles")
    for label in ("confirmed_battle_count", "confirmed_battle_lower_bound",
                  "active_economy_stage_index", "equipment_battles_since_check"):
        value = getattr(checkpoint, label)
        if label == "confirmed_battle_count" and value is None:
            continue
        if type(value) is not int or not 0 <= value <= MAX_CYCLES:
            raise ValueError(f"Invalid {label}")
    if (checkpoint.confirmed_battle_count is not None
            and checkpoint.confirmed_battle_lower_bound > checkpoint.confirmed_battle_count):
        raise ValueError("Battle lower bound cannot exceed the known total")
    for label in ("pending_battle_id", "last_counted_battle_id", "last_equipment_check_battle_id"):
        value = getattr(checkpoint, label)
        if value is not None:
            _uuid(value, label)
    if (checkpoint.pending_battle_id is not None
            and checkpoint.pending_battle_id == checkpoint.last_counted_battle_id):
        raise ValueError("A counted battle cannot remain pending")
    if checkpoint.equipment_batch_state not in ("idle", "in_progress", "completed", "interrupted"):
        raise ValueError("Invalid equipment_batch_state")
    _text(checkpoint.phase, "phase", 64)
    _text(checkpoint.last_outcome, "last_outcome", 64)
    if checkpoint.last_battle_outcome not in ("unknown", "success", "failure"):
        raise ValueError("Invalid battle outcome")
    if checkpoint.terminal_outcome not in ("unknown", "won", "lost"):
        raise ValueError("Invalid terminal outcome")
    if checkpoint.execution_status not in ("running", "stopped", "error", "completed"):
        raise ValueError("Invalid execution status")
    _text(checkpoint.terminal_evidence, "terminal_evidence", MAX_SUMMARY_CHARS)
    _text(checkpoint.terminal_navigation_step, "terminal_navigation_step", 64)
    _text(checkpoint.terminal_confirmed_at, "terminal_confirmed_at", 64)
    if checkpoint.terminal_confirmed_at != "none":
        stamp = datetime.fromisoformat(checkpoint.terminal_confirmed_at.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Invalid terminal confirmation time")
    events = _summaries(checkpoint.confirmed_events, "confirmed_events", MAX_EVENTS)
    pending = _summaries(checkpoint.pending_actions, "pending_actions", MAX_PENDING_ACTIONS)
    if type(checkpoint.finalized) is not bool:
        raise ValueError("Invalid finalized flag")
    if checkpoint.association not in ("new", "resumed", "uncertain"):
        raise ValueError("Invalid session association")
    if checkpoint.previous_run_id is not None:
        _uuid(checkpoint.previous_run_id, "previous_run_id")
        if checkpoint.previous_run_id == checkpoint.run_id:
            raise ValueError("Invalid previous_run_id")
    for label in ("created_at", "updated_at"):
        stamp = _text(getattr(checkpoint, label), label, 64)
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Invalid {label}") from exc
        if parsed.tzinfo is None:
            raise ValueError(f"Invalid {label}")
    if checkpoint.finalized and (checkpoint.pending_actions or checkpoint.pending_battle_id is not None
                                 or event_receipt is not None):
        raise ValueError("Finalized sessions cannot retain pending actions")
    mode, observed_round, level = _context(checkpoint.session_mode,
                                         checkpoint.observed_round, checkpoint.observed_level)
    return replace(checkpoint, confirmed_events=events, pending_actions=pending,
                   session_mode=mode, observed_round=observed_round, observed_level=level,
                   season_event_receipt=event_receipt)


# Yukki：攻略内容指纹用于隔离不同策略的会话提示。
def strategy_fingerprint(path: Path) -> str:
    """对攻略文件的完整原文求哈希，并拒绝异常大的输入。"""
    with Path(path).open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Strategy file too large")
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class SessionRecovery:
    checkpoint: SessionCheckpoint
    reason: str
    resumed: bool
    persisted: bool
    detail: str = ""


# ssyb：存档仅保存上下文与摘要，不存储可重放的界面动作。
class SessionStore:
    """一个明确选定的检查点路径；构造对象时绝不访问磁盘。"""

    def __init__(self, path: Path, max_bytes: int = DEFAULT_MAX_BYTES):
        if type(max_bytes) is not int or not 256 <= max_bytes <= MAX_FILE_BYTES:
            raise ValueError("Invalid checkpoint size limit")
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.checkpoint: SessionCheckpoint | None = None
        self.last_error: str | None = None

    def _read(self) -> tuple[SessionCheckpoint | None, str, str]:
        try:
            with self.path.open("rb") as handle:
                raw = handle.read(self.max_bytes + 1)
        except FileNotFoundError:
            return None, "checkpoint_missing", ""
        except OSError as exc:
            return None, "checkpoint_read_failed", str(exc)
        if len(raw) > self.max_bytes:
            return None, "checkpoint_too_large", "Size limit exceeded"
        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
            if not isinstance(data, dict):
                raise ValueError("Checkpoint must be an object")
            if type(data.get("version")) is not int or data["version"] not in (1, 2, 3, 4, 5, CHECKPOINT_VERSION):
                return None, "checkpoint_version_unsupported", "Unsupported or missing version"
            legacy_version = data["version"]
            if legacy_version in (1, 2, 3, 4, 5):
                missing = _V6_FIELDS | (_V5_FIELDS if legacy_version < 5 else set()) | (_V4_FIELDS if legacy_version < 4 else set()) | (
                    _V3_FIELDS if legacy_version < 3 else set()) | (
                    _V2_FIELDS if legacy_version == 1 else set())
                if set(data) != {item.name for item in fields(SessionCheckpoint)} - missing:
                    raise ValueError("Unexpected or missing legacy checkpoint fields")
            if legacy_version == 1:
                data.update(
                            last_battle_outcome=data["last_outcome"] if data["last_outcome"] in ("success", "failure") else "unknown",
                            terminal_outcome="won" if data["last_outcome"] == "game_won" else "lost" if data["last_outcome"] == "game_lost" else "unknown",
                            terminal_evidence="legacy_checkpoint", terminal_confirmed_at="none",
                            execution_status="completed" if data["finalized"] else "running",
                            terminal_navigation_step="complete" if data["finalized"] else "none")
            if legacy_version in (1, 2):
                data.update(version=CHECKPOINT_VERSION, confirmed_battle_count=None,
                            active_economy_stage_index=0, pending_battle_id=None,
                            last_counted_battle_id=None, equipment_battles_since_check=0,
                            last_equipment_check_battle_id=None, equipment_batch_state="idle")
            if legacy_version in (1, 2, 3):
                data.update(version=CHECKPOINT_VERSION, session_mode=None,
                            observed_round=None, observed_level=None)
            if legacy_version in (1, 2, 3, 4):
                # 旧档已知总数本身就是可靠下界；未知总数从零积累新增完成证据。
                # 入战事件与 completed_cycles 都不足以补造旧完成场次。
                data.update(version=CHECKPOINT_VERSION,
                            confirmed_battle_lower_bound=data["confirmed_battle_count"]
                            if type(data["confirmed_battle_count"]) is int else 0)
            if legacy_version in (1, 2, 3, 4, 5):
                # 旧赛季存档仍可读取用于诊断，不能重新标记成当前赛季的运行证据。
                data.update(version=CHECKPOINT_VERSION, game_version="legacy",
                            season_id="legacy", season_event_receipt=None)
            if set(data) != {item.name for item in fields(SessionCheckpoint)}:
                raise ValueError("Unexpected or missing checkpoint fields")
            snapshot = _validated(SessionCheckpoint(**data))
        except (UnicodeError, ValueError, TypeError, RecursionError, OverflowError) as exc:
            return None, "checkpoint_invalid", str(exc)
        return snapshot, "loaded", ""

    @staticmethod
    def _checkpoint_contents(checkpoint: SessionCheckpoint) -> bytes:
        return json.dumps(asdict(_validated(checkpoint)), ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")

    def _save(self, *, expected_contents: bytes | None = None) -> bool:
        temporary: Path | None = None
        self.last_error = None
        try:
            if self.checkpoint is None:
                raise ValueError("Session has not started")
            payload = self._checkpoint_contents(self.checkpoint)
            if len(payload) > self.max_bytes:
                raise ValueError("Checkpoint size limit exceeded")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent,
                                             prefix=self.path.name + ".", suffix=".tmp",
                                             delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if expected_contents is not None:
                with self.path.open('rb') as handle:
                    if handle.read(self.max_bytes + 1) != expected_contents:
                        raise ValueError('原存档在写入前已变化')
            os.replace(temporary, self.path)
            temporary = None
            return True
        except (OSError, ValueError, TypeError) as exc:
            self.last_error = str(exc)
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def resume_terminal(self, fingerprint: str, *, expected_run_id: str,
                        observed_step: str, session_mode: str) -> SessionRecovery:
        """核对实机画面后，恢复已识别轮换的结算导航。调用方须验证两张结束页截图并排除结果冲突。
        此路径只处理终局导航，不承接整备、战斗或新局，也不会重放待确认动作。
        """
        fingerprint = _fingerprint(fingerprint)
        _uuid(expected_run_id, "expected_run_id")
        order = {"final_settle": 0, "final_summary": 1,
                 "final_next_page": 2, "final_return": 3}
        old, reason, detail = self._read()
        if old is not None and (old.game_version, old.season_id) != (GAME_VERSION, SEASON_ID):
            raise ValueError("存档属于旧版或其他赛季，禁止按 4.7 恢复；原文件已保留")
        old_step = old.terminal_navigation_step.removesuffix("_pending") if old else None
        if (old is None or old.finalized or old.run_id != expected_run_id
                or old.strategy_fingerprint != fingerprint
                or old.session_mode != session_mode or session_mode not in ("standard", "overclock")
                or old.terminal_outcome not in ("won", "lost")
                or observed_step not in order or old_step not in order
                or order[observed_step] < order[old_step]):
            raise ValueError("已确认的终局记录与实时终局页面不一致，停止恢复以保留原记录")
        self._finalization_pending = False
        self.checkpoint = replace(old, updated_at=_timestamp(), phase="terminal_navigation",
            execution_status="running", terminal_navigation_step=observed_step)
        persisted = self._save()
        return SessionRecovery(self.checkpoint, "resumed_rotation_terminal", True, persisted, detail)

    def begin(self, fingerprint: str, *, resume: bool = False, verify_context: bool = False,
              session_mode: str | None = None, observed_round=None,
              observed_level: int | None = None, verified_tea_entry=None,
              expected_investment=None, verified_investment_departure=False) -> SessionRecovery:
        """恢复匹配的提示或安全地重新开始，绝不重放待处理动作。
        攻略不匹配时建立新的跟踪 ID。
        previous_run_id 仅保留不确定的关联；旧事件和动作计划会丢弃。
        只有明确的新开局才建立战斗次数零点。
        已结束的旧检查点不能说明实时页面已经进行过多少场战斗。
        """
        fingerprint = _fingerprint(fingerprint)
        if type(resume) is not bool:
            raise ValueError("resume must be bool")
        if type(verify_context) is not bool:
            raise ValueError("verify_context must be bool")
        session_mode, observed_round, observed_level = _context(
            session_mode, observed_round, observed_level)
        self._finalization_pending = False
        existing, existing_reason, detail = self._read()
        if existing is not None and (existing.game_version, existing.season_id) != (GAME_VERSION, SEASON_ID):
            raise ValueError("存档属于旧版或其他赛季，禁止按 4.7 恢复；原文件已保留")
        if existing is None and existing_reason != "checkpoint_missing":
            raise ValueError(f"存档无法核验，禁止覆盖原文件：{existing_reason}")
        if not resume and existing is not None and existing.season_event_receipt is not None:
            raise ValueError("存在待确认的新赛季事件输入，禁止重新开局覆盖；请先恢复并核实现场")
        old, reason = (existing, existing_reason) if resume else (None, "new_game")
        if expected_investment is not None or verified_investment_departure:
            from .investment_node import (InvestmentNodeStalled, checkpoint_preparation_departure,
                                          checkpoint_receipt)

            if (not verify_context or old is None or old != expected_investment or old.finalized
                    or old.strategy_fingerprint != fingerprint or verified_tea_entry is not None
                    or checkpoint_receipt(old) is None):
                raise InvestmentNodeStalled("投资节点有待确认输入，原对局无法核对，已保留存档")
            issue = _association_issue(old, session_mode, observed_round, observed_level)
            if verified_investment_departure:
                if (issue not in (None, "session_round_changed") or observed_level is None
                        or old.observed_level is None or observed_level < old.observed_level
                        or not checkpoint_preparation_departure(old, observed_round)):
                    raise InvestmentNodeStalled("无法把当前备战页关联到原投资节点，已保留存档")
                old = replace(old, observed_round=observed_round, phase="preparation", pending_actions=())
            elif issue is not None:
                raise InvestmentNodeStalled("投资节点有待确认输入，当前页面无法核对原对局，已保留存档")
        if verified_tea_entry is not None:
            # 调用方已经两次观测茶歇入口棋盘或它的可逆预览。进入收据中可能仍是上一整备回合。
            if (not verify_context or old != verified_tea_entry
                    or not pending_tea_entry(old, fingerprint, session_mode)
                    or observed_level is None or observed_level < old.observed_level
                    or observed_round not in (old.observed_round,
                        (old.observed_round[0], old.observed_round[1] + 1))):
                raise ValueError("茶歇入口现场与原存档不匹配，保留未提交的收据")
            # 这里仅对齐回合。原 begin 保留运行身份、收据和计数，并只发布一次经核实的上下文。
            old = replace(old, observed_round=observed_round)
        if (old is not None and old.season_event_receipt is not None
                and (old.strategy_fingerprint != fingerprint
                     or (verify_context and _association_issue(
                         old, session_mode, observed_round, observed_level) is not None))):
            raise ValueError("待确认的新赛季事件与现场上下文不一致，停止以保留输入收据")
        resumed = False
        association = "new" if not resume else "uncertain"
        previous = None
        if old is not None and old.finalized:
            reason = "previous_game_finalized"
        elif old is not None and old.strategy_fingerprint != fingerprint:
            reason = "strategy_changed_association_uncertain"
            previous = old.run_id
        elif old is not None and verify_context and (issue := _association_issue(
                old, session_mode, observed_round, observed_level)) is not None:
            reason = issue
            previous = old.run_id
        elif old is not None:
            resumed = True
            reason = "resumed" if old.association != "uncertain" else "resumed_association_uncertain"
            if verify_context and observed_level == old.observed_level:
                # 上面的核验已确认模式、回合及等级；明确记录接受的同局规则。
                reason = "resumed_same_context"
            if verified_tea_entry is not None and observed_round != existing.observed_round:
                reason = "resumed_tea_entry_next_round"
            if verified_investment_departure:
                reason = "resumed_investment_preparation"
            self.checkpoint = replace(old, association=("uncertain" if old.association == "uncertain"
                                                        else "resumed"), updated_at=_timestamp(),
                                      equipment_batch_state="interrupted"
                                      if old.equipment_batch_state == "in_progress"
                                      else old.equipment_batch_state)
            if verify_context:
                self.checkpoint = replace(self.checkpoint, observed_round=observed_round,
                                          observed_level=observed_level)
        if not resumed:
            stamp = _timestamp()
            self.checkpoint = SessionCheckpoint(
                run_id=str(uuid.uuid4()), strategy_fingerprint=fingerprint,
                association=association, previous_run_id=previous,
                confirmed_battle_count=None if resume else 0,
                session_mode=session_mode, observed_round=observed_round, observed_level=observed_level,
                created_at=stamp, updated_at=stamp)
        persisted = self._save(expected_contents=self._checkpoint_contents(existing)) if (
            expected_investment is not None) else self._save()
        return SessionRecovery(self.checkpoint, reason, resumed, persisted, detail)

    def reconcile_garden_departure(self, fingerprint: str, *, expected, session_mode,
                                   observed_round, observed_level, check_boundary):
        """归档已提交的奇兽花园收据后，开始跟踪已验证的普通棋盘。"""
        self.checkpoint = None
        fingerprint = _fingerprint(fingerprint)
        mode, stage, level = _context(session_mode, observed_round, observed_level)
        old, _, _ = self._read()
        if old != expected or not pending_garden_confirmation(old, fingerprint, mode):
            raise ValueError('奇兽花园待确认存档已变化或与当前配置不符')
        chapter, node = old.observed_round
        allowed = stage == (chapter, node + 1) or (
            stage == (chapter, node + 2) and old.last_counted_battle_id is not None
            and f'cycle:{old.completed_cycles}:page:replenish_stage.png' in old.confirmed_events)
        if not allowed or level != old.observed_level:
            raise ValueError('奇兽花园退场后的回合或等级与原存档不符，保留原收据')
        check_boundary()
        with self.path.open('rb') as handle:
            original = handle.read(self.max_bytes + 1)
        if len(original) > self.max_bytes or self._read()[0] != old:
            raise ValueError('奇兽花园原存档已变化，停止归档')
        archive = self.path.parent / 'garden_departure_archives' / uuid.uuid4().hex
        archive.mkdir(parents=True, exist_ok=False)
        self._archive_write(archive / 'source_current_run.json', original)
        stamp = _timestamp()
        candidate = SessionCheckpoint(run_id=str(uuid.uuid4()), strategy_fingerprint=fingerprint,
            association='uncertain', previous_run_id=old.run_id, confirmed_battle_count=None,
            session_mode=mode, observed_round=stage, observed_level=level, created_at=stamp, updated_at=stamp)
        check_boundary()
        self.checkpoint = candidate
        if not self._save(expected_contents=original):
            self.checkpoint = None
            raise OSError('奇兽花园续跑存档写入失败：' + str(self.last_error))
        return SessionRecovery(candidate, 'garden_departed_association_uncertain', False, True, str(archive))

    # Yukki/ssyb：先固定已提交的茶歇收据，再替换已核实的新整备存档。
    def reconcile_submitted_tea_successor(self, fingerprint: str, *, expected,
                                         session_mode, observed_round, observed_level,
                                         evidence, frame_pngs, check_boundary,
                                         boss_notice_advanced=False):
        """先归档已离开的茶歇收据，再跟踪经两张新帧确认的普通整备后续页。奖励领取和同局归属仍待独立确认。
        begin 沿用原待确认收据及上下文检查，其普通异上下文路径只操作独立的归档工作文件。
        完整归档持久化后仅替换一次原存档，替换前中断可继续使用原存档。
        """
        self.checkpoint = None  # 外层处理错误时，不能把过期状态刷回磁盘。
        fingerprint = _fingerprint(fingerprint)
        mode, round_value, level = _context(session_mode, observed_round, observed_level)
        receipt = dict(event='幕后茶歇', step='tea_submit', target='美餐时间/确认',
            choices=['享用茶歇/摇一摇', '美餐时间/回复20小队生命值'],
            confirm_attempts=1, input_attempted=True, confirmed=False)
        old, reason, _ = self._read()
        previous_round = old.observed_round if old is not None else None
        next_round = (previous_round[0], previous_round[1] + 1) if previous_round is not None else None
        allowed_successor = round_value is not None and round_value == next_round and (
            previous_round == (1, 8) or boss_notice_advanced is True)
        if (old is None or old != expected or old.finalized or old.terminal_outcome != 'unknown'
                or old.strategy_fingerprint != fingerprint
                or (old.game_version, old.season_id) != (GAME_VERSION, SEASON_ID)
                or old.session_mode != mode or mode is None
                or not allowed_successor
                or old.observed_level is None or level != old.observed_level
                or old.season_event_receipt != receipt
                or tuple(old.pending_actions) != ('season_event:幕后茶歇:tea_submit',)
                or old.pending_battle_id is not None
                or old.equipment_batch_state == 'in_progress'):
            raise ValueError('茶歇后继归档上下文不符，原收据保留：' + reason)
        if (not isinstance(frame_pngs, (tuple, list)) or len(frame_pngs) != 2
                or any(not isinstance(p, bytes) or not p.startswith(b'\x89PNG\r\n\x1a\n')
                       or len(p) > 8 * MAX_FILE_BYTES for p in frame_pngs)):
            raise ValueError('Two bounded preparation PNGs are required')
        observations = evidence.get('observations') if isinstance(evidence, dict) else None
        if (not isinstance(observations, list) or len(observations) != 2
                or any(not isinstance(o, dict) or o.get('round') != list(round_value)
                       or o.get('level') != level or o.get('action') not in ('出战', '跳过', '选择主角')
                       or not o.get('ocr') for o in observations)
                or evidence.get('association') != 'uncertain'
                or evidence.get('same_game_proven') is not False
                or evidence.get('reward_collection_proven') is not False
                or evidence.get('receipt') != receipt
                or evidence.get('session_mode') != mode
                or evidence.get('strategy_fingerprint') != fingerprint):
            raise ValueError('Missing authenticated tea successor observations')
        # 写入状态文件前先拒绝无法表达为 JSON 或体积超限的元数据。
        evidence_payload = json.dumps(evidence, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(evidence_payload) > self.max_bytes:
            raise ValueError('Tea successor evidence exceeds size limit')
        with self.path.open('rb') as handle:
            original = handle.read(self.max_bytes + 1)
        if len(original) > self.max_bytes or self._read()[0] != old:
            raise ValueError('茶歇原存档已变化，停止归档')

        def boundary():
            check_boundary()
            with self.path.open('rb') as handle:
                actual = handle.read(self.max_bytes + 1)
            if actual != original:
                raise ValueError('茶歇归档期间存档漂移，禁止覆盖')

        boundary()
        archive = self.path.parent / 'tea_successor_archives' / str(uuid.uuid4())
        archive.mkdir(parents=True, exist_ok=False)
        # 每个文件发布前先执行 fsync，所有被引用的文件都已落盘后，才发布 archive.json 作为归档提交标记。
        files = {'source_current_run.json': original, 'evidence.json': evidence_payload,
                 'previous_preparation.png': frame_pngs[0], 'current_preparation.png': frame_pngs[1]}
        for name, payload in files.items():
            boundary()
            self._archive_write(archive / name, payload)
        work = SessionStore(archive / 'candidate_current_run.json', max_bytes=self.max_bytes)
        work.checkpoint = replace(old, season_event_receipt=None, pending_actions=())
        if not work._save():
            raise OSError('Cannot save detached tea archive work file: ' + str(work.last_error))
        boundary()
        recovery = work.begin(fingerprint, resume=True, verify_context=True,
            session_mode=mode, observed_round=round_value, observed_level=level)
        if (not recovery.persisted or recovery.resumed
                or recovery.reason != 'session_round_changed'):
            raise OSError('Normal different-context begin did not persist an uncertain observation')
        candidate = work.path.read_bytes()
        if json.loads(candidate) != json.loads(json.dumps(asdict(recovery.checkpoint))):
            raise ValueError('Detached tea successor checkpoint drifted')
        files[work.path.name] = candidate
        manifest = dict(schema=1, kind='submitted_tea_successor_reconciliation',
            transaction_phase='archive_prepared', archive_is_not_current_commit_proof=True,
            current_commit_identity_run_id=recovery.checkpoint.run_id,
            reason='submitted_tea_left_for_verified_ordinary_preparation',
            association='uncertain', same_game_proven=False, reward_collection_proven=False,
            old_input_replay_allowed=False, battle_history_inherited=False,
            source_checkpoint=asdict(old), successor_checkpoint=asdict(recovery.checkpoint),
            normal_begin_reason=recovery.reason, created_at=_timestamp(),
            files={name: dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                   for name, data in files.items()})
        boundary()
        manifest_payload = json.dumps(manifest,
            ensure_ascii=False, sort_keys=True, allow_nan=False).encode('utf-8')
        self._archive_write(archive / 'archive.json', manifest_payload)
        # 归档残缺或损坏时保留原收据，不能授权替换。
        for name, expected_payload in {**files, 'archive.json': manifest_payload}.items():
            boundary()
            with (archive / name).open('rb') as handle:
                if handle.read(len(expected_payload) + 1) != expected_payload:
                    raise OSError('Tea successor archive verification failed: ' + name)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='wb', dir=self.path.parent,
                    prefix=self.path.name + '.tea-successor-', suffix='.tmp', delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(candidate)
                handle.flush()
                os.fsync(handle.fileno())
            boundary()  # 提交前立即复核停止状态、时限和原文件字节。
            os.replace(temporary, self.path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        # 原子替换后崩溃时，从新的普通整备存档启动。旧收据完整保存在固定归档中，恢复不会重发。
        check_boundary()
        if self._read()[0] != recovery.checkpoint:
            raise ValueError('茶歇后继提交后存档漂移，停止继续')
        self.checkpoint = recovery.checkpoint
        return SessionRecovery(recovery.checkpoint,
            'submitted_tea_departed_association_uncertain', False, True, str(archive))

    @staticmethod
    def _archive_write(path, payload):
        temporary = path.with_name(path.name + '.tmp')
        try:
            with temporary.open('xb') as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def record(self, *, phase: str | None = None, completed_cycles: int | None = None,
               last_outcome: str | None = None, confirmed_event: str | None = None,
               pending_actions: Sequence[str] | None = None,
               last_battle_outcome: str | None = None, terminal_outcome: str | None = None,
               terminal_evidence: str | None = None, execution_status: str | None = None,
               terminal_navigation_step: str | None = None,
               confirmed_battle_count: int | None | object = _UNSET,
               confirmed_battle_lower_bound: int | None = None,
               active_economy_stage_index: int | None = None,
               pending_battle_id: str | None | object = _UNSET,
               last_counted_battle_id: str | None | object = _UNSET,
               equipment_battles_since_check: int | None = None,
               last_equipment_check_battle_id: str | None | object = _UNSET,
               equipment_batch_state: str | None = None,
               observed_round=None, observed_level: int | None = None,
               season_event_receipt: dict | None | object = _UNSET,
               require_current: bool = False, final_shop_event: str | None = None) -> bool:
        """记录已确认的历史与摘要；数据无效或 I/O 失败时返回 False。
        次数不得倒退。
        本模块不提供也不执行任何改变游戏状态的操作。
        """
        if self.checkpoint is None or self.checkpoint.finalized:
            self.last_error = "No active session"
            return False
        current = self.checkpoint
        try:
            _, round_value, level_value = _context(current.session_mode,
                current.observed_round if observed_round is None else observed_round,
                current.observed_level if observed_level is None else observed_level)
            if (current.terminal_outcome != "unknown" and terminal_outcome is not None
                    and terminal_outcome != current.terminal_outcome):
                raise ValueError("Confirmed terminal outcome cannot be overwritten")
            terminal_changes = {key: value for key, value in {
                "last_battle_outcome": last_battle_outcome, "terminal_outcome": terminal_outcome,
                "terminal_evidence": terminal_evidence, "execution_status": execution_status,
                "terminal_navigation_step": terminal_navigation_step}.items() if value is not None}
            if terminal_outcome in ("won", "lost") and current.terminal_confirmed_at == "none":
                terminal_changes["terminal_confirmed_at"] = _timestamp()
            if terminal_outcome in ("won", "lost"):
                last_outcome = "game_won" if terminal_outcome == "won" else "game_lost"
            count = current.completed_cycles if completed_cycles is None else completed_cycles
            if type(count) is not int or count < current.completed_cycles:
                raise ValueError("completed_cycles cannot decrease or be noninteger")
            battle_count = (current.confirmed_battle_count if confirmed_battle_count is _UNSET
                            else confirmed_battle_count)
            if current.confirmed_battle_count is None:
                if battle_count is not None:
                    raise ValueError("Unknown battle history cannot be reconstructed from local counts")
            elif type(battle_count) is not int or battle_count < current.confirmed_battle_count:
                raise ValueError("confirmed_battle_count cannot decrease or become unknown")
            lower_bound = (current.confirmed_battle_lower_bound
                           if confirmed_battle_lower_bound is None else confirmed_battle_lower_bound)
            if type(lower_bound) is not int or lower_bound < current.confirmed_battle_lower_bound:
                raise ValueError("confirmed_battle_lower_bound cannot decrease or be noninteger")
            if battle_count is not None:
                if lower_bound > battle_count:
                    raise ValueError("Battle lower bound cannot exceed the known total")
                # 可靠的精确总数本身提供更强的下界。
                lower_bound = battle_count
            stage_index = (current.active_economy_stage_index if active_economy_stage_index is None
                           else active_economy_stage_index)
            if type(stage_index) is not int or stage_index < current.active_economy_stage_index:
                raise ValueError("active_economy_stage_index cannot decrease or be noninteger")
            equipment_count = (current.equipment_battles_since_check if equipment_battles_since_check is None
                               else equipment_battles_since_check)
            equipment_state = (current.equipment_batch_state if equipment_batch_state is None
                               else equipment_batch_state)
            if (type(equipment_count) is not int or equipment_count < 0
                    or (equipment_count < current.equipment_battles_since_check
                        and not (equipment_count == 0 and equipment_state == "completed"))):
                raise ValueError("Equipment interval can reset only after a completed batch")
            history_changes = {
                key: value for key, value in {
                    "pending_battle_id": pending_battle_id,
                    "last_counted_battle_id": last_counted_battle_id,
                    "last_equipment_check_battle_id": last_equipment_check_battle_id,
                }.items() if value is not _UNSET
            }
            if season_event_receipt is not _UNSET:
                history_changes["season_event_receipt"] = _event_receipt(season_event_receipt)
            events = current.confirmed_events
            if confirmed_event is not None:
                event = _text(confirmed_event, "confirmed_event", MAX_SUMMARY_CHARS)
                # 长局中也只保留数量有界的近期已确认历史。
                # 重新确认会更新最近使用顺序，而不会重复记录事件。
                events = tuple(item for item in events if item != event) + (event,)
            if final_shop_event is not None:
                marker = _text(final_shop_event, "final_shop_event", MAX_SUMMARY_CHARS)
                if not marker.startswith(f"{FINAL_SHOP_EVENT_PREFIX}{count}:"):
                    raise ValueError("Final shopping checkpoint does not match the current preparation")
                events = tuple(item for item in events if not item.startswith(FINAL_SHOP_EVENT_PREFIX)) + (marker,)
            if len(events) > MAX_EVENTS:
                # 详细采集诊断的交易仍沿用本次整备预算，后续回合使用正常窗口。
                prefix = f"{FINAL_SHOP_EVENT_PREFIX}{count}:"
                marker = next((item for item in events if item.startswith(prefix)), None)
                events = events[-MAX_EVENTS:]
                if marker is not None and marker not in events:
                    events = (marker,) + events[1:]
            pending = current.pending_actions if pending_actions is None else pending_actions
            candidate = _validated(replace(
                current, phase=current.phase if phase is None else phase,
                completed_cycles=count,
                confirmed_battle_count=battle_count, confirmed_battle_lower_bound=lower_bound,
                active_economy_stage_index=stage_index,
                equipment_battles_since_check=equipment_count, equipment_batch_state=equipment_state,
                last_outcome=current.last_outcome if last_outcome is None else last_outcome,
                confirmed_events=events, pending_actions=pending, updated_at=_timestamp(),
                observed_round=round_value, observed_level=level_value,
                **terminal_changes, **history_changes))
        except (ValueError, TypeError) as exc:
            self.last_error = str(exc)
            return False
        # 再次观测同一页面或事件不会形成新的检查点。
        # 若此前保存失败，即使内存值相同也必须重试。
        if self.last_error is None and replace(candidate, updated_at=current.updated_at) == current:
            return True
        self.checkpoint = candidate
        if require_current:
            return self._save(expected_contents=self._checkpoint_contents(current))
        return self._save()

    def confirm_battle(self, battle_id: str) -> bool:
        """每场观测到的真实战斗只提交一次，不推断旧历史。
        调用方须先认证战斗及其结果或下一阶段。
        待处理 ID 只是身份提示，不授权重放输入。
        """
        if self.checkpoint is None or self.checkpoint.finalized:
            self.last_error = "No active session"
            return False
        try:
            _uuid(battle_id, "battle_id")
        except ValueError as exc:
            self.last_error = str(exc)
            return False
        current = self.checkpoint
        if battle_id == current.last_counted_battle_id:
            # 重试失败的保存，不能让内存计数重复增加。
            return self._save()
        if battle_id != current.pending_battle_id:
            self.last_error = "Battle completion does not match the pending battle"
            return False
        count = current.confirmed_battle_count
        return self.record(
            confirmed_battle_count=None if count is None else count + 1,
            confirmed_battle_lower_bound=current.confirmed_battle_lower_bound + 1,
            pending_actions=[action for action in current.pending_actions if action != "确认出战后实际页面"],
            pending_battle_id=None, last_counted_battle_id=battle_id,
            equipment_battles_since_check=current.equipment_battles_since_check + 1,
            equipment_batch_state="idle" if current.equipment_batch_state == "completed"
            else current.equipment_batch_state)

    def complete_equipment_check(self) -> bool:
        """调用方确认准备界面后，消耗已检查的批次。
        完成表示该批尝试已处理，不能表示合成成功。
        被中断批次继续保留到期区间，直到再次检查。
        """
        if self.checkpoint is None or self.checkpoint.finalized:
            self.last_error = "No active session"
            return False
        if self.checkpoint.equipment_batch_state == "completed":
            return self._save()
        if self.checkpoint.equipment_batch_state != "in_progress":
            self.last_error = "No equipment batch is in progress"
            return False
        return self.record(equipment_battles_since_check=0, equipment_batch_state="completed",
                           last_equipment_check_battle_id=self.checkpoint.last_counted_battle_id)

    def has_terminal_evidence(self) -> bool:
        """仅看到菜单或运行循环停止，无法证明整局结算。"""
        checkpoint = self.checkpoint
        if checkpoint is None:
            return False
        step = checkpoint.terminal_navigation_step.removesuffix("_pending")
        if step not in {"final_settle", "final_summary", "final_next_page", "final_return"}:
            return False
        if checkpoint.terminal_evidence == "none":
            return False
        return ("terminal_page:" + step in checkpoint.confirmed_events
                or (checkpoint.terminal_outcome in {"won", "lost"}
                    and any(event.startswith("terminal:") for event in checkpoint.confirmed_events)))

    def finalize(self, outcome: str) -> bool:
        """标记已确认的游戏结束；用户停止或错误必须改用 record。"""
        if self.checkpoint is None or (self.checkpoint.finalized
                and not getattr(self, "_finalization_pending", False)):
            self.last_error = "No active session"
            return False
        if not self.checkpoint.finalized:
            if not self.has_terminal_evidence():
                self.last_error = "缺少已认证的整局结算页面证据；单独返回主菜单不能结束或推进轮换"
                return False
            try:
                if self.checkpoint.terminal_outcome in ("won", "lost"):
                    outcome = "game_won" if self.checkpoint.terminal_outcome == "won" else "game_lost"
                candidate = _validated(replace(self.checkpoint, phase="finished", last_outcome=outcome,
                                               finalized=True, pending_actions=(), pending_battle_id=None,
                                               updated_at=_timestamp(),
                                               execution_status="completed", terminal_navigation_step="complete"))
            except (ValueError, TypeError) as exc:
                self.last_error = str(exc)
                return False
            self.checkpoint = candidate
        # 结束已在画面中确认，内存保持封闭，禁止恢复动作或再次累计战斗。
        # 保存失败只重试同一终局快照，不接受重试调用传入的新结局。
        self._finalization_pending = True
        persisted = self._save()
        self._finalization_pending = not persisted
        return persisted
