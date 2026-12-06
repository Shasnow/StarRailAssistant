using System.Collections.Generic;
using System.Text.Json.Serialization;

namespace SRAFrontend.Models;

/// <summary>
/// 扩展市场条目，对应后端 <c>extension search --json</c> 返回的 data 元素。
/// </summary>
public class ExtensionMarketItem
{
    [JsonPropertyName("identifier")]
    public string Identifier { get; set; } = "";
    [JsonPropertyName("name")]
    public string Name { get; set; } = "";
    [JsonPropertyName("description")]
    public string Description { get; set; } = "";
    [JsonPropertyName("author")]
    public string Author { get; set; } = "";
    [JsonPropertyName("latest")]
    public string Latest { get; set; } = "";
    [JsonPropertyName("capabilities")]
    public List<string> Capabilities { get; set; } = [];
    [JsonPropertyName("installed_version")]
    public string? InstalledVersion { get; set; }
    [JsonPropertyName("upgradable")]
    public bool Upgradable { get; set; }
}
