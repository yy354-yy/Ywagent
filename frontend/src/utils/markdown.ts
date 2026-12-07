/* ============================================================
   轻量 Markdown 渲染（无第三方依赖，先转义再解析，杜绝 HTML 注入）
   支持：标题 / 段落 / 强调 / 行内码 / 代码块 / 列表 / 引用 /
        表格 / 分隔线 / http(s) 链接 / 知识库引用 [n]
   用途：对话正文按真实语义排版，而不是一整段纯文本。
   ============================================================ */

const ESC: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}

export function escapeHtml(input: string): string {
  return input.replace(/[&<>"']/g, (c) => ESC[c] ?? c)
}

function inline(raw: string): string {
  let t = escapeHtml(raw)
  // 知识库引用 [n]：正文里的上标，必须在链接解析之前处理
  t = t.replace(/\[(\d{1,2})\]/g, '<sup class="md-ref">$1</sup>')
  // 行内代码优先占位，避免其中的 ** 被当作强调
  const codes: string[] = []
  t = t.replace(/`([^`]+)`/g, (_m, code: string) => {
    codes.push(`<code>${code}</code>`)
    return `\u0000${codes.length - 1}\u0000`
  })
  t = t.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
  t = t.replace(/(^|[\s(（])\*([^*\n]+)\*/g, '$1<em>$2</em>')
  t = t.replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
  t = t.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noreferrer noopener">$1</a>',
  )
  t = t.replace(/\u0000(\d+)\u0000/g, (_m, i: string) => codes[Number(i)] ?? '')
  return t
}

const LIST_RE = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/
const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/

function splitRow(line: string): string[] {
  let s = line.trim()
  if (s.startsWith('|')) s = s.slice(1)
  if (s.endsWith('|')) s = s.slice(0, -1)
  return s.split('|').map((c) => c.trim())
}

function renderTable(lines: string[], start: number): { html: string; next: number } {
  const head = splitRow(lines[start])
  let i = start + 2
  const rows: string[][] = []
  while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
    rows.push(splitRow(lines[i]))
    i += 1
  }
  const th = head.map((c) => `<th>${inline(c)}</th>`).join('')
  const tb = rows
    .map((r) => `<tr>${head.map((_, idx) => `<td>${inline(r[idx] ?? '')}</td>`).join('')}</tr>`)
    .join('')
  const html = `<div class="md-table-wrap"><table><thead><tr>${th}</tr></thead><tbody>${tb}</tbody></table></div>`
  return { html, next: i }
}

export function renderMarkdown(source: string): string {
  const lines = String(source ?? '').replace(/\r\n?/g, '\n').split('\n')
  const out: string[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]

    // 代码块
    const fence = line.match(/^\s*(```+|~~~+)\s*([\w+-]*)\s*$/)
    if (fence) {
      const marker = fence[1][0]
      const lang = fence[2] || ''
      const buf: string[] = []
      i += 1
      while (i < lines.length && !new RegExp(`^\\s*${marker}{3,}\\s*$`).test(lines[i])) {
        buf.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      out.push(
        `<pre class="md-code${lang ? ' has-lang' : ''}"${lang ? ` data-lang="${escapeHtml(lang)}"` : ''}><code>${escapeHtml(buf.join('\n'))}</code></pre>`,
      )
      continue
    }

    // 空行
    if (!line.trim()) {
      i += 1
      continue
    }

    // 分隔线
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      out.push('<hr />')
      i += 1
      continue
    }

    // 标题
    const heading = line.match(/^\s{0,3}(#{1,4})\s+(.*)$/)
    if (heading) {
      const level = heading[1].length
      out.push(`<h${level + 2}>${inline(heading[2].trim())}</h${level + 2}>`)
      i += 1
      continue
    }

    // 表格
    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1])) {
      const table = renderTable(lines, i)
      out.push(table.html)
      i = table.next
      continue
    }

    // 引用
    if (/^\s*>\s?/.test(line)) {
      const buf: string[] = []
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ''))
        i += 1
      }
      out.push(`<blockquote>${buf.map((l) => inline(l)).join('<br />')}</blockquote>`)
      continue
    }

    // 列表
    if (LIST_RE.test(line)) {
      const ordered = /^\s*\d/.test(line)
      const items: string[] = []
      while (i < lines.length) {
        const m = lines[i].match(LIST_RE)
        if (!m) break
        const isOrdered = /^\d/.test(m[2])
        if (isOrdered !== ordered) break
        items.push(inline(m[3]))
        i += 1
      }
      const tag = ordered ? 'ol' : 'ul'
      out.push(`<${tag}>${items.map((t) => `<li>${t}</li>`).join('')}</${tag}>`)
      continue
    }

    // 段落：连续非空、非块级起始行
    const buf: string[] = [line]
    i += 1
    while (i < lines.length) {
      const next = lines[i]
      if (
        !next.trim() ||
        /^\s*(```+|~~~+)/.test(next) ||
        /^\s{0,3}#{1,4}\s+/.test(next) ||
        /^\s*>\s?/.test(next) ||
        LIST_RE.test(next) ||
        /^\s*([-*_])(\s*\1){2,}\s*$/.test(next) ||
        (next.includes('|') && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1]))
      ) {
        break
      }
      buf.push(next)
      i += 1
    }
    out.push(`<p>${buf.map((l) => inline(l)).join('<br />')}</p>`)
  }

  return out.join('')
}
