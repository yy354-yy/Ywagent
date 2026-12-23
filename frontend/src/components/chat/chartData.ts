// Model output is data, never JavaScript. Only freshly built chart options reach ECharts.
type Kind = 'line' | 'bar' | 'pie' | 'scatter'
type Point = number | null | [number, number] | { name: string; value: number }
export interface ChartData {
  title: string; labels: string[]; horizontal: boolean; x: string; y: string
  series: { type: Kind; name: string; data: Point[]; smooth: boolean; stack?: string; donut: boolean }[]
}
export interface ChartBlock { raw: string; language: string; data?: ChartData; mermaid?: boolean; table?: boolean; invalid?: boolean }
type Row = Record<string, unknown>
function obj(value: unknown): Row {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {}
}
function list(value: unknown): unknown[] { return Array.isArray(value) ? value : [] }
function text(value: unknown) {
  return typeof value === 'string' || typeof value === 'number' ? String(value).slice(0,160) : ''
}
function number(value: unknown) {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && /^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value.trim()) && Number.isFinite(Number(value))) return Number(value)
  throw Error('需要数值')
}
function columns(header: string[], rows: unknown[][]) {
  if (header.length < 2 || header.length > 13 || !rows.length || rows.length > 2000 || rows.some(r => r.length !== header.length)) throw Error('数据范围错误')
  return { labels: rows.map(r => text(r[0])), series: header.slice(1).map((name,i) => {
    const values = rows.map(r => r[i+1])
    const pct = values.every(v => typeof v === 'string' && v.endsWith('%'))
    return { name: name + (pct && !name.includes('%') ? ' (%)' : ''), data: values.map(v => number(pct ? String(v).slice(0,-1) : v)) }
  }) }
}
function records(rows: unknown[], xKey: string, yKey: string) {
  const first = obj(rows[0])
  const keys = Object.keys(first)
  const label = xKey || ['name','label','category','time','date','x'].find(k => keys.includes(k)) || keys[0]
  const header = [label, ...(yKey ? [yKey] : keys.filter(k => k !== label))]
  if (header.length > 13) throw Error('列数过多')
  return columns(header, rows.map(r => header.map(k => obj(r)[k])))
}
export function chartData(input: unknown): ChartData {
  const root = obj(input)
  const cfg = obj(root.option ?? (root.options && !root.data ? root.options : root.chart ?? root.echarts ?? root))
  const data = obj(cfg.data)
  const axisX = obj(list(cfg.xAxis)[0] ?? cfg.xAxis), axisY = obj(list(cfg.yAxis)[0] ?? cfg.yAxis)
  const horizontal = axisY.type === 'category' || cfg.horizontal === true
  const defaults = text(cfg.type || cfg.chartType || root.type || 'bar').toLowerCase()
  let labels = list(cfg.labels ?? data.labels ?? cfg.categories ?? (horizontal ? axisY.data : axisX.data)).map(text)
  let series = list(cfg.series ?? cfg.datasets ?? data.datasets)
  if (!series.length && obj(cfg.series).data) series = [cfg.series]
  if (series.length && typeof series[0] === 'number') series = [{data:series}]
  const raw = list(cfg.rows ?? cfg.data ?? cfg.values ?? obj(cfg.dataset).source ?? input)
  if (raw.length && (!series.length || series.every(s=>!obj(s).data))) {
    if (Array.isArray(raw[0]) && defaults !== 'scatter') {
      const names = list(cfg.columns ?? cfg.headers)
      const parsed = columns((names.length ? names : raw[0]).map(text), (names.length ? raw : raw.slice(1)).map(list))
      labels = parsed.labels
      series = parsed.series.map((s,i)=>({...s,type:obj(series[i]).type}))
    } else if (typeof raw[0] === 'object' && defaults !== 'scatter' && !Array.isArray(raw[0])) {
      const parsed = records(raw, text(cfg.xField ?? cfg.xKey), text(cfg.yField ?? cfg.yKey))
      labels = parsed.labels
      series = parsed.series
    } else series = [{ data:raw }]
  }
  if (!series.length || series.length>12 || labels.length>2000) throw Error('系列数量错误')
  const parsed = series.map((item, i) => {
    const row = obj(item)
    const kind = text(row.type || defaults).toLowerCase()
    const type = ({area:'line',column:'bar',donut:'pie',doughnut:'pie'} as Record<string,string>)[kind] ?? kind
    if (!['line','bar','scatter','pie'].includes(type)) throw Error('不支持的图表类型')
    const values = list(row.data ?? row.values ?? item)
    if (!values.length || values.length>2000 || (type==='pie' && (values.length>100 || series.length!==1))) throw Error('数据范围错误')
    const points = values.map((v,j):Point=>{
      const cell = obj(v)
      const value = cell.value ?? v
      if (type==='pie') return {name:text(cell.name ?? labels[j] ?? j+1), value:number(value)}
      if (value===null || value==='-') return null
      if (Array.isArray(value)) return [number(value[0]),number(value[1])]
      if (type==='scatter' && cell.x!=null) return [number(cell.x),number(cell.y)]
      return number(value)
    })
    if (!points.some(p=>p!==null)) throw Error('空数据')
    return {type:type as Kind, name:text(row.name ?? row.label ?? cfg.name ?? `系列 ${i+1}`), data:points,
      smooth:row.smooth===true, stack:text(row.stack)||undefined, donut:kind==='donut'||kind==='doughnut'||Array.isArray(row.radius)}
  })
  return {title:text(obj(cfg.title).text ?? cfg.title ?? root.title), horizontal, labels, series:parsed, x:text(axisX.name), y:text(axisY.name)}
}
export function validDiagram(source: string) {
  return source.length <= 12000 && source.split(/\n|;/).length <= 200 &&
    /^(?:graph|flowchart|sequenceDiagram|stateDiagram(?:-v2)?|classDiagram|erDiagram|pie|gantt|mindmap|timeline|xychart-beta)\b/i.test(source.trim()) &&
    !/%%\{|^\s*---|\b(?:click|link|links|href|callback|style|classDef|linkStyle|cssClass|javascript|vbscript|data|file|https?|ftp|mailto|icon|image)\s*(?:\s|:|\(|\{)|<\/?[a-z!]|@import|url\s*\(|\/\/|\\|&#|#\d+;/im.test(source)
}
function fromCode(language: string, raw: string): ChartBlock | undefined {
  if (language==='mermaid') return {language,raw,mermaid:true,invalid:!validDiagram(raw)}
  const explicit = /^(?:echarts?|echarts?-json|chart|chart-json|chartjs|chart\.js|chart\.json|chart\/json|json-chart)$/.test(language)
  if (!explicit && language!=='json' && language!=='') return
  try {
    if (raw.length>200000) throw Error('输入过大')
    const input = JSON.parse(raw)
    const row = obj(input)
    if (!explicit && !Array.isArray(input) && !['chart','echarts','option','series','labels','datasets','chartType','dataset','rows','data'].some(k=>k in row)) return
    if (!explicit && Array.isArray(input) && typeof input[0]!=='object') return
    const data = chartData(input)
    return {language,raw,data}
  } catch { return explicit ? {language,raw,invalid:true}:undefined }
}
function cells(line: string) { return line.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim().replace(/^\*\*(.+)\*\*$/,'$1')) }
export function chartBlocks(input: string, streaming: boolean): ChartBlock[] {
  const plain = (raw:string) => ({raw,language:'markdown'})
  if (streaming || input.length>500000) return [plain(input)]
  if (/^\s*[[{]/.test(input)) {
    const single = fromCode('',input)
    if (single) return [single]
  }
  const lines = input.replace(/\r\n?/g,'\n').split('\n')
  const result:ChartBlock[]=[]
  let start=0
  for (let i=0;i<lines.length && result.length<16;i++) {
    const fence = lines[i].match(/^\s*(`{3,}|~{3,})\s*([\w+./-]*)\s*$/)
    const position=i
    let chart:ChartBlock|undefined
    if (fence) {
      const close = new RegExp(`^\\s*${fence[1][0]}{${fence[1].length},}\\s*$`)
      while (++i<lines.length && !close.test(lines[i])) { /* consume the entire code block */ }
      if (i===lines.length) break
      chart=fromCode(fence[2].toLowerCase(),lines.slice(position+1,i).join('\n'))
    } else if (lines[i].includes('|') && lines[i+1]?.includes('|') && cells(lines[i+1]).every(c=>/^:?-{2,}:?$/.test(c))) {
      i++
      while (lines[i+1]?.includes('|') && !lines[i+1].includes('```')) i++
      if (i-position<3 || i-position>201) continue
      try {
        const data = chartData(columns(cells(lines[position]),lines.slice(position+2,i+1).map(cells)))
        chart={language:'table',raw:lines.slice(position,i+1).join('\n'),table:true,data}
      } catch { /* non-numeric tables stay ordinary Markdown */ }
    }
    if (!chart) continue
    if (position>start) result.push(plain(lines.slice(start,position).join('\n')))
    result.push(chart); start=i+1
  }
  if (start<lines.length) result.push(plain(lines.slice(start).join('\n')))
  return result
}
