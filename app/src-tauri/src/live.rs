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
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde::Serialize;
use serde_json::Value;

const TAIL_BYTES: u64 = 384 * 1024;
const HEAD_BYTES: usize = 96 * 1024;
/// How far into a Codex log its first prompt is looked for.
const PROMPT_SCAN: u64 = 1024 * 1024;
const RECENT: Duration = Duration::from_secs(7 * 86_400);
const RUNNING_STALE: Duration = Duration::from_secs(20 * 60);
const WAITING_STALE: Duration = Duration::from_secs(24 * 3600);
const CANDIDATES: usize = 80; // per tool: hundreds of one tool's runs must not push the others out
const TURN_SCAN: u64 = 64 * 1024 * 1024;
/// A conversation cut off by a lost connection longer ago than this is left alone: the user has moved on.
pub const NET_STOP_MAX: Duration = Duration::from_secs(24 * 3600);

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
    /// When the user last sent input (start of the current / last turn); None when it is outside the read tail.
    pub turn_ms: Option<i64>,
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
    /// The user approved this conversation (in the modes that ask): it continues after each later stop too.
    pub auto_resume: bool,
    /// Started by another agent or script, not by the user (no notifications for it).
    #[serde(skip)]
    pub headless: bool,
}

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct LimitHit {
    /// "limit" = the usage limit; "net" = the connection to the provider was lost and the tool gave up
    pub kind: &'static str,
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
    /// Claude app deep link of the conversation (desktop sessions only)
    app_url: Option<String>,
    /// Claude sessions this one continues (`derived-from` via compact / fork): the Claude app carries a compacted
    /// conversation on under a new session id without copying its lines
    derived: Vec<String>,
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
    agent_reported: HashMap<String, (u64, Option<i64>)>,
    /// background command outputs no process holds any more
    ended_tasks: HashSet<PathBuf>,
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
    /// the conversation in the Claude app (`claude://…`): opened there, the app sends its own follow-up
    pub app_url: Option<String>,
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
    f.take(len - start).read_to_end(&mut buf).ok()?;
    // Only consume the snapshot we stat'ed, even if another writer is appending.
    let first = if start == 0 { 0 } else { buf.iter().position(|&b| b == b'\n').map_or(buf.len(), |i| i + 1) };
    Some(String::from_utf8_lossy(&buf[first..]).into_owned())
}

/// Time of the last user input in a log, read backwards past the tail (long turns push the prompt out of it).
/// Bounded to TURN_SCAN bytes. The result is cached with the parsed session, never separately.
fn last_turn_ms(path: &Path, len: u64, tool: &str) -> Option<i64> {
    const CHUNK: u64 = 1 << 20;
    let mut f = fs::File::open(path).ok()?;
    let mut end = len;
    let mut carry: Vec<u8> = Vec::new();
    let mut reply = None;
    while end > 0 && len - end < TURN_SCAN {
        let start = end.saturating_sub(CHUNK);
        let mut buf = vec![0u8; (end - start) as usize];
        f.seek(SeekFrom::Start(start)).ok()?;
        f.read_exact(&mut buf).ok()?;
        // A single tool output may span many chunks. Accumulate its fragments backwards
        // and assemble it only once instead of copying the whole suffix on every read.
        let mut parts = buf.rsplit(|&b| b == b'\n').peekable();
        while let Some(part) = parts.next() {
            if start > 0 && parts.peek().is_none() {
                carry.extend(part.iter().rev());
                break;
            }
            let line = if carry.is_empty() { part } else {
                carry.extend(part.iter().rev());
                carry.reverse();
                &carry[..]
            };
            if let Some(t) = turn_line(line, tool, &mut reply) {
                return t;
            }
            carry.clear();
        }
        end = start;
    }
    None
}

/// None continues the backwards search. Some(None) stops at a queued resume without a reply.
fn turn_line(line: &[u8], tool: &str, reply: &mut Option<i64>) -> Option<Option<i64>> {
    let raw = std::str::from_utf8(line).ok()?;
    if tool == "claude" {
        if !raw.contains("\"user\"") && !raw.contains("\"assistant\"") {
            return None;
        }
        let e: Value = serde_json::from_slice(line).ok()?;
        let flag = |k: &str| e.get(k).and_then(Value::as_bool) == Some(true);
        if e.get("type").and_then(Value::as_str) == Some("assistant") {
            // Walking backwards: the earliest successful reply after a stop is our
            // fallback when the app resumed without recording a new user prompt.
            if flag("isApiErrorMessage") {
                return match e.get("error").and_then(Value::as_str) {
                    Some("rate_limit" | "authentication_failed") => reply.map(Some),
                    _ if claude_net_stop(&e).is_some() => reply.map(Some),
                    _ => None,
                };
            }
            *reply = e.get("timestamp").and_then(Value::as_str).and_then(iso_ms);
            return None;
        }
        if e.get("type").and_then(Value::as_str) != Some("user") || flag("isMeta") || flag("isCompactSummary") || raw.contains("\"tool_use_id\"") {
            return None;
        }
        let text = claude_user_text(e.pointer("/message/content")?)?;
        let t = text.trim_start();
        if t.is_empty() || t.starts_with("[Request interrupted by user") || t.starts_with("<local-command-stdout>") || is_notification(&e, t) {
            return None;
        }
        e.get("timestamp").and_then(Value::as_str).and_then(iso_ms).map(Some)
    } else {
        if !["\"task_started\"", "\"user_message\"", "\"user\"", "\"item_completed\"", "\"reasoning\"",
             "\"assistant\"", "\"function_call\"", "\"custom_tool_call\"", "\"token_usage_record\""]
            .iter().any(|s| raw.contains(s)) {
            return None;
        }
        let e: Value = serde_json::from_slice(line).ok()?;
        let ty = e.get("type")?.as_str()?;
        let p = e.get("payload")?;
        let pt = p.get("type").and_then(Value::as_str).unwrap_or("");
        let ts = e.get("timestamp")?.as_str().and_then(iso_ms)?;
        if codex_auto_resume(ty, pt, &e) {
            return Some(*reply);
        }
        if codex_work(ty, pt, p) {
            *reply = Some(ts);
        }
        (ty == "event_msg" && matches!(pt, "task_started" | "user_message")).then_some(Some(ts))
    }
}

fn now_ms(t: SystemTime) -> i64 {
    t.duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_millis() as i64).unwrap_or(0)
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

fn claude_error_text(e: &Value) -> String {
    match e.pointer("/message/content") {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Array(b)) => b.iter().filter_map(|x| x.get("text").and_then(Value::as_str)).collect::<Vec<_>>().join(" "),
        _ => String::new(),
    }
}

/// An error text that means "no connection" (only ever applied to errors, never to what a conversation says).
pub fn net_error(text: &str) -> bool {
    let low = text.to_lowercase();
    ["http request failed", "error sending request", "connection refused", "connection reset", "connection lost",
     "connection dropped", "connection error", "connection closed", "unable to connect", "failed to connect", "can't reach",
     "could not resolve", "network error", "network is", "internet", "enotfound", "econn", "etimedout", "timed out", "stream disconnected",
     "certificate"].iter().any(|w| low.contains(w))
}

/// Claude Code gave up on a lost connection. One lost in the middle of a reply (`stop_reason` "tool_use") is not a stop:
/// Claude Code carries on by itself within seconds.
fn claude_net_stop(e: &Value) -> Option<String> {
    if e.get("isApiErrorMessage").and_then(Value::as_bool) != Some(true) || e.get("error").and_then(Value::as_str) != Some("server_error")
        || e.pointer("/message/stop_reason").and_then(Value::as_str) == Some("tool_use") {
        return None;
    }
    let text = claude_error_text(e);
    match e.get("apiError").and_then(Value::as_str) {
        Some("connection_failed" | "tls_untrusted_ca") => Some(text),
        Some(_) => None,
        None => net_error(&text).then_some(text), // older Claude Code wrote the text only
    }
}

/// How long a lost connection must stay the last word before it counts as a stop. After "lost mid-response" Claude Code
/// goes on by itself, and the next reply is only logged once complete (a long thought takes minutes).
fn net_settle_ms(text: &str) -> i64 {
    if text.contains("mid-response") { 10 * 60_000 } else { 45_000 }
}

/// Codex's `codex_error_info` of a turn that ended because the connection failed. With an HTTP status the server did
/// answer, so it is no outage.
fn codex_net_stop(error: &Value) -> Option<String> {
    let info = error.get("codex_error_info")?;
    let text = error.get("message").and_then(Value::as_str).unwrap_or("").to_string();
    const KINDS: [&str; 4] = ["http_connection_failed", "response_stream_connection_failed", "response_stream_disconnected",
        "response_too_many_failed_attempts"];
    let hit = match info {
        Value::String(s) => KINDS.contains(&s.as_str()) || (s == "other" && net_error(&text)),
        Value::Object(o) => o.iter().any(|(k, v)| KINDS.contains(&k.as_str()) && v.get("http_status_code").map_or(true, Value::is_null)),
        _ => false,
    };
    hit.then_some(text)
}

fn is_notification(e: &Value, text: &str) -> bool {
    e.pointer("/origin/kind").and_then(Value::as_str) == Some("task-notification")
        || text.starts_with("<task-notification>")
}

fn parse_claude(path: &Path, len: u64) -> Option<Parsed> {
    let tail = read_tail(path, len)?;
    let id = path.file_stem()?.to_string_lossy().into_owned();
    let mut state = State::Idle;
    let mut seen_turn = false;
    let mut waiting_for: Option<String> = None;
    let mut pending: HashMap<String, String> = HashMap::new(); // tool_use id → name
    let mut ended: Option<i64> = None;
    let mut turn: Option<i64> = None;
    let mut last_ts: Option<i64> = None;
    let mut title: Option<String> = None;
    let mut agent_name: Option<String> = None;
    let mut last_prompt: Option<String> = None;
    let mut cwd: Option<String> = None;
    let mut limit: Option<LimitHit> = None;
    let mut resume_prompt = None;
    let mut perm: Option<String> = None;
    let mut derived: Vec<String> = Vec::new();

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
        // A reply after a limit stop ends it (after the desktop app's own "it has reset now", the user's message or a
        // resume). A prompt alone does not: a background task's notification queued while stopped, or a resume
        // that failed (sign-in expired), leaves the conversation stopped all the same.
        if ty == "assistant" && limit.is_some() {
            if e.get("isApiErrorMessage").and_then(Value::as_bool) == Some(true) {
                resume_prompt = None;
            } else {
                turn = resume_prompt.take().or(last_ts);
                limit = None;
                ended = None;
            }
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
            "derived-from" => derived_ids(&e, &id, &mut derived),
            "relocated" => cwd = e.get("relocatedCwd").and_then(Value::as_str).map(str::to_string).or(cwd),
            "user" => {
                if e.get("isMeta").and_then(Value::as_bool) == Some(true) {
                    continue;
                }
                let content = e.pointer("/message/content").unwrap_or(&Value::Null);
                let mut had_result = false;
                if let Value::Array(blocks) = content {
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
                if let Some(text) = claude_user_text(content) {
                    let t = text.trim_start();
                    if t.starts_with("[Request interrupted by user") {
                        state = State::Idle;
                        pending.clear();
                        waiting_for = None;
                    } else if !t.is_empty() && !t.starts_with("<local-command-stdout>") {
                        seen_turn = true;
                        state = State::Running;
                        if limit.is_none() {
                            ended = None;
                        }
                        if e.get("isCompactSummary").and_then(Value::as_bool) != Some(true) && !is_notification(&e, t) {
                            if limit.is_some() {
                                resume_prompt = last_ts;
                            } else {
                                turn = last_ts;
                            }
                        }
                        waiting_for = None;
                    }
                }
            }
            "assistant" => {
                seen_turn = true;
                if e.get("isApiErrorMessage").and_then(Value::as_bool) == Some(true)
                    && e.get("error").and_then(Value::as_str) == Some("rate_limit") {
                    let text = claude_error_text(&e);
                    let at = last_ts.unwrap_or(0);
                    limit = Some(LimitHit { kind: "limit", at_ms: at, resets_ms: parse_reset(&text, at), text: clip(&text, 200) });
                } else if limit.is_none() {
                    // still the same stop when another try fails: it keeps its first time (one job per stop)
                    limit = claude_net_stop(&e).map(|text| LimitHit { kind: "net", at_ms: last_ts.unwrap_or(0), resets_ms: None, text: clip(&text, 200) });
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
    if let Some(hit) = &limit {
        state = State::Done;
        ended = Some(hit.at_ms);
        waiting_for = None;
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
            turn_ms: turn,
            waiting_for,
            openable: false,
            app_read: None,
            subs: Vec::new(),
            parent: None,
            limit,
            resume: None,
            auto_resume: false,
            headless: false,
        },
        skip: false,
        meta: {
            let mut m = Meta { perm, ..claude_meta(path) };
            for d in derived {
                if !m.derived.contains(&d) {
                    m.derived.push(d);
                }
            }
            m
        },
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
    LiveSession { id, tool, title: String::new(), project: String::new(), state: State::Idle, updated_ms: 0, ended_ms: None, turn_ms: None, waiting_for: None, openable: false, app_read: None, subs: Vec::new(), parent: None, limit: None, resume: None, auto_resume: false, headless: false }
}

#[cfg(test)]
pub fn test_session(id: &str, tool: &'static str) -> LiveSession {
    empty(id.into(), tool)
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
/// Ids of the sessions a `derived-from` record names (compacted / forked into this one), other than `own`.
fn derived_ids(e: &Value, own: &str, out: &mut Vec<String>) {
    for x in e.get("sessions").and_then(Value::as_array).into_iter().flatten() {
        let via = x.get("via").and_then(Value::as_str).unwrap_or("");
        if x.get("type").and_then(Value::as_str) != Some("claude_code_session") || !matches!(via, "compact" | "fork") {
            continue;
        }
        if let Some(id) = x.get("id").and_then(Value::as_str).filter(|id| *id != own && !out.iter().any(|o| o == id)) {
            out.push(id.to_string());
        }
    }
}

fn claude_meta(path: &Path) -> Meta {
    let mut m = Meta::default();
    let head = read_head(path);
    let own = path.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    for e in lines(&head) {
        if e.get("type").and_then(Value::as_str) == Some("derived-from") {
            derived_ids(&e, &own, &mut m.derived);
        }
    }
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
    let finder = memchr::memmem::Finder::new(needle.as_bytes());
    let mut buf = vec![0u8; 1 << 20];
    let mut keep = 0usize;
    loop {
        let Ok(r) = f.read(&mut buf[keep..]) else { return false };
        if r == 0 {
            return false;
        }
        let end = keep + r;
        if finder.find(&buf[..end]).is_some() {
            return true;
        }
        keep = needle.len().saturating_sub(1).min(end);
        buf.copy_within(end - keep..end, 0);
    }
}

/// Where Claude Code keeps a conversation's background command output: `<tmp>/<project>/<session>/tasks`.
fn task_dir(log: &Path) -> Option<PathBuf> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let uid = fs::metadata(home()).ok()?.uid();
        Some(PathBuf::from(format!("/private/tmp/claude-{uid}")).join(log.parent()?.file_name()?).join(log.file_stem()?).join("tasks"))
    }
    #[cfg(not(unix))]
    {
        let _ = log;
        None
    }
}

/// Whether some process has the file open: a background command keeps its output file open until it ends.
#[cfg(target_os = "macos")]
fn held_open(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    extern "C" {
        fn proc_listpidspath(kind: u32, info: u32, path: *const std::ffi::c_char, flags: u32, buf: *mut std::ffi::c_void, len: i32) -> i32;
    }
    let Ok(c) = std::ffi::CString::new(path.as_os_str().as_bytes()) else { return false };
    let mut pids = [0i32; 16];
    // 1 = all processes; returns the number of bytes of process ids written
    unsafe { proc_listpidspath(1, 0, c.as_ptr(), 0, pids.as_mut_ptr().cast(), std::mem::size_of_val(&pids) as i32) > 0 }
}

#[cfg(not(target_os = "macos"))]
fn held_open(_: &Path) -> bool {
    false
}

/// Whether a background command in this task folder is still running. Task ids are never reused, so a file
/// found released is remembered in `ended` and not asked about again.
fn command_running(dir: &Path, ended: &mut HashSet<PathBuf>, now: SystemTime) -> bool {
    let Ok(rd) = fs::read_dir(dir) else { return false };
    let mut running = false;
    for f in rd.flatten() {
        let p = f.path();
        // agent tasks are links to their own logs; those are followed by `claude_agents`
        if ended.contains(&p) || p.extension().is_none_or(|x| x != "output") || !f.file_type().is_ok_and(|t| t.is_file()) {
            continue;
        }
        if held_open(&p) {
            running = true;
        } else if f.metadata().and_then(|m| m.modified()).is_ok_and(|t| now.duration_since(t).is_ok_and(|d| d.as_secs() > 30)) {
            ended.insert(p);
        }
    }
    running
}

/// Promote a conversation to running/waiting while something it started still works (a background subagent, a
/// headless run): the user sees the whole family as busy, not a finished parent next to a busy child.
fn promote(s: &mut LiveSession, subs: &[LiveSub]) {
    let busy = |st: State| subs.iter().any(|x| x.state == st);
    if s.state != State::Waiting && busy(State::Waiting) {
        s.state = State::Waiting;
    } else if !matches!(s.state, State::Running | State::Waiting) && busy(State::Running) {
        s.state = State::Running;
        // Only the child is busy. The stopped parent's clock must not keep counting its wait.
        if s.limit.is_some() {
            s.turn_ms = None;
        }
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
    // continued conversations: the Claude app carries a compacted conversation on under a new session id; the
    // earlier session nests under it unless the app still opens it as a conversation of its own (a real fork)
    for i in 0..out.len() {
        if out[i].0.tool != "claude" {
            continue;
        }
        for d in &out[i].1.derived {
            if let Some(j) = out.iter().position(|(p, _)| p.tool == "claude" && p.id == *d) {
                if j != i && !out[j].0.openable && owner[j].is_none() && owner[i].map_or(true, |(o, _)| o != j) {
                    owner[j] = Some((i, "copy"));
                }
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
        let home = home();
        let home = home.to_str().unwrap_or("\u{0}").trim_end_matches('/');
        let mut cands: Vec<(usize, (u8, i64))> = out.iter().enumerate()
            .filter(|(j, (p, pm))| *j != i && !pm.headless && owner[*j].is_none()
                && pm.started_ms.map_or(true, |st| st <= t0 + 5_000) && p.updated_ms + 120_000 >= t0)
            .map(|(j, (p, pm))| {
                // the same folder, then a folder it sits in or the same project name (a lane's worktree); the home
                // folder holds everything, so a conversation opened there is no evidence (2026-12-16: a terminal
                // session in ~ took the Claude runs a Codex chief started in its worktree)
                let pc = pm.cwd.as_deref().unwrap_or("\u{0}").trim_end_matches('/');
                let related = if pc == cwd.trim_end_matches('/') {
                    3
                } else if pc != home && !pc.is_empty() && cwd.starts_with(&format!("{pc}/")) {
                    2
                } else if !p.project.is_empty() && base.starts_with(&p.project) {
                    1
                } else {
                    0
                };
                (j, (related, -(p.updated_ms - t0).abs()))
            })
            .collect();
        cands.sort_by(|a, b| b.1.cmp(&a.1));
        // first: the candidate whose log holds the prompt that started the run (resolved once, then remembered)
        let found = match links.get(&s.id) {
            Some(hit) => hit.clone(),
            None => {
                // any tool's log: a Codex chief starts Claude and agy runs too
                let hit = m.needle.as_deref().and_then(|nd| cands.iter()
                    .find(|(j, _)| contains_from(&out[*j].1.path, 0, nd))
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
    // a conversation that nests somewhere passes what nests under it on (an earlier session's runs and copies
    // belong to the conversation that continues it)
    for i in 0..out.len() {
        for _ in 0..out.len() {
            match owner[i] {
                Some((j, kind)) if j < out.len() && j != i => match owner[j] {
                    Some((k, _)) if k != i => owner[i] = Some((k, kind)),
                    _ => break,
                },
                _ => break,
            }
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

fn codex_auto_resume(ty: &str, pt: &str, e: &Value) -> bool {
    matches!((ty, pt), ("event_msg", "user_message") | ("response_item", "message"))
        && codex_user_text(e).is_some_and(|s| [crate::resume::MESSAGE, crate::resume::NET_MESSAGE].contains(&s.trim()))
}

fn codex_work(ty: &str, pt: &str, p: &Value) -> bool {
    match (ty, pt) {
        ("event_msg", "item_completed") => matches!(p.pointer("/item/type").and_then(Value::as_str),
            Some("AgentMessage" | "Reasoning" | "CommandExecution")),
        ("response_item", "message") => p.get("role").and_then(Value::as_str) == Some("assistant"),
        ("response_item", "reasoning" | "function_call" | "custom_tool_call") | ("token_usage_record", _) => true,
        _ => false,
    }
}

fn parse_codex(path: &Path, len: u64, titles: &HashMap<String, String>) -> Option<Parsed> {
    let name = path.file_name()?.to_string_lossy().into_owned();
    let stem = name.trim_end_matches(".jsonl");
    let id = stem.get(stem.len().saturating_sub(36)..).unwrap_or(stem).to_string();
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
    let mut turn: Option<i64> = None;
    let mut last_ts: Option<i64> = None;
    let mut seen_turn = false;
    let mut first_user: Option<String> = None;
    let mut limit: Option<LimitHit> = None;
    let mut sandbox: Option<String> = None;
    let mut boundary = false; // a turn started / ended inside the tail
    let mut queued = false;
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
        let p = e.get("payload").unwrap_or(&Value::Null);
        let pt = p.get("type").and_then(Value::as_str).unwrap_or("");
        // The app can accept our resume message long before the provider starts responding.
        // Never count the queue as work, or retry a resume already handed to the app.
        if codex_auto_resume(ty, pt, &e) {
            queued = true;
            boundary = true;
            seen_turn = true;
            state = State::Idle;
            turn = None;
            ended = None;
            limit = None;
            waiting_for = Some("auto_resume".into());
            pending_ask = None;
            continue;
        }
        if queued && codex_work(ty, pt, p) {
            queued = false;
            state = State::Running;
            turn = e.get("timestamp").and_then(Value::as_str).and_then(iso_ms);
            last_ts = turn.or(last_ts);
            waiting_for = None;
        }
        if ty == "event_msg" && matches!(pt, "task_started" | "user_message" | "task_complete" | "turn_aborted") {
            queued = false;
        }
        match (ty, pt) {
            ("event_msg", "task_started") => {
                boundary = true;
                seen_turn = true;
                state = State::Running;
                ended = None;
                turn = last_ts;
                waiting_for = None;
                pending_ask = None;
                limit = None;
            }
            ("event_msg", "user_message") => {
                boundary = true;
                seen_turn = true;
                state = State::Running;
                ended = None;
                turn = last_ts;
                limit = None;
                if first_user.is_none() {
                    first_user = p.get("message").and_then(Value::as_str).map(str::to_string);
                }
            }
            ("event_msg", "task_complete") => {
                boundary = true;
                seen_turn = true;
                state = State::Done;
                ended = last_ts;
                waiting_for = None;
                pending_ask = None;
                if p.pointer("/error/codex_error_info").and_then(Value::as_str) == Some("usage_limit_exceeded") {
                    let text = p.pointer("/error/message").and_then(Value::as_str).unwrap_or("").to_string();
                    let at = last_ts.unwrap_or(0);
                    let resets = parse_reset(&text, at).or(window_reset.filter(|r| *r > at));
                    limit = Some(LimitHit { kind: "limit", at_ms: at, resets_ms: resets, text: clip(&text, 200) });
                } else if let Some(text) = p.get("error").and_then(codex_net_stop) {
                    limit = Some(LimitHit { kind: "net", at_ms: last_ts.unwrap_or(0), resets_ms: None, text: clip(&text, 200) });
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
    let prompt = first_codex_prompt(path);
    let title = titles.get(&id).cloned().or_else(|| first_user.filter(|t| !CODEX_INJECTED.iter().any(|p| t.starts_with(p))))
        .or_else(|| prompt.clone()).unwrap_or_default();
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
            turn_ms: turn,
            waiting_for,
            openable: false,
            app_read: None,
            subs: Vec::new(),
            parent: None,
            limit,
            resume: None,
            auto_resume: false,
            headless: false,
        },
        skip: false,
        meta: Meta {
            perm: sandbox,
            origin: None,
            started_ms: raw_str(&head, "timestamp").and_then(iso_ms),
            cwd: cwd.clone(),
            // `codex exec` run: the terminal CLI writes originator "codex_exec"; the CLI bundled with the Codex app (0.177+)
            // writes its own originator ("Codex Desktop") and marks the run with source "exec" instead
            headless: head.contains("\"originator\":\"codex_exec\"") || raw_str(&head, "source").as_deref() == Some("exec"),
            path: path.to_path_buf(),
            needle: prompt.as_deref().and_then(needle),
            app_url: None,
            derived: Vec::new(),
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
        if let Some(i) = memchr::memmem::rfind(&buf, p) {
            // Only a turn's own context line counts: a tool's structured output can hold the same words.
            let at = start + i as u64;
            if line_type_is(&mut f, at, "turn_context") {
                let rest = &buf[i + p.len()..];
                let j = rest.iter().position(|&b| b == b'"')?;
                return String::from_utf8(rest[..j].to_vec()).ok();
            }
            end = at; // look further back
            continue;
        }
        end = start;
    }
    None
}

/// Whether the log line that holds offset `at` starts as an event of this type (`{"timestamp":…,"type":"<ty>"`).
fn line_type_is(f: &mut fs::File, at: u64, ty: &str) -> bool {
    let mut end = at;
    let mut line = 0;
    while end > 0 {
        let from = end.saturating_sub(64 * 1024);
        let mut b = vec![0u8; (end - from) as usize];
        if f.seek(SeekFrom::Start(from)).is_err() || f.read_exact(&mut b).is_err() {
            return false;
        }
        if let Some(i) = b.iter().rposition(|&c| c == b'\n') {
            line = from + i as u64 + 1;
            break;
        }
        end = from;
    }
    let mut head = vec![0u8; 160];
    let n = f.seek(SeekFrom::Start(line)).and_then(|_| f.read(&mut head)).unwrap_or(0);
    let head = String::from_utf8_lossy(&head[..n]);
    // the first "type" of the line is the event's own
    raw_str(&head, "type") == Some(ty)
}

/// The user's own text in one log line: a `user_message` event, or a user message item that is not injected context.
fn codex_user_text(e: &Value) -> Option<String> {
    let text = match (e.get("type")?.as_str()?, e.pointer("/payload/type")?.as_str()?) {
        ("event_msg", "user_message") => e.pointer("/payload/message")?.as_str()?.to_string(),
        ("response_item", "message") if e.pointer("/payload/role").and_then(Value::as_str) == Some("user") => e
            .pointer("/payload/content")?.as_array()?.iter().filter_map(|c| c.get("text").and_then(Value::as_str))
            .find(|t| !t.trim().is_empty() && !CODEX_INJECTED.iter().any(|p| t.trim_start().starts_with(p)))?
            .to_string(),
        _ => return None,
    };
    (!text.trim().is_empty() && !CODEX_INJECTED.iter().any(|p| text.trim_start().starts_with(p))).then_some(text)
}

/// The first prompt of a Codex log. `codex exec` (0.16x) writes no `user_message` event, and the injected AGENTS.md
/// and environment messages before the prompt can be well past the head, so lines are read up to PROMPT_SCAN.
fn first_codex_prompt(path: &Path) -> Option<String> {
    let mut r = BufReader::new(fs::File::open(path).ok()?.take(PROMPT_SCAN));
    let mut line = Vec::new();
    loop {
        line.clear();
        if r.read_until(b'\n', &mut line).ok()? == 0 || !line.ends_with(b"\n") {
            return None; // end of file or of the scanned part
        }
        if let Ok(e) = serde_json::from_slice::<Value>(&line) {
            if let Some(t) = codex_user_text(&e) {
                return Some(t);
            }
        }
    }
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

// ── Antigravity CLI (agy) ─────────────────────────────────────────────────
// A conversation is one SQLite file `~/.gemini/antigravity-cli/conversations/<id>.db`: `steps` rows (step_type 14 =
// user prompt, 15 = model turn, 132 = tool call; status 3 = done, 7 = refused/failed, 8 = in progress) carry
// protobuf blobs; `trajectory_metadata_blob` holds the workspace as a file:// URI. Opened read-only.

fn agy_dir() -> PathBuf {
    home().join(".gemini").join("antigravity-cli").join("conversations")
}

/// Top-level protobuf fields: (field number, varint value, length-delimited bytes).
fn pb_fields(b: &[u8]) -> Vec<(u64, u64, &[u8])> {
    fn varint(b: &[u8], i: &mut usize) -> Option<u64> {
        let mut v = 0u64;
        for sh in (0..64).step_by(7) {
            let x = *b.get(*i)?;
            *i += 1;
            v |= u64::from(x & 0x7f) << sh;
            if x & 0x80 == 0 {
                return Some(v);
            }
        }
        None
    }
    let mut out = Vec::new();
    let mut i = 0;
    while i < b.len() {
        let Some(key) = varint(b, &mut i) else { break };
        let (field, wire) = (key >> 3, key & 7);
        match wire {
            0 => match varint(b, &mut i) { Some(v) => out.push((field, v, &b[0..0])), None => break },
            1 => i += 8,
            5 => i += 4,
            2 => {
                let Some(n) = varint(b, &mut i) else { break };
                let Some(end) = i.checked_add(n as usize).filter(|e| *e <= b.len()) else { break };
                out.push((field, 0, &b[i..end]));
                i = end;
            }
            _ => break,
        }
    }
    out
}

/// A protobuf Timestamp (seconds, nanos) in ms, when it looks like one.
fn pb_ts(b: &[u8]) -> Option<i64> {
    let f = pb_fields(b);
    let secs = f.iter().find(|x| x.0 == 1)?.1 as i64;
    (1_500_000_000..4_000_000_000).contains(&secs).then(|| secs * 1000 + f.iter().find(|x| x.0 == 2).map_or(0, |x| x.1 as i64 / 1_000_000))
}

/// Latest timestamp among a step's metadata fields (created / started / finished).
fn agy_step_ms(meta: &[u8]) -> Option<i64> {
    pb_fields(meta).iter().filter(|x| !x.2.is_empty()).filter_map(|x| pb_ts(x.2)).max()
}

/// The user's text in a prompt step payload (field 19 → field 2).
fn agy_prompt(payload: &[u8]) -> Option<String> {
    let inner = pb_fields(payload).into_iter().find(|x| x.0 == 19)?.2;
    let text = pb_fields(inner).into_iter().find(|x| x.0 == 2)?.2;
    std::str::from_utf8(text).ok().map(str::to_string).filter(|s| !s.trim().is_empty())
}

fn percent_decode(s: &str) -> String {
    let b = s.as_bytes();
    let mut out = Vec::with_capacity(b.len());
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'%' && i + 2 < b.len() {
            if let Some(v) = std::str::from_utf8(&b[i + 1..i + 3]).ok().and_then(|h| u8::from_str_radix(h, 16).ok()) {
                out.push(v);
                i += 3;
                continue;
            }
        }
        out.push(b[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Workspace folder of the conversation (first file:// URI in its metadata blob).
fn agy_cwd(blob: &[u8]) -> Option<String> {
    let i = blob.windows(7).position(|w| w == b"file://")? + 7;
    let end = blob[i..].iter().position(|c| *c < 0x21 || *c > 0x7e).map_or(blob.len(), |n| i + n);
    let p = percent_decode(std::str::from_utf8(&blob[i..end]).ok()?);
    (!p.is_empty()).then_some(p)
}

/// Open an agy conversation read-only. While agy runs, its WAL holds the newest steps (needs the shared-memory
/// file it keeps); a closed conversation has no -shm and is read as an immutable file.
fn agy_open(path: &Path) -> Option<rusqlite::Connection> {
    use rusqlite::OpenFlags as F;
    let shm = PathBuf::from(format!("{}-shm", path.display()));
    if shm.exists() {
        if let Ok(c) = rusqlite::Connection::open_with_flags(path, F::SQLITE_OPEN_READ_ONLY | F::SQLITE_OPEN_NO_MUTEX) {
            let _ = c.busy_timeout(Duration::from_millis(200));
            return Some(c);
        }
    }
    let mut uri = String::from("file:");
    for ch in path.to_string_lossy().chars() {
        match ch {
            '?' | '#' | '%' => uri.push_str(&format!("%{:02X}", ch as u32)),
            c => uri.push(c),
        }
    }
    uri.push_str("?immutable=1");
    rusqlite::Connection::open_with_flags(uri, F::SQLITE_OPEN_READ_ONLY | F::SQLITE_OPEN_NO_MUTEX | F::SQLITE_OPEN_URI).ok()
}

fn parse_agy(path: &Path) -> Option<Parsed> {
    let id = path.file_stem()?.to_str()?.to_string();
    let conn = agy_open(path)?;
    let blob = |sql: &str| conn.query_row(sql, [], |r| r.get::<_, Option<Vec<u8>>>(0)).ok().flatten().unwrap_or_default();
    let prompt = agy_prompt(&blob("SELECT step_payload FROM steps WHERE step_type=14 ORDER BY idx LIMIT 1"));
    let started = agy_step_ms(&blob("SELECT metadata FROM steps ORDER BY idx LIMIT 1"));
    let turn = agy_step_ms(&blob("SELECT metadata FROM steps WHERE step_type=14 ORDER BY idx DESC LIMIT 1")).or(started);
    let (status, last_meta): (i64, Vec<u8>) = conn
        .query_row("SELECT status, metadata FROM steps ORDER BY idx DESC LIMIT 1", [], |r| Ok((r.get::<_, Option<i64>>(0)?.unwrap_or(0), r.get::<_, Option<Vec<u8>>>(1)?.unwrap_or_default())))
        .ok()?;
    let cwd = agy_cwd(&blob("SELECT data FROM trajectory_metadata_blob ORDER BY id = 'main' DESC LIMIT 1"));
    let updated = agy_step_ms(&last_meta).or(started).unwrap_or(0);
    let state = if status == 8 { State::Running } else { State::Done };
    let mut session = empty(id, "antigravity");
    session.title = clip(prompt.as_deref().unwrap_or("Antigravity"), 140);
    session.project = cwd.as_deref().map(project_of).unwrap_or_default();
    session.state = state;
    session.updated_ms = updated;
    session.ended_ms = (state == State::Done).then_some(updated);
    session.turn_ms = turn;
    Some(Parsed {
        session,
        skip: prompt.is_none() && updated == 0,
        meta: Meta {
            started_ms: started,
            cwd,
            headless: true, // agy runs here are CLI runs started by an agent or a script
            path: path.to_path_buf(),
            needle: prompt.as_deref().and_then(needle),
            ..Meta::default()
        },
    })
}

/// Recent agy conversations: (db, total size with WAL, newest of db/WAL times).
fn agy_files(now: SystemTime) -> Vec<(PathBuf, &'static str, u64, SystemTime)> {
    let mut out = Vec::new();
    for f in fs::read_dir(agy_dir()).into_iter().flatten().flatten() {
        let p = f.path();
        if p.extension().and_then(|e| e.to_str()) != Some("db") {
            continue;
        }
        let Ok(m) = f.metadata() else { continue };
        let wal = fs::metadata(format!("{}-wal", p.display())).ok();
        let Some(t) = m.modified().ok().max(wal.as_ref().and_then(|w| w.modified().ok())) else { continue };
        if now.duration_since(t).map(|d| d < RECENT).unwrap_or(true) {
            out.push((p, "antigravity", m.len() + wal.map_or(0, |w| w.len()), t));
        }
    }
    out
}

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
    out.extend(agy_files(now));
    newest_per_tool(&mut out);
    out
}

/// A thread can have more than one record file (Codex writes a new one when it is opened again); the list and the
/// window key rows by tool and id, so only the one with the latest message stays.
fn one_per_id(out: &mut Vec<(LiveSession, Meta)>) {
    out.sort_by(|a, b| b.0.updated_ms.cmp(&a.0.updated_ms));
    let mut seen: HashSet<(&'static str, String)> = HashSet::new();
    out.retain(|(s, _)| seen.insert((s.tool, s.id.clone())));
}

/// Newest files first, at most `CANDIDATES` of each tool.
fn newest_per_tool(files: &mut Vec<(PathBuf, &'static str, u64, SystemTime)>) {
    files.sort_by(|a, b| b.3.cmp(&a.3));
    let mut seen: HashMap<&str, usize> = HashMap::new();
    files.retain(|f| {
        let n = seen.entry(f.1).or_default();
        *n += 1;
        *n <= CANDIDATES
    });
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
            // Opening or resuming the parent in the Claude app rewrites all its agent logs (fresh file times), so an
            // agent left mid-turn long ago would look busy again: its own last message must be recent too.
            if now_ms(now) - updated > RUNNING_STALE.as_millis() as i64 {
                continue;
            }
            // An agent the parent resumed after it stopped (SendMessage, e.g. once a usage limit reset) works again under
            // the same id: its earlier note no longer ends it once it writes past the moment that note was seen.
            let (seen, done_at) = self.agent_reported.get(agent_id).copied().unwrap_or((0, None));
            let done_at = done_at.filter(|t| updated <= *t).or_else(|| {
                (parent_len > seen && contains_from(parent, seen, &agent_note(agent_id))).then(|| now_ms(now))
            });
            self.agent_reported.insert(agent_id.to_string(), (parent_len, done_at));
            if done_at.is_some() {
                continue;
            }
            out.push(LiveSub { id: agent_id.to_string(), tool: "claude", title: agent_title(&p), state, updated_ms: updated, kind: "agent" });
        }
        out
    }

    fn read_session(&mut self, path: &Path, tool: &str, len: u64, mtime: SystemTime,
                    titles: &HashMap<String, String>) -> Option<Parsed> {
        let previous = self.cache.get(path);
        if let Some((l, t, p)) = previous {
            if (*l, *t) == (len, mtime) {
                return Some(p.clone());
            }
        }
        let mut p = match tool {
            "claude" => parse_claude(path, len),
            "antigravity" => parse_agy(path),
            _ => parse_codex(path, len, titles),
        }?;
        let s = &mut p.session;
        if !p.skip && tool != "antigravity" && s.turn_ms.is_none() && s.waiting_for.as_deref() != Some("auto_resume") && len > TAIL_BYTES {
            // Reuse only the immediately preceding scan, and only when we saw all appended
            // events. A resume (or several turns) can disappear behind one large tool output.
            s.turn_ms = previous.filter(|(old_len, _, old)| {
                let overlap = len > *old_len && len - old_len < TAIL_BYTES;
                let ongoing = !old.skip && old.session.limit.is_none() && matches!(old.session.state, State::Running | State::Waiting);
                overlap && ongoing && old.session.id == s.id && s.updated_ms >= old.session.updated_ms
            }).map(|(_, _, old)| old.session.turn_ms).unwrap_or_else(|| last_turn_ms(path, len, tool));
        }
        self.cache.insert(path.to_path_buf(), (len, mtime, p.clone()));
        Some(p)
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
            let Some(p) = self.read_session(&path, tool, len, mtime, &titles) else { continue };
            if p.skip {
                continue;
            }
            let mut meta = p.meta;
            let mut s = p.session;
            let age = now.duration_since(mtime).unwrap_or_default(); // a running agent keeps writing the file
            if s.updated_ms == 0 {
                continue; // no message in the tail: nothing to show as recent activity
            }
            if now_ms(now) - s.updated_ms > RECENT.as_millis() as i64 {
                continue; // an old conversation whose file was only touched is not recent activity
            }
            if s.tool == "claude" {
                if let Some(d) = desktop.get(&s.id) {
                    s.openable = true;
                    meta.headless = false; // the user opened it in the Claude app
                    meta.app_url = safe_id(&d.local_id).then(|| format!("claude://claude.ai/epitaxy/{}", d.local_id));
                    s.app_read = match (d.focused_ms, s.ended_ms) {
                        (Some(f), Some(e)) => Some(f >= e),
                        (None, Some(_)) => Some(false),
                        _ => None,
                    };
                    if !d.title.is_empty() {
                        s.title = clip(&d.title, 140); // the name shown in the Claude app
                    }
                }
            } else if s.tool == "codex" {
                s.openable = codex_app;
                s.app_read = receipts.get(&s.id).map(|unread| !unread);
            }
            if let Some(l) = s.limit.as_ref().filter(|l| l.kind == "net") {
                let since = now_ms(now) - l.at_ms;
                if since < net_settle_ms(&l.text) {
                    s.limit = None; // the tool may still carry on by itself: neither a stop nor an end yet
                    s.state = State::Idle;
                } else if since > NET_STOP_MAX.as_millis() as i64 {
                    s.limit = None;
                }
            }
            s.headless = meta.headless;
            s.state = match s.state {
                State::Running if age > RUNNING_STALE => State::Idle,
                State::Waiting if age > WAITING_STALE => State::Idle,
                st => st,
            };
            if s.tool == "claude" {
                s.subs = self.claude_agents(&path, len, now);
                // the turn ended (or went quiet) while a command it left in the background still works: not finished
                if s.limit.is_none() && matches!(s.state, State::Done | State::Idle)
                    && task_dir(&path).is_some_and(|d| command_running(&d, &mut self.ended_tasks, now)) {
                    s.state = State::Running;
                    s.ended_ms = None;
                }
            }
            out.push((s, meta));
        }
        self.cache.retain(|p, _| keep.contains(p));
        one_per_id(&mut out);
        self.limited = out.iter().filter(|(s, m)| !m.headless && s.limit.is_some()).map(|(s, m)| LimitTarget {
            tool: s.tool, id: s.id.clone(), title: s.title.clone(), limit: s.limit.clone().unwrap(),
            desktop: s.tool == "claude" && s.openable, app_url: m.app_url.clone(), path: m.path.clone(), cwd: m.cwd.clone(), perm: m.perm.clone(),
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
    fn parent_search_handles_split_markers_and_incremental_reads() {
        let d = tmp("markers");
        let f = write(&d, "events.jsonl", &[&("x".repeat((1 << 20) - 4) + "<task-id>agent</task-id>")]);
        assert!(contains_from(&f, 0, "<task-id>agent</task-id>"));
        assert!(contains_from(&f, 1 << 20, "<task-id>agent</task-id>"));
        assert!(!contains_from(&f, 0, "<task-id>other</task-id>"));
        let _ = fs::remove_dir_all(&d);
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
    fn codex_connection_stops() {
        let e = |info: Value| codex_net_stop(&serde_json::json!({"message": "stream disconnected", "codex_error_info": info})).is_some();
        assert!(e("response_stream_disconnected".into()));
        assert!(e(serde_json::json!({"http_connection_failed": {"http_status_code": null}})));
        assert!(!e(serde_json::json!({"http_connection_failed": {"http_status_code": 503}}))); // the server answered
        assert!(e("other".into()) && !e("usage_limit_exceeded".into()) && !e("server_overloaded".into()));
        assert!(codex_net_stop(&serde_json::json!({"message": "workspace routing discovery failed", "codex_error_info": "other"})).is_none());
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

        // A background task's notification queued after the limit stop (or a resume whose sign-in failed) is no
        // reply: the conversation is still stopped. A reply ends the stop.
        let hit = r#"{"type":"assistant","timestamp":"2026-12-06T21:37:51.855Z","isApiErrorMessage":true,"error":"rate_limit","message":{"role":"assistant","content":[{"type":"text","text":"You've hit your 5-hour limit · resets 2am (Europe/Istanbul)"}]}}"#;
        let note = r#"{"type":"user","timestamp":"2026-12-06T21:37:52.888Z","promptSource":"system","origin":{"kind":"task-notification"},"message":{"role":"user","content":"<task-notification>\n<task-id>a2</task-id>\n<status>failed</status>"}}"#;
        let resume = r#"{"type":"user","timestamp":"2026-12-06T23:06:04.818Z","promptSource":"sdk","message":{"role":"user","content":"devam et"}}"#;
        let auth = r#"{"type":"assistant","timestamp":"2026-12-06T23:06:04.843Z","isApiErrorMessage":true,"error":"authentication_failed","message":{"role":"assistant","content":[{"type":"text","text":"Failed to authenticate"}]}}"#;
        let go = r#"{"type":"user","timestamp":"2026-12-06T21:30:00Z","message":{"role":"user","content":"go"}}"#;
        let lim = write(&d, "limit.jsonl", &[go, hit, note, resume, auth]);
        let p = parse_claude(&lim, len(&lim)).unwrap();
        assert!(p.session.limit.is_some() && p.session.state != State::Running);
        let reply = r#"{"type":"assistant","timestamp":"2026-12-06T23:17:55Z","message":{"role":"assistant","stop_reason":"end_turn","content":[{"type":"text","text":"devam"}]}}"#;
        assert_eq!(p.session.ended_ms, iso_ms("2026-12-06T21:37:51.855Z"));
        for (events, expected) in [
            (vec![go, hit, note, reply], "2026-12-06T23:17:55Z"),
            (vec![go, hit, note, resume, auth, reply], "2026-12-06T23:17:55Z"),
            (vec![go, hit, note, resume, reply], "2026-12-06T23:06:04.818Z"),
        ] {
            let lim = write(&d, "limit.jsonl", &events);
            let s = parse_claude(&lim, len(&lim)).unwrap().session;
            assert!(s.limit.is_none());
            assert_eq!(s.turn_ms, iso_ms(expected));
            assert_eq!(last_turn_ms(&lim, len(&lim), "claude"), s.turn_ms);
        }
        // A lost connection stops it only when Claude Code gave up; tries that fail again keep the first stop's time.
        let lost = r#"{"type":"assistant","timestamp":"2026-12-06T21:40:00Z","isApiErrorMessage":true,"error":"server_error","apiError":"connection_failed","message":{"role":"assistant","stop_reason":"stop_sequence","content":[{"type":"text","text":"API Error: Can't reach the API server (ENOTFOUND)"}]}}"#;
        let again = lost.replace("21:40:00", "21:55:00");
        let mid = lost.replace("stop_sequence", "tool_use");
        let old = lost.replace(r#""apiError":"connection_failed","#, "");
        let busy = old.replace("Can't reach the API server (ENOTFOUND)", "529 Overloaded");
        for (events, at) in [(vec![go, lost], Some("21:40:00")), (vec![go, lost, resume, &again], Some("21:40:00")), (vec![go, &old], Some("21:40:00")),
                             (vec![go, &mid], None), (vec![go, &busy], None), (vec![go, lost, reply], None)] {
            let f = write(&d, "net.jsonl", &events);
            let hit = parse_claude(&f, len(&f)).unwrap().session.limit;
            assert_eq!(hit.as_ref().map(|l| (l.kind, l.at_ms)), at.map(|t| ("net", iso_ms(&format!("2026-12-06T{t}Z")).unwrap())));
        }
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

        // `codex exec` with the CLI bundled in the Codex app: originator is the app's, the run is marked by source "exec"
        let e = write(&d, "rollout-2026-12-16T01-04-41-01a00000-0000-7000-8000-000000000004.jsonl", &[
            r#"{"type":"session_meta","timestamp":"2026-12-16T01:04:41Z","payload":{"id":"01a00000-0000-7000-8000-000000000004","cwd":"/wt/a/game","originator":"Codex Desktop","source":"exec","thread_source":"user"}}"#,
            r#"{"type":"event_msg","timestamp":"2026-12-16T01:04:42Z","payload":{"type":"user_message","message":"GÖREV: lane"}}"#,
        ]);
        assert!(parse_codex(&e, len(&e), &titles).unwrap().meta.headless);
        assert!(!parse_codex(&f, len(&f), &titles).unwrap().meta.headless);

        let s = write(&d, "rollout-2026-11-03T12-00-00-01a00000-0000-7000-8000-000000000003.jsonl", &[
            r#"{"type":"session_meta","payload":{"id":"01a00000-0000-7000-8000-000000000003","thread_source":"subagent"}}"#,
        ]);
        assert!(parse_codex(&s, len(&s), &titles).unwrap().skip);

        // `codex exec` (0.16x): no user_message event; the prompt is a user message item after injected AGENTS.md /
        // environment messages and long developer text that push it past the head
        let filler = format!(r#"{{"type":"response_item","payload":{{"type":"message","role":"developer","content":[{{"type":"input_text","text":"{}"}}]}}}}"#, "x".repeat(HEAD_BYTES + 1000));
        let x = write(&d, "rollout-2026-12-07T00-30-38-01a24d44-13d6-7652-987a-32f88012913f.jsonl", &[
            r#"{"type":"session_meta","timestamp":"2026-12-06T21:30:38.530Z","payload":{"id":"01a24d44-13d6-7652-987a-32f88012913f","cwd":"/w-ork-G2","originator":"codex_exec"}}"#,
            r#"{"type":"event_msg","timestamp":"2026-12-06T21:30:38.724Z","payload":{"type":"task_started"}}"#,
            &filler,
            r##"{"type":"response_item","timestamp":"2026-12-06T21:30:40.4Z","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"# AGENTS.md instructions\n\n<INSTRUCTIONS>…"},{"type":"input_text","text":"<environment_context>…"}]}}"##,
            r#"{"type":"response_item","timestamp":"2026-12-06T21:30:40.5Z","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"GÖREV: Oyun ekranında inşa ipuçları"}]}}"#,
        ]);
        let p = parse_codex(&x, len(&x), &titles).unwrap();
        assert_eq!((p.session.state, p.session.title.as_str()), (State::Running, "GÖREV: Oyun ekranında inşa ipuçları"));
        assert!(p.meta.headless && p.meta.needle.as_deref() == Some("GÖREV: Oyun ekranında inşa ipuçları"));
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn codex_automatic_resume_starts_at_provider_activity() {
        let d = tmp("delayed-resume");
        let start = r#"{"type":"event_msg","timestamp":"2026-12-14T14:11:52Z","payload":{"type":"task_started"}}"#;
        let prompt = serde_json::json!({"type":"response_item","timestamp":"2026-12-14T14:11:53Z",
            "payload":{"type":"message","role":"user","content":[{"type":"input_text","text":crate::resume::MESSAGE}]}}).to_string();
        let user = r#"{"type":"event_msg","timestamp":"2026-12-14T14:11:53Z","payload":{"type":"item_completed","item":{"type":"UserMessage"}}}"#;
        let reply = r#"{"type":"event_msg","timestamp":"2026-12-14T15:05:00Z","payload":{"type":"item_completed","item":{"type":"Reasoning"}}}"#;
        let end = r#"{"type":"event_msg","timestamp":"2026-12-14T15:06:00Z","payload":{"type":"task_complete"}}"#;
        let mut events = vec![start, &prompt, user];
        for (extra, state, turn) in [(None, State::Idle, None), (Some(reply), State::Running, iso_ms("2026-12-14T15:05:00Z")),
                                    (Some(end), State::Done, iso_ms("2026-12-14T15:05:00Z"))] {
            events.extend(extra);
            let f = write(&d, "rollout.jsonl", &events);
            let len = fs::metadata(&f).unwrap().len();
            let parsed = parse_codex(&f, len, &HashMap::new()).unwrap().session;
            assert_eq!((parsed.state, parsed.turn_ms), (state, turn));
            assert_eq!(last_turn_ms(&f, len, "codex"), turn);
            assert!(parsed.limit.is_none());
        }
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn resumed_turn_survives_tail_eviction_and_another_missed_restart() {
        let d = tmp("resume-clock");
        let f = write(&d, "rollout.jsonl", &[
            r#"{"type":"event_msg","timestamp":"2026-12-14T00:15:58Z","payload":{"type":"task_started"}}"#,
        ]);
        let mut live = Live::default();
        let mut append = fs::OpenOptions::new().append(true).open(&f).unwrap();
        let mut scan = |events: &[&str]| {
            for event in events { writeln!(append, "{event}").unwrap(); }
            let m = fs::metadata(&f).unwrap();
            live.read_session(&f, "codex", m.len(), m.modified().unwrap(), &HashMap::new()).unwrap().session
        };
        let pad = format!(r#"{{"type":"response_item","payload":{{"type":"function_call_output","output":"{}"}}}}"#, "x".repeat(2 << 20));
        let hit = r#"{"type":"event_msg","timestamp":"2026-12-14T00:21:00Z","payload":{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}}"#;
        let stopped = scan(&[&pad, hit]);
        assert!(stopped.limit.is_some());
        assert_eq!(stopped.turn_ms, iso_ms("2026-12-14T00:15:58Z"));
        let restart = r#"{"type":"event_msg","timestamp":"2026-12-14T03:13:41Z","payload":{"type":"task_started"}}"#;
        let work = r#"{"type":"event_msg","timestamp":"2026-12-14T03:14:41Z","payload":{"type":"token_count"}}"#;
        let resumed = scan(&[restart]);
        assert_eq!(resumed.turn_ms, iso_ms("2026-12-14T03:13:41Z"));
        assert!(resumed.limit.is_none());
        assert_eq!(scan(&[&pad, work]).turn_ms, resumed.turn_ms);
        assert_eq!(scan(&[work]).turn_ms, resumed.turn_ms);
        let end = r#"{"type":"event_msg","timestamp":"2026-12-14T03:30:25Z","payload":{"type":"task_complete"}}"#;
        let done = scan(&[end]);
        assert_eq!(done.ended_ms.unwrap() - done.turn_ms.unwrap(), 1_004_000);
        // The application slept through a new prompt and more than a full tail of output.
        let next = r#"{"type":"event_msg","timestamp":"2026-12-14T08:54:26Z","payload":{"type":"task_started"}}"#;
        let active = r#"{"type":"event_msg","timestamp":"2026-12-14T09:00:00Z","payload":{"type":"token_count"}}"#;
        assert_eq!(scan(&[next, &pad, active]).turn_ms, iso_ms("2026-12-14T08:54:26Z"));
        assert_eq!(scan(&[]).turn_ms, iso_ms("2026-12-14T08:54:26Z"));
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
        let t = LimitTarget { tool: "codex", id: p.session.id.clone(), title: String::new(), limit: hit, desktop: false, app_url: None,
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
            println!("{:8?} {:6} {:16} open={} {} {} parent={:?} turn={:?}", s.state, s.tool, s.project, s.openable, &s.id[..8], s.title.chars().take(40).collect::<String>(), s.parent, s.turn_ms.map(|t| (s.ended_ms.unwrap_or(s.updated_ms) - t) / 1000));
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

    #[cfg(target_os = "macos")]
    #[test]
    fn a_background_command_counts_until_it_lets_go_of_its_output() {
        let dir = std::env::temp_dir().join(format!("tc-tasks-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let out = dir.join("b1.output");
        let mut child = std::process::Command::new("/bin/sleep").arg("30")
            .stdout(fs::File::create(&out).unwrap()).spawn().unwrap();
        let later = SystemTime::now() + Duration::from_secs(60);
        let mut ended = HashSet::new();
        assert!(command_running(&dir, &mut ended, later));
        child.kill().unwrap();
        child.wait().unwrap();
        assert!(!command_running(&dir, &mut ended, later));
        assert!(ended.contains(&out));
        fs::remove_dir_all(&dir).unwrap();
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
    fn a_run_goes_to_its_project_not_to_a_session_opened_in_the_home_folder() {
        let h = home().to_string_lossy().into_owned();
        let mut chief = sess("chief", State::Done, 5_000, true, "game");
        chief.tool = "codex";
        let out = vec![
            // a Codex chief in the project, a little less recent than a terminal session opened in ~
            (chief, meta("o1", 1_000, "/dev/game", false)),
            (sess("home", State::Done, 10_000, false, &h), meta("o2", 9_000, &h, false)),
            // a Claude run the Codex chief started in a lane worktree of the project
            (sess("run", State::Running, 10_050, false, "game"), meta("o3", 10_000, "/wt/atl-0058-c/game", true)),
        ];
        let got = nest(out, &mut HashMap::new());
        let subs: Vec<(&str, Vec<&str>, State)> = got.iter().map(|s| (s.id.as_str(), s.subs.iter().map(|x| x.id.as_str()).collect(), s.state)).collect();
        assert_eq!(subs, vec![("chief", vec!["run"], State::Running), ("home", vec![], State::Done)]);
    }

    #[test]
    fn compacted_conversation_continued_under_a_new_id_shows_once() {
        let m = |o: &str, derived: &[&str], headless: bool| Meta {
            origin: Some(o.into()), started_ms: Some(1_000), cwd: Some("/dev/app".into()), headless,
            derived: derived.iter().map(|d| d.to_string()).collect(), ..Meta::default()
        };
        let out = vec![
            (sess("new", State::Done, 9_000, true, "app"), m("o2", &["old"], false)),
            (sess("old", State::Idle, 5_000, false, "app"), m("o1", &[], false)),
            (sess("run", State::Done, 4_000, false, "app"), Meta { started_ms: Some(3_000), ..m("o3", &[], true) }),
            // a fork the user opened in the app stays a conversation of its own
            (sess("fork", State::Done, 8_000, true, "app"), Meta { started_ms: Some(9_000), ..m("o4", &["new"], false) }),
        ];
        let got = nest(out, &mut HashMap::new());
        let ids: Vec<&str> = got.iter().map(|s| s.id.as_str()).collect();
        assert_eq!(ids, vec!["new", "fork"]);
        let subs: Vec<(&str, &str)> = got[0].subs.iter().map(|x| (x.id.as_str(), x.kind)).collect();
        assert_eq!(subs, vec![("old", "copy"), ("run", "run")]); // a run of the earlier session goes to the one going on
    }

    #[test]
    fn busy_agent_does_not_restart_its_limited_parents_clock() {
        let mut parent = sess("p", State::Done, 5_000, true, "app");
        parent.turn_ms = Some(1_000);
        parent.limit = Some(LimitHit { kind: "limit", at_ms: 5_000, resets_ms: None, text: String::new() });
        let agent = LiveSub { id: "child".into(), tool: "claude", title: String::new(),
            state: State::Running, updated_ms: 9_000, kind: "agent" };
        promote(&mut parent, &[agent]);
        assert_eq!(parent.state, State::Running);
        assert!(parent.limit.is_some());
        assert_eq!(parent.turn_ms, None);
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
        // a long-finished run whose log stopped mid-turn: the app rewrote it (fresh file time) when the parent reopened
        let old = r#"{"type":"assistant","timestamp":"2026-11-13T09:00:00.000Z","message":{"role":"assistant","stop_reason":"tool_use","content":[{"type":"tool_use","id":"t0","name":"Bash","input":{}}]}}"#;
        write(&sub, "agent-ddd.jsonl", &[old]);
        let t0 = SystemTime::UNIX_EPOCH + Duration::from_millis(iso_ms("2026-11-13T10:03:00.000Z").unwrap() as u64);
        let mut l = Live::default();
        let len = |p: &Path| fs::metadata(p).unwrap().len();
        let got = l.claude_agents(&parent, len(&parent), t0);
        let ids: Vec<(&str, &str)> = got.iter().map(|x| (x.id.as_str(), x.title.as_str())).collect();
        assert!(ids.contains(&("aaa", "Critical review")) && ids.contains(&("bbb", "subagent")) && ids.len() == 2);
        let note = r#"{"type":"user","timestamp":"2026-11-13T10:02:00.000Z","message":{"role":"user","content":"<task-notification>\n<task-id>bbb</task-id>\n<status>stopped</status>"}}"#;
        let parent = write(&d, "p1.jsonl", &[user, asst_end, note]);
        let got = l.claude_agents(&parent, len(&parent), t0);
        assert_eq!(got.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(), vec!["aaa"]);
        // resumed after it stopped (the parent's SendMessage once a usage limit reset): working again, same id
        let later = r#"{"type":"assistant","timestamp":"2099-01-01T00:00:00.000Z","message":{"role":"assistant","stop_reason":"tool_use","content":[{"type":"tool_use","id":"t2","name":"Bash","input":{}}]}}"#;
        write(&sub, "agent-bbb.jsonl", &[user, busy, later]);
        let mut ids: Vec<String> = l.claude_agents(&parent, len(&parent), t0).into_iter().map(|x| x.id).collect();
        ids.sort();
        assert_eq!(ids, vec!["aaa", "bbb"]);
        // and its next stop notifies again
        let parent = write(&d, "p1.jsonl", &[user, asst_end, note, note]);
        let got = l.claude_agents(&parent, len(&parent), t0);
        assert_eq!(got.iter().map(|x| x.id.as_str()).collect::<Vec<_>>(), vec!["aaa"]);
        let mut s = sess("p1", State::Done, 5_000, true, "app");
        promote(&mut s, &got);
        assert_eq!(s.state, State::Running);
        let _ = fs::remove_dir_all(&d);
    }

    #[test]
    fn a_flood_of_one_tool_leaves_the_others_listed() {
        let at = |s: u64| std::time::UNIX_EPOCH + Duration::from_secs(s);
        let mut f: Vec<_> = (0..200).map(|i| (PathBuf::from(format!("a{i}")), "antigravity", 1, at(1000 + i))).collect();
        f.push((PathBuf::from("c"), "claude", 1, at(1)));
        newest_per_tool(&mut f);
        assert_eq!((f.len(), f.last().unwrap().1), (CANDIDATES + 1, "claude"));
    }

    #[test]
    fn a_thread_with_two_record_files_is_listed_once() {
        let mut out = vec![(sess("a", State::Done, 1, true, "p"), meta("cli", 0, "/p", false)),
                           (sess("a", State::Running, 2, true, "p"), meta("cli", 0, "/p", false))];
        one_per_id(&mut out);
        assert_eq!((out.len(), out[0].0.updated_ms), (1, 2));
    }

    #[test]
    fn needle_is_a_literal_prompt_piece() {
        assert_eq!(needle("Read tool ile test/media/hls2 \"x\"").as_deref(), Some("Read tool ile test/media/hls2"));
        assert_eq!(needle("kısa"), None);
    }

    fn pb_len(field: u64, body: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        let put = |mut v: u64, out: &mut Vec<u8>| loop {
            let b = (v & 0x7f) as u8;
            v >>= 7;
            if v == 0 { out.push(b); break } else { out.push(b | 0x80) }
        };
        put(field << 3 | 2, &mut out);
        put(body.len() as u64, &mut out);
        out.extend_from_slice(body);
        out
    }
    fn pb_ts_msg(secs: u64) -> Vec<u8> {
        let mut b = vec![0x08];
        let mut v = secs;
        loop { let x = (v & 0x7f) as u8; v >>= 7; if v == 0 { b.push(x); break } b.push(x | 0x80) }
        b
    }

    #[test]
    fn agy_cli_run_reads_prompt_folder_and_state() {
        let d = std::env::temp_dir().join(format!("tc-live-agy-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        let db = d.join("dd5b7a65-2535-44f2-8081-8dafdc8e48cf.db");
        let c = rusqlite::Connection::open(&db).unwrap();
        c.execute_batch("CREATE TABLE steps (idx INTEGER, step_type INTEGER, status INTEGER, metadata BLOB, step_payload BLOB);
                         CREATE TABLE trajectory_metadata_blob (id TEXT, data BLOB);").unwrap();
        let prompt = "Sıfırdan bir web sitesi geliştir: Cüzdan Defteri";
        let payload = [vec![0x08, 0x0e], pb_len(19, &pb_len(2, prompt.as_bytes()))].concat();
        let meta = |a: u64, b: u64| [pb_len(1, &pb_ts_msg(a)), vec![0x18, 0x02], pb_len(6, &pb_ts_msg(b))].concat();
        c.execute("INSERT INTO steps VALUES (0, 14, 3, ?1, ?2)", rusqlite::params![pb_len(1, &pb_ts_msg(1_800_000_000)), payload]).unwrap();
        c.execute("INSERT INTO steps VALUES (1, 15, 8, ?1, x'')", rusqlite::params![meta(1_800_000_010, 1_800_000_030)]).unwrap();
        let blob = [b"\n2\n.file:///Users/x/dev/site%20test/carbon".to_vec(), vec![0x1a, 0x00]].concat();
        c.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?1)", [blob]).unwrap();
        drop(c);
        let p = parse_agy(&db).unwrap();
        assert!(!p.skip && p.meta.headless);
        assert_eq!(p.session.tool, "antigravity");
        assert_eq!(p.session.id, "dd5b7a65-2535-44f2-8081-8dafdc8e48cf");
        assert_eq!(p.session.title, prompt);
        assert_eq!(p.meta.cwd.as_deref(), Some("/Users/x/dev/site test/carbon"));
        assert_eq!(p.session.project, "site test");
        assert_eq!(p.session.state, State::Running);
        assert_eq!(p.meta.started_ms, Some(1_800_000_000_000));
        assert_eq!(p.session.updated_ms, 1_800_000_030_000);
        assert_eq!(p.session.turn_ms, Some(1_800_000_000_000));
        assert!(p.meta.needle.as_deref().is_some_and(|n| prompt.starts_with(n)));
        // the run nests under the Claude conversation working in the parent folder, which shows as running
        let mut parent = sess("claude-main", State::Done, 1_799_999_990_000, true, "site test");
        parent.tool = "claude";
        let pm = Meta { started_ms: Some(1_799_999_000_000), cwd: Some("/Users/x/dev/site test".into()), path: d.join("none.jsonl"), ..Meta::default() };
        let got = nest(vec![(parent, pm), (p.session.clone(), p.meta.clone())], &mut HashMap::new());
        assert_eq!(got.len(), 1);
        assert_eq!(got[0].subs[0].tool, "antigravity");
        assert_eq!(got[0].state, State::Running);
        // finished: last step done
        rusqlite::Connection::open(&db).unwrap().execute("UPDATE steps SET status = 3 WHERE idx = 1", []).unwrap();
        let p = parse_agy(&db).unwrap();
        assert_eq!(p.session.state, State::Done);
        assert_eq!(p.session.ended_ms, Some(1_800_000_030_000));
        let _ = fs::remove_dir_all(&d);
    }
}
