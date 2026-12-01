using System.Text.Json.Serialization;

namespace SRAFrontend.Models;

/// <summary>
/// 客户端错误上报请求体，字段名与 MyAPI /error/report 接口保持一致。
/// </summary>
public class ClientErrorReport
{
    [JsonPropertyName("deviceId")]
    public string DeviceId { get; set; } = string.Empty;
    [JsonPropertyName("appId")]
    public string AppId { get; set; } = string.Empty;
    [JsonPropertyName("appVersion")]
    public string AppVersion { get; set; } = string.Empty;
    [JsonPropertyName("errorType")]
    public string ErrorType { get; set; } = string.Empty;
    [JsonPropertyName("message")]
    public string Message { get; set; } = string.Empty;
    [JsonPropertyName("stackTrace")]
    public string StackTrace { get; set; } = string.Empty;
    /// <summary>上报时客户端最近 100 条日志。</summary>
    [JsonPropertyName("recentLogs")]
    public string RecentLogs { get; set; } = string.Empty;
    [JsonPropertyName("source")]
    public string Source { get; set; } = string.Empty;
    [JsonPropertyName("osVersion")]
    public string OsVersion { get; set; } = string.Empty;
    [JsonPropertyName("timestamp")]
    public long Timestamp { get; set; }
}
