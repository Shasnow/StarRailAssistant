using System;
using System.Globalization;
using System.IO;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Markup.Xaml;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Serilog;
using Serilog.Events;
using SRAFrontend.Data;
using SRAFrontend.Desktop.Controls;
using SRAFrontend.Desktop.Services;
using SRAFrontend.Desktop.ViewModels;
using SRAFrontend.Desktop.Views;
using SRAFrontend.Models;
using SRAFrontend.Services;
using SukiUI.Toasts;

namespace SRAFrontend.Desktop;

public class App : Application
{
    public static TopLevel? TopLevelObject { get; private set; }
    public override void Initialize() => AvaloniaXamlLoader.Load(this);
    public override void OnFrameworkInitializationCompleted()
    {
        InitializeSerilog();
        var serviceCollection = new ServiceCollection();
        ConfigureServices(serviceCollection);
        var serviceProvider = serviceCollection.BuildServiceProvider();
        var settingsService = serviceProvider.GetRequiredService<SettingsService>();
        settingsService.Load();
        serviceProvider.GetRequiredService<CacheService>().Load();
        serviceProvider.GetRequiredService<ConfigService>().Load();

        ConfigureCulture(settingsService.Settings.Display.Language);

        global::SRAFrontend.Desktop.Styles.RussianTypography.Apply(this, settingsService.Settings.Display.Language);

        // 全局异常上报：崩溃与未观察的任务异常都写入后端错误监控（best-effort，不影响流程）
        var reportService = serviceProvider.GetRequiredService<ReportService>();
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
        {
            if (args.ExceptionObject is Exception exception)
                reportService.ReportError(exception, "unhandled");
        };
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            reportService.ReportError(args.Exception, "task");
            args.SetObserved();
        };

        if (ApplicationLifetime is IClassicDesktopStyleApplicationLifetime desktop)
        {
            // Avoid duplicate validations from both Avalonia and the CommunityToolkit. 
            // More info: https://docs.avaloniaui.net/docs/guides/development-guides/data-validation#manage-validationplugins
            desktop.MainWindow = serviceProvider.GetRequiredService<MainWindow>();
            desktop.MainWindow.DataContext = serviceProvider.GetRequiredService<MainWindowViewModel>();
            desktop.MainWindow.Closed += (_, _) => serviceProvider.GetRequiredService<OverlayService>().CloseOverlay();
            TopLevelObject = desktop.MainWindow;
            serviceProvider.GetRequiredService<HotkeyCaptureService>().Attach(desktop.MainWindow);
            desktop.Exit += (_, _) =>
            {
                Log.Information("Application is exiting. Saving settings and stopping SRA process.");
                settingsService.Save();
                serviceProvider.GetRequiredService<ConfigService>().Save();
                serviceProvider.GetRequiredService<CacheService>().SaveCache();
                serviceProvider.GetRequiredService<IBackendService>().StopBackend();
                serviceProvider.GetRequiredService<RegistryService>().RestoreUserPcResolution();
                // 活跃事件由后端在退出时上报，前端不再重复上报
                Log.CloseAndFlush();
            };
        }

        base.OnFrameworkInitializationCompleted();
    }

    private static void ConfigureServices(IServiceCollection services)
    {
        services.AddLogging(loggingBuilder =>
        {
            loggingBuilder.ClearProviders();
            loggingBuilder.AddSerilog(dispose: true);
        });
        // Register your services here
        services.AddTransient<MainWindow>();
        services.AddTransient<MainWindowViewModel>();
        services.AddTransient<PageViewModel, HomePageViewModel>();
        services.AddTransient<PageViewModel, TaskPageViewModel>();
        services.AddTransient<PageViewModel, ExtensionPageViewModel>();
        services.AddTransient<PageViewModel, ConsolePageViewModel>();
        services.AddTransient<PageViewModel, SettingsPageViewModel>();
        services.AddTransient<PageViewModel, CloudGamePageViewModel>();
        services.AddTransient<UpdateService>();
        services.AddTransient<HotfixService>();
        services.AddTransient<AnnService>();
        services.AddTransient<ActivityService>();
        services.AddTransient<CommonModel>();
        services.AddSingleton<CommandPaletteService>();
        services.AddSingleton<HotkeyCaptureService>();
        services.AddSingleton<ControlPanelViewModel>();
        services.AddSingleton<ISukiToastManager, SukiToastManager>();
        services.AddSingleton<SettingsService>();
        services.AddSingleton<AppService>();
        services.AddSingleton<CacheService>();
        // Register backend implementations and proxy
        services.AddSingleton<BundledBackendService>();
        services.AddSingleton<CustomBackendService>();
        services.AddSingleton<RemoteBackendService>();
        services.AddSingleton<IBackendService, BackendServiceProxy>();
        services.AddSingleton<RegistryService>();
        services.AddSingleton<ConfigService>();
        services.AddSingleton<ReportService>();
        services.AddSingleton<OverlayService>();
        services.AddHttpClient("GlobalClient", client =>
        {
            client.Timeout = TimeSpan.FromSeconds(300);
            client.DefaultRequestHeaders.Add("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0");
        });
    }

    private static void InitializeSerilog()
    {
        // 配置 Serilog
        Log.Logger = new LoggerConfiguration()
            // 输出到控制台（开发环境调试用）
            .WriteTo.Console()
            // 输出到文件（按日期拆分，保留 7 天）
            .WriteTo.File(
                path: Path.Combine(DataPath.FrontendLogsDir, "sra.log"),
                rollingInterval: RollingInterval.Day, // 按天拆分
                retainedFileCountLimit: 7, // 保留 7 天日志
                encoding: System.Text.Encoding.UTF8, // 避免中文乱码
                outputTemplate: "[{Timestamp:HH:mm:ss} {Level:u3}] {Message:lj}{NewLine}{Exception}"
            )
            .MinimumLevel.Debug()
            .MinimumLevel.Override("Microsoft.Extensions.Http.DefaultHttpClientFactory", LogEventLevel.Information)
            // 捕获异常时记录堆栈信息
            .Enrich.FromLogContext()
            .CreateLogger();
        // 全局未处理异常捕获
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
        {
            Log.Fatal(args.ExceptionObject as Exception, "Unhandled exception occurred");
            Log.CloseAndFlush();
        };
    }

    /// <summary>
    /// 界面语言对应的资源文化；也用于在切换语言后按新语言取提示文案。
    /// </summary>
    public static CultureInfo CultureFor(UiLanguage language) => language switch
    {
        UiLanguage.Chinese => new CultureInfo("zh-CN"),
        UiLanguage.Russian => new CultureInfo("ru-RU"),
        _ => new CultureInfo("en-US")
    };

    public static void ConfigureCulture(UiLanguage language)
    {
        // ResourceManager 按 CurrentUICulture（或 Resources.Culture）查找 resx 卫星程序集，
        // 只设置 CurrentCulture 不会影响界面文案，俄语等非系统语言会继续回退到默认资源。
        var culture = CultureFor(language);
        CultureInfo.CurrentCulture = culture;
        CultureInfo.CurrentUICulture = culture;
        CultureInfo.DefaultThreadCurrentCulture = culture;
        CultureInfo.DefaultThreadCurrentUICulture = culture;
        Localization.Resources.Culture = culture;
        if (Application.Current is not null)
            SukiUI.SukiTheme.GetInstance().Locale = culture.Name;
    }
}
