using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;
using System.ComponentModel;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Platform.Storage;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Data;
using SRAFrontend.Desktop.Controls;
using SRAFrontend.Desktop.Models;
using SRAFrontend.Desktop.Services;
using SRAFrontend.Models;
using SRAFrontend.Services;
using SukiUI.Controls;
using SukiUI.MessageBox;
using SRAFrontend.Localization;

namespace SRAFrontend.Desktop.ViewModels;

public partial class TaskPageViewModel : PageViewModel
{
    private readonly IBackendService _backendService;
    private readonly CacheService _cacheService;
    private readonly CommonModel _commonModel;
    private readonly ConfigService _configService;
    private readonly SettingsService _settingsService;

    private bool _isAccountTextBoxFocused;
    private TpTask[] _tpTasks = [];

    public TaskPageViewModel(
        CommonModel commonModel,
        ControlPanelViewModel controlPanelViewModel,
        ConfigService configService,
        CacheService cacheService,
        IBackendService backendService,
        SettingsService settingsService,
        CommandPaletteService commandPaletteService) : base(
        PageName.Task, "\uE1BC")
    {
        ControlPanelViewModel = controlPanelViewModel;
        _commonModel = commonModel;
        _configService = configService;
        _cacheService = cacheService;
        _backendService = backendService;
        _settingsService = settingsService;
        CurrentConfig = _configService.TasksConfig!;

        _cacheService.Cache.PropertyChanged += OnCachePropertyChanged;

        commandPaletteService.Register(
            new PaletteCommand("cw.importStrategy", "货币战争：导入攻略", PaletteCategory.Tools),
            () => InstallStrategyCommand.Execute(null));

        if (Cache.Strategies.Count == 0) _ = RefreshStrategies();
        return;

        void OnCachePropertyChanged(object? _, PropertyChangedEventArgs args)
        {
            if (args.PropertyName is not (nameof(Cache.CurrentConfigIndex) or nameof(Cache.CurrentConfigName))) return;
            var names = _cacheService.Cache.ConfigNames;
            var index = _cacheService.Cache.CurrentConfigIndex;
            if (index < 0 || index >= names.Count) return;
            var configName = names[index];
            if (_configService.TasksConfig?.Name == configName)
            {
                CurrentConfig = _configService.TasksConfig!;
                return;
            }
            _configService.SwitchConfig(configName);
            _cacheService.SaveCache();
            CurrentConfig = _configService.TasksConfig!;
        }
    }

    public GeneralSettings GeneralSettings => _settingsService.Settings.General;
    public string CloudDirectUnavailableText =>
        Resources.ResourceManager.GetString("CloudDirectUnavailableText", Resources.Culture) ?? string.Empty;
    public string CloudDirectCompletionHint =>
        Resources.ResourceManager.GetString(nameof(CloudDirectCompletionHint), Resources.Culture) ?? string.Empty;

    [ObservableProperty]
    [NotifyPropertyChangedFor(
        nameof(CosmicStrifeConfig),
        nameof(MissionAccomplishedConfig),
        nameof(ReceiveRewardsConfig),
        nameof(StartGameConfig),
        nameof(CloudAccountSelection),
        nameof(TrailblazePowerConfig),
        nameof(SelectedGardenOfPlentyLevels1Index),
        nameof(SelectedGardenOfPlentyLevels2Index),
        nameof(SelectedPlanarFissureLevelsIndex),
        nameof(SelectedRealmOfTheStrangeLevelsIndex),
        nameof(AccountText))]
    private partial TasksConfig CurrentConfig { get; set; }

    [ObservableProperty] public partial bool IsTpTaskAutoDetect { get; set; }

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(EnableContextMenu))]
    public partial object? SelectedTaskItem { get; set; }

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(CurrentTpTaskLevels), nameof(CurrentTpTaskMaxSingleTimes))]
    public partial int SelectedTpTaskIndex { get; set; }

    public int SelectedGardenOfPlentyLevels1Index
    {
        get => TrailblazePowerConfig.GardenOfPlentyLevel1;
        set
        {
            TrailblazePowerConfig.GardenOfPlentyLevel1 = value;
            OnPropertyChanged();
        }
    }

    public int SelectedGardenOfPlentyLevels2Index
    {
        get => TrailblazePowerConfig.GardenOfPlentyLevel2;
        set
        {
            TrailblazePowerConfig.GardenOfPlentyLevel2 = value;
            OnPropertyChanged();
        }
    }

    public int SelectedPlanarFissureLevelsIndex
    {
        get => TrailblazePowerConfig.PlanarFissureLevel;
        set
        {
            TrailblazePowerConfig.PlanarFissureLevel = value;
            OnPropertyChanged();
        }
    }

    public int SelectedRealmOfTheStrangeLevelsIndex
    {
        get => TrailblazePowerConfig.RealmOfTheStrangeLevel;
        set
        {
            TrailblazePowerConfig.RealmOfTheStrangeLevel = value;
            OnPropertyChanged();
        }
    }

    [ObservableProperty] public partial TpTaskLevel? SelectedTpTaskLevel { get; set; }

    [ObservableProperty] public partial int TpTaskRunTimes { get; set; } = 1;

    [ObservableProperty] public partial int TpTaskSingleTimes { get; set; } = 1;

    // 副本与关卡名称已由后端按界面语言返回，这里只拼接展示格式
    public string[] TpTaskNames => [.. _tpTasks.Select(t => t.Name)];

    // _tpTasks 在后端就绪前为空，以下取值一律用 ElementAtOrDefault 兜底，避免绑定求值时抛越界异常
    public TpTaskLevel[] CurrentTpTaskLevels => _tpTasks.ElementAtOrDefault(SelectedTpTaskIndex)?.Levels ?? [];

    private static string LevelLabel(TpTaskLevel level) =>
        System.Globalization.CultureInfo.CurrentUICulture.Name == "zh-CN"
            ? $"{level.Name}（{level.Result}）"
            : $"{level.Name} ({level.Result})";

    // 下标对应 tasks/config/trailblaze_power.toml 中 subtasks 的定义顺序
    public string[] GardenOfPlentyLevels1 =>
        [Resources.NotSelectedText, .. (_tpTasks.ElementAtOrDefault(1)?.Levels ?? []).Select(LevelLabel)];

    public string[] GardenOfPlentyLevels2 =>
        [Resources.NotSelectedText, .. (_tpTasks.ElementAtOrDefault(2)?.Levels ?? []).Select(LevelLabel)];

    public string[] PlanarFissureLevels =>
        [Resources.NotSelectedText, .. (_tpTasks.ElementAtOrDefault(0)?.Levels ?? []).Select(LevelLabel)];

    public string[] RealmOfTheStrangeLevels =>
        [Resources.NotSelectedText, .. (_tpTasks.ElementAtOrDefault(4)?.Levels ?? []).Select(LevelLabel)];

    public int CurrentTpTaskMaxSingleTimes => _tpTasks.ElementAtOrDefault(SelectedTpTaskIndex)?.MaxSingleTimes ?? 1;

    // 任务清单里存的是历史名称，展示时按副本 id 重新取当前语言名称
    private string TaskListItemName(TrailblazePowerTaskItem item) =>
        _tpTasks.FirstOrDefault(t => t.Id == item.Id)?.Name ?? item.Name;

    public string TaskListText =>
        TrailblazePowerConfig.TaskList.Count == 0
            ? Resources.NoTasksMessage
            : string.Format(Resources.Culture, Resources.TaskSummaryFormat, string.Join(Resources.ListSeparatorText, TrailblazePowerConfig.TaskList.Select(TaskListItemName).Take(3)), TrailblazePowerConfig.TaskList.Count);

    public CosmicStrifeConfig CosmicStrifeConfig => CurrentConfig.CosmicStrife;
    public MissionAccomplishedConfig MissionAccomplishedConfig => CurrentConfig.MissionAccomplished;
    public ReceiveRewardsConfig ReceiveRewardsConfig => CurrentConfig.ReceiveRewards;
    public StartGameConfig StartGameConfig => CurrentConfig.StartGame;
    public TrailblazePowerConfig TrailblazePowerConfig => CurrentConfig.TrailblazePower;
    public ObservableCollection<CloudAccountOption> CloudAccountOptions { get; } = [];

    public CloudAccountOption? CloudAccountSelection
    {
        get => StartGameConfig.CloudAccountId is { } id
            ? CloudAccountOptions.FirstOrDefault(option => option.Id == id)
            : CloudAccountOptions.FirstOrDefault();
        set
        {
            if (value is not null && StartGameConfig.CloudAccountId != value.Id)
                StartGameConfig.CloudAccountId = value.Id;
        }
    }

    public async Task LoadCloudAccountsAsync()
    {
        try
        {
            var response = await _backendService.CloudGetAsync("api/cloudgame/accounts");
            var accounts = response?.Deserialize<CloudAccountList>(new JsonSerializerOptions { PropertyNameCaseInsensitive = true })?.Accounts ?? [];
            var selected = accounts.FirstOrDefault(account => account.Selected && !account.Corrupt);
            CloudAccountOptions.Clear();
            CloudAccountOptions.Add(new CloudAccountOption(null, selected is null
                ? Resources.CloudAccountSelect
                : string.Format(Resources.Culture, Resources.ResourceManager.GetString("CloudAccountCurrent", Resources.Culture)!, selected.Name)));
            foreach (var account in accounts.Where(account => !account.Corrupt))
                CloudAccountOptions.Add(new CloudAccountOption(account.Id, account.Name));
        }
        catch (Exception)
        {
            CloudAccountOptions.Clear();
        }
        OnPropertyChanged(nameof(CloudAccountSelection));
    }

    public record CloudAccountOption(string? Id, string Name);
    private sealed record CloudAccountList([property: JsonPropertyName("accounts")] List<CloudAccountItem>? Accounts);
    private sealed record CloudAccountItem(
        [property: JsonPropertyName("id")] string Id,
        [property: JsonPropertyName("name")] string Name,
        [property: JsonPropertyName("corrupt")] bool Corrupt,
        [property: JsonPropertyName("selected")] bool Selected);

    public string AccountText
    {
        get => _isAccountTextBoxFocused
            ? StartGameConfig.Username
            : $"{StartGameConfig.Username[..Math.Min(3, StartGameConfig.Username.Length)]}****{StartGameConfig.Username[^Math.Min(3, StartGameConfig.Username.Length)..]}";
        set
        {
            StartGameConfig.Username = value;
            OnPropertyChanged();
        }
    }

    public int CurrencyWarsStrategyIndex
    {
        get => CosmicStrifeConfig.CurrencyWarsStrategyIndex;
        set
        {
            CosmicStrifeConfig.CurrencyWarsStrategyIndex = value;
            OnPropertyChanged();
            CosmicStrifeConfig.CurrencyWarsStrategy = Cache.Strategies.ElementAtOrDefault(value)?.FileName ?? "";
        }
    }

    public ControlPanelViewModel ControlPanelViewModel { get; }

    public bool EnableContextMenu => SelectedTaskItem is not null;

    public int CurrencyWarsModeIndex
    {
        get => CosmicStrifeConfig.CurrencyWarsMode;
        set => CosmicStrifeConfig.CurrencyWarsMode = value;
    }

    public Cache Cache => _cacheService.Cache;

    public void ToggleAccountTextFocus(bool isFocused)
    {
        _isAccountTextBoxFocused = isFocused;
        OnPropertyChanged(nameof(AccountText));
    }

    public async Task GetTpConfigAsync()
    {
        if (_tpTasks.Length > 0) return;

        try
        {
            // 页面加载时后端可能尚未就绪，命令无响应会返回空数组，
            // 此处重试约 3 秒覆盖 Python 后端冷启动，避免副本列表一直为空
            for (var attempt = 1; attempt <= 5; attempt++)
            {
                _tpTasks = await _backendService.GetTpConfigAsync();
                if (_tpTasks.Length > 0) break;
                if (attempt < 5) await Task.Delay(TimeSpan.FromMilliseconds(800));
            }
        }
        catch (Exception ex)
        {
            _commonModel.ShowErrorToast(Resources.StageConfigLoadFailedError, ex.Message);
            return;
        }

        if (_tpTasks.Length == 0)
            _commonModel.ShowErrorToast(Resources.StageConfigLoadFailedError, Resources.StageConfigBackendErrorMessage);

        OnPropertyChanged(nameof(TpTaskNames));
        OnPropertyChanged(nameof(CurrentTpTaskLevels));
        OnPropertyChanged(nameof(GardenOfPlentyLevels1));
        OnPropertyChanged(nameof(GardenOfPlentyLevels2));
        OnPropertyChanged(nameof(PlanarFissureLevels));
        OnPropertyChanged(nameof(RealmOfTheStrangeLevels));
        OnPropertyChanged(nameof(CurrentTpTaskMaxSingleTimes));
    }

    [RelayCommand]
    private async Task SingleTask(string taskName)
    {
        await ControlPanelViewModel.StartSingleTask(taskName);
    }

    [RelayCommand]
    private async Task RefreshStrategies()
    {
        try
        {
            var strategies = await _backendService.GetStrategiesAsync();
            Cache.Strategies.Clear();
            foreach (var strategy in strategies)
                Cache.Strategies.Add(strategy);
            CurrencyWarsStrategyIndex = 0;
        }
        catch (Exception ex)
        {
            _commonModel.ShowErrorToast(Resources.StrategyLoadFailedError, ex.Message);
        }
    }

    [RelayCommand]
    private async Task InstallStrategy()
    {
        if (App.TopLevelObject is null) return;
        var files = await App.TopLevelObject.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = Resources.SelectStrategyFileText,
            AllowMultiple = false,
            FileTypeFilter = [new FilePickerFileType(Resources.JsonStrategyFileText) { Patterns = ["*.json"] }]
        });
        if (files.Count == 0) return;

        try
        {
            var result = await _backendService.InstallStrategyAsync(files[0].Path.LocalPath);
            if (result is not { Success: true })
            {
                _commonModel.ShowErrorToast(Resources.StrategyImportFailedError, result?.Message ?? Resources.BackendNotRespondingError);
                return;
            }
            _commonModel.ShowSuccessToast(Resources.StrategyImportedMessage, result.Message);
            await RefreshStrategies();
        }
        catch (Exception ex)
        {
            _commonModel.ShowErrorToast(Resources.StrategyImportFailedError, ex.Message);
        }
    }

    [RelayCommand]
    private async Task SelectedPath()
    {
        if (App.TopLevelObject is null) return;
        var files = await App.TopLevelObject.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions());
        if (files.Count == 0) return;
        StartGameConfig.GamePath = files[0].Path.LocalPath;
    }

    [RelayCommand]
    private void DeleteSelectedTaskItem()
    {
        if (SelectedTaskItem is TrailblazePowerTaskItem item) TrailblazePowerConfig.TaskList.Remove(item);
    }

    [RelayCommand]
    private async Task ShowTaskListControl()
    {
        var taskListControl = new TpTaskListControl
        {
            DataContext = this
        };
        await SukiMessageBox.ShowDialog(new SukiMessageBoxHost
        {
            Content = taskListControl
        });
        OnPropertyChanged(nameof(TaskListText)); // 窗口关闭时更新显示文本
    }

    [RelayCommand]
    private async Task ShowAddTaskControl()
    {
        var result = await SukiMessageBox.ShowDialog(new SukiMessageBoxHost
        {
            Content = new TpAddTaskControl { DataContext = this },
            ActionButtonsPreset = SukiMessageBoxButtons.ApplyCancel
        });
        if (result is SukiMessageBoxResult.Apply) AddTaskItem();
    }

    private void AddTaskItem()
    {
        if (SelectedTpTaskLevel is null)
        {
            _commonModel.ShowInfoToast(Resources.InfoText, Resources.StageRequiredMessage);
            return;
        }

        TrailblazePowerConfig.TaskList.Add(new TrailblazePowerTaskItem
        {
            Name = _tpTasks[SelectedTpTaskIndex].Name,
            Id = _tpTasks[SelectedTpTaskIndex].Id,
            Level = SelectedTpTaskLevel.Id,
            LevelName = SelectedTpTaskLevel.Name,
            Count = TpTaskSingleTimes,
            RunTimes = TpTaskRunTimes,
            AutoDetect = IsTpTaskAutoDetect
        });
    }
}
