"""扩展市场客户端：索引获取与缓存、产物下载校验、原子安装/回滚与卸载。

本模块只负责与文件系统和网络交互，不感知扩展运行器。安装完成后的重载、
运行状态检查由 ``AppContext`` 负责，便于 CLI 与服务端复用同一套流程。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from SRACore.util.const import CacheDir, VERSION

INDEX_URL = "https://resource.starrailassistant.top/extensions/v1/index.json"
INDEX_SCHEMA_VERSION = 1
EXTENSION_API = 1

# 索引缓存默认 24 小时刷新一次
CACHE_TTL_SECONDS = 24 * 60 * 60

# 产物限制，与索引仓库校验脚本保持一致
MAX_ARCHIVE_SIZE = 20 * 1024 * 1024
MAX_UNCOMPRESSED_SIZE = 100 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
MAX_PATH_LENGTH = 200
BANNED_SUFFIXES = frozenset({".exe", ".dll", ".pyd", ".pyc", ".so", ".dylib"})
BANNED_DIRECTORIES = frozenset({"__pycache__"})

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*\.[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$")

Downloader = Callable[[str], bytes]


class MarketError(Exception):
    """市场操作失败，消息可直接展示给用户。"""


@dataclass
class ResolvedExtension:
    """索引中解析出的具体扩展版本。"""

    identifier: str
    version: str
    info: dict[str, Any]


@dataclass
class InstalledPackage:
    """一次安装产生的文件状态，用于最终清理或失败回滚。"""

    identifier: str
    version: str
    target: Path
    backup: Path | None = None

    @property
    def replaced(self) -> bool:
        return self.backup is not None


def default_extensions_dir() -> Path:
    return Path("extensions")


def index_cache_dir() -> Path:
    return CacheDir / "extensions"


def _read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _validate_index(data: Any) -> dict[str, Any]:
    if (not isinstance(data, dict)
            or data.get("schema_version") != INDEX_SCHEMA_VERSION
            or not isinstance(data.get("extensions"), dict)):
        raise MarketError("扩展索引格式无效")
    return data


def fetch_index(*, refresh: bool = False, url: str | None = None,
                cache_dir: Path | None = None, ttl: int = CACHE_TTL_SECONDS,
                timeout: float = 5.0, fallback: bool = True) -> dict[str, Any]:
    """获取扩展索引，优先使用本地缓存。

    缓存未过期且未要求刷新时直接返回缓存；否则带 ``If-None-Match`` 条件请求。
    ``fallback`` 为真时网络失败回退到缓存并记录警告；显式更新索引应传 ``False``，
    让网络错误直接暴露给调用方。

    ``timeout`` 作用于每一次底层连接尝试。域名同时解析出 IPv6 与 IPv4 时，
    不可达的地址族会按该超时逐个消耗，因此保持较小值以免刷新索引长时间阻塞。
    """
    # 允许通过环境变量覆盖索引地址，便于镜像部署与本地测试
    url = url or os.environ.get("SRA_EXTENSION_INDEX_URL") or INDEX_URL
    cache_dir = cache_dir or index_cache_dir()
    cache_path = cache_dir / "index.json"
    meta_path = cache_dir / "index.meta.json"

    cached = _read_json(cache_path)
    if cached is not None:
        try:
            cached = _validate_index(cached)
        except MarketError:
            # 缓存可能来自其它 schema 版本或已损坏：忽略并重新拉取，
            # 否则校验失败会让市场在整个 TTL 内持续不可用
            logger.warning("本地扩展索引缓存无效，将重新拉取")
            cached = None

    meta = _read_json(meta_path)
    if not isinstance(meta, dict):
        meta = {}
    now = time.time()
    fetched_at = meta.get("fetched_at")
    if (cached and not refresh and isinstance(fetched_at, (int, float))
            and now - fetched_at < ttl):
        return cached

    headers = {"User-Agent": f"SRACore/{VERSION}", "Accept": "application/json"}
    if cached and meta.get("etag"):
        headers["If-None-Match"] = str(meta["etag"])

    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            new_etag = response.headers.get("ETag") or meta.get("etag")
        data = _validate_index(json.loads(raw.decode("utf-8")))
        _write_json(cache_path, data)
        _write_json(meta_path, {"etag": new_etag, "fetched_at": now, "url": url})
        return data
    except urllib.error.HTTPError as error:
        if error.code == 304 and cached:
            _write_json(meta_path, {**meta, "fetched_at": now, "url": url})
            return cached
        logger.warning(f"获取扩展索引失败（HTTP {error.code}）：{error}")
    except Exception as error:
        logger.warning(f"获取扩展索引失败：{error}")

    if cached and fallback:
        logger.warning("已回退到本地缓存的扩展索引，内容可能已过期")
        return cached
    raise MarketError("无法获取扩展索引，请检查网络连接")


def _language_key(language: str | None) -> str:
    if not language:
        return "zh-CN"
    return {"zh-cn": "zh-CN", "en-us": "en-US", "ru-ru": "ru-RU"}.get(
        language.lower(), language)


def display_text(entry: dict[str, Any], language: str | None) -> tuple[str, str]:
    """返回索引条目的本地化展示名与说明。"""
    display = entry.get("display") or {}
    preferred = _language_key(language)
    for key in (preferred, "en-US", "zh-CN"):
        value = display.get(key)
        if isinstance(value, dict) and value.get("name"):
            return value.get("name", ""), value.get("description", "")
    for value in display.values():
        if isinstance(value, dict) and value.get("name"):
            return value.get("name", ""), value.get("description", "")
    return entry.get("identifier", ""), ""


def read_installed(extensions_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """扫描已安装的第三方扩展，返回 ``identifier -> extension.json``。"""
    directory = extensions_dir or default_extensions_dir()
    installed: dict[str, dict[str, Any]] = {}
    if not directory.is_dir():
        return installed
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.startswith("__"):
            continue
        manifest = child / "extension.json"
        if not manifest.is_file():
            continue
        data = _read_json(manifest)
        if not isinstance(data, dict) or data.get("identifier") != child.name:
            continue
        installed[child.name] = data
    return installed


def search(index: dict[str, Any], keyword: str, language: str | None = None,
           installed: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """按关键字搜索索引，匹配标识、作者与任意语言的展示文本。"""
    installed = installed or {}
    needle = (keyword or "").strip().lower()
    results: list[dict[str, Any]] = []
    for entry in (index.get("extensions") or {}).values():
        latest = entry.get("latest")
        if not latest:
            continue
        names = [str(entry.get("identifier", "")), str(entry.get("author", ""))]
        for value in (entry.get("display") or {}).values():
            if isinstance(value, dict):
                names.extend(str(value.get(key, "")) for key in ("name", "description"))
        if needle and not any(needle in text.lower() for text in names):
            continue
        name, description = display_text(entry, language)
        current = installed.get(str(entry.get("identifier")), {}).get("version")
        results.append({
            "identifier": entry.get("identifier", ""),
            "name": name,
            "description": description,
            "author": entry.get("author", ""),
            "latest": latest,
            "capabilities": list(entry.get("capabilities") or []),
            "installed_version": current,
            "upgradable": bool(current and current != latest),
        })
    results.sort(key=lambda item: item["identifier"].lower())
    return results


def resolve(index: dict[str, Any], identifier: str,
            version: str | None = None) -> ResolvedExtension:
    """在索引中解析扩展及其目标版本。"""
    if not _IDENTIFIER_RE.match(identifier or ""):
        raise MarketError(f"扩展标识 '{identifier}' 格式不正确")
    entry = (index.get("extensions") or {}).get(identifier)
    if not isinstance(entry, dict):
        raise MarketError(f"索引中没有扩展 '{identifier}'")
    versions = entry.get("versions") or {}
    if version:
        if version not in versions:
            raise MarketError(f"扩展 '{identifier}' 没有版本 '{version}'")
        info = versions[version]
        if info.get("yanked"):
            raise MarketError(f"扩展 '{identifier}' 的版本 '{version}' 已下架")
    else:
        version = entry.get("latest")
        if not version or version not in versions:
            raise MarketError(f"扩展 '{identifier}' 没有可安装的版本")
        info = versions[version]
    return ResolvedExtension(
        identifier=identifier,
        version=str(version),
        info=dict(info),
    )


def _version_key(text: str) -> tuple[tuple[int, ...], tuple[int, int, int]]:
    """把版本号转成可比较的键（PEP 440 的简化子集）。"""
    text = str(text).strip().lower().lstrip("v")
    match = re.match(r"^(\d+(?:\.\d+)*)(.*)$", text)
    if not match:
        return (0, 0, 0, 0), (0, 0, 0)
    release = [int(part) for part in match.group(1).split(".")]
    release = (release + [0, 0, 0, 0])[:4]
    suffix = match.group(2)
    if not suffix:
        return tuple(release), (1, 0, 0)
    cleaned = suffix.lstrip(".-_+")
    pre_match = re.match(r"^(dev|alpha|a|beta|b|rc|c|pre|preview)(\d*)", cleaned)
    if pre_match:
        order = {"dev": 0, "a": 1, "alpha": 1, "b": 2, "beta": 2,
                 "c": 3, "rc": 3, "pre": 3, "preview": 3}
        return tuple(release), (0, order[pre_match.group(1)], int(pre_match.group(2) or 0))
    if cleaned.startswith(("post", "rev")):
        return tuple(release), (2, 0, 0)
    return tuple(release), (0, 0, 0)


def _fallback_satisfies(version: str, spec: str) -> bool:
    """在缺少 ``packaging`` 时使用的版本范围检查。"""
    current = _version_key(version)
    for clause in spec.split(","):
        clause = clause.strip()
        if not clause:
            continue
        match = re.match(r"^(>=|<=|==|!=|~=|>|<)?\s*(.+)$", clause)
        if not match:
            return False
        operator = match.group(1) or "=="
        target_text = match.group(2).strip()
        if target_text.endswith(".*") and operator in ("==", "!="):
            prefix = target_text[:-2]
            prefix_key = _version_key(prefix)
            matched = current[0][:len(prefix_key[0])] == prefix_key[0]
            if (operator == "==") != matched:
                return False
            continue
        if operator == "~=":
            target = _version_key(target_text)
            if not (current >= target):
                return False
            release = target[0]
            upper = list(release)
            index = max(len(target_text.split(".")) - 2, 0)
            upper[index] += 1
            for position in range(index + 1, len(upper)):
                upper[position] = 0
            if not (current[0] < tuple(upper)):
                return False
            continue
        target = _version_key(target_text)
        if operator == ">=" and not current >= target:
            return False
        if operator == "<=" and not current <= target:
            return False
        if operator == ">" and not current > target:
            return False
        if operator == "<" and not current < target:
            return False
        if operator == "==" and not current == target:
            return False
        if operator == "!=" and not current != target:
            return False
    return True


def satisfies(version: str, spec: str) -> bool:
    """检查版本是否满足 PEP 440 风格的范围表达式。"""
    spec = (spec or "").strip()
    if not spec:
        return True
    try:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version
    except Exception:
        return _fallback_satisfies(version, spec)
    try:
        return Version(str(version)) in SpecifierSet(spec)
    except Exception:
        return _fallback_satisfies(version, spec)


def check_compatible(resolved: ResolvedExtension, current: str = VERSION) -> None:
    """检查扩展与当前 SRA、扩展 API 的兼容性。"""
    sra_spec = str(resolved.info.get("sra", "")).strip()
    if sra_spec and not satisfies(current, sra_spec):
        raise MarketError(f"扩展要求 SRA {sra_spec}，当前版本 {current}")
    extension_api = resolved.info.get("extension_api")
    if isinstance(extension_api, int) and extension_api > EXTENSION_API:
        raise MarketError(f"扩展要求扩展 API {extension_api}，当前仅支持 {EXTENSION_API}")


def build_download_url(url: str, proxy: str | None = None) -> str:
    """返回实际下载地址；指定代理时把产物 URL 拼在代理前缀之后。"""
    if not str(url).lower().startswith("https://"):
        raise MarketError("扩展产物必须使用 HTTPS 地址")
    if not proxy:
        return url
    prefix = str(proxy).strip().rstrip("/")
    if not prefix:
        return url
    if not prefix.lower().startswith(("http://", "https://")):
        raise MarketError("代理地址必须以 http:// 或 https:// 开头")
    return f"{prefix}/{url}"


def download_artifact(url: str, *, timeout: float = 30.0,
                      proxy: str | None = None) -> bytes:
    """下载扩展产物，只允许 HTTPS 直链；``proxy`` 为下载地址前缀。"""
    request = urllib.request.Request(build_download_url(url, proxy),
                                     headers={"User-Agent": f"SRACore/{VERSION}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_ARCHIVE_SIZE + 1)
    if len(data) > MAX_ARCHIVE_SIZE:
        raise MarketError("扩展产物体积超过限制")
    return data


def verify_artifact(data: bytes, resolved: ResolvedExtension) -> None:
    """校验产物大小与 SHA-256。"""
    expected_size = resolved.info.get("size")
    if isinstance(expected_size, int) and len(data) != expected_size:
        raise MarketError(f"扩展产物大小不匹配（期望 {expected_size}，实际 {len(data)}）")
    expected_hash = str(resolved.info.get("sha256", "")).lower()
    actual_hash = hashlib.sha256(data).hexdigest()
    if expected_hash and actual_hash != expected_hash:
        raise MarketError("扩展产物校验失败，已拒绝安装")


def _safe_parts(name: str, identifier: str) -> tuple[str, ...]:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise MarketError(f"压缩包包含绝对路径：{name}")
    parts = tuple(part for part in normalized.split("/") if part not in ("", "."))
    if any(part == ".." for part in parts):
        raise MarketError(f"压缩包包含不安全路径：{name}")
    # Windows 会静默去掉路径段末尾的点和空格（``tool.exe.`` 落盘为 ``tool.exe``），
    # 按原始名比较即可拒绝这类绕过后缀/目录白名单的写法
    if any(part != part.rstrip(" .") for part in parts):
        raise MarketError(f"压缩包包含不安全路径：{name}")
    if len(normalized) > MAX_PATH_LENGTH:
        raise MarketError(f"压缩包路径过长：{name}")
    if not parts or parts[0] != identifier:
        raise MarketError(f"压缩包必须包含单一顶层目录 '{identifier}'")
    return parts


def _validate_member(info: zipfile.ZipInfo, identifier: str) -> tuple[str, ...]:
    if info.is_dir():
        _safe_parts(info.filename, identifier)
        return ()
    mode = info.external_attr >> 16
    if mode and stat.S_ISLNK(mode):
        raise MarketError(f"压缩包包含符号链接：{info.filename}")
    parts = _safe_parts(info.filename, identifier)
    if any(part in BANNED_DIRECTORIES for part in parts):
        raise MarketError(f"压缩包包含禁止的目录：{info.filename}")
    if Path(parts[-1]).suffix.lower() in BANNED_SUFFIXES:
        raise MarketError(f"压缩包包含禁止的文件类型：{info.filename}")
    return parts


def _extract_archive(data: bytes, resolved: ResolvedExtension, staging_root: Path) -> Path:
    """校验并解压到 ``staging_root/<identifier>``，返回该目录。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise MarketError(f"扩展产物不是有效的 zip：{error}") from error

    members = archive.infolist()
    if len(members) > MAX_ARCHIVE_FILES:
        raise MarketError(f"压缩包文件数超过限制（{len(members)}）")
    if sum(member.file_size for member in members) > MAX_UNCOMPRESSED_SIZE:
        raise MarketError("压缩包解压后体积超过限制")

    staging = staging_root / resolved.identifier
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)

    try:
        for member in members:
            parts = _validate_member(member, resolved.identifier)
            if not parts:
                continue
            destination = staging.joinpath(*parts[1:])
            try:
                destination.resolve().relative_to(staging.resolve())
            except ValueError as error:
                raise MarketError(f"压缩包包含不安全路径：{member.filename}") from error
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, open(destination, "wb") as target:
                shutil.copyfileobj(source, target)
    except MarketError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as error:
        # 落盘阶段的 OSError/BadZipFile 等同样要转换成可展示的市场错误，
        # 否则会穿透调用方只捕获 MarketError 的逻辑
        shutil.rmtree(staging, ignore_errors=True)
        raise MarketError(f"解压扩展产物失败：{error}") from error
    finally:
        archive.close()

    if not (staging / "__init__.py").is_file():
        shutil.rmtree(staging, ignore_errors=True)
        raise MarketError(f"扩展包缺少 __init__.py：{resolved.identifier}")
    manifest = _read_json(staging / "extension.json")
    if not isinstance(manifest, dict):
        shutil.rmtree(staging, ignore_errors=True)
        raise MarketError(f"扩展包缺少 extension.json：{resolved.identifier}")
    for field, expected in (("identifier", resolved.identifier),
                            ("version", resolved.version)):
        if str(manifest.get(field, "")) != str(expected):
            shutil.rmtree(staging, ignore_errors=True)
            raise MarketError(f"扩展包 {field} 与索引不一致：{manifest.get(field)}")
    return staging


def install_package(resolved: ResolvedExtension, *, extensions_dir: Path | None = None,
                    downloader: Downloader | None = None,
                    current_version: str = VERSION,
                    proxy: str | None = None) -> InstalledPackage:
    """下载并原子安装扩展包；失败时保持原有目录不变。"""
    check_compatible(resolved, current_version)

    directory = extensions_dir or default_extensions_dir()
    staging_root = directory / "__staging__"
    backup_root = directory / "__backup__"
    staging_root.mkdir(parents=True, exist_ok=True)
    backup_root.mkdir(parents=True, exist_ok=True)

    try:
        url = str(resolved.info.get("download", ""))
        if downloader is None:
            data = download_artifact(url, proxy=proxy)
        else:
            data = downloader(build_download_url(url, proxy) if proxy else url)
    except MarketError:
        raise
    except Exception as error:
        raise MarketError(f"下载扩展产物失败：{error}") from error
    verify_artifact(data, resolved)
    staging = _extract_archive(data, resolved, staging_root)

    target = directory / resolved.identifier
    backup: Path | None = None
    try:
        if target.exists():
            backup = backup_root / resolved.identifier
            if backup.exists():
                shutil.rmtree(backup)
            shutil.move(str(target), str(backup))
        shutil.move(str(staging), str(target))
    except Exception as error:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup is not None and backup.exists() and not target.exists():
            shutil.move(str(backup), str(target))
        raise MarketError(f"写入扩展目录失败：{error}") from error

    return InstalledPackage(
        identifier=resolved.identifier,
        version=resolved.version,
        target=target,
        backup=backup,
    )


def finalize_install(package: InstalledPackage) -> None:
    """安装成功、扩展注册确认后删除备份。"""
    if package.backup is not None and package.backup.exists():
        shutil.rmtree(package.backup, ignore_errors=True)


def rollback_install(package: InstalledPackage) -> None:
    """安装失败时恢复安装前的目录状态。"""
    if package.target.exists():
        shutil.rmtree(package.target, ignore_errors=True)
    if package.backup is not None and package.backup.exists():
        shutil.move(str(package.backup), str(package.target))


def remove_installed(identifier: str, *, extensions_dir: Path | None = None) -> bool:
    """删除已安装的扩展目录及其备份，返回是否确实删除了目录。"""
    directory = extensions_dir or default_extensions_dir()
    target = directory / identifier
    backup = directory / "__backup__" / identifier
    removed = False
    if target.is_dir():
        shutil.rmtree(target)
        removed = True
    if backup.is_dir():
        shutil.rmtree(backup, ignore_errors=True)
    return removed


def find_updates(index: dict[str, Any], *, extensions_dir: Path | None = None,
                 current_version: str = VERSION,
                 language: str | None = None) -> list[dict[str, Any]]:
    """列出已安装且存在新版本的扩展。"""
    installed = read_installed(extensions_dir)
    updates: list[dict[str, Any]] = []
    for identifier, manifest in installed.items():
        entry = (index.get("extensions") or {}).get(identifier)
        if not isinstance(entry, dict) or not entry.get("latest"):
            continue
        latest = str(entry["latest"])
        current = str(manifest.get("version", ""))
        if current == latest:
            continue
        info = (entry.get("versions") or {}).get(latest) or {}
        if info.get("yanked"):
            continue
        try:
            check_compatible(ResolvedExtension(identifier, latest, info), current_version)
        except MarketError:
            continue
        name, _ = display_text(entry, language)
        updates.append({
            "identifier": identifier,
            "name": name,
            "installed_version": current,
            "latest": latest,
        })
    updates.sort(key=lambda item: item["identifier"].lower())
    return updates
