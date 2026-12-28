"""``AppContext``：SRACore 的进程内宿主。

构造并持有任务/扩展/Operator 编排所需的全部对象，供 CLI 与服务端复用同一套实现。
"""

from __future__ import annotations

import inspect
import os
import sys
from typing import Any

from loguru import logger

from SRACore.extension import (
    ExtensionConfigManager,
    ExtensionRunner,
    extension_registry,
    load_extensions,
    reload_extensions,
)
from SRACore.extension import market
from SRACore.thread.runner import RunStatus
from SRACore.localization import Resources
from SRACore.operators.factory import OperatorFactory
from SRACore.operators.ioperator import IOperator
from SRACore.services.app_info_service import AppInfoService
from SRACore.services.backend_service import BackendService
from SRACore.services.cache_service import CacheService
from SRACore.services.config_service import ConfigService
from SRACore.services.log_stream import LogStreamService
from SRACore.services.setting_service import SettingsService
from SRACore.thread.task_process import TaskManager
from SRACore.util import dynamic_import
from SRACore.util.activity_reporting import install_activity_reporting
from SRACore.util.const import AppDataDir, CacheDir, ConfigsDir
from SRACore.util.error_reporting import install_error_reporting
from SRACore.util.logger import setup_logger
from SRACore.util.standard_io import configure_standard_streams

# 不暴露给用户的 Operator 方法（内部/静态/构造器）
_OP_EXCLUDE = frozenset({"__init__", "sleep", "do_while", "wait_any", "login"})

_DEFAULT_LOG_FORMAT = "<green>{time:HH:mm:ss}</green> | <level>{level:5}</level> | <level>{message}</level>"


class AppContext:
    """SRACore 的进程内宿主。"""

    def __init__(
        self,
        *,
        log_level: str = "INFO",
        log_format: str = _DEFAULT_LOG_FORMAT,
        working_dir: str | None = None,
        with_log_stream: bool = False,
    ) -> None:
        # 将工作目录加入 sys.path，使 tasks/extensions 可被动态导入（与 CLI 一致）
        sys.path.append(working_dir or os.getcwd())
        configure_standard_streams()

        self.settings: SettingsService = SettingsService()
        Resources.set_language(self.settings.settings.Display.Language)
        setup_logger(level=log_level)
        # 日志就绪后挂载全局异常上报，覆盖 CLI 与内嵌服务端
        install_error_reporting()
        # 活跃事件由后端上报，覆盖直接启动后端与 Docker 部署
        install_activity_reporting()

        self.log_stream = LogStreamService()
        self._log_level = log_level
        self._log_format = log_format
        self._log_stream_sink_id: int | None = None
        if with_log_stream:
            self.enable_log_stream()

        dynamic_import("tasks")
        load_extensions()

        self.task_manager = TaskManager(self.settings)
        self.extension_config_manager = ExtensionConfigManager()

        # 服务层需先就绪，确保快捷键回调不会在缓存服务创建前触发
        self.cache = CacheService()
        self.configs = ConfigService(self.cache)

        self._event_listener = self._create_event_listener()
        self.extension_runner = ExtensionRunner(
            self.extension_config_manager,
            self.settings,
            event_listener=self._event_listener,
        )
        # 任务注册后钩子：扩展可在此时包装/修改已注册的任务类
        self.extension_runner.apply_task_hooks()

        self.app = AppInfoService(self.settings)
        self.backend = BackendService(self)

        self._ensure_dirs()
        logger.info(
            f"SRA core ready (language={self.settings.settings.Display.Language})."
        )

    # ── 基础设施 ──

    def enable_log_stream(self) -> None:
        """把日志同步到 ``LogStreamService``（CLI 内嵌服务端时按需开启，重复调用无副作用）。"""
        if self._log_stream_sink_id is not None:
            return
        self._log_stream_sink_id = logger.add(
            self.log_stream.sink,
            level=self._log_level,
            format=self._log_format,
            enqueue=False,
        )

    @staticmethod
    def _ensure_dirs() -> None:
        for directory in (AppDataDir, ConfigsDir, CacheDir):
            directory.mkdir(parents=True, exist_ok=True)

    def _create_event_listener(self):
        """创建全局键盘监听（pynput 缺失时返回 None）。"""
        try:
            from SRACore.runtime.event_listener import KeyboardListener
        except Exception:
            logger.warning(
                "Keyboard listener unavailable (pynput not installed), hotkeys disabled"
            )
            return None
        try:
            start_hotkey = self.settings.settings.General.hotkeyStart.strip().lower() or "f10"
            stop_hotkey = self.settings.settings.General.hotkeyStop.strip().lower() or "f9"
            listener = KeyboardListener()
            if start_hotkey == stop_hotkey:
                logger.warning(
                    f"Start and stop hotkeys are both {start_hotkey!r}; "
                    "start hotkey is disabled to keep stop available"
                )
            else:
                listener.register_key_event(start_hotkey, lambda _: self._start_from_hotkey())
            listener.register_key_event(stop_hotkey, lambda _: self.request_stop_all())
            listener.start()
            return listener
        except Exception as e:
            logger.warning(f"Failed to start keyboard listener: {e}")
            return None

    def bind_event_loop(self, loop) -> None:
        self.log_stream.bind_loop(loop)

    def shutdown(self) -> None:
        """停止工作、断开共享云会话并释放全局键盘监听。"""
        self.task_manager.stop_thread(timeout=5.0)
        self.extension_runner.stop_thread(timeout=5.0)
        from SRACore.services.cloud_game_service import shutdown_cloud_game_service

        shutdown_cloud_game_service()
        if self._event_listener is not None:
            self._event_listener.stop()

    # ── 生命周期 ──

    def request_stop_all(self) -> None:
        """请求停止当前运行中的任务与扩展（两者共享工作线程）。"""
        self.task_manager.request_stop()
        self.extension_runner.request_stop()

    def _start_from_hotkey(self) -> None:
        """按控制面板的启动模式运行任务；Save Only 模式不启动。"""
        if self.is_busy():
            return
        mode = self.cache.start_mode()
        if mode == "All":
            self.run_configs([])
            return
        if mode == "Save Only":
            logger.debug("Start hotkey ignored because the start mode is Save Only")
            return
        config_name = self.cache.current_config_name() or "Default"
        self.run_configs([config_name])

    def stop_running_work(self) -> None:
        """请求停止并等待共享工作线程结束。"""
        self.request_stop_all()
        self.task_manager.stop_thread()

    def is_busy(self) -> bool:
        return self.task_manager.is_thread_running()

    def restart(self) -> None:
        """进程内重启：停止工作和云会话，重载任务与扩展设置。"""
        self.stop_running_work()
        from SRACore.services.cloud_game_service import shutdown_cloud_game_service

        shutdown_cloud_game_service()
        from SRACore.task import task_registry
        from SRACore.util import reload_package

        task_registry.clear()
        reload_package("tasks")

        reload_extensions()
        self.extension_config_manager.refresh()
        self.extension_runner.apply_task_hooks()
        # 触发设置按 mtime 重新加载
        _ = self.settings.settings
        self._rebuild_event_listener()
        logger.info("Backend restarted.")

    def _rebuild_event_listener(self) -> None:
        """按最新设置重建全局快捷键监听器（用于后端重启后应用快捷键修改）。"""
        old_listener = self._event_listener
        if old_listener is not None:
            old_listener.stop()
        self._event_listener = self._create_event_listener()
        self.extension_runner.set_event_listener(self._event_listener)

    # ── 任务 ──

    def run_configs(self, config_names: list[str]) -> bool:
        """运行指定配置（空列表表示全部配置），已有任务运行时返回 False。"""
        if self.is_busy():
            return False
        return self.task_manager.run_in_thread(*config_names)

    def run_single(self, task: str, config_name: str | None = None) -> bool:
        if self.is_busy():
            return False
        return self.task_manager.run_task_in_thread(task, config_name)

    def task_status(self) -> dict[str, Any]:
        info = self.task_manager.info
        return {
            "session_id": info.session_id,
            "pid": info.pid,
            "mode": info.mode,
            "status": str(info.status),
            "configs": list(info.configs),
            "unit": info.unit,
            "error": info.error,
            "progress": [info.progress[0], info.progress[1]],
        }

    # ── 扩展 ──

    def extension_list(self) -> list[dict[str, Any]]:
        data = []
        for ext_id in extension_registry.get_ids():
            entry = extension_registry.get(ext_id)
            meta = extension_registry.get_meta(ext_id)
            data.append(
                {
                    "id": ext_id,
                    "name": meta.get("name") or entry.name,
                    "description": meta.get("description") or entry.description,
                    "extension_class": entry.extension_cls.__name__,
                    "config_class": entry.config_cls.__name__
                    if entry.config_cls
                    else "",
                    "executable": entry.executable,
                    "enabled": self._extension_enabled_state(ext_id),
                    "readme": self._extension_readme(ext_id),
                }
            )
        return data

    @staticmethod
    def _extension_readme(ext_id: str) -> str:
        """扩展目录下 README.md 的文本；不存在时返回空串。"""
        entry = extension_registry.get(ext_id)
        package_dir = entry.package_dir
        if package_dir is None:
            return ""
        for name in ("README.md", "readme.md"):
            path = package_dir / name
            try:
                if path.is_file():
                    return path.read_text(encoding="utf-8-sig")
            except OSError:
                continue
        return ""

    def _extension_enabled_state(self, ext_id: str) -> bool | None:
        """读取扩展配置中的 enabled 开关；配置模型没有该字段时返回 None。"""
        config = self.extension_config_manager.get(ext_id)
        return getattr(config, "enabled", None) if config is not None else None

    def extension_set_enabled(self, ext_id: str, enabled: bool) -> tuple[bool, str]:
        """切换扩展配置中的 enabled 开关（用于无执行逻辑扩展的启用/禁用）。"""
        if not extension_registry.has_id(ext_id):
            return False, Resources.extension_notFound(ext_id)
        config_cls = extension_registry.get_config_class(ext_id)
        config = self.extension_config_manager.get(ext_id)
        if (
            config_cls is None
            or config is None
            or "enabled" not in config_cls.model_fields
        ):
            return False, Resources.extension_enableNotSupported(ext_id)
        data = config.model_dump(by_alias=True)
        data[config_cls.model_fields["enabled"].alias or "enabled"] = enabled
        try:
            new_config = config_cls.model_validate(data, by_alias=True)
        except Exception as e:
            return False, Resources.extension_configInvalid(str(e))
        self.extension_config_manager.set(ext_id, new_config)
        self.extension_config_manager.save()
        return True, Resources.extension_configSaved(ext_id)

    def extension_schema(self, ext_id: str) -> dict[str, Any] | None:
        if not extension_registry.has_id(ext_id):
            return None
        return extension_registry.get_schema(ext_id)

    def extension_config_get(self, ext_id: str) -> dict[str, Any] | None:
        if not extension_registry.has_id(ext_id):
            return None
        config = self.extension_config_manager.get(ext_id)
        return config.model_dump(by_alias=True) if config is not None else None

    def extension_config_set(
        self, ext_id: str, data: dict[str, Any]
    ) -> tuple[bool, str]:
        if not extension_registry.has_id(ext_id):
            return False, Resources.extension_notFound(ext_id)
        config_cls = extension_registry.get_config_class(ext_id)
        if config_cls is None:
            return False, Resources.extension_noConfig(ext_id)
        try:
            config = config_cls.model_validate(data, by_alias=True)
        except Exception as e:
            return False, Resources.extension_configInvalid(str(e))
        self.extension_config_manager.set(ext_id, config)
        self.extension_config_manager.save()
        return True, Resources.extension_configSaved(ext_id)

    def extension_run(
        self, ext_id: str, config_name: str | None = None
    ) -> tuple[bool, str]:
        if not extension_registry.has_id(ext_id):
            return False, Resources.extension_notFoundHint(ext_id)
        if not extension_registry.is_executable(ext_id):
            return False, Resources.extension_notExecutable(ext_id)
        if config_name:
            self.extension_config_manager.load(config_name)
        if extension_registry.is_background(ext_id):
            ok = self.extension_runner.start_extension(ext_id)
            return ok, (
                Resources.extension_backgroundStarted(ext_id)
                if ok
                else Resources.extension_backgroundStartFailed(ext_id)
            )
        ok = self.extension_runner.run_in_thread(ext_id)
        return ok, (
            Resources.extension_started(ext_id)
            if ok
            else Resources.extension_startFailed(ext_id)
        )

    def extension_stop(self, ext_id: str) -> tuple[bool, str]:
        if not extension_registry.has_id(ext_id):
            return False, Resources.extension_notFound(ext_id)
        if extension_registry.is_background(ext_id):
            stopped = self.extension_runner.stop_extension(ext_id)
            return True, (
                Resources.extension_backgroundStopped(ext_id)
                if stopped
                else Resources.extension_backgroundNotRunning(ext_id)
            )
        info = self.extension_runner.info
        if not self.extension_runner.is_thread_running():
            return False, Resources.extension_notRunning(ext_id)
        if info.unit and info.unit != ext_id:
            return False, Resources.extension_otherRunning(info.unit, ext_id)
        self.extension_runner.stop_thread()
        return True, Resources.extension_stopped(ext_id)

    def extension_reload(self) -> tuple[bool, str]:
        if self.extension_runner.is_thread_running():
            return False, Resources.extension_reloadBusy
        active_background = [
            ext_id
            for ext_id in self.extension_runner.extensions
            if extension_registry.is_background(ext_id)
        ]
        for ext_id in active_background:
            self.extension_runner.stop_extension(ext_id)

        before, after = reload_extensions()
        self.extension_config_manager.refresh()
        self.extension_runner.apply_task_hooks()

        restarted = []
        for ext_id in active_background:
            if extension_registry.has_id(
                ext_id
            ) and self.extension_runner.start_extension(ext_id):
                restarted.append(ext_id)

        if not after:
            return False, Resources.extension_reloadEmpty
        added = sorted(after - before)
        removed = sorted(before - after)
        message = Resources.extension_reloaded(len(after), len(sorted(before & after)))
        if added:
            message += Resources.extension_reloadAdded(", ".join(added))
        if removed:
            message += Resources.extension_reloadRemoved(", ".join(removed))
        if restarted:
            message += Resources.extension_reloadRestarted(", ".join(restarted))
        return True, message

    # ── 扩展市场 ──

    def extension_market_search(
        self, keyword: str, refresh: bool = False
    ) -> tuple[bool, str, list[dict[str, Any]]]:
        """搜索扩展索引，并附带已安装版本信息。"""
        try:
            index = market.fetch_index(refresh=refresh)
        except market.MarketError as error:
            return False, str(error), []
        items = market.search(
            index, keyword, Resources.lang, installed=market.read_installed()
        )
        if not items:
            return True, Resources.extension_searchEmpty, []
        return True, Resources.extension_searchTitle(len(items)), items

    def extension_market_update_index(self) -> tuple[bool, str, dict[str, Any] | None]:
        """强制刷新扩展索引缓存。"""
        try:
            index = market.fetch_index(refresh=True, fallback=False)
        except market.MarketError as error:
            return False, str(error), None
        count = len(index.get("extensions") or {})
        data = {
            "extensions": count,
            "generated_at": index.get("generated_at"),
        }
        return True, Resources.extension_updateIndexDone(count), data

    def extension_market_install(
        self,
        identifier: str,
        version: str | None = None,
        refresh: bool = False,
        proxy: str | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """从索引安装指定扩展，失败时回滚到安装前状态。"""
        try:
            index = market.fetch_index(refresh=refresh)
        except market.MarketError as error:
            return False, str(error), None
        return self._extension_install_from_index(
            index, identifier, version, proxy=proxy
        )

    def extension_market_uninstall(
        self, name: str
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """卸载已安装的扩展，`name` 可以是安装标识或扩展运行 id。"""
        installed = market.read_installed()
        identifier = name if name in installed else None
        if identifier is None:
            return False, Resources.extension_marketNotInstalled(name), None

        ok, message = self._extension_market_prepare(identifier)
        if not ok:
            return False, message, None
        try:
            market.remove_installed(identifier)
        except OSError as error:
            return (
                False,
                Resources.extension_uninstallFailed(identifier, str(error)),
                None,
            )

        self.extension_reload()
        return (
            True,
            Resources.extension_uninstallDone(identifier),
            {"identifier": identifier},
        )

    def extension_market_updates(
        self, refresh: bool = False
    ) -> tuple[bool, str, list[dict[str, Any]]]:
        """列出已安装且存在可用更新的扩展。"""
        try:
            index = market.fetch_index(refresh=refresh)
        except market.MarketError as error:
            return False, str(error), []
        updates = market.find_updates(index, language=Resources.lang)
        if not updates:
            return True, Resources.extension_upgradableEmpty, []
        return True, Resources.extension_upgradableTitle(len(updates)), updates

    def extension_market_update(
        self,
        name: str | None = None,
        all_: bool = False,
        refresh: bool = False,
        proxy: str | None = None,
    ) -> tuple[bool, str, list[dict[str, Any]]]:
        """更新指定扩展或全部可更新扩展。"""
        try:
            index = market.fetch_index(refresh=refresh)
        except market.MarketError as error:
            return False, str(error), []

        updates = market.find_updates(index, language=Resources.lang)
        if not all_:
            if not name:
                return False, Resources.extension_updateNeedTarget, []
            matched = [item for item in updates if item["identifier"] == name]
            if not matched:
                installed = market.read_installed()
                if name not in installed:
                    return False, Resources.extension_marketNotInstalled(name), []
            updates = matched
        if not updates:
            return True, Resources.extension_updateNone, []

        succeeded: list[dict[str, Any]] = []
        failures: list[str] = []
        for item in updates:
            ok, message, data = self._extension_install_from_index(
                index, item["identifier"], item["latest"], proxy=proxy
            )
            if ok and data is not None:
                succeeded.append(data)
            else:
                failures.append(message)

        if failures:
            return False, "\n".join(failures), succeeded
        return True, Resources.extension_updateDone(len(succeeded)), succeeded

    def _extension_market_prepare(self, identifier: str | None) -> tuple[bool, str]:
        """安装/卸载前停止目标扩展；其他任务或扩展在运行时拒绝操作。

        安装/卸载后不会自动重启目标扩展：无论成功还是失败都保持停止状态，
        由用户按需重新启用，避免失败路径与成功路径行为不一致。
        """
        if self.task_manager.info.status is RunStatus.RUNNING:
            return False, Resources.extension_marketBusy

        runner = self.extension_runner
        if runner.info.status is RunStatus.RUNNING:
            if identifier and runner.info.unit == identifier:
                runner.stop_thread()
            else:
                return False, Resources.extension_marketBusy

        if identifier and identifier in runner.extensions:
            runner.stop_extension(identifier)
        return True, ""

    def _extension_install_from_index(
        self,
        index: dict[str, Any],
        identifier: str,
        version: str | None,
        proxy: str | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        try:
            resolved = market.resolve(index, identifier, version)
        except market.MarketError as error:
            return False, str(error), None

        installed = market.read_installed()
        previous = installed.get(identifier)

        ok, message = self._extension_market_prepare(identifier if previous else None)
        if not ok:
            return False, message, None

        try:
            package = market.install_package(resolved, proxy=proxy)
        except market.MarketError as error:
            return (
                False,
                Resources.extension_installFailed(identifier, str(error)),
                None,
            )

        ok, _ = self.extension_reload()
        if not ok or not extension_registry.has_id(package.identifier):
            market.rollback_install(package)
            self.extension_reload()
            return False, Resources.extension_marketRollback, None

        market.finalize_install(package)

        data = {
            "identifier": package.identifier,
            "version": package.version,
            "replaced": package.replaced,
        }
        return True, Resources.extension_installDone(identifier, package.version), data

    # ── Operator ──

    def create_operator(self) -> IOperator:
        """创建 Operator 实例。

        仅用于服务端截图与外部手动调用，不注入 ``task_manager.stop_event``：
        截图本身不检查停止标志，而外部调用若被任务停止标志影响，
        ``task stop`` 之后按键/点击会一直抛 ``ThreadStoppedError``。
        任务与扩展各自通过 ``OperatorFactory`` 注入自己的停止事件。
        """
        return OperatorFactory.for_settings(self.settings.settings)

    def operator_list(self) -> list[str]:
        return sorted(
            name
            for name, _ in inspect.getmembers(IOperator, predicate=inspect.isfunction)
            if not name.startswith("_") and name not in _OP_EXCLUDE
        )

    def operator_help(self, method: str) -> dict[str, Any] | None:
        fn = getattr(IOperator, method, None)
        if fn is None or not callable(fn):
            return None
        sig = inspect.signature(fn)
        params = []
        for name, param in sig.parameters.items():
            if name == "self":
                continue
            info: dict[str, Any] = {"name": name}
            if param.default is not inspect.Parameter.empty:
                info["default"] = param.default
            if param.annotation is not inspect.Parameter.empty:
                info["type"] = str(param.annotation)
            params.append(info)
        doc = (fn.__doc__ or "").strip()
        summary = doc.split("\n")[0] if doc else ""
        return {"method": method, "summary": summary, "parameters": params, "doc": doc}

    def operator_call(self, method: str, params: Any) -> tuple[bool, str, Any]:
        """调用 Operator 方法，返回 (success, message, data)。"""
        try:
            operator = self.create_operator()
        except Exception as e:
            return False, Resources.operator_initFailed(str(e)), None

        fn = getattr(operator, method, None)
        if fn is None or not callable(fn):
            return (
                False,
                Resources.operator_methodNotFound(
                    method, ", ".join(self.operator_list())
                ),
                None,
            )

        if not isinstance(params, dict):
            params = {}
        try:
            sig = inspect.signature(fn)
            bound = sig.bind(**params)
            bound.apply_defaults()
            result = fn(*bound.args, **bound.kwargs)
        except FileNotFoundError as e:
            return False, Resources.operator_fileNotFound(str(e)), None
        except KeyError as e:
            return False, Resources.operator_missingParam(str(e)), None
        except TypeError as e:
            return False, Resources.operator_typeError(str(e)), None
        except Exception as e:
            return False, Resources.operator_executionFailed(str(e)), None

        return (
            True,
            Resources.operator_callSucceeded(method),
            self._serialize_operator_result(result, params),
        )

    @staticmethod
    def _serialize_operator_result(result: Any, params: dict[str, Any]) -> Any:
        from PIL.Image import Image as PILImage

        from SRACore.operators.model import Box

        if isinstance(result, PILImage):
            return {
                "path": params.get("save_path"),
                "width": result.width,
                "height": result.height,
            }
        # CLI 与 HTTP 两端都直接用 json.dumps（无 dataclass 编码器），
        # 因此 Box 及其列表必须在这里转成普通字典，否则输出会抛 TypeError。
        if isinstance(result, Box):
            return {
                "left": result.left,
                "top": result.top,
                "width": result.width,
                "height": result.height,
                "center": list(result.center),
                "source": result.source,
            }
        if (
            isinstance(result, list)
            and result
            and all(isinstance(item, Box) for item in result)
        ):
            return [AppContext._serialize_operator_result(item, {}) for item in result]
        return result
