# 扩展索引仓库设计

状态：M1（索引仓库）、M2（客户端安装）已实现
适用版本：SRA 2.28+

## 1. 目标

把“社区扩展向主仓库提交整个扩展 PR、并在主仓库长期维护”改为：

- 扩展源码留在作者自己的仓库，作者自行发布 Release；
- 独立索引仓库只接收**清单** PR，像 `winget-pkgs` 一样做自动校验与人工审核；
- SRA 客户端只读取生成后的 `index.json`，按需安装到唯一的 `extensions/` 目录；
- 主仓库不再维护社区扩展，内置扩展保持现状。

非目标：

- 不做扩展沙箱，扩展仍是进程内 Python 代码；
- 不镜像扩展产物，下载直连作者提供的 HTTPS 地址；
- 不引入第二个扩展根目录，运行时只扫描 `extensions/`。

## 2. 与 winget-pkgs 的对应关系

| winget-pkgs | 本方案 |
|---|---|
| `manifests/<首字母>/<Publisher>/<Package>/<Version>/` | 同结构，`<Publisher>/<Extension>/<Version>/extension.json` |
| `PackageIdentifier = Publisher.Package` | `identifier = Publisher.Extension` |
| 多文件 YAML 清单 | 单文件 JSON，避免运行时引入 YAML 依赖 |
| `wingetcreate` 生成/更新清单 | `scripts/submit.py` |
| URL、SHA256、Schema 校验 | 同左，另加 Python 静态检查与导入冒烟 |
| `Validation-*` / `Moderator-*` 标签 | 同左 |
| CDN 索引，客户端不 clone 仓库 | R2 上的 `index.json` |
| 可信发布者自动合并 | 同左，条件更严格 |

## 3. 总体结构

```text
作者仓库 ──Release zip(sha256)──┐
                               ├─> 索引仓库 PR ─> CI 校验 ─> 合并
                               │                              │
                               │                    publish-index.yml
                               │                              │
                               │                    R2: /extensions/v1/index.json
                               │                              │
                               └──── 下载产物 <──── SRA 客户端 ─┘
                                                     │
                                              extensions/<identifier>/
```

索引仓库建议命名：`StarRailAssistant/sra-extensions`。

## 4. 索引仓库结构

```text
sra-extensions/
├── manifests/
│   └── y/
│       └── YukkiSSYB/
│           └── CurrencyWarsPlus/
│               ├── plusv1/
│               │   └── extension.json
│               └── 1.0.0/
│                   ├── extension.json
│                   └── status.json        # 可选，yank/废弃状态
├── schemas/
│   └── extension.schema.json
├── reserved-ids.json                      # 内置扩展裸 id 清单，第三方 id 带点不会冲突
├── scripts/
│   ├── validate.py
│   ├── generate_index.py
│   └── submit.py
├── .github/
│   ├── workflows/
│   │   ├── validate.yml
│   │   └── publish-index.yml
│   ├── ISSUE_TEMPLATE/extension-request.yml
│   └── labeler.yml
├── CODEOWNERS
├── CONTRIBUTING.md
├── SECURITY.md
└── README.md
```

路径规则：

```text
manifests/<identifier 首字符小写>/<Publisher>/<Extension>/<Version>/extension.json
```

- 版本目录一旦合并不可修改，只能新增版本目录；
- 旧版本永久保留，用于回滚、审计和精确安装；
- 元数据修正（描述、链接）允许改，但 `artifact.sha256` 与版本目录不允许改。

## 5. 清单规范

### 5.1 命名规则

| 字段 | 规则 |
|---|---|
| `identifier` | `Publisher.Extension`，只允许一个点；每段 `^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$` |
| 目录名 | 与 `identifier` 完全一致，允许包含点 |
| `version` | 不透明字符串，`^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$`，目录名必须完全一致 |

`version` 不参与排序；新旧顺序由 `published_at` 决定，避免 `plusv1` 这类非 SemVer 版本无法比较。

### 5.2 安装目录

```python
# identifier: YukkiSSYB.CurrencyWarsPlus
target = Path("extensions") / identifier
# -> extensions/YukkiSSYB.CurrencyWarsPlus/
```

目录名直接使用 `identifier`。目录名含点时无法按 `extensions.<目录名>` 常规导入，加载器对这类目录改用
`importlib.util.spec_from_file_location` 以扁平模块名加载，并在重载时按目录重建 spec；包内相对导入
（`from . import helper`）和 `_resolve_package_dir()` 都已适配。

内置扩展不受影响，继续使用各自的 id 作为 `extensions/<id>/` 目录名。

### 5.3 字段说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `schema_version` | 是 | 固定 `1` |
| `identifier` | 是 | 索引唯一键，安装目录名与它一致 |
| `version` | 是 | 版本标签，与目录名一致 |
| `display` | 是 | 按语言的展示名/说明，至少一种语言 |
| `author` | 是 | 作者或组织名 |
| `license` | 是 | SPDX 标识 |
| `homepage` | 否 | 项目地址 |
| `artifact.url` | 是 | HTTPS 直链，建议 GitHub Release 资产 |
| `artifact.sha256` | 是 | zip 原始字节的 SHA-256，小写十六进制 |
| `artifact.size` | 是 | zip 字节数 |
| `compatibility.sra` | 是 | PEP 440 版本范围，例如 `>=2.24.1,<3.0.0` |
| `compatibility.extension_api` | 是 | 扩展 API 版本，当前为 `1` |
| `compatibility.python` | 否 | 默认 `3.12` |
| `capabilities` | 是 | 权限声明，见第 9 节 |
| `python_dependencies` | 否 | 默认空数组；内置运行时没有 pip，非空必须 vendor |
| `release_notes` | 否 | 英文/中文均可，最多 2000 字 |
| `published_at` | 是 | ISO 8601，新版本必须不早于上一版本 |

### 5.4 示例

```json
{
  "schema_version": 1,
  "identifier": "YukkiSSYB.CurrencyWarsPlus",
  "version": "plusv1",
  "display": {
    "zh-CN": {
      "name": "货币战争优化版",
      "description": "货币战争自动战斗与策略增强"
    },
    "en-US": {
      "name": "Currency Wars Plus",
      "description": "Automated currency wars with strategy support"
    }
  },
  "author": "YukkiSSYB",
  "license": "AGPL-3.0-or-later",
  "homepage": "https://github.com/YukkiSSYB/CurrencyWarsPlus",
  "artifact": {
    "url": "https://github.com/YukkiSSYB/CurrencyWarsPlus/releases/download/plusv1/CurrencyWarsPlus-plusv1.zip",
    "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "size": 7340032
  },
  "compatibility": {
    "sra": ">=2.24.1,<3.0.0",
    "extension_api": 1,
    "python": "3.12"
  },
  "capabilities": ["operator", "filesystem", "network"],
  "python_dependencies": [],
  "release_notes": "同步上游 v2.24.1，修复商店识别。",
  "published_at": "2026-12-03T10:00:00Z"
}
```

### 5.5 JSON Schema

`schemas/extension.schema.json`：

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://resource.starrailassistant.top/extensions/schemas/extension.schema.json",
  "title": "SRA extension manifest",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "schema_version", "identifier", "version",
    "display", "author", "license", "artifact", "compatibility",
    "capabilities", "published_at"
  ],
  "properties": {
    "schema_version": { "const": 1 },
    "identifier": {
      "type": "string",
      "pattern": "^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*\\.[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$"
    },
    "version": {
      "type": "string",
      "pattern": "^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$"
    },
    "display": {
      "type": "object",
      "minProperties": 1,
      "propertyNames": { "enum": ["zh-CN", "en-US", "ru-RU"] },
      "additionalProperties": {
        "type": "object",
        "additionalProperties": false,
        "required": ["name"],
        "properties": {
          "name": { "type": "string", "minLength": 1, "maxLength": 80 },
          "description": { "type": "string", "maxLength": 500 }
        }
      }
    },
    "author": { "type": "string", "minLength": 1, "maxLength": 80 },
    "license": { "type": "string", "minLength": 1 },
    "homepage": { "type": "string", "format": "uri" },
    "artifact": {
      "type": "object",
      "additionalProperties": false,
      "required": ["url", "sha256", "size"],
      "properties": {
        "url": { "type": "string", "format": "uri", "pattern": "^https://" },
        "sha256": { "type": "string", "pattern": "^[a-f0-9]{64}$" },
        "size": { "type": "integer", "minimum": 1, "maximum": 20971520 }
      }
    },
    "compatibility": {
      "type": "object",
      "additionalProperties": false,
      "required": ["sra", "extension_api"],
      "properties": {
        "sra": { "type": "string", "minLength": 1 },
        "extension_api": { "type": "integer", "minimum": 1 },
        "python": { "type": "string", "default": "3.12" }
      }
    },
    "capabilities": {
      "type": "array",
      "uniqueItems": true,
      "items": {
        "enum": ["operator", "filesystem", "network", "subprocess", "notification"]
      }
    },
    "python_dependencies": {
      "type": "array",
      "items": { "type": "string" },
      "default": []
    },
    "release_notes": { "type": "string", "maxLength": 2000 },
    "published_at": { "type": "string", "format": "date-time" }
  }
}
```

## 6. 索引生成与分发

### 6.1 生成规则

- 遍历 `manifests/**/extension.json`，按 `identifier` 聚合；
- `latest` 取 `published_at` 最大的非 yank 版本；
- `status.json` 中 `yanked: true` 的版本仍保留在 `versions` 中并标记，客户端默认不选；
- `deprecated` 字段用于迁移提示，例如 `"deprecated": "NewPublisher.NewName"`；
- 生成后上传到 R2，路径固定：

```text
https://resource.starrailassistant.top/extensions/v1/index.json
```

后续规模变大再按首字母拆分 `y/<字母>.json`，客户端保持同一套解析逻辑。

### 6.2 索引示例

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-03T12:00:00Z",
  "extensions": {
    "YukkiSSYB.CurrencyWarsPlus": {
      "identifier": "YukkiSSYB.CurrencyWarsPlus",
      "display": {
        "zh-CN": { "name": "货币战争优化版", "description": "货币战争自动战斗与策略增强" }
      },
      "author": "YukkiSSYB",
      "latest": "plusv1",
      "capabilities": ["operator", "filesystem", "network"],
      "versions": {
        "plusv1": {
          "download": "https://github.com/YukkiSSYB/CurrencyWarsPlus/releases/download/plusv1/CurrencyWarsPlus-plusv1.zip",
          "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
          "size": 7340032,
          "sra": ">=2.24.1,<3.0.0",
          "extension_api": 1,
          "published_at": "2026-12-03T10:00:00Z",
          "yanked": false,
          "deprecated": null
        }
      }
    }
  }
}
```

### 6.3 缓存

- 客户端缓存到 `%APPDATA%/SRA/cache/extensions/index.json`（Linux `~/.config/SRA/cache/extensions/`）；
- 请求带 `If-None-Match`，服务端返回 `ETag`；
- 默认 TTL 24 小时，`extension update` 强制刷新索引，其他命令可用 `--refresh` 提前刷新；
- 网络失败时回退到缓存，并在日志中提示索引可能过期；
- 可用环境变量 `SRA_EXTENSION_INDEX_URL` 覆盖索引地址，便于镜像部署与本地测试。

## 7. 提交与审核流程

### 7.1 作者流程

1. 在作者仓库完成开发，发布不可变 Release，记录 zip 的 sha256 与大小；
2. 运行 `python scripts/submit.py --release-url <url>` 生成清单草稿；
3. fork 索引仓库，新增 `manifests/.../<version>/extension.json`，提 PR；
4. 根据 CI 评论修复清单，等待审核合并。

`submit.py` 做三件事：下载产物、计算 sha256/size、根据作者输入生成清单骨架；它不代替人工填写兼容范围和权限声明。

### 7.2 PR 标签

| 标签 | 触发 |
|---|---|
| `New-Package` | 新 identifier |
| `Update` | 已有 identifier 新增版本 |
| `Metadata` | 只改描述/链接 |
| `Validation-Passed` | 全部必需检查通过 |
| `Validation-Failed` | 任一检查失败 |
| `Needs-Author-Feedback` | 需要作者补充信息 |
| `Moderator-Approved` | 审核通过 |
| `Moderator-Rejected` | 审核拒绝 |
| `Auto-Merge` | 满足自动合并条件 |
| `Publisher-Verified` | 发布者已验证 |
| `Yank` | 下架请求 |

### 7.3 CI 校验

`validate.yml` 在 PR 修改 `manifests/**` 时运行。伪代码：

```python
for path in changed_manifest_paths(pr):
    m = load_json(path)

    # 1. Schema 与路径
    validate_schema(m, "schemas/extension.schema.json")
    expected = f"manifests/{m.identifier[0].lower()}/{m.identifier.replace('.', '/')}/{m.version}/extension.json"
    assert path == expected
    assert m.version == path.parent.name

    # 2. 标识与版本
    if new_package(m):
        assert not manifest_exists(m.identifier)
    else:
        assert previous_version_exists(m.identifier)
        assert m.published_at >= previous_published_at(m.identifier)

    # 3. 产物
    data = http_get(m.artifact.url, max_bytes=20 * 1024 * 1024)
    assert len(data) == m.artifact.size
    assert sha256(data) == m.artifact.sha256

    root = m.identifier
    entries = list_zip(data)
    assert single_top_level_dir(entries) == root
    assert safe_paths(entries)                  # 无绝对路径、无 ..、无符号链接
    assert not banned_files(entries)            # 无 .exe/.dll/.pyd/.pyc/__pycache__
    assert uncompressed_size(entries) <= 100 * 1024 * 1024
    assert len(entries) <= 5000

    inner = load_json(extract(entries, f"{root}/extension.json"))
    assert inner.identifier == m.identifier
    assert inner.version == m.version

    # 4. 静态检查
    compile_all(extract(entries, root))
    assert imports_are_allowed(root, allowed=stdlib + sra_modules + m.python_dependencies)

    # 5. 导入冒烟（隔离子进程/容器）
    run_in_clean_venv(sra_range_lower_bound(m.compatibility.sra), lambda:
        import_package(root) and
        extension_registry.has_id(m.identifier)
    )

label("Validation-Passed" if ok else "Validation-Failed")
```

要点：

- 第 5 步会执行扩展顶层代码，必须在隔离环境里跑，并限制超时与网络；
- 通过 `extension_registry.has_id()` 直接验证 `identifier` 已在代码中注册，比静态解析装饰器可靠；
- 产物不可达、hash 不匹配、格式非法都直接失败，不做降级。

### 7.4 自动合并

仅当同时满足：

- 是已有 identifier 的 `Update`；
- 提交者与上一版本的 `author`/发布者验证记录一致；
- `capabilities` 未增加；
- `python_dependencies` 仍为空或未变化；
- 校验全部通过。

新扩展、权限扩张、包名变更都必须人工审核。分支保护要求至少 1 名审核者，`Validation-*` 为必需检查。

## 8. 客户端安装流程

### 8.1 CLI

在现有 `extension list/run/schema/reload/stop/config` 基础上新增：

```text
extension search <keyword>
extension install <identifier>[@<version>]
extension update
extension upgrade [<identifier>|--all]
extension uninstall <identifier>
extension list --upgradable
extension pin <identifier> <version>
```

M2 已实现 `search`/`install`/`upgrade`/`uninstall`、`update`（刷新索引）以及 `list --upgradable`；`pin` 需要额外的
版本锁定文件，推迟到后续版本。所有命令均支持 `--json`，遵循 `{success,message,data}` 信封。

### 8.2 安装

```python
index = load_cached_index(refresh=flag)
entry = resolve(index, identifier, version)

if not SpecifierSet(entry.sra).contains(SRA_VERSION):
    fail("扩展要求 SRA {}，当前 {}".format(entry.sra, SRA_VERSION))

data = download(entry.download)
verify_sha256(data, entry.sha256)
verify_size(data, entry.size)

staging = EXTENSIONS / "__staging__" / identifier
extract_zip(data, staging)
validate_layout(staging, expected_root=identifier)

target = EXTENSIONS / identifier
if target.exists():
    backup = EXTENSIONS / "__backup__" / identifier
    move(target, backup)

move(staging, target)
ok = reload_extensions()
if not ok:
    remove(target)
    restore(backup)
    fail("安装失败，已回滚")
```

约束：

- `extensions/__staging__`、`extensions/__backup__` 以 `__` 开头，加载器会跳过；
- 配置无需迁移：`extensions.json` 按 `identifier` 存，目录变化不影响；
- 安装/升级前若该扩展正在运行，先停止；
- 安装/升级/卸载后不会自动重启目标扩展，需用户按需重新启用；
- 运行时 id 直接使用 `identifier`（`Publisher.Extension`），与内置扩展的裸 id（如 `CurrencyWarsPlus`）天然不冲突。

### 8.3 不镜像产物的处理

- 只接受 HTTPS 直链，建议作者使用 GitHub Release；
- 404 与 hash 不匹配分别报错：前者提示“产物已移除”，后者提示“校验失败，拒绝安装”；
- 客户端不自动换源，避免降级到不可信地址；
- 索引本身仍托管在 R2，不受此限制。

## 9. 安全与治理

### 9.1 权限声明

`capabilities` 只用于展示和审核，不是沙箱：

| 值 | 含义 |
|---|---|
| `operator` | 截图、点击、OCR、按键 |
| `filesystem` | 读写扩展目录以外的文件 |
| `network` | 发起网络请求 |
| `subprocess` | 启动外部进程 |
| `notification` | 发送通知 |

安装前必须展示权限，权限扩张的更新不能自动合并。

### 9.2 产物限制

| 项 | 限制 |
|---|---|
| zip 体积 | ≤ 20 MB |
| 解压后体积 | ≤ 100 MB |
| 文件数 | ≤ 5000 |
| 单路径长度 | ≤ 200 字符 |
| 禁止内容 | 绝对路径、`..`、符号链接、`.exe/.dll/.pyd/.pyc/__pycache__` |
| 依赖 | 必须为空或随包 vendor；发布版内嵌 Python 无 pip |

### 9.3 签名（可选，M3）

默认不做签名，依赖 HTTPS + 索引中的 sha256。若开放自动合并或需要防 CDN 篡改，再加 Ed25519：

- 私钥保存在索引仓库的 GitHub Actions Secret；
- `publish-index.yml` 生成 `index.json.sig`（对 `index.json` 原始字节签名，base64 输出）；
- SRA 内置公钥，拉索引后先验签，再使用其中的 sha256；
- 支持 `key_id` 轮换；公钥更新随 SRA 版本发布；
- 只签索引即可，正常安装链路不需要单独签扩展包。

客户端验签需要 `cryptography`，目前它只在 `server` 可选依赖中，启用签名时需加入核心依赖或内置纯 Python 实现。

### 9.4 发布者与下架

- `Publisher-Verified` 由维护者人工授予，要求 GitHub 账号与下载域名归属一致；
- `status.json` 可标记 `yanked`，客户端默认忽略，已安装用户收到升级提示；
- 恶意扩展走删除流程，保留 git 历史与安全公告；
- `license` 必填；扩展与 SRA 的 AGPL 许可兼容性由作者负责。

## 10. 与主仓库的集成

- 主仓库继续内置 `account_switch`、`currency_wars_plus` 等需要深度集成的扩展；
- `reserved-ids.json` 保留内置扩展的裸 id 作为文档；第三方 id 带点，不会冲突；
- 主仓库可选携带一份 `index.json` 快照，仅用于离线展示，不作为安装来源；
- 前端若增加“扩展市场”，需要同步扩展 `ExtensionInfo`（增加 `identifier`、`version`、`source`、`upgradable`）与 `/api/extensions` 契约，属于跨语言契约变更；
- 加载器已支持含点目录（spec 加载与自定义重载），`ExtensionConfigManager` 和 `reload_extensions()` 无需再改；新增的只有安装器与索引读取。

## 11. MVP 分期

| 阶段 | 交付 | 是否改 SRA 主仓库 |
|---|---|---|
| M1 | 索引仓库骨架、Schema、`validate.py`、`submit.py`、手动 PR、生成并托管 `index.json` | 否 |
| M2 | CLI `search/install/update/uninstall`、索引缓存、原子安装与回滚 | ✅ 已完成 |
| M3 | 自动合并、索引签名、市场 UI | 是（C#/WebUI） |
| M4 | 发布者验证、依赖 vendor 规范、导入冒烟强化 | 索引仓库为主 |

M1 完成后，社区扩展即可不再向主仓库提交源码 PR；M2 才解决普通用户的一键安装。

## 12. 待确认

- `reserved-ids.json` 是手工维护还是从主仓库 CI 同步；
- 索引仓库的首次审核人力与响应时限；
- 是否在 M2 就要求 `published_at` 单调递增，还是允许补发旧版本；
- 前端市场页是否与 M2 同期上线。
