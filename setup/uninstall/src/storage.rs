use crate::{Uninstall, lzx::Provider, remove, system};
use anyhow::{Context, Result, ensure};
use slint::ComponentHandle;
use std::{
    fs::File,
    io,
    os::windows::{ffi::OsStrExt, fs::OpenOptionsExt, io::AsRawHandle},
    path::{Path, PathBuf},
    ptr::null_mut,
};
use windows_sys::Win32::{
    Foundation::{ERROR_OBJECT_NOT_EXTERNALLY_BACKED, GetLastError, SetLastError},
    Storage::FileSystem::{
        BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_OPEN_REPARSE_POINT,
        FILE_PROVIDER_COMPRESSION_LZX, GetCompressedFileSizeW, GetFileInformationByHandle,
        WOF_PROVIDER_FILE,
    },
    System::{
        IO::DeviceIoControl,
        Ioctl::{
            FILE_PROVIDER_EXTERNAL_INFO_V1, FSCTL_DELETE_EXTERNAL_BACKING,
            FSCTL_GET_EXTERNAL_BACKING, WOF_EXTERNAL_INFO,
        },
    },
};

#[derive(Default, Debug)]
struct Stats {
    files: usize,
    compressed: usize,
    saved: u64,
    largest: u64,
}

#[repr(C)]
#[derive(Default)]
struct Backing {
    header: WOF_EXTERNAL_INFO,
    file: FILE_PROVIDER_EXTERNAL_INFO_V1,
}

#[derive(PartialEq, Debug)]
enum Kind {
    Plain,
    Lzx,
    Other,
}

fn kind(file: &File) -> Result<Kind> {
    let mut info = Backing::default();
    let mut len = 0;
    let ok = unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            FSCTL_GET_EXTERNAL_BACKING,
            null_mut(),
            0,
            (&mut info as *mut Backing).cast(),
            size_of::<Backing>() as u32,
            &mut len,
            null_mut(),
        )
    };
    if ok == 0 {
        let err = io::Error::last_os_error();
        if err.raw_os_error() == Some(ERROR_OBJECT_NOT_EXTERNALLY_BACKED as i32) {
            return Ok(Kind::Plain);
        }
        return Err(err.into());
    }
    // 只解除明确标记为 LZX 的文件，保留其他压缩算法及外部数据源。
    if len >= 16
        && info.header.Provider == WOF_PROVIDER_FILE
        && info.file.Algorithm == FILE_PROVIDER_COMPRESSION_LZX
    {
        return Ok(Kind::Lzx);
    }
    Ok(Kind::Other)
}

fn restore(file: &File) -> Result<()> {
    let mut len = 0;
    if unsafe {
        DeviceIoControl(
            file.as_raw_handle(),
            FSCTL_DELETE_EXTERNAL_BACKING,
            null_mut(),
            0,
            null_mut(),
            0,
            &mut len,
            null_mut(),
        )
    } == 0
    {
        return Err(io::Error::last_os_error().into());
    }
    Ok(())
}

fn stored(path: &Path) -> Result<u64> {
    let name: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let mut high = 0;
    let low = unsafe {
        SetLastError(0);
        GetCompressedFileSizeW(name.as_ptr(), &mut high)
    };
    if low == u32::MAX && unsafe { GetLastError() } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    Ok((u64::from(high) << 32) | u64::from(low))
}

fn open(path: &Path, mode: i32) -> Result<File> {
    let mut opts = File::options();
    opts.read(true).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    // WOF 文件一旦以写权限打开就可能自动解压。关闭 LZX 时先只读锁定，
    // 待空间和占用检查通过，再显式请求 Windows 恢复文件。
    if mode != 0 {
        opts.write(mode == 1).share_mode(0);
    }
    let file = opts
        .open(path)
        .context("无法访问文件，请关闭占用程序并检查权限")?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
        return Err(io::Error::last_os_error().into());
    }
    ensure!(
        info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT == 0 && info.nNumberOfLinks == 1,
        "拒绝处理链接文件"
    );
    Ok(file)
}

fn manage(root: &Path, mode: i32, progress: &dyn Fn(i32)) -> Result<Stats> {
    ensure!((0..=2).contains(&mode), "无效维护操作");
    let provider =
        Provider::for_dir(root).map_err(|_| anyhow::anyhow!("当前系统或磁盘不支持 LZX"))?;
    if mode != 0 {
        system::check_running(root)?;
    }
    let names = remove::installed_files(root)?;
    let mut stats = Stats::default();
    let mut pending = Vec::new();
    for (i, name) in names.iter().enumerate() {
        let rel = system::relative(name)?;
        ensure!(
            !name.eq_ignore_ascii_case(system::LIST)
                && !name.eq_ignore_ascii_case(system::UNINSTALL),
            "清单包含保留文件"
        );
        let path = root.join(rel);
        system::check_dir(path.parent().unwrap())?;
        if !path.try_exists()? {
            continue;
        }
        let file = open(&path, 0).with_context(|| name.clone())?;
        let meta = file.metadata()?;
        ensure!(meta.is_file(), "安装清单包含非文件条目");
        let size = meta.len();
        let state = kind(&file).with_context(|| name.clone())?;
        stats.files += 1;
        if state == Kind::Lzx {
            stats.compressed += 1;
            stats.saved += size.saturating_sub(stored(&path)?);
            stats.largest = stats.largest.max(size);
        }
        if (mode == 1 && state == Kind::Plain && size >= 4096) || (mode == 2 && state == Kind::Lzx)
        {
            drop(file);
            // 开始修改前独占所有目标文件，避免中途启动的进程占用文件。
            let file = open(&path, mode).with_context(|| name.clone())?;
            ensure!(kind(&file)? == state, "文件状态已变化，请刷新后重试");
            pending.push((name, file));
        }
        if i % 128 == 0 {
            progress((i * if mode == 0 { 100 } else { 30 } / names.len()) as i32);
        }
    }
    ensure!(stats.files > 0, "没有可管理的程序文件");
    if mode == 0 {
        return Ok(stats);
    }
    if mode == 2 {
        system::check_space(
            root,
            u128::from(stats.saved + stats.largest) + stats.compressed as u128 * 4096,
        )?;
    }
    let count = pending.len();
    for (i, (name, file)) in pending.into_iter().enumerate() {
        let result = if mode == 1 {
            provider.compress(&file)
        } else {
            restore(&file)
        };
        result.with_context(|| format!("未全部完成，请刷新后重试：{name}"))?;
        if i % 32 == 0 {
            progress(30 + (i * 60 / count) as i32);
        }
    }
    manage(root, 0, &|p| progress(90 + p / 10))
}

pub fn bind(window: &Uninstall, root: PathBuf) {
    let weak = window.as_weak();
    window.on_storage(move |mode| {
        let Some(w) = weak.upgrade() else { return };
        if w.get_busy() {
            return;
        }
        w.set_busy(true);
        w.set_error("".into());
        w.set_progress(0);
        w.set_scanned(false);
        let weak = weak.clone();
        let dir = root.clone();
        std::thread::spawn(move || {
            let result = manage(&dir, mode, &|p| {
                let _ = weak.upgrade_in_event_loop(move |w| w.set_progress(p));
            });
            crate::cli::record(
                &result
                    .as_ref()
                    .map(|_| true)
                    .map_err(|e| anyhow::anyhow!("{e:#}")),
            );
            let _ = weak.upgrade_in_event_loop(move |w| {
                w.set_busy(false);
                w.set_progress(0);
                match result {
                    Ok(stats) => {
                        w.set_scanned(true);
                        w.set_compressed(stats.compressed as i32);
                        w.set_files(stats.files as i32);
                        w.set_saved(format!("{:.2} MiB", stats.saved as f64 / 1048576.0).into());
                    }
                    Err(e) => w.set_error(format!("{e:#}").into()),
                }
            });
        });
    });
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    #[test]
    #[ignore = "需要支持 LZX 的本地 NTFS 临时目录"]
    fn maintenance_roundtrip() -> Result<()> {
        let d = tempfile::tempdir()?;
        let root = d.path();
        let app = root.join("SRA.exe");
        let data = vec![42; 1024 * 1024];
        fs::write(&app, &data)?;
        let user = root.join("user.dat");
        fs::write(&user, &data)?;
        fs::write(root.join(system::LIST), r#"["SRA.exe"]"#)?;
        let run = |mode| manage(root, mode, &|_| {});
        assert_eq!(run(0)?.compressed, 0);
        let lock = File::open(&app)?;
        assert!(run(1).is_err());
        drop(lock);
        let stats = run(1)?;
        assert_eq!(stats.compressed, 1);
        assert!(stats.saved > 0);
        assert_eq!(kind(&File::open(&user)?)?, Kind::Plain);
        assert_eq!(fs::read(&app)?, data);
        let lock = File::open(&app)?;
        assert!(run(2).is_err());
        drop(lock);
        assert_eq!(run(0)?.compressed, 1);
        assert_eq!(run(2)?.compressed, 0);
        assert_eq!(fs::read(&app)?, data);
        fs::write(root.join(system::LIST), r#"["SRA.exe","../bad"]"#)?;
        assert!(run(1).is_err());
        assert_eq!(kind(&File::open(&app)?)?, Kind::Plain);
        Ok(())
    }
}
