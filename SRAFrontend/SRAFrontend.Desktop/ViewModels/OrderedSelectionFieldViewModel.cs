using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;

namespace SRAFrontend.Desktop.ViewModels;

/// <summary>A folder-backed checkbox list with an explicit execution order.</summary>
public partial class OrderedSelectionFieldViewModel : ConfigFieldViewModel
{
    private bool _synchronizing;
    public ObservableCollection<OrderedSelectionOptionViewModel> Options { get; } = [];
    public ObservableCollection<OrderedSelectionOptionViewModel> SelectedOptions { get; } = [];

    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(RefreshOptionsCommand))]
    private bool _isRefreshing;
    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(RefreshOptionsCommand))]
    private bool _refreshable;
    [ObservableProperty] private string _refreshLabel = "扫描攻略文件夹";
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasRefreshError))]
    private string _refreshError = "";
    [ObservableProperty] private string _optionsStatus = "";
    public bool HasRefreshError => !string.IsNullOrWhiteSpace(RefreshError);
    public Func<OrderedSelectionFieldViewModel, Task>? RefreshOptionsRequested { get; set; }

    private static string Identity(string value) => value.EndsWith(".json", StringComparison.OrdinalIgnoreCase)
        ? value[..^5] : value;

    public void SetValue(JsonElement value)
    {
        var text = value.ValueKind == JsonValueKind.String ? value.GetString() ?? "" : "";
        SetSelection(text.Split([';', '；', '\r', '\n'], StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
    }

    public void UpdateOptions(IReadOnlyList<JsonElement> values, IReadOnlyList<string>? labels)
    {
        var next = new List<OrderedSelectionOptionViewModel>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        for (var index = 0; index < values.Count; index++)
        {
            if (values[index].ValueKind != JsonValueKind.String)
                throw new InvalidOperationException("攻略选项必须是文件名。");
            var value = values[index].GetString() ?? "";
            if (value.Length == 0 || !seen.Add(Identity(value)))
                throw new InvalidOperationException("攻略文件名为空或重复。");
            var label = labels?.Count == values.Count ? labels[index] : value;
            next.Add(new OrderedSelectionOptionViewModel(this, value, label));
        }
        // Construct and validate first: a failed scan leaves the old list intact.
        var selected = SelectedOptions.Select(option => option.Value).ToArray();
        Options.Clear();
        foreach (var option in next) Options.Add(option);
        SetSelection(selected);
    }

    private void SetSelection(IEnumerable<string> values)
    {
        _synchronizing = true;
        var removed = 0;
        try
        {
            SelectedOptions.Clear();
            foreach (var option in Options) option.IsSelected = false;
            foreach (var value in values)
            {
                var option = Options.FirstOrDefault(item => string.Equals(Identity(item.Value), Identity(value), StringComparison.OrdinalIgnoreCase));
                if (option == null) { removed++; continue; }
                if (option.IsSelected) continue;
                option.IsSelected = true;
                SelectedOptions.Add(option);
            }
            UpdateOrder(removed);
        }
        finally { _synchronizing = false; }
    }

    internal void SelectionChanged(OrderedSelectionOptionViewModel option)
    {
        if (_synchronizing) return;
        if (option.IsSelected)
        {
            if (!SelectedOptions.Contains(option)) SelectedOptions.Add(option);
        }
        else SelectedOptions.Remove(option);
        UpdateOrder();
    }

    internal void Move(OrderedSelectionOptionViewModel option, int offset)
    {
        var index = SelectedOptions.IndexOf(option);
        var next = index + offset;
        if (index < 0 || next < 0 || next >= SelectedOptions.Count) return;
        SelectedOptions.Move(index, next);
        UpdateOrder();
    }

    private void UpdateOrder(int removed = 0)
    {
        foreach (var option in Options)
        {
            var index = SelectedOptions.IndexOf(option);
            option.Order = index + 1;
            option.CanMoveUp = index > 0;
            option.CanMoveDown = index >= 0 && index < SelectedOptions.Count - 1;
        }
        OptionsStatus = $"文件夹内 {Options.Count} 份攻略，已勾选 {SelectedOptions.Count} 份" +
            (removed == 0 ? "" : $"；已移除 {removed} 个不在文件夹内的条目");
    }

    private bool CanRefreshOptions() => Refreshable && !IsRefreshing;

    [RelayCommand(CanExecute = nameof(CanRefreshOptions))]
    private async Task RefreshOptionsAsync()
    {
        if (!CanRefreshOptions() || RefreshOptionsRequested == null) return;
        IsRefreshing = true;
        RefreshError = "";
        try { await RefreshOptionsRequested(this); }
        catch (Exception error) { RefreshError = $"扫描失败：{error.Message}"; }
        finally { IsRefreshing = false; }
    }

    public override JsonElement GetValueAsJson() =>
        JsonSerializer.SerializeToElement(string.Join(';', SelectedOptions.Select(option => option.Value)));
}

public partial class OrderedSelectionOptionViewModel(
    OrderedSelectionFieldViewModel owner, string value, string label) : ObservableObject
{
    public string Value { get; } = value;
    public string Label { get; } = label;
    [ObservableProperty] private bool _isSelected;
    [ObservableProperty] private int _order;
    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(MoveUpCommand))]
    private bool _canMoveUp;
    [ObservableProperty]
    [NotifyCanExecuteChangedFor(nameof(MoveDownCommand))]
    private bool _canMoveDown;

    partial void OnIsSelectedChanged(bool value) => owner.SelectionChanged(this);

    [RelayCommand(CanExecute = nameof(CanMoveUp))]
    private void MoveUp() => owner.Move(this, -1);
    [RelayCommand(CanExecute = nameof(CanMoveDown))]
    private void MoveDown() => owner.Move(this, 1);
}
