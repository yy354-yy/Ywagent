import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { normalizeChatFile } from '../src/utils/chatFiles.ts'

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8')

function readyFile(extra = {}) {
  return normalizeChatFile({
    artifact_id: 'art-1',
    name: '巡检报告.docx',
    content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    size_bytes: 12,
    status: 'READY',
    download_url: '/api/v1/agent-artifacts/art-1/download',
    signed_url: 'https://minio.example/bucket/art-1?signature=secret',
    ...extra,
  })
}

test('Item72：生成文件预览只解析鉴权端点，不暴露对象存储/签名 URL', async () => {
  const { chatFilePreviewPath } = await import('../src/utils/chatFiles.ts')
  const ready = readyFile()
  assert.equal(chatFilePreviewPath(ready), '/api/v1/agent-artifacts/art-1/download')
  assert.equal(chatFilePreviewPath(ready).includes('minio'), false)
  assert.equal(chatFilePreviewPath(ready).includes('signature'), false)

  assert.equal(chatFilePreviewPath(readyFile({ status: 'GENERATING' })), '')
  assert.equal(chatFilePreviewPath(readyFile({ status: 'FAILED' })), '')

  const pathFallback = normalizeChatFile({ name: '明细.xlsx', status: 'READY', download_path: '/api/v1/agent-artifacts/a%20b/download' })
  assert.equal(chatFilePreviewPath(pathFallback), '/api/v1/agent-artifacts/a%20b/download')
  const urlFallback = normalizeChatFile({ name: '明细.xlsx', status: 'READY', download_url: '/api/v1/agent-artifacts/legacy/download' })
  assert.equal(chatFilePreviewPath(urlFallback), '/api/v1/agent-artifacts/legacy/download')

  const signedOnly = normalizeChatFile({
    name: '报告.xlsx', status: 'READY',
    signed_url: 'https://minio.example/bucket/x?signature=abc',
    download_url: 'https://minio.example/bucket/x?signature=abc',
    download_path: 'https://minio.example/bucket/x?signature=abc',
  })
  assert.equal(chatFilePreviewPath(signedOnly), '', '仅有签名/对象 URL 不可作为预览地址')
})

test('Item72：previewChatFile 走鉴权下载拉取内存 File，失败与无鉴权路径兜底', async () => {
  const hooks = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === '@/utils/chatFiles') return next('../utils/chatFiles.ts', context)
      if (specifier === './client' && context.parentURL?.endsWith('/api/endpoints.ts')) return next('./client.ts', context)
      return next(specifier, context)
    },
  })
  const originalFetch = globalThis.fetch
  const storageDesc = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const mockStorage = { getItem: key => key === 'ops_token' ? 'test-token' : null, setItem() {}, removeItem() {} }
  Object.defineProperty(globalThis, 'localStorage', { value: mockStorage, configurable: true })
  try {
    const { previewChatFile } = await import('../src/api/endpoints.ts')
    const calls = []
    globalThis.fetch = async (input, init = {}) => {
      calls.push({ url: String(input), auth: init.headers?.Authorization ?? '' })
      const bytes = new Uint8Array([80, 75, 3, 4])
      return new Response(new Blob([bytes], { type: 'application/octet-stream' }), {
        status: 200,
        headers: { 'Content-Type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
      })
    }
    const file = readyFile()
    const preview = await previewChatFile(file)
    assert.equal(calls.length, 1)
    assert.equal(calls[0].url, '/api/v1/agent-artifacts/art-1/download')
    assert.equal(calls[0].auth, 'Bearer test-token')
    assert.equal(preview.name, '巡检报告.docx')
    assert.equal(preview.type, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    assert.deepEqual([...new Uint8Array(await preview.arrayBuffer())], [80, 75, 3, 4])

    const signedOnly = normalizeChatFile({
      name: '报告.xlsx', status: 'READY',
      signed_url: 'https://minio.example/bucket/x?signature=abc',
      download_url: 'https://minio.example/bucket/x?signature=abc',
    })
    const before = calls.length
    await assert.rejects(() => previewChatFile(signedOnly), /暂不支持在线预览/)
    assert.equal(calls.length, before, '无鉴权路径不发起网络请求，更不请求对象存储')

    globalThis.fetch = async () => new Response(
      JSON.stringify({ code: 'COMMON-0403', message: '无权访问该文件', request_id: 'r1' }),
      { status: 403, headers: { 'Content-Type': 'application/json' } },
    )
    await assert.rejects(() => previewChatFile(file), err => {
      assert.equal(err.name, 'ApiClientError')
      assert.equal(err.status, 403)
      return true
    })

    globalThis.fetch = async () => new Response(new Blob([]), { status: 200, headers: { 'Content-Type': 'application/pdf' } })
    await assert.rejects(() => previewChatFile(file), /文件内容为空/)
  } finally {
    globalThis.fetch = originalFetch
    if (storageDesc) Object.defineProperty(globalThis, 'localStorage', storageDesc)
    else delete globalThis.localStorage
    hooks.deregister()
  }
})

test('Item72：卡片点击预览、下载按钮保留，工作区复用 dock 加载/重试/关闭', () => {
  const card = read('../src/components/chat/ChatFileCard.vue')
  assert.ok(card.includes('preview: [file: ChatFileItem]'))
  assert.ok(card.includes('const canPreview = computed(() => props.file.status === \'ready\' && props.file.downloadable'))
  assert.ok(card.includes('@click="preview"'))
  assert.ok(card.includes(':disabled="!canPreview"'))
  assert.ok(card.includes('file-preview-hint'))
  assert.ok(card.includes('预览 ${file.name}'))
  assert.ok(card.includes('class="download-btn"'))
  assert.ok(card.includes('下载 ${file.name}'))
  assert.ok(card.includes('@click="download"'))

  const stream = read('../src/components/chat/MessageStream.vue')
  assert.ok(stream.includes('previewFile: [file: ChatFileItem]'))
  assert.ok(stream.includes('@preview="emit(\'previewFile\', $event)"'))
  assert.ok(stream.includes('@download="emit(\'downloadFile\', $event)"'))

  const view = read('../src/views/ChatView.vue')
  assert.ok(view.includes('previewChatFile'))
  assert.ok(view.includes('dock.value?.openArtifact(file, signal => previewChatFile(file, signal))'))
  assert.ok(view.includes('@preview-file="previewFileCard"'))
  assert.ok(view.includes('@download-file="downloadFileCard"'))

  const dock = read('../src/components/chat/ContentDock.vue')
  assert.ok(dock.includes('artifact?: ChatFileItem; loader?: (signal: AbortSignal) => Promise<File>'))
  assert.ok(dock.includes('async function loadArtifact(t: Tab)'))
  assert.ok(dock.includes('function openArtifact(file: ChatFileItem, loader: (signal: AbortSignal) => Promise<File>)'))
  assert.ok(dock.includes('const controller = t.request = new AbortController()'))
  assert.ok(dock.includes('t.loader(controller.signal)'))
  assert.ok(dock.includes('正在加载文件预览…'))
  assert.ok(dock.includes('t.artifact ? loadArtifact(t) : original(t,!!t.file)'))
  assert.ok(dock.includes('t.request?.abort()'))
  assert.ok(dock.includes('<FileReaderPane v-if="t.file"'))
  assert.ok(dock.includes('defineExpose({ preview, openArtifact,'))
})

test('Item72：docx 正文/表格/内嵌图、xlsx 表格与 PDF/图片预览落地', () => {
  const word = read('../src/components/chat/WordReader.vue')
  for (const token of [
    'word/_rels/document.xml.rels', 'word\\/media', 'word/document.xml',
    "'blip'", "'imagedata'", 'IMAGE_MIME', 'image/png', 'image/jpeg', 'data:${mime};base64',
    'class="word-image"', 'loading="lazy"', "type: 'table'", 'heading', 'alt',
  ]) assert.ok(word.includes(token), `WordReader 缺少 ${token}`)
  assert.equal(word.includes('createObjectURL'), false, 'docx 内嵌图用 data URL，不暴露对象 URL')
  assert.equal(/<img[^>]+src=["']https?:/i.test(word), false, '不加载外部图片 URL')

  const excel = read('../src/components/chat/ExcelReader.vue')
  for (const token of [
    'unzipSync', 'xl/workbook.xml', 'xl/_rels/workbook.xml.rels', 'xl/sharedStrings.xml',
    'xl\\/worksheets', 'sharedStrings', '表格预览', 'MAX_ROWS', 'MAX_COLS', 'DOMParser', 'truncated',
  ]) assert.ok(excel.includes(token), `ExcelReader 缺少 ${token}`)
  assert.equal(excel.includes('eval(') || excel.includes('new Function'), false)

  const pane = read('../src/components/chat/FileReaderPane.vue')
  assert.ok(pane.includes("defineAsyncComponent(() => import('./WordReader.vue'))"))
  assert.ok(pane.includes("defineAsyncComponent(() => import('./ExcelReader.vue'))"))
  assert.ok(pane.includes('<PdfReader v-if="kind === \'pdf\'"'))
  assert.ok(pane.includes('<WordReader v-else-if="isWord"'))
  assert.ok(pane.includes('<ExcelReader v-else-if="isExcel"'))
  assert.ok(pane.includes("kind === 'image'"), '图片沿用现有预览分支')

  const endpoints = read('../src/api/endpoints.ts')
  const block = endpoints.slice(endpoints.indexOf('export async function previewChatFile'), endpoints.indexOf('/* ---- 历史会话留存'))
  assert.ok(block.includes('chatFilePreviewPath(file)'))
  assert.ok(block.includes('fetchOriginal(path, signal)'))
  assert.ok(block.includes('new File([blob]'))
  assert.equal(block.includes('signedUrl'), false)
  assert.equal(block.includes('fetchAgentArtifactSignedUrl'), false)
  assert.equal(block.includes('window.open'), false)
  const utils = read('../src/utils/chatFiles.ts')
  const previewPath = utils.slice(utils.indexOf('export function chatFilePreviewPath'), utils.indexOf('export function resolveChatFileDownload'))
  assert.ok(previewPath.includes('/api/v1/agent-artifacts/'))
  assert.equal(previewPath.includes('signedUrl'), false)
  assert.equal(previewPath.includes('window.open'), false)
})
