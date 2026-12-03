"""将货币战争 Plus 的交互终端日志整理成便于阅读的中文进度。"""

from ast import literal_eval
import json
import re


AREAS = {"in_hand": "备战席", "on_field": "前台", "off_field": "后台"}
SLOT = r"(in_hand|on_field|off_field)\[(\d+)\]"
OWN_MODULES = ("extensions.currency_wars_plus.cw_plus.", "extension.cw_plus.")
EXTENSION_ROOT = "extensions.currency_wars_plus"
TECHNICAL_INFO = (
    "[经济配置] mode=", "货币战争运行文件=", "货币战争运行参数：",
    "[后台身份] 总槽位=", "备战席已识别 ", "[搜牌预算] ", "[商店页] 当前版本=",
    "[购物批次] 统一复核=", "[商店收尾] 当前版本=", "[费用识别] action=", "[经济决策] mode=",
    "角色星级证据失效：", "[经验连按] L=", "[人口继续] 自动补读=",
    "[商店界面] 收起尝试=", "[满员检查] 原失败=", "[形态复核] ",
    "[备战关卡] 幕后茶歇 round=", "[备战关卡] round=None",
    "[布阵保护] 后台布局或支援身份未确认", "[阵容规划] ",
    "[装备节奏] skipped=", "[出战快照] 操作=", "[出战前余牌清理] 已确认出售=",
    "[准备恢复] 本准备期已收集水晶", "[节点退场] 已连续两帧确认阶段=",
    "[关卡推进] 已认证节点退场", "达到终止状态：无，退出关卡切换流程",
    "状态 无 处理完成",
)
SHOP_END_REASONS = {
    "xp_reserve_floor": "为保留金币，停止购买经验",
    "refresh_reserve_floor": "为保留金币，停止刷新",
    "purchase_reserve_floor": "为保留金币，停止购买角色",
    "final_round_no_affordable_action": "当前没有可负担的购物操作",
    "final_round_gold_exhausted": "金币已用完",
}
STAGE_TEMPLATES = {
    "battle.png": "备战", "fold.png": "备战", "preparation_stage.png": "备战",
    "encounter_node.png": "遭遇节点", "replenish_stage.png": "补给阶段",
    "select_invest_strategy.png": "选择投资策略", "click_blank.png": "点击空白处关闭",
    "boss_preview.png": "首领预览", "boss_lineup_title.png": "首领预览",
    "settle.png": "结算", "continue.png": "继续挑战", "next_step.png": "下一步",
    "start_currency_wars.png": "主界面",
}
STAGE_PATH = r"(?:[^\r\n]*[\\/])?([a-z_]+\.png)"
INVESTMENT_SUCCESSORS = {
    "preparation": "返回备战", "combat": "进入战斗", "settlement": "进入结算",
    "main_menu": "返回主界面", "node": "进入下一节点", "advance": "进入下一画面",
    "selection_event": "进入选择事件", "terminal": "进入终局结算",
}
PROTAGONIST_GATES = frozenset({
    "configured_role_selection", "post_drag_confirmation", "replacement_prompt",
    "pending_replacement_startup", "pending_drag_startup", "pending_confirm_preview_startup",
    "pending_confirm_preview_archived", "partial_cancel_identity_reinspection", "recovered_effect_state",
})
RECOVERY_REASONS = {
    "出战未确认：preparation_preparation_no_progress": "",
    "出战未确认：battle_button_missing": "出战按钮尚未确认",
    "处理状态 遭遇节点 时发生异常: 遭遇节点确认后仍未退场，停止重复选择":
        "遭遇节点尚未退场，保留已提交的选择",
}


def _slot(area, index):
    return f"{AREAS[area]}第 {int(index) + 1} 格"


def _name(identity):
    try:
        state, name = literal_eval(identity)
    except (SyntaxError, ValueError, TypeError):
        return None
    return name if state == "known" and isinstance(name, str) else None


def _move_result(match):
    status, reason, first_area, first_index, first_identity, second_area, second_index, second_identity = (
        match.groups()
    )
    source, target = _slot(first_area, first_index), _slot(second_area, second_index)
    route = f"{source} → {target}"
    if status == "indeterminate":
        return f"换人尚未确认 · {route}"
    if status == "confirmed_unchanged":
        if reason == "game_cannot_be_fielded":
            return f"游戏提示无法上阵，阵容未变 · {route}"
        return f"已确认阵容未变 · {route}"
    if status != "confirmed_changed":
        return None
    first, second = _name(first_identity), _name(second_identity)
    if first and second:
        return f"换位已确认 · {target}是{second}，{source}是{first}"
    if second:
        return f"移动已确认 · {second}到达{target}"
    return f"移动已确认 · {route}"


def _shopping_result(match):
    source, status, purchases, refreshes, experience, reason = match.groups()
    heading = "终局购物结束" if source.startswith("[终局运营]") else "本轮购物结束"
    detail = f"确认购买 {purchases} 次，刷新 {refreshes} 次，购买经验 {experience} 次"
    if status == "indeterminate":
        return f"{heading}，仍有操作待核实 · {detail}"
    if status == "failed":
        return f"{heading}，有操作失败 · {detail}"
    if status != "confirmed":
        return None
    if reason in SHOP_END_REASONS:
        return f"{heading}，{SHOP_END_REASONS[reason]} · {detail}"
    return f"{heading} · {detail}"


def _preparation_result(match):
    state = match[1]
    if state == "ready":
        return "整备完成，阵容已确认"
    if state == "degraded":
        missing = re.search(r"stage_missing:([^']+)", match[0])
        if missing:
            return f"可用现有阵容出战，攻略还缺{missing[1].replace(',', '、')}"
        return "可用现有阵容出战，仍有攻略目标未满足"
    return "阵容暂未达到出战条件"


def _event_choice(match):
    try:
        choice = literal_eval(match[2])
    except (SyntaxError, ValueError):
        return None
    return f"「{match[1]}」已确认选择「{choice}」" if isinstance(choice, str) else None


def _structured(text, decode):
    try:
        payload = decode(text)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _investment_entry_recovery(match):
    data = _structured(match[1], json.loads)
    if (data.get("kind"), data.get("status"), data.get("reason")) == (
            "investment_entry_recovery", "grounded", "investment_page_reauthenticated"):
        return "入局恢复 · 已重新确认投资环境选择页"
    return None


def _protagonist_diagnostic(match):
    label, raw = match.groups()
    payload = _structured(raw, json.loads)
    if (type(payload.get("version")) is not int or payload["version"] != 1
            or payload.get("kind") != "protagonist_confirmation"):
        return None
    gate = payload.get("gate")
    if not isinstance(gate, dict):
        return None
    kind, target = gate.get("kind"), gate.get("target")
    named_target = target if isinstance(target, str) and target else None
    status = payload.get("status")
    if label == "主角确认门槛":
        if status != "gate":
            return None
        if kind == "configured_role_selection":
            candidate = gate.get("selected")
            if gate.get("ready") is True and isinstance(candidate, str) and candidate:
                return f"主角候选「{candidate}」，等待确认"
            return "正在核对可选主角"
        if named_target and kind == "post_drag_confirmation":
            if gate.get("ready") is True:
                return f"主角「{named_target}」已核对，准备确认"
            if gate.get("ready") is False:
                return f"主角「{named_target}」尚未完成画面核对"
            return None
        if named_target and kind in ("replacement_prompt", "pending_replacement_startup"):
            return f"正在核对「{named_target}」的光环替换提示"
        if named_target and kind in ("pending_drag_startup", "pending_confirm_preview_startup",
                                     "pending_confirm_preview_archived"):
            return f"正在重新核对主角「{named_target}」"
        if kind in ("partial_cancel_identity_reinspection", "recovered_effect_state"):
            return "正在复核主角候选和光环"
        return None
    if status == "completed":
        if named_target and kind == "post_drag_confirmation" and gate.get("ready") is True:
            return f"已确认主角「{named_target}」"
        if not gate or (isinstance(kind, str) and kind in PROTAGONIST_GATES):
            return "主角选择流程已完成"
        return None
    if status not in ("exception", "startup_exception", "unconfirmed"):
        return None
    error = payload.get("exception")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return f"主角选择未完成 · {error['message']}"
    blocker = payload.get("last_blocker")
    if isinstance(blocker, str) and blocker:
        return f"主角选择尚未确认 · {blocker.split('; ', 1)[0]}"
    reasons = gate.get("blocked_by")
    if isinstance(reasons, list) and reasons and all(isinstance(reason, str) for reason in reasons):
        return f"主角选择尚未确认 · {'、'.join(reasons)}"
    if payload.get("budget_expired") is True:
        return "主角选择尚未确认，已到确认时限"
    return "主角选择尚未确认"


def _protagonist_roster(match):
    data = _structured(match[1], json.loads)
    scope, reason = data.get("scope"), data.get("reason")
    if scope == "partial_scope_unverified" and reason == "partial_scope_unverified":
        return "正在补查主角候选的前台阵容"
    if scope == "complete_frontline" and reason == "complete_frontline_verified":
        if data.get("accepted") is True:
            return "前台阵容已核对，开始确认主角候选"
        if data.get("accepted") is False:
            return "前台阵容已核对，尚无可选主角"
    return None


def _investment_progress(match):
    data = _structured(match[1], literal_eval)
    state, slot = data.get("evidence"), data.get("card_slot")
    if isinstance(state, str) and state.startswith("successor:"):
        return _investment_departure(state.removeprefix("successor:"))
    if state == "successor_investment_deck":
        return "投资策略已退场，已识别新一组投资卡"
    if state == "selected_confirmation_enabled" and (slot is None or slot == -1):
        return "投资策略已选中，准备确认"
    if type(slot) is not int or slot < 0:
        return None
    if state == "first_card_unselected":
        return f"投资策略 · 尝试选择第 {slot + 1} 张卡"
    if state == "same_card_still_unselected":
        return f"投资策略 · 第 {slot + 1} 张卡尚未选中，重新尝试"
    if state == "selected_confirmation_enabled":
        return f"投资策略 · 第 {slot + 1} 张卡已选中，准备确认"
    return None


def _investment_departure(phase):
    successor = INVESTMENT_SUCCESSORS.get(phase)
    return f"投资策略已退场，{successor}" if successor else None


def _stage_seen(match):
    original, template = match.groups()
    stage = STAGE_TEMPLATES.get(template)
    if stage == "备战" and original == "无":
        return "已识别备战界面"
    return f"已识别{stage}" if stage == original else None


def _stage_transition(match):
    label, template = match.groups()
    stage = STAGE_TEMPLATES.get(template)
    if stage is None:
        return None
    prefix = "强敌提示已退场" if label == "强敌提示" else "结算后已确认"
    return f"{prefix} · 下一阶段为{stage}"


def _final_shop_plan(match):
    level, gold, target, cost, action, reason = match.groups()
    if action == "buy_xp" and reason == "final_round_upgrade_affordable" and target.isdecimal() and cost.isdecimal():
        return f"终局运营 · 计划购买经验升到 {target} 级，需 {cost} 金币，当前 {gold} 金币"
    if action == "shop" and reason == "final_round_upgrade_unaffordable" and target.isdecimal():
        return f"终局运营 · 当前 {level} 级，{gold} 金币不足以升到 {target} 级，转入商店"
    if action == "shop" and reason == "final_round_insufficient_xp_gold":
        return f"终局运营 · {gold} 金币不足以购买经验，转入商店"
    if action == "shop" and reason == "final_round_level_capped":
        return "终局运营 · 等级已满，转入商店"
    return None


def _final_outcome(match):
    result, health = match.groups()
    outcome = {"success": "获胜", "failure": "落败", "unknown": "胜负尚未确认"}[result]
    health_text = "小队血量未确认" if health == "None" else f"小队血量 {health}"
    return f"整局结算 · {outcome}，{health_text}"


def _recovery_progress(match):
    if len(match.groups()) == 2:
        attempt, reason = match.groups()
        description = f"第 {attempt} 次定位当前画面"
    else:
        attempt, limit, seconds, reason = match.groups()
        description = f"自动续跑第 {attempt}/{limit} 轮，{seconds} 秒后重新定位"
    detail = RECOVERY_REASONS.get(reason)
    if detail is None:
        return None
    return f"{description} · {detail}" if detail else description


# Yukki/ssyb：只匹配已知日志格式。格式变动或未知告警时保留原文。
DISPLAY_RULES = (
    (r"已加载攻略: (.+)，前期主C: (.+)", lambda m: f"已加载攻略「{m[1]}」 · 前期主力 {m[2]}"),
    (r"货币战争内存流程版本=(\S+) 阶段等待秒数：.*", lambda m: f"货币战争运行版本 {m[1]}"),
    (r"\[进入异常恢复\] (\{.*\})", _investment_entry_recovery),
    (r"\[续跑恢复\] 局标识=\S+ 累计脚本循环=0 原因=new_game 关联=new .*? confirmed_battles=0 .*",
     lambda m: "已建立新对局记录"),
    (r"检测到状态：([^()]+)\(" + STAGE_PATH + r"\)", _stage_seen),
    (r"\[(结算检查|强敌提示)\] (?:已连续确认下一阶段=|已确认退场，下一阶段=)"
     + STAGE_PATH + r"(?:，转交关卡切换)?", _stage_transition),
    (r"货币战争回合=\d+ .*?本场结果=(success|failure) .*",
     lambda m: "已确认本场获胜" if m[1] == "success" else "已确认本场落败"),
    (r"\[备战关卡\] round=\((\d+),\s*(\d+)\)(?: OCR=.*)?",
     lambda m: f"备战 {m[1]}-{m[2]}"),
    (r"\[布阵\] 阶段=.*? 原因=\S+ " + SLOT + r"->" + SLOT + r"(?: 观察版本=.*)?",
     lambda m: f"布阵尝试 · {_slot(m[1], m[2])} → {_slot(m[3], m[4])}"),
    (r"\[换人确认\] 结果=(\w+) 原因=(\w+) 来源=" + SLOT + r":(.*?) 目标="
     + SLOT + r":(.*?) 布局版本=.*", _move_result),
    (r"\[换人确认\] 双端点未读清，确认事件=(.+)，保留原拖拽",
     lambda m: f"换人两端尚未确认，已识别「{m[1]}」选择界面"),
    (r"尝试购买商店\[(\d+)\] (.+)", lambda m: f"尝试购买{m[2]} · 商店第 {int(m[1]) + 1} 格"),
    (r"已确认购买 (.+)", lambda m: f"已确认购买{m[1]}"),
    (r"尝试出售备战席\[(\d+)\] (.+)", lambda m: f"尝试出售{m[2]} · 备战席第 {int(m[1]) + 1} 格"),
    (r"已确认出售 (.+)", lambda m: f"已确认出售{m[1]}"),
    (r"\[购物批次\] 待购目标=\{.*\}", lambda m: "正在按攻略检查商店"),
    (r"商店等级=(\d+) 来源=.*", lambda m: f"商店等级 {m[1]}"),
    (r"(商店本轮结束|\[终局运营\] 本次结束)：ShoppingResult\(result=<ActionResult\.\w+: '(\w+)'.*?, "
     r"confirmed_purchases=(\d+), refreshes=(\d+), experience_purchases=(\d+), reason='([^']*)'\)",
     _shopping_result),
    (r"\[经验连按\] 已确认 (\d+)/(\d+) 次，等级=(\d+) 经验=\((\d+),\s*(\d+)\) 金币=(\d+)",
     lambda m: f"已确认购买经验 {m[1]} 次 · 等级 {m[3]}，经验 {m[4]}/{m[5]}，剩余 {m[6]} 金币"),
    (r"\[人口确认\] 当前=(\d+/\d+) 来源=.*", lambda m: f"场上人数 {m[1]}"),
    (r"\[整备恢复\] 第(\d+)次补读，原因=\w+ 缺口=.*",
     lambda m: f"重新核对阵容（第 {m[1]} 次）"),
    (r"\[整备检查\] PreparationResult\(state=<Readiness\.\w+: '(ready|degraded|blocked)'.*",
     _preparation_result),
    (r"事件=([^ ]+) 关键词=.* 复核=\d+ 候选=.*", lambda m: f"正在核对「{m[1]}」的选项"),
    (r"\[事件确认\] 事件=([^ ]+) 确认重试=(\d+)/\d+，不重复选择",
     lambda m: f"正在确认「{m[1]}」的选择（第 {m[2]} 次）"),
    (r"事件 (.+?) 已确认选择 (.+)", _event_choice),
    (r"\[(主角确认门槛|主角流程诊断)\] (\{.*\})", _protagonist_diagnostic),
    (r"\[主角阵容认证\] (\{.*\})", _protagonist_roster),
    (r"\[投资策略\] (\{.*\})", _investment_progress),
    (r"\[节点退场\] 已连续两帧确认后继=(\w+)，解除投资策略收据",
     lambda m: _investment_departure(m[1])),
    (r"\[投资策略\] 已发送一次确认，输入返回=(True|False)，等待退场",
     lambda m: "已提交投资确认，等待结果" if m[1] == "True" else "已尝试提交投资确认，等待画面核实"),
    (r"\[事件恢复\] 事件=(\S+) 已连续两帧确认返回准备界面，.*",
     lambda m: f"「{m[1]}」已退出，已返回备战"),
    (r"主C (.+?) 已确认上阵(?:，恢复当前阶段运营)?", lambda m: f"{m[1]}已确认上阵"),
    (r"\[战斗等待\] 连续两帧仍在战斗，继续等待结算；.*", lambda m: "战斗仍在进行，等待结算"),
    (r"\[结算血量\] \{'state': 'confirmed'.*?'current': (\d+),.*\}",
     lambda m: f"结算血量 {m[1]}"),
    (r"\[结算血量\] \{'state': 'failed', 'reason': '(?:health_not_confirmed|conflicting_health_frames)', "
     r"'attempts': \d+, 'current': None,.*\}", lambda m: "结算血量暂未确认"),
    (r"\[真实战斗\] id=\S+ confirmed=(\d+) lower_bound=\d+ .*",
     lambda m: f"本场战斗已结束 · 累计确认 {m[1]} 场"),
    (r"\[终局运营\] L=(\d+) gold=(\d+) xp=.*? next_level=(\d+|None) upgrade_cost=(\d+|None) "
     r"action=(\w+) reason=(\w+)", _final_shop_plan),
    (r"\[终局运营\] 搜牌=(\d+)/(\d+) 金币=(\d+)->(\d+) 牌面变化=(True|False)",
     lambda m: f"终局搜牌 · 已刷新 {m[1]}/{m[2]} 次，金币 {m[3]} → {m[4]}"
               + ("，牌面未变" if m[5] == "False" else "")),
    (r"\[终局状态\] 整局结果=(success|failure|unknown) 小队生命值=(\d+|None)", _final_outcome),
)
DISPLAY_RULES = tuple((re.compile(pattern), render) for pattern, render in DISPLAY_RULES)

WARNING_RULES = (
    (r"\[人口继续\] 原因=population_not_confirmed 当前人数未知，保留此前上限=(\d+)；.*",
     lambda m: f"场上人数暂未读清，继续用已确认的上限 {m[1]} 整备"),
    (r"\[整备恢复\] 补读后无新增有效证据，原因=pending_move_unresolved 缺口=.*",
     lambda m: "已复核阵容，仍未确认换人结果"),
    (r"\[流程恢复\] 第(\d+)次，从当前画面重新定位：(.+)", _recovery_progress),
    (r"\[自动续跑\] 第(\d+)/(\d+)轮，等待(\d+)秒后重新定位当前对局：(.+)", _recovery_progress),
    (r"\[金币校验\] action=refresh expected=(\d+) actual=(\d+) before=(\d+) after=(\d+) reread=(\d+)"
     r"；记录差异并按现场余额继续",
     lambda m: f"刷新预期扣 {m[1]} 金币，实扣 {m[2]} · 余额 {m[3]} → {m[4]}，复读 {m[5]}，"
               "按现场余额继续"),
)
ERROR_RULES = (
    (r"\[整备检查\] 未确认就绪，截图=None 采样原因=diagnostics_disabled",
     lambda m: "整备未确认就绪"),
    (r"\[出战检查\] preparation_preparation_no_progress，交由主流程重新定位恢复；截图=None",
     lambda m: "出战尚未确认，交由流程恢复"),
    (r"\[出战检查\] battle_button_missing，交由主流程重新定位恢复；截图=None",
     lambda m: "出战按钮尚未确认，交由流程恢复"),
    (r"\[诊断保存\] diagnostics_disabled", lambda m: "诊断截图未启用"),
)
ALERT_RULES = {level: tuple((re.compile(pattern), render) for pattern, render in rules)
               for level, rules in ((30, WARNING_RULES), (40, ERROR_RULES))}

EXACT_MESSAGES = {
    "[流程恢复] 已定位阶段=selection_event": "已确认当前为选择事件",
    "[流程恢复] 已定位阶段=preparation": "已定位到备战页面",
    "[准备恢复] 仍在同一准备期，保留已完成收集和可靠槽位，只补读缺口": "已回到本轮备战，只复核尚未确认的项目",
    "[自动续跑] 当前页面已确认，继续原对局；无进展重试次数仍保留": "当前画面已确认，继续原对局",
    "已点击出战，等待进入战斗确认": "已点击出战，等待战斗画面",
    "已确认进入战斗，保持当前自动战斗状态，等待挑战结束": "已进入战斗，等待结算",
    "已点击跳过，等待结算确认": "已点击跳过，等待结算确认",
    "货币战争优化版本次运行结果：完成（True）": "本次运行已完成",
    "[结算血量] 页面已交接，保留未知；不在后续页面读取旧ROI": "已离开结算页面，血量仍未确认",
}


class ProgressDisplay:
    """返回终端显示文本。仅需在终端省略的已知记录返回 None。"""

    def __init__(self):
        self._last_message = None
        self._battle_reported = False

    def render(self, record):
        message = record["message"]
        level = record["level"].no
        name = record["name"]
        if record.get("exception") or not (name == EXTENSION_ROOT or name.startswith(OWN_MODULES)):
            return message
        if level < 30 and message.startswith(TECHNICAL_INFO):
            return None
        if level < 30 and message.startswith("货币战争回合=") and " 本场结果=unknown " in message:
            return None
        if level < 30 and message.startswith("[布阵] 阶段=") and " 无更多安全移动，排除候选=" in message:
            return None
        if level < 30 and message == "挑战结束" and self._battle_reported:
            self._battle_reported = False
            return None
        self._battle_reported = False
        if message in EXACT_MESSAGES and level < 30:
            rendered = EXACT_MESSAGES[message]
        else:
            rendered = message
            rules = DISPLAY_RULES if level < 30 else ALERT_RULES.get(level, ())
            for pattern, format_message in rules:
                if match := pattern.fullmatch(message):
                    rendered = format_message(match) or message
                    break
        if rendered is None or (level < 30 and rendered != message and rendered == self._last_message):
            return None
        self._last_message = rendered
        self._battle_reported = message.startswith("[真实战斗] ") and rendered != message
        return rendered


def format_progress_line(timestamp, level, message):
    label = "提示 · " if level == 40 else "警告 · " if level == 30 else ""
    return f"{timestamp} | {label}{message}\n"


class ProgressStream:
    """只转换 Loguru 发往终端的消息副本。"""

    def __init__(self, stream):
        self._stream = stream
        self._display = ProgressDisplay()

    def __getattr__(self, name):
        return getattr(self._stream, name)

    def write(self, data):
        record = getattr(data, "record", None)
        if record is None:
            return self._stream.write(data)
        try:
            rendered = self._display.render(record)
            if rendered is None:
                return len(data)
            if rendered != record["message"]:
                timestamp = record["time"].strftime("%H:%M:%S")
                formatted = format_progress_line(timestamp, record["level"].no, rendered)
            else:
                return self._stream.write(data)
        except (AttributeError, KeyError, TypeError, ValueError):
            return self._stream.write(data)
        self._stream.write(formatted)
        return len(data)
