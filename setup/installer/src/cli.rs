use anyhow::{Result, bail, ensure};
use slint::ComponentHandle;
use std::{
    fs::File,
    io::Write,
    path::PathBuf,
    sync::{Mutex, OnceLock},
};

#[derive(Default, Debug)]
pub struct Options {
    pub silent: bool,
    pub hidden: bool,
    pub suppress: bool,
    pub skip: bool,
    pub dir: Option<PathBuf>,
    pub lang: Option<i32>,
    pub tasks: Option<(bool, bool)>,
    pub portable: bool,
    pub upgrade: bool,
    pub close: bool,
    pub no_launch: bool,
    pub dotnet: bool,
    pub clear: bool,
    pub modify: bool,
    pub uninstall: bool,
    log: Option<String>,
    info: Option<String>,
}
static LOG: OnceLock<Mutex<File>> = OnceLock::new();
use std::sync::atomic::{AtomicI32, Ordering};
static EXIT: AtomicI32 = AtomicI32::new(0);

pub fn record(result: &Result<bool>) {
    log(format!("{result:?}"));
    EXIT.store(
        match result {
            Ok(true) => 0,
            Ok(false) => 5,
            Err(_) => 4,
        },
        Ordering::Relaxed,
    );
}
pub fn log(text: impl std::fmt::Display) {
    if let Some(f) = LOG.get() {
        let _ = writeln!(f.lock().unwrap(), "{text}");
    }
}
fn parse(args: &[String], remove: bool) -> Result<Options> {
    let mut o = Options::default();
    for arg in args {
        ensure!(!arg.contains('"'), "参数包含无效引号");
        let (key, val) = arg.split_once('=').unwrap_or((arg, ""));
        let key = key.to_ascii_uppercase();
        ensure!(
            !arg.contains('=')
                || matches!(
                    key.as_str(),
                    "/DIR" | "/TASKS" | "/MERGETASKS" | "/LOG" | "/LANG"
                ),
            "无效参数：{arg}"
        );
        match key.as_str() {
            "/?" | "/HELP" | "--HELP" => {
                o.info = Some(format!(
                    "StarRailAssistant\n/SILENT  /VERYSILENT  /SUPPRESSMSGBOXES  /NORESTART\n/LOG[=file]  /LANG=zh|en|ru  /CLOSEAPPLICATIONS  /VERSION\n{}",
                    if remove {
                        "--modify  --uninstall  /REMOVEDATA"
                    } else {
                        "/SP-  /DIR=path  /PORTABLE  /UPGRADE  /NOLAUNCH  /DOTNET\n/TASKS=desktopicon,addtopath  /MERGETASKS=!desktopicon"
                    }
                ))
            }
            "/VERSION" | "--VERSION" => o.info = Some(env!("SRA_VERSION").to_owned()),
            "--UNINSTALL" if remove => o.uninstall = true,
            "--MODIFY" if remove => o.modify = true,
            "/SILENT" => o.silent = true,
            "/VERYSILENT" => {
                o.silent = true;
                o.hidden = true;
            }
            "/SUPPRESSMSGBOXES" => o.suppress = true,
            "/NORESTART" => (), // 安装和卸载均不会主动重启
            "/SP-" if !remove => o.skip = true,
            "/LOG" => o.log = Some(val.into()),
            "/CLOSEAPPLICATIONS" => o.close = true,
            "/LANG" => {
                o.lang = Some(
                    match val
                        .to_ascii_lowercase()
                        .replace('_', "-")
                        .split('-')
                        .next()
                        .unwrap()
                    {
                        "zh" | "chinesesimplified" | "chinese" => 0,
                        "en" | "english" => 1,
                        "ru" | "russian" => 2,
                        _ => bail!("不支持的语言：{val}"),
                    },
                )
            }
            "/DIR" if !remove => {
                let p = PathBuf::from(val);
                ensure!(p.is_absolute(), "/DIR 需要绝对路径");
                o.dir = Some(p);
            }
            "/PORTABLE" if !remove => o.portable = true,
            "/UPGRADE" if !remove => o.upgrade = true,
            "/DOTNET" if !remove => o.dotnet = true,
            "/NOLAUNCH" if !remove => o.no_launch = true,
            "/REMOVEDATA" if remove => o.clear = true,
            "/TASKS" | "/MERGETASKS" if !remove && arg.contains('=') => {
                let mut t = if key == "/TASKS" {
                    (false, false)
                } else {
                    o.tasks.unwrap_or((false, true))
                };
                for task in val.split(',').map(str::trim).filter(|s| !s.is_empty()) {
                    let on = !task.starts_with('!');
                    match task.trim_start_matches('!').to_ascii_lowercase().as_str() {
                        "desktopicon" => t.0 = on,
                        "addtopath" => t.1 = on,
                        _ => bail!("未知任务：{task}"),
                    }
                }
                o.tasks = Some(t);
            }
            _ => bail!("未知参数：{arg}，请使用 /HELP"),
        }
    }
    ensure!(
        !o.modify || !(o.silent || o.uninstall || o.clear),
        "修改模式不能与卸载或静默参数组合"
    );
    Ok(o)
}

pub fn entry(remove: bool, run: fn(Options) -> Result<()>) {
    unsafe {
        windows_sys::Win32::System::Console::AttachConsole(u32::MAX);
    }
    let args: Vec<_> = std::env::args().skip(1).collect();
    let quiet = args.iter().any(|s| {
        matches!(
            s.to_ascii_uppercase().as_str(),
            "/SUPPRESSMSGBOXES" | "/VERYSILENT" | "/SILENT"
        )
    });
    let result = parse(&args, remove).and_then(|o| {
        if let Some(text) = o.info {
            println!("{text}");
            return Ok(());
        }
        if let Some(path) = &o.log {
            let f = if path.is_empty() {
                tempfile::Builder::new()
                    .prefix("SRA-")
                    .suffix(".log")
                    .tempfile()?
                    .keep()?
                    .0
            } else {
                File::options().create(true).append(true).open(path)?
            };
            let _ = LOG.set(Mutex::new(f));
        }
        log(if remove {
            "启动维护程序"
        } else {
            "开始安装"
        });
        if !o.silent {
            EXIT.store(2, Ordering::Relaxed);
        }
        run(o)
    });
    if let Err(e) = result {
        log(format!("{e:#}"));
        eprintln!("{e:#}");
        if !quiet {
            crate::system::message(&format!("{e:#}"), 16);
        }
        std::process::exit(1);
    }
    let code = EXIT.load(Ordering::Relaxed);
    log(format!("结束，退出码 {code}"));
    if code != 0 {
        std::process::exit(code);
    }
}

slint::slint! {
    #[edition = "1.19"]
    import { ProgressIndicator } from "std-widgets.slint";
    export component ProgressOnly inherits Window {
        in property <string> caption;
        in property <int> percent;
        title: "StarRailAssistant";
        width: 430px; height: 120px;
        VerticalLayout {
            padding: 24px; spacing: 16px;
            Text { text: root.caption + "   " + root.percent + "%"; }
            ProgressIndicator { progress: root.percent / 100; }
        }
    }
}
pub fn silent(
    o: &Options,
    remove: bool,
    job: impl FnOnce(&dyn Fn(i32)) -> Result<()> + Send + 'static,
) -> Result<()> {
    if o.hidden {
        return job(&|p| log(format!("{p}%")));
    }
    let ui = ProgressOnly::new()?;
    let i = o.lang.unwrap_or_else(|| {
        crate::language_index(unsafe {
            windows_sys::Win32::Globalization::GetUserDefaultUILanguage()
        })
    }) as usize;
    let caption = if remove {
        ["正在卸载", "Uninstalling", "Удаление"]
    } else {
        ["正在安装", "Installing", "Установка"]
    };
    ui.set_caption(caption[i].into());
    ui.window()
        .on_close_requested(|| slint::CloseRequestResponse::KeepWindowShown);
    ui.show()?;
    let weak = ui.as_weak();
    let worker = std::thread::spawn(move || {
        let result = job(&|p| {
            log(format!("{p}%"));
            let _ = weak.upgrade_in_event_loop(move |w| w.set_percent(p));
        });
        let _ = slint::quit_event_loop();
        result
    });
    slint::run_event_loop()?;
    worker.join().map_err(|_| anyhow::anyhow!("工作线程异常"))?
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn switches() {
        let p = |v: &str, r| {
            parse(
                &v.split_whitespace().map(String::from).collect::<Vec<_>>(),
                r,
            )
        };
        let a=p("/verysilent /lang=ru-RU /tasks=desktopicon /mergetasks=!desktopicon,addtopath /portable /upgrade",false).unwrap();
        assert!(a.silent && a.hidden && a.upgrade && a.portable);
        assert_eq!(a.tasks, Some((false, true)));
        assert_eq!(a.lang, Some(2));
        assert!(p("/dotnet", false).unwrap().dotnet);
        assert!(!p("", false).unwrap().dotnet);
        assert!(p("/removedata", false).is_err());
        assert!(p("/removedata", true).unwrap().clear);
        assert!(p("--modify", true).unwrap().modify);
        assert!(p("--modify /verysilent", true).is_err());
        assert!(p("--modify --uninstall", true).is_err());
        assert!(p("--modify /removedata", true).is_err());
        assert!(p("--modify", false).is_err());
        assert!(p("/tasks=bad", false).is_err());
    }
}
