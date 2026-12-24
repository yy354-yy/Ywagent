/* 与 07-接口契约 §1.3 错误信封对齐 */

export interface ApiError {
  code: string
  message: string
  details?: Record<string, unknown>
  request_id?: string
}

export class ApiClientError extends Error {
  readonly code: string
  readonly details?: Record<string, unknown>
  readonly requestId?: string
  readonly status: number

  constructor(status: number, envelope: ApiError) {
    super(envelope.message)
    this.name = 'ApiClientError'
    this.status = status
    this.code = envelope.code
    this.details = envelope.details
    this.requestId = envelope.request_id
  }
}

/** 生成/透传 X-Request-ID */
export function makeRequestId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `req-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/* ---------- snake_case ↔ camelCase 边界映射 ----------
 * 后端契约统一 snake_case，前端组件层统一 camelCase。
 * serialize：请求体 camel → snake；deserialize：响应体 snake → camel。
 */
const SNAKE_RE = /_[a-z0-9]/g

export function snakeToCamel(key: string): string {
  return key.replace(SNAKE_RE, (m) => m[1].toUpperCase())
}

export function camelToSnake(key: string): string {
  return key.replace(/[A-Z0-9]/g, (m) => `_${m.toLowerCase()}`)
}

/* 这些键的值是「自由字典」（键由用户/外部系统定义），不能做 camel↔snake 改写。
 * 例：工单 severity_mapping 的键是 HIGH/MEDIUM/LOW，能力路由的键是能力码。 */
const OPAQUE_VALUE_KEY_RE = /^(severity|queue|duty_?group)_?mapping$|^(capability_?routes|tool_?enabled)$/i

function mapKeysDeep(value: unknown, mapKey: (k: string) => string): unknown {
  if (Array.isArray(value)) return value.map((v) => mapKeysDeep(v, mapKey))
  if (value && typeof value === 'object' && !(value instanceof Date)) {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[mapKey(k)] = OPAQUE_VALUE_KEY_RE.test(k) ? v : mapKeysDeep(v, mapKey)
    }
    return out
  }
  return value
}

/** 请求体 camelCase → snake_case */
export function serialize<T>(body: T): unknown {
  return mapKeysDeep(body, camelToSnake)
}

/** 响应体 snake_case → camelCase */
export function deserialize<T>(data: unknown): T {
  return mapKeysDeep(data, snakeToCamel) as T
}

/* ---------- token 存取（auth store 与 SSE 复用） ---------- */
export const TOKEN_KEY = 'ops_token'

/** 滑动续期：响应头带新访问令牌时静默替换本地（12h 会话窗口内不会被打断） */
export function renewFromResponse(res: Response): void {
  try {
    const renewed = res.headers.get('X-Access-Token')
    if (renewed) setToken(renewed)
  } catch {
    /* 忽略 */
  }
}

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {
    /* localStorage 不可用时仅内存态 */
  }
}

/** 会话失效码：401 或 AUTH-1002（令牌无效）/ AUTH-1003（会话已撤销） */
const SESSION_EXPIRED_CODES = new Set(['AUTH-1002', 'AUTH-1003'])
/** 会话失效时给用户看的统一提示（后端 AUTH-1002 原文「令牌无效或已过期」偏技术，用户看不懂） */
const SESSION_EXPIRED_MESSAGE = '登录已过期，请重新登录'
const SESSION_EXPIRED_FLAG = 'ops_session_expired'

function handleSessionExpired(): void {
  setToken(null)
  try {
    sessionStorage.setItem(SESSION_EXPIRED_FLAG, '1')
  } catch {
    /* sessionStorage 不可用时仅跳转登录页 */
  }
  // 动态引入避免循环依赖；当前已在登录页则不重复跳转
  void import('@/router').then(({ router }) => {
    if (router.currentRoute.value.path !== '/login') {
      void router.push('/login')
    }
  })
}

/** 登录页读取并清除「登录已过期」标记，用于提示用户为何被带回登录页 */
export function consumeSessionExpired(): boolean {
  try {
    if (sessionStorage.getItem(SESSION_EXPIRED_FLAG) !== '1') return false
    sessionStorage.removeItem(SESSION_EXPIRED_FLAG)
    return true
  } catch {
    return false
  }
}

/** 会话失效（AUTH-1002/1003 或非账号密码错误的 401）时，替换成用户能看懂的提示 */
function friendlySessionError(status: number, envelope: ApiError): ApiError {
  const sessionExpired =
    SESSION_EXPIRED_CODES.has(envelope.code) || (status === 401 && envelope.code !== 'AUTH-1001')
  return sessionExpired ? { ...envelope, message: SESSION_EXPIRED_MESSAGE } : envelope
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  headers?: Record<string, string>
  signal?: AbortSignal
  /** 关闭响应体 camelCase 转换（按原始 snake_case 契约类型消费时使用） */
  raw?: boolean
  /** 关闭请求体 camelCase → snake_case 键映射（字典键不可改写时使用） */
  rawBody?: boolean
  /** 响应是否为 {data: ...} 信封；identity 的 /auth/* 直接返回裸对象，置 false */
  envelope?: boolean
}

/** multipart 上传（知识库原件）：不设 Content-Type，交给浏览器生成 boundary */
export async function requestForm<T>(path: string, form: FormData): Promise<T> {
  const requestId = makeRequestId()
  const token = getToken()
  const res = await fetch(path, {
    method: 'POST',
    headers: {
      'X-Request-ID': requestId,
      Accept: 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: form,
  })
  renewFromResponse(res)
  if (!res.ok) {
    let envelope: ApiError = {
      code: `COMMON-0${res.status === 404 ? '404' : '500'}`,
      message: res.statusText || '请求失败',
      request_id: res.headers.get('X-Request-ID') ?? requestId,
    }
    try {
      const data = (await res.json()) as Partial<ApiError>
      if (data && typeof data.code === 'string' && typeof data.message === 'string') {
        envelope = {
          code: data.code,
          message: data.message,
          details: data.details,
          request_id: data.request_id ?? envelope.request_id,
        }
      }
    } catch {
      /* 非 JSON 错误体，保留默认信封 */
    }
    if (res.status === 401 || SESSION_EXPIRED_CODES.has(envelope.code)) {
      handleSessionExpired()
      envelope = friendlySessionError(res.status, envelope)
    }
    throw new ApiClientError(res.status, envelope)
  }
  const json = (await res.json()) as { data: unknown }
  return deserialize<unknown>(json.data) as T
}

/** 下载二进制资源（附件/原件）：带 Bearer，失败按错误信封抛出 */
export async function fetchOriginal(path: string, signal?: AbortSignal): Promise<Response> {
  const requestId = makeRequestId()
  const token = getToken()
  const res = await fetch(path, {
    signal,
    headers: {
      'X-Request-ID': requestId,
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  })
  renewFromResponse(res)
  if (!res.ok) {
    let envelope: ApiError = {
      code: `COMMON-0${res.status === 404 ? '404' : '500'}`,
      message: res.statusText || '下载失败',
      request_id: res.headers.get('X-Request-ID') ?? requestId,
    }
    try {
      const data = (await res.json()) as Partial<ApiError>
      if (data && typeof data.code === 'string' && typeof data.message === 'string') {
        envelope = {
          code: data.code,
          message: data.message,
          details: data.details,
          request_id: data.request_id ?? envelope.request_id,
        }
      }
    } catch {
      /* 非 JSON 错误体 */
    }
    if (res.status === 401 || SESSION_EXPIRED_CODES.has(envelope.code)) {
      handleSessionExpired()
      envelope = friendlySessionError(res.status, envelope)
    }
    throw new ApiClientError(res.status, envelope)
  }
  return res
}

export async function downloadFile(path: string, fallbackName = 'attachment'): Promise<void> {
  const res = await fetchOriginal(path)
  const blob = await res.blob()
  let filename = fallbackName
  const disposition = res.headers.get('Content-Disposition') ?? ''
  // RFC 5987 filename* 优先，避免 ASCII 回退文件名（如 2024________.docx）覆盖语义文件名
  const star = /filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)/i.exec(disposition)
  if (star) {
    try {
      filename = decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''))
    } catch {
      /* 非法百分号编码时保留 fallbackName */
    }
  } else {
    const plain = /filename\s*=\s*"([^"]*)"|filename\s*=\s*([^;]+)/i.exec(disposition)
    const raw = (plain?.[1] ?? plain?.[2] ?? '').trim()
    if (raw) {
      let decoded = raw
      try {
        decoded = decodeURIComponent(raw)
      } catch {
        decoded = raw
      }
      // 仅当 fallback 缺失/占位或服务端给出非 ASCII 名时才用 plain，避免 ASCII 回退覆盖调用方语义名
      if (/[^\x00-\x7f]/.test(decoded) || !fallbackName || fallbackName === 'attachment') {
        filename = decoded
      }
    }
  }
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** fetch 封装：JSON 编解码 + 错误信封解析 + X-Request-ID + Bearer token + 边界映射 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const requestId = makeRequestId()
  const token = getToken()
  const res = await fetch(path, {
    method: options.method ?? 'GET',
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'X-Request-ID': requestId,
      Accept: 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(options.headers ?? {}),
    },
    body:
      options.body !== undefined
        ? JSON.stringify(options.rawBody ? options.body : serialize(options.body))
        : undefined,
    signal: options.signal,
  })

  renewFromResponse(res)
  if (!res.ok) {
    let envelope: ApiError = {
      code: `COMMON-0${res.status === 404 ? '404' : '500'}`,
      message: res.statusText || '请求失败',
      request_id: res.headers.get('X-Request-ID') ?? requestId,
    }
    try {
      const data = (await res.json()) as Partial<ApiError>
      if (data && typeof data.code === 'string' && typeof data.message === 'string') {
        envelope = {
          code: data.code,
          message: data.message,
          details: data.details,
          request_id: data.request_id ?? envelope.request_id,
        }
      }
    } catch {
      /* 非 JSON 错误体，保留默认信封 */
    }
    if (res.status === 401 || SESSION_EXPIRED_CODES.has(envelope.code)) {
      handleSessionExpired()
      envelope = friendlySessionError(res.status, envelope)
    }
    throw new ApiClientError(res.status, envelope)
  }

  const json = (await res.json()) as {
    data: unknown
    page?: unknown
    page_size?: unknown
    total?: unknown
  }
  /* 分页信封：后端统一 {data: [...], page, page_size, total} → 还原为 PageResult
   * identity /auth/* 为裸对象（无 data 键），envelope:false 时整体透传 */
  const payload =
    options.envelope === false
      ? json
      : Array.isArray(json.data) && typeof json.total === 'number'
        ? {
            items: json.data,
            total: json.total,
            page: json.page ?? 1,
            page_size: json.page_size ?? json.data.length,
          }
        : json.data
  const data = options.raw ? payload : deserialize<unknown>(payload)
  return data as T
}
