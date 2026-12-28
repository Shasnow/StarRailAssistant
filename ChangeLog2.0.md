### 主要更新内容:

2.29.0:
- 新增原生云游戏管理页，支持账户管理、登录验证、钱包查询和实时控制；保留 WebUI 入口。
- 云端设置按账户保存，CloudDirect 会话强制启用自动战斗与倍速。
- 移除云游戏连接 90 秒等待上限，排队期间可持续等待，停止任务或断开会取消排队。
- 桌面端和 WebUI 可为每份任务配置指定云直连账户，留空时使用当前账户。
- 云游戏页面显示剩余时长；可按账户开启“优先使用云星币排队”，在免费排队预计超过 2 分钟或免费时长用尽时生效。
- 控制台页「标准输出」新增精简 / 详细显示模式
- 开拓力任务清单支持拖拽调整任务顺序
- 新增任务开始快捷键（默认 F10），可在设置中修改；自动演奏重置键调整为 F7。

### 问题修复：

- 修复云登录替换确认、验证码处理及货币战争云端拖动等问题。
- 云直连任务完成后自动退出云游戏，不登出账号；关机等操作仍按配置执行。
- 修复云直连启动任务时重复登录、退出时等待过久及正常退出误报错误的问题。
- 修复云直连日志等级异常，减少重复的按键和音视频日志，不再记录游戏数据正文。
- 控制通道恢复 TLS 证书校验；节点证书异常时回退到加密 RTC 数据通道。
- 修复桌面端云直连模式下无法选择任务云账户、WebUI 未检查云直连开关及任务页在云直连关闭时仍请求云服务的问题。
- 修复桌面端同一登录流程中的后续验证码未自动打开、选择无效云账户会断开当前连接及任务指定账户会改写全局当前账户的问题。
- 补充扫码登录依赖并完善打包运行时依赖检查。
- 修复云直连视频首帧未到时提前开始任务，以及断流后仍长时间等待识图的问题。
- 云直连视频停帧或传输中断时，最多自动重连原会话 3 次，任务等待新画面与输入恢复后继续；恢复失败会明确报错。
- 云账号绑定失效时明确报错，不再回退到其他账号。
- 修复云游戏设备信息查询回调；记录进服完成和外链请求，加载与账号退出等事件不执行额外操作。
- 修复 SRA 启动时游戏未启动或游戏重启后叠加层不再跟随游戏窗口的问题。
- 修复删除旧版可执行文件失败时在后台线程弹出错误提示、导致界面跨线程访问画刷而崩溃的问题。

### 更新说明：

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
