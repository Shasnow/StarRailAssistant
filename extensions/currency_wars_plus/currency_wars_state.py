"""为货币战争 Plus 提供可回滚的运行状态重置。"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import uuid
from typing import Callable


RESET_STATE_FILES = ("current_run.json", "strategy_rotation.json")


def consume_currency_wars_reset_switch(config_path: str | Path) -> bool:
    """一次性重置开关使用后，将关闭状态写回配置。"""
    path = Path(config_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    extension_config = document.get("CurrencyWarsPlus")
    if not isinstance(extension_config, dict):
        raise ValueError("扩展配置中没有货币战争优化版配置")
    if extension_config.get("重置续跑统计") is not True:
        return False

    extension_config["重置续跑统计"] = False
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".extensions-reset-", suffix=".tmp", delete=False
        ) as stream:
            temporary_path = stream.name
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)
    return True


# Yukki/ssyb：旧状态先归档，关开关写回失败时恢复原文件，便于下一次维护重试。
def archive_currency_wars_state(
    data_dir: str | Path, *, after_archive: Callable[[], object] | None = None
) -> tuple[Path, ...]:
    """新开局前把当前状态文件移入带时间戳的 state/archive，避免正常读取时载入旧存档或轮换进度。
    任何一次移动失败时，将已移动的文件恢复原名。调用方可以通过 after_archive 把关闭一次性开关也纳入同一事务。
    """
    state_dir = Path(data_dir) / "state"
    sources = [state_dir / name for name in RESET_STATE_FILES]
    existing = [path for path in sources if path.is_file()]
    if not existing:
        if after_archive is not None:
            after_archive()
        return ()

    archive_dir = state_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    moved: list[tuple[Path, Path]] = []
    try:
        for source in existing:
            backup = archive_dir / f"{source.stem}.manual-reset-{stamp}-{uuid.uuid4().hex[:8]}{source.suffix}"
            os.replace(source, backup)
            moved.append((source, backup))
        if after_archive is not None:
            after_archive()
    except Exception:
        for source, backup in reversed(moved):
            if backup.exists() and not source.exists():
                os.replace(backup, source)
        raise

    return tuple(backup for _, backup in moved)
