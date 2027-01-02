use crate::{LzxStatus, system};
use libloading::Library;
use std::{
    fs::{File, OpenOptions},
    os::windows::{fs::OpenOptionsExt, io::AsRawHandle},
    path::Path,
    ptr::null_mut,
    sync::OnceLock,
};
use windows_sys::Win32::{
    Foundation::{ERROR_COMPRESSION_NOT_BENEFICIAL, HANDLE},
    Storage::FileSystem::{
        FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_PROVIDER_COMPRESSION_LZX,
        GetVolumeInformationByHandleW, WOF_FILE_COMPRESSION_INFO_V1, WOF_PROVIDER_FILE,
    },
};

type Version = unsafe extern "system" fn(HANDLE, u32, *mut u32) -> i32;
type Compress =
    unsafe extern "system" fn(HANDLE, u32, *const WOF_FILE_COMPRESSION_INFO_V1, u32) -> i32;

pub struct Provider {
    _library: Library,
    version: Version,
    compress: Compress,
}

impl Provider {
    fn load() -> Option<Self> {
        // 从系统目录动态加载，缺少 WOF 的系统仍可启动向导。
        let dir = system::system_dir();
        if !dir.is_absolute() {
            return None;
        }
        unsafe {
            let library = Library::new(dir.join("wofutil.dll")).ok()?;
            Some(Self {
                version: *library.get(b"WofGetDriverVersion\0").ok()?,
                compress: *library.get(b"WofSetFileDataLocation\0").ok()?,
                _library: library,
            })
        }
    }

    pub fn for_dir(path: &Path) -> Result<&'static Self, LzxStatus> {
        static API: OnceLock<Option<Provider>> = OnceLock::new();
        let api = API
            .get_or_init(Self::load)
            .as_ref()
            .ok_or(LzxStatus::System)?;
        // 安装目录可能尚不存在。安装器禁止目录重解析点，只接受本地盘符。
        let Some(std::path::Component::Prefix(prefix)) = path.components().next() else {
            return Err(LzxStatus::Unknown);
        };
        let std::path::Prefix::Disk(letter) = prefix.kind() else {
            return Err(LzxStatus::Unknown);
        };
        if !path.is_absolute() {
            return Err(LzxStatus::Unknown);
        }
        let root = format!("{}:\\", letter as char);
        let volume = OpenOptions::new()
            .access_mode(0)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS)
            .open(root)
            .map_err(|_| LzxStatus::Unknown)?;
        let handle = volume.as_raw_handle();
        let mut fs = [0u16; 32];
        let ok = unsafe {
            GetVolumeInformationByHandleW(
                handle,
                null_mut(),
                0,
                null_mut(),
                null_mut(),
                null_mut(),
                fs.as_mut_ptr(),
                fs.len() as u32,
            )
        };
        if ok == 0 {
            return Err(LzxStatus::Unknown);
        }
        let fs =
            String::from_utf16_lossy(&fs[..fs.iter().position(|&c| c == 0).unwrap_or(fs.len())]);
        Self::check_volume(&fs, || {
            let mut version = 0;
            let hr = unsafe { (api.version)(handle, WOF_PROVIDER_FILE, &mut version) };
            (hr >= 0).then_some(version)
        })?;
        Ok(api)
    }

    fn check_volume(
        fs: &str,
        driver_version: impl FnOnce() -> Option<u32>,
    ) -> Result<(), LzxStatus> {
        if !fs.eq_ignore_ascii_case("NTFS") {
            return Err(LzxStatus::Disk);
        }
        // WOF 版本的最高字节是系统主版本号。文件压缩提供程序需要 Windows 10 或更高版本。
        if driver_version().is_none_or(|v| v >> 24 < 10) {
            return Err(LzxStatus::System);
        }
        Ok(())
    }

    pub fn compress_path(&self, path: &Path) -> anyhow::Result<()> {
        // 小于一个常用 NTFS 分配单元的文件通常没有压缩收益。
        if path.symlink_metadata()?.len() < 4096 {
            return Ok(());
        }
        let file = File::options()
            .read(true)
            .write(true)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
            .open(path)?;

        self.compress(&file)
    }

    pub fn compress(&self, file: &File) -> anyhow::Result<()> {
        let info = WOF_FILE_COMPRESSION_INFO_V1 {
            Algorithm: FILE_PROVIDER_COMPRESSION_LZX,
            Flags: 0,
        };
        let hr = unsafe {
            (self.compress)(
                file.as_raw_handle(),
                WOF_PROVIDER_FILE,
                &info,
                size_of_val(&info) as u32,
            )
        };
        // 小文件或已经压缩的数据可能没有收益，Windows 会保留原文件。
        if hr < 0 && hr as u32 != (0x80070000 | ERROR_COMPRESSION_NOT_BENEFICIAL) {
            anyhow::bail!("HRESULT 0x{hr:08X}");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn volume_support_distinguishes_disk_and_system() {
        for fs in ["exFAT", "FAT32", "ReFS"] {
            assert_eq!(
                Provider::check_volume(fs, || unreachable!()),
                Err(LzxStatus::Disk)
            );
        }
        for version in [None, Some(0x0603_2580)] {
            assert_eq!(
                Provider::check_volume("NTFS", || version),
                Err(LzxStatus::System)
            );
        }
        assert_eq!(Provider::check_volume("NTFS", || Some(0x0a00_271b)), Ok(()));
    }

    #[test]
    fn invalid_directory_disables_lzx() {
        for dir in ["", "C:folder", "relative", r"\\server\share"] {
            assert!(Provider::for_dir(Path::new(dir)).is_err());
        }
    }

    #[test]
    #[ignore = "需要支持 LZX 且允许 WOF 压缩的本地 NTFS 临时目录"]
    fn lzx_round_trip() -> anyhow::Result<()> {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::GetCompressedFileSizeW;
        let dir = tempfile::tempdir()?;
        let provider = Provider::for_dir(&dir.path().join("未创建的目录")).unwrap();
        let path = dir.path().join("压缩测试.bin");
        let data = vec![42; 1024 * 1024];
        std::fs::write(&path, &data)?;
        provider.compress_path(&path)?;
        let wide: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
        assert!(unsafe { GetCompressedFileSizeW(wide.as_ptr(), null_mut()) } < data.len() as u32);
        assert_eq!(std::fs::read(&path)?, data);
        Ok(())
    }
}
