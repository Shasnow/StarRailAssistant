using System;
using System.Collections.ObjectModel;
using System.Collections.Specialized;
using System.ComponentModel;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Logging;
using SRAFrontend.Data;
using SRAFrontend.Models;
using SRAFrontend.Utils;

namespace SRAFrontend.Services;

public class SettingsService(ILogger<SettingsService> logger)
{
    private readonly ILogger _logger = logger;
    private readonly JsonSerializerOptions _jsonSerializerOptions = new() { WriteIndented = true };
    private const int AutoSaveDelayMs = 800;
    // 设置文件与后端共用，写入时可能被其它进程或上一次自动保存占用
    private const int SaveRetryCount = 5;
    private const int SaveRetryDelayMs = 100;
    private readonly SemaphoreSlim _saveLock = new(1, 1);

    private CancellationTokenSource? _autoSaveCts;
    private bool _loaded;
    public AppSettings Settings { get; private set; } = new();
    public event PropertyChangedEventHandler? SettingsPropertyChanged;
    public event NotifyCollectionChangedEventHandler? SettingsCollectionChanged;

    public void Load()
    {
        if (_loaded)
            return;

        _logger.LogInformation("Loading settings...");
        if (!File.Exists(DataPath.SettingsJson))
        {
            _logger.LogInformation("Settings file not found, using default settings");
            Save();  // 立即创建设置文件
            SubscribeAll();
            _loaded = true;
            return;
        }
        var settingsJson = File.ReadAllText(DataPath.SettingsJson);
        try
        {
            Settings = JsonSerializer.Deserialize<AppSettings>(settingsJson)!;
            if (Settings.General.IsCloudDirectEnabled && Settings.General.IsCloudGameEnabled)
                Settings.General.IsCloudGameEnabled = false;
            DecryptSensitiveFields();
        }
        catch (Exception)
        {
            _logger.LogError("Failed to load settings, using default settings");
        }
        SubscribeAll();
        _loaded = true;
    }

    public void Save()
    {
        _logger.LogInformation("Saving settings...");
        _saveLock.Wait();
        try
        {
            EncryptSensitiveFields();
            var settingsJson = JsonSerializer.Serialize(Settings, _jsonSerializerOptions);
            WriteAllTextWithRetry(DataPath.SettingsJson, settingsJson);
        }
        finally
        {
            _saveLock.Release();
        }
    }

    private async Task SaveAsync()
    {
        // 串行化写入：连续修改时上一次保存可能尚未完成，并发写同一文件会互相占用
        await _saveLock.WaitAsync();
        try
        {
            EncryptSensitiveFields();
            var settingsJson = JsonSerializer.Serialize(Settings, _jsonSerializerOptions);
            await WriteAllTextWithRetryAsync(DataPath.SettingsJson, settingsJson);
        }
        finally
        {
            _saveLock.Release();
        }
    }

    private static void WriteAllTextWithRetry(string path, string contents)
    {
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                File.WriteAllText(path, contents);
                return;
            }
            catch (IOException) when (attempt < SaveRetryCount)
            {
                Thread.Sleep(SaveRetryDelayMs * attempt);
            }
        }
    }

    private static async Task WriteAllTextWithRetryAsync(string path, string contents)
    {
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                await File.WriteAllTextAsync(path, contents);
                return;
            }
            catch (IOException) when (attempt < SaveRetryCount)
            {
                await Task.Delay(SaveRetryDelayMs * attempt);
            }
        }
    }

    private void EncryptSensitiveFields()
    {
        Settings.Update.EncryptedMirrorChyanCdk = EncryptUtil.EncryptString(Settings.Update.MirrorChyanCdk);
        Settings.Notification.EncryptedSmtpAuthCode = EncryptUtil.EncryptString(Settings.Notification.SmtpAuthCode);
        Settings.Advanced.LlmVision.EncryptedApiKey = EncryptUtil.EncryptString(Settings.Advanced.LlmVision.ApiKey);
    }

    private void DecryptSensitiveFields()
    {
        Settings.Update.MirrorChyanCdk = EncryptUtil.DecryptString(Settings.Update.EncryptedMirrorChyanCdk);
        Settings.Notification.SmtpAuthCode = EncryptUtil.DecryptString(Settings.Notification.EncryptedSmtpAuthCode);
        Settings.Advanced.LlmVision.ApiKey = EncryptUtil.DecryptString(Settings.Advanced.LlmVision.EncryptedApiKey);
    }

    private void SubscribeAll()
    {
        Subscribe(Settings.General);
        Subscribe(Settings.Notification);
        Subscribe(Settings.Update);
        Subscribe(Settings.Display);
        Subscribe(Settings.Advanced);
        Subscribe(Settings.Advanced.LlmVision);

        // 订阅所有 ObservableCollection 的 CollectionChanged 事件
        SubscribeObservableCollection(Settings.General.GamePaths);
        SubscribeObservableCollection(Settings.Notification.OnStart);
        SubscribeObservableCollection(Settings.Notification.OnCompleted);
    }

    private void Subscribe(INotifyPropertyChanged notify)
    {
        notify.PropertyChanged += (sender, args) =>
        {
            if (sender is GeneralSettings general)
            {
                if (args.PropertyName == nameof(GeneralSettings.IsCloudDirectEnabled) && general.IsCloudDirectEnabled)
                    general.IsCloudGameEnabled = false;
                else if (args.PropertyName == nameof(GeneralSettings.IsCloudGameEnabled) && general.IsCloudGameEnabled)
                    general.IsCloudDirectEnabled = false;
            }
            SettingsPropertyChanged?.Invoke(sender, args);
            ScheduleAutoSave();
        };
    }

    private void SubscribeObservableCollection(ObservableCollection<string> collection)
    {
        collection.CollectionChanged += (sender, args) =>
        {
            SettingsCollectionChanged?.Invoke(sender, args);
            ScheduleAutoSave();
        };
    }

    private void ScheduleAutoSave()
    {
        var cts = new CancellationTokenSource();
        var previous = Interlocked.Exchange(ref _autoSaveCts, cts);
        previous?.Cancel();
        previous?.Dispose();

        _ = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(AutoSaveDelayMs, cts.Token);
                await SaveAsync();
                _logger.LogInformation("Settings auto-saved");
            }
            catch (OperationCanceledException)
            {
                // 连续修改，取消本次，静默忽略
            }
            catch (Exception ex)
            {
                // 后台任务必须自行观察异常，否则会在终结器线程重新抛出导致整个进程崩溃
                _logger.LogWarning(ex, "设置自动保存失败");
            }
        });
    }

}
