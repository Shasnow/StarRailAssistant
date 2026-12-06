using System.Collections.Generic;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Localization;
using SRAFrontend.Models;

namespace SRAFrontend.Desktop.ViewModels;

/// <summary>
/// 扩展市场中的单张卡片，展示扩展信息并触发安装/升级/卸载。
/// </summary>
public partial class ExtensionMarketCardViewModel : ObservableObject
{
    private readonly ExtensionMarketViewModel _owner;

    public string Identifier { get; }
    public string Name { get; }
    public string Description { get; }
    public string Author { get; }
    public string Latest { get; }
    public string? InstalledVersion { get; }
    public bool Upgradable { get; }
    public IReadOnlyList<string> Capabilities { get; }

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(CanOperate))]
    private bool _isBusy;

    public bool IsInstalled => !string.IsNullOrWhiteSpace(InstalledVersion);
    public bool ShowInstall => !IsInstalled;
    public bool ShowUpgrade => IsInstalled && Upgradable;
    public bool ShowUninstall => IsInstalled;

    public string InstalledVersionText => IsInstalled
        ? string.Format(Resources.Culture, Resources.InstalledVersionFormat, InstalledVersion)
        : Resources.NotInstalledText;

    public bool HasCapabilities => Capabilities.Count > 0;

    public string CapabilitySummary => string.Join(" · ", Capabilities);

    /// <summary>卡片自身不在忙碌且市场没有其它操作在进行时才允许操作。</summary>
    public bool CanOperate => !IsBusy && !_owner.IsBusy;

    public ExtensionMarketCardViewModel(ExtensionMarketItem item, ExtensionMarketViewModel owner)
    {
        _owner = owner;
        Identifier = item.Identifier;
        Name = item.Name;
        Description = item.Description;
        Author = item.Author;
        Latest = item.Latest;
        InstalledVersion = item.InstalledVersion;
        Upgradable = item.Upgradable;
        Capabilities = item.Capabilities;
    }

    [RelayCommand]
    private Task InstallAsync()
    {
        return _owner.InstallAsync(this);
    }

    [RelayCommand]
    private Task UpgradeAsync()
    {
        return _owner.UpgradeAsync(this);
    }

    [RelayCommand]
    private Task UninstallAsync()
    {
        return _owner.UninstallAsync(this);
    }

    internal void NotifyBusyStateChanged()
    {
        OnPropertyChanged(nameof(CanOperate));
    }
}
