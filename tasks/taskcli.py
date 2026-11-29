import argparse
import json
import shutil
import tomllib
from pathlib import Path

import cmd2
from loguru import logger

from SRACore.cli2 import SRACli, SRACmd2ArgumentParser
from SRACore.localization import Resources
from SRACore.util.const import AppRootDir

# 界面语言 → 关卡名称译文文件后缀
_LEVEL_LANG_FILES = {"en-us": "en-US", "ru-ru": "ru-RU"}


def localize_subtasks(subtasks: dict) -> dict:
    """按界面语言把副本名、关卡名与产出替换为单语；中文直接沿用 TOML。

    译文按副本 id + 关卡 id 命中，缺失时回退中文，识别与匹配仍使用 TOML 原文。
    """
    tag = _LEVEL_LANG_FILES.get(str(getattr(Resources, "lang", "zh-cn")).lower())
    if tag is None:
        return subtasks
    path = AppRootDir / "tasks" / "config" / f"trailblaze_power.{tag}.json"
    try:
        tables = json.loads(path.read_text(encoding="utf-8")).get("subtasks", {})
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"关卡名称译文不可用，回退中文 {path}: {exc}")
        return subtasks
    localized: dict = {}
    for tid, subtask in subtasks.items():
        entry = tables.get(tid, {})
        level_table = entry.get("levels", {})
        levels = []
        for level in subtask.get("levels", []):
            text = level_table.get(str(level.get("id")), {})
            levels.append({
                **level,
                "name": text.get("name") or level.get("name", ""),
                "result": text.get("result") or level.get("result", ""),
            })
        localized[tid] = {**subtask, "name": entry.get("name") or subtask.get("name", ""), "levels": levels}
    return localized


class TrailblazePowerCommands(cmd2.CommandSet[SRACli]):
    DEFAULT_CATEGORY = 'Trailblaze Power'

    @staticmethod
    def _build_tpconfig_parser() -> cmd2.Cmd2ArgumentParser:
        parser = SRACli.cmd2argumentparser_factory(description='查看开拓力副本配置')
        parser.add_argument('subtask', nargs='?', help='指定子任务名称（如 calyx_golden）')
        return parser

    @cmd2.with_argparser(_build_tpconfig_parser)
    def do_tpconfig(self, args: argparse.Namespace) -> None:
        config_path = AppRootDir / "tasks" / "config" / "trailblaze_power.toml"
        if not config_path.exists():
            self._cmd.err(f"配置文件不存在: {config_path}")
            return

        with open(config_path, "rb") as f:
            config = tomllib.load(f)

        subtasks: dict = config.get("subtasks", {})

        if args.subtask:
            if args.subtask not in subtasks:
                self._cmd.err(f"未找到子任务: {args.subtask}")
                return
            subtasks = {args.subtask: subtasks[args.subtask]}
        subtasks = localize_subtasks(subtasks)

        def format_subtasks(data: dict) -> str:
            lines = []
            for key, st in data.items():
                lines.append(f"[{key}] {st['name']}")
                lines.append(f"  函数: {st['func']}  体力消耗: {st['cost']}  最大次数: {st['max_count']}")
                lines.append(f"  关卡:")
                for lv in st.get("levels", []):
                    lines.append(f"    {lv['id']:>2}. {lv['name']} → {lv['result']}")
                lines.append("")
            return "\n".join(lines)

        self._cmd.ok("开拓力副本配置", subtasks, formatter=format_subtasks)


class CurrencyWarsCommands(cmd2.CommandSet[SRACli]):
    DEFAULT_CATEGORY = 'Currency Wars'

    @staticmethod
    def _build_strategy_parser() -> cmd2.Cmd2ArgumentParser:
        strategy_description = '管理货币战争攻略'
        strategy_parser = SRACmd2ArgumentParser(description=strategy_description)
        strategy_parser.add_subparsers(metavar="SUBCOMMAND", help="子命令", required=True)
        return strategy_parser

    @cmd2.with_argparser(_build_strategy_parser)
    def do_strategy(self, args: argparse.Namespace) -> None:
        args.cmd2_subcommand_func(args)

    @staticmethod
    def _build_strategy_list_parser() -> cmd2.Cmd2ArgumentParser:
        return SRACli.cmd2argumentparser_factory(description='列出所有攻略')

    @cmd2.as_subcommand_to("strategy", "list", _build_strategy_list_parser, help='列出所有攻略')
    def _strategy_list(self, _: argparse.Namespace) -> None:
        strategies_dir = AppRootDir / "tasks" / "currency_wars" / "strategies"
        if not strategies_dir.exists():
            self._cmd.err(f"攻略目录不存在: {strategies_dir}")
            return

        strategies = []
        for file in sorted(strategies_dir.glob("*.json")):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
                data["file"] = file.stem
                strategies.append(data)
            except (json.JSONDecodeError, OSError) as e:
                self._cmd.err(f"加载 {file.name} 失败: {e}")

        if not strategies:
            self._cmd.ok("未找到任何攻略")
            return

        def format_strategies(items: list[dict]) -> str:
            lines = []
            for i, s in enumerate(items):
                on_field = ", ".join(f"{k}(★{v})" for k, v in s["on_field"].items())
                off_field = ", ".join(f"{k}(★{v})" for k, v in s["off_field"].items())
                lines.append(f"[{i + 1}] {s['title']}")
                lines.append(f"  文件: {s['file']}  作者: {s['author']}  最低金币: {s['min_coins']}  最低等级: {s['min_level']}")
                lines.append(f"  前台: {on_field}")
                lines.append(f"  后台: {off_field}")
                lines.append(f"  描述: {s['description'][:20]}...")
                lines.append("")
            return "\n".join(lines)

        self._cmd.ok(f"已找到 {len(strategies)} 个攻略", strategies, formatter=format_strategies)

    @staticmethod
    def _build_strategy_install_parser() -> cmd2.Cmd2ArgumentParser:
        parser = SRACli.cmd2argumentparser_factory(description='导入攻略文件到攻略目录')
        parser.add_argument('path', help='攻略文件的绝对路径（JSON 格式）')
        return parser

    @cmd2.as_subcommand_to("strategy", "install", _build_strategy_install_parser,
                           help='导入攻略文件到攻略目录')
    def _strategy_install(self, args: argparse.Namespace) -> None:
        src = Path(args.path)
        if not src.is_absolute():
            self._cmd.err(f"请使用绝对路径: {args.path}")
            return
        if not src.is_file():
            self._cmd.err(f"文件不存在: {src}")
            return

        strategies_dir = AppRootDir / "tasks" / "currency_wars" / "strategies"
        strategies_dir.mkdir(parents=True, exist_ok=True)
        dest = strategies_dir / src.name
        try:
            shutil.copyfile(src, dest)
        except OSError as e:
            self._cmd.err(f"导入攻略失败: {e}")
            return

        self._cmd.ok(f"已导入攻略: {dest.name}")


