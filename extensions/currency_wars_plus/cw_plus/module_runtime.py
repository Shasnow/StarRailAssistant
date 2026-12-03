"""宿主热重载后统一当前扩展中已加载模块的身份。"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
from types import FunctionType, ModuleType


def _loaded_package_modules() -> dict[str, ModuleType]:
    """按所属包和文件路径识别依赖，包括新增模块。排除入口和本辅助模块，避免重复注册或替换正在执行的函数。
    重置状态模块位于 cw_plus 旁，因此隔离范围是整个拓展包。
    """
    if not __package__ or "." not in __package__:
        return {}
    package = __package__.rsplit(".", 1)[0]
    root = Path(__file__).resolve().parent.parent
    result = {}
    for name, module in tuple(sys.modules.items()):
        if name == __name__ or not name.startswith(package + "."):
            continue
        if not isinstance(module, ModuleType):
            continue
        filename = vars(module).get("__file__")
        if filename is None or Path(filename).name == "__init__.py":
            continue
        try:
            Path(filename).resolve().relative_to(root)
        except (OSError, TypeError, ValueError):
            continue
        result[name] = module
    return result


def _owners(module: ModuleType, modules: dict[str, ModuleType]) -> set[str]:
    owners = set()
    for value in tuple(vars(module).values()):
        if not isinstance(value, (type, FunctionType)):
            continue
        owner = value.__module__
        if owner in modules and owner != module.__name__:
            owners.add(owner)
    return owners


def _has_mixed_identities(modules: dict[str, ModuleType]) -> bool:
    missing = object()
    for consumer in modules.values():
        for value in tuple(vars(consumer).values()):
            if not isinstance(value, (type, FunctionType)):
                continue
            owner = value.__module__
            if owner == consumer.__name__ or owner not in modules:
                continue
            if value.__qualname__ != value.__name__:
                continue
            if vars(modules[owner]).get(value.__name__, missing) is not value:
                return True
    return False


def _dependency_order(modules: dict[str, ModuleType]) -> tuple[str, ...]:
    remaining = {name: _owners(module, modules) for name, module in modules.items()}
    ordered = []
    while remaining:
        ready = sorted(name for name, dependencies in remaining.items() if not dependencies)
        if not ready:
            # 依赖循环须显式处理。混用新旧类对象会破坏 isinstance 判断和单例状态。
            raise ImportError("货币战争扩展依赖存在循环，不能安全热重载：" + ", ".join(sorted(remaining)))
        for name in ready:
            ordered.append(name)
            del remaining[name]
        for dependencies in remaining.values():
            dependencies.difference_update(ready)
    return tuple(ordered)


def align_runtime_modules() -> tuple[str, ...]:
    """只有依赖对象出现新旧混用时，才按依赖顺序刷新当前已加载的使用方。扫描自动覆盖轮换、诊断、备战席和补给道具、状态重置及后续赛季模块。
    宿主和其他拓展不纳入依赖图，运行中的任务仍受宿主禁止重载的限制。
    """
    modules = _loaded_package_modules()
    if not _has_mixed_identities(modules):
        return ()
    ordered = _dependency_order(modules)
    for name in ordered:
        importlib.reload(modules[name])
    if _has_mixed_identities(_loaded_package_modules()):
        raise ImportError("货币战争扩展依赖重载后仍存在不一致的类型引用。")
    return ordered
