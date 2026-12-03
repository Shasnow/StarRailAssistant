using System;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using SRAFrontend.Desktop.ViewModels;

namespace SRAFrontend.Desktop.Views;

public partial class CurrencyWarsConfigWindow : Window
{
    private CurrencyWarsConfigViewModel Model => (CurrencyWarsConfigViewModel)DataContext!;
    private bool _inNativeSizeMove;

    public CurrencyWarsConfigWindow()
    {
        InitializeComponent();
        SizeChanged += (_, e) => UpdateColumns(e.NewSize.Width);
    }

    private void UpdateColumns(double width)
    {
        if (_inNativeSizeMove || width <= 0) return;
        // Separate thresholds keep ordinary resizes and fractional DPI rounding from flipping the layout.
        if (width <= 656 && !Classes.Contains("compact")) Classes.Add("compact");
        else if (width >= 720 && Classes.Contains("compact")) Classes.Remove("compact");
    }

    private nint HandleSizeMove(nint hwnd, uint message, nint wParam, nint lParam, ref bool handled)
    {
        if (message == 0x0231) _inNativeSizeMove = true; // WM_ENTERSIZEMOVE
        if (message == 0x0232) // WM_EXITSIZEMOVE
        {
            _inNativeSizeMove = false;
            UpdateColumns(ClientSize.Width);
        }
        return 0;
    }

    public Task ShowForOwnerAsync(Window owner)
    {
        var screen = owner.Screens.ScreenFromWindow(owner);
        if (screen != null) FitToWorkingArea(screen.WorkingArea.Size, screen.Scaling);
        return ShowDialog(owner);
    }

    public void FitToWorkingArea(PixelSize pixels, double scaling)
    {
        // The work area excludes the taskbar. Reserve room for the native window frame as well.
        var workArea = pixels.ToSize(scaling);
        var width = Math.Max(1, Math.Min(Width, Math.Floor(workArea.Width - 32)));
        var height = Math.Max(1, Math.Min(Height, Math.Floor(workArea.Height - 56)));
        MinWidth = Math.Min(MinWidth, width);
        MinHeight = Math.Min(MinHeight, height);
        Width = width;
        Height = height;
    }

    protected override async void OnOpened(EventArgs e)
    {
        if (OperatingSystem.IsWindows()) Win32Properties.AddWndProcHookCallback(this, HandleSizeMove);
        base.OnOpened(e);
        UpdateColumns(ClientSize.Width);
        await Model.LoadPageAsync();
    }

    protected override void OnClosed(EventArgs e)
    {
        if (OperatingSystem.IsWindows()) Win32Properties.RemoveWndProcHookCallback(this, HandleSizeMove);
        base.OnClosed(e);
    }

    private async void ReloadClicked(object? sender, RoutedEventArgs e) => await Model.LoadPageAsync();
    private void CancelClicked(object? sender, RoutedEventArgs e) => Close();

    private async void SaveClicked(object? sender, RoutedEventArgs e)
    {
        if (await Model.TrySaveAsync()) Close();
    }

    protected override void OnClosing(WindowClosingEventArgs e)
    {
        base.OnClosing(e);
        if (Model.IsSaving) e.Cancel = true;
    }
}
