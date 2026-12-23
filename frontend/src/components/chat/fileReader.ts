export function splitLayout(width: number, percent: number, viewport: number) {
  const overlay = width < 920 || viewport < 1024 || (viewport < 1280 && viewport - width > 160)
  const min = Math.max(400, Math.ceil(width * .3))
  const max = Math.min(width - 520, Math.floor(width * .7))
  return { overlay, min, max, size: overlay ? width : Math.max(min, Math.min(max, Math.round(width * percent / 100))) }
}

export type ReaderState = {
  page?: number; zoom?: number; fit?: 'width' | 'page' | 'manual'; top?: number; left?: number; query?: string
  applied?: number; rotation?: number; x?: number; y?: number
}

export type ReaderTarget = { page?: number; line?: number; endLine?: number; quote?: string; nonce: number }

export function fileKind(file: Pick<File, 'name' | 'type'>) {
  const ext = file.name.split('.').pop()?.toLowerCase() ?? ''
  if (ext === 'pdf' || file.type === 'application/pdf') return 'pdf'
  if (/^(doc[xm]?|ppt[xm]?|xls[xmb]?|ofd|od[pts]|rtf|wps|et|dps)$/.test(ext) ||
      /officedocument|msword|ms-powerpoint|ms-excel|application\/ofd/.test(file.type)) return 'office'
  if (file.type.startsWith('image/') || /^(png|jpe?g|gif|webp|bmp|avif|svg|ico|tiff?)$/.test(ext)) return 'image'
  if (file.type.startsWith('text/') || /json|xml|javascript/.test(file.type) ||
      /^(log|txt|md|csv|tsv|jsonl?|ya?ml|xml|htm[l]?|[cm]?[jt]sx?|vue|css|scss|py|java|go|rs|php|rb|c|h|cpp|hpp|cs|kt|swift|sh|bash|ps1|bat|sql|conf|cfg|ini|env|toml|properties|out|err|trace|dockerfile)$/.test(ext) || /\.log\.\d+$/i.test(file.name)) return 'text'
  return 'unknown'
}

export function validIndex(n: unknown, length: number): n is number {
  return typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= length
}

// Explicit source lines take priority. Never treat extracted office text as original pages/lines.
export function resolveLines(lines: string[], target: ReaderTarget, extracted: boolean) {
  const { line, endLine = line, quote } = target
  if (line != null && !extracted) {
    if (!validIndex(line, lines.length) || !validIndex(endLine, lines.length) || endLine < line)
      return { message: '引用行号超出正文范围或顺序有误。' }
    return { start: line, end: endLine, message: '' }
  }
  const message = extracted && (target.page != null || line != null) ? '解析正文未保留原页码和行号。' :
    target.page != null ? '纯文本没有页码。' : ''
  if (!quote?.trim()) return { message: message || '引用缺少行号或原文片段。' }
  const needle = quote.replace(/\r\n?/g, '\n')
  const text = lines.join('\n')
  const offset = text.indexOf(needle)
  if (offset === -1) return { message: message + '正文中未找到引用原文。' }
  if (text.indexOf(needle, offset + 1) !== -1) return { message: message + '引用原文重复，无法唯一定位。' }
  let start = 1
  for (let i = 0; i < offset; i++) if (text[i] === '\n') start++
  return { start, end: start + needle.split('\n').length - 1, message }
}

export const rowHeight = 24
export function visibleLines(top: number, height: number) {
  const first = Math.max(0, Math.floor(top / rowHeight) - 12)
  return { first, end: first + Math.ceil(height / rowHeight) + 24 }
}

export function abnormal(line: string) {
  return /\b(error|err|fatal|panic|exception|critical|warn(?:ing)?|failed|failure|timeout|traceback)\b|\w+Exception\b|异常|错误|失败|告警|超时/i.test(line)
}

// Return plain fragments for Vue interpolation, never executable markup from the file.
const tokens = /(\/\/.*|#.*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(\d+(?:\.\d+)?|true|false|null|none)\b|\b(const|let|var|function|return|if|else|for|while|import|export|from|def|class|new|async|await|try|catch|throw|public|static|select|where|update|insert|into|as|info|debug|warn|error|fatal)\b/gi
export function fragments(line: string, query: string) {
  const result: { text: string; kind?: string }[] = []
  function syntax(value: string) {
    let start = 0
    if (value.length < 8192) {
      for (const m of value.matchAll(tokens)) {
        if (m.index > start) result.push({ text: value.slice(start, m.index) })
        result.push({ text: m[0], kind: m[1] ? 'comment' : m[2] ? 'string' : m[3] ? 'number' : 'keyword' })
        start = m.index + m[0].length
      }
    }
    if (start < value.length) result.push({ text: value.slice(start) })
  }
  let start = 0
  if (query) {
    const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi')
    for (const hit of line.matchAll(pattern)) {
      syntax(line.slice(start, hit.index))
      result.push({ text: hit[0], kind: 'match' })
      start = hit.index + hit[0].length
      if (result.length >= 1000) break
    }
  }
  syntax(line.slice(start))
  return result
}
