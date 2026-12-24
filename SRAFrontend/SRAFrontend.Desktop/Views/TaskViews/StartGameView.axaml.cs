using System.ComponentModel;
using Avalonia.Controls;
using Avalonia.Input;
using Lang = SRAFrontend.Localization.Resources;
using SRAFrontend.Desktop.ViewModels;
using SRAFrontend.Models;

namespace SRAFrontend.Desktop.Views.TaskViews;

public partial class StartGameView : UserControl
{
    private TaskPageViewModel? _viewModel;

    public StartGameView()
    {
        InitializeComponent();
        CloudAccountConfigLabel.Content = Lang.ResourceManager.GetString("CloudAccountConfig", Lang.Culture);
        Loaded += async (_, _) =>
        {
            if (DataContext is not TaskPageViewModel viewModel) return;
            if (_viewModel is not null)
                _viewModel.GeneralSettings.PropertyChanged -= OnGeneralSettingsPropertyChanged;
            _viewModel = viewModel;
            viewModel.GeneralSettings.PropertyChanged += OnGeneralSettingsPropertyChanged;
            if (viewModel.GeneralSettings.IsCloudDirectEnabled)
                await viewModel.LoadCloudAccountsAsync();
        };
        Unloaded += (_, _) =>
        {
            if (_viewModel is not null)
                _viewModel.GeneralSettings.PropertyChanged -= OnGeneralSettingsPropertyChanged;
            _viewModel = null;
        };
    }

    private async void OnGeneralSettingsPropertyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == nameof(GeneralSettings.IsCloudDirectEnabled)
            && _viewModel?.GeneralSettings.IsCloudDirectEnabled == true)
            await _viewModel.LoadCloudAccountsAsync();
    }

    private void OnAccountTextBoxGotFocus(object? sender, FocusChangedEventArgs e)
    {
        if (DataContext is TaskPageViewModel viewModel)
        {
            viewModel.ToggleAccountTextFocus(true);
        }
    }

    private void OnAccountTextBoxLostFocus(object? sender, FocusChangedEventArgs e)
    {
        if (DataContext is TaskPageViewModel viewModel)
        {
            viewModel.ToggleAccountTextFocus(false);
        }
    }
}