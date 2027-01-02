use crate::system;
use anyhow::{Result, ensure};
use std::path::{Path, PathBuf};

fn has_runtime(root: &Path) -> bool {
    root.join("dotnet.exe").is_file()
        && std::fs::read_dir(root.join("shared/Microsoft.NETCore.App"))
            .into_iter()
            .flatten()
            .flatten()
            .any(|item| {
                item.file_name()
                    .to_string_lossy()
                    .strip_prefix("10.0.")
                    .is_some_and(|patch| {
                        !patch.is_empty() && patch.bytes().all(|b| b.is_ascii_digit())
                    })
                    && item.path().join("coreclr.dll").is_file()
                    && item.path().join("hostpolicy.dll").is_file()
            })
}

pub fn installed() -> bool {
    let registered = system::registry_string(
        r"SOFTWARE\WOW6432Node\dotnet\Setup\InstalledVersions\x64",
        "InstallLocation",
    );
    let default = std::env::var_os("ProgramFiles").map(|p| PathBuf::from(p).join("dotnet"));
    registered
        .map(PathBuf::from)
        .into_iter()
        .chain(default)
        .any(|p| has_runtime(&p))
}

pub fn install() -> Result<()> {
    let temp = tempfile::tempdir()?;
    let result = system::powershell()
        .env("SRA_RUNTIME", temp.path().join("dotnet-runtime.exe"))
        .arg(include_str!("dotnet.ps1"))
        .output()?;
    ensure!(
        result.status.success(),
        ".NET 10 安装失败，请检查网络或手动安装后重试。{}",
        String::from_utf8_lossy(&result.stderr).trim()
    );
    ensure!(
        installed(),
        "未检测到 .NET 10 x64，请检查安装结果或重启后重试"
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_runtime_only() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let root = temp.path();
        std::fs::write(root.join("dotnet.exe"), [])?;
        for version in ["9.0.1", "11.0.0", "10.0.0-preview.1", "10.0.13"] {
            let dir = root.join("shared/Microsoft.NETCore.App").join(version);
            std::fs::create_dir_all(&dir)?;
            std::fs::write(dir.join("coreclr.dll"), [])?;
            assert!(!has_runtime(root));
            std::fs::write(dir.join("hostpolicy.dll"), [])?;
            assert_eq!(has_runtime(root), version == "10.0.13");
        }
        Ok(())
    }
}
