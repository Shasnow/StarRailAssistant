from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from filelock import FileLock

from SRACore.util.const import AppDataDir

MAX_GAME_DATA_BYTES = 4 * 1024 * 1024


def validate_game_data(value: Any) -> str:
    if not isinstance(value, dict) or len(value) > 4096:
        raise ValueError("Game settings must be an object with at most 4096 keys")
    if any(not isinstance(key, str) or not key or len(key) > 256 for key in value):
        raise ValueError("Invalid game settings key")
    encoded = json.dumps(
        value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    if len(encoded.encode("utf-8")) > MAX_GAME_DATA_BYTES:
        raise ValueError("Game settings exceed 4 MiB")
    return encoded


def enable_auto_battle(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    updated = data.copy()
    raw = updated.get("RPGCloudSave") or "{}"
    if not isinstance(raw, str):
        raise ValueError("RPGCloudSave must be a JSON string")
    save = json.loads(raw)
    if not isinstance(save, dict):
        raise ValueError("RPGCloudSave must contain an object")
    values = save.setdefault("IntDicts", {})
    if not isinstance(values, dict):
        raise ValueError("RPGCloudSave.IntDicts must contain an object")
    values["OtherSettings_AutoBattleOpen"] = 1
    values["OtherSettings_IsSaveBattleSpeed"] = 1
    uid = values.get("App_LastUserID")
    if type(uid) is int:
        has_uid = uid > 0
        uid_text = str(uid)
    elif isinstance(uid, str) and uid.isascii() and uid.isdecimal():
        has_uid = any(char != "0" for char in uid)
        uid_text = uid
    else:
        has_uid = False
        uid_text = ""
    if has_uid:
        speed_key = f"User_{uid_text}_SpeedUpOpen"
        if len(speed_key) <= 256:
            values[speed_key] = 1
    updated["RPGCloudSave"] = json.dumps(
        save, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    validate_game_data(updated)
    return updated, has_uid


class GameSettingsStore:
    def __init__(self, account_id: str) -> None:
        if not isinstance(account_id, str) or not account_id or len(account_id) > 256:
            raise ValueError("Missing game settings account identity")
        directory = Path(AppDataDir) / "cloudgame" / "game-settings"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            directory.chmod(0o700)
        identity = hashlib.sha256(account_id.encode("utf-8")).hexdigest()
        self.path = directory / f"{identity}.json"
        self.lock_path = Path(f"{self.path}.lock")
        self._lock = FileLock(str(self.lock_path), timeout=2)

    def load(self) -> dict[str, Any]:
        with self._lock:
            if os.name != "nt":
                self.lock_path.chmod(0o600)
            if not self.path.exists():
                return {}
            if self.path.stat().st_size > MAX_GAME_DATA_BYTES + 64:
                raise ValueError("Saved game settings exceed 4 MiB")
            if os.name != "nt":
                self.path.chmod(0o600)
            document = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(document, dict) or not isinstance(
                document.get("value"), dict
            ):
                raise ValueError("Invalid saved game settings")
            validate_game_data(document["value"])
            return document["value"]

    def save(self, data: dict[str, Any]) -> None:
        encoded = '{"value":' + validate_game_data(data) + "}\n"
        with self._lock:
            if os.name != "nt":
                self.lock_path.chmod(0o600)
            descriptor, name = tempfile.mkstemp(
                prefix=f".{self.path.name}.", dir=self.path.parent
            )
            temporary = Path(name)
            try:
                with os.fdopen(
                    descriptor, "w", encoding="utf-8", newline="\n"
                ) as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                if os.name != "nt":
                    self.path.chmod(0o600)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
