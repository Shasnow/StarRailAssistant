"""把 ``CloudGame.run`` 的 asyncio 生命周期封装给同步 SRA 操作器使用。"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from loguru import logger
from PIL import Image


# 30 秒停帧检测 + 三次 20 秒连接 + 1/2/4 秒退避，留少量调度余量。
RECOVERY_TIMEOUT = 100.0
_FIRST_FRAME_TIMEOUT = 20.0
_RECONNECT_DELAYS = (1.0, 2.0, 4.0)


class _LoguruHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        logger.opt(exception=record.exc_info, depth=6).log(level, record.getMessage())


def _install_cloud_game_logging() -> None:
    cloud_logger = logging.getLogger("cloud_game")
    if not any(
        getattr(handler, "_cloud_game_loguru", False)
        for handler in cloud_logger.handlers
    ):
        cloud_logger.handlers.clear()
        handler = _LoguruHandler()
        handler._cloud_game_loguru = True
        cloud_logger.addHandler(handler)
    cloud_logger.propagate = False
    cloud_logger.setLevel(logging.DEBUG)


_install_cloud_game_logging()


class CloudGameLike(Protocol):
    game_session: Any
    last_session: Any
    config: Any

    def run(
        self, *, dispatch: bool = True, connect: bool = True, stop_event: Any = None
    ) -> Any: ...

    async def connect(
        self, *, finish_result: Any = None, stop_event: Any = None
    ) -> None: ...

    def send_input(self, action: dict[str, Any]) -> bool: ...

    async def capture_video_frame(
        self, timeout: float | None = 5.0
    ) -> tuple[Any, int] | None: ...


def _flag(value: Any) -> bool:
    try:
        return bool(value() if callable(value) else value)
    except Exception:
        return False


def _input_channel_ready(session: Any) -> bool:
    gcc = getattr(session, "has_game_control_channel", None)
    rtc = getattr(session, "has_rtc_channel", None)
    if gcc is None and rtc is None:
        # 测试或旧版会话对象没有通道字段时，不额外阻止输入。
        return True
    return _flag(gcc) or _flag(rtc)


class CloudGameRuntime:
    """在守护线程的事件循环中运行一个 ``CloudGame`` 实例。

    输入与截图均在会话事件循环内核对当前连接，恢复期间不使用旧通道或旧帧。
    """

    def __init__(
        self,
        game: CloudGameLike,
        *,
        dispatch: bool = True,
        connect: bool = True,
        queue_type: str | None = None,
        auto_claim: bool = True,
        on_error: Callable[[BaseException], None] | None = None,
        debug_dir: str | Path | None = None,
        debug_interval: float = 2.0,
        log: Callable[[str], None] | None = None,
        thread_name: str = "sra-cloud-direct",
    ) -> None:
        if game is None:
            raise ValueError("game is required")
        if queue_type not in (None, "", "coin"):
            raise ValueError("queue_type must be '', 'coin' or None")
        self.game = game
        self.dispatch = bool(dispatch)
        self.connect = bool(connect)
        self.auto_claim = bool(auto_claim)
        if queue_type is not None:
            self.game.config = replace(self.game.config, queue_type=queue_type)
            reset = getattr(self.game, "_reset_dispatcher", None)
            if callable(reset):
                reset()
        self.queue_type = (
            queue_type
            if queue_type is not None
            else getattr(getattr(game, "config", None), "queue_type", "")
        )
        self._on_error = on_error
        self._thread_name = thread_name
        self._log = log
        self._debug_dir = Path(debug_dir) if debug_dir is not None else None
        self.debug_interval = max(0.2, float(debug_interval))
        self._debug_stop = threading.Event()
        self._debug_thread: threading.Thread | None = None
        self._debug_count = 0
        self._claim_attempted = False

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._closing = threading.Event()
        self._connected = threading.Event()
        self._active_session: Any = None
        self._held_inputs: dict[tuple[str, Any], dict[str, Any]] = {}
        self._loop_ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[Any] | None = None
        self._close_error: BaseException | None = None
        self._error: BaseException | None = None

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @property
    def ready(self) -> bool:
        """控制通道和视频首帧均已就绪，任务才可开始截图与输入。"""
        if not self.running or self._closing.is_set() or not self._connected.is_set():
            return False
        session = getattr(self.game, "game_session", None)
        if (
            session is None
            or session is not self._active_session
            or _flag(getattr(session, "stopping", False))
            or _flag(getattr(session, "stopped", False))
        ):
            return False
        return _flag(getattr(session, "video_ready", False)) and _input_channel_ready(
            session
        )

    @property
    def close_error(self) -> BaseException | None:
        return self._close_error

    @property
    def error(self) -> BaseException | None:
        return self._error

    def start(self) -> None:
        """启动运行时；已经运行时是幂等的。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if self.dispatch and getattr(self.game, "game_session", None) is not None:
                # 已经单独跑过 dispatch 的会话不应再启动第二条 run 流程。
                raise RuntimeError(
                    "CloudGame already has a game_session; use a fresh CloudGame for runtime.start()"
                )
            self._stop_event.clear()
            self._closing.clear()
            self._connected.clear()
            self._active_session = None
            self._held_inputs.clear()
            self._loop_ready.clear()
            self._debug_stop.clear()
            self._debug_count = 0
            self._error = None
            self._close_error = None
            self._loop = None
            self._task = None
            thread = threading.Thread(
                target=self._run_loop,
                name=self._thread_name,
                daemon=True,
            )
            self._thread = thread
            thread.start()
            self._start_debug_snapshots()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._loop_ready.set()
        try:
            task = loop.create_task(self._run_game())
            self._task = task
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        except BaseException as exc:  # noqa: BLE001 - 上报任意运行时失败给同步调用者
            self._error = exc
            if self._on_error is not None:
                try:
                    self._on_error(exc)
                except Exception:
                    pass
        finally:
            self._connected.clear()
            self._active_session = None
            try:
                # run() 可能早于跨线程 stop() 的完成回调返回。先回收剩余任务。
                pending = asyncio.all_tasks(loop)
                for pending_task in pending:
                    pending_task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            finally:
                asyncio.set_event_loop(None)
                self._loop = None
                self._task = None
                loop.close()

    async def _run_game(self) -> Any:
        async def run_once() -> Any:
            return await self.game.run(
                dispatch=self.dispatch,
                connect=False,
                stop_event=self._stop_event,
            )

        try:
            finish = await run_once()
        except Exception as exc:
            if not self._should_try_claim(exc):
                raise
            self._claim_attempted = True
            logger.info("可用时长不足，尝试确认一次600分钟版本福利通知。")
            try:
                has_free_time = await asyncio.to_thread(
                    self.game.dispatcher.claim_version_reward, self._stop_event
                )
            except Exception as claim_exc:
                if self._stop_event.is_set():
                    raise RuntimeError("dispatch stopped") from None
                raise RuntimeError(
                    "确认600分钟福利通知或查询时长失败，已停止确认及调度重试。请检查官方页面的免费时长。"
                ) from claim_exc
            if self._stop_event.is_set():
                raise RuntimeError("dispatch stopped")
            if not has_free_time:
                raise RuntimeError(
                    "确认版本福利后仍无可用免费时长（retcode=-110003），已停止调度重试。请检查官方页面。"
                ) from exc
            logger.info("免费时长已可用，重试一次云游戏调度。")
            reset = getattr(self.game, "_reset_dispatcher", None)
            if callable(reset):
                reset()
            finish = await run_once()
        if not self.connect or self._stop_event.is_set() or self._closing.is_set():
            return finish
        if finish is None:
            finish = getattr(
                getattr(self.game, "state", None), "latest_finish_result", None
            )
        for attempt in range(len(_RECONNECT_DELAYS) + 1):
            try:
                await self._connect_once(finish)
                return finish
            except Exception as exc:
                session = getattr(self.game, "last_session", None)
                if self._stop_event.is_set() or self._closing.is_set():
                    return finish
                if session is not None and _flag(
                    getattr(session, "stop_acknowledged", False)
                ):
                    raise ConnectionError(
                        "云游戏服务已结束本次会话；请检查时长或账户状态后手动连接。"
                    ) from None
                if session is not None and _flag(
                    getattr(session, "_stop_requested", False)
                ):
                    return finish
                if not isinstance(exc, (ConnectionError, OSError, TimeoutError)):
                    raise
                if attempt == len(_RECONNECT_DELAYS):
                    raise ConnectionError(
                        "云游戏自动重连 3 次后仍未恢复，已停止任务。"
                    ) from exc
                logger.warning(
                    "云游戏传输中断，{} 秒后第 {} 次重连原会话。",
                    _RECONNECT_DELAYS[attempt],
                    attempt + 1,
                )
                deadline = time.monotonic() + _RECONNECT_DELAYS[attempt]
                while time.monotonic() < deadline:
                    if self._stop_event.is_set() or self._closing.is_set():
                        return finish
                    await asyncio.sleep(
                        min(0.05, max(0.0, deadline - time.monotonic()))
                    )
        return finish

    async def _connect_once(self, finish: Any) -> None:
        self.game.last_session = None
        connection = asyncio.create_task(
            self.game.connect(finish_result=finish, stop_event=self._stop_event)
        )
        deadline = time.monotonic() + _FIRST_FRAME_TIMEOUT
        try:
            while not connection.done():
                if self._stop_event.is_set():
                    return
                session = getattr(self.game, "game_session", None)
                if self._closing.is_set():
                    await connection
                    return
                if (
                    session is not None
                    and not _flag(getattr(session, "stopping", False))
                    and _flag(getattr(session, "video_ready", False))
                    and _input_channel_ready(session)
                ):
                    # 云端实例复用，断线前未送达的松键必须先于新输入补发，不能重放按下。
                    for release in self._held_inputs.values():
                        if not self.game.send_input(release):
                            raise ConnectionError("云游戏恢复时输入通道不可用")
                    self._active_session = session
                    self._connected.set()
                    logger.info("云游戏视频与输入通道已就绪。")
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "云游戏连接 20 秒内未收到新视频帧或输入通道未就绪"
                    )
                await asyncio.sleep(0.05)
            while not connection.done():
                if self._stop_event.is_set():
                    return
                session = self._active_session
                if (
                    session is not None
                    and not self._closing.is_set()
                    and not _flag(getattr(session, "stopping", False))
                    and not _input_channel_ready(session)
                ):
                    raise ConnectionError("云游戏输入传输通道已中断")
                await asyncio.sleep(0.05)
            await connection
            session = getattr(self.game, "last_session", None)
            if (
                self._stop_event.is_set()
                or self._closing.is_set()
                or (
                    session is not None
                    and _flag(getattr(session, "_stop_requested", False))
                )
                or getattr(session, "_ws_close_reason", None) == "max_seconds"
            ):
                return
            raise ConnectionError("云游戏视频或传输连接已中断")
        finally:
            self._connected.clear()
            self._active_session = None
            if not connection.done():
                connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)

    def _should_try_claim(self, exc: BaseException) -> bool:
        if not self.auto_claim or self._stop_event.is_set() or self._claim_attempted:
            return False
        if re.search(r"retcode=-110003\b", str(exc)) is None:
            return False
        state = getattr(self.game, "state", None)
        if (
            state is not None
            and getattr(state, "latest_finish_result", None) is not None
        ):
            return False
        dispatcher = getattr(self.game, "dispatcher", None)
        if dispatcher is not None and getattr(
            dispatcher, "allocation_uncertain", False
        ):
            return False
        return True

    def _call_sync(self, func: Callable[[], Any]) -> Any:
        loop = self._loop
        if loop is not None and loop.is_running():

            async def runner() -> Any:
                return await asyncio.to_thread(func)

            return asyncio.run_coroutine_threadsafe(runner(), loop).result(timeout=90.0)
        return func()

    def wallet_info(self) -> dict[str, Any]:
        """查询当前账号的星云币、免费时长和畅玩卡剩余时间。"""
        getter = getattr(self.game, "get_wallet_info", None)
        if not callable(getter):
            raise RuntimeError("CloudGame does not provide get_wallet_info()")
        return self._call_sync(getter)

    def send_input(self, action: dict[str, Any]) -> bool:
        session = self._active_session
        loop = self._loop
        if not self.ready or loop is None or not loop.is_running():
            return False

        def send() -> bool:
            if not self.ready or session is not self.game.game_session:
                return False
            if not self.game.send_input(action):
                return False
            kind = action.get("type")
            # 入队的松键也可能随旧传输丢失；每次恢复均补发本轮使用过的按键/鼠标松开。
            if kind == "key_down":
                key = ("key", action.get("key_code"))
                self._held_inputs[key] = {**action, "type": "key_up"}
            elif kind == "down":
                key = ("mouse", action.get("button", "left"))
                self._held_inputs[key] = {**action, "type": "up"}
            return True

        if threading.current_thread() is self._thread:
            return send()

        async def runner() -> bool:
            return send()

        coro = runner()
        try:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return False
        try:
            return bool(future.result(timeout=1.0))
        except Exception:
            future.cancel()
            return False

    def capture_frame(
        self, timeout: float = 5.0, *, stop_event: Any = None
    ) -> Image.Image | None:
        """同步获取新帧；跨重连等待仍共用显式 ``timeout`` 的总 deadline。"""
        loop = self._loop
        if not self.running or timeout <= 0 or loop is None or not loop.is_running():
            return None
        deadline = time.monotonic() + float(timeout)

        async def capture() -> Image.Image | None:
            while time.monotonic() < deadline:
                if (
                    self._stop_event.is_set()
                    or self._closing.is_set()
                    or (stop_event is not None and stop_event.is_set())
                ):
                    return None
                if not self.ready:
                    await asyncio.sleep(
                        min(0.05, max(0.0, deadline - time.monotonic()))
                    )
                    continue
                session = self._active_session
                result = await self.game.capture_video_frame(
                    timeout=min(0.2, max(0.0, deadline - time.monotonic()))
                )
                if (
                    result is not None
                    and self.ready
                    and session is self._active_session
                    and session is self.game.game_session
                    and isinstance(result[0], Image.Image)
                ):
                    return result[0]
            return None

        coro = capture()
        try:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return None
        try:
            return future.result(timeout=max(0.0, deadline - time.monotonic()))
        except (Exception, asyncio.CancelledError):
            future.cancel()
            return None

    def close(self, timeout: float = 10.0) -> None:
        """通过 GameSession.stop 发送 StopGame 并等待确认，再退出后台线程。"""
        with self._lock:
            self._close(timeout)

    def _close(self, timeout: float) -> None:
        self._closing.set()
        self._connected.clear()
        self._stop_debug_snapshots()
        thread = self._thread
        if thread is None or not thread.is_alive():
            return
        timeout = max(0.1, float(timeout))
        deadline = time.monotonic() + timeout
        loop = self._loop
        session = getattr(self.game, "game_session", None)
        if (
            session is not None
            and loop is not None
            and loop.is_running()
            and not self._stop_event.is_set()
        ):
            stop_timeout = max(0.1, deadline - time.monotonic() - 0.2)
            stop_coro = session.stop(timeout=stop_timeout)
            try:
                future = asyncio.run_coroutine_threadsafe(stop_coro, loop)
            except RuntimeError as exc:
                stop_coro.close()
                self._close_error = exc
            else:
                # run_until_complete 只等待主任务；退出时可能来不及把 stop 的结果
                # 转交给 concurrent.futures.Future。不能在已退出的线程上等满超时。
                while (
                    thread.is_alive()
                    and not future.done()
                    and not _flag(getattr(session, "stop_acknowledged", False))
                ):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    thread.join(min(0.05, remaining))
                if _flag(getattr(session, "stop_acknowledged", False)):
                    deadline = min(deadline, time.monotonic() + 1.5)
                elif future.done() and not future.cancelled():
                    self._close_error = future.exception()
                    if self._close_error is None and not _flag(
                        getattr(session, "stop_acknowledged", True)
                    ):
                        self._close_error = ConnectionError(
                            "Session ended without StopGameRsp"
                        )
                elif thread.is_alive():
                    self._close_error = TimeoutError(
                        "StopGameRsp not received before timeout"
                    )
                else:
                    self._close_error = ConnectionError(
                        "Session ended without StopGameRsp"
                    )
        self._stop_event.set()
        if thread.is_alive():
            thread.join(max(0.0, deadline - time.monotonic()))
        if thread.is_alive() and loop is not None:
            task = self._task
            if task is not None:
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass
            thread.join(0.5)

    def _start_debug_snapshots(self) -> None:
        """按 ``debug_interval`` 周期把云视频帧导出为 PNG，便于事后排查任务失败。"""
        if self._debug_dir is None:
            return
        if self._debug_thread is not None and self._debug_thread.is_alive():
            return
        self._debug_dir.mkdir(parents=True, exist_ok=True)
        thread = threading.Thread(
            target=self._debug_snapshot_loop,
            name=f"{self._thread_name}-debug",
            daemon=True,
        )
        self._debug_thread = thread
        thread.start()
        emit = self._log or logger.info
        emit(
            f"[云直连] 调试截图已启用：每 {self.debug_interval:g}s 导出一张到 {self._debug_dir}"
        )

    def _stop_debug_snapshots(self) -> None:
        self._debug_stop.set()
        thread = self._debug_thread
        self._debug_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

    def _debug_snapshot_loop(self) -> None:
        directory = self._debug_dir
        if directory is None:
            return
        while not self._debug_stop.is_set():
            started = time.monotonic()
            frame = self.capture_frame(timeout=5.0)
            if frame is not None and not self._debug_stop.is_set():
                self._debug_count += 1
                stamp = time.strftime("%H%M%S", time.localtime())
                path = directory / f"{self._debug_count:05d}_{stamp}.png"
                try:
                    frame.save(path)
                    logger.debug(f"调试截图：{path.name}")
                except Exception:
                    logger.warning(f"保存调试截图失败：{path}", exc_info=True)
            remaining = self.debug_interval - (time.monotonic() - started)
            if remaining > 0:
                self._debug_stop.wait(remaining)
