using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using SRAFrontend.Models;
using SRAFrontend.Services;
using SRAFrontend.Localization;

namespace SRAFrontend.Desktop.ViewModels;

public partial class ExtensionConfigDialogViewModel : ObservableObject
{
    private readonly string _extensionId;
    private readonly IBackendService _backendService;

    [ObservableProperty] private bool _isLoading = true;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasRefreshError))]
    private string _refreshError = "";

    public bool HasRefreshError => !string.IsNullOrWhiteSpace(RefreshError);

    public ObservableCollection<ConfigFieldViewModel> Fields { get; } = [];
    public bool HasLoadedSchema { get; private set; }

    public ExtensionConfigDialogViewModel(string extensionId, IBackendService backendService)
    {
        _extensionId = extensionId;
        _backendService = backendService;
    }

    public async Task LoadAsync()
    {
        IsLoading = true;
        HasLoadedSchema = false;
        RefreshError = "";
        try
        {
            var schema = await _backendService.GetExtensionSchemaAsync(_extensionId);
            if (schema == null)
            {
                IsLoading = false;
                return;
            }

            var configValues = new Dictionary<string, JsonElement>();
            var configJson = await _backendService.GetExtensionConfigAsync(_extensionId);
            if (string.IsNullOrWhiteSpace(configJson))
            {
                RefreshError = "后台未返回当前配置，保留原有内容，请重新加载。";
                return;
            }
            if (!string.IsNullOrWhiteSpace(configJson))
            {
                using var doc = JsonDocument.Parse(configJson);
                foreach (var prop in doc.RootElement.EnumerateObject())
                    configValues[prop.Name] = prop.Value.Clone();
            }

            // 先完整解析新字段，失败时保留原草稿，避免半份 Schema 覆盖配置。
            var nextFields = new List<ConfigFieldViewModel>();
            foreach (var (key, prop) in schema.Properties)
            {
                var field = CreateFieldByType(key, prop);
                var defaultElement = JsonSerializer.SerializeToElement(prop.Default);
                if (configValues.TryGetValue(key, out var currentVal) &&
                    currentVal.ValueKind != JsonValueKind.Undefined)
                    ApplyValue(field, currentVal);
                else if (defaultElement.ValueKind != JsonValueKind.Undefined)
                    ApplyValue(field, defaultElement);

                nextFields.Add(field);
            }
            Fields.Clear();
            foreach (var field in nextFields)
                Fields.Add(field);
            HasLoadedSchema = true;
        }
        finally
        {
            IsLoading = false;
        }
    }

    private ConfigFieldViewModel CreateFieldByType(string key, ExtensionSchemaProperty prop)
    {
        if (prop.OrderedSelection && prop.Type == "string" && prop.SelectionValues != null)
        {
            var field = new OrderedSelectionFieldViewModel
            {
                Key = key, Label = string.IsNullOrEmpty(prop.Title) ? key : prop.Title,
                Description = prop.Description, Refreshable = prop.Refreshable,
                RefreshLabel = string.IsNullOrWhiteSpace(prop.RefreshLabel) ? Resources.RefreshText : prop.RefreshLabel,
                RefreshOptionsRequested = RefreshOrderedOptionsAsync
            };
            field.UpdateOptions(prop.SelectionValues, prop.SelectionLabels);
            return field;
        }
        // Yukki：枚举优先于基础类型，难度数字仍按数字保存。
        // 空枚举也保留下拉和自定义输入，方便用户添加攻略后刷新选项。
        if (prop.Enum != null)
        {
            var field = new EnumFieldViewModel
            {
                Key = key, Label = string.IsNullOrEmpty(prop.Title) ? key : prop.Title, Description = prop.Description,
                AllowCustom = prop.AllowCustom && prop.Type == "string",
                Refreshable = prop.Refreshable,
                RefreshLabel = string.IsNullOrWhiteSpace(prop.RefreshLabel) ? Resources.RefreshText : prop.RefreshLabel,
                RefreshOptionsRequested = RefreshFieldOptionsAsync
            };
            field.UpdateOptions(prop.Enum, prop.EnumLabels);
            return field;
        }

        // 根据字段类型创建对应的子类，确保只实例化一个控件模板，
        // 而不是把三种控件都创建出来再用 IsVisible 隐藏。
        return prop.Type switch
        {
            "integer" => new IntegerFieldViewModel
            {
                Key = key, Label = string.IsNullOrEmpty(prop.Title) ? key : prop.Title, Description = prop.Description,
                Minimum = prop.Minimum ?? decimal.MinValue,
                Maximum = prop.Maximum ?? decimal.MaxValue
            },
            "boolean" => new BooleanFieldViewModel
            {
                Key = key, Label = string.IsNullOrEmpty(prop.Title) ? key : prop.Title, Description = prop.Description
            },
            _ => new StringFieldViewModel
            {
                Key = key, Label = string.IsNullOrEmpty(prop.Title) ? key : prop.Title, Description = prop.Description
            }
        };
    }

    /// <summary>重新读取 schema，只更新枚举字段的可选项，保留当前值与未保存的修改。</summary>
    [RelayCommand]
    private async Task RefreshAsync()
    {
        if (IsLoading) return;
        IsLoading = true;
        RefreshError = "";
        try
        {
            var schema = await _backendService.GetExtensionSchemaAsync(_extensionId);
            if (schema == null)
            {
                RefreshError = Resources.OptionsBackendErrorMessage;
                return;
            }

            foreach (var field in Fields.OfType<EnumFieldViewModel>())
                if (schema.Properties.TryGetValue(field.Key, out var prop) && prop.Enum != null)
                    field.UpdateOptions(prop.Enum, prop.EnumLabels);
            foreach (var field in Fields.OfType<OrderedSelectionFieldViewModel>())
                if (schema.Properties.TryGetValue(field.Key, out var prop) &&
                    prop.OrderedSelection && prop.SelectionValues != null)
                    field.UpdateOptions(prop.SelectionValues, prop.SelectionLabels);
        }
        catch (Exception error)
        {
            RefreshError = string.Format(Resources.Culture, Resources.RefreshFailedError, error.Message);
        }
        finally
        {
            IsLoading = false;
        }
    }

    private async Task RefreshOrderedOptionsAsync(OrderedSelectionFieldViewModel field)
    {
        var schema = await _backendService.GetExtensionSchemaAsync(_extensionId);
        if (schema == null || !schema.Properties.TryGetValue(field.Key, out var prop) ||
            !prop.OrderedSelection || prop.SelectionValues == null)
            throw new InvalidOperationException(Resources.OptionsBackendErrorMessage);
        field.UpdateOptions(prop.SelectionValues, prop.SelectionLabels);
    }

    private async Task RefreshFieldOptionsAsync(EnumFieldViewModel field)
    {
        var schema = await _backendService.GetExtensionSchemaAsync(_extensionId);
        if (schema == null || !schema.Properties.TryGetValue(field.Key, out var prop) || prop.Enum == null)
            throw new InvalidOperationException(Resources.OptionsBackendErrorMessage);
        field.UpdateOptions(prop.Enum, prop.EnumLabels);
    }

    private static void ApplyValue(ConfigFieldViewModel field, JsonElement value)
    {
        switch (field)
        {
            case OrderedSelectionFieldViewModel ordered:
                ordered.SetValue(value);
                break;
            case EnumFieldViewModel ef:
                ef.SetValue(value);
                break;
            case StringFieldViewModel sf:
                sf.Value = value.ValueKind == JsonValueKind.String
                    ? value.GetString() ?? ""
                    : value.ToString();
                break;
            case IntegerFieldViewModel iF:
                if (value.TryGetInt64(out var l))
                    iF.Value = l;
                break;
            case BooleanFieldViewModel bf:
                bf.Value = value.ValueKind == JsonValueKind.True;
                break;
        }
    }

    public async Task SaveAsync()
    {
        var dict = new Dictionary<string, JsonElement>();
        foreach (var field in Fields)
            dict[field.Key] = field.GetValueAsJson();
        // CLI-over-stdio 必须将整个 JSON 保留为一个参数，路径中的空格、
        // 分号和单引号不能被命令解析拆开。--json 必须位于该参数之前。
        var json = JsonSerializer.Serialize(dict).Replace("'", "\\u0027");
        var result = await _backendService.SendInputAndWaitObjectAsync(
            $"extension config set {_extensionId} --json '{json}'");
        if (result is not { Success: true })
            throw new InvalidOperationException(result?.Message ?? "后台未确认配置保存，请重试。");

        var savedJson = await _backendService.GetExtensionConfigAsync(_extensionId);
        if (string.IsNullOrWhiteSpace(savedJson))
            throw new InvalidOperationException("配置已提交，但未能核验保存结果，请重试。");
        using var saved = JsonDocument.Parse(savedJson);
        foreach (var (key, expected) in dict)
            if (!saved.RootElement.TryGetProperty(key, out var actual) || !JsonElement.DeepEquals(expected, actual))
                throw new InvalidOperationException($"配置“{key}”未完整保存，请重试。");
    }
}
