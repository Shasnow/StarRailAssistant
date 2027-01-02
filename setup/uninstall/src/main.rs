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

// 与卸载界面的语言列表顺序一致
fn language_index(id: u16) -> i32 {
    // LANGID 的低 10 位表示主语言，忽略地区差异
    match id & 0x03ff {
        0x04 => 0,
        0x19 => 2,
        _ => 1,
    }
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

#[path = "../../installer/src/lzx.rs"]
mod lzx;
mod remove;
mod storage;
#[path = "../../installer/src/system.rs"]
mod system;
use std::sync::{
    Arc,
    atomic::{AtomicU8, Ordering::SeqCst},
};

#[path = "../../installer/src/cli.rs"]
mod cli;
fn main() {
    cli::entry(true, run)
}

fn execute(
    dir: &std::path::Path,
    data: &std::path::Path,
    exe: &std::path::Path,
    clear: bool,
    close: bool,
    state: &AtomicU8,
    progress: impl Fn(i32),
) -> anyhow::Result<bool> {
    cli::log(dir.display());
    if close {
        system::close_apps(dir)?;
    }
    system::check_running(dir)?;
    let plan = system::Plan {
        dir: dir.to_path_buf(),
        upgrade: true,
        portable: false,
        path: false,
        desktop: false,
        lzx: false,
    };
    let done = remove::remove(dir, clear.then_some(data), state, progress, || {
        system::integrate(&plan, true)
    })?;
    if done {
        system::cleanup(exe, dir)?;
    }
    Ok(done)
}
fn run(o: cli::Options) -> anyhow::Result<()> {
    let exe = std::env::current_exe()?;
    let dir = remove::registered(&exe)?;
    if !system::elevated(&exe, true)? {
        return Ok(());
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
        "安装或卸载程序已在运行"
    );
    let mut buf = [0u16; 260];
    anyhow::ensure!(
        unsafe {
            windows_sys::Win32::UI::Shell::SHGetFolderPathW(
                std::ptr::null_mut(),
                26,
                std::ptr::null_mut(),
                0,
                buf.as_mut_ptr(),
            )
        } == 0,
        "无法定位用户数据目录"
    );
    let data = std::path::PathBuf::from(String::from_utf16(
        &buf[..buf.iter().position(|v| *v == 0).unwrap()],
    )?)
    .join("SRA");
    if o.silent {
        return cli::silent(&o, true, move |progress| {
            execute(
                &dir,
                &data,
                &exe,
                o.clear,
                o.close,
                &AtomicU8::new(remove::RUN),
                progress,
            )?;
            progress(100);
            Ok(())
        });
    }
    let window = Uninstall::new()?;
    window.set_remove_data(o.clear);
    storage::bind(&window, dir.clone());
    if o.modify {
        window.set_page(7);
        window.invoke_storage(0);
    } else if !o.uninstall && !o.clear {
        window.set_page(6);
    }
    window.set_language(
        o.lang
            .unwrap_or_else(|| language_index(unsafe { GetUserDefaultUILanguage() })),
    );
    window.set_directory(dir.display().to_string().into());
    window.set_profile(data.display().to_string().into());
    window.on_exit(|| {
        let _ = slint::quit_event_loop();
    });
    let state = Arc::new(AtomicU8::new(remove::RUN));
    let control = state.clone();
    window.on_control(move |action| {
        control
            .try_update(SeqCst, SeqCst, |v| {
                if v < remove::CANCEL {
                    Some(action as u8)
                } else {
                    None
                }
            })
            .is_ok()
    });
    let weak = window.as_weak();
    window.window().on_close_requested(move || {
        if weak
            .upgrade()
            .is_some_and(|w| w.get_page() == 2 || w.get_busy())
        {
            slint::CloseRequestResponse::KeepWindowShown
        } else {
            slint::CloseRequestResponse::HideWindow
        }
    });
    let weak = window.as_weak();
    window.on_begin(move |clear| {
        let (dir, data, exe, state, weak) = (
            dir.clone(),
            data.clone(),
            exe.clone(),
            state.clone(),
            weak.clone(),
        );
        std::thread::spawn(move || {
            let outcome = (|| -> anyhow::Result<bool> {
                execute(&dir, &data, &exe, clear, o.close, &state, |p| {
                    cli::log(format!("{p}%"));
                    let _ = weak.upgrade_in_event_loop(move |w| w.set_progress(p));
                })
            })();
            cli::record(&outcome);
            let _ = weak.upgrade_in_event_loop(move |w| match outcome {
                Ok(true) => w.set_page(3),
                Ok(false) => w.set_page(4),
                Err(e) => {
                    w.set_error(format!("{e:#}").into());
                    w.set_page(5);
                }
            });
        });
    });
    let weak = window.as_weak();
    slint::Timer::single_shot(std::time::Duration::from_millis(150), move || {
        if let Some(w) = weak.upgrade() {
            center_window(w.window());
        }
    });
    Ok(window.run()?)
}
