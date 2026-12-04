"""扩展市场客户端（索引、校验、原子安装）的回归测试。"""
from __future__ import annotations

import hashlib
import io
import json
import stat
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from SRACore.extension import market


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_zip(identifier: str = "Pub.Ext", version: str = "1.0.0",
              extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    manifest = {
        "schema_version": 1,
        "identifier": identifier,
        "version": version,
    }
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{identifier}/__init__.py", "OK = True\n")
        archive.writestr(f"{identifier}/extension.json",
                         json.dumps(manifest, ensure_ascii=False))
        for name, content in (extra or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _resolved(data: bytes, identifier: str = "Pub.Ext",
              version: str = "1.0.0") -> market.ResolvedExtension:
    return market.ResolvedExtension(
        identifier=identifier,
        version=version,
        info={
            "download": "https://example.com/ext.zip",
            "sha256": _sha256(data),
            "size": len(data),
            "sra": ">=2.0,<3.0",
            "extension_api": 1,
        },
    )


def _index(*entries: dict) -> dict:
    return {"schema_version": 1, "extensions": {e["identifier"]: e for e in entries}}


def _entry(identifier: str, latest: str, sra: str = ">=2.0,<3.0") -> dict:
    return {
        "identifier": identifier,
        "display": {"zh-CN": {"name": f"名称 {identifier}", "description": "说明"},
                    "en-US": {"name": f"Name {identifier}"}},
        "author": "Tester",
        "latest": latest,
        "versions": {
            latest: {
                "download": "https://example.com/ext.zip",
                "sha256": "0" * 64,
                "size": 1,
                "sra": sra,
                "extension_api": 1,
                "published_at": "2026-01-01T00:00:00Z",
                "yanked": False,
                "deprecated": None,
            }
        },
    }


# ── 版本与解析 ──

def test_satisfies_common_specs() -> None:
    assert market.satisfies("2.28.0-beta.6", ">=2.24.1,<3.0.0")
    assert not market.satisfies("2.28.0-beta.6", ">=3.0.0")
    assert market.satisfies("2.28.0", "~=2.24")
    assert not market.satisfies("3.0.0", "~=2.24")
    assert market.satisfies("2.24.5", "~=2.24.0")
    assert not market.satisfies("2.25.0", "~=2.24.0")


def test_resolve_versions_and_yanked() -> None:
    index = _index(_entry("Pub.Ext", "1.0.0"))
    resolved = market.resolve(index, "Pub.Ext")
    assert resolved.version == "1.0.0"

    with pytest.raises(market.MarketError):
        market.resolve(index, "Missing.Ext")

    with pytest.raises(market.MarketError):
        market.resolve(index, "Pub.Ext", "9.9.9")

    index["extensions"]["Pub.Ext"]["versions"]["1.0.0"]["yanked"] = True
    with pytest.raises(market.MarketError):
        market.resolve(index, "Pub.Ext", "1.0.0")


def test_check_compatible() -> None:
    resolved = _resolved(_make_zip())
    market.check_compatible(resolved)
    resolved.info["sra"] = ">=9.0.0"
    with pytest.raises(market.MarketError):
        market.check_compatible(resolved)


def test_search_marks_installed_and_filters() -> None:
    index = _index(_entry("Pub.Alpha", "1.0.0", "Alpha"),
                   _entry("Pub.Beta", "2.0.0", "Beta"))
    installed = {"Pub.Beta": {"identifier": "Pub.Beta", "version": "1.0.0"}}

    results = market.search(index, "alpha", language="zh-cn")
    assert [item["identifier"] for item in results] == ["Pub.Alpha"]
    assert results[0]["name"] == "名称 Pub.Alpha"

    beta = next(item for item in market.search(index, "", "zh-cn", installed)
                if item["identifier"] == "Pub.Beta")
    assert beta["installed_version"] == "1.0.0"
    assert beta["upgradable"] is True


# ── 产物校验与解压 ──

def test_verify_artifact_rejects_size_and_hash() -> None:
    data = _make_zip()
    resolved = _resolved(data)
    market.verify_artifact(data, resolved)

    resolved.info["sha256"] = "f" * 64
    with pytest.raises(market.MarketError):
        market.verify_artifact(data, resolved)

    resolved = _resolved(data)
    resolved.info["size"] = len(data) + 1
    with pytest.raises(market.MarketError):
        market.verify_artifact(data, resolved)


@pytest.mark.parametrize("extra", [
    {"Pub.Ext/../evil.py": b"x"},
    {"/absolute.py": b"x"},
    {"Pub.Ext/tool.exe": b"x"},
    {"Pub.Ext/__pycache__/cached.pyc": b"x"},
    {"Other/__init__.py": b"x"},
])
def test_extract_rejects_unsafe_layout(tmp_path: Path, extra: dict[str, bytes]) -> None:
    data = _make_zip(extra=extra)
    resolved = _resolved(data)
    with pytest.raises(market.MarketError):
        market.install_package(resolved, extensions_dir=tmp_path / "extensions",
                               downloader=lambda _: data)


def test_extract_rejects_symlink(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Pub.Ext/__init__.py", "OK = True\n")
        archive.writestr("Pub.Ext/extension.json", json.dumps({
            "identifier": "Pub.Ext", "version": "1.0.0"}))
        link = zipfile.ZipInfo("Pub.Ext/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "target")
    data = buffer.getvalue()
    with pytest.raises(market.MarketError):
        market.install_package(_resolved(data), extensions_dir=tmp_path / "extensions",
                               downloader=lambda _: data)


def test_extract_rejects_manifest_mismatch(tmp_path: Path) -> None:
    data = _make_zip(version="2.0.0")
    with pytest.raises(market.MarketError):
        market.install_package(_resolved(data, version="1.0.0"),
                               extensions_dir=tmp_path / "extensions",
                               downloader=lambda _: data)


# ── 原子安装与回滚 ──

def test_install_and_upgrade_keeps_backup(tmp_path: Path) -> None:
    directory = tmp_path / "extensions"
    first = _make_zip(version="1.0.0")
    package = market.install_package(_resolved(first, version="1.0.0"),
                                     extensions_dir=directory,
                                     downloader=lambda _: first)
    assert (directory / "Pub.Ext" / "__init__.py").is_file()
    assert package.replaced is False
    market.finalize_install(package)

    second = _make_zip(version="2.0.0")
    upgrade = market.install_package(_resolved(second, version="2.0.0"),
                                     extensions_dir=directory,
                                     downloader=lambda _: second)
    assert upgrade.replaced is True
    assert upgrade.backup is not None and upgrade.backup.is_dir()
    manifest = json.loads((directory / "Pub.Ext" / "extension.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "2.0.0"

    market.rollback_install(upgrade)
    restored = json.loads((directory / "Pub.Ext" / "extension.json").read_text(encoding="utf-8"))
    assert restored["version"] == "1.0.0"
    assert not upgrade.backup.exists()


def test_install_preserves_target_when_download_fails(tmp_path: Path) -> None:
    directory = tmp_path / "extensions"
    first = _make_zip(version="1.0.0")
    market.finalize_install(market.install_package(
        _resolved(first, version="1.0.0"), extensions_dir=directory,
        downloader=lambda _: first))

    def broken(_: str) -> bytes:
        raise OSError("network down")

    with pytest.raises(market.MarketError):
        market.install_package(_resolved(first, version="2.0.0"),
                               extensions_dir=directory, downloader=broken)
    manifest = json.loads((directory / "Pub.Ext" / "extension.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "1.0.0"


def test_remove_installed(tmp_path: Path) -> None:
    directory = tmp_path / "extensions"
    data = _make_zip()
    market.finalize_install(market.install_package(
        _resolved(data), extensions_dir=directory, downloader=lambda _: data))
    assert market.read_installed(directory)["Pub.Ext"]["version"] == "1.0.0"
    assert market.remove_installed("Pub.Ext", extensions_dir=directory) is True
    assert market.remove_installed("Pub.Ext", extensions_dir=directory) is False


def test_find_updates(tmp_path: Path) -> None:
    directory = tmp_path / "extensions"
    installed = directory / "Pub.Ext"
    installed.mkdir(parents=True)
    (installed / "extension.json").write_text(json.dumps({
        "identifier": "Pub.Ext", "version": "1.0.0"}),
        encoding="utf-8")
    index = _index(_entry("Pub.Ext", "2.0.0"))
    updates = market.find_updates(index, extensions_dir=directory)
    assert updates == [{
        "identifier": "Pub.Ext",
        "name": "名称 Pub.Ext",
        "installed_version": "1.0.0",
        "latest": "2.0.0",
    }]


# ── 索引缓存 ──

class _IndexHandler(BaseHTTPRequestHandler):
    body = json.dumps(_index(_entry("Pub.Ext", "1.0.0"))).encode("utf-8")
    etag = '"v1"'
    requests = 0

    def do_GET(self) -> None:  # noqa: N802
        type(self).requests += 1
        if self.headers.get("If-None-Match") == self.etag:
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", self.etag)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args) -> None:
        pass


def test_fetch_index_cache_and_offline_fallback(tmp_path: Path) -> None:
    _IndexHandler.requests = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _IndexHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/index.json"
    cache = tmp_path / "cache"
    try:
        first = market.fetch_index(url=url, cache_dir=cache)
        assert first["schema_version"] == 1
        assert (cache / "index.json").is_file()

        again = market.fetch_index(url=url, cache_dir=cache, refresh=True)
        assert again == first
        assert _IndexHandler.requests == 2

        offline = market.fetch_index(url="http://127.0.0.1:1/index.json",
                                     cache_dir=cache, refresh=True, timeout=0.3)
        assert offline == first

        with pytest.raises(market.MarketError):
            market.fetch_index(url="http://127.0.0.1:1/index.json", cache_dir=cache,
                               refresh=True, timeout=0.3, fallback=False)
    finally:
        server.shutdown()
        server.server_close()


def test_fetch_index_rejects_invalid_payload(tmp_path: Path, monkeypatch) -> None:
    class _BadHandler(_IndexHandler):
        body = b'{"schema_version": 2, "extensions": {}}'

    server = ThreadingHTTPServer(("127.0.0.1", 0), _BadHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/index.json"
    try:
        with pytest.raises(market.MarketError):
            market.fetch_index(url=url, cache_dir=tmp_path / "cache")
    finally:
        server.shutdown()
        server.server_close()


# ── 下载代理 ──

def test_build_download_url_with_proxy() -> None:
    assert market.build_download_url("https://example.com/ext.zip", "https://proxy.example/") == \
        "https://proxy.example/https://example.com/ext.zip"
    with pytest.raises(market.MarketError):
        market.build_download_url("http://example.com/ext.zip", "https://proxy.example/")
    with pytest.raises(market.MarketError):
        market.build_download_url("https://example.com/ext.zip", "ftp://proxy.example")


def test_install_uses_proxy_prefix(tmp_path: Path) -> None:
    data = _make_zip()
    seen: list[str] = []

    def downloader(url: str) -> bytes:
        seen.append(url)
        return data

    market.install_package(_resolved(data), extensions_dir=tmp_path / "extensions",
                           downloader=downloader, proxy="https://proxy.example/")
    assert seen == ["https://proxy.example/https://example.com/ext.zip"]
