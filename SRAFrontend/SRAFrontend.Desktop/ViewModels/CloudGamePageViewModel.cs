using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Data;
using SRAFrontend.Desktop.Services;
using SRAFrontend.Models;
using SRAFrontend.Services;

namespace SRAFrontend.Desktop.ViewModels;

public partial class CloudGamePageViewModel(
    IBackendService backendService, SettingsService settingsService, CommandPaletteService commands)
    : PageViewModel(PageName.CloudPanel, "\uE1AA")
{
    public GeneralSettings GeneralSettings => settingsService.Settings.General;
    public IBackendService Backend => backendService;

    [RelayCommand]
    private void OpenSettings() => commands.Execute($"view.toggle{PageName.Setting}");
}
