"""Cloud game account, authentication and one-use captcha routes."""

from __future__ import annotations

import asyncio
from typing import Any

from litestar import Request, delete, get, post, put
from litestar.params import FromPath, JSONBody
from litestar.response import Response

from SRACore.cloudgame.accounts import CloudAccountError
from SRACore.services.cloud_game_service import get_cloud_game_service
from SRACore.util.const import QrcodeLoginImage

from SRAServer.controllers._responses import core_of, json_response
from SRAServer.schemas.envelope import R


def _write_blocked(request: Request) -> Response | None:
    if core_of(request).config.visitor_mode:
        return json_response(R(False, "Cloud account changes are disabled"), 403)
    return None


def _disconnect_account_session(service: Any, account_id: str) -> None:
    status = service.status()
    login = status.get("login") or {}
    if status.get("account_id") == account_id or (
        login.get("account_id") == account_id
        and login.get("state") not in {"failed", "cancelled"}
    ):
        service.disconnect()


def _disconnect_for_account_switch(service: Any, account_id: str) -> None:
    status = service.status()
    login = status.get("login") or {}
    active_id = status.get("account_id")
    attempt_id = login.get("account_id")
    attempt_active = bool(login) and login.get("state") not in {
        "failed",
        "cancelled",
        "connected",
    }
    if (active_id is not None and active_id != account_id) or (
        attempt_active and attempt_id != account_id
    ):
        service.disconnect()


@get("/api/cloudgame/accounts", summary="列出云游戏账户")
async def list_cloudgame_accounts(request: Request) -> Response:
    if core_of(request).config.visitor_mode:
        return json_response(
            R(True, "Cloud accounts", {"accounts": [], "selected_id": None})
        )
    store = get_cloud_game_service().store
    try:
        accounts = await asyncio.to_thread(store.list)
        selected_id = await asyncio.to_thread(store.selected_id)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 500)
    return json_response(
        R(True, "Cloud accounts", {"accounts": accounts, "selected_id": selected_id})
    )


@post("/api/cloudgame/accounts", summary="创建云游戏账户")
async def create_cloudgame_account(
    request: Request, data: JSONBody[dict[str, Any]]
) -> Response:
    if response := _write_blocked(request):
        return response
    name = data.get("name")
    if not isinstance(name, str):
        return json_response(R(False, "Account name is required"), 400)
    try:
        account = await asyncio.to_thread(get_cloud_game_service().store.create, name)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud account created", account))


@put("/api/cloudgame/accounts/{account_id:str}", summary="重命名云游戏账户")
async def rename_cloudgame_account(
    request: Request, account_id: FromPath[str], data: JSONBody[dict[str, Any]]
) -> Response:
    if response := _write_blocked(request):
        return response
    name = data.get("name")
    if not isinstance(name, str):
        return json_response(R(False, "Account name is required"), 400)
    try:
        account = await asyncio.to_thread(
            get_cloud_game_service().store.rename, account_id, name
        )
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud account renamed", account))


@put("/api/cloudgame/accounts/{account_id:str}/profile", summary="设置云星币排队偏好")
async def update_cloudgame_profile(
    request: Request, account_id: FromPath[str], data: JSONBody[dict[str, Any]]
) -> Response:
    if response := _write_blocked(request):
        return response
    enabled = data.get("prefer_coin_queue")
    if not isinstance(enabled, bool):
        return json_response(R(False, "prefer_coin_queue must be boolean"), 400)
    try:
        account = await asyncio.to_thread(
            get_cloud_game_service().store.set_coin_queue, account_id, enabled
        )
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud account updated", account))


@post("/api/cloudgame/accounts/{account_id:str}/select", summary="选择云游戏账户")
async def select_cloudgame_account(
    request: Request, account_id: FromPath[str]
) -> Response:
    if response := _write_blocked(request):
        return response
    service = get_cloud_game_service()
    try:
        # 先校验目标账户，避免无效目标导致当前连接被提前断开。
        await asyncio.to_thread(service.store.get, account_id)
        await asyncio.to_thread(_disconnect_for_account_switch, service, account_id)
        await asyncio.to_thread(service.store.select, account_id)
        accounts = await asyncio.to_thread(service.store.list)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud account selected", accounts))


@post(
    "/api/cloudgame/accounts/{account_id:str}/fingerprint/reset", summary="重置设备指纹"
)
async def reset_cloudgame_fingerprint(
    request: Request, account_id: FromPath[str]
) -> Response:
    if response := _write_blocked(request):
        return response
    service = get_cloud_game_service()
    try:
        await asyncio.to_thread(_disconnect_account_session, service, account_id)
        account = await asyncio.to_thread(service.store.reset_fingerprint, account_id)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud device fingerprint reset", account))


@delete(
    "/api/cloudgame/accounts/{account_id:str}",
    status_code=200,
    summary="删除云游戏账户",
)
async def delete_cloudgame_account(
    request: Request, account_id: FromPath[str]
) -> Response:
    if response := _write_blocked(request):
        return response
    service = get_cloud_game_service()
    try:
        await asyncio.to_thread(_disconnect_account_session, service, account_id)
        await asyncio.to_thread(service.store.delete, account_id)
        accounts = await asyncio.to_thread(service.store.list)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud account deleted", accounts))


@get("/api/cloudgame/status", summary="获取云游戏连接状态")
async def get_cloudgame_status(request: Request) -> Response:
    if core_of(request).config.visitor_mode:
        return json_response(
            R(
                True,
                "Cloud game status",
                {
                    "account_id": None,
                    "connected": False,
                    "running": False,
                    "login": None,
                },
            )
        )
    return json_response(
        R(True, "Cloud game status", get_cloud_game_service().status())
    )


@get("/api/cloudgame/wallet", summary="查询云游戏钱包")
async def get_cloudgame_wallet(request: Request) -> Response:
    if core_of(request).config.visitor_mode:
        return json_response(R(False, "Cloud wallet is unavailable", None), 403)
    try:
        wallet = await asyncio.to_thread(get_cloud_game_service().wallet_info)
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 409)
    return json_response(R(True, "Cloud wallet", wallet))


@post("/api/cloudgame/login", summary="开始云账户登录")
async def begin_cloudgame_login(
    request: Request, data: JSONBody[dict[str, Any]]
) -> Response:
    if response := _write_blocked(request):
        return response
    force_password = data.get("force_password", False)
    replace_existing = data.get("replace_existing", False)
    if type(force_password) is not bool or type(replace_existing) is not bool:
        return json_response(R(False, "Login options must be boolean"), 400)
    try:
        attempt = await asyncio.to_thread(
            get_cloud_game_service().begin_login,
            data.get("account_id"),
            account=data.get("account"),
            password=data.get("password"),
            force_password=force_password,
            replace_existing=replace_existing,
        )
    except CloudAccountError as error:
        return json_response(R(False, str(error)), 400)
    return json_response(R(True, "Cloud login started", attempt))


@post("/api/cloudgame/login/cancel", summary="取消云游戏登录并断开连接")
async def cancel_cloudgame_login(request: Request) -> Response:
    if response := _write_blocked(request):
        return response
    await asyncio.to_thread(get_cloud_game_service().disconnect)
    return json_response(R(True, "Cloud game disconnected"))


@post("/api/cloudgame/sms", summary="提交云账户短信验证码")
async def submit_cloudgame_sms(
    request: Request, data: JSONBody[dict[str, Any]]
) -> Response:
    if response := _write_blocked(request):
        return response
    attempt_id, code = data.get("attempt_id"), data.get("code")
    if not isinstance(attempt_id, str) or not isinstance(code, str):
        return json_response(R(False, "SMS challenge and code are required"), 400)
    accepted = get_cloud_game_service().submit_sms(attempt_id, code)
    return json_response(
        R(
            accepted,
            "SMS code submitted" if accepted else "SMS challenge is no longer active",
        )
    )


# 验证页在独立浏览器上下文中打开，无法附带 SRA API 令牌；路由需保留在 /api 外。
# 访问由服务端校验的一次性挑战令牌保护。
@get("/cloudgame/captcha/{token:str}", summary="打开云账户验证码页面")
async def get_cloudgame_captcha(token: FromPath[str]) -> Response:
    page = get_cloud_game_service().captcha_page(token)
    if page is None:
        return json_response(R(False, "Captcha page expired"), 404)
    return Response(
        content=page,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@post("/cloudgame/captcha/{token:str}/result", summary="接收一次性云账户验证码结果")
async def post_cloudgame_captcha(
    token: FromPath[str], data: JSONBody[dict[str, Any]]
) -> Response:
    accepted = get_cloud_game_service().submit_captcha(token, data.get("header"))
    return json_response({"ok": accepted})


@get("/api/cloudgame/qrcode", summary="获取云游戏登录二维码")
async def get_cloudgame_qrcode() -> Response:
    """返回最近一次扫码登录保存的二维码图片（PNG，含静区）。"""
    if not QrcodeLoginImage.is_file():
        return json_response(R(False, "QR code not available"), 404)
    return Response(
        content=QrcodeLoginImage.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


HANDLERS = [
    get_cloudgame_qrcode,
    list_cloudgame_accounts,
    create_cloudgame_account,
    rename_cloudgame_account,
    update_cloudgame_profile,
    select_cloudgame_account,
    reset_cloudgame_fingerprint,
    delete_cloudgame_account,
    get_cloudgame_status,
    get_cloudgame_wallet,
    begin_cloudgame_login,
    cancel_cloudgame_login,
    submit_cloudgame_sms,
    get_cloudgame_captcha,
    post_cloudgame_captcha,
]
