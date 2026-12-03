# Yukki/ssyb：攻略的赛季身份先于运营计划核验，费用优先使用当前界面的可信读数。
"""校验 S2 图鉴并沿用用户指定的 S1 经济默认值。官方 v2.25.1 任务没有经验表或跨等级报价。
下方经验和终局默认值取自过去部署的 S1 plusv1.16，S2 仍须由实机进一步核实。
"""
from __future__ import annotations

from collections.abc import Mapping

from .characters import Characters, Positioning

GAME_VERSION = "4.7"
SEASON_ID = "2"
SUB_SEASON_ID = "1"
RULESET_ID = "currency-wars-4.7-s2-1"
# 保留现有导入名，VERIFIED 指这些值已有 S1 来源。
VERIFIED_EXPERIENCE_REQUIREMENTS: dict[int, int] = {4: 6, 5: 20, 6: 40, 7: 52, 8: 72}
VERIFIED_EXPERIENCE_GAIN: int | None = 4
VERIFIED_FINAL_PREPARATION_ROUND: tuple[int, int] | None = (3, 7)


def is_final_round(round_label: tuple[int, int] | None) -> bool:
    """沿用配置恢复的 S1 终局整备标签，当前是 3-7。"""
    return (VERIFIED_FINAL_PREPARATION_ROUND is not None
            and round_label == VERIFIED_FINAL_PREPARATION_ROUND)


def validate_strategy_season(strategy: Mapping) -> None:
    """修改任务状态前拒绝旧赛季或无效图鉴。仍可在攻略中显式配置暂停及经济策略，新的内置攻略独立声明自己的回合条件、奖励和星徽目标。
    """
    if not isinstance(strategy, Mapping):
        raise ValueError("攻略配置必须是对象")
    season = strategy.get("season")
    if (not isinstance(season, Mapping)
            or season.get("game_version") != GAME_VERSION
            or season.get("season_id") != SEASON_ID
            or season.get("sub_season_id", SUB_SEASON_ID) != SUB_SEASON_ID):
        raise ValueError("攻略缺少当前 4.7／第2赛季标记；旧赛季攻略仅供归档，请重建后再使用")

    def employee(name, label, area=None):
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{label} 角色名称必须为非空字符串")
        character = Characters.get_purchasable_character(name)
        if character is None:
            raise ValueError(f"{label} 包含当前赛季不可采购角色：{name}")
        allowed = {"on_field": (Positioning.OnField, Positioning.OnOffField),
                   "off_field": (Positioning.OffField, Positioning.OnOffField)}
        if area in allowed and character.positioning not in allowed[area]:
            raise ValueError(f"{label} 角色定位不符：{name} 不能作为{area}目标")
        return character

    roots = set()
    for area in ("on_field", "off_field"):
        roster = strategy.get(area, {})
        if not isinstance(roster, Mapping):
            raise ValueError(f"{area} 必须为角色到星级的映射")
        seen = set()
        for name, stars in roster.items():
            character = employee(name, area, area)
            if character.name in seen:
                raise ValueError(f"{area} 不得重复角色别名：{name}")
            if type(stars) is not int or not 1 <= stars <= 3:
                raise ValueError(f"{area}.{name} 必须为1至3星目标")
            seen.add(character.name)
            roots.add(character.name)
    if not roots:
        raise ValueError("当前赛季攻略必须有非空采购名单")
    main = strategy.get("main_c")
    if main is not None and employee(main, "main_c").name not in roots:
        raise ValueError("main_c 必须在采购名单中")

    formation = strategy.get("formation")
    if formation is None:
        return
    if not isinstance(formation, Mapping):
        raise ValueError("formation 必须为对象")
    memberships = formation.get("traits", {})
    if not isinstance(memberships, Mapping):
        raise ValueError("formation.traits 必须为映射")
    for name, names in memberships.items():
        character = employee(name, "formation.traits")
        if (not isinstance(names, (list, tuple)) or not names
                or any(not isinstance(t, str) for t in names)
                or not set(names) <= set(character.traits)):
            raise ValueError(f"formation.traits.{name} 与当前赛季官方羁绊不符")
    stages = formation.get("stages", [])
    if not isinstance(stages, (list, tuple)):
        raise ValueError("formation.stages 必须为列表")
    for index, stage in enumerate(stages):
        if not isinstance(stage, Mapping):
            raise ValueError(f"formation.stages[{index}] 必须为对象")
        seen = set()
        for area in ("on_field", "off_field"):
            values = stage.get(area, [])
            if not isinstance(values, (list, tuple)):
                raise ValueError(f"formation.stages[{index}].{area} 必须为列表")
            if len(values) > (4 if area == "on_field" else 6):
                raise ValueError(f"formation.stages[{index}].{area} 超过真实槽位上限")
            for name in values:
                character = employee(name, f"formation.stages[{index}]", area)
                if character.name not in roots:
                    raise ValueError(f"阶段角色未列入采购目标：{name}")
                if character.name in seen:
                    raise ValueError(f"同一阶段不得重复角色：{name}")
                seen.add(character.name)
        minimum = stage.get("min_capacity", 0)
        if type(minimum) is not int or minimum < 0:
            raise ValueError("阶段容量门槛必须为非负整数")
        if minimum and len(seen) > minimum:
            raise ValueError("阶段成员数量不得超过阶段容量门槛")
