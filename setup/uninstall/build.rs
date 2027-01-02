fn main() {
    println!("cargo:rerun-if-changed=../../package.json");
    let package: serde_json::Value =
        serde_json::from_str(include_str!("../../package.json")).unwrap();
    println!(
        "cargo:rustc-env=SRA_VERSION=v{}",
        package["version"].as_str().unwrap()
    );
    let config = slint_build::CompilerConfiguration::new()
        .with_style("fluent".into())
        .embed_resources(slint_build::EmbedResourcesKind::EmbedFiles);
    slint_build::compile_with_config("ui/uninstall.slint", config).unwrap();
}
