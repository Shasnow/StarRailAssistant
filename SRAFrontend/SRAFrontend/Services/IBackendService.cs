using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Threading.Tasks;
using SRAFrontend.Models;

namespace SRAFrontend.Services;

public interface IBackendService : INotifyPropertyChanged
{
    const string StartMarker = "[Start]";
    const string DoneMarker = "[Done]";
    bool IsTaskRunning { get; set; }
    /// <summary>后端 stderr 日志行（loguru 输出）</summary>
    event Action<string>? Outputted;
    /// <summary>后端 stdout 原始输出行（CLI 标准输出与 --json 协议响应），与 stderr 日志分流</summary>
    event Action<string>? StandardOutputted;
    bool SendInput(string input);
    Task<bool> SendInputAsync(string input);
    Task<string?> SendInputAndWaitOutputAsync(string command, TimeSpan? timeout = null);
    Task<T?> SendInputAndWaitObjectAsync<T>(string command, TimeSpan? timeout = null);
    Task<R?> SendInputAndWaitObjectAsync(string command, TimeSpan? timeout = null);
    bool StartBackend(string arguments);
    bool StopBackend();
    Task<bool> RestartBackendAsync(string arguments);
    Task<bool> TaskRunAsync(string? configName);
    Task<bool> TaskSingleAsync(string taskName, string? configName);
    Task<string?> TaskListAsync();
    Task<bool> TaskStopAsync();
    Task<R> GetTaskStatusAsync();
    Task<Strategy[]> GetStrategiesAsync();
    Task<R?> InstallStrategyAsync(string filePath);
    Task<TpTask[]> GetTpConfigAsync();
    Task<(string Message, byte[])> GetGameScreenshotBytesAsync();
    Task<ExtensionInfo[]> GetExtensionsAsync();
    Task<ExtensionSchema?> GetExtensionSchemaAsync(string extensionId);
    Task<string?> GetExtensionConfigAsync(string extensionId);
    Task<R<ExtensionMarketItem[]>?> SearchExtensionsAsync(string keyword, bool refresh = false);
    Task<R?> InstallExtensionAsync(string identifier, string? proxy = null, bool refresh = false);
    Task<R?> UpgradeExtensionAsync(string? identifier = null, bool all = false,
                                  string? proxy = null, bool refresh = false);
    Task<R?> UninstallExtensionAsync(string identifier);
    Task<R?> OperatorCallAsync(string method, object? parameters);
    Task<System.Text.Json.Nodes.JsonNode?> CloudGetAsync(string path);
    string CloudBaseUrl { get; }
    Task<System.Text.Json.Nodes.JsonNode?> CloudPostAsync(string path, object? body = null);
    Task<System.Text.Json.Nodes.JsonNode?> CloudPutAsync(string path, object body);
    Task CloudDeleteAsync(string path);
    Task<byte[]> GetCloudScreenshotAsync();
    Task<System.Text.Json.Nodes.JsonNode?> CallCloudOperatorAsync(string method, object parameters);
}

public record R<T>(bool Success, string Message, T Data);
public record R(bool Success, string Message, object? Data = null);