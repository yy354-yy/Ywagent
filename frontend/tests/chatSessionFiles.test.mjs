import { test } from 'node:test'
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { createPinia, setActivePinia } from 'pinia'

test('session 接入文件卡片：SSE 三态、终态收尾、历史 artifacts 与兜底合并', async () => {
  const hooks = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === '@/utils/chatFiles') return next('../utils/chatFiles.ts', context)
      return next(specifier === './runTimeline' ? './runTimeline.ts' : specifier, context)
    },
  })
  try {
    setActivePinia(createPinia())
    const { useSessionStore } = await import('../src/stores/session.ts')
    const { normalizeChatFile } = await import('../src/utils/chatFiles.ts')
    const store = useSessionStore()
    const send = (id, event, data = {}, runId = 'r1') => store.applySseEvent({ id, event, data, runId })
    const filesOf = () => store.messages.flatMap(m => m.parts.filter(p => p.kind === 'files').flatMap(p => p.files))

    store.beginRun('r1')
    send(1, 'file.created', { file: { artifact_id: 'a1', filename: '报告.pdf', size_bytes: 100 } })
    let files = filesOf()
    assert.equal(files.length, 1)
    assert.equal(files[0].id, 'a1')
    assert.equal(files[0].status, 'generating')
    assert.equal(files[0].kind, 'pdf')

    send(2, 'file.updated', { file: { artifact_id: 'a1', filename: '报告.pdf', status: 'READY', download_url: '/api/v1/agent-artifacts/a1/download' } })
    files = filesOf()
    assert.equal(files.length, 1, '同 id 更新不重复插入')
    assert.equal(files[0].status, 'ready')
    assert.equal(files[0].downloadable, true)

    send(3, 'file.created', { file: { artifact_id: 'a2', filename: '明细.xlsx' } })
    send(4, 'file.failed', { file_id: 'a3', filename: '失败.txt', error_message: '脚本超时' })
    // Item69：file.failed / 空代码 / 工具降级不生成失败死卡片，只移除本地生成中占位。
    assert.equal(filesOf().length, 1)
    assert.equal(filesOf()[0].status, 'ready')

    // 终态清理生成中占位，不变成失败卡片；已就绪文件保持可下载
    send(5, 'run.completed', { final_message_id: 'm1' })
    files = filesOf()
    assert.equal(store.runStatus, 'completed')
    assert.equal(files.length, 1)
    assert.equal(files[0].status, 'ready')

    // run.completed 直接携带 artifacts 时也可展示（无需等待兜底刷新）
    store.reset()
    store.beginRun('r2')
    send(1, 'run.completed', {
      final_message_id: 'm2',
      artifacts: [{
        artifact_id: 'a4', name: '用户报告.docx', filename: '用户报告.docx', extension: '.docx',
        content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        size: 2048, size_bytes: 2048, sha256: 'abc', download_url: '/api/v1/agent-artifacts/a4/download',
      }],
    }, 'r2')
    files = filesOf()
    assert.equal(files.length, 1)
    assert.equal(files[0].id, 'a4')
    assert.equal(files[0].kind, 'word')
    assert.equal(files[0].status, 'ready')
    assert.equal(files[0].downloadable, true)

    // tool.completed 的 result 内嵌 artifacts 同样合并
    store.reset()
    store.beginRun('r3')
    send(1, 'tool.completed', {
      tool_name: 'artifact.python_generate', status: 'OK', summary: '文件生成：已生成 1 个文件',
      result: { artifacts: [{ artifact_id: 'a5', name: '图表.png', size: 10, download_url: '/api/v1/agent-artifacts/a5/download' }] },
    }, 'r3')
    files = filesOf()
    assert.equal(files.length, 1)
    assert.equal(files[0].id, 'a5')
    assert.equal(files[0].kind, 'image')

    // 历史消息 assistant.artifacts 渲染为文件卡片，内容仍保留
    store.loadHistory('c1', [
      { messageId: 'u1', role: 'user', content: '帮我生成报告' },
      {
        messageId: 'm1', role: 'assistant', content: '报告已生成，见附件。', createdAt: '2026-12-24T00:00:00Z',
        artifacts: [{ artifact_id: 'a6', filename: '季度报告.pdf', size_bytes: 4096, download_url: '/api/v1/agent-artifacts/a6/download' }],
      },
    ], '生成报告')
    files = filesOf()
    assert.equal(files.length, 1)
    assert.equal(files[0].id, 'a6')
    assert.equal(files[0].name, '季度报告.pdf')
    assert.equal(files[0].sizeText, '4.0 KB')
    assert.ok(store.messages.some(m => m.parts.some(p => p.kind === 'ai' && p.text.includes('报告已生成'))))

    // 兜底 mergeFiles 幂等合并且不新建空卡片
    store.mergeFiles([])
    store.mergeFiles([normalizeChatFile({ artifact_id: 'a6', filename: '季度报告.pdf', size_bytes: 4096, download_url: '/api/v1/agent-artifacts/a6/download' })])
    assert.equal(filesOf().length, 1)

    // 后端最终契约：node.started/intro 文字期间不创建文件占位卡，生成中由文字流+时间线阶段体现；
    // files.ready({files:[artifact_view+status:READY]}) 才插入可下载卡片；file.failed 不落失败卡。
    store.reset()
    store.beginRun('r5')
    send(1, 'node.started', { node_id: 'artifact_generate', status: 'RUNNING' }, 'r5')
    assert.equal(filesOf().length, 0, 'node.started 不展示占位卡')
    send(2, 'text.delta', { text: '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n' }, 'r5')
    assert.equal(filesOf().length, 0, 'intro 文字后、files.ready 前仍不展示文件卡')
    assert.equal(store.messages.flatMap(m => m.parts.map(p => p.kind)).includes('files'), false)
    assert.ok(store.runNodes.some(node => node.node_id === 'artifact_generate' && node.status === 'RUNNING'))
    send(3, 'files.ready', {
      files: [{
        artifact_id: 'pub-1', name: '巡检报告.docx', filename: '巡检报告.docx', extension: '.docx',
        content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        size: 3072, size_bytes: 3072, sha256: 'sha1',
        download_url: '/api/v1/agent-artifacts/pub-1/download', status: 'READY',
      }],
    }, 'r5')
    files = filesOf()
    assert.equal(files.length, 1, 'files.ready 插入真实文件卡片')
    assert.equal(files[0].id, 'pub-1')
    assert.equal(files[0].status, 'ready')
    assert.equal(files[0].kind, 'word')
    assert.equal(files[0].downloadable, true)
    assert.equal(files[0].downloadUrl, '/api/v1/agent-artifacts/pub-1/download')
    assert.ok(store.messages.flatMap(m => m.parts.map(p => p.kind)).indexOf('ai') <
      store.messages.flatMap(m => m.parts.map(p => p.kind)).indexOf('files'))
    send(4, 'node.completed', { node_id: 'artifact_generate', status: 'SUCCEEDED' }, 'r5')
    assert.equal(filesOf().length, 1)

    store.reset()
    store.beginRun('r6')
    send(1, 'node.started', { node_id: 'artifact_generate', status: 'RUNNING' }, 'r6')
    assert.equal(filesOf().length, 0, '前置文字前不显示任何文件卡')
    send(2, 'text.delta', { text: '好的，我将为你生成「巡检报告」，正在准备内容并执行生成，请稍候。\n\n' }, 'r6')
    assert.equal(filesOf().length, 0, '文字流不创建生成中占位卡')
    send(3, 'file.failed', {
      files: [{ file_id: 'artifact-failed-9', name: '文件生成', status: 'FAILED', error: '脚本连续失败' }],
    }, 'r6')
    files = filesOf()
    assert.equal(files.length, 0, '失败降级不出现失败死卡片')
    send(4, 'node.completed', { node_id: 'artifact_generate', status: 'SUCCEEDED' }, 'r6')
    send(5, 'run.completed', { final_message_id: 'm4' }, 'r6')
    assert.equal(filesOf().length, 0, 'run.completed 后仍无失败死卡片')

    // 历史消息 artifact_view（无 status 字段）按 READY 展示
    store.loadHistory('c2', [
      { messageId: 'u2', role: 'user', content: '生成巡检报告' },
      {
        messageId: 'm5', role: 'assistant', content: '已生成以下文件，请点击下载：',
        artifacts: [{
          artifact_id: 'pub-2', name: '巡检报告.docx', filename: '巡检报告.docx', extension: '.docx',
          content_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          size: 3072, size_bytes: 3072, sha256: 'sha2',
          download_url: '/api/v1/agent-artifacts/pub-2/download',
        }],
      },
    ], '巡检报告')
    files = filesOf()
    assert.equal(files.length, 1)
    assert.equal(files[0].status, 'ready')
    assert.equal(files[0].downloadable, true)
    // 历史回放顺序：正文在前、文件卡片在后
    const kinds = store.messages.flatMap(m => m.parts.map(p => p.kind))
    assert.ok(kinds.indexOf('ai') < kinds.indexOf('files'))

    // PERMISSION_REVOKED 时本轮生成内容（含文件卡片）一并清除，用户消息保留
    store.beginRun('r4')
    send(1, 'file.created', { file: { artifact_id: 'a7', name: '敏感.pdf' } }, 'r4')
    assert.equal(filesOf().length, 2)
    send(2, 'run.canceled', { reason: 'PERMISSION_REVOKED' }, 'r4')
    assert.equal(filesOf().length, 1)
    assert.ok(!filesOf().some(f => f.id === 'a7'))
  } finally {
    hooks.deregister()
  }
})
