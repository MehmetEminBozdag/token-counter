//! Reopens the Claude desktop app after it closed itself for an update. It installs updates while the user is away and
//! often does not come back, which also ends remote access to its conversations. Its own log tells such an exit from
//! the user quitting: only the former is undone. macOS only; nothing is installed and nothing in the app is touched.
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const APP_ID: &str = "com.anthropic.claudefordesktop";
/// The app gets this long to come back by itself (it did so in 3 s the one time it worked); the installer takes ~1 s.
const WAIT_MS: i64 = 30_000;
/// The installer waits in the background for the exit, then takes a second; one still there after this is stuck.
const INSTALL_MS: i64 = 10 * 60_000;
const RETRY_MS: i64 = 60_000;
const MAX_TRIES: u32 = 3;
/// The exit follows the update line within seconds; a later end of the log is another exit.
const EXIT_MS: i64 = 5 * 60_000;
/// An older exit is left alone: the user has seen the app closed since.
const MAX_AGE_MS: i64 = 12 * 3600_000;
const TAIL: u64 = 2 << 20;

#[derive(Debug, PartialEq)]
pub enum Act {
    Nothing,
    Open,
    Opened,
    Failed,
}

#[derive(Default)]
pub struct Watch {
    gone_ms: Option<i64>,
    /// why it is closed, looked up once per exit
    update: Option<bool>,
    tries: u32,
    next_ms: i64,
}

impl Watch {
    /// `for_update` and `installing` are only asked when they matter.
    pub fn step(&mut self, now: i64, running: bool, for_update: impl Fn() -> bool, installing: impl Fn() -> bool) -> Act {
        if running {
            let ours = self.tries > 0 && self.tries <= MAX_TRIES;
            *self = Watch::default();
            return if ours { Act::Opened } else { Act::Nothing };
        }
        let gone = *self.gone_ms.get_or_insert(now);
        if now - gone < WAIT_MS || now < self.next_ms || !*self.update.get_or_insert_with(for_update)
            || (now - gone < INSTALL_MS && installing()) {
            return Act::Nothing;
        }
        self.next_ms = now + RETRY_MS;
        self.tries += 1;
        if self.tries <= MAX_TRIES {
            return Act::Open;
        }
        self.update = Some(false); // given up until it runs again
        Act::Failed
    }
}

/// Local time at the start of a log line ("2026-12-29 04:12:20 [info] …").
fn line_ms(line: &str) -> Option<i64> {
    use chrono::{Local, NaiveDateTime, TimeZone};
    let t = NaiveDateTime::parse_from_str(line.get(..19)?, "%Y-%m-%d %H:%M:%S").ok()?;
    Local.from_local_datetime(&t).earliest().map(|d| d.timestamp_millis())
}

/// Whether the log ends with the app closing itself for an update.
fn closed_for_update(log: &str, now: i64) -> bool {
    let Some(end) = log.lines().rev().find_map(line_ms) else { return false };
    for l in log.lines().rev() {
        let Some(rest) = l.get(19..) else { continue };
        if rest.starts_with(" [info] Starting app") {
            return false;
        }
        if rest.starts_with(" [info] [stealth-update] Triggering stealth update") {
            return line_ms(l).is_some_and(|t| end - t < EXIT_MS && now - t < MAX_AGE_MS);
        }
    }
    false
}

fn tail(p: &Path) -> String {
    let read = || -> std::io::Result<Vec<u8>> {
        let mut f = std::fs::File::open(p)?;
        let len = f.metadata()?.len();
        f.seek(SeekFrom::Start(len.saturating_sub(TAIL)))?;
        let mut b = Vec::new();
        f.take(TAIL).read_to_end(&mut b)?;
        Ok(b)
    };
    String::from_utf8_lossy(&read().unwrap_or_default()).into_owned()
}

fn log_says_update(now: i64) -> bool {
    let dir = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default().join("Library/Logs/Claude");
    // the log may have been rolled over right before the exit
    closed_for_update(&(tail(&dir.join("main1.log")) + "\n" + &tail(&dir.join("main.log"))), now)
}

fn installing() -> bool {
    Command::new("/usr/bin/pgrep").args(["-f", "com.anthropic.claudefordesktop.ShipIt"])
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status().map_or(false, |s| s.success())
}

#[cfg(target_os = "macos")]
fn running() -> bool {
    use objc2_app_kit::NSRunningApplication;
    let apps = NSRunningApplication::runningApplicationsWithBundleIdentifier(&objc2_foundation::NSString::from_str(APP_ID));
    apps.iter().any(|a| !a.isTerminated())
}

#[cfg(not(target_os = "macos"))]
fn running() -> bool {
    true
}

/// Called every few seconds from the live loop.
pub fn tick(w: &mut Watch, on: bool) {
    if !on || !cfg!(target_os = "macos") {
        *w = Watch::default();
        return;
    }
    let now = crate::resume::now_ms();
    match w.step(now, running(), || log_says_update(now), installing) {
        Act::Nothing => {}
        Act::Open => {
            // in the background: the user may be working in another app
            let _ = Command::new("/usr/bin/open").args(["-g", "-b", APP_ID])
                .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
        }
        Act::Opened => crate::resume::notify("Claude yeniden açıldı", "Güncelleme için kapanmıştı", None),
        Act::Failed => crate::resume::notify("Claude kapalı kaldı", "Güncelleme için kapandı ve yeniden açılamadı", None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const START: &str = "2026-12-27 21:53:01 [info] Starting app {\n  isPackaged: true\n}\n";
    const UPDATE: &str = "2026-12-29 04:12:20 [info] [stealth-update] Triggering stealth update after idle timeout\n";
    const QUIT: &str = "2026-12-29 04:12:22 [info] willQuit: handler fired, going down\n";

    #[test]
    fn only_an_exit_for_an_update_counts() {
        let now = line_ms(QUIT).unwrap() + 40_000;
        assert!(closed_for_update(&format!("{START}{UPDATE}{QUIT}"), now));
        assert!(!closed_for_update(&format!("{START}{QUIT}"), now)); // the user quit it
        assert!(!closed_for_update(&format!("{UPDATE}{QUIT}{}", START.replace("27 21:53", "29 04:13")), now)); // came back, then quit
        assert!(!closed_for_update(&format!("{UPDATE}{}", QUIT.replace("04:12", "05:12")), now + 3600_000)); // went on for an hour
        assert!(!closed_for_update(&format!("{UPDATE}{QUIT}"), now + MAX_AGE_MS));
        // the words inside another line are not the app's own update line
        assert!(!closed_for_update(&format!("2026-12-29 04:12:20 [info] said: {UPDATE}{QUIT}"), now));
        assert!(!closed_for_update("", now));
    }

    #[test]
    fn it_waits_for_the_app_and_the_installer_and_gives_up() {
        let (yes, no) = (|| true, || false);
        let mut w = Watch::default();
        assert_eq!(w.step(0, true, yes, no), Act::Nothing);
        assert_eq!(w.step(1_000, false, yes, no), Act::Nothing);
        assert_eq!(w.step(4_000, true, yes, no), Act::Nothing); // came back by itself: nothing to say
        assert_eq!(w.step(10_000, false, yes, no), Act::Nothing);
        assert_eq!(w.step(41_000, false, yes, yes), Act::Nothing); // still installing
        assert_eq!(w.step(44_000, false, yes, no), Act::Open);
        assert_eq!(w.step(47_000, false, yes, no), Act::Nothing);
        assert_eq!(w.step(50_000, true, yes, no), Act::Opened);
        assert_eq!(w.step(53_000, true, yes, no), Act::Nothing);
        let mut stuck = Watch::default();
        stuck.step(0, false, yes, yes);
        assert_eq!(stuck.step(INSTALL_MS - 1, false, yes, yes), Act::Nothing);
        assert_eq!(stuck.step(INSTALL_MS, false, yes, yes), Act::Open);
        // closed by the user: asked once, never opened
        assert_eq!(w.step(100_000, false, no, no), Act::Nothing);
        assert_eq!(w.step(140_000, false, no, no), Act::Nothing);
        assert_eq!(w.step(200_000, false, yes, no), Act::Nothing);
        let mut w = Watch::default();
        let acts: Vec<Act> = (0..200).map(|i| w.step(i * 3_000, false, yes, no)).filter(|a| *a != Act::Nothing).collect();
        assert_eq!(acts, [Act::Open, Act::Open, Act::Open, Act::Failed]);
    }

    /// Against this Mac's own log and app (`--ignored`): every recorded update exit is recognised, and the app is seen.
    #[test]
    #[ignore]
    fn real_claude_log() {
        let dir = PathBuf::from(std::env::var_os("HOME").unwrap()).join("Library/Logs/Claude");
        let (mut seen, mut exits) = (0, 0);
        for f in ["main4.log", "main3.log", "main2.log", "main1.log", "main.log"] {
            let text = String::from_utf8_lossy(&std::fs::read(dir.join(f)).unwrap_or_default()).into_owned();
            // the log as it stood right before each start
            for (i, _) in text.match_indices(" [info] Starting app {") {
                let upto = &text[..i.saturating_sub(19)];
                let update = text[i..].lines().take(60).any(|l| l.contains("quit_cause: 'update'"));
                let now = upto.lines().rev().find_map(line_ms).unwrap_or(0) + 40_000;
                exits += 1;
                seen += update as i32;
                println!("{f} {} update={update} seen={}", &text[i - 19..i], closed_for_update(upto, now));
                assert!(update || !closed_for_update(upto, now));
            }
        }
        println!("{exits} exits, {seen} for an update; running now: {}; installing: {}", running(), installing());
        assert!(!log_says_update(crate::resume::now_ms()) || !running());
    }
}
