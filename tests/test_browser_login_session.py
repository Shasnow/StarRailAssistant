from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from SRACore.models.app_settings import AppSettings
from SRACore.operators import browser_operator as bo
from SRACore.operators.browser_operator import BrowserOperator, BrowserType, WebDriverManager


class FakeSwitchTo:
    def __init__(self) -> None:
        self.default_content_calls = 0

    def default_content(self) -> None:
        self.default_content_calls += 1


class FakeDriver:
    """模拟支持或不支持 CDP 的 Selenium WebDriver，用于测试多账号 Cookie 隔离。"""

    def __init__(self, *, cookies: list[dict] | None = None, cdp_enabled: bool = True) -> None:
        self.cookies: list[dict] = list(cookies or [])
        self.cdp_enabled = cdp_enabled
        self.switch_to = FakeSwitchTo()
        self.visited_urls: list[str] = []
        self.refresh_count = 0
        self.scripts: list[str] = []
        self.deleted_cookie_names: list[str] = []
        self.cdp_calls: list[tuple[str, dict]] = []
        self.added_cookies: list[dict] = []

    def execute_cdp_cmd(self, cmd: str, params: dict):
        if not self.cdp_enabled:
            raise RuntimeError("CDP unavailable")
        self.cdp_calls.append((cmd, dict(params)))
        if cmd == "Network.getAllCookies":
            return {"cookies": [dict(c) for c in self.cookies]}
        if cmd == "Network.deleteCookies":
            name = params.get("name")
            domain = params.get("domain")
            path = params.get("path")
            self.cookies = [
                c for c in self.cookies
                if not (
                    c.get("name") == name
                    and (domain is None or c.get("domain") == domain)
                    and (path is None or c.get("path") == path)
                )
            ]
            return {}
        if cmd == "Network.setCookie":
            cookie = dict(params)
            if "url" in cookie and "domain" not in cookie:
                cookie["domain"] = "sr.mihoyo.com"
            self.cookies.append(cookie)
            return {"success": True}
        return {}

    def get_cookies(self) -> list[dict]:
        return [dict(c) for c in self.cookies]

    def delete_cookie(self, name: str) -> None:
        self.deleted_cookie_names.append(name)
        self.cookies = [c for c in self.cookies if c.get("name") != name]

    def add_cookie(self, cookie: dict) -> None:
        self.added_cookies.append(dict(cookie))
        self.cookies.append(dict(cookie))

    def get(self, url: str) -> None:
        self.visited_urls.append(url)

    def refresh(self) -> None:
        self.refresh_count += 1

    def execute_script(self, script: str, *_args):
        self.scripts.append(script)
        return None

    def find_element(self, *_args, **_kwargs):
        return object()


def _make_operator(driver: FakeDriver, browser: BrowserType = BrowserType.CHROME) -> BrowserOperator:
    settings = AppSettings.from_dict({})
    settings.General.cloudGameBrowser = browser.value
    op = BrowserOperator(ocr_engine=MagicMock(), settings=settings, stop_event=threading.Event())
    op._driver = driver  # type: ignore[assignment]
    return op


def test_clear_login_cookies_cdp_preserves_device_fp_and_clears_auth_and_storage() -> None:
    driver = FakeDriver(
        cookies=[
            {"name": "DEVICEFP", "value": "fp1", "domain": ".mihoyo.com", "path": "/"},
            {"name": "DEVICEFP_SEED_TIME", "value": "123", "domain": ".mihoyo.com", "path": "/"},
            {"name": "_MHYUUID", "value": "uuid1", "domain": ".mihoyo.com", "path": "/"},
            {"name": "ltuid_v2", "value": "other_uid", "domain": ".mihoyo.com", "path": "/", "httpOnly": True},
            {"name": "ltoken_v2", "value": "other_tok", "domain": ".mihoyo.com", "path": "/", "httpOnly": True},
            {"name": "ltmid_v2", "value": "other_mid", "domain": ".mihoyo.com", "path": "/"},
            {"name": "cookie_token_v2", "value": "ctok", "domain": "user.mihoyo.com", "path": "/"},
            {"name": "uni_web_token", "value": "utok", "domain": "sr.mihoyo.com", "path": "/cloud"},
        ],
        cdp_enabled=True,
    )
    op = _make_operator(driver, BrowserType.CHROME)

    op._clear_login_cookies()

    remaining_names = {c["name"] for c in driver.cookies}
    assert remaining_names == {"DEVICEFP", "DEVICEFP_SEED_TIME", "_MHYUUID"}
    assert driver.switch_to.default_content_calls == 1
    assert any("sessionStorage.clear()" in s and "localStorage" in s for s in driver.scripts)


def test_clear_login_cookies_firefox_fallback_uses_lowercase_ltuid_names() -> None:
    driver = FakeDriver(
        cookies=[
            {"name": "DEVICEFP", "value": "fp1", "domain": ".mihoyo.com", "path": "/"},
            {"name": "ltuid_v2", "value": "other_uid", "domain": ".mihoyo.com", "path": "/"},
            {"name": "ltoken_v2", "value": "other_tok", "domain": ".mihoyo.com", "path": "/"},
            {"name": "ltmid_v2", "value": "other_mid", "domain": ".mihoyo.com", "path": "/"},
        ],
        cdp_enabled=False,
    )
    op = _make_operator(driver, BrowserType.FIREFOX)

    op._clear_login_cookies()

    assert {c["name"] for c in driver.cookies} == {"DEVICEFP"}
    # 确保使用正确的小写 l 名称，不再出现历史拼写错误 Ituid_v2 / Itoken_v2 / Itmid_v2
    assert {"ltuid_v2", "ltuid", "ltoken_v2", "ltoken", "ltmid_v2"} <= set(driver.deleted_cookie_names)
    assert "Ituid_v2" not in driver.deleted_cookie_names
    assert "Itoken_v2" not in driver.deleted_cookie_names
    assert "Itmid_v2" not in driver.deleted_cookie_names


def test_qrcode_login_relogin_skips_already_logged_in_and_forces_qr(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bo, "CacheDir", tmp_path)
    monkeypatch.setattr(bo.encryption, "encryptor", lambda s: s)
    monkeypatch.setattr(bo.encryption, "decryptor", lambda s: s)

    driver = FakeDriver(
        cookies=[
            {"name": "ltuid_v2", "value": "prev_user", "domain": ".mihoyo.com", "path": "/"},
        ],
        cdp_enabled=True,
    )
    op = _make_operator(driver)

    # 若 relogin=True 错误走了“检测到已登录状态”分支，此处会直接抛出断言失败
    def _fail_wait(*_args, **_kwargs):
        raise AssertionError("relogin=True 不应检测并复用已有登录状态")

    monkeypatch.setattr(bo, "WebDriverWait", _fail_wait)
    qr_opened = False

    def _fake_open_qr() -> str | None:
        nonlocal qr_opened
        qr_opened = True
        return None  # 返回 None 立即结束测试，无需进入轮询循环

    monkeypatch.setattr(op, "_open_qrcode_login", _fake_open_qr)

    result = op.qrcode_login(relogin=True, account_tag="user_a")

    assert result == -1
    assert qr_opened is True
    assert driver.visited_urls == [WebDriverManager.CLOUD_URL]
    assert not driver.cookies
    assert not (tmp_path / "cloudgame" / "user_a.json").exists()


def test_qrcode_login_new_account_without_cookie_skips_already_logged_in(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bo, "CacheDir", tmp_path)

    driver = FakeDriver(
        cookies=[
            {"name": "ltuid_v2", "value": "prev_user", "domain": ".mihoyo.com", "path": "/"},
        ],
        cdp_enabled=True,
    )
    op = _make_operator(driver)

    def _fail_wait(*_args, **_kwargs):
        raise AssertionError("未保存登录态的新账号不应复用残留的已登录状态")

    monkeypatch.setattr(bo, "WebDriverWait", _fail_wait)
    qr_opened = False

    def _fake_open_qr() -> str | None:
        nonlocal qr_opened
        qr_opened = True
        return None

    monkeypatch.setattr(op, "_open_qrcode_login", _fake_open_qr)

    result = op.qrcode_login(relogin=False, account_tag="brand_new_account")

    assert result == -1
    assert qr_opened is True
    assert driver.visited_urls == [WebDriverManager.CLOUD_URL]
    assert not driver.cookies


def test_save_and_restore_isolates_accounts_and_excludes_device_cookies(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bo, "CacheDir", tmp_path)
    monkeypatch.setattr(bo.encryption, "encryptor", lambda s: s)
    monkeypatch.setattr(bo.encryption, "decryptor", lambda s: s)

    driver = FakeDriver(
        cookies=[
            {"name": "DEVICEFP", "value": "fp_shared", "domain": ".mihoyo.com", "path": "/"},
            {"name": "ltuid_v2", "value": "uid_A", "domain": ".mihoyo.com", "path": "/", "httpOnly": True, "expires": 1999999999.5, "sameSite": "Lax"},
            {"name": "cookie_token_v2", "value": "tok_A", "domain": ".mihoyo.com", "path": "/", "expires": -1, "sameSite": ""},
            {"name": "unrelated", "value": "x", "domain": "example.com", "path": "/"},
        ],
        cdp_enabled=True,
    )
    op = _make_operator(driver)

    # 保存账号 A 登录态
    op._save_login_session("account_a")
    saved_a = json.loads((tmp_path / "cloudgame" / "account_a.json").read_text(encoding="utf-8"))
    assert {c["name"] for c in saved_a} == {"ltuid_v2", "cookie_token_v2"}
    ltuid_entry = next(c for c in saved_a if c["name"] == "ltuid_v2")
    assert ltuid_entry["expiry"] == 1999999999
    assert ltuid_entry["sameSite"] == "Lax"
    ctok_entry = next(c for c in saved_a if c["name"] == "cookie_token_v2")
    assert "expiry" not in ctok_entry
    assert "sameSite" not in ctok_entry

    # 模拟浏览器被账号 B 登录后，切换回账号 A
    driver.cookies = [
        {"name": "DEVICEFP", "value": "fp_shared", "domain": ".mihoyo.com", "path": "/"},
        {"name": "ltuid_v2", "value": "uid_B", "domain": ".mihoyo.com", "path": "/"},
        {"name": "ltoken_v2", "value": "tok_B", "domain": ".mihoyo.com", "path": "/"},
    ]
    restored = op._prepare_login_session("account_a", relogin=False)

    assert restored is True
    assert driver.refresh_count == 1
    cookie_map = {c["name"]: c["value"] for c in driver.cookies}
    assert cookie_map == {
        "DEVICEFP": "fp_shared",
        "ltuid_v2": "uid_A",
        "cookie_token_v2": "tok_A",
    }


def test_password_login_relogin_skips_already_logged_in_check(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(bo, "CacheDir", tmp_path)
    driver = FakeDriver(
        cookies=[{"name": "ltuid_v2", "value": "prev", "domain": ".mihoyo.com", "path": "/"}],
        cdp_enabled=True,
    )
    op = _make_operator(driver)

    def _fail_wait(*_args, **_kwargs):
        raise AssertionError("密码登录 relogin=True 不应复用旧登录态")

    monkeypatch.setattr(bo, "WebDriverWait", _fail_wait)
    pw_called = False

    def _fake_pw(account, password, _xpath) -> bool:
        nonlocal pw_called
        pw_called = True
        assert account == "user@example.com"
        assert password == "secret"
        return False

    monkeypatch.setattr(op, "_password_login", _fake_pw)

    result = op.login("user@example.com", "secret", relogin=True, account_tag="acc_pw")
    assert result == -1
    assert pw_called is True
    assert not driver.cookies
