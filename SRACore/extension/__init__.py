import hashlib
import importlib
import importlib.util
import json
import re
import sys
import threading
from abc import ABC
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, TYPE_CHECKING, get_args, overload, TypeVar

from loguru import logger
from pydantic import BaseModel

from SRACore.localization import Resources
from SRACore.models.app_settings import AppSettings
from SRACore.notification import try_send_notification
from SRACore.operators.factory import OperatorFactory, OperatorType
from SRACore.task import Executable, TaskRegistry, task_registry
from SRACore.thread.runner import Runner
from SRACore.util.const import AppDataDir, ConfigsDir
from SRACore.util.errors import ThreadStoppedError

if TYPE_CHECKING:
    from SRACore.runtime.event_listener import KeyboardListener
    from SRACore.services.setting_service import SettingsService
    from SRACore.operators.ioperator import IOperator

T = TypeVar("T", bound=BaseModel | None)


class BaseExtension(Executable, Generic[T], ABC):
    """扩展基类，所有扩展都应继承自此类。

    扩展是可插拔的功能模块，通过 ``extension`` 装饰器注册到注册表，
    并通过 ``ConfigManager`` 加载/保存各自的配置。

    通过泛型参数声明配置类型，例如::

        class HelloExtension(BaseExtension[HelloConfig]):
            def run(self) -> bool:
                self.config.some_field  # 类型为 HelloConfig，无需判空

    也可不声明配置类型，此时 ``self.config`` 推断为 ``None``::

        class SimpleExtension(BaseExtension):
            def run(self) -> bool: ...

    扩展可通过 ``self.operator`` 执行截图、点击、OCR 等实际操作；
    需要监听键盘热键时，通过 ``self.event_listener`` 注册/注销按键回调
    （全局单实例由宿主创建并注入，扩展不管理其生命周期）。
    """

    config: T
    operator: "IOperator"
    settings: AppSettings
    event_listener: "KeyboardListener | None" = None

    @overload
    def __init__(
        self,
        operator: "IOperator",
        config: T,
        event_listener: "KeyboardListener | None" = None,
    ) -> None: ...

    @overload
    def __init__(
        self: "BaseExtension[None]",
        operator: "IOperator",
        *,
        event_listener: "KeyboardListener | None" = None,
    ) -> None: ...

    def __init__(
        self,
        operator: "IOperator",
        config: Any = None,
        event_listener: "KeyboardListener | None" = None,
    ) -> None:
        super().__init__(operator)
        self.config = config
        self.event_listener = event_listener
        self.__post_init__()

    def __post_init__(self) -> None:
        """子类可重写此方法以进行额外初始化"""
        pass

    def run(self) -> bool:
        """执行扩展逻辑，返回是否成功。

        无执行逻辑的声明式扩展（``executable=False``）无需重写，默认返回 True。
        """
        return True

    @classmethod
    def on_tasks_registered(cls, tasks: TaskRegistry, config: T | None = None) -> None:
        """任务（重新）注册后的回调（可选重写）。

        在应用启动、任务热重载、扩展热重载与自身配置变更后调用，扩展可在此
        读取/包装任务类。实现必须幂等：同一进程内可能被多次调用；``config``
        为该扩展当前的配置实例（无配置模型时为 None），扩展需自行判断启用状态，
        并在禁用时撤销此前的修改。
        """
        pass

    def on_start(self) -> None:
        """扩展开始执行前的回调（可选重写）"""
        pass

    def on_completed(self) -> None:
        """扩展执行完成后的回调（可选重写）"""
        pass

    def on_failed(self) -> None:
        """扩展执行失败后的回调（可选重写）"""
        pass

    def send_notification(self, message: str, result: str, image=None) -> None:
        """发送通知，与 BaseTask.send_notification 行为一致。"""
        try_send_notification(
            self.settings.Notification,
            Resources.task_notificationTitle,
            message,
            result=result,
            image=image,
        )

    def __str__(self):
        return f"{self.__class__.__name__}"

    def __repr__(self):
        return f"<{self.__class__.__name__}>"


@dataclass
class ExtensionEntry:
    """注册表中单个扩展的完整元数据。"""

    extension_cls: type[BaseExtension[Any]]
    config_cls: type[BaseModel] | None = None
    name: str = ""
    description: str = ""
    is_background: bool = False
    package_dir: Path | None = None
    executable: bool = True  # 是否包含执行逻辑（无执行逻辑的扩展只能启用/禁用）


class ExtensionRegistry:
    """扩展注册表，统一管理扩展类与其配置模型"""

    def __init__(self):
        self._storage: dict[str, ExtensionEntry] = {}

    def register(
        self,
        identifier: str,
        extension_cls: type[BaseExtension[Any]],
        config_cls: type[BaseModel] | None = None,
        *,
        name: str = "",
        description: str = "",
        is_background: bool = False,
        package_dir: Path | None = None,
        executable: bool = True,
    ) -> None:
        if identifier in self._storage:
            raise KeyError(f"Extension '{identifier}' already exists")
        self._storage[identifier] = ExtensionEntry(
            extension_cls=extension_cls,
            config_cls=config_cls,
            name=name,
            description=description,
            is_background=is_background,
            package_dir=package_dir,
            executable=executable,
        )

    def get(self, identifier: str) -> ExtensionEntry:
        if identifier not in self._storage:
            raise KeyError(f"Extension '{identifier}' does not exist")
        return self._storage[identifier]

    def get_extension_class(self, identifier: str) -> type[BaseExtension[Any]]:
        return self.get(identifier).extension_cls

    def get_config_class(self, identifier: str) -> type[BaseModel] | None:
        return self.get(identifier).config_cls

    def get_name(self, identifier: str) -> str:
        return self.get(identifier).name

    def get_description(self, identifier: str) -> str:
        return self.get(identifier).description

    def is_background(self, identifier: str) -> bool:
        return self.get(identifier).is_background

    def is_executable(self, identifier: str) -> bool:
        """扩展是否包含执行逻辑（可运行/停止）。"""
        return self.get(identifier).executable

    def get_background_ids(self) -> list[str]:
        return [
            ext_id for ext_id, entry in self._storage.items() if entry.is_background
        ]

    def get_all_config_classes(self) -> dict[str, type[BaseModel]]:
        return {
            ext_id: entry.config_cls
            for ext_id, entry in self._storage.items()
            if entry.config_cls is not None
        }

    def get_all_extension_classes(self) -> dict[str, type[BaseExtension[Any]]]:
        return {ext_id: entry.extension_cls for ext_id, entry in self._storage.items()}

    def has_id(self, identifier: str) -> bool:
        return identifier in self._storage

    def clear(self) -> None:
        """清空注册表（热重载前调用，使扩展类可重新注册）。"""
        self._storage.clear()

    def get_schema(self, identifier: str) -> dict[str, Any] | None:
        entry = self._storage.get(identifier)
        if entry is None or entry.config_cls is None:
            return None
        from SRACore.extension import locales

        schema = entry.config_cls.model_json_schema()
        locales.apply(schema, locales.load(entry.package_dir))
        return schema

    def get_all_schemas(self) -> dict[str, Any]:
        from SRACore.extension import locales

        result: dict[str, Any] = {}
        for ext_id, entry in self._storage.items():
            if entry.config_cls is None:
                continue
            schema = entry.config_cls.model_json_schema()
            locales.apply(schema, locales.load(entry.package_dir))
            result[ext_id] = schema
        return result

    def get_meta(self, identifier: str) -> dict[str, str]:
        """返回当前语言的扩展展示名/说明（来自扩展目录的 locales）。"""
        from SRACore.extension import locales

        entry = self._storage.get(identifier)
        if entry is None:
            return {}
        return locales.meta(locales.load(entry.package_dir))

    def get_ids(self) -> list[str]:
        return list(self._storage.keys())


extension_registry = ExtensionRegistry()

# Modules imported while loading each extension.  The mapping must survive
# registry reloads because already-imported dependencies do not appear as new
# entries in ``sys.modules`` on the next import.
_extension_dependencies: dict[str, set[str]] = {}

# 扩展模块名到实际目录的映射。目录名不一定是合法标识符（例如
# ``Publisher.Extension``），这类目录会用扁平模块名通过 spec 加载，装饰器需要
# 该映射定位扩展目录。
_extension_package_dirs: dict[str, Path] = {}


def _module_name_for(package: str, dir_name: str) -> str:
    """返回扩展目录对应的模块名。

    合法标识符目录沿用 ``package.<dir>`` 的常规导入；包含点等非法字符的目录
    会被 Python 当成嵌套包，因此改用 ``package.__dir_<encoded>`` 的扁平名字，
    由 :func:`_import_extension_module` 通过 spec 直接加载。``__`` 前缀不会与
    真实扩展目录冲突（加载器会跳过 ``__`` 开头的目录）。
    """
    if dir_name.isidentifier():
        return f"{package}.{dir_name}"
    encoded = re.sub(r"[^0-9A-Za-z_]", "_", dir_name).strip("_") or "ext"
    candidate = f"{package}.__dir_{encoded}"
    existing = _extension_package_dirs.get(candidate)
    if existing is not None and existing.name != dir_name:
        digest = hashlib.sha1(dir_name.encode("utf-8")).hexdigest()[:8]
        candidate = f"{package}.__dir_{encoded}_{digest}"
    return candidate


def _import_extension_module(module_name: str, package_dir: Path) -> None:
    """导入单个扩展包。

    目录名是合法标识符时走常规 ``import_module``；否则用 spec 加载，使
    ``extensions/Publisher.Extension/`` 这类目录可以作为一级包导入，并支持包内
    相对导入。
    """
    if package_dir.name.isidentifier():
        importlib.import_module(module_name)
        return

    spec = importlib.util.spec_from_file_location(
        module_name,
        package_dir / "__init__.py",
        submodule_search_locations=[str(package_dir)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为扩展目录创建模块规格: {package_dir}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise


def _get_extension_dependencies(
    package: str,
    package_path: Path,
    module_names: set[str],
    current_module: str,
) -> set[str]:
    """Return newly loaded modules that belong to the extension package."""
    package_root = package_path.resolve()
    dependencies: set[str] = set()
    for module_name in module_names:
        if module_name == current_module or module_name == package:
            continue
        module = sys.modules.get(module_name)
        module_file = getattr(module, "__file__", None)
        if module_file is None:
            continue
        try:
            Path(module_file).resolve().relative_to(package_root)
        except (OSError, ValueError):
            continue
        dependencies.add(module_name)
    return dependencies


def _reload_extension_module(name: str) -> None:
    """重载单个扩展模块。

    ``importlib.reload`` 依赖 finder 按模块名重新定位文件，spec 加载的扁平
    模块（目录名含点）无法被重新定位，需要按其目录重建 spec 后重新执行。
    """
    module = sys.modules[name]
    package_dir = _extension_package_dirs.get(name)
    if package_dir is not None and not package_dir.name.isidentifier():
        spec = importlib.util.spec_from_file_location(
            name,
            package_dir / "__init__.py",
            submodule_search_locations=[str(package_dir)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为扩展目录创建模块规格: {package_dir}")
        module.__spec__ = spec
        spec.loader.exec_module(module)
        return
    importlib.reload(module)


def _reload_extension_package(package_name: str, package_dir: Path) -> None:
    """重载扩展包：先由深到浅重载子模块，最后重载包 ``__init__``。"""
    prefix = f"{package_name}."
    root = package_dir.resolve()
    modules: list[str] = []
    for name, module in list(sys.modules.items()):
        if name != package_name and not name.startswith(prefix):
            continue
        module_file = getattr(module, "__file__", None)
        if module_file is None:
            continue
        try:
            Path(module_file).resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        modules.append(name)
    modules.sort(key=lambda name: (name == package_name, -name.count(".")))
    for name in modules:
        try:
            _reload_extension_module(name)
        except Exception as e:
            logger.exception(f"Failed to reload extension module '{name}': {e}")


def _import_extension_modules(package: str, *, reload_existing: bool) -> None:
    """扫描扩展目录并导入全部扩展包；``reload_existing`` 为真时热重载。

    只有包含 ``__init__.py`` 的一级子目录会被视为扩展；遗留的 ``*.py`` 单文件
    会被忽略并提示迁移。单个包导入/重载失败不影响其余包。
    """
    pkg_path = Path(package)
    if not pkg_path.is_dir():
        logger.debug(f"Extensions directory '{package}' not found, skipping")
        return
    for entry in sorted(pkg_path.iterdir()):
        if entry.is_dir():
            if entry.name.startswith("__") or not (entry / "__init__.py").is_file():
                continue
            module_name = _module_name_for(package, entry.name)
            package_dir = entry.resolve()
            _extension_package_dirs[module_name] = package_dir
        elif entry.suffix == ".py" and entry.stem != "__init__":
            logger.warning(f"扩展必须为包含 __init__.py 的目录，已忽略: {entry}")
            continue
        else:
            continue

        modules_before = set(sys.modules)
        existing = sys.modules.get(module_name)
        known_dependencies = _get_extension_dependencies(
            package,
            pkg_path,
            _extension_dependencies.get(module_name, set()),
            module_name,
        )
        try:
            if existing is not None and reload_existing:
                _reload_extension_package(module_name, package_dir)
            else:
                _import_extension_module(module_name, package_dir)
            _extension_dependencies[module_name] = (
                known_dependencies
                | _get_extension_dependencies(
                    package,
                    pkg_path,
                    set(sys.modules) - modules_before,
                    module_name,
                )
            )
            logger.debug(
                f"Extension '{entry.name}' imported, dependencies: "
                f"{_extension_dependencies[module_name]}"
            )
        except Exception as e:
            action = "reload" if existing is not None and reload_existing else "import"
            logger.exception(f"Failed to {action} extension '{entry.name}': {e}")


def load_extensions(package: str = "extensions") -> None:
    """导入指定目录下的所有扩展包。

    只加载包含 ``__init__.py`` 的一级子目录（目录包）；遗留的 ``*.py`` 单文件扩展
    会被忽略并记录 warning。导入过程触发模块顶层的 ``@extension`` 装饰器完成注册。

    Args:
        package: 扩展所在目录名，默认为 ``"extensions"``。
    """
    _import_extension_modules(package, reload_existing=False)
    logger.info(
        f"Loaded {len(extension_registry.get_ids())} extension(s): "
        f"{extension_registry.get_ids()}"
    )


def reload_extensions(package: str = "extensions") -> tuple[set[str], set[str]]:
    """热重载扩展：清空注册表后重新导入全部模块（含已导入模块）。

    与 ``load_extensions`` 不同，已存在于 ``sys.modules`` 的模块会通过
    ``importlib.reload`` 重新执行，使代码修改与 ``@extension`` 注册即时生效。
    调用方需保证当前没有正在运行的扩展实例（旧实例持有的类不会被更新）。

    Args:
        package: 扩展模块所在目录名，默认为 ``"extensions"``。

    Returns:
        (重载前的扩展 id 集合, 重载后的扩展 id 集合)。
    """
    before = set(extension_registry.get_ids())
    extension_registry.clear()
    _import_extension_modules(package, reload_existing=True)
    after = set(extension_registry.get_ids())
    added, removed = sorted(after - before), sorted(before - after)
    logger.info(
        f"Reloaded {len(after)} extension(s): {sorted(after)}"
        + (f", added: {added}" if added else "")
        + (f", removed: {removed}" if removed else "")
    )
    return before, after


_ExtCls = TypeVar("_ExtCls", bound="type[BaseExtension[Any]]")


def _resolve_package_dir(cls: type) -> Path | None:
    """根据扩展类的模块名定位其扩展目录（``extensions/<ext>``）。"""
    module_name = cls.__module__
    matched_name = ""
    matched_dir: Path | None = None
    for name, directory in _extension_package_dirs.items():
        if module_name != name and not module_name.startswith(f"{name}."):
            continue
        if len(name) >= len(matched_name):
            matched_name, matched_dir = name, directory
    if matched_dir is not None:
        return matched_dir

    module = sys.modules.get(module_name)
    module_file = getattr(module, "__file__", None)
    if module_file is None:
        return None
    parts = cls.__module__.split(".")
    if len(parts) < 2 or parts[0] != "extensions":
        return None
    for parent in Path(module_file).resolve().parents:
        if parent.name == "extensions":
            return parent / parts[1]
    return None


@overload
def extension(
    _cls: _ExtCls,
    /,
    *,
    identifier: str | None = None,
    extension_id: str | None = None,
    name: str | None = None,
    description: str | None = None,
    background: bool = False,
    registry: ExtensionRegistry | None = None,
    executable: bool = True,
) -> _ExtCls: ...


@overload
def extension(
    _cls: None = None,
    /,
    *,
    identifier: str | None = None,
    extension_id: str | None = None,
    name: str | None = None,
    description: str | None = None,
    background: bool = False,
    registry: ExtensionRegistry | None = None,
    executable: bool = True,
) -> Callable[[_ExtCls], _ExtCls]: ...


def extension(
    _cls: _ExtCls | None = None,
    /,
    *,
    identifier: str | None = None,
    extension_id: str | None = None,
    name: str | None = None,
    description: str | None = None,
    background: bool = False,
    registry: ExtensionRegistry | None = None,
    executable: bool = True,
) -> _ExtCls | Callable[[_ExtCls], _ExtCls]:
    """扩展注册装饰器，将扩展类及其配置模型注册到注册表中。

    配置模型通过泛型参数声明::

        @extension(name="问候", description="简单的问候示例")
        class HelloExtension(BaseExtension[HelloConfig]):
            def run(self) -> bool: ...

    Args:
        _cls: 被装饰的扩展类（无需手动传入）。
        identifier: 扩展标识（与清单中的 ``identifier`` 相同），默认根据类名自动生成。
        extension_id: 已弃用，等价于 ``identifier``，仅为兼容旧扩展保留。
        name: 展示名称，默认使用类名。
        description: 扩展描述，默认使用类 docstring 首行。
        registry: 目标注册表，默认使用全局 ``extension_registry``。
        background: 是否为后台扩展。
        executable: 是否包含执行逻辑。为 False 时前端只提供启用/禁用（如切号扩展）。
    """
    if extension_id is not None:
        logger.warning("extension() 的 extension_id 参数已弃用，请改用 identifier")
        if identifier is not None and identifier != extension_id:
            raise TypeError("extension() 不能同时传入不同的 identifier 和 extension_id")
        identifier = extension_id

    reg = registry or extension_registry

    def _resolve_config(cls: type[BaseExtension]) -> type[BaseModel] | None:
        """从泛型基类 ``BaseExtension[Config]`` 中提取配置类，无泛型参数则返回 None。"""
        for base in getattr(cls, "__orig_bases__", []):
            origin: type | None = getattr(base, "__origin__", None)
            if origin is None or not issubclass(origin, BaseExtension):
                continue
            args = get_args(base)
            if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
                return args[0]
        return None

    def decorator(cls: _ExtCls) -> _ExtCls:
        if not issubclass(cls, BaseExtension):
            raise TypeError(f"Extension {cls.__name__} must inherit from BaseExtension")
        resolved_config = _resolve_config(cls)
        _id = (
            identifier
            if identifier is not None
            else cls.__name__.removesuffix("Extension")
        )
        _name = name or cls.__name__
        _desc = description or (
            cls.__doc__.strip().splitlines()[0] if cls.__doc__ else ""
        )
        reg.register(
            _id,
            cls,
            resolved_config,
            name=_name,
            description=_desc,
            is_background=background,
            package_dir=_resolve_package_dir(cls),
            executable=executable,
        )
        if executable and cls.run is BaseExtension.run:
            logger.warning(f"Extension '{_id}' 标记为可执行但没有重写 run()")
        _config_name = resolved_config.__name__ if resolved_config else "None"
        logger.debug(
            f"Registered extension: {_id} -> {cls.__name__} "
            f"(config={_config_name}, background={background}, executable={executable})"
        )
        return cls

    if _cls is None:
        return decorator
    return decorator(_cls)


class ExtensionConfigManager:
    """扩展配置管理器，负责从文件加载/保存各扩展的配置实例"""

    DEFAULT_PATH = AppDataDir / "extensions.json"

    def __init__(self, registry: ExtensionRegistry | None = None):
        self.name: str = ""
        self.version: int = 4
        self._configs: dict[str, BaseModel] = {}
        self.path: str | Path = self.DEFAULT_PATH
        self._registry = registry or extension_registry
        self._extension_config_changed_callback: Callable[[str], None] | None = None
        self.load()

    def set_extension_config_changed_callback(
        self, callback: Callable[[str], None]
    ) -> None:
        """设置扩展配置变更回调函数，当某个扩展的配置被修改时调用。

        Args:
            callback: 回调函数，接收一个参数：扩展标识。
        """
        self._extension_config_changed_callback = callback

    def load(self, name: str | None = None) -> None:
        try:
            if name is None:
                self.path = self.DEFAULT_PATH
            elif ".json" in name:
                self.path = name.replace('"', "")
            else:
                self.path = ConfigsDir / f"{name}.json"
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.name = data.get("name", name or "extensions")
            for ext_id, value in data.items():
                if ext_id in ("name", "version"):
                    continue
                if not self._registry.has_id(ext_id):
                    continue
                config_cls = self._registry.get_config_class(ext_id)
                if config_cls is None:
                    continue
                logger.info(f"加载扩展配置 {ext_id}...")
                self._configs[ext_id] = config_cls.model_validate(value, by_alias=True)
        except FileNotFoundError:
            logger.debug(f"扩展配置文件不存在，将使用默认配置")
        except json.JSONDecodeError as e:
            logger.error(f"扩展配置文件格式错误: {e}")
        except Exception as e:
            logger.error(f"加载扩展配置文件时发生未知错误: {e}")

        for ext_id in self._registry.get_ids():
            if ext_id not in self._configs:
                config_cls = self._registry.get_config_class(ext_id)
                if config_cls is None:
                    continue
                logger.debug(f"扩展配置 {ext_id} 未在文件中找到，使用默认值")
                self._configs[ext_id] = config_cls()

    def save(self) -> None:
        data: dict[str, Any] = {"name": self.name, "version": self.version}
        for ext_id, model in self._configs.items():
            data[ext_id] = model.model_dump(by_alias=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def refresh(self) -> None:
        """注册表热重载后同步配置实例。

        - 已移除扩展的配置实例被删除；
        - 保留扩展的旧实例按其**最新配置类**重新校验构造（保留已有值，
          同时使新增字段获得默认值）；
        - 新扩展补充默认配置。
        直接操作底层字典，不触发单个扩展的配置变更回调。
        """
        for ext_id in list(self._configs.keys()):
            config_cls = (
                self._registry.get_config_class(ext_id)
                if self._registry.has_id(ext_id)
                else None
            )
            if config_cls is None:
                self._configs.pop(ext_id, None)
                continue
            old = self._configs[ext_id]
            if not isinstance(old, config_cls):
                self._configs[ext_id] = config_cls.model_validate(
                    old.model_dump(by_alias=True), by_alias=True
                )

        for ext_id in self._registry.get_ids():
            if ext_id in self._configs:
                continue
            config_cls = self._registry.get_config_class(ext_id)
            if config_cls is not None:
                logger.debug(f"扩展配置 {ext_id} 为重载后新增，使用默认值")
                self._configs[ext_id] = config_cls()

    def get_required(self, identifier: str) -> BaseModel:
        if identifier not in self._configs:
            raise KeyError(f"Extension config '{identifier}' does not exist")
        return self._configs[identifier]

    def get(self, identifier: str) -> BaseModel | None:
        return self._configs.get(identifier, None)

    def set(self, identifier: str, config: BaseModel) -> None:
        if not self._registry.has_id(identifier):
            raise KeyError(f"Extension '{identifier}' is not registered")
        self._configs[identifier] = config
        if self._extension_config_changed_callback is not None:
            self._extension_config_changed_callback(identifier)

    def ids(self) -> list[str]:
        return list(self._configs.keys())


def run_task_hooks(
    config_manager: ExtensionConfigManager, registry: ExtensionRegistry | None = None
) -> None:
    """对所有已注册扩展执行 ``on_tasks_registered``。

    扩展可在任务（重新）注册后读取/包装任务类；单个扩展的钩子失败只记录日志，
    不影响其余扩展。
    """
    reg = registry or extension_registry
    for ext_id in reg.get_ids():
        hook = getattr(reg.get_extension_class(ext_id), "on_tasks_registered", None)
        if hook is None:
            continue
        try:
            hook(task_registry, config_manager.get(ext_id))
        except Exception as e:
            logger.exception(f"Extension '{ext_id}' task hook failed: {e}")


class ExtensionRunner(Runner):
    """扩展运行器，负责实例化扩展并执行其 ``run`` 逻辑。

    继承 ``Runner``，与 ``TaskManager`` 共享单线程互斥模型——同一时刻
    最多只有一个扩展或任务在运行。

    典型用法::

        load_extensions()                          # 动态导入扩展模块
        config_manager = ExtensionConfigManager()
        runner = ExtensionRunner(config_manager, settings)
        runner.run_in_thread("MyExtension")        # 运行单个扩展（后台线程）
    """

    def __init__(
        self,
        config_manager: ExtensionConfigManager,
        settings: "SettingsService",
        registry: ExtensionRegistry | None = None,
        event_listener: "KeyboardListener | None" = None,
    ):
        super().__init__()
        self._config_manager = config_manager
        self._settings = settings
        self._event_listener = event_listener
        self._registry = registry or extension_registry
        self.extensions: dict[str, BaseExtension[Any]] = {}
        self._background_thread: threading.Thread | None = None
        self._background_stop_event = threading.Event()
        # 最近一次创建的扩展 operator，供运行结束后统一释放其资源
        self._last_operator = None
        self._config_manager.set_extension_config_changed_callback(
            self.reload_extension
        )

    def _cleanup(self) -> None:
        """运行结束后释放操作器持有的资源（云游戏模式下由操作器安排浏览器空闲释放）。"""
        operator, self._last_operator = self._last_operator, None
        if operator is not None:
            operator.dispose()

    def _create_operator(self) -> "IOperator":
        """根据设置创建 IOperator 实例。"""
        settings = self._settings.settings
        return OperatorFactory.for_settings(settings, self.stop_event)

    def apply_task_hooks(self) -> None:
        """对所有已注册扩展执行任务注册后钩子（见 ``run_task_hooks``）。"""
        run_task_hooks(self._config_manager, self._registry)

    def create(self, identifier: str) -> BaseExtension[Any]:
        """根据标识实例化扩展（不含运行）。

        Args:
            identifier: 注册时使用的标识。

        Returns:
            扩展实例。

        Raises:
            KeyError: 扩展未注册。
        """
        ext_cls = self._registry.get_extension_class(identifier)
        config = self._config_manager.get(identifier)
        if config is None:
            config_cls = self._registry.get_config_class(identifier)
            if config_cls is not None:
                config = config_cls()
                logger.debug(f"Config for '{identifier}' not loaded, using default")
        operator = self._create_operator()
        return ext_cls(operator, config, event_listener=self._event_listener)

    def _run_extension(self, ext_id: str):
        """扩展执行逻辑（在线程中运行）"""
        self._set_unit(ext_id)
        self._set_configs([ext_id])
        self._set_progress(0, 1)

        instance = self.create(ext_id)
        self._last_operator = instance.operator

        instance.on_start()
        try:
            result = instance.run()
            if result:
                instance.on_completed()
                logger.info(f"[Extension] '{ext_id}' completed")
                return True
            else:
                instance.on_failed()
                logger.warning(f"[Extension] '{ext_id}' returned False")
                return False
        except ThreadStoppedError:
            raise
        except Exception:
            instance.on_failed()
            raise

    def run_in_thread(self, identifier: str) -> bool:
        """在独立线程中运行单个扩展。

        Returns:
            True 表示成功启动，False 表示已有线程在运行。
        """
        if self.is_thread_running():
            return False

        self._reset_info("extension")
        logger.info(f"[Extension] Starting '{identifier}' in background thread...")
        self.start_thread(self._run_extension, identifier)
        return True

    def _start_background_loop(self) -> None:
        if self._background_thread is not None and self._background_thread.is_alive():
            return
        self._background_stop_event.clear()
        self._background_thread = threading.Thread(
            target=self._background_loop, daemon=True
        )
        # noinspection unresolved-references
        self._background_thread.start()

    def _stop_background_loop(self, timeout: float = 5.0) -> None:
        self._background_stop_event.set()
        thread = self._background_thread
        if thread is None or not thread.is_alive():
            self._background_thread = None
            return
        thread.join(timeout=timeout)
        self._background_thread = None

    def _background_loop(self) -> None:
        """共享后台线程：每 200ms 检查并执行当前启用的后台扩展。"""
        logger.debug("Background extension thread started")
        while not self._background_stop_event.is_set():
            self._background_stop_event.wait(0.5)
            if not self.extensions:
                continue

            for ext_id in list(self.extensions.keys()):
                if self._background_stop_event.is_set():
                    break
                instance = self.extensions.get(ext_id)
                if instance is None:
                    self.extensions.pop(ext_id, None)
                    continue
                try:
                    instance.run()
                except ThreadStoppedError:
                    logger.warning(
                        f"Background extension '{ext_id}' stopped by request"
                    )
                    self.stop_extension(ext_id)
                except Exception as e:
                    logger.exception(f"Background extension '{ext_id}' crashed: {e}")
                    self.stop_extension(ext_id)

        logger.debug("Background extension thread stopped")

    def start_extension(self, identifier: str) -> bool:
        """启动指定后台扩展并加入共享轮询列表。"""
        if not extension_registry.has_id(identifier):
            logger.error(f"Background extension '{identifier}' is not registered")
            return False
        if not extension_registry.is_background(identifier):
            logger.error(f"Extension '{identifier}' is not a background extension")
            return False
        if identifier in self.extensions:
            return True

        instance = self.create(identifier)

        self.extensions[identifier] = instance
        self._start_background_loop()
        logger.info(f"Background extension '{identifier}' enabled")
        return True

    def stop_extension(self, identifier: str, timeout: float = 5.0) -> bool:
        """停止指定后台扩展，并从共享轮询列表中移出/销毁实例。"""
        if identifier in self.extensions:
            self.extensions.pop(identifier, None)

        if not self.extensions:
            self._stop_background_loop(timeout=timeout)
            return True

        logger.info(f"Background extension '{identifier}' stopped")
        return True

    def reload_extension(self, identifier: str) -> None:
        """重新加载指定后台扩展实例（用于配置更新后）。

        注意：后台扩展使用共享轮询线程，因此配置变更时不应在单个扩展
        重新实例化时停止并重启整个线程；应仅替换当前实例，保留线程
        持续运行，避免无意义的线程重建。
        """
        # 配置变更后先重新应用任务钩子：非后台扩展（如自动切号）依赖它即时生效
        self.apply_task_hooks()

        if identifier not in extension_registry.get_background_ids():
            return

        if identifier not in self.extensions:
            return

        try:
            new_instance = self.create(identifier)
        except Exception:
            logger.exception(f"Failed to reload background extension '{identifier}'")
            return

        self.extensions[identifier] = new_instance
        if self._background_thread is None or not self._background_thread.is_alive():
            self._start_background_loop()

        logger.debug(f"Reloaded background extension '{identifier}'")
