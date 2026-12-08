// Clip Studio desktop shell: starts the bundled local server (app.py, frozen with PyInstaller), shows its page in a
// native window, and installs app updates. All download logic lives in the server; this file only manages its life.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem};
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_updater::UpdaterExt;

const MAIN: &str = "main";
const UPDATE_EVERY: Duration = Duration::from_secs(6 * 60 * 60);

struct Server {
    child: Mutex<Option<Child>>,
    port: Mutex<u16>,
    quitting: AtomicBool,
}

/// Append a line to the shell's log (macOS: ~/Library/Logs/<identifier>/shell.log) for troubleshooting.
fn shell_log(app: &AppHandle, msg: &str) {
    if let Ok(dir) = app.path().app_log_dir() {
        let _ = std::fs::create_dir_all(&dir);
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(dir.join("shell.log")) {
            let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
            let _ = writeln!(f, "{secs} {msg}");
        }
    }
}

fn exe_dir() -> PathBuf {
    std::env::current_exe().ok().and_then(|p| p.parent().map(PathBuf::from)).unwrap_or_default()
}

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0").and_then(|l| l.local_addr()).map(|a| a.port()).unwrap_or(8765)
}

fn spawn_server(app: &AppHandle, port: u16) -> std::io::Result<Child> {
    let name = if cfg!(windows) { "clip-studio-server.exe" } else { "clip-studio-server" };
    let mut cmd = Command::new(exe_dir().join(name));
    cmd.args(["--port", &port.to_string(), "--exit-with-stdin"])
        .env("CLIP_STUDIO_VERSION", app.package_info().version.to_string())
        .env("CLIP_STUDIO_BIN", exe_dir())
        // stdin stays open while this process lives; the server exits when it closes (also if we crash)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd.spawn()
}

fn wait_for_port(port: u16, child: &mut Child, limit: Duration) -> Result<(), String> {
    let start = Instant::now();
    while start.elapsed() < limit {
        if TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return Ok(());
        }
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!("The Clip Studio engine stopped while starting ({status})."));
        }
        thread::sleep(Duration::from_millis(150));
    }
    Err("The Clip Studio engine took too long to start.".into())
}

/// Start (or restart) the server and point the window at it.
fn start(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<Server>();
    stop_server(app);
    let port = free_port();
    let mut child = spawn_server(app, port).map_err(|e| format!("Clip Studio could not start its engine: {e}"))?;
    let ready = wait_for_port(port, &mut child, Duration::from_secs(60));
    *state.child.lock().unwrap() = Some(child);
    ready?;
    *state.port.lock().unwrap() = port;
    if let Some(win) = app.get_webview_window(MAIN) {
        let url: tauri::Url = format!("http://127.0.0.1:{port}/").parse().map_err(|e| format!("{e}"))?;
        win.navigate(url).map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn stop_server(app: &AppHandle) {
    let state = app.state::<Server>();
    let child = state.child.lock().unwrap().take();
    if let Some(mut child) = child {
        drop(child.stdin.take());
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn show_splash_error(app: &AppHandle, message: &str) {
    if let Some(win) = app.get_webview_window(MAIN) {
        let _ = win.eval(&format!("window.showError && window.showError({})", js_string(message)));
    }
}

fn js_string(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '<' => out.push_str("\\u003c"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// Keep the server alive: if it dies unexpectedly, restart it (a few times) and reload the page.
fn supervise(app: AppHandle) {
    let mut restarts = 0;
    loop {
        thread::sleep(Duration::from_secs(2));
        let state = app.state::<Server>();
        if state.quitting.load(Ordering::SeqCst) {
            return;
        }
        let died = match state.child.lock().unwrap().as_mut() {
            Some(child) => matches!(child.try_wait(), Ok(Some(_))),
            None => false,
        };
        if died {
            restarts += 1;
            if restarts > 3 {
                show_dead_dialog(&app);
                return;
            }
            if let Err(e) = start(&app) {
                show_splash_error(&app, &e);
            }
        }
    }
}

fn show_dead_dialog(app: &AppHandle) {
    app.dialog()
        .message("Clip Studio's engine keeps stopping. Please quit and open Clip Studio again. If it keeps happening, reinstall the app.")
        .title("Something went wrong")
        .kind(MessageDialogKind::Error)
        .blocking_show();
}

/// True if a download is in progress, so closing the window would interrupt it.
fn busy(port: u16) -> bool {
    let Ok(mut s) = TcpStream::connect(("127.0.0.1", port)) else { return false };
    let _ = s.set_read_timeout(Some(Duration::from_secs(2)));
    let req = format!("GET /api/jobs HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n");
    if s.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut body = String::new();
    let _ = s.read_to_string(&mut body);
    ["\"queued\"", "\"fetching\"", "\"downloading\"", "\"retrying\""].iter().any(|st| body.contains(st))
}

fn confirm_close(app: AppHandle, win: WebviewWindow) {
    thread::spawn(move || {
        let port = *app.state::<Server>().port.lock().unwrap();
        let close = !busy(port)
            || app
                .dialog()
                .message("Some downloads haven't finished yet. If you quit now, they will stop.")
                .title("Quit Clip Studio?")
                .kind(MessageDialogKind::Warning)
                .buttons(MessageDialogButtons::OkCancelCustom("Quit".into(), "Keep downloading".into()))
                .blocking_show();
        if close {
            let _ = win.destroy();
        }
    });
}

fn progress_js(text: &str) -> String {
    format!(
        "(()=>{{let b=document.getElementById('cs-update');if(!b){{b=document.createElement('div');b.id='cs-update';\
b.setAttribute('role','status');b.style.cssText='position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:99999;\
background:#1b1830;color:#fff;border:1px solid #7B5CFF;border-radius:12px;padding:12px 18px;font:15px system-ui,sans-serif;\
box-shadow:0 8px 30px rgba(0,0,0,.4)';document.body.appendChild(b);}}b.textContent={};}})()",
        js_string(text)
    )
}

/// Check for a new version. `manual` = the user asked, so also say when there is none or the check failed.
fn check_for_update(app: AppHandle, manual: bool) {
    thread::spawn(move || {
        tauri::async_runtime::block_on(async move {
            let found = match app.updater() {
                Ok(updater) => updater.check().await,
                Err(e) => Err(e),
            };
            let update = match found {
                Ok(Some(update)) => update,
                Ok(None) => {
                    if manual {
                        app.dialog()
                            .message(format!("You have the latest version of Clip Studio ({}).", app.package_info().version))
                            .title("No updates")
                            .blocking_show();
                    }
                    return;
                }
                Err(e) => {
                    if manual {
                        app.dialog()
                            .message(format!("Clip Studio couldn't check for updates. Check your internet connection and try again.\n\n({e})"))
                            .title("Update check failed")
                            .kind(MessageDialogKind::Warning)
                            .blocking_show();
                    }
                    return;
                }
            };
            let notes = update.body.clone().filter(|b| !b.trim().is_empty()).map(|b| format!("\n\nWhat's new:\n{b}")).unwrap_or_default();
            shell_log(&app, &format!("update {} offered", update.version));
            let install = app
                .dialog()
                .message(format!(
                    "Clip Studio {} is available. You have {}.{notes}\n\nInstall it now? Clip Studio will restart.",
                    update.version, update.current_version
                ))
                .title("Update available")
                .buttons(MessageDialogButtons::OkCancelCustom("Install and restart".into(), "Later".into()))
                .blocking_show();
            shell_log(&app, &format!("update dialog answered: install={install}"));
            if !install {
                return;
            }
            let win = app.get_webview_window(MAIN);
            let mut got: usize = 0;
            let bytes = update
                .download(
                    |chunk, total| {
                        got += chunk;
                        if let (Some(w), Some(total)) = (&win, total) {
                            let _ = w.eval(&progress_js(&format!("Downloading update… {}%", got as u64 * 100 / total.max(1))));
                        }
                    },
                    || {},
                )
                .await;
            let result = match bytes {
                Ok(bytes) => {
                    if let Some(w) = &win {
                        let _ = w.eval(&progress_js("Installing update…"));
                    }
                    // The server must be stopped first: on Windows the installer can't replace a running program.
                    app.state::<Server>().quitting.store(true, Ordering::SeqCst);
                    stop_server(&app);
                    update.install(bytes)
                }
                Err(e) => Err(e),
            };
            match result {
                Ok(()) => app.restart(),
                Err(e) => {
                    shell_log(&app, &format!("update failed: {e}"));
                    app.dialog()
                        .message(format!("The update couldn't be installed. Clip Studio will keep working as it is.\n\n({e})"))
                        .title("Update failed")
                        .kind(MessageDialogKind::Warning)
                        .blocking_show();
                    app.state::<Server>().quitting.store(false, Ordering::SeqCst);
                    if let Err(e) = start(&app) {
                        show_splash_error(&app, &e);
                    }
                    let handle = app.clone();
                    thread::spawn(move || supervise(handle));
                }
            }
        });
    });
}

fn build_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let menu = Menu::default(app)?;
    let check = MenuItem::with_id(app, "check-updates", "Check for Updates…", true, None::<&str>)?;
    // macOS: the first submenu is the app menu ("Clip Studio"); elsewhere it is "File".
    if let Some(first) = menu.items()?.first().and_then(|i| i.as_submenu().cloned()) {
        first.insert(&check, 1)?;
    }
    Ok(menu)
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window(MAIN) {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(Server { child: Mutex::new(None), port: Mutex::new(0), quitting: AtomicBool::new(false) })
        .setup(|app| {
            let handle = app.handle().clone();
            if cfg!(target_os = "macos") {
                app.set_menu(build_menu(&handle)?)?;
                app.on_menu_event(|app, event| {
                    if event.id() == "check-updates" {
                        check_for_update(app.clone(), true);
                    }
                });
            }
            WebviewWindowBuilder::new(app, MAIN, WebviewUrl::App("index.html".into()))
                .title("Clip Studio")
                .inner_size(1200.0, 820.0)
                .min_inner_size(380.0, 560.0)
                .center()
                .build()?;
            thread::spawn(move || {
                match start(&handle) {
                    Ok(()) => {
                        let h = handle.clone();
                        thread::spawn(move || supervise(h));
                    }
                    Err(e) => {
                        shell_log(&handle, &format!("start failed: {e}"));
                        show_splash_error(&handle, &e)
                    }
                }
                if !cfg!(debug_assertions) {
                    thread::sleep(Duration::from_secs(5));
                    loop {
                        check_for_update(handle.clone(), false);
                        thread::sleep(UPDATE_EVERY);
                    }
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Clip Studio");

    app.run(|app, event| match event {
        RunEvent::WindowEvent { label, event: WindowEvent::CloseRequested { api, .. }, .. } if label == MAIN => {
            if let Some(win) = app.get_webview_window(MAIN) {
                api.prevent_close();
                confirm_close(app.clone(), win);
            }
        }
        RunEvent::Exit => {
            app.state::<Server>().quitting.store(true, Ordering::SeqCst);
            stop_server(app);
        }
        _ => {}
    });
}
