using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Linq;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using SRAFrontend.Services;

namespace SRAFrontend.Desktop.ViewModels;

// Tabs refer to the same field instances the host loads, refreshes and saves.
public sealed class CurrencyWarsConfigSections
{
    public IReadOnlyList<ConfigFieldViewModel> Run { get; }
    public ConfigFieldViewModel? Strategy { get; }
    public BooleanFieldViewModel? RotationSwitch { get; }
    public ConfigFieldViewModel? RotationList { get; }
    public IReadOnlyList<ConfigFieldViewModel> RotationRules { get; } = [];
    public IReadOnlyList<ConfigFieldViewModel> Advanced { get; }

    public CurrencyWarsConfigSections(IEnumerable<ConfigFieldViewModel> fields)
    {
        var remaining = fields.ToDictionary(field => field.Key);
        ConfigFieldViewModel? Take(string key) => remaining.Remove(key, out var field) ? field : null;
        ConfigFieldViewModel[] TakeGroup(params string[] keys) => keys.Select(Take).OfType<ConfigFieldViewModel>().ToArray();

        Run = TakeGroup("开拓者名称", "运行次数", "难度", "超频博弈");
        Strategy = Take("攻略");
        if (remaining.GetValueOrDefault("启用攻略轮换") is BooleanFieldViewModel toggle)
        {
            RotationSwitch = toggle;
            remaining.Remove(toggle.Key);
            RotationList = Take("轮换攻略列表");
            RotationRules = TakeGroup("轮换条件", "轮换列表循环", "轮换进度批次");
        }

        var diagnostics = Take("启用故障诊断");
        var reset = Take("重置续跑统计");
        Advanced = new[] { diagnostics }.Concat(remaining.Values).Append(reset).OfType<ConfigFieldViewModel>().ToArray();
    }
}

public partial class CurrencyWarsConfigViewModel(IBackendService backend) : ExtensionConfigDialogViewModel(ExtensionId, backend)
{
    public const string ExtensionId = "CurrencyWarsPlus";

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(CanSave))]
    private CurrencyWarsConfigSections? _sections;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(CanSave))]
    private bool _isSaving;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasError))]
    private string _error = "";

    public bool HasError => Error.Length > 0;
    public bool CanSave => Sections != null && !IsSaving && !Fields.Any(item =>
        item is EnumFieldViewModel { IsRefreshing: true } or OrderedSelectionFieldViewModel { IsRefreshing: true });

    public async Task LoadPageAsync()
    {
        Error = "";
        Sections = null;
        try
        {
            await LoadAsync();
            if (!HasLoadedSchema || Fields.Count == 0)
                throw new InvalidOperationException("后台未返回配置字段。");
            Sections = new CurrencyWarsConfigSections(Fields);
            foreach (var field in Fields)
                field.PropertyChanged += OnFieldChanged;
        }
        catch (Exception error)
        {
            Error = $"加载失败：{error.Message}";
        }
    }

    private void OnFieldChanged(object? sender, PropertyChangedEventArgs args)
    {
        if (args.PropertyName == nameof(EnumFieldViewModel.IsRefreshing))
            OnPropertyChanged(nameof(CanSave));
    }

    public async Task<bool> TrySaveAsync()
    {
        if (!CanSave) return false;
        IsSaving = true;
        Error = "";
        try
        {
            await SaveAsync();
            return true;
        }
        catch (Exception error)
        {
            Error = $"保存失败：{error.Message}";
            return false;
        }
        finally { IsSaving = false; }
    }
}
