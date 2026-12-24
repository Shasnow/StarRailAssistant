using Avalonia.Controls;
using Avalonia.Input;
using Lang = SRAFrontend.Localization.Resources;
using SRAFrontend.Desktop.ViewModels;

namespace SRAFrontend.Desktop.Views.TaskViews;

public partial class StartGameView : UserControl
{
    public StartGameView()
    {
        InitializeComponent();
        CloudAccountConfigLabel.Content = Lang.ResourceManager.GetString("CloudAccountConfig", Lang.Culture);
        Loaded += async (_, _) =>
        {
            if (DataContext is TaskPageViewModel viewModel)
                await viewModel.LoadCloudAccountsAsync();
        };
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