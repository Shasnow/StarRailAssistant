"""扩展目录包与 ``locales/`` 约定的回归测试。"""
from __future__ import annotations

import sys
from pathlib import Path

from SRACore.extension import extension_registry, load_extensions
from SRACore.localization import Resources


def test_directory_packages_are_registered() -> None:
    load_extensions()
    ids = set(extension_registry.get_ids())
    assert {'AccountSwitch', 'CurrencyWarsPlus', 'WarpForecast'} <= ids


def test_extension_executable_flag() -> None:
    load_extensions()
    assert extension_registry.is_executable('WarpForecast')
    # 自动切号没有执行逻辑，前端只提供启用/禁用
    assert not extension_registry.is_executable('AccountSwitch')


def test_schema_and_meta_follow_language() -> None:
    load_extensions()
    original = Resources.lang
    try:
        Resources.set_language(2)
        schema = extension_registry.get_schema('CurrencyWarsPlus')
        assert schema is not None
        difficulty = schema['properties']['难度']
        assert difficulty['x-enum-labels'] == ['Минимальная', 'Максимальная', 'Текущая']
        assert 'Выберите' in difficulty['description']
        assert 'x-i18n' not in difficulty
        assert extension_registry.get_meta('CurrencyWarsPlus')['name'] == 'Валютные войны Plus'

        Resources.set_language(1)
        schema = extension_registry.get_schema('CurrencyWarsPlus')
        assert schema is not None
        difficulty = schema['properties']['难度']
        assert difficulty['x-enum-labels'] == ['Lowest difficulty', 'Highest difficulty', 'Current difficulty']
        assert 'Choose the lowest difficulty' in difficulty['description']
        assert extension_registry.get_meta('CurrencyWarsPlus')['name'] == 'Currency Wars Plus'
    finally:
        Resources.set_language(original)


def test_legacy_single_file_extensions_are_ignored(tmp_path: Path) -> None:
    # 单文件扩展与无 __init__.py 的目录都不应被导入
    (tmp_path / 'legacy.py').write_text("raise RuntimeError('should not be imported')\n", encoding='utf-8')
    scores = tmp_path / 'scores'
    scores.mkdir()
    (scores / 'data.json').write_text('{}', encoding='utf-8')
    load_extensions(str(tmp_path))


def test_dotted_directory_package(tmp_path: Path, monkeypatch) -> None:
    """目录名含点（Publisher.Extension）时应作为一级扩展包加载，并支持包内相对导入。"""
    monkeypatch.chdir(tmp_path)
    extension = tmp_path / 'extensions' / 'LoaderTestPub.LoaderTestExt'
    extension.mkdir(parents=True)
    (extension / '__init__.py').write_text(
        "from SRACore.extension import BaseExtension, extension\n"
        "from . import helper\n"
        "@extension(identifier='LoaderTestPub.LoaderTestExt', name='点号目录测试')\n"
        "class LoaderTestExtExtension(BaseExtension):\n"
        "    def run(self) -> bool:\n"
        "        return helper.OK\n",
        encoding='utf-8',
    )
    (extension / 'helper.py').write_text('OK = True\n', encoding='utf-8')
    (extension / 'locales').mkdir()
    (extension / 'locales' / 'zh-CN.json').write_text(
        '{"name": "点号目录测试"}', encoding='utf-8'
    )

    try:
        load_extensions()
        assert extension_registry.has_id('LoaderTestPub.LoaderTestExt')
        entry = extension_registry.get('LoaderTestPub.LoaderTestExt')
        assert entry.package_dir == extension.resolve()
        assert extension_registry.get_meta('LoaderTestPub.LoaderTestExt')['name'] == '点号目录测试'
    finally:
        prefix = 'extensions.__dir_LoaderTestPub_LoaderTestExt'
        for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + '.')]:
            sys.modules.pop(name, None)
