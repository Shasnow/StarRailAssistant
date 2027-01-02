use std::{fs, path::Path};

#[derive(Debug, PartialEq)]
pub struct Target<'a> {
    pub dir: &'a Path,
    pub portable: bool,
}

pub fn detect<'a>(local: Option<&'a Path>, registered: Option<&'a Path>) -> Option<Target<'a>> {
    let installed = registered.filter(|dir| dir.is_absolute() && dir.join("SRA.exe").is_file());
    if let Some(dir) =
        local.filter(|dir| dir.join("SRA.exe").is_file() || dir.join("SRA-cli.exe").is_file())
    {
        // 同一目录可能经由联接点或不同的路径写法访问
        let same = installed.is_some_and(|path| {
            path == dir
                || matches!((path.canonicalize(), dir.canonicalize()), (Ok(a), Ok(b)) if a == b)
        });
        if !same {
            return Some(Target {
                dir,
                portable: true,
            });
        }
    }
    installed.map(|dir| Target {
        dir,
        portable: false,
    })
}

pub fn portable_version(dir: &Path) -> Option<String> {
    // 仅读取版本常量，不执行便携目录中的代码
    let source = fs::read_to_string(dir.join("SRACore/util/const.py")).ok()?;
    source.lines().find_map(|line| {
        let (name, value) = line.split_once('=')?;
        if name.trim() != "VERSION" {
            return None;
        }
        let value = value.trim_start().strip_prefix('"')?.split_once('"')?.0;
        (!value.is_empty()).then(|| format!("v{}", value.trim_start_matches('v')))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_destination() {
        let base = std::env::temp_dir().join(format!("sra-preview-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let installed = base.join("installed");
        let portable = base.join("portable");
        fs::create_dir(&installed).unwrap();
        fs::create_dir(&portable).unwrap();
        assert_eq!(detect(Some(&base), Some(&installed)), None);
        fs::write(installed.join("SRA.exe"), []).unwrap();
        let expected = Some(Target {
            dir: &installed,
            portable: false,
        });
        assert_eq!(detect(Some(&base), Some(&installed)), expected);
        assert_eq!(
            detect(Some(&installed.join(".")), Some(&installed)),
            expected
        );
        for file in ["SRA-cli.exe", "SRA.exe"] {
            fs::write(portable.join(file), []).unwrap();
            for registry in [None, Some(installed.as_path())] {
                assert_eq!(
                    detect(Some(&portable), registry),
                    Some(Target {
                        dir: &portable,
                        portable: true
                    })
                );
            }
            fs::remove_file(portable.join(file)).unwrap();
        }
        fs::remove_dir_all(base).unwrap();
    }
}
