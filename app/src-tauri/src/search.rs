//! Word search over what was said in the conversations (Claude Code, Codex, Antigravity). No index and no second copy
//! of the text: the records are read again on every search, in parallel. Only the user's and the assistant's words are
//! searched, not tool output or injected context.

use serde::Serialize;
use serde_json::Value;
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

const MAX_HITS: usize = 100;
const SNIPPETS: usize = 3;

#[derive(Serialize, Clone)]
pub struct Snippet {
    pub role: &'static str,
    pub at: String,
    pub text: String,
}

#[derive(Serialize)]
pub struct Hit {
    pub tool: &'static str,
    pub id: String,
    /// working folder, for conversations the app has no detail of
    pub folder: String,
    pub count: usize,
    pub last: String,
    pub snippets: Vec<Snippet>,
}

#[derive(Serialize)]
pub struct Found {
    pub hits: Vec<Hit>,
    /// conversations with a match, before the list was cut
    pub total: usize,
    /// records that could not be read (compressed or unreadable)
    pub skipped: usize,
}

struct Record {
    tool: &'static str,
    id: String,
    path: PathBuf,
}

/// One char in, one char out (so positions in the folded text are positions in the original): case and Turkish
/// diacritics do not matter.
fn fold_char(c: char) -> char {
    match c {
        'İ' | 'ı' | 'I' | 'î' | 'Î' => 'i',
        'ç' | 'Ç' => 'c',
        'ğ' | 'Ğ' => 'g',
        'ö' | 'Ö' => 'o',
        'ş' | 'Ş' => 's',
        'ü' | 'Ü' | 'û' | 'Û' => 'u',
        'â' | 'Â' => 'a',
        c if c.is_ascii() => c.to_ascii_lowercase(),
        c => c.to_lowercase().next().unwrap_or(c),
    }
}

fn fold(s: &str) -> String {
    s.chars().map(fold_char).collect()
}

fn injected(text: &str) -> bool {
    let t = text.trim_start();
    ["<system-reminder", "<command-", "<local-command", "<task-notification", "<environment_context", "<user_instructions",
        "<turn_aborted", "# AGENTS.md"]
        .iter()
        .any(|p| t.starts_with(p))
}

/// (role, text blocks) of one record line, when it is something a person or the assistant said.
fn said(tool: &str, v: &Value) -> Option<(&'static str, Vec<String>)> {
    let role = |r: &str| match r {
        "user" => Some("user"),
        "assistant" => Some("assistant"),
        _ => None,
    };
    let blocks = |content: &Value| -> Vec<String> {
        match content {
            Value::String(s) => vec![s.clone()],
            Value::Array(a) => a
                .iter()
                .filter(|b| matches!(b["type"].as_str(), Some("text" | "input_text" | "output_text")))
                .filter_map(|b| b["text"].as_str().map(str::to_owned))
                .collect(),
            _ => Vec::new(),
        }
    };
    let (who, texts) = match tool {
        "claude" => {
            if v["isMeta"].as_bool() == Some(true) || v["isCompactSummary"].as_bool() == Some(true) {
                return None;
            }
            (role(v["type"].as_str()?)?, blocks(&v["message"]["content"]))
        }
        "codex" => {
            let p = &v["payload"];
            if v["type"] != "response_item" || p["type"] != "message" {
                return None;
            }
            (role(p["role"].as_str()?)?, blocks(&p["content"]))
        }
        _ => {
            let who = match v["type"].as_str()? {
                "USER_INPUT" => "user",
                "PLANNER_RESPONSE" => "assistant",
                _ => return None,
            };
            (who, blocks(&v["content"]))
        }
    };
    let texts: Vec<String> = texts.into_iter().filter(|t| !injected(t)).collect();
    (!texts.is_empty()).then_some((who, texts))
}

fn snippet(text: &str, folded: &str, word: &str) -> String {
    let at = folded.find(word).map(|b| folded[..b].chars().count()).unwrap_or(0);
    let from = at.saturating_sub(60);
    let cut: String = text.chars().skip(from).take(200).collect();
    let one_line = cut.split_whitespace().collect::<Vec<_>>().join(" ");
    let more = text.chars().nth(from + 200).is_some();
    format!("{}{}{}", if from > 0 { "…" } else { "" }, one_line, if more { "…" } else { "" })
}

fn scan(record: &Record, words: &[String]) -> std::io::Result<Option<Hit>> {
    let file = std::fs::File::open(&record.path)?;
    let source: Box<dyn Read> = if record.path.extension().is_some_and(|x| x == "zst") {
        Box::new(zstd::stream::read::Decoder::new(file)?)
    } else {
        Box::new(file)
    };
    let mut reader = BufReader::with_capacity(1 << 20, source);
    let mut line = Vec::new();
    let mut hit = Hit { tool: record.tool, id: record.id.clone(), folder: String::new(), count: 0, last: String::new(),
        snippets: Vec::new() };
    loop {
        line.clear();
        if reader.read_until(b'\n', &mut line)? == 0 {
            break;
        }
        let raw = String::from_utf8_lossy(&line);
        if hit.folder.is_empty() {
            if let Some(rest) = raw.split("\"cwd\":\"").nth(1) {
                hit.folder = rest.split('"').next().unwrap_or("").rsplit(['/', '\\']).next().unwrap_or("").to_owned();
            }
        }
        // cheap test on the raw line first: most lines are tool output without the words
        let cheap = fold(&raw);
        if !words.iter().all(|w| cheap.contains(w.as_str())) {
            continue;
        }
        let Ok(v) = serde_json::from_str::<Value>(&raw) else { continue };
        let Some((role, texts)) = said(record.tool, &v) else { continue };
        let text = texts.join("\n");
        let folded = fold(&text);
        if !words.iter().all(|w| folded.contains(w.as_str())) {
            continue;
        }
        let at = v["timestamp"].as_str().or_else(|| v["created_at"].as_str()).unwrap_or("").to_owned();
        hit.count += 1;
        if at > hit.last {
            hit.last = at.clone();
        }
        // the newest matches are kept
        hit.snippets.push(Snippet { role, at, text: snippet(&text, &folded, &words[0]) });
        if hit.snippets.len() > SNIPPETS {
            hit.snippets.remove(0);
        }
    }
    Ok((hit.count > 0).then_some(hit))
}

fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else { return };
    for e in entries.flatten() {
        let Ok(kind) = e.file_type() else { continue };
        if kind.is_dir() {
            walk(&e.path(), out);
        } else if kind.is_file() {
            out.push(e.path());
        }
    }
}

fn home() -> PathBuf {
    std::env::var_os("HOME").or_else(|| std::env::var_os("USERPROFILE")).map(PathBuf::from).unwrap_or_default()
}

/// The records of every tool.
fn records(claude: &Path, codex: &Path, gemini: &Path) -> Vec<Record> {
    let mut out = Vec::new();
    let projects = claude.join("projects");
    let mut files = Vec::new();
    walk(&projects, &mut files);
    for path in files {
        if path.extension().is_none_or(|x| x != "jsonl") {
            continue;
        }
        // <project>/<session>.jsonl, or <project>/<session>/subagents/…: a subagent belongs to its conversation
        let Ok(rel) = path.strip_prefix(&projects) else { continue };
        let Some(second) = rel.components().nth(1) else { continue };
        let id = second.as_os_str().to_string_lossy().trim_end_matches(".jsonl").to_owned();
        out.push(Record { tool: "claude", id, path });
    }
    let mut files = Vec::new();
    walk(&codex.join("sessions"), &mut files);
    walk(&codex.join("archived_sessions"), &mut files);
    for path in files.iter().cloned() {
        let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        if !name.starts_with("rollout-") {
            continue;
        }
        let stem = match name.strip_suffix(".jsonl.zst") {
            // Codex keeps the plain file while it writes: never count the same rollout twice
            Some(s) if !files.contains(&path.with_extension("")) => s,
            Some(_) => continue,
            None => match name.strip_suffix(".jsonl") {
                Some(s) => s,
                None => continue,
            },
        };
        // rollout-<date>-<36 char id>
        let id = stem.get(stem.len().saturating_sub(36)..).unwrap_or(stem).to_owned();
        out.push(Record { tool: "codex", id, path });
    }
    for root in ["antigravity", "antigravity-cli", "antigravity-ide"] {
        let Ok(entries) = std::fs::read_dir(gemini.join(root).join("brain")) else { continue };
        for e in entries.flatten() {
            let path = e.path().join(".system_generated/logs/transcript.jsonl");
            if path.is_file() {
                out.push(Record { tool: "antigravity", id: e.file_name().to_string_lossy().into_owned(), path });
            }
        }
    }
    out
}

fn run(all: Vec<Record>, query: &str) -> Found {
    let words: Vec<String> = query.chars().take(200).collect::<String>().split_whitespace().map(fold).collect();
    if words.iter().map(|w| w.chars().count()).sum::<usize>() < 2 {
        return Found { hits: Vec::new(), total: 0, skipped: 0 };
    }
    let next = AtomicUsize::new(0);
    let skipped = AtomicUsize::new(0);
    let found: Mutex<BTreeMap<(&'static str, String), Hit>> = Mutex::new(BTreeMap::new());
    let threads = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4).min(8);
    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| loop {
                let Some(record) = all.get(next.fetch_add(1, Ordering::Relaxed)) else { break };
                let hit = match scan(record, &words) {
                    Ok(Some(hit)) => hit,
                    Ok(None) => continue,
                    Err(_) => {
                        skipped.fetch_add(1, Ordering::Relaxed);
                        continue;
                    }
                };
                let mut map = found.lock().unwrap_or_else(|p| p.into_inner());
                match map.get_mut(&(hit.tool, hit.id.clone())) {
                    // a conversation spread over several records (subagents): one row
                    Some(have) => {
                        have.count += hit.count;
                        have.snippets.extend(hit.snippets);
                        have.snippets.sort_by(|a, b| a.at.cmp(&b.at));
                        let extra = have.snippets.len().saturating_sub(SNIPPETS);
                        have.snippets.drain(..extra);
                        if hit.last > have.last {
                            have.last = hit.last;
                        }
                    }
                    None => {
                        map.insert((hit.tool, hit.id.clone()), hit);
                    }
                }
            });
        }
    });
    let mut hits: Vec<Hit> = found.into_inner().unwrap_or_else(|p| p.into_inner()).into_values().collect();
    hits.sort_by(|a, b| b.last.cmp(&a.last));
    let total = hits.len();
    hits.truncate(MAX_HITS);
    Found { hits, total, skipped: skipped.into_inner() }
}

pub fn search(query: &str) -> Found {
    let env = |key: &str, default: &str| std::env::var_os(key).map(PathBuf::from).unwrap_or_else(|| home().join(default));
    let all = records(&env("CLAUDE_CONFIG_DIR", ".claude"), &env("CODEX_HOME", ".codex"),
        &env("TOKEN_COUNTER_GEMINI_DIR", ".gemini"));
    run(all, query)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_what_was_said_and_not_tool_output() {
        let root = std::env::temp_dir().join(format!("tc-search-{}", std::process::id()));
        let claude = root.join("claude/projects/-x-app/s1/subagents");
        std::fs::create_dir_all(&claude).unwrap();
        let line = |kind: &str, content: &str| {
            format!("{{\"type\":\"{kind}\",\"cwd\":\"/x/app\",\"timestamp\":\"2026-12-01T10:00:00Z\",\"message\":{{\"content\":{content}}}}}\n")
        };
        std::fs::write(root.join("claude/projects/-x-app/s1.jsonl"),
            line("user", "\"Şifre KURULUMU nasıl?\"")
                + &line("user", "[{\"type\":\"tool_result\",\"content\":\"sifre kurulumu log\"}]")
                + &line("user", "\"<system-reminder>sifre kurulumu</system-reminder>\""))
        .unwrap();
        let codex = root.join("codex/sessions/2026");
        std::fs::create_dir_all(&codex).unwrap();
        let id = "01a2cba2-1860-73e2-bad4-a2a1ddcc6067";
        let said = "{\"type\":\"response_item\",\"payload\":{\"type\":\"message\",\"role\":\"user\",\"content\":[{\"type\":\"input_text\",\"text\":\"zzz arşivde kalan\"}]}}\n";
        std::fs::write(codex.join(format!("rollout-2026-12-01T10-00-00-{id}.jsonl.zst")),
            zstd::stream::encode_all(said.as_bytes(), 1).unwrap()).unwrap();
        let packed = run(records(&root.join("none"), &root.join("codex"), &root.join("none")), "arsivde");
        assert_eq!((packed.total, packed.hits[0].id.as_str()), (1, id));
        std::fs::write(claude.join("a.jsonl"), line("assistant", "[{\"type\":\"text\",\"text\":\"sifre kurulumu tamam\"}]")).unwrap();
        let all = records(&root.join("claude"), &root.join("none"), &root.join("none"));
        let found = run(all, "sifre kurulum");
        assert_eq!(found.total, 1);
        let hit = &found.hits[0];
        assert_eq!((hit.id.as_str(), hit.folder.as_str(), hit.count), ("s1", "app", 2));
        assert!(hit.snippets.iter().any(|s| s.text.contains("Şifre KURULUMU")));
        let all = records(&root.join("claude"), &root.join("none"), &root.join("none"));
        assert_eq!(run(all, "a").total, 0);
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// Timing on this machine's real records: cargo test --release real_search -- --ignored --nocapture
    #[test]
    #[ignore]
    fn real_search() {
        let started = std::time::Instant::now();
        let found = search("wireguard");
        println!("{} conversations, {} skipped, {:?}", found.total, found.skipped, started.elapsed());
    }
}
