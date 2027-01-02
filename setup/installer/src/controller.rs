use crate::{
    Installer,
    install::{self, Event, Plan},
    system,
};
use slint::{CloseRequestResponse, ComponentHandle, ModelRc, SharedString, VecModel};
use std::{
    io::Write,
    path::PathBuf,
    rc::Rc,
    sync::{
        Arc,
        atomic::{AtomicU8, Ordering::SeqCst},
    },
};

pub fn bind(window: &Installer, help: slint::Weak<crate::LzxHelp>, close: bool) {
    let state = Arc::new(AtomicU8::new(install::RUN));
    let control = state.clone();
    window.on_pause(move || {
        control
            .compare_exchange(install::RUN, install::PAUSE, SeqCst, SeqCst)
            .is_ok()
    });
    let control = state.clone();
    window.on_decide(move |cancel| {
        control.store(
            if cancel {
                install::CANCEL
            } else {
                install::RUN
            },
            SeqCst,
        );
    });
    let weak = window.as_weak();
    window.window().on_close_requested(move || {
        if let Some(w) = weak.upgrade()
            && w.get_page() == 4
        {
            w.invoke_request_cancel();
            return CloseRequestResponse::KeepWindowShown;
        }
        if let Some(help) = help.upgrade() {
            let _ = help.hide();
        }
        CloseRequestResponse::HideWindow
    });
    let weak = window.as_weak();
    window.on_exit(move || {
        if let Some(w) = weak.upgrade()
            && w.get_page() == 5
            && w.get_launch()
            && !w.get_cli_only()
            && !w.get_rollback()
            && w.get_error().is_empty()
        {
            if let Err(e) = system::launch(&PathBuf::from(w.get_directory().as_str())) {
                system::message(&format!("{e:#}"), 16);
            }
        }
        let _ = slint::quit_event_loop();
    });
    let weak = window.as_weak();
    window.on_begin(move || {
        let w = weak.upgrade().unwrap();
        let runtime = w.get_runtime_selected() && !w.get_runtime_present();
        let plan = Plan {
            dir: PathBuf::from(w.get_directory().as_str()),
            upgrade: w.get_upgrade(),
            portable: w.get_portable(),
            desktop: w.get_desktop(),
            lzx: w.get_lzx() && w.get_lzx_status() == crate::LzxStatus::Ready,
            path: w.get_add_path(),
        };
        let state = state.clone();
        let weak = w.as_weak();
        let (sender, receiver) = std::sync::mpsc::channel();
        let logs = Rc::new(VecModel::<SharedString>::default());
        w.set_messages(ModelRc::from(logs.clone()));
        // 每帧合并文件事件，避免大量小文件阻塞界面
        let timer = Rc::new(slint::Timer::default());
        let handle = timer.clone();
        timer.start(
            slint::TimerMode::Repeated,
            std::time::Duration::from_millis(40),
            move || {
                let Some(w) = weak.upgrade() else {
                    handle.stop();
                    return;
                };
                for event in receiver.try_iter() {
                    match event {
                        Event::Progress(p, name) => {
                            w.set_progress(p);
                            if !name.is_empty() {
                                logs.push(name.into());
                            }
                            if p >= 98 {
                                w.set_committing(true);
                            }
                        }
                        Event::Undo(p) => {
                            w.set_rollback(true);
                            w.set_progress(p.min(w.get_progress()));
                        }
                        Event::Done(result) => {
                            w.set_confirming(false);
                            match result {
                                Ok(true) => {
                                    w.set_progress(100);
                                    w.set_rollback(false);
                                }
                                Ok(false) => {
                                    w.set_progress(0);
                                    w.set_rollback(true);
                                }
                                Err(e) => {
                                    w.set_error(format!("{e:#}").into());
                                    w.set_rollback(false);
                                }
                            }
                            handle.stop();
                            w.set_finished(true);
                            return;
                        }
                    }
                }
            },
        );
        std::thread::spawn(move || {
            let mut log = tempfile::Builder::new()
                .prefix("SRA-Setup-")
                .suffix(".log")
                .tempfile()
                .and_then(|log| log.keep().map_err(|e| e.error))
                .ok();
            if let Some((file, path)) = &mut log {
                let _ = writeln!(file, "{} -> {}", env!("SRA_VERSION"), plan.dir.display());
                let _ = sender.send(Event::Progress(0, path.display().to_string()));
            }
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                if close && plan.upgrade {
                    crate::system::close_apps(&plan.dir)?;
                }
                install::install(&plan, runtime, &state, |e| {
                    if let Some((file, _)) = &log {
                        let mut out = file;
                        match &e {
                            Event::Progress(p, name) => {
                                let _ = writeln!(out, "{p}% {name}");
                            }
                            Event::Undo(p) => {
                                let _ = writeln!(out, "回退 {p}%");
                            }
                            _ => {}
                        }
                    }
                    if let Event::Progress(p, name) = &e {
                        crate::cli::log(format!("{p}% {name}"));
                    }
                    let _ = sender.send(e);
                })
            }))
            .unwrap_or_else(|_| Err(anyhow::anyhow!("安装线程异常退出")));
            if let Some((file, _)) = &mut log {
                let _ = writeln!(file, "{result:?}");
            }
            crate::cli::record(&result);
            let _ = sender.send(Event::Done(result));
        });
    });
}
