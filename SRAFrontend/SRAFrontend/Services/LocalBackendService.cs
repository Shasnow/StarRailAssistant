using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Net.Http;
using System.Net.Http.Json;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;
using SRAFrontend.Models;
using SRAFrontend.Localization;

namespace SRAFrontend.Services;

public abstract class LocalBackendService(ILogger<LocalBackendService> logger)
    : IBackendService
{
    private readonly SemaphoreSlim _commandLock = new(1, 1);
    private readonly SemaphoreSlim _cloudServerLock = new(1, 1);
    private static readonly HttpClient CloudClient = new() { Timeout = TimeSpan.FromSeconds(20) };
    public string CloudBaseUrl => $"http://127.0.0.1:{_cloudPort}";
    private int _cloudPort;
    private Process? _backendProcess;
    private TaskCompletionSource<string>? _outputTcs;
    public abstract string FileName { get; set; }
    public abstract string WorkingDirectory { get; set; }
    public abstract string MainArgument { get; set; }
    /// <summary>启动后端进程时附加/覆盖的环境变量；默认不覆盖任何变量</summary>
    public virtual IReadOnlyDictionary<string, string>? EnvironmentVariables => null;
    public event PropertyChangedEventHandler? PropertyChanged;
    public event Action<string>? Outputted;
    public event Action<string>? StandardOutputted;

    public bool IsTaskRunning
    {
        get;
        set
        {
            if (field == value) return;
            field = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(IsTaskRunning)));
        }
    }

    public bool SendInput(string input)
    {
        if (string.IsNullOrWhiteSpace(input))
        {
            logger.LogWarning("Attempted to send empty input to backend process.");
            return false;
        }

        if (_backendProcess == null || _backendProcess.HasExited)
        {
            logger.LogWarning("Attempted to send input to backend process, but it is not running. Input: {Input}",
                input);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.InputSendProcessErrorMessage, input));
            return false;
        }

        try
        {
            logger.LogInformation("Sending input to backend process: {Input}", input);
            _backendProcess.StandardInput.WriteLine(input);
            return true;
        }
        catch (IOException e)
        {
            logger.LogError(e, "Fail to send input to backend process: {Message}", e.Message);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.InputSendFailedMessage, e.Message, input));
            return false;
        }
    }

    public async Task<bool> SendInputAsync(string input)
    {
        if (string.IsNullOrWhiteSpace(input))
        {
            logger.LogWarning("Attempted to send empty input to backend process.");
            return false;
        }

        if (_backendProcess == null || _backendProcess.HasExited)
        {
            logger.LogWarning("Attempted to send input to backend process, but it is not running. Input: {Input}",
                input);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.InputSendProcessErrorMessage, input));
            return false;
        }

        try
        {
            logger.LogInformation("Sending input to backend process: {Input}", input);
            await _backendProcess.StandardInput.WriteLineAsync(input);
            return true;
        }
        catch (IOException e)
        {
            logger.LogError(e, "Fail to send input to backend process: {Message}", e.Message);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.InputSendFailedMessage, e.Message, input));
            return false;
        }
    }

    public bool StartBackend(string arguments)
    {
        if (_backendProcess is not null) return true; // 已在运行
        // 含目录分隔符时视为显式路径，直接校验存在性；
        // 否则视为 PATH 命令（如 sra-cli、uv），交由系统在启动时解析
        var isExplicitPath = FileName.IndexOfAny(['/', '\\']) >= 0;
        if (isExplicitPath && !File.Exists(FileName))
        {
            logger.LogError("Backend executable not found: {FileName}", FileName);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.BackendExecutableMissingError, FileName));
            return false;
        }

        var fullArguments = $"{MainArgument} {arguments}".Trim();
        logger.LogInformation("Starting backend {fileName} with arguments: {Arguments}", FileName, fullArguments);
        try
        {
            _backendProcess = new Process();
            _backendProcess.StartInfo = new ProcessStartInfo
            {
                UseShellExecute = false,
                FileName = FileName,
                Arguments = fullArguments,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardInputEncoding = new UTF8Encoding(false, true),
                StandardOutputEncoding = new UTF8Encoding(false, true),
                StandardErrorEncoding = new UTF8Encoding(false, true),
                CreateNoWindow = true,
                WorkingDirectory = WorkingDirectory
            };
            if (EnvironmentVariables is not null)
                foreach (var (key, value) in EnvironmentVariables)
                    _backendProcess.StartInfo.Environment[key] = value;
            _backendProcess.EnableRaisingEvents = true; // 启用Exited事件
            _backendProcess.OutputDataReceived += OnBackendProcessOutputDataReceived;
            _backendProcess.ErrorDataReceived += OnBackendProcessErrorDataReceived;
            _backendProcess.Exited += OnBackendProcessExited;

            _backendProcess.Start();
            _backendProcess.BeginOutputReadLine();
            _backendProcess.BeginErrorReadLine();
            logger.LogInformation("Backend process started successfully (PID: {Pid})", _backendProcess.Id);
            return true;
        }
        catch (Exception e)
        {
            logger.LogError(e, "Fail to start SRA: {Message}", e.Message);
            Outputted?.Invoke(string.Format(Resources.Culture, Resources.BackendLaunchFailedError, e.Message));
            CleanupProcessResources();
            return false;
        }
    }

    public bool StopBackend()
    {
        if (_backendProcess == null) return false;
        try
        {
            if (_backendProcess.HasExited) return false;
            logger.LogInformation("Stopping backend (PID: {Pid})", _backendProcess.Id);
            // 优先发送停止命令，优雅退出）
            SendInput("exit");
            // 等待5秒，若未退出则强制终止
            if (_backendProcess.WaitForExit(5000)) return true;
            _backendProcess.Kill();
            logger.LogWarning("Terminating backend process (PID: {Pid})", _backendProcess.Id);
            return true;
        }
        catch (Exception e)
        {
            logger.LogError(e, "Fail to stop backend process: {Message}", e.Message);
            return false;
        }
    }

    public async Task<bool> RestartBackendAsync(string arguments)
    {
        logger.LogInformation("Restarting backend process.");
        StopBackend();
        await Task.Delay(200);
        return StartBackend(arguments);
    }

    public Task<bool> TaskRunAsync(string? configName)
    {
        return SendInputAsync(string.IsNullOrEmpty(configName) ? "task run" : $"task run {configName}");
    }

    public Task<bool> TaskSingleAsync(string taskName, string? configName)
    {
        return SendInputAsync(string.IsNullOrEmpty(configName)
            ? $"task single {taskName}"
            : $"task single {taskName} --config {configName}");
    }

    public Task<bool> TaskStopAsync()
    {
        return SendInputAsync("task stop");
    }

    public Task<string?> TaskListAsync()
    {
        return SendInputAndWaitOutputAsync("task list --json");
    }

    public async Task<R> GetTaskStatusAsync()
    {
        return await SendInputAndWaitObjectAsync("task status --json") ?? new R(false, "No response from backend");
    }

    public async Task<Strategy[]> GetStrategiesAsync()
    {
        return await SendInputAndWaitObjectAsync<Strategy[]>("strategy list --json") ?? [];
    }

    public Task<R?> InstallStrategyAsync(string filePath)
    {
        return SendInputAndWaitObjectAsync($"strategy install \"{filePath}\" --json");
    }

    public async Task<TpTask[]> GetTpConfigAsync()
    {
        var res = await SendInputAndWaitObjectAsync<Dictionary<string, TpTask>>("tpconfig --json");
        return res is null ? [] : [.. res.Values];
    }

    public async Task<(string Message, byte[])> GetGameScreenshotBytesAsync()
    {
        var screenshotPath = Path.Combine(WorkingDirectory, "screenshot.jpg");
        var param = new
        {
            save_path = screenshotPath,
            background = true,
            resize = new[] { 1280, 720 },
            // 让浏览器合成器直接输出 720p JPEG，跳过 PNG 编解码与 PIL 重采样
            jpeg_quality = 80
        };
        var result = await SendInputAndWaitObjectAsync($"operator call screenshot '{JsonSerializer.Serialize(param)}' --json");
        switch (result)
        {
            case null:
                logger.LogError("Failed to create screenshot: No response from backend.");
                return ("No response from backend.", []);
            case { Success: true }:
                var screenshotBytes = await File.ReadAllBytesAsync(screenshotPath);
                return (result.Message, screenshotBytes);
            default:
                logger.LogError("Failed to create screenshot.");
                return (result.Message, []);
        }
    }

    public async Task<ExtensionInfo[]> GetExtensionsAsync()
    {
        return await SendInputAndWaitObjectAsync<ExtensionInfo[]>("extension list --json") ?? [];
    }

    public async Task<ExtensionSchema?> GetExtensionSchemaAsync(string extensionId)
    {
        return await SendInputAndWaitObjectAsync<ExtensionSchema>($"extension schema {extensionId} --json");
    }

    public async Task<string?> GetExtensionConfigAsync(string extensionId)
    {
        var obj = await SendInputAndWaitObjectAsync<object>($"extension config get {extensionId} --json");
        return obj == null ? null : JsonSerializer.Serialize(obj);
    }

    public async Task<string?> SendInputAndWaitOutputAsync(string command, TimeSpan? timeout = null)
    {
        await _commandLock.WaitAsync();
        try
        {
            if (_backendProcess == null || _backendProcess.HasExited)
            {
                logger.LogWarning(
                    "Attempted to send command to backend process, but it is not running. Command: {Command}", command);
                return null;
            }

            // RunContinuationsAsynchronously：防止 TrySetResult 在输出读取线程上内联执行
            // 等待者的延续（含锁释放与下一条命令的 tcs 赋值），避免字段交错覆盖
            var tcs = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
            _outputTcs = tcs;
            if (await SendInputAsync(command))
                return await tcs.Task.WaitAsync(timeout ?? TimeSpan.FromSeconds(10));
            return null;
        }
        catch (TimeoutException)
        {
            logger.LogError("Command timed out: {Command}", command);
            return null;
        }
        catch (OperationCanceledException)
        {
            logger.LogWarning("Command canceled: {Command}", command);
            return null;
        }
        finally
        {
            _outputTcs = null;
            _commandLock.Release();
        }
    }

    public async Task<T?> SendInputAndWaitObjectAsync<T>(string command, TimeSpan? timeout = null)
    {
        var output = await SendInputAndWaitOutputAsync(command, timeout);
        if (output == null) return default;
        try
        {
            var response = JsonSerializer.Deserialize<R<T>>(output, options: JsonSerializerOptions.Web);
            if (response is { Success: true })
                return response.Data;
        }
        catch (JsonException ex)
        {
            logger.LogError(ex, "Failed to deserialize JSON response for command: {Command}", command);
        }
        return default;
    }

    public async Task<R?> SendInputAndWaitObjectAsync(string command, TimeSpan? timeout = null)
    {
        var output = await SendInputAndWaitOutputAsync(command, timeout);
        if (output == null) return null;
        try
        {
            return JsonSerializer.Deserialize<R>(output, options: JsonSerializerOptions.Web);
        }
        catch (JsonException ex)
        {
            logger.LogError(ex, "Failed to deserialize JSON response for command: {Command}", command);
        }
        return null;
    }

    public async Task<R<ExtensionMarketItem[]>?> SearchExtensionsAsync(string keyword, bool refresh = false)
    {
        var command = "extension search";
        if (!string.IsNullOrWhiteSpace(keyword)) command += $" {QuoteArgument(keyword.Trim())}";
        if (refresh) command += " --refresh";
        command += " --json";
        var output = await SendInputAndWaitOutputAsync(command, TimeSpan.FromSeconds(60));
        if (output == null) return null;
        try
        {
            return JsonSerializer.Deserialize<R<ExtensionMarketItem[]>>(output,
                options: JsonSerializerOptions.Web);
        }
        catch (JsonException ex)
        {
            logger.LogError(ex, "Failed to deserialize extension market response: {Command}", command);
            return null;
        }
    }

    public Task<R?> InstallExtensionAsync(string identifier, string? proxy = null, bool refresh = false)
    {
        var command = $"extension install {identifier}";
        if (!string.IsNullOrWhiteSpace(proxy)) command += $" --proxy {QuoteArgument(proxy.Trim())}";
        if (refresh) command += " --refresh";
        return SendInputAndWaitObjectAsync($"{command} --json", TimeSpan.FromMinutes(5));
    }

    public Task<R?> UpgradeExtensionAsync(string? identifier = null, bool all = false,
                                          string? proxy = null, bool refresh = false)
    {
        var command = "extension upgrade";
        if (!string.IsNullOrWhiteSpace(identifier)) command += $" {identifier}";
        if (all) command += " --all";
        if (!string.IsNullOrWhiteSpace(proxy)) command += $" --proxy {QuoteArgument(proxy.Trim())}";
        if (refresh) command += " --refresh";
        return SendInputAndWaitObjectAsync($"{command} --json", TimeSpan.FromMinutes(5));
    }

    public Task<R?> UninstallExtensionAsync(string identifier)
    {
        return SendInputAndWaitObjectAsync($"extension uninstall {identifier} --json",
            TimeSpan.FromSeconds(30));
    }

    private static string QuoteArgument(string value)
    {
        return $"\"{value.Replace("\"", "")}\"";
    }

    public Task<R?> OperatorCallAsync(string method, object? parameters)
    {
        var command = $"operator call {method} '{JsonSerializer.Serialize(parameters)}' --json";
        return SendInputAndWaitObjectAsync(command);
    }

    public async Task<JsonNode?> CloudGetAsync(string path)
    {
        var root = await EnsureCloudServerAsync();
        using var response = await CloudClient.GetAsync(new Uri(root, path.TrimStart('/')));
        return await ReadCloudDataAsync(response);
    }

    public async Task<JsonNode?> CloudPostAsync(string path, object? body = null)
    {
        var root = await EnsureCloudServerAsync();
        using var response = await CloudClient.PostAsJsonAsync(new Uri(root, path.TrimStart('/')), body ?? new { });
        return await ReadCloudDataAsync(response);
    }

    public async Task<JsonNode?> CloudPutAsync(string path, object body)
    {
        var root = await EnsureCloudServerAsync();
        using var response = await CloudClient.PutAsJsonAsync(new Uri(root, path.TrimStart('/')), body);
        return await ReadCloudDataAsync(response);
    }

    public async Task CloudDeleteAsync(string path)
    {
        var root = await EnsureCloudServerAsync();
        using var response = await CloudClient.DeleteAsync(new Uri(root, path.TrimStart('/')));
        await ReadCloudDataAsync(response);
    }

    public async Task<byte[]> GetCloudScreenshotAsync()
    {
        var root = await EnsureCloudServerAsync();
        using var response = await CloudClient.GetAsync(new Uri(root, "api/backend/screenshot"));
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadAsByteArrayAsync();
    }

    public Task<JsonNode?> CallCloudOperatorAsync(string method, object parameters) =>
        CloudPostAsync("api/operator/call", new { method, @params = parameters });

    private async Task<Uri> EnsureCloudServerAsync()
    {
        await _cloudServerLock.WaitAsync();
        try
        {
            if (_cloudPort == 0)
            {
                var process = _backendProcess;
                if (process is null || process.HasExited)
                    throw new InvalidOperationException(Resources.CloudBackendUnavailable);

                using var listener = new TcpListener(IPAddress.Loopback, 0);
                listener.Start();
                var port = ((IPEndPoint)listener.LocalEndpoint).Port;
                listener.Stop();
                if (!await SendInputAsync($"serve --loopback --no-webui --port {port}"))
                    throw new InvalidOperationException(Resources.CloudBackendUnavailable);

                var root = new Uri($"http://127.0.0.1:{port}/");
                using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(12));
                while (process == _backendProcess && !timeout.IsCancellationRequested)
                {
                    try
                    {
                        using var response = await CloudClient.GetAsync(new Uri(root, "api/cloudgame/status"), timeout.Token);
                        if (response.IsSuccessStatusCode)
                        {
                            var envelope = JsonNode.Parse(await response.Content.ReadAsStringAsync());
                            if (envelope?["data"]?["connected"] is null || process != _backendProcess)
                                throw new InvalidOperationException(Resources.CloudBackendUnavailable);
                            _cloudPort = port;
                            return root;
                        }
                    }
                    catch (HttpRequestException) { }
                    catch (OperationCanceledException) when (timeout.IsCancellationRequested) { break; }
                    await Task.Delay(200);
                }
                throw new InvalidOperationException(Resources.CloudBackendUnavailable);
            }
            return new Uri(CloudBaseUrl + "/");
        }
        finally { _cloudServerLock.Release(); }
    }

    private static async Task<JsonNode?> ReadCloudDataAsync(HttpResponseMessage response)
    {
        var text = await response.Content.ReadAsStringAsync();
        response.EnsureSuccessStatusCode();
        var envelope = JsonNode.Parse(text);
        if (envelope?["success"]?.GetValue<bool>() == false)
            throw new InvalidOperationException(envelope["message"]?.GetValue<string>() ?? "CloudGame request failed.");
        return envelope?["data"]?.DeepClone();
    }


    private void OnBackendProcessExited(object? sender, EventArgs e)
    {
        var processId = _backendProcess?.Id ?? -1;
        var exitCode = _backendProcess?.ExitCode ?? -1;
        logger.LogInformation("Process exited (PID: {Pid}, Exit Code: {ExitCode})", processId, exitCode);

        IsTaskRunning = false;
        Outputted?.Invoke(string.Format(Resources.Culture, Resources.BackendProcessExitedMessage, processId, exitCode));

        // 清理资源
        CleanupProcessResources();
    }

    private void OnBackendProcessOutputDataReceived(object _, DataReceivedEventArgs args)
    {
        if (string.IsNullOrEmpty(args.Data)) return;

        logger.LogDebug("Backend output: {Output}", args.Data);

        // 完成等待中的输出请求。注意：不要在此处清空 _outputTcs——
        // 等待者的 finally（持有 _commandLock 时）已无条件清空；
        // 若在此清空，TrySetResult 内联唤醒的下一个等待命令刚赋值的 tcs 会被覆盖，
        // 导致其响应到达时无人接收而超时
        _outputTcs?.TrySetResult(args.Data);

        // stdout 与 stderr 分属不同事件，避免控制台把协议响应与日志混在一起
        StandardOutputted?.Invoke(args.Data);
    }

    private void OnBackendProcessErrorDataReceived(object _, DataReceivedEventArgs args)
    {
        if (string.IsNullOrEmpty(args.Data)) return;

        // 更新运行状态
        if (args.Data.Contains(IBackendService.StartMarker))
            IsTaskRunning = true;
        else if (args.Data.Contains(IBackendService.DoneMarker))
            IsTaskRunning = false;

        Outputted?.Invoke(args.Data);
    }

    private void CleanupProcessResources()
    {
        if (_backendProcess == null) return;

        _backendProcess.OutputDataReceived -= OnBackendProcessOutputDataReceived;
        _backendProcess.ErrorDataReceived -= OnBackendProcessErrorDataReceived;
        _backendProcess.Exited -= OnBackendProcessExited;
        _backendProcess.Dispose();
        _backendProcess = null;
        IsTaskRunning = false;
        _cloudPort = 0;

        _outputTcs?.TrySetCanceled();
        _outputTcs = null;
    }
}
