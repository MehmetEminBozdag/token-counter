//! Auto-resume: a Claude / Codex conversation that stopped on the usage limit is continued once the limit resets.
//!
//! Modes (Settings): "ask" = asked per conversation when it stops (only approved ones resume), "low" = asked ahead
//! while the 5-hour limit runs low (the renderer asks; approvals land here), "always" = every stopped conversation
//! resumes. Safety: one message per limit hit; right before sending, the log is read again and nothing may have been
//! said after the hit (the Claude desktop app sends its own "it has reset now" — then we stay out); the conversation
//! keeps its own permission mode / sandbox, never more; fixed argv, no shell; runs only while Token Counter runs.
use crate::live::{self, LimitTarget};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

/// Sent into the conversation; says who sent it so the agent (and the user reading back) knows.
const MESSAGE: &str = "Kullanım limiti yenilendi; kaldığın yerden devam et. (otomatik devam)";
/// After the reset: a little slack for the provider's clock, more for the Claude desktop app, which continues its own
/// conversations after a reset (then the log shows its message and we send nothing).
const GRACE_MS: i64 = 90_000;
const DESKTOP_GRACE_MS: i64 = 6 * 60_000;
/// Still limited when resumed (reset time unknown or early): try again later, a few times.
const RETRY_MS: i64 = 10 * 60_000;
const MAX_TRIES: u32 = 6;
/// Reset time unknown: try this long after the hit (5-hour window), then retry.
const UNKNOWN_RESET_MS: i64 = 5 * 3600_000;
const MODES: [&str; 3] = ["ask", "low", "always"];
const CLAUDE_PERMS: [&str; 5] = ["default", "acceptEdits", "plan", "bypassPermissions", "auto"];
const CODEX_SANDBOX: [&str; 3] = ["read-only", "workspace-write", "danger-full-access"];

#[derive(Serialize, Deserialize, Clone, Debug)]
#[serde(rename_all = "camelCase")]
pub struct Settings {
    pub mode: String,
    /// "low" mode: ask when the 5-hour window is at least this full (%)
    pub threshold: u8,
    /// "tool:id" → true (resume when the limit resets) / false (don't)
    #[serde(default)]
    pub approvals: HashMap<String, bool>,
}

impl Default for Settings {
    fn default() -> Self {
        Settings { mode: "ask".into(), threshold: 80, approvals: HashMap::new() }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Job {
    /// waiting (for the reset / approval) · running · done · retry · skipped (continued by itself / by you) · auth
    /// (the CLI is not signed in) · failed
    pub status: String,
    pub detail: Option<String>,
    pub tries: u32,
    pub next_ms: Option<i64>,
    pub updated_ms: i64,
}

/// What the renderer shows on a limited conversation.
#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct ResumeView {
    pub mode: String,
    /// this conversation's answer: Some(true) resume, Some(false) don't, None not asked yet
    pub approved: Option<bool>,
    /// when it will be sent (ms), if it will
    pub due_ms: Option<i64>,
    pub status: String,
    pub detail: Option<String>,
}

#[derive(Serialize, Deserialize, Default)]
struct Stored {
    #[serde(default)]
    settings: Settings,
    /// "tool:id:hitMs" → job (one per limit hit)
    #[serde(default)]
    jobs: HashMap<String, Job>,
}

pub struct Resumer {
    file: PathBuf,
    stored: Stored,
    /// limit hits already announced (a notification per hit)
    notified: std::collections::HashSet<String>,
}

pub type Shared = Arc<Mutex<Resumer>>;

fn now_ms() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
}

fn conv_key(tool: &str, id: &str) -> String {
    format!("{tool}:{id}")
}

fn hit_key(t: &LimitTarget) -> String {
    format!("{}:{}:{}", t.tool, t.id, t.limit.at_ms)
}

impl Resumer {
    pub fn load(file: PathBuf) -> Self {
        let stored: Stored = std::fs::read(&file).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or_default();
        // hits already handled before a restart are not announced again
        let notified = stored.jobs.keys().cloned().collect();
        Resumer { file, stored, notified }
    }

    fn save(&self) {
        if let Some(dir) = self.file.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let tmp = self.file.with_extension("json.tmp");
        if let Ok(b) = serde_json::to_vec_pretty(&self.stored) {
            if std::fs::write(&tmp, b).is_ok() {
                let _ = std::fs::rename(&tmp, &self.file);
            }
        }
    }

    pub fn settings(&self) -> Settings {
        self.stored.settings.clone()
    }

    pub fn set_settings(&mut self, mode: &str, threshold: u8) -> bool {
        if !MODES.contains(&mode) || !(10..=100).contains(&threshold) {
            return false;
        }
        self.stored.settings.mode = mode.into();
        self.stored.settings.threshold = threshold;
        self.save();
        true
    }

    pub fn set_approval(&mut self, tool: &str, id: &str, approve: Option<bool>) -> bool {
        if !matches!(tool, "claude" | "codex") || !live::safe_id(id) {
            return false;
        }
        match approve {
            Some(a) => { self.stored.settings.approvals.insert(conv_key(tool, id), a); }
            None => { self.stored.settings.approvals.remove(&conv_key(tool, id)); }
        }
        self.save();
        true
    }

    fn approved(&self, tool: &str, id: &str) -> Option<bool> {
        self.stored.settings.approvals.get(&conv_key(tool, id)).copied()
    }

    fn due(t: &LimitTarget) -> i64 {
        let reset = t.limit.resets_ms.unwrap_or(t.limit.at_ms + UNKNOWN_RESET_MS);
        reset + if t.desktop { DESKTOP_GRACE_MS } else { GRACE_MS }
    }

    pub fn view(&self, t: &LimitTarget) -> ResumeView {
        let mode = self.stored.settings.mode.clone();
        let approved = self.approved(t.tool, &t.id);
        let will = mode == "always" || approved == Some(true);
        let job = self.stored.jobs.get(&hit_key(t));
        let status = job.map(|j| j.status.clone()).unwrap_or_else(|| "waiting".into());
        let due = match job {
            Some(j) if j.status == "retry" => j.next_ms,
            Some(_) => None,
            None if will => Some(Self::due(t)),
            None => None,
        };
        ResumeView { mode, approved, due_ms: due, status, detail: job.and_then(|j| j.detail.clone()) }
    }

    fn set_job(&mut self, key: &str, status: &str, detail: Option<String>, next_ms: Option<i64>, bump: bool) {
        let j = self.stored.jobs.entry(key.to_string()).or_insert(Job {
            status: String::new(), detail: None, tries: 0, next_ms: None, updated_ms: 0 });
        j.status = status.into();
        j.detail = detail;
        j.next_ms = next_ms;
        j.updated_ms = now_ms();
        if bump {
            j.tries += 1;
        }
        // keep the file small: drop finished jobs older than two weeks
        let cutoff = now_ms() - 14 * 86_400_000;
        self.stored.jobs.retain(|_, j| j.updated_ms > cutoff || matches!(j.status.as_str(), "running" | "retry"));
        self.save();
    }
}

/// Called every few seconds with the conversations now stopped on the limit: announces new hits and resumes the
/// ones whose time has come. Several stopped conversations all resume (each on its own thread).
pub fn tick(shared: &Shared, targets: Vec<LimitTarget>) {
    let now = now_ms();
    let mut fire: Vec<(LimitTarget, String)> = Vec::new();
    let mut notes: Vec<(String, String)> = Vec::new();
    {
        let mut r = shared.lock().unwrap_or_else(|p| p.into_inner());
        let mode = r.stored.settings.mode.clone();
        for t in targets {
            let key = hit_key(&t);
            let approved = r.approved(t.tool, &t.id);
            let will = mode == "always" || approved == Some(true);
            if r.notified.insert(key.clone()) && !r.stored.jobs.contains_key(&key) {
                let when = t.limit.resets_ms.map(clock).unwrap_or_else(|| "?".into());
                let tool = if t.tool == "claude" { "Claude" } else { "Codex" };
                notes.push((format!("{tool} limite takıldı"), if will {
                    format!("{} · {} sonra kaldığı yerden devam ettirilecek", t.title, when)
                } else if approved == Some(false) {
                    format!("{} · limit {} yenilenecek", t.title, when)
                } else {
                    format!("{} · {} yenilenince devam ettirmek için menüden onay ver", t.title, when)
                }));
            }
            let job = r.stored.jobs.get(&key).cloned();
            let ready = match &job {
                None => will && now >= Resumer::due(&t),
                Some(j) if j.status == "retry" => will && j.next_ms.map_or(true, |n| now >= n),
                // skipped as "continued by itself", yet the scan still shows the same stop: the re-read was wrong
                // (or the continuation was lost); try again a minute later, at most MAX_TRIES times in all
                Some(j) if j.status == "skipped" => will && j.tries < MAX_TRIES && now >= j.updated_ms + 60_000,
                _ => false,
            };
            if ready {
                r.set_job(&key, "running", None, None, true);
                fire.push((t, key));
            }
        }
    }
    for (title, body) in notes {
        notify(&title, &body);
    }
    for (t, key) in fire {
        let shared = shared.clone();
        std::thread::spawn(move || run(shared, t, key));
    }
}

/// The user's "resume now" (a button): same checks, no waiting for the computed time.
pub fn resume_now(shared: &Shared, t: LimitTarget) {
    let key = hit_key(&t);
    {
        let mut r = shared.lock().unwrap_or_else(|p| p.into_inner());
        if r.stored.jobs.get(&key).map_or(false, |j| j.status == "running") {
            return;
        }
        r.set_job(&key, "running", None, None, true);
    }
    let shared = shared.clone();
    std::thread::spawn(move || run(shared, t, key));
}

fn run(shared: Shared, t: LimitTarget, key: String) {
    let set = |status: &str, detail: Option<String>, next: Option<i64>| {
        shared.lock().unwrap_or_else(|p| p.into_inner()).set_job(&key, status, detail, next, false);
    };
    // the desktop app, the user or another resume may have continued it meanwhile: then say nothing
    if !live::still_limited(&t) {
        set("skipped", Some("sohbet kendiliğinden devam etmiş".into()), None);
        return;
    }
    // A thread of the Codex app is continued in the app, where the user sees it: a `codex exec` run would hold the
    // thread's writer lock for the whole turn and the app would show it as "open in another app".
    if t.tool == "codex" && codex_app_installed() && open_in_codex_app(&t.id) {
        queue_in_app(&set, &t);
        return;
    }
    let Some(mut cmd) = command(&t) else {
        set("failed", Some(format!("{} komutu bulunamadı", t.tool)), None);
        return;
    };
    let out = match cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() {
        Ok(child) => child,
        Err(e) => { set("failed", Some(e.to_string()), None); return; }
    };
    let (code, text) = collect(out);
    let low = text.to_lowercase();
    let tool = if t.tool == "claude" { "Claude" } else { "Codex" };
    if t.tool == "codex" && (low.contains("active writer") || low.contains("thread-store conflict")) {
        // the Codex app opened it meanwhile: hand the message to the app instead
        queue_in_app(&set, &t);
        return;
    }
    if low.contains("usage limit") || low.contains("rate_limit") || low.contains("hit your") || low.contains("session limit") {
        let tries = shared.lock().unwrap_or_else(|p| p.into_inner()).stored.jobs.get(&key).map_or(0, |j| j.tries);
        if tries >= MAX_TRIES {
            set("failed", Some("limit hâlâ dolu".into()), None);
        } else {
            set("retry", Some("limit henüz yenilenmemiş".into()), Some(now_ms() + RETRY_MS));
        }
    } else if low.contains("failed to authenticate") || low.contains("not logged in") || low.contains("please run /login")
        || low.contains("login required") {
        set("auth", Some(format!("{} CLI'de oturum açık değil", tool)), None);
        notify(&format!("{tool} devam ettirilemedi"), &format!("{} · terminalde bir kez `{}` ile giriş yap", t.title, t.tool));
    } else if code == Some(0) {
        set("done", None, None);
        notify(&format!("{tool} devam ettirildi"), &t.title);
    } else {
        let tail: String = text.lines().rev().take(3).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join(" ");
        set("failed", Some(tail.chars().take(200).collect()), None);
        notify(&format!("{tool} devam ettirilemedi"), &t.title);
    }
}

/// Waits for the run and keeps the last 64 KB of its output (a resumed turn can talk for hours).
fn collect(mut child: std::process::Child) -> (Option<i32>, String) {
    let mut err = child.stderr.take();
    let errt = std::thread::spawn(move || {
        let mut b = Vec::new();
        if let Some(e) = err.as_mut() { let _ = e.read_to_end(&mut b); }
        b
    });
    let mut out = Vec::new();
    if let Some(mut o) = child.stdout.take() {
        let mut buf = [0u8; 8192];
        while let Ok(n) = o.read(&mut buf) {
            if n == 0 { break; }
            out.extend_from_slice(&buf[..n]);
            if out.len() > 64 * 1024 { out.drain(..out.len() - 64 * 1024); }
        }
    }
    let code = child.wait().ok().and_then(|s| s.code());
    let mut e = errt.join().unwrap_or_default();
    if e.len() > 16 * 1024 { e.drain(..e.len() - 16 * 1024); }
    (code, format!("{}\n{}", String::from_utf8_lossy(&out), String::from_utf8_lossy(&e)))
}

fn home() -> PathBuf {
    std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from).unwrap_or_default()
}

/// The CLI by its usual install places (an app started from the Dock has almost no PATH).
fn find_cli(name: &str) -> Option<PathBuf> {
    let h = home();
    let mut c = Vec::new();
    if name == "codex" {
        // the Codex app's own CLI first: it matches the app's thread store and knows `queue`
        c.push(PathBuf::from("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"));
        c.push(PathBuf::from("/Applications/Codex.app/Contents/Resources/codex"));
    }
    c.extend([h.join(".local/bin").join(name), PathBuf::from("/opt/homebrew/bin").join(name),
              PathBuf::from("/usr/local/bin").join(name)]);
    if name == "claude" {
        c.push(h.join(".claude/local/claude"));
    }
    c.into_iter().find(|p| p.is_file())
}

/// Fixed argv: the conversation id (checked), our own message, and the conversation's own mode, from an allow-list.
fn command(t: &LimitTarget) -> Option<Command> {
    if !live::safe_id(&t.id) {
        return None;
    }
    let bin = find_cli(t.tool)?;
    let mut c = Command::new(bin);
    match t.tool {
        "claude" => {
            c.args(["--resume", &t.id, "-p", MESSAGE, "--output-format", "json"]);
            if let Some(pm) = t.perm.as_deref().filter(|p| CLAUDE_PERMS.contains(p)) {
                c.args(["--permission-mode", pm]);
            }
        }
        "codex" => {
            c.args(["exec", "resume", &t.id, MESSAGE, "--skip-git-repo-check", "--json"]);
            // keep the thread's own sandbox; unknown → read-only (never more than it had)
            let sb = t.perm.as_deref().filter(|p| CODEX_SANDBOX.contains(p)).unwrap_or("read-only");
            c.args(["-c", &format!("sandbox_mode=\"{sb}\"")]);
        }
        _ => return None,
    }
    prepare(c, t)
}

/// Codex app keeps a thread it has open locked ("already has an active writer"): `codex exec resume` cannot write
/// to it, so the message goes to the thread's queue, which the app itself delivers (like a follow-up typed there).
fn queue_command(t: &LimitTarget) -> Option<Command> {
    if t.tool != "codex" || !live::safe_id(&t.id) {
        return None;
    }
    let mut c = Command::new(find_cli("codex")?);
    c.args(["queue", "--thread", &t.id, "--message", MESSAGE]);
    prepare(c, t)
}

/// Puts the message on the thread's queue; the Codex app (holding the thread) sends it like a typed follow-up.
fn queue_in_app(set: &dyn Fn(&str, Option<String>, Option<i64>), t: &LimitTarget) {
    let queued = queue_command(t).and_then(|mut c| c.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().ok())
        .map(collect);
    match queued {
        Some((Some(0), out)) if out.contains("Queued message") => {
            set("done", Some("Codex uygulamasında devam ediyor".into()), None);
            notify("Codex devam ettirildi", &format!("{} · Codex uygulamasında", t.title));
        }
        other => {
            let why: String = other.map(|(_, o)| o.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("").chars().take(200).collect())
                .unwrap_or_else(|| "codex queue çalıştırılamadı".to_string());
            set("failed", Some(format!("Codex uygulamasına iletilemedi: {why}")), None);
            notify("Codex devam ettirilemedi", &t.title);
        }
    }
}

fn codex_app_installed() -> bool {
    cfg!(target_os = "macos") && ["/Applications/ChatGPT.app", "/Applications/Codex.app"].iter().any(|p| Path::new(p).is_dir())
}

/// The Codex app holds an open thread with an exclusive flock on `~/.codex/thread-writer-locks/<id>.lock` (the file
/// goes away when released). A shared try-lock only tests it; it is let go at once.
fn codex_thread_locked(id: &str) -> bool {
    file_locked(&home().join(".codex/thread-writer-locks").join(format!("{id}.lock")))
}

fn file_locked(p: &Path) -> bool {
    let Ok(f) = std::fs::File::open(p) else { return false };
    match f.try_lock_shared() {
        Ok(()) => { let _ = f.unlock(); false }
        Err(std::fs::TryLockError::WouldBlock) => true,
        Err(_) => false,
    }
}

/// Opens the thread in the Codex app in the background (`open -g`, fixed scheme, checked id) and waits until the app
/// holds it. false: the app did not take it (not signed in, an old app…); then `codex exec resume` runs instead.
fn open_in_codex_app(id: &str) -> bool {
    if !live::safe_id(id) {
        return false;
    }
    if codex_thread_locked(id) {
        return true; // already open there (or another run has it; then the queue waits for that turn)
    }
    let opened = Command::new("/usr/bin/open").args(["-g", &format!("codex://threads/{id}")])
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status().map_or(false, |s| s.success());
    if !opened {
        return false;
    }
    for _ in 0..90 {
        std::thread::sleep(std::time::Duration::from_secs(1));
        if codex_thread_locked(id) {
            std::thread::sleep(std::time::Duration::from_secs(2)); // let the app finish loading the thread
            return true;
        }
    }
    false
}

fn prepare(mut c: Command, t: &LimitTarget) -> Option<Command> {
    let dir = t.cwd.as_deref().map(Path::new).filter(|d| d.is_dir()).map(Path::to_path_buf).unwrap_or_else(home);
    c.current_dir(dir);
    // node (codex) and the CLIs' own helpers live here
    let h = home();
    let path = std::env::join_paths([h.join(".local/bin"), "/opt/homebrew/bin".into(), "/usr/local/bin".into(),
        "/usr/bin".into(), "/bin".into(), "/usr/sbin".into(), "/sbin".into()]).ok()?;
    c.env("PATH", path);
    Some(c)
}

fn clock(ms: i64) -> String {
    use chrono::{Local, TimeZone};
    // a weekly limit resets days later: with the time alone it read as today
    let today = Local::now().date_naive();
    Local.timestamp_millis_opt(ms).single()
        .map(|d| d.format(if d.date_naive() == today { "%H:%M" } else { "%d.%m %H:%M" }).to_string())
        .unwrap_or_default()
}

/// macOS notification in Token Counter's own name (clicking it brings Token Counter forward). Outside the app bundle
/// (a dev run) the framework is unavailable, so osascript stands in; title and text go in as arguments, never as script.
pub fn notify(title: &str, body: &str) {
    if !cfg!(target_os = "macos") || cfg!(test) {
        return;
    }
    #[cfg(target_os = "macos")]
    if native::notify(title, body) {
        return;
    }
    let _ = Command::new("/usr/bin/osascript")
        .args(["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
               title, body])
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
        .spawn()
        .map(|mut ch| std::thread::spawn(move || { let _ = ch.wait(); }));
}

/// Asks once for permission to show notifications (macOS shows its own prompt the first time).
pub fn init_notifications() {
    #[cfg(target_os = "macos")]
    native::authorize();
}

#[cfg(target_os = "macos")]
mod native {
    use block2::RcBlock;
    use objc2::runtime::Bool;
    use objc2_foundation::{NSBundle, NSError, NSString};
    use objc2_user_notifications::{UNAuthorizationOptions, UNMutableNotificationContent, UNNotificationRequest, UNUserNotificationCenter};

    /// The framework throws outside an app bundle; only call it from the installed app.
    fn center() -> Option<objc2::rc::Retained<UNUserNotificationCenter>> {
        NSBundle::mainBundle().bundleIdentifier()?;
        Some(UNUserNotificationCenter::currentNotificationCenter())
    }

    pub fn authorize() {
        let Some(c) = center() else { return };
        let done = RcBlock::new(|_ok: Bool, _err: *mut NSError| {});
        c.requestAuthorizationWithOptions_completionHandler(UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound, &done);
    }

    pub fn notify(title: &str, body: &str) -> bool {
        let Some(c) = center() else { return false };
        let content = UNMutableNotificationContent::new();
        content.setTitle(&NSString::from_str(title));
        content.setBody(&NSString::from_str(body));
        let id = format!("tc-{}", super::now_ms());
        let req = UNNotificationRequest::requestWithIdentifier_content_trigger(&NSString::from_str(&id), &content, None);
        c.addNotificationRequest_withCompletionHandler(&req, None);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::live::{parse_reset, LimitHit};
    use std::time::Duration;

    fn local_ms(y: i32, mo: u32, d: u32, h: u32, mi: u32) -> i64 {
        use chrono::{Local, TimeZone};
        Local.with_ymd_and_hms(y, mo, d, h, mi, 0).earliest().unwrap().timestamp_millis()
    }

    #[test]
    fn reset_times_from_limit_messages() {
        let at = local_ms(2026, 11, 25, 1, 22);
        assert_eq!(parse_reset("You’ve hit your usage limit. … or try again at 5:24 AM.", at), Some(local_ms(2026, 11, 25, 5, 24)));
        let at2 = local_ms(2026, 10, 30, 10, 17);
        assert_eq!(parse_reset("You've hit your session limit · resets 2:40pm (Europe/Istanbul)", at2), Some(local_ms(2026, 10, 30, 14, 40)));
        // a time earlier in the day than the hit is tomorrow's
        let late = local_ms(2026, 11, 24, 23, 0);
        assert_eq!(parse_reset("resets 3pm (Europe/Istanbul)", late), Some(local_ms(2026, 11, 25, 15, 0)));
        assert_eq!(parse_reset("You've hit your weekly limit · resets Nov 27, 3pm (Europe/Istanbul)", at), Some(local_ms(2026, 11, 27, 15, 0)));
        assert_eq!(parse_reset("try again at Nov 28th, 2026 3:00 PM.", at), Some(local_ms(2026, 11, 28, 15, 0)));
        // Codex weekly limit (the 5-hour message has the time only)
        assert_eq!(parse_reset("You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to purchase more credits or try again at Dec 1st, 2026 5:59 AM.", at),
                   Some(local_ms(2026, 12, 1, 5, 59)));
        assert_eq!(parse_reset("try again later", at), None);
    }

    fn target(id: &str, at: i64, resets: Option<i64>) -> LimitTarget {
        LimitTarget { tool: "codex", id: id.into(), title: "t".into(), limit: LimitHit { at_ms: at, resets_ms: resets, text: String::new() },
                      desktop: false, path: PathBuf::from("/nonexistent"), cwd: None, perm: Some("danger-full-access".into()) }
    }

    #[test]
    fn a_writer_lock_held_elsewhere_is_seen_and_left_alone() {
        let p = std::env::temp_dir().join(format!("tc-lock-{}.lock", std::process::id()));
        std::fs::write(&p, b"").unwrap();
        assert!(!file_locked(&p));
        let holder = std::fs::OpenOptions::new().write(true).open(&p).unwrap();
        holder.lock().unwrap();
        assert!(file_locked(&p));
        holder.unlock().unwrap();
        assert!(!file_locked(&p)); // the test itself took nothing
        let _ = std::fs::remove_file(&p);
        assert!(!file_locked(&p));
    }

    #[test]
    fn a_thread_open_in_the_codex_app_gets_the_message_through_its_queue() {
        let t = target("01a20e75-4e22-7261-8049-a4e04ff73ddb", 0, None);
        if let Some(c) = queue_command(&t) {
            let args: Vec<String> = c.get_args().map(|a| a.to_string_lossy().into_owned()).collect();
            assert_eq!(args, ["queue", "--thread", t.id.as_str(), "--message", MESSAGE]);
        }
        assert!(queue_command(&target("../etc", 0, None)).is_none());
        let mut c = t.clone();
        c.tool = "claude";
        assert!(queue_command(&c).is_none());
    }

    #[test]
    fn modes_and_approvals_decide_who_resumes() {
        let f = std::env::temp_dir().join(format!("tc-resume-{}.json", std::process::id()));
        let _ = std::fs::remove_file(&f);
        let shared: Shared = Arc::new(Mutex::new(Resumer::load(f.clone())));
        let past = now_ms() - 3_600_000;
        let a = target("01a20e75-4e22-7261-8049-a4e04ff73ddb", past - 1000, Some(past));
        let b = target("01a20fbf-f5d5-75d3-aeb0-1c46dd191de2", past - 1000, Some(past));
        // "ask": nobody approved → nothing runs, both stay waiting
        tick(&shared, vec![a.clone(), b.clone()]);
        { let r = shared.lock().unwrap(); assert!(r.stored.jobs.is_empty()); assert_eq!(r.view(&a).status, "waiting"); }
        // approve one: it runs; its log is gone (test path), so it is skipped as "continued by itself"
        assert!(shared.lock().unwrap().set_approval("codex", &a.id, Some(true)));
        tick(&shared, vec![a.clone(), b.clone()]);
        std::thread::sleep(Duration::from_millis(200));
        { let r = shared.lock().unwrap(); assert_eq!(r.stored.jobs.len(), 1); assert_eq!(r.view(&a).status, "skipped"); }
        // "always": the other one runs too, and every hit only once
        assert!(shared.lock().unwrap().set_settings("always", 80));
        tick(&shared, vec![a.clone(), b.clone()]);
        tick(&shared, vec![a.clone(), b.clone()]);
        std::thread::sleep(Duration::from_millis(200));
        { let r = shared.lock().unwrap(); assert_eq!(r.stored.jobs.len(), 2); assert!(r.stored.jobs.values().all(|j| j.tries == 1)); }
        // a skip the scan still contradicts (same stop listed) is tried again after a minute, not left for good
        shared.lock().unwrap().stored.jobs.values_mut().for_each(|j| j.updated_ms -= 61_000);
        tick(&shared, vec![a.clone()]);
        std::thread::sleep(Duration::from_millis(200));
        { let r = shared.lock().unwrap(); assert_eq!(r.stored.jobs[&hit_key(&a)].tries, 2); assert_eq!(r.stored.jobs[&hit_key(&b)].tries, 1); }
        // a future reset waits
        let c = target("01a20fbf-0000-75d3-aeb0-1c46dd191de2", now_ms(), Some(now_ms() + 3_600_000));
        tick(&shared, vec![c.clone()]);
        assert!(shared.lock().unwrap().view(&c).due_ms.unwrap() > now_ms());
        // bad input is refused
        assert!(!shared.lock().unwrap().set_settings("never", 80));
        assert!(!shared.lock().unwrap().set_approval("codex", "../x", Some(true)));
        let _ = std::fs::remove_file(&f);
    }
}
