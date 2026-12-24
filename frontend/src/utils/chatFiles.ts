/**
 * 对话文件卡片纯逻辑：把后端/SSE 可能返回的 camelCase 或 snake_case 文件对象归一化，
 * 生成可直接渲染的视图与下载计划。此文件不依赖 Vue/DOM/网络，便于 node --test 直接覆盖。
 */

export type ChatFileStatus = 'generating' | 'ready' | 'failed'
export type ChatFileKind = 'pdf' | 'word' | 'excel' | 'presentation' | 'image' | 'text' | 'archive' | 'other'

export interface ChatFileItem {
  id: string
  fileId: string
  name: string
  mimeType: string
  ext: string
  kind: ChatFileKind
  typeLabel: string
  size: number | null
  sizeText: string
  status: ChatFileStatus
  statusText: string
  error: string
  downloadUrl: string
  downloadPath: string
  signedUrl: string
  expiresAt: string
  expiresAtMs: number | null
  downloadable: boolean
  generating: boolean
  failed: boolean
  source: string
  messageId: string
  conversationId: string
}

export interface ChatFileContext {
  conversationId?: string
  messageId?: string
  index?: number
}

export interface ChatFileDownloadPlan {
  mode: 'signed' | 'auth' | 'none'
  url: string
  filename: string
  expired: boolean
  reason: string
}

export type ChatFileEventAction = 'upsert' | 'replace' | 'remove'

export interface ChatFileEvent {
  action: ChatFileEventAction
  files: ChatFileItem[]
}

type Raw = Record<string, unknown>

const EXTENSION_META: Record<string, { kind: ChatFileKind; label: string }> = {
  PDF: { kind: 'pdf', label: 'PDF' },
  DOC: { kind: 'word', label: 'Word' },
  DOCX: { kind: 'word', label: 'Word' },
  XLS: { kind: 'excel', label: 'Excel' },
  XLSX: { kind: 'excel', label: 'Excel' },
  XLSM: { kind: 'excel', label: 'Excel' },
  CSV: { kind: 'excel', label: '表格' },
  PPT: { kind: 'presentation', label: 'PPT' },
  PPTX: { kind: 'presentation', label: 'PPT' },
  PNG: { kind: 'image', label: '图片' },
  JPG: { kind: 'image', label: '图片' },
  JPEG: { kind: 'image', label: '图片' },
  WEBP: { kind: 'image', label: '图片' },
  GIF: { kind: 'image', label: '图片' },
  SVG: { kind: 'image', label: '图片' },
  BMP: { kind: 'image', label: '图片' },
  MD: { kind: 'text', label: '文本' },
  TXT: { kind: 'text', label: '文本' },
  LOG: { kind: 'text', label: '文本' },
  JSON: { kind: 'text', label: 'JSON' },
  XML: { kind: 'text', label: 'XML' },
  YAML: { kind: 'text', label: 'YAML' },
  YML: { kind: 'text', label: 'YAML' },
  HTML: { kind: 'text', label: 'HTML' },
  HTM: { kind: 'text', label: 'HTML' },
  ZIP: { kind: 'archive', label: '压缩包' },
  RAR: { kind: 'archive', label: '压缩包' },
  '7Z': { kind: 'archive', label: '压缩包' },
  TAR: { kind: 'archive', label: '压缩包' },
  GZ: { kind: 'archive', label: '压缩包' },
}

const MIME_META: Array<{ test: RegExp; kind: ChatFileKind; label: string }> = [
  { test: /^application\/pdf\b/i, kind: 'pdf', label: 'PDF' },
  { test: /^application\/(?:msword|vnd\.openxmlformats-officedocument\.wordprocessingml)/i, kind: 'word', label: 'Word' },
  { test: /^application\/vnd\.(?:ms-excel|openxmlformats-officedocument\.spreadsheetml)/i, kind: 'excel', label: 'Excel' },
  { test: /^text\/csv\b/i, kind: 'excel', label: '表格' },
  { test: /^application\/vnd\.(?:ms-powerpoint|openxmlformats-officedocument\.presentationml)/i, kind: 'presentation', label: 'PPT' },
  { test: /^image\//i, kind: 'image', label: '图片' },
  { test: /^(?:text\/(?!csv)|application\/(?:json|xml|x-yaml|yaml|javascript|html))/i, kind: 'text', label: '文本' },
  { test: /^application\/(?:zip|x-zip-compressed|x-rar-compressed|x-7z-compressed|x-tar|gzip)/i, kind: 'archive', label: '压缩包' },
]

const STATUS_ALIASES: Record<string, ChatFileStatus> = {
  GENERATING: 'generating', GENERATING_FILE: 'generating', PENDING: 'generating', PROCESSING: 'generating',
  RUNNING: 'generating', IN_PROGRESS: 'generating', CREATING: 'generating', WAITING: 'generating',
  READY: 'ready', SUCCESS: 'ready', SUCCEEDED: 'ready', COMPLETED: 'ready', COMPLETE: 'ready', DONE: 'ready',
  AVAILABLE: 'ready', FINISHED: 'ready', UPLOADED: 'ready',
  FAILED: 'failed', FAILURE: 'failed', ERROR: 'failed', CANCELED: 'failed', CANCELLED: 'failed',
  INTERRUPTED: 'failed', ABORTED: 'failed', EXPIRED: 'failed', DELETED: 'failed',
  '生成中': 'generating', '可下载': 'ready', '生成失败': 'failed',
}

const STATUS_TEXT: Record<ChatFileStatus, string> = {
  generating: '生成中',
  ready: '可下载',
  failed: '生成失败',
}

function isRecord(value: unknown): value is Raw {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function pick(raw: Raw, keys: string[]): unknown {
  for (const key of keys) {
    const value = raw[key]
    if (value !== undefined && value !== null && value !== '') return value
  }
  return undefined
}

function pickString(raw: Raw, keys: string[]): string {
  const value = pick(raw, keys)
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return ''
}

function pickNumber(raw: Raw, keys: string[]): number | null {
  const value = pick(raw, keys)
  const n = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN
  return Number.isFinite(n) && n >= 0 ? Math.round(n) : null
}

function pickBoolean(raw: Raw, keys: string[]): boolean | undefined {
  const value = pick(raw, keys)
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    if (/^(?:true|1|yes)$/i.test(value)) return true
    if (/^(?:false|0|no)$/i.test(value)) return false
  }
  return undefined
}

export function fileExtension(name: string): string {
  const base = name.trim().split(/[\\/]/).pop() ?? ''
  const dot = base.lastIndexOf('.')
  if (dot <= 0 || dot === base.length - 1) return ''
  return base.slice(dot + 1).toUpperCase()
}

export function fileTypeMeta(name: string, mimeType = ''): { ext: string; kind: ChatFileKind; label: string } {
  const ext = fileExtension(name)
  const fromExt = ext ? EXTENSION_META[ext] : undefined
  const fromMime = MIME_META.find(item => item.test.test(mimeType.trim()))
  if (fromExt) return { ext, kind: fromExt.kind, label: fromExt.label }
  if (fromMime) return { ext, kind: fromMime.kind, label: fromMime.label }
  if (ext) return { ext, kind: 'other', label: ext }
  return { ext: '', kind: 'other', label: '文件' }
}

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

export function normalizeChatFileStatus(value: unknown, fallback: ChatFileStatus = 'ready'): ChatFileStatus {
  if (typeof value !== 'string' || !value.trim()) return fallback
  return STATUS_ALIASES[value.trim().toUpperCase()] ?? STATUS_ALIASES[value.trim()] ?? fallback
}

export function chatFileStatusText(status: ChatFileStatus): string {
  return STATUS_TEXT[status] ?? STATUS_TEXT.ready
}

function statusFromEvent(event: string): ChatFileStatus | undefined {
  const lower = event.toLowerCase()
  if (/(?:^|[._-])(?:failed|failure|error|canceled|cancelled|interrupted|expired)(?:$|[._-])/.test(lower)) return 'failed'
  if (/(?:^|[._-])(?:generating|started|pending|creating)(?:$|[._-])/.test(lower)) return 'generating'
  if (/(?:^|[._-])(?:ready|completed|complete|done|available|finished)(?:$|[._-])/.test(lower)) return 'ready'
  if (/(?:^|[._-])created(?:$|[._-])/.test(lower)) return 'generating'
  return undefined
}

function parseExpires(value: string): number | null {
  if (!value) return null
  const ms = Date.parse(value)
  return Number.isFinite(ms) ? ms : null
}

function errorText(raw: Raw): string {
  const value = pick(raw, ['error', 'error_message', 'errorMessage', 'failure_reason', 'failureReason', 'reason'])
  if (typeof value === 'string') return value.trim()
  if (isRecord(value)) return pickString(value, ['message', 'detail', 'code'])
  return ''
}

export function normalizeChatFile(
  input: unknown,
  opts: { fallbackStatus?: ChatFileStatus; event?: string; index?: number; defaultStatus?: ChatFileStatus } = {},
): ChatFileItem | null {
  if (!isRecord(input)) return null
  const raw = input
  const name = pickString(raw, ['name', 'file_name', 'fileName', 'filename', 'title', 'label'])
  const fileId = pickString(raw, ['file_id', 'fileId', 'artifact_id', 'artifactId', 'id'])
  if (!name && !fileId) return null
  const mimeType = pickString(raw, ['mime_type', 'mimeType', 'mime', 'content_type', 'contentType'])
  const rawType = pickString(raw, ['type'])
  const mime = mimeType || (rawType.includes('/') ? rawType : '')
  const meta = fileTypeMeta(name, mime)
  const size = pickNumber(raw, ['size', 'size_bytes', 'sizeBytes', 'bytes', 'file_size', 'fileSize'])
  const statusRaw = pick(raw, ['status', 'state', 'phase', 'file_status', 'fileStatus'])
  const fallback = statusFromEvent(opts.event ?? '') ?? opts.fallbackStatus ?? opts.defaultStatus ?? 'ready'
  let status = normalizeChatFileStatus(statusRaw, fallback)
  const error = errorText(raw)
  const signedUrl = pickString(raw, ['signed_url', 'signedUrl', 'presigned_url', 'presignedUrl', 'signed_download_url', 'signedDownloadUrl'])
  const downloadUrl = pickString(raw, ['download_url', 'downloadUrl', 'file_url', 'fileUrl', 'artifact_url', 'artifactUrl', 'url'])
  const downloadPath = pickString(raw, ['download_path', 'downloadPath', 'download_endpoint', 'downloadEndpoint', 'endpoint'])
  // 只有事件没给明确状态时，才按 URL/错误兜底；明确状态永远优先。
  if (statusRaw === undefined || statusRaw === null || statusRaw === '') {
    if (error) status = 'failed'
    else if (signedUrl || downloadUrl || downloadPath) status = 'ready'
    else if (opts.event && /(?:^|[._-])created(?:$|[._-])/.test(opts.event.toLowerCase())) status = 'generating'
  } else if (statusRaw === 'failed' && !error) {
    status = 'failed'
  }
  const expiresAt = pickString(raw, ['expires_at', 'expiresAt', 'expire_at', 'expireAt', 'valid_until', 'validUntil'])
  const id = fileId || `${name || 'file'}:${size ?? opts.index ?? 0}`
  const downloadable = status === 'ready' && Boolean(signedUrl || downloadUrl || downloadPath || fileId)
  return {
    id,
    fileId,
    name: name || '未命名文件',
    mimeType: mime,
    ext: meta.ext,
    kind: meta.kind,
    typeLabel: meta.label,
    size,
    sizeText: formatFileSize(size),
    status,
    statusText: chatFileStatusText(status),
    error,
    downloadUrl,
    downloadPath,
    signedUrl,
    expiresAt,
    expiresAtMs: parseExpires(expiresAt),
    downloadable,
    generating: status === 'generating',
    failed: status === 'failed',
    source: pickString(raw, ['source', 'origin', 'scope']),
    messageId: pickString(raw, ['message_id', 'messageId']),
    conversationId: pickString(raw, ['conversation_id', 'conversationId']),
  }
}

function isSignedUrl(url: string): boolean {
  return /^https?:\/\//i.test(url) || /[?&](?:signature|sig|expires|expiry|x-amz-signature|x-goog-signature|token|signed_at|auth)=/i.test(url)
}

function buildAuthEndpoint(file: ChatFileItem, _ctx: ChatFileContext): string {
  if (file.downloadPath) return file.downloadPath
  // 后端 Item68 契约：GET /api/v1/agent-artifacts/{artifact_id}/download（Bearer，仅归属用户）。
  if (file.fileId) return `/api/v1/agent-artifacts/${encodeURIComponent(file.fileId)}/download`
  return ''
}

/**
 * Item72：生成文件预览只走鉴权下载端点，绝不使用临时签名/对象存储 URL。
 * 无鉴权路径（仅有签名 URL 或非 READY 状态）返回空串，由调用方给出下载兜底。
 */
export function chatFilePreviewPath(file: ChatFileItem): string {
  if (file.status !== 'ready' || !file.downloadable) return ''
  if (file.fileId) return `/api/v1/agent-artifacts/${encodeURIComponent(file.fileId)}/download`
  const authPath = /^\/api\/v1\/agent-artifacts\/[^/?#]+\/download(?:\?[^#]*)?$/
  if (authPath.test(file.downloadPath)) return file.downloadPath
  if (authPath.test(file.downloadUrl)) return file.downloadUrl
  return ''
}

/** 解析下载方式：优先临时签名链接（过期即禁用），其次鉴权端点（带 Bearer 拉取）。 */
export function resolveChatFileDownload(
  file: ChatFileItem,
  ctx: ChatFileContext = {},
  now = Date.now(),
): ChatFileDownloadPlan {
  const filename = file.name || 'download'
  const fail = (reason: string, expired = false): ChatFileDownloadPlan => ({ mode: 'none', url: '', filename, expired, reason })
  if (file.status === 'generating') return fail('文件仍在生成中，请稍候')
  if (file.status === 'failed') return fail(file.error || '文件生成失败，无法下载')
  const expiredByClock = file.expiresAtMs != null && file.expiresAtMs <= now
  for (const candidate of [file.signedUrl, file.downloadUrl, file.downloadPath]) {
    if (!candidate) continue
    const signed = isSignedUrl(candidate)
    if (signed) {
      if (expiredByClock) return fail('下载链接已过期，请重新获取', true)
      return { mode: 'signed', url: candidate, filename, expired: false, reason: '' }
    }
    if (candidate.startsWith('/') || candidate.startsWith('api/')) {
      return { mode: 'auth', url: candidate.startsWith('/') ? candidate : `/${candidate}`, filename, expired: false, reason: '' }
    }
  }
  const endpoint = buildAuthEndpoint(file, ctx)
  if (endpoint) {
    if (expiredByClock) return fail('下载链接已过期，请重新获取', true)
    return { mode: 'auth', url: endpoint, filename, expired: false, reason: '' }
  }
  return fail('该文件暂不支持下载')
}

function candidateObjects(data: unknown): unknown[] {
  if (Array.isArray(data)) return data.filter(isRecord)
  if (!isRecord(data)) return []
  const result: unknown[] = []
  const arrays = ['files', 'generated_files', 'generatedFiles', 'attachments', 'artifacts', 'file_cards', 'fileCards']
  for (const key of arrays) {
    const value = data[key]
    if (Array.isArray(value)) result.push(...value)
  }
  for (const key of ['file', 'artifact', 'file_card', 'fileCard', 'generated_file', 'generatedFile']) {
    if (isRecord(data[key])) result.push(data[key])
  }
  if (!result.length) {
    const hasFileShape = ['name', 'file_name', 'fileName', 'file_id', 'fileId', 'download_url', 'downloadUrl', 'signed_url', 'signedUrl']
      .some(key => data[key] !== undefined)
    if (hasFileShape) result.push(data)
  }
  return result
}

export function isChatFileEventName(event: string): boolean {
  const lower = event.trim().toLowerCase()
  if (!lower) return false
  if (['run.started', 'run.completed', 'run.failed', 'run.canceled', 'run.interrupted', 'tool.completed',
    'node.started', 'node.completed', 'heartbeat', 'text.delta', 'citations.ready'].includes(lower)) return false
  return /(?:^|[._-])(?:file|files|file_card|file_cards|artifact|artifacts|generated_file|generated_files)(?:$|[._-])/.test(lower)
}

export function chatFileEventFromSse(event: string, data: unknown): ChatFileEvent | null {
  if (!isChatFileEventName(event) || !isRecord(data)) return null
  const lower = event.trim().toLowerCase()
  const remove = /(?:^|[._-])(?:deleted|removed|delete|remove)(?:$|[._-])/.test(lower) ||
    pickBoolean(data, ['removed', 'deleted']) === true
  const replace = pickBoolean(data, ['replace', 'snapshot', 'reset']) === true ||
    /(?:^|[._-])(?:snapshot|list|sync|replace)(?:$|[._-])/.test(lower)
  const fallback = statusFromEvent(lower)
  const rawObjects = candidateObjects(data)
  if (remove && !rawObjects.length) {
    const fileId = pickString(data, ['file_id', 'fileId', 'artifact_id', 'artifactId', 'id'])
    if (!fileId) return null
    const minimal = normalizeChatFile({ id: fileId, name: pickString(data, ['name', 'file_name', 'fileName']) || fileId }, { fallbackStatus: 'failed' })
    return minimal ? { action: 'remove', files: [minimal] } : null
  }
  const files: ChatFileItem[] = []
  const seen = new Set<string>()
  for (const [index, raw] of rawObjects.entries()) {
    const file = normalizeChatFile(raw, { fallbackStatus: fallback, event: lower, index })
    if (!file || seen.has(file.id)) continue
    seen.add(file.id)
    files.push(file)
  }
  if (!files.length) return null
  return { action: remove ? 'remove' : replace ? 'replace' : 'upsert', files }
}

export function mergeChatFiles(existing: ChatFileItem[], incoming: ChatFileItem[], action: ChatFileEventAction = 'upsert'): ChatFileItem[] {
  if (action === 'replace') return [...incoming]
  if (action === 'remove') {
    const removed = new Set(incoming.map(file => file.id))
    return existing.filter(file => !removed.has(file.id))
  }
  const result = [...existing]
  for (const file of incoming) {
    const at = result.findIndex(item => item.id === file.id)
    if (at >= 0) result[at] = file
    else result.push(file)
  }
  return result
}

/** 正文 Markdown 中的产物下载链接（需前端带 Bearer 下载，不能直接浏览器跳转）。 */
export function isAgentArtifactDownloadHref(href: string): boolean {
  const raw = (href || '').trim()
  if (!raw) return false
  try {
    const url = new URL(raw, 'http://local.invalid')
    return /^\/api\/v1\/agent-artifacts\/[^/]+\/download\/?$/.test(url.pathname)
  } catch {
    return false
  }
}

/**
 * 运行终态/伪文件降级时清理本地“生成中”占位，不生成“生成失败”死卡片；
 * 只有真实成功的 ready 卡片保留（最终失败由正文内联文案说明）。
 */
export function removeGeneratingChatFiles(files: ChatFileItem[]): ChatFileItem[] {
  return files.filter(file => file.status !== 'generating')
}

export function chatFilesFromMessage(row: unknown): ChatFileItem[] {
  if (!isRecord(row)) return []
  const rawObjects = candidateObjects(row)
  const files: ChatFileItem[] = []
  const seen = new Set<string>()
  for (const [index, raw] of rawObjects.entries()) {
    const file = normalizeChatFile(raw, { index })
    if (!file || seen.has(file.id)) continue
    seen.add(file.id)
    files.push(file)
  }
  return files
}
