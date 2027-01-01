//! Auto-resume: a Claude / Codex conversation that stopped on the usage limit is continued once the limit resets, and
//! one cut off by a lost connection once the provider can be reached again (one HTTPS HEAD without any data of ours, at
//! most every 15–60 s and only while such a conversation waits).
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
pub(crate) const MESSAGE: &str = "Kullanım limiti yenilendi; kaldığın yerden devam et. (otomatik devam)";
pub(crate) const NET_MESSAGE: &str = "İnternet bağlantısı koptuğu için yarım kaldın; bağlantı geri geldi, kaldığın yerden devam et. (otomatik devam)";
/// After the reset: a little slack for the provider's clock, more for the Claude desktop app, which continues its own
/// conversations after a reset (then the log shows its message and we send nothing).
const GRACE_MS: i64 = 90_000;
const DESKTOP_GRACE_MS: i64 = 6 * 60_000;
/// Still limited when resumed (reset time unknown or early): try again later, a few times.
const RETRY_MS: i64 = 10 * 60_000;
const MAX_TRIES: u32 = 6;
/// Lost connection: the tool (or its app, or the user) gets this long to go on by itself; then each failed try doubles
/// the wait up to NET_RETRY_MAX_MS, counting the tries of the last NET_RECENT_MS.
const NET_GRACE_MS: i64 = 60_000;
const NET_RETRY_MAX_MS: i64 = 30 * 60_000;
const NET_RECENT_MS: i64 = 2 * 3600_000;
const NET_MAX_TRIES: u32 = 48;
/// A successful connection check is good for this long.
const ONLINE_MS: i64 = 30_000;
/// A job that was running when Token Counter quit is looked at again this long after the start.
const RESTART_MS: i64 = 3 * 60_000;
/// How long a conversation opened in the Claude app has to get the app's own follow-up.
const APP_WAIT_SECS: u64 = 120;
/// How long the Claude app gets to start a conversation's process after it was opened there.
const SOCKET_WAIT_SECS: u64 = 45;
/// The call that hands over our message is stopped after this long.
const SEND_SECS: u64 = 90;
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
    /// notifications: a conversation asks something / finished its turn
    #[serde(default = "yes")]
    pub notify_waiting: bool,
    #[serde(default = "yes")]
    pub notify_done: bool,
    /// reopen the Claude app when it closed itself for an update (`reopen.rs`)
    #[serde(default = "yes")]
    pub reopen_claude: bool,
}

fn yes() -> bool {
    true
}

impl Default for Settings {
    fn default() -> Self {
        Settings { mode: "ask".into(), threshold: 80, approvals: HashMap::new(), notify_waiting: true, notify_done: true, reopen_claude: true }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Job {
    /// waiting (for the reset / approval) · running · done · retry · skipped (continued by itself / by you) · auth
    /// (the CLI is not signed in) · failed · cancelled (by the user, for this limit hit only)
    pub status: String,
    pub detail: Option<String>,
    pub tries: u32,
    pub next_ms: Option<i64>,
    pub updated_ms: i64,
    /// waits for the connection (a conversation it cut off, or a send that failed on it)
    #[serde(default)]
    pub net: bool,
    /// sends that failed on the connection (not counted in `tries`)
    #[serde(default)]
    pub net_tries: u32,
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
    /// it is the connection that is waited for, not a reset time
    pub net: bool,
}

/// The connection check of one tool's provider.
#[derive(Default)]
struct Probe {
    busy: bool,
    ok_ms: i64,
    next_ms: i64,
    fails: u32,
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
    probes: HashMap<&'static str, Probe>,
    /// can the provider's host be reached (replaced in tests)
    reach: fn(&str) -> bool,
}

pub type Shared = Arc<Mutex<Resumer>>;

pub(crate) fn now_ms() -> i64 {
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
        let mut stored = Stored::default();
        if let Ok(b) = std::fs::read(&file) {
            match serde_json::from_slice(&b) {
                Ok(s) => stored = s,
                Err(_) => { let _ = std::fs::rename(&file, file.with_extension("json.broken")); }
            }
        }
        // Nothing is running any more after a restart; the re-read before sending tells whether it did go through.
        for j in stored.jobs.values_mut().filter(|j| j.status == "running") {
            j.status = "retry".into();
            j.next_ms = Some(now_ms() + RESTART_MS);
        }
        // hits already handled before a restart are not announced again
        let notified = stored.jobs.keys().cloned().collect();
        Resumer { file, stored, notified, probes: HashMap::new(), reach: reachable }
    }

    fn save(&self) {
        if let Some(dir) = self.file.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        let tmp = self.file.with_extension("json.tmp");
        if let Ok(b) = serde_json::to_vec_pretty(&self.stored) {
            if write_private(&tmp, &b).is_ok() {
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

    pub fn set_switch(&mut self, kind: &str, on: bool) -> bool {
        match kind {
            "waiting" => self.stored.settings.notify_waiting = on,
            "done" => self.stored.settings.notify_done = on,
            "reopen" => self.stored.settings.reopen_claude = on,
            _ => return false,
        }
        self.save();
        true
    }

    /// Approved in the modes that ask: it stays so for later stops (the badge next to the name).
    pub fn auto_resumes(&self, tool: &str, id: &str) -> bool {
        self.stored.settings.mode != "always" && self.approved(tool, id) == Some(true)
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

    /// Calls off (or back on) the resume of this one limit hit; a later hit of the same conversation is decided anew.
    /// Refused while the message is being sent or after it was.
    pub fn set_cancelled(&mut self, t: &LimitTarget, cancel: bool) -> bool {
        let key = hit_key(t);
        let status = self.stored.jobs.get(&key).map(|j| j.status.clone());
        let always = self.stored.settings.mode == "always";
        if cancel {
            if matches!(status.as_deref(), Some("running" | "done")) {
                return false;
            }
            if !always {
                self.stored.settings.approvals.remove(&conv_key(t.tool, &t.id));
            }
            self.set_job(&key, "cancelled", None, None, false);
        } else {
            if status.as_deref() != Some("cancelled") {
                return false;
            }
            self.stored.jobs.remove(&key);
            if !always {
                self.stored.settings.approvals.insert(conv_key(t.tool, &t.id), true);
            }
            self.save();
        }
        true
    }

    fn approved(&self, tool: &str, id: &str) -> Option<bool> {
        self.stored.settings.approvals.get(&conv_key(tool, id)).copied()
    }

    fn due(&self, t: &LimitTarget) -> i64 {
        if t.limit.kind == "net" {
            // Codex logs every failed try as a new stop: the earlier ones slow the next down
            let (conv, own) = (conv_key(t.tool, &t.id) + ":", hit_key(t));
            let before = self.stored.jobs.iter().filter(|(k, j)| j.net && k.starts_with(&conv) && **k != own
                && j.updated_ms > t.limit.at_ms - NET_RECENT_MS).count() as u32;
            return t.limit.at_ms + if before == 0 { NET_GRACE_MS } else { net_wait(before) };
        }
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
            // the card stays until the time it would have been sent, so the user can change their mind
            Some(j) if j.status == "cancelled" && t.limit.kind == "net" => Some(j.updated_ms + 3600_000),
            Some(j) if j.status == "cancelled" => Some(self.due(t)),
            Some(_) => None,
            None if will => Some(self.due(t)),
            None => None,
        };
        let net = t.limit.kind == "net" || job.is_some_and(|j| j.net);
        ResumeView { mode, approved, due_ms: due, status, detail: job.and_then(|j| j.detail.clone()), net }
    }

    fn set_job(&mut self, key: &str, status: &str, detail: Option<String>, next_ms: Option<i64>, bump: bool) {
        let j = self.stored.jobs.entry(key.to_string()).or_insert(Job {
            status: String::new(), detail: None, tries: 0, next_ms: None, updated_ms: 0, net: false, net_tries: 0 });
        j.status = status.into();
        j.detail = detail;
        j.next_ms = next_ms;
        j.updated_ms = now_ms();
        if bump {
            j.tries += 1;
        }
        // keep the file small: drop finished jobs older than two weeks
        let cutoff = now_ms() - 14 * 86_400_000;
        self.stored.jobs.retain(|_, j| j.updated_ms > cutoff || j.status == "running");
        self.save();
    }

    /// Starts a send: counted at once, so a crash in the middle cannot repeat it for ever.
    fn start_job(&mut self, key: &str, net: bool) {
        self.set_job(key, "running", None, None, true);
        if let Some(j) = self.stored.jobs.get_mut(key) {
            j.net = net;
        }
        self.save();
    }

    /// A send that failed on the connection: again once online, without using up the tries for the limit.
    fn net_failed(&mut self, key: &str) {
        self.set_job(key, "retry", Some("internet bağlantısı yok".into()), None, false);
        if let Some(j) = self.stored.jobs.get_mut(key) {
            j.net = true;
            j.net_tries += 1;
            j.tries = j.tries.saturating_sub(1);
            j.next_ms = Some(now_ms() + net_wait(j.net_tries));
            if j.net_tries >= NET_MAX_TRIES {
                j.status = "failed".into();
                j.next_ms = None;
            }
        }
        self.save();
    }

    /// Whether the tool's provider was reachable just now. If that is not known, `start` says to check it (off this
    /// thread: a name lookup without a connection can take a while).
    fn online(&mut self, tool: &'static str, now: i64) -> (bool, bool) {
        let p = self.probes.entry(tool).or_default();
        if now - p.ok_ms < ONLINE_MS {
            return (true, false);
        }
        let start = !p.busy && now >= p.next_ms;
        p.busy |= start;
        (false, start)
    }

    fn probed(&mut self, tool: &'static str, ok: bool) {
        let p = self.probes.entry(tool).or_default();
        p.busy = false;
        if ok {
            p.ok_ms = now_ms();
            p.fails = 0;
        } else {
            p.next_ms = now_ms() + (15_000 << p.fails.min(2));
            p.fails += 1;
        }
    }
}

/// 2, 4, 8 … minutes, at most half an hour.
fn net_wait(tries: u32) -> i64 {
    (NET_GRACE_MS << tries.min(5)).min(NET_RETRY_MAX_MS)
}

fn message(t: &LimitTarget) -> &'static str {
    if t.limit.kind == "net" { NET_MESSAGE } else { MESSAGE }
}

/// One HTTPS HEAD to the host the tool itself talks to, any answer counts. A bare TCP connect is not enough: behind a
/// sign-in page or a filter it succeeds while the certificate is still wrong (2027-01-01).
fn reachable(tool: &str) -> bool {
    let host = if tool == "claude" { "api.anthropic.com" } else { "chatgpt.com" };
    let curl = if cfg!(windows) { "curl.exe" } else { "/usr/bin/curl" };
    let mut c = Command::new(curl);
    c.args(["-sI", "--max-time", "8", "-o", if cfg!(windows) { "NUL" } else { "/dev/null" }, &format!("https://{host}/")]);
    match c.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status() {
        Ok(s) => s.success(),
        Err(_) => tcp_reachable(host), // no curl on this system
    }
}

fn tcp_reachable(host: &str) -> bool {
    use std::net::{TcpStream, ToSocketAddrs};
    (host, 443).to_socket_addrs().map_or(false, |a| a.take(3)
        .any(|a| TcpStream::connect_timeout(&a, std::time::Duration::from_secs(4)).is_ok()))
}

/// The file names conversations and what the user decided about them: only the user may read it.
fn write_private(p: &Path, b: &[u8]) -> std::io::Result<()> {
    use std::io::Write;
    let _ = std::fs::remove_file(p);
    let mut o = std::fs::OpenOptions::new();
    o.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut o, 0o600);
    let mut f = o.open(p)?;
    f.write_all(b)?;
    f.sync_all()
}

/// Called every few seconds with the conversations now stopped on the limit: announces new hits and resumes the
/// ones whose time has come. Several stopped conversations all resume (each on its own thread).
pub fn tick(shared: &Shared, targets: Vec<LimitTarget>) {
    let now = now_ms();
    let mut fire: Vec<(LimitTarget, String)> = Vec::new();
    let mut notes: Vec<(String, String)> = Vec::new();
    let mut check: Vec<&'static str> = Vec::new();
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
                notes.push(if t.limit.kind == "net" {
                    (format!("{tool} bağlantısı koptu"), format!("{} · {}", t.title, if will {
                        "internet gelince kaldığı yerden devam ettirilecek"
                    } else if approved == Some(false) {
                        "sohbet yarım kaldı"
                    } else {
                        "internet gelince devam ettirmek için menüden onay ver"
                    }))
                } else { (format!("{tool} limite takıldı"), if will {
                    format!("{} · {} sonra kaldığı yerden devam ettirilecek", t.title, when)
                } else if approved == Some(false) {
                    format!("{} · limit {} yenilenecek", t.title, when)
                } else {
                    format!("{} · {} yenilenince devam ettirmek için menüden onay ver", t.title, when)
                }) });
            }
            let job = r.stored.jobs.get(&key).cloned();
            let ready = match &job {
                None => will && now >= r.due(&t),
                Some(j) if j.status == "retry" => will && j.next_ms.map_or(true, |n| now >= n),
                // skipped as "continued by itself", yet the scan still shows the same stop: the re-read was wrong
                // (or the continuation was lost); try again a minute later, at most MAX_TRIES times in all
                Some(j) if j.status == "skipped" => will && j.tries < MAX_TRIES && now >= j.updated_ms + 60_000,
                _ => false,
            };
            let net = t.limit.kind == "net" || job.is_some_and(|j| j.net);
            if ready && net {
                let (online, start) = r.online(t.tool, now);
                if start {
                    check.push(t.tool);
                }
                if !online {
                    continue;
                }
            }
            if ready {
                r.start_job(&key, t.limit.kind == "net");
                fire.push((t, key));
            }
        }
    }
    for tool in check {
        let shared = shared.clone();
        std::thread::spawn(move || {
            let reach = shared.lock().unwrap_or_else(|p| p.into_inner()).reach;
            let ok = reach(tool);
            shared.lock().unwrap_or_else(|p| p.into_inner()).probed(tool, ok);
        });
    }
    for (title, body) in notes {
        notify(&title, &body, None);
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
        r.start_job(&key, t.limit.kind == "net");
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
        queue_in_app(&shared, &key, &t);
        return;
    }
    if app_only(&t) {
        // A Claude app conversation continues only in the app. `claude --resume -p` is never used here: the app keeps
        // its own place in the conversation, so the CLI's turn becomes a branch the app never shows and it later goes
        // on from before it, doing the work again (seen 2026-12-18).
        // After a reset the app sends its own follow-up when it is watching the conversation, and opening it can show
        // it. After a lost connection it only offers "Try again", so there is nothing to wait for.
        let opened = t.limit.kind != "net" && t.app_url.as_deref().map_or(false, open_in_claude_app);
        let mut going = opened && continued_within(&t, APP_WAIT_SECS);
        if !going {
            match send_to_open_session(&t) {
                Sent::Yes => going = continued_within(&t, APP_WAIT_SECS),
                Sent::Offline => {
                    shared.lock().unwrap_or_else(|p| p.into_inner()).net_failed(&key);
                    return;
                }
                Sent::No => {}
            }
        }
        if going {
            set("done", Some("Claude uygulamasında devam ediyor".into()), None);
            notify("Claude devam ettirildi", &format!("{} · Claude uygulamasında", t.title), Some((t.tool, &t.id)));
            return;
        }
        set("manual", Some("Claude uygulaması devam mesajını göndermedi".into()), None);
        notify("Claude devam etmedi", &format!("{} · sohbet Claude uygulamasında açık, bir mesaj yazman yeterli", t.title), Some((t.tool, &t.id)));
        return;
    }
    if t.tool == "claude" {
        // `claude -p` with an expired sign-in only writes a prompt and an auth error into the conversation
        if !claude_cli_signed_in() {
            set("auth", Some("Claude CLI'de oturum açık değil".into()), None);
            notify("Claude devam ettirilemedi", &format!("{} · terminalde bir kez `claude` ile giriş yap", t.title), Some((t.tool, &t.id)));
            return;
        }
    }
    let Some(mut cmd) = command(&t) else {
        set("failed", Some(format!("{} komutu bulunamadı", t.tool)), None);
        return;
    };
    let out = match cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() {
        Ok(child) => child,
        Err(e) => { set("failed", Some(e.to_string()), None); return; }
    };
    let (code, out, err) = collect(out);
    let failed = tool_errors(t.tool, &out);
    if code == Some(0) && failed.is_none() {
        // what the conversation itself says ("usage limit", "not logged in"…) is no error
        set("done", None, None);
        notify(&format!("{} devam ettirildi", if t.tool == "claude" { "Claude" } else { "Codex" }), &t.title, Some((t.tool, &t.id)));
        return;
    }
    let text = format!("{}\n{}", failed.unwrap_or_default(), err);
    let low = text.to_lowercase();
    let tool = if t.tool == "claude" { "Claude" } else { "Codex" };
    if t.tool == "codex" && (low.contains("active writer") || low.contains("thread-store conflict")) {
        // the Codex app opened it meanwhile: hand the message to the app instead
        queue_in_app(&shared, &key, &t);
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
        notify(&format!("{tool} devam ettirilemedi"), &format!("{} · terminalde bir kez `{}` ile giriş yap", t.title, t.tool), Some((t.tool, &t.id)));
    } else if live::net_error(&text) {
        shared.lock().unwrap_or_else(|p| p.into_inner()).net_failed(&key);
    } else {
        let tail: String = text.lines().filter(|l| !l.trim().is_empty()).rev().take(3).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join(" ");
        set("failed", Some(tail.chars().take(200).collect()), None);
        notify(&format!("{tool} devam ettirilemedi"), &t.title, Some((t.tool, &t.id)));
    }
}

/// A Claude app conversation: continued only in the app, never by the CLI (see `run`).
fn app_only(t: &LimitTarget) -> bool {
    t.tool == "claude" && (t.desktop || t.app_url.is_some())
}

/// The errors the CLI itself reports in its JSON output (`claude --output-format json`, `codex exec --json`), never the
/// text of the conversation. None: it reported none.
fn tool_errors(tool: &str, out: &str) -> Option<String> {
    let errs: Vec<String> = out.lines().filter_map(|l| serde_json::from_str::<serde_json::Value>(l.trim()).ok()).filter_map(|e| {
        let s = |p: &str| e.pointer(p).and_then(|v| v.as_str()).map(str::to_string);
        if tool == "claude" {
            return (e.get("is_error")?.as_bool()? && e.get("type")?.as_str()? == "result")
                .then(|| s("/result").or_else(|| s("/subtype")).unwrap_or_default());
        }
        // a "error" line alone can be a dropped stream Codex is reconnecting; the turn's own end decides
        (e.get("type")?.as_str()? == "turn.failed").then(|| s("/error/message").unwrap_or_default())
    }).collect();
    (!errs.is_empty()).then(|| errs.join("\n"))
}

/// Waits for the run and keeps the last 64 KB of its output (a resumed turn can talk for hours).
fn collect(mut child: std::process::Child) -> (Option<i32>, String, String) {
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
    (code, String::from_utf8_lossy(&out).into_owned(), String::from_utf8_lossy(&e).into_owned())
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
            c.args(["--resume", &t.id, "-p", message(t), "--output-format", "json"]);
            if let Some(pm) = t.perm.as_deref().filter(|p| CLAUDE_PERMS.contains(p)) {
                c.args(["--permission-mode", pm]);
            }
        }
        "codex" => {
            c.args(["exec", "resume", &t.id, message(t), "--skip-git-repo-check", "--json"]);
            // keep the thread's own sandbox; unknown → read-only (never more than it had)
            let sb = t.perm.as_deref().filter(|p| CODEX_SANDBOX.contains(p)).unwrap_or("read-only");
            c.args(["-c", &format!("sandbox_mode=\"{sb}\"")]);
        }
        _ => return None,
    }
    prepare(c, t.cwd.as_deref())
}

/// Codex app keeps a thread it has open locked ("already has an active writer"): `codex exec resume` cannot write
/// to it, so the message goes to the thread's queue, which the app itself delivers (like a follow-up typed there).
fn queue_command(t: &LimitTarget) -> Option<Command> {
    if t.tool != "codex" || !live::safe_id(&t.id) {
        return None;
    }
    let mut c = Command::new(find_cli("codex")?);
    c.args(["queue", "--thread", &t.id, "--message", message(t)]);
    prepare(c, t.cwd.as_deref())
}

/// Puts the message on the thread's queue; the Codex app (holding the thread) sends it like a typed follow-up.
fn queue_in_app(shared: &Shared, key: &str, t: &LimitTarget) {
    let set = |status: &str, detail: Option<String>| {
        shared.lock().unwrap_or_else(|p| p.into_inner()).set_job(key, status, detail, None, false);
    };
    let queued = queue_command(t).and_then(|mut c| c.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().ok())
        .map(collect);
    match queued {
        Some((Some(0), out, err)) if out.contains("Queued message") || err.contains("Queued message") => {
            set("done", Some("Codex uygulamasında devam ediyor".into()));
            notify("Codex devam ettirildi", &format!("{} · Codex uygulamasında", t.title), Some((t.tool, &t.id)));
        }
        other => {
            let text = other.map(|(_, o, e)| format!("{o}\n{e}"));
            if text.as_deref().is_some_and(live::net_error) {
                // nothing was queued; the log is read again before the next try
                shared.lock().unwrap_or_else(|p| p.into_inner()).net_failed(key);
                return;
            }
            let why: String = text.map(|o| o.lines().rev().find(|l| !l.trim().is_empty()).unwrap_or("").chars().take(200).collect())
                .unwrap_or_else(|| "codex queue çalıştırılamadı".to_string());
            set("failed", Some(format!("Codex uygulamasına iletilemedi: {why}")));
            notify("Codex devam ettirilemedi", &t.title, Some((t.tool, &t.id)));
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

/// Opens a conversation in the Claude app in the background (`open -g`, fixed scheme, checked by `live`).
fn open_in_claude_app(url: &str) -> bool {
    if !cfg!(target_os = "macos") || !url.starts_with("claude://claude.ai/epitaxy/")
        || !live::safe_id(&url["claude://claude.ai/epitaxy/".len()..]) {
        return false;
    }
    Command::new("/usr/bin/open").args(["-g", url]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null())
        .status().map_or(false, |s| s.success())
}

/// Whether the conversation got a reply after the limit stop within `secs` (re-reads the log every 3 s).
fn continued_within(t: &LimitTarget, secs: u64) -> bool {
    for _ in 0..secs / 3 {
        std::thread::sleep(std::time::Duration::from_secs(3));
        if !live::still_limited(t) {
            return true;
        }
    }
    false
}

/// The messaging socket of the Claude app's live process for this conversation (`<claude>/sessions/<pid>.json`).
fn app_socket(sessions: &Path, id: &str) -> Option<String> {
    let mut found: Vec<(u64, String)> = std::fs::read_dir(sessions).ok()?.flatten().filter_map(|f| {
        let v: serde_json::Value = serde_json::from_slice(&std::fs::read(f.path()).ok()?).ok()?;
        if v.get("sessionId")?.as_str()? != id || v.get("entrypoint")?.as_str()? != "claude-desktop" {
            return None;
        }
        let sock = v.get("messagingSocketPath")?.as_str()?;
        let plain = sock.ends_with(".sock") && sock.starts_with('/')
            && sock.chars().all(|c| c.is_ascii_alphanumeric() || "/._-".contains(c));
        (plain && Path::new(sock).exists()).then(|| (v.get("startedAt").and_then(|s| s.as_u64()).unwrap_or(0), sock.to_string()))
    }).collect();
    found.sort();
    found.pop().map(|(_, s)| s)
}

enum Sent {
    Yes,
    /// the connection is still down: try again later
    Offline,
    No,
}

/// Hands our fixed message to the conversation's own running process (Claude Code's local session messaging), so it
/// arrives inside the app: no branch, no macOS permission. One small `claude -p` call does it; `--tools` leaves it
/// nothing but SendMessage whatever the user's permission mode is, and nothing of the conversation (title, text) goes
/// into it. The receiver keeps its own permission mode.
fn send_to_open_session(t: &LimitTarget) -> Sent {
    let sessions = std::env::var_os("CLAUDE_CONFIG_DIR").map(PathBuf::from).unwrap_or_else(|| home().join(".claude")).join("sessions");
    let mut sock = app_socket(&sessions, &t.id);
    if sock.is_none() && t.app_url.as_deref().map_or(false, open_in_claude_app) {
        for _ in 0..SOCKET_WAIT_SECS / 3 {
            std::thread::sleep(std::time::Duration::from_secs(3));
            sock = app_socket(&sessions, &t.id);
            if sock.is_some() { break; }
        }
    }
    let Some(sock) = sock else { return Sent::No };
    if !claude_cli_signed_in() || !live::still_limited(t) {
        return Sent::No;
    }
    deliver(&sock, message(t))
}

/// The `claude -p` call itself; `sock` is checked by `app_socket`, `text` is one of our own constants.
fn deliver(sock: &str, text: &str) -> Sent {
    let prompt = format!("Call SendMessage exactly once with to=\"uds:{sock}\" and message=\"{}\". Load the tool with ToolSearch first if needed. Do nothing else.", text);
    let Some(mut c) = find_cli("claude").map(Command::new).and_then(|mut c| {
        c.args(["-p", &prompt, "--model", "haiku", "--safe-mode", "--no-session-persistence",
                "--tools", "SendMessage,ToolSearch", "--allowedTools", "SendMessage,ToolSearch", "--output-format", "json"]);
        prepare(c, None)
    }) else { return Sent::No };
    let Ok(child) = c.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() else { return Sent::No };
    let (code, out, err) = collect(stop_after(child, SEND_SECS));
    match (code, tool_errors("claude", &out)) {
        (Some(0), None) => Sent::Yes,
        (None, _) => Sent::Offline, // stopped: the call hung on the connection
        (_, e) if live::net_error(&format!("{} {err}", e.as_deref().unwrap_or_default())) => Sent::Offline,
        _ => Sent::No,
    }
}

/// Lets a short call run at most `secs` (its output is small enough for the pipe).
fn stop_after(mut child: std::process::Child, secs: u64) -> std::process::Child {
    for _ in 0..secs * 2 {
        if !matches!(child.try_wait(), Ok(None)) {
            return child;
        }
        std::thread::sleep(std::time::Duration::from_millis(500));
    }
    let _ = child.kill();
    child
}

/// `claude auth status` (no model call): the CLI's own sign-in, which the desktop app does not share.
fn claude_cli_signed_in() -> bool {
    let Some(mut c) = find_cli("claude").map(Command::new).and_then(|mut c| { c.args(["auth", "status"]); prepare(c, None) })
    else { return false };
    c.stdin(Stdio::null()).stderr(Stdio::null()).output()
        .map_or(false, |o| String::from_utf8_lossy(&o.stdout).replace(' ', "").contains("\"loggedIn\":true"))
}

fn prepare(mut c: Command, cwd: Option<&str>) -> Option<Command> {
    let dir = cwd.map(Path::new).filter(|d| d.is_dir()).map(Path::to_path_buf).unwrap_or_else(home);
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

/// macOS notification in Token Counter's own name (clicking it opens `chat` = (tool, id), see `lib.rs`). Outside the app bundle
/// (a dev run) the framework is unavailable, so osascript stands in; title and text go in as arguments, never as script.
pub fn notify(title: &str, body: &str, chat: Option<(&str, &str)>) {
    if !cfg!(target_os = "macos") || cfg!(test) {
        return;
    }
    #[cfg(target_os = "macos")]
    if native::notify(title, body, chat) {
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
pub fn init_notifications(clicked: impl Fn(Option<(String, String)>) + Send + Sync + 'static) {
    #[cfg(target_os = "macos")]
    native::start(Box::new(clicked));
    #[cfg(not(target_os = "macos"))]
    let _ = clicked;
}

/// A notification's identifier carries the conversation it is about, so a click can open it.
#[cfg(target_os = "macos")]
fn request_id(now: i64, chat: Option<(&str, &str)>) -> String {
    match chat {
        Some((tool, id)) => format!("tc-{now}|{tool}|{id}"),
        None => format!("tc-{now}"),
    }
}

#[cfg(target_os = "macos")]
fn chat_of(identifier: &str) -> Option<(String, String)> {
    let mut p = identifier.splitn(3, '|').skip(1);
    Some((p.next()?.into(), p.next()?.into()))
}

#[cfg(target_os = "macos")]
mod native {
    use block2::{DynBlock, RcBlock};
    use objc2::rc::Retained;
    use objc2::runtime::{Bool, ProtocolObject};
    use objc2::{define_class, msg_send, AllocAnyThread};
    use objc2_foundation::{NSBundle, NSError, NSObject, NSObjectProtocol, NSString};
    use objc2_user_notifications::{
        UNAuthorizationOptions, UNMutableNotificationContent, UNNotificationRequest, UNNotificationResponse,
        UNUserNotificationCenter, UNUserNotificationCenterDelegate,
    };

    type Clicked = Box<dyn Fn(Option<(String, String)>) + Send + Sync>;
    static CLICKED: std::sync::OnceLock<Clicked> = std::sync::OnceLock::new();

    define_class!(
        // SAFETY: NSObject has no subclassing rules and the class holds no state
        #[unsafe(super(NSObject))]
        #[name = "TCNotificationDelegate"]
        struct Delegate;

        unsafe impl NSObjectProtocol for Delegate {}

        unsafe impl UNUserNotificationCenterDelegate for Delegate {
            #[unsafe(method(userNotificationCenter:didReceiveNotificationResponse:withCompletionHandler:))]
            fn clicked(&self, _c: &UNUserNotificationCenter, response: &UNNotificationResponse, done: &DynBlock<dyn Fn()>) {
                let id = response.notification().request().identifier().to_string();
                if let Some(f) = CLICKED.get() {
                    f(super::chat_of(&id));
                }
                done.call(());
            }
        }
    );

    /// The framework throws outside an app bundle; only call it from the installed app.
    fn center() -> Option<objc2::rc::Retained<UNUserNotificationCenter>> {
        NSBundle::mainBundle().bundleIdentifier()?;
        Some(UNUserNotificationCenter::currentNotificationCenter())
    }

    pub fn start(clicked: Clicked) {
        let Some(c) = center() else { return };
        let _ = CLICKED.set(clicked);
        let delegate: Retained<Delegate> = unsafe { msg_send![Delegate::alloc(), init] };
        c.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        std::mem::forget(delegate); // the centre does not retain it
        let done = RcBlock::new(|_ok: Bool, _err: *mut NSError| {});
        c.requestAuthorizationWithOptions_completionHandler(UNAuthorizationOptions::Alert | UNAuthorizationOptions::Sound, &done);
    }

    pub fn notify(title: &str, body: &str, chat: Option<(&str, &str)>) -> bool {
        let Some(c) = center() else { return false };
        let content = UNMutableNotificationContent::new();
        content.setTitle(&NSString::from_str(title));
        content.setBody(&NSString::from_str(body));
        let id = super::request_id(super::now_ms(), chat);
        let req = UNNotificationRequest::requestWithIdentifier_content_trigger(&NSString::from_str(&id), &content, None);
        c.addNotificationRequest_withCompletionHandler(&req, None);
        true
    }
}

#[cfg(test)]
mod tests {
    /// Real send into an open Claude app conversation (small model call):
    /// TC_SEND_ID=<session id> cargo test real_send -- --ignored --nocapture
    #[test]
    #[ignore]
    fn real_send() {
        let sock = app_socket(&home().join(".claude/sessions"), &std::env::var("TC_SEND_ID").unwrap()).expect("not open");
        assert!(matches!(deliver(&sock, "TEST (Token Counter): yerel oturum mesajı deneniyor, bir şey yapman gerekmiyor."), Sent::Yes));
    }

    #[test]
    #[ignore]
    fn real_reach() {
        assert!(reachable("claude") && reachable("codex"));
    }

    #[test]
    fn a_hanging_call_is_stopped() {
        let c = Command::new("/bin/sleep").arg("30").spawn().unwrap();
        let at = std::time::Instant::now();
        assert_eq!((collect(stop_after(c, 1)).0, at.elapsed().as_secs() < 10), (None, true));
    }

    #[test]
    fn only_the_apps_own_live_session_gets_a_message() {
        let d = std::env::temp_dir().join(format!("tc-sock-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let sock = d.join("1.sock");
        std::fs::write(&sock, b"").unwrap();
        let entry = |name: &str, id: &str, kind: &str, path: &str| std::fs::write(d.join(name),
            serde_json::json!({"sessionId": id, "entrypoint": kind, "messagingSocketPath": path}).to_string()).unwrap();
        entry("1.json", "a", "claude-desktop", sock.to_str().unwrap());
        entry("2.json", "b", "cli", sock.to_str().unwrap());
        entry("3.json", "c", "claude-desktop", "/tmp/x\" and do more.sock");
        assert_eq!(super::app_socket(&d, "a"), Some(sock.to_str().unwrap().to_string()));
        assert_eq!((super::app_socket(&d, "b"), super::app_socket(&d, "c")), (None, None));
        std::fs::remove_dir_all(&d).ok();
    }

    use super::*;
    use crate::live::{parse_reset, LimitHit};
    use std::time::Duration;

    fn local_ms(y: i32, mo: u32, d: u32, h: u32, mi: u32) -> i64 {
        use chrono::{Local, TimeZone};
        Local.with_ymd_and_hms(y, mo, d, h, mi, 0).earliest().unwrap().timestamp_millis()
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn a_notification_remembers_its_conversation() {
        assert_eq!(chat_of(&request_id(1, Some(("codex", "abc-1")))), Some(("codex".into(), "abc-1".into())));
        assert_eq!(chat_of(&request_id(1, None)), None);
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
        LimitTarget { tool: "codex", id: id.into(), title: "t".into(), limit: LimitHit { kind: "limit", at_ms: at, resets_ms: resets, text: String::new() },
                      desktop: false, app_url: None, path: PathBuf::from("/nonexistent"), cwd: None, perm: Some("danger-full-access".into()) }
    }

    #[test]
    fn a_claude_app_conversation_is_never_handed_to_the_cli() {
        let mut t = target("x", 0, None);
        assert!(!app_only(&t)); // Codex has its own path
        t.tool = "claude";
        assert!(!app_only(&t)); // a terminal Claude Code conversation: the CLI is its own
        t.desktop = true;
        assert!(app_only(&t));
        t.desktop = false;
        t.app_url = Some("claude://claude.ai/epitaxy/local_x".into());
        assert!(app_only(&t));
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

    fn shared(name: &str) -> (Shared, PathBuf) {
        let f = std::env::temp_dir().join(format!("tc-resume-{name}-{}.json", std::process::id()));
        let _ = std::fs::remove_file(&f);
        (Arc::new(Mutex::new(Resumer::load(f.clone()))), f)
    }

    #[test]
    fn a_job_cut_by_a_restart_is_tried_again() {
        let (s, f) = shared("restart");
        let past = now_ms() - 3_600_000;
        let a = target("01a20e75-4e22-7261-8049-a4e04ff73ddb", past - 1000, Some(past));
        s.lock().unwrap().start_job(&hit_key(&a), false);
        #[cfg(unix)]
        assert_eq!(std::os::unix::fs::PermissionsExt::mode(&std::fs::metadata(&f).unwrap().permissions()) & 0o777, 0o600);
        let r = Resumer::load(f.clone());
        let v = r.view(&a);
        assert_eq!(v.status, "retry");
        assert!(v.due_ms.unwrap() > now_ms());
        // old settings files know nothing of the notifications: on
        std::fs::write(&f, r#"{"settings":{"mode":"always","threshold":80}}"#).unwrap();
        let st = Resumer::load(f.clone()).settings();
        assert!(st.notify_waiting && st.notify_done && st.reopen_claude);
        // an unreadable file is set aside, not overwritten
        std::fs::write(&f, "{").unwrap();
        assert_eq!(Resumer::load(f.clone()).settings().mode, "ask");
        assert!(f.with_extension("json.broken").is_file());
        let _ = std::fs::remove_file(f.with_extension("json.broken"));
        let _ = std::fs::remove_file(&f);
    }

    #[test]
    fn a_lost_connection_waits_for_the_internet() {
        let (s, f) = shared("net");
        assert!(s.lock().unwrap().set_settings("always", 80));
        s.lock().unwrap().reach = |_| false;
        let mut a = target("01a20e75-4e22-7261-8049-a4e04ff73ddb", now_ms() - 70_000, None);
        a.limit.kind = "net";
        let wait = || std::thread::sleep(Duration::from_millis(150));
        for _ in 0..3 { tick(&s, vec![a.clone()]); wait(); }
        { // offline: nothing sent, and the next check is put off
            let r = s.lock().unwrap();
            assert!(r.stored.jobs.is_empty());
            assert_eq!(r.probes["codex"].fails, 1);
            assert!(r.view(&a).net);
        }
        { let mut r = s.lock().unwrap(); r.reach = |_| true; r.probes.get_mut("codex").unwrap().next_ms = 0; }
        for _ in 0..2 { tick(&s, vec![a.clone()]); wait(); }
        assert_eq!(s.lock().unwrap().view(&a).status, "skipped"); // sent for: the (missing) test log says it went on
        // Codex logs a failed try as a new stop: it waits longer than the first
        let mut b = a.clone();
        b.limit.at_ms = now_ms();
        assert_eq!(s.lock().unwrap().due(&b) - b.limit.at_ms, 2 * 60_000);
        // a send that failed on the connection does not use up the tries for the limit
        let mut r = s.lock().unwrap();
        let l = target("01a20fbf-f5d5-75d3-aeb0-1c46dd191de2", now_ms() - 1000, Some(now_ms() - 500));
        for _ in 0..3 { r.start_job(&hit_key(&l), false); r.net_failed(&hit_key(&l)); }
        let j = r.stored.jobs[&hit_key(&l)].clone();
        assert_eq!((j.status.as_str(), j.tries, j.net_tries, j.net), ("retry", 0, 3, true));
        assert_eq!((net_wait(1), net_wait(9)), (2 * 60_000, 30 * 60_000));
        drop(r);
        let _ = std::fs::remove_file(&f);
    }

    #[test]
    fn only_the_tools_own_errors_count() {
        let said = r#"{"type":"result","is_error":false,"result":"the usage limit page says: not logged in"}"#;
        assert_eq!(tool_errors("claude", said), None);
        assert_eq!(tool_errors("claude", r#"{"type":"result","is_error":true,"result":"You've hit your limit"}"#).as_deref(), Some("You've hit your limit"));
        let codex = "{\"type\":\"item.completed\",\"item\":{\"text\":\"usage limit\"}}\n{\"type\":\"error\",\"message\":\"Reconnecting... 1/5\"}\n{\"type\":\"turn.completed\"}";
        assert_eq!(tool_errors("codex", codex), None);
        assert_eq!(tool_errors("codex", r#"{"type":"turn.failed","error":{"message":"stream disconnected before completion"}}"#).as_deref(), Some("stream disconnected before completion"));
        assert!(live::net_error("stream disconnected before completion") && !live::net_error("You've hit your usage limit"));
    }

    #[test]
    fn an_approval_outlives_the_stop() {
        let (s, f) = shared("approval");
        let mut r = s.lock().unwrap();
        let id = "01a20e75-4e22-7261-8049-a4e04ff73ddb";
        assert!(!r.auto_resumes("codex", id));
        assert!(r.set_approval("codex", id, Some(true)));
        let a = target(id, 1000, Some(2000));
        r.set_job(&hit_key(&a), "done", None, None, true);
        assert!(r.auto_resumes("codex", id));
        assert_eq!(r.view(&target(id, now_ms(), Some(now_ms() + 60_000))).approved, Some(true)); // the next stop too
        assert!(r.set_settings("always", 80) && !r.auto_resumes("codex", id)); // everything continues: no badge
        assert!(r.set_switch("done", false) && !r.settings().notify_done && !r.set_switch("x", true));
        let _ = std::fs::remove_file(&f);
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
        // called off: nothing is sent even once its time has come, and it survives a restart; called back on, it is
        // planned again. Another hit of the same conversation is not affected.
        let d = target("01a20fbf-1111-75d3-aeb0-1c46dd191de2", past - 1000, Some(past));
        assert!(shared.lock().unwrap().set_cancelled(&d, true));
        tick(&shared, vec![d.clone()]);
        std::thread::sleep(Duration::from_millis(100));
        let again = Resumer::load(f.clone()).view(&d);
        assert_eq!((again.status.as_str(), again.due_ms), ("cancelled", Some(shared.lock().unwrap().due(&d))));
        let d2 = target(&d.id, now_ms(), Some(now_ms() + 3_600_000));
        assert_eq!(shared.lock().unwrap().view(&d2).status, "waiting");
        assert!(shared.lock().unwrap().set_cancelled(&d, false));
        assert!(!shared.lock().unwrap().set_cancelled(&d, false)); // nothing left to call back on
        tick(&shared, vec![d.clone()]);
        std::thread::sleep(Duration::from_millis(200));
        assert_eq!(shared.lock().unwrap().stored.jobs[&hit_key(&d)].tries, 1);
        // too late once it is being sent
        shared.lock().unwrap().set_job(&hit_key(&d), "running", None, None, false);
        assert!(!shared.lock().unwrap().set_cancelled(&d, true));
        // "ask": calling off forgets the yes (the next hit asks again), calling back on is a yes
        assert!(shared.lock().unwrap().set_settings("ask", 80));
        assert!(shared.lock().unwrap().set_approval("codex", &c.id, Some(true)));
        assert!(shared.lock().unwrap().set_cancelled(&c, true));
        assert_eq!(shared.lock().unwrap().view(&c).approved, None);
        assert!(shared.lock().unwrap().set_cancelled(&c, false));
        assert_eq!(shared.lock().unwrap().view(&c).approved, Some(true));
        // bad input is refused
        assert!(!shared.lock().unwrap().set_settings("never", 80));
        assert!(!shared.lock().unwrap().set_approval("codex", "../x", Some(true)));
        let _ = std::fs::remove_file(&f);
    }
}
