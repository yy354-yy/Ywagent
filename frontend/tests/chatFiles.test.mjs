import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  chatFileEventFromSse,
  chatFileStatusText,
  chatFilesFromMessage,
  fileExtension,
  fileTypeMeta,
  formatFileSize,
  isAgentArtifactDownloadHref,
  isChatFileEventName,
  mergeChatFiles,
  normalizeChatFile,
  normalizeChatFileStatus,
  resolveChatFileDownload,
  removeGeneratingChatFiles,
} from '../src/utils/chatFiles.ts'

const NOW = Date.parse('2026-12-24T00:00:00Z')

test('文件大小格式化覆盖 B/KB/MB/GB 与非法值', () => {
  assert.equal(formatFileSize(0), '0 B')
  assert.equal(formatFileSize(512), '512 B')
  assert.equal(formatFileSize(1536), '1.5 KB')
  assert.equal(formatFileSize(2 * 1024 * 1024), '2.0 MB')
  assert.equal(formatFileSize(3 * 1024 * 1024 * 1024), '3.00 GB')
  assert.equal(formatFileSize(null), '')
  assert.equal(formatFileSize(-1), '')
})

test('类型识别优先扩展名，其次 MIME，未知扩展名保留标签', () => {
  assert.equal(fileExtension('季度 报告.PDF'), 'PDF')
  assert.equal(fileExtension('noext'), '')
  assert.deepEqual(fileTypeMeta('运维报告.pdf'), { ext: 'PDF', kind: 'pdf', label: 'PDF' })
  assert.equal(fileTypeMeta('数据.xlsx').kind, 'excel')
  assert.equal(fileTypeMeta('截图.webp').kind, 'image')
  assert.equal(fileTypeMeta('归档.zip').kind, 'archive')
  assert.equal(fileTypeMeta('无扩展名', 'application/pdf').label, 'PDF')
  assert.equal(fileTypeMeta('无扩展名', 'text/markdown').kind, 'text')
  assert.equal(fileTypeMeta('custom.weird').label, 'WEIRD')
  assert.equal(fileTypeMeta('', '').label, '文件')
})

test('状态归一化兼容中英文与别名', () => {
  assert.equal(normalizeChatFileStatus('READY'), 'ready')
  assert.equal(normalizeChatFileStatus('generating_file'), 'generating')
  assert.equal(normalizeChatFileStatus('SUCCEEDED'), 'ready')
  assert.equal(normalizeChatFileStatus('ERROR'), 'failed')
  assert.equal(normalizeChatFileStatus('已取消', 'failed'), 'failed')
  assert.equal(normalizeChatFileStatus('', 'failed'), 'failed')
  assert.equal(normalizeChatFileStatus('unknown', 'failed'), 'failed')
  assert.equal(chatFileStatusText('generating'), '生成中')
  assert.equal(chatFileStatusText('ready'), '可下载')
  assert.equal(chatFileStatusText('failed'), '生成失败')
})

test('normalizeChatFile 对齐 snake_case/camelCase 字段并输出视图', () => {
  const file = normalizeChatFile({
    file_id: 'f-1',
    file_name: '季度运维报告.pdf',
    mime_type: 'application/pdf',
    size_bytes: 2048,
    status: 'READY',
    download_url: '/api/v1/conversations/c1/messages/m1/files/f-1/download',
    message_id: 'm1',
    conversation_id: 'c1',
    source: 'generated',
  })
  assert.ok(file)
  assert.equal(file.id, 'f-1')
  assert.equal(file.fileId, 'f-1')
  assert.equal(file.name, '季度运维报告.pdf')
  assert.equal(file.kind, 'pdf')
  assert.equal(file.typeLabel, 'PDF')
  assert.equal(file.size, 2048)
  assert.equal(file.sizeText, '2.0 KB')
  assert.equal(file.status, 'ready')
  assert.equal(file.statusText, '可下载')
  assert.equal(file.downloadable, true)
  assert.equal(file.messageId, 'm1')
  assert.equal(file.conversationId, 'c1')
  assert.equal(file.source, 'generated')
  assert.equal(normalizeChatFile(null), null)
  assert.equal(normalizeChatFile({}), null)
  const minimal = normalizeChatFile({ id: 'x-1' })
  assert.equal(minimal.name, '未命名文件')
})

test('生成中/失败态与字段兜底', () => {
  const generating = normalizeChatFile({ id: 'f2', name: 'a.xlsx', size_bytes: 1024, status: 'GENERATING' })
  assert.equal(generating.status, 'generating')
  assert.equal(generating.generating, true)
  assert.equal(generating.downloadable, false)
  assert.equal(generating.sizeText, '1.0 KB')

  const failed = normalizeChatFile({ id: 'f3', name: 'b.docx', error_message: '模型超时' })
  assert.equal(failed.status, 'failed')
  assert.equal(failed.failed, true)
  assert.equal(failed.error, '模型超时')
  assert.equal(failed.downloadable, false)

  // 事件显式 created 且无 URL 时按生成中处理；带 URL 则视为已就绪
  assert.equal(normalizeChatFile({ file_id: 'f4', name: 'x.txt' }, { event: 'file.created' }).status, 'generating')
  assert.equal(normalizeChatFile({ file_id: 'f5', name: 'x.txt', signed_url: 'https://oss.example/x?sig=1' }, { event: 'file.created' }).status, 'ready')
  // 明确状态优先于 URL 与事件名
  assert.equal(normalizeChatFile({ file_id: 'f6', name: 'x.txt', status: 'FAILED', signed_url: 'https://oss.example/x?sig=1' }, { event: 'file.updated' }).status, 'failed')
})

test('resolveChatFileDownload 处理签名链接、鉴权端点和过期/不可下载状态', () => {
  const signed = normalizeChatFile({
    file_id: 'f1', file_name: 'report.pdf', status: 'READY',
    signed_url: 'https://oss.example.com/report.pdf?X-Amz-Signature=abc',
    expires_at: '2026-12-24T01:00:00Z',
  })
  let plan = resolveChatFileDownload(signed, { conversationId: 'c1' }, NOW)
  assert.equal(plan.mode, 'signed')
  assert.equal(plan.url, 'https://oss.example.com/report.pdf?X-Amz-Signature=abc')
  assert.equal(plan.filename, 'report.pdf')
  assert.equal(plan.expired, false)

  plan = resolveChatFileDownload(signed, { conversationId: 'c1' }, Date.parse('2026-12-24T02:00:00Z'))
  assert.equal(plan.mode, 'none')
  assert.equal(plan.expired, true)
  assert.match(plan.reason, /过期/)

  const auth = normalizeChatFile({
    file_id: 'f2', file_name: 'data.xlsx', status: 'READY',
    download_path: '/api/v1/conversations/c1/messages/m1/files/f2/download',
  })
  plan = resolveChatFileDownload(auth, { conversationId: 'c1', messageId: 'm1' }, NOW)
  assert.equal(plan.mode, 'auth')
  assert.equal(plan.url, '/api/v1/conversations/c1/messages/m1/files/f2/download')

  // 相对 download_url 也走鉴权拉取；绝对 URL 走签名/直链
  const relative = normalizeChatFile({ id: 'f3', name: 'a.txt', status: 'READY', downloadUrl: '/api/v1/files/f3/download' })
  assert.equal(resolveChatFileDownload(relative, {}, NOW).mode, 'auth')
  const absolute = normalizeChatFile({ id: 'f4', name: 'a.txt', status: 'READY', download_url: 'https://cdn.example.com/a.txt' })
  assert.equal(resolveChatFileDownload(absolute, {}, NOW).mode, 'signed')

  // 后端产物契约：只给 artifact_id 时回退到 /api/v1/agent-artifacts/{id}/download
  const byId = normalizeChatFile({ artifact_id: 'art 5', name: 'a.pdf', status: 'READY' })
  plan = resolveChatFileDownload(byId, {}, NOW)
  assert.equal(plan.mode, 'auth')
  assert.equal(plan.url, '/api/v1/agent-artifacts/art%205/download')
  assert.equal(byId.fileId, 'art 5')
  // 后端 artifact_view 的 download_url 直接使用鉴权端点，不误判为签名链接
  const view = normalizeChatFile({
    artifact_id: 'art-6', name: '明细.xlsx', filename: '明细.xlsx', extension: '.xlsx',
    content_type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    size: 1234, size_bytes: 1234, sha256: 'abc', download_url: '/api/v1/agent-artifacts/art-6/download',
  })
  assert.equal(view.kind, 'excel')
  assert.equal(view.size, 1234)
  assert.equal(view.name, '明细.xlsx')
  plan = resolveChatFileDownload(view, {}, NOW)
  assert.equal(plan.mode, 'auth')
  assert.equal(plan.url, '/api/v1/agent-artifacts/art-6/download')

  const generating = normalizeChatFile({ file_id: 'f6', name: 'a.pdf', status: 'GENERATING' })
  plan = resolveChatFileDownload(generating, {}, NOW)
  assert.equal(plan.mode, 'none')
  assert.match(plan.reason, /生成中/)
  const failed = normalizeChatFile({ file_id: 'f7', name: 'a.pdf', status: 'FAILED', error: '内容超限' })
  plan = resolveChatFileDownload(failed, {}, NOW)
  assert.equal(plan.mode, 'none')
  assert.match(plan.reason, /内容超限/)
})

test('SSE 文件事件识别、状态推导与无关事件隔离', () => {
  assert.equal(isChatFileEventName('file.created'), true)
  assert.equal(isChatFileEventName('files.ready'), true)
  assert.equal(isChatFileEventName('artifact.failed'), true)
  assert.equal(isChatFileEventName('run.completed'), false)
  assert.equal(isChatFileEventName('tool.completed'), false)
  assert.equal(isChatFileEventName('node.started'), false)

  let ev = chatFileEventFromSse('file.created', { file: { file_id: 'f1', file_name: 'report.pdf', size_bytes: 12 } })
  assert.equal(ev.action, 'upsert')
  assert.equal(ev.files.length, 1)
  assert.equal(ev.files[0].status, 'generating')
  assert.equal(ev.files[0].name, 'report.pdf')

  ev = chatFileEventFromSse('file.updated', { file: { file_id: 'f1', file_name: 'report.pdf', status: 'READY', download_url: '/api/v1/x' } })
  assert.equal(ev.action, 'upsert')
  assert.equal(ev.files[0].status, 'ready')
  assert.equal(ev.files[0].downloadable, true)

  ev = chatFileEventFromSse('file.failed', { file_id: 'f2', file_name: 'b.docx', error_message: '转换失败' })
  assert.equal(ev.action, 'upsert')
  assert.equal(ev.files[0].status, 'failed')
  assert.equal(ev.files[0].error, '转换失败')

  ev = chatFileEventFromSse('files.ready', { files: [
    { id: 'f1', name: 'a.pdf', status: 'READY' },
    { id: 'f2', name: 'b.pdf', status: 'READY' },
  ] })
  assert.equal(ev.action, 'upsert')
  assert.equal(ev.files.length, 2)

  ev = chatFileEventFromSse('files.ready', { replace: true, files: [{ id: 'f3', name: 'c.pdf', status: 'READY' }] })
  assert.equal(ev.action, 'replace')
  assert.equal(ev.files.length, 1)

  ev = chatFileEventFromSse('file.deleted', { file_id: 'f1' })
  assert.equal(ev.action, 'remove')
  assert.equal(ev.files[0].id, 'f1')

  assert.equal(chatFileEventFromSse('run.completed', { files: [] }), null)
  assert.equal(chatFileEventFromSse('tool.completed', { file: { id: 'f' } }), null)
  assert.equal(chatFileEventFromSse('file.created', {}), null)
})

test('文件列表合并、移除、快照替换与终态清理（不生成失败死卡）', () => {
  const a = normalizeChatFile({ id: 'a', name: 'a.pdf', status: 'GENERATING' })
  const b = normalizeChatFile({ id: 'b', name: 'b.pdf', status: 'READY', signed_url: 'https://x/b?sig=1' })
  const aReady = normalizeChatFile({ id: 'a', name: 'a.pdf', status: 'READY', signed_url: 'https://x/a?sig=1' })

  let list = mergeChatFiles([], [a, b], 'upsert')
  assert.deepEqual(list.map(f => f.id), ['a', 'b'])
  list = mergeChatFiles(list, [aReady], 'upsert')
  assert.equal(list[0].status, 'ready')
  assert.equal(list.length, 2)
  list = mergeChatFiles(list, [b], 'remove')
  assert.deepEqual(list.map(f => f.id), ['a'])
  list = mergeChatFiles(list, [b], 'replace')
  assert.deepEqual(list.map(f => f.id), ['b'])

  const remaining = removeGeneratingChatFiles([a, b])
  assert.equal(remaining.length, 1)
  assert.equal(remaining[0].id, 'b')
  assert.equal(remaining[0].status, 'ready')
  // 原对象不可变
  assert.equal(a.status, 'generating')
})

test('历史消息 DTO 文件字段提取兼容 files/generated_files/attachments 并去重', () => {
  const files = chatFilesFromMessage({
    role: 'assistant',
    content: '报告已生成',
    generated_files: [{ file_id: 'f1', file_name: '报告.pdf', status: 'READY', signed_url: 'https://x/1?sig=1' }],
    files: [
      { id: 'f1', name: '报告.pdf', status: 'READY', signed_url: 'https://x/1?sig=1' },
      { file_id: 'f2', file_name: '明细.xlsx', status: 'FAILED', error_message: '生成超时' },
    ],
    attachments: [{ fileId: 'f3', fileName: '附图.png', status: 'GENERATING' }],
  })
  assert.deepEqual(files.map(f => f.id), ['f1', 'f2', 'f3'])
  assert.equal(files[1].status, 'failed')
  assert.equal(files[2].kind, 'image')
  assert.deepEqual(chatFilesFromMessage({ role: 'assistant', content: '纯文本' }), [])
})

test('文件卡片组件包含三态、下载按钮与无障碍/动效降级静态守卫', () => {
  const card = readFileSync(new URL('../src/components/chat/ChatFileCard.vue', import.meta.url), 'utf8')
  for (const token of ['is-${file.status}', 'role="group"', ':aria-busy', 'aria-label="`下载 ${file.name}`"',
    'status-generating', 'status-failed', 'status-ready', 'prefers-reduced-motion', 'download-btn', 'file-error']) {
    assert.ok(card.includes(token), `ChatFileCard.vue 缺少 ${token}`)
  }
  const stream = readFileSync(new URL('../src/components/chat/MessageStream.vue', import.meta.url), 'utf8')
  assert.ok(stream.includes("part.kind === 'files'"))
  assert.ok(stream.includes('ChatFileCard'))
  assert.ok(stream.includes('downloadFile'))
  assert.ok(stream.includes('visibleFiles'), '失败卡片应在渲染层被隐藏')
  assert.ok(stream.includes("file.status !== 'failed'"), '失败卡片应从可见列表过滤')
  const aiText = readFileSync(new URL('../src/components/chat/AiText.vue', import.meta.url), 'utf8')
  assert.ok(aiText.includes('isAgentArtifactDownloadHref'))
  assert.ok(aiText.includes('downloadFile'))
  assert.ok(aiText.includes("emit('downloadError'"))
})

test('用户上传附件卡有 serverId 时升级鉴权下载且保留预览/移除', () => {
  const card = readFileSync(new URL('../src/components/chat/AttachmentCard.vue', import.meta.url), 'utf8')
  for (const token of ['canDownload', 'downloading', "emit('download')", 'canPreview', "emit('preview')", "emit('remove')"]) {
    assert.ok(card.includes(token), `AttachmentCard.vue 缺少 ${token}`)
  }
  const bubble = readFileSync(new URL('../src/components/chat/UserBubble.vue', import.meta.url), 'utf8')
  for (const token of ['serverId', "inject<", "'chatDownload'", ':can-download="!!serverId && !!downloader"', '@download="download(index, name)"', '@preview="opener(index)?.()"']) {
    assert.ok(bubble.includes(token), `UserBubble.vue 缺少 ${token}`)
  }
  const stream = readFileSync(new URL('../src/components/chat/MessageStream.vue', import.meta.url), 'utf8')
  assert.ok(stream.includes(':server-id="rows[0].serverId"'))
  const view = readFileSync(new URL('../src/views/ChatView.vue', import.meta.url), 'utf8')
  assert.ok(view.includes("provide('chatDownload'"))
  assert.ok(view.includes('downloadConversationAttachment'))
  assert.ok(view.includes('serverId: result.messageId'))
})

test('正文 Markdown 产物下载链接只拦截鉴权下载路径', () => {
  assert.equal(isAgentArtifactDownloadHref('/api/v1/agent-artifacts/pub-1/download'), true)
  assert.equal(isAgentArtifactDownloadHref('/api/v1/agent-artifacts/art%205/download?x=1'), true)
  assert.equal(isAgentArtifactDownloadHref('https://minio.example.com/bucket/key?X-Amz-Signature=1'), false)
  assert.equal(isAgentArtifactDownloadHref('/api/v1/agent-artifacts/pub-1/signed-url'), false)
  assert.equal(isAgentArtifactDownloadHref(''), false)
})
