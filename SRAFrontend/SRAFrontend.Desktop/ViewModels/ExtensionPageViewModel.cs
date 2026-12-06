using System.Collections.ObjectModel;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Data;
using SRAFrontend.Services;

namespace SRAFrontend.Desktop.ViewModels;

public partial class ExtensionPageViewModel : PageViewModel
{
    private readonly IBackendService _backendService;

    [ObservableProperty]
    private int _selectedTabIndex;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsEmpty))]
    private bool _isLoadingExtensions;

    public ObservableCollection<ExtensionCardViewModel> Extensions { get; } = [];

    /// <summary>扩展市场标签页的视图模型。</summary>
    public ExtensionMarketViewModel Market { get; }

    /// <summary>当前已加载的扩展数量，用于标题栏的计数徽标。</summary>
    public int ExtensionCount => Extensions.Count;

    /// <summary>列表为空且不在加载中时展示空状态，避免加载瞬间闪现空状态。</summary>
    public bool IsEmpty => Extensions.Count == 0 && !IsLoadingExtensions;

    public ExtensionPageViewModel(IBackendService backendService, CommonModel commonModel)
        : base(PageName.Extension, "\uE596")
    {
        _backendService = backendService;
        Market = new ExtensionMarketViewModel(backendService, commonModel, RefreshExtensionsAsync);
    }

    /// <summary>
    /// 自动加载（页面导航时调用）。每次进入页面都刷新，保证市场操作后列表不过期。
    /// </summary>
    [RelayCommand]
    private async Task LoadExtensionsAsync()
    {
        await RefreshExtensionsAsync();
    }

    /// <summary>
    /// 手动刷新（用户点击刷新按钮），无视缓存
    /// </summary>
    [RelayCommand]
    private async Task RefreshExtensionsAsync()
    {
        if (IsLoadingExtensions) return;
        IsLoadingExtensions = true;
        try
        {
            var extensions = await _backendService.GetExtensionsAsync();
            Extensions.Clear();
            foreach (var info in extensions)
                Extensions.Add(new ExtensionCardViewModel(info, _backendService));
        }
        finally
        {
            IsLoadingExtensions = false;
            OnPropertyChanged(nameof(ExtensionCount));
            OnPropertyChanged(nameof(IsEmpty));
        }
    }

    partial void OnSelectedTabIndexChanged(int value)
    {
        // 首次切换到「扩展市场」标签时加载索引
        if (value == 1)
            Market.EnsureLoadedCommand.Execute(null);
    }
}
