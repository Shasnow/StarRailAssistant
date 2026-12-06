using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Interactivity;
using SRAFrontend.Desktop.ViewModels;
using SRAFrontend.Utils;

namespace SRAFrontend.Desktop.Views;

public partial class ExtensionPageView : UserControl
{
    public ExtensionPageView()
    {
        InitializeComponent();
    }

    protected override void OnLoaded(RoutedEventArgs e)
    {
        base.OnLoaded(e);
        (DataContext as ExtensionPageViewModel)?.LoadExtensionsCommand.Execute(null);
    }

    private void Button_OnClick(object? sender, RoutedEventArgs e)
    {
        UrlUtil.OpenUrl("https://catcake.hoshimi.io/");
    }

    private void MarketSearchBox_OnKeyDown(object? sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        (DataContext as ExtensionPageViewModel)?.Market.SearchCommand.Execute(null);
        e.Handled = true;
    }
}