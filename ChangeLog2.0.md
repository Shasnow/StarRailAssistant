### 主要更新内容:

未发布：
- 安装和升级时可点击「什么是 LZX？」查看压缩原理、实测节省的磁盘空间及识别耗时对比。
- 安装版可从 Windows「已安装的应用」中选择「修改」，查看 LZX 节省的空间、开启或关闭压缩，无需重装。直接运行维护程序也可选择修复或卸载。
- Windows 安装和升级向导新增实验性 LZX 压缩选项，可减少安装后的磁盘占用。系统或目标磁盘不支持时，向导会禁用该选项并说明原因。
- 优化 Windows 安装包的压缩方式，减少下载体积，安装内容保持不变。

2.29.0:
- 全新安装向导支持简体中文、英语和俄语，可创建桌面快捷方式、配置 PATH，自动检测并按需安装 .NET 10 运行时，也支持命令行静默安装、指定目录与记录日志。
- 支持安装版原地升级和便携版更新。安装或升级时可查看进度，确认取消期间会暂停，选择取消后恢复本次替换的文件。
- 新增独立卸载向导，默认保留个人配置和缓存，也可选择一并清理。卸载提交前可暂停或取消，日志会保留。
- 安装版在应用内更新或重新安装最新版后会同步卸载清单，卸载时也能移除更新新增的程序文件。
- 新增原生云游戏管理页，支持账户管理、登录验证、钱包查询和实时控制；保留 WebUI 入口。
- 云端设置按账户保存，CloudDirect 会话强制启用自动战斗与倍速。
- 移除云游戏连接 90 秒等待上限，排队期间可持续等待，停止任务或断开会取消排队。
- 桌面端和 WebUI 可为每份任务配置指定云直连账户，留空时使用当前账户。
- 控制台页「标准输出」新增精简 / 详细显示模式
- 开拓力任务清单支持拖拽调整任务顺序
- 新增任务开始快捷键（默认 F10），可在设置中修改；

### 问题修复：

- 修复桌面端未识别公共桌面快捷方式、安装后再次提示创建快捷方式的问题。

- 修复抽卡资源预测在未识别到背包星琼数量时仍按 0 星琼生成报告的问题。
- 修复桌面端启动游戏任务配置页内容超出窗口时无法滚动、导致账号密码输入框不可见的问题。
- 修复启动游戏任务在游戏已启动但处于其他页面时误报「未知游戏状态」导致任务失败的问题，并在游戏已处于游戏内时跳过启动与登录直接继续。
- 修复启动游戏任务失败（包括执行异常）会导致同配置后续任务不再执行的问题。
- 修复云登录替换确认、验证码处理及货币战争云端拖动等问题。
- 修复货币战争进入对局后节点处理完成、商店未收起时即读取备战席，以及节点弹层延迟或准备阶段模板失配导致识别与接管流程卡住的问题。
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
