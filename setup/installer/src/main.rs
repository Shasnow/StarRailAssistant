#![windows_subsystem = "windows"]

use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use windows_sys::Win32::{
    Foundation::RECT,
    Globalization::GetUserDefaultUILanguage,
    Graphics::Gdi::{GetMonitorInfoW, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow},
    UI::WindowsAndMessaging::{
        GetWindowRect, SWP_NOACTIVATE, SWP_NOSIZE, SWP_NOZORDER, SetWindowPos,
    },
};

slint::include_modules!();
mod controller;
mod dotnet;
mod install;
mod lzx;
mod system;
mod target;

// 顺序与语言选择框一致，空字符串表示使用 Slint 源文案
const LANGUAGES: [&str; 3] = ["", "en", "ru"];

fn language_index(id: u16) -> i32 {
    // LANGID 的低 10 位表示主语言，忽略地区差异
    match id & 0x03ff {
        0x04 => 0,
        0x19 => 2,
        _ => 1,
    }
}

fn select_language(index: i32) {
    slint::select_bundled_translation(LANGUAGES[index as usize]).expect("安装器缺少内嵌翻译");
}

fn center_window(window: &slint::Window) {
    let handle = window.window_handle();
    let Ok(handle) = handle.window_handle() else {
        return;
    };
    let RawWindowHandle::Win32(win) = handle.as_raw() else {
        return;
    };
    let hwnd = win.hwnd.get() as _;
    let mut info = MONITORINFO {
        cbSize: size_of::<MONITORINFO>() as u32,
        ..Default::default()
    };
    let mut rect = RECT::default();
    // 窗口句柄在本次调用期间有效，使用包含标题栏的窗口外框和当前屏幕工作区
    unsafe {
        let monitor = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        if GetMonitorInfoW(monitor, &mut info) == 0 || GetWindowRect(hwnd, &mut rect) == 0 {
            return;
        }
        let area = info.rcWork;
        let x = area.left + (area.right - area.left - (rect.right - rect.left)).max(0) / 2;
        let y = area.top + (area.bottom - area.top - (rect.bottom - rect.top)).max(0) / 2;
        SetWindowPos(
            hwnd,
            std::ptr::null_mut(),
            x,
            y,
            0,
            0,
            SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE,
        );
    }
}

mod cli;
fn main() {
    cli::entry(false, run)
}
fn run(o: cli::Options) -> anyhow::Result<()> {
    let exe_path = std::env::current_exe()?;
    let registered = system::installed_value("InstallLocation").map(std::path::PathBuf::from);
    let installed = registered
        .as_deref()
        .filter(|p| p.join("SRA.exe").is_file());
    let local = o.dir.as_deref().or_else(|| exe_path.parent());
    let target = target::detect(local, if o.portable { None } else { installed });
    if let Some(dir) = o.dir.as_deref() {
        system::check_dir(dir)?;
        if let Some(t) = &target {
            anyhow::ensure!(
                dir.canonicalize()? == t.dir.canonicalize()?,
                "已有安装版，其他目录请明确指定 /PORTABLE"
            );
        }
    }
    anyhow::ensure!(
        !o.upgrade || target.is_some(),
        "/UPGRADE 未找到可升级的程序"
    );
    let portable = o.portable || target.as_ref().is_some_and(|t| t.portable);
    let fallback = std::path::PathBuf::from(
        std::env::var_os("ProgramFiles").unwrap_or_else(|| r"C:\Program Files".into()),
    )
    .join("StarRailAssistant");
    let dir = target
        .as_ref()
        .map(|t| t.dir)
        .or(o.dir.as_deref())
        .unwrap_or(&fallback)
        .to_owned();
    anyhow::ensure!(
        !o.portable || o.dir.is_some() || target.is_some(),
        "便携版新安装需要 /DIR"
    );
    if portable && let Some(reg) = installed {
        anyhow::ensure!(
            dir.canonicalize().ok() != reg.canonicalize().ok(),
            "不能将安装版目录作为便携目录"
        );
    }
    if option_env!("SRA_HASH").is_some() && !portable {
        system::elevated(&exe_path, false)?;
    }
    let mutex = unsafe {
        windows_sys::Win32::System::Threading::CreateMutexW(
            std::ptr::null(),
            0,
            windows_sys::w!("SRASetupMutex"),
        )
    };
    anyhow::ensure!(
        !mutex.is_null() && unsafe { windows_sys::Win32::Foundation::GetLastError() } != 183,
        "安装程序已在运行"
    );
    let (desktop, path) = o.tasks.unwrap_or((false, true));
    if o.silent {
        let plan = system::Plan {
            dir,
            portable,
            upgrade: target.is_some(),
            desktop,
            lzx: false,
            path,
        };
        let close = o.close;
        let runtime = o.dotnet;
        return cli::silent(&o, false, move |progress| {
            if close && plan.upgrade {
                system::close_apps(&plan.dir)?;
            }
            cli::log(plan.dir.display());
            install::install(
                &plan,
                runtime,
                &std::sync::atomic::AtomicU8::new(install::RUN),
                |event| match event {
                    install::Event::Progress(p, name) => {
                        if !name.is_empty() {
                            cli::log(name);
                        }
                        progress(p);
                    }
                    install::Event::Undo(p) => progress(p),
                    _ => (),
                },
            )?;
            progress(100);
            Ok(())
        });
    }
    let window = Installer::new()?;
    window.on_probe_lzx(|dir| {
        crate::lzx::Provider::for_dir(std::path::Path::new(dir.as_str()))
            .map(|_| crate::LzxStatus::Ready)
            .unwrap_or_else(|reason| reason)
    });
    window.set_directory(dir.to_string_lossy().as_ref().into());
    window.set_portable(portable);
    let present = dotnet::installed();
    window.set_runtime_present(present);
    window.set_runtime_selected(o.dotnet && !present);
    window.set_desktop(desktop && !portable);
    window.set_add_path(path && !portable);
    window.set_launch(!o.no_launch);
    window.set_no_launch(o.no_launch);
    if o.skip {
        window.set_page(1);
    }
    if let Some(target) = target {
        let version = if target.portable {
            target::portable_version(target.dir)
        } else {
            system::installed_value("Version")
        };
        window.set_portable(target.portable);
        window.set_cli_only(!target.dir.join("SRA.exe").is_file());
        window.set_existing_directory(target.dir.to_string_lossy().as_ref().into());
        window.set_existing_version(version.unwrap_or_default().into());
        window.set_target_version(env!("SRA_VERSION").into());
    }
    let language = o
        .lang
        .unwrap_or_else(|| language_index(unsafe { GetUserDefaultUILanguage() }));
    window.set_language(language);
    select_language(language);
    window.on_switch_language(select_language);
    window.set_license(include_str!("../../LICENSE").into());
    let help = LzxHelp::new()?;
    let weak = help.as_weak();
    help.on_dismiss(move || {
        if let Some(help) = weak.upgrade() {
            let _ = help.hide();
        }
    });
    let weak = help.as_weak();
    window.on_explain_lzx(move || {
        if let Some(help) = weak.upgrade() {
            if let Err(error) = help.show() {
                system::message(&error.to_string(), 16);
                return;
            }
            help.window().set_minimized(false);
            center_window(help.window());
            if let Ok(handle) = help.window().window_handle().window_handle()
                && let RawWindowHandle::Win32(win) = handle.as_raw()
            {
                unsafe {
                    windows_sys::Win32::UI::WindowsAndMessaging::SetForegroundWindow(
                        win.hwnd.get() as _,
                    );
                }
            }
        }
    });
    controller::bind(&window, help.as_weak(), o.close);
    // 等待事件循环创建原生窗口并应用显示缩放。
    let weak = window.as_weak();
    slint::Timer::single_shot(std::time::Duration::from_millis(150), move || {
        if let Some(window) = weak.upgrade() {
            center_window(window.window());
        }
    });
    Ok(window.run()?)
}
