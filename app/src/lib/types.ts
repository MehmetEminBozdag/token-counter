// Mirrors `tokencounter.py snapshot` (schema token-counter/snapshot@2). Hand-kept, like CodeBurn's types.ts.

/** `other`: tools Token Counter does not read itself (Antigravity, …), present only via the CodeBurn import. */
export type Tool = 'claude' | 'codex' | 'antigravity' | 'other'

export interface Tokens {
  input: number
  output: number
  cacheWrite: number
  cacheRead: number
  total: number
}

export interface ModelCost {
  usd: number | null
  requests: number
  input: number
  output: number
  cacheWrite: number
  cacheRead: number
  missing: number
}

export interface Task {
  start: number | null // epoch seconds
  end: number | null
  activeSec: number
  tokens: number | null
  output: number | null
  toolCalls: number | null
  prompt: string
  effort: string | null
  estimated: boolean
  costUSD: number | null
  unpriced: number
  modelCosts: Record<string, ModelCost>
  /** activeSec = the conversation and its Claude subagents working (overlap once); ownActiveSec = the conversation
   *  alone; busy = merged working spans (epoch s), used to add headless runs without counting overlap twice. */
  ownActiveSec?: number
  busy?: [number, number][] | null
  /** Claude subagents (Agent tool) that started in this task; their tokens/cost are inside the task's. */
  agents?: TaskAgent[]
}

export interface TaskAgent { name: string; type: string; model: string; start: number | null; end: number | null
  activeSec: number; tokens: number; costUSD: number | null }

export interface WasteFinding {
  id: string
  title: string
  detail: string
  tokens: number
  level: string
  fix: string
}

export interface Analysis {
  version: string
  source: string
  context: {
    measure: string
    scope: string
    recordedTokens: number | null
    parts: { id: string; label: string; tokens: number; count: number }[]
    note: string
  }
  waste: WasteFinding[]
  efficiency: {
    editTurns: number
    oneShotTurns: number
    retries: number
    toolCalls: number
    reads: number
    edits: number
    byModel: { model: string; editTurns: number; oneShotTurns: number; retries: number; toolCalls: number }[]
  }
}

export interface Session {
  id: string
  tool: Tool
  source: 'log' | 'history'
  title: string
  project: string
  projectFrom: string | null
  start: string
  end: string
  activeMs: number
  wallMs: number
  apiMs: number
  requests: number
  messages: number
  models: string[]
  modelFrom: string | null
  efforts: string[]
  tokens: Tokens | null
  estimatedInput: number | null
  costUSD: number | null
  costHighUSD: number | null
  costIsRange: boolean
  costNote: string | null
  unpriced: number
  coverage: 'tam' | 'kismi' | 'ozet' | string
  priceSource: string | null
  providerCostUSD: number | null
  forkTasks: number
  modelCosts: Record<string, ModelCost>
  tasks: Task[]
  analysis: Analysis | null
  /** Subagents this conversation called (Claude Agent/Task, Codex threads, agy/codex/claude/gemini via shell). */
  subagents?: SubagentInfo | null
  /** Forked from this conversation (Claude app fork). */
  forkOf?: string | null
  /** Started by this conversation's shell command (a lane, codex exec, claude -p, agy); listed under it. */
  parent?: string | null
}

export interface SubagentCall { tool: 'claude' | 'codex' | 'agy' | 'gemini' | string; name: string; model: string; count: number }
export interface SubagentInfo { threads: number; tokens: number; calls: SubagentCall[] }

export interface LimitWindow {
  id: '5h' | 'weekly' | string
  usedPercent: number | null
  windowMinutes: number | null
  resetsAt: number | null
}

export interface Limit {
  tool: Tool
  recordedAt: string
  plan: string | null
  windows: LimitWindow[]
  /** Claude: no percentage is recorded locally; estimated from past limit stops (spend in the 5 h before each). */
  estimated?: boolean
  basis?: { stops: number; limitUSD: number; currentUSD: number }
}

export interface OrkestraRecord {
  id: string
  is: string
  isAdi?: string
  sohbet?: string
  lane: string
  tur?: number
  kaynak: string
  model?: string
  isTuru?: string
  durum: string
  startedAt: string
  bitisAt?: string
  /** For live records waitMs contains only completed waits. End records carry the final active duration. */
  status?: 'running' | 'waiting' | 'queued' | 'blocked' | 'done' | 'failed'
  waitStartedAt?: string | null
  waitReason?: 'kuyruk' | 'arac' | 'limit' | 'onay' | null
  waitMs?: number
  wallMs?: number
  durationMs?: number
  missing?: string[]
  question?: string | null
  lastStep?: string
  steps?: string[]
  evidence?: string[]
  exitCode?: number
  label?: string
  prompt?: string
  reply?: string
  ilkVerdict?: string
  blockers?: number
}

/** CodeBurn-rule call ledger. Row = [day, tool, model, project, session, calls, input, output, cacheWrite, cacheRead,
 *  costUSD, unpricedCalls, flag]. flag: 0 own log, 1 Codex .jsonl.zst (CodeBurn's fresh parse skips those),
 *  2 / 3 CodeBurn-history import (shortfall against the mode with / without compressed logs). */
/** …, compressed flag, git branch ('' or absent = unknown; CodeBurn-import rows have no branch column). */
export type UsageRow = [string, Tool, string, string, string, number, number, number, number, number, number, number, number, string?]

export interface UsageSession { tool: Tool; project: string; title: string; start: string; end: string
  /** Claude app fork: the conversation it was forked from (its copied history is counted there). */
  forkOf?: string
  /** Headless run (claude -p / SDK, codex exec, agy CLI) started by this conversation's shell command. */
  parent?: string
  /** Active time from call times (Antigravity, which keeps no prompt times). */
  activeMs?: number
  /** Claude sessions the app carried on in this one after compacting them (new session id, no copied lines). */
  continues?: string[] }

export interface PastWindow { tool: 'claude' | 'codex'; minutes: number; resetsAt: number; usedPercent: number; estimated?: boolean }
export interface Signals {
  stops: [ms: number, tool: 'claude' | 'codex', session: string, project: string][]
  /** requests sent with a very large context, per day, tool and session */
  long: [day: string, tool: string, session: string, calls: number, usd: number][]
  windows: PastWindow[]
}

export interface Usage {
  signals?: Signals
  method: string
  columns: string[]
  rows: UsageRow[]
  sessions: Record<string, UsageSession>
  unpricedModels: string[]
  zstUnreadable: number
  /** One-time CodeBurn day-history import (rows flagged 2 / 3), if done. */
  imported: { source: string; importedAt: string; lastComputedDate: string } | null
  /** Today's calls by local hour (same rules as rows): [hour, tool, model, calls, input, output, cacheWrite, cacheRead, costUSD, compressed]. */
  hourly?: { day: string; rows: HourRow[] }
}

export type HourRow = [number, Tool, string, number, number, number, number, number, number, number]

/** Live state of a recent conversation (menu bar), from the Rust shell's `live_sessions`. */
export interface LiveSession {
  id: string
  tool: Tool
  title: string
  project: string
  state: 'running' | 'waiting' | 'done' | 'idle'
  updatedMs: number
  endedMs: number | null
  /** When the user last sent input (start of the current / last turn), ms; null when unknown. */
  turnMs?: number | null
  waitingFor: string | null
  /** Can be opened in its own app (Claude desktop / Codex). */
  openable: boolean
  /** Read state from the owning app (Claude desktop focus / Codex read receipts); null when it has none. */
  appRead: boolean | null
  /** The last turn stopped on the usage limit (kind "limit") or on a lost connection ("net") and nothing came after (times in ms). */
  limit?: { kind?: 'limit' | 'net'; atMs: number; resetsMs: number | null; text: string } | null
  /** Auto-resume state of a stopped conversation (from the shell). status: waiting · running · done · manual (app chat, needs a message) · retry ·
   *  skipped (it continued by itself) · auth (CLI not signed in) · failed · cancelled (by the user, this stop only; dueMs = when it would have been sent) */
  resume?: { mode: 'ask' | 'low' | 'always'; approved: boolean | null; dueMs: number | null; status: string; detail: string | null
    /** waits for the connection, not for a reset time */ net?: boolean } | null
  /** The user approved this conversation (modes that ask): it continues by itself after every later stop too. */
  autoResume?: boolean
  /** Runs it started (claude -p / codex exec), its working subagents and older copies of it; busy ones first. While
   *  one works the conversation itself shows as running. */
  subs?: LiveSub[]
  /** A still-running run/copy shown on its own: the conversation it belongs to. */
  parent?: string | null
}

export interface LiveSub {
  id: string
  tool: Tool
  title: string
  state: 'running' | 'waiting' | 'done' | 'idle'
  updatedMs: number
  /** run = headless run (claude -p / codex exec), copy = earlier copy, agent = Claude subagent still working */
  kind: 'run' | 'copy' | 'agent'
}

export interface Snapshot {
  schema: string
  version: string
  generatedAt: string
  warmCache: boolean
  pricing: { method: string; verifiedAt: string }
  config: { projectsRoot: string; configPath: string }
  usage: Usage
  sessions: Session[]
  limits: Limit[]
  orkestra: { records: OrkestraRecord[] }
  /** Backups of the call ledger and the conversation archive (absent from older cores). */
  backups?: Record<'ledger' | 'archive', BackupInfo>
}

export interface BackupInfo {
  count: number
  bytes: number
  latestAt: string | null
  /** the backup used instead of a broken or missing file, this run */
  restored: string | null
  /** last backups before records went missing: kept until they are back */
  turningPoints: { name: string; at: string; missing: number }[]
}
