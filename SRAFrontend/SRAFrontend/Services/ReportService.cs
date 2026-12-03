﻿using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Net.Http.Json;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;
using SRAFrontend.Data;
using SRAFrontend.Models;

namespace SRAFrontend.Services;

public class ReportService(
    IHttpClientFactory httpClientFactory,
    ILogger<ReportService> logger)
{
    private const string ErrorReportUrl = "https://shasnow.top/s/api/v1/ingest/errors";
    private const string ApiKey = "ymz_app_wj2bqOUVK6RZ62cItQBV9xvdeqnAv9suyCzcGkK-5OU";
    private string? _deviceIdCache;

    public string GetDeviceId()
    {
        if (!string.IsNullOrEmpty(_deviceIdCache)) return _deviceIdCache;
        var deviceIdFilePath = Path.Combine(DataPath.AppDataDir, "profile.txt");
        if (File.Exists(deviceIdFilePath))
        {
            _deviceIdCache = File.ReadAllText(deviceIdFilePath).Trim();
            if (!string.IsNullOrEmpty(_deviceIdCache)) return _deviceIdCache;
        }

        _deviceIdCache = Guid.NewGuid().ToString();
        File.WriteAllText(deviceIdFilePath, _deviceIdCache);
        return _deviceIdCache;
    }

    /// <summary>
    /// 上报客户端异常；崩溃场景下尽力发送，绝不向外抛异常。
    /// </summary>
    /// <param name="exception">要上报的异常</param>
    /// <param name="source">错误来源：unhandled / task / manual</param>
    /// <param name="timeoutMs">上报超时时间，避免阻塞退出流程</param>
    public void ReportError(Exception exception, string source, int timeoutMs = 3000)
    {
        try
        {
            var httpClient = httpClientFactory.CreateClient("GlobalClient");
            httpClient.Timeout = TimeSpan.FromMilliseconds(timeoutMs);

            var report = new ClientErrorReport
            {
                DeviceId = GetDeviceId(),
                AppVersion = AppSettings.Version,
                ErrorType = Truncate(exception.GetType().FullName ?? exception.GetType().Name, 128),
                Message = Truncate(exception.Message, 512),
                StackTrace = Truncate(exception.ToString(), 8000),
                RecentLogs = ReadRecentLogs(),
                Source = Truncate(source, 32),
                OsVersion = Truncate(RuntimeInformation.OSDescription, 128),
                Timestamp = DateTimeOffset.UtcNow.ToUnixTimeSeconds()
            };

            using var message = new HttpRequestMessage(HttpMethod.Post, ErrorReportUrl)
            {
                Content = JsonContent.Create(report)
            };
            message.Headers.TryAddWithoutValidation("X-Api-Key", ApiKey);
            using var response = httpClient.Send(message);
            response.EnsureSuccessStatusCode();
            logger.LogInformation("Reported {Source} error successfully.", source);
        }
        catch (TaskCanceledException ex)
        {
            logger.LogWarning("Report error {Source} canceled or timed out: {Message}", source, ex.Message);
        }
        catch (HttpRequestException ex)
        {
            logger.LogWarning("Failed to report error {Source}: {Message}", source, ex.Message);
        }
        catch (Exception ex)
        {
            logger.LogError(ex, "Failed to report error {Source}.", source);
        }
    }

    /// <summary>
    /// 读取前端当前日志文件末尾的最近 100 行，读取失败时返回空字符串。
    /// </summary>
    private string ReadRecentLogs(int maxLines = 100)
    {
        try
        {
            if (!Directory.Exists(DataPath.FrontendLogsDir)) return string.Empty;

            var logFile = new DirectoryInfo(DataPath.FrontendLogsDir)
                .GetFiles("sra*.log")
                .OrderByDescending(file => file.LastWriteTimeUtc)
                .FirstOrDefault();
            if (logFile is null) return string.Empty;

            // 日志仍被 Serilog 使用，必须共享读取，不能独占
            using var stream = new FileStream(
                logFile.FullName,
                FileMode.Open,
                FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(stream, Encoding.UTF8);

            var lines = new LinkedList<string>();
            while (reader.ReadLine() is { } line)
            {
                lines.AddLast(line);
                if (lines.Count > maxLines) lines.RemoveFirst();
            }

            return Truncate(string.Join(Environment.NewLine, lines), 16000);
        }
        catch
        {
            // 日志读取属于辅助信息，失败不影响上报
            return string.Empty;
        }
    }

    private static string Truncate(string? value, int maxLength)
    {
        if (string.IsNullOrEmpty(value)) return string.Empty;
        return value.Length <= maxLength ? value : value[..maxLength];
    }
}