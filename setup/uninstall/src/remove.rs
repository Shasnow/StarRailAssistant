use crate::system::{self, LIST, UNINSTALL};
use anyhow::{Context, Result, bail, ensure};
use std::{
    collections::BTreeSet,
    fs,
    os::windows::fs::MetadataExt,
    path::{Path, PathBuf},
    sync::atomic::{AtomicU8, Ordering::SeqCst},
};

pub const RUN: u8 = 0;
pub const PAUSE: u8 = 1;
pub const CANCEL: u8 = 2;
pub const COMMIT: u8 = 3;

pub fn registered(exe: &Path) -> Result<PathBuf> {
    let dir = PathBuf::from(system::installed_value("InstallLocation").context("未找到安装记录")?);
    system::check_dir(&dir)?;
    ensure!(
        dir.join(UNINSTALL).canonicalize()? == exe.canonicalize()? && dir.join(LIST).is_file(),
        "卸载程序位置或清单不匹配"
    );
    Ok(dir)
}

fn proceed(state: &AtomicU8) -> bool {
    while state.load(SeqCst) == PAUSE {
        std::thread::sleep(std::time::Duration::from_millis(40));
    }
    state.load(SeqCst) != CANCEL
}

// 暂存区与原目录位于同一卷。只移动清单列出的文件，不清空安装目录
struct Staging {
    temp: tempfile::TempDir,
    moved: Vec<PathBuf>,
}
impl Staging {
    fn new(root: &Path) -> Result<Self> {
        system::check_dir(root)?;
        Ok(Self {
            temp: tempfile::Builder::new()
                .prefix(".sra-remove-")
                .tempdir_in(root)?,
            moved: Vec::new(),
        })
    }
    fn take(&mut self, path: PathBuf, directory: bool) -> Result<()> {
        system::check_dir(path.parent().unwrap())?;
        let m = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Err(e) => return Err(e.into()),
        };
        ensure!(
            m.file_attributes() & 0x400 == 0 && m.is_dir() == directory,
            "拒绝处理异常路径：{}",
            path.display()
        );
        fs::rename(&path, self.temp.path().join(self.moved.len().to_string()))
            .with_context(|| path.display().to_string())?;
        self.moved.push(path);
        Ok(())
    }
    fn restore(self) -> Result<()> {
        let mut failed = false;
        for (i, dest) in self.moved.iter().enumerate().rev() {
            if dest.exists() || fs::rename(self.temp.path().join(i.to_string()), dest).is_err() {
                failed = true;
            }
        }
        if failed {
            bail!("部分文件无法恢复，请检查 {}", self.temp.keep().display());
        }
        Ok(())
    }
}

pub fn installed_files(root: &Path) -> Result<Vec<String>> {
    let list = root.join(LIST);
    system::check_dir(root)?;
    ensure!(
        fs::symlink_metadata(&list)?.file_attributes() & 0x400 == 0,
        "清单不可为链接"
    );
    let files: Vec<String> = serde_json::from_reader(fs::File::open(&list)?)?;
    ensure!(
        files.iter().any(|s| s.eq_ignore_ascii_case("SRA.exe")),
        "无效安装清单"
    );
    Ok(files)
}

pub fn remove(
    root: &Path,
    data: Option<&Path>,
    state: &AtomicU8,
    progress: impl Fn(i32),
    commit: impl FnOnce() -> Result<()>,
) -> Result<bool> {
    let list = root.join(LIST);
    let files = installed_files(root)?;
    let mut app = Staging::new(root)?;
    let mut profile = data.filter(|p| p.exists()).map(Staging::new).transpose()?;
    let mut folders = BTreeSet::new();
    let mut sources = BTreeSet::new();
    let result = (|| -> Result<bool> {
        for (i, name) in files.iter().enumerate() {
            if !proceed(state) {
                return Ok(false);
            }
            let rel = system::relative(name)?;
            ensure!(
                !name.eq_ignore_ascii_case(UNINSTALL) && !name.eq_ignore_ascii_case(LIST),
                "清单包含保留文件"
            );
            let file = root.join(rel);
            folders.extend(
                file.parent()
                    .unwrap()
                    .ancestors()
                    .take_while(|p| *p != root)
                    .map(Path::to_owned),
            );
            if file.extension().is_some_and(|ext| ext == "py") {
                sources.insert(file.clone());
            }
            app.take(file, false)?;
            if i % 32 == 0 {
                progress(20 + (i * 40 / files.len()) as i32);
            }
        }
        // 与程序文件一起暂存，取消或注销失败时恢复缓存。
        let caches: BTreeSet<_> = sources
            .iter()
            .map(|file| file.parent().unwrap().join("__pycache__"))
            .collect();
        for dir in caches {
            if !proceed(state) {
                return Ok(false);
            }
            if !dir.try_exists()? || system::check_dir(&dir).is_err() {
                continue;
            }
            for entry in fs::read_dir(&dir)? {
                let path = entry?.path();
                if system::cache_source(&path).is_some_and(|src| sources.contains(&src)) {
                    app.take(path, false)?;
                }
            }
            folders.insert(dir);
        }
        app.take(list, false)?;
        progress(60);
        if let (Some(stage), Some(dir)) = (&mut profile, data) {
            for (name, folder) in [
                ("settings.json", false),
                ("cache.json", false),
                ("configs", true),
                ("cache", true),
            ] {
                if !proceed(state) {
                    return Ok(false);
                }
                stage.take(dir.join(name), folder)?;
            }
        }
        loop {
            if !proceed(state) {
                return Ok(false);
            }
            if state.compare_exchange(RUN, COMMIT, SeqCst, SeqCst).is_ok() {
                break;
            }
        }
        progress(75);
        commit()?;
        Ok(true)
    })();
    if !matches!(result, Ok(true)) {
        let app_result = app.restore();
        if let Some(profile) = profile {
            profile.restore()?;
        }
        app_result?;
        return result;
    }
    progress(90);
    app.temp.close().context("已注销，清理暂存文件失败")?;
    if let Some(profile) = profile {
        profile.temp.close().context("已注销，清理用户数据失败")?;
    }
    for dir in folders.iter().rev() {
        let _ = fs::remove_dir(dir);
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cleans_owned_cache_and_restores_on_failure() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let root = temp.path();
        let dir = root.join("python/Lib/__pycache__");
        fs::create_dir_all(&dir)?;
        let cache = dir.join("pkg.cpython-312.opt-1.pyc");
        let other = dir.join("user.cpython-312.pyc");
        for f in [
            cache.clone(),
            other.clone(),
            root.join("python/Lib/pkg.py"),
            root.join("SRA.exe"),
        ] {
            fs::write(f, "data")?;
        }
        fs::write(root.join(LIST), r#"["SRA.exe","python/Lib/pkg.py"]"#)?;
        assert!(
            remove(
                root,
                None,
                &AtomicU8::new(RUN),
                |_| {},
                || bail!("取消注册失败")
            )
            .is_err()
        );
        assert!(cache.exists() && other.exists());
        assert!(remove(root, None, &AtomicU8::new(RUN), |_| {}, || Ok(()))?);
        assert!(!cache.exists() && other.exists());
        Ok(())
    }

    #[test]
    fn remove_only_owned_files() -> Result<()> {
        for mode in ["keep", "clear", "cancel", "fail", "invalid"] {
            let tmp = tempfile::tempdir()?;
            let app = tmp.path().join("app");
            let data = tmp.path().join("SRA");
            fs::create_dir(&app)?;
            fs::create_dir_all(data.join("configs"))?;
            fs::write(data.join("configs/user.json"), "task")?;
            fs::write(data.join("settings.json"), "settings")?;
            fs::write(data.join("other.txt"), "keep")?;
            fs::write(app.join("SRA.exe"), "program")?;
            fs::write(app.join("user.txt"), "keep")?;
            fs::write(
                app.join(LIST),
                if mode == "invalid" {
                    r#"["SRA.exe","../outside"]"#
                } else {
                    r#"["SRA.exe","missing"]"#
                },
            )?;
            let state = AtomicU8::new(RUN);
            let result = remove(
                &app,
                (mode != "keep").then_some(data.as_path()),
                &state,
                |p| {
                    if mode == "cancel" && p == 60 {
                        state.store(CANCEL, SeqCst);
                    }
                },
                || {
                    if mode == "fail" {
                        bail!("模拟注销失败");
                    }
                    Ok(())
                },
            );
            assert_eq!(result.is_err(), matches!(mode, "invalid" | "fail"));
            assert_eq!(result.unwrap_or(false), matches!(mode, "clear" | "keep"));
            assert_eq!(
                app.join("SRA.exe").exists(),
                !matches!(mode, "clear" | "keep")
            );
            assert_eq!(app.join(LIST).exists(), app.join("SRA.exe").exists());
            assert_eq!(data.join("configs/user.json").exists(), mode != "clear");
            assert_eq!(data.join("settings.json").exists(), mode != "clear");
            assert!(app.join("user.txt").exists() && data.join("other.txt").exists());
        }
        Ok(())
    }
}
