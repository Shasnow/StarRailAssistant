"""验证货币战争 Plus 的 S2 攻略及 #276 相关识别边界。"""

import json
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from extensions.currency_wars_plus import CurrencyWarsPlusConfig
from extensions.currency_wars_plus.cw_plus.CurrencyWars import CurrencyWars
from extensions.currency_wars_plus.cw_plus.characters import Characters, Positioning
from extensions.currency_wars_plus.cw_plus.fullscreen_board import transaction_enabled
from extensions.currency_wars_plus.cw_plus.paths import DEFAULT_STRATEGY, resolve_strategy_path
from extensions.currency_wars_plus.cw_plus.population_vision import _counter_after_population_icon


def test_default_silver_wolf_strategy_resolves_reported_roles(tmp_path):
    schema = CurrencyWarsPlusConfig.model_json_schema()["properties"]["攻略"]
    assert schema["default"] == DEFAULT_STRATEGY
    assert schema["enum"] == [DEFAULT_STRATEGY]
    assert DEFAULT_STRATEGY == "s2_silver_wolf_999_elation_moon"

    task = CurrencyWars(Mock(), 1, data_dir=tmp_path)
    path = resolve_strategy_path(DEFAULT_STRATEGY)
    task.load_strategy(path)
    assert {"星神★阿哈", "砂金·戏浪", "真珠"} <= task.strategy_characters.keys()
    assert 7 in Characters.get_character("星神★阿哈").cost_variants
    assert Characters.get_character("真珠").positioning == Positioning.OffField
    variant = Characters.get_character("砂金•戏浪")
    assert variant is Characters.get_character("砂金·戏浪")
    assert (variant.cost, variant.positioning) == (4, Positioning.OnField)
    base = Characters.get_character("砂金")
    assert (base.cost, base.positioning) == (4, Positioning.OnOffField)

    # 用报告中的别名重新加载，并单独验证无法识别的角色会使攻略无效。
    strategy = json.loads(path.read_text(encoding="utf-8"))
    roster = strategy["on_field"]
    strategy["on_field"] = {"砂金•戏浪" if key == "砂金·戏浪" else key: stars for key, stars in roster.items()}
    copied = tmp_path / "strategy.json"
    copied.write_text(json.dumps(strategy, ensure_ascii=False), encoding="utf-8")
    task.load_strategy(copied)
    assert "砂金·戏浪" in task.strategy_characters
    strategy["on_field"]["未知示例角色"] = 1
    copied.write_text(json.dumps(strategy, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="未知示例角色"):
        task.load_strategy(copied)
    assert "砂金·戏浪" in task.strategy_characters


def test_population_counter_excludes_the_person_icon():
    frame = Image.new("RGB", (1920, 1080))
    draw = ImageDraw.Draw(frame)
    draw.ellipse((818, 217, 843, 237), fill="white")
    draw.polygon(((815, 242), (847, 242), (838, 283), (824, 283)), fill="white")
    draw.rectangle((865, 236, 885, 282), fill="white")
    draw.polygon(((896, 282), (907, 236), (912, 236), (901, 282)), fill="white")
    draw.rectangle((923, 236, 943, 282), fill="white")
    roi = _counter_after_population_icon(frame)
    assert roi is not None
    left, _, right, _ = (round(value * size) for value, size in zip(roi, (1920, 1080, 1920, 1080)))
    assert 847 < left < 865 and 943 < right


def test_fullscreen_entry_keeps_evidence_controlled_by_diagnostics(tmp_path, monkeypatch):
    for key in ("SRA_CW_FEATURE_DEMO_MODE", "SRA_CW_FEATURE_DEMO_DIR",
                "SRA_CW_FULLSCREEN_TRANSACTION_BOARD", "SRA_CW_COLLECTION_DIR"):
        monkeypatch.delenv(key, raising=False)
    task = CurrencyWars(Mock(), 1, data_dir=tmp_path, fullscreen=True)
    assert task._feature_demo.fullscreen
    assert transaction_enabled(task)
    assert not (tmp_path / "feature_demo").exists()
