use sha2::{Digest, Sha256};
use std::{env, fs::File, io, path::PathBuf, process::Command};
use winresource::{VersionInfo, WindowsResource};

fn main() {
    let package: serde_json::Value =
        serde_json::from_str(include_str!("../../package.json")).unwrap();
    let version = format!("v{}", package["version"].as_str().unwrap());
    println!("cargo:rustc-env=SRA_VERSION={version}");
    println!("cargo:rerun-if-env-changed=SRA_PAYLOAD");
    println!("cargo:rerun-if-changed=../SRAicon.ico");
    println!("cargo:rerun-if-changed=../../package.json");
    if let Some(path) = env::var_os("SRA_PAYLOAD") {
        let mut file = File::open(&path).expect("无法打开安装包");
        println!("cargo:rerun-if-changed={}", PathBuf::from(path).display());
        let mut sha = Sha256::new();
        let len = io::copy(&mut file, &mut sha).unwrap();
        println!("cargo:rustc-env=SRA_LENGTH={len}");
        println!("cargo:rustc-env=SRA_HASH={:x}", sha.finalize());
    }

    // 预发布后缀保留在显示版本中，Windows 数字版本固定为四段。
    let mut parts = version[1..].split(['-', '+']).next().unwrap().split('.');
    let numeric = (0..4).fold(0u64, |v, _| {
        (v << 16) | u64::from(parts.next().unwrap_or("0").parse::<u16>().unwrap())
    });
    let mut res = WindowsResource::new();
    res.set_icon("../SRAicon.ico")
        .set("CompanyName", "Shasnow")
        .set("FileDescription", "StarRailAssistant Setup")
        .set("ProductName", "StarRailAssistant")
        .set("FileVersion", &version)
        .set("ProductVersion", &version)
        .set_version_info(VersionInfo::FILEVERSION, numeric)
        .set_version_info(VersionInfo::PRODUCTVERSION, numeric);
    if let Err(err) = res.compile() {
        // 未安装 Windows SDK 时可用 MinGW 的资源编译器。
        let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
        let rc = out.join("installer.rc");
        let obj = out.join("installer.res");
        res.write_resource_file(&rc).unwrap();
        assert!(
            Command::new("windres")
                .arg(&rc)
                .args(["-O", "res", "-o"])
                .arg(&obj)
                .status()
                .expect("找不到 rc.exe 或 windres")
                .success(),
            "{err}"
        );
        println!("cargo:rustc-link-arg={}", obj.display());
    }
    let config = slint_build::CompilerConfiguration::new()
        .with_style("fluent".into())
        .with_bundled_translations("translations")
        .with_default_translation_context(slint_build::DefaultTranslationContext::None)
        .embed_resources(slint_build::EmbedResourcesKind::EmbedFiles);
    slint_build::compile_with_config("ui/installer.slint", config).unwrap();
}
