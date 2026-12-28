"""开始任务快捷键的配置读取与启动模式分发测试。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from SRACore.services import cache_service
from SRACore.services.app_context import AppContext
from SRACore.services.cache_service import CacheService


def _write_cache(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({}, "Current"),
        ({"StartMode": "All"}, "All"),
        ({"StartMode": "Save Only"}, "Save Only"),
        ({"StartMode": "invalid"}, "Current"),
    ],
)
def test_start_mode_reads_cache(monkeypatch, tmp_path: Path, data: dict, expected: str) -> None:
    cache_path = tmp_path / "cache.json"
    _write_cache(cache_path, data)
    monkeypatch.setattr(cache_service, "CACHE_JSON", cache_path)

    assert CacheService().start_mode() == expected


def _make_context(mode: str, current_name: str = "Default") -> tuple[AppContext, list[list[str]]]:
    context = object.__new__(AppContext)
    context.cache = SimpleNamespace(
        start_mode=lambda: mode,
        current_config_name=lambda: current_name,
    )
    context.is_busy = lambda: False
    calls: list[list[str]] = []
    context.run_configs = lambda names: calls.append(list(names)) or True  # type: ignore[method-assign]
    return context, calls


def test_start_hotkey_starts_current_config() -> None:
    context, calls = _make_context("Current", "TeamA")

    context._start_from_hotkey()

    assert calls == [["TeamA"]]


def test_start_hotkey_falls_back_to_default_config() -> None:
    context, calls = _make_context("Current", "")

    context._start_from_hotkey()

    assert calls == [["Default"]]


def test_start_hotkey_starts_all_configs() -> None:
    context, calls = _make_context("All")

    context._start_from_hotkey()

    assert calls == [[]]


def test_start_hotkey_ignores_save_only() -> None:
    context, calls = _make_context("Save Only")

    context._start_from_hotkey()

    assert calls == []


def test_start_hotkey_ignores_busy_state() -> None:
    context, calls = _make_context("Current")
    context.is_busy = lambda: True

    context._start_from_hotkey()

    assert calls == []


def test_auto_player_preserves_explicit_reset_hotkey() -> None:
    from extensions.auto_player import AutoPlayerConfig

    assert AutoPlayerConfig().hotkey_reset == "f7"
    assert AutoPlayerConfig(hotkey_reset="f10").hotkey_reset == "f10"
    assert AutoPlayerConfig(hotkey_reset="f6").hotkey_reset == "f6"


def test_auto_player_skips_conflicting_hotkey() -> None:
    from extensions.auto_player import _HotkeyController

    class FakeListener:
        def __init__(self) -> None:
            self.registered = {"f10": object()}
            self.unregistered: list[str] = []

        def register_key_event(self, key: str, callback) -> None:
            if key in self.registered:
                raise ValueError(f"按键 {key} 已被注册")
            self.registered[key] = callback

        def unregister_key_event(self, key: str) -> None:
            self.unregistered.append(key)
            self.registered.pop(key, None)

    listener = FakeListener()
    existing_f10 = listener.registered["f10"]
    controller = _HotkeyController(listener, object(), "f8", "f10")  # type: ignore[arg-type]

    controller.start()

    assert "f8" in listener.registered
    assert listener.registered["f10"] is existing_f10

    controller.stop()

    assert listener.unregistered == ["f8"]
    assert listener.registered["f10"] is existing_f10
