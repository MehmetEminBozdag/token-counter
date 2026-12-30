//! "Waiting for your answer" and "finished" notifications, worked out from two scans in a row. Nothing is announced for
//! what was already so at the start, for runs started by other agents, or for a stop that has its own notification.
use crate::live::{LiveSession, State};
use std::collections::HashMap;

/// Older changes are not news (a conversation coming back into the list, the Mac waking up).
const FRESH_MS: i64 = 2 * 60_000;

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Kind {
    Waiting,
    Done,
}

/// What to announce: kind, tool, conversation id, title.
pub type News = (Kind, &'static str, String, String);

#[derive(Default)]
pub struct Notices {
    /// conversation → (state, end of the turn, that end already dealt with); None before the first scan
    seen: Option<HashMap<String, (State, Option<i64>, bool)>>,
}

impl Notices {
    pub fn step(&mut self, list: &[LiveSession], now: i64) -> Vec<News> {
        let first = self.seen.is_none();
        let seen = self.seen.get_or_insert_with(HashMap::new);
        let mut out = Vec::new();
        for s in list.iter().filter(|s| !s.headless && s.parent.is_none()) {
            let key = format!("{}:{}", s.tool, s.id);
            let old = seen.get(&key).copied();
            let mut told = first || old.is_some_and(|(_, e, t)| t && e == s.ended_ms);
            if s.state == State::Waiting {
                if !first && old.map(|o| o.0) != Some(State::Waiting) && now - s.updated_ms < FRESH_MS {
                    out.push((Kind::Waiting, s.tool, s.id.clone(), s.title.clone()));
                }
            } else if s.state == State::Done && !told {
                let agents = s.subs.iter().any(|x| x.kind == "agent"); // their report starts the next turn
                let fresh = s.ended_ms.is_some_and(|e| now - e < FRESH_MS);
                if agents || !fresh || s.limit.is_some() || s.app_read == Some(true) {
                    told = true;
                } else if old.is_some_and(|(st, e, _)| st == State::Done && e == s.ended_ms) {
                    // still finished a scan later: a queued follow-up would have started by now
                    told = true;
                    out.push((Kind::Done, s.tool, s.id.clone(), s.title.clone()));
                }
            }
            seen.insert(key, (s.state, s.ended_ms, told));
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::live::test_session;

    fn at(state: State, ended: Option<i64>, updated: i64) -> LiveSession {
        let mut s = test_session("a", "claude");
        (s.state, s.ended_ms, s.updated_ms) = (state, ended, updated);
        s
    }

    fn kinds(v: Vec<News>) -> Vec<Kind> {
        v.into_iter().map(|x| x.0).collect()
    }

    #[test]
    fn each_end_and_each_question_is_told_once() {
        let mut n = Notices::default();
        assert!(n.step(&[at(State::Done, Some(1000), 1000)], 2000).is_empty()); // already so at the start
        assert!(n.step(&[at(State::Done, Some(1000), 1000)], 3000).is_empty());
        n.step(&[at(State::Running, None, 4000)], 4000);
        assert_eq!(kinds(n.step(&[at(State::Waiting, None, 5000)], 5000)), [Kind::Waiting]);
        assert!(n.step(&[at(State::Waiting, None, 5000)], 8000).is_empty());
        n.step(&[at(State::Running, None, 9000)], 9000);
        let done = at(State::Done, Some(10_000), 10_000);
        assert!(n.step(&[done.clone()], 10_000).is_empty()); // one scan later, in case it goes on at once
        assert_eq!(kinds(n.step(&[done.clone()], 13_000)), [Kind::Done]);
        assert!(n.step(&[done], 16_000).is_empty());
    }

    #[test]
    fn stops_agents_and_read_or_old_ends_are_not_told() {
        let base = at(State::Done, Some(10_000), 10_000);
        let mut read = base.clone();
        read.app_read = Some(true);
        let mut headless = base.clone();
        headless.headless = true;
        let mut child = base.clone();
        child.parent = Some("p".into());
        for (s, now) in [(read, 10_000), (headless, 10_000), (child, 10_000), (base, 10_000 + FRESH_MS)] {
            let mut n = Notices::default();
            n.step(&[at(State::Running, None, 9000)], 9000);
            assert!(n.step(&[s.clone()], now).is_empty());
            assert!(n.step(&[s], now + 3000).is_empty());
        }
    }
}
