using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Collections;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using Microsoft.Extensions.Logging;
using SRAFrontend.Desktop.Controls;
using SRAFrontend.Desktop.Models;
using SRAFrontend.Desktop.Services;
using SRAFrontend.Localization;
using SRAFrontend.Services;
using SRAFrontend.Utils;
using SukiUI;
using SukiUI.Controls;
using SukiUI.MessageBox;
using SukiUI.Toasts;

namespace SRAFrontend.Desktop.ViewModels;

public partial class MainWindowViewModel : ViewModelBase
{
    private const int MaxCommandHistory = 20;

    private readonly ActivityService _activityService;
    private readonly IBackendService _backendService;
    private readonly CommonModel _commonModel;
    private readonly CommandPaletteService _commandPaletteService;
    private readonly List<string> _commandHistory = [];
    private readonly ILogger<MainWindowViewModel> _logger;

    /// <summary>后端可用命令清单（每次打开命令面板重新拉取，避免后端重启后补全过期）</summary>
    private List<BackendCommandInfo>? _backendCommands;
    private bool _backendCommandsLoading;

    [ObservableProperty]
    private string _lightModeText =
        SukiTheme.GetInstance().ActiveBaseTheme.ToString() == "Light" ? "\uE472" : "\uE330";

    /// <summary>当前侧边栏页面，命令面板通过切换它在页面间跳转。</summary>
    [ObservableProperty] private PageViewModel? _selectedPage;

    [ObservableProperty] private bool _isPaletteOpen;
    [ObservableProperty]
    public partial string PaletteQuery { get; set; } = "";

    [ObservableProperty] private PaletteCommand? _paletteSelected;

    public MainWindowViewModel(
        IEnumerable<PageViewModel> pages,
        CommonModel commonModel,
        ActivityService activityService,
        AppService appService,
        ISukiToastManager toastManager,
        CommandPaletteService commandPaletteService,
        IBackendService backendService,
        ILogger<MainWindowViewModel> logger)
    {
        _commonModel = commonModel;
        _activityService = activityService;
        _commandPaletteService = commandPaletteService;
        _backendService = backendService;
        _logger = logger;
        ToastManager = toastManager;
        GreetingMessage = appService.GetPhrase();
        Pages = new AvaloniaList<PageViewModel>(pages);
        SelectedPage = Pages[0];
        RegisterPaletteCommands();
        PaletteResults = new ObservableCollection<PaletteCommand>(_commandPaletteService.Commands);
        PaletteSelected = PaletteResults.FirstOrDefault();
        // 其他视图模型可能在使用过程中补充命令，集合变化后刷新过滤结果
        _commandPaletteService.Changed += (_, _) => Dispatcher.UIThread.Post(RefreshPaletteResults);
    }

    public string GreetingMessage { get; }

    public ISukiToastManager ToastManager { get; }

    public IAvaloniaReadOnlyList<PageViewModel> Pages { get; }

    public ObservableCollection<PaletteCommand> PaletteResults { get; }

    public bool HasNoPaletteResults => PaletteResults.Count == 0;

    /// <summary>输入以 <c>&gt;</c> 开头时切换为后端命令模式：回车把文本发送给后端 CLI。</summary>
    public bool IsBackendCommandMode => PaletteQuery.TrimStart().StartsWith('>');

    /// <summary>去掉 <c>&gt;</c> 前缀后的后端命令文本。</summary>
    public string BackendCommandText
    {
        get
        {
            var query = PaletteQuery.TrimStart();
            return query.StartsWith('>') ? query[1..].Trim() : string.Empty;
        }
    }

    /// <summary>
    ///     异步初始化方法，在应用启动时调用 (MainWindow.xaml.cs)
    /// </summary>
    public async Task InitializeAsync()
    {
        await _commonModel.CleanupOldExeAsync();
        await _commonModel.CheckAnnouncementAsync();
        await _commonModel.CheckForUpdatesAsync();
        await _commonModel.CheckDesktopShortcut();
    }

    [RelayCommand]
    private void SwitchLightMode()
    {
        SukiTheme.GetInstance().SwitchBaseTheme();
        LightModeText = SukiTheme.GetInstance().ActiveBaseTheme.ToString() == "Light" ? "\uE472" : "\uE330";
    }

    [RelayCommand]
    private static void OpenUrl(string url)
    {
        UrlUtil.OpenUrl(url);
    }

    [RelayCommand]
    private void ShowAnnouncementBoard()
    {
        _commonModel.ShowAnnouncementBoard();
    }

    [RelayCommand]
    private void ShowActivity()
    {
        var viewModel = new ActivityPageViewModel(_activityService);
        var view = new ActivityPageView { DataContext = viewModel };
        SukiMessageBox.ShowDialog(new SukiMessageBoxHost
        {
            Header = Resources.EventCalendarText,
            Content = view
        });
    }

    private void RegisterPaletteCommands()
    {
        foreach (var page in Pages)
        {
            _commandPaletteService.Register(
                new PaletteCommand($"view.toggle{page.PageId}", page.DisplayName, PaletteCategory.View),
                () => SelectedPage = page);
        }

        _commandPaletteService.Register(
            new PaletteCommand("view.toggleTheme", Resources.ToggleThemeTooltip, PaletteCategory.View),
            SwitchLightMode);
        _commandPaletteService.Register(
            new PaletteCommand("view.announcements", Resources.AnnouncementsText, PaletteCategory.View),
            ShowAnnouncementBoard);
        _commandPaletteService.Register(
            new PaletteCommand("view.events", Resources.EventCalendarText, PaletteCategory.View),
            ShowActivity);
        _commandPaletteService.Register(
            new PaletteCommand("open.github", Resources.GithubToolTipText, PaletteCategory.Link),
            () => UrlUtil.OpenUrl("https://github.com/Shasnow/StarRailAssistant"));
        _commandPaletteService.Register(
            new PaletteCommand("open.website", Resources.WebsiteToolTipText, PaletteCategory.Link),
            () => UrlUtil.OpenUrl("https://starrailassistant.top"));
        _commandPaletteService.Register(
            new PaletteCommand("open.faq", Resources.FaqText, PaletteCategory.Link),
            () => UrlUtil.OpenUrl("https://starrailassistant.top/getting-started/faq/"));
        _commandPaletteService.Register(
            new PaletteCommand("open.sponsor", Resources.SponsorText, PaletteCategory.Link),
            () => UrlUtil.OpenUrl("https://starrailassistant.top/sponsor/"));
    }

    [RelayCommand]
    private void OpenPalette()
    {
        // 每次打开面板都重新拉取后端命令清单：后端重启或扩展重载后命令集可能变化
        _backendCommands = null;
        PaletteQuery = "";
        RefreshPaletteResults();
        IsPaletteOpen = true;
    }

    [RelayCommand]
    private void ClosePalette()
    {
        IsPaletteOpen = false;
    }

    [RelayCommand]
    private void RunSelectedPalette()
    {
        if (IsBackendCommandMode)
        {
            RunOrCompleteBackendCommand();
            return;
        }

        var command = PaletteSelected;
        if (command is null) return;
        ClosePalette();
        _commandPaletteService.Execute(command.Id);
    }

    /// <summary>
    ///     后端命令模式下回车：空输入提示；选中补全项且为当前输入的超集时先补全，便于继续输参数；
    ///     否则把输入原样发给后端。
    /// </summary>
    private void RunOrCompleteBackendCommand()
    {
        var text = BackendCommandText;
        // 空输入选中历史/命令项时先填入输入框；输入内容是不完整前缀时补全，便于继续输入参数
        if (PaletteSelected is { Kind: PaletteCommandKind.History or PaletteCommandKind.BackendCommand } selected &&
            (text.Length == 0 ||
             selected.Title.Length > text.Length &&
             selected.Title.StartsWith(text, StringComparison.OrdinalIgnoreCase)))
        {
            PaletteQuery = ">" + selected.Title + " ";
            return;
        }

        if (text.Length == 0)
        {
            _commonModel.ShowInfoToast(Resources.InfoText, Resources.CommandPaletteEmptyCommandError);
            return;
        }

        _ = RunBackendCommandAsync(text);
    }

    /// <summary>把命令写入后端 stdin，并切到控制台页查看实时输出。</summary>
    private async Task RunBackendCommandAsync(string command)
    {
        RecordCommandHistory(command);
        ClosePalette();
        if (Pages.FirstOrDefault(page => page is ConsolePageViewModel) is ConsolePageViewModel consolePage)
        {
            // 回显一次命令，避免「标准输出」页里相邻命令的结果混在一起
            consolePage.EchoCommand(command);
            SelectedPage = consolePage;
        }

        try
        {
            if (await _backendService.SendInputAsync(command)) return;
            _commonModel.ShowErrorToast(Resources.CommandPaletteCommandFailedError,
                string.Format(Resources.Culture, Resources.InputSendProcessErrorMessage, command));
        }
        catch (Exception e)
        {
            _logger.LogError(e, "Failed to send backend command: {Command}", command);
            _commonModel.ShowErrorToast(Resources.CommandPaletteCommandFailedError,
                string.Format(Resources.Culture, Resources.UnexpectedErrorMessage, e.Message));
        }
    }

    /// <summary>记录最近执行的后端命令（去重、最新在前、上限 <see cref="MaxCommandHistory" /> 条）。</summary>
    private void RecordCommandHistory(string command)
    {
        _commandHistory.RemoveAll(item => string.Equals(item, command, StringComparison.OrdinalIgnoreCase));
        _commandHistory.Insert(0, command);
        if (_commandHistory.Count > MaxCommandHistory) _commandHistory.RemoveAt(_commandHistory.Count - 1);
    }

    /// <summary>命令面板中上下移动选中项，超出两端时循环。</summary>
    public void MovePaletteSelection(int delta)
    {
        if (PaletteResults.Count == 0) return;
        var index = PaletteSelected is null ? -1 : PaletteResults.IndexOf(PaletteSelected);
        index = (index + delta + PaletteResults.Count) % PaletteResults.Count;
        PaletteSelected = PaletteResults[index];
    }

    partial void OnPaletteQueryChanged(string value)
    {
        OnPropertyChanged(nameof(IsBackendCommandMode));
        RefreshPaletteResults();
    }

    private void RefreshPaletteResults()
    {
        if (IsBackendCommandMode)
        {
            RefreshBackendResults();
            return;
        }

        var query = PaletteQuery.Trim();
        var matched = _commandPaletteService.Commands.Where(command =>
                query.Length == 0 ||
                command.Title.Contains(query, StringComparison.OrdinalIgnoreCase) ||
                command.Id.Contains(query, StringComparison.OrdinalIgnoreCase))
            .ToList();
        ReplacePaletteResults(matched);
    }

    /// <summary>
    ///     后端命令结果：命令文本为空时先列历史命令，再列全部可用命令；
    ///     否则只保留包含输入文本的命令，边输入边过滤。
    /// </summary>
    private void RefreshBackendResults()
    {
        EnsureBackendCommandsLoaded();
        var text = BackendCommandText;
        var results = new List<PaletteCommand>();

        if (text.Length == 0)
            results.AddRange(_commandHistory.Select(command => new PaletteCommand(string.Empty, command,
                PaletteCategory.Terminal, subtitle: Resources.CommandPaletteHistoryText,
                kind: PaletteCommandKind.History)));

        if (_backendCommands is not null)
            results.AddRange(_backendCommands
                .Where(command => text.Length == 0 || command.Name.Contains(text, StringComparison.OrdinalIgnoreCase))
                .Select(command => new PaletteCommand(string.Empty, command.Name, PaletteCategory.Terminal,
                    subtitle: command.Help ?? string.Empty, kind: PaletteCommandKind.BackendCommand)));

        ReplacePaletteResults(results);
    }

    private void ReplacePaletteResults(IEnumerable<PaletteCommand> results)
    {
        PaletteResults.Clear();
        foreach (var command in results) PaletteResults.Add(command);
        PaletteSelected = PaletteResults.FirstOrDefault();
        OnPropertyChanged(nameof(HasNoPaletteResults));
    }

    private void EnsureBackendCommandsLoaded()
    {
        if (_backendCommands is not null || _backendCommandsLoading) return;
        _backendCommandsLoading = true;
        _ = LoadBackendCommandsAsync();
    }

    private async Task LoadBackendCommandsAsync()
    {
        try
        {
            var result = await _backendService.SendInputAndWaitObjectAsync<BackendCommandList>("commands --json");
            _backendCommands = result?.Commands.ToList() ?? [];
        }
        catch (Exception e)
        {
            _logger.LogWarning(e, "Failed to load backend command list");
            _backendCommands = [];
        }
        finally
        {
            _backendCommandsLoading = false;
            Dispatcher.UIThread.Post(() =>
            {
                if (IsBackendCommandMode) RefreshPaletteResults();
            });
        }
    }
}
