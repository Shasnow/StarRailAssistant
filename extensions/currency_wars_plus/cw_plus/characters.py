import dataclasses
import enum
import json
import re
import unicodedata
from pathlib import Path


class Faction(enum.IntEnum):
    """
    角色阵营枚举类
    表示角色所属的游戏阵营
    """
    Xianzhou = 1  # 仙舟
    WolfHunt = 2  # 狼狩
    NightDemigod = 3  # 夜之半神
    DayDemigod = 4  # 昼之半神
    Belobog = 5  # 贝洛伯格
    ExpressCohort = 6  # 列车同行
    CosmicScholar = 7  # 银河学者
    GalacticVoyager = 8  # 星间旅人
    ThePlanetOfFestivities = 9  # 盛会之星
    StellaronHunters = 10  # 星核猎手
    GalaxyRanger = 11  # 巡海游侠
    IPC = 12  # 公司
    Other = 13  # 其他


class School(enum.IntEnum):
    """
    角色派系枚举类
    表示角色所属的游戏派系
    """
    Break = 1  # 击破
    FollowUpATK = 2  # 追加攻击
    Energy = 3  # 能量
    AoEATK = 4  # 群攻
    Bloodflame = 5  # 燃血
    Debuff = 6  # 减益
    DoT = 7  # 持续伤害
    SkillPoints = 8  # 战技点
    QuantumResonance = 9  # 量子同频
    Heal = 10  # 治疗
    Shield = 11  # 护盾
    Other = 12  # 其他


class Positioning(enum.IntEnum):
    """
    角色站位枚举类
    表示角色在游戏中的默认站位
    """
    OnField = 1  # 前台
    OffField = 2  # 后台
    OnOffField = 3  # 前后兼备

    def __add__(self, other) -> 'Positioning':
        if not isinstance(other, Positioning):
            return NotImplemented

        # 相同 → 返回自己
        if self == other:
            return self

        # 不同 → 合并为前后台兼备
        return Positioning.OnOffField


@dataclasses.dataclass
class Character:
    """
    角色类
    包含角色的基本信息和状态
    """
    name: str  # 名称
    # faction: list[Faction] | Faction  # 阵营
    # schools: list[School]  # 派系
    cost: int  # 费用
    positioning: Positioning  # 默认站位
    position: Positioning | None = None  # 实际站位（适配攻略的特殊情况）
    priority: int | None = None  # 优先级
    is_placed: bool = False  # 是否已放置
    is_locked: bool = False  # 是否已锁定, 锁定的角色无法参与交换
    is_npc: bool = False  # 是否是非玩家控制角色, 这类角色没有星级，无法装备
    stars: int = 0  # 角色星级
    # S2 图鉴数据和运行中不断更新的观测状态独立保存。
    is_hidden: bool = False
    purchasable: bool = True
    cost_variants: tuple[int, ...] = ()
    role_ids: tuple[str, ...] = ()
    traits: tuple[str, ...] = ()
    trait_ids: tuple[str, ...] = ()

    def __post_init__(self):
        if self.priority is None:
            self.priority = self.cost
        if self.position is None:
            self.position = self.positioning

    def __str__(self):
        return f'{self.name}'

    def __repr__(self):
        return f'{self.name}'

    def reset(self):
        self.priority = self.cost
        self.position = self.positioning



def normalize_character_name(name: str) -> str:
    """只归一化完整角色名，基础名字无法确定变体。"""
    if not isinstance(name, str):
        return ""
    value = "".join(unicodedata.normalize("NFKC", name).split()).replace("•", "·")
    return re.sub(r"^银狼lv[.·]?999$", "银狼LV.999", value, flags=re.IGNORECASE)


class Characters:
    """从官方 4.7 快照构建独立的 S2 角色状态。cost 表示图鉴中费用最低的形态，当前商店价格以界面读数为准，采购仍须核实成交。
    """

    game_version = "4.7"
    season_id = "2"
    username = "开拓者"
    characters: dict[str, Character] = {}
    catalogue: dict[str, Character] = {}
    _aliases = {
        "刻律德拉": "刻律德菈", "刻律德": "刻律德菈", "交光": "爻光",
        "干冶·刃": "千冶·刃", "星神·阿哈": "星神★阿哈", "星神阿哈": "星神★阿哈",
        "知更鸟晴歌": "知更鸟·晴歌", "砂金戏浪": "砂金·戏浪",
    }

    @classmethod
    def get_character(cls, name: str) -> Character | None:
        value = normalize_character_name(name)
        value = cls._aliases.get(value, value)
        # 玩家昵称不能覆盖已知员工或其变体。
        known = cls.characters.get(value)
        if known is not None:
            return known
        if value and value == normalize_character_name(cls.username):
            return cls.Trailblazer
        return None

    @classmethod
    def new_character(cls, name: str) -> Character:
        """保留已知员工的身份，身份未知的占位继续按锁定处理。"""
        value = normalize_character_name(name)
        known = cls.get_character(value)
        if known is not None:
            return known
        character = Character(value, cost=0, positioning=Positioning.OnOffField,
                              is_locked=True, purchasable=False)
        cls.characters[value] = character
        return character

    @classmethod
    def set_username(cls, username: str):
        if not isinstance(username, str):
            raise TypeError("开拓者名称必须为字符串")
        cls.username = username.strip()

    @classmethod
    def get_purchasable_character(cls, name: str) -> Character | None:
        character = cls.get_character(name)
        return (character if character is not None and character.purchasable
                and not character.is_hidden and not character.is_locked else None)


def _load_catalogue():
    data = json.loads(Path(__file__).with_name("season_47_catalog.json").read_text(encoding="utf-8"))
    if (data["game_version"], data["season_id"]) != (Characters.game_version, Characters.season_id):
        raise ValueError("角色目录版本与当前赛季不符")
    positions = {"Front": Positioning.OnField, "Back": Positioning.OffField,
                 "Common": Positioning.OnOffField}
    for row in data["roles"]:
        name = row["name"]
        if name in Characters.catalogue:
            raise ValueError(f"角色目录重名：{name}")
        character = Character(name, row["cost"], positions[row["position"]],
            is_hidden=row["hidden"], purchasable=row["purchasable"],
            cost_variants=tuple(row["cost_variants"]), role_ids=tuple(row["role_ids"]),
            traits=tuple(row["traits"]), trait_ids=tuple(row["trait_ids"]))
        Characters.catalogue[name] = character
        Characters.characters[name] = character
        setattr(Characters, row["attribute"], character)
    for alias, canonical in Characters._aliases.items():
        Characters.characters[alias] = Characters.catalogue[canonical]


_load_catalogue()
del _load_catalogue
