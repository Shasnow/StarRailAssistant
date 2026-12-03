"""统一管理扩展自有资源及可写数据目录。"""
import os
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
RESOURCE_ROOT = PACKAGE_ROOT / "resources"
CALIBRATION_ROOT = PACKAGE_ROOT / "calibration"
STRATEGY_ROOT = PACKAGE_ROOT / "strategies"
DEFAULT_STRATEGY = "s2_silver_wolf_999_elation_moon"


# Yukki/ssyb：S2 的状态与旧赛季、原版货币战争分别存放。
def default_data_dir() -> Path:
    """新赛季使用同级新目录，不读取、删除或重签旧赛季续跑记录。"""
    override = os.environ.get("SRA_CW_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    from SRACore.util.const import AppDataDir

    return Path(AppDataDir) / "currency_wars_plus_s2"


def extension_config_path() -> Path:
    """宿主配置位置不受单独的Plus状态目录覆盖影响。"""
    from SRACore.util.const import AppDataDir

    return Path(AppDataDir) / "extensions.json"


# ssyb：裸名称从本包读取，显式路径保持用户指定含义。
def resolve_strategy_path(value) -> Path:
    """攻略名从扩展目录读取；带目录的路径按用户显式指定的位置读取。"""
    raw = Path(str(value).strip() or DEFAULT_STRATEGY)
    if raw.is_absolute() or raw.parent != Path("."):
        return raw.resolve()
    filename = raw.name if raw.suffix.lower() == ".json" else raw.name + ".json"
    return (STRATEGY_ROOT / filename).resolve()
