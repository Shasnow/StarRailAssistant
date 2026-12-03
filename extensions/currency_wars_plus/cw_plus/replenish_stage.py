"""补给卡与右下确认按钮是两个独立的输入。"""
import re
import time
import unicodedata

from loguru import logger
from tasks.img import IMG

from .images import CWIMG


def _controls(task, frame):
    """从同一张补给页读取选中数量和可用的确认按钮。"""
    window = task.operator.window_context
    if frame is None or frame.size != (window.width, window.height):
        return None, None
    if task._locate_page_template(CWIMG.REPLENISH_STAGE, frame) is None:
        return None, None
    width, height = frame.size
    for template in (IMG.ENSURE, IMG.ENSURE2):
        modal = task._locate_page_template(template, frame)
        if modal is not None and not (.78 <= modal.center[0] / width <= .98
                                      and .88 <= modal.center[1] / height <= .95):
            return None, None

    boxes = task._season_boxes(frame, (.79, .83, .985, .946))
    counts = sorted((box for box in boxes if .838 <= box.center[1]/height <= .878),
                    key=lambda box: box.left)
    text = unicodedata.normalize("NFKC", "".join(box.source for box in counts))
    match = re.fullmatch(r"已选择([01])/1", re.sub(r"\s+", "", text))
    if match is None:
        return None, None
    count = int(match[1])
    if count == 0:
        return 0, None

    labels = [box for box in boxes if .85 <= box.center[0]/width <= .93
              and .89 <= box.center[1]/height <= .931
              and re.sub(r"[\s√✓✔]", "", box.source) == "确认"]
    if not labels:
        # 若左侧图标被 OCR 并入文字，单独读取按钮文字，仍使用同一帧。
        labels = [box for box in task._season_boxes(frame, (.873, .889, .941, .935))
                  if re.sub(r"\s+", "", box.source) == "确认"]
    if len(labels) != 1:
        return 1, None
    # 可用按钮的左右两侧都是亮底。只读按钮内侧，避开文字、图标和边缘。
    y = labels[0].center[1]
    for left, right in ((.813, .838), (.936, .957)):
        crop = frame.crop((round(width*left), round(y-height*.006),
                           round(width*right), round(y+height*.006))).convert("L")
        histogram = crop.histogram()
        if sum(histogram[180:]) < .7 * crop.width * crop.height:
            return 1, None
    return 1, labels[0]


# Yukki/ssyb：选卡与提交分别记账。已选数量及可用确认按钮在两帧中稳定后才提交。
def handle_replenish(task, deadline):
    node = CWIMG.REPLENISH_STAGE
    receipt = None
    if task._runtime_node_pending is not None:
        receipt = getattr(task, "_runtime_node_receipt", None)
        if task._runtime_node_pending != node or not receipt or receipt.get("node") != node:
            raise RuntimeError("补给页与待确认的节点不一致")
        if receipt["confirmation_attempted"]:
            return False  # 已发出确认，只由外层页面识别验证退场。

    previous_frame = previous_count = previous_center = None
    while time.monotonic() < deadline:
        task._check_page_navigation_deadline(deadline)
        frame = task._capture_page_frame()
        count, confirm = _controls(task, frame)
        task._check_page_navigation_deadline(deadline)
        center = confirm.center if confirm is not None else None
        stable = frame is not previous_frame and count is not None and count == previous_count
        same_button = (center is not None and previous_center is not None
                       and max(abs(a-b) for a, b in zip(center, previous_center)) <= 12)
        previous_frame, previous_count, previous_center = frame, count, center
        if stable and count == 0 and receipt is None:
            task._invalidate_roster_evidence("replenish_reward_unknown")
            task._check_page_navigation_deadline(deadline)
            task._record_runtime_node_input(node)
            receipt = task._runtime_node_receipt
            receipt["selection_returned"] = bool(task.operator.click_point(
                .53, .52, after_sleep=.4, tag="选择补给卡"))
            previous_frame = previous_count = previous_center = None
        elif stable and count == 1 and same_button:
            if receipt is None:
                # 冷启动或手动已选：接管当前选择，不再点卡。
                task._invalidate_roster_evidence("replenish_reward_unknown")
                task._check_page_navigation_deadline(deadline)
                task._record_runtime_node_input(node, selection_attempted=False)
                receipt = task._runtime_node_receipt
            task._check_page_navigation_deadline(deadline)
            receipt["confirmation_attempted"] = True
            logger.info("[补给阶段] 连续两帧已选择1/1，点击当前可用的确认按钮")
            confirmed = task.operator.click_box(confirm, after_sleep=1)
            task._invalidate_equipment_resources("replenish_reward")
            task._invalidate_level()
            if confirmed:
                task._check_page_navigation_deadline(deadline)
                task.detect_silver_wolf_lv999()
            return False
        task.operator.sleep(min(.25, max(0, deadline-time.monotonic())))
    task._check_stop()
    raise RuntimeError("补给页未能确认选中数量或可用按钮，保留节点输入记录")
