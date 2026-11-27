//! Live status of the most recent Claude Code and Codex conversations, for the menu bar.
//!
//! Reads only the tail of recently modified session logs (never the whole history) and caches each file by
//! (size, mtime), so polling every few seconds costs a few `stat` calls. Nothing is written, nothing leaves
//! the machine. States:
//!   running  a turn is in progress (prompt sent, model or tool working)
//!   waiting  the agent asked the user something and is blocked on the answer
//!            (Claude: unanswered AskUserQuestion / ExitPlanMode; Codex: request_user_input, approval request)
//!   done     the last turn finished; `ended_ms` lets the UI decide whether the user has read it
//!   idle     interrupted, or a "running" log that went quiet long enough to mean the process is gone

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde::Serialize;
use serde_json::Value;

const TAIL_BYTES: u64 = 384 * 1024;
const HEAD_BYTES: usize = 96 * 1024;
const RECENT: Duration = Duration::from_secs(7 * 86_400);
const RUNNING_STALE: Duration = Duration::from_secs(20 * 60);
const WAITING_STALE: Duration = Duration::from_secs(24 * 3600);
const CANDIDATES: usize = 80;

#[derive(Serialize, Clone, Copy, Debug, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum State {
    Running,
    Waiting,
    Done,
    Idle,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct LiveSession {
    pub id: String,
    pub tool: &'static str,
    pub title: String,
    pub project: String,
    pub state: State,
    pub updated_ms: i64,
    pub ended_ms: Option<i64>,
    /// What the agent is waiting on (tool name), when `state == waiting`.
    pub waiting_for: Option<String>,
    /// The conversation can be opened in its own app (Claude desktop / Codex); the URL itself stays in Rust.
    pub openable: bool,
    /// Read state as the owning app knows it: Some(true) = the user has looked at the last turn there
    /// (Claude desktop: focused after the turn ended; Codex: no unread turn in its read receipts), Some(false) =
    /// the app considers it unread, None = no app record (terminal sessions).
    pub app_read: Option<bool>,
    /// Conversations that belong to this one and are finished: headless runs it started (`claude -p`, `codex exec`)
    /// and older copies of the same conversation (a session moved to another folder or forked keeps its history).
    pub subs: Vec<LiveSub>,
    /// Set on a still-running headless run / copy shown at the top level: the conversation it belongs to.
    pub parent: Option<String>,
    /// The last turn stopped on the usage limit (Claude `rate_limit`, Codex `usage_limit_exceeded`) and nothing came after.
    pub limit: Option<LimitHit>,
    /// Auto-resume state for a limited conversation (filled by the resumer, not by the scan).
    pub resume: Option<crate::resume::ResumeView>,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct LimitHit {
    /// when the turn stopped (ms)
    pub at_ms: i64,
    /// when the limit resets (ms), read from the message, else from the tool's own reading; None = unknown
    pub resets_ms: Option<i64>,
    pub text: String,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct LiveSub {
    pub id: String,
    pub tool: &'static str,
    pub title: String,
    pub state: State,
    pub updated_ms: i64,
    /// "run" = headless run (claude -p / codex exec), "copy" = earlier copy of the same conversation,
    /// "agent" = Claude subagent (Agent tool) still working, e.g. in the background after the turn ended
    pub kind: &'static str,
}

#[derive(Clone, Default)]
struct Meta {
    /// first message uuid (Claude): copies of a conversation share it
    origin: Option<String>,
    started_ms: Option<i64>,
    cwd: Option<String>,
    /// started by another agent/script, not by the user (Claude print mode / SDK without the desktop app, codex exec)
    headless: bool,
    /// log file, and (headless runs) a literal piece of the first prompt: the parent's log holds the command that
    /// launched the run, so the piece found there names the parent
    path: PathBuf,
    needle: Option<String>,
    /// how the conversation last ran: Claude `permissionMode`, Codex `sandbox_policy.type` (a resume keeps it)
    perm: Option<String>,
}

#[derive(Clone)]
struct Parsed {
    session: LiveSession,
    skip: bool, // subagent thread / log without a conversation
    meta: Meta,
}

#[derive(Clone)]
struct DesktopSession {
    local_id: String,
    title: String,
    focused_ms: Option<i64>,
}

#[derive(Default)]
pub struct Live {
    cache: HashMap<PathBuf, (u64, SystemTime, Parsed)>,
    codex_titles: Option<(SystemTime, HashMap<String, String>)>,
    /// Claude desktop app: Code-tab session file → (cli session ids, local id, title), cached by mtime.
    desktop: HashMap<PathBuf, (SystemTime, Vec<(String, DesktopSession)>)>,
    codex_app: Option<bool>,
    /// Codex app read receipts (thread id → has an unread turn), cached by the state DB's file times.
    codex_receipts: Option<(Vec<Option<SystemTime>>, HashMap<String, bool>)>,
    /// headless run id → parent conversation found by content (None: not found; then the time heuristic decides)
    links: HashMap<String, Option<String>>,
    /// Codex threads updated in the last week (rollout paths from `state_<n>.sqlite`), cached by the DB's file times
    codex_active: Option<(Vec<Option<SystemTime>>, Vec<PathBuf>)>,
    /// Conversations stopped on the usage limit in the last scan (top level, started by the user, not headless runs).
    limited: Vec<LimitTarget>,
    /// Claude subagent logs: path → (len, mtime, state, last message ms), re-read only when the file changes
    agent_cache: HashMap<PathBuf, (u64, SystemTime, State, i64)>,
    /// agent id → (parent log length searched so far, its end reported there)
    agent_reported: HashMap<String, (u64, bool)>,
}

/// A conversation that stopped on the usage limit, with what a resume needs (read from its own log).
#[derive(Clone, Debug)]
pub struct LimitTarget {
    pub tool: &'static str,
    pub id: String,
    pub title: String,
    pub limit: LimitHit,
    /// the Claude desktop app continues its own conversations after a reset; give it time first
    pub desktop: bool,
    pub path: PathBuf,
    pub cwd: Option<String>,
    pub perm: Option<String>,
}

/// Re-reads a log right before resuming: still stopped on the same limit hit, nothing said after it.
pub fn still_limited(t: &LimitTarget) -> bool {
    let Ok(m) = fs::metadata(&t.path) else { return false };
    let p = if t.tool == "claude" { parse_claude(&t.path, m.len()) } else { parse_codex(&t.path, m.len(), &load_codex_titles(&codex_dir(), &mut None)) };
    p.and_then(|p| p.session.limit).map_or(false, |l| l.at_ms == t.limit.at_ms)
}

/// RFC 3339 "2026-11-03T23:50:01.748Z" → epoch ms (UTC only, which is what both tools write).
fn iso_ms(s: &str) -> Option<i64> {
    let b = s.as_bytes();
    if b.len() < 19 || b[4] != b'-' || b[10] != b'T' {
        return None;
    }
    let n = |r: std::ops::Range<usize>| s.get(r)?.parse::<i64>().ok();
    let (y, mo, d, h, mi, se) = (n(0..4)?, n(5..7)?, n(8..10)?, n(11..13)?, n(14..16)?, n(17..19)?);
    let mut frac = 0i64;
    if b.get(19) == Some(&b'.') {
        let digits: String = s[20..].chars().take_while(|c| c.is_ascii_digit()).take(3).collect();
        if !digits.is_empty() {
            frac = digits.parse::<i64>().ok()? * 10i64.pow(3 - digits.len() as u32);
        }
    }
    // days from civil (Howard Hinnant)
    let (yy, mm) = if mo <= 2 { (y - 1, mo + 9) } else { (y, mo - 3) };
    let era = yy.div_euclid(400);
    let yoe = yy - era * 400;
    let doy = (153 * mm + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    Some(((days * 86_400 + h * 3600 + mi * 60 + se) * 1000) + frac)
}

fn read_tail(path: &Path, len: u64) -> Option<String> {
    let mut f = fs::File::open(path).ok()?;
    let start = len.saturating_sub(TAIL_BYTES);
    f.seek(SeekFrom::Start(start)).ok()?;
    let mut buf = Vec::with_capacity((len - start) as usize);
    f.take(TAIL_BYTES).read_to_end(&mut buf).ok()?;
    let mut s = String::from_utf8_lossy(&buf).into_owned();
    if start > 0 {
        // drop the partial first line
        match s.find('\n') {
            Some(i) => s.drain(..=i),
            None => return Some(String::new()),
        };
    }
    Some(s)
}

fn read_head(path: &Path) -> String {
    let mut buf = vec![0u8; HEAD_BYTES];
    let n = fs::File::open(path).and_then(|mut f| f.read(&mut buf)).unwrap_or(0);
    buf.truncate(n);
    String::from_utf8_lossy(&buf).into_owned()
}

/// Value of the first `"key":"…"` in raw JSON text (enough for paths and ids; no escapes expected).
fn raw_str<'a>(text: &'a str, key: &str) -> Option<&'a str> {
    let pat = format!("\"{}\":\"", key);
    let i = text.find(&pat)? + pat.len();
    let j = text[i..].find('"')? + i;
    Some(&text[i..j])
}

fn clip(s: &str, n: usize) -> String {
    let one: String = s.split_whitespace().collect::<Vec<_>>().join(" ");
    if one.chars().count() <= n {
        one
    } else {
        one.chars().take(n - 1).collect::<String>() + "…"
    }
}

fn home() -> PathBuf {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

/// Project shown for a cwd: the folder under ~/dev (or the configured root's name), else the last component.
fn project_of(cwd: &str) -> String {
    let p = cwd.replace('\\', "/");
    let h = home().to_string_lossy().replace('\\', "/");
    if p.trim_end_matches('/') == h.trim_end_matches('/') {
        return "~".into();
    }
    if let Some(i) = p.find("/dev/") {
        if let Some(name) = p[i + 5..].split('/').next() {
            if !name.is_empty() {
                return name.to_string();
            }
        }
    }
    p.trim_end_matches('/').rsplit('/').next().unwrap_or("").to_string()
}

fn lines(text: &str) -> impl Iterator<Item = Value> + '_ {
    text.lines().filter(|l| !l.trim().is_empty()).filter_map(|l| serde_json::from_str::<Value>(l).ok())
}

// ── Claude Code ────────────────────────────────────────────────────────────

const CLAUDE_ASK_TOOLS: [&str; 2] = ["AskUserQuestion", "ExitPlanMode"];

fn claude_user_text(content: &Value) -> Option<String> {
    match content {
        Value::String(s) => Some(s.clone()),
        Value::Array(a) => {
            let t: Vec<&str> = a
                .iter()
                .filter(|b| b.get("type").and_then(Value::as_str) == Some("text"))
                .filter_map(|b| b.get("text").and_then(Value::as_str))
                .collect();
            if t.is_empty() { None } else { Some(t.join(" ")) }
        }
        _ => None,
    }
}

fn parse_claude(path: &Path, len: u64) -> Option<Parsed> {
    let tail = read_tail(path, len)?;
    let id = path.file_stem()?.to_string_lossy().into_owned();
    let mut state = State::Idle;
    let mut seen_turn = false;
    let mut waiting_for: Option<String> = None;
    let mut pending: HashMap<String, String> = HashMap::new(); // tool_use id → name
    let mut ended: Option<i64> = None;
    let mut last_ts: Option<i64> = None;
    let mut title: Option<String> = None;
    let mut agent_name: Option<String> = None;
    let mut last_prompt: Option<String> = None;
    let mut cwd: Option<String> = None;
    let mut limit: Option<LimitHit> = None;
    let mut perm: Option<String> = None;

    for e in lines(&tail) {
        let ty = e.get("type").and_then(Value::as_str).unwrap_or("");
        // Only messages date the conversation: opening it in the app appends title/metadata lines that must not
        // make it look recent.
        let is_msg = ty == "assistant" || (ty == "user" && e.get("isMeta").and_then(Value::as_bool) != Some(true));
        if is_msg {
            if let Some(ts) = e.get("timestamp").and_then(Value::as_str).and_then(iso_ms) {
                last_ts = Some(ts);
            }
        }
        if let Some(c) = e.get("cwd").and_then(Value::as_str) {
            cwd = Some(c.to_string());
        }
        if let Some(pm) = e.get("permissionMode").and_then(Value::as_str) {
            perm = Some(pm.to_string());
        }
        // anything said after a limit stop (the desktop app's own "it has reset now", the user, a result) ends it
        if is_msg && limit.is_some() && e.get("isApiErrorMessage").and_then(Value::as_bool) != Some(true) {
            limit = None;
        }
        match ty {
            "custom-title" => title = e.get("customTitle").and_then(Value::as_str).map(str::to_string),
            "agent-name" => agent_name = e.get("agentName").and_then(Value::as_str).map(str::to_string),
            "summary" => {
                if title.is_none() {
                    title = e.get("summary").and_then(Value::as_str).map(str::to_string)
                }
            }
            "last-prompt" => last_prompt = e.get("lastPrompt").and_then(Value::as_str).map(str::to_string),
            "relocated" => cwd = e.get("relocatedCwd").and_then(Value::as_str).map(str::to_string).or(cwd),
            "user" => {
                if e.get("isMeta").and_then(Value::as_bool) == Some(true) {
                    continue;
                }
                let content = e.pointer("/message/content").cloned().unwrap_or(Value::Null);
                let mut had_result = false;
                if let Value::Array(blocks) = &content {
                    for b in blocks {
                        if b.get("type").and_then(Value::as_str) == Some("tool_result") {
                            had_result = true;
                            if let Some(tid) = b.get("tool_use_id").and_then(Value::as_str) {
                                pending.remove(tid);
                            }
                        }
                    }
                }
                if had_result {
                    seen_turn = true;
                    state = State::Running;
                    waiting_for = None;
                    continue;
                }
                if let Some(text) = claude_user_text(&content) {
                    let t = text.trim_start();
                    if t.starts_with("[Request interrupted by user") {
                        state = State::Idle;
                        pending.clear();
                        waiting_for = None;
                    } else if !t.is_empty() && !t.starts_with("<local-command-stdout>") {
                        seen_turn = true;
                        state = State::Running;
                        ended = None;
                        waiting_for = None;
                    }
                }
            }
            "assistant" => {
                seen_turn = true;
                if e.get("isApiErrorMessage").and_then(Value::as_bool) == Some(true)
                    && e.get("error").and_then(Value::as_str) == Some("rate_limit") {
                    let text = e.pointer("/message/content").map(|c| match c {
                        Value::String(s) => s.clone(),
                        Value::Array(b) => b.iter().filter_map(|x| x.get("text").and_then(Value::as_str)).collect::<Vec<_>>().join(" "),
                        _ => String::new(),
                    }).unwrap_or_default();
                    let at = last_ts.unwrap_or(0);
                    limit = Some(LimitHit { at_ms: at, resets_ms: parse_reset(&text, at), text: clip(&text, 200) });
                }
                let stop = e.pointer("/message/stop_reason").and_then(Value::as_str);
                if let Some(Value::Array(blocks)) = e.pointer("/message/content") {
                    for b in blocks {
                        if b.get("type").and_then(Value::as_str) == Some("tool_use") {
                            let name = b.get("name").and_then(Value::as_str).unwrap_or("").to_string();
                            if let Some(tid) = b.get("id").and_then(Value::as_str) {
                                pending.insert(tid.to_string(), name);
                            }
                        }
                    }
                }
                match stop {
                    Some("end_turn") | Some("stop_sequence") | Some("max_tokens") | Some("refusal") => {
                        state = State::Done;
                        ended = last_ts;
                        pending.clear();
                        waiting_for = None;
                    }
                    _ => {
                        let ask = pending.values().find(|n| CLAUDE_ASK_TOOLS.contains(&n.as_str())).cloned();
                        if let Some(a) = ask {
                            state = State::Waiting;
                            waiting_for = Some(a);
                        } else {
                            state = State::Running;
                        }
                    }
                }
            }
            _ => {}
        }
    }
    // a stop on the limit is a turn even when the tail (one long turn) holds no prompt or title any more
    if !seen_turn && title.is_none() && limit.is_none() {
        return Some(Parsed { session: empty(id, "claude"), skip: true, meta: Meta::default() });
    }
    let title = title.or(agent_name).or(last_prompt).or_else(|| first_claude_prompt(path)).unwrap_or_default();
    Some(Parsed {
        session: LiveSession {
            id,
            tool: "claude",
            title: clip(&title, 140),
            project: cwd.as_deref().map(project_of).unwrap_or_default(),
            state,
            updated_ms: last_ts.unwrap_or(0),
            ended_ms: ended,
            waiting_for,
            openable: false,
            app_read: None,
            subs: Vec::new(),
            parent: None,
            limit,
            resume: None,
        },
        skip: false,
        meta: Meta { perm, ..claude_meta(path) },
    })
}

fn first_claude_prompt(path: &Path) -> Option<String> {
    for e in lines(&read_head(path)) {
        if e.get("type").and_then(Value::as_str) == Some("user") && e.get("isMeta").and_then(Value::as_bool) != Some(true) {
            if let Some(t) = e.pointer("/message/content").and_then(claude_user_text) {
                if !t.trim().is_empty() {
                    return Some(t);
                }
            }
        }
    }
    None
}

fn empty(id: String, tool: &'static str) -> LiveSession {
    LiveSession { id, tool, title: String::new(), project: String::new(), state: State::Idle, updated_ms: 0, ended_ms: None, waiting_for: None, openable: false, app_read: None, subs: Vec::new(), parent: None, limit: None, resume: None }
}

// ── usage limits ───────────────────────────────────────────────────────────

/// Reset time in a limit message, as local wall time: Claude "resets 2:40pm (Europe/Istanbul)" /
/// "resets Nov 27, 3pm", Codex "try again at 5:24 AM." / "try again at Nov 28th, 2026 3:00 PM". Without a date it
/// is the first such time after the hit. The zone named in the message is the user's own (the CLI prints local time).
pub fn parse_reset(text: &str, at_ms: i64) -> Option<i64> {
    use chrono::{Datelike, Local, NaiveDate, TimeZone};
    let low = text.to_lowercase();
    let start = ["resets ", "try again at "].iter().filter_map(|k| low.find(k).map(|i| i + k.len())).min()?;
    let rest = &low[start..];
    let rest = rest.split(|c| c == '(' || c == '\n').next().unwrap_or(rest);
    let toks: Vec<String> = rest.replace(',', " ").split_whitespace()
        .map(|t| t.trim_end_matches('.').to_string()).filter(|t| !t.is_empty()).take(6).collect();
    const MONTHS: [&str; 12] = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
    let mut month = None;
    let mut day = None;
    let mut year = None;
    let mut time = None;
    let mut i = 0;
    while i < toks.len() {
        let t = toks[i].as_str();
        if let Some(m) = MONTHS.iter().position(|m| t.starts_with(m)) {
            month = Some(m as u32 + 1);
        } else if let Ok(y) = t.parse::<i32>() {
            if y > 1900 { year = Some(y) } else if month.is_some() && day.is_none() { day = Some(y as u32) }
        } else if month.is_some() && day.is_none() && t.trim_end_matches(|c: char| c.is_alphabetic()).parse::<u32>().is_ok()
            && !t.contains(':') && !t.ends_with("am") && !t.ends_with("pm") {
            day = t.trim_end_matches(|c: char| c.is_alphabetic()).parse().ok();
        } else {
            // "2:40pm", "3pm", "5:24" + "am"
            let mut s = t.to_string();
            if (s.ends_with(|c: char| c.is_ascii_digit())) && toks.get(i + 1).map_or(false, |n| n == "am" || n == "pm") {
                s.push_str(&toks[i + 1]);
                i += 1;
            }
            let pm = s.ends_with("pm");
            let am = s.ends_with("am");
            let core = s.trim_end_matches("am").trim_end_matches("pm");
            let mut hm = core.split(':');
            if let (Some(h), m) = (hm.next().and_then(|h| h.parse::<u32>().ok()), hm.next()) {
                let m = m.and_then(|m| m.parse::<u32>().ok()).unwrap_or(0);
                let h = match (am, pm) { (true, _) if h == 12 => 0, (_, true) if h < 12 => h + 12, _ => h };
                if h < 24 && m < 60 {
                    time = Some((h, m));
                }
            }
            if time.is_some() {
                break;
            }
        }
        i += 1;
    }
    let (h, m) = time?;
    let at = Local.timestamp_millis_opt(at_ms).single()?;
    let date = match (month, day) {
        (Some(mo), Some(d)) => {
            let y = year.unwrap_or(at.year());
            let mut dt = NaiveDate::from_ymd_opt(y, mo, d)?;
            if year.is_none() && dt < at.date_naive() {
                dt = NaiveDate::from_ymd_opt(y + 1, mo, d)?;
            }
            dt
        }
        _ => at.date_naive(),
    };
    let mut when = Local.from_local_datetime(&date.and_hms_opt(h, m, 0)?).earliest()?.timestamp_millis();
    if month.is_none() && when <= at_ms {
        when += 86_400_000;
    }
    Some(when)
}

/// Head of a Claude log: first message uuid and time, cwd, and whether the first prompt came from a script.
/// Print mode (`claude -p`) / SDK runs write `promptSource:"sdk"` without `clientPlatform`; the desktop app adds
/// `clientPlatform`, an interactive terminal session writes `promptSource:"typed"`.
fn claude_meta(path: &Path) -> Meta {
    let mut m = Meta::default();
    let head = read_head(path);
    for e in lines(&head) {
        let ty = e.get("type").and_then(Value::as_str).unwrap_or("");
        if ty != "user" && ty != "assistant" {
            continue;
        }
        if m.origin.is_none() {
            m.origin = e.get("uuid").and_then(Value::as_str).map(str::to_string);
            m.started_ms = e.get("timestamp").and_then(Value::as_str).and_then(iso_ms);
            m.cwd = e.get("cwd").and_then(Value::as_str).map(str::to_string);
        }
        if ty == "user" && e.get("isMeta").and_then(Value::as_bool) != Some(true) && e.get("promptSource").is_some() {
            let src = e.get("promptSource").and_then(Value::as_str);
            m.headless = src == Some("sdk") && e.get("clientPlatform").is_none();
            break;
        }
    }
    if m.origin.is_none() {
        // the first message line can be longer than the head (pasted files): read its fields from the raw text
        m.origin = raw_str(&head, "uuid").map(str::to_string);
        m.started_ms = raw_str(&head, "timestamp").and_then(iso_ms);
        m.cwd = raw_str(&head, "cwd").map(str::to_string);
        m.headless = raw_str(&head, "promptSource") == Some("sdk") && !head.contains("\"clientPlatform\"");
    }
    if m.origin.is_none() {
        m.origin = m.started_ms.map(|t| format!("t{t}")); // copies share the first message time to the millisecond
    }
    m.path = path.to_path_buf();
    if m.headless {
        m.needle = first_claude_prompt(path).and_then(|p| needle(&p));
    }
    m
}

/// A literal piece of a prompt that survives JSON escaping in the parent's log (no quotes, backslashes, newlines).
fn needle(prompt: &str) -> Option<String> {
    let s: String = prompt.trim().chars().take_while(|c| !matches!(c, '"' | '\\' | '\n' | '\r' | '$' | '`')).take(60).collect();
    let s = s.trim().to_string();
    (s.chars().count() >= 12).then_some(s)
}

/// Whether the file contains `needle` (read in chunks; called once per headless run and candidate).
fn file_contains(path: &Path, needle: &str) -> bool {
    let Ok(mut f) = fs::File::open(path) else { return false };
    let n = needle.as_bytes();
    let mut buf = vec![0u8; 4 << 20];
    let mut keep = 0usize;
    loop {
        let Ok(r) = f.read(&mut buf[keep..]) else { return false };
        if r == 0 {
            return false;
        }
        let end = keep + r;
        if buf[..end].windows(n.len()).any(|w| w == n) {
            return true;
        }
        keep = n.len().min(end).saturating_sub(1);
        buf.copy_within(end - keep..end, 0);
    }
}

/// What a subagent is doing, by its own meta file (`agent-<id>.meta.json`: description, else agent type).
fn agent_title(log: &Path) -> String {
    let meta = log.with_extension("meta.json");
    let v: Value = fs::read(&meta).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or(Value::Null);
    let pick = |k: &str| v.get(k).and_then(Value::as_str).filter(|s| !s.trim().is_empty()).map(str::to_string);
    clip(&pick("description").or_else(|| pick("agentType")).unwrap_or_else(|| "subagent".into()), 140)
}

/// The parent log reports a background agent's end (finished, failed or stopped) as a task notification naming its
/// id. A stopped agent leaves its own log mid-turn, so its log alone would keep it "running".
fn agent_note(agent_id: &str) -> String {
    format!("<task-id>{agent_id}</task-id>")
}

/// Whether `needle` occurs in `path` from byte `from` on (reads only what was not searched before).
fn contains_from(path: &Path, from: u64, needle: &str) -> bool {
    let Ok(mut f) = fs::File::open(path) else { return false };
    let back = from.saturating_sub(needle.len() as u64);
    if f.seek(SeekFrom::Start(back)).is_err() {
        return false;
    }
    let n = needle.as_bytes();
    let mut buf = vec![0u8; 1 << 20];
    let mut keep = 0usize;
    loop {
        let Ok(r) = f.read(&mut buf[keep..]) else { return false };
        if r == 0 {
            return false;
        }
        let end = keep + r;
        if buf[..end].windows(n.len()).any(|w| w == n) {
            return true;
        }
        keep = n.len().min(end).saturating_sub(1);
        buf.copy_within(end - keep..end, 0);
    }
}

/// Promote a conversation to running/waiting while something it started still works (a background subagent, a
/// headless run): the user sees the whole family as busy, not a finished parent next to a busy child.
fn promote(s: &mut LiveSession, subs: &[LiveSub]) {
    let busy = |st: State| subs.iter().any(|x| x.state == st);
    if s.state != State::Waiting && busy(State::Waiting) {
        s.state = State::Waiting;
    } else if !matches!(s.state, State::Running | State::Waiting) && busy(State::Running) {
        s.state = State::Running;
    }
    if let Some(m) = subs.iter().filter(|x| matches!(x.state, State::Running | State::Waiting)).map(|x| x.updated_ms).max() {
        s.updated_ms = s.updated_ms.max(m);
    }
}

/// Attach headless runs and older copies to the conversation they belong to (running ones too: the parent is
/// promoted to running and lists them), orphans that are finished are dropped.
fn live_state_sub(s: &LiveSub) -> bool {
    matches!(s.state, State::Running | State::Waiting)
}

fn nest(out: Vec<(LiveSession, Meta)>, links: &mut HashMap<String, Option<String>>) -> Vec<LiveSession> {
    let live_state = |s: &LiveSession| matches!(s.state, State::Running | State::Waiting);
    // copies: same origin → the openable / most recent one is the conversation
    let mut by_origin: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, (s, m)) in out.iter().enumerate() {
        if let (Some(o), "claude") = (&m.origin, s.tool) {
            by_origin.entry(o.clone()).or_default().push(i);
        }
    }
    let mut owner: Vec<Option<(usize, &'static str)>> = vec![None; out.len()];
    for idx in by_origin.values().filter(|v| v.len() > 1) {
        let main = *idx.iter().max_by_key(|&&i| (out[i].0.openable, out[i].0.updated_ms)).unwrap();
        for &i in idx {
            // a fork the user made in the Claude app is a conversation of its own; only unknown copies nest
            if i != main && !out[i].0.openable {
                owner[i] = Some((main, "copy"));
            }
        }
    }
    // headless runs: the conversation that was active when the run started, preferring a related folder
    for i in 0..out.len() {
        let (s, m) = &out[i];
        if !m.headless || owner[i].is_some() {
            continue;
        }
        let Some(t0) = m.started_ms else { continue };
        let cwd = m.cwd.as_deref().unwrap_or("");
        let base = cwd.trim_end_matches('/').rsplit('/').next().unwrap_or("");
        let mut cands: Vec<(usize, (bool, i64))> = out.iter().enumerate()
            .filter(|(j, (p, pm))| *j != i && !pm.headless && owner[*j].is_none()
                && pm.started_ms.map_or(true, |st| st <= t0 + 5_000) && p.updated_ms + 120_000 >= t0)
            .map(|(j, (p, pm))| {
                let pc = pm.cwd.as_deref().unwrap_or("\u{0}");
                let related = cwd.starts_with(pc) || (!p.project.is_empty() && base.starts_with(&p.project));
                (j, (related, -(p.updated_ms - t0).abs()))
            })
            .collect();
        cands.sort_by(|a, b| b.1.cmp(&a.1));
        // first: the candidate whose log holds the prompt that started the run (resolved once, then remembered)
        let found = match links.get(&s.id) {
            Some(hit) => hit.clone(),
            None => {
                let hit = m.needle.as_deref().and_then(|nd| cands.iter()
                    .find(|(j, _)| out[*j].0.tool == "claude" && file_contains(&out[*j].1.path, nd))
                    .map(|(j, _)| out[*j].0.id.clone()));
                links.insert(s.id.clone(), hit.clone());
                hit
            }
        };
        let best = found.and_then(|id| out.iter().position(|(p, _)| p.id == id))
            .or_else(|| cands.first().map(|(j, _)| *j));
        match best {
            Some(j) => owner[i] = Some((j, "run")),
            None if !live_state(s) => owner[i] = Some((usize::MAX, "run")), // finished orphan: hide
            None => {}
        }
    }
    let mut subs: Vec<Vec<LiveSub>> = vec![Vec::new(); out.len()];
    let mut keep = vec![true; out.len()];
    let mut parent_of: Vec<Option<String>> = vec![None; out.len()];
    for i in 0..out.len() {
        let Some((j, kind)) = owner[i] else { continue };
        let s = &out[i].0;
        if out.get(j).is_none() {
            keep[i] = false; // finished orphan
            continue;
        }
        keep[i] = false;
        subs[j].push(LiveSub { id: s.id.clone(), tool: s.tool, title: s.title.clone(), state: s.state, updated_ms: s.updated_ms, kind });
    }
    out.into_iter().enumerate().filter(|(i, _)| keep[*i]).map(|(i, (mut s, _))| {
        let mut own = std::mem::take(&mut s.subs); // subagents found while scanning
        own.append(&mut subs[i]);
        promote(&mut s, &own);
        s.subs = own;
        s.subs.sort_by(|a, b| live_state_sub(b).cmp(&live_state_sub(a)).then(b.updated_ms.cmp(&a.updated_ms)));
        s.parent = parent_of[i].take();
        s
    }).collect()
}

// ── opening a conversation in its own app ──────────────────────────────────

fn claude_app_dir() -> PathBuf {
    if cfg!(windows) {
        std::env::var_os("APPDATA").map(PathBuf::from).unwrap_or_else(|| home().join("AppData").join("Roaming")).join("Claude")
    } else if cfg!(target_os = "macos") {
        home().join("Library").join("Application Support").join("Claude")
    } else {
        home().join(".config").join("Claude")
    }
}

pub(crate) fn safe_id(s: &str) -> bool {
    !s.is_empty() && s.len() <= 80 && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

impl Live {
    /// Claude desktop (Code tab) keeps one JSON per session that names the CLI session id it drives.
    fn desktop_sessions(&mut self) -> HashMap<String, DesktopSession> {
        let root = claude_app_dir().join("claude-code-sessions");
        let mut seen = HashSet::new();
        let mut out = HashMap::new();
        for acct in fs::read_dir(&root).into_iter().flatten().flatten() {
            for org in fs::read_dir(acct.path()).into_iter().flatten().flatten() {
                for f in fs::read_dir(org.path()).into_iter().flatten().flatten() {
                    let p = f.path();
                    let n = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                    if !(n.starts_with("local_") && n.ends_with(".json")) {
                        continue;
                    }
                    let Ok(mt) = f.metadata().and_then(|m| m.modified()) else { continue };
                    seen.insert(p.clone());
                    let fresh = matches!(self.desktop.get(&p), Some((t, _)) if *t == mt);
                    if !fresh {
                        let mut pairs = Vec::new();
                        if let Ok(v) = fs::read_to_string(&p).map(|t| serde_json::from_str::<Value>(&t)) {
                            if let Ok(v) = v {
                                let local = v.get("sessionId").and_then(Value::as_str).unwrap_or("");
                                if safe_id(local) && v.get("isArchived").and_then(Value::as_bool) != Some(true) {
                                    let d = DesktopSession {
                                        local_id: local.to_string(),
                                        title: v.get("title").and_then(Value::as_str).unwrap_or("").to_string(),
                                        focused_ms: v.get("lastFocusedAt").and_then(Value::as_f64).map(|x| x as i64),
                                    };
                                    for k in ["cliSessionId", "lastAssistantCliSessionId"] {
                                        if let Some(c) = v.get(k).and_then(Value::as_str) {
                                            pairs.push((c.to_string(), d.clone()));
                                        }
                                    }
                                }
                            }
                        }
                        self.desktop.insert(p.clone(), (mt, pairs));
                    }
                    for (c, d) in &self.desktop[&p].1 {
                        out.insert(c.clone(), d.clone());
                    }
                }
            }
        }
        self.desktop.retain(|p, _| seen.contains(p));
        out
    }

    /// Codex keeps per-thread read receipts in `state_<n>.sqlite` (`thread_read_receipts.first_unread_turn`).
    /// Opened read-only; any error just means "no app record".
    fn codex_read_receipts(&mut self) -> HashMap<String, bool> {
        let Some((db, sig)) = codex_state_db() else { return HashMap::new() };
        if let Some((old, map)) = &self.codex_receipts {
            if *old == sig {
                return map.clone();
            }
        }
        let mut map = HashMap::new();
        let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_NO_MUTEX;
        if let Ok(conn) = rusqlite::Connection::open_with_flags(&db, flags) {
            let _ = conn.busy_timeout(Duration::from_millis(200));
            if let Ok(mut st) = conn.prepare("SELECT thread_id, first_unread_turn IS NOT NULL FROM thread_read_receipts") {
                if let Ok(rows) = st.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, bool>(1)?))) {
                    for (id, unread) in rows.flatten() {
                        map.insert(id, unread);
                    }
                }
            }
        }
        self.codex_receipts = Some((sig, map.clone()));
        map
    }

    /// Rollout files of Codex threads updated in the last week. A thread resumed days later keeps writing to the
    /// rollout in the folder of the day it started, so the newest day folders alone miss it.
    fn codex_recent_rollouts(&mut self) -> Vec<PathBuf> {
        let Some((db, sig)) = codex_state_db() else { return Vec::new() };
        if let Some((old, v)) = &self.codex_active {
            if *old == sig {
                return v.clone();
            }
        }
        let root = codex_dir();
        let since = SystemTime::now().checked_sub(RECENT).and_then(|t| t.duration_since(SystemTime::UNIX_EPOCH).ok())
            .map(|d| d.as_millis() as i64).unwrap_or(0);
        let mut v = Vec::new();
        let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_NO_MUTEX;
        if let Ok(conn) = rusqlite::Connection::open_with_flags(&db, flags) {
            let _ = conn.busy_timeout(Duration::from_millis(200));
            if let Ok(mut st) = conn.prepare(
                "SELECT rollout_path FROM threads WHERE updated_at_ms >= ?1 ORDER BY updated_at_ms DESC LIMIT 60") {
                if let Ok(rows) = st.query_map([since], |r| r.get::<_, String>(0)) {
                    for p in rows.flatten().map(PathBuf::from) {
                        // only rollout logs inside Codex's own folder
                        let name_ok = p.file_name().and_then(|n| n.to_str())
                            .is_some_and(|n| n.starts_with("rollout-") && n.ends_with(".jsonl"));
                        if name_ok && p.starts_with(&root) && !p.components().any(|c| c.as_os_str() == "..") {
                            v.push(p);
                        }
                    }
                }
            }
        }
        self.codex_active = Some((sig, v.clone()));
        v
    }

    fn has_codex_app(&mut self) -> bool {
        *self.codex_app.get_or_insert_with(|| {
            if cfg!(target_os = "macos") {
                ["/Applications/ChatGPT.app", "/Applications/Codex.app"].iter().any(|p| Path::new(p).exists())
                    || home().join("Applications/ChatGPT.app").exists()
            } else {
                cfg!(windows) // the Windows app registers the codex: scheme too
            }
        })
    }

    /// Deep link for a conversation, built here from ids we read ourselves (never from the renderer).
    pub fn open_url(&mut self, tool: &str, id: &str) -> Option<String> {
        if !safe_id(id) {
            return None;
        }
        match tool {
            "claude" => self.desktop_sessions().get(id).map(|d| format!("claude://claude.ai/epitaxy/{}", d.local_id)),
            "codex" if self.has_codex_app() => Some(format!("codex://threads/{}", id)),
            _ => None,
        }
    }
}

/// Hands a fixed-scheme URL to the OS (no shell): `open` on macOS, the URL protocol handler on Windows.
pub fn open_in_os(url: &str) -> bool {
    if !(url.starts_with("claude://claude.ai/epitaxy/") || url.starts_with("codex://threads/")) {
        return false;
    }
    let mut cmd = if cfg!(target_os = "macos") {
        let mut c = std::process::Command::new("/usr/bin/open");
        c.arg(url);
        c
    } else if cfg!(windows) {
        let mut c = std::process::Command::new("rundll32.exe");
        c.arg("url.dll,FileProtocolHandler").arg(url);
        c
    } else {
        let mut c = std::process::Command::new("xdg-open");
        c.arg(url);
        c
    };
    cmd.stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
    cmd.spawn().is_ok()
}

// ── Codex ──────────────────────────────────────────────────────────────────

const CODEX_ASK_CALLS: [&str; 2] = ["request_user_input", "request_user_input_async"];
const CODEX_INJECTED: [&str; 6] = ["# AGENTS.md", "<environment_context", "<user_instructions", "<INSTRUCTIONS", "<permissions", "<turn_aborted"];

fn parse_codex(path: &Path, len: u64, titles: &HashMap<String, String>) -> Option<Parsed> {
    let name = path.file_name()?.to_string_lossy().into_owned();
    let stem = name.trim_end_matches(".jsonl");
    let id = if stem.len() >= 36 { stem[stem.len() - 36..].to_string() } else { stem.to_string() };
    let head = read_head(path);
    let sub = head.contains("\"thread_source\":\"subagent\"") || head.contains("\"thread_spawn\"");
    if sub {
        return Some(Parsed { session: empty(id, "codex"), skip: true, meta: Meta::default() });
    }
    let id = raw_str(&head, "id").filter(|s| s.len() == 36).map(str::to_string).unwrap_or(id);
    let cwd = raw_str(&head, "cwd").map(str::to_string);
    let tail = read_tail(path, len)?;
    let mut state = State::Idle;
    let mut waiting_for: Option<String> = None;
    let mut pending_ask: Option<String> = None;
    let mut ended: Option<i64> = None;
    let mut last_ts: Option<i64> = None;
    let mut seen_turn = false;
    let mut first_user: Option<String> = None;
    let mut limit: Option<LimitHit> = None;
    let mut sandbox: Option<String> = None;
    let mut boundary = false; // a turn started / ended inside the tail
    let mut window_reset: Option<i64> = None; // 5-hour window reset from the last rate-limit reading (fallback)
    for e in lines(&tail) {
        let ty = e.get("type").and_then(Value::as_str).unwrap_or("");
        if ty == "turn_context" {
            if let Some(sb) = e.pointer("/payload/sandbox_policy/type").and_then(Value::as_str) {
                sandbox = Some(sb.to_string());
            }
        }
        if let Some(r) = e.pointer("/payload/rate_limits/primary/resets_at").and_then(Value::as_i64) {
            window_reset = Some(r * 1000);
        }
        if ty == "event_msg" || ty == "response_item" {
            if let Some(ts) = e.get("timestamp").and_then(Value::as_str).and_then(iso_ms) {
                last_ts = Some(ts);
            }
        }
        let p = e.get("payload").cloned().unwrap_or(Value::Null);
        let pt = p.get("type").and_then(Value::as_str).unwrap_or("");
        match (ty, pt) {
            ("event_msg", "task_started") => {
                boundary = true;
                seen_turn = true;
                state = State::Running;
                ended = None;
                waiting_for = None;
                pending_ask = None;
                limit = None;
            }
            ("event_msg", "user_message") => {
                boundary = true;
                seen_turn = true;
                state = State::Running;
                ended = None;
                limit = None;
                if first_user.is_none() {
                    first_user = p.get("message").and_then(Value::as_str).map(str::to_string);
                }
            }
            ("event_msg", "task_complete") => {
                boundary = true;
                state = State::Done;
                ended = last_ts;
                waiting_for = None;
                pending_ask = None;
                if p.pointer("/error/codex_error_info").and_then(Value::as_str) == Some("usage_limit_exceeded") {
                    let text = p.pointer("/error/message").and_then(Value::as_str).unwrap_or("").to_string();
                    let at = last_ts.unwrap_or(0);
                    let resets = parse_reset(&text, at).or(window_reset.filter(|r| *r > at));
                    limit = Some(LimitHit { at_ms: at, resets_ms: resets, text: clip(&text, 200) });
                }
            }
            ("event_msg", "turn_aborted") => {
                boundary = true;
                state = State::Idle;
                waiting_for = None;
                pending_ask = None;
            }
            ("event_msg", t) if t.ends_with("approval_request") => {
                state = State::Waiting;
                waiting_for = Some(t.to_string());
            }
            ("response_item", "function_call") => {
                let n = p.get("name").and_then(Value::as_str).unwrap_or("");
                if CODEX_ASK_CALLS.contains(&n) {
                    state = State::Waiting;
                    waiting_for = Some(n.to_string());
                    pending_ask = p.get("call_id").and_then(Value::as_str).map(str::to_string);
                } else if state == State::Waiting && pending_ask.is_none() {
                    state = State::Running; // an approval was granted and work resumed
                    waiting_for = None;
                }
            }
            ("response_item", "function_call_output") => {
                let cid = p.get("call_id").and_then(Value::as_str);
                if pending_ask.is_some() && cid == pending_ask.as_deref() {
                    pending_ask = None;
                    state = State::Running;
                    waiting_for = None;
                }
            }
            ("event_msg", t) if state == State::Waiting && pending_ask.is_none()
                && (t.starts_with("exec_command") || t.starts_with("patch_apply")) => {
                state = State::Running;
                waiting_for = None;
            }
            _ => {}
        }
    }
    if !boundary && last_ts.is_some() && state == State::Idle {
        // work in the tail but neither its turn's start nor an end: one long turn still going (big tool outputs push
        // its start out of the tail); a stale file is set back to idle by the scan
        state = State::Running;
        seen_turn = true;
    }
    if limit.is_some() && sandbox.is_none() {
        // the sandbox is written with each turn's context, which a long turn leaves far before the tail; a resume needs it
        sandbox = last_raw_str(path, "\"sandbox_policy\":{\"type\":\"");
    }
    let title = titles.get(&id).cloned().or_else(|| first_user.filter(|t| !CODEX_INJECTED.iter().any(|p| t.starts_with(p))))
        .or_else(|| first_codex_prompt(&head)).unwrap_or_default();
    if !seen_turn && title.is_empty() && limit.is_none() {
        return Some(Parsed { session: empty(id, "codex"), skip: true, meta: Meta::default() });
    }
    Some(Parsed {
        session: LiveSession {
            id,
            tool: "codex",
            title: clip(&title, 140),
            project: cwd.as_deref().map(project_of).unwrap_or_default(),
            state,
            updated_ms: last_ts.unwrap_or(0),
            ended_ms: ended,
            waiting_for,
            openable: false,
            app_read: None,
            subs: Vec::new(),
            parent: None,
            limit,
            resume: None,
        },
        skip: false,
        meta: Meta {
            perm: sandbox,
            origin: None,
            started_ms: raw_str(&head, "timestamp").and_then(iso_ms),
            cwd: cwd.clone(),
            headless: head.contains("\"originator\":\"codex_exec\""),
            path: path.to_path_buf(),
            needle: first_codex_prompt(&head).and_then(|p| needle(&p)),
        },
    })
}

/// The string value right after the last occurrence of `prefix` in a file, read backwards in 1 MB steps (only for a
/// conversation stopped on the limit, so rarely).
fn last_raw_str(path: &Path, prefix: &str) -> Option<String> {
    let mut f = fs::File::open(path).ok()?;
    let len = f.metadata().ok()?.len();
    let p = prefix.as_bytes();
    let step: u64 = 1 << 20;
    let mut end = len;
    while end > 0 {
        let start = end.saturating_sub(step);
        f.seek(SeekFrom::Start(start)).ok()?;
        let mut buf = vec![0u8; (end - start) as usize + if end < len { 256 } else { 0 }];
        let n = f.read(&mut buf).ok()?;
        buf.truncate(n);
        if let Some(i) = buf.windows(p.len()).rposition(|w| w == p) {
            let rest = &buf[i + p.len()..];
            let j = rest.iter().position(|&b| b == b'"')?;
            return String::from_utf8(rest[..j].to_vec()).ok();
        }
        end = start;
    }
    None
}

fn first_codex_prompt(head: &str) -> Option<String> {
    for e in lines(head) {
        if e.pointer("/payload/type").and_then(Value::as_str) == Some("user_message") {
            if let Some(m) = e.pointer("/payload/message").and_then(Value::as_str) {
                if !m.trim().is_empty() {
                    return Some(m.to_string());
                }
            }
        }
    }
    None
}

fn load_codex_titles(codex: &Path, cached: &mut Option<(SystemTime, HashMap<String, String>)>) -> HashMap<String, String> {
    let p = codex.join("session_index.jsonl");
    let mt = fs::metadata(&p).and_then(|m| m.modified()).ok();
    if let (Some(mt), Some((t, map))) = (mt, cached.as_ref()) {
        if *t == mt {
            return map.clone();
        }
    }
    let mut map = HashMap::new();
    if let Ok(text) = fs::read_to_string(&p) {
        for e in lines(&text) {
            if let (Some(id), Some(n)) = (e.get("id").and_then(Value::as_str), e.get("thread_name").and_then(Value::as_str)) {
                map.insert(id.to_string(), n.to_string()); // later lines win (renames)
            }
        }
    }
    if let Some(mt) = mt {
        *cached = Some((mt, map.clone()));
    }
    map
}

// ── discovery ──────────────────────────────────────────────────────────────

fn claude_dir() -> PathBuf {
    std::env::var_os("CLAUDE_CONFIG_DIR").filter(|v| !v.is_empty()).map(PathBuf::from).unwrap_or_else(|| home().join(".claude"))
}

fn codex_dir() -> PathBuf {
    std::env::var_os("CODEX_HOME").filter(|v| !v.is_empty()).map(PathBuf::from).unwrap_or_else(|| home().join(".codex"))
}

/// Newest `state_<n>.sqlite` in the Codex folder and its (db, wal) modification times.
fn codex_state_db() -> Option<(PathBuf, Vec<Option<SystemTime>>)> {
    let mut dbs: Vec<(u32, PathBuf)> = fs::read_dir(codex_dir()).into_iter().flatten().flatten().filter_map(|e| {
        let n = e.file_name().to_string_lossy().into_owned();
        let v = n.strip_prefix("state_")?.strip_suffix(".sqlite")?.parse::<u32>().ok()?;
        Some((v, e.path()))
    }).collect();
    dbs.sort();
    let (_, db) = dbs.pop()?;
    let mtime = |p: PathBuf| fs::metadata(p).and_then(|m| m.modified()).ok();
    let sig = vec![mtime(db.clone()), mtime(db.with_extension("sqlite-wal"))];
    Some((db, sig))
}

fn recent_files(now: SystemTime, codex_extra: &[PathBuf]) -> Vec<(PathBuf, &'static str, u64, SystemTime)> {
    let mut out = Vec::new();
    let fresh = |m: &fs::Metadata| m.modified().ok().filter(|t| now.duration_since(*t).map(|d| d < RECENT).unwrap_or(true));
    if let Ok(projects) = fs::read_dir(claude_dir().join("projects")) {
        for pd in projects.flatten() {
            if let Ok(files) = fs::read_dir(pd.path()) {
                for f in files.flatten() {
                    let p = f.path();
                    if p.extension().and_then(|e| e.to_str()) != Some("jsonl") {
                        continue;
                    }
                    if let Ok(m) = f.metadata() {
                        if let Some(t) = fresh(&m) {
                            out.push((p, "claude", m.len(), t));
                        }
                    }
                }
            }
        }
    }
    // Codex: only the newest day folders (sessions/YYYY/MM/DD).
    let mut days: Vec<PathBuf> = Vec::new();
    let sessions = codex_dir().join("sessions");
    let sorted = |p: &Path| -> Vec<PathBuf> {
        let mut v: Vec<PathBuf> = fs::read_dir(p).map(|r| r.flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect()).unwrap_or_default();
        v.sort();
        v.reverse();
        v
    };
    'outer: for y in sorted(&sessions) {
        for m in sorted(&y) {
            for d in sorted(&m) {
                days.push(d);
                if days.len() >= 8 {
                    break 'outer;
                }
            }
        }
    }
    for d in days {
        if let Ok(files) = fs::read_dir(&d) {
            for f in files.flatten() {
                let p = f.path();
                let n = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if !(n.starts_with("rollout-") && n.ends_with(".jsonl")) {
                    continue;
                }
                if let Ok(m) = f.metadata() {
                    if let Some(t) = fresh(&m) {
                        out.push((p, "codex", m.len(), t));
                    }
                }
            }
        }
    }
    for p in codex_extra {
        if out.iter().any(|(q, ..)| q == p) {
            continue;
        }
        if let Ok(m) = fs::metadata(p) {
            if let Some(t) = fresh(&m) {
                out.push((p.clone(), "codex", m.len(), t));
            }
        }
    }
    out.sort_by(|a, b| b.3.cmp(&a.3));
    out.truncate(CANDIDATES);
    out
}

impl Live {
    /// Conversations stopped on the usage limit, from the last scan.
    pub fn limited(&self) -> Vec<LimitTarget> {
        self.limited.clone()
    }

    /// Claude subagents of a conversation that are still working: `<session>/subagents/agent-*.jsonl` changed in
    /// the last RUNNING_STALE, its own log in a running/waiting turn, and no task notification for it in the parent
    /// log yet. Only directory entries are read unless such a log changed.
    fn claude_agents(&mut self, parent: &Path, parent_len: u64, now: SystemTime) -> Vec<LiveSub> {
        let dir = parent.with_extension("").join("subagents");
        let Ok(rd) = fs::read_dir(&dir) else { return Vec::new() };
        let mut out = Vec::new();
        for f in rd.flatten() {
            let p = f.path();
            let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
            let Some(agent_id) = name.strip_prefix("agent-").and_then(|n| n.strip_suffix(".jsonl")) else { continue };
            let Ok(m) = f.metadata() else { continue };
            let Ok(mtime) = m.modified() else { continue };
            if now.duration_since(mtime).map(|d| d > RUNNING_STALE).unwrap_or(false) {
                self.agent_cache.remove(&p);
                continue;
            }
            let (state, updated) = match self.agent_cache.get(&p) {
                Some((l, t, st, u)) if *l == m.len() && *t == mtime => (*st, *u),
                _ => {
                    let Some(ps) = parse_claude(&p, m.len()) else { continue };
                    self.agent_cache.insert(p.clone(), (m.len(), mtime, ps.session.state, ps.session.updated_ms));
                    (ps.session.state, ps.session.updated_ms)
                }
            };
            if !matches!(state, State::Running | State::Waiting) {
                continue;
            }
            let (seen, done) = self.agent_reported.get(agent_id).copied().unwrap_or((0, false));
            let done = done || (parent_len > seen && contains_from(parent, seen, &agent_note(agent_id)));
            self.agent_reported.insert(agent_id.to_string(), (parent_len, done));
            if done {
                continue;
            }
            out.push(LiveSub { id: agent_id.to_string(), tool: "claude", title: agent_title(&p), state, updated_ms: updated, kind: "agent" });
        }
        out
    }

    /// Most recently active conversations, newest first.
    pub fn scan(&mut self, limit: usize) -> Vec<LiveSession> {
        let now = SystemTime::now();
        let extra = self.codex_recent_rollouts();
        let files = recent_files(now, &extra);
        let before = self.codex_titles.as_ref().map(|x| x.0);
        let titles = load_codex_titles(&codex_dir(), &mut self.codex_titles);
        if self.codex_titles.as_ref().map(|x| x.0) != before {
            self.cache.retain(|_, (_, _, p)| p.session.tool != "codex"); // renamed threads re-read their title
        }
        let desktop = self.desktop_sessions();
        let codex_app = self.has_codex_app();
        let receipts = self.codex_read_receipts();
        let mut out = Vec::new();
        let mut keep: HashSet<PathBuf> = HashSet::new();
        for (path, tool, len, mtime) in files {
            keep.insert(path.clone());
            let parsed = match self.cache.get(&path) {
                Some((l, t, p)) if *l == len && *t == mtime => Some(p.clone()),
                _ => {
                    let p = if tool == "claude" { parse_claude(&path, len) } else { parse_codex(&path, len, &titles) };
                    if let Some(p) = &p {
                        self.cache.insert(path.clone(), (len, mtime, p.clone()));
                    }
                    p
                }
            };
            let Some(p) = parsed else { continue };
            if p.skip {
                continue;
            }
            let mut meta = p.meta;
            let mut s = p.session;
            let age = now.duration_since(mtime).unwrap_or_default(); // a running agent keeps writing the file
            if s.updated_ms == 0 {
                continue; // no message in the tail: nothing to show as recent activity
            }
            if s.tool == "claude" {
                if let Some(d) = desktop.get(&s.id) {
                    s.openable = true;
                    meta.headless = false; // the user opened it in the Claude app
                    s.app_read = match (d.focused_ms, s.ended_ms) {
                        (Some(f), Some(e)) => Some(f >= e),
                        (None, Some(_)) => Some(false),
                        _ => None,
                    };
                    if !d.title.is_empty() {
                        s.title = clip(&d.title, 140); // the name shown in the Claude app
                    }
                }
            } else {
                s.openable = codex_app;
                s.app_read = receipts.get(&s.id).map(|unread| !unread);
            }
            s.state = match s.state {
                State::Running if age > RUNNING_STALE => State::Idle,
                State::Waiting if age > WAITING_STALE => State::Idle,
                st => st,
            };
            if s.tool == "claude" {
                s.subs = self.claude_agents(&path, len, now);
            }
            out.push((s, meta));
        }
        self.cache.retain(|p, _| keep.contains(p));
        self.limited = out.iter().filter(|(s, m)| !m.headless && s.limit.is_some()).map(|(s, m)| LimitTarget {
            tool: s.tool, id: s.id.clone(), title: s.title.clone(), limit: s.limit.clone().unwrap(),
            desktop: s.tool == "claude" && s.openable, path: m.path.clone(), cwd: m.cwd.clone(), perm: m.perm.clone(),
        }).collect();
        let mut out = nest(out, &mut self.links);
        // Newest conversation first by its last message, not by file time (opening a chat touches the file).
        out.sort_by(|a, b| b.updated_ms.cmp(&a.updated_ms));
        out.truncate(limit);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn write(dir: &Path, name: &str, lines: &[&str]) -> PathBuf {
        fs::create_dir_all(dir).unwrap();
        let p = dir.join(name);
        let mut f = fs::File::create(&p).unwrap();
        for l in lines {
            writeln!(f, "{}", l).unwrap();
        }
        p
    }

    fn tmp(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("tc-live-{}-{}", tag, std::process::id()));
        let _ = fs::remove_dir_all(&d);
        d
    }

    #[test]
    fn deep_links_only_for_safe_ids_and_known_schemes() {
        assert!(safe_id("local_9d3ef435-b3f3-4aac-aa1c-e7cdfa39c611"));
        assert!(!safe_id("x/../y") && !safe_id("a b") && !safe_id(""));
        assert!(!open_in_os("https://example.com"));
        assert!(!open_in_os("file:///etc/passwd"));
        let mut l = Live::default();
        assert_eq!(l.open_url("claude", "../etc"), None);
        assert_eq!(l.open_url("antigravity", "abc"), None);
    }

    #[test]
    fn codex_read_receipts_from_state_db() {
        let d = tmp("receipts");
        fs::create_dir_all(&d).unwrap();
        let conn = rusqlite::Connection::open(d.join("state_5.sqlite")).unwrap();
        conn.execute_batch("CREATE TABLE thread_read_receipts (thread_id TEXT, first_unread_turn TEXT, revision TEXT, last_published_turn TEXT);
            INSERT INTO thread_read_receipts VALUES ('read-1', NULL, 'r', 't1'), ('unread-1', 't2', 'r', 't2');").unwrap();
        drop(conn);
        // threads resumed later keep writing to the rollout in their start-day folder; the state DB points to it
        let now_ms = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap().as_millis() as i64;
        let old_day = d.join("sessions/2026/10/20/rollout-2026-10-20T13-04-47-aaaa.jsonl");
        let conn = rusqlite::Connection::open(d.join("state_5.sqlite")).unwrap();
        conn.execute_batch("CREATE TABLE threads (id TEXT, rollout_path TEXT, updated_at_ms INTEGER);").unwrap();
        conn.execute("INSERT INTO threads VALUES ('a', ?1, ?2), ('b', '/tmp/elsewhere/rollout-x.jsonl', ?2), ('c', ?3, ?4)",
            rusqlite::params![old_day.to_string_lossy(), now_ms, d.join("sessions/2026/09/01/rollout-old.jsonl").to_string_lossy(), now_ms - 30 * 86_400_000]).unwrap();
        drop(conn);
        std::env::set_var("CODEX_HOME", &d);
        let mut live = Live::default();
        let map = live.codex_read_receipts();
        let recent = live.codex_recent_rollouts();
        std::env::remove_var("CODEX_HOME");
        assert_eq!(map.get("read-1"), Some(&false));
        assert_eq!(map.get("unread-1"), Some(&true));
        assert_eq!(recent, vec![old_day]);   // outside Codex's folder and month-old threads are left out
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn iso_parses_utc() {
        assert_eq!(iso_ms("1970-01-01T00:00:01.250Z"), Some(1250));
        assert_eq!(iso_ms("2026-11-03T23:50:01.748Z"), Some(1_793_749_801_748));
    }

    #[test]
    fn claude_states() {
        let d = tmp("claude");
        let len = |p: &Path| fs::metadata(p).unwrap().len();
        let done = write(&d, "done.jsonl", &[
            r#"{"type":"custom-title","customTitle":"Fix the build"}"#,
            r#"{"type":"user","timestamp":"2026-11-03T10:00:00Z","cwd":"/Users/x/dev/app/src","message":{"role":"user","content":"go"}}"#,
            r#"{"type":"assistant","timestamp":"2026-11-03T10:00:05Z","message":{"stop_reason":"end_turn","content":[{"type":"text","text":"ok"}]}}"#,
        ]);
        let p = parse_claude(&done, len(&done)).unwrap();
        assert_eq!((p.session.state, p.session.title.as_str(), p.session.project.as_str()), (State::Done, "Fix the build", "app"));
        assert_eq!(p.session.updated_ms, iso_ms("2026-11-03T10:00:05Z").unwrap());

        // Opening the chat later appends metadata with a newer timestamp: it must not count as activity.
        let opened = write(&d, "opened.jsonl", &[
            r#"{"type":"user","timestamp":"2026-11-03T10:00:00Z","message":{"role":"user","content":"go"}}"#,
            r#"{"type":"assistant","timestamp":"2026-11-03T10:00:05Z","message":{"stop_reason":"end_turn","content":[]}}"#,
            r#"{"type":"attachment","timestamp":"2026-11-20T08:00:00Z","attachment":{}}"#,
            r#"{"type":"user","isMeta":true,"timestamp":"2026-11-20T08:00:01Z","message":{"role":"user","content":"<caveat>"}}"#,
            r#"{"type":"custom-title","customTitle":"Old chat"}"#,
        ]);
        assert_eq!(parse_claude(&opened, len(&opened)).unwrap().session.updated_ms, iso_ms("2026-11-03T10:00:05Z").unwrap());
        assert!(p.session.ended_ms.is_some());

        let ask = write(&d, "ask.jsonl", &[
            r#"{"type":"user","timestamp":"2026-11-03T10:00:00Z","message":{"role":"user","content":"plan it"}}"#,
            r#"{"type":"assistant","timestamp":"2026-11-03T10:00:05Z","message":{"stop_reason":"tool_use","content":[{"type":"tool_use","id":"t1","name":"AskUserQuestion","input":{}}]}}"#,
        ]);
        let p = parse_claude(&ask, len(&ask)).unwrap();
        assert_eq!((p.session.state, p.session.waiting_for.as_deref()), (State::Waiting, Some("AskUserQuestion")));
        assert_eq!(p.session.title, "plan it");

        let run = write(&d, "run.jsonl", &[
            r#"{"type":"user","timestamp":"2026-11-03T10:00:00Z","message":{"role":"user","content":"plan it"}}"#,
            r#"{"type":"assistant","timestamp":"2026-11-03T10:00:05Z","message":{"stop_reason":"tool_use","content":[{"type":"tool_use","id":"t1","name":"AskUserQuestion","input":{}}]}}"#,
            r#"{"type":"user","timestamp":"2026-11-03T10:01:00Z","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"t1","content":"A"}]}}"#,
            r#"{"type":"assistant","timestamp":"2026-11-03T10:01:05Z","message":{"stop_reason":"tool_use","content":[{"type":"tool_use","id":"t2","name":"Bash","input":{}}]}}"#,
        ]);
        assert_eq!(parse_claude(&run, len(&run)).unwrap().session.state, State::Running);

        let stop = write(&d, "stop.jsonl", &[
            r#"{"type":"user","timestamp":"2026-11-03T10:00:00Z","message":{"role":"user","content":"go"}}"#,
            r#"{"type":"user","timestamp":"2026-11-03T10:00:09Z","message":{"role":"user","content":[{"type":"text","text":"[Request interrupted by user]"}]}}"#,
        ]);
        assert_eq!(parse_claude(&stop, len(&stop)).unwrap().session.state, State::Idle);
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn codex_states_and_subagents() {
        let d = tmp("codex");
        let len = |p: &Path| fs::metadata(p).unwrap().len();
        let titles: HashMap<String, String> = [("01a00000-0000-7000-8000-000000000001".to_string(), "Named thread".to_string())].into();
        let meta = r#"{"type":"session_meta","timestamp":"2026-11-03T10:00:00Z","payload":{"id":"01a00000-0000-7000-8000-000000000001","cwd":"/Users/x/dev/api"}}"#;
        let f = write(&d, "rollout-2026-11-03T10-00-00-01a00000-0000-7000-8000-000000000001.jsonl", &[
            meta,
            r#"{"type":"event_msg","timestamp":"2026-11-03T10:00:01Z","payload":{"type":"task_started"}}"#,
            r#"{"type":"response_item","timestamp":"2026-11-03T10:00:02Z","payload":{"type":"function_call","name":"request_user_input","call_id":"c1"}}"#,
        ]);
        let p = parse_codex(&f, len(&f), &titles).unwrap();
        assert_eq!((p.session.state, p.session.title.as_str(), p.session.project.as_str()), (State::Waiting, "Named thread", "api"));

        let g = write(&d, "rollout-2026-11-03T11-00-00-01a00000-0000-7000-8000-000000000002.jsonl", &[
            r#"{"type":"session_meta","timestamp":"2026-11-03T11:00:00Z","payload":{"id":"01a00000-0000-7000-8000-000000000002","cwd":"/w"}}"#,
            r#"{"type":"event_msg","timestamp":"2026-11-03T11:00:01Z","payload":{"type":"user_message","message":"Fix tests"}}"#,
            r#"{"type":"event_msg","timestamp":"2026-11-03T11:00:01Z","payload":{"type":"task_started"}}"#,
            r#"{"type":"event_msg","timestamp":"2026-11-03T11:05:00Z","payload":{"type":"task_complete"}}"#,
        ]);
        let p = parse_codex(&g, len(&g), &titles).unwrap();
        assert_eq!((p.session.state, p.session.title.as_str()), (State::Done, "Fix tests"));

        let s = write(&d, "rollout-2026-11-03T12-00-00-01a00000-0000-7000-8000-000000000003.jsonl", &[
            r#"{"type":"session_meta","payload":{"id":"01a00000-0000-7000-8000-000000000003","thread_source":"subagent"}}"#,
        ]);
        assert!(parse_codex(&s, len(&s), &titles).unwrap().skip);
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn codex_long_turn_stopped_on_the_limit_is_still_limited() {
        // one long turn: its start, the prompt and any title fall out of the tail; only the stop is left
        let d = tmp("codex-long");
        let filler = format!(r#"{{"type":"event_msg","timestamp":"2026-11-03T10:00:02Z","payload":{{"type":"token_count","pad":"{}"}}}}"#, "x".repeat(4000));
        let mut lines = vec![
            r#"{"type":"session_meta","timestamp":"2026-11-03T10:00:00Z","payload":{"id":"01a00000-0000-7000-8000-000000000009","cwd":"/w"}}"#.to_string(),
            r#"{"type":"event_msg","timestamp":"2026-11-03T10:00:01Z","payload":{"type":"task_started"}}"#.to_string(),
        ];
        lines.extend(std::iter::repeat(filler).take((TAIL_BYTES as usize + HEAD_BYTES) / 4000 + 4));
        // still going: no start or end of its turn left in the tail, only work → running
        let refs: Vec<&str> = lines.iter().map(String::as_str).collect();
        let g = write(&d, "rollout-2026-11-03T10-00-00-01a00000-0000-7000-8000-000000000008.jsonl", &refs);
        let p = parse_codex(&g, fs::metadata(&g).unwrap().len(), &HashMap::new()).unwrap();
        assert!(!p.skip);
        assert_eq!(p.session.state, State::Running);
        lines.push(r#"{"type":"event_msg","timestamp":"2026-11-03T10:30:00Z","payload":{"type":"task_complete","error":{"message":"You've hit your usage limit. Try again at 5:24 AM.","codex_error_info":"usage_limit_exceeded"}}}"#.to_string());
        let refs: Vec<&str> = lines.iter().map(String::as_str).collect();
        let f = write(&d, "rollout-2026-11-03T10-00-00-01a00000-0000-7000-8000-000000000009.jsonl", &refs);
        let p = parse_codex(&f, fs::metadata(&f).unwrap().len(), &HashMap::new()).unwrap();
        assert!(!p.skip);
        let hit = p.session.limit.clone().expect("the stop is seen");
        let t = LimitTarget { tool: "codex", id: p.session.id.clone(), title: String::new(), limit: hit, desktop: false,
            path: f.clone(), cwd: None, perm: None };
        assert!(still_limited(&t));
        let _ = fs::remove_dir_all(&d);
    }
}

#[cfg(test)]
mod real {
    /// `cargo test real_logs -- --ignored --nocapture` prints the live list for this machine.
    #[test]
    #[ignore]
    fn real_logs() {
        let mut l = super::Live::default();
        let t = std::time::Instant::now();
        let a = l.scan(14);
        let cold = t.elapsed();
        let t = std::time::Instant::now();
        let _ = l.scan(14);
        println!("cold {:?} warm {:?}", cold, t.elapsed());
        for s in a {
            let url = l.open_url(s.tool, &s.id);
            println!("{:8?} {:6} {:16} open={} {} {} parent={:?}", s.state, s.tool, s.project, s.openable, &s.id[..8], s.title.chars().take(40).collect::<String>(), s.parent);
            for c in &s.subs { println!("      └ {} {:?} {} {}", c.kind, c.state, &c.id[..8], c.title.chars().take(40).collect::<String>()); }
            let _ = url;
        }
        if let Ok(dump) = std::env::var("TC_LIVE_DUMP") {
            let mut l2 = super::Live::default();
            let all = l2.scan(14);
            let _ = std::fs::write(dump, serde_json::to_string(&all).unwrap());
        }
        for t in l.limited() {
            let fmt = |ms: i64| { use chrono::TimeZone; chrono::Local.timestamp_millis_opt(ms).single().map(|d| d.format("%d %H:%M").to_string()).unwrap_or_default() };
            println!("LIMIT {} {} kesildi {} yenilenir {} masaüstü={} izin={:?} cwd={:?} · {}", t.tool, &t.id[..8], fmt(t.limit.at_ms),
                     t.limit.resets_ms.map(fmt).unwrap_or("?".into()), t.desktop, t.perm, t.cwd, t.title.chars().take(40).collect::<String>());
        }
    }
}


#[cfg(test)]
mod nest_tests {
    use super::*;

    fn sess(id: &str, state: State, updated: i64, openable: bool, project: &str) -> LiveSession {
        let mut s = empty(id.into(), "claude");
        s.state = state;
        s.updated_ms = updated;
        s.openable = openable;
        s.project = project.into();
        s.title = id.into();
        s
    }
    fn meta(origin: &str, started: i64, cwd: &str, headless: bool) -> Meta {
        Meta { origin: Some(origin.into()), started_ms: Some(started), cwd: Some(cwd.into()), headless, ..Default::default() }
    }

    #[test]
    fn finished_runs_and_copies_nest_under_their_conversation() {
        let out = vec![
            (sess("main", State::Done, 10_000, true, "app"), meta("o1", 1_000, "/dev/app", false)),
            (sess("copy", State::Done, 9_000, false, "app"), meta("o1", 1_000, "/dev/app", false)),
            (sess("fork", State::Done, 9_500, true, "app"), meta("o1", 1_000, "/dev/app", false)),
            (sess("run", State::Done, 9_950, false, "app-ork-A"), meta("o2", 9_900, "/dev/app-ork-A", true)),
            (sess("live-run", State::Running, 10_100, false, "app"), meta("o3", 9_990, "/dev/app", true)),
            (sess("orphan", State::Done, 300_500, false, "x"), meta("o4", 300_000, "/tmp/x", true)),
        ];
        let mut links = HashMap::new();
        let got = nest(out, &mut links);
        let ids: Vec<&str> = got.iter().map(|s| s.id.as_str()).collect();
        assert_eq!(ids, vec!["main", "fork"]); // input order; scan sorts later
        let main = &got[0];
        let subs: Vec<(&str, &str)> = main.subs.iter().map(|x| (x.id.as_str(), x.kind)).collect();
        // a running run nests too (busy first), and the finished parent shows as running while it works
        assert_eq!(subs, vec![("live-run", "run"), ("run", "run"), ("copy", "copy")]);
        assert_eq!(main.state, State::Running);
        assert_eq!(main.updated_ms, 10_100);
        assert_eq!(got[1].state, State::Done);
    }

    #[test]
    fn background_subagent_keeps_its_conversation_running() {
        let d = std::env::temp_dir().join(format!("tc-live-agents-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        let write = |dir: &Path, name: &str, lines: &[&str]| -> PathBuf {
            fs::create_dir_all(dir).unwrap();
            let p = dir.join(name);
            fs::write(&p, lines.iter().map(|l| format!("{l}\n")).collect::<String>()).unwrap();
            p
        };
        let asst_end = r#"{"type":"assistant","timestamp":"2026-11-13T10:00:05.000Z","message":{"role":"assistant","stop_reason":"end_turn","content":[{"type":"text","text":"review continues"}]}}"#;
        let user = r#"{"type":"user","timestamp":"2026-11-13T10:00:00.000Z","cwd":"/dev/app","message":{"role":"user","content":"go"}}"#;
        let parent = write(&d, "p1.jsonl", &[user, asst_end]);
        let sub = d.join("p1").join("subagents");
        let busy = r#"{"type":"assistant","timestamp":"2026-11-13T10:01:00.000Z","message":{"role":"assistant","stop_reason":"tool_use","content":[{"type":"tool_use","id":"t1","name":"Bash","input":{}}]}}"#;
        write(&sub, "agent-aaa.jsonl", &[user, busy]);
        fs::write(sub.join("agent-aaa.meta.json"), r#"{"agentType":"orkestra-inceleme","description":"Critical review"}"#).unwrap();
        write(&sub, "agent-bbb.jsonl", &[user, busy]);   // stopped: the parent got its notification
        write(&sub, "agent-ccc.jsonl", &[user, asst_end]);   // finished
        let mut l = Live::default();
        let len = |p: &Path| fs::metadata(p).unwrap().len();
        let got = l.claude_agents(&parent, len(&parent), SystemTime::now());
        let ids: Vec<(&str, &str)> = got.iter().map(|x| (x.id.as_str(), x.title.as_str())).collect();
        assert!(ids.contains(&("aaa", "Critical review")) && ids.contains(&("bbb", "subagent")) && ids.len() == 2);
        let note = r#"{"type":"user","timestamp":"2026-11-13T10:02:00.000Z","message":{"role":"user","content":"<task-notification>\n<task-id>bbb</task-id>\n<status>stopped</status>"}}"#;
        let parent = write(&d, "p1.jsonl", &[user, asst_end, note]);
        let got = l.claude_agents(&parent, len(&parent), SystemTime::now());
        assert_eq!(got.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(), vec!["aaa"]);
        let mut s = sess("p1", State::Done, 5_000, true, "app");
        promote(&mut s, &got);
        assert_eq!(s.state, State::Running);
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn needle_is_a_literal_prompt_piece() {
        assert_eq!(needle("Read tool ile test/media/hls2 \"x\"").as_deref(), Some("Read tool ile test/media/hls2"));
        assert_eq!(needle("kısa"), None);
    }
}
