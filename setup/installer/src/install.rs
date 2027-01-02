use anyhow::{Context, Result, bail, ensure};
use lzma_rust2::XzReader;
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::{self, File},
    io::{self, Read, Seek, SeekFrom, Write},
    os::windows::fs::MetadataExt,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU8, Ordering::SeqCst},
    thread,
    time::Duration,
};

pub const RUN: u8 = 0;
pub const PAUSE: u8 = 1;
pub const CANCEL: u8 = 2;
pub const COMMIT: u8 = 3;
pub use crate::system::{LIST, Plan, UNINSTALL, check_dir, relative};
pub enum Event {
    Progress(i32, String),
    Undo(i32),
    Done(Result<bool>),
}

#[derive(Debug)]
struct Cancelled;
impl std::fmt::Display for Cancelled {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("已取消")
    }
}
impl std::error::Error for Cancelled {}

fn checkpoint(state: &AtomicU8) -> Result<()> {
    while state.load(SeqCst) == PAUSE {
        thread::sleep(Duration::from_millis(40));
    }
    ensure!(state.load(SeqCst) != CANCEL, Cancelled);
    Ok(())
}

fn verify(file: &mut File, state: &AtomicU8, notify: &impl Fn(Event)) -> Result<u64> {
    let len: u64 = option_env!("SRA_LENGTH").unwrap_or("0").parse()?;
    let total = file.metadata()?.len();
    ensure!(
        len > 0 && total > len,
        "缺少安装数据，请使用完整的 Setup.exe"
    );
    let offset = total - len;
    file.seek(SeekFrom::Start(offset))?;
    let mut sha = Sha256::new();
    let mut buf = vec![0; 1024 * 1024];
    let mut read = 0;
    while read < len {
        checkpoint(state)?;
        let n = file.read(&mut buf)?;
        ensure!(n > 0, "安装包不完整");
        sha.update(&buf[..n]);
        read += n as u64;
        notify(Event::Progress((read * 10 / len) as i32, String::new()));
    }
    ensure!(
        format!("{:x}", sha.finalize()) == option_env!("SRA_HASH").unwrap_or(""),
        "SHA-256 校验失败"
    );
    Ok(offset)
}

struct Change {
    dest: PathBuf,
    backup: Option<PathBuf>,
    written: bool,
}

fn replace(
    root: &Path,
    rel: &Path,
    temp: &Path,
    journal: &mut Vec<Change>,
    dirs: &mut Vec<PathBuf>,
) -> Result<()> {
    let dest = root.join(rel);
    let parent = dest.parent().unwrap();
    check_dir(parent)?;
    let missing: Vec<_> = parent.ancestors().take_while(|p| !p.exists()).collect();
    for p in missing.into_iter().rev() {
        fs::create_dir(p)?;
        dirs.push(p.to_owned());
    }
    let backup = if dest.try_exists()? {
        let meta = fs::symlink_metadata(&dest)?;
        ensure!(
            meta.is_file() && meta.file_attributes() & 0x400 == 0,
            "无法安全替换 {}",
            dest.display()
        );
        let old = temp.join(format!("backup-{}", journal.len()));
        fs::rename(&dest, &old).with_context(|| format!("请关闭占用 {} 的程序", dest.display()))?;
        Some(old)
    } else {
        None
    };
    journal.push(Change {
        dest: dest.clone(),
        backup,
        written: false,
    });
    fs::rename(temp.join("new").join(rel), &dest)?;
    journal.last_mut().unwrap().written = true;
    Ok(())
}

fn undo(journal: &[Change], dirs: &[PathBuf], notify: &impl Fn(Event)) -> Result<()> {
    let mut errors = Vec::new();
    for (i, c) in journal.iter().enumerate().rev() {
        if c.written
            && let Err(e) = fs::remove_file(&c.dest)
        {
            errors.push(e);
        }
        if let Some(old) = &c.backup
            && let Err(e) = fs::rename(old, &c.dest)
        {
            errors.push(e);
        }
        if i % 64 == 0 {
            notify(Event::Undo((i * 95 / journal.len()) as i32));
        }
    }
    for dir in dirs.iter().rev() {
        let _ = fs::remove_dir(dir);
    }
    ensure!(errors.is_empty(), "恢复失败：{:?}", errors);
    Ok(())
}

pub fn install(
    plan: &Plan,
    runtime: bool,
    state: &AtomicU8,
    notify: impl Fn(Event),
) -> Result<bool> {
    if plan.upgrade {
        crate::system::check_running(&plan.dir)?;
    }
    let exe = std::env::current_exe()?;
    let mut file = File::open(&exe)?;
    let result = verify(&mut file, state, &notify).and_then(|offset| {
        file.seek(SeekFrom::Start(offset))?;
        apply(
            plan,
            state,
            &notify,
            XzReader::new(io::BufReader::new(file), false),
            runtime,
            crate::system::register,
        )
    });
    match result {
        Err(e) if e.is::<Cancelled>() => {
            notify(Event::Undo(0));
            Ok(false)
        }
        other => other,
    }
}

// 旧版卸载可能留下空目录、运行日志或 Python 导入缓存。禁止跟随连接点。
fn leftovers(root: &Path, index: &[(String, u64)], state: &AtomicU8) -> Result<Vec<PathBuf>> {
    if !root.try_exists()? {
        return Ok(Vec::new());
    }
    let files: HashSet<PathBuf> = index.iter().map(|(name, _)| PathBuf::from(name)).collect();
    let mut dirs = vec![root.to_owned()];
    let mut caches = Vec::new();
    while let Some(dir) = dirs.pop() {
        check_dir(&dir)?;
        for entry in fs::read_dir(&dir)? {
            checkpoint(state)?;
            let path = entry?.path();
            let meta = fs::symlink_metadata(&path)?;
            ensure!(
                meta.file_attributes() & 0x400 == 0,
                "安装目录包含链接：{}",
                path.display()
            );
            if meta.is_dir() {
                dirs.push(path);
                continue;
            }
            let rel = path.strip_prefix(root)?;
            if rel.parent() == Some(Path::new("log"))
                && rel.extension().is_some_and(|ext| ext == "log")
                && !files.contains(rel)
            {
                continue;
            }
            ensure!(
                crate::system::cache_source(rel).is_some_and(|src| files.contains(&src)),
                "新安装目录中有其他文件，请移走该文件或选择空目录：{}",
                path.display()
            );
            caches.push(path);
        }
    }
    Ok(caches)
}

// 仅压缩暂存区中的新文件，取消时可直接丢弃暂存区。
fn compress_staged(
    staging: &Path,
    entries: &[PathBuf],
    state: &AtomicU8,
    notify: &impl Fn(Event),
) -> Result<()> {
    let Ok(provider) = crate::lzx::Provider::for_dir(staging) else {
        notify(Event::Progress(65, "LZX 不可用，已跳过压缩".into()));
        return Ok(());
    };
    let mut failed = 0;
    for (i, rel) in entries.iter().enumerate() {
        checkpoint(state)?;
        let percent = 50 + (i * 15 / entries.len()) as i32;
        if i % 64 == 0 {
            notify(Event::Progress(percent, format!("LZX  {}", rel.display())));
        }
        // 维护程序运行时无法独占自身，安装清单也不属于受管理的程序文件。
        if rel == Path::new(UNINSTALL) || rel == Path::new(LIST) {
            continue;
        }
        if let Err(err) = provider.compress_path(&staging.join(rel)) {
            if failed == 0 {
                notify(Event::Progress(
                    percent,
                    format!("LZX {}: {err}", rel.display()),
                ));
            }
            failed += 1;
        }
    }
    if failed > 0 {
        notify(Event::Progress(
            65,
            format!("LZX 压缩失败，已保留原文件：{failed}"),
        ));
    }
    Ok(())
}

fn apply(
    plan: &Plan,
    state: &AtomicU8,
    notify: &impl Fn(Event),
    mut stream: impl Read,
    runtime: bool,
    register: impl FnOnce(&Plan) -> Result<()>,
) -> Result<bool> {
    // 固实流：四字节小端索引长度、JSON 文件索引、依序排列的文件内容。
    let mut len = [0; 4];
    stream.read_exact(&mut len)?;
    let len = u32::from_le_bytes(len) as usize;
    ensure!(len <= 16 * 1024 * 1024, "安装索引过大");
    let mut header = vec![0; len];
    stream.read_exact(&mut header)?;
    let mut index: Vec<(String, u64)> = serde_json::from_slice(&header)?;
    let (last, uninstall_size) = index.pop().context("缺少卸载程序")?;
    ensure!(last == UNINSTALL && uninstall_size > 0, "卸载程序无效");
    ensure!(
        ["SRA.exe", "manifest.md5.json"]
            .iter()
            .all(|required| index.iter().any(|(name, _)| name == required)),
        "需要完整的 SRA 发布包"
    );
    let root = &plan.dir;
    check_dir(root)?;
    let caches = if plan.upgrade {
        Vec::new()
    } else {
        leftovers(root, &index, state)?
    };
    let created = !root.exists();
    fs::create_dir_all(root)?;
    let result = (|| {
        let needed: u128 = index.iter().map(|(_, size)| u128::from(*size)).sum();
        crate::system::check_space(
            root,
            needed
                + if plan.portable {
                    0
                } else {
                    uninstall_size.into()
                },
        )?;
        let temp = tempfile::Builder::new().prefix(".sra-").tempdir_in(root)?;
        let staging = temp.path().join("new");
        let mut entries = Vec::new();
        let mut names = HashSet::new();
        let mut buf = vec![0u8; 256 * 1024];
        let count = index.len();
        let mut copy_entry = |size: u64, out: &mut dyn Write| -> Result<()> {
            let mut item = stream.by_ref().take(size);
            while item.limit() != 0 {
                checkpoint(state)?;
                let n = item.read(&mut buf)?;
                ensure!(n != 0, "安装文件不完整");
                out.write_all(&buf[..n])?;
            }
            Ok(())
        };
        let extract_span = if plan.lzx { 40 } else { 55 };
        for (i, (name, size)) in index.into_iter().enumerate() {
            checkpoint(state)?;
            let rel = relative(&name)?;
            ensure!(
                !name.eq_ignore_ascii_case(UNINSTALL)
                    && !name.eq_ignore_ascii_case(LIST)
                    && names.insert(name.replace('\\', "/").to_lowercase()),
                "不支持的条目：{name}"
            );
            let path = staging.join(&rel);
            fs::create_dir_all(path.parent().unwrap())?;
            let mut out = File::create_new(path)?;
            copy_entry(size, &mut out)?;
            if i % 32 == 0 {
                notify(Event::Progress(
                    10 + (i * extract_span / count) as i32,
                    name,
                ));
            }
            entries.push(rel);
        }
        if !plan.portable {
            copy_entry(
                uninstall_size,
                &mut File::create_new(staging.join(UNINSTALL))?,
            )?;
            fs::write(staging.join(LIST), serde_json::to_vec(&entries)?)?;
            entries.extend([UNINSTALL.into(), LIST.into()]);
        } else {
            copy_entry(uninstall_size, &mut io::sink())?;
        }
        ensure!(stream.read(&mut buf)? == 0, "安装文件长度异常");
        if plan.lzx {
            compress_staged(&staging, &entries, state, notify)?;
        }
        let mut journal = Vec::new();
        let mut dirs = Vec::new();
        let apply = (|| -> Result<()> {
            for dest in caches {
                checkpoint(state)?;
                check_dir(dest.parent().unwrap())?;
                let backup = temp.path().join(format!("cache-{}", journal.len()));
                fs::rename(&dest, &backup).with_context(|| dest.display().to_string())?;
                journal.push(Change {
                    dest,
                    backup: Some(backup),
                    written: false,
                });
            }
            for (i, rel) in entries.iter().enumerate() {
                checkpoint(state)?;
                replace(root, rel, temp.path(), &mut journal, &mut dirs)
                    .with_context(|| rel.display().to_string())?;
                if i % 24 == 0 {
                    notify(Event::Progress(
                        65 + (i * 30 / entries.len()) as i32,
                        rel.display().to_string(),
                    ));
                }
            }
            // 系统集成是最后的不可中断提交点
            loop {
                checkpoint(state)?;
                if state.compare_exchange(RUN, COMMIT, SeqCst, SeqCst).is_ok() {
                    break;
                }
            }
            if runtime && !crate::dotnet::installed() {
                notify(Event::Progress(
                    98,
                    "Microsoft .NET Runtime 10 (x64)".into(),
                ));
                crate::dotnet::install()?;
            }
            notify(Event::Progress(99, String::new()));
            if !plan.portable {
                register(plan)?;
            }
            Ok(())
        })();
        if let Err(e) = apply {
            if let Err(restore) = undo(&journal, &dirs, &notify) {
                bail!("{e:#}；{restore}；备份保留在 {}", temp.keep().display());
            }
            return Err(e);
        }
        Ok(true)
    })();
    if result.is_err() && created {
        let _ = fs::remove_dir(root);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> Result<io::Cursor<Vec<u8>>> {
        let header = serde_json::to_vec(&[
            ("SRA.exe", 3),
            ("folder/new.txt", 3),
            ("python/Lib/pkg.py", 0),
            ("manifest.md5.json", 3),
            (UNINSTALL, 4),
        ])?;
        let mut data = (header.len() as u32).to_le_bytes().to_vec();
        data.extend(header);
        data.extend(b"newnewnewstub");
        Ok(io::Cursor::new(data))
    }

    fn plan(path: &Path) -> Plan {
        Plan {
            dir: path.join("安装测试"),
            upgrade: false,
            portable: false,
            desktop: true,
            lzx: false,
            path: true,
        }
    }

    #[test]
    fn reinstall_with_generated_files() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let plan = plan(temp.path());
        let dir = plan.dir.join("python/Lib/__pycache__");
        fs::create_dir_all(&dir)?;
        fs::create_dir_all(plan.dir.join("python/Lib/empty"))?;
        fs::create_dir_all(plan.dir.join("log"))?;
        let log = plan.dir.join("log/SRA20270102.log");
        fs::write(&log, "keep")?;
        let cache = dir.join("pkg.cpython-312.pyc");
        let user = dir.join("user.cpython-312.pyc");
        fs::write(&cache, "cache")?;
        fs::write(&user, "keep")?;
        let run = |fail| {
            apply(
                &plan,
                &AtomicU8::new(RUN),
                &|_| {},
                fixture()?,
                false,
                |_| {
                    if fail {
                        bail!("注册失败");
                    }
                    Ok(())
                },
            )
        };
        assert!(
            run(false)
                .unwrap_err()
                .to_string()
                .contains("user.cpython-312.pyc")
        );
        assert_eq!(fs::read(&user)?, b"keep");
        fs::remove_file(user)?;
        assert!(run(true).is_err());
        assert_eq!(fs::read(&cache)?, b"cache");
        assert!(run(false)?);
        assert!(!cache.exists());
        assert_eq!(fs::read(log)?, b"keep");
        Ok(())
    }

    #[test]
    fn rejects_unsafe_names() {
        for path in [
            "../file",
            r"x\..\x",
            r"C:\app",
            r"\\server\name",
            "x:stream",
            "folder./file",
        ] {
            assert!(relative(path).is_err());
        }
    }

    #[test]
    fn rejects_truncated_or_trailing_content_before_commit() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let plan = plan(temp.path());
        for delta in [-1, 1] {
            let mut data = fixture()?.into_inner();
            data.resize(data.len().checked_add_signed(delta).unwrap(), 0);
            assert!(
                apply(
                    &plan,
                    &AtomicU8::new(RUN),
                    &|_| {},
                    io::Cursor::new(data),
                    false,
                    |_| panic!("损坏的安装数据不允许提交")
                )
                .is_err()
            );
            assert!(!plan.dir.exists());
        }
        Ok(())
    }

    #[test]
    #[ignore = "需要支持 LZX 的本地 NTFS 临时目录"]
    fn lzx_install_cancel_and_upgrade() -> Result<()> {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::GetCompressedFileSizeW;
        let temp = tempfile::tempdir()?;
        let mut plan = plan(temp.path());
        plan.lzx = true;
        let data = vec![42; 1024 * 1024];
        let header = serde_json::to_vec(&[
            ("SRA.exe", data.len()),
            ("manifest.md5.json", 3),
            (UNINSTALL, 4),
        ])?;
        let mut payload = (header.len() as u32).to_le_bytes().to_vec();
        payload.extend(header);
        payload.extend(&data);
        payload.extend(b"newstub");
        let state = AtomicU8::new(RUN);
        let execute = |plan: &Plan, cancel| {
            state.store(RUN, SeqCst);
            apply(
                plan,
                &state,
                &|event| {
                    if cancel && matches!(event, Event::Progress(50, _)) {
                        state.store(CANCEL, SeqCst);
                    }
                },
                payload.as_slice(),
                false,
                |_| Ok(()),
            )
        };
        assert!(execute(&plan, false)?);
        let app = plan.dir.join("SRA.exe");
        let wide: Vec<u16> = app.as_os_str().encode_wide().chain([0]).collect();
        assert!(
            unsafe { GetCompressedFileSizeW(wide.as_ptr(), std::ptr::null_mut()) }
                < data.len() as u32
        );
        plan.upgrade = true;
        let user = plan.dir.join("user.txt");
        fs::write(&user, "personal")?;
        assert!(execute(&plan, true).unwrap_err().is::<Cancelled>());
        assert_eq!(fs::read(&app)?, data);
        assert!(execute(&plan, false)?);
        assert_eq!(fs::read(&app)?, data);
        assert_eq!(fs::read(user)?, b"personal");
        Ok(())
    }

    #[test]
    fn fresh_install_and_registration_failure() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let plan = plan(temp.path());
        let execute = |fail| {
            apply(
                &plan,
                &AtomicU8::new(RUN),
                &|_| {},
                fixture()?,
                false,
                |_| {
                    if fail {
                        bail!("注册失败");
                    }
                    Ok(())
                },
            )
        };
        assert!(execute(true).is_err());
        assert!(!plan.dir.exists());
        assert!(execute(false)?);
        assert_eq!(fs::read(plan.dir.join(UNINSTALL))?, b"stub");
        assert_eq!(fs::read(plan.dir.join("folder/new.txt"))?, b"new");
        assert!(plan.dir.join(LIST).is_file());
        assert!(execute(false).is_err());
        Ok(())
    }

    #[test]
    fn cancel_after_first_replacement_then_upgrade() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let mut plan = plan(temp.path());
        plan.portable = true;
        plan.upgrade = true;
        fs::create_dir(&plan.dir)?;
        let app = plan.dir.join("SRA.exe");
        let user = plan.dir.join("user.json");
        fs::write(&app, b"old")?;
        fs::write(&user, b"personal")?;
        let state = AtomicU8::new(RUN);
        let err = apply(
            &plan,
            &state,
            &|event| {
                if matches!(event, Event::Progress(65, _)) {
                    assert_eq!(fs::read(&app).unwrap(), b"new");
                    state.store(CANCEL, SeqCst);
                }
            },
            fixture()?,
            false,
            |_| panic!(),
        )
        .unwrap_err();
        assert!(err.is::<Cancelled>());
        assert_eq!(fs::read(&app)?, b"old");
        assert!(!plan.dir.join("folder").exists());
        assert!(apply(
            &plan,
            &AtomicU8::new(RUN),
            &|_| {},
            fixture()?,
            false,
            |_| panic!()
        )?);
        assert_eq!(fs::read(&app)?, b"new");
        assert_eq!(fs::read(&user)?, b"personal");
        assert!(!plan.dir.join(UNINSTALL).exists());
        Ok(())
    }
}
