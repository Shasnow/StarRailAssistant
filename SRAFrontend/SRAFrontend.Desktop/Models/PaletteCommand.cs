using System.Collections.Generic;

namespace SRAFrontend.Desktop.Models;

/// <summary>命令分组，决定命令面板中的排列顺序（同组内按注册顺序）。</summary>
public enum PaletteCategory
{
    Task,
    Tools,
    View,
    Sra,
    Link,
    Developer,
    /// <summary>后端 CLI 命令补全与历史输入（命令面板内动态生成）</summary>
    Terminal
}

/// <summary>命令面板中一条结果的来源</summary>
public enum PaletteCommandKind
{
    /// <summary>通过 <c>CommandPaletteService</c> 注册的可执行命令</summary>
    Registered,

    /// <summary>后端 CLI 命令补全项（以 <c>&gt;</c> 触发）</summary>
    BackendCommand,

    /// <summary>最近执行过的后端命令</summary>
    History
}

/// <summary>
/// 命令面板中一条命令的元数据（对应 VS Code 的 contributes.commands）：
/// <paramref name="id"/> 是唯一标识，<paramref name="title"/> 为本地化名称，右侧可带快捷键提示。
/// 处理器由 <c>CommandPaletteService.Register</c> 按 ID 绑定，不在元数据上保存。
/// 补全项与历史项不注册处理器，由 <c>MainWindowViewModel</c> 在命令面板内单独处理。
/// </summary>
public sealed class PaletteCommand(string id, string title, PaletteCategory category, string? shortcut = null,
    string? subtitle = null, PaletteCommandKind kind = PaletteCommandKind.Registered)
{
    public string Id { get; } = id;
    public string Title { get; } = title;
    public PaletteCategory Category { get; } = category;
    public string? Shortcut { get; } = shortcut;
    public bool HasShortcut => !string.IsNullOrEmpty(Shortcut);
    public PaletteCommandKind Kind { get; } = kind;

    /// <summary>列表第二行：注册命令显示 ID，后端补全项为空，历史项显示「历史」</summary>
    public string Subtitle => subtitle ?? Id;

    public bool HasSubtitle => !string.IsNullOrEmpty(Subtitle);
}

/// <summary>后端 <c>commands --json</c> 返回的一条命令及其一行说明。</summary>
public sealed record BackendCommandInfo(string Name, string? Help);

/// <summary>后端 <c>commands --json</c> 返回的可用命令列表。</summary>
public sealed record BackendCommandList(IReadOnlyList<BackendCommandInfo> Commands);
