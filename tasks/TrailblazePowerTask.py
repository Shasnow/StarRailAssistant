import tomllib
from typing import Callable, TypedDict

from SRACore.localization import Resources
from SRACore.models.tasks_config import TrailblazePowerTaskItem
from SRACore.operators.model import Box
from SRACore.task import BaseTask, task
from SRACore.util.logger import logger
from tasks.img import IMG, TPIMG

type TrailblazePowerFunc = Callable[..., bool]

# 非材料类型副本（不产出角色/光锥培养材料）
NON_MATERIAL_SUBTASK_IDS = {"ornament_extraction", "caver_of_corrosion"}


class LevelInfo(TypedDict):
    id: int  # 关卡id
    name: str  # 关卡名称
    result: str  # 关卡产出


class SubtaskInfo(TypedDict):
    name: str
    func: str
    cost: int
    max_count: int
    levels: list[LevelInfo]


@task(order=1)
class TrailblazePowerTask(BaseTask):
    """清体力任务"""
    def __post_init__(self):
        with open(r"tasks/config/trailblaze_power.toml", "rb") as tf:
            task_config = tomllib.load(tf)
        self.sub_tasks: dict[str, SubtaskInfo] = task_config.get("subtasks", {})
        self.replenish_time: int = self.config.TrailblazePower.replenishTimes
        self.replenish_way: int = self.config.TrailblazePower.replenishWay
        self.replenish_flag: bool = self.config.TrailblazePower.isReplenishEnabled
        self.manual_tasks: list[tuple[TrailblazePowerFunc, dict[str, int]]] = list()
        self.auto_detect_tasks: list[TrailblazePowerTaskItem] = list()

    def run(self):
        self.manual_tasks.clear()
        self.auto_detect_tasks.clear()
        if self.config.TrailblazePower.isActivityEnabled:
            self.detect_multiple_activity()
        use_build_target = self.config.TrailblazePower.isUseBuildTarget
        if use_build_target:
            self.detect_build_target_tasklist()
        self.init_custom_tasklist()
        for func, kwargs in self.manual_tasks:
            func(**kwargs)
        if len(self.auto_detect_tasks) > 0:
            detected_tasks = self.detect_tasks()
            if detected_tasks is None:
                return self.operator.press_key('esc')  # 退出生存索引页面
            for func, kwargs in detected_tasks:
                func(**kwargs)
        return True

    def init_custom_tasklist(self):
        """初始化自定义任务清单"""
        tasklist = self.config.TrailblazePower.TaskList
        for t in tasklist:
            if t.Id not in self.sub_tasks:
                # 忽略配置里的空项/已失效副本，避免 KeyError 导致整个任务崩溃
                logger.warning(f"忽略无效的任务清单项：ID={t.Id!r}，名称={t.Name!r}")
                continue
            if t.AutoDetect:
                if t.Id == "echo_of_war":
                    # 历战余响特殊处理，单次执行次数固定为3，执行轮数固定为1
                    self.manual_tasks.append((
                        self.get_task_by_id(t.Id),
                        {"level": t.Level,
                         "single_time": 3,
                         "run_time": 1}
                    ))
                else:
                    self.auto_detect_tasks.append(t)
            else:
                self.manual_tasks.append((
                    self.get_task_by_id(t.Id),
                    {"level": t.Level,
                     "single_time": t.Count,
                     "run_time": t.RunTimes}
                ))

    def _match_subtasks(self, obj: str) -> list[tuple[str, LevelInfo]]:
        """按副本定义顺序找出物品 obj 命中的全部副本关卡。

        Returns:
            命中的 (副本 id, 关卡) 列表，未命中时为空列表。
        """
        hits: list[tuple[str, LevelInfo]] = []
        for tid, subtask in self.sub_tasks.items():
            for level in subtask["levels"]:
                if obj in level["result"]:
                    hits.append((tid, level))
                    break
            else:
                logger.debug(f"Could not find {obj} in subtask results of {tid}")
        return hits

    def detect_build_target_tasklist(self):
        """识别培养目标任务信息

        材料优先模式下，若检测结果中存在材料类型副本（除饰品提取、侵蚀隧洞以外的副本），
        则移除非材料类型副本；若不存在材料类型副本，则保留非材料类型副本。
        单个物品命中多个副本时，材料优先模式下优先取材料类型副本。
        """
        self.find_session("build_target")
        logger.info("识别培养目标任务信息")
        material_only = self.config.TrailblazePower.isMaterialPriority
        if material_only:
            logger.info("已启用材料优先：优先识别材料类型副本")
        boxes = self.operator.locate_all(TPIMG.TRAILBLAZE_POWER)  # 定位所有体力图标
        if not boxes:
            logger.error("未找到任何培养目标任务")
            self.operator.press_key("esc")
            return
        target_objects = []  # 存储识别到的培养目标任务对象
        for box in boxes:
            self.operator.click_box(box, x_offset=-520, after_sleep=1)  # 点击体力图标左侧位置, 检测目标材料
            raw_res = self.operator.ocr(from_x=0.4, from_y=0.25, to_x=0.6, to_y=0.35)
            if not raw_res:  # OCR结果为空的处理逻辑仅参考
                logger.warning("培养目标OCR识别为空，跳过当前目标")
                self.operator.press_key('esc')
                self.operator.sleep(1)
                continue
            res = "".join(t[1] for t in raw_res).replace('-', "一")  # OCR结果拼接并替换可能的错误字符
            logger.info(f"识别到所需物品: {res}")
            target_objects.append(res)
            self.operator.press_key('esc')
            self.operator.sleep(1)

        matches: list[tuple[str, LevelInfo]] = []  # 产物与副本的匹配结果 (副本 id, 关卡)
        for obj in target_objects:
            hits = self._match_subtasks(obj)  # 从配置文件中匹配产物对应的副本任务
            if not hits:
                continue
            # 材料优先模式下优先取命中的材料类型副本
            material_hit = next((h for h in hits if h[0] not in NON_MATERIAL_SUBTASK_IDS), None)
            tid, level = (material_hit or hits[0]) if material_only else hits[0]
            logger.info(f"{obj} 需要刷取 {self.sub_tasks[tid].get('name')} 的关卡 {level["id"]}")
            matches.append((tid, level))

        if material_only:
            material_matches = [m for m in matches if m[0] not in NON_MATERIAL_SUBTASK_IDS]
            if material_matches:  # 存在材料类型副本时移除非材料类型副本
                matches = material_matches
                logger.info("材料优先：检测到材料类型副本，已移除非材料类型副本")
            else:
                logger.info("材料优先：未检测到材料类型副本，保留非材料类型副本")

        for tid, level in matches:
            if tid == "echo_of_war":
                # 历战余响特殊处理
                self.manual_tasks.append((self.get_task_by_id(tid), {
                    "level": level["id"],
                    "single_time": 3,
                    "run_time": 1
                }))
            else:
                self.auto_detect_tasks.append(
                    TrailblazePowerTaskItem(
                        Name=self.sub_tasks[tid].get("name", tid),
                        Id=tid,
                        Level=level["id"]
                    )
                )

    def detect_tasks(self) -> list[tuple[TrailblazePowerFunc, dict[str, int]]] | None:
        """识别体力值，计算并返回可执行的任务列表。

        流程：
            1. 跳转到生存索引页面
            2. OCR 识别当前开拓力和沉浸器
            3. 根据体力按比例分配各任务的执行次数
            4. 将沉浸器数量加到饰品提取任务的可执行次数中
            5. 将执行次数转换为可执行的任务列表

        Returns:
            任务列表，每项为 (任务函数, 参数字典)，失败返回 None。
        """
        if not self.goto_survival_index():
            logger.error("跳转到生存索引页面失败")
            return None
        self.operator.sleep(0.5)

        # OCR 识别开拓力和沉浸器
        power_result = self._ocr_power()
        if power_result is None:
            return None
        current_tbp, immersion_dev = power_result

        # 开拓力向下取整到 10 的倍数（最低消耗单位）
        ava_current_tbp = (current_tbp // 10) * 10

        if not self.auto_detect_tasks:
            logger.warning("未识别到可执行任务")
            return None

        # 如果体力和沉浸器都为0，返回None
        if ava_current_tbp <= 0 and immersion_dev <= 0:
            logger.warning("当前体力和沉浸器都为0，无任务可执行")
            return None

        # 根据体力分配各任务执行次数
        tasks_times = self._calc_task_times(ava_current_tbp)

        # 将沉浸器数量加到 ornament_extraction 任务的可执行次数中
        for i, task_item in enumerate(self.auto_detect_tasks):
            if task_item.Id == "ornament_extraction":
                tasks_times[i] += immersion_dev
                logger.info(f"饰品提取任务追加 {immersion_dev} 次（来自沉浸器）")
                break

        return self._build_task_list(tasks_times)

    def detect_multiple_activity(self):
        """检测多倍奖励活动，优先打指定关卡
        """

        def get_remaining(name: str):
            if name == "花藏繁生":
                ocr_area = (0.91, 0.66, 0.97, 0.71)
            else:
                ocr_area = (0.91, 0.76, 0.97, 0.81)

            ocr_result = self.operator.ocr(from_x=ocr_area[0], from_y=ocr_area[1], to_x=ocr_area[2], to_y=ocr_area[3])
            if not ocr_result:
                logger.warning("获取奖励剩余次数失败")
                return 0
            try:
                r, _ = tuple(map(int, ocr_result[0][1].split('/')))
                return r
            except Exception as e:
                logger.warning(f"OCR识别结果格式错误: {str(e)}")
                return 0

        logger.info("获取活动信息")
        self.goto_activity_page()
        target_activities: list[str] = ["花藏繁生", "异器盈界", "位面分裂"]
        index, box = self.operator.ocr_match_any(target_activities, from_x=0.02, from_y=0.10,
                                                 to_x=0.12, to_y=0.86)
        if box is None:
            self.operator.press_key("esc")
            self.operator.sleep(0.2)
            return
        self.operator.click_box(box, after_sleep=0.2)  # 点击活动页面
        activity = target_activities[index]
        remaining = get_remaining(activity)
        logger.info(f"奖励剩余次数：{remaining}")
        if remaining == 0:
            return
        if activity == "花藏繁生":
            g1 = self.config.TrailblazePower.gardenOfPlentyLevel1
            if g1 != 0:
                self.auto_detect_tasks.append(TrailblazePowerTaskItem(Name="拟造花萼（金）", Id="calyx_golden", Level=g1))
            g2 = self.config.TrailblazePower.gardenOfPlentyLevel2
            if g2 != 0:
                self.auto_detect_tasks.append(
                    TrailblazePowerTaskItem(Name="拟造花萼（赤）", Id="calyx_crimson", Level=g2))
        elif activity == "异器盈界":
            l = self.config.TrailblazePower.realmOfTheStrangeLevel
            if l != 0:
                self.auto_detect_tasks.append(
                    TrailblazePowerTaskItem(Name="侵蚀隧洞", Id="caver_of_corrosion", Level=l))
        elif activity == "位面分裂":
            l = self.config.TrailblazePower.planarFissureLevel
            if l != 0:
                self.auto_detect_tasks.append(
                    TrailblazePowerTaskItem(Name="饰品提取", Id="ornament_extraction", Level=l))

        self.operator.press_key("esc")

    def _ocr_power(self) -> tuple[int, int] | None:
        """OCR 识别页面上的体力值区域。

        识别结果依次为：后备开拓力、当前开拓力、沉浸器。
        返回 (当前开拓力, 沉浸器)，识别失败返回 None。
        """
        try:
            res = self.operator.ocr(from_x=0.65625, from_y=0.0417, to_x=0.908, to_y=0.076)
            if not res:
                logger.error("OCR识别结果为空")
                return None
            # 过滤 OCR 噪音字符（+、十、满），保留有效数字
            exclude_chars = {'+', '十', '满'}
            valid_res: list[str] = [r[1] for r in res if r[1] not in exclude_chars]
            reserve_tbp = int(valid_res[0].replace('满', ''))
            # "当前/上限" 格式只取斜杠前的部分
            current_tbp_str = valid_res[1].split('/')[0] if '/' in valid_res[1] else valid_res[1]
            current_tbp = int(current_tbp_str)
            immersion_dev_str = valid_res[2].split('/')[0] if '/' in valid_res[2] else valid_res[2]
            immersion_dev = int(immersion_dev_str)
        except (ValueError, IndexError) as e:
            logger.error(f"识别到的体力值格式错误: {str(e)}")
            return None

        logger.info(f"当前后备开拓力: {reserve_tbp}, 当前开拓力: {current_tbp}, 沉浸器: {immersion_dev}")
        return current_tbp, immersion_dev

    def _calc_task_times(self, available_power: int) -> list[int]:
        """根据可用体力计算每个自动任务的执行次数。

        分配策略：
            1. 按所有任务总消耗做等分，得到基础次数
            2. 剩余体力从小消耗任务开始逐个追加，优先让低消耗任务多跑

        Args:
            available_power: 可用体力值（已取整到 10 的倍数）

        Returns:
            与 auto_detect_tasks 等长的执行次数列表。
        """
        tasks_count = len(self.auto_detect_tasks)
        task_cost_list = [self.get_cost_by_id(t.Id) for t in self.auto_detect_tasks]
        sum_cost = sum(task_cost_list)
        min_cost = min(task_cost_list)
        base = available_power // sum_cost
        remain = available_power % sum_cost
        logger.info(f"每个任务基础可执行次数: {base}, 剩余体力: {remain}")

        tasks_times = [base for _ in range(tasks_count)]
        # 按体力消耗升序排列，保留原始索引，优先分配给低消耗任务
        sorted_tasks = sorted((val, idx) for idx, val in enumerate(task_cost_list))
        while remain >= min_cost:
            for val, idx in sorted_tasks:
                if remain >= val:
                    tasks_times[idx] += 1
                    remain -= val
                if remain < min_cost:
                    break
        return tasks_times

    def _build_task_list(self, tasks_times: list[int]) -> list[tuple[TrailblazePowerFunc, dict[str, int]]] | None:
        """将执行次数列表转换为可调度的任务列表。

        单次执行有上限（max_count），超出部分拆分为多次任务。
        例如：需执行 7 次，max_count=5 → 拆为 5+2 两条任务。

        Args:
            tasks_times: 与 auto_detect_tasks 等长的执行次数列表

        Returns:
            任务列表，每项为 (任务函数, 参数字典)，无有效任务返回 None。
        """
        tasks = []
        for i, item in enumerate(self.auto_detect_tasks):
            task_func = self.get_task_by_id(item.Id)
            run_time = tasks_times[i]
            logger.info(f"任务 {item.Name} ({item.Level}) 将执行 {run_time} 次")
            if run_time == 0:
                continue
            max_single_time = self.get_max_count_by_id(item.Id)
            # 按单次上限拆分为多轮执行
            while run_time > 0:
                single_time = min(run_time, max_single_time)
                tasks.append((
                    task_func,
                    {
                        "level": item.Level,
                        "single_time": single_time,
                        "run_time": 1
                    }
                ))
                run_time -= single_time
        return tasks if tasks else None

    def get_task_by_id(self, task_id: str) -> TrailblazePowerFunc:
        """任务ID转任务函数"""
        task_func = self.sub_tasks.get(task_id, {}).get("func")
        if task_func is None:
            raise RuntimeError(f"无效的任务ID: {task_id!r}")
        return getattr(self, task_func)

    def get_cost_by_id(self, task_id: str) -> int:
        """任务ID转任务体力消耗"""
        task_cost = self.sub_tasks[task_id].get("cost")
        if task_cost is None:
            raise RuntimeError("Invalid task cost")
        return task_cost

    def get_max_count_by_id(self, task_id: str) -> int:
        """任务ID转任务最大单次执行次数"""
        max_count = self.sub_tasks[task_id].get("max_count")
        if max_count is None:
            raise RuntimeError("Invalid task max_count")
        return max_count

    def ornament_extraction(self, level, single_time: int | None = None, run_time=1, **_) -> bool:
        """Ornament extraction

        Args:
            level (int): The index of level in /resources/img.
            run_time (int): The time of battle.
            single_time (None|int): If this mission can battle multiply at a single time,
        Returns:
            None
        """
        logger.info("执行任务：饰品提取")
        level = TPIMG.ORNAMENT_EXTRACTION % level
        if not self.find_session("ornament_extraction"):
            return False
        if not self.find_level(level):
            return False
        if not self.operator.click_img(level, x_offset=770):
            logger.error("点击关卡失败")
            return False
        if not self.operator.wait_img(TPIMG.ORNAMENT_EXTRACTION_PAGE, timeout=20):  # 等待传送
            logger.error("等待页面加载超时，当前关卡：%s", level)
            return False
        # if self.operator.locate(TPIMG.NO_SAVE):
        #     logger.warning("当前暂无可用存档，请前往[差分宇宙]获取存档")
        #     self.operator.press_key("esc", presses=2, interval=1)
        #     return False
        # 现在不需要存档了，直接点挑战就行
        if single_time is not None:
            for _ in range(single_time - 1):
                self.operator.sleep(0.2)
                self.operator.click_img(TPIMG.PLUS)
            self.operator.sleep(1)
        # if self.config["TrailblazePowerUseAssistant"]:
        #     self.support()
        # 支援逻辑又不通用了
        if self.operator.click_img(TPIMG.BATTLE_STAR, after_sleep=1):
            if self.operator.locate(TPIMG.LIMIT):
                logger.warning("背包内遗器数量超过限制，请先清理")
                self.operator.sleep(2)
                self.operator.press_key("esc", interval=1, presses=2)
                return False
            if self.operator.locate(TPIMG.REPLENISH):
                if self.replenish_flag:
                    self.replenish(self.replenish_way)
                    self.operator.click_img(TPIMG.BATTLE_STAR)
                else:
                    logger.info("体力不足")
                    self.operator.press_key("esc", interval=1, presses=3)
                    return False

            self.operator.click_img(IMG.ENSURE2) # 编队未满/无存档确认

            if not self.operator.wait_img(IMG.F3, timeout=240):
                pass
            self.operator.hold_key("w", 2.5)
            for i in range(1, 5):
                self.operator.press_key(str(i))
                self.operator.sleep(0.5)
                self.operator.press_key(self.settings.General.hotkeyE.lower())
                self.operator.sleep(2)
            self.operator.click_point(0.5, 0.5)
            self.battle_start(run_time)
        logger.info("任务完成：饰品提取")
        return True

    def calyx_golden(self, level, single_time=1, run_time=1, **_):
        return self.battle("拟造花萼（金）", "calyx(golden)", level, run_time, False, single_time)

    def calyx_crimson(self, level, single_time=1, run_time=1, **_):
        return self.battle("拟造花萼（赤）", "calyx(crimson)", level, run_time, False, single_time, x_add=700)

    def stagnant_shadow(self, level, single_time=1, run_time=1, **_):
        return self.battle("凝滞虚影", "stagnant_shadow", level, run_time, True, single_time, x_add=700)

    def caver_of_corrosion(self, level, single_time=1, run_time=1, **_):
        return self.battle("侵蚀隧洞", "caver_of_corrosion", level, run_time, True, single_time, x_add=700)

    def echo_of_war(self, level, single_time=1, run_time=1, **_):
        return self.battle("历战余响", "echo_of_war", level, run_time, True, single_time, x_add=770, y_add=25)

    def battle(self,
               mission_name: str,
               level_set: str,
               level: int,
               run_time: int,
               scroll_flag: bool,
               multi: None | int = None,
               x_add: int = 650,
               y_add: int = 0):
        """Battle Any

            Note:
                Do not include the `self` parameter in the ``Args`` section.
            Args:

                mission_name (str): The name of this mission.
                level_set (str): The series to which the level belongs.
                level (int): The index of level in /resources/img.
                run_time (int): Number of times the task was executed.
                scroll_flag (bool): Whether scroll or not when finding session.
                multi (None|int): If this mission can battle multiply at a single time,
                                    this arg must be an int, None otherwise.
                x_add: int
                y_add: int
            Returns:
                None
        """
        logger.info(f"执行任务：{mission_name}")
        level_path = TPIMG.level(level_set, level)
        if not self.find_session(level_set, scroll_flag):
            return False
        level_box = self.find_level(level_path)
        if not level_box:
            return False
        if self.operator.click_box(level_box, x_offset=x_add, y_offset=y_add):
            self.operator.click_img(IMG.ENSURE2)  # 确认切换视角
            if not self._battle_after_enter(multi, run_time):
                return False
        logger.info(f"任务完成：{mission_name}")
        return True

    def _battle_after_enter(self, multi: int | None, run_time: int) -> bool:
        """进入副本后的通用战斗逻辑

        Args:
            multi: 单次连续挑战次数
            run_time: 执行轮数
        """
        if not self.operator.wait_img(TPIMG.BATTLE, timeout=20):  # 等待传送
            logger.error("等待挑战按钮超时失败")
            return False
        if multi is not None and multi > 1:
            for _ in range(multi - 1):
                self.operator.click_img(TPIMG.PLUS)
            self.operator.sleep(1)
        if not self.operator.click_img(TPIMG.BATTLE, after_sleep=1):
            logger.error("点击挑战按钮失败")
            return False
        if self.operator.locate(TPIMG.REPLENISH):
            if self.replenish_flag and self.replenish_time != 0:
                self.replenish(self.replenish_way)
                self.operator.click_img(TPIMG.BATTLE)
            else:
                logger.info("体力不足")
                self.operator.press_key("esc", interval=1, presses=3)
                return False
        if self.config.TrailblazePower.isUseAssistant:
            self.support()
        if not self.operator.click_img(TPIMG.BATTLE_STAR, after_sleep=1):
            logger.warning("点击开始挑战按钮失败")
            self.operator.press_key("esc", interval=1, presses=3)
            return False
        if self.operator.locate(TPIMG.LIMIT):
            logger.warning("背包内遗器数量超过限制，请先清理")
            self.operator.sleep(3)
            self.operator.press_key("esc", interval=1, presses=3)
            return False
        if self.operator.locate(IMG.ENSURE):
            logger.info("编队中存在无法战斗的角色")
            self.operator.press_key("esc", presses=3, interval=1.5)
            return False
        self.battle_start(run_time)
        return True

    def battle_start(self, run_time: int):
        logger.info("开始战斗")
        while run_time > 1:
            logger.info(f"剩余次数{run_time}")
            battle_status = self.wait_battle_end()
            if battle_status == 1:
                logger.warning("战斗失败")
                self.operator.click_point(0.5, 0.5)  # 点击屏幕中心
                break

            if not self.operator.click_img(TPIMG.AGAIN):
                logger.error("点击再次挑战按钮失败")
                continue
            if self.operator.wait_img(TPIMG.REPLENISH, timeout=2):
                if self.replenish_flag and self.replenish_time:
                    self.replenish(self.replenish_way)
                    self.operator.click_img(TPIMG.AGAIN)
                else:
                    logger.info("体力不足")
                    self.operator.press_key("esc")
                    if not self.operator.click_img(TPIMG.QUIT_BATTLE):
                        logger.error("退出战斗失败")
                    logger.info("退出战斗")
                    result, _ = self.operator.wait_any_img([TPIMG.BATTLE, IMG.ENTER, TPIMG.LIGHT_CONE])
                    if result == 0:
                        self.operator.press_key("esc", wait=1)
                    elif result == 1:
                        pass
                    elif result == 2:
                        logger.info("获得光锥")
                        self.operator.click_point(0.5, 0.8)  # 点击屏幕中心偏下位置关闭弹窗
                        self.operator.sleep(1)
                        self.operator.press_key("esc", wait=1)
                    break
            if self.config.TrailblazePower.isUseAssistant:
                self.support()

            run_time -= 1
            self.operator.sleep(3)
        else:
            battle_status = self.wait_battle_end()
            if battle_status == 1:
                logger.warning("战斗失败")
                self.operator.click_point(0.5, 0.5)  # 点击屏幕中心
            else:
                if not self.operator.click_img(TPIMG.QUIT_BATTLE):
                    logger.error("退出战斗失败")
            logger.info("退出战斗")
            resources, _ = self.operator.wait_any_img([TPIMG.BATTLE, IMG.ENTER, TPIMG.LIGHT_CONE])
            if resources == 0:
                self.operator.press_key("esc", wait=1)
            elif resources == 1:
                pass
            elif resources == 2:
                logger.info("获得光锥")
                self.operator.click_point(0.5, 0.8)  # 点击屏幕中心偏下位置关闭弹窗
                self.operator.sleep(1)
                self.operator.press_key("esc", wait=1)

    def wait_battle_end(self):
        """Wait battle end

        Returns:
            battle status index:
             - ``0``->battle ended normally.
             - ``1``->battle failed.
             - ``-1``->unknown error.
        """
        logger.info("等待战斗结束")
        import time
        start_time = time.monotonic()
        timeout = 3600  # 60分钟超时（这很开拓）
        while True:
            if time.monotonic() - start_time > timeout:
                logger.error(f"等待战斗结束超时（{timeout}秒）")
                return -1
            self.operator.sleep(1)
            # 检查战斗结束状态；IMG.Q 表示未开启自动战斗，出现即按 V 开启并继续等待
            index, _ = self.operator.locate_any([
                TPIMG.QUIT_BATTLE,
                TPIMG.BATTLE_FAILURE,
                IMG.Q,
            ], trace=False)
            if index == -1:
                continue  # 继续等待战斗结束
            if index == 2:
                self.operator.press_key("v")
                continue

            logger.info("战斗结束")
            return index

    def find_level(self, level: str) -> Box | None:
        """Fine battle level

        Returns:
            True if found.
        """
        self.operator.move_to(0.45, 0.5)
        times = 0
        while True:
            times += 1
            if times == 20:
                return None
            self.operator.sleep(0.5)
            box = self.operator.locate(level)
            if box:
                return box
            else:
                for _ in range(12):
                    self.operator.scroll(-1, trace=False)

    def support(self):
        """选择支援角色（固定选第一个可用角色）

        处理重复角色场景：
        - 第一个支援角色有替换图标（与队伍中角色重复）→ 直接入队，游戏自动替换
        - 没有替换图标 → 先踢掉 4 号位角色腾出位置，再入队
        """
        # 解除已有的支援角色
        if self.operator.click_img(TPIMG.REMOVE_SUPPORT, after_sleep=1):
            self.operator.move_rel(0, 100)

        # 点击支援按钮，打开支援角色列表
        _, target_box = self.operator.locate_any(
            [TPIMG.SUPPORT, TPIMG.SUPPORT2])
        if target_box is None:
            logger.warning("未找到支援按钮")
            return
        self.operator.click_box(target_box, after_sleep=1)

        # 第一个支援角色头像区域
        x1, y1, x2, y2 = 45, 190, 155, 320

        # 检查第一个支援角色是否有替换图标（与队伍中角色重复）
        w, h = self.operator.window_context.width, self.operator.window_context.height
        has_replace = self.operator.locate(
            TPIMG.DUPLICATE_REPLACED,
            from_x=x1 / w, from_y=y1 / h,
            to_x=x2 / w, to_y=y2 / h,
            confidence=0.7
        ) is not None

        if not has_replace:
            # 没有替换图标，先踢掉 4 号位角色腾出位置
            logger.info("未检测到替换图标，踢掉4号位角色")
            self.operator.click_point(0.892, 0.534, tag="踢掉4号位角色", after_sleep=1)

        # 点击第一个支援角色
        self.operator.click_point(
            (x1 + x2) // 2,
            (y1 + y2) // 2,
            tag="选择第一个支援角色",
            after_sleep=1,
        )

        # 确认入队
        self.operator.click_img(IMG.ENSURE2, after_sleep=1)

    def find_session(self, name, scroll_flag=False):
        name1 = TPIMG.session(name)
        name2 = TPIMG.session(name, onclick=True)
        if not self.goto_survival_index():
            return False
        if scroll_flag:
            self.operator.move_to(0.25, 0.5)
            self.operator.sleep(1)
            for _ in range(10):
                self.operator.scroll(-5, trace=False)
        self.operator.sleep(0.5)
        _, result = self.operator.locate_any([name1, name2])
        if result:
            self.operator.click_box(result)
        else:
            logger.error(f"未找到副本类别：{name}")
            self.operator.press_key("esc")
            return False
        return True

    def replenish(self, way):
        """Replenish trailblaze power

        Note:
            Do not include the `self` parameter in the ``Args`` section.

            ``way``:
             - ``1``->replenishes by reserved trailblaze power.\n
             - ``2``->replenishes by fuel.\n
             - ``3``->replenishes by stellar jade.
        Args:
            way (int): Index of way in /resources/img.
        Returns:
            True if replenished successfully, False otherwise.
        """
        if self.replenish_time != 0:
            logger.info("补充体力")
            if way == 0:
                if self.operator.locate(
                        TPIMG.RESERVED_TRAILBLAZE_POWER_ONCLICK) or self.operator.click_img(
                    TPIMG.RESERVED_TRAILBLAZE_POWER):
                    # click('resources/img/count.png', x_add=200)
                    # if self.replenish_time>300:
                    #     write("300")
                    #     self.replenish_time-=299
                    # else:
                    #     write(str(self.replenish_time))
                    #     self.replenish_time=1
                    self.operator.click_img(IMG.ENSURE, after_sleep=1)
                    self.operator.click_img(IMG.ENSURE, after_sleep=1)
                    self.operator.click_point(0.5, 0.7)  # 点击屏幕中心
                    logger.info("已使用后备开拓力进行补充")
                else:
                    logger.error("补充体力失败")
                    return False
            elif way == 1:
                if self.operator.click_img(TPIMG.FUEL) or self.operator.locate(
                        TPIMG.FUEL_ONCLICK):
                    self.operator.click_img(IMG.ENSURE, after_sleep=1.5)
                    self.operator.click_img(IMG.ENSURE, after_sleep=1.5)
                    self.operator.click_point(0.5, 0.7)  # 点击屏幕中心
                    logger.info("已使用燃料进行补充")
                else:
                    logger.error("补充体力失败，补充方式：使用燃料")
                    return False
            elif way == 2:
                if self.operator.click_img(TPIMG.STELLAR_JADE) or self.operator.locate(
                        TPIMG.STELLAR_JADE_ONCLICK):
                    self.operator.click_img(IMG.ENSURE, after_sleep=2)
                    self.operator.click_img(IMG.ENSURE, after_sleep=3)
                    self.operator.click_point(0.5, 0.7)
                    logger.info("已使用星琼进行补充")
                else:
                    logger.error("补充体力失败，补充方式：使用星琼")
                    return False
            self.replenish_time -= 1
            return True
        else:
            return False

    def goto_survival_index(self) -> bool:
        """前往生存索引页面"""
        logger.info("前往生存索引页面")
        max_attempts = 3
        for attempt in range(max_attempts):
            index, box = self.operator.wait_any_img([
                IMG.ENTER,
                IMG.SURVIVAL_INDEX,
                IMG.SURVIVAL_INDEX_ONCLICK
            ], timeout=30, interval=0.5)
            if index == 2:
                # 已经在生存索引页面
                return True
            elif index == 1:
                # 生存索引页面，点击进入
                self.operator.click_box(box)  # type: ignore
                return self.operator.wait_img(IMG.SURVIVAL_INDEX_ONCLICK, timeout=10) is not None
            elif index == 0:
                # 主页面，按快捷键进入生存索引页面
                self.operator.press_key(self.settings.General.hotkeyF4.lower())
                self.operator.sleep(1.5)
                continue  # 重试
            else:
                return False
        logger.error(f"前往生存索引页面失败，已尝试 {max_attempts} 次")
        return False

    def goto_activity_page(self) -> bool:
        """前往活动页面"""
        logger.info("前往活动页面")
        max_attempts = 3
        for attempt in range(max_attempts):
            index, box = self.operator.wait_any([
                lambda: self.operator.locate(IMG.ENTER),
                lambda: self.operator.ocr_match("旅情事记", from_x=0.05, from_y=0.02, to_x=0.11, to_y=0.09),
            ], timeout=30, interval=0.5)
            if index == 1:
                # 已经在活动页面
                return True
            elif index == 0:
                # 主页面，按快捷键进入活动页面
                self.operator.press_key(self.settings.General.hotkeyF1.lower())
                self.operator.sleep(1.5)
                continue  # 重试
            else:
                return False
        logger.error(f"前往活动页面失败，已尝试 {max_attempts} 次")
        return False

    def on_completed(self) -> None:
        on_complete = self.settings.Notification.onCompleted
        if self.__class__.__name__ in on_complete:
            self.goto_survival_index()  # 在生存索引页面发送通知
            self.send_notification(
                Resources.notification_taskCompleted(self.__class__.__name__),
                "success",
                self.operator.screenshot())
            self.operator.press_key('esc')
