//! Token Counter desktop shell.
//!
//! Same contract as CodeBurn Desktop: the window is only a view. All parsing and pricing happen in the
//! bundled core CLI (`core/scripts/tokencounter.py`), which this process spawns with a fixed argv
//! (no shell, no user-controlled arguments) and whose JSON it hands to the renderer over IPC.
//! No HTTP server, no open port, no background service. The only network access is a bare TCP connect to the provider
//! (nothing sent), made while a conversation cut off by a lost connection waits to be continued (`resume.rs`).
//!
//! Menu bar: a tray icon whose popover lists the latest conversations with their live state (`live.rs`
//! reads only the tail of recently changed logs). Closing the main window keeps the app in the menu bar.

mod live;
mod notices;
mod reopen;
#[cfg(target_os = "macos")]
mod panel;
mod search;
mod resume;

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::image::Image;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
#[cfg(not(target_os = "macos"))]
use tauri::window::{Effect, EffectState, EffectsBuilder};
use tauri::{AppHandle, Emitter, LogicalPosition, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const TIMEOUT: Duration = Duration::from_secs(180);
const MAX_OUTPUT: usize = 256 * 1024 * 1024;

/// One core run at a time; a second click while the first is running waits for it.
struct CoreLock(Mutex<()>);

#[derive(Debug, serde::Serialize)]
struct CoreError {
    kind: &'static str,
    message: String,
}

fn err(kind: &'static str, message: impl Into<String>) -> CoreError {
    CoreError { kind, message: message.into() }
}

/// Python interpreters to try, in order. GUI apps on macOS start with a minimal PATH, so common
/// install locations are listed explicitly. `TOKEN_COUNTER_PYTHON` overrides everything.
fn python_candidates() -> Vec<(PathBuf, Vec<&'static str>)> {
    let mut out: Vec<(PathBuf, Vec<&'static str>)> = Vec::new();
    if let Ok(p) = std::env::var("TOKEN_COUNTER_PYTHON") {
        if !p.is_empty() {
            out.push((PathBuf::from(p), vec![]));
        }
    }
    if cfg!(windows) {
        out.push((PathBuf::from("py"), vec!["-3"]));
        out.push((PathBuf::from("python"), vec![]));
        out.push((PathBuf::from("python3"), vec![]));
    } else {
        for p in [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/usr/bin/python3",
        ] {
            if Path::new(p).is_file() {
                out.push((PathBuf::from(p), vec![]));
            }
        }
        out.push((PathBuf::from("python3"), vec![]));
    }
    out
}

/// Bundled core script, or the repo copy when running `tauri dev`.
fn core_script(app: &tauri::AppHandle) -> Option<PathBuf> {
    if let Ok(dir) = app.path().resource_dir() {
        let p = dir.join("core").join("scripts").join("tokencounter.py");
        if p.is_file() {
            return Some(p);
        }
    }
    let dev = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/tokencounter.py");
    if cfg!(debug_assertions) && dev.is_file() {
        return Some(dev);
    }
    None
}

fn run_core(script: &Path, force: bool) -> Result<String, CoreError> {
    let mut last_err = String::from("no Python 3 interpreter found");
    for (python, pre) in python_candidates() {
        let mut cmd = Command::new(&python);
        cmd.args(&pre).arg("-I").arg(script).arg("snapshot");
        if force {
            cmd.arg("--no-cache");
        }
        cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                last_err = format!("{}: {}", python.display(), e);
                continue;
            }
        };
        // Drain stdout on a thread so a large snapshot cannot block the pipe.
        let mut stdout = child.stdout.take().expect("piped stdout");
        let reader = std::thread::spawn(move || {
            let mut buf = Vec::new();
            let _ = stdout.by_ref().take(MAX_OUTPUT as u64 + 1).read_to_end(&mut buf);
            buf
        });
        let mut stderr = child.stderr.take().expect("piped stderr");
        let err_reader = std::thread::spawn(move || {
            let mut buf = Vec::new();
            let _ = stderr.by_ref().take(64 * 1024).read_to_end(&mut buf);
            buf
        });
        let started = Instant::now();
        let status = loop {
            match child.try_wait() {
                Ok(Some(s)) => break s,
                Ok(None) if started.elapsed() > TIMEOUT => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(err("timeout", "core did not finish in 180 s"));
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(40)),
                Err(e) => return Err(err("spawn", e.to_string())),
            }
        };
        let out = reader.join().unwrap_or_default();
        let errb = err_reader.join().unwrap_or_default();
        if !status.success() {
            let msg = String::from_utf8_lossy(&errb).trim().to_string();
            // Exit code 9009 / "not found" style launchers: try the next interpreter.
            if out.is_empty() && msg.is_empty() {
                last_err = format!("{} exited with {}", python.display(), status);
                continue;
            }
            return Err(err("core", if msg.is_empty() { status.to_string() } else { msg }));
        }
        if out.len() > MAX_OUTPUT {
            return Err(err("too_large", "core output exceeded limit"));
        }
        return String::from_utf8(out).map_err(|_| err("bad_output", "core output is not UTF-8"));
    }
    Err(err("python_missing", last_err))
}

#[tauri::command]
async fn snapshot(app: tauri::AppHandle, force: bool) -> Result<String, CoreError> {
    let script = core_script(&app).ok_or_else(|| err("core_missing", "bundled core not found"))?;
    let handle = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let lock = handle.state::<CoreLock>();
        let _guard = lock.0.lock().unwrap_or_else(|p| p.into_inner());
        run_core(&script, force)
    })
    .await
    .map_err(|e| err("join", e.to_string()))?
}

/// Words the user typed, looked up in the conversation records (`search.rs`; read only).
#[tauri::command]
async fn search_chats(query: String) -> Result<search::Found, CoreError> {
    tauri::async_runtime::spawn_blocking(move || search::search(&query)).await.map_err(|e| err("join", e.to_string()))
}

struct LiveState(Mutex<live::Live>);
/// Auto-resume of conversations stopped on the usage limit (settings, approvals and jobs in the app data folder).
struct ResumeState(resume::Shared);
/// When the popover last hid itself on blur: a tray click right after that must not reopen it.
struct PopoverHidden(Mutex<Option<Instant>>);
/// The popover is on screen (set when shown, cleared when hidden); read by the outside-click monitor.
static POPOVER_OPEN: AtomicBool = AtomicBool::new(false);

/// Hides the menu-bar popover; `blurred` = it lost to a click elsewhere (a tray click right after must not reopen it).
fn hide_popover(app: &AppHandle, blurred: bool) {
    POPOVER_OPEN.store(false, Ordering::SeqCst);
    if let Some(w) = app.get_webview_window("tray") {
        let _ = w.hide();
    }
    if blurred {
        *app.state::<PopoverHidden>().0.lock().unwrap_or_else(|p| p.into_inner()) = Some(Instant::now());
    }
}

/// macOS: a popover that never became the key window (the app was not active when the tray icon was clicked) gets no
/// blur event, so it stayed open. A global monitor sees clicks delivered to other apps and closes it.
#[cfg(target_os = "macos")]
fn close_popover_on_outside_clicks(app: &AppHandle) {
    use objc2_app_kit::{NSEvent, NSEventMask};
    let app = app.clone();
    let block = block2::RcBlock::new(move |_e: std::ptr::NonNull<NSEvent>| {
        if POPOVER_OPEN.load(Ordering::SeqCst) {
            let app = app.clone();
            // leave the AppKit callback before touching the window
            std::thread::spawn(move || hide_popover(&app, true));
        }
    });
    let mask = NSEventMask::LeftMouseDown | NSEventMask::RightMouseDown | NSEventMask::OtherMouseDown;
    // kept for the app's lifetime
    std::mem::forget(NSEvent::addGlobalMonitorForEventsMatchingMask_handler(mask, &block));
}

const TRAY_TEMPLATE: &[u8] = include_bytes!("../icons/tray-template.png");
/// One needle sweep, left to right (tools/tray-frames.py); played back and forth while an agent works.
const TRAY_RUN: [&[u8]; 12] = [
    include_bytes!("../icons/tray/tray-run-00.png"),
    include_bytes!("../icons/tray/tray-run-01.png"),
    include_bytes!("../icons/tray/tray-run-02.png"),
    include_bytes!("../icons/tray/tray-run-03.png"),
    include_bytes!("../icons/tray/tray-run-04.png"),
    include_bytes!("../icons/tray/tray-run-05.png"),
    include_bytes!("../icons/tray/tray-run-06.png"),
    include_bytes!("../icons/tray/tray-run-07.png"),
    include_bytes!("../icons/tray/tray-run-08.png"),
    include_bytes!("../icons/tray/tray-run-09.png"),
    include_bytes!("../icons/tray/tray-run-10.png"),
    include_bytes!("../icons/tray/tray-run-11.png"),
];
/// Same sweep in orange: an agent is waiting for the user's answer.
const TRAY_WAIT: [&[u8]; 12] = [
    include_bytes!("../icons/tray/tray-wait-00.png"),
    include_bytes!("../icons/tray/tray-wait-01.png"),
    include_bytes!("../icons/tray/tray-wait-02.png"),
    include_bytes!("../icons/tray/tray-wait-03.png"),
    include_bytes!("../icons/tray/tray-wait-04.png"),
    include_bytes!("../icons/tray/tray-wait-05.png"),
    include_bytes!("../icons/tray/tray-wait-06.png"),
    include_bytes!("../icons/tray/tray-wait-07.png"),
    include_bytes!("../icons/tray/tray-wait-08.png"),
    include_bytes!("../icons/tray/tray-wait-09.png"),
    include_bytes!("../icons/tray/tray-wait-10.png"),
    include_bytes!("../icons/tray/tray-wait-11.png"),
];
// 2 fps over every other frame (same ~5 s sweep): each frame makes AppKit redraw the status item on every menu bar and
// WindowServer recomposite. Measured while an agent runs: 11 fps ≈ 12–13 % CPU, 4 fps ≈ 6.4 %.
const FRAME: Duration = Duration::from_millis(500);
/// What the tray icon shows, set by `watch_live` and played by `animate_tray`.
static TRAY_MODE: AtomicU8 = AtomicU8::new(MODE_IDLE);
const MODE_IDLE: u8 = 0;
const MODE_RUNNING: u8 = 1;
const MODE_WAITING: u8 = 2;
const LIVE_LIMIT: usize = 14;

#[tauri::command]
fn live_sessions(state: tauri::State<LiveState>, resumer: tauri::State<ResumeState>) -> Vec<live::LiveSession> {
    let mut l = state.0.lock().unwrap_or_else(|p| p.into_inner());
    let mut list = l.scan(LIVE_LIMIT);
    annotate(&mut list, &l.limited(), &resumer.0);
    list
}

/// Puts each limited conversation's auto-resume state on it, for the renderer.
fn annotate(list: &mut [live::LiveSession], targets: &[live::LimitTarget], resumer: &resume::Shared) {
    let r = resumer.lock().unwrap_or_else(|p| p.into_inner());
    for s in list.iter_mut() {
        s.auto_resume = r.auto_resumes(s.tool, &s.id);
        s.resume = targets.iter().find(|t| t.tool == s.tool && t.id == s.id).map(|t| r.view(t));
    }
}

#[tauri::command]
fn resume_settings(resumer: tauri::State<ResumeState>) -> resume::Settings {
    resumer.0.lock().unwrap_or_else(|p| p.into_inner()).settings()
}

#[tauri::command]
fn set_resume_settings(resumer: tauri::State<ResumeState>, mode: String, threshold: u8) -> bool {
    resumer.0.lock().unwrap_or_else(|p| p.into_inner()).set_settings(&mode, threshold)
}

/// kind: "waiting" / "done" (notifications: a conversation asks something / its turn ended) or "reopen" (the Claude app).
#[tauri::command]
fn set_switch(resumer: tauri::State<ResumeState>, kind: String, on: bool) -> bool {
    resumer.0.lock().unwrap_or_else(|p| p.into_inner()).set_switch(&kind, on)
}

/// approve: true = resume when the limit resets, false = don't, null = forget the answer.
#[tauri::command]
fn set_resume_approval(resumer: tauri::State<ResumeState>, tool: String, id: String, approve: Option<bool>) -> bool {
    resumer.0.lock().unwrap_or_else(|p| p.into_inner()).set_approval(&tool, &id, approve)
}

/// "Resume now": only a conversation the scan itself found stopped on the limit (never an id from the renderer alone).
#[tauri::command]
fn resume_now(state: tauri::State<LiveState>, resumer: tauri::State<ResumeState>, tool: String, id: String) -> bool {
    let target = state.0.lock().unwrap_or_else(|p| p.into_inner()).limited().into_iter().find(|t| t.tool == tool && t.id == id);
    match target {
        Some(t) => { resume::resume_now(&resumer.0, t); true }
        None => false,
    }
}

/// Calls off (cancel: true) or back on the planned resume of a conversation stopped on the limit; found like above.
#[tauri::command]
fn cancel_resume(state: tauri::State<LiveState>, resumer: tauri::State<ResumeState>, tool: String, id: String, cancel: bool) -> bool {
    let target = state.0.lock().unwrap_or_else(|p| p.into_inner()).limited().into_iter().find(|t| t.tool == tool && t.id == id);
    target.map_or(false, |t| resumer.0.lock().unwrap_or_else(|p| p.into_inner()).set_cancelled(&t, cancel))
}

/// When a notification was last clicked (ms).
static NOTIFIED_MS: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(0);

/// A clicked notification: the conversation opens in its own app (Claude desktop, Codex), else in Token Counter.
fn open_from_notification(app: &AppHandle, chat: Option<(String, String)>) {
    NOTIFIED_MS.store(resume::now_ms(), Ordering::SeqCst);
    let app = app.clone();
    std::thread::spawn(move || {
        let url = chat.as_ref()
            .and_then(|(tool, id)| app.state::<LiveState>().0.lock().unwrap_or_else(|p| p.into_inner()).open_url(tool, id));
        if url.is_some_and(|u| live::open_in_os(&u)) {
            return;
        }
        let main = app.clone();
        let _ = app.run_on_main_thread(move || {
            show_main(&main);
            if let Some((_, id)) = chat {
                let _ = main.emit_to("main", "tc:focus-session", id);
            }
        });
    });
}

/// Brings the main window forward; with a session id, the main view opens that conversation.
#[tauri::command]
fn open_main(app: AppHandle, session: Option<String>) {
    hide_popover(&app, false);
    show_main(&app);
    if let Some(id) = session {
        let _ = app.emit_to("main", "tc:focus-session", id);
    }
}

/// Opens the conversation in the app it belongs to (Claude desktop, Codex). Returns false when it has no
/// app link (e.g. a terminal Claude Code session); the popover then opens it in Token Counter instead.
#[tauri::command]
fn open_session(app: AppHandle, state: tauri::State<LiveState>, tool: String, id: String) -> bool {
    let url = state.0.lock().unwrap_or_else(|p| p.into_inner()).open_url(&tool, &id);
    let ok = url.map(|u| live::open_in_os(&u)).unwrap_or(false);
    if ok {
        hide_popover(&app, false);
    }
    ok
}

#[tauri::command]
fn quit(app: AppHandle) {
    app.exit(0);
}

fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn toggle_popover(app: &AppHandle, rect: tauri::Rect) {
    let Some(w) = app.get_webview_window("tray") else { return };
    if w.is_visible().unwrap_or(false) {
        hide_popover(app, false);
        return;
    }
    let hidden = app.state::<PopoverHidden>();
    if let Some(t) = *hidden.0.lock().unwrap_or_else(|p| p.into_inner()) {
        if t.elapsed() < Duration::from_millis(300) {
            return; // the click that blurred (and hid) the popover
        }
    }
    let scale = w.scale_factor().unwrap_or(1.0);
    let pos = rect.position.to_physical::<f64>(scale);
    let size = rect.size.to_physical::<f64>(scale);
    let monitors: Vec<Screen> = app.available_monitors().unwrap_or_default().iter().map(|m| Screen {
        x: m.position().x as f64, y: m.position().y as f64, w: m.size().width as f64, h: m.size().height as f64,
        scale: m.scale_factor(),
    }).collect();
    let win = w.inner_size().map(|s| (s.width as f64 / scale, s.height as f64 / scale)).unwrap_or((380.0, 680.0));
    let (x, y, arrow) = popover_origin((pos.x, pos.y, size.width, size.height), &monitors, win);
    POPOVER_OPEN.store(true, Ordering::SeqCst);
    let _ = w.emit("tc:popover-shown", arrow);
    #[cfg(target_os = "macos")]
    {
        // tray events arrive on the main thread; AppKit places the window here so that it can animate from there
        if let Ok(ptr) = w.ns_window() {
            // SAFETY: the pointer is this live window's NSWindow
            let window = unsafe { &*ptr.cast::<objc2_app_kit::NSWindow>() };
            let end = panel::prepare(window, x, y, arrow);
            let _ = w.show();
            let _ = w.set_focus();
            if let Some(end) = end {
                panel::reveal(window, end);
            }
            return;
        }
    }
    let _ = w.set_position(LogicalPosition::new(x, y));
    let _ = w.show();
    let _ = w.set_focus();
}

/// A display in physical pixels with its scale factor (macOS points × scale).
#[derive(Clone, Copy, Debug)]
struct Screen {
    x: f64,
    y: f64,
    w: f64,
    h: f64,
    scale: f64,
}

/// Where the popover goes, in logical (point) coordinates: centred under the tray icon on the display that holds the
/// icon (below the menu bar; above a bottom taskbar on Windows), kept 8 pt inside that display.
/// The display is picked here, not by `monitor_from_point`: a second display above or left of the main one has
/// negative coordinates, the lookup missed it, and the popover was clamped to the main display's edge (it opened to the
/// left of the icon). Each display converts with its own scale, so mixed-DPI setups line up too.
fn popover_origin(icon: (f64, f64, f64, f64), screens: &[Screen], win: (f64, f64)) -> (f64, f64, Option<f64>) {
    let pick = |s: &Screen| {
        let (cx, cy) = ((icon.0 + icon.2 / 2.0) / s.scale, (icon.1 + icon.3 / 2.0) / s.scale);
        let (sx, sy, sw, sh) = (s.x / s.scale, s.y / s.scale, s.w / s.scale, s.h / s.scale);
        let dx = if cx < sx { sx - cx } else if cx > sx + sw { cx - sx - sw } else { 0.0 };
        let dy = if cy < sy { sy - cy } else if cy > sy + sh { cy - sy - sh } else { 0.0 };
        dx * dx + dy * dy
    };
    let s = screens.iter().copied().min_by(|a, b| pick(a).total_cmp(&pick(b)))
        .unwrap_or(Screen { x: 0.0, y: 0.0, w: 4096.0, h: 4096.0, scale: 1.0 });
    let (ix, iy, iw, ih) = (icon.0 / s.scale, icon.1 / s.scale, icon.2 / s.scale, icon.3 / s.scale);
    let (sx, sy, sw, sh) = (s.x / s.scale, s.y / s.scale, s.w / s.scale, s.h / s.scale);
    let x = (ix + iw / 2.0 - win.0 / 2.0).min(sx + sw - win.0 - 8.0).max(sx + 8.0);
    // under the menu bar the window starts at the icon: its top 8 pt hold the arrow pointing back at it
    let top = iy < sy + sh / 2.0;
    let y = if top { iy + ih } else { iy - win.1 - 6.0 };
    (x, y, top.then(|| ix + iw / 2.0 - x))
}

fn tray_tooltip(running: usize, waiting: usize) -> String {
    let tr = std::env::var("LANG").map(|l| l.starts_with("tr")).unwrap_or(true);
    match (running, waiting, tr) {
        (0, 0, _) => "Token Counter".into(),
        (r, w, true) => format!("Token Counter · {} çalışıyor · {} cevap bekliyor", r, w),
        (r, w, false) => format!("Token Counter · {} running · {} waiting for you", r, w),
    }
}

/// Keeps the tray icon in step with the logs: the needle sweeps while an agent runs, in orange while one waits.
fn watch_live(app: AppHandle) {
    std::thread::spawn(move || {
        let mut last: Option<(usize, usize)> = None;
        let mut last_list = String::new();
        let mut notices = notices::Notices::default();
        let mut claude = reopen::Watch::default();
        loop {
            let live_state = app.state::<LiveState>();
            let (mut list, targets) = {
                let mut l = live_state.0.lock().unwrap_or_else(|p| p.into_inner());
                let list = l.scan(LIVE_LIMIT);
                (list, l.limited())
            };
            // stopped on the usage limit: announce, and resume when the limit resets (mode / approval permitting)
            let resumer = app.state::<ResumeState>().0.clone();
            resume::tick(&resumer, targets.clone());
            annotate(&mut list, &targets, &resumer);
            tell(&notices.step(&list, resume::now_ms()), &resumer);
            let reopen_claude = resumer.lock().unwrap_or_else(|p| p.into_inner()).settings().reopen_claude;
            reopen::tick(&mut claude, reopen_claude);
            let waiting = list.iter().filter(|s| s.state == live::State::Waiting).count();
            let running = list.iter().filter(|s| s.state == live::State::Running).count();
            TRAY_MODE.store(tray_mode(running, waiting), Ordering::Relaxed);
            if last != Some((running, waiting)) {
                if let Some(tray) = app.tray_by_id("tc") {
                    let _ = tray.set_tooltip(Some(tray_tooltip(running, waiting)));
                }
                last = Some((running, waiting));
            }
            // only when something changed: an unchanged list would still make the (often hidden) popover re-render
            let json = serde_json::to_string(&list).unwrap_or_default();
            if json != last_list {
                let _ = app.emit_to("tray", "tc:live", &list);
                let _ = app.emit_to("main", "tc:live", &list);
                last_list = json;
            }
            std::thread::sleep(Duration::from_secs(3));
        }
    });
}

/// "Waiting for your answer" / "finished" notifications, as far as they are switched on.
fn tell(news: &[notices::News], resumer: &resume::Shared) {
    if news.is_empty() {
        return;
    }
    let st = resumer.lock().unwrap_or_else(|p| p.into_inner()).settings();
    for (kind, tool, id, title) in news {
        let chat = Some((*tool, id.as_str()));
        let tool = match *tool { "claude" => "Claude", "codex" => "Codex", _ => "Antigravity" };
        match kind {
            notices::Kind::Waiting if st.notify_waiting => resume::notify(&format!("{tool} cevabını bekliyor"), title, chat),
            notices::Kind::Done if st.notify_done => resume::notify(&format!("{tool} bitirdi"), title, chat),
            _ => {}
        }
    }
}

fn tray_mode(running: usize, waiting: usize) -> u8 {
    if waiting > 0 {
        MODE_WAITING
    } else if running > 0 {
        MODE_RUNNING
    } else {
        MODE_IDLE
    }
}

/// Frame `step` of a back-and-forth sweep over `n` frames: 0, 1, …, n-1, n-2, …, 1, 0, 1, …
fn sweep_index(step: usize, n: usize) -> usize {
    if n < 2 {
        return 0;
    }
    let k = step % (2 * (n - 1));
    if k < n { k } else { 2 * (n - 1) - k }
}

/// Plays the tray icon: the resting gauge when idle (set once), otherwise 2 frames a second.
fn animate_tray(app: AppHandle) {
    std::thread::spawn(move || {
        let load = |set: &[&[u8]]| set.iter().step_by(2).filter_map(|b| Image::from_bytes(b).ok()).collect::<Vec<_>>();
        let (run, wait) = (load(&TRAY_RUN), load(&TRAY_WAIT));
        let rest = Image::from_bytes(TRAY_TEMPLATE).ok();
        let (mut shown, mut step) = (MODE_IDLE, 0usize);
        loop {
            let mode = TRAY_MODE.load(Ordering::Relaxed);
            if let Some(tray) = app.tray_by_id("tc") {
                let frames = if mode == MODE_WAITING { &wait } else { &run };
                if mode == MODE_IDLE || frames.is_empty() {
                    if shown != MODE_IDLE {
                        let _ = tray.set_icon_with_as_template(rest.clone(), true);
                    }
                    step = 0;
                } else {
                    let img = frames[sweep_index(step, frames.len())].clone();
                    // template frames follow the menu bar's light/dark tint; the orange ones keep their colour
                    let _ = tray.set_icon_with_as_template(Some(img), mode == MODE_RUNNING);
                    step = step.wrapping_add(1);
                }
                shown = mode;
            }
            std::thread::sleep(if mode == MODE_IDLE { Duration::from_millis(300) } else { FRAME });
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .manage(CoreLock(Mutex::new(())))
        .manage(LiveState(Mutex::new(live::Live::default())))
        .manage(PopoverHidden(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![snapshot, search_chats, live_sessions, open_main, open_session, quit, resume_settings,
            set_resume_settings, set_resume_approval, set_switch, resume_now, cancel_resume])
        .setup(|app| {
            let tray = WebviewWindowBuilder::new(app, "tray", WebviewUrl::App("index.html".into()))
                .title("Token Counter")
                .inner_size(380.0, 680.0)
                .resizable(false)
                .decorations(false)
                .always_on_top(true)
                .skip_taskbar(true)
                .transparent(true)
                .shadow(true)
                .visible(false)
                .focused(false);
            // macOS has its own material, cut to the panel and arrow (`panel.rs`).
            #[cfg(not(target_os = "macos"))]
            let tray = tray.effects(EffectsBuilder::new().effects(vec![Effect::Acrylic]).state(EffectState::Active).radius(16.0).build());
            tray.build()?;
            let open = MenuItem::with_id(app, "open", "Token Counter", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit / Çık", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit_item])?;
            TrayIconBuilder::with_id("tc")
                .icon(Image::from_bytes(TRAY_TEMPLATE)?)
                .icon_as_template(true)
                .tooltip("Token Counter")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, e| match e.id().as_ref() {
                    "open" => show_main(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, e| {
                    if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, rect, .. } = e {
                        toggle_popover(tray.app_handle(), rect);
                    }
                })
                .build(app)?;
            #[cfg(target_os = "macos")]
            close_popover_on_outside_clicks(app.handle());
            let file = app.path().app_data_dir().map(|d| d.join("auto-resume.json"))
                .unwrap_or_else(|_| std::env::temp_dir().join("token-counter-auto-resume.json"));
            app.manage(ResumeState(std::sync::Arc::new(Mutex::new(resume::Resumer::load(file)))));
            let handle = app.handle().clone();
            resume::init_notifications(move |chat| open_from_notification(&handle, chat));
            watch_live(app.handle().clone());
            animate_tray(app.handle().clone());
            Ok(())
        })
        .on_window_event(|window, event| match event {
            // Closing the main window keeps Token Counter in the menu bar (quit from the tray menu or ⌘Q).
            WindowEvent::CloseRequested { api, .. } if window.label() == "main" => {
                api.prevent_close();
                let _ = window.hide();
            }
            WindowEvent::Focused(false) if window.label() == "tray" => hide_popover(window.app_handle(), true),
            _ => {}
        })
        .build(tauri::generate_context!())
        .expect("error while building Token Counter");
    app.run(|app, event| {
        #[cfg(target_os = "macos")]
        if let RunEvent::Reopen { .. } = event {
            // a click on a notification also "reopens" the app: give it a moment to say it was that
            let app = app.clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(600));
                if resume::now_ms() - NOTIFIED_MS.load(Ordering::SeqCst) > 3000 {
                    let main = app.clone();
                    let _ = app.run_on_main_thread(move || show_main(&main));
                }
            });
        }
        let _ = (app, &event);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_runs_version_free_snapshot_contract() {
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/tokencounter.py");
        assert!(script.is_file());
        assert!(!python_candidates().is_empty());
    }

    #[test]
    fn popover_opens_under_the_icon_on_every_display() {
        // this Mac: built-in 1800×1169 pt at the origin, a 3200×1800 pt display above it reaching 553 pt to the left;
        // both 2× (physical = points × 2, top-left origin, y grows down)
        let main = Screen { x: 0.0, y: 0.0, w: 3600.0, h: 2338.0, scale: 2.0 };
        let ext = Screen { x: -1106.0, y: -3600.0, w: 6400.0, h: 3600.0, scale: 2.0 };
        let screens = [main, ext];
        let win = (380.0, 680.0);
        // icon near the right of the external menu bar (x 2400 pt, y -1800 pt, 20×24 pt)
        let (x, y, _) = popover_origin((4800.0, -3600.0, 40.0, 48.0), &screens, win);
        assert_eq!((x, y), (2410.0 - 190.0, -1800.0 + 24.0));
        // the same icon on the built-in display
        let (x, y, _) = popover_origin((3000.0, 0.0, 40.0, 48.0), &screens, win);
        assert_eq!((x, y), (1510.0 - 190.0, 24.0));
        // icon at the far right edge: kept 8 pt inside the display it is on
        let (x, _, arrow) = popover_origin((5280.0, -3600.0, 40.0, 48.0), &screens, win);
        assert_eq!(x, -553.0 + 3200.0 - 380.0 - 8.0);
        assert_eq!(arrow, Some(2650.0 - x)); // the arrow still points at the icon when the window is pushed in
        // mixed DPI: a 1× display to the right of the 2× one
        let one = Screen { x: 3600.0, y: 0.0, w: 2560.0, h: 1440.0, scale: 1.0 };
        let (x, y, _) = popover_origin((4600.0, 0.0, 20.0, 24.0), &[main, one], win);
        assert_eq!((x, y), (4610.0 - 190.0, 24.0));
        // Windows taskbar at the bottom: above the icon
        let win1 = Screen { x: 0.0, y: 0.0, w: 1920.0, h: 1080.0, scale: 1.0 };
        let (_, y, arrow) = popover_origin((1700.0, 1040.0, 24.0, 40.0), &[win1], win);
        assert_eq!(y, 1040.0 - 680.0 - 6.0);
        assert_eq!(arrow, None);
    }

    #[test]
    fn tray_sweep_goes_back_and_forth() {
        let seq: Vec<usize> = (0..8).map(|s| sweep_index(s, 4)).collect();
        assert_eq!(seq, vec![0, 1, 2, 3, 2, 1, 0, 1]);
        assert_eq!(sweep_index(5, 1), 0);
        assert_eq!(tray_mode(2, 1), MODE_WAITING);
        assert_eq!(tray_mode(1, 0), MODE_RUNNING);
        assert_eq!(tray_mode(0, 0), MODE_IDLE);
        assert_eq!(TRAY_RUN.len(), TRAY_WAIT.len());
    }

    #[test]
    fn spawns_core_and_gets_snapshot_json() {
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/tokencounter.py");
        let cache = std::env::temp_dir().join(format!("tc-test-cache-{}.json", std::process::id()));
        std::env::set_var("TOKEN_COUNTER_CACHE", &cache);
        let out = run_core(&script, false).expect("core should run");
        let _ = std::fs::remove_file(&cache);
        let v: serde_json::Value = serde_json::from_str(&out).expect("valid JSON");
        assert_eq!(v["schema"], "token-counter/snapshot@2");
        assert!(v["sessions"].is_array());
    }

    #[test]
    fn missing_script_is_an_error_not_a_panic() {
        let r = run_core(Path::new("/nonexistent/tokencounter.py"), false);
        assert!(r.is_err());
    }
}
