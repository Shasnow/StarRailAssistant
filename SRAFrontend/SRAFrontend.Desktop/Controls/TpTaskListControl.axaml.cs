using System;
using System.Collections.ObjectModel;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Media;
using Avalonia.VisualTree;
using SRAFrontend.Desktop.ViewModels;
using SRAFrontend.Models;

namespace SRAFrontend.Desktop.Controls;

public partial class TpTaskListControl : UserControl
{
    private const double DragThreshold = 5;

    private Point _pressPosition;
    private TrailblazePowerTaskItem? _pressedItem;
    private int _pressedIndex = -1;
    private bool _isDragging;
    private int _dropIndex = -1;

    public TpTaskListControl()
    {
        InitializeComponent();
        if (DropIndicator.Background is null)
            DropIndicator.Background = new SolidColorBrush(Color.Parse("#3B82F6"));

        TaskListBox.AddHandler(PointerPressedEvent, OnPointerPressed, RoutingStrategies.Tunnel);
        TaskListBox.AddHandler(PointerMovedEvent, OnPointerMoved, RoutingStrategies.Tunnel, true);
        TaskListBox.AddHandler(PointerReleasedEvent, OnPointerReleased, RoutingStrategies.Tunnel, true);
        TaskListBox.PointerCaptureLost += OnPointerCaptureLost;
    }

    private void OnPointerPressed(object? sender, PointerPressedEventArgs e)
    {
        ResetDrag();
        if (!e.GetCurrentPoint(TaskListBox).Properties.IsLeftButtonPressed) return;

        var container = (e.Source as Visual)?.FindAncestorOfType<ListBoxItem>(includeSelf: true);
        if (container is null) return;

        var index = TaskListBox.IndexFromContainer(container);
        if (index < 0 || TaskListBox.ItemFromContainer(container) is not TrailblazePowerTaskItem item) return;

        _pressedIndex = index;
        _pressedItem = item;
        _pressPosition = e.GetPosition(TaskListBox);
    }

    private void OnPointerMoved(object? sender, PointerEventArgs e)
    {
        if (_pressedItem is null || _pressedIndex < 0) return;

        var point = e.GetCurrentPoint(TaskListBox);
        if (!point.Properties.IsLeftButtonPressed)
        {
            ResetDrag();
            return;
        }

        var position = point.Position;
        if (!_isDragging)
        {
            if (Math.Abs(position.Y - _pressPosition.Y) < DragThreshold &&
                Math.Abs(position.X - _pressPosition.X) < DragThreshold) return;

            _isDragging = true;
            e.Pointer.Capture(TaskListBox);
            TaskListBox.Cursor = new Cursor(StandardCursorType.SizeNorthSouth);
        }

        UpdateDropIndicator(position.Y);
        e.Handled = true;
    }

    private void OnPointerReleased(object? sender, PointerReleasedEventArgs e)
    {
        if (!_isDragging)
        {
            _pressedItem = null;
            _pressedIndex = -1;
            return;
        }

        UpdateDropIndicator(e.GetPosition(TaskListBox).Y);
        var moved = _pressedItem;
        var oldIndex = _pressedIndex;
        var dropIndex = _dropIndex;
        var list = GetTaskList();

        if (moved is not null && list is not null && dropIndex >= 0 &&
            oldIndex >= 0 && oldIndex < list.Count)
        {
            // dropIndex 是原列表中的插入缝隙，位于被拖动项之后时需扣掉自身占位
            var targetIndex = dropIndex > oldIndex ? dropIndex - 1 : dropIndex;
            targetIndex = Math.Clamp(targetIndex, 0, list.Count - 1);
            if (targetIndex != oldIndex)
            {
                list.Move(oldIndex, targetIndex);
                if (DataContext is TaskPageViewModel vm) vm.SelectedTaskItem = moved;
            }
        }

        e.Pointer.Capture(null);
        ResetDrag();
        e.Handled = true;
    }

    private void OnPointerCaptureLost(object? sender, PointerCaptureLostEventArgs e) => ResetDrag();

    private void UpdateDropIndicator(double yInList)
    {
        var count = TaskListBox.ItemCount;
        var dropIndex = -1;
        var indicatorY = 0d;

        for (var i = 0; i < count; i++)
        {
            if (TaskListBox.ContainerFromIndex(i) is not Control container) continue;
            var top = container.TranslatePoint(new Point(0, 0), TaskListBox);
            if (top is null) continue;

            var height = container.Bounds.Height;
            if (yInList < top.Value.Y + height / 2)
            {
                dropIndex = i;
                indicatorY = top.Value.Y;
                break;
            }

            dropIndex = i + 1;
            indicatorY = top.Value.Y + height;
        }

        _dropIndex = dropIndex;
        var hostPoint = dropIndex < 0
            ? null
            : TaskListBox.TranslatePoint(new Point(0, indicatorY), ListHost);
        if (hostPoint is null)
        {
            DropIndicator.IsVisible = false;
            return;
        }

        DropIndicator.Margin = new Thickness(0, Math.Max(0, hostPoint.Value.Y - DropIndicator.Height / 2), 0, 0);
        DropIndicator.IsVisible = true;
    }

    private ObservableCollection<TrailblazePowerTaskItem>? GetTaskList() =>
        (DataContext as TaskPageViewModel)?.TrailblazePowerConfig.TaskList;

    private void ResetDrag()
    {
        _pressedItem = null;
        _pressedIndex = -1;
        _dropIndex = -1;
        _isDragging = false;
        DropIndicator.IsVisible = false;
        TaskListBox.Cursor = null;
    }
}
