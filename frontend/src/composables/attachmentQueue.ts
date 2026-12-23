import { computed, ref, shallowReactive } from 'vue'
import { deserialize, getToken, makeRequestId, setToken } from '@/api/client'

export type PreparedAttachment = {
  file: File
  name: string
  docType: string
  text: string
  chars: number
  dataUrl?: string
}

type Extracted = Omit<PreparedAttachment, 'file'> & { error?: string; truncated?: boolean }
type Item = {
  id: number
  file: File
  phase: '本地检查' | '上传中' | '解析中' | '可用于问答' | '失败'
  percent?: number
  error?: string
  truncated?: boolean
  retryable?: boolean
  parts: PreparedAttachment[]
}

// Mirror the extract endpoint. Empty and generic browser MIME types still need server inspection.
const text = ['text/plain', 'text/markdown', 'text/x-markdown', 'text/x-log']
const html = ['text/plain', 'text/html']
const excel = ['application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'application/vnd.ms-excel.sheet.macroenabled.12', 'application/zip']
const formats = new Map<string, string[]>([
  ['pdf', ['application/pdf']], ['docx', ['application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'application/zip']],
  ['xlsx', excel], ['xlsm', excel], ['png', ['image/png']], ['jpg', ['image/jpeg']], ['jpeg', ['image/jpeg']], ['webp', ['image/webp']],
  ['md', text], ['txt', text], ['log', text], ['html', html], ['htm', html],
])
export const accept = [...formats.keys()].map(ext => '.' + ext).join(',')

function checkFile(file: File) {
  const extension = /\.([^.]+)$/.exec(file.name)?.[1].toLowerCase()
  const allowed = extension && formats.get(extension)
  if (!allowed) return '仅支持 PDF、DOCX、XLSX、XLSM、PNG、JPG、JPEG、WebP、MD、TXT、LOG、HTML 和 HTM'
  if (!file.size) return '文件为空'
  if (file.size > 20 * 1024 * 1024) return '单文件超过 20 MB'
  const mime = file.type.split(';')[0].trim().toLowerCase()
  if (mime && mime !== 'application/octet-stream' && !allowed.includes(mime)) return '文件类型与扩展名不匹配'
}

function extract(item: Item, signal: AbortSignal): Promise<Extracted[]> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.upload.onprogress = e => {
      if (!signal.aborted && item.phase === '上传中' && e.lengthComputable && e.total) {
        item.percent = Math.floor(e.loaded * 100 / e.total)
      }
    }
    xhr.upload.onload = () => { if (!signal.aborted) item.phase = '解析中' }
    xhr.open('POST', '/api/v1/conversations/attachments/extract')
    xhr.setRequestHeader('X-Request-ID', makeRequestId())
    const token = getToken()
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`)
    xhr.responseType = 'json'
    xhr.timeout = 180000
    const stage = () => item.phase === '解析中' ? '解析' : '上传'
    xhr.onerror = () => reject(new Error(`${stage()}时网络中断，请重试`))
    xhr.ontimeout = () => reject(new Error(`${stage()}超时`))
    xhr.onabort = () => reject(new Error('已取消'))
    xhr.onload = () => {
      if (signal.aborted) return
      const renewed = xhr.getResponseHeader('X-Access-Token')
      if (renewed && token === getToken()) setToken(renewed)
      if (xhr.status < 200 || xhr.status >= 300) {
        const permissions = xhr.status === 401 ? '登录已过期，请重新登录' : xhr.status === 403 ? '没有上传权限，请联系管理员' : ''
        if (permissions || xhr.status === 413) item.retryable = false
        const fallback = xhr.status === 413 ? '文件过大' : `解析请求失败 (${xhr.status})`
        reject(new Error(permissions || xhr.response?.message || fallback))
        return
      }
      const rows = xhr.response?.data?.attachments
      if (!Array.isArray(rows) || !rows.length) reject(new Error('未返回解析结果'))
      else resolve(deserialize<Extracted[]>(rows))
    }
    signal.addEventListener('abort', () => xhr.abort(), { once: true })
    const form = new FormData()
    form.append('files', item.file)
    item.phase = '上传中'
    xhr.send(form)
  })
}

export function useAttachmentQueue() {
  const items = shallowReactive<Item[]>([])
  const pending = new Map<Item, AbortController>()
  const warning = ref('')
  let nextId = 0
  const prepared = computed(() => items.flatMap(item => item.parts))
  const blocker = computed(() => {
    if (items.some(i => i.phase === '失败')) return '请重试或移除失败附件'
    if (items.some(i => i.phase !== '可用于问答')) return '请等待附件解析完成，或移除附件'
    if (prepared.value.reduce((sum, a) => sum + a.chars, 0) > 192000) return '附件正文合计超过 192000 字，请移除部分附件'
    if (prepared.value.filter(a => a.docType === 'IMAGE').length > 12) return '图片合计超过 12 张（含扫描 PDF 页），请移除部分附件'
    return ''
  })

  async function prepare(item: Item) {
    if (!items.includes(item) || pending.has(item) || item.parts.length || item.retryable === false) return
    const controller = new AbortController()
    pending.set(item, controller)
    const { file } = item
    item.phase = '本地检查'
    item.error = undefined
    item.percent = undefined
    try {
      const problem = checkFile(file)
      if (problem) {
        item.retryable = false
        throw new Error(problem)
      }
      const rows = await extract(item, controller.signal)
      if (controller.signal.aborted) return
      item.parts = rows.map(row => {
        const { name, docType, dataUrl, text, chars } = row
        if (row.error) throw new Error(row.error)
        if (!name || !docType || typeof text !== 'string' || chars !== Array.from(text).length ||
          (docType === 'IMAGE' ? !dataUrl?.startsWith('data:image/') : !text.trim())) {
          throw new Error('未能读取内容，请检查文件格式或是否损坏')
        }
        return { file, name, docType, dataUrl, text, chars }
      })
      item.truncated = rows.some(row => row.truncated)
      item.phase = '可用于问答'
    } catch (err) {
      if (controller.signal.aborted) return
      item.error = err instanceof Error ? err.message : '解析失败'
      item.phase = '失败'
    } finally {
      pending.delete(item)
    }
  }

  function add(files: Iterable<File>) {
    warning.value = ''
    for (const file of files) {
      if (items.some(i => i.file.name === file.name && i.file.size === file.size && i.file.lastModified === file.lastModified)) {
        warning.value = '已跳过重复文件'
        continue
      }
      if (items.length >= 6) {
        warning.value = '最多添加 6 个文件，超出部分未添加'
        break
      }
      const item = shallowReactive<Item>({ id: ++nextId, file, phase: '本地检查', parts: [] })
      items.push(item)
      void prepare(item)
    }
  }

  function remove(item: Item) {
    const index = items.indexOf(item)
    if (index < 0) return
    items.splice(index, 1)
    pending.get(item)?.abort()
    warning.value = ''
  }

  function clear() { items.slice().forEach(remove) }
  return { items, prepared, warning, blocker, add, remove, clear, retry: prepare }
}
