"""原恢复层耗尽后，在同一进程串行交接一次任务。此上下文移交的是运行对象的归属，存档格式由原流程负责。
新运行属性也随对象移交，包括不可变的收据和可变的重试计数，后续功能才能延续已使用的预算。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import threading
import time


@dataclass(frozen=True)
class RuntimeFlowFailure:
    reason: str
    error: str
    recoverable: bool = True
    exhausted: bool = True


@dataclass
class RuntimeRecoveryContext:
    state: dict
    vision_state: dict
    session_id: str
    strategy_fingerprint: str
    process_id: int
    thread_id: int
    captured_at: float
    consumed: bool = False


def capture_runtime_recovery(engine):
    """旧引擎退役前先校验实际存档，同时保留完整收据。"""
    failure = getattr(engine, '_runtime_flow_failure', None)
    if (not isinstance(failure, RuntimeFlowFailure) or not failure.recoverable
            or not failure.exhausted or getattr(engine, '_runtime_retired', False)
            or engine.is_game_over or getattr(engine, '_checkpoint_write_failed', False)):
        return None
    engine._check_stop()
    store = engine._session_store
    checkpoint = store.checkpoint if store is not None else None
    if (checkpoint is None or checkpoint.finalized
            or checkpoint.association not in ('new', 'resumed')
            or checkpoint.terminal_outcome != 'unknown'
            or checkpoint.execution_status == 'stopped' or store.last_error is not None):
        return None
    persisted, reason, _ = store._read()
    if reason != 'loaded' or persisted != checkpoint:
        return None
    # 旧引擎已完全返回。原容器直接交接，不重置或复制角色单例。退役引擎已经无法修改它们。
    excluded = {'operator', '_vision', 'special_events', '_runtime_flow_failure',
                '_runtime_retired'}
    state = {key: value for key, value in vars(engine).items() if key not in excluded}
    vision_state = {key: value for key, value in vars(engine._vision).items()
                    if key not in ('operator', 'stop_check', 'layout_api')}
    context = RuntimeRecoveryContext(state, vision_state, checkpoint.run_id,
        checkpoint.strategy_fingerprint, os.getpid(), threading.get_ident(), time.monotonic())
    engine._runtime_retired = True
    engine.is_running = False
    return context


def restore_runtime_recovery(engine, context):
    """仅支持同一进程、同一宿主线程，因此原单调时钟的截止时间依然有效。"""
    if (not isinstance(context, RuntimeRecoveryContext) or context.consumed
            or context.process_id != os.getpid() or context.thread_id != threading.get_ident()
            or time.monotonic() < context.captured_at):
        raise ValueError('Invalid or already consumed in-process recovery context')
    engine._check_stop()
    store = context.state.get('_session_store')
    checkpoint = store.checkpoint if store is not None else None
    persisted, reason, _ = store._read() if store is not None else (None, '', '')
    if (checkpoint is None or checkpoint.run_id != context.session_id
            or checkpoint.strategy_fingerprint != context.strategy_fingerprint
            or checkpoint.finalized or checkpoint.terminal_outcome != 'unknown'
            or store.last_error is not None or reason != 'loaded' or persisted != checkpoint):
        raise ValueError('Recovery checkpoint no longer matches the original session')
    context.consumed = True
    vars(engine).update(context.state)
    vars(engine._vision).update(context.vision_state)
    engine._vision.stop_check = engine._check_stop
    engine._runtime_flow_failure = None
    engine._runtime_retired = False
    engine._runtime_rebuild_active = True
    engine.is_running = True
    engine._check_stop()


class RuntimeRebuildBudget:
    """任务更换前后，外层控制器始终独占这次重建额度。"""
    def __init__(self):
        self.used = False
        self.last_battle_id = None
        self.session_id = None
        self.battle_lower_bound = 0

    def consume(self, context):
        state = context.state
        battle_id = state.get('_last_completed_battle_id')
        count = state.get('_confirmed_battle_lower_bound', 0)
        progressed = (battle_id is not None and battle_id != self.last_battle_id
            and type(count) is int and count > 0
            and (context.session_id != self.session_id or count > self.battle_lower_bound))
        if self.used and not progressed:
            return False
        self.used = True  # 构造新引擎前，先消耗本次额度，构造失败也不会返还。
        self.last_battle_id = battle_id
        self.session_id = context.session_id
        self.battle_lower_bound = count
        return True


def run_with_runtime_rebuild(engine, factory):
    """在原线程和原对局内执行交接，用户停止直接传播。"""
    budget = RuntimeRebuildBudget()
    result = engine.run()
    while not result:
        engine._check_stop()
        context = engine.export_runtime_rebuild_context()
        if context is None or not budget.consume(context):
            return False
        # 旧引擎的 run() 返回后才导出交接信息并退役。新引擎沿用同一操作器的停止信号，并重新检查。
        event = getattr(engine.operator, 'stop_event', None)
        if event is not None and event.is_set():
            return False
        try:
            replacement = factory()
        except (OSError, ValueError, TypeError):
            return False
        replacement._check_stop()
        result = replacement.resume_runtime_rebuild(context)
        engine = replacement
    return result
