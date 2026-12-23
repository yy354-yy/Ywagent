/* 全局「智能体自主查询」策略表单逻辑（纯 TS，供组件与 node --test 复用）。
 * 契约：GET/PUT /api/v1/assistant/free-query-policy
 * 后端字段：enabled / blocked_tables / max_rows / timeout_s / revision。 */

export interface FreeQueryForm {
  enabled: boolean
  blockedTables: string
  maxRows: string
  timeoutSeconds: string
}

/** 与 api/types.ts 的 FreeQueryPolicyDto 结构一致；字段可缺省，便于 hydrate 容错。 */
export interface FreeQueryPolicyLike {
  enabled?: boolean | null
  blocked_tables?: string[] | null
  max_rows?: number | null
  timeout_s?: number | null
  revision?: number | null
  updated_at?: string | null
  updated_by?: string | null
}

export interface FreeQueryPolicyPayload {
  enabled: boolean
  blocked_tables: string[]
  max_rows: number
  timeout_s: number
  expected_revision: number
}

export const FREE_QUERY_DEFAULTS = {
  enabled: true,
  maxRows: 200,
  timeoutSeconds: 10,
  maxRowsRange: [1, 500] as const,
  timeoutRange: [1, 30] as const,
  maxBlockedTables: 200,
  maxIdentifierLength: 128,
}

const TABLE_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$/

/** 逗号（中英文）/换行/空白拆分、trim、过滤空项、大小写不敏感去重（保留首次写法）。 */
export function parseBlockedTables(input: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of String(input ?? '').split(/[\s,，]+/)) {
    const item = part.trim()
    if (!item) continue
    const key = item.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    out.push(item)
  }
  return out
}

function parseInteger(raw: string): number | null {
  const text = String(raw ?? '').trim()
  if (!/^-?\d+$/.test(text)) return null
  const value = Number(text)
  return Number.isSafeInteger(value) ? value : null
}

/** 返回错误文案；空字符串表示校验通过。 */
export function validateFreeQueryForm(form: FreeQueryForm): string {
  const [rowsMin, rowsMax] = FREE_QUERY_DEFAULTS.maxRowsRange
  const rows = parseInteger(form.maxRows)
  if (rows == null || rows < rowsMin || rows > rowsMax) {
    return `自主查询行数上限必须是 ${rowsMin}–${rowsMax} 之间的整数`
  }
  const [timeoutMin, timeoutMax] = FREE_QUERY_DEFAULTS.timeoutRange
  const timeout = parseInteger(form.timeoutSeconds)
  if (timeout == null || timeout < timeoutMin || timeout > timeoutMax) {
    return `自主查询超时必须是 ${timeoutMin}–${timeoutMax} 秒之间的整数`
  }
  const blocked = parseBlockedTables(form.blockedTables)
  if (blocked.length > FREE_QUERY_DEFAULTS.maxBlockedTables) {
    return `禁止访问的表最多 ${FREE_QUERY_DEFAULTS.maxBlockedTables} 项`
  }
  for (const item of blocked) {
    if (item.length > FREE_QUERY_DEFAULTS.maxIdentifierLength) {
      return `禁止访问的表「${item.slice(0, 24)}…」过长（最多 ${FREE_QUERY_DEFAULTS.maxIdentifierLength} 个字符）`
    }
    if (!TABLE_NAME_RE.test(item)) {
      return `禁止访问的表「${item}」格式不正确，应写成 table 或 schema.table`
    }
  }
  return ''
}

export function buildFreeQueryPayload(form: FreeQueryForm, revision: number): FreeQueryPolicyPayload {
  const invalid = validateFreeQueryForm(form)
  if (invalid) throw new Error(invalid)
  const rows = parseInteger(form.maxRows)
  const timeout = parseInteger(form.timeoutSeconds)
  const expected = Number(revision)
  if (!Number.isInteger(expected) || expected < 0) {
    throw new Error('配置修订号无效，请重新加载后再保存')
  }
  return {
    enabled: form.enabled === true,
    blocked_tables: parseBlockedTables(form.blockedTables),
    max_rows: rows as number,
    timeout_s: timeout as number,
    expected_revision: expected,
  }
}

/** 缺省/空值补默认：enabled=true、blocked_tables=[]、max_rows=200、timeout_s=10。 */
export function hydrateFreeQueryForm(dto: FreeQueryPolicyLike | null | undefined): FreeQueryForm {
  const data = dto ?? {}
  const blocked = Array.isArray(data.blocked_tables)
    ? data.blocked_tables
      .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
      .map((item) => item.trim())
    : []
  const rows = Number(data.max_rows)
  const timeout = Number(data.timeout_s)
  const enabled = data.enabled == null ? FREE_QUERY_DEFAULTS.enabled : Boolean(data.enabled)
  return {
    enabled,
    blockedTables: blocked.join(', '),
    maxRows: Number.isInteger(rows) && rows >= 1 ? String(rows) : String(FREE_QUERY_DEFAULTS.maxRows),
    timeoutSeconds: Number.isInteger(timeout) && timeout >= 1
      ? String(timeout)
      : String(FREE_QUERY_DEFAULTS.timeoutSeconds),
  }
}
