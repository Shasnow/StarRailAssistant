using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Timers;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Threading;

namespace SRAFrontend.Desktop.Controls;

public partial class OverlayWindow : Window
{
    private readonly DispatcherTimer _borderAnimationTimer = new() { Interval = TimeSpan.FromMilliseconds(33) };
    private readonly SolidColorBrush _idleBorderBrush = new(Color.Parse("#4DAA0000"));
    private readonly ConcurrentQueue<string> _logLines = new();
    private readonly ConicGradientBrush _runningBorderBrush = CreateRunningBorderBrush();
    private readonly Timer _followTimer = new(500);

    // 日志最大保留行数
    private readonly int _maxLogLines = 30;
    private bool _isBorderEnabled = true;
    private bool _isTaskRunning;
    private IntPtr _targetHwnd;

    public OverlayWindow()
    {
        InitializeComponent();
        _followTimer.Elapsed += (_, _) => Dispatcher.UIThread.Post(UpdatePosition);
        _borderAnimationTimer.Tick += (_, _) =>
        {
            _runningBorderBrush.Angle = (_runningBorderBrush.Angle + 4) % 360;
            OverlayBorder.InvalidateVisual();
        };
        ApplyBorderState();
    }

    public string ProcessName { get; init; } = Process.GetCurrentProcess().ProcessName;

    public bool IsBorderEnabled
    {
        get => _isBorderEnabled;
        set
        {
            _isBorderEnabled = value;
            ApplyBorderState();
        }
    }

    /// <summary>任务运行时边框切换为彩色旋转灯带。</summary>
    public bool IsTaskRunning
    {
        get => _isTaskRunning;
        set
        {
            _isTaskRunning = value;
            ApplyBorderState();
        }
    }

    public bool IsDebugInfoEnabled
    {
        get => MousePosTextBlock.IsVisible;
        set => MousePosTextBlock.IsVisible = value;
    }

    public bool IsLogEnabled
    {
        get => LogPanel.IsVisible;
        set => LogPanel.IsVisible = value;
    }

    private static ConicGradientBrush CreateRunningBorderBrush()
    {
        var brush = new ConicGradientBrush();
        brush.GradientStops.Add(new GradientStop(Color.Parse("#FF3B30"), 0));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#FFCC00"), 1d / 6));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#34C759"), 2d / 6));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#00C7BE"), 3d / 6));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#007AFF"), 4d / 6));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#AF52DE"), 5d / 6));
        brush.GradientStops.Add(new GradientStop(Color.Parse("#FF3B30"), 1));
        return brush;
    }

    private void ApplyBorderState()
    {
        OverlayBorder.IsVisible = _isBorderEnabled;
        if (_isBorderEnabled && _isTaskRunning)
        {
            OverlayBorder.BorderBrush = _runningBorderBrush;
            OverlayBorder.BorderThickness = new Thickness(6);
            if (!_borderAnimationTimer.IsEnabled) _borderAnimationTimer.Start();
            return;
        }

        _borderAnimationTimer.Stop();
        _runningBorderBrush.Angle = 0;
        OverlayBorder.BorderBrush = _idleBorderBrush;
        OverlayBorder.BorderThickness = new Thickness(2);
    }

    protected override void OnOpened(EventArgs e)
    {
        base.OnOpened(e);
        SetMouseTransparent(); // 设置鼠标穿透
        ExcludeFromCapture(); // 避免叠加层被屏幕截图捕获
        StartFollow(GetWindowHandle(ProcessName));
    }

    protected override void OnClosed(EventArgs e)
    {
        base.OnClosed(e);
        _borderAnimationTimer.Stop();
        StopFollow();
    }

    private static IntPtr GetWindowHandle(string processName)
    {
        var processes = Process.GetProcessesByName(processName);

        foreach (var process in processes)
            if (process.MainWindowHandle != IntPtr.Zero &&
                process.MainWindowTitle.Length > 0)
                return process.MainWindowHandle;

        return IntPtr.Zero;
    }

    private bool IsWindowActive(IntPtr hWnd)
    {
        return User32.GetForegroundWindow() == hWnd;
    }

    // 开始跟随
    private void StartFollow(IntPtr targetHwnd)
    {
        _targetHwnd = targetHwnd;
        _followTimer.Start();
    }

    private void StopFollow()
    {
        _followTimer.Stop();
        _targetHwnd = IntPtr.Zero;
        Hide();
    }

    // 跟随目标窗口位置大小
    private void UpdatePosition()
    {
        if (_targetHwnd == IntPtr.Zero || !User32.IsWindow(_targetHwnd))
        {
            // 游戏可能尚未启动或已重启，保持定时器运行以便重新找到窗口
            _targetHwnd = GetWindowHandle(ProcessName);
            if (_targetHwnd == IntPtr.Zero)
            {
                Hide();
                return;
            }
        }

        if (!IsWindowActive(_targetHwnd))
        {
            Hide();
            return;
        }

        Show();

        // 获取游戏客户区
        User32.GetClientRect(_targetHwnd, out var clientRect);
        User32.ClientToScreen(_targetHwnd, out var point);

        var x = point.X;
        var y = point.Y;
        var w = clientRect.Right - clientRect.Left;
        var h = clientRect.Bottom - clientRect.Top;
        // 过滤无效大小
        if (w <= 0 || h <= 0)
            return;

        Position = new PixelPoint(x, y);
        Width = w / RenderScaling;
        Height = h / RenderScaling;
        if (!IsDebugInfoEnabled) return;
        User32.GetCursorPos(out var cursor);
        var clientCursor = cursor;
        User32.ScreenToClient(_targetHwnd, ref clientCursor);

        // 限制在窗口内才显示
        var inWindow = clientCursor is { X: >= 0, Y: >= 0 } &&
                       clientCursor.X < w && clientCursor.Y < h;

        MousePosTextBlock.Text = inWindow
            ? $"X:{clientCursor.X,4} Y:{clientCursor.Y,4}\nScale X:{clientCursor.X / (double)w:0.0000} Y:{clientCursor.Y / (double)h:0.0000}"
            : "X:N/A Y:N/A\nScale X:N/A Y:N/A";
    }

    public void AppendLog(string message)
    {
        _logLines.Enqueue(message);

        // 限制行数
        while (_logLines.Count > _maxLogLines)
            _logLines.TryDequeue(out _);

        // 快照后遍历，避免迭代时集合被修改
        var snapshot = _logLines.ToArray();
        var sb = new StringBuilder();
        foreach (var line in snapshot)
            sb.AppendLine(line);

        var text = sb.ToString();

        if (Dispatcher.UIThread.CheckAccess())
        {
            LogText.Text = text;
        }
        else
        {
            Dispatcher.UIThread.Invoke(() => LogText.Text = text);
        }
    }

    /// <summary>
    ///     设置鼠标事件穿透
    /// </summary>
    private void SetMouseTransparent()
    {
        var hwnd = TryGetPlatformHandle()?.Handle;
        if (hwnd == null) return;

        const int gwlExStyle = -20;
        const int wsExTransparent = 0x00000020;
        const int wsExLayered = 0x00080000;

        var exStyle = User32.GetWindowLongPtr(hwnd.Value, gwlExStyle);
        User32.SetWindowLongPtr(hwnd.Value, gwlExStyle, exStyle | wsExTransparent | wsExLayered);
    }

    /// <summary>
    ///     设置窗口不参与屏幕截图（WDA_EXCLUDEFROMCAPTURE，Windows 10 2004+）。
    ///     登录阶段后端会关闭后台截图改用屏幕抓取，叠加层置顶会遮挡游戏画面导致 OCR 失败；
    ///     设置后叠加层对用户可见，但不会出现在截图里。系统不支持时静默忽略。
    /// </summary>
    private void ExcludeFromCapture()
    {
        var hwnd = TryGetPlatformHandle()?.Handle;
        if (hwnd == null) return;

        const uint wdaExcludeFromCapture = 0x00000011;
        User32.SetWindowDisplayAffinity(hwnd.Value, wdaExcludeFromCapture);
    }
}

internal static class User32
{
    // 获得窗口客户区坐标（游戏真实显示区域）
    [DllImport("user32.dll")]
    public static extern bool GetClientRect(IntPtr hWnd, out Rect rect);

    // 客户区坐标转屏幕坐标
    [DllImport("user32.dll")]
    public static extern bool ClientToScreen(IntPtr hWnd, out Point lpPoint);

    [DllImport("user32.dll")]
    public static extern bool IsWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern IntPtr GetWindowLongPtr(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll")]
    public static extern IntPtr SetWindowLongPtr(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    public static extern bool SetWindowDisplayAffinity(IntPtr hWnd, uint dwAffinity);

    [DllImport("user32.dll")]
    public static extern bool SendMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool GetCursorPos(out Point lpPoint);

    [DllImport("user32.dll")]
    public static extern bool ScreenToClient(IntPtr hWnd, ref Point lpPoint);

    [StructLayout(LayoutKind.Sequential)]
    public struct Rect
    {
        public int Left, Top, Right, Bottom;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Point
    {
        public int X;
        public int Y;
    }
}