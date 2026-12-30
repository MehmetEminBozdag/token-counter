// Model family → series color (tokens in styles.css). Claude is always orange, Codex/OpenAI always blue; within a
// tool, the stronger the model, the darker the shade. Unknown models fall into "other", never priced as free.

export interface Family { id: string; label: string; cls: string; tool: 'claude' | 'codex' | 'antigravity' | 'other' }

const FAMILIES: { test: RegExp; f: Family }[] = [
  // imported rows of tools Token Counter does not read itself, before the name tests below
  { test: /^(antigravity|openclaw|copilot|cursor):/i, f: { id: 'other', label: 'Other', cls: 's-other', tool: 'other' } },
  { test: /fable/i, f: { id: 'fable', label: 'Fable', cls: 's-fable', tool: 'claude' } },
  { test: /opus/i, f: { id: 'opus', label: 'Opus', cls: 's-opus', tool: 'claude' } },
  { test: /sonnet/i, f: { id: 'sonnet', label: 'Sonnet', cls: 's-sonnet', tool: 'claude' } },
  { test: /haiku/i, f: { id: 'haiku', label: 'Haiku', cls: 's-haiku', tool: 'claude' } },
  { test: /claude/i, f: { id: 'claude', label: 'Claude', cls: 's-claude', tool: 'claude' } },
  { test: /gemini/i, f: { id: 'gemini', label: 'Gemini', cls: 's-gemini', tool: 'antigravity' } },
  { test: /sol\b|-sol/i, f: { id: 'sol', label: 'GPT Sol', cls: 's-sol', tool: 'codex' } },
  { test: /terra/i, f: { id: 'terra', label: 'GPT Terra', cls: 's-terra', tool: 'codex' } },
  { test: /luna|reserve|auto-review/i, f: { id: 'luna', label: 'GPT Luna', cls: 's-luna', tool: 'codex' } },
  { test: /gpt|codex|^o\d/i, f: { id: 'gpt', label: 'GPT', cls: 's-gpt', tool: 'codex' } },
]

const OTHER: Family = { id: 'other', label: 'Other', cls: 's-other', tool: 'other' }

export function familyOf(model: string): Family {
  for (const { test, f } of FAMILIES) if (test.test(model)) return f
  return OTHER
}

/** Stack/legend order: Claude dark → light, then Codex dark → light. */
export const FAMILY_ORDER = ['fable', 'opus', 'sonnet', 'haiku', 'claude', 'sol', 'gpt', 'terra', 'luna', 'gemini', 'other']

export function familyById(id: string): Family {
  return FAMILIES.find(x => x.f.id === id)?.f ?? OTHER
}

/** Short display name: claude-opus-5-6 → Opus 5.6, gpt-6.1-sol → GPT-6.1 Sol. */
export function modelLabel(model: string): string {
  if (!model || model === 'unknown') return '—'
  const c = /^claude-(opus|sonnet|haiku|fable)-(\d+)(?:-(\d+))?/i.exec(model)
  if (c) return `${c[1][0].toUpperCase()}${c[1].slice(1)} ${c[2]}${c[3] && c[3].length <= 2 ? '.' + c[3] : ''}`
  if (model.includes(':')) { const [p, m] = model.split(':', 2); return `${modelLabel(m)} · ${p}` } // imported other tools
  const gm = /^gemini-([\d.]+)-(flash|pro)(?:-(\w+))?$/i.exec(model)
  if (gm) return `Gemini ${gm[1]} ${gm[2][0].toUpperCase()}${gm[2].slice(1)}${gm[3] ? ' ' + gm[3][0].toUpperCase() + gm[3].slice(1) : ''}`
  const g4 = /^gemini-(\d+)-(neon|carbon|hydrogen|argon)(?:-(\w+))?$/i.exec(model) // gemini-4-neon-high
  if (g4) return `Gemini ${g4[1]} ${g4[2][0].toUpperCase()}${g4[2].slice(1)}${g4[3] ? ' ' + (g4[3] === 'xhigh' ? 'XHigh' : g4[3][0].toUpperCase() + g4[3].slice(1)) : ''}`
  if (model === 'codex-auto-review') return 'Codex Auto Review'
  if (model === 'gpt-reserve') return 'Luna Reserve'
  const g = /^gpt-([\d.]+)(?:-(\w+))?/i.exec(model)
  if (g) return `GPT-${g[1]}${g[2] ? ' ' + g[2][0].toUpperCase() + g[2].slice(1) : ''}`
  return model
}

// Projects get stable, distinct hues that stay clear of the Claude orange and Codex blue.
const PROJECT_HUES = ['#16a34a', '#9333ea', '#db2777', '#0d9488', '#ca8a04', '#dc2626', '#7c3aed', '#65a30d',
  '#0891b2', '#c026d3', '#a16207', '#be123c', '#059669', '#6d28d9', '#b45309', '#4d7c0f']

export function projectColor(name: string): string {
  if (!name || name === '—') return 'var(--s-other)'
  let h = 2166136261
  for (let i = 0; i < name.length; i++) { h ^= name.charCodeAt(i); h = Math.imul(h, 16777619) }
  return PROJECT_HUES[(h >>> 0) % PROJECT_HUES.length]
}
