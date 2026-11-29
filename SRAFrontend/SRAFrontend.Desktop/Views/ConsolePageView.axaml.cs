using System;
using System.ComponentModel;
using System.Threading.Tasks;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.Threading;
using SRAFrontend.Desktop.ViewModels;

namespace SRAFrontend.Desktop.Views;

public partial class ConsolePageView : UserControl
{
    private const int RefreshDebounceMs = 100;

    /// <summary>视口距底部小于该像素值视为“贴底”，继续跟随最新日志</summary>
    private const double AutoFollowThreshold = 40;

    private bool _refreshScheduled;
    private bool _consoleDirty = true;
    private bool _stdoutDirty = true;

    public ConsolePageView()
    {
        InitializeComponent();
    }

    private void OnModelOnPropertyChanged(object? _, PropertyChangedEventArgs args)
    {
        switch (args.PropertyName)
        {
            case nameof(ConsolePageViewModel.ConsoleLines):
                _consoleDirty = true;
                break;
            case nameof(ConsolePageViewModel.StdoutLines):
                _stdoutDirty = true;
                break;
            default:
                return;
        }

        ScheduleConsoleRefresh();
    }

    /// <summary>防抖合并连续日志事件，避免高频输出时整页行内样式反复重建</summary>
    private void ScheduleConsoleRefresh()
    {
        if (_refreshScheduled) return;
        _refreshScheduled = true;
        Dispatcher.UIThread.Post(async () =>
        {
            await Task.Delay(RefreshDebounceMs);
            _refreshScheduled = false;
            RefreshConsole();
        });
    }

    private void RefreshConsole()
    {
        if (DataContext is ConsolePageViewModel model)
        {
            // 只重建发生变化的一侧，避免高频日志把 stdout 行内集合也反复重建
            if (_consoleDirty)
            {
                ConsoleText.Inlines = model.ConsoleLines;
                _consoleDirty = false;
            }

            if (_stdoutDirty)
            {
                StdoutText.Inlines = model.StdoutLines;
                _stdoutDirty = false;
            }
        }

        // 仅在视口原本贴底时才滚动：ScrollToEnd 会触发布局，且用户回看历史时不应被强制拉回底部
        ScrollToEndIfNearBottom(ConsoleScrollViewer);
        ScrollToEndIfNearBottom(StdoutScrollViewer);
    }

    /// <summary>隐藏标签页的视口未测量（Extent 为 0），不参与贴底判断与滚动</summary>
    private static void ScrollToEndIfNearBottom(ScrollViewer scroller)
    {
        if (scroller.IsEffectivelyVisible && IsNearBottom(scroller)) scroller.ScrollToEnd();
    }

    private static bool IsNearBottom(ScrollViewer scroller)
    {
        return scroller.Offset.Y + scroller.Viewport.Height >= scroller.Extent.Height - AutoFollowThreshold;
    }

    /// <summary>切换标签页时贴底：隐藏期间布局未测量，需要在新内容完成布局后再滚一次</summary>
    private void ConsoleTabs_OnSelectionChanged(object? sender, SelectionChangedEventArgs e)
    {
        Dispatcher.UIThread.Post(() =>
        {
            ScrollToEndIfNearBottom(ConsoleScrollViewer);
            ScrollToEndIfNearBottom(StdoutScrollViewer);
        }, DispatcherPriority.Background);
    }

    protected override void OnLoaded(RoutedEventArgs e)
    {
        base.OnLoaded(e);
        RefreshConsole();
        // 页面切回会重建本视图，OnLoaded 时首次布局尚未完成，ScrollToEnd 会被钳制到 0，
        // 导致后续 IsNearBottom 一直误判为“未贴底”而停止跟随；等首次布局完成后再补一次滚到底
        ConsoleScrollViewer.LayoutUpdated += ScrollToEndAfterLayout;
        if (DataContext is ConsolePageViewModel model)
        {
            model.PropertyChanged += OnModelOnPropertyChanged;
        }
    }

    private void ScrollToEndAfterLayout(object? sender, EventArgs e)
    {
        // 尚未完成测量（Viewport 为 0）时保留订阅，等下一次布局再滚
        if (ConsoleScrollViewer.Viewport.Height <= 0 && StdoutScrollViewer.Viewport.Height <= 0) return;
        ConsoleScrollViewer.LayoutUpdated -= ScrollToEndAfterLayout;
        ScrollToEndIfNearBottom(ConsoleScrollViewer);
        ScrollToEndIfNearBottom(StdoutScrollViewer);
    }

    protected override void OnUnloaded(RoutedEventArgs e)
    {
        base.OnUnloaded(e);
        ConsoleScrollViewer.LayoutUpdated -= ScrollToEndAfterLayout;
        if (DataContext is ConsolePageViewModel model) model.PropertyChanged -= OnModelOnPropertyChanged;
    }
}