# Yukki/ssyb：只调整战后首次识别的优先级，已确认页面仍沿用原有分派流程。
"""优先识别预期的战后页面，已确认的页面继续交由原分派流程。"""

from dataclasses import dataclass
from contextlib import contextmanager
import json
from os import getenv
from pathlib import Path
from time import monotonic

from loguru import logger
from SRACore.util.errors import ThreadStoppedError
from tasks.img import IMG

from .images import CWIMG
from .investment_node import _confirmation, _located_at
from .replenish_stage import _controls as replenish_controls
from .season_common import normalized_label
from .season_pages import PREPARATION_LEFT_HEADER_ROI
from .tea_break import TEA_PREVIEW_ROUND_ROI
from .vision import BATTLE_RESULT_HEADER_ROI, _battle_result_lines


@dataclass(frozen=True)
class Route:
    kind: str
    template: str
    next_round: tuple[int, int] | None = None


ROUTES = {
    (1, 1): Route("preparation", CWIMG.PREPARATION_STAGE, (1, 2)),
    (1, 2): Route("investment", CWIMG.SELECT_INVEST_STRATEGY),
    (1, 3): Route("preparation", CWIMG.PREPARATION_STAGE, (1, 4)),
    (1, 4): Route("replenish", CWIMG.REPLENISH_STAGE),
    (1, 6): Route("encounter", CWIMG.ENCOUNTER_NODE),
    (2, 1): Route("investment", CWIMG.SELECT_INVEST_STRATEGY),
    (2, 2): Route("replenish", CWIMG.REPLENISH_STAGE),
    (2, 4): Route("encounter", CWIMG.ENCOUNTER_NODE),
    (3, 1): Route("investment", CWIMG.SELECT_INVEST_STRATEGY),
    (3, 2): Route("replenish", CWIMG.REPLENISH_STAGE),
    (3, 4): Route("encounter", CWIMG.ENCOUNTER_NODE),
    (3, 5): Route("preparation", CWIMG.PREPARATION_STAGE, (3, 6)),
}

PENDING_RECEIPTS = (
    "_runtime_node_pending", "_runtime_advance_pending", "_selection_event_pending",
    "_season_event_receipt", "_equipment_choice_pending", "_supply_unknown_pending",
    "_shop_close_receipt", "_pending_move", "_pending_battle_id",
)
PENDING_FLAGS = ("_invest_simple_equipment_pending", "_placement_pending")
TERMINAL_TEMPLATES = ("settle.png", "next_page.png", "back_currency_wars.png", "next_step.png")


def confirmed_route(task):
    """只使用即将发送的这场战斗对应的整备 OCR 上下文。"""
    if task._preparation_departure_confirmed:
        return None
    context = (task._cycle_number, task._last_completed_battle_id, False)
    if getattr(task, "_preparation_round_context", None) != context:
        return None
    return ROUTES.get(task._preparation_round)


def _unexpected_confirmation(task, frame, route):
    for template in (IMG.ENSURE, IMG.ENSURE2):
        box = task._locate_page_template(template, frame)
        if box is None:
            continue
        if route.kind != "encounter" or not _located_at(box, frame, .56, .84, .04):
            return template
        if task._confirmation_outside_event_button(template, frame, box):
            return template
    return None


def _result_header_clear(task, frame):
    """仅靠 OCR 识别的结算标题也可能出现在普通整备分支之前。"""
    crop = frame.crop(tuple(round(v * frame.size[i % 2])
                            for i, v in enumerate(BATTLE_RESULT_HEADER_ROI)))
    rows = task._vision._engine_ocr(crop, minimum_confidence=.9)
    lines, _ = _battle_result_lines(rows, crop.size)
    return not {"挑战成功", "挑战失败", "挑战结束"}.intersection(label for label, _ in lines)


def _preparation_signature(task, frame, route):
    if task._preparation_expand_box(frame) is not None:
        return None
    for roi in (TEA_PREVIEW_ROUND_ROI, PREPARATION_LEFT_HEADER_ROI):
        header = task._preparation_header(frame, roi, ("备战阶段", "幕后茶歇", "首领节点"))
        if header is not None:
            if header[:2] != ("备战阶段", route.next_round):
                return None
            break
    else:
        return None
    action = task._season_preparation_action(frame)
    if action is not None and normalized_label(action.source) == "出战":
        return route.next_round if _result_header_clear(task, frame) else None
    return None


def _encounter_signature(task, frame, details=None):
    boxes = task._season_boxes(frame, (.28, .326, .72, .398))
    left, right = [], []
    labels = []
    for box in boxes:
        label, center = normalized_label(box.source), box.center[0] / frame.width
        if details is not None:
            labels.append((box.source, label, round(center, 4)))
        if label == "遭遇其一" and abs(center - .35) < .05:
            left.append(label)
        if label in {"遭遇其二", "遭遇其三"} and abs(center - .65) < .05:
            right.append(label)
    if details is not None:
        details.update(labels=labels, left_matches=len(left), right_matches=len(right))
    return tuple(right) if len(left) == len(right) == 1 else None


def signature(task, frame, route, *, details=None):
    """先返回当前帧中正向确认的控件，再考虑缩小区域读取。"""
    def rejected(reason, **observed):
        if details is not None:
            details.update(reason=reason, **observed)

    window = task.operator.window_context
    if frame is None:
        return rejected("frame_missing")
    if frame.size != (window.width, window.height) or frame.mode != "RGB" or frame.size != (1920, 1080):
        return rejected("viewport", size=frame.size, mode=frame.mode)
    pending = next((field for field in PENDING_RECEIPTS if getattr(task, field, None) is not None), None)
    pending = pending or next((field for field in PENDING_FLAGS if getattr(task, field, False)), None)
    if pending:
        return rejected("pending", field=pending)
    title = task._locate_page_template(route.template, frame)
    if title is None:
        return rejected("title_missing")
    if details is not None:
        details["title_center"] = [round(title.center[0] / frame.width, 4),
                                   round(title.center[1] / frame.height, 4)]
    if route.kind in {"replenish", "encounter"} and not _located_at(
            title, frame, .50, .145 if route.kind == "replenish" else .092, .028):
        return rejected("title_position")
    for name in TERMINAL_TEMPLATES:
        if task._vision._terminal_template_point(frame, name) is not None:
            return rejected("terminal_template", template=name)
    for template in (CWIMG.CONTINUE, CWIMG.SETTLE, CWIMG.WITHDRAW_AND_SETTLE,
                     CWIMG.EQUIPMENT_TRACKING_TITLE):
        if task._locate_page_template(template, frame) is not None:
            return rejected("foreground_template", template=Path(template).name)
    confirmation = _unexpected_confirmation(task, frame, route)
    if confirmation:
        return rejected("unexpected_confirmation", template=Path(confirmation).name)
    if route.kind == "preparation":
        return _preparation_signature(task, frame, route)
    if route.kind == "replenish":
        count, _ = replenish_controls(task, frame)
        return "unselected_0_of_1" if count == 0 else None
    if route.kind == "investment":
        return "unselected" if _located_at(title, frame, .50, .093, .035) and (
            _confirmation(frame)[0] == "unselected") else None
    evidence = _encounter_signature(task, frame, details)
    return evidence if evidence is not None else rejected("encounter_labels")


def probe(task, frame, route, *, details=None):
    """所有前景分类器保持原调用顺序。"""
    try:
        evidence = (signature(task, frame, route, details=details) if details is not None
                    else signature(task, frame, route))
        if evidence is None:
            return None
        observed = task._observe_page_frame(frame, post_battle_ocr_light=True)
    except (ThreadStoppedError, InterruptedError):
        raise
    except Exception as error:
        task._check_stop()
        if details is not None:
            details.update(reason="probe_error", error=type(error).__name__)
        logger.debug(f"[战后优先识别] {route.kind} 证据读取失败: {type(error).__name__}")
        return None
    matches = (observed[0] == "preparation" if route.kind == "preparation"
               else observed == ("node", route.template))
    if details is not None:
        details.update(reason="accepted" if matches else "foreground_page", light_page=page_id(observed))
    return (observed, evidence) if matches else None


def same_pair(first_frame, current_frame, first_signature, current_signature):
    return (first_signature is not None and first_signature == current_signature
            and first_frame is not current_frame
            and first_frame.tobytes() != current_frame.tobytes())


def page_id(observed):
    phase, payload = observed
    if phase == "node":
        return [phase, Path(payload).name]
    if phase in ("advance", "selection_event", "terminal"):
        return [phase, payload[0] if phase == "advance" else (
            payload.state if phase == "terminal" else payload)]
    return [phase]


class EncounterTrace:
    def __init__(self, task, stage_started):
        self.origin = getattr(task, "_post_battle_result_at", None) or stage_started
        self.stage_started_ms = self.offset(stage_started)
        self.frames = []
        self.count = 0
        self.events = []
        self.round = task._preparation_round
        self.battle = task._last_completed_battle_id

    def offset(self, moment=None):
        return round(1000 * ((monotonic() if moment is None else moment) - self.origin), 2)

    def capture(self, frame, reader, started):
        self.count += 1
        record = {"sequence": self.count, "reader": reader, "capture_started_ms": self.offset(started),
                  "captured_ms": self.offset(), "path": None}
        # 保留最初十张截图及最近的一对复核帧。
        if len(self.frames) == 12:
            self.frames.pop(10)
        self.frames.append((frame, record))
        return record

    def event(self, name, **fields):
        self.events.append(dict(event=name, at_ms=self.offset(), **fields))

    def save(self, output):
        directory = output / (f"{self.round[0]}-{self.round[1]}-{self.battle}")
        directory.mkdir(parents=True, exist_ok=False)
        for frame, record in self.frames:
            if frame is not None:
                record["path"] = f"{record['sequence']:02}.png"
                frame.save(directory / record["path"], compress_level=1)
        (directory / "trace.json").write_text(json.dumps(dict(round=self.round, battle=self.battle,
            stage_started_ms=self.stage_started_ms, events=self.events,
            frames=[record for _, record in self.frames]), ensure_ascii=False, indent=2), encoding="utf-8")


@contextmanager
def trace_encounter(task, route, stage_started):
    output = getenv("SRA_CW_ENCOUNTER_TRACE_DIR") if route.kind == "encounter" else None
    trace = EncounterTrace(task, stage_started) if output else None
    task._encounter_trace = trace
    try:
        yield trace
    finally:
        task._encounter_trace = None
        if trace is not None:
            try:
                trace.save(Path(output))
            except (OSError, ValueError) as error:
                logger.warning(f"[战后取证] 保存失败：{error}")
