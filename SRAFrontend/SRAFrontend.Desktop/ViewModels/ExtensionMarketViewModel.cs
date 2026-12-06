using System;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Localization;
using SRAFrontend.Services;
using SukiUI.Controls;
using SukiUI.MessageBox;

namespace SRAFrontend.Desktop.ViewModels;

/// <summary>
/// 扩展市场标签页的视图模型：负责搜索、代理输入、全部升级，以及卡片操作的结果处理。
/// </summary>
public partial class ExtensionMarketViewModel : ObservableObject
{
    private readonly IBackendService _backendService;
    private readonly CommonModel _commonModel;
    private readonly Func<Task> _onInstalledChanged;
    private bool _loaded;

    public ObservableCollection<ExtensionMarketCardViewModel> Items { get; } = [];

    [ObservableProperty]
    private string _keyword = "";

    [ObservableProperty]
    private string _proxy = "";

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsEmpty))]
    private bool _isLoading;

    [ObservableProperty]
    private bool _isBusy;

    public int ItemCount => Items.Count;

    /// <summary>列表为空且不在加载中时展示空状态，避免加载瞬间闪现空状态。</summary>
    public bool IsEmpty => Items.Count == 0 && !IsLoading;

    public int UpgradableCount => Items.Count(i => i.Upgradable);

    public bool HasUpgradable => UpgradableCount > 0;

    /// <summary>代理仅作用于扩展产物下载，留空时返回 null 表示直连。</summary>
    public string? ProxyArgument => string.IsNullOrWhiteSpace(Proxy) ? null : Proxy.Trim();

    public ExtensionMarketViewModel(IBackendService backendService, CommonModel commonModel,
                                    Func<Task> onInstalledChanged)
    {
        _backendService = backendService;
        _commonModel = commonModel;
        _onInstalledChanged = onInstalledChanged;
    }

    /// <summary>首次切换到市场标签时执行一次搜索。</summary>
    [RelayCommand]
    private async Task EnsureLoadedAsync()
    {
        if (_loaded) return;
        _loaded = true;
        await SearchAsync(false);
    }

    [RelayCommand]
    private async Task SearchAsync()
    {
        // 安装/升级/卸载占用后端命令锁时，不再接受新的搜索，避免进度条长时间挂起
        if (IsBusy) return;
        await SearchAsync(false);
    }

    [RelayCommand]
    private async Task RefreshAsync()
    {
        if (IsBusy) return;
        await SearchAsync(true);
    }

    [RelayCommand]
    private async Task UpgradeAllAsync()
    {
        if (IsBusy) return;
        IsBusy = true;
        try
        {
            var result = await _backendService.UpgradeExtensionAsync(null, all: true, proxy: ProxyArgument);
            if (result is null)
            {
                _commonModel.ShowErrorToast(Resources.ExtensionMarketActionFailedTitle,
                    Resources.ExtensionMarketActionFailedTitle);
                return;
            }

            if (!result.Success)
            {
                _commonModel.ShowErrorToast(Resources.ExtensionMarketActionFailedTitle, result.Message);
            }
            else
            {
                _commonModel.ShowSuccessToast(Resources.ExtensionMarketTabText, result.Message);
            }

            // 全部升级可能部分成功：失败时后端仍会返回已成功项，同样刷新以同步实际版本
            await SearchAsync(false);
            await _onInstalledChanged();
        }
        finally
        {
            IsBusy = false;
        }
    }

    public async Task InstallAsync(ExtensionMarketCardViewModel card)
    {
        await RunCardActionAsync(card, () => _backendService.InstallExtensionAsync(card.Identifier, ProxyArgument));
    }

    public async Task UpgradeAsync(ExtensionMarketCardViewModel card)
    {
        await RunCardActionAsync(card, () => _backendService.UpgradeExtensionAsync(card.Identifier, proxy: ProxyArgument));
    }

    public async Task UninstallAsync(ExtensionMarketCardViewModel card)
    {
        var confirm = await SukiMessageBox.ShowDialog(new SukiMessageBoxHost
        {
            Header = Resources.ExtensionMarketUninstallTitle,
            Content = string.Format(Resources.Culture, Resources.ExtensionMarketUninstallMessage, card.Name),
            ActionButtonsPreset = SukiMessageBoxButtons.OKCancel
        });
        if (confirm is not SukiMessageBoxResult.OK) return;

        await RunCardActionAsync(card, () => _backendService.UninstallExtensionAsync(card.Identifier));
    }

    private async Task RunCardActionAsync(ExtensionMarketCardViewModel card, Func<Task<R?>> action)
    {
        if (IsBusy) return;
        IsBusy = true;
        card.IsBusy = true;
        try
        {
            var result = await action();
            if (result is null)
            {
                _commonModel.ShowErrorToast(Resources.ExtensionMarketActionFailedTitle,
                    Resources.ExtensionMarketActionFailedTitle);
                return;
            }

            if (!result.Success)
            {
                _commonModel.ShowErrorToast(Resources.ExtensionMarketActionFailedTitle, result.Message);
                return;
            }

            _commonModel.ShowSuccessToast(card.Name, result.Message);
            await SearchAsync(false);
            await _onInstalledChanged();
        }
        finally
        {
            card.IsBusy = false;
            IsBusy = false;
        }
    }

    private async Task SearchAsync(bool refresh)
    {
        if (IsLoading) return;
        IsLoading = true;
        try
        {
            var result = await _backendService.SearchExtensionsAsync(Keyword.Trim(), refresh);
            if (result is { Success: true })
            {
                Items.Clear();
                foreach (var item in result.Data ?? [])
                    Items.Add(new ExtensionMarketCardViewModel(item, this));
            }
            else
            {
                _commonModel.ShowErrorToast(Resources.ExtensionMarketLoadFailedTitle,
                    result?.Message ?? Resources.ExtensionMarketLoadFailedTitle);
            }
        }
        finally
        {
            IsLoading = false;
            OnPropertyChanged(nameof(ItemCount));
            OnPropertyChanged(nameof(IsEmpty));
            OnPropertyChanged(nameof(UpgradableCount));
            OnPropertyChanged(nameof(HasUpgradable));
        }
    }

    partial void OnIsBusyChanged(bool value)
    {
        foreach (var item in Items)
            item.NotifyBusyStateChanged();
    }
}
