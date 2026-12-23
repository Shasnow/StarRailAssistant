### 主要更新内容:

2.28.2:
- 新增原生云游戏管理页，支持账户管理、登录验证、钱包查询和实时控制；保留 WebUI 入口。
- 云端设置按账户保存，CloudDirect 会话强制启用自动战斗与倍速。
- 修复云登录替换确认、验证码处理及货币战争云端拖动等问题。
- 移除云游戏连接 90 秒等待上限，排队期间可持续等待，停止任务或断开会取消排队。

2.28.1:
- 修复了清体力任务的自定义任务清单中存在空项或已失效副本时，启动即报 `KeyError` 崩溃的问题；现在会记录警告并跳过无效项。
- 修复了清体力任务资源“海妖残鳍”的文本错误。

2.28.0:
- 优化差分宇宙任务逻辑，增强稳定性，减少“撞墙”问题。
- 新增基于多模态大语言模型视觉的界面识别功能，能够更准确地识别游戏界面元素，但可能产生资金消耗。
- 货币战争刷开局改为独立开关，可与标准博弈、超频博弈自由组合。
- 货币战争新增高级设置，可跳过商店刷新、应用攻略、收集晶矿与装备穿戴。
- 货币战争购物逻辑调整：金币低于最低保留数量时不再进行升级。
- 启动游戏任务新增扫码登录方式，云游戏可打开二维码并等待扫码完成登录。
- 新增 `/api/cloudgame/qrcode` 接口，可直接获取云游戏扫码登录的二维码图片。
- 云游戏登录自动按配置名称记住登录态，多个配置对应多个账号，切换时无需重新登录。
- 设置页新增云游戏折叠面板，可配置浏览器、浏览器路径、无头模式与静音。
- 设置页叠加层改为分组配置，可分别控制叠加层整体开关，以及边框、调试信息与日志的显隐。
- 叠加层边框将在任务运行时切换为彩色旋转灯带，任务结束后变为暗红色，便于观察任务运行状态。
- 控制台页新增「标准输出」标签页，可查看后端 stdout 输出（含 `--json` 协议响应），与 stderr 日志分开展示；导出的日志包中同步包含 `stdout.log`。
- 控制台底部输入框迁移至命令面板：在命令面板（`Ctrl+Shift+P`）中以 `>` 开头即可执行后端命令，支持实时命令补全、上下键选择与历史命令记录。
- 新增错误上报：桌面端与后端发生未处理异常时自动上报到错误监控，并附带最近 100 条日志，便于快速定位崩溃问题。
- 扩展加载器支持目录名包含点的扩展包（如 `Publisher.Extension`），为后续扩展索引仓库与一键安装做准备。
- 新增扩展市场客户端命令：`extension search`、`extension install`、`extension update`（刷新索引）、`extension upgrade`（升级扩展）、`extension uninstall` 与 `extension list --upgradable`，支持索引缓存、产物校验、原子安装与失败回滚；`extension install/upgrade --proxy <前缀>` 可在下载产物时拼接代理地址。
- 桌面端扩展页新增“扩展市场”标签，支持搜索、安装、升级、卸载第三方扩展，并可填写下载代理。
- 扩展运行时标识统一为 `identifier`：装饰器参数改为 `@extension(identifier=...)`。
- 移除内置 HelloWorld 示例扩展，示例代码改由 sra-extensions 仓库的扩展仓库模板提供。

### 问题修复：

- 修复了差分宇宙任务在探索成功后，未正确结束对局的问题。
- 修复了差分宇宙任务在站点卡识别失败时无法判断站点类型的问题，改为按左上角 HUD 的站点名兜底。
- 修复了差分宇宙任务选择下一站点时把界面噪声（步数、贴图误识别）当成站点选项的问题。
- 修复了启用访问令牌认证后，WebUI 实时画面截图请求返回 401 的问题。
- 修复了云游戏在容器等默认英文环境部署时页面显示英文、导致识别失败的问题，现强制网页语言为简体中文。
- 修复了beta频道无法使用热更新的问题。
- 修复了云游戏模式下任务结束后浏览器进程不退出、长期占用数百 MB 内存的问题，现在任务与扩展全部结束并空闲 5 分钟后会自动释放浏览器进程。
- 修复了货币战争所选攻略文件不存在（如升级后自定义攻略未迁移）时任务直接报 `FileNotFoundError` 崩溃的问题，现在会记录警告并回退到默认攻略。
- 修复了启动游戏任务自动登录时，点击「其他账号」后页面尚未跳转就查找密码输入框、导致误报「未检测到登录界面输入框」而失败的问题；现在会等待并自动切换到「账号密码」登录页，并以「输入手机号/邮箱」账号框为判据、带重试地定位输入框后再填写账号密码。
- 修复了开启叠加层日志后，登录阶段改用屏幕截图时叠加层会遮挡游戏画面、导致 OCR 识别失败的问题；叠加层窗口现在不会被屏幕截图捕获（对用户仍然可见）。
- 修复了货币战争识别备战席时把空位背景误识别成「V」等单字符噪声、导致误判备战席已满并反复出售角色、最终任务失败的问题，现在会丢弃这类单字符片段。
- 修复了在控制台句柄失效（如终端被关闭、后端以管道方式启动）时退出交互式 CLI 会报 `OSError: [Errno 22] Invalid argument` 异常堆栈的问题，现在可以正常退出。
- 修复了设置自动保存与后端或上一次保存同时写入 `settings.json` 时提示文件被占用、并因未处理的后台异常导致程序崩溃的问题。
- 修复了在 IPv6 不可达的网络下刷新扩展索引耗时过长、桌面端命令在结果返回前误判超时的问题。
- 修复了云游戏多账号切换及强制重新登录时 Cookie 清理不彻底（`ltuid_v2`/`ltoken_v2`/`ltmid_v2` 名称拼写错误、未清理跨子域 Cookie 与前端存储，且强制重登/未保存登录态账号仍检测「已登录状态」）导致不同账号间串号、串 Cookie 的问题。

### 更新说明：

#### MLLM 视觉识别功能

新增基于多模态大语言模型（MLLM）视觉的界面识别功能，能够更准确地识别游戏界面元素，但可能产生资金消耗。

- 在高级设置-多模态视觉中开启并填写 API 端点（OpenAI Chat Completion 格式）和 API 密钥后，在部分场景下SRA将优先使用 MLLM 识别界面元素。
- 使用此功能将产生费用，在使用 DeepSeek-V4.1-Flash 模型时，单次调用的花费约为 0.002 元。

目前已在以下场景加入 MLLM 视觉识别功能：
- 差分宇宙中事件类站点识别事件画框。

### 发布包结构

- 主程序包（Full）：内嵌 Python 运行时 + 源码 + .NET 桌面端，开箱即用。
- 核心包（Core）：内嵌 Python 运行时 + 源码，不含桌面端。
- 轻量版（Lite）：仅源码与桌面端，需自行安装 Python 3.12 并执行 `pip install ".[standard]"`。

[已有 Mirror酱 CDK ？前往 Mirror酱 高速下载](https://mirrorchyan.com/zh/projects?rid=StarRailAssistant&source=sra-release)

下载说明: 
- [StarRailAssistant_v${VERSION}.zip](https://github.com/Shasnow/StarRailAssistant/releases/download/v${VERSION}/StarRailAssistant_v${VERSION}.zip) - 主程序包（推荐）
- [StarRailAssistant_v${VERSION}_Setup.exe](https://github.com/Shasnow/StarRailAssistant/releases/download/v${VERSION}/StarRailAssistant_v${VERSION}_Setup.exe) - 主程序安装包（推荐）
- [StarRailAssistant_Core_v${VERSION}.zip](https://github.com/Shasnow/StarRailAssistant/releases/download/v${VERSION}/StarRailAssistant_Core_v${VERSION}.zip) - 核心包（内嵌 Python 3.12 运行时与源码）
- [StarRailAssistant_Lite_v${VERSION}.zip](https://github.com/Shasnow/StarRailAssistant/releases/download/v${VERSION}/StarRailAssistant_Lite_v${VERSION}.zip) - 轻量版（需要手动安装和配置 Python 环境）

需要安装 [.NET 桌面运行时 10.0](https://dotnet.microsoft.com/zh-cn/download/dotnet/10.0) 才能运行GUI界面。
主程序包与核心包已内置 Python 3.12 运行时，无需额外安装；轻量版需自行安装 Python 3.12
首次使用建议下载主程序包。
**看准文件名再下载！**
