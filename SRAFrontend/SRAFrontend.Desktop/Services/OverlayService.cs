using System.ComponentModel;
using Avalonia.Threading;
using SRAFrontend.Desktop.Controls;
using SRAFrontend.Services;

namespace SRAFrontend.Desktop.Services;

public class OverlayService(IBackendService backendService)
{
    private bool _isBorderEnabled = true;
    private bool _isDebugInfoEnabled;
    private bool _isLogEnabled = true;
    private OverlayWindow? _overlayWindow;

    public void ShowOverlay()
    {
        if (_overlayWindow == null)
        {
            _overlayWindow = new OverlayWindow
            {
                ProcessName = "StarRail"
            };
            ApplyVisibilitySettings();
            _overlayWindow.IsTaskRunning = backendService.IsTaskRunning;
            backendService.Outputted += BackendServiceOnOutputted;
            backendService.PropertyChanged += BackendServiceOnPropertyChanged;
            _overlayWindow.Closed += (_, _) =>
            {
                backendService.Outputted -= BackendServiceOnOutputted;
                backendService.PropertyChanged -= BackendServiceOnPropertyChanged;
                _overlayWindow = null;
            };
        }

        _overlayWindow.Show();
    }

    public void CloseOverlay()
    {
        _overlayWindow?.Close();
    }

    public void SetOverlayBorderEnabled(bool enabled)
    {
        _isBorderEnabled = enabled;
        if (_overlayWindow != null) _overlayWindow.IsBorderEnabled = enabled;
    }

    public void SetOverlayDebugInfoEnabled(bool enabled)
    {
        _isDebugInfoEnabled = enabled;
        if (_overlayWindow != null) _overlayWindow.IsDebugInfoEnabled = enabled;
    }

    public void SetOverlayLogEnabled(bool enabled)
    {
        _isLogEnabled = enabled;
        if (_overlayWindow != null) _overlayWindow.IsLogEnabled = enabled;
    }

    private void ApplyVisibilitySettings()
    {
        if (_overlayWindow == null) return;
        _overlayWindow.IsBorderEnabled = _isBorderEnabled;
        _overlayWindow.IsDebugInfoEnabled = _isDebugInfoEnabled;
        _overlayWindow.IsLogEnabled = _isLogEnabled;
    }

    private void BackendServiceOnOutputted(string obj)
    {
        _overlayWindow?.AppendLog(obj);
    }

    private void BackendServiceOnPropertyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName != nameof(IBackendService.IsTaskRunning)) return;
        Dispatcher.UIThread.Post(() =>
        {
            if (_overlayWindow != null) _overlayWindow.IsTaskRunning = backendService.IsTaskRunning;
        });
    }
}
