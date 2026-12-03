"""选择普通遭遇选项，并核实已离开遭遇页。"""

from loguru import logger

from .images import CWIMG


# Yukki/ssyb：遭遇节点按自身收据跟踪选择，离开后才交由后续页面处理。
def run_encounter(task):
    deadline = task._page_navigation_limit(task.ENTRY_TRANSITION_TIMEOUT)
    task._check_page_navigation_deadline(deadline)
    task._record_runtime_node_input(CWIMG.ENCOUNTER_NODE)
    if not task.operator.click_point(0.35, 0.50, after_sleep=1):  # 简单难度
        raise RuntimeError("遭遇节点选择失败")
    task._runtime_node_receipt["selection_returned"] = True
    task._check_page_navigation_deadline(deadline)
    task._runtime_node_receipt["confirmation_attempted"] = True
    if not task.operator.click_point(0.56, 0.84, after_sleep=1):  # 选择按钮中心
        raise RuntimeError("遭遇节点确认失败")
    if task._wait_post_battle_departure(CWIMG.ENCOUNTER_NODE, deadline=deadline) is not None:
        return False
    task._vision.capture_sample("encounter_selection_timeout",
                                 {"evidence": "no_confirmed_next_stage_after_node_selection"})
    raise RuntimeError("遭遇节点确认后仍未退场，停止重复选择")


def observe_pending_encounter(task):
    receipt = getattr(task, "_runtime_node_receipt", None)
    logger.warning(f"[节点待确认] {CWIMG.ENCOUNTER_NODE} 收据={receipt}；缺少可靠选中态证据，只观察退场")
    task._vision.capture_sample("node_confirmation_evidence_required",
        {"node": str(CWIMG.ENCOUNTER_NODE), "receipt": receipt,
         "required": "selected_state_and_enabled_confirmation"}, critical=True)
