using System;
using System.Collections.Concurrent;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using Avalonia.Collections;
using Avalonia.Controls.Documents;
using Avalonia.Platform.Storage;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using Microsoft.Extensions.Logging;
using SRAFrontend.Data;
using SRAFrontend.Desktop.Models;
using SRAFrontend.Desktop.Services;
using SRAFrontend.Desktop.Utilities;
using SRAFrontend.Models;
using SRAFrontend.Services;
using SRAFrontend.Localization;

namespace SRAFrontend.Desktop.ViewModels;

public partial class ConsolePageViewModel : PageViewModel
{
    private const int MaxConsoleLines = 1000;

    /// <summary>单次仅渲染最近 N 行：解析虽有缓存，但 Run/LineBreak 分配与 TextBlock 布局开销随行数线性增长</summary>
    private const int MaxRenderedLines = 300;
    private readonly AppService _appService;
    private readonly IBackendService _backendService;
    private readonly CommonModel _commonModel;
    private readonly ConcurrentQueue<string> _consoleLines = new();
    private readonly ConcurrentQueue<string> _stdoutLines = new();

    private readonly string[] _levelPrefixes = ["TRACE", "DEBUG", "INFO", "WARN", "ERROR"];
    private readonly ILogger<ConsolePageViewModel> _logger;
    private readonly SettingsService _settingsService;

    [ObservableProperty]
    private AvaloniaList<bool> _filterOptions = [false, false, true, true, true]; // TRACE, DEBUG, INFO, WARN, ERROR

    /// <summary>标准输出精简模式：隐藏以 '{' 开头的后端 JSON 输出（仅本次会话生效）</summary>
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsDetailedStdout))]
    [NotifyPropertyChangedFor(nameof(StdoutLines))]
    private bool _isCompactStdout = true;

    /// <summary>标准输出详细模式（与精简模式互斥，仅用于单选绑定）</summary>
    public bool IsDetailedStdout
    {
        get => !IsCompactStdout;
        set
        {
            if (value) IsCompactStdout = false;
        }
    }

    [ObservableProperty] private bool _isExporting; // 日志导出进行中标志

    public ConsolePageViewModel(IBackendService backendService, SettingsService settingsService, AppService appService,
        CommonModel commonModel, ILogger<ConsolePageViewModel> logger, CommandPaletteService commandPalette) : base(
        PageName.Console, "\uEAE8")
    {
        _backendService = backendService;
        _settingsService = settingsService;
        _appService = appService;
        _commonModel = commonModel;
        _logger = logger;
        _backendService.Outputted += AddConsoleLine;
        _backendService.StandardOutputted += AddStdoutLine;
        _backendService.StartBackend(Arguments);
        FilterOptions.CollectionChanged += (_, _) => OnPropertyChanged(nameof(ConsoleLines));
        // 命令面板：导出日志
        commandPalette.Register(
            new PaletteCommand("console.exportLogs", Resources.ExportLogsText, PaletteCategory.Tools),
            () => ExportLogsCommand.Execute(null));
        commandPalette.Register(
            new PaletteCommand("developer.screenshot", Resources.DeveloperScreenshotText, PaletteCategory.Developer),
            () => _ = CaptureScreenshotAsync());
        commandPalette.Register(
            new PaletteCommand("developer.reloadTask", "开发人员：重载任务", PaletteCategory.Developer),
            () => _ = ReloadTasksAsync());
    }

    /// <summary>命令面板入口：保存一张游戏截图，失败时提示（命令面板不展示返回值）。</summary>
    private async Task CaptureScreenshotAsync()
    {
        try
        {
            var result = await _backendService.OperatorCallAsync("screenshot",
                new { save_path = $"{Environment.CurrentDirectory}/screenshot.png" });
            if (result is { Success: false })
            {
                _logger.LogError("Screenshot capture failed: {Message}", result.Message);
                _commonModel.ShowErrorToast(Resources.ScreenshotFailedError,
                    string.Format(Resources.Culture, Resources.UnexpectedErrorMessage, result.Message));
            }
        }
        catch (Exception e)
        {
            _logger.LogError(e, "Screenshot capture failed");
            _commonModel.ShowErrorToast(Resources.ScreenshotFailedError,
                string.Format(Resources.Culture, Resources.UnexpectedErrorMessage, e.Message));
        }
    }

    private async Task ReloadTasksAsync()
    {
        try
        {
            var result = await _backendService.SendInputAndWaitObjectAsync("task reload --json");
            if (result is { Success: false })
            {
                _logger.LogError("Task reload failed: {Message}", result.Message);
                _commonModel.ShowErrorToast("任务重载失败", result.Message);
                return;
            }
            _commonModel.ShowSuccessToast("任务重载成功", "已重新加载任务配置");
        }
        catch (Exception e)
        {
            _logger.LogError(e, "Task reload failed");
            _commonModel.ShowErrorToast("任务重载失败", e.Message);
        }
    }

    private string Arguments => Environment.GetCommandLineArgs().Length > 1
        ? string.Join(' ', Environment.GetCommandLineArgs()[1..].Select(arg => arg.Contains(' ') ? $"\"{arg}\"" : arg))
        : _settingsService.Settings.Advanced.BackendLaunchArgs;

    /// <summary>
    ///     当前可见日志渲染为着色行内集合（仅取最近 <see cref="MaxRenderedLines" /> 行，控制每帧分配与布局规模）：
    ///     黑底多色（按级别/时间戳着色），JSON 行自动缩进美化并按语法元素高亮。
    /// </summary>
    public InlineCollection ConsoleLines =>
        ConsoleLineFormatter.BuildInlines(_consoleLines.Where(IsLineVisible).TakeLast(MaxRenderedLines));

    /// <summary>
    ///     stdout 原始输出（CLI 普通输出与 --json 协议响应）单独渲染，不与 stderr 日志混排；
    ///     不受级别过滤影响，但按精简/详细模式过滤，同样只取最近 <see cref="MaxRenderedLines" /> 行。
    /// </summary>
    public InlineCollection StdoutLines =>
        ConsoleLineFormatter.BuildInlines(_stdoutLines.Where(IsStdoutLineVisible).TakeLast(MaxRenderedLines));

    /// <summary>精简模式隐藏以 '{' 开头的后端 JSON 输出（TrimStart 兼容保留前导缩进的行）</summary>
    private bool IsStdoutLineVisible(string line) =>
        !IsCompactStdout || !line.TrimStart().StartsWith('{');

    /// <summary>按已勾选的日志级别过滤单行（无任何级别标识的行默认保留）</summary>
    private bool IsLineVisible(string line)
    {
        // 检查是否匹配已勾选的级别（标识可能在任意位置，用 Contains）
        for (var i = 0; i < _levelPrefixes.Length; i++)
            // 勾选了该级别，且日志行包含对应标识 → 保留
            if (FilterOptions[i] && line.Contains(_levelPrefixes[i]))
                return true;
        // 保留无任何级别标识的日志（无匹配级别时默认保留）
        return !_levelPrefixes.Any(line.Contains);
    }

    private void AddConsoleLine(string line)
    {
        // 添加新行到队列末尾
        _consoleLines.Enqueue(line.Trim());
        // 超出最大行数时，移除最前面的旧行
        while (_consoleLines.Count > MaxConsoleLines)
            _consoleLines.TryDequeue(out _);
        // 触发UI更新
        OnPropertyChanged(nameof(ConsoleLines));
    }

    private void AddStdoutLine(string line)
    {
        // 只去掉行尾回车，保留前导缩进（表格/分级输出依赖对齐）
        _stdoutLines.Enqueue(line.TrimEnd('\r'));
        while (_stdoutLines.Count > MaxConsoleLines)
            _stdoutLines.TryDequeue(out _);
        OnPropertyChanged(nameof(StdoutLines));
    }

    /// <summary>命令面板执行后端命令前在「标准输出」页回显命令，便于区分相邻命令的结果。</summary>
    public void EchoCommand(string command)
    {
        AddStdoutLine($"> {command}");
    }

    [RelayCommand]
    private async Task RestartConsole()
    {
        _consoleLines.Clear();
        _stdoutLines.Clear();
        await _backendService.RestartBackendAsync(_settingsService.Settings.Advanced.BackendLaunchArgs);
    }

    [RelayCommand]
    private void StopConsole()
    {
        _backendService.StopBackend();
    }

    [RelayCommand]
    private async Task ExportLogsAsync()
    {
        if (App.TopLevelObject is null || IsExporting) return;

        // 1. 弹出保存路径选择器（含确认/取消），默认文件名 logs_YYYYMMDD_HHMMSS.zip
        var saveFile = await App.TopLevelObject.StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions
        {
            Title = Resources.ExportLogsText,
            SuggestedFileName = $"logs_{DateTime.Now:yyyyMMdd_HHmmss}",
            DefaultExtension = "zip",
            FileTypeChoices = [new FilePickerFileType(Resources.ZipArchiveText) { Patterns = ["*.zip"] }],
            ShowOverwritePrompt = true
        });
        if (saveFile is null) return; // 用户取消
        var targetPath = saveFile.Path.LocalPath;

        // 2. 收集日志并打包（后台线程执行，避免阻塞UI）
        IsExporting = true;
        _commonModel.ShowInfoToast(Resources.ExportingLogsMessage, Resources.LogCollectionMessage);
        try
        {
            var (consoleLines, frontendFiles, backendFiles) = await Task.Run(() => ExportLogsCore(targetPath));
            _logger.LogInformation(
                "Log export completed: {TargetPath} (console {Console} lines, frontend {Frontend} files, backend {Backend} files)",
                targetPath, consoleLines, frontendFiles, backendFiles);
            _commonModel.ShowSuccessToast(Resources.LogsExportedMessage,
                string.Format(Resources.Culture, Resources.SavedToFormat, targetPath));
        }
        catch (Exception e)
        {
            _logger.LogError(e, "日志导出失败: {TargetPath}", targetPath);
            _commonModel.ShowErrorToast(Resources.LogExportFailedError, string.Format(Resources.Culture, Resources.LogExportWriteErrorMessage, e.Message));
        }
        finally
        {
            IsExporting = false;
        }
    }

    /// <summary>
    ///     收集前端/后端/控制台日志，生成清单并压缩为ZIP
    /// </summary>
    /// <returns>(控制台行数, 前端文件数, 后端文件数)</returns>
    private (int ConsoleLines, int FrontendFiles, int BackendFiles) ExportLogsCore(string targetZipPath)
    {
        var stagingDir = Path.Combine(DataPath.TempDir, "log_export", DateTime.Now.ToString("yyyyMMdd_HHmmssfff"));
        try
        {
            Directory.CreateDirectory(stagingDir);

            // 1. 控制台日志（本页面捕获的后端实时输出）
            var lines = _consoleLines.ToArray();
            File.WriteAllLines(Path.Combine(stagingDir, "console.log"), lines, Encoding.UTF8);
            // 后端 stdout（CLI 普通输出与 --json 协议响应）单独成文件，便于对比 stderr 日志
            var stdoutLines = _stdoutLines.ToArray();
            File.WriteAllLines(Path.Combine(stagingDir, "stdout.log"), stdoutLines, Encoding.UTF8);

            // 2. AI 分析指引（内嵌的 AGENTS.md）
            WriteAnalysisGuide(stagingDir);

            // 3. 前端日志文件（Serilog 按天滚动，包含错误日志与操作日志）
            var frontendCount = CopyLogFiles(DataPath.FrontendLogsDir, Path.Combine(stagingDir, "frontend"));

            // 4. 后端日志文件
            var backendCount = CopyLogFiles(DataPath.BackendLogsDir, Path.Combine(stagingDir, "backend"));

            // 5. 导出清单（JSON）
            var manifest = new
            {
                exportedAt = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"),
                appVersion = AppSettings.Version,
                counts = new
                {
                    consoleLines = lines.Length, stdoutLines = stdoutLines.Length, frontendFiles = frontendCount,
                    backendFiles = backendCount
                },
                systemInfo = _appService.GetSystemInfo(),
                displays = App.TopLevelObject?.Screens?.All.Select(screen => new
                {
                    bounds = new { screen.Bounds.X, screen.Bounds.Y, screen.Bounds.Width, screen.Bounds.Height },
                    workingArea = new
                    {
                        screen.WorkingArea.X, screen.WorkingArea.Y, screen.WorkingArea.Width, screen.WorkingArea.Height
                    },
                    screen.Scaling,
                    screen.IsPrimary
                }),
                settings = new
                {
                    _settingsService.Settings.General
                }
            };
            File.WriteAllText(Path.Combine(stagingDir, "manifest.json"),
                JsonSerializer.Serialize(manifest,
                    new JsonSerializerOptions
                        { WriteIndented = true, PropertyNamingPolicy = JsonNamingPolicy.CamelCase }));

            // 6. 压缩为ZIP
            if (File.Exists(targetZipPath)) File.Delete(targetZipPath);
            ZipFile.CreateFromDirectory(stagingDir, targetZipPath, CompressionLevel.Optimal, false);

            return (lines.Length, frontendCount, backendCount);
        }
        finally
        {
            // 清理临时目录，失败不影响导出结果
            try
            {
                if (Directory.Exists(stagingDir)) Directory.Delete(stagingDir, true);
            }
            catch (Exception e)
            {
                _logger.LogWarning(e, "Failed to clean up log export staging directory: {StagingDir}", stagingDir);
            }
        }
    }

    /// <summary>
    ///     把内嵌的 AGENTS.md 写入导出目录，作为 AI 分析日志时的项目结构与约定说明
    /// </summary>
    private void WriteAnalysisGuide(string stagingDir)
    {
        const string resourceName = "SRAFrontend.Assets.AGENTS.md";
        using var source = typeof(AppSettings).Assembly.GetManifestResourceStream(resourceName);
        if (source is null)
        {
            _logger.LogWarning("Embedded AGENTS.md not found: {ResourceName}", resourceName);
            return;
        }

        using var target = File.Create(Path.Combine(stagingDir, "AGENTS.md"));
        source.CopyTo(target);
    }

    /// <summary>
    ///     递归复制目录下的所有文件到目标目录（保留相对目录结构）
    /// </summary>
    /// <returns>复制的文件数量</returns>
    private static int CopyLogFiles(string sourceDir, string destDir)
    {
        var suffixes = new[] { ".log", ".png" }; // 仅复制日志文件和截图文件
        if (!Directory.Exists(sourceDir)) return 0;
        var count = 0;
        foreach (var file in Directory.EnumerateFiles(sourceDir, "*", SearchOption.AllDirectories))
        {
            if (!suffixes.Any(suffix => file.EndsWith(suffix, StringComparison.OrdinalIgnoreCase)))
                continue;
            var relativePath = Path.GetRelativePath(sourceDir, file);
            var destPath = Path.Combine(destDir, relativePath);
            Directory.CreateDirectory(Path.GetDirectoryName(destPath)!);
            File.Copy(file, destPath, true);
            count++;
        }

        return count;
    }
}