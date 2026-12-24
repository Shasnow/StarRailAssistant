using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using SRAFrontend.Desktop.ViewModels;
using Lang = SRAFrontend.Localization.Resources;
using SRAFrontend.Services;
using SukiUI.MessageBox;
using SukiUI.Controls;

namespace SRAFrontend.Desktop.Views;

public partial class CloudGamePageView : UserControl
{
    private static readonly JsonSerializerOptions JsonOptions = new() { PropertyNameCaseInsensitive = true };
    private IBackendService _service = null!;
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(2) };
    private readonly DispatcherTimer _statusTimer = new() { Interval = TimeSpan.FromSeconds(2) };
    private bool _liveRefreshInProgress;
    private readonly SemaphoreSlim _inputLock = new(1, 1);
    private List<Account> _accounts = [];
    private bool _updatingAccountSelection;
    private string? _attemptId;
    private bool _live;
    private bool _mouseDown;
    private string _mouseButton = "left";
    private readonly HashSet<string> _heldKeys = [];
    private string? _openedCaptchaUrl;

    public CloudGamePageView()
    {
        InitializeComponent();
        PreferCoinQueueCheckBox.Content = Lang.ResourceManager.GetString("CloudPreferCoinQueue", Lang.Culture);
        PreferCoinQueueHint.Text = Lang.ResourceManager.GetString("CloudPreferCoinQueueDescription", Lang.Culture);
        FrameBorder.LostFocus += async (_, _) => await ReleaseInputAsync();
        _timer.Tick += async (_, _) => await RefreshLiveAsync();
        _statusTimer.Tick += async (_, _) =>
        {
            _statusTimer.Stop();
            await Run(RefreshStatusAsync, clearError: false);
            if (IsLoaded) _statusTimer.Start();
        };
        Loaded += async (_, _) =>
        {
            if (DataContext is not CloudGamePageViewModel page || !page.GeneralSettings.IsCloudDirectEnabled) return;
            _service = page.Backend;
            await LoadAsync();
        };
        Unloaded += async (_, _) =>
        {
            _statusTimer.Stop();
            PasswordBox.Clear();
            SmsCodeBox.Clear();
            await StopLiveAsync();
        };
    }

    private async Task LoadAsync()
    {
        try
        {
            var data = await _service.CloudGetAsync("api/cloudgame/accounts");
            if (!IsLoaded) return;
            var result = Read<AccountsResult>(data);
            _accounts = result?.Accounts ?? [];
            AccountBox.ItemsSource = _accounts;
            AccountBox.SelectedItem = _accounts.FirstOrDefault(a => a.Selected);
            UpdateCoinQueuePreference();
            await RefreshStatusAsync();
            if (IsLoaded) _statusTimer.Start();
        }
        catch (Exception ex) { ShowError(ex); }
    }

    private void UpdateCoinQueuePreference()
    {
        _updatingAccountSelection = true;
        PreferCoinQueueCheckBox.IsEnabled = Selected is not null;
        PreferCoinQueueCheckBox.IsChecked = Selected?.PreferCoinQueue ?? false;
        _updatingAccountSelection = false;
    }

    private async void PreferCoinQueueChanged(object? sender, RoutedEventArgs e)
    {
        if (_updatingAccountSelection || Selected is not { } account) return;
        await Run(async () =>
        {
            await _service.CloudPutAsync(
                $"api/cloudgame/accounts/{Uri.EscapeDataString(account.Id)}/profile",
                new { prefer_coin_queue = PreferCoinQueueCheckBox.IsChecked == true });
            await LoadAsync();
        });
    }

    private async Task RefreshStatusAsync()
    {
        var status = Read<GameStatus>(await _service.CloudGetAsync("api/cloudgame/status"));
        if (!IsLoaded || status is null) return;
        var login = status.Login;
        var connection = status.Connected ? Lang.CloudConnected : Lang.CloudDisconnected;
        var stage = login?.State is null or "idle" ? Lang.CloudIdle : login.State;
        StatusText.Text = $"{connection} · {Lang.CloudStage}: {stage}  {login?.Message}".TrimEnd();
        if (login?.Challenge?.Type == "sms")
        {
            _attemptId = login.Id;
            SmsPanel.IsVisible = true;
        }
        else
        {
            _attemptId = null;
            SmsPanel.IsVisible = false;
            if (login?.Challenge?.Type == "captcha")
                OpenCaptcha(login);
            else
                _openedCaptchaUrl = null;
        }
    }

    private void OpenCaptcha(Login login)
    {
        var challengeUrl = login.Challenge?.Url;
        if (string.IsNullOrWhiteSpace(challengeUrl) || challengeUrl == _openedCaptchaUrl)
            return;
        _openedCaptchaUrl = challengeUrl;
        var url = new Uri(new Uri(_service.CloudBaseUrl.TrimEnd('/') + "/"), challengeUrl);
        Process.Start(new ProcessStartInfo(url.ToString()) { UseShellExecute = true });
    }

    private async Task Run(Func<Task> action, bool clearError = true)
    {
        if (clearError) ErrorText.Text = null;
        try { await action(); }
        catch (Exception ex) { ShowError(ex); }
    }

    private void ShowError(Exception ex) => ErrorText.Text = ex is System.Net.Http.HttpRequestException { StatusCode: null } or TaskCanceledException
        ? Lang.CloudBackendUnavailable : ex.Message;
    private Account? Selected => AccountBox.SelectedItem as Account;
    private static T? Read<T>(JsonNode? node) => node is null ? default : node.Deserialize<T>(JsonOptions);

    private async void CreateAccount(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        var name = NameBox.Text?.Trim(); if (string.IsNullOrEmpty(name)) return;
        await _service.CloudPostAsync("api/cloudgame/accounts", new { name }); await LoadAsync();
    });

    private async void RenameAccount(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        if (Selected is not { } account || string.IsNullOrWhiteSpace(NameBox.Text)) return;
        await _service.CloudPutAsync($"api/cloudgame/accounts/{Uri.EscapeDataString(account.Id)}", new { name = NameBox.Text.Trim() });
        await LoadAsync();
    });

    private async void DeleteAccount(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        if (Selected is not { } account) return;
        var answer = await SukiMessageBox.ShowDialog(new SukiMessageBoxHost { Header = Lang.CloudDelete, Content = Lang.CloudDeleteConfirm, ActionButtonsPreset = SukiMessageBoxButtons.OKCancel });
        if (answer is not SukiMessageBoxResult.OK) return;
        await _service.CloudDeleteAsync($"api/cloudgame/accounts/{Uri.EscapeDataString(account.Id)}"); await LoadAsync();
    });

    private async void ResetFingerprint(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        if (Selected is not { } account) return;
        var answer = await SukiMessageBox.ShowDialog(new SukiMessageBoxHost
        {
            Header = Lang.CloudResetFingerprint,
            Content = string.Format(Lang.Culture, Lang.CloudResetFingerprintConfirm, account.Name),
            ActionButtonsPreset = SukiMessageBoxButtons.OKCancel
        });
        if (answer is not SukiMessageBoxResult.OK) return;
        await _service.CloudPostAsync($"api/cloudgame/accounts/{Uri.EscapeDataString(account.Id)}/fingerprint/reset");
        await LoadAsync();
    });

    private async void AccountSelectionChanged(object? sender, SelectionChangedEventArgs e)
    {
        UpdateCoinQueuePreference();
        if (Selected is not { } account || account.Selected) return;
        await Run(async () => { await _service.CloudPostAsync($"api/cloudgame/accounts/{Uri.EscapeDataString(account.Id)}/select"); await LoadAsync(); });
    }

    private async Task LoginAsync(bool password)
    {
        if (Selected is not { } account) { ErrorText.Text = Lang.CloudSelectFirst; return; }
        object request = password
            ? new { account_id = account.Id, account = LoginAccountBox.Text, password = PasswordBox.Text, force_password = true }
            : new { account_id = account.Id };
        var response = await _service.CloudPostAsync("api/cloudgame/login", request);
        if (response?["confirmation_required"]?.GetValue<bool>() == true)
        {
            var answer = await SukiMessageBox.ShowDialog(new SukiMessageBoxHost { Header = Lang.CloudReplaceLogin, Content = Lang.CloudReplaceConfirm, ActionButtonsPreset = SukiMessageBoxButtons.OKCancel });
            if (answer is not SukiMessageBoxResult.OK) return;
            response = await _service.CloudPostAsync("api/cloudgame/login", password
                ? new { account_id = account.Id, account = LoginAccountBox.Text, password = PasswordBox.Text, force_password = true, replace_existing = true }
                : new { account_id = account.Id, replace_existing = true });
        }
        if (!IsLoaded) return;
        PasswordBox.Clear();
        var login = Read<Login>(response);
        _attemptId = login?.Challenge?.Type == "sms" ? login.Id : null;
        SmsPanel.IsVisible = login?.Challenge?.Type == "sms";
        if (login?.Challenge?.Type == "captcha") OpenCaptcha(login);
        await RefreshStatusAsync();
    }

    private async void CookieLogin(object? sender, RoutedEventArgs e) => await Run(() => LoginAsync(false));
    private async void PasswordLogin(object? sender, RoutedEventArgs e) => await Run(() => LoginAsync(true));
    private async void Disconnect(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        await _service.CloudPostAsync("api/cloudgame/login/cancel"); _attemptId = null; SmsPanel.IsVisible = false; await RefreshStatusAsync();
    });

    private async void SubmitSms(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        if (string.IsNullOrWhiteSpace(_attemptId) || string.IsNullOrWhiteSpace(SmsCodeBox.Text)) return;
        await _service.CloudPostAsync("api/cloudgame/sms", new { attempt_id = _attemptId, code = SmsCodeBox.Text.Trim() });
        SmsCodeBox.Text = ""; await RefreshStatusAsync();
    });

    private async void RefreshWallet(object? sender, RoutedEventArgs e) => await Run(async () =>
    {
        var wallet = await _service.CloudGetAsync("api/cloudgame/wallet");
        var summary = wallet?["summary"];
        WalletText.Text = summary is null ? Lang.CloudWalletUnavailable :
            $"{Lang.ResourceManager.GetString("CloudWalletRemaining", Lang.Culture)}: {summary["remaining_minutes"]}    {Lang.CloudFreeMinutes}: {summary["free_time_minutes"]}    {Lang.CloudCoinMinutes}: {summary["coin_minutes"]}    {Lang.CloudPlayCard}: {summary["play_card_remaining_sec"]}";
    });

    private async void StartLive(object? sender, RoutedEventArgs e)
    {
        _live = true;
        LiveStartButton.IsVisible = false;
        LiveStopButton.IsVisible = true;
        FrameBorder.Focus(); _timer.Start(); await RefreshLiveAsync();
    }

    private async void StopLive(object? sender, RoutedEventArgs e) => await StopLiveAsync();

    private async Task StopLiveAsync()
    {
        _live = false;
        _timer.Stop();
        LiveStartButton.IsVisible = true;
        LiveStopButton.IsVisible = false;
        (FrameImage.Source as Bitmap)?.Dispose();
        FrameImage.Source = null;
        await ReleaseInputAsync();
    }

    private async Task ReleaseInputAsync()
    {
        await ReleaseMouseAsync();
        if (_heldKeys.Count == 0) return;
        var keys = _heldKeys.ToArray();
        _heldKeys.Clear();
        foreach (var key in keys)
        {
            try { await Input("key_up", new { key, trace = false }); }
            catch (Exception ex) { ShowError(ex); }
        }
    }

    private async Task ReleaseMouseAsync()
    {
        if (!_mouseDown) return;
        _mouseDown = false;
        try { await Input("mouse_up", new { button = _mouseButton, trace = false }); }
        catch (Exception ex) { ShowError(ex); }
    }

    private async Task RefreshLiveAsync()
    {
        if (!_live || _liveRefreshInProgress) return;
        _liveRefreshInProgress = true;
        try
        {
            var bytes = await _service.GetCloudScreenshotAsync();
            if (!_live) return;
            using var stream = new MemoryStream(bytes);
            var next = new Bitmap(stream);
            (FrameImage.Source as Bitmap)?.Dispose();
            FrameImage.Source = next;
        }
        catch (Exception ex) { ShowError(ex); }
        finally { _liveRefreshInProgress = false; }
    }

    private (double X, double Y) Relative(PointerEventArgs e)
    {
        var p = e.GetPosition(FrameImage);
        var bounds = FrameImage.Bounds;
        var source = (FrameImage.Source as Bitmap)?.PixelSize ?? new Avalonia.PixelSize(1280, 720);
        var scale = Math.Min(bounds.Width / source.Width, bounds.Height / source.Height);
        var width = source.Width * scale;
        var height = source.Height * scale;
        var left = (bounds.Width - width) / 2;
        var top = (bounds.Height - height) / 2;
        return (Math.Clamp((p.X - left) / Math.Max(width, 1), 0, 1), Math.Clamp((p.Y - top) / Math.Max(height, 1), 0, 1));
    }

    private async Task Input(string method, object args)
    {
        await _inputLock.WaitAsync();
        try { await _service.CallCloudOperatorAsync(method, args); }
        finally { _inputLock.Release(); }
    }

    private async void FramePointerPressed(object? sender, PointerPressedEventArgs e)
    {
        FrameBorder.Focus();
        e.Pointer.Capture(FrameBorder);
        var p = Relative(e);
        var props = e.GetCurrentPoint(FrameImage).Properties;
        _mouseButton = props.IsRightButtonPressed ? "right" : props.IsMiddleButtonPressed ? "middle" : "left";
        _mouseDown = true;
        await Run(() => Input("mouse_down", new { x = p.X, y = p.Y, button = _mouseButton, trace = false }));
    }

    private async void FramePointerReleased(object? sender, PointerReleasedEventArgs e)
    {
        e.Pointer.Capture(null);
        if (!_mouseDown) return;
        _mouseDown = false;
        var p = Relative(e);
        await Run(() => Input("mouse_up", new { x = p.X, y = p.Y, button = _mouseButton, trace = false }));
    }


    private async void FramePointerMoved(object? sender, PointerEventArgs e)
    {
        if (!_mouseDown) return; var p = Relative(e);
        await Run(() => Input("move_to", new { x = p.X, y = p.Y, trace = false }));
    }
    private async void FramePointerWheelChanged(object? sender, PointerWheelEventArgs e)
    {
        await Run(() => Input("scroll", new { clicks = (int)Math.Sign(e.Delta.Y), trace = false }));
        e.Handled = true;
    }


    private async void FrameKeyDown(object? sender, KeyEventArgs e)
    {
        var key = KeyName(e.Key);
        _heldKeys.Add(key);
        await Run(() => Input("key_down", new { key, trace = false }));
    }

    private async void FrameKeyUp(object? sender, KeyEventArgs e)
    {
        var key = KeyName(e.Key);
        _heldKeys.Remove(key);
        await Run(() => Input("key_up", new { key, trace = false }));
    }

    private static string KeyName(Key key) => key switch
    {
        Key.Space => "space",
        Key.Enter => "enter",
        Key.Escape => "esc",
        Key.Tab => "tab",
        Key.Back => "backspace",
        Key.Delete => "delete",
        Key.Insert => "insert",
        Key.Home => "home",
        Key.End => "end",
        Key.PageUp => "pageup",
        Key.PageDown => "pagedown",
        Key.Up => "up",
        Key.Down => "down",
        Key.Left => "left",
        Key.Right => "right",
        Key.LeftCtrl or Key.RightCtrl => "ctrl",
        Key.LeftShift or Key.RightShift => "shift",
        Key.LeftAlt or Key.RightAlt => "alt",
        Key.D0 => "0",
        Key.D1 => "1",
        Key.D2 => "2",
        Key.D3 => "3",
        Key.D4 => "4",
        Key.D5 => "5",
        Key.D6 => "6",
        Key.D7 => "7",
        Key.D8 => "8",
        Key.D9 => "9",
        _ => key.ToString().ToLowerInvariant()
    };

    private sealed record Account([property: JsonPropertyName("id")] string Id, [property: JsonPropertyName("name")] string Name,
        [property: JsonPropertyName("selected")] bool Selected, [property: JsonPropertyName("has_cookie")] bool HasCookie,
        [property: JsonPropertyName("has_password")] bool HasPassword,
        [property: JsonPropertyName("prefer_coin_queue")] bool PreferCoinQueue)
    { public override string ToString() => Name; }
    private sealed record AccountsResult([property: JsonPropertyName("accounts")] List<Account>? Accounts);
    private sealed record Challenge([property: JsonPropertyName("type")] string? Type, [property: JsonPropertyName("url")] string? Url);
    private sealed record Login([property: JsonPropertyName("id")] string? Id, [property: JsonPropertyName("state")] string? State,
        [property: JsonPropertyName("message")] string? Message, [property: JsonPropertyName("challenge")] Challenge? Challenge);
    private sealed record GameStatus([property: JsonPropertyName("connected")] bool Connected, [property: JsonPropertyName("login")] Login? Login);
}
