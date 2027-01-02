# StarRailAssistant 安装器

## 构建发布包

在 Windows x64 上使用 Rust stable、MSVC 和 Windows SDK。资源编译器优先使用 `rc.exe`，缺失时尝试 `windres`。

先按仓库的打包流程生成完整的 `StarRailAssistant_v<版本>.zip`。激活 Python 虚拟环境后，从仓库根目录运行以下命令。

```powershell
pwsh -File ./setup/build-installer.ps1
```

输出为 `setup/output/StarRailAssistant_v<版本>_Setup.exe`。脚本先编译 `setup/uninstall`，使用 Python 标准库将 ZIP 内的文件和卸载器一起压成 LZMA2 固实流。独立发布的 ZIP 保持不变。可通过 `-Archive` 和 `-OutputDirectory` 覆盖输入文件和输出目录。直接执行 `cargo build` 只会生成程序主体，不包含安装数据，不能单独发布。

构建脚本从 `package.json` 读取版本，核对完整包内的 `SRACore/util/const.py` 和 CI 传入的 `-Version`。`build.rs` 保留显示版本的预发布后缀，例如 `v2.29.0-beta.1` 对应的 Windows 数字版本为 `2.29.0.0`。CI 上传前会核对安装包和四个 ZIP 的文件名，以及安装包的文件版本与产品版本。

构建时计算压缩流长度和 SHA-256，随后将压缩流追加到程序末尾。安装器校验后顺序解压到暂存区，便携模式跳过卸载器。构建后不要再追加数据。摘要用于检测文件损坏，不能代替发布者签名。

## 安装与升级

- 安装器所在目录有 `SRA.exe` 或 `SRA-cli.exe` 时，优先更新此目录。与已登记目录相同则按安装版升级，否则按便携版更新，不写注册表。安装器使用完整包，原先只有 CLI 的目录也会收到桌面文件。
- 其他情况下优先使用有效的机器级安装记录。新安装允许空目录树、与包内源码匹配的 CPython 缓存，以及 log 目录下的 .log 文件。保留日志，遇到其他文件或链接时中止并显示路径。安装版请求管理员权限，使用 Windows PowerShell 创建快捷方式、注册卸载项并按选项维护系统 PATH。
- 替换前检查安装数据、目标进程和空间。解压和替换阶段可以暂停或取消。提交系统设置后不能再取消。回退失败时，错误页会显示备份目录。异常断电或强制终止进程不会自动恢复。
- 升级覆盖同名文件，保留包外文件。卸载使用安装目录下的 `.sra-installed.json`，不会递归清空安装目录。旧版独有文件、Inno Setup 卸载文件和用户数据可能保留。
- 安装日志位于临时目录的 `SRA-Setup-*.log`。

安装版启动时尊重安装向导中的桌面快捷方式选择。设置页手动检查时同时查找个人和公共桌面上的 `SRA.lnk` 与 `StarRailAssistant.lnk`。

## 独立卸载器

安装版可通过 Windows 已安装的应用或安装目录内的 `SRA-uninstall.exe` 启动。卸载器验证注册位置、自身路径和清单。单独编译的开发副本不能直接卸载其他目录的程序。

确认页展示实际账户目录。默认保留个人数据。选择清理后仅处理该账户下 SRA 的 `settings.json`、`cache.json`、`configs` 和 `cache`。这些数据可能也被便携版使用。使用另一管理员账户提权时请核对确认页路径。

提交前，清单中的文件、对应源码的 __pycache__ 字节码与选中的个人数据先移入各自目录下的暂存区，可暂停或取消。注销失败时尝试恢复。注销成功后清理暂存文件，退出后删除卸载器自身和空的安装目录。提交后不可再取消，异常断电没有自动恢复机制。

## 可选运行时

向导检测 x64 的 Microsoft.NETCore.App 10.0 正式版。已安装时禁用选项，缺失时默认不勾选。也可用 `/DOTNET` 显式选择。提交前再次检测，仍缺失时从微软获取最新 10.0 正式版，验证 SHA-512 和发布者签名后安装，不自动重启。该步骤需要联网和管理员权限，便携版同样适用。下载或安装失败会回退 SRA 文件。运行时是系统共享组件，回退和卸载 SRA 均保留已装好的运行时。

## 命令行

安装器和卸载器均支持以下参数。用 `/?` 或 `/HELP` 查看列表，`/VERSION` 输出版本。PowerShell 中用 `Start-Process -Wait -PassThru` 等待完成并读取 ExitCode。

- `/SILENT` 仅显示进度，`/VERYSILENT` 不显示向导。请先阅读并接受 `setup/LICENSE` 再使用静默安装。两种模式均不启动应用，也不会跳过系统 UAC。
  两种静默模式下，安装失败时安装器均不弹出错误提示框，错误信息会输出到 `stderr`，并在启用日志时写入日志文件。进程返回非零退出码。
- `/SUPPRESSMSGBOXES` 抑制启动错误弹窗，`/NORESTART` 兼容原调用方式，程序不会主动重启。
- `/LANG=zh|en|ru` 指定界面语言。`/LOG` 在临时目录生成日志，`/LOG="C:\Temp\SRA.log"` 追加到指定文件，父目录须已存在。
- `/CLOSEAPPLICATIONS` 尝试正常关闭目标目录的 SRA 窗口。仍有进程运行时中止操作。

安装器支持 `/SP-` 跳过欢迎页，`/NOLAUNCH` 禁止完成后启动。用 `/DIR="D:\Apps\SRA"` 指定本地绝对路径，`/PORTABLE` 使用便携模式，首次便携安装必须指定目录。`/UPGRADE` 要求目标已有程序。安装版首次安装可用 `/TASKS=desktopicon,addtopath` 指定任务，或用 `/MERGETASKS=desktopicon,!addtopath` 调整默认选项（默认仅添加 PATH）。

安装版可从 Windows「已安装的应用」选择「修改」，或运行 `SRA-uninstall.exe --modify` 进入「修复」页。直接运行维护程序可以选择修复或卸载。`--uninstall` 直接进入卸载选项，原有静默卸载参数不变。`--modify` 不能与静默、卸载或清理个人数据参数一起使用。

「修复」目前提供实验性 LZX 存储管理。关闭 SRA 和相关后台进程后，可对安装清单里的程序文件开启或关闭 LZX，不会重装程序。显示的节省空间按 LZX 文件的逻辑长度与 Windows 报告的压缩大小之差计算，不含维护程序、清单自身、个人文件或其他压缩方式。操作按文件生效，如中途出错，请刷新状态后重试。便携版不注册维护程序。

卸载器仅在指定 `/REMOVEDATA` 时默认选中清理个人数据。静默卸载时此选项直接删除当前账户的 SRA 配置和缓存，可能影响便携版。系统静默卸载命令默认保留数据。

退出码 0 表示成功，1 表示参数、启动或静默执行失败，2 表示开始前退出，4 表示交互执行失败，5 表示执行中取消。

## 测试

在本目录执行以下命令。

```powershell
cargo test --release --locked
cargo test --manifest-path ../uninstall/Cargo.toml --target-dir target --release --locked
powershell.exe -NoProfile -NonInteractive -File tests/integration.ps1
```

Rust 测试使用临时文件并替换系统注册回调。PowerShell 测试使用随机 HKCU 子键、临时目录和独立的 PATH 测试值。发布前应在干净的 Windows 虚拟机上用完整安装包验证 UAC、旧版升级、启动程序和系统卸载。
