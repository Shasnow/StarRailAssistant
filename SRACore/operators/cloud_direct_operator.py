from __future__ import annotations

import threading
from typing import Any

from loguru import logger

from SRACore.cloudgame.accounts import CloudAccountError
from SRACore.cloudgame.operator import CloudDirectOperator as _CloudDirectOperatorCore
from SRACore.operators.ioperator import IOperator
from SRACore.operators.model import WindowContext
from SRACore.services.cloud_game_service import CloudGameService
from SRACore.util.errors import ThreadStoppedError


class CloudDirectOperator(_CloudDirectOperatorCore, IOperator):
    """把 SRA IOperator 输入映射到当前 CloudGameService 会话。"""

    type = "CloudDirect"

    def __init__(
        self,
        ocr_engine: Any,
        settings: Any,
        service: CloudGameService,
        *,
        stop_event: threading.Event | None = None,
        window_context: WindowContext | None = None,
    ) -> None:
        IOperator.__init__(self, ocr_engine, settings, stop_event, window_context)
        self.service = service
        _CloudDirectOperatorCore.__init__(
            self,
            service.input_runtime,
            window_context=self.window_context,
            stop_event=stop_event,
            stop_error_factory=lambda message: ThreadStoppedError(
                "云直连操作中断", message
            ),
        )
        self.type = "CloudDirect"

    def launch(self, channel: int, path: str) -> bool:
        del channel, path
        return self.service.ensure_connected(stop_event=self.stop_event)

    def login(
        self, account: str, password: str, relogin: bool = False, account_tag: str = ""
    ) -> int:
        del account, password, account_tag
        try:
            return (
                1
                if self.service.ensure_connected(
                    force_password=relogin, stop_event=self.stop_event
                )
                else -1
            )
        except CloudAccountError as error:
            logger.error("云直连登录失败：{}", error)
            return -1

    def qrcode_login(
        self, timeout: float = 180.0, relogin: bool = False, account_tag: str = ""
    ) -> int:
        del timeout, account_tag
        return self.login("", "", relogin=relogin)

    def kill(self) -> None:
        self.service.disconnect()

    def dispose(self) -> None:
        # Operator 会随任务销毁，但实时预览继续共用当前云会话。
        return None

    @staticmethod
    def _stop_error(message: str) -> BaseException:
        return ThreadStoppedError("云直连操作中断", message)
