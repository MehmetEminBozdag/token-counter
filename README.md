<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo/logo-black.png">
  <img src="assets/logo/logo-white.png" width="112" alt="Token Counter logo">
</picture></p>

<h1 align="center">Token Counter</h1>

<p align="center">
  <b>See where your AI coding tokens and money go.</b><br>
  A local-first desktop app for <b>Claude Code</b>, <b>Codex</b> and <b>Antigravity</b>: by day, model, project, conversation and task.
</p>

<p align="center">
  <img alt="macOS" src="https://img.shields.io/badge/macOS-tested-black?logo=apple">
  <img alt="Windows" src="https://img.shields.io/badge/Windows-untested-lightgrey?logo=windows">
  <img alt="Tauri 2" src="https://img.shields.io/badge/Tauri-2-24C8DB?logo=tauri&logoColor=white">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="No telemetry" src="https://img.shields.io/badge/telemetry-none-8A2BE2">
</p>

<p align="center"><picture>
  <source media="(prefers-color-scheme: light)" srcset="assets/screenshots/overview-light.png">
  <img src="assets/screenshots/overview-dark.png" alt="Token Counter overview: spend per tool, daily activity, efficiency, daily spend by model" width="100%">
</picture></p>

<sub>Screenshots use a demo dataset: the numbers are real usage, every title, project and prompt is made up.</sub>

## Why

Subscriptions hide what agentic coding actually costs. Token Counter reads the session logs your tools already
write and turns them into an itemized bill: which model, which project, which conversation, which task, and the
*API list-price equivalent* of every recorded call. Nothing leaves your machine.

- **Private by design.** No account, no telemetry, nothing sent anywhere, no HTTP server, no open port, no background
  service. It only reads local logs (`~/.claude`, `~/.codex`, `~/.gemini/antigravity*`).
- **Numbers you can check.** Calls, tokens and cost follow [CodeBurn](https://github.com/getagentseal/codeburn)'s
  accounting rules (an independent re-implementation; CodeBurn is not needed). Unknown models are never counted as free.
- **Light and native.** A small Tauri app using the system WebView (WKWebView on macOS, WebView2 on Windows).
  After the first scan, a refresh takes well under a second.

## Features

### Conversations, down to the task

Every conversation with its project, tool, models, active time, calls, tokens and cost. Open one to see its tasks on a
timeline (subagents and forks included), the models it used and an estimate of what filled its context.

<img src="assets/screenshots/sessions-dark.png" alt="Sessions table with one conversation expanded: task timeline, models, context breakdown" width="100%">

### Spend by model and project

Daily spend stacked by model, spend per project, and a cost-flow diagram from model to project.

<img src="assets/screenshots/spend-dark.png" alt="Spend: daily spend by model, by project, model to project flow" width="100%">

<table>
  <tr>
    <td width="50%"><img src="assets/screenshots/models-dark.png" alt="Models table with calls, tokens, cache hit and cost per model"><br><b>Models</b> · calls, input/output, cache, cost per call, one-shot rate</td>
    <td width="50%"><img src="assets/screenshots/optimize-dark.png" alt="Optimize: improvement signals such as long tool output"><br><b>Optimize</b> · waste signals and context-heavy conversations, with a concrete fix</td>
  </tr>
  <tr>
    <td width="50%"><img src="assets/screenshots/plans-dark.png" alt="Plans: Codex and Claude usage windows and subscription value"><br><b>Plans</b> · 5-hour and weekly limit windows, subscription value</td>
    <td width="50%"><img src="assets/screenshots/orkestra-dark.png" alt="Orkestra: timeline of a multi-agent job with lanes"><br><b>Orkestra</b> · timeline of multi-agent jobs (optional skill)</td>
  </tr>
</table>

### Menu bar

<img align="right" src="assets/screenshots/tray-dark.png" alt="Menu-bar popover with live conversations" width="300">

The app lives in the menu bar (system tray on Windows). The popover shows your latest conversations live:

- a spinner while a turn runs,
- an orange ring when the agent asked you something and waits for the answer (the menu-bar icon turns orange too),
- a blue dot when a turn finished and you have not looked at it yet.

Running subagents and background runs are listed under the conversation that started them. Click a conversation to
open it in its own app (Claude desktop, Codex). Notifications for "waiting for you" and "finished" can be switched off.
On macOS, Token Counter also reopens the Claude desktop app when it closed itself for an update and did not come back
(not when you quit it; can be switched off). A second tab shows daily and weekly usage, trend, calendar and forecast.

### Continue after the usage limit or a lost connection

When a Claude Code or Codex turn stops on the usage limit, Token Counter notices it, reads the reset time from the
error, and can send *"continue where you left off"* to the same conversation once the limit resets, so a long task
started at night does not wait for you until morning.

- Three modes: **ask** (notification, approve in the menu), **ask when low** (asks ahead for running tasks once the
  5-hour window passes 70/80/90 %), **always**.
- A turn cut off by a **lost connection** continues once you are back online. While such a conversation waits, Token
  Counter checks at most every 15–60 seconds whether the provider's address can be reached (an HTTPS HEAD request
  without any of your data). This is its only network access of its own. Two things go through your own `claude` CLI:
  reading your real limits (`/usage`, no model call), and handing the "continue" message to a conversation open in the
  Claude app (one small Haiku call; the conversation's text is not part of it).
- An approval covers later stops of the same conversation; it shows as *auto-continue* next to the name.
- Safe by default: nothing is sent if you continued the conversation yourself in the meantime, one message per stop,
  the permission mode is taken from the conversation and never raised. Commands run with a fixed argument list, no shell.
- Codex threads continue inside the Codex app when it is installed, so you see the work there.

This is the only feature that talks to a model: it runs your own `claude` / `codex` CLI. The default mode is **ask**,
so nothing is sent without your approval until you choose otherwise in Settings.

<br clear="right">

## How it works

```
session logs on disk ──► core CLI (Python, stdlib only) ──JSON──► Tauri shell (Rust) ──IPC──► React UI
                         scripts/tokencounter.py                   app/src-tauri            app/src
```

The window is only a view. The Rust shell runs the core with a fixed argument list and hands its JSON to the UI over
IPC. The core keeps a per-file cache and a persistent call ledger, so history survives even after a tool deletes its
old logs. Switching periods and tools is computed in the UI and is instant. The Tauri capability set is minimal
(`core:default` and window dragging); no shell, file-system or HTTP plugin.

| Path | What |
|---|---|
| `scripts/tokencounter.py` | Core CLI: `snapshot` (JSON contract `token-counter/snapshot@2`), `version` |
| `scripts/usage_ledger.py` | Call ledger with CodeBurn's rules: every transcript incl. subagents, message-id dedup, Codex counter/fork rules, Antigravity SQLite, price snapshot |
| `scripts/sohbet-ozet.py` | Conversation detail: tasks and their timing, subagents, context, waste signals |
| `scripts/hat-analiz.py` | Context breakdown and waste signals (no prompt or tool content in the output) |
| `scripts/api-tarifeler.json`, `scripts/pricing-snapshot.json` | Prices with source and verification date |
| `app/` | Desktop app: Tauri 2 + React 19 + Vite (pnpm) |
| `app/src-tauri/src/live.rs`, `resume.rs` | Menu-bar live state; continue after the usage limit |
| `SKILL.md`, `agents/`, `scripts/*-lane.sh` | Optional Orkestra skill for Claude Code |
| `tools/demo-snapshot.py`, `tools/readme-shots.cjs` | Anonymized demo data and these screenshots |

## Install

Prebuilt packages are not published yet; build from source.

**Requirements:** Python 3.9+ (3.14+ also reads compressed Codex `.jsonl.zst` archives), Node 22+, pnpm 10,
Rust stable ≥ 1.90. On Windows also the WebView2 runtime (preinstalled on Windows 11).

```bash
git clone https://github.com/MehmetEminBozdag/token-counter.git
cd token-counter/app
pnpm install
pnpm tauri build          # macOS: .app / .dmg · Windows: NSIS installer
```

On macOS, this builds only when sources changed and installs into `~/Applications`:

```bash
bash app/scripts/install-macos.sh
```

The core also works on its own:

```bash
python3 -I scripts/tokencounter.py snapshot --pretty > snapshot.json
```

> **Platform status.** Developed and used daily on macOS. The code has Windows paths and a Windows bundle target,
> but it has not been built or tested on Windows yet; reports and fixes are welcome.

## Configuration

Optional and personal (never committed): `~/.config/token-counter/config.json`
(Windows: `%APPDATA%\token-counter\config.json`, or set `TOKEN_COUNTER_CONFIG`). See `config.example.json`.

| Key | Meaning |
|---|---|
| `projectsRoot` | Folder whose children are treated as project names (default `~/dev`) |
| `renamedProjects` | `{ "old-folder": "new-name" }` to merge history after renaming a project |
| `archivePath` | Where summaries of conversations whose raw logs were deleted are kept |

In the app: language (English / Türkçe), theme, whether compressed Codex archives are counted, and the
continue-after-limit mode.

## Orkestra (optional)

Orkestra is a Claude Code skill that runs a job as a chief (your session) plus lanes: Claude subagents, Codex and
Antigravity, each picked by risk and by how much of each tool's limit is left. Token Counter's Orkestra section draws
the lane records it writes. The skill's instructions are in Turkish.

```bash
mkdir -p ~/.claude/skills/orkestra ~/.claude/agents
cp -R SKILL.md codex.md agy.md hat-kayit.md kurulum.md orkestra-sablon.md scripts ~/.claude/skills/orkestra/
cp agents/orkestra-*.md ~/.claude/agents/
```

To start it from Codex as well: `cp -R codex-skill/orkestra ~/.codex/skills/` (then `$orkestra`).

Then type `/orkestra` in Claude Code. Codex and Antigravity lanes need their CLIs (`codex`, `agy`).

## Demo data and screenshots

```bash
python3 -I scripts/tokencounter.py snapshot > real.json
python3 -I tools/demo-snapshot.py real.json > demo.json       # refuses to write if any of your text would remain
cd app && pnpm build && node ../tools/readme-shots.cjs ../demo.json ../assets/screenshots
```

## Tests

```bash
python3 -I -m unittest discover -s tests -p 'test_*.py'   # core
cd app && pnpm test && pnpm typecheck                      # UI logic
cd app/src-tauri && cargo test                             # shell
```

## Credits

Accounting rules, fallback price data and parts of the UI design system are adapted from
[CodeBurn](https://github.com/getagentseal/codeburn) (MIT © AgentSeal); see `third_party/codeburn/`.
Orkestra builds on [EminSet](https://github.com/EminSet)'s original Orkestra skill.

## License

[MIT](LICENSE) © 2026 [EminSet](https://github.com/EminSet) and [MehmetEminBozdag](https://github.com/MehmetEminBozdag)
