"""将最新修复的货币战争流程注册为独立扩展。"""
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from SRACore.extension import BaseExtension, extension
from .cw_plus.module_runtime import align_runtime_modules

# Yukki/ssyb：宿主按字母顺序重载子模块，入口在引用引擎和存档类型前先重新绑定依赖。
# ssyb：先统一依赖身份，再绑定本次使用的引擎与恢复类型。
align_runtime_modules()

from .cw_plus.CurrencyWars import CurrencyWars
from .cw_plus.characters import Characters
from .cw_plus.paths import DEFAULT_STRATEGY, resolve_strategy_path, default_data_dir, extension_config_path
from .cw_plus.strategy_rotation import StrategyRotation, parse_rotation_list
from .cw_plus.session import SessionStore
from .cw_plus.scoped_logging import isolated_run_log
from .cw_plus.runtime_rebuild import run_with_runtime_rebuild
from .cw_plus.runtime_diagnostics import runtime_diagnostics
from .cw_plus.strategy_catalog import scan_strategy_options
from .cw_plus.stop_compat import install_stop_compat
from .cw_plus.unicode_templates import adapt_template_operator
from .cw_plus.game_input import adapt_game_input
from .currency_wars_state import (
    archive_currency_wars_state,
    consume_currency_wars_reset_switch,
)


class CurrencyWarsPlusConfig(BaseModel):
    """通过配置结构提供攻略扫描与难度选项，高级策略保留在攻略文件中。"""
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True, extra="forbid")

    username: str = Field(default="", alias="开拓者名称", description="填写游戏内开拓者名称。")
    strategy: str = Field(default=DEFAULT_STRATEGY, alias="攻略", description="选择攻略；新增 JSON 后点击扫描攻略文件夹。也可填写攻略 JSON 的完整路径。")
    rotation_enabled: bool = Field(default=False, alias="启用攻略轮换", description="关闭时沿用单份攻略；开启时使用下方轮换列表，首局从列表第一份开始。")
    rotation_strategies: str = Field(default="", alias="轮换攻略列表", description="勾选攻略文件夹中的攻略，在下方调整轮换顺序；新增文件后点击扫描攻略文件夹。")
    rotation_condition: int = Field(default=0, ge=0, le=1, alias="轮换条件", description="只有整局结算完毕并返回主菜单后才判断；停止、异常及小关结算均不切换。", json_schema_extra={"enum": [0, 1]})
    rotation_repeat: bool = Field(default=True, alias="轮换列表循环", description="开启时列表末尾回到第一份；关闭时列表完成后停止，即使运行次数还有剩余。")
    rotation_batch: int = Field(default=1, ge=1, le=99999, alias="轮换进度批次", description="相同批次会记住轮换进度；完成后调大此数字可重新从第一份开始。未结算对局禁止更换批次或列表。")
    reset_run_state: bool = Field(default=False, alias="重置续跑统计", description="勾选并保存后，下次运行会备份并清除旧续跑记录及轮换进度，然后自动关闭此开关；该次只重置状态，不启动游戏。完成后再点运行，从当前列表第一份开始。")
    diagnostics_enabled: bool = Field(default=False, alias="启用故障诊断", description="默认关闭。需要排查或打包时开启并保存，下次运行采集失败截图、原生异常记录，失败时生成诊断包；关闭后不采集这些内容、不自动打包，普通运行日志照旧。")
    runtimes: int = Field(default=1, ge=1, le=99999, alias="运行次数", description="本次运行的局数。")
    difficulty: int = Field(default=0, ge=0, le=2, alias="难度", description="选择最低难度、最高难度或保持当前难度。",
        json_schema_extra={"enum": [0, 1, 2]})
    overclock: bool = Field(default=False, alias="超频博弈", description="开启后运行超频博弈，关闭后运行常规博弈。")

    # Yukki：选项扫描只重建显示列表，保存值继续使用攻略文件名。
    @classmethod
    def model_json_schema(cls, *args, **kwargs):
        """扫描发生在每次配置结构请求中，新增攻略无需重新加载游戏流程。"""
        schema = super().model_json_schema(*args, **kwargs)
        options = scan_strategy_options()
        for key in ("攻略", "strategy"):
            prop = schema.get("properties", {}).get(key)
            if prop is not None:
                prop.update({"enum": [value for value, _ in options],
                    "x-enum-labels": [label for _, label in options],
                    "x-refreshable": True, "x-refresh-label": "扫描攻略文件夹",
                    "x-allow-custom": True})
        for key in ("轮换攻略列表", "rotation_strategies"):
            prop = schema.get("properties", {}).get(key)
            if prop is not None:
                prop.update({"x-ordered-selection": True,
                    "x-selection-values": [value for value, _ in options],
                    "x-selection-labels": [label for _, label in options],
                    "x-refreshable": True, "x-refresh-label": "扫描攻略文件夹"})
        return schema


@extension(extension_id="CurrencyWarsPlus", name="货币战争 Plus · v2.01",
           description="plusv2.01 · 商店、备战席、场上全屏识别。", background=False)
class CurrencyWarsPlusExtension(BaseExtension[CurrencyWarsPlusConfig]):
    """复用宿主操作器执行优化流程，保持独立角色表、资源和存档。"""

    # Yukki/ssyb：维护重置和实际运行分开入口，轮换只在已核实的整局边界更新。
    def run(self) -> bool:
        if self.config.reset_run_state:
            # 重置统计是独立的维护操作。攻略过期或被删除时，仍可归档本地状态。
            with isolated_run_log():
                try:
                    data_dir = default_data_dir()
                    backups = archive_currency_wars_state(data_dir, after_archive=lambda:
                        consume_currency_wars_reset_switch(extension_config_path()))
                    # 配置管理器与宿主共用这个配置对象。
                    self.config.reset_run_state = False
                except (OSError, ValueError, TypeError) as error:
                    logger.error(f"重置续跑统计失败，旧状态已保留：{error}")
                    return False
                for backup in backups:
                    logger.info(f"[重置统计] 旧状态已备份：{backup}")
                if not backups:
                    logger.info("[重置统计] 没有旧续跑记录或轮换进度需要备份")
                logger.success("[重置统计] 已清除旧续跑记录与轮换进度；请再次运行以开始新对局")
                return True
        if not self.config.username.strip():
            logger.error("请先在货币战争优化版的配置中填写开拓者名称。")
            return False
        try:
            rotation_paths = (parse_rotation_list(self.config.rotation_strategies, resolve_strategy_path)
                if self.config.rotation_enabled else ())
            strategy = rotation_paths[0] if rotation_paths else resolve_strategy_path(self.config.strategy)
            if not strategy.is_file():
                logger.error(f"货币战争优化版攻略不存在：{strategy}")
                return False
        except (OSError, ValueError, TypeError) as error:
            logger.error(f"货币战争优化版配置未通过检查：{error}")
            return False
        with isolated_run_log() as run_log, runtime_diagnostics(default_data_dir(), logger, run_log,
                enabled=self.config.diagnostics_enabled) as diagnostics:
            try:
                Characters.set_username(self.config.username)
                operator = adapt_game_input(adapt_template_operator(self.operator))

                def make_engine(*, initialize_strategy=True):
                    # Yukki/ssyb：从标准拓展入口启用全屏识别，沿用故障诊断开关控制样本记录。
                    task = CurrencyWars(operator=operator, runtimes=self.config.runtimes,
                                        fullscreen=True, diagnostics_enabled=self.config.diagnostics_enabled)
                    task._runtime_diagnostics = diagnostics
                    vision = getattr(task, '_vision', None)
                    if vision is not None:
                        vision.runtime_diagnostics = diagnostics
                        vision.diagnostics_enabled = self.config.diagnostics_enabled
                    task._check_stop()
                    if initialize_strategy:
                        task.load_strategy(str(strategy))
                        task.set_difficulty(self.config.difficulty)
                        task.set_overclock(self.config.overclock)
                    return task

                engine = make_engine()
                if rotation_paths:
                    # 开局前用实际加载器校验轮换列表中的每份攻略。
                    for path in rotation_paths:
                        engine.load_strategy(str(path))

                if rotation_paths:
                    data_dir = default_data_dir()
                    checkpoint_store = SessionStore(data_dir / "state" / "current_run.json")
                    checkpoint, reason, _ = checkpoint_store._read()
                    if checkpoint is None and reason != "checkpoint_missing":
                        raise ValueError(f"原对局存档无法核验：{reason}")
                    rotation = StrategyRotation(rotation_paths,
                        data_dir / "state" / "strategy_rotation.json",
                        username=self.config.username, condition=self.config.rotation_condition,
                        repeat=self.config.rotation_repeat, batch=self.config.rotation_batch,
                        checkpoint=checkpoint)
                    if rotation.exhausted:
                        logger.info("[攻略轮换] 本批次列表已完成；如需重跑，请调大轮换进度批次")
                        return True
                    rotation.prepare(engine)
                    engine._strategy_rotation = rotation
            except (OSError, ValueError, TypeError) as error:
                logger.error(f"货币战争优化版配置未通过检查：{error}")
                return False
            # load_strategy 会先调用 unload_strategy 并重置角色单例。替换引擎时通过上下文沿用原来已经校验的攻略。
            result = run_with_runtime_rebuild(engine,
                lambda: make_engine(initialize_strategy=False))
            if diagnostics is not None:
                diagnostics.finish(result)
            logger.info(f"货币战争优化版本次运行结果：{'完成' if result else '失败'}（{result}）")
            return result


# 仅修正本扩展运行期间的卡片停止命令，其他任务和扩展继续由宿主处理。
install_stop_compat()
