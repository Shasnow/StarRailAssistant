#![allow(dead_code)]
use anyhow::{Result, ensure};
use std::{
    ffi::OsStr,
    fs,
    os::windows::{ffi::OsStrExt, process::CommandExt},
    path::{Path, PathBuf},
    process::Command,
};
use std::{io, os::windows::fs::MetadataExt, path::Component};
use windows_sys::Win32::{
    System::SystemInformation::GetSystemDirectoryW,
    UI::{
        Shell::{IsUserAnAdmin, ShellExecuteExW},
        WindowsAndMessaging::*,
    },
};

fn wide(s: impl AsRef<OsStr>) -> Vec<u16> {
    s.as_ref().encode_wide().chain([0]).collect()
}
pub(crate) fn system_dir() -> PathBuf {
    let mut buf = [0u16; 1024];
    let n = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) };
    PathBuf::from(String::from_utf16(&buf[..n as usize]).unwrap())
}
pub fn message(msg: &str, flags: u32) -> i32 {
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            wide(msg).as_ptr(),
            wide("StarRailAssistant").as_ptr(),
            flags,
        )
    }
}
pub fn elevated(exe: &Path, _remove: bool) -> Result<bool> {
    if unsafe { IsUserAnAdmin() } != 0 {
        return Ok(true);
    }
    use windows_sys::Win32::{
        System::Threading::{GetExitCodeProcess, INFINITE, WaitForSingleObject},
        UI::Shell::{SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW},
    };
    // 转义末尾反斜杠，并等待管理员子进程以传回真实退出码
    let params = std::env::args()
        .skip(1)
        .map(|arg| {
            let trailing = arg.len() - arg.trim_end_matches('\\').len();
            format!("\"{}{}\"", arg, "\\".repeat(trailing))
        })
        .collect::<Vec<_>>()
        .join(" ");
    let (verb, file, params) = (wide("runas"), wide(exe), wide(params));
    let mut info = SHELLEXECUTEINFOW::default();
    info.cbSize = size_of::<SHELLEXECUTEINFOW>() as u32;
    info.fMask = SEE_MASK_NOCLOSEPROCESS;
    info.lpVerb = verb.as_ptr();
    info.lpFile = file.as_ptr();
    info.lpParameters = params.as_ptr();
    info.nShow = SW_NORMAL;
    let mut code = 1;
    unsafe {
        ensure!(
            ShellExecuteExW(&mut info) != 0 && !info.hProcess.is_null(),
            "未获得管理员权限"
        );
        WaitForSingleObject(info.hProcess, INFINITE);
        GetExitCodeProcess(info.hProcess, &mut code);
        windows_sys::Win32::Foundation::CloseHandle(info.hProcess);
    }
    std::process::exit(code as i32)
}

pub fn close_apps(dir: &Path) -> Result<()> {
    let status=powershell().env("SRA_DEST",dir).arg(r#"
        $prefix = $env:SRA_DEST.TrimEnd('\') + '\'
        foreach ($proc in Get-Process -Name SRA,SRA-cli -ErrorAction SilentlyContinue) {
            if ($proc.Path -and $proc.Path.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {
                if ($proc.CloseMainWindow()) { [void]$proc.WaitForExit(10000) }
            }
        }
        exit 0"#).status()?;
    ensure!(status.success(), "无法请求关闭程序");
    check_running(dir)
}
pub fn powershell() -> Command {
    let mut cmd = Command::new(system_dir().join(r"WindowsPowerShell\v1.0\powershell.exe"));
    cmd.current_dir(system_dir())
        .creation_flags(0x08000000)
        .args(["-NoProfile", "-NonInteractive", "-Command"]);
    cmd
}

pub fn check_space(dir: &Path, bytes: u128) -> Result<()> {
    let mut free = 0;
    let ok = unsafe {
        windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW(
            wide(dir).as_ptr(),
            &mut free,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    ensure!(
        u128::from(free) >= bytes,
        "磁盘空间不足，需要至少 {} MiB",
        bytes.div_ceil(1024 * 1024)
    );
    Ok(())
}

pub fn check_running(dir: &Path) -> Result<()> {
    let status=powershell().env("SRA_DEST",dir).arg(r#"
        $prefix = $env:SRA_DEST.TrimEnd('\') + '\'
        foreach ($proc in Get-Process -Name SRA,SRA-cli,python,pythonw -ErrorAction SilentlyContinue) {
            if ($proc.Path -and $proc.Path.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) {exit 1}
        }
        exit 0"#).status()?;
    ensure!(
        status.success(),
        "请先关闭目标目录下的 StarRailAssistant 和相关后台进程"
    );
    Ok(())
}
pub fn integrate(plan: &Plan, remove: bool) -> Result<()> {
    let out = powershell()
        .arg(include_str!("integration.ps1"))
        .env("SRA_DEST", &plan.dir)
        .env(
            "SRA_VERSION",
            option_env!("SRA_VERSION").unwrap_or_default(),
        )
        .env("SRA_ACTION", if remove { "remove" } else { "install" })
        .env("SRA_UPGRADE", plan.upgrade.to_string())
        .env("SRA_DESKTOP", plan.desktop.to_string())
        .env("SRA_PATH", plan.path.to_string())
        .output()?;
    ensure!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    unsafe {
        SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            wide("Environment").as_ptr() as isize,
            SMTO_ABORTIFHUNG,
            500,
            std::ptr::null_mut(),
        );
    }
    Ok(())
}
pub fn register(plan: &Plan) -> Result<()> {
    integrate(plan, false)
}
pub fn launch(dir: &Path) -> Result<()> {
    // 交给桌面外壳启动，避免从安装器继承管理员令牌。
    Command::new(system_dir().parent().unwrap().join("explorer.exe"))
        .arg(dir.join("SRA.exe"))
        .spawn()?;
    Ok(())
}

pub const UNINSTALL: &str = "SRA-uninstall.exe";
pub const LIST: &str = ".sra-installed.json";

pub struct Plan {
    pub dir: PathBuf,
    pub portable: bool,
    pub upgrade: bool,
    pub desktop: bool,
    pub lzx: bool,
    pub path: bool,
}

// 不接受绝对路径、父目录、NTFS 数据流或 Windows 会折叠的文件名
pub fn relative(name: &str) -> Result<PathBuf> {
    ensure!(
        !name.is_empty()
            && name
                .split(['/', '\\'])
                .all(|p| !p.is_empty() && !p.ends_with([' ', '.']) && !p.contains(':')),
        "无效文件名：{name}"
    );
    let path = PathBuf::from(name);
    ensure!(
        path.components().all(|p| matches!(p, Component::Normal(_))),
        "无效路径：{name}"
    );
    Ok(path)
}

pub fn check_dir(path: &Path) -> Result<()> {
    ensure!(
        path.is_absolute() && path.parent().is_some() && !path.to_string_lossy().contains(';'),
        "请选择有效的本地安装目录"
    );
    ensure!(
        matches!(path.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),std::path::Prefix::Disk(_))),
        "仅支持本地磁盘"
    );
    ensure!(
        !path.components().any(|p| matches!(p, Component::ParentDir)),
        "目录不能包含 .."
    );
    for p in path.ancestors() {
        match fs::symlink_metadata(p) {
            Ok(m) => ensure!(
                m.is_dir() && m.file_attributes() & 0x400 == 0,
                "目录包含重解析点或同名文件：{}",
                p.display()
            ),
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(())
}

pub fn installed_value(name: &str) -> Option<String> {
    registry_string(r"SOFTWARE\StarRailAssistant", name)
}
pub fn registry_string(key: &str, name: &str) -> Option<String> {
    use windows_sys::Win32::System::Registry::{HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW};
    let key = wide(key);
    let name: Vec<_> = name.encode_utf16().chain([0]).collect();
    let mut buffer = vec![0u16; 32768];
    let mut bytes = size_of_val(buffer.as_slice()) as u32;
    // 仅查询旧安装器写入的字符串，缓冲区长度按字节传递
    let status = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            key.as_ptr(),
            name.as_ptr(),
            RRF_RT_REG_SZ,
            std::ptr::null_mut(),
            buffer.as_mut_ptr().cast(),
            &mut bytes,
        )
    };
    if status != 0 {
        return None;
    }
    let value = String::from_utf16(&buffer[..bytes as usize / 2]).ok()?;
    Some(value.trim_end_matches('\0').to_owned()).filter(|s| !s.is_empty())
}

pub fn cleanup(exe: &Path, dir: &Path) -> Result<()> {
    // 只删除卸载器自身和空目录，不递归删除用户文件
    powershell().env("SRA_SELF",exe).env("SRA_ROOT",dir).env("SRA_PID",std::process::id().to_string())
        .arg("Wait-Process -Id $env:SRA_PID -ErrorAction SilentlyContinue; [IO.File]::Delete($env:SRA_SELF); if (![IO.Directory]::GetFileSystemEntries($env:SRA_ROOT).Length) { [IO.Directory]::Delete($env:SRA_ROOT) }").spawn()?;
    Ok(())
}

// 仅识别清单内 Python 源文件对应的 CPython 字节码
pub fn cache_source(path: &Path) -> Option<PathBuf> {
    let folder = path.parent()?;
    if folder.file_name()? != "__pycache__" {
        return None;
    }
    let (stem, tag) = path
        .file_name()?
        .to_str()?
        .strip_suffix(".pyc")?
        .rsplit_once(".cpython-")?;
    let version = tag
        .strip_suffix(".opt-1")
        .or_else(|| tag.strip_suffix(".opt-2"))
        .unwrap_or(tag);
    if !(2..=3).contains(&version.len()) || !version.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    Some(folder.parent()?.join(format!("{stem}.py")))
}
