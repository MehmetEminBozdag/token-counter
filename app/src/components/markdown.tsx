// Small Markdown view for Orkestra briefs and reports. Builds React elements (no innerHTML, no links followed):
// headings, paragraphs, lists (nested by indent), task boxes, code fences, quotes, tables, rules, and inline
// `code`, **bold**, *italic*, ~~strike~~. Anything else stays plain text.
import type { ReactNode } from 'react'

const INLINE = /(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*\s][^*]*)\*|\[([^\]]+)\]\(([^)\s]+)\)/g

function inline(text: string, key = 'i'): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  let n = 0
  for (const m of text.matchAll(INLINE)) {
    const i = m.index ?? 0
    if (i > last) out.push(text.slice(last, i))
    const k = `${key}${n++}`
    if (m[2] != null) out.push(<code key={k}>{m[2]}</code>)
    else if (m[3] != null || m[4] != null) out.push(<b key={k}>{inline(m[3] ?? m[4], k)}</b>)
    else if (m[5] != null) out.push(<s key={k}>{inline(m[5], k)}</s>)
    else if (m[6] != null) out.push(<i key={k}>{inline(m[6], k)}</i>)
    else if (m[7] != null) out.push(<span key={k} className="md-link" title={m[8]}>{inline(m[7], k)}</span>)
    last = i + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/
const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim())

interface ListNode { ordered: boolean; items: { text: string; kids: ListNode[] }[] }

function listBlock(lines: string[], key: string): ReactNode {
  // indent-aware: a deeper item nests under the previous one
  const root: ListNode = { ordered: /\d/.test(LIST.exec(lines[0])![2]), items: [] }
  const stack: { indent: number; node: ListNode }[] = [{ indent: LIST.exec(lines[0])![1].length, node: root }]
  for (const l of lines) {
    const m = LIST.exec(l)
    if (!m) { // continuation line of the previous item
      const top = stack[stack.length - 1].node
      const it = top.items[top.items.length - 1]
      if (it) it.text += ' ' + l.trim()
      continue
    }
    const indent = m[1].length
    while (stack.length > 1 && indent < stack[stack.length - 1].indent) stack.pop()
    let top = stack[stack.length - 1]
    if (indent > top.indent && top.node.items.length) {
      const kid: ListNode = { ordered: /\d/.test(m[2]), items: [] }
      top.node.items[top.node.items.length - 1].kids.push(kid)
      top = { indent, node: kid }
      stack.push(top)
    }
    top.node.items.push({ text: m[3], kids: [] })
  }
  const draw = (node: ListNode, k: string): ReactNode => {
    const items = node.items.map((it, i) => {
      const box = /^\[([ xX])\]\s+(.*)$/.exec(it.text)
      return (
        <li key={i} className={box ? 'md-task' : undefined}>
          {box && <input type="checkbox" checked={box[1] !== ' '} readOnly tabIndex={-1} />}
          {inline(box ? box[2] : it.text, `${k}-${i}`)}
          {it.kids.map((c, j) => draw(c, `${k}-${i}-${j}`))}
        </li>
      )
    })
    return node.ordered ? <ol key={k}>{items}</ol> : <ul key={k}>{items}</ul>
  }
  return draw(root, key)
}

export function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r\n?/g, '\n').split('\n')
  const out: ReactNode[] = []
  let i = 0
  while (i < lines.length) {
    const l = lines[i]
    const k = 'b' + i
    if (!l.trim()) { i++; continue }
    const fence = /^\s*(```+|~~~+)\s*(\S*)/.exec(l)
    if (fence) {
      const body: string[] = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++])
      i++
      out.push(<pre key={k} className="md-code"><code>{body.join('\n')}</code></pre>)
      continue
    }
    const h = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(l)
    if (h) {
      const lv = Math.min(h[1].length, 4)
      const kids = inline(h[2], k)
      out.push(lv === 1 ? <h3 key={k}>{kids}</h3> : lv === 2 ? <h4 key={k}>{kids}</h4> : <h5 key={k}>{kids}</h5>)
      i++
      continue
    }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { out.push(<hr key={k} />); i++; continue }
    if (/^\s*>/.test(l)) {
      const body: string[] = []
      while (i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ''))
      out.push(<blockquote key={k}><Markdown text={body.join('\n')} /></blockquote>)
      continue
    }
    if (l.includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[i + 1])) {
      const head = cells(l)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) rows.push(cells(lines[i++]))
      out.push(
        <div key={k} className="md-tbl"><table>
          <thead><tr>{head.map((c, j) => <th key={j}>{inline(c, `${k}h${j}`)}</th>)}</tr></thead>
          <tbody>{rows.map((r, ri) => <tr key={ri}>{head.map((_, j) => <td key={j}>{inline(r[j] ?? '', `${k}r${ri}c${j}`)}</td>)}</tr>)}</tbody>
        </table></div>,
      )
      continue
    }
    if (LIST.test(l)) {
      const body: string[] = []
      while (i < lines.length && lines[i].trim() && (LIST.test(lines[i]) || /^\s{2,}\S/.test(lines[i]))) body.push(lines[i++])
      out.push(listBlock(body, k))
      continue
    }
    const para: string[] = []
    while (i < lines.length && lines[i].trim() && !/^\s*(```|~~~|#{1,6}\s|>)/.test(lines[i]) && !LIST.test(lines[i])) para.push(lines[i++])
    if (!para.length) { para.push(l); i++ }
    out.push(<p key={k}>{para.flatMap((p, j) => (j ? [<br key={`${k}br${j}`} />, ...inline(p, `${k}l${j}`)] : inline(p, `${k}l${j}`)))}</p>)
  }
  return <div className="md">{out}</div>
}
