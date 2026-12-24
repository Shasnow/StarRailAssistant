from __future__ import annotations

import json
import os
import re
import secrets
import time
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from SRACore.util.const import AppDataDir
from SRACore.util.encryption import decryptor, encryptor

from .core.auth import build_password_login_body, gen_device_fp, validate_rsa_ciphertext
from .core.config import CoreConfig
from .core.auth import parse_cookie_header
from .profile import desktop_profile

_ACCOUNT_ID = re.compile(r"[0-9a-f]{32}\Z")
_ACCOUNT_LOCK = threading.RLock()
_EMPTY_PASSWORD = {"account": "", "password": ""}


class CloudAccountError(ValueError):
    """Safe account-store error that never includes credential contents."""


class CloudAccountStore:
    """Keep cloud accounts separate from task configs and BrowserOperator cookies."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root or AppDataDir) / "cloudgame"
        self.accounts_dir = self.root / "accounts"
        self.selection_path = self.root / "selection.json"

    @staticmethod
    def _validate_id(account_id: str) -> str:
        if not isinstance(account_id, str) or not _ACCOUNT_ID.fullmatch(account_id):
            raise CloudAccountError("云账户标识无效")
        return account_id

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str):
            raise CloudAccountError("云账户名称必须是文本")
        name = name.strip()
        if not name or len(name) > 80 or any(ord(char) < 32 for char in name):
            raise CloudAccountError("云账户名称不能为空或超过 80 个字符")
        return name

    @staticmethod
    def _validate_cookie(cookie: str) -> str:
        if (
            not isinstance(cookie, str)
            or "\r" in cookie
            or "\n" in cookie
            or len(cookie) > 65536
        ):
            raise CloudAccountError("Cookie 格式无效")
        return cookie

    @staticmethod
    def _normalize_profile(profile: Any) -> dict[str, Any]:
        if profile is None:
            profile = {}
        if not isinstance(profile, dict):
            raise CloudAccountError("设备画像必须是 JSON 对象")
        profile = desktop_profile(profile)
        device = profile.setdefault("device_profile", {})
        if not isinstance(device, dict):
            raise CloudAccountError("设备画像结构无效")
        device.setdefault("device_id", str(uuid.uuid4()))
        try:
            CoreConfig(profile)
            encoded = json.dumps(profile, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            raise CloudAccountError("设备画像格式无效") from None
        if len(encoded) > 65536:
            raise CloudAccountError("设备画像超过 64 KiB")
        return profile

    @staticmethod
    def _encrypt_cookie(cookie: str) -> str:
        if not cookie:
            return ""
        protected = encryptor(cookie)
        if not protected:
            raise CloudAccountError("无法保护云 Cookie")
        return protected

    @staticmethod
    def _decrypt_cookie(protected: str) -> str:
        if not isinstance(protected, str):
            raise CloudAccountError("云 Cookie 文件格式无效")
        cookie = decryptor(protected) if protected else ""
        if protected and not cookie:
            raise CloudAccountError("云 Cookie 无法解密；文件未修改")
        return CloudAccountStore._validate_cookie(cookie)

    def _account_path(self, account_id: str) -> Path:
        account_id = self._validate_id(account_id)
        return self.accounts_dir / f"{account_id}.json"

    @staticmethod
    def _atomic_write(path: Path, value: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            descriptor, name = tempfile.mkstemp(
                prefix=f".{path.name}.", dir=path.parent
            )
            temp_path = Path(name)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, path)
            if os.name != "nt":
                path.chmod(0o600)
        except (OSError, TypeError, ValueError, RecursionError):
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise CloudAccountError("无法保存云账户；原文件未覆盖") from None

    def _read_raw(self, account_id: str) -> dict[str, Any]:
        path = self._account_path(account_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise CloudAccountError("云账户不存在") from None
        except (OSError, UnicodeError, ValueError):
            raise CloudAccountError("云账户文件无法读取；文件未修改") from None
        if not isinstance(data, dict) or data.get("id") != account_id:
            raise CloudAccountError("云账户文件结构无效；文件未修改")
        data["name"] = self._validate_name(data.get("name"))
        data["password_login"] = self._validate_password(
            data.get("password_login", _EMPTY_PASSWORD)
        )
        cookie = self._decrypt_cookie(data.get("cookie", ""))
        profile = self._normalize_profile(data.get("profile", {}))
        return {
            "id": account_id,
            "name": data["name"],
            "cookie": cookie,
            "password_login": data["password_login"],
            "profile": profile,
        }

    @staticmethod
    def _validate_password(value: Any) -> dict[str, str]:
        if not isinstance(value, dict) or set(value) != {"account", "password"}:
            raise CloudAccountError("云账户密码字段无效")
        if value == _EMPTY_PASSWORD:
            return dict(_EMPTY_PASSWORD)
        try:
            return {
                "account": validate_rsa_ciphertext(value["account"]),
                "password": validate_rsa_ciphertext(value["password"]),
            }
        except (TypeError, ValueError):
            raise CloudAccountError("云账户只接受有效的 RSA 密文密码") from None

    def _disk_data(self, data: dict[str, Any]) -> dict[str, Any]:
        cookie_key = "cookie"
        protected_cookie = self._encrypt_cookie(data.get(cookie_key, ""))
        return {
            "id": data["id"],
            "name": data["name"],
            cookie_key: protected_cookie,
            "password_login": data["password_login"],
            "profile": data["profile"],
        }

    def _write_account(self, data: dict[str, Any]) -> None:
        self._atomic_write(self._account_path(data["id"]), self._disk_data(data))

    def create(self, name: str) -> dict[str, Any]:
        name = self._validate_name(name)
        account_id = uuid.uuid4().hex
        profile = self._normalize_profile({})
        data = {
            "id": account_id,
            "name": name,
            "cookie": "",
            "password_login": dict(_EMPTY_PASSWORD),
            "profile": profile,
        }
        with _ACCOUNT_LOCK:
            self._write_account(data)
            if self.selected_id() is None:
                self._write_selection(account_id)
        return self._summary(data, account_id)

    def get(self, account_id: str) -> dict[str, Any]:
        with _ACCOUNT_LOCK:
            return self._read_raw(account_id)

    def list(self) -> list[dict[str, Any]]:
        self.accounts_dir.mkdir(parents=True, exist_ok=True)
        selected = self.selected_id()
        rows = []
        for path in sorted(self.accounts_dir.glob("*.json")):
            account_id = path.stem
            if not _ACCOUNT_ID.fullmatch(account_id):
                continue
            try:
                data = self._read_raw(account_id)
            except CloudAccountError:
                rows.append(
                    {
                        "id": account_id,
                        "name": "无法读取的账户",
                        "corrupt": True,
                        "selected": account_id == selected,
                    }
                )
                continue
            rows.append(self._summary(data, selected))
        return rows

    def rename(self, account_id: str, name: str) -> dict[str, Any]:
        with _ACCOUNT_LOCK:
            data = self._read_raw(account_id)
            data["name"] = self._validate_name(name)
            self._write_account(data)
            return self._summary(data, self.selected_id())

    def set_coin_queue(self, account_id: str, enabled: bool) -> dict[str, Any]:
        with _ACCOUNT_LOCK:
            data = self._read_raw(account_id)
            data["profile"]["prefer_coin_queue"] = enabled
            data["profile"] = self._normalize_profile(data["profile"])
            self._write_account(data)
            return self._summary(data, self.selected_id())

    def delete(self, account_id: str) -> None:
        with _ACCOUNT_LOCK:
            path = self._account_path(account_id)
            if not path.is_file():
                raise CloudAccountError("云账户不存在")
            path.unlink()
            if self.selected_id() == account_id:
                self._write_selection(None)

    def selected_id(self) -> str | None:
        try:
            state = json.loads(self.selection_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, ValueError):
            raise CloudAccountError("当前云账户选择文件无法读取") from None
        if not isinstance(state, dict):
            raise CloudAccountError("当前云账户选择文件结构无效")
        account_id = state.get("CurrentCloudAccountId")
        if account_id is None:
            return None
        return self._validate_id(account_id)

    def select(self, account_id: str | None) -> None:
        with _ACCOUNT_LOCK:
            if account_id is not None:
                self._read_raw(account_id)
            self._write_selection(account_id)

    def _write_selection(self, account_id: str | None) -> None:
        self._atomic_write(self.selection_path, {"CurrentCloudAccountId": account_id})

    def save_password(self, account_id: str, account: str, password: str) -> None:
        try:
            encrypted = build_password_login_body(account, password)
        except (TypeError, ValueError):
            raise CloudAccountError("账号或密码为空，或超过登录字段限制") from None
        finally:
            account = password = None
        with _ACCOUNT_LOCK:
            data = self._read_raw(account_id)
            data["password_login"] = encrypted
            self._write_account(data)

    def save_cookie(self, account_id: str, cookie: str) -> None:
        cookie = self._validate_cookie(cookie)
        with _ACCOUNT_LOCK:
            data = self._read_raw(account_id)
            data["cookie"] = cookie
            device_id = parse_cookie_header(cookie).get("_MHYUUID")
            if device_id:
                data["profile"]["device_profile"]["device_id"] = device_id
            self._write_account(data)

    def reset_fingerprint(self, account_id: str) -> dict[str, Any]:
        with _ACCOUNT_LOCK:
            data = self._read_raw(account_id)
            device_id = str(uuid.uuid4())
            data["profile"]["device_profile"]["device_id"] = device_id
            cookie = data["cookie"]
            if cookie:
                fields = {
                    "_MHYUUID": device_id,
                    "DEVICEFP_SEED_ID": secrets.token_hex(8),
                    "DEVICEFP_SEED_TIME": str(int(time.time() * 1000)),
                    "DEVICEFP": gen_device_fp(),
                }
                for key, value in fields.items():
                    cookie, count = re.subn(
                        rf"(^|;\s*){re.escape(key)}=[^;]*",
                        lambda match, value=value, key=key: f"{match[1]}{key}={value}",
                        cookie,
                        count=1,
                    )
                    if not count:
                        cookie += f"; {key}={value}"
                data["cookie"] = cookie
            self._write_account(data)
            return self._summary(data, self.selected_id())

    @staticmethod
    def _summary(data: dict[str, Any], selected: str | None) -> dict[str, Any]:
        # Public account responses omit the stored cookie and password ciphertext.
        return {
            "id": data["id"],
            "name": data["name"],
            "selected": data["id"] == selected,
            "prefer_coin_queue": data["profile"].get("prefer_coin_queue") is True,
            "has_cookie": bool(data["cookie"]),
            "has_password": bool(data["password_login"]["account"]),
        }
