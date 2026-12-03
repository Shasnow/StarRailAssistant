# Yukki/ssyb：诊断只保存现有观察和判断结果，事件控制器仍独占输入权限。
"""在有限额度内记录主角确认的证据，输入规则仍归调用方。
使用调用方提供的原始帧与已得出的检查结果，不重新截图或判断门槛，也不延时、修改收据或发出游戏输入。诊断错误保留流程原失败。
每个既有采样范围最多覆盖两份固定 JSON，图像采样仍受视觉模块现有配额限制。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from enum import Enum
import json
import math
import os
from pathlib import Path
import time
import uuid

from loguru import logger


def _safe_value(value, depth=0):
    """将结构化检查结果限制为有限、可由普通 JSON 表达的数据。"""
    if depth > 10:
        return "depth_limit"
    if value is None or type(value) is bool:
        return value
    if isinstance(value, Enum):
        return _safe_value(value.value, depth + 1)
    if isinstance(value, str):
        return value[:4096]
    if type(value) is int:
        return value
    if type(value) is float:
        return value if math.isfinite(value) else None
    if is_dataclass(value) and not isinstance(value, type):
        return _safe_value(asdict(value), depth + 1)
    if isinstance(value, Mapping):
        return {str(key)[:160]: _safe_value(item, depth + 1)
                for key, item in list(value.items())[:64]}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_safe_value(item, depth + 1) for item in list(value)[:128]]
    if isinstance(value, Path):
        return str(value)
    # OCR 框只读取标签信息，避免序列化任意运行时对象。
    if all(hasattr(value, field) for field in ("source", "left", "top", "width", "height")):
        return {field: _safe_value(getattr(value, field), depth + 1)
                for field in ("source", "left", "top", "width", "height")}
    scalar = getattr(value, "item", None)
    if callable(scalar):
        try:
            return _safe_value(scalar(), depth + 1)
        except Exception:
            pass
    return str(value)[:1024]


def _frame_size(frame):
    try:
        return [int(value) for value in frame.size]
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _reason_states(value, prefix=""):
    result = {}
    if isinstance(value, Mapping):
        for key, item in value.items():
            path = prefix + "." + str(key) if prefix else str(key)
            if key in {"reason", "matched", "enabled", "blocked_by"}:
                result[path] = item
            elif isinstance(item, Mapping):
                result.update(_reason_states(item, path))
    return result


class ProtagonistDiagnosticsMixin:
    """使用处理器的原始截图、现有证据和共同截止时间。"""

    PROTAGONIST_DIAGNOSTIC_LOG_SECONDS = 5.0

    def _protagonist_diagnostics_begin(self, deadline):
        now = time.monotonic()
        self._protagonist_diagnostic_state = dict(started=now, deadline=deadline,
            frame=None, previous_frame=None, frame_at=None, previous_at=None,
            gate_frame=None, gate_previous_frame=None, gate_frame_at=None,
            page=None, stable=None, gate={}, last_log_at=None,
            last_log_signature=None, blocked_sample_attempted=False,
            latest_sample=None, errors=[])
        return self._protagonist_diagnostics_payload("observing", now=now)

    def _protagonist_diagnostics_state(self):
        state = getattr(self, "_protagonist_diagnostic_state", None)
        if state is None:
            self._protagonist_diagnostics_begin(getattr(self, "_protagonist_flow_deadline", None))
            state = self._protagonist_diagnostic_state
        return state

    def _protagonist_diagnostics_payload(self, status, *, now=None, exception=None):
        state = self._protagonist_diagnostics_state()
        now = time.monotonic() if now is None else now
        deadline = state["deadline"]
        finite_deadline = (type(deadline) in (int, float) and math.isfinite(deadline))
        payload = dict(version=1, kind="protagonist_confirmation", status=str(status),
            started_monotonic=state["started"], observed_monotonic=now,
            deadline_monotonic=deadline if finite_deadline else None,
            remaining_seconds=max(0.0, deadline-now) if finite_deadline else None,
            overdue_seconds=max(0.0, now-deadline) if finite_deadline else None,
            budget_expired=bool(finite_deadline and now >= deadline),
            receipt=_safe_value(getattr(self, "_season_event_receipt", None)),
            last_blocker=_safe_value(getattr(self, "_protagonist_last_blocker", None)),
            frame=dict(role="last_observed_handler_frame", present=state["frame"] is not None,
                size=_frame_size(state["frame"]), captured_monotonic=state["frame_at"],
                age_seconds=max(0.0, now-state["frame_at"]) if state["frame_at"] is not None else None),
            previous_frame=dict(present=state["previous_frame"] is not None,
                size=_frame_size(state["previous_frame"]), captured_monotonic=state["previous_at"]),
            gate_frame=dict(present=state["gate_frame"] is not None,
                size=_frame_size(state["gate_frame"]), captured_monotonic=state["gate_frame_at"],
                same_as_last_observed=state["gate_frame"] is state["frame"]),
            page=_safe_value(state["page"]), stable=_safe_value(state["stable"]),
            gate=_safe_value(state["gate"]), sample=_safe_value(state["latest_sample"]),
            diagnostic_errors=list(state["errors"]))
        if exception is not None:
            payload["exception"] = dict(type=type(exception).__name__, message=str(exception)[:4096])
        return payload

    def _protagonist_diagnostics_error(self, stage, error):
        state = self._protagonist_diagnostics_state()
        detail = {"stage": stage, "type": type(error).__name__, "message": str(error)[:1024]}
        state["errors"] = [*state["errors"][-7:], detail]
        try:
            logger.warning("[主角诊断保存失败] " + json.dumps(detail, ensure_ascii=False))
        except Exception:
            pass

    def _protagonist_diagnostics_write(self, payload, terminal=False):
        """每个现有运行范围仅写两份固定记录，避免累积历史。"""
        temporary = None
        try:
            vision = getattr(self, "_vision", None)
            directory = getattr(vision, "sample_dir", None)
            if directory is None:
                return None
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / ("protagonist_gate_terminal.json" if terminal else "protagonist_gate_latest.json")
            temporary = directory / (uuid.uuid4().hex + ".tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                           sort_keys=True, indent=2), encoding="utf-8")
            os.replace(temporary, path)
            return str(path)
        except Exception as error:
            self._protagonist_diagnostics_error("json_write", error)
            return None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except Exception:
                    pass

    def _protagonist_diagnostics_sample(self, reason, payload):
        state = self._protagonist_diagnostics_state()
        frame = state["gate_frame"] if state["gate_frame"] is not None else state["frame"]
        previous = state["gate_previous_frame"] if state["gate_frame"] is not None else state["previous_frame"]
        role = "last_gate_frame" if state["gate_frame"] is not None else "last_observed_handler_frame"
        if frame is None:
            state["latest_sample"] = {"path": None, "reason": "no_observed_frame", "sample_reason": reason}
            return
        related = []
        if previous is not None and previous is not frame:
            related.append(("previous_gate_frame" if state["gate_frame"] is not None
                            else "previous_handler_frame", previous))
        if state["frame"] is not None and state["frame"] is not frame:
            related.append(("latest_handler_frame_not_gate_evidence", state["frame"]))
        portraits = getattr(self, "_protagonist_drag_portraits", ())
        if isinstance(portraits, (tuple, list)):
            related.extend(("frozen_front_portrait_" + str(index), portrait)
                           for index, portrait in enumerate(portraits[:4]) if portrait is not None)
        try:
            vision = getattr(self, "_vision", None)
            capture = getattr(vision, "capture_sample", None)
            if not callable(capture):
                state["latest_sample"] = {"path": None, "reason": "sampler_unavailable", "sample_reason": reason}
                return
            # 此处证据符合现有视觉元数据白名单，上方固定 JSON 还保留完整的类型结构。
            result = capture(reason, {"evidence": json.dumps(payload, ensure_ascii=False, allow_nan=False)},
                critical=True, frame=frame, related_images=tuple(related[:8]))
            state["latest_sample"] = dict(path=str(result) if result is not None else None,
                reason=getattr(vision, "last_sample_reason", "unknown"), sample_reason=reason,
                primary_frame_role=role)
        except Exception as error:
            state["latest_sample"] = {"path": None, "reason": "capture_error:" + type(error).__name__,
                                      "sample_reason": reason}
            self._protagonist_diagnostics_error("image_sample", error)

    def _protagonist_diagnostics_observe(self, frame, previous_frame=None, page=None, stable=None):
        state = self._protagonist_diagnostics_state()
        now = time.monotonic()
        old_frame, old_at = state["frame"], state["frame_at"]
        changed = frame is not old_frame
        if changed:
            state["frame"], state["frame_at"] = frame, now if frame is not None else None
            state["page"], state["stable"] = page, stable
        if previous_frame is old_frame and previous_frame is not None:
            state["previous_at"] = old_at
        elif previous_frame is not state["previous_frame"]:
            state["previous_at"] = None
        state["previous_frame"] = previous_frame
        if page is not None:
            state["page"] = _safe_value(page)
        if stable is not None:
            state["stable"] = bool(stable)
        payload = self._protagonist_diagnostics_payload("observing", now=now)
        self._protagonist_diagnostics_write(payload)
        return self._protagonist_diagnostics_payload("observing", now=now)

    def _protagonist_diagnostics_gate(self, info, frame=None, previous_frame=None):
        state = self._protagonist_diagnostics_state()
        if frame is not None:
            self._protagonist_diagnostics_observe(frame, previous_frame=previous_frame)
        state["gate"] = _safe_value(info) if isinstance(info, Mapping) else {"reason": "invalid_gate_info"}
        state["gate_frame"] = state["frame"]
        state["gate_previous_frame"] = state["previous_frame"]
        state["gate_frame_at"] = state["frame_at"]
        now = time.monotonic()
        payload = self._protagonist_diagnostics_payload("gate", now=now)
        gate = state["gate"]
        signature = json.dumps(dict(receipt_step=(payload["receipt"] or {}).get("step"),
            blocked_by=gate.get("blocked_by"), stable=payload["stable"],
            page_matched=gate.get("page_matched"), fresh_frame=gate.get("fresh_frame"),
            reasons=_reason_states(gate)),
            ensure_ascii=False, sort_keys=True)
        if (signature != state["last_log_signature"] or state["last_log_at"] is None
                or now-state["last_log_at"] >= self.PROTAGONIST_DIAGNOSTIC_LOG_SECONDS):
            state["last_log_signature"], state["last_log_at"] = signature, now
            try:
                logger.info("[主角确认门槛] " + json.dumps(payload, ensure_ascii=False, allow_nan=False))
            except Exception as error:
                self._protagonist_diagnostics_error("gate_log", error)
        if gate.get("blocked_by") and not state["blocked_sample_attempted"]:
            state["blocked_sample_attempted"] = True
            self._protagonist_diagnostics_sample("protagonist_gate_blocked", payload)
        payload = self._protagonist_diagnostics_payload("gate", now=now)
        self._protagonist_diagnostics_write(payload)
        return self._protagonist_diagnostics_payload("gate", now=now)

    def _protagonist_diagnostics_finish(self, status, exception=None):
        payload = self._protagonist_diagnostics_payload(status, exception=exception)
        if str(status).lower() not in {"completed", "success", "confirmed"}:
            self._protagonist_diagnostics_sample("protagonist_gate_terminal", payload)
            payload = self._protagonist_diagnostics_payload(status, exception=exception)
        try:
            logger.info("[主角流程诊断] " + json.dumps(payload, ensure_ascii=False, allow_nan=False))
        except Exception as error:
            self._protagonist_diagnostics_error("terminal_log", error)
        self._protagonist_diagnostics_write(payload, terminal=True)
        return self._protagonist_diagnostics_payload(status, exception=exception)
