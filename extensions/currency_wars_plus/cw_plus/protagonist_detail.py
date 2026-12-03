# Yukki/ssyb：主角详情补读沿用原置信阈值，证据不足时保留槽位的未知身份。
"""对已打开的主角详情面板做有限次数的只读复查。
此兜底只授予当前前台身份扫描，沿用宿主的姓名区域、灰度模式、OCR 参数和严格置信阈值。不会打开面板、点击、补造姓名或证明空槽。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import math

from PIL import Image

from .logic import parse_character_name
from .ocr_geometry import detail_name_rows

DETAIL_NAME_ROI = (.775, .185, .880, .258)
DETAIL_RETRY_ATTEMPTS = 2
DETAIL_RETRY_WAIT = .15


def _stopped(error):
    return isinstance(error, InterruptedError) or any(
        cls.__name__ in {"ThreadStoppedError", "VisionStoppedError"}
        for cls in type(error).__mro__)


def _rows_for_record(rows):
    if rows is None:
        return None
    result = []
    for row in rows[:16] if isinstance(rows, (list, tuple)) else ():
        try:
            points, text, score = row[:3]
            points = points.tolist() if hasattr(points, "tolist") else points
            result.append([[[float(x), float(y)] for x, y in points], str(text)[:512], float(score)])
        except (TypeError, ValueError, IndexError, OverflowError):
            result.append({"malformed_row": repr(row)[:512]})
    return result


def _pixel_hash(image):
    return hashlib.sha256(image.mode.encode() + str(image.size).encode() + image.tobytes()).hexdigest()


def _strict_rows(rows, threshold, crop):
    """旧版 OCR 引擎返回的 list 或 tuple 结果也须满足相同的严格阈值。"""
    if isinstance(threshold, bool) or not isinstance(rows, (list, tuple)):
        return []
    try:
        threshold = float(threshold)
        if not math.isfinite(threshold):
            return []
    except (TypeError, ValueError, OverflowError):
        return []
    result = []
    for row in rows:
        try:
            points, text, score = row[:3]
            if isinstance(score, bool) or not isinstance(text, str) or not text.strip():
                continue
            score = float(score)
            points = points.tolist() if hasattr(points, "tolist") else points
            if (not math.isfinite(score) or not threshold < score <= 1 or len(points) != 4
                    or any(isinstance(x, bool) or isinstance(y, bool)
                           or not math.isfinite(float(x)) or not math.isfinite(float(y))
                           or not 0 <= float(x) <= crop.width or not 0 <= float(y) <= crop.height
                           for x, y in points)):
                continue
            result.append(row)
        except (TypeError, ValueError, IndexError, OverflowError):
            continue
    return result


def _record(task, index, metadata, images, *, flow_error):
    """诊断使用原决策图像，不额外申请截图。"""
    records = getattr(task, "_protagonist_detail_retry_evidence", {})
    records[index] = metadata
    task._protagonist_detail_retry_evidence = records
    if not images:
        metadata["sample_reason"] = "no_retry_frame"
        return
    try:
        sample = task._vision.capture_sample("protagonist_detail_retry_" + str(index),
            deepcopy(metadata), critical=True, frame=images[-1][0],
            related_images=tuple(item for attempt, (frame, crop) in enumerate(images, 1)
                for item in (("attempt_" + str(attempt) + "_frame", frame),
                             ("attempt_" + str(attempt) + "_name_input", crop))))
        metadata["sample_path"] = str(sample) if sample is not None else None
        metadata["sample_reason"] = getattr(task._vision, "last_sample_reason", "unknown")
    except Exception as error:
        # 保留流程已有的失败。原本成功或未知的读取若在诊断期间收到停止，也必须停止，不能据此授权姓名。
        if _stopped(error) and flow_error is None:
            raise
        metadata["sample_reason"] = "diagnostic_error:" + type(error).__name__


def retry_protagonist_detail(task, area_type, index, initial_rows):
    """最多用两张新详情帧确认精确的真实姓名。首次有文字但未能解析时，不允许后读覆盖这项疑点。
    返回 None 后由调用方保留 UNKNOWN 或独立的空槽检测。
    只有常规 _observe_slot 封装可记录 name_match 身份收据。
    """
    context = getattr(task, "_protagonist_identity_scan_context", None)
    if area_type != "on_field" or context is None or type(index) is not int or not 0 <= index < 4:
        return None
    metadata = dict(version=1, kind="protagonist_detail_retry", area=area_type, index=index,
        roi=list(DETAIL_NAME_ROI), grayscale=True, confidence_comparison="strict_greater_than",
        confidence=getattr(task.operator, "ocr_confidence", .7),
        initial_rows=_rows_for_record(initial_rows), initial_input_frame_available=False,
        max_attempts=DETAIL_RETRY_ATTEMPTS, wait_seconds=DETAIL_RETRY_WAIT,
        attempts=[], outcome="not_attempted", no_panel_input=True)
    images, flow_error = [], None
    deadline = getattr(task, "_protagonist_inspection_deadline", None)

    def check():
        task._check_stop()
        task._check_page_navigation_deadline(deadline)
        current = getattr(task, "_protagonist_inspection_deadline", None)
        if type(current) in (int, float) and math.isfinite(current):
            task._check_page_navigation_deadline(current)

    try:
        check()
        if initial_rows:
            metadata["outcome"] = "initial_nonempty_name_unconfirmed"
            return None
        if (type(deadline) not in (int, float) or not math.isfinite(deadline)):
            metadata["outcome"] = "inspection_deadline_missing"
            return None
        position = tuple(task.on_field_area[index])
        previous_frame = None
        for attempt in range(1, DETAIL_RETRY_ATTEMPTS + 1):
            check()
            if (getattr(task, "_protagonist_identity_scan_context", None) is not context
                    or tuple(task.on_field_area[index]) != position):
                metadata["outcome"] = "identity_scan_context_changed"
                return None
            task.operator.sleep(DETAIL_RETRY_WAIT)
            check()
            entry = dict(attempt=attempt, reason="capture_pending", rows=None)
            metadata["attempts"].append(entry)
            try:
                frame = task.operator.screenshot()
            except Exception as error:
                if _stopped(error):
                    raise
                entry["reason"] = "capture_error:" + type(error).__name__
                continue
            check()
            expected = (task.operator.window_context.width, task.operator.window_context.height)
            if (not isinstance(frame, Image.Image) or frame.size != expected
                    or frame.width < 960 or frame.height < 540
                    or abs(frame.width / frame.height - 16 / 9) > .01):
                entry["reason"] = metadata["outcome"] = "invalid_retry_frame"
                return None
            if frame is previous_frame:
                entry["reason"] = metadata["outcome"] = "reused_retry_frame_object"
                return None
            previous_frame = frame
            # 使用和宿主截图相同的浮点区域与 Pillow 裁剪取整。
            bounds = tuple(value * (frame.width if i % 2 == 0 else frame.height)
                           for i, value in enumerate(DETAIL_NAME_ROI))
            crop = frame.crop(bounds).convert("L")
            if crop.width < 64 or crop.height < 24:
                entry["reason"] = metadata["outcome"] = "invalid_name_crop"
                return None
            images.append((frame, crop))
            entry.update(frame_size=list(frame.size), crop_size=list(crop.size),
                roi_pixels=list(bounds), frame_pixel_sha256=_pixel_hash(frame),
                input_pixel_sha256=_pixel_hash(crop))
            check()
            try:
                rows = task._vision._engine_ocr(crop)
            except Exception as error:
                if _stopped(error):
                    raise
                entry["reason"] = "ocr_error:" + type(error).__name__
                continue
            entry["rows"] = _rows_for_record(rows)
            check()
            filtered = _strict_rows(rows, getattr(task.operator, "ocr_confidence", .7), crop)
            entry["filtered_rows"] = _rows_for_record(filtered)
            name_rows = detail_name_rows(filtered)
            character = parse_character_name(name_rows, task._lookup_known_character)
            check()
            if (getattr(task, "_protagonist_identity_scan_context", None) is not context
                    or tuple(task.on_field_area[index]) != position):
                entry["reason"] = metadata["outcome"] = "identity_scan_context_changed"
                return None
            if character is not None:
                entry["reason"] = metadata["outcome"] = "strict_name_match"
                entry["name"] = character.name
                return character
            if name_rows:
                entry["reason"] = metadata["outcome"] = "name_not_whitelisted_or_conflicting"
                return None
            entry["reason"] = "name_not_observed"
        metadata["outcome"] = "name_not_observed_after_bounded_retry"
        return None
    except BaseException as error:
        flow_error = error
        metadata["outcome"] = "flow_error:" + type(error).__name__
        raise
    finally:
        _record(task, index, metadata, images, flow_error=flow_error)
        if flow_error is None:
            check()  # 写入诊断也消耗本次检查的共同预算。
